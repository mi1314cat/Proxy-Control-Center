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


def source_cache() -> str:
    """源码缓存根目录（可用 ``PCC_SOURCE_CACHE`` 覆盖：测试要能造假的缓存）。

    以前这里是模块级常量、只有 xray 一条路会去读它；现在四个内核都可能在
    "安装目录里没有入口脚本"时回退到这里，所以必须可注入（否则单测会读到
    宿主机上的真实缓存，变成"在这台机器上过、在那台机器上挂"）。
    """
    return (os.environ.get("PCC_SOURCE_CACHE") or "").strip() or SOURCE_CACHE


#: 每个内核的「原生入口脚本」相对路径（顺序即优先级）。
#:
#: 这些脚本由内核仓库自己发布，**不一定**会被安装器放进安装目录：
#: 安装器只保证二进制 + 配置 + 服务单元（RN 实测：/root/catmi/mihomo 下只有
#: mihomo/conf/out，没有 src/conf/all.sh）。所以探测必须同时看两个地方：
#:   ① 安装目录（原生落点）
#:   ② 源码缓存（PCC 同步下来的内核仓库快照）
#: 以前只有 xray 有 ②，另外三个一律"入口缺失"→ 前端三个灰按钮点不了（用户报告）。
ENTRY_SPECS: dict[str, dict] = {
    "mihomo": {
        "rels": ["src/conf/all.sh", "conf/all.sh"],
        "label": "全协议入口 src/conf/all.sh",
    },
    "sing-box": {
        "rels": ["sing-box.sh", "conf/batch.sh", "src/conf/batch.sh",
                 "src/sing-box.sh"],
        "label": "全协议入口 sing-box.sh / conf/batch.sh",
    },
    "xray": {
        "rels": ["conf/batch.sh"],
        "label": "批量入口 conf/batch.sh",
    },
    "hysteria2": {
        # HY2 要**两个**文件：kctl.sh 是非交互薄适配层，hy2-panel-b.sh 是它转交的
        # 机器入口（__node_create）。少一个就建不了节点。
        "rels": [],
        "all_of": [["kctl.sh"], ["hy2-panel-b.sh", "hy2-panel.sh"]],
        "label": "非交互入口 kctl.sh + hy2-panel-b.sh",
    },
}

#: 入口脚本的**环境变量逃生口**（按优先级）。
#:
#: 2026-12-11 全新安装验收的教训：`core_install.sh` 只装二进制 + 配置 + 单元，
#: **不铺 `src/`**；而 `project.sync` 的缓存是"仓库根 → projects/<id>/"，两者
#: 布局并不总是同一个相对位置（仓库可能被包一层、也可能换过目录名）。
#: 所以除了"安装目录 / 源码缓存"两个固定落点，再给一个人能兜底的显式覆盖：
#:
#:     PCC_MIHOMO_ALL_SH=/path/to/all.sh      # mihomo 全协议入口
#:     PCC_XRAY_BATCH_SH=/path/to/batch.sh    # xray 批量入口
#:
#: 覆盖值必须存在，否则不生效（不能因为设错环境变量就把"没有入口"变成
#: "有一个不存在的入口"）。
ENTRY_ENV_OVERRIDES: dict[str, tuple[str, ...]] = {
    "mihomo": ("PCC_MIHOMO_ALL_SH", "PCC_MIHOMO_ENTRY"),
    "xray": ("PCC_XRAY_BATCH_SH", "PCC_XRAY_ENTRY"),
    "sing-box": ("PCC_SINGBOX_BATCH_SH", "PCC_SINGBOX_ENTRY"),
    "hysteria2": ("PCC_HY2_KCTL_SH", "PCC_HY2_ENTRY"),
}

#: 源码缓存里"再多找一层"的最大深度。
#:
#: 现场形态：`projects/mihomo/src/conf/all.sh`（仓库根直接克隆）与
#: `projects/mihomo/<repo-name>/src/conf/all.sh`（包了一层）都出现过。
#: 只认前者会在后者上误报"入口缺失"。深度限制是为了不在大缓存里乱翻。
CACHE_NEST_DEPTH = 3

