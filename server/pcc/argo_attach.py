"""创建节点时「顺便挂 Argo」：协议资格（硬判据）+ 一次 attach 编排。

用户口径（原话要点）：
  * Argo **不进**「一键全协议」：只有勾上这一项（创建节点表单里的可选项）才挂；
  * 对人是**无感**的：不出现"已弃用 / 不推荐"这类话，能挂就挂，挂不上就**如实说原因**；
  * 走 Argo/CDN 的必须是**能过 HTTP 的传输**（ws / xhttp / httpupgrade）；
    Reality、UDP 的 hysteria2/tuic 物理上过不了 CDN —— 硬判据，后端校验；
  * VLESS 的 ENC（xray 的 ML-KEM 会话加密）**可以挂**：ENC 是协议**内层**加密，
    与"外层 TLS 由谁终结"无关（内核预置 ⑤ 就是 XHTTP+TLS+ECH+ML-KEM 的 CDN 档，
    R6 D 线在 RN 真机验过：建得出来、`decryption` 真落地、整树 `config validate` 通过）。
    它是**加密选项**，不是直连限制。

本模块只做两件事，边界很窄：
  1. `judge()` —— **纯函数**，不碰系统：按白名单判资格 + 给人能看懂的原因；
  2. `attach_node()` / `attach_result()` —— 调 `tunnel.attach()`（PCC 侧唯一与
     argo 对话的实现），把失败**收成回执**（`{ok, host, reason}`），
     绝不让"挂不上"反噬"节点已创建"这个事实。

白名单（按现有内核能力，见 `handoff/kernel-adapters/` 与 argo 的
`docs/PCC-INTEGRATION.md` §5），以方向为纲：

  ===========  =====================================  =========================
  内核          能挂 Argo 的协议                        能挂 Argo 的传输（能过 HTTP）
  ===========  =====================================  =========================
  xray         vless / vmess / trojan                 ws / httpupgrade / xhttp
  mihomo       vless / trojan                         ws（CDN 档）
  sing-box     vless / vmess / trojan                 ws
  hysteria2    ——（UDP/QUIC，全部不合格）              ——
  ===========  =====================================  =========================

另外两条硬约束：`security=reality` 不合格；传输必须是上面那几种（裸 TCP / UDP 一律不合格）。
**ENC 本身的判据只有一条**：ENC 与 `fallbacks`（回落）在内核里**硬互斥**
（`xray--core/kctl.sh`：`"fallbacks" can not be used together with "decryption"`），
所以"ENC + 回落"的节点仍然不合格 —— 理由用的是这条互斥，不是"ENC 不能过 CDN"。
"""
from __future__ import annotations

import re

from . import node_schema, tunnel

#: 每个内核**允许**挂 Argo 的协议（小写、规范化后）与传输。
#: 传输只收"能过 HTTP"的：ws / httpupgrade / xhttp（mihomo、sing-box 只收 ws）。
WHITELIST: dict[str, dict[str, tuple[str, ...]]] = {
    "xray": {"protocols": ("vless", "vmess", "trojan"),
             "transports": ("ws", "httpupgrade", "xhttp")},
    "mihomo": {"protocols": ("vless", "trojan"),
               "transports": ("ws",)},
    "sing-box": {"protocols": ("vless", "vmess", "trojan"),
                 "transports": ("ws",)},
    "hysteria2": {"protocols": (), "transports": ()},
}

#: CDN 下 TLS 由 Cloudflare 提供：节点自己的安全层只允许这两档（外加"未声明"）。
#: `reality` 是直连特性，单列出来给一条更好的原因。
ALLOWED_SECURITY = ("", "none", "tls")
REALITY_SECURITY = ("reality",)

#: 安全层的别名：sing-box 用 `cert=self|real` 表示"自签 TLS / 真证书 TLS"，
#: 语义都是 TLS（不是"没有加密"），所以先归一再按白名单判。
SECURITY_ALIASES = {"self": "tls", "real": "tls", "tls-ech": "tls"}

