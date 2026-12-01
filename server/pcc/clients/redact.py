"""配置文件脱敏 + 结构化摘要（只读，纯 stdlib）。

两条硬约束：
  * 列表接口永远不返回完整密钥；配置预览默认也脱敏，
    只有管理员显式 `reveal=1` 才返回原文（见 api_clients）。
  * 摘要只统计「可数的事实」（监听、出站数、规则数），不做任何推断补值。
"""
from __future__ import annotations

import json
import re

# 需要整值脱敏的键（归一化后：小写、去掉引号、- 和空格转 _）
SECRET_KEYS = {
    "uuid", "password", "passwd", "pwd", "passphrase", "psk",
    "secret", "token", "auth", "auth_str", "authstr",
    "private_key", "privatekey", "key_password",
    "obfs_password", "obfspassword", "share_token", "lan_token", "sub_token",
    "api_key", "apikey", "client_secret", "subscription_token",
    "short_id_key", "certificate_private_key",
}

# 「看起来是密钥」的键名片段（保守起见只匹配明确含密钥语义的）
SECRET_KEY_HINTS = ("private_key", "privatekey", "password", "passwd",
                    "secret", "token", "_auth", "obfs")

_PEM_RE = re.compile(
    r"-----BEGIN [A-Za-z0-9 ]*PRIVATE KEY-----.*?-----END [A-Za-z0-9 ]*PRIVATE KEY-----",
    re.S)
_YAML_LINE_RE = re.compile(r'^(\s*)([A-Za-z0-9_.\-]+)(\s*[:=]\s*)(.*)$')
_JSON_PAIR_RE = re.compile(
    '("([A-Za-z0-9_.\\-]+)"\\s*:\\s*)("'
    '(?:[^"\\\\]|\\\\.)*"|[^,}\\]\\s][^,}\\]]*)')
_URL_TOKEN_RE = re.compile(r'(https?://[^\s"\'<>]+?/)([A-Za-z0-9_\-]{16,})')
# VLESS/VMess 的凭据在 xray 配置里是 users[].id（键名不叫 uuid），只能按值形态识别
_UUID_RE = re.compile(
    r"(?<![0-9a-fA-F-])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9a-fA-F-])")

REDACTED = "<redacted>"


def normalize_key(key: str) -> str:
    k = (key or "").strip().strip('"\'').lower()
    return re.sub(r"[\s\-]+", "_", k)


def is_secret_key(key: str) -> bool:
    k = normalize_key(key)
    if k in SECRET_KEYS:
        return True
    return any(h in k for h in SECRET_KEY_HINTS)


def redact_text(text: str) -> dict:
    """脱敏：返回 {text, count, keys}。JSON 单行 / 多行、YAML 都能覆盖。

    三类规则：
      1. PEM 私钥整段替换；
      2. 任意位置的 ``"key": value``（JSON）与行首 ``key: value``（YAML），
         key 命中密钥名单就整值替换；
      3. URL 路径里的长 token 段（订阅/分享链接）替换成 ****。
    行数保持不变（前端按行高亮不会错位）。
    """
    if not text:
        return {"text": "", "count": 0, "keys": []}
    keys: list[str] = []
    count = 0

    def _hit(key: str) -> None:
        k = normalize_key(key)
        if k not in keys:
            keys.append(k)

    def _pem(m):
        nonlocal count
        count += 1
        _hit("private_key")
        return "-----BEGIN PRIVATE KEY-----\n" + REDACTED + "\n-----END PRIVATE KEY-----"

    body = _PEM_RE.sub(_pem, text)

    def _json_pair(m):
        """只处理单行内的 "key": value（JSON 里最常见的形态）。"""
        nonlocal count
        key = m.group(2)
        if not is_secret_key(key):
            return m.group(0)
        value = m.group(3).strip()
        if not value or value in ("{}", "[]", "null", '""'):
            return m.group(0)
        count += 1
        _hit(key)
        return f'{m.group(1)}"{REDACTED}"'

    out_lines = []
    for line in body.splitlines():
        # 1) JSON 形态的 "key": value（同一行可能有多个键）
        replaced = _JSON_PAIR_RE.sub(_json_pair, line)
        if replaced != line:
            line = replaced
        else:
            # 2) YAML 行形态的 key: value（整行就一个键，命中就整值替换）
            m = _YAML_LINE_RE.match(line)
            if m and is_secret_key(m.group(2)):
                value = m.group(4).strip()
                if value and value not in ("{}", "[]", "null", '""'):
                    count += 1
                    _hit(m.group(2))
                    quote = '"' if value.startswith('"') else (
                        "'" if value.startswith("'") else "")
                    line = (f"{m.group(1)}{m.group(2)}{m.group(3)}"
                            f"{quote}{REDACTED}{quote}")
                    out_lines.append(line)
                    continue
        # 3) 值形态像 UUID 的凭据（xray 的 users[].id 就长这样）
        line, n = _UUID_RE.subn(REDACTED, line)
        if n:
            count += n
            _hit("uuid")
        # 4) URL 路径里的长 token（订阅/分享链接）
        line, n = _URL_TOKEN_RE.subn(r"\1****", line)
        if n:
            count += n
            _hit("url_token")
        out_lines.append(line)
    out_text = "\n".join(out_lines)
    if text.endswith("\n"):
        out_text += "\n"
    return {"text": out_text, "count": count, "keys": keys}