#: 门控原因（前端按 severity 决定"能点 / 能点但带风险提示 / 不能点 + 写原因"）
GATE_LABELS = {
    "ok": ("可探测", "ok"),
    "cache": ("可探测（用源码缓存里的脚本）", "ok"),
    "partial": ("可探测（信息不全）", "warn"),
    "not_installed": ("该内核未安装", "block"),
    "no_entry": ("找不到原生入口脚本", "block"),
    "wrapper": ("入口是下载壳，拒绝执行", "block"),
    "kctl_missing": ("缺少 kctl.sh", "block"),
}

#: kctl capabilities 的进程内缓存（键 = 脚本真实路径 + mtime）
_CAPS_CACHE: dict[str, tuple[float, dict]] = {}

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
    #: 非交互建节点（内核能力 `server.node.create` 支持时）：
    #: 形如 ["server","node","create","--proto","vless","--port","30001"]，
    #: 由 PCC 直接调 `kctl.sh ... --json`，**不再**往交互菜单里灌 stdin。
    machine_call: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: 原生入口门控（`detect()["gate"]`）：能点 / 不能点 + **具体原因**。
    #: 前端拿它决定复选框是否可点、灰的时候该写什么字。
    gate: dict = field(default_factory=dict)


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
                 "node_name": k.node_name, "gate": k.gate or {},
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


def kctl_capabilities(kctl: str) -> dict:
    """读**这一个** kctl.sh 的 `capabilities --json`（只读，按 mtime 缓存）。

    为什么不去问 `kernelcli`：它的 `find_kctl()` 按 manifest 目录找，找到的
    可能不是即将执行的那个脚本。这里问的就是"待会儿真要跑的那份"，
    它自己说支持什么才算支持（用户要的是"如实反映"，不是我们的猜测）。
    """
    if not kctl or not os.path.isfile(kctl):
        return {}
    try:
        key = os.path.realpath(kctl)
        mtime = os.path.getmtime(key)
    except OSError:
        return {}
    hit = _CAPS_CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    doc: dict = {}
    try:
        p = subprocess.run(["bash", kctl, "capabilities", "--json"],
                           capture_output=True, text=True, timeout=25,
                           stdin=subprocess.DEVNULL, errors="replace")
        doc = _parse_kctl_json(p.stdout or "")
    except Exception:  # noqa: BLE001 —— 读不到能力表不是致命错误
        doc = {}
    _CAPS_CACHE[key] = (mtime, doc)
    return doc


def _kctl_command(kctl: str, key: str) -> dict:
    """kctl capabilities 里某条命令的声明（`{supported, reason, since}`）。"""
    caps = kctl_capabilities(kctl)
    data = caps.get("data") if isinstance(caps.get("data"), dict) else {}
    cmds = data.get("commands") if isinstance(data.get("commands"), dict) else {}
    item = cmds.get(key)
    return item if isinstance(item, dict) else {}


def _gate(code: str, reason: str = "", fix: str = "",
          clickable: bool | None = None) -> dict:
    label, severity = GATE_LABELS.get(code, ("未知状态", "block"))
    if clickable is None:
        clickable = severity != "block"
    return {"code": code, "label": label, "severity": severity,
            "clickable": bool(clickable), "reason": reason, "fix": fix}


def _find_entry(install_dir: str, rels: list[str]) -> tuple[str, str]:
    """在安装目录里找入口脚本 → (path, source)。source = local / ""。"""
    for rel in rels:
        p = os.path.join(install_dir, rel) if install_dir else ""
        if p and os.path.isfile(p):
            return p, "local"
    return "", ""


def _find_cached(kernel: str, rels: list[str]) -> tuple[str, str]:
    """在源码缓存里找入口脚本 → (path, source)。source = cache / ""。

    先试「缓存根 + 相对路径」（仓库根直接克隆，最常见），再在**有限深度**里
    找同名相对路径（`<repo-name>/src/conf/all.sh` 这种被包了一层的布局）。
    """
    root = os.path.join(source_cache(), kernel)
    for rel in rels:
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return p, "cache"
    hit = _find_nested(root, rels, CACHE_NEST_DEPTH)
    return (hit, "cache") if hit else ("", "")