#: 传输的别名（内核的协议 id 有的把传输写在里面：`vless-ws` / `trojan-xhttp`）
TRANSPORT_ALIASES = {
    "ws": "ws", "websocket": "ws",
    "xhttp": "xhttp", "splithttp": "xhttp",
    "httpupgrade": "httpupgrade",
    "grpc": "grpc",
    "http": "http", "h2": "http", "http2": "http",
    "raw": "raw", "tcp": "raw", "vision": "raw",
    "hysteria": "udp", "hysteria2": "udp", "tuic": "udp",
    "quic": "udp", "mkcp": "udp", "kcp": "udp", "udp": "udp",
}

#: mihomo 的 CDN 档协议 id 形如 `cdn-v-ws` / `cdn-t-ws`（v=vless, t=trojan）：
#: 这些缩写只用于从协议 id 里认出协议本体，不对别的内核生效。
MIHOMO_PROTO_ALIASES = {"v": "vless", "vl": "vless", "t": "trojan", "tr": "trojan"}

#: 协议 id 里带这些字样就是 VLESS Encryption（ENC）：它是 vless 的一种档位写法
#: （`vlessenc` / `vless-enc`），不是另一个协议 —— 认出来按 vless 判。
ENC_PROTO_HINTS = ("vlessenc", "vlessecn", "vless-enc", "vless_enc")

#: `enh` / `decryption` 里出现这些字样 = 带 ENC（xray 预置第 6 列：`mlkem,mldsa65`）。
#: **只用来"认出来"，不用来拒绝**：ENC 现在可以挂 Argo（见模块头）。
ENC_ENH_HINTS = ("mlkem", "decryption")

#: 隧道名：与 argo 的 `tunnel_name_valid()` 同一口径（字母数字 `_` `-`，≤32）
_TUNNEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

#: 域名：与 argo 的 `domain_valid()` 同一口径（只填主机名，不带 scheme/端口）
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}$")


class AttachError(Exception):
    """`attach_argo` 这个请求字段本身不合法（还没到内核、也没到 argo）。"""

    status = 400
    code = "invalid_argument"

    def __init__(self, message: str, *, field: str = ""):
        super().__init__(message)
        self.field = field


