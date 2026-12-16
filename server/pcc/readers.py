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
import time
from dataclasses import dataclass, field

try:
    from . import cert_preflight
except ImportError:                       # 源码被拼进 `python3 -`（远端探测）时没有父包
    try:
        import cert_preflight             # inventory 会把 cert_preflight 源码一并注入
    except ImportError:
        cert_preflight = None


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


def systemd_state_raw(unit: str) -> str:
    """systemd 的**原始** ActiveState（不折叠）。

    为什么需要它：`systemd_state()` 会把 `activating` 折成 `active`、`deactivating` 折成
    `inactive`（对"服务起没起"的门控是有意义的：正在 activating 的服务马上就好）。
    但**拿来显示就是撒谎**：`Restart=always` 的单元在崩溃重启循环里，systemd 报的正是
    `activating (auto-restart)`，折叠后页面会写"运行中"，而它其实在反复失败
    （2026-12-12 Argo 实测：reconnects 每分钟都在涨、单元一直是 activating）。
    所以"展示口径"必须用这个不折叠的版本，门控口径继续用 `systemd_state`。
    """
    if not unit:
        return ""
    code, out = run([_systemctl_cmd(), "is-active", unit], timeout=4)
    text = (out or "").strip()
    if "not been booted with systemd" in text or "Failed to connect to bus" in text:
        return "n/a"
    state = text.splitlines()[0].strip() if text else ""
    if not state or code == 127:
        return "n/a"
    return state[:32]


def systemd_substate(unit: str) -> str:
    """SubState（running/exited/auto-restart/dead/failed…），用来区分"在跑"和"在重启"。"""
    if not unit:
        return ""
    _code, out = run([_systemctl_cmd(), "show", unit, "-p", "SubState", "--value"], timeout=4)
    return ((out or "").strip().splitlines() or [""])[0].strip()[:32]


def systemd_state(unit: str) -> str:
    if not unit:
        return ""
    code, out = run([_systemctl_cmd(), "is-active", unit], timeout=4)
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
    code, _ = run([_systemctl_cmd(), "cat", unit], timeout=4)
    return code == 0


def parse_enabled(code: int, out: str) -> bool | None:
    """`systemctl is-enabled` 的**唯一**解析器（`None` = 这台机器判不了）。

    抽成纯函数是为了让安装编排（`kernel_install.unit_enabled`）复用同一份口径：
    "开机自启"只有一个答案，不能两处各写一套判定。`None` 时**不猜** True/False，
    前端渲染成"未知"，而不是伪造一个"已启用"。
    """
    text = (out or "").strip().lower()
    first = text.splitlines()[0].strip() if text else ""
    if "not been booted with systemd" in text or "failed to connect to bus" in text:
        return None
    if first.startswith("enabled"):
        return True
    if first in ("disabled", "masked", "masked-runtime", "not-found", "linked",
                 "linked-runtime", "alias", "indirect", "bad"):
        return False
    if code == 127:
        return None
    return None


def systemd_enabled(unit: str) -> bool | None:
    """开机自启状态（`systemctl is-enabled`）。判定口径见 `parse_enabled`。"""
    if not unit:
        return None
    code, out = run([_systemctl_cmd(), "is-enabled", unit], timeout=4)
    return parse_enabled(code, out)

def hy2_node_instances() -> list[dict]:
    """HY2 的节点实例单元（`hysteria-server@<节点>.service`）及各自真实状态。

    为什么必须单独列：HY2 是"一个节点一个单元"——主单元 `hysteria-server.service`
    不跑任何流量，节点流量全在 `@<节点>` 实例上。只看主单元的 `is-enabled`，
    页面就会在"节点其实已经开着"时显示"开机自启：未启用"（RN 现场实测：
    实例 enabled+active、主单元 disabled，页面报"未启用"，用户以为没装好）。
    """
    code, out = run([_systemctl_cmd(), "list-units", "hysteria-server@*.service",
                     "--all", "--no-legend", "--no-pager"], timeout=6)
    if code != 0:
        return []
    rows: list[dict] = []
    for raw in (out or "").splitlines():
        # systemctl 的 `--no-legend` 输出仍然**带行首缩进**，必须先 strip：
        # 直接 split(" ") 会拿到空串，导致"实例一个都识别不到"（本函数初版就是这样）。
        line = raw.strip()
        name = line.split()[0] if line else ""
        if not (name.startswith("hysteria-server@") and name.endswith(".service")):
            continue
        inst = name[len("hysteria-server@"):-len(".service")]
        if not inst:                       # 模板本身（`@.service`）不算实例
            continue
        rows.append({"name": inst, "unit": name,
                     "active": systemd_state(name),
                     "enabled": systemd_enabled(name)})
    return rows


def hy2_instances_summary(rows: list[dict]) -> str:
    """把实例状态压成一句给人看的话（写进 `status_note`，不是错误）。"""
    if not rows:
        return "HY2 一个节点一个单元：当前没有节点实例（先建节点，实例才会出现）。"
    running = sum(1 for r in rows if r.get("active") == "active")
    enabled_n = sum(1 for r in rows if r.get("enabled"))
    names = "、".join(str(r.get("name") or "") for r in rows[:6])
    more = " 等" if len(rows) > 6 else ""
    return (f"HY2 一个节点一个单元：节点实例 {len(rows)} 个（{names}{more}），"
            f"运行 {running} 个、开机自启 {enabled_n} 个；"
            "主单元 hysteria-server.service 不跑流量，它 inactive/disabled 属正常。")


#: 内核健康度的四个取值（与前端 `CoreCard.stateHealth` 同源）。
#:   ok             四件套齐全（单元文件 / ExecStart 指向的二进制 / 安装目录 / 配置），
#:                  单元 active 或"装好但停着"都算 —— 停着不是病（HY2 建节点故意不启动）。
#:   failed         单元文件在、systemd 判定 failed（启动失败）。
#:   half_installed 零件不齐：有单元没二进制、有目录没单元、有二进制没目录…… 典型来源
#:                  就是"卸载/安装删到一半终端断开"。
#:   unknown        判不了：没有 systemd、探测失败、或本机根本没有安装痕迹。
HEALTH_OK = "ok"
HEALTH_FAILED = "failed"
HEALTH_HALF = "half_installed"
HEALTH_UNKNOWN = "unknown"
HEALTH_VALUES = (HEALTH_OK, HEALTH_FAILED, HEALTH_HALF, HEALTH_UNKNOWN)


def health_state(*, unit: str = "", unit_exists: bool = False,
                 unit_state: str = "", binary: str = "", install_dir: str = "",
                 probe_ok: bool = True) -> tuple[str, str]:
    """内核健康度判定（**纯函数**，四内核共用；测试直接断言四种结果）。

    为什么单独抽出来：RN 上 2026-12-07 那次"卸载删到一半终端断开"，PCC 一直显示
    "运行中 / 已安装 · 未运行"，用户完全看不出**内核二进制已经被删、单元还挂在
    failed**。判定依据只有一条：**这套安装的零件是否齐全**，缺一件就不是 ok。

    注意 `active` **不**进判定：服务停着（inactive）是正常形态（HY2 建完节点故意
    不启动、用户手动停服都算），把它判成 half_installed 会让四张卡天天飘红。
    active/failed 由 systemd 状态列单独表达。
    """
    if not probe_ok:
        return HEALTH_UNKNOWN, "探测失败，这台机器的内核状态判不了"
    has_unit = bool(unit_exists)
    has_bin = bool(binary)
    has_dir = bool(install_dir)
    if not (has_unit or has_bin or has_dir):
        return HEALTH_UNKNOWN, ""
    # 「只剩数据」：--keep-data 卸载后的正常形态（conf/out 留着、内核与单元都没了）。
    # 这不是半安装，不能飘红，否则"按内核语义保留数据"反而会被当成故障。
    if not has_unit and not has_bin:
        return HEALTH_UNKNOWN, "已卸载，仅保留数据（conf/out）；没有单元也没有内核二进制"
    missing = []
    if not has_dir:
        missing.append("安装目录")
    if not has_bin:
        missing.append("ExecStart 指向的内核二进制")
    if not has_unit:
        missing.append("systemd 单元文件")
    if missing:
        return HEALTH_HALF, ("缺 " + "、".join(missing) +
                             "（安装不完整，或卸载/安装只做了一半）")
    if (unit_state or "").strip().lower() == "failed":
        return HEALTH_FAILED, f"单元 {unit or '—'} 处于 failed（systemd 判定启动失败）"
    return HEALTH_OK, ""


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _version_regex(text: str, pattern: str) -> str:
    m = re.search(pattern, text or "", re.IGNORECASE)
    return m.group(1) if m else ""


#: 版本号本体（`v2.12.3` / `1.19.34` / `26.3.27`）。和前端 `coreCards.shortVersion()`
#: 同一口径：卡片上的「内核版本」只显示这一段，长的原始输出留在 `engine_version`。
_VERSION_TOKEN = re.compile(r"v?\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.\-]+)?")


def short_version(raw: str) -> str:
    """从内核版本输出里取出版本号本体；取不到就原样返回（**不编造**）。

    真实样本（CC 上取的）：
      * ``v2.12.3``                                               → ``v2.12.3``
      * ``1.19.34``                                               → ``1.19.34``
      * ``Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 …`` → ``26.3.27``
    """
    text = (raw or "").strip()
    if not text:
        return ""
    m = _VERSION_TOKEN.search(text)
    return m.group(0) if m else text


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
    #: systemd 单元名（与 `service_name` 同源；单独给一个键，读代码的人不用猜）。
    unit: str = ""
    #: 开机自启：True / False / None(=这台机器判不了，比如没有 systemd)
    enabled: bool | None = None
    #: 「局域网接入」的监听：紧凑串 `socks5=127.0.0.1:26542;http=127.0.0.1:26543`
    #: （只有 HY2 客户端角色有；其它内核 / 服务端角色留空）
    listen: str = ""
    #: `listen` 的结构化形式 `{协议: host:port}`（落库只存紧凑串，这里给调用方用）
    listen_ports: dict = field(default_factory=dict)
    #: 当前公网域名。**只有隧道类项目（argo）会填**，四个代理内核永远为空 ——
    #: 字段放在同一行里，`core.status` / `/api/cores` / 落库才是"同构"的一套模型，
    #: 不必为隧道再编一套平行结构（域名的唯一真源仍是 argo 自己的 `status`）。
    domain: str = ""
    #: 健康度：ok / failed / half_installed / unknown（见 `health_state()`）。
    #: 与 `installed` **分开**：卸载到一半时 installed 可能仍是 False，但 health 必须是
    #: half_installed —— 否则前端只能显示"未安装"，用户看不出还有残留要清。
    state_health: str = HEALTH_UNKNOWN
    #: 一句话说明 health 为什么是这个值（空的 = 正常，无需解释）。
    health_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id, "role": self.role,
            "installed": self.installed, "install_dir": self.install_dir,
            "config_path": self.config_path,
            "project_version": self.project_version or None,
            "engine_version": self.engine_version or None,
            "service_name": self.service_name or None,
            "service_status": self.service_status or None,
            "unit": self.unit or self.service_name or None,
            "enabled": self.enabled,
            "listen": self.listen or None,
            "listen_ports": dict(self.listen_ports or {}),
            "domain": self.domain or None,
            "protocols": self.protocols,
            "config_valid": self.config_valid,
            "last_error": self.last_error or None,
            "status_note": self.note or None,
            "state_health": self.state_health,
            "health_reason": self.health_reason or None,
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