def _find_nested(root: str, rels: list[str], depth: int) -> str:
    """在 root 下最多 depth 层里找「以 rels 之一结尾」的文件 → 绝对路径或 ""。

    只按**相对路径后缀**匹配（不按文件名）：`all.sh` 在 mihomo 仓库里不止一个，
    按文件名猜会挑到协议脚本。多个候选时取**路径最短**的那个（层次最浅，
    最可能是仓库根），并在调用方的 notes 里把真实相对路径写出来。
    """
    if not root or not os.path.isdir(root) or depth <= 0:
        return ""
    hits: list[str] = []
    base = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(base):
        rel_dir = os.path.relpath(dirpath, base)
        level = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
        if level >= depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
        for rel in rels:
            want = rel.replace("/", os.sep)
            for fn in filenames:
                cand = os.path.join(dirpath, fn)
                if cand.endswith(os.sep + want) or os.path.relpath(cand, base) == want:
                    hits.append(cand)
    if not hits:
        return ""
    hits.sort(key=lambda p: (len(os.path.relpath(p, base).split(os.sep)), len(p), p))
    return hits[0]


def _entry_override(kernel: str) -> str:
    """环境变量显式指定的入口脚本（存在才生效，否则当没设）。"""
    for key in ENTRY_ENV_OVERRIDES.get(kernel, ()):
        v = (os.environ.get(key) or "").strip()
        if v and os.path.isfile(v):
            return os.path.abspath(os.path.expanduser(v))
    return ""


def missing_entry_files(kernel: str) -> dict:
    """入口缺失时给「缺哪个文件、去哪找过」的机器可读报告（前端/日志直接用）。

    不猜、"也没有别的路径"这件事必须说清楚：验收现场 mihomo 报的是一句
    `UNSUPPORTED 找不到 /root/catmi/mihomo/src/conf/all.sh`，用户根本不知道
    还有源码缓存这条路可走。
    """
    spec = ENTRY_SPECS.get(kernel) or {}
    rels: list[str] = list(spec.get("rels") or [])
    for group in spec.get("all_of") or []:
        rels.extend(group)
    install_dir = _dir_for(kernel)
    cache_root = os.path.join(source_cache(), kernel)
    checked = [p for p in (install_dir, cache_root) if p]
    return {
        "kernel": kernel,
        "install_dir": install_dir,
        "source_cache": cache_root,
        "missing": rels,
        "checked": checked,
        "hint": (f"执行「同步内核源码」把 {kernel} 仓库快照取到 {cache_root}；"
                 "或用环境变量 " + " / ".join(ENTRY_ENV_OVERRIDES.get(kernel, ()))
                 + " 直接指定入口脚本"),
    }