# --------------------------------------------------------------------------- 小工具
def _text(value) -> str:
    """把字段值拍平成可比较的字符串（list / None / bool 都兜住）。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ",".join(_text(v) for v in value if _text(v))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _blank(value) -> bool:
    return _text(value) == ""


def _lower(value) -> str:
    return _text(value).lower()


def _transport(name) -> str:
    """传输名规范化：`WebSocket` → ws，`tcp` → raw，`tuic` → udp（保留原样给原因用）。"""
    raw = _lower(name)
    return TRANSPORT_ALIASES.get(raw, raw)


def _split_proto(project: str, proto) -> tuple[str, str]:
    """协议 id → (协议本体, 内嵌的传输)。

    有的内核把传输写进协议 id（`vless-ws` / `trojan-xhttp`），有的只给协议
    （xray 的 `vless` + 派生 transport）。这里只做"认得出来就认"，认不出就不猜。
    """
    raw = _lower(proto)
    tokens = [t for t in re.split(r"[-_/ ]+", raw) if t]
    if not tokens:
        return "", ""
    base = tokens[0]
    suffix = ""
    for t in tokens[1:]:
        t2 = _transport(t)
        if t2 in ("ws", "xhttp", "httpupgrade", "grpc", "http", "raw", "udp"):
            suffix = t2
            break
    allowed = WHITELIST.get(project, {}).get("protocols") or ()
    if base not in allowed and "vless" in allowed and any(h in raw for h in ENC_PROTO_HINTS):
        # `vlessenc` / `vlessecn`：ENC 是 vless 的档位写法，协议本体还是 vless
        base = "vless"
    if base not in allowed and project == "mihomo":
        # mihomo 的 CDN 档：`cdn-v-ws` / `cdn-t-ws`
        for t in tokens[1:]:
            cand = MIHOMO_PROTO_ALIASES.get(t, t)
            if cand in allowed:
                base = cand
                break
    return base, suffix


def _preset_of(schema, params) -> dict:
    """本次会生效的预置（没选就取字段默认值），返回预置的 params 子集。"""
    if not isinstance(schema, dict):
        return {}
    presets = [p for p in (schema.get("presets") or []) if isinstance(p, dict)]
    if not presets:
        return {}
    idx = node_schema.field_index(schema)
    want = _lower((params or {}).get("preset"))
    if not want:
        want = _lower((idx.get("preset") or {}).get("default"))
    if not want:
        return {}
    for p in presets:
        if _lower(p.get("id")) == want:
            body = p.get("params")
            return dict(body) if isinstance(body, dict) else {}
    return {}


def _find_enh(res: dict) -> str:
    """从创建回执里取 `enh`：顶层没有就看 `effective`（xray 放这里）。"""
    for name in ("enh", "enc", "enhance"):
        if not _blank(res.get(name)):
            return _text(res.get(name))
    eff = res.get("effective")
    if isinstance(eff, dict):
        for name in ("enh", "enc", "enhance"):
            if not _blank(eff.get(name)):
                return _text(eff.get(name))
    return ""


def _fallback_present(value) -> str:
    """回落字段是否真的配了内容。

    xray 的创建回执里 `fallbacks` 是一个统计对象
    `{"source":null,"requested":0,"applied":0,"entries":[]}`，`effective.fallbacks`
    是数字 0；它们都表示"没配回落"，不能因为对象非空就判成有回落
    （2026-12-15 RN 真机：ENC 预置 5 建好后 attach 被误判 ENC+回落）。
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return "" if value == 0 else str(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple, set)):
        parts = [_fallback_present(v) for v in value]
        return ",".join(p for p in parts if p)
    if isinstance(value, dict):
        if "entries" in value or "requested" in value or "applied" in value:
            parts = []
            for k in ("entries", "requested", "applied"):
                got = _fallback_present(value.get(k))
                if got:
                    parts.append(got)
            return ",".join(parts)
        for k in ("dest", "dest_port", "path", "name", "alpn", "server_names"):
            got = _fallback_present(value.get(k))
            if got:
                return got
        return ""
    return _text(value)


def _find_fallbacks(res: dict, params: dict | None) -> str:
    """从创建回执 / 本次参数里取"配了回落没有"。

    xray 有两条通道，语义等价：`fallbacks`（数组）与 `fallback_dest`（单条老字段，
    等价于数组末尾一条 `{dest, xver:0}`）。任何一条真有内容才算"配了回落"——
    ENC 与它互斥；但创建回执里的空统计对象 / 0 必须视为"没有"。
    """
    for src in (res, res.get("effective"), params or {}):
        if not isinstance(src, dict):
            continue
        for name in ("fallbacks", "fallback_dest", "fallback_port"):
            got = _fallback_present(src.get(name))
            if got:
                return got
    return ""


def _find_decryption(res: dict, params: dict | None) -> str:
    for src in (res, res.get("effective"), params or {}):
        if isinstance(src, dict) and not _blank(src.get("decryption")):
            return _text(src.get("decryption"))
    return ""


