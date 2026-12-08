"""四核一键全协议部署：编排器（Server 角色）。

职责边界（严格）：
  * PCC **不生成**任何协议配置，也**不重写**四个项目的批量脚本。
  * 本模块只做：探测原生入口 → 规划端口/证书 → 顺序调用原生脚本 → 逐个校验 → 汇总。
  * 任一内核失败**不影响**已成功的其它内核；默认不覆盖已有节点。

已知的上游限制（Phase 0/1 实测，不做隐瞒）：
  * Xray:  RN 上安装目录里没有 `conf/batch.sh`（只有生成的 json），
           需要先从源码缓存取脚本；且批量入口**没有**证书路径参数。
  * Sing-box: `conf/batch.sh:258` 无条件重置 `SB_BATCH_CERT_CRT/KEY/DOMAIN`，
           外部注入的证书会被丢弃；只能由它自己的扫描器选择，PCC 事后核验。
  * Mihomo: 支持 `CERTS_DIR`，可用临时目录精确指定证书（不改动原证书）。
  * Hysteria2: 面板脚本是纯交互菜单，但它有官方的非交互入口 `kctl.sh`：
       `kctl server node create` → 建节点（单协议，一个节点就是一个协议位）。
       PCC 只把命令拼出来交给 kctl，**不自己写 /etc/hysteria 里的 yaml**。
       装完自动建一个**默认节点**（名字自动、端口取端口规划、证书优先用本机已有
       证书、没有就用内核自签、不开 ECH / obfs / 端口跳跃），并**不自动启动**
       （kctl 明确回 `started:false`），结果里给「启动 + 放行端口」两个下一步动作。
"""
from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable

from . import role
from .config import CONFIG
from .util import ApiError

#: 各内核安装目录候选
INSTALL_DIRS: dict[str, list[str]] = {
    "xray": ["/root/catmi/xray", "/opt/xray", "/usr/local/etc/xray"],
    "mihomo": ["/root/catmi/mihomo", "/opt/mihomo", "/etc/mihomo"],
    "sing-box": ["/root/catmi/sing-box", "/opt/sb-client", "/etc/sing-box"],
    "hysteria2": ["/root/catmi/hy2", "/etc/hysteria", "/opt/hysteria"],
}

#: 源码缓存（由 PCC 的 project_sync 维护），用于补齐本机缺失的原生脚本
SOURCE_CACHE = "/var/lib/proxy-control-center/projects"

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: HY2 的非交互入口（kctl.sh 自己再把写命令转交 hy2-panel-b.sh 的机器入口）；
#: 两个文件缺一个都建不了节点，所以 detect 两个都要看。
HY2_KCTL = "kctl.sh"
HY2_PANEL = ("hy2-panel-b.sh", "hy2-panel.sh")

#: 默认节点的兜底伪装域名（自签证书的 SNI）。真值来自 hy2.CREATE_DEFAULTS
#: （源头是面板 hy2-panel-b.sh 的 MASQ_DOMAINS），这里只是取不到时的兜底，
#: 测试会校验两者一致，避免出现"第二套默认值"。
HY2_FALLBACK_MASQ_DOMAIN = "bing.com"


# --------------------------------------------------------------------------- 数据模型
@dataclass
class KernelPlan:
    kernel: str
    available: bool = False
    reason: str = ""
    script: str = ""
    argv: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    stdin_data: str = ""
    timeout: int = 1800
    install_dir: str = ""
    port_start: int | None = None
    port_end: int | None = None
    cert_mode: str = "none"          # real | none
    cert_path: str = ""
    key_path: str = ""
    cert_domain: str = ""
    #: HY2 专用：自动生成的默认节点名（`kctl server node create --name`）
    node_name: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class DeployPlan:
    base_port: int
    ok: bool = False
    reason: str = ""
    cert: dict | None = None
    kernels: list[KernelPlan] = field(default_factory=list)
    allocations: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "base_port": self.base_port, "ok": self.ok, "reason": self.reason,
            "cert": self.cert, "allocations": self.allocations,
            "warnings": self.warnings, "generated_at": self.generated_at,
            "kernels": [
                {"kernel": k.kernel, "available": k.available, "reason": k.reason,
                 "script": k.script, "argv": k.argv, "install_dir": k.install_dir,
                 "port_start": k.port_start, "port_end": k.port_end,
                 "cert_mode": k.cert_mode, "cert_path": k.cert_path,
                 "cert_domain": k.cert_domain, "notes": k.notes,
                 "node_name": k.node_name,
                 "env": {kk: vv for kk, vv in k.env.items() if not _is_secret(kk)}}
                for k in self.kernels
            ],
        }


