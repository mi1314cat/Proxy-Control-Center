"""四核「后台一键安装」：非交互优先，PTY 自动驱动兜底（问题 2）。

背景（用户原话）：
    「我点一键安装的一瞬间，它直接跳到 X 内核的安装，安装失败，进入了 X 内核的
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
    pending → running → succeeded | failed | skipped | manual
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
KERNEL_LABEL = {"xray": "Xray", "mihomo": "Mihomo",
                "sing-box": "Sing-box", "hysteria2": "Hysteria2"}
ROLES = ("server", "client")

#: 每个内核安装后的落点（readers.py 的探测目录；默认值取自内核仓库的安装器）
INSTALL_ROOTS: dict[tuple[str, str], str] = {
    ("xray", "server"): "/root/catmi/xray",
    ("xray", "client"): "/opt/xray-browser-dialer",
    ("mihomo", "server"): "/root/catmi/mihomo",
    ("mihomo", "client"): "/root/catmi/mihomo-client",
    ("sing-box", "server"): "/root/catmi/sing-box",
    ("sing-box", "client"): "/opt/sb-client",
    ("hysteria2", "server"): "/etc/hysteria",
    ("hysteria2", "client"): "/etc/hysteria",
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


def plan_one(kernel: str, role: str) -> dict:
    """给某个内核选安装方式（纯只读，不执行）。

    返回 {kernel, mode, fragile, script, argv, install_dir, basis, note, reason}。
    mode: exec | pty | manual
    """
    key = (kernel, role)
    out = {"kernel": kernel, "label": KERNEL_LABEL.get(kernel, kernel),
           "role": role, "mode": "manual", "fragile": False, "script": "",
           "argv": [], "install_dir": INSTALL_ROOTS.get(key, ""),
           "basis": "", "note": "", "reason": ""}
    recipe = RECIPES.get(key)
    if recipe and recipe.get("download"):
        out.update(mode="exec", script="", fragile=False,
                   basis=recipe.get("basis", ""), note=recipe.get("note", ""),
                   argv=[a.replace("{script}", f"<下载 {recipe['download']}>")
                         .replace("{root}", out["install_dir"])
                         for a in recipe["argv"]])
        return out
    if recipe:
        root = _source_root(kernel)
        script = _script_path(kernel, recipe["script"])
        if recipe.get("download") or os.path.isfile(script):
            out.update(mode="exec", script=script, fragile=False,
                       basis=recipe.get("basis", ""), note=recipe.get("note", ""),
                       argv=[a.replace("{script}", script).replace(
                           "{root}", out["install_dir"]) for a in recipe["argv"]])
            return out
        out["reason"] = (f"源码缓存缺少非交互安装脚本：{script}"
                         f"（先执行「同步原项目源码」）")
    fallback = PTY_FALLBACK.get(key)
    if fallback:
        script = _script_path(kernel, fallback["script"])
        if os.path.isfile(script):
            out.update(mode="pty", script=script, fragile=True,
                       basis=fallback.get("basis", ""),
                       reason="非交互入口缺失 → 退回 PTY 自动驱动（脆弱：内核改菜单就会失配）",
                       argv=[a.replace("{script}", script).replace(
                           "{root}", out["install_dir"]) for a in fallback["argv"]],
                       steps=list(fallback["steps"]))
            return out
        out["reason"] = (out["reason"] + "；" if out["reason"] else "") + \
            f"PTY 兜底脚本也不存在：{script}"
    if not out["reason"]:
        out["reason"] = "该内核/角色没有登记非交互安装入口"
    return out


# --------------------------------------------------------------------------- 运行
class InstallRun:
    def __init__(self, task_id: str, kernels: list[str], role: str, actor: str):
        self.id = task_id
        self.role = role
        self.actor = actor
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
        failed = sum(1 for k in self.kernels.values() if k["state"] == "failed")
        skipped = sum(1 for k in self.kernels.values() if k["state"] in ("skipped", "manual"))
        total = len(self.kernels)
        if self.state == "running":
            text = f"正在安装 {total} 个内核（成功 {ok} / 失败 {failed}）"
        else:
            text = f"{total} 个内核：{ok} 成功"
            if failed:
                text += f" {failed} 失败"
            if skipped:
                text += f" {skipped} 跳过"
        return {"ok": ok, "failed": failed, "skipped": skipped,
                "total": total, "text": text}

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
               if v["state"] == "failed"]
        return "；".join(bad)[:2000]

    # ---- 执行线程
    def run(self) -> None:
        try:
            for kernel in list(self.kernels):
                if self.cancel.is_set():
                    self.set_state(kernel, state="skipped", message="运行被取消")
                    continue
                self._run_kernel(kernel)
            self.state = "succeeded"
            with self.lock:
                if any(v["state"] == "failed" for v in self.kernels.values()):
                    self.state = "failed"
        except Exception as e:  # noqa: BLE001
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
            self.flush_logs(force=True)

    def _run_kernel(self, kernel: str) -> None:
        item = self.kernels[kernel]
        t0 = time.time()
        mode = item.get("mode")
        if mode == "manual":
            self.set_state(kernel, state="manual", progress=0,
                           message=item.get("reason") or "没有可用的自动安装入口")
            self.add_log(kernel, f"跳过自动安装：{item.get('reason')}", stream="meta")
            return
        self.set_state(kernel, state="running", progress=5, message="准备安装",
                       duration=0.0)
        self.add_log(kernel, f"方式：{'PTY 自动驱动（脆弱）' if mode == 'pty' else '非交互'}"
                             f"；脚本：{item.get('script') or item.get('argv')}",
                     stream="meta")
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
            self.set_state(kernel, state="succeeded", progress=100,
                           message="安装成功" + (f"（{ver}）" if ver else ""),
                           version=ver, duration=round(time.time() - t0, 1))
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
def start(ctx, kernels: list[str], role: str, actor: str) -> tuple[str, dict]:
    """创建一次后台安装任务并启动线程。返回 (task_id, 计划快照)。"""
    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise util.bad_request("至少选择一个内核")
    if role not in ROLES:
        raise util.bad_request("role 只能是 server / client")
    with _LOCK:
        active = _ACTIVE.get("id") or ""
        if active and active in _RUNS and _RUNS[active].state == "running":
            raise util.conflict("已经有一个内核安装任务在跑，等它结束再试")
        task_id = util.new_id("task", 14)
        run = InstallRun(task_id, wanted, role, actor)
        run._ctx = ctx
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
    ctx.db.audit(actor, "kernels.install.start", target=f"{role}",
                 detail={"task_id": task_id, "kernels": wanted,
                         "modes": {k: run.kernels[k]["mode"] for k in wanted}})
    th = threading.Thread(target=run.run, name=f"pcc-install-{task_id[-6:]}",
                          daemon=True)
    th.start()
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