# --------------------------------------------------------------------------- 资格
def judge(project: str, proto, *, transport="", security="", enh="",
          decryption="", fallbacks="") -> dict:
    """协议资格（**纯函数**）：白名单命中就 eligible=True，否则给一条原因。

    `enh` / `decryption` 里带 ENC（ML-KEM）**不再是拒绝理由**；唯一相关的硬约束是
    ENC 与 `fallbacks`（回落）在内核里互斥 —— 两个都填就仍判不合格，理由写这条互斥。

    返回（无论合格与否都是这个形状，调用方不用分支取字段）::

        {"eligible": bool, "project": str, "protocol": str,
         "transport": str, "security": str, "enc": bool, "fallbacks": bool,
         "reason": str}
    """
    project = _lower(project)
    raw_proto = _lower(proto)
    base, embedded = _split_proto(project, raw_proto)
    transport = _transport(transport) or embedded
    security = _lower(security)
    security = SECURITY_ALIASES.get(security, security)
    meta = {
        "eligible": False, "project": project, "protocol": base or raw_proto,
        "transport": transport, "security": security,
        "enc": False, "fallbacks": False, "reason": "",
    }

    def no(reason: str) -> dict:
        meta["reason"] = reason
        return meta

    # ENC / 回落先算出来（两个标记本身不是拒绝理由，只有"同时出现"才是）
    enh_text = _lower(enh)
    dec_text = _lower(decryption)
    enc_on = bool(any(h in enh_text for h in ENC_ENH_HINTS) or dec_text
                  or any(h in raw_proto for h in ENC_PROTO_HINTS))
    fb_on = not _blank(fallbacks)
    meta["enc"] = enc_on
    meta["fallbacks"] = fb_on

    spec = WHITELIST.get(project)
    if spec is None:
        return no(f"「{project or '未知内核'}」不是能挂 Argo 的内核："
                  f"只有 xray / mihomo / sing-box 的 HTTP 传输能过 CDN")
    if project == "hysteria2":
        return no("Hysteria2 走 UDP/QUIC：Cloudflare 的 CDN 不转发 UDP，"
                  "挂不到 Argo（只能直连服务器的 IP:端口）")

    transports = spec["transports"]
    protocols = spec["protocols"]
    show = " / ".join(transports)

    if base not in protocols:
        return no(f"「{raw_proto or '（空）'}」不能挂 Argo：CDN 只承载 HTTP 语义的流量，"
                  f"{project} 这边能挂的是 {' / '.join(protocols)} + {show}")
    if not transport:
        return no(f"没有确定传输层，判断不了能不能过 HTTP：能挂 Argo 的是 {show}"
                  f"（裸 TCP / UDP 都不行）")

    if transport not in transports:
        if transport == "udp":
            return no(f"传输层走 UDP/QUIC：Cloudflare 的 CDN 不转发 UDP，挂不了 Argo")
        if transport == "raw":
            return no("传输层是裸 TCP：CDN 不代理裸 TCP，挂上 Argo 也连不通"
                      f"（要过 CDN 请选 {show}）")
        if transport == "grpc":
            return no(f"传输层 grpc 不在当前内核的 CDN 白名单里（能过 Argo 的是 {show}）")
        if transport == "http":
            return no(f"传输层 http/h2 不在当前内核的 CDN 白名单里（能过 Argo 的是 {show}）")
        return no(f"传输层 {transport} 不是能过 HTTP 的传输（能过 CDN 的是 {show}）")

    if security in REALITY_SECURITY:
        return no("安全层是 Reality（直连特性，靠自己跟目标站握手伪装）：走 Cloudflare 时 "
                  "TLS 由 CDN 提供，Reality 用不上，挂上 Argo 也连不通")
    if security not in ALLOWED_SECURITY:
        return no(f"安全层 {security} 不适合经 CDN（能挂 Argo 的只有 tls / none）")

    if enc_on and fb_on:
        # 内核原文：`"fallbacks" can not be used together with "decryption"`
        # —— 两样一起填，回落**不会**写进配置（只回 warnings），所以不许挂。
        return no("这个节点同时带 ENC（ML-KEM 会话加密）和回落：内核里 fallbacks 与 "
                  "decryption 硬互斥（两样一起填，回落不会写进配置 —— 看起来配了其实没配），"
                  "所以这种组合不挂 Argo；要么关掉 ENC，要么去掉回落")

    meta["eligible"] = True
    return meta