@dataclass
class KernelResult:
    kernel: str
    ok: bool = False
    stage: str = ""
    message: str = ""
    exit_code: int | None = None
    validation: dict = field(default_factory=dict)
    duration: float = 0.0
    stdout_tail: str = ""
    #: HY2 专用：建出来的默认节点（kctl 的 payload 收敛后的字段，未启动）
    node: dict = field(default_factory=dict)
    #: "下一步"动作（前端直接画成按钮）：启动节点 / 放行端口
    next_steps: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "kernel": self.kernel, "ok": self.ok, "stage": self.stage,
            "message": self.message, "exit_code": self.exit_code,
            "validation": self.validation, "duration": round(self.duration, 1),
            "stdout_tail": self.stdout_tail[-2000:],
            "node": self.node or None,
            "next_steps": self.next_steps,
        }


def _is_secret(key: str) -> bool:
    return any(t in key.upper() for t in ("KEY", "SECRET", "PASS", "TOKEN"))


# --------------------------------------------------------------------------- 探测
def _first_dir(paths: list[str]) -> str:
    for p in paths:
        # 空目录不算"装在这里"：PCC 的 install.sh 会为 ReadWritePaths 预建
        # /etc/hysteria 等空目录（不建的话沙箱内写不进去）。如果空目录算已安装，
        # 全新机器上 HY2 会显示"已安装但入口缺失"，把用户引到错误的方向。
        if os.path.isdir(p) and os.listdir(p):
            return p
    return ""


