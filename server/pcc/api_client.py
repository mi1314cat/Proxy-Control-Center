"""Client 角色专属接口：四合一订阅消费 + Agent Egress。"""
from __future__ import annotations

from . import (client_sub, egress, kernel_sources, lan, providers, role,
               system_egress, util)
from .context import Ctx
from .util import ApiError, bad_request, not_found

from .web import Request

KERNELS = client_sub.KERNELS


def _require_client(req: Request) -> None:
    if not role.is_client():
        raise ApiError(403, "role_mismatch", "这些操作只能在 Client 角色下执行")


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------ 订阅
    @router.get("/api/client/subscription")
    def get_sub(req: Request):
        _require_client(req)
        cfg = client_sub.load(ctx.db)
        proxy = client_sub.pick_local_proxy(ctx.db, cfg)
        return {"subscription": cfg.to_dict(), "kernels": list(KERNELS),
                "proxy": ({"host": proxy[0], "port": proxy[1]} if proxy else None)}

    @router.post("/api/client/subscription", auth="admin")
    def save_sub(req: Request):
        _require_client(req)
        body = req.json()
        url = (body.get("url") or "").strip()
        try:
            base, token = client_sub.parse_url(url)
        except ValueError as e:
            raise bad_request(str(e))
        cfg = client_sub.load(ctx.db)
        cfg.url = f"{base}/{token}"
        cfg.token = token
        cfg.label = (body.get("label") or "").strip()[:80]
        import time as _t
        cfg.saved_at = _t.time()
        cfg.last_result = ""
        client_sub.save(ctx.db, cfg)
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.save",
                     ip=req.client_ip, detail={"label": cfg.label})
        # 立刻探一次 manifest，验证链接可用（不扣额度？—— manifest 就是扣额度的那次）
        probe = {"ok": False, "message": ""}
        try:
            m = client_sub.fetch_manifest(ctx.db, cfg)
            probe = {"ok": True, "message": "",
                     "syncs_used": m.get("syncs_used"), "syncs_max": m.get("syncs_max"),
                     "kernels": [(k.get("id"), k.get("available"), k.get("count"))
                                 for k in (m.get("kernels") or [])]}
        except client_sub.CertUntrusted as e:
            probe = {"ok": False, "code": "untrusted_cert",
                     "message": str(e), "fingerprint": e.fingerprint,
                     "subject": e.subject}
        except client_sub.NetworkError as e:
            probe = {"ok": False, "code": "network_error", "message": str(e)}
        except (ValueError, RuntimeError) as e:
            probe = {"ok": False, "code": "error", "message": str(e)}
        return {"ok": True, "subscription": cfg.to_dict(), "probe": probe}

    @router.post("/api/client/subscription/probe-cert", auth="admin")
    def probe_cert(req: Request):
        """只探测证书指纹，不改变信任状态。"""
        _require_client(req)
        body = req.json()
        url = (body.get("url") or "").strip()
        if not url:
            cfg = client_sub.load(ctx.db)
            url = cfg.url
        if not url:
            raise bad_request("请先填写订阅地址")
        try:
            return {"ok": True, **client_sub.probe_cert_for(ctx.db, url)}
        except client_sub.NetworkError as e:
            raise ApiError(502, "network_error", str(e))

    @router.post("/api/client/subscription/accept-cert", auth="admin")
    def accept_cert(req: Request):
        """保存证书指纹（TOFU）：之后只认这个指纹。"""
        _require_client(req)
        body = req.json()
        fp = (body.get("fingerprint") or "").strip().lower().replace(":", "")
        if len(fp) != 64:
            raise bad_request("指纹格式不正确（应为 64 位十六进制 SHA-256）")
        cfg = client_sub.load(ctx.db)
        if not cfg.url:
            raise bad_request("尚未保存订阅地址")
        # 复核：指纹必须与当前服务端真实证书一致，避免记录到过期/错误的指纹
        try:
            info = client_sub.probe_cert_for(ctx.db, cfg.url)
        except client_sub.NetworkError as e:
            raise ApiError(502, "network_error", str(e))
        if info["fingerprint"].lower() != fp:
            raise ApiError(409, "fingerprint_mismatch",
                           f"服务端当前证书指纹是 {info['fingerprint']}，与提交的不一致（证书可能已更换）")
        cfg.pin_sha256 = fp
        cfg.insecure = bool(body.get("insecure") or False)
        client_sub.save(ctx.db, cfg)
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.accept_cert",
                     ip=req.client_ip, detail={"fingerprint": fp})
        return {"ok": True, "subscription": cfg.to_dict()}

    @router.delete("/api/client/subscription", auth="admin")
    def del_sub(req: Request):
        _require_client(req)
        client_sub.save(ctx.db, client_sub.SubConfig())
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.clear",
                     ip=req.client_ip)
        return {"ok": True}

    # ---------------------------------------------------------------- 多来源
    @router.get("/api/client/subscriptions")
    def list_sources(req: Request):
        """列出全部订阅来源；老的单条配置会自动迁移成第一条。

        除 PCC 台账外，附带 `kernel_sources`：**内核自己**（sing-box）的
        `subscriptions.json` + `nodes/` 只读实况，按来源分组。向后兼容
        （老前端忽略该字段即可）；内核侧读不到时 `available=false` + reason。
        """
        _require_client(req)
        items = client_sub.load_sources(ctx.db)
        first = client_sub.get_source(ctx.db, items[0].id) if items else None
        proxy = client_sub.pick_local_proxy(ctx.db, first.cfg() if first else None)
        return {"sources": [s.to_dict() for s in items],
                "proxy": ({"host": proxy[0], "port": proxy[1]} if proxy else None),
                "fragment_support": list(client_sub.FRAGMENT_SUPPORT),
                "native_cli": {k: client_sub.native_cli_status(k)
                               for k in client_sub.NATIVE_CLI_KERNELS},
                "kernel_sources": kernel_sources.collect(ctx.db)}

    @router.post("/api/client/subscriptions", auth="admin")
    def add_source(req: Request):
        _require_client(req)
        body = req.json()
        url = (body.get("url") or "").strip()
        try:
            base, token = client_sub.parse_url(url)
        except ValueError as e:
            raise bad_request(str(e))
        src = client_sub.Source(
            id=client_sub._new_source_id(),
            label=(body.get("label") or "").strip()[:40],
            prefix=(body.get("prefix") or "").strip()[:24],
            url=f"{base}/{token}", token=token,
            via_proxy=(body.get("via_proxy") or "auto"),
        )
        import time as _t
        src.saved_at = _t.time()
        client_sub.upsert_source(ctx.db, src)
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.add",
                     ip=req.client_ip, detail={"label": src.label, "prefix": src.prefix})
        # 立刻探一次（不扣额度前先拿证书/连通性结论）
        probe = {"ok": False, "code": "error", "message": ""}
        try:
            m = client_sub.fetch_manifest(ctx.db, src.cfg())
            probe = {"ok": True, "syncs_used": m.get("syncs_used"),
                     "syncs_max": m.get("syncs_max")}
        except client_sub.CertUntrusted as e:
            probe = {"ok": False, "code": "untrusted_cert",
                     "message": str(e), "fingerprint": e.fingerprint,
                     "subject": e.subject, "source_id": src.id}
        except client_sub.NetworkError as e:
            probe = {"ok": False, "code": "network_error", "message": str(e)}
        except (ValueError, RuntimeError) as e:
            probe = {"ok": False, "code": "error", "message": str(e)}
        return {"ok": True, "source": src.to_dict(), "probe": probe}

    @router.patch("/api/client/subscriptions/{source_id}", auth="admin")
    def patch_source(req: Request, source_id: str):
        _require_client(req)
        body = req.json()
        src = client_sub.get_source(ctx.db, source_id)
        if src is None:
            raise not_found("订阅来源不存在")
        if "label" in body:
            src.label = (body.get("label") or "").strip()[:40]
        if "prefix" in body:
            src.prefix = (body.get("prefix") or "").strip()[:24]
        if "enabled" in body:
            src.enabled = bool(body.get("enabled"))
        if "via_proxy" in body:
            src.via_proxy = (body.get("via_proxy") or "auto")
        client_sub.upsert_source(ctx.db, src)
        return {"ok": True, "source": src.to_dict()}

    @router.delete("/api/client/subscriptions/{source_id}", auth="admin")
    def delete_source(req: Request, source_id: str):
        """删订阅来源 —— 同时**回收它导入的节点**（RN 2026-12-11 ❌-3 / C11）。

        现场：删掉临时来源后 `sources` 回到基线，但已导入的 xray 节点还在
        （4 → 11 没回落）。所以删除动作要成对做两件事：

          1. `client_sub.reclaim_source()`：按来源标记调内核自己的删除入口
             （kctl `client remove --source-id <真实 id>` / 删 PCC 的 sing-box 分片）；
             内核没有非交互回收入口、或内核回 `removed:false` / `nodes_deleted:0`
             时如实写 `manual` + `reason` + `hint`，**不假装删了**；
          2. 立刻按真实清点刷新节点台账，保证 `/api/nodes` 不再含这些节点。

        回执口径（RV263 ④：以前把 `removed:false` 当成功，回 `ok:true reclaimed:0`）：
          * `ok=true`  ⇔ 来源已删**且**节点真的回收了（或本来就没同步过）；
          * `ok=false` + `partial=true` + `source_removed=true` + `reason` + `manual[]`
            ⇔ 来源删了但节点没回收干净 —— 前端必须把 `reason`/`hint` 显示出来；
          * `nodes_after` / `expected_baseline` / `delta` / `verified` 是删除后的
            **真实清点**与"导入前基线"的对比（未回落基线时 `verified=false`）。

        `?reclaim=0`（或 body `{"reclaim": false}`）可跳过回收只删来源 ——
        给"这条来源的节点我想留着"的场景。
        """
        _require_client(req)
        src = client_sub.get_source(ctx.db, source_id)
        if src is None:
            raise not_found("订阅来源不存在")
        want = (req.json(default={}) or {}).get("reclaim", None)
        if want is None:
            want = (req.q("reclaim") or "").strip().lower() not in ("0", "false", "no", "off")
        reclaim: dict = {"ok": True, "count": 0, "skipped": "未要求回收"}
        if want:
            reclaim = client_sub.reclaim_source(ctx.db, src)
        if not client_sub.remove_source(ctx.db, source_id):
            raise not_found("订阅来源不存在")
        # 台账刷新：内核侧删掉的节点必须立刻从列表里消失（不等 2 分钟自动清点）。
        rescan: dict = {}
        row = ctx.db.q1("SELECT * FROM hosts WHERE id='local'")
        if row is not None:
            try:
                from .db import to_dict as _to_dict
                from . import inventory as _inv
                rescan = _inv.scan_host(ctx, _to_dict(row)) or {}
            except Exception as e:               # noqa: BLE001 —— 清点失败不影响删除回执
                rescan = {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        reclaim_ok = bool(reclaim.get("ok", True))
        manual = reclaim.get("manual") or []
        reason = str(reclaim.get("reason") or "")
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.remove",
                     target=source_id, ip=req.client_ip,
                     detail={"reclaimed": int(reclaim.get("count") or 0),
                             "ok": reclaim_ok,
                             "reclaim": {k: v for k, v in reclaim.items()
                                         if k in ("ok", "prefix", "manual", "reason",
                                                  "nodes_after", "expected_baseline",
                                                  "delta", "verified")},
                             "labels": src.label})
        return {"ok": reclaim_ok,
                # 来源本身确实删掉了（即便回收没成）；前端据此区分"两件事"
                "source_removed": True,
                "partial": bool(want) and not reclaim_ok,
                "reclaimed": int(reclaim.get("count") or 0),
                "reclaim": reclaim,
                "reason": reason,
                "manual": manual,
                "nodes": rescan.get("nodes"),
                "rescanned": bool(rescan),
                # 回收后校验：真实读客户端节点数，与"导入前基线"对比
                "nodes_after": reclaim.get("nodes_after"),
                "expected_baseline": reclaim.get("expected_baseline"),
                "delta": reclaim.get("delta"),
                "verified": reclaim.get("verified")}

    @router.post("/api/client/subscriptions/{source_id}/accept-cert", auth="admin")
    def accept_cert_for(req: Request, source_id: str):
        _require_client(req)
        body = req.json()
        fp = (body.get("fingerprint") or "").strip().lower().replace(":", "")
        if len(fp) != 64:
            raise bad_request("指纹格式不正确（应为 64 位十六进制 SHA-256）")
        src = client_sub.get_source(ctx.db, source_id)
        if src is None:
            raise not_found("订阅来源不存在")
        info = client_sub.probe_cert_for(ctx.db, src.url)
        if info["fingerprint"].lower() != fp:
            raise ApiError(409, "fingerprint_mismatch",
                           f"服务端当前证书指纹是 {info['fingerprint']}，与提交的不一致")
        src.pin_sha256 = fp
        client_sub.upsert_source(ctx.db, src)
        return {"ok": True, "source": src.to_dict()}

    @router.post("/api/client/subscription/sync", auth="admin")
    def sync_sub(req: Request):
        _require_client(req)
        body = req.json()
        kernels = [k for k in (body.get("kernels") or list(KERNELS)) if k in KERNELS]
        dry = bool(body.get("dry_run"))
        try:
            out = client_sub.sync(ctx.db, kernels, dry_run=dry,
                                  source_id=(body.get("source_id") or None))
        except client_sub.CertUntrusted as e:
            raise ApiError(409, "untrusted_cert", str(e),
                           {"fingerprint": e.fingerprint, "subject": e.subject})
        except client_sub.NetworkError as e:
            raise ApiError(502, "network_error", str(e))
        except (ValueError, RuntimeError) as e:
            raise ApiError(409, "sync_failed", str(e))
        ctx.db.audit(req.ctx["user"]["username"],
                     "client.subscription.sync", ip=req.client_ip,
                     detail={"kernels": kernels, "dry_run": dry,
                             "source_id": body.get("source_id") or "",
                             "ok": out.get("ok")})
        return out

    # ------------------------------------------------------------ 内核结构
    @router.get("/api/client/mihomo/structure")
    def mihomo_structure(req: Request):
        """Mihomo 客户端的 Provider / 策略组结构（**只读**）。

        数据源是内核自己的产物：`conf/config.yaml`（proxy-providers /
        proxy-groups / 顶层 proxies）、`conf/providers/*.yaml`、
        `subscriptions.json`（仅用于可读来源名）。PCC 不生成配置、不写任何
        文件，也不提供"在 Web 里选节点"的入口（D-004 / D-010）。

        读不到内核产物时 `available=false` + `reason`；部分解析时
        `partial=true` + `partial_fields`。`groups[].selected` 恒为 `null`：
        当前选中项只在内核运行期 API 里，本阶段不调用，也不按名字猜。
        """
        _require_client(req)
        return providers.collect()

    # ------------------------------------------------------------ Egress
    def _egress_payload(st) -> dict:
        """页面一次拿全：PCC 出口状态 + 整机代理文件状态 + 局域网入口。"""
        return {
            "state": st.to_dict(),
            "system": egress.system_status(),
            "lan": lan.view(),
            **egress.status(),
        }

    @router.get("/api/client/egress")
    def get_egress(req: Request):
        _require_client(req)
        st = egress.load_state(ctx.db)
        return _egress_payload(st)

    @router.post("/api/client/egress", auth="admin")
    def set_egress(req: Request):
        """切换出口。整机作用域必须带 ``consent: true``（页面上的安全开关）。

        拒绝（先验证不过 / 要求确认 / 协议不支持）都返回 409 + stage，
        **不会有任何文件被写**；写入后自检失败则 200 + ``rolled_back: true``。
        """
        _require_client(req)
        body = req.json()
        choice = (body.get("choice") or "").strip().lower()
        cand = None
        if body.get("kernel") or body.get("port"):
            from .egress import Candidate
            cand = Candidate(
                kernel=(body.get("kernel") or "").strip(),
                host=(body.get("host") or "127.0.0.1").strip(),
                port=int(body.get("port") or 0),
                scheme=(body.get("scheme") or "http").strip(),
                source="manual",
            )
        scope = (body.get("scope") or "").strip().lower() or None
        consent = bool(body.get("consent"))
        try:
            st = egress.set_choice(ctx.db, choice, cand, scope=scope, consent=consent)
        except system_egress.EgressRefused as e:
            ctx.db.audit(req.ctx["user"]["username"], "client.egress.refused",
                         ip=req.client_ip,
                         detail={"choice": choice, "scope": scope, "stage": e.stage,
                                 "detail": e.detail[:300]})
            raise ApiError(409, "egress_refused", e.detail, e.to_dict())
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, "egress_failed", str(e))
        ctx.db.audit(req.ctx["user"]["username"], "client.egress.set",
                     ip=req.client_ip,
                     detail={"choice": choice, "scope": st.scope,
                             "ok": st.verified_ok,
                             "rolled_back": bool((st.last_apply or {}).get("rolled_back"))})
        payload = _egress_payload(st)
        last = st.last_apply or {}
        payload.update({
            "applied": bool(last.get("applied")),
            "rolled_back": bool(last.get("rolled_back")),
            "reason": last.get("detail") or st.detail,
        })
        return payload

    @router.post("/api/client/egress/off", auth="admin")
    def force_direct(req: Request):
        """救命按钮：一键恢复直连（清文件 + 撤 systemd 环境 + 回 PCC 直连）。"""
        _require_client(req)
        st = egress.set_choice(ctx.db, "direct")
        ctx.db.audit(req.ctx["user"]["username"], "client.egress.off",
                     ip=req.client_ip, detail={"detail": st.detail[:200]})
        return _egress_payload(st)

    @router.post("/api/client/egress/test", auth="admin")
    def test_egress(req: Request):
        """真连测试：通过该端口请求 GitHub（返回逐目标明细 + 卡在哪一步）。"""
        _require_client(req)
        body = req.json()
        host = (body.get("host") or "127.0.0.1").strip()
        try:
            port = int(body.get("port") or 0)
        except (TypeError, ValueError):
            raise bad_request("port 必须是整数")
        scheme = (body.get("scheme") or "http").strip()
        from .egress import Candidate
        return egress.verify(Candidate(kernel=body.get("kernel") or "manual",
                                       host=host, port=port, scheme=scheme))

    @router.post("/api/client/egress/test-all", auth="admin")
    def test_all_egress(req: Request):
        """proxy-panel 式"逐个真连"：对所有候选并发测一遍。"""
        _require_client(req)
        body = req.json()
        timeout = float(body.get("timeout") or 6.0)
        from concurrent.futures import ThreadPoolExecutor
        usable, excluded = egress.discover()
        items = [c for c in usable if c.port]

        def one(c):
            from .egress import Candidate
            res = egress.verify(Candidate(kernel=c.kernel, host=c.host, port=c.port,
                                          scheme=c.scheme, source=c.source),
                                timeout=timeout)
            return {**c.to_dict(), "test": res}

        out = []
        if items:
            with ThreadPoolExecutor(max_workers=min(4, len(items))) as ex:
                out = list(ex.map(one, items))
        return {"results": out,
                "excluded": [c.to_dict() for c in excluded],
                "ok_count": sum(1 for r in out if (r.get("test") or {}).get("ok")),
                "total": len(out)}

    @router.post("/api/client/egress/doctor", auth="admin")
    def egress_doctor(req: Request):
        """体检。``online=true`` 时才打网络（直连 github + 当前系统代理）。"""
        _require_client(req)
        body = req.json()
        return egress.doctor(online=bool(body.get("online")))

    # ------------------------------------------------------------ 局域网入口
    @router.get("/api/client/lan")
    def get_lan(req: Request):
        """各内核的局域网接入入口（**只读**，含 HY2）。"""
        _require_client(req)
        return lan.view()

    @router.post("/api/client/lan/open", auth="admin")
    def open_lan(req: Request):
        """「开放到局域网」：只调内核能力；内核没 capability 就如实说要补什么。"""
        _require_client(req)
        body = req.json()
        kernel = (body.get("kernel") or "").strip().lower()
        try:
            res = lan.open_to_lan(kernel)
        except ValueError as e:
            raise bad_request(str(e))
        ctx.db.audit(req.ctx["user"]["username"], "client.lan.open",
                     ip=req.client_ip,
                     detail={"kernel": kernel, "ok": bool(res.get("ok")),
                             "unsupported": bool(res.get("unsupported"))})
        return res

    # ------------------------------------------------------------ 内核结构
    @router.get("/api/client/mihomo/structure")
    def mihomo_structure(req: Request):
        """Mihomo 客户端的 Provider / 策略组结构（**只读**）。

        数据源是内核自己的产物：`conf/config.yaml`（proxy-providers /
        proxy-groups / 顶层 proxies）、`conf/providers/*.yaml`、
        `subscriptions.json`（仅用于可读来源名）。PCC 不生成配置、不写任何
        文件，也不提供"在 Web 里选节点"的入口（D-004 / D-010）。

        读不到内核产物时 `available=false` + `reason`；部分解析时
        `partial=true` + `partial_fields`。`groups[].selected` 恒为 `null`：
        当前选中项只在内核运行期 API 里，本阶段不调用，也不按名字猜。
        """
        _require_client(req)
        return providers.collect()

    # ------------------------------------------------------------ Egress
    @router.get("/api/client/egress")
    def get_egress(req: Request):
        _require_client(req)
        st = egress.load_state(ctx.db)
        return {"state": st.to_dict(), "system": egress.system_status(),
                **egress.status()}

    @router.post("/api/client/egress", auth="admin")
    def set_egress(req: Request):
        _require_client(req)
        body = req.json()
        choice = (body.get("choice") or "").strip().lower()
        cand = None
        if body.get("kernel") or body.get("port"):
            from .egress import Candidate
            cand = Candidate(
                kernel=(body.get("kernel") or "").strip(),
                host=(body.get("host") or "127.0.0.1").strip(),
                port=int(body.get("port") or 0),
                scheme=(body.get("scheme") or "http").strip(),
                source="manual",
            )
        scope = (body.get("scope") or "").strip().lower() or None
        try:
            st = egress.set_choice(ctx.db, choice, cand, scope=scope)
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, "egress_failed", str(e))
        ctx.db.audit(req.ctx["user"]["username"], "client.egress.set",
                     ip=req.client_ip, detail={"choice": choice, "scope": st.scope,
                                               "ok": st.verified_ok})
        return {"state": st.to_dict(), "system": egress.system_status(),
                **egress.status()}

    @router.post("/api/client/egress/test", auth="admin")
    def test_egress(req: Request):
        _require_client(req)
        body = req.json()
        host = (body.get("host") or "127.0.0.1").strip()
        try:
            port = int(body.get("port") or 0)
        except (TypeError, ValueError):
            raise bad_request("port 必须是整数")
        scheme = (body.get("scheme") or "http").strip()
        from .egress import Candidate
        res = egress.verify(Candidate(kernel=body.get("kernel") or "manual",
                                      host=host, port=port, scheme=scheme))
        return res