def expected(schema, params) -> dict:
    """从内核字段表 + 本次参数推出「将要生效的」transport / security / enh。

    内核是唯一真源：xray 的 transport/security/enh 是 `derived`（由预置决定），
    所以顺序是 **显式参数 > 选中的预置 params > 字段默认值**；sing-box 用
    `cert: reality|self|real` 表达安全层，这里按同一语义读出来。
    PCC 不另存一份白名单数据，只做"把内核自己说的值拿出来"。
    """
    params = params or {}
    idx = node_schema.field_index(schema) if isinstance(schema, dict) else {}
    preset = _preset_of(schema, params)
    out: dict[str, str] = {}

    for name in ("transport", "security", "enh", "decryption"):
        if not _blank(params.get(name)):
            out[name] = _text(params[name])

    for name in ("transport", "security", "enh"):
        if name not in out and not _blank(preset.get(name)):
            out[name] = _text(preset[name])

    # 字段默认值只在**没有预置表**时兜底：有预置的内核里，派生字段的 default
    # 属于**默认预置那一档**（xray 的 enh 默认是预置 ① 的 `mlkem,mldsa65`）。
    # 选了别的档还拿它兜底，会把 ws 档误判成"带 ENC"——2026-12-14 用真机字段表
    # 实测踩到过（预置 ⑦ ws 被算成 enc=true）。
    derived_only = bool([p for p in (schema.get("presets") or []) if isinstance(p, dict)])
    for name in ("transport", "security", "enh"):
        if name in out:
            continue
        field = idx.get(name) or {}
        if derived_only and field.get("derived"):
            continue
        default = field.get("default")
        if not _blank(default):
            out[name] = _text(default)

    # mihomo：ENC 是布尔字段 `enc`（不是 enh/decryption 字符串）。把它映射成
    # enh=mlkem，后续 judge/选项才能看到"带 ENC"；不打开时仍按普通档判。
    if not out.get("enh"):
        enc_field = idx.get("enc") or {}
        if enc_field.get("type") == "bool":
            for src in (params, preset):
                if isinstance(src, dict) and src.get("enc") in (True, "true", "1", 1):
                    out["enh"] = "mlkem"
                    break

    # sing-box：`cert=reality` 就是 Reality 安全层（字段名不同，语义相同）
    if "security" not in out:
        field = idx.get("cert") or {}
        values = [_lower(v) for v in (field.get("values") or [])]
        if field.get("type") == "enum" and "reality" in values:
            for src in (params, preset):
                if isinstance(src, dict) and not _blank(src.get("cert")):
                    out["security"] = _text(src["cert"])
                    break
            if "security" not in out and not _blank(field.get("default")):
                out["security"] = _text(field["default"])

    # 回落：显式参数 > 选中的预置 > 字段默认值（xray 的 fallbacks 是数组，
    # fallback_dest / fallback_port 是老的单条写法 —— 语义等价，都算"配了回落"）
    for src in (params, preset):
        if isinstance(src, dict):
            for name in ("fallbacks", "fallback_dest", "fallback_port"):
                if not _blank(src.get(name)):
                    out["fallbacks"] = _text(src[name])
                    break
        if "fallbacks" in out:
            break
    if "fallbacks" not in out:
        for name in ("fallbacks", "fallback_dest", "fallback_port"):
            default = (idx.get(name) or {}).get("default")
            if not _blank(default):
                out["fallbacks"] = _text(default)
                break

    for name in ("transport", "security", "enh", "decryption"):
        out.setdefault(name, "")
    out.setdefault("fallbacks", "")
    return out


# --------------------------------------------------------------------------- 请求
def validate_tunnel_name(value) -> str:
    """隧道名规范化/校验（与 argo 的 ``tunnel_name_valid()`` 同一口径）。"""
    tunnel_name = _text(value) or "default"
    if not _TUNNEL_RE.match(tunnel_name):
        raise AttachError(f"隧道名不合法：{tunnel_name!r}"
                          f"（字母数字与 _ -，最多 32 个字符）", field="tunnel")
    return tunnel_name