def _detect_entry(kernel: str, install_dir: str) -> dict:
    """入口脚本探测的**共用实现**（四个内核同一条判定链）。

    返回 {script, source, state, reason, notes, gate}：
      1. 安装目录里有 → 用它（本地脚本优先，永远是第一顺位）；
      2. 安装目录里有但是**下载壳** → 直接拒绝（不能拿壳当"审计过的脚本"，
         更不能反过来偷偷用缓存里的另一份：那会让用户以为在跑本机的脚本）；
      3. 安装目录里没有 → 回退源码缓存（cache）；
      4. 两边都没有 → `no_entry` + 说清放哪儿、怎么补。
    """
    spec = ENTRY_SPECS[kernel]
    if spec.get("all_of"):
        # 多文件契约（HY2）：每个组都要命中，允许"一个在本地、一个在缓存"
        picked: dict[str, tuple[str, str]] = {}
        override = _entry_override(kernel)
        for group in spec["all_of"]:
            if override and group == ["kctl.sh"]:
                picked[group[0]] = (override, "env")
                continue
            path, src = _find_entry(install_dir, group)
            if not path:
                path, src = _find_cached(kernel, group)
            picked[group[0]] = (path, src)
        missing = [g for g, (p, _s) in picked.items() if not p]
        if missing:
            return {
                "script": "", "source": "local", "state": "no_entry",
                "reason": (f"已安装但缺少非交互入口：{install_dir or '(无安装目录)'} "
                           f"与源码缓存 {os.path.join(source_cache(), kernel)} 下都没有 "
                           + " / ".join(missing)),
                "notes": [],
                "gate": _gate("kctl_missing" if missing == ["kctl.sh"] else "no_entry",
                              f"缺少 {' / '.join(missing)}：HY2 只有交互菜单，"
                              "没有 kctl 时 PCC 不能自己写 /etc/hysteria",
                              "执行「同步内核源码」把内核仓库快照取到 "
                              f"{os.path.join(source_cache(), kernel)}"),
            }
        kctl, kctl_src = picked["kctl.sh"]
        panel, _panel_src = picked["hy2-panel-b.sh"] if "hy2-panel-b.sh" in picked \
            else picked["hy2-panel.sh"]
        if _is_wrapper(kctl) or _is_wrapper(panel):
            return {"script": "", "source": "local", "state": "wrapper",
                    "reason": "hy2 的 kctl.sh / hy2-panel-b.sh 是 curl 下载壳，不是本地脚本",
                    "notes": [], "gate": _gate("wrapper", "入口是下载壳", "")}
        notes = [f"非交互入口：{kctl}（写命令转交 {panel} 的机器入口）",
                 "HY2 是单协议：一次建一个节点 = 一个协议位；"
                 "默认节点建完**不启动**，需要再点「启动」"]
        # 能探测（脚本齐）→ 允许点；但 kctl 自己声明不支持就如实标出来，
        # 不要用一句"入口缺失"把它盖成灰按钮（用户要看到具体原因）。
        gate = _gate("ok")
        item = _kctl_command(kctl, "server.node.create")
        if item and item.get("supported") is False:
            why = str(item.get("reason") or "").strip()
            gate = _gate("partial",
                         "kctl 声明 server.node.create 不支持" + (f"：{why}" if why else ""),
                         "升级 hysteria2-core（或换一版 kctl.sh）后才有非交互建节点；"
                         "现在点下去会由内核自己报错，PCC 不替你猜")
            gate["clickable"] = True
            notes.append("kctl 能力：server.node.create 声明为不支持 —— 点下去会拿到内核原文")
        elif not item:
            gate = _gate("partial", "这个 kctl.sh 没有 capabilities 输出，读不到能力声明",
                         "内核仓库版本较旧；PCC 会直接执行，失败时把内核原文带回来")
            gate["clickable"] = True
        if kctl_src == "cache":
            gate = _gate("cache" if gate["code"] == "ok" else gate["code"],
                         gate["reason"], gate["fix"])
            gate["clickable"] = True
            notes.append("脚本来自源码缓存而非安装目录")
        elif not os.path.isfile(os.path.join(os.path.dirname(kctl), os.path.basename(panel))):
            panel_home = hy2_panel_path(kctl)
            if panel_home:
                notes.append(f"面板不在 kctl 同目录：执行时用 HY2_PANEL_B={panel_home} 指过去")
        return {"script": kctl, "source": kctl_src, "state": "ready",
                "reason": "", "notes": notes, "gate": gate}

    rels = list(spec["rels"])
    # ① 环境变量显式覆盖（人已经指了哪份脚本，就以它为准）
    override = _entry_override(kernel)
    if override:
        if _is_wrapper(override):
            return {"script": "", "source": "env", "state": "wrapper",
                    "reason": f"环境变量指定的 {override} 是 curl 下载壳，拒绝执行",
                    "notes": [], "gate": _gate("wrapper", f"{override} 是下载壳", "")}
        return {"script": override, "source": "env", "state": "ready", "reason": "",
                "notes": [f"入口由环境变量显式指定：{override}"], "gate": _gate("ok")}

    path, src = _find_entry(install_dir, rels)
    if path:
        if _is_wrapper(path):
            return {"script": "", "source": "local", "state": "wrapper",
                    "reason": f"{path} 是 curl 下载壳，不是本地脚本",
                    "notes": [], "gate": _gate("wrapper", f"{path} 是 curl 下载壳",
                                               "用「同步内核源码」把真脚本换进来")}
        return {"script": path, "source": "local", "state": "ready",
                "reason": "", "notes": [], "gate": _gate("ok")}

    cached, cache_src = _find_cached(kernel, rels)
    if cached:
        if _is_wrapper(cached):
            return {"script": "", "source": "cache", "state": "wrapper",
                    "reason": f"源码缓存里的 {cached} 是 curl 下载壳，拒绝执行",
                    "notes": [], "gate": _gate("wrapper", f"{cached} 是下载壳", "")}
        cache_root = os.path.join(source_cache(), kernel)
        rel_path = os.path.relpath(cached, cache_root).replace(os.sep, "/")
        note = f"使用源码缓存里的 {os.path.basename(cached)}"
        if rel_path not in rels:
            # 命中的是"多包了一层"的布局：必须把真实相对路径写出来，
            # 否则用户按 reason 里写的 `src/conf/all.sh` 去缓存里找会找不到。
            note = (f"使用源码缓存里的 {rel_path}"
                    f"（不在缓存根的 {' / '.join(rels)}，而在子目录里）")
        return {
            "script": cached, "source": "cache", "state": "ready", "reason": "",
            "notes": [note + "（安装目录中不存在；内核仓库不把入口脚本装进安装目录）"],
            "gate": _gate("cache", "本机安装目录里没有入口脚本，用源码缓存里的那一份",
                          f"想让本机自带脚本：把内核仓库放到 {install_dir or '(安装目录)'}"),
        }

    env_hint = " / ".join(ENTRY_ENV_OVERRIDES.get(kernel, ()))
    return {
        "script": "", "source": "local", "state": "no_entry",
        "reason": (f"已安装但缺少全协议入口：安装目录 {install_dir} 里没有 "
                   f"{' / '.join(rels)}，源码缓存 {os.path.join(source_cache(), kernel)}"
                   f"（含 {CACHE_NEST_DEPTH} 层子目录）里也没有。"),
        "notes": [],
        "gate": _gate(
            "no_entry",
            f"{' / '.join(rels)} 在本机安装目录与源码缓存里都找不到",
            f"执行「同步内核源码」把脚本取到 "
            f"{os.path.join(source_cache(), kernel)}"
            + (f"；或用环境变量 {env_hint} 直接指定入口脚本" if env_hint else "")),
    }


