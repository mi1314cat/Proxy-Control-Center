"""内核服务的「简单操作」：启动 / 停止 / 重启，**直连执行，不开网页终端**。

用户原话（PCC 2.1 · 2026-12-07）：

    我点击启动，感觉它直接调用了终端，这种简单操作就尽量给个提示就好，
    不要去终端。可以有个启动动画，但去终端是多此一举。

所以这四个内核 × 三个动词只有**一条**路，选路由本模块决定（前端只调一个接口）：

  1. ``kctl server node start|stop|restart --name N``
     —— 只有 Hysteria2 服务端有。HY2 是「一个节点一个 unit」，而它的
     ``kctl service start|stop|restart`` 是刻意 UNSUPPORTED 的（见 vendor/kctl
     hysteria2/kctl.sh: ``PCC 不接管 HY2 服务控制``），所以 HY2 必须走节点级命令。

  2. ``kctl service start|stop|restart``
     —— xray / mihomo / sing-box，条件：capabilities 里
     ``service.control.supported == true``（旧版 kctl 没有这条，就落到第 3 条）。

  3. ``systemctl start|stop|restart <unit>``
     —— kctl 缺失 / 旧版 / 声明不支持时的兜底，由 **PCC 执行器直接调**。
     这是「简单操作」（启停一个单元），不是内核配置操作：PCC 不写任何
     yaml/json、不碰安装目录，只把 systemctl 的退出码与单元状态如实回报。

为什么不复用 ``builtins.service.control``：那条路会把 userland 输出流进任务
队列（任务抽屉 = 用户说的"终端"），而且没有选路概念。这里的返回是**三态**：

  * 成功            → ``ok=True``，带 ``state`` / ``enabled`` / ``route``
  * 失败（有原文）   → ``ok=False``，带 ``code``/``message`` + ``journal_tail``
                      （journalctl 原文最后 N 行，前端 toast 里的「查看日志」用它）
  * 失败（连单元都没有）→ ``ok=False``，``code="NO_UNIT"``，同样带 ``reason``

每一次执行都写一条审计（谁 / 何时 / 哪台机器 / 哪条路 / 结果 / 退出码 / 耗时），
并**立刻刷新 cores 快照**——否则用户点完「启动」界面还显示"已停止"（RN 上真实
踩过：cores.last_check 停在动作之前，用户以为没生效）。
"""
from __future__ import annotations

import time

from . import kernelcli, proc, readers, util

#: 允许的三个动词（顺序即 UI 顺序）
OPS = ("start", "stop", "restart")

#: 失败时回给前端的 journal 行数（"失败带 journalctl 原文"）
JOURNAL_LINES = 40

#: 四个内核的 systemd 单元（与 readers / builtins 同一口径；仅用于兜底选路）
UNITS: dict[tuple[str, str], str] = {
    ("xray", "server"): "xrayls.service",
    ("xray", "client"): "xray-client.service",
    ("mihomo", "server"): "mihomo.service",
    ("mihomo", "client"): "mihomo-client.service",
    ("sing-box", "server"): "sing-box.service",
    ("sing-box", "client"): "sb-client.service",
    ("hysteria2", "server"): "hysteria-server.service",
    ("hysteria2", "client"): "hysteria-client.service",
}

#: 需要「节点名」的内核（HY2 一个节点一个 unit）
NODE_KERNELS = ("hysteria2",)


def hy2_unit(node: str) -> str:
    """HY2 节点名 → unit（与内核 kctl.sh:1368 同一口径：default 是主单元）。"""
    node = (node or "").strip()
    if not node or node == "default":
        return "hysteria-server.service"
    return f"hysteria-server@{node}.service"


def unit_for(project: str, role: str, node: str = "") -> str:
    """本内核本角色的单元名（不查磁盘，纯映射；HY2 按节点名展开）。"""
    if project in NODE_KERNELS and node:
        return hy2_unit(node)
    return UNITS.get((project, role), "")


def _supports(caps: dict | None, key: str) -> bool:
    try:
        return bool((((caps or {}).get("commands") or {}).get(key) or {}).get("supported"))
    except Exception:  # noqa: BLE001 —— 能力文档形状坏了就当不支持，不抛给用户
        return False