def parse_request(raw) -> dict:
    """校验 `attach_argo`（`{tunnel?: str, host: str}`），返回规范化的一份。

    不合法就抛 `AttachError`（API 层翻成 400 invalid_argument）——这是**参数错**，
    不是"挂不上"，所以不能像 attach 失败那样吞掉。
    """
    if not isinstance(raw, dict):
        raise AttachError("attach_argo 必须是 JSON 对象：{tunnel?, host}", field="attach_argo")
    tunnel_name = validate_tunnel_name(raw.get("tunnel"))
    host = _text(raw.get("host"))
    if not host:
        raise AttachError("勾了「创建后挂到 Argo 隧道」就要填域名（host）", field="host")
    if not _HOST_RE.match(host):
        raise AttachError(f"域名不合法：{host!r}（只填主机名，例如 tunnel.example.com，"
                          f"不要带 http:// 或端口）", field="host")
    return {"tunnel": tunnel_name, "host": host}


# --------------------------------------------------------------------------- 挂载
def attach_node(*, node: str, project: str, tunnel_name: str = "",
                host: str = "", timeout: float | None = None) -> dict:
    """调一次 argo 的 `tunnel attach`，把结果收成回执 `{ok, host, reason?}`。

    **任何**失败（argo 没装 / 没声明能力 / 内核回写失败 / 域名对不上）都只写进
    `reason`，不抛给调用方：创建本身已经成功，挂载是可选的附加动作。
    """
    want = _text(host)
    name = _text(tunnel_name) or "default"
    if not _text(node):
        return {"ok": False, "host": want,
                "reason": "内核回执里没有节点名，没法告诉 Argo 挂哪个节点"}
    try:
        res = tunnel.attach(node=_text(node), project=_text(project),
                            tunnel_name=name, host=want, timeout=timeout)
    except tunnel.TunnelError as e:
        return {"ok": False, "host": want, "reason": str(e)}
    except Exception as e:  # noqa: BLE001 —— 附加动作绝不让创建看起来失败
        return {"ok": False, "host": want,
                "reason": f"调用 Argo 时出错（{type(e).__name__}: {e}）"}

    actual = _text(res.get("host")) or _text(res.get("server"))
    out = {"ok": bool(res.get("ok")), "host": actual or want}
    if not out["ok"]:
        out["reason"] = (_text(res.get("message"))
                         or _text(res.get("code")) or "Argo 没有说原因")
        return out
    if want and actual and want != actual:
        # 节点确实改指了 Argo 当前域名，但不是用户填的那个 —— 不说"挂好了"
        out["ok"] = False
        out["reason"] = (f"节点已改指 Argo 当前域名 {actual}，与填写的 {want} 不一致；"
                         f"要用 {want} 得先在 Argo 里把隧道域名换成它")
    return out


def attach_result(create_res: dict, *, project: str, proto: str,
                  tunnel_name: str = "", host: str = "",
                  expected_values: dict | None = None,
                  params: dict | None = None) -> dict:
    """创建成功后再判一次（用**回执里真实生效的**值），合格才真去挂。"""
    res = create_res if isinstance(create_res, dict) else {}
    exp = expected_values or {}
    transport = _text(res.get("transport")) or _text(exp.get("transport"))
    security = _text(res.get("security")) or _text(exp.get("security"))
    enh = _find_enh(res) or _text(exp.get("enh"))
    decryption = _find_decryption(res, params) or _text(exp.get("decryption"))
    fallbacks = _find_fallbacks(res, params) or _text(exp.get("fallbacks"))

    verdict = judge(project, res.get("protocol") or proto,
                    transport=transport, security=security,
                    enh=enh, decryption=decryption, fallbacks=fallbacks)
    if not verdict["eligible"]:
        return {"ok": False, "host": _text(host),
                "reason": f"节点已经建好，但它的配置不能挂 Argo：{verdict['reason']}"}
    return attach_node(node=_text(res.get("node")), project=project,
                       tunnel_name=tunnel_name, host=host)


__all__ = [
    "ALLOWED_SECURITY", "AttachError", "ENC_ENH_HINTS", "ENC_PROTO_HINTS",
    "TRANSPORT_ALIASES", "WHITELIST", "attach_node", "attach_result", "expected",
    "judge", "parse_request",
]