def detect(kernel: str) -> dict:
    """返回该内核的原生入口可用性（含**为什么不能点**的机器可读原因）。

    返回值（向后兼容旧字段）：
      kernel / install_dir / script / available / state / reason / source / notes
    新增：
      gate = {code,label,severity,clickable,reason,fix}
        * severity=ok    能探测，点得动；
        * severity=warn  能点，但信息不全 / 内核声明能力受限（前端给黄色提示）；
        * severity=block 不能点，reason + fix 说明**具体**原因与下一步。
    """
    d = _dir_for(kernel)
    out = {"kernel": kernel, "install_dir": d, "script": "", "available": False,
           "state": "not_installed", "reason": "", "source": "local", "notes": [],
           "gate": _gate("not_installed")}

    if not d:
        dirs = " / ".join(INSTALL_DIRS.get(kernel, []))
        out["gate"] = _gate(
            "not_installed", f"本机没有 {kernel} 的安装目录（找过 {dirs}）",
            "先在「内核安装」里把它装上；未安装的内核没有可调的脚本")
        out["reason"] = (f"本机未安装 {kernel}（找不到 {INSTALL_DIRS.get(kernel)}）；"
                         "需先运行该项目的安装脚本")
        return out

    if kernel not in ENTRY_SPECS:
        out["reason"] = f"未知内核: {kernel}"
        out["gate"] = _gate("no_entry", out["reason"], "PCC 未登记该内核的入口脚本")
        return out

    det = _detect_entry(kernel, d)
    out.update({k: det[k] for k in ("script", "source", "state", "notes")})
    out["available"] = det["state"] == "ready" and bool(det["script"])
    out["reason"] = det["reason"]
    out["gate"] = det["gate"]
    if not out["available"] and out["gate"]["code"] in ("ok", "cache"):
        # 兜底：状态不一致时宁可说"不能点"，也不留一个没有原因的灰按钮
        out["gate"] = _gate("no_entry", out["reason"], "")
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
         server_name: str = "", cert_cn: str = "") -> DeployPlan:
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
        kp.gate = dict(det.get("gate") or {})
        ports_k = sorted(spans.get(k) or [])
        if ports_k:
            kp.port_start = ports_k[0]
            kp.port_end = ports_k[-1]

        if cert:
            kp.cert_mode = "real"
            kp.cert_path = cert.get("cert_path", "")
            kp.key_path = cert.get("key_path", "")
            # 多 SAN 证书：用用户**挑中的那个域名**（不是证书主域名）
            kp.cert_domain = (cert.get("cert_domain") or cert.get("domain") or "")
        elif cert_cn:
            # 自签模式：用户填的域名/CN 由内核自签时使用（目前只有 HY2 用它）
            kp.cert_domain = cert_cn

        if kp.available:
            _fill_command(kp, cert_dir, cert_notes, name)
            if det.get("source") == "cache" and not any(
                    "源码缓存" in n for n in kp.notes):
                kp.notes.append("脚本来自源码缓存而非安装目录")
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


