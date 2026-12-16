"""节点创建 ``--cdn`` 的最小编排层（共享服务：Web 与 CLI 同一实现）。

职责很窄：解析 ``cdn`` 请求 → 只读探测已有 Argo 隧道 → 强制回环节点参数 →
复用 :mod:`pcc.argo_attach` 的资格白名单。真正建节点/attach/landing 仍在
``services.nodes.create_node_with_params``；本模块不自动登录 Cloudflare、
不创建/启动隧道、不安装或改 Nginx。

``cdn`` 请求形状（API body 的 ``cdn`` 字段 / CLI 的 ``--cdn``）::

    {"mode": "argo|auto|nginx|none",
     "tunnel": "default|<name>",      # 选已有隧道，默认 default
     "host": "tunnel.example.com",    # 选已有域名；argo 缺省时从隧道的真实域名取
     "fallback": "fail|skip",         # 默认 fail；skip 时节点照建但 degraded=true
     "create_tunnel": false}          # 显式请求建隧道；本版本明确 UNSUPPORTED

回执的 ``cdn`` 字段（放在节点创建结果顶层）::

    requested / mode / applied / degraded / reason /
    tunnel / node / landing / attach

**只有** Argo 隧道真的 attach 成功、landing 反代登记并 ready、节点回环成立，
才把 ``applied`` 置 true；否则 ``applied=false`` 并保留可读原因，不假成功。
"""
from __future__ import annotations

from .. import argo_attach, node_schema, tunnel
from ..util import ApiError

MODES = ("none", "auto", "nginx", "argo")
FALLBACKS = ("fail", "skip")
LOOPBACK_IP = "127.0.0.1"


def _fail(status: int, code: str, message: str, detail=None):
    raise ApiError(status, code, message, dict(detail or {}))


# --------------------------------------------------------------------- 请求解析
def parse_request(raw) -> dict:
    """校验/规范化 ``cdn``（字符串简写或 JSON 对象），不产生任何副作用。"""
    if isinstance(raw, str):
        raw = {"mode": raw}
    if not isinstance(raw, dict):
        _fail(400, "invalid_argument",
              "cdn 必须是字符串或 JSON 对象（{mode, tunnel?, host?, fallback?}）")
    mode = str(raw.get("mode") or raw.get("cdn") or raw.get("requested")
               or "").strip().lower()
    if mode == "off":
        mode = "none"
    if mode not in MODES:
        _fail(400, "invalid_argument",
              f"cdn.mode 只能是 none / auto / nginx / argo（收到 {mode!r}）",
              {"field": "cdn.mode"})
    fallback = str(raw.get("fallback") or raw.get("cdn_fallback")
                   or "fail").strip().lower()
    if fallback not in FALLBACKS:
        _fail(400, "invalid_argument",
              f"cdn.fallback 只能是 fail / skip（收到 {fallback!r}）",
              {"field": "cdn.fallback"})
    tunnel_raw = raw.get("tunnel")
    if tunnel_raw is None:
        tunnel_raw = raw.get("argo_tunnel")
    tunnel_given = str(tunnel_raw or "").strip() != ""
    try:
        tunnel_name = argo_attach.validate_tunnel_name(tunnel_raw)
    except argo_attach.AttachError as e:
        _fail(400, "invalid_argument", str(e), {"field": "cdn.tunnel"})
    host = str(raw.get("host") or raw.get("hostname") or raw.get("argo_host")
               or "").strip().lower()
    if host:
        try:
            parsed = argo_attach.parse_request({"tunnel": tunnel_name,
                                                "host": host})
        except argo_attach.AttachError as e:
            _fail(400, "invalid_argument", str(e), {"field": "cdn.host"})
        tunnel_name, host = parsed["tunnel"], parsed["host"]
    create_tunnel = bool(raw.get("create_tunnel") or raw.get("createTunnel"))
    return {"requested": mode, "mode": mode, "fallback": fallback,
            "tunnel": tunnel_name, "tunnel_given": tunnel_given,
            "host": host, "create_tunnel": create_tunnel}


def preflight_mode(plan: dict) -> None:
    """与内核/环境无关的模式拒绝：显式请求建隧道 / Nginx 编排当前未实现。"""
    if plan.get("create_tunnel"):
        _fail(409, "unsupported",
              "本版本不自动登录 Cloudflare、也不创建隧道（--create-tunnel 未实现）："
              "请先在 Argo 工作区创建并启动隧道，再用 --tunnel/--host 选择已有隧道",
              {"requested": plan.get("requested"), "create_tunnel": True})
    if plan.get("mode") == "nginx":
        _fail(409, "unsupported",
              "PCC 目前不对节点创建编排 Nginx CDN（未实现）：不会写 nginx 配置也不会 reload。"
              "请改用内核 install-preset.sh --cdn nginx（内核侧），或先手动配置好 "
              "Nginx 站点/location 后用 --cdn none 建节点",
              {"requested": plan.get("requested"), "mode": "nginx",
               "hint": "install-preset.sh --cdn nginx"})