def decide_route(project: str, role: str, op: str, *, caps: dict | None = None,
                 kctl: str = "", unit: str = "", node: str = "") -> dict:
    """选路（**纯函数**，测试直接断言四个内核 × 三个动词）。

    返回 ``{"route", "reason", "argv", "unit", "kctl_op"}``：

      * ``route="kctl.node"``    → argv 是 ``kctl server node <op> --name N``
      * ``route="kctl.service"`` → argv 是 ``kctl service <op>``
      * ``route="systemctl"``    → argv 是 ``systemctl <op> <unit>``
      * ``route="none"``         → 连 unit 都判定不出来（``reason`` 说明原因）

    ``kctl_op`` 是给 ``kernelcli.call()`` 用的参数（不含 ``bash <kctl>`` 与 ``--json``），
    主调方不必再从 argv 里 reverse 解析。
    """
    if op not in OPS:
        raise ValueError(f"unsupported service operation {op!r}")
    unit = unit or unit_for(project, role, node)

    # ① HY2 服务端：节点级命令（service.* 在 HY2 里是 UNSUPPORTED）
    if project in NODE_KERNELS and role == "server":
        key = f"server.node.{op}"
        if node and kctl and _supports(caps, key):
            return {
                "route": "kctl.node",
                "reason": f"kctl {key}（HY2 一个节点一个 unit，节点 {node}）",
                "argv": ["bash", kctl, "server", "node", op, "--name", node],
                "kctl_op": ["server", "node", op, "--name", node],
                "unit": unit or hy2_unit(node),
            }

    # ② 其余内核：kctl 的通用 service 子命令
    if kctl and _supports(caps, "service.control"):
        return {
            "route": "kctl.service",
            "reason": "kctl service.control（内核自己的服务入口）",
            "argv": ["bash", kctl, "service", op],
            "kctl_op": ["service", op],
            "unit": unit,
        }

    # ③ 兜底：PCC 执行器直调 systemctl（简单操作，不碰任何内核配置）
    if not unit:
        return {
            "route": "none",
            "reason": ("kctl 不可用，且无法判定 systemd 单元：这台机器上"
                       "既没有该内核的 kctl.sh，也没有登记过服务单元"),
            "argv": [], "kctl_op": [], "unit": "",
        }
    return {
        "route": "systemctl",
        "reason": ("kctl 缺失 / 旧版没有 service.control → PCC 执行器直调 "
                   "systemctl（只启停单元，不改配置）"),
        "argv": ["systemctl", op, unit],
        "kctl_op": [],
        "unit": unit,
    }


def journal_tail(unit: str, lines: int = JOURNAL_LINES) -> list[str]:
    """`journalctl -u <unit>` 原文最后 N 行；拿不到就返回空列表（不假装有日志）。"""
    if not unit:
        return []
    code, out = proc.capture(
        ["journalctl", "-u", unit, "-n", str(int(lines)), "--no-pager", "--output", "short-iso"],
        timeout=20)
    text = (out or "").strip()
    if not text or text.startswith("-- No entries"):
        return []
    return text.splitlines()[-int(lines):]


def _state_ok(op: str, state: str) -> bool:
    """动作结束后的判据：start/restart 必须 active；stop 必须不在 active。"""
    state = (state or "").strip()
    if op in ("start", "restart"):
        return state == "active"
    return state not in ("active", "activating", "reloading")


