"""Read-only detection of the four proxy projects and the share service.

Everything here READS what the original projects already wrote. Nothing in this
module generates a proxy configuration - that remains the exclusive job of the
source projects. If a field cannot be determined it stays None and the reason
lands in `last_error`.

The deployed ("catmi") layout and the upstream-default layout are both probed,
because the same project legitimately lives in different places on different
machines.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field


# --------------------------------------------------------------------------- helpers
def _exists(*paths: str) -> str:
    for p in paths:
        if p and os.path.exists(p):
            return p
    return ""


def _isdir(*paths: str) -> str:
    for p in paths:
        if p and os.path.isdir(p):
            return p
    return ""


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _env_file(path: str) -> dict:
    """Parse KEY="value" / KEY=value files written by the panels."""
    out = {}
    for line in _read(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def run(argv: list[str], timeout: int = 6) -> tuple[int, str]:
    """Run a read-only probe command with a hard timeout and no shell."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def systemd_state(unit: str) -> str:
    if not unit:
        return ""
    code, out = run(["systemctl", "is-active", unit], timeout=4)
    text = (out or "").strip()
    state = text.splitlines()[0].strip() if text else ""
    if "not been booted with systemd" in text or "Failed to connect to bus" in text:
        return "n/a"
    if state in ("active", "reloading", "activating", "deactivating", "inactive",
                 "failed", "unknown"):
        return {"reloading": "active", "activating": "active",
                "deactivating": "inactive"}.get(state, state)
    if not state or code == 127:
        return "n/a"
    return state[:32]


def systemd_exists(unit: str) -> bool:
    if not unit:
        return False
    for p in (f"/etc/systemd/system/{unit}", f"/lib/systemd/system/{unit}",
              f"/usr/lib/systemd/system/{unit}"):
        if os.path.exists(p):
            return True
    code, _ = run(["systemctl", "cat", unit], timeout=4)
    return code == 0


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _version_regex(text: str, pattern: str) -> str:
    m = re.search(pattern, text or "", re.IGNORECASE)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------- model
@dataclass
class CoreReport:
    project_id: str
    role: str
    installed: bool = False
    install_dir: str = ""
    config_path: str = ""
    project_version: str = ""
    engine_version: str = ""
    service_name: str = ""
    service_status: str = ""
    protocols: list = field(default_factory=list)
    config_valid: bool | None = None
    last_error: str = ""
    #: 给非专家看的**中性说明**（不是错误）。典型场景：HY2 多节点下默认单元没跑、
    #: 真正在跑的是 `hysteria-server@<名>` 实例单元——这是正常状态，不该用告警语气
    #: 甩一句英文。前端把这条渲染成「说明」块，`last_error` 才渲染成告警块。
    note: str = ""
    nodes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id, "role": self.role,
            "installed": self.installed, "install_dir": self.install_dir,
            "config_path": self.config_path,
            "project_version": self.project_version or None,
            "engine_version": self.engine_version or None,
            "service_name": self.service_name or None,
            "service_status": self.service_status or None,
            "protocols": self.protocols,
            "config_valid": self.config_valid,
            "last_error": self.last_error or None,
            "status_note": self.note or None,
            "node_count": len(self.nodes),
        }


def _node(project_id: str, role: str, key: str, *, name: str = "", protocol: str = "",
          transport: str = "", security: str = "", address: str = "",
          port: int | None = None, status: str = "", config_state: str = "ok",
          source: str = "", extra: dict | None = None) -> dict:
    return {
        "project_id": project_id, "role": role, "node_key": key,
        "name": name or key, "protocol": protocol, "transport": transport,
        "security": security, "address": address, "port": port,
        "status": status, "config_state": config_state,
        "source_config_ref": source, "extra": extra or {},
    }


# =========================================================================== XRAY
XRAY_SERVER_DIRS = ["/root/catmi/xray", "/opt/xray", "/usr/local/etc/xray"]
XRAY_CLIENT_DIRS = ["/opt/xray-browser-dialer", "/root/catmi/xray-client"]