# --------------------------------------------------------------------------- 摘要
def summarize_config(kind: str, texts: dict[str, str]) -> dict:
    """按项目类型给出结构化摘要（监听 / 出站 / 规则），读不出来就留空。"""
    if kind == "xray-json":
        return _summary_xray(texts)
    if kind == "singbox-json":
        return _summary_singbox(texts)
    if kind == "mihomo-yaml":
        return _summary_mihomo(texts)
    if kind == "hysteria-yaml":
        return _summary_hysteria(texts)
    return {"kind": kind, "listeners": [], "notes": ["无对应解析器"]}


def _summary_xray(texts: dict[str, str]) -> dict:
    notes: list[str] = []
    listeners: list[dict] = []
    outbounds = 0
    rules = 0
    doc = None
    for path, text in texts.items():
        parsed = None
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if not isinstance(parsed, dict):
            continue
        if parsed.get("inbounds") or parsed.get("outbounds"):
            doc = parsed
            notes.append(f"主配置: {path}")
            break
    if doc is None:
        return {"kind": "xray-json", "listeners": [], "outbound_count": 0,
                "rules_count": 0, "notes": ["配置不是合法 JSON 或为空"]}
    for ib in doc.get("inbounds") or []:
        if not isinstance(ib, dict):
            continue
        listeners.append({
            "role": "inbound", "type": ib.get("protocol") or "",
            "tag": ib.get("tag") or "",
            "bind": ib.get("listen") or "0.0.0.0",
            "port": ib.get("port"),
            "proto": "tcp",
        })
    obs = doc.get("outbounds") or []
    outbounds = len([o for o in obs if isinstance(o, dict)])
    routing = doc.get("routing") or {}
    rules = len(routing.get("rules") or []) if isinstance(routing, dict) else 0
    extras = {
        "log_level": (doc.get("log") or {}).get("loglevel", "")
        if isinstance(doc.get("log"), dict) else "",
        "outbound_tags": [o.get("tag") for o in obs if isinstance(o, dict)][:20],
        "inbound_protocols": sorted({
            str(l["type"]) for l in listeners if l["type"]}),
    }
    return {"kind": "xray-json", "listeners": listeners,
            "listener_count": len(listeners), "outbound_count": outbounds,
            "rules_count": rules, "extras": extras, "notes": notes}