# --------------------------------------------------------------------- 只读探测
def _tunnel_info(row: dict) -> dict:
    row = row if isinstance(row, dict) else {}
    origin = row.get("origin") if isinstance(row.get("origin"), dict) else {}
    return {"name": str(row.get("name") or ""),
            "mode": row.get("mode") or None,
            "domain": str(row.get("domain") or ""),
            "running": bool(row.get("running"))
            or str(row.get("state") or "").lower() == "running",
            "state": row.get("state") or None,
            "origin": {k: origin.get(k) for k in ("host", "port", "proto")
                       if k in origin}}


def _probe(*, tunnel_name: str = "", host: str = "",
           allow_any: bool = False) -> dict:
    """只读探测：Argo 已装 + tunnel.attach 能力 + 目标隧道 running/有域名。

    绝不调用 login/create/start；读不到就如实返回 ``ok:false``。
    """
    base = {"ok": False, "reason": "", "host": str(host or "").strip().lower(),
            "tunnel": {}}
    if not tunnel.installed():
        base["reason"] = f"Argo 未安装（{tunnel.kctl_path()} 不存在）"
        return base
    try:
        caps = tunnel.capabilities(timeout=15)
        tunnel.require("attach", caps)
    except tunnel.TunnelError as e:
        base["reason"] = str(e)
        return base
    try:
        doc = tunnel._call(["tunnels", "list"], timeout=15)
    except Exception as e:  # noqa: BLE001 —— 探测失败只说读不到
        base["reason"] = f"读取 Argo 隧道列表失败（{type(e).__name__}: {e}）"
        return base
    if not isinstance(doc, dict) or not doc.get("ok"):
        msg = ""
        if isinstance(doc, dict):
            msg = str(doc.get("message") or doc.get("code") or "")
        base["reason"] = "Argo 隧道列表读取失败" + (f"：{msg}" if msg else "")
        return base
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = [t for t in (data.get("tunnels") or []) if isinstance(t, dict)]
    want = str(tunnel_name or "").strip()
    host = base["host"]

    def running(row):
        return bool(row.get("running")) or \
            str(row.get("state") or "").lower() == "running"

    def domain(row):
        return str(row.get("domain") or "").strip().lower()

    pick = None
    if want:
        found = [t for t in items if str(t.get("name") or "") == want]
        if not found:
            base["reason"] = f"Argo 没有名为 {want} 的隧道（不会自动创建）"
            return base
        pick = found[0]
    elif allow_any:
        ready = [t for t in items if running(t) and domain(t)]
        if host:
            match = [t for t in ready if domain(t) == host]
            if match:
                pick = match[0]
            elif ready:
                base["reason"] = (f"没有域名为 {host} 的运行中隧道"
                                  f"（现有可用：{', '.join(domain(t) for t in ready)}）")
                return base
        elif ready:
            pick = ready[0]
        if pick is None:
            base["reason"] = "没有运行中且已拿到域名的 Argo 隧道"
            return base
    else:
        base["reason"] = "没有指定 Argo 隧道"
        return base

    info = _tunnel_info(pick)
    base["tunnel"] = info
    if not info["running"]:
        base["reason"] = (f"Argo 隧道 {info['name'] or want} 未在运行"
                          f"（state={info.get('state') or 'unknown'}）")
        return base
    dom = domain(pick)
    if host and dom and host != dom:
        base["reason"] = (f"隧道 {info['name']} 的当前域名是 {dom}，"
                          f"与请求的 host {host} 不一致（PCC 不改 Argo 域名）")
        return base
    if not dom:
        base["reason"] = f"Argo 隧道 {info['name']} 还没有域名（未同步）"
        return base
    base["ok"] = True
    base["host"] = dom
    return base