def _xray_binary(install_dir: str) -> str:
    for cand in (os.path.join(install_dir, "xrayls") if install_dir else "",
                 os.path.join(install_dir, "xray") if install_dir else "",
                 "/usr/local/bin/xray", "/usr/bin/xray"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("xray") or ""


def _xray_protocols_from(name: str, stream: dict, protocol: str) -> tuple[str, str, str]:
    network = (stream or {}).get("network") or "tcp"
    security = (stream or {}).get("security") or "none"
    return protocol or "", network, security


def probe_xray_server() -> CoreReport:
    rep = CoreReport("xray", "server")
    d = _isdir(*XRAY_SERVER_DIRS)
    if not d:
        return rep
    rep.install_dir = d
    # config: the panel keeps conf/*.json fragments; upstream uses config.json
    conf_dir = _isdir(os.path.join(d, "conf"))
    conf_file = _exists(os.path.join(d, "conf", "config.json"),
                        "/usr/local/etc/xray/config.json")
    if conf_dir:
        rep.config_path = conf_dir
    elif conf_file:
        rep.config_path = conf_file
    rep.installed = bool(conf_dir or conf_file)
    if not rep.installed:
        return rep

    rep.project_version = _first_line(_read(os.path.join(d, ".panel", "VERSION")))
    binary = _xray_binary(d)
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = (_version_regex(out, r"Xray\s+([0-9][0-9A-Za-z.\-]+)")
                              or _first_line(out))
        if not rep.engine_version:
            rep.last_error = "xray binary present but 'version' produced no output"
    else:
        rep.last_error = "xray binary not found in install dir or PATH"

    for unit in ("xrayls.service", "xray.service"):
        if systemd_exists(unit):
            rep.service_name = unit
            rep.service_status = systemd_state(unit)
            if rep.service_status in ("active", "failed"):
                break

    protos: set[str] = set()
    files = sorted(glob.glob(os.path.join(conf_dir, "*.json"))) if conf_dir else [conf_file]
    for path in files:
        if not path:
            continue
        base = os.path.basename(path)
        data = _read_json(path)
        if not data:
            rep.last_error = rep.last_error or f"unparseable JSON: {base}"
            continue
        for ib in (data.get("inbounds") or []):
            protocol = (ib.get("protocol") or "").lower()
            stream = ib.get("streamSettings") or {}
            network = (stream.get("network") or "tcp").lower()
            security = (stream.get("security") or "none").lower()
            tag = ib.get("tag") or base
            key = tag if base.startswith("00-") else base
            if base.startswith("00-"):
                # base fragments are not user nodes
                if protocol:
                    protos.add(protocol)
                continue
            if protocol:
                protos.add(protocol)
            rep.nodes.append(_node(
                "xray", "server", key, name=tag, protocol=protocol, transport=network,
                security=security, port=ib.get("port"),
                address=ib.get("listen") or "0.0.0.0",
                status="", source=path,
                extra={"listen": ib.get("listen"), "flow": _xray_flow(ib)}))
    rep.protocols = sorted(protos)
    return rep


def _xray_flow(inbound: dict) -> str:
    clients = ((inbound.get("settings") or {}).get("clients") or [])
    for c in clients:
        if isinstance(c, dict) and c.get("flow"):
            return str(c["flow"])
    return ""


def probe_xray_client() -> CoreReport:
    rep = CoreReport("xray", "client")
    d = _isdir(*XRAY_CLIENT_DIRS)
    if not d:
        # a client can also be the official layout with only a config file
        if os.path.exists("/usr/local/etc/xray/config.json") and \
                systemd_exists("xray-client.service"):
            d = "/usr/local/etc/xray"
            rep.install_dir = d
            rep.installed = True
            rep.config_path = "/usr/local/etc/xray/config.json"
        return rep
    rep.install_dir = d
    rep.project_version = _first_line(_read(os.path.join(d, "VERSION")))
    nodes_dir = _isdir(os.path.join(d, "nodes"))
    conf_dir = _isdir(os.path.join(d, "config"))
    rep.config_path = nodes_dir or conf_dir
    rep.installed = bool(nodes_dir or conf_dir or os.path.isdir(os.path.join(d, "bin")))
    binary = _xray_binary(d) or _exists(os.path.join(d, "bin", "xray"))
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = _first_line(out)
    for unit in ("xray-client.service", "browser-dialer-panel.service"):
        if systemd_exists(unit):
            if unit == "xray-client.service" or not rep.service_name:
                rep.service_name = unit if unit == "xray-client.service" else rep.service_name
            if not rep.service_name:
                rep.service_name = unit
            if unit == "xray-client.service":
                rep.service_status = systemd_state(unit)
                break
    if rep.service_name and not rep.service_status:
        rep.service_status = systemd_state(rep.service_name)

    protos = set()
    for path in sorted(glob.glob(os.path.join(nodes_dir or "", "*.json")))[:500]:
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        name = os.path.splitext(os.path.basename(path))[0]
        outbounds = data.get("outbounds") or []
        proto = ""
        if outbounds and isinstance(outbounds[0], dict):
            proto = (outbounds[0].get("protocol") or "").lower()
        if proto:
            protos.add(proto)
        rep.nodes.append(_node("xray", "client", name, name=name, protocol=proto,
                               source=path))
    rep.protocols = sorted(protos)
    return rep


# =========================================================================== MIHOMO
MIHOMO_SERVER_DIRS = ["/root/catmi/mihomo", "/etc/mihomo", "/opt/mihomo"]
MIHOMO_CLIENT_DIRS = ["/root/catmi/mihomo-client", "/etc/mihomo-client",
                      "/opt/mihomo-client"]


def _mihomo_binary(install_dir: str) -> str:
    for cand in (os.path.join(install_dir, "mihomo") if install_dir else "",
                 "/usr/local/bin/mihomo", "/usr/bin/mihomo"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("mihomo") or shutil.which("clash-meta") or ""


def _yaml_listeners(text: str) -> list[dict]:
    """Extract the `listeners:` block that Mihomo writes.

    Mihomo emits list items at column 0 ("- name: …"), which is valid YAML, so
    the parser tracks block membership instead of relying on indentation alone.
    Index-only convenience reader: it is NOT a YAML parser and it never writes
    configuration back.
    """
    out: list[dict] = []
    in_block = False
    cur: dict | None = None

    def flush():
        nonlocal cur
        if cur:
            out.append(cur)
            cur = None

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()

        if indent == 0:
            if stripped.startswith("listeners:"):
                flush()
                in_block = True
                continue
            if in_block and stripped.startswith("- "):
                flush()
                cur = {}
                body = stripped[2:].strip()
                if ":" in body:
                    k, _, v = body.partition(":")
                    cur[k.strip()] = v.strip()
                continue
            # any other top-level key ends the block
            flush()
            in_block = False
            continue

        if not in_block:
            continue
        if stripped.startswith("- "):
            flush()
            cur = {}
            body = stripped[2:].strip()
            if ":" in body:
                k, _, v = body.partition(":")
                cur[k.strip()] = v.strip()
            continue
        if cur is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            cur[k.strip()] = v.strip()
    flush()
    return out


def _yaml_scalar(v: str) -> str:
    v = (v or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def _mihomo_protocol_from_type(t: str) -> tuple[str, str, str]:
    t = (t or "").lower()
    mapping = {
        "anytls": ("anytls", "tcp", "tls"),
        "hysteria2": ("hysteria2", "quic", "tls"),
        "tuic": ("tuic", "quic", "tls"),
        "vless": ("vless", "tcp", "reality"),
        "trojan": ("trojan", "tcp", "tls"),
        "ss": ("shadowsocks", "tcp", "none"),
        "shadowsocks": ("shadowsocks", "tcp", "none"),
        "vmess": ("vmess", "tcp", "tls"),
        "socks": ("socks", "tcp", "none"),
        "http": ("http", "tcp", "none"),
        "mixed": ("mixed", "tcp", "none"),
        "tunnel": ("tunnel", "tcp", "none"),
    }
    return mapping.get(t, (t, "", ""))


def probe_mihomo(role: str) -> CoreReport:
    rep = CoreReport("mihomo", role)
    dirs = MIHOMO_SERVER_DIRS if role == "server" else MIHOMO_CLIENT_DIRS
    d = _isdir(*dirs)
    if not d:
        return rep
    rep.install_dir = d
    conf = _isdir(os.path.join(d, "conf")) or d
    rep.config_path = os.path.join(conf, "config.yaml")
    rep.installed = os.path.isfile(rep.config_path)
    if not rep.installed:
        return rep

    # project version: the repo keeps src/VERSION; deployed copies may not
    for cand in (os.path.join(d, "VERSION"), os.path.join(d, "src", "VERSION"),
                 os.path.join(d, ".version"), os.path.join(d, "install_info.env")):
        if os.path.isfile(cand):
            if cand.endswith(".env"):
                continue
            v = _first_line(_read(cand))
            if v and not v.startswith("{"):
                rep.project_version = v
                break
    info = _env_file(os.path.join(d, "install_info.env"))
    if not rep.project_version and info.get("PROJECT_VERSION"):
        rep.project_version = info["PROJECT_VERSION"]

    binary = _mihomo_binary(d)
    if binary:
        _, out = run([binary, "-v"], timeout=8)
        rep.engine_version = (_version_regex(out, r"\bv([0-9]+\.[0-9]+\.[0-9]+)")
                              or _first_line(out))
        if not rep.engine_version:
            _, out = run([binary, "version"], timeout=8)
            rep.engine_version = _first_line(out)
    else:
        rep.last_error = "mihomo binary not found"

    unit = "mihomo.service" if role == "server" else "mihomo-client.service"
    if systemd_exists(unit):
        rep.service_name = unit
        rep.service_status = systemd_state(unit)

    # listeners live in config.yaml; per-node fragments live in conf/config.d/
    listeners = _yaml_listeners(_read(rep.config_path))
    protos: set[str] = set()
    for lst in listeners:
        name = _yaml_scalar(lst.get("name", ""))
        t = _yaml_scalar(lst.get("type", ""))
        if not name:
            continue
        protocol, transport, security = _mihomo_protocol_from_type(t)
        port = _int_or_none(_yaml_scalar(lst.get("port", "")))
        protos.add(protocol)
        rep.nodes.append(_node("mihomo", role, name, name=name, protocol=protocol,
                               transport=transport, security=security, port=port,
                               address=_yaml_scalar(lst.get("listen", "0.0.0.0")),
                               source=rep.config_path))
    if role == "server":
        frag_dir = _isdir(os.path.join(conf, "config.d"))
        if frag_dir:
            seen = {n["node_key"] for n in rep.nodes}
            for path in sorted(glob.glob(os.path.join(frag_dir, "*.yaml"))):
                base = os.path.splitext(os.path.basename(path))[0]
                if base in seen:
                    continue
                frag = _yaml_listeners(_read(path))
                if frag:
                    for lst in frag:
                        name = _yaml_scalar(lst.get("name", "")) or base
                        protocol, transport, security = _mihomo_protocol_from_type(
                            _yaml_scalar(lst.get("type", "")))
                        protos.add(protocol)
                        rep.nodes.append(_node(
                            "mihomo", role, name, name=name, protocol=protocol,
                            transport=transport, security=security,
                            port=_int_or_none(_yaml_scalar(lst.get("port", ""))),
                            address=_yaml_scalar(lst.get("listen", "0.0.0.0")),
                            source=path))
                else:
                    protos.add("")
                    rep.nodes.append(_node("mihomo", role, base, name=base,
                                           source=path,
                                           config_state="unparsed-fragment"))
    rep.protocols = sorted(p for p in protos if p)
    return rep


# =========================================================================== SING-BOX
SB_SERVER_DIRS = ["/root/catmi/sing-box", "/opt/sing-box-core", "/etc/sing-box"]
SB_CLIENT_DIRS = ["/opt/sb-client", "/root/catmi/sb-client", "/etc/sing-box-client"]


def _sb_binary(install_dir: str) -> str:
    for cand in (os.path.join(install_dir, "sing-box") if install_dir else "",
                 os.path.join(install_dir, "core", "sing-box") if install_dir else "",
                 "/usr/local/bin/sing-box", "/usr/bin/sing-box"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("sing-box") or ""


def _sb_config_dirs(d: str, role: str) -> list[str]:
    if role == "server":
        # `-C <dir>` style config directory, or a single -c file
        return [p for p in (os.path.join(d, "config"), os.path.join(d, "conf"),
                            os.path.join(d, "conf", "config.d")) if os.path.isdir(p)]
    return [p for p in (os.path.join(d, "conf"), os.path.join(d, "config"),
                        os.path.join(d, "nodes")) if os.path.isdir(p)]


def probe_singbox(role: str) -> CoreReport:
    rep = CoreReport("sing-box", role)
    dirs = SB_SERVER_DIRS if role == "server" else SB_CLIENT_DIRS
    d = _isdir(*dirs)
    if not d:
        return rep
    rep.install_dir = d
    conf_dirs = _sb_config_dirs(d, role)
    single = _exists(os.path.join(d, "config.json"), os.path.join(d, "conf", "config.json"))
    rep.config_path = conf_dirs[0] if conf_dirs else single
    rep.installed = bool(conf_dirs or single)
    if not rep.installed:
        return rep

    rep.project_version = _first_line(_read(os.path.join(d, "VERSION")))
    binary = _sb_binary(d)
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = _version_regex(out, r"sing-box\s+version\s+([0-9][0-9A-Za-z.\-+]+)")
        if not rep.engine_version:
            rep.engine_version = _first_line(out)
    else:
        rep.last_error = "sing-box binary not found"

    unit = "sing-box.service" if role == "server" else "sb-client.service"
    if systemd_exists(unit):
        rep.service_name = unit
        rep.service_status = systemd_state(unit)

    protos: set[str] = set()
    seen_keys: set[str] = set()
    for cdir in conf_dirs:
        for path in sorted(glob.glob(os.path.join(cdir, "*.json"))):
            base = os.path.basename(path)
            data = _read_json(path)
            if not isinstance(data, dict):
                rep.last_error = rep.last_error or f"unparseable JSON: {base}"
                continue
            inbounds = data.get("inbounds") or []
            if not inbounds:
                # 00-direct.json / 00-log.json style base fragments
                for ob in (data.get("outbounds") or []):
                    if isinstance(ob, dict) and ob.get("type"):
                        protos.add(str(ob["type"]).lower())
                continue
            for ib in inbounds:
                if not isinstance(ib, dict):
                    continue
                proto = str(ib.get("type") or "").lower()
                tag = str(ib.get("tag") or os.path.splitext(base)[0])
                if proto:
                    protos.add(proto)
                key = tag if tag not in seen_keys else f"{tag}@{base}"
                seen_keys.add(key)
                tls = ib.get("tls") or {}
                transport = "tcp"
                for tname in ("transport", "quic", "http", "ws", "grpc"):
                    if ib.get(tname):
                        transport = tname
                        break
                if proto in ("hysteria2", "tuic", "hysteria"):
                    transport = "quic"
                rep.nodes.append(_node(
                    "sing-box", role, key, name=tag, protocol=proto,
                    transport=transport,
                    security=("tls" if tls.get("enabled") else
                              ("reality" if (tls.get("reality") or {}).get("enabled") else "none")),
                    address=str(ib.get("listen") or ""),
                    port=_int_or_none(ib.get("listen_port")), source=path))
    rep.protocols = sorted(p for p in protos if p)
    return rep


# =========================================================================== HYSTERIA2
HY2_DIRS = ["/root/catmi/hy2", "/etc/hysteria", "/opt/hysteria"]
HY2_CLIENT_DIRS = ["/root/catmi/hy2_client", "/root/hy2", "/etc/hysteria-client"]


def _hy2_binary() -> str:
    for cand in ("/usr/local/bin/hysteria", "/usr/bin/hysteria"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("hysteria") or ""


def _hy2_nodes_dir() -> str:
    return _isdir("/etc/hysteria")


#: systemd 的英文状态 → 一句人话（只用于 HY2 多节点说明；不参与状态判定）
_HY2_STATE_CN = {
    "active": "正在运行",
    "reloading": "正在重载",
    "inactive": "已停止（没有在跑）",
    "failed": "启动失败",
    "activating": "正在启动",
    "deactivating": "正在停止",
    "absent": "没有安装（这个单元不存在）",
}

#: 节点名契约，与 hysteria2-core/kctl.sh 的 `^[a-z0-9][a-z0-9_-]{0,23}$` 同源。
_HY2_NODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")


def hy2_fleet_note(default_state: str, active_count: int, first_node: str = "") -> str:
    """HY2 多节点部署下「默认单元没跑、实例单元在跑」的中文解释。

    为什么单独抽成函数：这句提示以前是拼在 `last_error` 里的一行 systemd 英文状态
    （"默认单元是 xxx；有 N 个实例单元在跑"），前端把它当告警块原样显示。但它描述的是
    **正常状态**，用户看不懂也不知道要不要处理。
    所以：(a) 文案改成中文并解释"这意味着什么、要不要管"；(b) 走 `note` 字段，
    前端按「说明」渲染，不再按「错误」渲染。
    """
    state = (default_state or "absent").strip().lower()
    state_cn = _HY2_STATE_CN.get(state, f"状态为 {state or '未知'}")
    example = (f"hysteria-server@{first_node}.service"
               if first_node and _HY2_NODE_RE.match(first_node)
               else "hysteria-server@<节点名>.service")
    return (
        f"默认单元 hysteria-server.service（对应 default 节点）{state_cn}；"
        f"这台机器实际在跑的是 {active_count} 个节点实例单元（例如 {example}）。"
        "HY2 多节点模式下「一个节点 = 一份 <节点名>.yaml + 一个 hysteria-server@<节点名> 实例」，"
        "所以默认单元闲着是正常状态，不是故障——看下面的节点表里哪个节点是「运行中」就行，"
        "不需要去启动 hysteria-server.service（它只管 default 节点）。"
    )


def probe_hysteria2(role: str) -> CoreReport:
    rep = CoreReport("hysteria2", role)
    if role == "server":
        d = _isdir(*HY2_DIRS)
        nodes_dir = _hy2_nodes_dir()
        if not d and not nodes_dir:
            return rep
        rep.install_dir = d or nodes_dir
        rep.config_path = nodes_dir
        cfg = _exists(os.path.join(nodes_dir, "config.yaml")) if nodes_dir else ""
        rep.installed = bool(nodes_dir and os.path.isdir(nodes_dir))
        if not rep.installed:
            return rep
        panel = _exists("/root/catmi/hy2/hy2-panel-b.sh", "/usr/local/bin/catmihy2")
        if panel:
            rep.project_version = _version_regex(_read(panel), r"Version:\s*([0-9][0-9A-Za-z.\-]+)") \
                if panel.endswith(".sh") else ""
        binary = _hy2_binary()
        if binary:
            _, out = run([binary, "version"], timeout=8)
            rep.engine_version = _version_regex(out, r"(?:Version|version)\s*:?\s*(v?[0-9][0-9A-Za-z.\-]*)")
            if not rep.engine_version:
                rep.engine_version = _version_regex(out, r"(v[0-9]+\.[0-9]+\.[0-9]+)")
        else:
            rep.last_error = "hysteria binary not found"

        # per-node units hysteria-server@<name>.service; config.yaml = default node
        default_present = bool(cfg)
        unit = "hysteria-server.service"
        if default_present and systemd_exists(unit):
            rep.service_name = unit
            rep.service_status = systemd_state(unit)
        protos = {"hysteria2"}
        names = []
        if nodes_dir:
            for path in sorted(glob.glob(os.path.join(nodes_dir, "*.yaml"))):
                base = os.path.splitext(os.path.basename(path))[0]
                if base in ("config", "bw", "relay", "relay-server"):
                    continue
                names.append((base, path))
        for base, path in names:
            listen, port = _hy2_listen(path)
            nunit = f"hysteria-server@{base}.service"
            st = systemd_state(nunit) if systemd_exists(nunit) else ""
            rep.nodes.append(_node("hysteria2", role, base, name=base,
                                   protocol="hysteria2", transport="quic",
                                   security="tls", address=listen, port=port,
                                   status=st, source=path,
                                   extra={"unit": nunit}))
        if default_present:
            listen, port = _hy2_listen(cfg)
            rep.nodes.append(_node("hysteria2", role, "default", name="default",
                                   protocol="hysteria2", transport="quic",
                                   security="tls", address=listen, port=port,
                                   status=rep.service_status, source=cfg,
                                   extra={"unit": "hysteria-server.service"}))
        # the fleet runs nodes as hysteria-server@<name>: report an aggregate state
        active_nodes = [n for n in rep.nodes
                        if n.get("status") == "active" and n.get("node_key") != "default"]
        if active_nodes and rep.service_status != "active":
            rep.service_status = "active"
            rep.service_name = active_nodes[0]["extra"].get("unit") or rep.service_name
            # 这不是错误：多节点部署下默认单元闲着是正常的。用中文说明「意味着什么」，
            # 而不是把 systemd 的英文状态原样甩给用户（用户反馈的就是这一句）。
            rep.note = hy2_fleet_note(systemd_state(unit), len(active_nodes),
                                      str(active_nodes[0].get("name") or ""))
        rep.protocols = sorted(protos)
        m = re.search(r"Version:\s*([0-9][0-9A-Za-z.\-]+)", _read(_exists(
            "/root/catmi/hy2/hy2-panel-b.sh") or ""))
        if m:
            rep.project_version = m.group(1)
        return rep

    # ---- client
    d = _isdir(*HY2_CLIENT_DIRS)
    if not d:
        return rep
    rep.install_dir = d
    current = _exists(os.path.join(d, "current.yaml"), os.path.join(d, "config.yaml"))
    rep.config_path = current or d
    rep.installed = bool(current)
    if not rep.installed:
        return rep
    binary = _hy2_binary()
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = _version_regex(out, r"(v[0-9]+\.[0-9]+\.[0-9]+)")
    unit = "hysteria-client.service"
    if systemd_exists(unit):
        rep.service_name = unit
        rep.service_status = systemd_state(unit)
    nodes_dir = _isdir(os.path.join(d, "nodes"))
    for path in sorted(glob.glob(os.path.join(nodes_dir or "", "*.yaml"))):
        base = os.path.splitext(os.path.basename(path))[0]
        rep.nodes.append(_node("hysteria2", "client", base, name=base,
                               protocol="hysteria2", transport="quic", security="tls",
                               source=path))
    if current:
        rep.nodes.append(_node("hysteria2", "client", "current", name="current",
                               protocol="hysteria2", transport="quic", security="tls",
                               source=current,
                               status=rep.service_status))
    rep.protocols = ["hysteria2"]
    return rep


def _hy2_listen(path: str) -> tuple[str, int | None]:
    text = _read(path)
    listen = ""
    port = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("listen:"):
            listen = _yaml_scalar(s.split(":", 1)[1])
        elif s.startswith("port:") and port is None:
            port = _int_or_none(_yaml_scalar(s.split(":", 1)[1]))
    if listen.startswith(":"):
        port = port or _int_or_none(listen[1:])
        listen = "0.0.0.0"
    elif ":" in listen:
        host, _, p = listen.rpartition(":")
        listen = host
        port = port or _int_or_none(p)
    return listen, port


# =========================================================================== SHARE SERVICE
def probe_share_service() -> CoreReport:
    rep = CoreReport("share-service", "server")
    env = _env_file("/etc/proxy-share-service/env")
    unit = "proxy-share-service.service"
    src = _exists("/opt/proxy-share-service/share_service.py",
                  "/var/lib/proxy-share-service/share_service.py")
    if not src and not systemd_exists(unit):
        return rep
    rep.installed = True
    rep.install_dir = os.path.dirname(src) if src else "/opt/proxy-share-service"
    rep.config_path = "/etc/proxy-share-service/env"
    rep.service_name = unit
    rep.service_status = systemd_state(unit)
    rep.project_version = _version_regex(_read(src), r"VERSION\s*=\s*[\"']([^\"']+)")
    rep.protocols = []
    data_dir = env.get("SHARE_DATA_DIR", "/var/lib/proxy-share-service")
    rep.nodes = []
    if os.path.isdir(os.path.join(data_dir, "shares")):
        rep.install_dir = rep.install_dir or data_dir
    if not os.path.isfile("/etc/proxy-share-service/admin.token"):
        rep.last_error = "admin token missing; admin API will not work"
    return rep


# =========================================================================== system
def system_info() -> dict:
    info: dict = {}
    info["platform"] = _first_line(_read("/etc/os-release").replace('"', "")) or ""
    osrel = {}
    for line in _read("/etc/os-release").splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            osrel[k.strip()] = v.strip().strip('"')
    info["os"] = f"{osrel.get('PRETTY_NAME') or osrel.get('NAME', 'unknown')}"
    _, uname = run(["uname", "-m"], timeout=3)
    info["arch"] = _first_line(uname)
    _, kernel = run(["uname", "-r"], timeout=3)
    info["kernel"] = _first_line(kernel)
    info["hostname"] = _first_line(_read("/etc/hostname"))
    info["metrics"] = metrics()
    ip4, ip6 = addresses()
    info["ipv4"] = ip4
    info["ipv6"] = ip6
    return info


def metrics() -> dict:
    out: dict = {}
    try:
        with open("/proc/loadavg") as fh:
            parts = fh.read().split()
        out["load1"] = float(parts[0])
    except Exception:
        pass
    try:
        with open("/proc/stat") as fh:
            line = fh.readline()
        vals = [int(x) for x in line.split()[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        out["cpu"] = round(100.0 * (total - idle) / total, 1) if total else None
    except Exception:
        pass
    mem = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                mem[k.strip()] = int(v.strip().split()[0])
        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", mem.get("MemFree", 0))
        if total:
            out["mem"] = round(100.0 * (total - avail) / total, 1)
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        used = st.f_blocks - st.f_bfree
        out["disk"] = round(100.0 * used / st.f_blocks, 1) if st.f_blocks else None
    except Exception:
        pass
    try:
        with open("/proc/uptime") as fh:
            out["uptime"] = float(fh.read().split()[0])
    except Exception:
        pass
    rx = tx = 0
    try:
        with open("/proc/net/dev") as fh:
            for line in fh.readlines()[2:]:
                name, _, rest = line.partition(":")
                if name.strip() in ("lo",):
                    continue
                f = rest.split()
                rx += int(f[0])
                tx += int(f[8])
        out["net_rx"] = rx
        out["net_tx"] = tx
    except Exception:
        pass
    # ---- 绝对值（仪表盘需要，百分比不够用）----
    try:
        info = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                info[k.strip()] = int(v.strip().split()[0])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        out["mem_total_mb"] = round(total_kb / 1024.0, 1)
        out["mem_used_mb"] = round((total_kb - avail_kb) / 1024.0, 1)
        out["swap_total_mb"] = round(info.get("SwapTotal", 0) / 1024.0, 1)
        out["swap_used_mb"] = round(
            (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / 1024.0, 1)
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        out["disk_total_gb"] = round(st.f_blocks * st.f_frsize / (1024.0 ** 3), 1)
        out["disk_used_gb"] = round(
            (st.f_blocks - st.f_bfree) * st.f_frsize / (1024.0 ** 3), 1)
        out["disk_free_gb"] = round(st.f_bavail * st.f_frsize / (1024.0 ** 3), 1)
    except Exception:
        pass
    try:
        out["cpu_count"] = os.cpu_count()
    except Exception:
        pass
    try:
        with open("/proc/loadavg") as fh:
            parts = fh.read().split()
        out["load5"] = float(parts[1])
        out["load15"] = float(parts[2])
    except Exception:
        pass
    return out


def addresses() -> tuple[str, str]:
    ip4 = ip6 = ""
    code, out = run(["ip", "-4", "-o", "addr", "show", "scope", "global"], timeout=4)
    if code == 0:
        for line in out.splitlines():
            m = re.search(r"inet\s+([0-9.]+)/", line)
            if m:
                ip4 = m.group(1)
                break
    code, out = run(["ip", "-6", "-o", "addr", "show", "scope", "global"], timeout=4)
    if code == 0:
        for line in out.splitlines():
            m = re.search(r"inet6\s+([0-9a-fA-F:]+)/", line)
            if m and not m.group(1).startswith("fe80"):
                ip6 = m.group(1)
                break
    return ip4, ip6


def _int_or_none(v) -> int | None:
    try:
        return int(str(v).strip())
    except Exception:
        return None


# =========================================================================== aggregate
PROBES = {
    ("xray", "server"): probe_xray_server,
    ("xray", "client"): probe_xray_client,
    ("mihomo", "server"): lambda: probe_mihomo("server"),
    ("mihomo", "client"): lambda: probe_mihomo("client"),
    ("sing-box", "server"): lambda: probe_singbox("server"),
    ("sing-box", "client"): lambda: probe_singbox("client"),
    ("hysteria2", "server"): lambda: probe_hysteria2("server"),
    ("hysteria2", "client"): lambda: probe_hysteria2("client"),
    ("share-service", "server"): probe_share_service,
}


def detect_all(only_role: str | None = None) -> dict:
    """Full inventory: every project/role we know how to inspect.

    ``only_role`` 用于双角色部署：Server 实例只探测 server 角色，Client 只探测 client，
    避免在一台机器上把两套角色都扫出来（既是浪费，也会让 UI 出现不该有的条目）。
    """
    cores = []
    nodes = []
    enumerated = []
    for (pid, role), fn in PROBES.items():
        if only_role and role != only_role:
            continue
        try:
            rep = fn()
        except Exception as e:  # noqa: BLE001
            rep = CoreReport(pid, role, last_error=f"probe crashed: {type(e).__name__}: {e}")
        cores.append(rep.to_dict())
        enumerated.append({"project_id": pid, "role": role})
        nodes.extend(rep.nodes)
    try:
        certs = scan_certs()
    except Exception:
        certs = []
    return {
        "system": system_info(),
        "cores": cores,
        "nodes": nodes,
        "certs": certs,
        "enumerated": enumerated,
    }


# =========================================================================== 证书扫描（只读）
# 复刻三个项目各自的证书搜索目录；只读取，不复制、不改权限、不动证书。
# 只扫三个项目自身会用的证书目录（不含系统根证书库）
CERT_SCAN_DIRS = [
    "/root/catmi/certs",
    "/root/catmi/cloudflare/certs",
    "/root/catmi/mihomo/conf/certs",
    "/etc/hysteria",
    "/etc/nginx/certs",
    "/etc/v2ray-agent/tls",
    "/home/web/certs",
    "/root/.acme.sh",
]
CERT_SKIP_NAMES = ("ca-certificates.crt", "ca-bundle.crt", "tls-ca-bundle.pem")
CERT_EXT = (".crt", ".pem", ".cer")
KEY_EXT = (".key", ".pem")


def _cert_domain(path: str) -> dict:
    """用 openssl 读证书的 CN/SAN 与到期时间（只读）。"""
    info = {"domain": "", "expires_at": None, "trusted": False, "self_signed": None}
    code, out = run(["openssl", "x509", "-in", path, "-noout", "-subject",
                     "-enddate", "-ext", "subjectAltName"], timeout=6)
    if code != 0:
        return info
    text = out or ""
    m = re.search(r"DNS:([A-Za-z0-9.*_-]+\.[A-Za-z0-9.-]+)", text)
    if m:
        info["domain"] = m.group(1)
    else:
        m = re.search(r"CN\s*=\s*([A-Za-z0-9.*_-]+)", text)
        if m:
            info["domain"] = m.group(1)
    m = re.search(r"notAfter\s*=\s*(.+)", text)
    if m:
        info["expires_at"] = m.group(1).strip()
    if re.search(r"CA:(TRUE|true)", text):
        info["self_signed"] = True
    return info


def scan_certs() -> list[dict]:
    """列出本机可用证书（域名 / 证书 / 私钥 / 到期）。纯只读。"""
    import glob as _glob
    seen = set()
    out: list[dict] = []
    for base in CERT_SCAN_DIRS:
        if not os.path.isdir(base):
            continue
        for path in sorted(_glob.glob(os.path.join(base, "**", "*"), recursive=True)):
            if not os.path.isfile(path):
                continue
            if not path.lower().endswith(CERT_EXT):
                continue
            if os.path.getsize(path) > 512 * 1024:
                continue
            if os.path.basename(path).lower() in CERT_SKIP_NAMES:
                continue
            info = _cert_domain(path)
            domain = info["domain"]
            if not domain or (domain, path) in seen:
                continue
            seen.add((domain, path))
            # 找同名私钥
            key = ""
            stem = os.path.splitext(path)[0]
            for cand in (stem + ".key", stem + "-key.pem", stem.replace("cert", "key") + ".key",
                         path.replace(".crt", ".key")):
                if os.path.isfile(cand):
                    key = cand
                    break
            out.append({
                "domain": domain, "cert_path": path, "key_path": key,
                "expires_at": info["expires_at"], "dir": base,
            })
    # 按域名去重：同一域名常有 3~6 份副本（项目会复制到不同目录）。
    # 借鉴 sing-box 的 sb_dedup_certs_by_domain：保留"最可用"的那一张。
    def score(c: dict) -> tuple:
        crt, key = c.get("cert_path") or "", c.get("key_path") or ""
        has_key = os.path.isfile(key) if key else False
        self_signed = 0
        try:
            code, out = run(["openssl", "x509", "-in", crt, "-noout", "-issuer"], timeout=5)
            issuer = (out or "")
            self_signed = 1 if re.search(r"issuer=.*CN\s*=\s*(\S+)", issuer) and \
                re.search(r"CN\s*=\s*\1", issuer) else 0
        except Exception:
            pass
        # 到期时间越晚越好（字符串 RFC 日期可直接比较，同格式）
        exp = c.get("expires_at") or ""
        return (has_key, 1 - self_signed, exp, -len(crt))

    best: dict[str, dict] = {}
    for c in out:
        dom = c["domain"]
        cur = best.get(dom)
        if cur is None or score(c) > score(cur):
            best[dom] = c
    out = sorted(best.values(), key=lambda x: x["domain"])
    return out[:200]