def _summary_singbox(texts: dict[str, str]) -> dict:
    listeners: list[dict] = []
    outbound_types: dict[str, int] = {}
    rules = 0
    dns_servers = 0
    clash_api = ""
    parsed_any = 0
    for path, text in texts.items():
        try:
            doc = json.loads(text)
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        parsed_any += 1
        for ib in doc.get("inbounds") or []:
            if isinstance(ib, dict):
                listeners.append({
                    "role": "inbound", "type": ib.get("type") or "",
                    "tag": ib.get("tag") or "",
                    "bind": ib.get("listen") or "0.0.0.0",
                    "port": ib.get("listen_port"),
                    "proto": "tcp",
                })
        for ob in doc.get("outbounds") or []:
            if isinstance(ob, dict):
                t = str(ob.get("type") or "")
                outbound_types[t] = outbound_types.get(t, 0) + 1
        route = doc.get("route") or {}
        if isinstance(route, dict):
            rules += len(route.get("rules") or [])
        dns = doc.get("dns") or {}
        if isinstance(dns, dict):
            dns_servers += len(dns.get("servers") or [])
        exp = doc.get("experimental") or {}
        if isinstance(exp, dict) and isinstance(exp.get("clash_api"), dict):
            clash_api = str(exp["clash_api"].get("external_controller") or "")
            if clash_api:
                host, _, p = clash_api.rpartition(":")
                if p.isdigit():
                    listeners.append({
                        "role": "controller", "type": "clash-api",
                        "tag": "clash-api", "bind": host or "0.0.0.0",
                        "port": int(p), "proto": "tcp"})
    if not parsed_any:
        return {"kind": "singbox-json", "listeners": [], "outbound_count": 0,
                "rules_count": 0, "notes": ["配置片段都不是合法 JSON"]}
    total_out = sum(outbound_types.values())
    # 出站里 selector/urltest 不是节点，单独给出「节点出站数」
    proxy_out = total_out - outbound_types.get("selector", 0) - outbound_types.get("urltest", 0)
    return {
        "kind": "singbox-json", "listeners": listeners,
        "listener_count": len(listeners), "outbound_count": total_out,
        "node_outbound_count": proxy_out, "rules_count": rules,
        "extras": {"outbound_types": outbound_types,
                   "dns_servers": dns_servers,
                   "clash_api": clash_api},
        "notes": [f"合并了 {parsed_any} 个配置片段"],
    }


def _summary_mihomo(texts: dict[str, str]) -> dict:
    cfg = ""
    for path, text in texts.items():
        if path.endswith("config.yaml"):
            cfg = text
            break
    if not cfg:
        cfg = next(iter(texts.values()), "")
    if not cfg.strip():
        return {"kind": "mihomo-yaml", "listeners": [], "outbound_count": 0,
                "rules_count": 0, "notes": ["config.yaml 为空或缺失"]}

    mixed = yaml_get(cfg, ["mixed-port"])
    port = yaml_get(cfg, ["port"])
    socks = yaml_get(cfg, ["socks-port"])
    ctrl = yaml_get(cfg, ["external-controller"])
    bind = yaml_get(cfg, ["bind-address"]) or "0.0.0.0"
    dns_listen = yaml_get(cfg, ["dns", "listen"])
    allow_lan = yaml_get(cfg, ["allow-lan"])

    listeners: list[dict] = []
    for role, value in (("mixed", mixed), ("http", port), ("socks", socks)):
        if value and str(value).isdigit():
            listeners.append({"role": "inbound", "type": role, "tag": role,
                              "bind": bind, "port": int(value), "proto": "tcp"})
    if ctrl:
        host, _, p = str(ctrl).rpartition(":")
        if p.isdigit():
            listeners.append({"role": "controller", "type": "clash-api",
                              "tag": "external-controller",
                              "bind": host or "0.0.0.0", "port": int(p),
                              "proto": "tcp"})
    if dns_listen:
        host, _, p = str(dns_listen).rpartition(":")
        if p.isdigit():
            listeners.append({"role": "dns", "type": "dns", "tag": "dns",
                              "bind": host or "0.0.0.0", "port": int(p),
                              "proto": "udp"})

    providers = yaml_count_mapping_keys(cfg, "proxy-providers")
    proxies = yaml_count_list_items(cfg, "proxies")
    groups = yaml_count_list_items(cfg, "proxy-groups")
    rules = yaml_count_list_items(cfg, "rules")
    # 节点实际写在 conf/providers/*.yaml 里（config.yaml 只有 provider 声明）
    provider_nodes = 0
    for path, text in texts.items():
        if path.endswith("config.yaml"):
            continue
        provider_nodes += yaml_count_list_items(text, "proxies")
    return {
        "kind": "mihomo-yaml", "listeners": listeners,
        "listener_count": len(listeners),
        "outbound_count": proxies + provider_nodes,
        "proxies_count": proxies, "provider_nodes": provider_nodes,
        "provider_count": providers,
        "group_count": groups, "rules_count": rules,
        "extras": {"allow_lan": allow_lan, "external_controller": ctrl,
                   "dns_listen": dns_listen, "bind_address": bind},
        "notes": [],
    }