def hy2_panel_path(kctl_path: str) -> str:
    """找 kctl 要转交的面板脚本 `hy2-panel-b.sh` → 绝对路径（找不到返回空串）。

    **这是 HY2 建节点失败（RN 2026-12-08，`MISSING_DEPENDENCY`）的根因修复点。**
    kctl.sh 自己只在这几个位置找面板：`$HY2_PANEL_B` → 自己所在目录 →
    `/root/catmi/hy2/` → `$INSTALL_DIR` → `/opt/hysteria2/`。而 PCC 的源码缓存在
    `/var/lib/proxy-control-center/projects/hysteria2/`，不在它的搜索范围里；
    于是"安装目录有 kctl.sh、面板只在缓存"这种混搭在探测阶段显示 `ready`，
    真跑起来 kctl 却必然报 `MISSING_DEPENDENCY: 缺少可用的 hy2-panel-b.sh`。

    所以把面板位置**显式**通过 `HY2_PANEL_B` 传给 kctl（它的第一优先级），
    并且优先取 kctl 同目录的那一份（同一来源，版本一致）。
    """
    d = os.path.dirname(kctl_path or "")
    if d:
        for name in HY2_PANEL:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    for name in HY2_PANEL:
        p = os.path.join(source_cache(), "hysteria2", name)
        if os.path.isfile(p):
            return p
    return ""


def hy2_sample_config_reason(path: str = "") -> str:
    """HY2 的**服务级**配置是不是还没被任何节点覆盖的上游样例 → 返回原因（人话）。

    判据只有两条文件事实：
      1. 没有任何生效的 `listen:` 行（上游样例里只有注释 `# listen: :443`）；
      2. 还留着上游占位 `your.domain.net` / `your@email.com`。

    命中时 hysteria 会用**内置默认 `:443`** 启动；RN 上 UDP 443 被 nginx 的
    HTTP/3 占着，于是 `FATAL: listen udp :443: bind: address already in use`，
    单元三秒一重启。PCC 不替用户改 `/etc/hysteria`，所以这里只**如实判定**，
    由调用方决定"不启动 + 说清原因"。
    """
    p = path or os.path.join(INSTALL_DIRS["hysteria2"][1], "config.yaml")
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read(200_000)
    except OSError:
        text = ""
    if not text:
        return ""
    body = [ln for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]
    has_listen = any(ln.split(":", 1)[0].strip() == "listen"
                     for ln in body if ":" in ln)
    placeholder = any(m in text for m in ("your.domain.net", "your@email.com"))
    if has_listen and not placeholder:
        return ""
    why = []
    if not has_listen:
        why.append("没有生效的 listen 行（hysteria 会用内置默认 :443）")
    if placeholder:
        why.append("acme 域名还是占位值 your.domain.net")
    return (f"服务配置 {p} 还是上游样例：" + "、".join(why)
            + "；端口 443 若被别的服务（例如 nginx 的 HTTP/3）占着，启动会直接 FATAL")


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
        dom = kp.cert_domain or hy2_default_masq_domain()
        argv += ["--domain", dom]
        kp.notes.append(f"没有可用证书 → 用内核自签（--domain {dom}，每节点一张证书）")
    argv += ["--json"]
    kp.argv = argv
    # 面板位置显式传进去：kctl 不认 PCC 的源码缓存，混搭时只有这条路能过。
    panel = hy2_panel_path(kp.script)
    kp.env = {"HY2_PANEL_B": panel} if panel else {}
    if panel and os.path.dirname(panel) != os.path.dirname(kp.script or ""):
        kp.notes.append(f"面板取自源码缓存：{panel}（经 HY2_PANEL_B 传给 kctl）")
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