def run(project: str, role: str, op: str, *, node: str = "", unit: str = "",
        timeout: int = 90, caps: dict | None = None, kctl_path: str | None = None,
        refresh_caps: bool = False) -> dict:
    """执行一次启停，返回三态结果（不抛异常；异常也折成 ``ok=False``）。

    ``caps``/``kctl_path`` 允许调用方注入（测试用），默认现查 kctl。
    """
    started = time.time()
    try:
        caps = kernelcli.capabilities(project, refresh=refresh_caps) if caps is None else caps
    except Exception:  # noqa: BLE001
        caps = None
    try:
        kctl = kernelcli.find_kctl(project) or "" if kctl_path is None else kctl_path
    except Exception:  # noqa: BLE001
        kctl = ""

    plan = decide_route(project, role, op, caps=caps, kctl=kctl, unit=unit, node=node)
    unit = plan["unit"]
    out: dict = {
        "ok": False,
        "project": project,
        "role": role,
        "op": op,
        "route": plan["route"],
        "reason": plan["reason"],
        "unit": unit,
        "node": node,
        "command": " ".join(plan["argv"]),
        "exit_code": None,
        "code": "",
        "message": "",
        "output_tail": [],
        "journal_tail": [],
        "state": "",
        "enabled": None,
        "duration_ms": 0,
        "log_hint": {"tab": "logs", "unit": unit,
                     "path": f"/cores/{project}?tab=logs"},
    }
    if plan["route"] == "none":
        out["code"] = "NO_UNIT"
        out["message"] = plan["reason"]
        out["duration_ms"] = int((time.time() - started) * 1000)
        return out

    if plan["route"] in ("kctl.node", "kctl.service"):
        try:
            doc = kernelcli.call(project, *plan["kctl_op"], timeout=timeout,
                                 kctl_path=kctl)
            out["exit_code"] = 0
            out["code"] = "OK"
            out["message"] = str(doc.get("message") or "ok")
            data = doc.get("data")
            out["kernel_data"] = data if isinstance(data, (dict, list)) else None
        except kernelcli.CliError as e:
            out["exit_code"] = 1
            out["code"] = str(e.code or "INTERNAL")
            out["message"] = str(e.message or "")
            if isinstance(e.detail, (dict, list)):
                out["kernel_data"] = e.detail
        except Exception as e:  # noqa: BLE001
            out["exit_code"] = 1
            out["code"] = "INTERNAL"
            out["message"] = f"{type(e).__name__}: {e}"
    else:                                            # systemctl 兜底
        rc, text = proc.capture(plan["argv"], timeout=timeout)
        out["exit_code"] = int(rc)
        lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
        out["output_tail"] = lines[-JOURNAL_LINES:]
        if rc == 124:
            out["code"] = "TIMEOUT"
            out["message"] = f"systemctl {op} {unit} 超时（{timeout}s）"
        elif rc == 127:
            out["code"] = "DEPENDENCY_MISSING"
            out["message"] = text or "systemctl 不存在"
        elif rc == 0:
            out["code"] = "OK"
            out["message"] = f"systemctl {op} {unit} 成功"
        else:
            out["code"] = "SYSTEMCTL_FAILED"
            out["message"] = "systemctl 失败：" + (
                (out["output_tail"] or [f"exit {rc}"])[-1] or f"exit {rc}")

    # 动作后一定重新读单元状态：成功与否以 systemd 的真状态为准，不以退出码为准
    try:
        out["state"] = readers.systemd_state(unit) if unit else ""
        out["enabled"] = readers.systemd_enabled(unit) if unit else None
    except Exception:  # noqa: BLE001
        out["state"] = out["state"] or ""

    out["ok"] = bool(out.get("code") == "OK" and _state_ok(op, out["state"]))
    if out["ok"]:
        out["code"] = "OK"
        if not out["message"]:
            out["message"] = f"{op} 成功"
    else:
        if out.get("code") == "OK":
            # systemctl/kctl 说成功，但单元状态不对 —— 如实降级，不粉饰
            out["code"] = "STATE_MISMATCH"
            out["message"] = f"{op} 返回成功，但单元状态是 {out['state'] or 'unknown'}"
        out["journal_tail"] = journal_tail(unit)
        if not out["message"]:
            out["message"] = (out["journal_tail"] or [f"{op} 失败"])[-1]
    out["duration_ms"] = int((time.time() - started) * 1000)
    return out


def record(ctx, req, project: str, role: str, res: dict) -> None:
    """落审计 + **立刻**刷新 cores 快照（谁、何时、哪条路、结果、单元状态）。

    快照必须刷新：``GET /api/cores`` 读的是库里的行，动作后不刷新就会出现
    "点完启动页面还显示已停止"——RN 上 2026-12-07 01:57 的启动就是这样
    （cores.last_check 停在动作前的 01:57:23），用户因此以为没生效。
    """
    now = util.now()
    db = getattr(ctx, "db", None)
    if db is None:
        return
    try:
        db.execute(
            "UPDATE cores SET service_status=?, last_check=?, "
            "service_name=COALESCE(NULLIF(?, ''), service_name) "
            "WHERE project_id=? AND role=?",
            (res.get("state") or "", now, res.get("unit") or "", project, role))
    except Exception:  # noqa: BLE001
        pass
    actor = (getattr(req, "ctx", {}) or {}).get("user", {}).get("username", "") or "system"
    ip = getattr(req, "client_ip", "") or ""
    detail = {
        "project": project, "role": role, "op": res.get("op"),
        "route": res.get("route"), "reason": res.get("reason"),
        "unit": res.get("unit"), "node": res.get("node") or "",
        "command": res.get("command"), "exit_code": res.get("exit_code"),
        "code": res.get("code"), "state": res.get("state"),
        "enabled": res.get("enabled"), "duration_ms": res.get("duration_ms"),
        "message": (res.get("message") or "")[:300],
        "journal_lines": len(res.get("journal_tail") or []),
    }
    try:
        db.audit(actor, f"service.{res.get('op')}",
                 target=f"{project}/{role}",
                 result="ok" if res.get("ok") else "failed",
                 ip=ip, detail=detail)
    except Exception:  # noqa: BLE001
        pass