def _dir_for(kernel: str) -> str:
    """安装目录解析：允许用环境变量覆盖，便于测试与将来迁移布局。"""
    override = os.environ.get(f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR", "")
    if override and os.path.isdir(override):
        return override
    return _first_dir(INSTALL_DIRS.get(kernel, []))


#: 运行时从网络取脚本再执行 = 下载壳，不能当作"审计过的本地脚本"
_WRAPPER_RE = re.compile(
    r"^\s*(?:bash|sh)\s*<\(\s*(?:curl|wget)"      # bash <(curl ...)
    r"|^\s*(?:curl|wget)[^\n|]{0,300}\|\s*(?:bash|sh)\b",  # curl ... | bash
    re.MULTILINE)


def _is_wrapper(path: str) -> bool:
    """判断脚本是不是"下载壳"（只有一行 curl|bash，真正的逻辑在远端）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(16384)
    except OSError:
        return False
    if len(head) > 4096:
        return False          # 体积大的脚本基本不可能是纯壳
    for line in head.splitlines():
        st = line.strip()
        if st.startswith("#"):
            continue          # 注释里提到 curl|bash 不算
        if _WRAPPER_RE.search(line):
            return True
    return False


def _script_in(directory: str, rel_candidates: list[str]) -> str:
    for rel in rel_candidates:
        p = os.path.join(directory, rel)
        if os.path.isfile(p):
            return p
    return ""


def detect(kernel: str) -> dict:
    """返回该内核的全协议入口可用性。"""
    d = _dir_for(kernel)
    out = {"kernel": kernel, "install_dir": d, "script": "", "available": False,
           "state": "not_installed", "reason": "", "source": "local", "notes": []}

    if not d:
        out["state"] = "not_installed"
        out["reason"] = (f"本机未安装 {kernel}（找不到 {INSTALL_DIRS.get(kernel)}）；"
                         "需先运行该项目的安装脚本")
        return out

    if kernel == "mihomo":
        s = _script_in(d, ["src/conf/all.sh", "conf/all.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        out["script"] = s
        out["available"] = bool(s)
        if not s:
            out["state"] = "no_entry"
            out["reason"] = f"已安装但缺少全协议入口：{d} 下没有 src/conf/all.sh"
        else:
            out["state"] = "ready"
        return out

    if kernel == "sing-box":
        s = _script_in(d, ["sing-box.sh", "conf/batch.sh", "src/conf/batch.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        out["script"] = s
        out["available"] = bool(s)
        if not s:
            out["state"] = "no_entry"
            out["reason"] = f"已安装但缺少全协议入口：{d} 下没有 sing-box.sh / conf/batch.sh"
        else:
            out["state"] = "ready"
        return out

    if kernel == "xray":
        s = _script_in(d, ["conf/batch.sh"])
        if s and _is_wrapper(s):
            out["reason"] = f"{s} 是 curl 下载壳，不是本地脚本"
            return out
        if s:
            out["script"] = s
            out["available"] = True
            out["state"] = "ready"
            return out
        cached = os.path.join(SOURCE_CACHE, "xray", "conf", "batch.sh")
        if os.path.isfile(cached) and _is_wrapper(cached):
            out["reason"] = f"源码缓存里的 {cached} 是 curl 下载壳，拒绝执行"
            return out
        if os.path.isfile(cached):
            out["script"] = cached
            out["available"] = True
            out["state"] = "ready"
            out["source"] = "cache"
            out["notes"].append("使用源码缓存里的 conf/batch.sh（安装目录中不存在）")
            return out
        out["state"] = "no_entry"
        out["reason"] = ("已安装但缺少全协议入口：安装目录里没有 conf/batch.sh，"
                         "源码缓存也没有。需先执行「同步原项目源码」把脚本取到 "
                         f"{SOURCE_CACHE}/xray")
        return out

    if kernel == "hysteria2":
        # 判据是"有没有**非交互**入口"，不是"有没有面板脚本"：
        #   * kctl.sh           —— 官方 CLI 薄适配层（server node create/firewall/ports）
        #   * hy2-panel-b.sh    —— kctl 的写命令最终转交给它的机器入口 __node_create
        # 只有 hy2-panel.sh（甚至只是它的 curl 下载壳）时一律不可编排：那只有一个
        # 交互菜单，PCC 进去也只能"把菜单画到网页上"，不能算一键装。
        kctl = _script_in(d, [HY2_KCTL])
        panel = _script_in(d, list(HY2_PANEL))
        if kctl and panel:
            if _is_wrapper(kctl) or _is_wrapper(panel):
                out["reason"] = "hy2 的 kctl.sh / hy2-panel-b.sh 是 curl 下载壳，不是本地脚本"
                out["state"] = "no_entry"
                return out
            out["script"] = kctl
            out["available"] = True
            out["state"] = "ready"
            out["notes"].append(f"非交互入口：{kctl}（写命令转交 {panel} 的机器入口）")
            out["notes"].append("HY2 是单协议：一次建一个节点 = 一个协议位；"
                                "默认节点建完**不启动**，需要再点「启动」")
            return out
        out["state"] = "no_entry"
        if not kctl:
            out["reason"] = (f"已安装但缺少非交互入口：{d} 下没有 kctl.sh"
                             "（HY2 只有交互菜单，没有 kctl 时 PCC 不能自己写 /etc/hysteria）")
            if panel and _is_wrapper(panel):
                out["reason"] = ("本机的 hy2-panel.sh 是 curl 下载壳，且没有 kctl.sh："
                                 "既没有本地脚本也没有非交互入口")
        else:
            out["reason"] = (f"有 {kctl} 但缺 {' / '.join(HY2_PANEL)}：kctl 的写命令要转交"
                             "面板机器入口（__node_create），面板缺失时建不了节点")
        return out

    out["reason"] = f"未知内核: {kernel}"
    return out


# --------------------------------------------------------------------------- 证书
def _certs_dir_for(cert: dict) -> tuple[str, list[str]]:
    """为某个证书建一个只含它的**持久**目录（软链），供原生脚本的扫描器命中。

    为什么不能用 /tmp：实测 Mihomo 会把 ``CERTS_DIR`` 里的**路径**写进生成的配置。
    如果那是临时目录、部署后删除，配置就会指向不存在的文件（重启即坏）。
    所以这里放在 PCC 自己的数据目录下，路径长期有效。

    仍然**不改动、不复制、不移动**原证书，只做软链。
    """
    crt = cert.get("cert_path") or ""
    key = cert.get("key_path") or ""
    domain = cert.get("domain") or ""
    if not (crt and key and domain):
        return "", []
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", domain)[:80] or "cert"
    d = os.path.join(CONFIG.data_dir, "certs", safe)
    notes = []
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        c1 = os.path.join(d, f"cert-{domain}.crt")
        k1 = os.path.join(d, f"key-{domain}.key")
        for link, target in ((c1, crt), (k1, key)):
            if os.path.islink(link) or os.path.exists(link):
                os.unlink(link)
            os.symlink(target, link)
        notes.append(f"证书目录 {d}（软链到原证书，未修改原件；持久路径，配置引用不会失效）")
        return d, notes
    except OSError as e:
        return "", [f"准备证书目录失败: {e}"]


# --------------------------------------------------------------------------- 规划
def plan(base_port: int, kernels: list[str], cert: dict | None,
         *, span: int = 400, occupied: set[int] | None = None,
         server_name: str = "") -> DeployPlan:
    """生成部署计划（纯计算 + 只读探测，不改变任何状态）。"""
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "一键部署只能在 Server 角色下执行")
    try:
        base_port = int(base_port)
    except (TypeError, ValueError):
        raise ApiError(400, "bad_base_port", "基础端口必须是数字")
    if not (1 <= base_port <= 65535):
        raise ApiError(400, "bad_base_port", "基础端口必须在 1..65535")

    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise ApiError(400, "no_kernel", "至少选择一个内核")

    p = DeployPlan(base_port=base_port)
    p.cert = cert if cert else None

    from . import ports as portplan

    # 端口规划：每个内核按协议位申请连续块
    needs = []
    spec = {
        "xray": ["reality", "trojan", "ss2022", ("hysteria2", "udp"), "xhttp"],
        "mihomo": ["vmess", "trojan", "ss", "socks", ("hysteria2", "udp")],
        "sing-box": ["vless", "vmess", "trojan", "ss", ("hysteria2", "udp"),
                     ("tuic", "udp")],
        "hysteria2": [("hysteria2", "udp")],
    }
    for k in wanted:
        needs.append(portplan.KernelPortNeed(k, spec.get(k, ["default"])))
    try:
        pp = portplan.plan(base_port, needs, occupied=occupied or set(), span=span)
    except Exception as e:  # noqa: BLE001
        p.reason = f"端口规划失败: {type(e).__name__}: {e}"
        return p
    p.allocations = [
        {"kernel": a.kernel, "slot": a.slot, "port": a.port, "proto": a.proto}
        for a in pp.allocations
    ]
    if not pp.ok:
        p.reason = pp.reason or "端口规划失败"
        p.warnings.append(p.reason)
        return p

    spans: dict[str, list[int]] = {}
    for a in pp.allocations:
        spans.setdefault(a.kernel, []).append(a.port)

    cert_dir, cert_notes = ("", [])
    if cert:
        cert_dir, cert_notes = _certs_dir_for(cert)
        if not cert_dir:
            p.warnings.extend(cert_notes)

    # 服务器标识（节点名前缀）：多台服务器用同一套脚本时靠它区分节点名，
    # 避免两台服务器的节点同名、导入同一客户端后互相覆盖。
    # HY2 是"每次 create 一个节点"，前缀要在拼命令时就带上（见 _hy2_node_name）。
    name = (server_name or "").strip()[:32]

    for k in wanted:
        kp = KernelPlan(kernel=k)
        det = detect(k)
        kp.install_dir = det["install_dir"]
        kp.script = det["script"]
        kp.available = det["available"]
        kp.reason = det["reason"]
        kp.notes.extend(det.get("notes") or [])
        ports_k = sorted(spans.get(k) or [])
        if ports_k:
            kp.port_start = ports_k[0]
            kp.port_end = ports_k[-1]

        if cert:
            kp.cert_mode = "real"
            kp.cert_path = cert.get("cert_path", "")
            kp.key_path = cert.get("key_path", "")
            kp.cert_domain = cert.get("domain", "")

        if kp.available:
            _fill_command(kp, cert_dir, cert_notes, name)
        p.kernels.append(kp)

    # 汇总提示
    unavailable = [k for k in p.kernels if not k.available]
    for k in unavailable:
        p.warnings.append(f"{k.kernel}: {k.reason}")
    if not cert:
        p.warnings.append("未选择证书：依赖 TLS 的协议形态将不会生成（不会创建自签证书）")
    # 服务器标识：xray / sing-box 走环境变量，mihomo 不支持，HY2 在命令里已带上
    if name:
        for kp in p.kernels:
            if not kp.available:
                continue
            if kp.kernel == "xray":
                kp.env["X_SERVER_NAME"] = name
                kp.env["XRAY_SERVER_NAME"] = name
            elif kp.kernel == "sing-box":
                kp.env["SB_SERVER_NAME"] = name
            elif kp.kernel == "mihomo":
                kp.notes.append(
                    "mihomo 的全协议脚本当前不接受外部服务器标识，"
                    "节点名按『旗帜+hostname』生成；需要区分请事后在面板改名")
    p.ok = bool([k for k in p.kernels if k.available])
    if not p.ok:
        p.reason = "没有任何可执行的内核"
    return p


def _fill_command(kp: KernelPlan, cert_dir: str, cert_notes: list[str],
                  server_name: str = "") -> None:
    """把计划翻译成该内核原生脚本的实际 argv/env。"""
    k = kp.kernel

    if k == "hysteria2":
        _fill_hy2(kp, server_name)
        return

    if k == "mihomo":
        kp.argv = ["bash", kp.script, "--quick"]
        kp.env = {
            "SRV_ROOT": kp.install_dir,
            "INSTALL_DIR": kp.install_dir,
            "ALL_PORT_BASE": str(kp.port_start or 29360),
            "ALL_PORT_RANGE": str(max(10, (kp.port_end or kp.port_start or 29360)
                                      - (kp.port_start or 29360) + 1)),
            "ALL_CERT_MODE": "real" if kp.cert_mode == "real" else "none",
        }
        if cert_dir:
            kp.env["CERTS_DIR"] = cert_dir
            kp.env["CERT_DIR"] = cert_dir
            kp.notes.extend(cert_notes)
            kp.notes.append("通过 CERTS_DIR 精确指定证书（不改动原证书）")
        else:
            kp.notes.append("未注入证书目录：由 Mihomo 自己的扫描器选择（会事后核验）")
        return

    if k == "sing-box":
        kp.argv = ["bash", kp.script, "batch"]
        kp.stdin_data = "2\n0\n"
        kp.env = {
            "SB_NONINTERACTIVE": "1",
            "SB_NO_RELOAD": "1",
            "SB_ROOT": kp.install_dir,
            "SB_BATCH_PORT_START": str(kp.port_start or 31000),
            "SB_BATCH_PORT_END": str(kp.port_end or kp.port_start or 31000),
            "SB_BATCH_CERT": "real" if kp.cert_mode == "real" else "self",
        }
        kp.notes.append("注意：batch.sh 会重置 SB_BATCH_CERT_CRT/KEY/DOMAIN，"
                        "证书由它自己的扫描器挑选；PCC 部署后核验实际使用的证书")
        return

    if k == "xray":
        kp.argv = ["bash", kp.script, "--auto"]
        kp.env = {
            "X_BATCH": "1",
            "X_BATCH_NO_RELOAD": "1",
            "XRAY_BASE": kp.install_dir,
            "X_BATCH_PORT_START": str(kp.port_start or 30000),
            "X_BATCH_PORT_END": str(kp.port_end or kp.port_start or 30000),
            "X_BATCH_NGINX_PROMPT": "0",
        }
        if kp.cert_domain:
            kp.env["X_BATCH_DOMAIN"] = kp.cert_domain
        kp.notes.append("Xray 批量入口没有证书路径参数；域名经 X_BATCH_DOMAIN 传入，"
                        "证书由 x_cert_ensure 之后修正，PCC 部署后核验")
        if kp.script and kp.script.startswith(SOURCE_CACHE):
            kp.notes.append("脚本来自源码缓存而非安装目录")
        return


# --------------------------------------------------------------------------- HY2 默认节点
#: 节点名契约（与 kctl.sh `^[a-z0-9][a-z0-9_-]{0,23}$` 同源）
_HY2_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
#: 面板 sanitize_node_name 明确拒绝的名字（hy2-panel-b.sh:1469 / PCC hy2.RESERVED_NODE_NAMES）
_HY2_RESERVED = ("config", "default", "hysteria", "server")


def hy2_default_masq_domain() -> str:
    """自签证书用的默认伪装域名：取内核面板的候选集第一个（不发明新域名）。"""
    try:
        from . import hy2 as hy2mod                    # 延迟导入：避免模块级循环依赖
        doms = hy2mod.CREATE_DEFAULTS.get("masq_domains") or ()
        if doms:
            return str(doms[0])
    except Exception:                                  # noqa: BLE001  - 读不到就兜底
        pass
    return HY2_FALLBACK_MASQ_DOMAIN


def _hy2_node_name(prefix: str, port: int | None) -> str:
    """默认节点名：有服务器标识就用 `<标识>-hy2`，否则 `<hy2>-<端口>`。

    必须自己满足 kctl 的名字契约（小写/数字/_/-，1-24 位，首字符非 -），
    因为内核会**直接拒绝**而不是静默改写（`node_add_noninteractive` 里
    `sname != name` 就报错），所以这里宁可保守清洗。
    """
    base = re.sub(r"[^a-z0-9_-]", "-", (prefix or "").strip().lower()).strip("-_")
    base = re.sub(r"-{2,}", "-", base)[:20]        # 留出 "-hy2" 的 4 位
    if base and not base[0].isalnum():
        base = "pcc-" + base
    name = f"{base}-hy2" if base else f"hy2-{port or 0}"
    name = name[:24].strip("-_")
    if name in _HY2_RESERVED or not _HY2_NAME_RE.match(name):
        name = f"pcc-hy2-{port or 0}"[:24]
    return name


def _fill_hy2(kp: KernelPlan, server_name: str) -> None:
    """HY2 的"一键安装"= 装完内核后用 kctl 建一个**默认节点**。

    默认值（用户原话"我们这个节点你就用默认值可以做到吗"）：
      * 节点名  —— 自动生成（`<服务器标识>-hy2` 或 `hy2-<端口>`）；
      * 端口    —— 用端口规划挑出来的空闲端口（不是随机，已经 TCP/UDP 双栈校验）；
      * 证书    —— 选了本机已有证书就 `--cert/--key`（内核默认 cert-mode=auto：
                   续期目录直引、其它复制）；没选就用 `--domain` 让内核自签；
      * ECH     —— 不传 `--ech-mode`（内核默认 off，不写 ech 块）；
      * obfs    —— 不传 `--obfs`（内核默认关）；
      * 端口跳跃 —— 不传 `--hop/--hop-count`（内核默认关）。
    建完**不启动**：kctl 回的 `started:false` 是既有语义，启动与放行端口交给
    结果里的两个下一步动作（`execute()` 的 next_steps）。
    """
    port = kp.port_start or 31000
    kp.node_name = _hy2_node_name(server_name, port)
    argv = ["bash", kp.script, "server", "node", "create",
            "--name", kp.node_name, "--port", str(port)]
    if kp.cert_mode == "real" and kp.cert_path and kp.key_path:
        argv += ["--cert", kp.cert_path, "--key", kp.key_path]
        kp.notes.append(f"用本机已有证书建节点：{kp.cert_path}"
                        "（--cert-mode 走内核默认 auto）")
    else:
        dom = hy2_default_masq_domain()
        argv += ["--domain", dom]
        kp.notes.append(f"没有可用证书 → 用内核自签（--domain {dom}，每节点一张证书）")
    argv += ["--json"]
    kp.argv = argv
    kp.env = {}
    kp.notes.append(f"默认节点 {kp.node_name}（端口 {port}）：不开 ECH、不开 obfs、"
                    "不开端口跳跃；建完**不自动启动**")


# --------------------------------------------------------------------------- 执行
def _run(argv: list[str], env: dict, cwd: str, timeout: int,
         stdin_data: str = "", log: Callable | None = None) -> dict:
    full_env = dict(os.environ)
    full_env.update({k: str(v) for k, v in env.items()})
    t0 = time.time()
    try:
        proc = subprocess.run(argv, cwd=cwd or None, env=full_env,
                              input=(stdin_data or None), text=True,
                              capture_output=True, timeout=timeout)
        return {"ok": proc.returncode == 0, "code": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "duration": time.time() - t0}
    except subprocess.TimeoutExpired as e:
        return {"ok": False, "code": None, "stdout": (e.stdout or "") if isinstance(e.stdout, str) else "",
                "stderr": "timeout", "duration": time.time() - t0}
    except OSError as e:
        return {"ok": False, "code": None, "stdout": "", "stderr": str(e),
                "duration": time.time() - t0}


def _validate(kernel: str, install_dir: str, timeout: int = 300,
              node_name: str = "") -> dict:
    """调用各内核自己的校验器（只读）。"""
    if kernel == "hysteria2":
        # HY2 的校验是**按节点**进行的（`kctl server config validate --name N`）；
        # 没有节点名时不去猜一个，直接说"这次没校验"。
        if not node_name:
            return {"cmd": "", "ok": None,
                    "detail": "HY2 的校验按节点进行，未指定节点名 → 本次未校验"}
        kctl = os.path.join(install_dir, HY2_KCTL)
        if not os.path.isfile(kctl):
            return {"cmd": "", "ok": None, "detail": f"校验器不存在: {kctl}"}
        argv = ["bash", kctl, "server", "config", "validate", "--name", node_name, "--json"]
        r = _run(argv, {}, install_dir, timeout)
        doc = _parse_kctl_json(r["stdout"])
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        ok = data.get("ok")
        if ok is None:                       # 内核没回 ok（脚本坏了/版本旧）→ 只报现象
            ok = r["ok"]
        errors = data.get("errors") or []
        detail = "；".join(str(x) for x in errors)[:600] or (r["stderr"] or "")[-600:]
        return {"cmd": " ".join(argv), "ok": bool(ok) if ok is not None else None,
                "detail": detail}

    cmds = {
        "xray": ["xray", "run", "-test", "-confdir", os.path.join(install_dir, "conf")],
        "mihomo": [os.path.join(install_dir, "mihomo"), "-t", "-d",
                   os.path.join(install_dir, "conf")],
        "sing-box": ["bash", os.path.join(install_dir, "sing-box.sh"), "check"],
    }
    argv = cmds.get(kernel)
    if not argv:
        return {"cmd": "", "ok": None, "detail": "该内核没有可用的校验命令"}
    exe = argv[0]
    if os.path.sep in exe and not os.path.isfile(exe):
        return {"cmd": " ".join(argv), "ok": None, "detail": f"校验器不存在: {exe}"}
    r = _run(argv, {}, install_dir, timeout)
    return {"cmd": " ".join(argv), "ok": r["ok"], "detail": (r["stderr"] or r["stdout"])[-600:]}


def _parse_kctl_json(text: str) -> dict:
    """从 kctl 的 stdout 里取出 JSON 文档（内核正常时不带任何前缀，但别赌）。"""
    text = (text or "").strip()
    if not text:
        return {}
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        doc = None
    if isinstance(doc, dict):
        return doc
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            doc = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(doc, dict):
            return doc
    return {}


def _hy2_node_from_payload(data: dict) -> dict:
    """kctl `server node create` 的 data → 结果卡上要显示的那几项。"""
    data = data if isinstance(data, dict) else {}
    return {
        "name": str(data.get("name") or ""),
        "port": data.get("port"),
        "file": str(data.get("file") or ""),
        "cert": str(data.get("cert") or ""),
        "key": str(data.get("key") or ""),
        "sni": str(data.get("sni") or ""),
        "cert_mode": str(data.get("cert_mode") or ""),
        "cert_source": str(data.get("cert_source") or ""),
        "unit": str(data.get("unit") or ""),
        "unit_template": bool(data.get("unit_template")),
        "obfs": bool(data.get("obfs")),
        "ech": bool(data.get("ech")),
        "hop": str(data.get("hop") or ""),
        "client_yaml": str(data.get("client_yaml") or ""),
        # 既有语义：kctl 建完不启动。这里如实转达它回报的状态。
        "started": bool(data.get("started")),
    }


def _hy2_next_steps(node: dict) -> list[dict]:
    """建完节点之后的两个下一步动作（前端直接画成按钮，不自己拼 API）。"""
    name = node.get("name") or ""
    if not name:
        return []
    return [
        {"id": "hy2.node.start", "label": "启动节点",
         "hint": "kctl server node start（节点建完不会自动启动）",
         "method": "POST", "path": "/api/client/hysteria2/node/action",
         "body": {"action": "start", "node": name}},
        {"id": "hy2.firewall.allow", "label": "放行端口",
         "hint": "kctl server firewall allow（宿主侧只需首端口；云安全组要单独放行）",
         "method": "POST", "path": "/api/client/hysteria2/firewall/allow",
         "body": {"node": name, "port": node.get("port"), "proto": "udp"}},
    ]


def execute(p: DeployPlan, *, timeout: int | None = None,
            log: Callable | None = None) -> list[KernelResult]:
    """顺序执行计划。任一内核失败不影响其它内核。"""
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "一键部署只能在 Server 角色下执行")
    results: list[KernelResult] = []
    for kp in p.kernels:
        r = KernelResult(kernel=kp.kernel)
        if not kp.available:
            r.stage = "skipped"
            r.message = kp.reason
            results.append(r)
            continue
        # 每次执行前复验端口（部署期间可能被占用）
        try:
            from . import ports as portplan
            for port in range(kp.port_start or 0, (kp.port_end or 0) + 1):
                if port and not portplan.tcp_udp_free(port):
                    r.stage = "precheck"
                    r.message = f"端口 {port} 在执行前已被占用，跳过该内核"
                    results.append(r)
                    break
            else:
                port = None
        except Exception:  # noqa: BLE001  端口复验失败不阻断，交给原生脚本
            pass
        if r.stage == "precheck":
            continue

        if log:
            log(f"{kp.kernel}: 执行 {kp.script}")
        run = _run(kp.argv, kp.env, os.path.dirname(kp.script) or kp.install_dir,
                   timeout or kp.timeout, kp.stdin_data, log)
        r.exit_code = run["code"]
        r.duration = run["duration"]
        r.stdout_tail = (run["stdout"] or "") + "\n" + (run["stderr"] or "")

        if not run["ok"]:
            r.stage = "run"
            r.message = f"原生脚本退出码 {run['code']}"
            if kp.kernel == "hysteria2":
                # 把内核自己的 code/message 原样带出来（端口冲突 / 名字已存在 / 证书不合格
                # 都是可供用户动手的报错，不能吞成一句"退出码 1"）
                doc = _parse_kctl_json(run["stdout"])
                if doc.get("message"):
                    r.message = f"{doc.get('code') or 'ERROR'}: {doc.get('message')}"
                    if doc.get("code"):
                        r.validation = {"cmd": " ".join(kp.argv), "ok": False,
                                        "detail": str(doc.get("message"))[:600]}
            results.append(r)
            continue

        if kp.kernel == "hysteria2":
            doc = _parse_kctl_json(run["stdout"])
            data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
            if not doc.get("ok") or not data.get("created"):
                # 退出码 0 但内核没回 created:true —— 不算装成功
                r.stage = "node"
                r.ok = False
                r.message = (f"{doc.get('code') or 'NOT_CREATED'}: "
                             f"{doc.get('message') or '内核没有回报 created:true'}")
                results.append(r)
                continue
            r.node = _hy2_node_from_payload(data)

        if log:
            log(f"{kp.kernel}: 校验配置")
        val = _validate(kp.kernel, kp.install_dir, node_name=kp.node_name)
        r.validation = val
        if val.get("ok") is False:
            r.stage = "validate"
            r.ok = False
            r.message = "生成成功但配置校验失败"
            results.append(r)
            continue

        r.ok = True
        r.stage = "done"
        r.message = "已部署并通过校验" if val.get("ok") else "已部署（该校验器不可用）"
        if kp.kernel == "hysteria2":
            r.next_steps = _hy2_next_steps(r.node)
            tail = ("通过内核校验" if val.get("ok") is True
                    else f"内核校验未给出结论（{val.get('detail') or '校验器不可用'}）")
            r.message = (f"已创建默认节点 {r.node.get('name')}"
                         f"（端口 {r.node.get('port')}，未启动；{tail}）")
        results.append(r)
    return results


# --------------------------------------------------------------------------- 结果核验
def used_certificates(install_dir: str) -> list[str]:
    """扫描生成出来的配置里引用的证书路径，用于核验实际使用了哪张证书。"""
    found: set[str] = set()
    patterns = (r'"?certificate_path"?\s*[:=]\s*"?([^",\n]+)',
                r'"?cert(or)?_path"?\s*[:=]\s*"?([^",\n]+)',
                r'certificate:\s*"?([^\n"]+)"?')
    for root, _dirs, files in os.walk(install_dir):
        for name in files:
            if not name.endswith((".json", ".yaml", ".yml")):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read(20000)
            except OSError:
                continue
            for pat in patterns:
                for m in re.finditer(pat, text):
                    v = (m.group(m.lastindex or 1) or "").strip()
                    if v.startswith("/") and v not in found:
                        found.add(v)
    return sorted(found)


def cleanup_temp(paths: list[str]) -> None:
    """只清理历史遗留的**临时**证书目录；持久目录（data_dir/certs）必须保留，
    因为生成的配置会引用它们。"""
    for p in paths:
        if p and os.path.isdir(p) and p.startswith("/tmp/pcc-certs-"):
            shutil.rmtree(p, ignore_errors=True)