def _validate_reason(detail: str, cmd: str, code=None) -> str:
    """校验失败原因**绝不允许为空**（RN 2026-12-08：界面上只剩冒号）。

    优先级：内核给的结构化原因 > 校验器 stderr > 一条把命令与退出码写清楚的兜底。
    "没有原因"本身就是信息：说明校验器自己没说话，用户需要看到是哪条命令。
    """
    text = str(detail or "").strip()
    if text:
        return text[:600]
    tail = f"（命令：{cmd}）" if cmd else ""
    if code is not None:
        tail = f"（退出码 {code}{'；命令：' + cmd if cmd else ''}）"
    return "内核校验器没有给出原因" + tail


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
        # 面板位置显式传给 kctl（`HY2_PANEL_B` 是它的第一优先级）。
        # 建节点那条路（`_fill_hy2`）早就这么传了，校验却没传 —— RN 现场于是出现
        # "节点确实建成了、校验却说缺少 hy2-panel-b.sh"的自相矛盾结果。
        panel = hy2_panel_path(kctl)
        env = {"HY2_PANEL_B": panel} if panel else {}
        r = _run(argv, env, install_dir, timeout)
        doc = _parse_kctl_json(r["stdout"])
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        ok = data.get("ok")
        if ok is None:                       # 内核没回 ok（脚本坏了/版本旧）→ 只报现象
            ok = r["ok"]
        errors = data.get("errors") or []
        # kctl 的**结构化** message/code 是权威：`MISSING_DEPENDENCY: 缺少可用的
        # hy2-panel-b.sh` 这类原因只在这里，以前被丢掉 → 界面只剩一个冒号。
        kcode = str(doc.get("code") or "").strip()
        kmessage = str(doc.get("message") or "").strip()
        parts = [str(x) for x in errors if str(x).strip()]
        if kmessage:
            parts.append(kmessage)
        detail = "；".join(parts)[:600] or (r["stderr"] or "").strip()[-600:]
        if not detail and kcode:
            detail = f"内核校验器返回 {kcode}"
        return {"cmd": " ".join(argv), "ok": bool(ok) if ok is not None else None,
                "detail": _validate_reason(detail, " ".join(argv), r.get("code")),
                "code": kcode}

    # sing-box 的校验用**内核二进制自己**（`sing-box check -D <root> -C <config>`）：
    # `conf/batch.sh` 建出来的是一组 *.json（RN 实测 12 个），只有二进制能整体校验。
    # 以前这里写的是 `<install_dir>/sing-box.sh check`——那个文件根本不在安装目录里
    # （入口脚本由内核仓库发布，不在安装落点），于是**校验必然失败**，把已经建好的
    # 节点误报成"配置校验失败，No such file or directory"。
    if kernel == "sing-box":
        binary = ""
        for cand in (os.path.join(install_dir, "sing-box"),
                     "/usr/local/bin/sing-box", "/usr/bin/sing-box"):
            if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
                binary = cand
                break
        cfg_dir = os.path.join(install_dir, "config")
        if binary and os.path.isdir(cfg_dir):
            argv = [binary, "check", "-D", install_dir, "-C", cfg_dir]
            r = _run(argv, {}, install_dir, timeout)
            return {"cmd": " ".join(argv), "ok": bool(r["ok"]),
                    "detail": _validate_reason((r["stderr"] or r["stdout"])[-600:],
                                               " ".join(argv), r.get("code"))}
        script = detect(kernel).get("script") or ""
        if script:
            argv = ["bash", script, "check"]
            r = _run(argv, {}, os.path.dirname(script) or install_dir, timeout)
            return {"cmd": " ".join(argv), "ok": bool(r["ok"]),
                    "detail": _validate_reason((r["stderr"] or r["stdout"])[-600:],
                                               " ".join(argv), r.get("code"))}
        return {"cmd": "", "ok": None,
                "detail": "找不到 sing-box 二进制与校验脚本 → 本次未校验"}

    cmds = {
        "xray": ["xray", "run", "-test", "-confdir", os.path.join(install_dir, "conf")],
        "mihomo": [os.path.join(install_dir, "mihomo"), "-t", "-d",
                   os.path.join(install_dir, "conf")],
    }
    argv = cmds.get(kernel)
    if not argv:
        return {"cmd": "", "ok": None, "detail": "该内核没有可用的校验命令"}
    exe = argv[0]
    if os.path.sep in exe and not os.path.isfile(exe):
        return {"cmd": " ".join(argv), "ok": None, "detail": f"校验器不存在: {exe}"}
    r = _run(argv, {}, install_dir, timeout)
    return {"cmd": " ".join(argv), "ok": r["ok"],
            "detail": _validate_reason((r["stderr"] or r["stdout"])[-600:],
                                       " ".join(argv), r.get("code"))}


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
            # 原因不许为空（与 node_run 同一口径：界面上只剩"配置校验失败"没有下文，
            # 用户根本不知道要修哪一半）
            why = str(val.get("detail") or "").strip() or _validate_reason(
                "", str(val.get("cmd") or ""))
            r.message = "生成成功但配置校验失败：" + why[:300]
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
