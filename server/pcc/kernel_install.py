"""四核「后台一键安装」：非交互优先，PTY 自动驱动兜底（问题 2）。

背景（用户原话）：
    「我点一键安装的一瞬间，它直接跳到 Xray 的安装，安装失败，进入了 Xray 的
      面板。一键安装最好尽量减少终端，在我们后台去安装，然后显示'安装成功完成'。」

旧行为：`KernelInstallPanel` 发现安装动作是 manifest 里的 `kind=pty`（xray 的
`install.sh`、mihomo/sing-box 的 `install.sh`、HY2 的 `hy2-panel-b.sh` 都是交互
菜单）→ 直接 `navigate(/console)` 打开网页终端。用户点一下就被带到另一个页面，
安装脚本在终端里等人输入，PCC 既不跟踪结果、也不会告诉用户"装完了"。

本模块把安装搬回后台，顺序是：
  1. **优先**调用内核仓库自带的**非交互入口**（每个 recipe 都写明依据 file:line）；
  2. 非交互入口不存在（源码缓存里缺那个脚本）时，退回 **PTY 自动驱动**：服务端
     建一个真实 PTY（复用 `pty.session.PtySession`，不打开用户可见终端），按
     expect/send 脚本回答原项目菜单，全程写入任务日志；
  3. 两者都不可用 → 标记 `manual`，前端只给"手动进终端"按钮（绝不自动跳转）。

结果状态机（每个内核独立，失败**不影响**其它内核）：
    pending → running → succeeded | degraded | failed | skipped | manual

`succeeded` 的判据在 2026-12-08 收紧过一次（用户原话："有两个内核没有运行起来"、
"Hysteria2 好像也没有开机自启"）：

    装完只看 `installed` 是**不够**的 —— 四个内核的安装器行为不一致：
      * xray  `bin/xray_install.sh:435,466` → `enable` + `restart` + `is-active` 复查；
      * mihomo `core_install.sh:812,816`    → `enable` + `restart` + `is-active` 复查；
      * sing-box `core.sh:135-136`         → 只 `enable`，**从不 start**；
      * hysteria2（PCC 走官方 `get.hy2.sh`）→ 只落二进制与单元文件，`enable`/`start` 都没有。
    所以 PCC 在每个内核安装脚本退出码 0 之后必须自己收敛服务（`converge_service`）：
    补 `enable` → 补 `start` → 轮询 `active + MainPID≠0 稳定 1.5s` → 轮询端口监听，
    并把 installed / enabled / running / listening **分开报**。任一项 false → `degraded`，
    UI 上直接标出来（不再拿一句"安装成功"盖住"其实没在跑"）。
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import Callable

from . import readers, util
from .config import CONFIG

#: 与 batch.py / api_deploy.py 同一个四核清单与顺序
KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")
#: 显示名只从 readers 取（后端唯一真源，见 readers.KERNEL_LABEL 的注释）
KERNEL_LABEL = readers.KERNEL_LABEL
ROLES = ("server", "client")

#: 每个内核安装后的落点（readers.py 的探测目录；默认值取自内核仓库的安装器）
INSTALL_ROOTS: dict[tuple[str, str], str] = {
    ("xray", "server"): "/root/catmi/xray",
    ("xray", "client"): "/opt/xray-browser-dialer",
    ("mihomo", "server"): "/root/catmi/mihomo",
    ("mihomo", "client"): "/root/catmi/mihomo-client",
    ("sing-box", "server"): "/root/catmi/sing-box",
    ("sing-box", "client"): "/opt/sb-client",
    # HY2 的**安装根**必须是 /root/catmi/hy2（面板与 kctl.sh 共同的生产默认，
    # 也是 manifest 的 roles.<role>.install_dir）：`/etc/hysteria` 只是**配置目录**
    # （kctl 的 `$HY2_ETC`），2026-12-11 验收里把它当安装根 → kctl 的
    # `$INSTALL_DIR/*` 命令永远回「安装目录不存在」。新装落这里（
    # `_ensure_install_root` 会建目录），老机器的 /etc/hysteria 由
    # `kctlroot` 的探测兜住。
    ("hysteria2", "server"): "/root/catmi/hy2",
    ("hysteria2", "client"): "/root/catmi/hy2_client",
}

#: 单个内核的安装超时（下载内核二进制可能很慢；外部可用 PCC_INSTALL_TIMEOUT 覆盖）
DEFAULT_TIMEOUT = int(os.environ.get("PCC_INSTALL_TIMEOUT", "1800"))

#: 非交互 recipe。`script` 是相对「源码缓存根」的路径；`argv` 里的 {script}/
#: {root} 在运行时替换。`basis` 是给交付/UI 看的依据（内核仓库 file:line）。
#:
#: 注意：这里**没有** `bash -c` / `curl | bash` —— 一律 argv 直启，下载只落到
#: 临时文件再 `bash <file>`，便于审计（脚本内容可在日志里回看）。
RECIPES: dict[tuple[str, str], dict] = {
    ("xray", "server"): {
        "mode": "exec",
        "script": "bin/xray_install.sh",
        "argv": ["bash", "{script}"],
        "env": {"XRAY_INSTALL_DIR": "{root}"},
        "basis": "xray--core/bin/xray_install.sh（6 步安装：系统检查→目录→内核→"
                 "00-base.json→xrayls.service→校验启动；除 rollback 外没有任何 read）；"
                 "manifest 已登记 core.install.server.batch",
        "probe": "xray.server",
    },
    ("xray", "client"): {
        "mode": "exec",
        "script": "Client/RUN.sh",
        "argv": ["bash", "{script}", "--yes"],
        "env": {"XBD_PREFIX": "{root}"},
        "basis": "xray--core/Client/RUN.sh:175（--yes → YES_MODE=1，全自动）与 "
                 "RUN.sh:185（装完直接退出，退出码有意义）；l.sh:100-136 把 --yes 透传",
        "probe": "xray.client",
    },
    ("mihomo", "server"): {
        "mode": "exec",
        "script": "src/core_install.sh",
        "argv": ["bash", "{script}"],
        "env": {"INSTALL_DIR": "{root}", "SERVICE_NAME": "mihomo",
                "MIHOMO_SKIP_IF_PRESENT": "0"},
        "basis": "mihomo--core/install.sh:499-501 的服务端安装只做 "
                 "fetch_repo + `INSTALL_DIR=... bash src/core_install.sh`；"
                 "core_install.sh:470-472 用 MIHOMO_SKIP_IF_PRESENT=0 强制重装，"
                 "pick_proxy 在非 TTY 下静默直连（core_install.sh:227-236）",
        "probe": "mihomo.server",
    },
    ("mihomo", "client"): {
        "mode": "exec",
        "script": "src/core_install.sh",
        "argv": ["bash", "{script}"],
        "env": {"INSTALL_DIR": "{root}", "SERVICE_NAME": "mihomo-client",
                "MIHOMO_SKIP_IF_PRESENT": "0"},
        "basis": "mihomo--core/install.sh:499-501 客户端同一条内核安装器，仅换 "
                 "INSTALL_DIR/SERVICE_NAME（install.sh:505-506）",
        "probe": "mihomo.client",
    },
    ("sing-box", "server"): {
        "mode": "exec",
        "script": "src/conf/core.sh",
        "argv": ["bash", "{script}", "install"],
        "env": {"SB_ROOT": "{root}"},
        "basis": "sing-box-core/src/conf/core.sh:1-9（`bash core.sh install` 是"
                 "文档化的非交互入口）与 core.sh:221-230（安装 + 补 service）；"
                 "唯一 read 在 uninstall（core.sh:207）",
        "probe": "sing-box.server",
    },
    ("sing-box", "client"): {
        "mode": "exec",
        "script": "src/client/client.sh",
        "argv": ["bash", "{script}", "install"],
        "env": {"CLIENT_ROOT": "{root}"},
        "basis": "sing-box-core/src/client/client.sh:2713（install) do_install）",
        "probe": "sing-box.client",
    },
    ("hysteria2", "server"): {
        "mode": "exec",
        # 内核仓库没有独立的「只装内核」脚本；面板自己也是用官方安装器（
        # hy2-panel-b.sh:1592 `bash <(curl -fsSL --max-time 120 https://get.hy2.sh/)`）。
        # 这里下载到临时文件再执行，避免 curl|bash 不可审。
        "download": "https://get.hy2.sh/",
        "argv": ["bash", "{script}"],
        "env": {},
        "basis": "hysteria2-core/hy2-panel-b.sh:1590-1593（install_hysteria 里唯一的"
                 "内核安装动作就是官方 get.hy2.sh，本身无提问）",
        "probe": "hysteria2.server",
        "note": "只装内核二进制与服务用户；节点/证书/端口由后续「一键部署」用 kctl 建",
    },
    ("hysteria2", "client"): {
        "mode": "exec",
        "download": "https://get.hy2.sh/",
        "argv": ["bash", "{script}"],
        "env": {},
        "basis": "hysteria2-core/hy2-panel-b.sh:2780 client_kernel_install 同样走 "
                 "官方 get.hy2.sh（客户端只需要同一个二进制）",
        "probe": "hysteria2.client",
        "note": "客户端配置不在这一层：由客户端面板 / kctl 生成",
    },
}

#: PTY 自动驱动 recipe：只在非交互入口的脚本不在本机时兜底。
#: **全部标注 fragile** —— 内核改菜单/提示语就会失配（用户要求显式标注）。
#: steps = [(expect 正则, send 字符串)]，按顺序匹配终端输出。
PTY_FALLBACK: dict[tuple[str, str], dict] = {
    ("xray", "server"): {
        "script": "install.sh", "argv": ["bash", "{script}", "server"],
        "steps": [(r"请输入选项|请选择", "7"), (r"请输入选项|请选择", "1"),
                  (r"按回车|回车继续", "\n")],
        "basis": "xray--core/install.sh server → 面板「7) 安装内核 → 1) 安装」",
    },
    ("mihomo", "server"): {
        "script": "install.sh", "argv": ["bash", "{script}", "server"],
        "steps": [(r"请选择|请输入选项", "0"), (r"按回车|回车继续", "\n")],
        "basis": "mihomo--core/install.sh:814（server）装完直接进面板，菜单 0 退出",
    },
    ("sing-box", "server"): {
        "script": "install.sh", "argv": ["bash", "{script}", "server"],
        "steps": [(r"按回车|回车继续", "\n"), (r"请输入选项", "0")],
        "basis": "sing-box-core/install.sh:681-683（装完 read 回车进面板）",
    },
    ("hysteria2", "server"): {
        "script": "hy2-panel-b.sh", "argv": ["bash", "{script}"],
        "steps": [
            (r"请输入选项 \[1-4 / 0\]", "4"),      # 系统与内核
            (r"请输入选项 \[0-4\]", "3"),          # 整机初始化 / 重装
            (r"伪装域名.*直接回车随机|请输入选项 \[1-", "\n"),
            (r"证书方案|选择 \(默认1\)", "\n"),
            (r"监听端口", "\n"),
            (r"端口跳跃", "\n"),
            (r"salamander|流量混淆", "\n"),
            (r"是否开启 ECH", "\n"),
            (r"限速/拥塞方式|选择 \(默认1\)", "\n"),
            (r"请输入对应的数字选择", "1"),
        ],
        "basis": "hysteria2-core/hy2-panel-b.sh:8502(主菜单 4) → 8047(系统与内核 3)；"
                 "后续提问按 install_hysteria 的默认值回车",
    },
}

#: 安装完必须把**脚本树**铺到安装根的内核（安装器只下载二进制的那种组合）。
#:
#: sing-box 的 kctl.sh / 面板判定"安装根"用的是 `_is_root()`：根下必须有
#: `sing-box.sh` / `src/client/client.sh` / `conf/`。PCC 的非交互入口
#: `bash src/conf/core.sh install` 只下载内核二进制 → 安装根里没有脚本，
#: 于是 `kctl sing-box ...` 一律回 `DEPENDENCY_MISSING`「找不到安装目录」，
#: 能力表全 null（2026-12-11 全新安装验收现场原文）。内核自己的 `install.sh`
#: 在 `do_server()` 里做的正是"把 src/conf/ 与 src/sing-box.sh 铺进安装根"，
#: PCC 照同一份布局补齐（来源 = 源码缓存，不联网、不生成任何配置）。
SCRIPT_TREES: dict[tuple[str, str], tuple[str, ...]] = {
    ("sing-box", "server"): ("src/conf", "src/sing-box.sh"),
}


#: 探测函数映射（readers.py 只读探测：安装完必须能被 PCC 自己认出来）
_PROBES: dict[str, Callable[[], "readers.CoreReport"]] = {
    "xray.server": readers.probe_xray_server,
    "xray.client": readers.probe_xray_client,
    "mihomo.server": lambda: readers.probe_mihomo("server"),
    "mihomo.client": lambda: readers.probe_mihomo("client"),
    "sing-box.server": lambda: readers.probe_singbox("server"),
    "sing-box.client": lambda: readers.probe_singbox("client"),
    "hysteria2.server": lambda: readers.probe_hysteria2("server"),
    "hysteria2.client": lambda: readers.probe_hysteria2("client"),
}

# --------------------------------------------------------------------------- 服务收敛
#: 装完之后 PCC 自己必须收敛的 systemd 单元。
#:
#: 主单元直接取 `serviceops.UNITS`（**唯一真源**，四个内核 × 两个角色与启停接口同一口径），
#: 这里只补一件事：HY2 多节点用的是**实例单元** `hysteria-server@<节点名>.service`，
#: 它们和主单元是两套东西 —— 只 enable 主单元的话，"重启机器后节点全都不起来"，
#: 而 `is-enabled hysteria-server.service` 仍然回 enabled，用户看不出问题
#: （RN 实测：主单元与模板都是 disabled）。
#:
#: 注意：**模板本身不能 enable**。RN 上 systemd 直接拒绝：
#:     systemctl enable hysteria-server@.service
#:     → Failed to enable unit: Refusing to operate on template unit
#:       hysteria-server@.service when destination unit multi-user.target is a
#:       non-template unit
#: 所以 CC 只 enable "已经存在的实例"，没有实例时如实说明"等节点建出来后再按实例 enable"，
#: 不假装模板已开机自启。
INSTANCE_TEMPLATES: dict[tuple[str, str], tuple[str, ...]] = {
    ("hysteria2", "server"): ("hysteria-server@.service",),
}

#: 实例单元的匹配（`hysteria-server@<name>.service`；模板本身不算）
_INSTANCE_RE = re.compile(r"^(?P<stem>.+)@(?P<inst>[^.]+)\.service$")

#: 启动后的稳定观察窗口：`active` 且 MainPID≠0 要**连续**保持这么久才算真的在跑。
#: 进程起来就死（缺配置 / 端口被占 / 证书不对）在 1.5s 内一定会翻成 failed，
#: 沿用 `kctl server node start` 那套判据（不是看 systemctl 的返回码）。
SERVICE_SETTLE = float(os.environ.get("PCC_SERVICE_SETTLE", "1.5"))
#: 等服务变成 active 的上限
SERVICE_START_TIMEOUT = float(os.environ.get("PCC_SERVICE_START_TIMEOUT", "8"))
#: 等端口开始监听的上限（内核起来到 bind 之间有一小段空窗）
SERVICE_LISTEN_TIMEOUT = float(os.environ.get("PCC_SERVICE_LISTEN_TIMEOUT", "3"))
SERVICE_POLL = float(os.environ.get("PCC_SERVICE_POLL", "0.25"))

#: 失败时回给用户的 journal 行数
JOURNAL_LINES = 12

#: 每个内核「没跑起来」时最可能的下一步（不是通用废话，按内核的真实成因写）
SUGGESTIONS: dict[str, str] = {
    "xray": "看 xray -test -confdir <安装目录>/conf 的输出；端口被占或配置坏了都会让 "
            "xrayls.service 起来就退",
    "mihomo": "看 <安装目录>/error-mihomo.log 与 mihomo -t -d <安装目录>/conf；"
              "配置校验不过时单元会 restart 循环",
    "sing-box": "sing-box 首次安装后配置目录是空的（内核原文：首次安装：回到主菜单执行"
                "『初始化基础配置』生成 00-log.json 等）——先建节点或初始化配置，服务才有"
                "东西可跑",
    "hysteria2": "官方 get.hy2.sh 只装二进制与单元文件、不生成 /etc/hysteria/config.yaml；"
                 "HY2 是「一个节点一个单元」，先建一个节点再启动"
                 "（hysteria-server@<节点名>.service）",
}


def has_systemd() -> bool:
    """本机有没有可用的 systemd（没有就不猜 enabled/running，一律 None）。"""
    return os.path.isdir("/run/systemd/system")


def _systemctl(*args: str, timeout: float = 8.0) -> tuple[int, str]:
    """调 systemctl（**唯一的执行入口**，测试只替换这一个函数）。

    只做 enable/start/stop/show/is-enabled/is-active/journalctl 这类操作；
    PCC 不改内核配置（那是内核脚本/`kctl` 的事）。
    """
    argv = ["systemctl", *[a for a in args if a]]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace")
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except FileNotFoundError:
        return 127, f"not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _journalctl(unit: str, lines: int = JOURNAL_LINES) -> str:
    try:
        p = subprocess.run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager",
                            "--output", "cat"],
                           capture_output=True, text=True, timeout=8,
                           stdin=subprocess.DEVNULL, errors="replace")
        return (p.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def unit_candidates(kernel: str, role: str) -> list[str]:
    """本内核本角色要收敛的单元（主单元优先，其次实例模板）。"""
    from . import serviceops
    main = serviceops.UNITS.get((kernel, role), "")
    out = [main] if main else []
    out.extend(INSTANCE_TEMPLATES.get((kernel, role), ()))
    return [u for u in out if u]


def instance_units(template: str) -> list[str]:
    """已经存在的实例单元（`hysteria-server@<name>.service`）。

    来源两处并集（都只读）：
      1. 单元目录里真实存在的文件（`/etc/systemd/system/hysteria-server@x.service`）；
      2. `systemctl list-units --all` 里已经加载的实例（enabled 的实例会有 wants 链接）。
    模板本身**永远不算**实例 —— enable 模板会被 systemd 拒绝。
    """
    if not template:
        return []
    m = _INSTANCE_RE.match(template)
    stem = m.group("stem") if m else template.rsplit("@", 1)[0]
    out: set[str] = set()
    for d in readers.unit_search_dirs():
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            mm = _INSTANCE_RE.match(name)
            if mm and mm.group("stem") == stem and f"{stem}@{mm.group('inst')}.service" != template:
                out.add(name)
    try:
        for name in readers.list_units():
            mm = _INSTANCE_RE.match(name)
            if mm and mm.group("stem") == stem and name != template:
                out.add(name)
    except Exception:  # noqa: BLE001 —— 列不出来就只用文件系统里的
        pass
    return sorted(out)


def unit_present(unit: str) -> str:
    """单元文件路径（找不到 → 空串）。只看文件，不调 systemctl。"""
    return readers.unit_path(unit) if unit else ""


def unit_enabled(unit: str) -> bool | None:
    """开机自启（走 `_systemctl` 这一个入口，解析与 `readers.parse_enabled` 同口径）。"""
    if not unit:
        return None
    code, out = _systemctl("is-enabled", unit, timeout=5)
    return readers.parse_enabled(code, out)


def unit_show(unit: str) -> dict:
    """`systemctl show` 的三件套：ActiveState / SubState / MainPID（读不到就空）。

    为什么**不用** `--value`：`systemctl show -p A,B,C --value` 返回的是
    **属性定义顺序**，不是你请求的顺序。RN（systemd 257）实测：
        systemctl show mihomo.service -p ActiveState,SubState,MainPID --value
        → 0 / inactive / dead        ← 第一行是 MainPID！
    按位置解析会把 PID 当 ActiveState、把 "inactive" 当 PID（int() 失败 → 0），
    于是**所有内核都被判成"没在跑"**（2026-12-08 RN 实测：四个全 degraded）。
    所以这里只解析 `Key=Value` 行，一个键一个值，与顺序无关。
    """
    if not unit:
        return {"active_state": "", "sub_state": "", "main_pid": 0}
    code, out = _systemctl("show", unit, "-p", "ActiveState,SubState,MainPID",
                           timeout=6)
    fields: dict[str, str] = {}
    for line in (out or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip():
            fields[key.strip().lower()] = value.strip()
    if code != 0 or not fields:
        return {"active_state": unit_state_text(unit), "sub_state": "",
                "main_pid": 0}
    try:
        pid = int(fields.get("mainpid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return {"active_state": fields.get("activestate", ""),
            "sub_state": fields.get("substate", ""), "main_pid": pid}


def unit_state_text(unit: str) -> str:
    if not unit:
        return ""
    code, out = _systemctl("is-active", unit, timeout=5)
    text = (out or "").strip().splitlines()
    return (text[0].strip() if text else "") or ("" if code == 0 else "unknown")


def exec_start_of(unit_file: str) -> str:
    """从单元文件里读 `ExecStart=`（首个二进制），用于判"装的东西还在不在"。"""
    if not unit_file:
        return ""
    try:
        with open(unit_file, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("ExecStart="):
            return line.partition("=")[2].strip()
    return ""


def wait_running(unit: str, *, deadline: float | None = None,
                 settle: float | None = None) -> dict:
    """轮询到 `active` 且 MainPID≠0 **稳定** `settle` 秒。

    只看 systemctl 的返回码会漏掉"起来就死"：`systemctl start` 对 Type=simple 的
    单元在 fork 之后立刻回 0，进程 0.2s 后退出也算成功。所以这里必须
    （a）看 ActiveState/MainPID，（b）要求连续稳定 —— 与 `kctl server node start`
    的判据一致（`hy2.py:2070`：不是 systemctl 的返回码，进程起来就死也能被抓住）。
    """
    deadline = SERVICE_START_TIMEOUT if deadline is None else deadline
    settle = SERVICE_SETTLE if settle is None else settle
    t0 = time.monotonic()
    stable_since: float | None = None
    last = {"active_state": "", "sub_state": "", "main_pid": 0}
    while True:
        last = unit_show(unit)
        alive = last["active_state"] == "active" and int(last["main_pid"] or 0) > 0
        if alive:
            now = time.monotonic()
            if stable_since is None:
                stable_since = now
            elif now - stable_since >= settle:
                return {"ok": True, **last, "stable_for": round(now - stable_since, 2)}
        else:
            stable_since = None
            # 已经明确 failed 就不用等满超时（省 8s 的等待）
            if last["active_state"] in ("failed", "inactive", "activating-or-failed"):
                return {"ok": False, **last, "stable_for": 0.0}
        if time.monotonic() - t0 >= deadline:
            return {"ok": False, **last, "stable_for": round(settle, 2)}
        time.sleep(max(0.02, SERVICE_POLL))


def unit_pids(unit: str) -> set[int]:
    """单元 cgroup 里的全部进程（MainPID 之外还有子进程/包装脚本）。"""
    pids: set[int] = set()
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/cgroup", "r", encoding="utf-8",
                          errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            if unit and unit in text:
                pids.add(int(name))
    except OSError:
        return pids
    return pids


def listening_ports(unit: str, main_pid: int = 0) -> list[int] | None:
    """该单元的进程正在监听的端口。`None` = 这台机器判不了（没有 ss）。

    为什么要按单元而不是按端口：装完那一刻可能还没有节点，端口是内核自己定的
    （xray 读 conf、mihomo 读 config.yaml、HY2 读 <节点>.yaml），PCC 猜不出来。
    按「这些进程有没有在 listen」判，才既不猜也不漏。
    """
    if not shutil.which("ss"):
        return None
    try:
        p = subprocess.run(["ss", "-H", "-tulnp"], capture_output=True, text=True,
                           timeout=6, stdin=subprocess.DEVNULL, errors="replace")
    except Exception:  # noqa: BLE001
        return None
    if p.returncode not in (0, 1):
        return None
    pids = unit_pids(unit)
    if main_pid and main_pid > 0:
        pids.add(main_pid)
    ports: set[int] = set()
    for line in (p.stdout or "").splitlines():
        m = re.search(r"pid=(\d+)", line)
        if not m:
            continue
        if int(m.group(1)) not in pids:
            continue
        cols = line.split()
        if len(cols) < 5:
            continue
        local = cols[4]
        port = local.rsplit(":", 1)[-1].strip()
        if port.isdigit():
            ports.add(int(port))
    return sorted(ports)


def wait_listening(unit: str, main_pid: int = 0,
                   deadline: float | None = None) -> dict:
    """轮询端口监听：返回 {listening: True|False|None, ports: [...]}。"""
    deadline = SERVICE_LISTEN_TIMEOUT if deadline is None else deadline
    t0 = time.monotonic()
    last: list[int] | None = []
    while True:
        last = listening_ports(unit, main_pid)
        if last is None:
            return {"listening": None, "ports": [], "note": "本机没有 ss，无法判定监听"}
        if last:
            return {"listening": True, "ports": last, "note": ""}
        if time.monotonic() - t0 >= deadline:
            return {"listening": False, "ports": [],
                    "note": "进程在跑但没有任何监听端口"}
        time.sleep(max(0.02, SERVICE_POLL))


def converge_service(kernel: str, role: str,
                     log: Callable[[str], None] | None = None,
                     *, enable: bool = True, start: bool = True,
                     restart: bool = False) -> dict:
    """装完之后把内核**真正**跑起来 + 开机自启，并如实回报四态。

    返回：
        {judged, unit, unit_file, exec_start, exec_exists,
         installed, enabled, running, listening, listen_ports,
         active_state, sub_state, main_pid, actions[], detail, suggestion, ok}

    * `judged=False` → 这台机器没有 systemd（或没有可判定的单元），**不猜**：
      enabled/running/listening 全是 None，调用方按"判不了"处理而不是当成失败。
    * 任一项为 False 时 `ok=False`，`detail` 带内核原文（journal 最后几行），
      `suggestion` 给该内核最可能的下一步。
    * `restart=True`：把「启动」换成「重启」一次 —— 用于安装器已经先启动过、
      随后 PCC 又恢复了旧节点配置的场景（`start` 对已 active 的单元是空操作，
      配置不会重载，RN 2026-12-15 现场 xray/mihomo 因此 0 节点在听）。
    """
    say = log or (lambda _line: None)
    out: dict = {
        "judged": False, "unit": "", "unit_file": "", "exec_start": "",
        "exec_exists": None, "installed": True, "enabled": None, "running": None,
        "listening": None, "listen_ports": [], "active_state": "", "sub_state": "",
        "main_pid": 0, "actions": [], "detail": "", "suggestion": "", "ok": False,
        "template": "", "skipped_start": "",
    }
    if not has_systemd():
        out["detail"] = "本机没有 systemd（/run/systemd/system 不存在），服务与开机自启判不了"
        return out

    candidates = unit_candidates(kernel, role)
    if not candidates:
        out.update(judged=True, running=False, listening=False, active_units=[],
                   detail=f"{kernel}/{role} 没有登记 systemd 单元名",
                   suggestion="该内核该角色没有服务单元，无法自动收敛；请手工确认")
        return out

    unit = ""
    for cand in candidates:
        if unit_present(cand):
            unit = cand
            break
    template = candidates[1] if len(candidates) > 1 else ""
    if not unit:
        # 一个单元文件都没有：内核装上去了但没有 service（安装脚本只做了前半段）
        out.update(judged=True, enabled=None, running=False, listening=False,
                   detail="安装脚本没有生成 systemd 单元：" + " / ".join(candidates),
                   suggestion=SUGGESTIONS.get(kernel, ""))
        return out

    unit_file = unit_present(unit)
    exec_start = exec_start_of(unit_file)
    instances = instance_units(template) if template and unit_present(template) else []
    out.update(unit=unit, unit_file=unit_file, exec_start=exec_start,
               template=template if unit_present(template) else "",
               instances=instances)
    exe = (exec_start.split() or [""])[0] if exec_start else ""
    if exe:
        out["exec_exists"] = os.path.exists(exe)
        if not out["exec_exists"]:
            out.update(judged=True, enabled=unit_enabled(unit), running=False,
                       listening=False,
                       detail=f"单元 {unit} 的 ExecStart 指向的二进制不存在：{exe}",
                       suggestion=SUGGESTIONS.get(kernel, ""))
            return out

    # ---- ① 开机自启（主单元 + **已存在的实例单元**；模板不能 enable）
    out["enabled"] = unit_enabled(unit)
    targets = [unit] + instances
    if template and unit_present(template) and not instances:
        out["actions"].append(
            f"{template} 是模板，systemd 不允许直接 enable；等节点建出实例后再按实例 enable")
    if enable and (out["enabled"] is not True or instances):
        for target in targets:
            code, text = _systemctl("enable", target, timeout=30)
            say(f"systemctl enable {target} → rc={code}")
            if code != 0:
                out["detail"] = f"systemctl enable {target} 失败：{text[-400:]}"
                out["actions"].append(f"enable {target} 失败")
            else:
                out["actions"].append(f"enable {target}")
        out["enabled"] = unit_enabled(unit)

    # ---- ② 启动 + 轮询 active/MainPID（稳定 1.5s）
    out.update(judged=True)
    # HY2 特例：服务级 `/etc/hysteria/config.yaml` 还是上游样例（listen 被注释 + acme
    # 占位域名）时，启动必然 `FATAL: listen udp :443: bind: address already in use`
    # （RN：443 被 nginx 的 HTTP/3 占着）。PCC 不替用户改 /etc/hysteria，所以这里
    # **明确不启动**并把原因说清 —— 不制造一次假的"启动失败/重启循环"。
    # 已经建出节点实例（hysteria-server@<node>）的不在此列：实例用的是节点自己的
    # yaml，端口由 kctl 挑，和这份样例配置无关。
    if start and kernel == "hysteria2" and role == "server" and not instances:
        from . import batch as batchmod
        why = batchmod.hy2_sample_config_reason()
        if why:
            out.update(judged=True, running=False, listening=None, skipped_start=why,
                       detail=why,
                       suggestion=("先建一个节点（节点配置里带自己的 listen 端口），"
                                   "再用「启动节点」跑 hysteria-server@<节点>；"
                                   "要用单实例服务的话，请按内核对样例配置填 listen 与证书"))
            out["actions"].append("skip start（服务配置还是上游样例，启动会用内置 :443）")
            return out
    if start:
        verb = "restart" if restart else "start"
        code, text = _systemctl(verb, unit, timeout=60)
        say(f"systemctl {verb} {unit} → rc={code}")
        out["actions"].append(f"{verb} {unit}")
        if code != 0:
            out["detail"] = f"systemctl {verb} {unit} 失败：{text[-400:]}"
    run = wait_running(unit)
    out.update(running=bool(run["ok"]), active_state=run.get("active_state", ""),
               sub_state=run.get("sub_state", ""), main_pid=int(run.get("main_pid") or 0))
    if run["ok"]:
        listen = wait_listening(unit, out["main_pid"])
        out.update(listening=listen["listening"], listen_ports=listen["ports"])
        if listen["listening"] is False:
            out["detail"] = listen["note"]
        out["active_units"] = [unit]
    else:
        # 没跑起来：抓内核原文，然后**停掉**它，避免 Restart=on-failure 每 3 秒重启
        # 一次把用户机器刷成 restart 循环（sing-box 配置目录为空时就是这样）。
        tail = _journalctl(unit)
        out["listening"] = False
        out["detail"] = (out["detail"] + "；" if out["detail"] else "") + (
            f"{unit} 没有稳定运行（ActiveState={out['active_state'] or 'unknown'}，"
            f"SubState={out['sub_state'] or 'unknown'}，MainPID={out['main_pid']}）"
            + (f"；内核原文：{tail[-800:]}" if tail else ""))
        try:
            _systemctl("stop", unit, timeout=30)
            out["actions"].append(f"stop {unit}（避免重启循环）")
        except Exception:  # noqa: BLE001
            pass

    # ---- ③ 实例聚合：HY2 是「一个节点一个 unit」，主单元只对应 default 节点。
    # 主单元没跑、但实例在跑 = **正常状态**（readers.probe_hysteria2 也是这么报的），
    # 不能因为主单元 failed 就把"其实节点跑得好好的"标成失败。
    if instances:
        states = [instance_state(u) for u in instances]
        alive = [st for st in states if st["running"]]
        out["instance_states"] = states
        if not out["running"] and alive:
            ports: list[int] = []
            for st in alive:
                for port in st["ports"]:
                    if port not in ports:
                        ports.append(port)
            out.update(running=True, listening=True if ports else None,
                       listen_ports=sorted(ports),
                       active_units=[st["unit"] for st in alive],
                       active_state="active", sub_state="running",
                       main_pid=0)
            out["detail"] = ""
            out["actions"].append(
                f"主单元 {unit} 没在跑，但实例在跑："
                + "、".join(st["unit"] for st in alive))
        elif not out["running"]:
            out["actions"].append("没有正在运行的实例单元")
    if out["running"] and not out.get("active_units"):
        out["active_units"] = [unit]

    if not out["detail"] and out["enabled"] is not True:
        out["detail"] = f"{unit} 的开机自启没有生效（is-enabled 仍不是 enabled）"
    out["suggestion"] = SUGGESTIONS.get(kernel, "") if (
        out["running"] is not True or out["enabled"] is not True
        or out["listening"] is False) else ""
    out["ok"] = (out["enabled"] is True and out["running"] is True
                 and out["listening"] is not False)
    return out


def instance_state(unit: str) -> dict:
    """某个实例单元的运行态 + 它监听的端口（只读）。"""
    info = unit_show(unit)
    alive = info["active_state"] == "active" and int(info["main_pid"] or 0) > 0
    ports = listening_ports(unit, int(info["main_pid"] or 0)) if alive else []
    return {"unit": unit, "running": alive, "ports": list(ports or []),
            "active_state": info["active_state"]}


def hy2_node_names(paths: list[str]) -> list[str]:
    """从恢复出来的文件路径里挑出 hy2 节点名（`/etc/hysteria/<name>.yaml`）。

    `config.yaml` 是主单元用的样例/默认配置，不算「节点实例」。
    """
    out: set[str] = set()
    for path in paths or ():
        p = str(path or "")
        if os.path.dirname(p) != "/etc/hysteria":
            continue
        if not p.endswith((".yaml", ".yml")):
            continue
        name = os.path.basename(p).rsplit(".", 1)[0]
        if name and name != "config":
            out.add(name)
    return sorted(out)


def start_instance_units(kernel: str, role: str, names: list[str] | None = None,
                         *, log: Callable[[str], None] | None = None,
                         include_existing: bool = False) -> list[dict]:
    """把（恢复出来的 / 现存的）实例单元重启一次并回读状态。

    HY2 是「一个节点一个 unit」：恢复出 `pcc-hy2.yaml` 只是文件回来了，
    `hysteria-server@pcc-hy2.service` 不会自己出现 —— 必须 enable + restart。
    2026-12-15 RN 现场：旧节点恢复成功后实例仍是 inactive（0 个节点在听）。
    """
    say = log or (lambda _line: None)
    out: list[dict] = []
    if not has_systemd():
        return out
    candidates = unit_candidates(kernel, role)
    template = next((u for u in candidates
                     if "@" in u and unit_present(u)), "")
    if not template:
        return out
    prefix = template.split("@", 1)[0] + "@"
    units: set[str] = set()
    if include_existing:
        units.update(instance_units(template))
    for name in names or ():
        if name:
            units.add(f"{prefix}{name}.service")
    for unit in sorted(units):
        code, text = _systemctl("enable", unit, timeout=30)
        enable_ok = code == 0
        code2, text2 = _systemctl("restart", unit, timeout=60)
        info = unit_show(unit)
        alive = (info.get("active_state") == "active"
                 and int(info.get("main_pid") or 0) > 0)
        row = {"unit": unit, "enabled": enable_ok, "restarted": code2 == 0,
               "running": alive, "active_state": info.get("active_state", ""),
               "main_pid": int(info.get("main_pid") or 0),
               "detail": (text if code != 0 else (text2 if code2 != 0 else ""))}
        out.append(row)
        say(f"实例 {unit}: enable={'ok' if enable_ok else 'fail'} "
            f"restart={'ok' if code2 == 0 else 'fail'} "
            f"state={row['active_state'] or 'unknown'}")
        if not alive and row["detail"]:
            say(f"  原文：{row['detail'][-400:]}")
    return out


def service_summary_text(svc: dict) -> str:
    """把四态翻成一句人话（前端也按同样口径渲染徽标）。"""
    if not svc or not svc.get("judged"):
        return "服务状态：本机判不了（没有 systemd）"
    def mark(flag: bool | None, yes: str, no: str, unknown: str) -> str:
        if flag is True:
            return f"{yes}✓"
        if flag is False:
            return f"{no}✗"
        return f"{unknown}?"
    parts = [
        "已安装✓" if svc.get("installed", True) else "已安装✗",
        mark(svc.get("enabled"), "开机自启", "开机自启", "开机自启"),
        mark(svc.get("running"), "运行中", "运行中", "运行中"),
        mark(svc.get("listening"), "监听", "监听", "监听"),
    ]
    return " / ".join(parts)


#: 运行中的 run（进程内）。键 = task id。
_RUNS: dict[str, "InstallRun"] = {}
_LOCK = threading.RLock()
_ACTIVE = {"id": ""}

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\r")


def _now() -> float:
    return util.now()


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def _source_root(kernel: str) -> str:
    return os.path.join(CONFIG.local_scripts_base, kernel)


def _script_path(kernel: str, rel: str) -> str:
    return os.path.join(_source_root(kernel), rel)


#: 源码同步钩子（等价动作 `core.update_project` 的 `project.sync`）。
#:
#: 抽成模块级 callable 是为了让**安装编排的测试**换成"造出安装脚本"的假同步：
#: 单元测试不连外网、不真跑 git，也不会因为机器上没有 manifest 而失败。
#: 生产环境恒为 None → 走 `builtins._project_sync`（与动作同一份实现）。
SOURCE_SYNC: Callable[[str, Callable[[str, str], None]], dict] | None = None


def _sync_project_source(kernel: str, log: Callable[[str, str], None]) -> dict:
    """把某个内核的原项目源码同步到源码缓存，返回 project.sync 的结果。

    * 显式 hook（测试）优先；
    * 否则调用 `builtins._project_sync` —— 即动作 `core.update_project` 的**同一份**
      实现（git clone/fetch 到源码缓存，绝不改内核文件），不复制第二套 git 逻辑。
    """
    if SOURCE_SYNC is not None:
        return SOURCE_SYNC(kernel, log) or {}
    # `builtins` 读 manifest 的默认路径是 /opt/proxy-control-center/manifests；
    # 自定义安装根（PCC_ROOT）时用 CONFIG 的口径对齐，否则同步会因为
    # "no repository recorded" 失败 —— 而那正是"同步失败"里最不该出现的一种。
    os.environ.setdefault("PCC_MANIFESTS", CONFIG.manifests_dir)
    from . import builtins as builtins_mod     # 延迟导入：避免模块级循环依赖
    return builtins_mod._project_sync(
        {"project_id": kernel},
        lambda level, line: log(str(level), str(line)),
        lambda pct, stage: log("meta", f"同步进度 {pct}%（{stage}）")) or {}


#: 安装完成后的三项后置检查（单元安全字段合并 / kctl 根校验 / 分享服务自检 /
#: 节点配置恢复）。做成模块级函数是为了单测能单独 patch，生产行为不变。
def check_kctl_root(kernel: str, role: str) -> dict:
    """装完校验 kctl 认不认这个安装根（审计 P0-3 的第一条要求）。

    判据只看**这个内核自己安装根里的 kctl.sh**（`find_kctl` 可能找到 PCC 源码缓存
    里的另一份，那份不依赖安装根，用它判会把"没装 kctl"误报成"根不对"）：

      * 没有 kctl.sh                  → `checked=False`（如实说"没 kctl 可验"）；
      * `kctl version --json` 失败     → `ok=False`（连版本都拿不到 = 根有问题）；
      * `meta.root_valid=false`       → `ok=False`；
      * `meta.root` 与安装落点不一致   → `ok=False`（kctl 认的是别的目录）。

    返回 `{checked, ok, expected, root, reason, kctl}`。
    """
    expected = INSTALL_ROOTS.get((kernel, role), "")
    out: dict = {"checked": False, "ok": None, "expected": expected, "root": "",
                 "reason": "", "kctl": ""}
    try:
        from . import kernelcli
        kctl = kernelcli.find_kctl(kernel)
    except Exception as e:  # noqa: BLE001
        kctl = ""
        out["reason"] = f"定位 kctl 失败：{type(e).__name__}: {e}"
    if not kctl:
        out["reason"] = (f"没有找到 {kernel} 的 kctl.sh（PCC 未分发 kctl），"
                         f"无法验证它是否认安装根（期望 {expected or '未知'}）")
        return out
    out["kctl"] = kctl
    inside = bool(expected) and os.path.realpath(os.path.dirname(kctl)) == \
        os.path.realpath(expected)
    if not inside:
        # 用的是别处（源码缓存 / 用户适配层）的 kctl：它不依赖本安装根，
        # 不拿"认不认这个根"判它；如实记一条，不改变安装结论。
        out["reason"] = (f"用的是 {os.path.dirname(kctl)} 下的 kctl.sh（不在安装根 "
                         f"{expected or '未知'} 里），跳过根一致性判定")
        return out
    out["checked"] = True
    try:
        doc = kernelcli.call(kernel, "version", timeout=20)
    except Exception as e:  # noqa: BLE001 —— 拿不到版本 = 根不可用
        detail = f"{getattr(e, 'code', '')} {getattr(e, 'message', '') or e}".strip()
        out["ok"] = False
        out["reason"] = (f"安装了但 kctl 找不到根（期望 {expected}）："
                         f"`kctl version --json` 失败（{detail}）")
        return out
    meta = doc.get("meta") or {}
    root = str(meta.get("root") or "")
    out["root"] = root
    # xray / mihomo 的 kctl `version` 不回报 root/root_valid（只有 PCC 会为
    # hy2/sing-box 注入，见 kernelcli.call 的 kctlroot 分支）。这两个内核的
    # kctl.sh 就在 expected 里且 `version` 成功 —— 这已经证明它可用；不能拿
    # "缺 root 字段"当成"找不到根"，否则一键安装会被误标 degraded
    # （RN 2026-12-15 P0-1 补发 kctl 后现场：xray/mihomo 全部节点在听，却被
    # 这条警告判成"有警告"）。
    if "root" not in meta and "root_valid" not in meta:
        out["ok"] = True
        out["reason"] = (f"kctl version 未回报 root（该内核不提供根探测）；"
                         f"kctl 在安装根内且 version 成功，按可用处理")
        return out
    if meta.get("root_valid") is False or not root:
        out["ok"] = False
        out["reason"] = (f"安装了但 kctl 找不到根（期望 {expected}）："
                         f"version 回 root={root or '(空)'}、root_valid="
                         f"{meta.get('root_valid')}")
        return out
    if expected and os.path.realpath(root) != os.path.realpath(expected):
        out["ok"] = False
        out["reason"] = (f"kctl 认的安装根是 {root}，与本次安装落点 {expected} 不一致")
        return out
    out["ok"] = True
    return out


#: 公共分享服务单元（内核安装器可能顺手重装它 —— 审计 ❌-4）。
SHARE_UNIT_FILE = "/etc/systemd/system/proxy-share-service.service"


def share_unit_stamp() -> dict:
    """分享服务单元文件的"指纹"（存在性 + mtime + size）。

    只在**本次安装真的改过它**时才做自检：很多机器上分享服务是以前装的、这次
    根本没动，拿它的历史状态去判本次安装会把"装成功了"误报成 degraded
    （审计修复的回归：converge 用例里分享服务是宿主机既有的）。
    """
    try:
        st = os.stat(SHARE_UNIT_FILE)
        return {"present": True, "mtime": st.st_mtime, "size": st.st_size}
    except OSError:
        return {"present": False, "mtime": 0.0, "size": 0}


def share_unit_touched(before: dict) -> bool:
    """本次安装是否（重）写了分享服务单元：之前没有、现在有，或 mtime/size 变了。"""
    now = share_unit_stamp()
    if not now.get("present"):
        return False
    if not (before or {}).get("present"):
        return True
    return (now.get("mtime") != (before or {}).get("mtime")
            or now.get("size") != (before or {}).get("size"))


def _write_root_pref(kernel: str, install_dir: str) -> str:
    """把本次安装的实际落点写进 kctl 根设置项（幂等；失败只记日志）。"""
    root = str(install_dir or "").strip()
    if not root or not os.path.isdir(root):
        return ""
    try:
        from . import rootprefs
        rootprefs.set(kernel, root)
        return root
    except Exception:  # noqa: BLE001
        return ""


def plan_one(kernel: str, role: str) -> dict:
    """给某个内核选安装方式（纯只读，不执行）。
    返回 {kernel, mode, fragile, script, argv, install_dir, basis, note, reason,
          source_missing, missing_script, source_synced}。
    mode: exec | pty | manual

    `source_missing=True` 表示**本机源码缓存里缺安装脚本**（全新机器 purge 之后
    `/var/lib/proxy-control-center/projects/` 是空的，2026-12-11 现场四核全中）。
    `_run_kernel` 看到它会先自动同步一次源码（等价 `core.update_project`）再重新
    规划，而不是直接把内核标成 skipped/manual。
    """
    key = (kernel, role)
    out = {"kernel": kernel, "label": KERNEL_LABEL.get(kernel, kernel),
           "role": role, "mode": "manual", "fragile": False, "script": "",
           "argv": [], "install_dir": INSTALL_ROOTS.get(key, ""),
           "basis": "", "note": "", "reason": "",
           "source_missing": False, "missing_script": "",
           "source_synced": False}
    recipe = RECIPES.get(key)
    if recipe and recipe.get("download"):
        out.update(mode="exec", script="", fragile=False,
                   basis=recipe.get("basis", ""), note=recipe.get("note", ""),
                   argv=[a.replace("{script}", f"<下载 {recipe['download']}>")
                         .replace("{root}", out["install_dir"])
                         for a in recipe["argv"]])
        return out
    if recipe:
        script = _script_path(kernel, recipe["script"])
        if os.path.isfile(script):
            out.update(mode="exec", script=script, fragile=False,
                       basis=recipe.get("basis", ""), note=recipe.get("note", ""),
                       argv=[a.replace("{script}", script).replace(
                           "{root}", out["install_dir"]) for a in recipe["argv"]])
            return out
        # 缺脚本 = 源码缓存没同步过（不是"这个内核只能手动"）。文案必须指向
        # UI 上真实存在的按钮「同步内核源码」，并说明 PCC 会先自动替用户同步。
        out["reason"] = (f"源码缓存缺少非交互安装脚本：{script}"
                         f"（PCC 会先自动同步内核源码；失败才需要手动点"
                         f"「同步内核源码」）")
        out["source_missing"] = True
        out["missing_script"] = script
    fallback = PTY_FALLBACK.get(key)
    if fallback:
        script = _script_path(kernel, fallback["script"])
        if os.path.isfile(script):
            out.update(mode="pty", script=script, fragile=True,
                       basis=fallback.get("basis", ""),
                       reason="非交互入口缺失 → 退回 PTY 自动驱动（脆弱：内核改菜单就会失配）",
                       argv=[a.replace("{script}", script).replace(
                           "{root}", out["install_dir"]) for a in fallback["argv"]],
                       steps=list(fallback["steps"]),
                       source_missing=False, missing_script="")
            return out
        out["reason"] = (out["reason"] + "；" if out["reason"] else "") + \
            f"PTY 兜底脚本也不存在：{script}"
        if not out["source_missing"]:
            out["source_missing"] = True
            out["missing_script"] = script
    if not out["reason"]:
        out["reason"] = "该内核/角色没有登记非交互安装入口"
    return out


# --------------------------------------------------------------------------- 运行
class InstallRun:
    def __init__(self, task_id: str, kernels: list[str], role: str, actor: str,
                 *, allow_pty: bool = True):
        self.id = task_id
        self.role = role
        self.actor = actor
        #: CLI/自动化默认禁用 PTY 回退；Web 维持允许（由调用方显式传入）。
        self.allow_pty = bool(allow_pty)
        self._lock_handle = None
        self.started_at = _now()
        self.ended_at: float | None = None
        self.state = "running"
        self.kernels: dict[str, dict] = {}
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self._ctx = None
        self._flush_lock = threading.Lock()
        self._pending_logs: list[dict] = []
        self._lines: dict[str, list[str]] = {}
        for k in kernels:
            plan = plan_one(k, role)
            self.kernels[k] = {
                **plan, "state": "pending", "progress": 0, "message": "",
                "version": "", "duration": 0.0, "exit_code": None,
                "log_lines": 0,
                #: 装完之后的服务收敛结果（installed/enabled/running/listening 四态）。
                #: 空的 = 还没到那一步（或本机没有 systemd）。
                "service": {},
                #: "装好了但有警告"的原因（kctl 认不出根 / 分享服务未就绪）；
                #: 非空时 state=degraded，UI 显示 warning 色。
                "warning": "",
                #: 后置检查的原始结果（给 UI/诊断看，不在 message 里重复整段）。
                "kctl_root": {}, "share_service": {}, "restore": {},
                "units_merged": [],
            }

    # ---- 日志：批量写 task_logs（每条一行，带 kernel 前缀），同时留内存环
    def add_log(self, kernel: str, line: str, *, stream: str = "stdout") -> None:
        line = _strip_ansi(str(line).rstrip("\r\n"))
        if not line:
            return
        with self.lock:
            buf = self._lines.setdefault(kernel, [])
            buf.append(line)
            if len(buf) > 800:
                del buf[: len(buf) - 800]
            self.kernels[kernel]["log_lines"] = len(buf)
            self._pending_logs.append({"stream": stream, "line": f"[{kernel}] {line}"})
        self.flush_logs()

    def flush_logs(self, force: bool = False) -> None:
        with self._flush_lock:
            if not self._pending_logs:
                return
            entries = list(self._pending_logs)
            self._pending_logs.clear()
        ctx = self._ctx
        if ctx is None or ctx.hub is None:
            return
        try:
            ctx.hub.append_logs(self.id, entries)
        except Exception:  # noqa: BLE001 - 日志失败不影响安装
            pass

    def set_state(self, kernel: str, **fields) -> None:
        with self.lock:
            self.kernels[kernel].update(fields)
        self.persist()

    def summary(self) -> dict:
        ok = sum(1 for k in self.kernels.values() if k["state"] == "succeeded")
        degraded = sum(1 for k in self.kernels.values()
                       if k["state"] == "degraded")
        # 带 `warning` 的 degraded = "装好了但有警告"（kctl 认不出根 / 分享服务未就绪），
        # 与"装了没跑起来"是两回事，汇总文案要分开说。
        warned = sum(1 for k in self.kernels.values()
                     if k["state"] == "degraded" and k.get("warning"))
        failed = sum(1 for k in self.kernels.values() if k["state"] == "failed")
        skipped = sum(1 for k in self.kernels.values() if k["state"] in ("skipped", "manual"))
        total = len(self.kernels)
        if self.state == "running":
            text = f"正在安装 {total} 个内核（成功 {ok} / 失败 {failed}"
            text += f" / 已装未跑 {degraded}）" if degraded else "）"
        else:
            text = f"{total} 个内核：{ok} 成功"
            if degraded:
                if warned:
                    text += f" {warned} 有警告"
                    if degraded - warned:
                        text += f" {degraded - warned} 已安装但没跑起来"
                else:
                    text += f" {degraded} 已安装但没跑起来"
            if failed:
                text += f" {failed} 失败"
            if skipped:
                text += f" {skipped} 跳过"
        return {"ok": ok, "failed": failed, "skipped": skipped,
                "degraded": degraded, "warned": warned, "total": total,
                "text": text}

    def snapshot(self) -> dict:
        with self.lock:
            ks = [dict(v) for v in self.kernels.values()]
        return {"run_id": self.id, "state": self.state, "role": self.role,
                "actor": self.actor, "started_at": self.started_at,
                "ended_at": self.ended_at, "summary": self.summary(),
                "kernels": ks}

    # ---- 持久化：结果 JSON 落在 tasks.result，列表页/刷新后都看得到
    def persist(self) -> None:
        ctx = getattr(self, "_ctx", None)
        if ctx is None:
            return
        data = self.snapshot()
        try:
            ctx.db.execute(
                "UPDATE tasks SET state=?, progress=?, result=?, error=?, ended_at=? "
                "WHERE id=?",
                (self.state, _progress_of(data), util.dumps(data),
                 self._error_text(), self.ended_at, self.id))
        except Exception:  # noqa: BLE001
            pass

    def _error_text(self) -> str:
        bad = [f"{k}: {v['message']}" for k, v in self.kernels.items()
               if v["state"] in ("failed", "degraded")]
        return "；".join(bad)[:2000]

    # ---- 执行线程
    def _release_lock(self) -> None:
        """释放跨进程写锁（幂等）；终态对外可见前先释放，避免「看到结束但下一个还冲突」。"""
        handle = getattr(self, "_lock_handle", None)
        if handle is not None:
            self._lock_handle = None
            try:
                handle.release()
            except Exception:  # noqa: BLE001
                pass

    def run(self) -> None:
        try:
            for kernel in list(self.kernels):
                if self.cancel.is_set():
                    self.set_state(kernel, state="skipped", message="运行被取消")
                    continue
                self._run_kernel(kernel)
            self._release_lock()
            self.state = "succeeded"
            with self.lock:
                if any(v["state"] == "failed" for v in self.kernels.values()):
                    self.state = "failed"
                elif any(v["state"] == "degraded" for v in self.kernels.values()):
                    # 装上了但没跑起来：任务整体**不算成功**（用户要的就是这层）
                    self.state = "degraded"
        except Exception as e:  # noqa: BLE001
            self._release_lock()
            self.state = "failed"
            for kernel in self.kernels:
                if self.kernels[kernel]["state"] in ("pending", "running"):
                    self.set_state(kernel, state="failed",
                                   message=f"安装编排异常：{type(e).__name__}: {e}")
        finally:
            self.ended_at = _now()
            self.persist()
            # 装完立刻清点一次：前端刷新时 cores 里就是"已安装 + 版本"，
            # 不用等 2 分钟的自动清点窗口。
            try:
                from . import inventory
                from .db import to_dict
                row = self._ctx.db.q1("SELECT * FROM hosts WHERE id='local'") if self._ctx else None
                if row is not None:
                    inventory.scan_host(self._ctx, to_dict(row))
            except Exception:  # noqa: BLE001 - 清点失败不影响安装结论
                pass
            with _LOCK:
                if _ACTIVE.get("id") == self.id:
                    _ACTIVE["id"] = ""
            self._release_lock()
            self.flush_logs(force=True)

    def _sync_source_then_replan(self, kernel: str) -> bool:
        """源码缓存缺失 → 自动同步一次（等价 `core.update_project`）→ 重新规划。

        返回 True = 现在有了可执行的安装入口（调用方继续安装）；
        False = 已把该内核置为 `manual`（同步失败 / 同步完脚本仍然不在），
        并且日志与 message 里都写清**失败原因 + 手动入口在哪**。

        为什么放在编排里而不是前端：报错文案让用户去点一个 UI 里不存在的按钮
        是 2026-12-11 现场最直接的卡点（"同步原项目源码" vs "更新项目脚本"）。
        现在默认路径是**不需要用户做任何事**：点「一键安装」→ 后台自动同步 → 继续装。
        """
        item = self.kernels[kernel]
        missing = str(item.get("missing_script") or "") or _source_root(kernel)
        self.set_state(kernel, state="running", progress=3,
                       message="源码缓存缺失 → 正在同步内核源码")
        self.add_log(kernel, f"源码缓存缺少安装脚本：{missing}", stream="meta")
        self.add_log(kernel, "自动同步内核源码（等价 core.update_project：git 同步原项目"
                             "源码到缓存；不修改内核文件）…", stream="meta")
        t0 = time.time()
        try:
            info = _sync_project_source(kernel, self._make_level_logger(kernel))
        except Exception as e:  # noqa: BLE001 - 同步失败要如实报，不能把内核标成功
            why = f"{type(e).__name__}: {e}"
            self.add_log(kernel, f"自动同步内核源码失败：{why}", stream="stderr")
            label = KERNEL_LABEL.get(kernel, kernel)
            self.add_log(kernel, f"手动入口：内核工作区 →「{label}」→ ① 卡里的"
                                 f"「同步内核源码」按钮（同义动作 core.update_project）；"
                                 f"命令行 `proxyctl kctl status` 可查看安装根与分发状态",
                         stream="meta")
            self.set_state(
                kernel, state="manual", progress=0,
                message=(f"自动同步内核源码失败：{why}；"
                         f"请到「{label}」内核工作区点「同步内核源码」后重试"),
                duration=round(time.time() - t0, 1))
            return False
        commit = str((info or {}).get("commit") or "")
        self.add_log(kernel, "源码同步完成" + (f"：commit {commit}" if commit else ""),
                     stream="meta")
        plan = plan_one(kernel, self.role)
        with self.lock:
            self.kernels[kernel].update({
                **plan, "source_synced": True,
                "state": "pending", "progress": 0, "message": "",
            })
        self.persist()
        if plan.get("mode") == "manual":
            why = plan.get("reason") or "同步后仍没有可用的安装入口"
            self.add_log(kernel, f"同步成功，但重新规划仍是「只能手动」：{why}",
                         stream="stderr")
            self.set_state(kernel, state="manual", progress=0, message=why,
                           duration=round(time.time() - t0, 1))
            return False
        self.add_log(kernel, "重新规划安装方式："
                             f"{'PTY 自动驱动（脆弱）' if plan.get('mode') == 'pty' else '非交互'}"
                             f"；脚本：{plan.get('script') or plan.get('argv')}",
                     stream="meta")
        return True

    def _distribute_kctl(self, kernel: str) -> list[dict]:
        """把 vendor/kctl/<kernel>/kctl.sh（+ 附件）补发到安装根。

        安装脚本不落 kctl 的内核（mihomo/sing-box/hysteria2）以前只能靠
        ``proxyctl kctl dist`` 或 PCC 重装时那一次分发；而 PCC 安装当时内核
        还没装 → skip-absent。装在「一键安装」完成后补这一步（RN 2026-12-15 P0-1）。
        """
        try:
            from . import kctldist
            rows = kctldist.dist_project(kernel, self.role)
        except Exception as e:  # noqa: BLE001 - kctl 是可选通道，不能拖垮安装
            self.add_log(kernel, f"kctl 分发异常：{type(e).__name__}: {e}",
                         stream="stderr")
            return []
        for r in rows:
            name = str(r.get("name") or "kctl.sh")
            result = str(r.get("result") or "")
            msg = str(r.get("message") or "")
            self.add_log(kernel, f"kctl 分发：{name} → {result}"
                                 + (f"（{msg}）" if msg else ""),
                         stream="stderr" if result == "failed" else "meta")
        return rows

    def _run_kernel(self, kernel: str) -> None:
        item = self.kernels[kernel]
        t0 = time.time()
        mode = item.get("mode")
        if mode == "manual" and item.get("source_missing"):
            # 全新机器（purge 后源码缓存为空）曾经在这里直接 skipped/manual。
            # 现在先自动同步源码，成功就继续装 —— 用户不需要先点任何按钮。
            if not self._sync_source_then_replan(kernel):
                return
            item = self.kernels[kernel]
            mode = item.get("mode")
        if mode == "manual":
            self.set_state(kernel, state="manual", progress=0,
                           message=item.get("reason") or "没有可用的自动安装入口")
            self.add_log(kernel, f"跳过自动安装：{item.get('reason')}", stream="meta")
            return
        if mode == "pty" and not self.allow_pty:
            msg = ("本次调用已禁用 PTY 回退（自动化安全默认）；该内核只有交互式菜单入口。"
                   "请显式加 --allow-pty，或补齐非交互入口后再试")
            self.set_state(kernel, state="failed", progress=100,
                           message=msg, blocked="pty_disabled",
                           duration=round(time.time() - t0, 1))
            self.add_log(kernel, "已禁用 PTY 回退：" + str(item.get("script") or ""),
                         stream="stderr")
            return
        self.set_state(kernel, state="running", progress=5, message="准备安装",
                       duration=0.0)
        self.add_log(kernel, f"方式：{'PTY 自动驱动（脆弱）' if mode == 'pty' else '非交互'}"
                             f"；脚本：{item.get('script') or item.get('argv')}",
                     stream="meta")
        self._ensure_install_root(kernel, item)
        # 安装**前**快照既有单元文件（审计 ❌-5：内核安装器会用"精简版"覆盖单元，
        # 丢掉 AmbientCapabilities / CapabilityBoundingSet / LimitNOFILE）。
        unit_snap: dict = {}
        share_before = share_unit_stamp()
        try:
            from . import unitfiles
            if has_systemd():
                unit_snap = unitfiles.snapshot(
                    unit_candidates(kernel, self.role) + ["proxy-share-service.service"],
                    dest_dir=unitfiles.snapshot_dir(
                        kernel, base=os.path.join(CONFIG.data_dir, "tmp")))
                if unit_snap.get("units"):
                    self.add_log(kernel, "已快照既有 systemd 单元："
                                 + "、".join(unit_snap["units"]), stream="meta")
        except Exception as e:  # noqa: BLE001 - 快照失败不能阻断安装
            self.add_log(kernel, f"单元快照失败（不影响安装）：{type(e).__name__}: {e}",
                         stream="stderr")
        try:
            if mode == "pty":
                res = self._exec_pty(kernel, item)
            else:
                res = self._exec_noninteractive(kernel, item)
            item["exit_code"] = res.get("code")
            if not res.get("ok"):
                self.set_state(kernel, state="failed", progress=100,
                               message=res.get("message") or "安装脚本失败",
                               duration=round(time.time() - t0, 1))
                self.add_log(kernel, f"失败：{res.get('message')}", stream="stderr")
                return
            # 脚本树：kctl 的安装根判据要它（见 SCRIPT_TREES 的注释）
            self._stage_script_tree(kernel, item)
            # ---- kctl.sh / 附件（hy2 面板）补发：安装器不保证落这些文件
            dist = self._distribute_kctl(kernel)
            with self.lock:
                self.kernels[kernel]["kctl_dist"] = dist
            # 校验：让 PCC 自己的只读探测确认"装上了"
            self.set_state(kernel, progress=95, message="校验安装结果")
            probe_key = RECIPES.get((kernel, self.role), {}).get("probe")
            ver = ""
            if probe_key and probe_key in _PROBES:
                rep = _PROBES[probe_key]()
                ver = rep.engine_version or rep.project_version or ""
                if not rep.installed:
                    self.set_state(
                        kernel, state="failed", progress=100,
                        message=("脚本退出码 0，但本机仍未检测到完整安装"
                                 + (f"（{rep.last_error}）" if rep.last_error else "")
                                 + "；可展开日志看最后一步"),
                        duration=round(time.time() - t0, 1))
                    return
                self.add_log(kernel, f"校验通过：installed={rep.installed} "
                                     f"version={ver or 'unknown'} "
                                     f"health={rep.state_health}", stream="meta")
            # ---- 单元安全字段合并（审计 ❌-5）：安装器写的新单元如果缺了旧单元里的
            # AmbientCapabilities / CapabilityBoundingSet / LimitNOFILE 等，按旧值补回，
            # 并在日志里逐条写清（"内核想写什么、被保留成什么"）。必须在 start 之前做。
            warnings: list[str] = []
            if unit_snap.get("units"):
                try:
                    from . import unitfiles
                    merged = unitfiles.merge_after_install(unit_snap,)
                    if merged.get("merged"):
                        for m in merged["merged"]:
                            for ch in m.get("changes") or []:
                                self.add_log(
                                    kernel,
                                    f"单元 {m['unit']} 保留安全字段 {ch['key']}="
                                    f"{ch['old']}"
                                    + (f"（安装器写成 {ch['new']}，已恢复基线值）"
                                       if ch["action"] == "restored" else "（安装器没写，已补上）"),
                                    stream="meta")
                        if merged["merged"]:
                            _systemctl("daemon-reload")
                            self.add_log(kernel, "已 daemon-reload（单元合并后）",
                                         stream="meta")
                    with self.lock:
                        self.kernels[kernel]["units_merged"] = merged.get("merged") or []
                    if not merged.get("ok"):
                        warnings.append("保留既有单元安全字段失败：" + str(merged.get("reason")))
                        self.add_log(kernel, f"单元合并未完成：{merged.get('reason')}",
                                     stream="stderr")
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"单元安全字段合并异常：{type(e).__name__}: {e}")
            # ---- 节点配置自动恢复（审计 P0-4 ④）：卸载前的备份还在就补回来，
            # 只补缺失文件、绝不覆盖新装基线，并在日志里写清"检测到 N 个节点".
            restore_res: dict = {}
            try:
                from . import restore as restore_mod
                self.set_state(kernel, progress=96, message="检查卸载备份（节点配置）")
                restore_res = restore_mod.restore_missing(
                    kernel, self.role, log=self._make_logger(kernel))
                with self.lock:
                    self.kernels[kernel]["restore"] = restore_res
                if restore_res.get("found") and restore_res.get("reason"):
                    self.add_log(kernel, "节点配置恢复未完成：" + restore_res["reason"],
                                 stream="stderr")
            except Exception as e:  # noqa: BLE001
                self.add_log(kernel, f"节点配置恢复失败（不影响安装）："
                                     f"{type(e).__name__}: {e}", stream="stderr")
            # ---- 恢复出来的 HY2 实例：enable + restart 一次（文件回来不等于节点在听）
            if kernel == "hysteria2" and self.role == "server":
                inst_names = hy2_node_names(restore_res.get("restored") or [])
                try:
                    inst_rows = start_instance_units(
                        kernel, self.role, inst_names,
                        log=self._make_logger(kernel), include_existing=True)
                    with self.lock:
                        self.kernels[kernel]["instances"] = inst_rows
                except Exception as e:  # noqa: BLE001
                    self.add_log(kernel, f"HY2 节点实例重启失败："
                                         f"{type(e).__name__}: {e}", stream="stderr")
            # ---- 服务收敛：补 enable / start，轮询 active+MainPID+监听。
            # 这一步是"装了但没跑/没自启"的修复点：四个内核的安装器行为不一致
            # （sing-box 只 enable 不 start；HY2 官方安装器 enable/start 都不做），
            # 只看脚本退出码 + installed 会把它们报成"安装成功"。
            self.set_state(kernel, progress=97, message="收敛服务（开机自启 + 启动）")
            # 恢复过旧配置 → 必须 restart（installer 先启动过，start 是空操作）
            svc = converge_service(
                kernel, self.role, self._make_logger(kernel),
                restart=bool(restore_res.get("restored")))
            with self.lock:
                self.kernels[kernel]["service"] = svc
            detail = service_summary_text(svc)
            self.add_log(kernel, f"服务收敛：{detail}", stream="meta")
            if svc.get("actions"):
                self.add_log(kernel, "动作：" + "；".join(svc["actions"]), stream="meta")
            if svc.get("detail"):
                self.add_log(kernel, "内核/系统原文：" + str(svc["detail"]),
                             stream="stderr")
            if svc.get("judged") and not svc.get("ok"):
                # 装是装上了，但没跑起来 / 没自启 / 没监听 → 如实标出来（不是"成功"）
                self.set_state(
                    kernel, state="degraded", progress=100,
                    message=("安装成功但" + ("没有开机自启"
                                             if svc.get("enabled") is not True
                                             else "没有运行")
                             + (f"；建议：{svc['suggestion']}"
                                if svc.get("suggestion") else "")),
                    version=ver, duration=round(time.time() - t0, 1))
                return
            # ---- kctl 根校验（审计 P0-3）：先落盘"实际安装根"设置项，再真跑一次
            # `kctl version --json`。认不出根 → **警告**（不是静默的"安装成功"）：
            # 用户装完 15 个 sing-box 节点却发现 kctl 全废，就是因为没人告诉他。
            root_pref = _write_root_pref(kernel, str(item.get("install_dir") or ""))
            if root_pref:
                self.add_log(kernel, f"kctl 根设置项：{kernel} → {root_pref}", stream="meta")
            self.set_state(kernel, progress=98, message="校验 kctl 是否认得安装根")
            root_chk = check_kctl_root(kernel, self.role)
            with self.lock:
                self.kernels[kernel]["kctl_root"] = root_chk
            if root_chk.get("checked") and root_chk.get("ok") is False:
                warnings.append(str(root_chk.get("reason") or "kctl 认不出安装根"))
                self.add_log(kernel, "**警告**：" + warnings[-1], stream="stderr")
            elif root_chk.get("reason"):
                self.add_log(kernel, "kctl 根校验：" + str(root_chk["reason"]), stream="meta")
            # ---- 公共分享服务自检（审计 P0-4 ③）：重装内核会把分享服务一起重装，
            # 它可能缺 /etc/proxy-share-service（unit 的 EnvironmentFile）→ 崩溃循环。
            # 幂等补齐 + 验证 active；不通过就是**告警**，不许静默。
            share_res: dict = {}
            # 只在"分享服务已安装 且 本次安装真的重写过它的单元"时自检：
            # 分享服务本来就是宿主机既有的、这次没动 → 它的历史状态与本次安装无关，
            # 拿它判会把成功装好的内核误标成 degraded。
            if has_systemd() and share_unit_touched(share_before):
                try:
                    from . import shareguard
                    share_res = shareguard.ensure(log=self._make_logger(kernel))
                    with self.lock:
                        self.kernels[kernel]["share_service"] = share_res
                    line = shareguard.summary_text(share_res)
                    self.add_log(kernel, line,
                                 stream="meta" if share_res.get("ok") else "stderr")
                    if share_res.get("installed") and not share_res.get("ok"):
                        warnings.append("公共分享服务未就绪：" + str(share_res.get("detail") or ""))
                except Exception as e:  # noqa: BLE001
                    self.add_log(kernel, f"分享服务自检失败：{type(e).__name__}: {e}",
                                 stream="stderr")
            summary = "安装成功" + (f"（{ver}）" if ver else "") \
                + ("；" + detail if svc.get("judged") else "")
            if warnings:
                # "装了但有问题"：状态标 degraded（UI 是 warning 色），message 写清原因，
                # 用户不必展开日志才知道 kctl/分享服务坏了。
                self.set_state(kernel, state="degraded", progress=100,
                               message="安装完成但有警告：" + "；".join(warnings)[:600],
                               warning="；".join(warnings), version=ver,
                               duration=round(time.time() - t0, 1))
                self.add_log(kernel, f"完成（有警告），用时 {time.time() - t0:.1f}s",
                             stream="meta")
                return
            self.set_state(kernel, state="succeeded", progress=100,
                           message=summary, version=ver,
                           warning="", duration=round(time.time() - t0, 1))
            self.add_log(kernel, f"完成，用时 {time.time() - t0:.1f}s", stream="meta")
        except Exception as e:  # noqa: BLE001
            self.set_state(kernel, state="failed", progress=100,
                           message=f"安装异常：{type(e).__name__}: {e}",
                           duration=round(time.time() - t0, 1))
            self.add_log(kernel, f"异常：{type(e).__name__}: {e}", stream="stderr")

    # ---- 非交互执行（stdout 实时进日志）
    def _exec_noninteractive(self, kernel: str, item: dict) -> dict:
        argv = list(item.get("argv") or [])
        recipe = RECIPES.get((kernel, self.role), {})
        env = {k: str(v).replace("{root}", item.get("install_dir", ""))
               for k, v in (recipe.get("env") or {}).items()}
        full_env = dict(os.environ)
        full_env.update(env)
        full_env.setdefault("TERM", "xterm-256color")
        script = item.get("script") or ""
        # HY2：仓库没有本地安装器，官方 get.hy2.sh 先落到临时文件（可审计、可重放）
        if recipe.get("download"):
            try:
                tmpdir = os.path.join(CONFIG.data_dir, "tmp")
                os.makedirs(tmpdir, mode=0o700, exist_ok=True)
                script = os.path.join(tmpdir, f"pcc-install-{kernel}.sh")
                self.add_log(kernel, f"下载安装器：{recipe['download']} → {script}", stream="meta")
                _download(recipe["download"], script, self._make_logger(kernel))
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "message": f"下载安装器失败：{e}"}
            argv = [a.replace("{script}", script) for a in recipe["argv"]]
        cwd = os.path.dirname(script) or item.get("install_dir") or "/"
        timeout = int(os.environ.get("PCC_INSTALL_TIMEOUT", DEFAULT_TIMEOUT))
        log = self._make_logger(kernel)
        self.add_log(kernel, "$ " + " ".join(argv), stream="meta")
        t0 = time.time()
        code = None
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=full_env,
                                    stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT,
                                    text=True, bufsize=1,
                                    start_new_session=True)
        except OSError as e:
            return {"ok": False, "message": f"无法启动安装脚本：{e}"}
        try:
            assert proc.stdout is not None
            for line in iter(proc.stdout.readline, ""):
                log(line)
                if time.time() - t0 > timeout:
                    proc.kill()
                    return {"ok": False, "message": f"安装超时（>{timeout}s）"}
                pct = min(90, 10 + int((time.time() - t0) / max(timeout, 1) * 60))
                with self.lock:
                    self.kernels[kernel]["progress"] = max(
                        self.kernels[kernel]["progress"], pct)
                self._maybe_persist()
            code = proc.wait()
        finally:
            try:
                proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass
        if code != 0:
            tail = self._tail(kernel, 12)
            return {"ok": False, "code": code,
                    "message": f"安装脚本退出码 {code}"
                               + (f"：{tail[-300:]}" if tail else "")}
        return {"ok": True, "code": code}

    # ---- PTY 自动驱动（不打开用户可见终端）
    def _exec_pty(self, kernel: str, item: dict) -> dict:
        from .pty.session import PtyError, PtySession
        steps = list(item.get("steps") or [])
        argv = list(item.get("argv") or [])
        env = {"TERM": "xterm-256color"}
        cwd = os.path.dirname(item["script"]) or "/"
        timeout = int(os.environ.get("PCC_INSTALL_TIMEOUT", DEFAULT_TIMEOUT))
        log = self._make_logger(kernel)
        self.add_log(kernel, "$ " + " ".join(argv), stream="meta")
        try:
            sess = PtySession(argv, env=env, cwd=cwd, cols=120, rows=40,
                              max_seconds=timeout, idle_seconds=max(120, timeout // 4))
        except PtyError as e:
            return {"ok": False, "message": f"PTY 启动失败：{e}"}
        q: "queue.Queue[bytes]" = queue.Queue()
        pump = threading.Thread(target=sess.pump, args=(lambda b: q.put(b),),
                                name=f"pcc-install-pty-{kernel}", daemon=True)
        pump.start()
        buf = ""
        deadline = time.time() + timeout
        try:
            while True:
                if sess.exit_code is not None:
                    # 子进程已退出：把泵线程里剩下的输出排干，别丢最后几行
                    while True:
                        try:
                            chunk = q.get_nowait()
                        except queue.Empty:
                            break
                        log(chunk.decode("utf-8", "replace"))
                    break
                if time.time() > deadline:
                    sess.kill()
                    return {"ok": False, "message": f"PTY 安装超时（>{timeout}s）"}
                try:
                    chunk = q.get(timeout=0.3)
                except queue.Empty:
                    continue
                text = chunk.decode("utf-8", "replace")
                log(text)
                buf = (buf + _strip_ansi(text))[-6000:]
                if steps:
                    expect, send = steps[0]
                    if re.search(expect, buf, re.I | re.S):
                        steps.pop(0)
                        self.add_log(kernel, f"自动应答：{send!r}", stream="meta")
                        try:
                            sess.write((send if send.endswith("\n") else send + "\n")
                                       .encode())
                        except OSError as e:
                            return {"ok": False, "message": f"PTY 写入失败：{e}"}
                        buf = ""
                        self.set_state(kernel, message=item.get("note") or "自动安装中")
                        self.add_log(kernel, f"剩余自动应答步骤 {len(steps)}",
                                     stream="meta")
            sess.wait_for_exit(3.0)
            code = sess.exit_code if sess.exit_code is not None else 1
        finally:
            try:
                sess.close()
            except Exception:  # noqa: BLE001
                pass
        if code != 0:
            return {"ok": False, "code": code,
                    "message": f"PTY 自动驱动失败（退出码 {code}，"
                               f"剩余 {len(steps)} 步未匹配；内核可能改了菜单）"}
        return {"ok": True, "code": code}

    def _ensure_install_root(self, kernel: str, item: dict) -> None:
        """确保安装根目录存在（只对"内核安装器自己不建目录"的 Hysteria2）。

        HY2 走官方 `get.hy2.sh`：只落二进制与 systemd 单元，从不建
        `/root/catmi/hy2`；而 kctl.sh / 面板的所有 `$INSTALL_DIR/*` 命令都要求
        这个目录在（relay-server.conf、certmeta/、面板查找…）。目录不在 →
        现象就是验收里那句「安装目录不存在」。建目录是幂等的、不动任何内核文件。
        """
        root = str(item.get("install_dir") or "")
        if kernel != "hysteria2" or not root or os.path.isdir(root):
            return
        try:
            os.makedirs(root, mode=0o755, exist_ok=True)
            self.add_log(kernel, f"安装根：{root}（kctl 与面板的期望路径，已就绪）",
                         stream="meta")
        except OSError as e:  # noqa: BLE001 - 建不了目录不该阻断安装
            self.add_log(kernel, f"安装根创建失败：{root}（{e}）；"
                                 f"kctl 的 $INSTALL_DIR 类命令可能报「安装目录不存在」",
                         stream="stderr")

    def _stage_script_tree(self, kernel: str, item: dict) -> None:
        """把内核自己的脚本树铺到安装根（只对 `SCRIPT_TREES` 里登记的组合）。

        为什么需要：`kctl.sh` 用 `_is_root()` 判"安装根"，判据是根下有没有
        `conf/` / `sing-box.sh`。PCC 只装二进制的话，根目录"看着不像装的"，
        kctl 就回「找不到安装目录」——这正是验收里 sing-box 那条的原样。
        只复制内核仓库里现成的脚本（来源=源码缓存），不写任何配置、不改内核。
        """
        rels = SCRIPT_TREES.get((kernel, self.role))
        dst = str(item.get("install_dir") or "")
        if not rels or not dst or not os.path.isdir(dst):
            return
        src_root = _source_root(kernel)
        copied: list[str] = []
        for rel in rels:
            src = os.path.join(src_root, rel)
            if not os.path.exists(src):
                self.add_log(kernel, f"脚本树缺失，跳过：{src}", stream="meta")
                continue
            target = os.path.join(dst, "conf" if rel.endswith("/conf")
                                  else os.path.basename(rel))
            try:
                if os.path.isdir(src):
                    shutil.copytree(src, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, target)
                copied.append(rel)
            except OSError as e:  # noqa: BLE001 - 铺脚本失败不该把"装上了"判成失败
                self.add_log(kernel, f"脚本树复制失败：{rel} → {target}（{e}）",
                             stream="stderr")
        if not copied:
            return
        # 补执行位（kctl 会直接 exec 这些脚本；复制可能丢失 +x）
        import glob as _glob
        for f in _glob.glob(os.path.join(dst, "conf", "*.sh")) + [
                os.path.join(dst, "sing-box.sh")]:
            try:
                if os.path.isfile(f):
                    os.chmod(f, os.stat(f).st_mode | 0o111)
            except OSError:
                pass
        self.add_log(kernel, f"脚本树已就绪：{', '.join(copied)} → {dst}",
                     stream="meta")

    def _make_level_logger(self, kernel: str) -> Callable[[str, str], None]:
        """`builtins`/`proc.run_stream` 的 `log_cb(level, line)` 形态 → 任务日志。

        与 `_make_logger` 的区别只是多一个 level：`stderr`/`error` 记成错误流，
        前端展开日志时能一眼看出"这一步是报错还是普通输出"。
        """
        def log(level: str, line: str) -> None:
            stream = "stderr" if str(level).lower() in ("stderr", "error") else "stdout"
            for part in _strip_ansi(str(line)).splitlines():
                self.add_log(kernel, part, stream=stream)
        return log

    def _make_logger(self, kernel: str) -> Callable[[str], None]:
        def log(text: str) -> None:
            for line in _strip_ansi(str(text)).splitlines():
                self.add_log(kernel, line)
        return log

    def _tail(self, kernel: str, n: int) -> str:
        with self.lock:
            return "\n".join((self._lines.get(kernel) or [])[-n:])

    def _maybe_persist(self) -> None:
        now = time.time()
        last = getattr(self, "_last_persist", 0.0)
        if now - last >= 1.0:
            self._last_persist = now
            self.persist()


def _progress_of(data: dict) -> int:
    ks = data.get("kernels") or []
    if not ks:
        return 0
    return int(sum(int(k.get("progress") or 0) for k in ks) / len(ks))


def _download(url: str, dest: str, log: Callable[[str], None]) -> None:
    """下载到文件（先 curl 以复用系统代理，再 urllib；都不是 pipe-to-shell）。"""
    log(f"GET {url}")
    if shutil.which("curl"):
        proc = subprocess.run(["curl", "-fsSL", "--max-time", "180", "-o", dest, url],
                              capture_output=True, text=True)
        if proc.returncode == 0 and os.path.getsize(dest) > 0:
            return
        log((proc.stderr or "").strip()[:400])
    with urllib.request.urlopen(url, timeout=180) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    if not os.path.getsize(dest):
        raise RuntimeError("下载到的文件是空的")


# --------------------------------------------------------------------------- 对外 API
def start(ctx, kernels: list[str], role: str, actor: str,
          *, allow_pty: bool = True) -> tuple[str, dict]:
    """创建一次后台安装任务并启动线程。返回 (task_id, 计划快照)。"""
    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise util.bad_request("至少选择一个内核")
    if role not in ROLES:
        raise util.bad_request("role 只能是 server / client")
    # 跨进程写锁：CLI 与 pcc-server 同时安装内核时只允许一个开始。
    from .services import locks
    lock_handle = locks.acquire("kernels.install",
                                what=f"kernel install ({','.join(wanted)}/{role})")
    try:
        with _LOCK:
            active = _ACTIVE.get("id") or ""
            if active and active in _RUNS and _RUNS[active].state == "running":
                raise util.conflict("已经有一个内核安装任务在跑，等它结束再试")
            task_id = util.new_id("task", 14)
            run = InstallRun(task_id, wanted, role, actor, allow_pty=allow_pty)
            run._ctx = ctx
            run._lock_handle = lock_handle
            # 直接落一条 state=running 的任务行：runner 只捡 queued，不会重复执行
            local = ctx.db.q1("SELECT id FROM hosts WHERE id='local'")
            ctx.db.insert("tasks", {
                "id": task_id, "host_id": (local["id"] if local else "local"),
                "project_id": None, "role": role, "action": "kernels.install",
                "title": f"内核安装（{len(wanted)} 个）",
                "params": util.dumps({"kernels": wanted, "role": role}),
                "state": "running", "progress": 0, "created_by": actor,
                "created_at": _now(), "started_at": _now(),
            })
            _RUNS[task_id] = run
            _ACTIVE["id"] = task_id
    except Exception:
        lock_handle.release()
        raise
    ctx.db.audit(actor, "kernels.install.start", target=f"{role}",
                 detail={"task_id": task_id, "kernels": wanted,
                         "modes": {k: run.kernels[k]["mode"] for k in wanted}})
    th = threading.Thread(target=run.run, name=f"pcc-install-{task_id[-6:]}",
                          daemon=True)
    try:
        th.start()
    except Exception:
        lock_handle.release()
        with _LOCK:
            if _ACTIVE.get("id") == task_id:
                _ACTIVE["id"] = ""
        raise
    return task_id, run.snapshot()


def snapshot(ctx, run_id: str) -> dict:
    run = _RUNS.get(run_id)
    if run is not None:
        return run.snapshot()
    row = ctx.db.q1("SELECT * FROM tasks WHERE id=? AND action='kernels.install'",
                    (run_id,))
    if row is None:
        raise util.not_found(f"unknown install run {run_id}")
    try:
        data = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        data = {}
    if not data:
        data = {"run_id": run_id, "state": row["state"], "kernels": []}
    data["run_id"] = run_id
    data.setdefault("state", row["state"])
    data.setdefault("summary", {"ok": 0, "failed": 0, "skipped": 0,
                                "total": 0, "text": "任务已不在内存中（服务重启过）"})
    return data


def log_text(ctx, run_id: str, kernel: str = "") -> str:
    run = _RUNS.get(run_id)
    if run is not None:
        with run.lock:
            if kernel:
                return "\n".join(run._lines.get(kernel) or [])
            parts = []
            for k in run.kernels:
                parts.append(f"===== {k} =====")
                parts.extend(run._lines.get(k) or [])
            return "\n".join(parts)
    # 服务重启后从 task_logs 重放
    rows = ctx.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                    (run_id,), )
    text = "\n".join(str(r["line"]) for r in rows)
    if kernel:
        text = "\n".join(line for line in text.splitlines()
                         if line.startswith(f"[{kernel}]"))
    return text
