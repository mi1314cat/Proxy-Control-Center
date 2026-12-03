"""Client 角色专属接口：四合一订阅消费 + Agent Egress。"""
from __future__ import annotations

from . import client_sub, egress, role, util
from .context import Ctx
from .util import ApiError, bad_request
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

    @router.post("/api/client/subscription")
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

    @router.post("/api/client/subscription/probe-cert")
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

    @router.post("/api/client/subscription/accept-cert")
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

    @router.delete("/api/client/subscription")
    def del_sub(req: Request):
        _require_client(req)
        client_sub.save(ctx.db, client_sub.SubConfig())
        ctx.db.audit(req.ctx["user"]["username"], "client.subscription.clear",
                     ip=req.client_ip)
        return {"ok": True}

    @router.post("/api/client/subscription/sync")
    def sync_sub(req: Request):
        _require_client(req)
        body = req.json()
        kernels = [k for k in (body.get("kernels") or list(KERNELS)) if k in KERNELS]
        dry = bool(body.get("dry_run"))
        try:
            out = client_sub.sync(ctx.db, kernels, dry_run=dry)
        except client_sub.CertUntrusted as e:
            raise ApiError(409, "untrusted_cert", str(e),
                           {"fingerprint": e.fingerprint, "subject": e.subject})
        except client_sub.NetworkError as e:
            raise ApiError(502, "network_error", str(e))
        except (ValueError, RuntimeError) as e:
            raise ApiError(409, "sync_failed", str(e))
        ctx.db.audit(req.ctx["user"]["username"],
                     "client.subscription.sync", ip=req.client_ip,
                     detail={"kernels": kernels, "dry_run": dry, "ok": out.get("ok")})
        return out

    # ------------------------------------------------------------ Egress
    @router.get("/api/client/egress")
    def get_egress(req: Request):
        _require_client(req)
        st = egress.load_state(ctx.db)
        return {"state": st.to_dict(), "system": egress.system_status(),
                **egress.status()}

    @router.post("/api/client/egress")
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

    @router.post("/api/client/egress/test")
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