def _xray_server_binary(install_dir: str) -> str:
    """服务端角色的内核二进制：优先安装目录里的 `xrayls`。

    为什么不再对 `/root/catmi/xray` 回退到 `/usr/local/bin/xray`：那是**另一套**
    （官方 xray-core）二进制，混在一起会让"catmi 这套卸干净了没有"失去判据 ——
    RN 上 xrayls 被删后，旧逻辑靠 /usr/local/bin/xray 仍然报"已安装"。
    非 catmi 布局（/opt/xray、/usr/local/etc/xray）才允许回退到系统路径。
    """
    for cand in (os.path.join(install_dir, "xrayls") if install_dir else "",
                 os.path.join(install_dir, "xray") if install_dir else ""):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    if install_dir and not install_dir.startswith("/root/catmi/"):
        for cand in ("/usr/local/bin/xray", "/usr/bin/xray"):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return ""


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
    binary = _xray_server_binary(d)
    # 「装了」= 配置在 **且** 内核二进制在。旧口径只看 conf 目录，于是 RN 上
    # 2026-12-07 卸载把 xrayls 二进制删掉后，PCC 仍显示「已安装」—— 半成品被
    # 当成正常安装，这正是用户报告"看不出删到一半"的根因之一。
    rep.installed = bool((conf_dir or conf_file) and binary)
    if not rep.installed:
        # 装没装判失败时**仍要**把单元与健康度算出来：half_installed 必须可见。
        for unit in ("xrayls.service", "xray.service"):
            if systemd_exists(unit):
                rep.service_name = unit
                rep.service_status = systemd_state(unit)
                rep.unit = unit
                break
        rep.state_health, rep.health_reason = health_state(
            unit=rep.service_name, unit_exists=bool(rep.service_name),
            unit_state=rep.service_status, binary=binary, install_dir=d)
        return rep

    rep.project_version = _first_line(_read(os.path.join(d, ".panel", "VERSION")))
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = (_version_regex(out, r"Xray\s+([0-9][0-9A-Za-z.\-]+)")
                              or _first_line(out))
        if not rep.engine_version:
            rep.last_error = "xray binary present but 'version' produced no output"
    else:
        rep.last_error = "xray binary not found in install dir or PATH"

    unit_exists = False
    for unit in ("xrayls.service", "xray.service"):
        if systemd_exists(unit):
            unit_exists = True
            rep.service_name = unit
            rep.service_status = systemd_state(unit)
            if rep.service_status in ("active", "failed"):
                break
    rep.unit = rep.service_name
    rep.state_health, rep.health_reason = health_state(
        unit=rep.service_name, unit_exists=unit_exists,
        unit_state=rep.service_status, binary=binary, install_dir=d)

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
            _extra = {"listen": ib.get("listen"), "flow": _xray_flow(ib)}
            _extra.update(_xray_stream_extra(stream))
            rep.nodes.append(_node(
                "xray", "server", key, name=tag, protocol=protocol, transport=network,
                security=security, port=ib.get("port"),
                address=ib.get("listen") or "0.0.0.0",
                status="", source=path,
                extra=_extra))
    rep.protocols = sorted(protos)
    return rep


def _xray_flow(inbound: dict) -> str:
    clients = ((inbound.get("settings") or {}).get("clients") or [])
    for c in clients:
        if isinstance(c, dict) and c.get("flow"):
            return str(c["flow"])
    return ""