# --------------------------------------------------------------------- 回环参数
def enforce_loopback(project: str, doc: dict, params: dict) -> tuple[dict, dict]:
    """按内核字段表把节点摆成只监听 127.0.0.1 的回源形态。

    只改**字段表真实暴露**的字段（不编字段）；xray 的 ``tier`` 没有 loopback
    选项时直接拒绝（否则会建出监听公网的“假 Argo”节点）。mihomo/sing-box
    没有这些字段时返回 ``ok=None``（沿用既有 attach 约束），不谎称已回环。
    """
    idx = node_schema.field_index(doc if isinstance(doc, dict) else {})
    out = dict(params or {})
    fields: list[str] = []
    adjustments: list[str] = []
    known = False

    if "tier" in idx:
        values = [str(v) for v in ((idx["tier"].get("values") or []))]
        if "loopback" in values:
            old = out.get("tier")
            if old != "loopback":
                out["tier"] = "loopback"
                adjustments.append(
                    f"tier={old if old not in (None, '') else '默认'} → loopback")
            fields.append("tier=loopback")
            known = True
        elif project == "xray":
            _fail(409, "argo_ineligible",
                  "内核字段表的 tier 没有 loopback 选项"
                  f"（{values or '空'}）：无法保证节点只监听 127.0.0.1，"
                  "拒绝按 Argo 回源创建",
                  {"eligible": False, "project": project,
                   "reason": "tier 没有 loopback 选项"})

    if "access_mode" in idx:
        values = [str(v) for v in ((idx["access_mode"].get("values") or []))]
        if "cdn-nginx" in values:
            old = out.get("access_mode")
            if old != "cdn-nginx":
                out["access_mode"] = "cdn-nginx"
                adjustments.append(
                    f"access_mode={old if old not in (None, '') else '默认'}"
                    " → cdn-nginx（监听 127.0.0.1）")
            fields.append("access_mode=cdn-nginx")
            known = True
        elif "direct" in values and "listen_addr" in idx:
            old = out.get("access_mode")
            if old != "direct":
                out["access_mode"] = "direct"
                adjustments.append(
                    f"access_mode={old if old not in (None, '') else '默认'}"
                    " → direct（回环由 listen_addr 控制）")
            fields.append("access_mode=direct")
            known = True

    if "listen_addr" in idx:
        old = out.get("listen_addr")
        if str(old or "") != LOOPBACK_IP:
            out["listen_addr"] = LOOPBACK_IP
            adjustments.append("listen_addr=127.0.0.1")
        fields.append("listen_addr=127.0.0.1")
        known = True

    info = {"ok": known if known else None,
            "fields": fields, "adjustments": adjustments,
            "source": "node schema 字段表" if known else
                      "字段表未暴露监听/接入档位，沿用既有 attach 约束"}
    if not known:
        info["note"] = ("当前内核字段表没有 tier/access_mode/listen_addr "
                        "可用回环字段；不改参数，按既有 Argo attach 约束执行")
    return out, info


# --------------------------------------------------------------------- 编排
def prepare(doc: dict, project: str, proto: str, params: dict,
            plan: dict) -> tuple[dict, dict]:
    """在建节点之前完成：模式拒绝 / auto 探测 / 回环参数 / 资格判断。

    返回 ``(新 params, 新 plan)``。任何“CDN 不可用且没有 fallback skip”
    都在这里拒绝（不留下半成品节点）；``skip`` 时节点照建但标记 degraded。
    """
    preflight_mode(plan)
    out = dict(plan)
    params = dict(params or {})
    if not isinstance(doc, dict) or not doc.get("supported"):
        reason = (str((doc or {}).get("reason") or "").strip()
                  or "内核没有提供该协议的字段表")
        _fail(409, "unsupported",
              f"{project}/{proto} 不支持按字段表创建：{reason}",
              {"project": project, "proto": proto, "reason": reason})

    mode = out["mode"]
    if mode == "none":
        out.update({"mode": "none", "applied": False, "degraded": False,
                    "reason": "直连（未启用 CDN）"})
        return params, out

    if mode == "auto":
        probe = _probe(
            tunnel_name=(out.get("tunnel") if out.get("tunnel_given") else ""),
            host=out.get("host") or "", allow_any=True)
        if not probe["ok"]:
            return _not_ready(out, params, f"auto 只读探测：{probe['reason']}",
                              project, proto, doc)
        out["mode"] = "argo"
        out["resolved_from"] = "auto"
        out["tunnel"] = probe["tunnel"].get("name") or out.get("tunnel") or "default"
        out["host"] = probe["host"]
        out["tunnel_info"] = probe["tunnel"]

    # 回环参数与资格判断只依赖内核字段表/本次参数 —— 先判，不合格就不碰 Argo。
    params, loopback = enforce_loopback(project, doc, params)
    out["loopback"] = loopback
    expected = argo_attach.expected(doc, params)
    verdict = argo_attach.judge(project, proto, **expected)
    if not verdict["eligible"]:
        _fail(409, "argo_ineligible",
              f"这个组合不能挂 Argo：{verdict['reason']}",
              {"eligible": False, "reason": verdict["reason"],
               "project": project, "proto": proto,
               "transport": verdict["transport"],
               "security": verdict["security"],
               "requested": out.get("requested")})
    out["expected"] = expected
    out["verdict"] = verdict

    # 显式 argo：资格通过后才做只读探测（auto 已经在上面探测过）。
    if "tunnel_info" not in out:
        probe = _probe(tunnel_name=out.get("tunnel") or "default",
                       host=out.get("host") or "")
        if not probe["ok"]:
            return _not_ready(out, params, f"Argo 隧道未就绪：{probe['reason']}",
                              project, proto, doc)
        out["host"] = probe["host"]
        out["tunnel_info"] = probe["tunnel"]

    out["attach_req"] = {"tunnel": out["tunnel"], "host": out["host"]}
    out.update({"applied": False, "degraded": False, "reason": ""})
    return params, out