def _summary_hysteria(texts: dict[str, str]) -> dict:
    cfg = next(iter(texts.values()), "")
    if not cfg.strip():
        return {"kind": "hysteria-yaml", "listeners": [], "outbound_count": 0,
                "rules_count": 0, "notes": ["current.yaml 为空或缺失"]}
    listeners: list[dict] = []
    for role in ("socks5", "http"):
        listen = yaml_get(cfg, [role, "listen"])
        if listen:
            host, _, p = str(listen).rpartition(":")
            listeners.append({"role": "inbound", "type": role, "tag": role,
                              "bind": host or "0.0.0.0",
                              "port": int(p) if p.isdigit() else None,
                              "proto": "tcp"})
    return {
        "kind": "hysteria-yaml", "listeners": listeners,
        "listener_count": len(listeners),
        "outbound_count": 1 if yaml_get(cfg, ["server"]) else 0,
        "rules_count": 0,
        "extras": {
            "server": yaml_get(cfg, ["server"]),
            "sni": yaml_get(cfg, ["tls", "sni"]),
            "obfs": yaml_get(cfg, ["obfs", "type"]),
            "bandwidth_up": yaml_get(cfg, ["bandwidth", "up"]),
            "bandwidth_down": yaml_get(cfg, ["bandwidth", "down"]),
        },
        "notes": [],
    }


# --------------------------------------------------------------------------- 极简 YAML
def yaml_get(text: str, path: list[str]) -> str:
    """按缩进路径取一个标量值（够读原项目配置事实，不是通用 YAML 解析器）。"""
    want = [normalize_key(p) for p in path]
    stack: list[tuple[int, str]] = []
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        body = raw.strip()
        if body.startswith("- "):
            stack = [s for s in stack if s[0] < indent]
            continue
        m = re.match(r"([A-Za-z0-9_.\-]+)\s*:\s*(.*)$", body)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        value = re.sub(r"\s+#.*$", "", value).strip()
        stack = [s for s in stack if s[0] < indent]
        full = [normalize_key(k) for (_i, k) in stack] + [normalize_key(key)]
        if value:
            if full == want:
                return value.strip('"\'')
        else:
            stack.append((indent, key))
    return ""


def _block_lines(text: str, key: str) -> list[str]:
    """取出顶层键 key 之后、下一个顶层键之前的行（用于数列表/子键）。"""
    out: list[str] = []
    inside = False
    head = re.compile(r"^%s\s*:\s*(#.*)?$" % re.escape(key))
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not inside:
            if head.match(raw):
                inside = True
            continue
        first = raw[0]
        if first not in (" ", "\t", "-"):
            break
        out.append(raw)
    return out


def yaml_count_list_items(text: str, key: str) -> int:
    """数顶层键 key 下的列表项（只数本层缩进，嵌套的 ``  - xxx`` 不算）。"""
    lines = _block_lines(text, key)
    dashes = [l for l in lines if l.lstrip().startswith("- ")]
    if not dashes:
        return 0
    indents = [len(l) - len(l.lstrip(" ")) for l in dashes]
    base = min(indents)
    return len([n for n in indents if n == base])


def yaml_count_mapping_keys(text: str, key: str) -> int:
    lines = _block_lines(text, key)
    if not lines:
        return 0
    indents = [len(l) - len(l.lstrip(" ")) for l in lines if not l.lstrip().startswith("- ")]
    if not indents:
        return 0
    base = min(indents)
    n = 0
    for line in lines:
        strip = len(line) - len(line.lstrip(" "))
        if strip != base or line.lstrip().startswith("- "):
            continue
        if re.match(r"[A-Za-z0-9_.\-]+\s*:", line.lstrip()):
            n += 1
    return n


def redaction_rules() -> dict:
    """给接口/文档用的脱敏规则清单（不返回任何真实值）。"""
    return {
        "default": "redacted",
        "keyword_rules": sorted(SECRET_KEYS),
        "keyword_hints": list(SECRET_KEY_HINTS),
        "pem_private_key": True,
        "url_path_token": True,
        "reveal": "query flag reveal=1，且必须是 admin",
    }