def _xray_stream_extra(stream: dict) -> dict:
    """xray inbound 里 landing/Argo 需要的非密路径信息（只读）。"""
    stream = stream or {}
    tls = stream.get("tlsSettings") or {}
    xhttp = stream.get("xhttpSettings") or {}
    ws = stream.get("wsSettings") or {}
    upgrade = stream.get("httpupgradeSettings") or {}
    grpc = stream.get("grpcSettings") or {}
    path = (xhttp.get("path") or ws.get("path") or upgrade.get("path")
            or grpc.get("serviceName") or "")
    certs = []
    for c in (tls.get("certificates") or []):
        if isinstance(c, dict) and c.get("certificateFile"):
            certs.append(str(c["certificateFile"]))
    return {
        "path": str(path or ""),
        "sni": str(tls.get("serverName") or ""),
        "cert_files": certs,
    }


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
            rep.state_health, rep.health_reason = health_state(
                unit="xray-client.service", unit_exists=True,
                unit_state=systemd_state("xray-client.service"),
                binary=_xray_binary(d),
                install_dir=os.path.dirname("/usr/local/etc/xray/config.json"))
            rep.service_name = "xray-client.service"
            rep.service_status = systemd_state("xray-client.service")
        return rep
    rep.install_dir = d
    rep.project_version = _first_line(_read(os.path.join(d, "VERSION")))
    nodes_dir = _isdir(os.path.join(d, "nodes"))
    conf_dir = _isdir(os.path.join(d, "config"))
    rep.config_path = nodes_dir or conf_dir
    rep.installed = bool(nodes_dir or conf_dir or os.path.isdir(os.path.join(d, "bin")))
    binary = _xray_binary(d) or _exists(os.path.join(d, "bin", "xray"))
    unit_exists = False
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = _first_line(out)
    for unit in ("xray-client.service", "browser-dialer-panel.service"):
        if systemd_exists(unit):
            unit_exists = True
            if unit == "xray-client.service" or not rep.service_name:
                rep.service_name = unit if unit == "xray-client.service" else rep.service_name
            if not rep.service_name:
                rep.service_name = unit
            if unit == "xray-client.service":
                rep.service_status = systemd_state(unit)
                break
    if rep.service_name and not rep.service_status:
        rep.service_status = systemd_state(rep.service_name)
    rep.unit = rep.service_name
    rep.state_health, rep.health_reason = health_state(
        unit=rep.service_name, unit_exists=unit_exists,
        unit_state=rep.service_status, binary=binary, install_dir=d)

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

    Two shapes are in production, and both must work (RN 2026-12-08):
      * `conf/config.yaml` —— `listeners:` 顶格、listener 项也顶格（`- name:`）；
      * `conf/config.d/*.yaml` —— `listeners:` 顶格、listener 项缩进两格。
    所以"项缩进"是**第一次遇到的 `- ` 的缩进**，此后同缩进才是新 listener。

    Index-only convenience reader: it is NOT a YAML parser and it never writes
    configuration back.

    **嵌套列表不是新 item（52 节点事故的根因之一）**：一个 listener 里会有嵌套
    列表（`users:` 下的 `- uuid:`、`short-id:` 下的 `- 5f6ba8f…`、`alpn:` 下的
    `- h2`）。以前只要看见 `- ` 不管缩进就新开 item，于是 18 个 listener 被劈成
    34 个，多出来的孤儿 dict 没有 name/type/port，被当成节点（16 个幻影）。
    """
    out: list[dict] = []
    in_block = False
    cur: dict | None = None
    item_indent: int | None = None       # listener 项的缩进（首次 `- ` 决定）
    key_indent = 0                       # `listeners:` 自身的缩进

    def flush():
        nonlocal cur, item_indent
        if cur:
            out.append(cur)
        cur = None
        item_indent = None

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()

        if not in_block:
            if stripped.startswith("listeners:") and indent <= 1:
                key_indent = indent
                in_block = True
                continue
            continue

        if stripped.startswith("- "):
            if item_indent is None:
                item_indent = indent
            if indent == item_indent:
                flush()
                item_indent = indent
                cur = {}
                body = stripped[2:].strip()
                if ":" in body:
                    k, _, v = body.partition(":")
                    cur[k.strip()] = v.strip()
                continue
            # 更深的 `- …` = 当前 listener 的嵌套列表（users / alpn / short-id）
            continue

        if item_indent is None:
            # listeners: 之后、第一个项之前的键（罕见）→ 忽略
            continue
        if indent > item_indent and cur is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            cur.setdefault(k.strip(), v.strip())
            continue
        # 缩进回到 <= 项缩进、又不是列表项 → 块结束
        flush()
        in_block = False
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


def _mihomo_listener_meta(lst: dict) -> tuple[str, str, str]:
    """一个 listener 的 (协议, 传输, 安全) —— 按**它自己的字段**判，不只看 type。

    只看 type 会把所有 vless 都写成 reality、把所有 trojan 都写成 tls，
    于是订阅/节点表里的"安全"是错的（RN 实测：20006 TLS-WS 被记成 reality，
    20003 REALITY 被记成 tls）。判据都是文件里已有的键：
      * 传输：`network:`（ws/grpc/xhttp/h2）优先，其次 `ws-path:` / `grpc-*`；
      * 安全：`reality-config:` / `reality-opts:` → reality；
              `certificate:` / `private-key:` / `tls: true` → tls；
              hysteria2 / tuic / anytls 天生 TLS；其余 none。
    """
    protocol, transport, security = _mihomo_protocol_from_type(
        _yaml_scalar(lst.get("type", "")))
    net = _yaml_scalar(lst.get("network", "")).lower()
    if net in ("ws", "grpc", "h2", "xhttp", "tcp"):
        transport = net
    elif net == "http":
        transport = "h2"
    elif _yaml_scalar(lst.get("ws-path", "")):
        transport = "ws"
    keys = {str(k).lower() for k in lst}
    if "reality-config" in keys or "reality-opts" in keys:
        security = "reality"
    elif ("certificate" in keys or "private-key" in keys
          or _yaml_scalar(lst.get("tls", "")).lower() in ("true", "1", "yes")):
        security = "tls"
    elif protocol in ("hysteria2", "tuic", "anytls"):
        security = "tls"
    else:
        security = "none"
    return protocol, transport, security


def _mihomo_listener_extra(lst: dict) -> dict:
    """mihomo listener 的 path/sni/certificate（YAML 索引读取的扁平键）。"""
    lst = lst or {}
    path = (_yaml_scalar(lst.get("path", ""))
            or _yaml_scalar(lst.get("ws-path", ""))
            or _yaml_scalar(lst.get("http-path", ""))
            or _yaml_scalar(lst.get("grpc-service-name", ""))
            or _yaml_scalar(lst.get("service-name", "")))
    cert = _yaml_scalar(lst.get("certificate", ""))
    sni = (_yaml_scalar(lst.get("sni", ""))
           or _yaml_scalar(lst.get("server-name", "")))
    return {"path": str(path or ""), "sni": str(sni or ""),
            "cert_files": [cert] if cert else []}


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
        # 目录在、配置不在：可能只装了一半（安装中断），也可能卸载后剩的壳。
        _bin0 = _mihomo_binary(d)
        _u0 = ("mihomo.service" if role == "server" else "mihomo-client.service")
        _ue0 = systemd_exists(_u0)
        rep.service_name = _u0 if _ue0 else ""
        rep.service_status = systemd_state(_u0) if _ue0 else ""
        rep.unit = rep.service_name
        rep.state_health, rep.health_reason = health_state(
            unit=_u0, unit_exists=_ue0, unit_state=rep.service_status,
            binary=_bin0, install_dir=d)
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
    unit_exists = systemd_exists(unit)
    if unit_exists:
        rep.service_name = unit
        rep.service_status = systemd_state(unit)
    rep.unit = rep.service_name
    rep.state_health, rep.health_reason = health_state(
        unit=unit, unit_exists=unit_exists, unit_state=rep.service_status,
        binary=binary, install_dir=d)

    # listeners live in config.yaml; per-node fragments live in conf/config.d/
    listeners = _yaml_listeners(_read(rep.config_path))
    protos: set[str] = set()
    for lst in listeners:
        name = _yaml_scalar(lst.get("name", ""))
        t = _yaml_scalar(lst.get("type", ""))
        if not name:
            continue
        protocol, transport, security = _mihomo_listener_meta(lst)
        port = _int_or_none(_yaml_scalar(lst.get("port", "")))
        protos.add(protocol)
        rep.nodes.append(_node("mihomo", role, name, name=name, protocol=protocol,
                               transport=transport, security=security, port=port,
                               address=_yaml_scalar(lst.get("listen", "0.0.0.0")),
                               source=rep.config_path,
                               extra=_mihomo_listener_extra(lst)))
    if role == "server":
        frag_dir = _isdir(os.path.join(conf, "config.d"))
        if frag_dir:
            # 去重口径：**节点名**。以前拿文件名主干（"vless-01"）去和显示名
            # （"🇺🇸 M-VLESS01-REALITY"）比，永远比不中，于是同一批节点被数两遍
            # （RN：18 + 18 + 16 幻影 = 52）。片段文件里的 name 与 config.yaml
            # 完全一致，所以按 name 去重才是对的。
            seen_names = {_yaml_scalar(n.get("name") or n.get("node_key") or "")
                          for n in rep.nodes}
            seen_names.discard("")
            for path in sorted(glob.glob(os.path.join(frag_dir, "*.yaml"))):
                base = os.path.splitext(os.path.basename(path))[0]
                frag = _yaml_listeners(_read(path))
                # 只有真的解析出 listener（有 type 或 port）才算一个节点；
                # 解析不出内容的片段不再伪造一个同名节点（那是幻影来源之一）。
                frag = [lst for lst in frag
                        if _yaml_scalar(lst.get("type", ""))
                        or _yaml_scalar(lst.get("port", ""))]
                if not frag:
                    continue
                for lst in frag:
                    name = _yaml_scalar(lst.get("name", "")) or base
                    if name in seen_names:
                        continue
                    seen_names.add(name)
                    protocol, transport, security = _mihomo_listener_meta(lst)
                    protos.add(protocol)
                    rep.nodes.append(_node(
                        "mihomo", role, name, name=name, protocol=protocol,
                        transport=transport, security=security,
                        port=_int_or_none(_yaml_scalar(lst.get("port", ""))),
                        address=_yaml_scalar(lst.get("listen", "0.0.0.0")),
                        source=path, extra=_mihomo_listener_extra(lst)))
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
        _bin0 = _sb_binary(d)
        _u0 = "sing-box.service" if role == "server" else "sb-client.service"
        _ue0 = systemd_exists(_u0)
        rep.service_name = _u0 if _ue0 else ""
        rep.service_status = systemd_state(_u0) if _ue0 else ""
        rep.unit = rep.service_name
        rep.state_health, rep.health_reason = health_state(
            unit=_u0, unit_exists=_ue0, unit_state=rep.service_status,
            binary=_bin0, install_dir=d)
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
    unit_exists = systemd_exists(unit)
    if unit_exists:
        rep.service_name = unit
        rep.service_status = systemd_state(unit)
    rep.unit = rep.service_name
    rep.state_health, rep.health_reason = health_state(
        unit=unit, unit_exists=unit_exists, unit_state=rep.service_status,
        binary=binary, install_dir=d)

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
                _tr = ib.get("transport") if isinstance(ib.get("transport"), dict) else {}
                _cert = (tls.get("certificate_path") or tls.get("certificate") or ""
                         if isinstance(tls, dict) else "")
                rep.nodes.append(_node(
                    "sing-box", role, key, name=tag, protocol=proto,
                    transport=transport,
                    security=("tls" if tls.get("enabled") else
                              ("reality" if (tls.get("reality") or {}).get("enabled") else "none")),
                    address=str(ib.get("listen") or ""),
                    port=_int_or_none(ib.get("listen_port")), source=path,
                    extra={"path": str(_tr.get("path") or ""),
                           "sni": str(tls.get("server_name") or ""),
                           "cert_files": [str(_cert)] if _cert else []}))
    rep.protocols = sorted(p for p in protos if p)
    return rep


# =========================================================================== HYSTERIA2
HY2_DIRS = ["/root/catmi/hy2", "/etc/hysteria", "/opt/hysteria"]
HY2_CLIENT_DIRS = ["/root/catmi/hy2_client", "/root/hy2", "/etc/hysteria-client"]
#: 客户端角色的 systemd 单元（与内核 kctl.sh 部署出来的名字一致）
HY2_CLIENT_UNIT = "hysteria-client.service"
#: 客户端判定的最小事实数：目录 / 单元 / 配置 三条里满足两条即算装了
HY2_CLIENT_MIN_FACTS = 2


def _hy2_binary(extra_dir: str = "") -> str:
    for cand in ((os.path.join(extra_dir, "hysteria") if extra_dir else ""),
                 "/usr/local/bin/hysteria", "/usr/bin/hysteria"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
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



def _hy2_port_listening(port: int | None) -> bool | None:
    """只读检查 HY2 节点的 UDP 端口是否在监听（ss -lunp）。

    判不了（没有 ss / 命令失败）时返回 None，**不猜** True/False。
    """
    if not port:
        return None
    cmd = os.environ.get("PCC_SS_UDP_CMD", "ss")
    cmd = (cmd or "").strip()
    if not cmd or cmd.lower() in ("none", "off", "0"):
        return None
    argv = cmd.split() if " " in cmd else [cmd]
    code, out = run(argv + ["-lunp"], timeout=5)
    if code not in (0, 1) and not (out or "").strip():
        return None
    text = out or ""
    for line in text.splitlines():
        # ss 输出形如 "UNCONN 0 0 0.0.0.0:443 0.0.0.0:*"
        for tok in line.split():
            if tok.rsplit(":", 1)[-1].isdigit() and int(tok.rsplit(":", 1)[-1]) == int(port):
                # 确保是本地地址那一列，避免把远端端口误判成监听
                if ":" in tok:
                    return True
    # 命令跑了但没找到 → 没监听
    if code == 0:
        return False
    return None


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
        binary = _hy2_binary()
        # 不能只看 /etc/hysteria 目录在不在：PCC 自己的 install.sh 会预先创建
        # 这个目录（它是 unit 的 ReadWritePaths 挂载点）。只建了空目录不代表
        # 装了 HY2 —— 旧口径会让"刚装好 PCC、还没装内核"的机器显示 HY2 已安装。
        has_node_yaml = bool(nodes_dir and glob.glob(os.path.join(nodes_dir, "*.yaml")))
        has_unit = systemd_exists("hysteria-server.service") or \
            systemd_exists("hysteria-server@.service")
        rep.installed = bool(binary or cfg or has_node_yaml or has_unit)
        if not rep.installed:
            return rep
        panel = _exists("/root/catmi/hy2/hy2-panel-b.sh", "/usr/local/bin/catmihy2")
        if panel:
            rep.project_version = _version_regex(_read(panel), r"Version:\s*([0-9][0-9A-Za-z.\-]+)") \
                if panel.endswith(".sh") else ""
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
        any_unit = False
        if default_present and systemd_exists(unit):
            any_unit = True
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
            exists = systemd_exists(nunit)
            st = systemd_state(nunit) if exists else ""
            if st:
                any_unit = True
            nen = systemd_enabled(nunit) if exists else None
            # 节点端口是否真的在监听（UDP/QUIC）：只读 ss -lunp
            listening = _hy2_port_listening(port) if port else None
            rep.nodes.append(_node("hysteria2", role, base, name=base,
                                   protocol="hysteria2", transport="quic",
                                   security="tls", address=listen, port=port,
                                   status=st, source=path,
                                   extra={"unit": nunit,
                                          "enabled": nen,
                                          "port_listening": listening,
                                          "listening": listening,
                                          "port_open": listening}))
        if default_present:
            listen, port = _hy2_listen(cfg)
            dunit = "hysteria-server.service"
            dexists = systemd_exists(dunit)
            den = systemd_enabled(dunit) if dexists else rep.enabled
            dlisten = _hy2_port_listening(port) if port else None
            rep.nodes.append(_node("hysteria2", role, "default", name="default",
                                   protocol="hysteria2", transport="quic",
                                   security="tls", address=listen, port=port,
                                   status=rep.service_status, source=cfg,
                                   extra={"unit": dunit,
                                          "enabled": den,
                                          "port_listening": dlisten,
                                          "listening": dlisten,
                                          "port_open": dlisten}))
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
        rep.unit = rep.service_name
        rep.state_health, rep.health_reason = health_state(
            unit=rep.service_name, unit_exists=any_unit,
            unit_state=rep.service_status, binary=binary,
            install_dir=rep.install_dir)
        m = re.search(r"Version:\s*([0-9][0-9A-Za-z.\-]+)", _read(_exists(
            "/root/catmi/hy2/hy2-panel-b.sh") or ""))
        if m:
            rep.project_version = m.group(1)
        return rep

    # ---- client
    # 判定口径：**以机器上的事实为准**（三选二）。
    #
    # 旧实现是 `installed = bool(current.yaml)`（只看一个配置文件），后果就是用户
    # 报告的那个 bug：客户端明明装着（目录在、`hysteria-client.service` active、
    # socks5/http 端口在听），`GET /api/cores` 却报 `installed=false`，
    # 于是「安装缺失」把它当缺的、工作区入口也不给。
    #
    # 三条事实各自独立成立：
    #   dir    → 客户端安装目录（`/root/catmi/hy2_client` 等）
    #   unit   → `hysteria-client.service` 单元存在
    #   config → 目录里的 `current.yaml` / `config.yaml`
    # 满足其中任意两条即视为已安装。只有服务端目录（`/root/catmi/hy2`）时三条全不成立，
    # 仍然显示未安装 —— **不因为看到服务端就误判成装了客户端**。
    d = _isdir(*HY2_CLIENT_DIRS)
    unit = HY2_CLIENT_UNIT
    current = _exists(os.path.join(d, "current.yaml"), os.path.join(d, "config.yaml")) if d else ""
    unit_present = systemd_exists(unit)
    facts = {"dir": bool(d), "unit": unit_present, "config": bool(current)}
    rep.install_dir = d
    rep.config_path = current or d
    rep.installed = sum(1 for ok in facts.values() if ok) >= HY2_CLIENT_MIN_FACTS
    if not rep.installed:
        # 三条事实不齐：可能只装了一半（例如单元删了、目录还在），health 必须照报。
        rep.service_name = unit if unit_present else ""
        rep.service_status = systemd_state(unit) if unit_present else ""
        rep.unit = rep.service_name
        # 只看客户端目录里的 hysteria：/usr/local/bin/hysteria 是**服务端**的，
        # 拿它当"客户端安装痕迹"会把纯服务端机器误判成 half_installed。
        rep.state_health, rep.health_reason = health_state(
            unit=unit, unit_exists=unit_present, unit_state=rep.service_status,
            binary=(_hy2_binary(d) if d else ""), install_dir=d)
        return rep
    rep.unit = unit if unit_present else ""
    # `enabled`：是否开机自启（systemd 不可用时为 None，前端按"未知"渲染，不猜）
    rep.enabled = systemd_enabled(unit) if unit_present else None
    if not current:
        # 三选二里"没有配置文件"的那条路：如实说明为什么读不到端口
        rep.note = ("检测到客户端目录与 systemd 单元，但没有找到 current.yaml / config.yaml，"
                    "所以读不到 socks5/http 监听端口。")
    # 版本：先看客户端目录自带的二进制，再退回系统 PATH
    binary = _hy2_binary(d)
    if binary:
        _, out = run([binary, "version"], timeout=8)
        rep.engine_version = (
            _version_regex(out, r"(?:Version|version)\s*:?\s*(v?[0-9][0-9A-Za-z.\-]*)")
            or _version_regex(out, r"(v[0-9]+\.[0-9]+\.[0-9]+)"))
    else:
        rep.last_error = "hysteria binary not found"
    if unit_present:
        rep.service_name = unit
        rep.service_status = systemd_state(unit)
    # 局域网接入：客户端在本机开 socks5 / http 端口给本机软件用（服务端角色没有这一段）
    rep.listen, rep.listen_ports = _hy2_client_listen(current)
    nodes_dir = _isdir(os.path.join(d, "nodes")) if d else ""
    for path in sorted(glob.glob(os.path.join(nodes_dir or "", "*.yaml"))):
        base = os.path.splitext(os.path.basename(path))[0]
        rep.nodes.append(_node("hysteria2", "client", base, name=base,
                               protocol="hysteria2", transport="quic", security="tls",
                               source=path))
    if current:
        socks_host, _, socks_port = (rep.listen_ports.get("socks5") or "").rpartition(":")
        rep.nodes.append(_node("hysteria2", "client", "current", name="current",
                               protocol="hysteria2", transport="quic", security="tls",
                               source=current,
                               status=rep.service_status,
                               address=socks_host, port=_int_or_none(socks_port),
                               extra={"listen": rep.listen,
                                      "socks5": rep.listen_ports.get("socks5", ""),
                                      "http": rep.listen_ports.get("http", "")}))
    rep.protocols = ["hysteria2"]
    rep.unit = rep.service_name or (unit if unit_present else "")
    rep.state_health, rep.health_reason = health_state(
        unit=unit, unit_exists=unit_present, unit_state=rep.service_status,
        binary=binary, install_dir=d)
    return rep


def _hy2_client_listen(path: str) -> tuple[str, dict]:
    """客户端配置里的 `socks5:` / `http:` 监听（= 「局域网接入」那两个端口）。

    返回 `(紧凑串, {协议: host:port})`。紧凑串形如
    `socks5=127.0.0.1:26542;http=127.0.0.1:26543`：一行能进 SQLite 的 TEXT 列、
    也是日志里人能读的形状；前端 `parseHy2ClientListen()` 按同一口径解析。
    """
    text = _read(path)
    ports: dict[str, str] = {}
    block = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # 顶层块开关：`socks5:` / `http:` —— 两者都是"本机代理端口"
        if not line[:1].isspace() and ":" in line:
            head = line.split(":", 1)[0].strip()
            block = head if head in ("socks5", "http") else ""
            continue
        if block and line.strip().startswith("listen:"):
            addr = _yaml_scalar(line.strip().split(":", 1)[1])
            if addr and block not in ports:
                ports[block] = addr
    return ";".join(f"{k}={v}" for k, v in ports.items()), ports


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


# =========================================================================== ARGO（隧道管理）
#: Argo 是**隧道管理**项目（cloudflared），不是代理内核：它没有节点、没有协议，
#: 只有一条公网隧道。但它的机器契约与四内核同构（`kctl.sh` + 单行 JSON 信封 +
#: `capabilities` 真判据），所以探测也走同一条路 —— **只调 kctl**，绝不读
#: `/var/lib/argo/*`、绝不猜能力（argo `docs/PCC-INTEGRATION.md` §1 铁律）。
#:
#: 安装根：契约固定 `/opt/argo`（`kctl.sh` 落 `/opt/argo/kctl.sh`）。PCC 侧用
#: `ARGO_ROOT` 覆盖（argo 自己用 `ARGO_PREFIX`，两个都认，顺序见 `argo_root()`）。
ARGO_DEFAULT_ROOT = "/opt/argo"
ARGO_KCTL_NAME = "kctl.sh"
ARGO_DEFAULT_UNIT = "argo-tunnel.service"


def argo_root() -> str:
    """Argo 安装根：`ARGO_ROOT`（PCC 侧覆盖）> `ARGO_PREFIX`（argo 自己的变量）> `/opt/argo`。"""
    for key in ("ARGO_ROOT", "ARGO_PREFIX"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            return raw.rstrip("/") or "/"
    return ARGO_DEFAULT_ROOT


def argo_kctl_path() -> str:
    """`<root>/kctl.sh` —— "装没装"的唯一判据（文件在 = 项目已落盘）。"""
    return os.path.join(argo_root(), ARGO_KCTL_NAME)


def argo_json(args: list[str], timeout: float = 8.0,
              env: dict | None = None) -> dict:
    """跑一次 `kctl.sh <args> --json`，返回解析后的**信封**（含 `_rc`）。

    `--json` 由这里统一追加（PCC 永远拿机器格式）。未安装 / 超时 / 跑不起来 /
    没有 JSON 一律返回 `{"ok": False, "code": ...}` —— **绝不编造**成功。
    只认 stdout 里最后一个 `{...}` 行：argo 约定 stdout 单行，但容忍日志噪声在前。

    `env` 是**追加**给子进程的环境变量（如 `ARGO_TUNNEL_TOKEN`）：token 因此可以
    不进 argv（进程列表里看不到凭据）。注意这里**不改** `os.environ`：
    服务端是多线程的，改全局环境会让别的请求跟着变。
    """
    kctl = argo_kctl_path()
    if not os.path.isfile(kctl):
        return {"ok": False, "code": "NOT_INSTALLED",
                "message": f"Argo 未安装：{kctl} 不存在",
                "_rc": 127, "_argv": [kctl, *args, "--json"]}
    argv = ["bash", kctl, *[str(a) for a in args], "--json"]
    child_env = None
    if env:
        child_env = os.environ.copy()
        child_env.update({str(k): str(v) for k, v in env.items()})
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace", env=child_env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "TIMEOUT",
                "message": f"kctl {' '.join(args)} 超时（{timeout}s）",
                "_rc": 124, "_argv": argv}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "EXEC_FAILED",
                "message": f"{type(e).__name__}: {e}", "_rc": 1, "_argv": argv}
    for line in reversed((p.stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return {**doc, "_rc": p.returncode, "_argv": argv,
                    "ok": bool(doc.get("ok", p.returncode == 0))}
    tail = (p.stderr or p.stdout or "").strip()[-200:]
    return {"ok": False, "code": "NO_JSON",
            "message": f"kctl 没有输出 JSON（rc={p.returncode}）: {tail}",
            "_rc": p.returncode, "_argv": argv}


def probe_argo() -> CoreReport:
    """Argo 隧道：装没装 / 在不在跑 / 当前域名 / cloudflared 版本。

    与四内核 probe **同构**：一次探测把 `installed / service_status / domain /
    last_error` 都填出来，落进 `cores` 表（`core.status` 与「节点页」因此都能看到
    一条 "Argo 隧道"）。判定只有一条：`/opt/argo/kctl.sh` 在不在 —— 其余读数全部
    来自 argo 自己的 `version` / `status`，PCC 不复制它的状态机。
    """
    rep = CoreReport("argo", "server")
    kctl = argo_kctl_path()
    if not os.path.isfile(kctl):
        # 没装：installed=False，其余留空。**不猜**"可能在跑"。
        return rep
    rep.install_dir = argo_root()
    rep.service_name = ARGO_DEFAULT_UNIT
    rep.unit = ARGO_DEFAULT_UNIT

    ver = argo_json(["version"], timeout=8)
    st = argo_json(["status"], timeout=8)
    if not (ver.get("ok") or st.get("ok")):
        # kctl 在、但跑不起来：这是"半安装/损坏"，必须可见，而不是报"已安装正常"。
        rep.installed = True
        rep.state_health = HEALTH_HALF
        rep.health_reason = ("kctl.sh 在，但跑不起来："
                             + str(ver.get("message") or st.get("message") or "未知原因"))
        rep.last_error = rep.health_reason
        return rep

    rep.installed = True
    vdata = ver.get("data") if isinstance(ver.get("data"), dict) else {}
    rep.project_version = str(vdata.get("version") or "")
    unit = str(vdata.get("unit") or "")
    if unit:
        rep.service_name = rep.unit = unit
    cf = vdata.get("cloudflared") if isinstance(vdata.get("cloudflared"), dict) else {}
    cf_installed = bool(cf.get("installed"))
    cf_path = str(cf.get("path") or "")
    if cf.get("version"):
        rep.engine_version = str(cf.get("version"))

    sdata = st.get("data") if isinstance(st.get("data"), dict) else {}
    # F-1（R3-A，2026-12-12）：**status 读不到 ≠ 隧道已停止**。
    #
    # 老实现无论 `status` 成没成功都往下走 `"active" if running else "inactive"`，
    # 于是 `version` 成功、`status` 失败时 running=None → 写出
    # `service_status="inactive"`，面板显示"已停止"，而 systemd 里单元明明是
    # active（用户实测复现）。契约要求：只有 status 读不到时 → `state_health`
    # 半可用 + `health_reason` 写清原因，**不许**写 inactive；上一轮的
    # domain/last_error 也不许留着冒充这一次的读数。
    if not st.get("ok"):
        rep.service_status = ""           # 不知道，不是"已停止"（前端显示「未知」）
        rep.domain = ""
        rep.state_health = HEALTH_HALF
        rep.health_reason = ("argo status 读不到："
                             + str(st.get("message") or st.get("code") or "未知原因"))
        rep.last_error = ""
        rep.note = ("「跑没跑」看 systemd 的 "
                    f"{rep.unit or ARGO_DEFAULT_UNIT}；隧道自身的域名/重连数这次没读出来")
        return rep

    running = sdata.get("running")
    if running is None:
        # status 回了、但没有 running 字段（老版本 / 半截回执）：同样不编"已停止"。
        rep.service_status = ""
        rep.state_health = HEALTH_HALF
        rep.health_reason = "argo status 回执里没有 running 字段，隧道状态判不了"
        return rep
    rep.service_status = "active" if running else "inactive"
    rep.domain = str(sdata.get("domain") or "")
    err = sdata.get("last_error")
    if isinstance(err, dict) and (err.get("message") or err.get("code")):
        rep.last_error = " ".join(str(x) for x in
                                  (err.get("code"), err.get("message")) if x)[:400]
    # 域名过期（quick 隧道重建后旧域名会失效）→ 中性「说明」，不是错误
    if rep.domain and sdata.get("stale"):
        age = sdata.get("domain_age_s")
        rep.note = ("当前域名已过期/可能失效"
                    + (f"（{int(age)}s 前取得）" if isinstance(age, (int, float)) else "")
                    + "；quick 隧道重建后域名会变，建议重启并重新同步订阅")
    elif rep.domain:
        rep.note = f"当前域名 {rep.domain}（模式 {sdata.get('mode') or '—'}）"

    # 健康度：cloudflared 缺失 = 这套安装不完整（契约：tunnel.start 要如实 false）
    if not cf_installed:
        rep.state_health = HEALTH_HALF
        rep.health_reason = "cloudflared 未安装（argo 的 tunnel.start 会如实拒绝；跑 install.sh）"
    elif (systemd_state(rep.unit or ARGO_DEFAULT_UNIT) == "failed"):
        rep.state_health = HEALTH_FAILED
        rep.health_reason = f"单元 {rep.unit or ARGO_DEFAULT_UNIT} 处于 failed"
    else:
        rep.state_health = HEALTH_OK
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
    # Argo 是隧道管理（非内核），没有节点/协议，但探测口径与四内核同构：
    # installed / state / domain / last_error 都在这份 CoreReport 里。
    ("argo", "server"): probe_argo,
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
        # 「开机自启」统一在这里补一次：各 probe 只负责登记 unit 名，不必各写一份
        # `systemctl is-enabled`（一处实现，四个内核口径一致；读不到就保持 None）。
        if rep.enabled is None and rep.service_name:
            rep.enabled = systemd_enabled(rep.service_name)
        # HY2 例外：主单元不跑流量，节点在 @实例上。按实例汇总，别拿主单元当答案。
        if pid == "hysteria2" and role == "server":
            inst = hy2_node_instances()
            if inst:
                vals = [i.get("enabled") for i in inst]
                if any(v is True for v in vals):
                    rep.enabled = True
                elif all(v is False for v in vals):
                    rep.enabled = False
                else:
                    rep.enabled = None      # 判不了就说判不了，不当成 False
                # probe 可能已经讲过"实例 vs 默认单元"这件事，别把同一句话说两遍。
                if "节点实例" not in (rep.note or ""):
                    summary = hy2_instances_summary(inst)
                    rep.note = (rep.note + "；" + summary) if rep.note else summary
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
# 目录与规则唯一真源在 cert_preflight（certs.py 也引用同一份）。
# 以前这里和 certs.py 各写一份，结果两边漏的目录不同、下拉看不全。
#: 仅在源码被单独拼进远端 payload 且注入模块失败时使用的兜底清单；
#: 正常（包内 import / inventory 注入 cert_preflight）走 cert_preflight 的唯一真源。
_FALLBACK_CERT_SCAN_DIRS = [
    "/home/web/certs", "/etc/nginx/certs", "/root/catmi/certs",
    "/root/catmi/xray/certs", "/root/catmi/mihomo/certs",
    "/root/catmi/mihomo/conf/certs", "/root/catmi/sing-box/cert",
    "/root/catmi/sing-box/certs", "/root/catmi/hy2/certmeta",
    "/root/catmi/hy2/certs", "/root/catmi/cloudflare/certs",
    "/etc/letsencrypt/live/*", "/root/.acme.sh/*",
    "/etc/hysteria", "/etc/v2ray-agent/tls",
]
if cert_preflight is not None:
    CERT_SCAN_DIRS = list(cert_preflight.CERT_SCAN_DIRS)
    CERT_SKIP_NAMES = cert_preflight.CERT_SKIP_NAMES
    CERT_EXT = cert_preflight.CERT_EXT
else:
    CERT_SCAN_DIRS = list(_FALLBACK_CERT_SCAN_DIRS)
    CERT_SKIP_NAMES = ("ca-certificates.crt", "ca-bundle.crt", "tls-ca-bundle.pem")
    CERT_EXT = (".crt", ".pem", ".cer")
KEY_EXT = (".key", ".pem")


def _cert_domain(path: str) -> dict:
    """用 openssl 读证书的 CN/SAN 与到期时间（只读）。"""
    info = {"domain": "", "domains": [], "expires_at": None, "trusted": False,
            "self_signed": None}
    code, out = run(["openssl", "x509", "-in", path, "-noout", "-subject",
                     "-enddate", "-ext", "subjectAltName"], timeout=6)
    if code != 0:
        return info
    text = out or ""
    # 域名**必须是真域名**。CN 写成 "common name"/"localhost" 的自签证书会把这两个词
    # 原样吐出来，写进客户端就成了伪 SNI（mihomo 内核那边踩过同一个坑，见
    # mihomo--core/src/conf/all.sh 的 find_cert：域名一律从证书内容里读 + 正则校验）。
    # 多 SAN 证书必须遍历**全部** SAN（以前只取第一个，第二个域名会被判成"没证书"）；
    # 通配符只接受单层最左 `*.example.com`，不接受 `*` 出现在别处。
    dns = [x.strip().strip('"').lower() for x in re.findall(r"DNS:([^,\s]+)", text)]
    good = [d for d in dns if CERT_DOMAIN_RE.match(d)]
    if good:
        info["domains"] = good
        info["domain"] = good[0]
    else:
        mm = re.search(r"CN\s*=\s*([^,\n]+)", text)
        cand = mm.group(1).strip().strip('"').lower() if mm else ""
        if cand and CERT_DOMAIN_RE.match(cand):
            info["domain"] = cand
            info["domains"] = [cand]
    m = re.search(r"notAfter\s*=\s*(.+)", text)
    if m:
        info["expires_at"] = m.group(1).strip()
    if re.search(r"CA:(TRUE|true)", text):
        info["self_signed"] = True
    return info


#: 证书域名只认这种形状（拒绝 "common name" / "localhost" 这类 CN）；
#: 允许最左一层通配符（*.example.com），其它位置出现 * 一律拒绝。
CERT_DOMAIN_RE = re.compile(
    r"^(\*\.)?[a-z0-9]([a-z0-9._-]*[a-z0-9])?\.[a-z]{2,}$")


def _pem_kind(path: str) -> str:
    """按**文件内容**判它是证书还是私钥（只读前 400 字节）。

    为什么不信文件名（mihomo 内核的教训，`all.sh` 的 find_cert 注释原文）：
      `x.com_cert.pem` 带 `.pem` 后缀，按后缀会被当成私钥选进去，
      内核报 "failed to find any PEM data in certificate input"；
      而 `_cert.pem` / `_key.pem` 这种命名光看名字根本分不清。
    """
    try:
        with open(path, "rb") as fh:  # noqa: PTH123 - 路径来自扫描结果，只读
            head = fh.read(400).decode("utf-8", "replace")
    except OSError:
        return ""
    if "BEGIN CERTIFICATE" in head:
        return "cert"
    if "PRIVATE KEY" in head:
        return "key"
    return ""


def _cert_pair_stem(path: str) -> str:
    """配对用的归一化名字：去掉 cert-/编号/_cert.pem/_key.pem/扩展名后小写。

    对齐 mihomo 的 name_of()：
      cert-bing.com.crt          → bing.com
      cert-01-cert-x.com.crt     → 01-cert-x.com 与 cert-01-key-x.com.key 同名侧对齐
      x.com_cert.pem             → x.com
    """
    b = os.path.basename(path)
    b = re.sub(r"^cert-\d+-cert-", "cert-", b)
    b = re.sub(r"^cert-", "", b)
    b = re.sub(r"^key-\d+-", "", b)
    b = re.sub(r"^key-", "", b)
    b = re.sub(r"_cert\.pem$", "", b)
    b = re.sub(r"_key\.pem$", "", b)
    b = re.sub(r"\.(crt|pem|key)$", "", b)
    # 编号前缀两侧对齐（cert-01-cert-x.com vs cert-01-key-x.com）
    b = re.sub(r"^\d+-cert-", "", b)
    b = re.sub(r"^\d+-key-", "", b)
    return b.lower()


def _samestem_keys(cert_path: str, want: str) -> list[str]:
    """给一张证书找"同名"的私钥候选（只回文件路径，内容校验由调用方做）。

    规则照 mihomo 的 `find_cert`（它是四核里踩坑最多的那份实现）：
      1) 同一目录里扫一遍，把归一化名字相同的文件都当候选（优先 .key，再 .pem）；
      2) 兜底清单：`<stem>.key`、`<stem>-key.pem`、`<name 里的 cert→key>.<ext>`、`.crt→.key`。
    """
    d = os.path.dirname(cert_path)
    cands: list[str] = []
    try:
        for name in sorted(os.listdir(d)):
            full = os.path.join(d, name)
            if not os.path.isfile(full) or full == cert_path:
                continue
            if not full.lower().endswith((".key", ".pem")):
                continue
            if _cert_pair_stem(full) == want:
                cands.append(full)
    except OSError:
        pass
    stem = os.path.splitext(cert_path)[0]
    base = os.path.basename(stem)
    cands += [stem + ".key", stem + "-key.pem",
              os.path.join(d, base.replace("cert", "key")) + ".key",
              cert_path.replace(".crt", ".key")]
    # .key 优先（.pem 里更容易混进另一张证书）
    return sorted(cands, key=lambda p: (not p.endswith(".key"), p))


def _spki_match_fallback(cert_path: str, key_path: str) -> bool:
    """独立运行（没有 cert_preflight 模块）时的 SPKI SHA256 配对判断。"""
    def _run(argv, inp=None):
        try:
            p = subprocess.run(argv, input=inp, capture_output=True, timeout=8)
            return p.returncode, p.stdout
        except (OSError, subprocess.TimeoutExpired):
            return 1, b""
    rc, pub = _run(["openssl", "x509", "-in", cert_path, "-noout", "-pubkey"])
    if rc != 0 or not pub:
        return False
    rc, a = _run(["openssl", "pkey", "-pubin", "-outform", "DER"], pub)
    if rc != 0 or not a:
        return False
    rc, b = _run(["openssl", "pkey", "-in", key_path, "-pubout", "-outform", "DER"])
    return rc == 0 and bool(b) and a == b


def scan_certs() -> list[dict]:
    """列出本机可用证书（域名 / 证书 / 私钥 / 到期）。纯只读。"""
    import glob as _glob
    seen = set()
    out: list[dict] = []
    # 统一清单里有 `/etc/letsencrypt/live/*`、`/root/.acme.sh/*` 这类通配目录；
    # 以前直接 os.path.isdir() 永远为假 → inventory 的 certs 表看不到 LE/acme。
    dirs: list[str] = []
    for base in CERT_SCAN_DIRS:
        if any(ch in base for ch in "*?["):
            dirs.extend(g for g in sorted(_glob.glob(base)) if os.path.isdir(g))
        elif os.path.isdir(base) and base not in dirs:
            dirs.append(base)
    for base in dirs:
        for path in sorted(_glob.glob(os.path.join(base, "**", "*"), recursive=True)):
            if not os.path.isfile(path):
                continue
            if not path.lower().endswith(CERT_EXT):
                continue
            if os.path.getsize(path) > 512 * 1024:
                continue
            if os.path.basename(path).lower() in CERT_SKIP_NAMES:
                continue
            # **按内容**判这是不是证书（不信文件名）：`.pem` 既可能是证书也可能是私钥，
            # `x.com_cert.pem` 更是陷阱（详见 `_pem_kind` 的注释）。
            if _pem_kind(path) != "cert":
                continue
            info = _cert_domain(path)
            domain = info["domain"]
            if not domain or (domain, path) in seen:
                continue
            seen.add((domain, path))
            # 找配对私钥：先按**归一化名字**在同一批文件里找（mihomo 的 name_of 规则），
            # 再退回几条常见候选名。全都要求"内容里真有 PRIVATE KEY"。
            key = ""
            want = _cert_pair_stem(path)
            for cand in _samestem_keys(path, want):
                _match = (cert_preflight.spki_match if cert_preflight is not None
                          else _spki_match_fallback)
                if _pem_kind(cand) == "key" and _match(path, cand):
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


# =========================================================================== 监听端口
# 用户问题（原话）："SB 和 M 做得不错，我能看见局域网设备连接的端口，但 HY2 和 X 看不见；
# X 我到它的专有面板上可以看见。你是通过读它的客户端配置文件获取端口吗？"
#
# 诚实回答：**以前是**。`lan.py` 只看配置文件，从不看真实监听，所以
#   * 配置里没有 inbound（或配置路径解析错到空目录）→ 页面就是空的，哪怕进程正在监听；
#   * 配置写 0.0.0.0 但进程其实只听回环 → 页面显示"已开放"。
# 这节的 `listeners()` 提供**真实监听**（ss），由 lan.entry() 作为第一优先级使用，
# 配置文件降级成兜底说明。仍然全程只读：只跑 `ss -lntp` 与读 /proc/<pid>/。
#
# 匹配"这个监听属于哪个内核"必须可判定，否则会把系统里其它 xray 实例算进来：
#   1) 进程 cgroup 里出现该内核的单元名（最准：`/system.slice/xray-client.service`）
#   2) 进程 exe/cmdline 落在该内核的安装目录下（/opt/sb-client、/root/catmi/*-client…）
#   3) 进程名匹配 且 该内核的单元确实存在（没有单元就绝不算，测试与容器里都稳定）
# 三条都不中 → 不认领。宁可显示"配置兜底"，也不张冠李戴。

#: 进程名别名（ss 的 comm 会截断到 15 字符，所以用 startswith）
KERNEL_PROC_ALIASES = {
    "mihomo": ("mihomo",),
    "sing-box": ("sing-box", "singbox"),
    "xray": ("xray", "xrayls"),
    "hysteria2": ("hysteria",),
}

#: 实机安装落点（读进程 exe 用；顺序即优先级）
INSTALL_HINTS = {
    "mihomo": ("/root/catmi/mihomo-client", "/root/catmi/mihomo", "/opt/mihomo"),
    "sing-box": ("/opt/sb-client", "/root/catmi/sing-box", "/etc/sing-box"),
    "xray": ("/opt/xray-browser-dialer", "/root/catmi/xray", "/opt/xray"),
    "hysteria2": ("/root/catmi/hy2_client", "/usr/local/bin"),
}

_SS_CACHE: dict = {"at": 0.0, "rows": []}
_SS_TTL = 5.0


def _split_endpoint(value: str) -> tuple[str, int]:
    """``192.0.2.20:10809`` / ``*:7890`` / ``[::]:443`` / ``127.0.0.53%lo:53``。"""
    text = (value or "").strip()
    if text.startswith("["):
        host, _, port = text.rpartition("]:")
        host = host.lstrip("[")
    else:
        host, _, port = text.rpartition(":")
    host = host.split("%", 1)[0].strip()          # 去掉 %lo 之类的作用域后缀
    try:
        return host, int(port)
    except ValueError:
        return host, 0


#: 一行可能挂多个进程（nginx worker）：第一个是 users:((，后续是 ,(
_SS_PROC_RE = re.compile(r'(?:users:\(\(|,\()"([^"]+)",pid=(\d+)')


def parse_ss(text: str) -> list[dict]:
    """解析 ``ss -lntp`` 输出为监听行（纯函数，测试直接喂文本）。

    返回 ``[{host, port, process, pid, wildcard, local}]``；一行可能挂多个进程
    （nginx worker），每个进程单独展开，因为"哪个进程在听"才是归属证据。
    """
    out: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("State") or line.startswith("Netid"):
            continue
        cols = line.split()
        if len(cols) < 4:
            continue
        if not cols[0].upper().startswith(("LISTEN", "UNCONN")):
            continue
        local = cols[3]
        host, port = _split_endpoint(local)
        if not port:
            continue
        wildcard = host in ("*", "0.0.0.0", "::", "")
        procs = _SS_PROC_RE.findall(line)
        if not procs:
            out.append({"host": host, "port": port, "process": "", "pid": 0,
                        "wildcard": wildcard, "local": local})
            continue
        for name, pid in procs:
            out.append({"host": host, "port": port, "process": name,
                        "pid": int(pid), "wildcard": wildcard, "local": local})
    return out


def proc_info(pid: int) -> dict:
    """只读拿进程身份：exe 软链、cmdline、cgroup（用来判定归属哪个单元）。"""
    if not pid:
        return {"exe": "", "cmdline": "", "cgroup": ""}
    exe = cmdline = cgroup = ""
    try:
        exe = os.path.realpath(f"/proc/{int(pid)}/exe")
    except OSError:
        exe = ""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        cmdline = ""
    try:
        with open(f"/proc/{int(pid)}/cgroup", "r", encoding="utf-8", errors="replace") as fh:
            cgroup = fh.read().strip()
    except OSError:
        cgroup = ""
    return {"exe": exe, "cmdline": cmdline, "cgroup": cgroup}


def listeners(force: bool = False) -> list[dict]:
    """真实 TCP 监听（``ss -lntp``）。``PCC_SS_CMD`` 可覆盖命令，``none`` 表示禁用。"""
    cmd = os.environ.get("PCC_SS_CMD")
    if cmd is None:
        cmd = "ss"
    cmd = cmd.strip()
    if not cmd or cmd.lower() in ("none", "off", "0"):
        return []
    now = time.monotonic()
    if not force and _SS_CACHE["rows"] and now - _SS_CACHE["at"] < _SS_TTL:
        return list(_SS_CACHE["rows"])
    argv = cmd.split() if " " in cmd else [cmd]
    code, out = run(argv + ["-lntp"], timeout=5)
    if code != 0 and not out:
        rows: list[dict] = []
    else:
        rows = parse_ss(out)
    for row in rows:
        if row["pid"]:
            row.update({k: v for k, v in proc_info(row["pid"]).items()
                        if k not in row or not row.get(k)})
    _SS_CACHE["at"] = now
    _SS_CACHE["rows"] = rows
    return list(rows)


def _matches_install_hint(exe: str, hints: list[str]) -> str:
    """进程 exe 是否落在该内核的安装目录下。

    只看 exe，**不看 cmdline**：实测 CC 上 `python3 …/xbd-share.py`（cmdline 里带着
    /opt/xray-browser-dialer）会被误判成 xray 的代理入口 —— 那是配置分发面板的
    HTTP 端口，不是代理。
    """
    for hint in hints:
        base = (hint or "").rstrip("/")
        if not base:
            continue
        if exe == base or exe.startswith(base + "/"):
            return base
    return ""


def _cgroup_has_unit(cgroup: str, unit: str) -> bool:
    """cgroup 路径里是否**恰好**是某个单元。

    必须精确比对：`sb-client.service` 是 `sb-client-sub.service` 的前缀，
    用 `in` 判定会把 SB 的局域网订阅服务（9293）算成 sing-box 的代理入口。
    """
    if not cgroup or not unit:
        return False
    parts = re.split(r"[/:]", cgroup.strip())
    return unit in parts


def proc_owner(row: dict, kernel: str, units: list[str] | tuple[str, ...] = (),
               kernel_dir: str = "", unit_present: bool = False) -> str:
    """判定一条监听是否属于某个内核，返回归属证据（空串=不认领）。

    返回形如 ``cgroup:xray-client.service`` / ``path:/opt/sb-client`` / ``name:xray``。
    """
    cgroup = row.get("cgroup") or ""
    for unit in units or ():
        if _cgroup_has_unit(cgroup, unit):
            return f"cgroup:{unit}"
    hints = [kernel_dir] if kernel_dir else []
    hints += list(INSTALL_HINTS.get(kernel, ()))
    hit = _matches_install_hint(row.get("exe") or "", hints)
    if hit:
        return f"path:{hit}"
    name = (row.get("process") or "").lower()
    aliases = KERNEL_PROC_ALIASES.get(kernel, (kernel,))
    if unit_present and name and any(name.startswith(a) for a in aliases):
        return f"name:{name}"
    return ""


def listeners_for_kernel(kernel: str, units: list[str] | tuple[str, ...] = (),
                         kernel_dir: str = "", unit_present: bool = False) -> list[dict]:
    """该内核**真实在听**的 TCP 端点（只认有归属证据的）。"""
    out: list[dict] = []
    seen: set[tuple] = set()
    for row in listeners():
        owner = proc_owner(row, kernel, units, kernel_dir, unit_present)
        if not owner:
            continue
        key = (row["host"], row["port"])
        if key in seen:
            continue
        seen.add(key)
        out.append({**row, "owner": owner})
    out.sort(key=lambda r: (r["port"], r["host"]))
    return out


# =========================================================================== journald
#: 四个内核可能出现的单元（服务端 + 客户端 + 实例模板）。按内核 id（manifests 同名字段）。
KERNEL_UNITS = {
    "mihomo": ("mihomo-client.service", "mihomo.service", "mihomo-server.service",
               "mihomo-server@.service"),
    "sing-box": ("sb-client.service", "sing-box.service", "sing-box@.service"),
    "xray": ("xray-client.service", "xray.service", "xrayls.service", "xray@.service"),
    "hysteria2": ("hysteria-client.service", "hysteria-server.service",
                  "hysteria-server@.service"),
}
#: 四内核的显示名 —— **后端唯一真源**（与前端 `web/src/lib/coreCards.ts:KERNEL_NAMES` 同口径）。
#:
#: 用户口径（2026-12-08 二次确认）：一律用**全名**，不再用 X / M / SB / HY2 缩写；
#: 界面与提示里也不写"这个内核"，写具体是哪一个。
#:   xray → Xray · mihomo → Mihomo · sing-box → Sing-box · hysteria2 → Hysteria2
#: 其它模块（api_pull / kernel_install / node_run / lan）都从这里取，不许再各自抄一份 ——
#: 抄一份就会漂（改名前 api_pull / kernel_install / readers 三份并存）。
#: 内部标识（project_id / 目录名 / 单元名）一律不变，改的只是"给人看的那层"。
KERNEL_LABEL = {"xray": "Xray", "mihomo": "Mihomo",
                "sing-box": "Sing-box", "hysteria2": "Hysteria2"}

#: journalctl 读取上限（防止一次把 1.3G 拉进内存）
JOURNAL_MAX_LINES = 5000
#: 文件日志单次读取上限
TAIL_MAX_BYTES = 512 * 1024


def unit_dir() -> str:
    return (os.environ.get("PCC_UNIT_DIR") or "").strip() or "/etc/systemd/system"


def unit_search_dirs() -> list[str]:
    dirs = [unit_dir()]
    for extra in ("/lib/systemd/system", "/usr/lib/systemd/system"):
        if extra not in dirs:
            dirs.append(extra)
    return dirs


def unit_path(unit: str) -> str:
    """单元文件路径（找不到返回空串）。只查文件，不碰 systemctl。"""
    for d in unit_search_dirs():
        p = os.path.join(d, unit)
        if os.path.isfile(p):
            return p
    return ""


def unit_state(unit: str) -> str:
    return systemd_state(unit)


def list_units() -> list[str]:
    """``systemctl list-units --all`` 的单元名（含 ``hysteria-server@xxx`` 这种实例）。"""
    code, out = run([_systemctl_cmd(), "list-units", "--all", "--no-legend", "--plain",
                     "--no-pager"], timeout=8)
    if code != 0 and not out:
        return []
    names = []
    for line in out.splitlines():
        cols = line.split()
        if cols and cols[0].endswith(".service"):
            names.append(cols[0])
    return names


def _unit_append_paths(path: str) -> list[dict]:
    """从单元文件里读 ``StandardOutput=append:<file>`` / ``StandardError=append:<file>``。"""
    text = _read(path)
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() not in ("StandardOutput", "StandardError"):
            continue
        value = value.strip()
        if value.startswith("append:"):
            target = value[len("append:"):].strip()
            if target:
                out.append({"stream": key.strip(), "path": target})
    return out


def parse_journal_disk_usage(text: str) -> int:
    """``journalctl --disk-usage`` 的 "1.3G" → 字节（解析不出来返回 0）。"""
    m = re.search(r"([\d.]+)\s*([KMGTP]?)i?B?\b", text or "", re.IGNORECASE)
    if not m:
        return 0
    try:
        value = float(m.group(1))
    except ValueError:
        return 0
    unit = (m.group(2) or "").upper()
    factor = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3,
              "T": 1024 ** 4, "P": 1024 ** 5}[unit or ""]
    return int(value * factor)


def journal_disk_usage() -> dict:
    """journald 总占用 + 是否配了上限（RN 实测 1.3G 且 journald.conf 没写 SystemMaxUse）。"""
    code, out = run([_journalctl_cmd(), "--disk-usage"], timeout=6)
    conf = _journald_conf()
    return {
        "ok": code == 0 and bool(out),
        "bytes": parse_journal_disk_usage(out),
        "text": (out or "").strip(),
        "system_max_use": conf.get("SystemMaxUse", ""),
        "storage": conf.get("Storage", ""),
        "bounded": bool(conf.get("SystemMaxUse") or conf.get("SystemMaxFileSize")),
        "config_files": conf.get("__files", []),
    }


def _journald_conf() -> dict:
    """读 journald.conf + drop-in（只读；drop-in 覆盖主文件）。"""
    files = [p for p in (os.environ.get("PCC_JOURNALD_CONF") or "",
                         "/etc/systemd/journald.conf") if p and os.path.isfile(p)]
    conf_dir = os.environ.get("PCC_JOURNALD_CONF_DIR") or "/etc/systemd/journald.conf.d"
    try:
        if os.path.isdir(conf_dir):
            files += [os.path.join(conf_dir, f) for f in sorted(os.listdir(conf_dir))
                      if f.endswith(".conf")]
    except OSError:
        pass
    out: dict = {}
    used = []
    for path in files:
        used.append(path)
        for line in _read(path).splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    out["__files"] = used
    return out


def parse_journal(text: str) -> list[dict]:
    """``-o short-iso`` 行 → ``{ts, host, ident, pid, message}``（纯函数）。

    行形如::

        2026-12-03T02:47:46-08:00 server-a xrayls[1733904]: [Warning] ...
        2026-12-06T18:44:35-08:00 server-a systemd[1]: ...  （没有 ident[pid] 的也认）
    """
    out = []
    head = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2}T[\d:.+-]+)\s+(?P<host>\S+)\s+"
                      r"(?P<ident>[^\s:\[]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)$")
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line or line.startswith("-- "):          # "-- No entries --" / "-- Reboot --"
            continue
        m = head.match(line)
        if m:
            out.append({"ts": m.group("ts"), "host": m.group("host"),
                        "ident": m.group("ident"), "pid": int(m.group("pid") or 0),
                        "message": m.group("msg")})
        else:
            out.append({"ts": "", "host": "", "ident": "", "pid": 0, "message": line})
    return out


def _journalctl_cmd() -> str:
    """journalctl 可执行文件。``PCC_JOURNALCTL`` 可覆盖（测试用假 journalctl）。"""
    return (os.environ.get("PCC_JOURNALCTL") or "").strip() or "journalctl"


def _systemctl_cmd() -> str:
    """systemctl 可执行文件。``PCC_SYSTEMCTL`` 可覆盖（测试用假 systemctl）。"""
    return (os.environ.get("PCC_SYSTEMCTL") or "").strip() or "systemctl"


def journal_lines(unit: str, lines: int = 200, since_ts: float | None = None,
                  timeout: int = 10) -> dict:
    """只读读某单元的最近 N 行（``journalctl -u``）。**绝不做 --rotate/--vacuum**。"""
    unit = (unit or "").strip()
    if not unit:
        return {"ok": False, "unit": unit, "lines": [], "raw": [],
                "command": "", "error": "no unit"}
    try:
        n = max(1, min(int(lines), JOURNAL_MAX_LINES))
    except (TypeError, ValueError):
        n = 200
    argv = [_journalctl_cmd(), "-u", unit, "--no-pager", "-n", str(n), "-o", "short-iso"]
    if since_ts:
        argv += ["--since", f"@{int(since_ts)}"]
    code, out = run(argv, timeout=timeout)
    rows = parse_journal(out)
    err = ""
    if code != 0:
        err = (out or f"journalctl exit {code}").strip().splitlines()[-1:] or [""]
        err = err[0] if isinstance(err, list) else str(err)
    return {"ok": code == 0, "unit": unit, "lines": rows, "raw": out.splitlines(),
            "command": " ".join(argv), "error": err}


def tail_file(path: str, lines: int = 200, max_bytes: int = TAIL_MAX_BYTES,
              timeout: int = 5) -> dict:
    """只读读文件尾部 N 行（大文件只读最后 max_bytes）。"""
    p = (path or "").strip()
    base = {"path": p, "lines": [], "size": None, "mtime": None, "truncated": False,
            "ok": False, "error": ""}
    if not p:
        base["error"] = "no path"
        return base
    try:
        st = os.stat(p)
    except OSError as e:
        base["error"] = f"{type(e).__name__}: {e}"
        return base
    base.update({"size": int(st.st_size), "mtime": float(st.st_mtime)})
    try:
        with open(p, "rb") as fh:
            if st.st_size > max_bytes:
                fh.seek(st.st_size - max_bytes)
                base["truncated"] = True
            data = fh.read()
    except OSError as e:
        base["error"] = f"{type(e).__name__}: {e}"
        return base
    text = data.decode("utf-8", "replace")
    rows = text.splitlines()
    if base["truncated"] and rows:
        rows = rows[1:]                     # 第一条可能是被切断的半行
    try:
        n = max(1, min(int(lines), JOURNAL_MAX_LINES))
    except (TypeError, ValueError):
        n = 200
    base["lines"] = rows[-n:]
    base["ok"] = True
    return base


# --------------------------------------------------------------------------- 配置里的日志落点
def _json_log_paths(files: list[str], field: str = "log") -> list[dict]:
    out = []
    for path in files:
        try:
            doc = json.loads(_read(path) or "{}")
        except ValueError:
            continue
        block = doc.get(field)
        if not isinstance(block, dict):
            continue
        for key in ("access", "error", "output"):
            val = block.get(key)
            if isinstance(val, str) and val.strip():
                out.append({"path": val.strip(), "source": f"{os.path.basename(path)}:log.{key}"})
    return out


def _xray_config_files() -> list[str]:
    files: list[str] = []
    for d in ("/usr/local/etc/xray", "/root/catmi/xray/conf",
              "/opt/xray-browser-dialer/runtime", "/opt/xray-browser-dialer/generated"):
        if os.path.isdir(d):
            files += [os.path.join(d, f) for f in sorted(os.listdir(d))
                      if f.endswith(".json")]
    return files


def _singbox_config_files() -> list[str]:
    files: list[str] = []
    for d in ("/opt/sb-client/conf", "/root/catmi/sing-box/config",
              "/root/catmi/sing-box/conf", "/etc/sing-box"):
        if os.path.isdir(d):
            files += [os.path.join(d, f) for f in sorted(os.listdir(d))
                      if f.endswith(".json")]
    return files


def _hysteria_config_files() -> list[str]:
    files: list[str] = []
    for d in ("/etc/hysteria", "/root/catmi/hy2_client", "/root/catmi/hy2"):
        if os.path.isdir(d):
            files += [os.path.join(d, f) for f in sorted(os.listdir(d))
                      if f.endswith((".yaml", ".yml"))]
    return files


def _yaml_log_output(path: str) -> str:
    """hysteria2 的 ``log:\\n  output: /path``（不引第三方 yaml 库）。"""
    m = re.search(r"^log\s*:\s*\n((?:[ \t]+.*\n?)*)", _read(path), re.MULTILINE)
    if not m:
        return ""
    m2 = re.search(r"^[ \t]+output\s*:\s*[\"']?([^\s\"'#]+)",
                   m.group(1), re.MULTILINE)
    return m2.group(1) if m2 else ""


def config_log_paths(kernel: str) -> list[dict]:
    """内核配置里自己写的日志文件（不是 systemd 的 append:）。"""
    if kernel == "xray":
        return _json_log_paths(_xray_config_files())
    if kernel == "sing-box":
        return _json_log_paths(_singbox_config_files())
    if kernel == "hysteria2":
        out = []
        for path in _hysteria_config_files():
            target = _yaml_log_output(path)
            if target:
                out.append({"path": target,
                            "source": f"{os.path.basename(path)}:log.output"})
        return out
    return []          # mihomo 没有"日志文件"配置项（日志走 stdout/stderr）


def logrotate_covers(path: str) -> dict:
    """这个文件有没有被 logrotate 管（没管=只涨不缩，必须给建议）。"""
    target = os.path.abspath(path or "")
    dirs = [os.environ.get("PCC_LOGROTATE_DIR") or "/etc/logrotate.d"]
    found = []
    for d in dirs:
        try:
            names = sorted(os.listdir(d)) if os.path.isdir(d) else []
        except OSError:
            names = []
        for name in names:
            p = os.path.join(d, name)
            text = _read(p)
            if not text:
                continue
            if target and (target in text or os.path.dirname(target) in text):
                found.append(p)
    return {"configured": bool(found), "files": found,
            "suggested": bool(target) and not found}


def kernel_log_sources(kernel: str) -> list[dict]:
    """该内核**在本机**的日志来源清单（journald / 自己的文件 / 单元 append）。

    每个来源都带：来源类型、单元或路径、大小、最后写入、是否有轮转、能不能清。
    """
    kernel = (kernel or "").strip().lower()
    units = list(KERNEL_UNITS.get(kernel, ()))
    try:
        live = list_units()
    except Exception:                       # noqa: BLE001
        live = []
    for name in live:
        stem = name.split("@", 1)[0]
        for cand in KERNEL_UNITS.get(kernel, ()):
            if cand.endswith("@.service") and stem == cand.split("@", 1)[0]:
                if name not in units:
                    units.append(name)
    out: list[dict] = []
    seen_units: set[str] = set()
    for unit in units:
        tmpl = unit.endswith("@.service")
        path = unit_path(unit)
        if tmpl:
            instances = [u for u in units if u.startswith(unit.split("@", 1)[0] + "@")
                         and not u.endswith("@.service")]
            if not instances:
                continue
            for inst in instances:
                out.extend(_sources_for_unit(inst, unit_path(inst) or path))
            continue
        if not path:
            continue
        if unit in seen_units:
            continue
        seen_units.add(unit)
        out.extend(_sources_for_unit(unit, path))

    # 配置里自己写的日志文件（可能和 append: 指向同一个文件，按路径去重）
    have_paths = {s.get("path") for s in out if s.get("path")}
    for item in config_log_paths(kernel):
        p = item["path"]
        if p in have_paths:
            continue
        have_paths.add(p)
        out.append(_file_source(p, source=item["source"], unit=""))

    # 去重（同路径可能被多个单元 append）
    dedup: dict[str, dict] = {}
    for s in out:
        key = s["id"]
        if key in dedup:
            extra = s.get("unit") or ""
            if extra and extra not in dedup[key].get("units", []):
                dedup[key].setdefault("units", []).append(extra)
            continue
        dedup[key] = s
    return list(dedup.values())


def _sources_for_unit(unit: str, path: str) -> list[dict]:
    out: list[dict] = []
    appends = _unit_append_paths(path) if path else []
    for item in appends:
        out.append(_file_source(item["path"], source=os.path.basename(path),
                                unit=unit, stream=item["stream"]))
    if not appends:
        state = ""
        try:
            state = systemd_state(unit)
        except Exception:                   # noqa: BLE001
            state = ""
        out.append({
            "id": f"journal:{unit}", "kind": "journal", "unit": unit, "path": "",
            "label": f"journalctl -u {unit}", "size": None, "mtime": None,
            "exists": True, "status": state,
            "rotation": {"configured": True, "files": [],
                         "note": "journald 自己管理（受 SystemMaxUse 约束）"},
            "clear": "view-marker",
            "note": "",
        })
    return out


def _file_source(path: str, *, source: str = "", unit: str = "",
                 stream: str = "") -> dict:
    try:
        st = os.stat(path)
        size, mtime, exists = int(st.st_size), float(st.st_mtime), True
    except OSError:
        size, mtime, exists = None, None, False
    rot = logrotate_covers(path)
    return {
        "id": f"file:{path}", "kind": "file", "unit": unit, "path": path,
        "label": path, "size": size, "mtime": mtime, "exists": exists,
        "status": "", "stream": stream, "source": source,
        "rotation": rot,
        "clear": "truncate",
        "note": ("文件日志没有轮转：只涨不缩，建议加 logrotate 或改成 journal"
                 if exists and rot["suggested"] else ""),
    }


def kernel_log_inventory() -> dict:
    """四内核 × 来源/大小/轮转/能否清空 的一次性盘点（页面顶部那张表）。"""
    kernels = {}
    for kernel in KERNEL_UNITS:
        try:
            sources = kernel_log_sources(kernel)
        except Exception as e:              # noqa: BLE001
            sources = []
            note = f"{type(e).__name__}: {e}"
        else:
            note = ""
        kernels[kernel] = {
            "kernel": kernel,
            "label": KERNEL_LABEL.get(kernel, kernel),
            "sources": sources,
            "installed": bool(sources),
            "bytes": sum(int(s.get("size") or 0) for s in sources),
            "note": note,
        }
    return {
        "kernels": kernels,
        "journal": journal_disk_usage(),
        "capabilities": {
            "ss": bool(shutil.which((os.environ.get("PCC_SS_CMD") or "ss").split()[0])),
            "journalctl": bool(shutil.which("journalctl")),
            "systemctl": bool(shutil.which("systemctl")),
        },
    }