def _not_ready(plan: dict, params: dict, reason: str, project: str,
               proto: str, doc: dict) -> tuple[dict, dict]:
    out = dict(plan)
    if out.get("fallback") == "skip":
        out["mode"] = "none"
        out["degraded"] = True
        out["applied"] = False
        out["failed_mode"] = out.get("requested")
        out["reason"] = (f"{reason}；按 --cdn-fallback skip 继续创建节点"
                         "（CDN 未生效，节点不是公网入口）")
        # 显式 argo：params 在探测前已按回源形态调整；auto 未就绪则按直连原样建。
        return params, out
    detail = {"requested": out.get("requested"), "mode": out.get("mode"),
              "fallback": out.get("fallback"), "applied": False,
              "reason": reason}
    _fail(409, "cdn_unavailable",
          f"CDN 未就绪：{reason}（未加 --cdn-fallback skip，拒绝创建节点）",
          {"cdn": detail, "reason": reason})


# --------------------------------------------------------------------- 回执
def receipt(plan: dict, res: dict, *, project: str, proto: str) -> dict:
    """把建节点 + attach + landing 的真实结果收敛成统一的 ``cdn`` 回执。"""
    res = res if isinstance(res, dict) else {}
    argo = res.get("argo") if isinstance(res.get("argo"), dict) else {}
    landing = argo.get("landing") if isinstance(argo.get("landing"), dict) else {}
    mode = str(plan.get("mode") or "none")
    requested = str(plan.get("requested") or mode)
    loop = plan.get("loopback") if isinstance(plan.get("loopback"), dict) else {}
    loop_ok = loop.get("ok")

    applied = bool(mode == "argo" and argo.get("ok")
                   and landing.get("ok") and loop_ok is not False)
    if mode == "argo":
        degraded = not applied
        if applied:
            reason = ""
        elif argo.get("ok") is not True:
            reason = str(argo.get("reason") or "Argo 隧道 attach 失败")
        elif not landing.get("ok"):
            reason = str(landing.get("reason") or "landing 反代未登记/未就绪")
        elif loop_ok is False:
            reason = "节点实际监听不是回环地址"
        else:
            reason = "CDN 未生效"
    else:
        degraded = bool(plan.get("degraded"))
        reason = str(plan.get("reason") or
                     ("直连（未启用 CDN）" if requested == "none" else
                      "CDN 未生效"))

    info = plan.get("tunnel_info") if isinstance(plan.get("tunnel_info"), dict) else {}
    host = str(plan.get("host") or info.get("domain") or "")
    tname = str(plan.get("tunnel")
                or (info.get("name") if info else "") or "")
    tunnel_block = {
        "name": tname,
        "mode": info.get("mode"),
        "domain": host,
        "running": info.get("running"),
        "state": info.get("state"),
    }
    if info.get("origin"):
        tunnel_block["origin"] = info.get("origin")
    node_block = {"project": project, "key": str(res.get("node") or ""),
                  "loopback": loop_ok, "port": res.get("port")}
    if loop.get("fields"):
        node_block["loopback_fields"] = list(loop.get("fields"))
    if loop.get("adjustments"):
        node_block["adjustments"] = list(loop.get("adjustments"))
    landing_block = {
        "registered": bool(landing.get("registered")),
        "ready": bool(landing.get("ok")),
        "port": landing.get("landing_port"),
        "path_sha256": str(landing.get("path_sha256") or ""),
        "reason": str(landing.get("reason") or ""),
    }
    attach_block = {
        "ok": bool(argo.get("ok")),
        "attached": bool(argo.get("ok")),
        "host": str(argo.get("host") or ""),
        "reason": str(argo.get("reason") or ""),
    }
    return {"requested": requested, "mode": mode, "applied": applied,
            "degraded": degraded, "reason": reason,
            "tunnel": tunnel_block, "node": node_block,
            "landing": landing_block, "attach": attach_block}


__all__ = ["MODES", "FALLBACKS", "parse_request", "preflight_mode",
           "prepare", "receipt", "enforce_loopback"]
