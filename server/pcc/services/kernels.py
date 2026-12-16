"""内核共享服务：list / status / install / update / uninstall。

直接复用：

* ``kernel_install.plan_one/start/snapshot/log_text``（安装状态机/日志/PTY 拒绝）
* ``kernel_upgrade.support/plan/start/job``（升级的唯一实现是内核自己的
  ``kctl server upgrade``；PCC 不下载、不拼回滚）
* ``uninstall.run``（卸载编排 + 备份 + 残留验证）
* ``readers.PROBES`` / ``kernelcli.find_kctl``（只读探测）

写操作的跨进程互斥在低层实现里：

* 安装：``kernel_install.start`` 获取 ``kernels.install`` 锁，后台线程结束时释放；
* 升级/卸载：本服务在等待任务结束期间持有同一把 ``kernels.install`` 锁，
  与 Web/CLI 的安装互斥（Web 升级端点本身尚未接锁，见报告 P2）。
"""
from __future__ import annotations

import os
import time

from . import errors
from .errors import ServiceError

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")
KERNEL_LABEL = {"xray": "Xray", "mihomo": "Mihomo",
                "sing-box": "Sing-box", "hysteria2": "Hysteria2"}


def _current_role():
    from .. import role
    try:
        return role.current()
    except RuntimeError as e:
        raise ServiceError("DEPENDENCY_MISSING",
                           f"PCC 角色未配置/非法：{e}") from None


def _require_server_role(role: str | None) -> str:
    cur = _current_role()
    if role and str(role).strip() and str(role).strip() != cur:
        raise ServiceError(
            "PERMISSION_DENIED",
            f"本实例角色是 {cur}，不能把 --role 切成 {role} 来安装/升级本机内核",
            data={"role": cur, "requested": role}, exit_code=6)
    return cur


def _validate_kernels(raw, *, allow_all: bool = False) -> list[str]:
    if raw in (None, "", "all"):
        if allow_all:
            return list(KERNELS)
        raise ServiceError("INVALID_ARGUMENT", "必须指定 --kernel（xray / mihomo / sing-box / hysteria2）")
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    out: list[str] = []
    for item in items:
        k = str(item or "").strip().lower()
        if not k:
            continue
        if k == "all" and allow_all:
            for kk in KERNELS:
                if kk not in out:
                    out.append(kk)
            continue
        if k not in KERNELS:
            raise ServiceError("INVALID_ARGUMENT",
                               f"未知内核：{item!r}（可用：{' / '.join(KERNELS)}）",
                               data={"kernel": str(item)})
        if k not in out:
            out.append(k)
    if not out:
        raise ServiceError("INVALID_ARGUMENT", "至少指定一个内核")
    return out


def _probe(kernel: str, role: str) -> dict:
    from .. import readers
    fn = readers.PROBES.get((kernel, role))
    if fn is None:
        return {"project_id": kernel, "role": role, "installed": False,
                "last_error": f"no probe registered for {kernel}/{role}"}
    try:
        return fn().to_dict()
    except Exception as e:  # noqa: BLE001
        return {"project_id": kernel, "role": role, "installed": False,
                "last_error": f"probe failed: {type(e).__name__}: {e}"}


@errors.trap
def list_kernels(ctx) -> dict:
    """四内核只读清单（已安装/版本/健康/服务状态 + kctl 路径）。"""
    from .. import kernelcli
    role = _current_role()
    items = []
    for k in KERNELS:
        rep = _probe(k, role)
        rep["kernel"] = k
        rep["label"] = KERNEL_LABEL.get(k, k)
        try:
            rep["kctl"] = kernelcli.find_kctl(k) or ""
        except Exception:  # noqa: BLE001
            rep["kctl"] = ""
        items.append(rep)
    return {"role": role, "kernels": items,
            "installed": [i["kernel"] for i in items if i.get("installed")]}


@errors.trap
def status(ctx, kernel: str | None = None, *, role: str | None = None) -> dict:
    """单核或四核状态：复用 plan_one（方式/依据）+ readers 探测 + kctl 能力摘要。"""
    from .. import kernel_install as ki
    from .. import kernelcli
    cur = _current_role()
    if role and role.strip() and role.strip() != cur:
        raise ServiceError("PERMISSION_DENIED",
                           f"本实例角色是 {cur}，不能按 {role} 查询内核状态",
                           exit_code=6)
    if kernel:
        wanted = _validate_kernels(kernel)
        if len(wanted) != 1:
            raise ServiceError("INVALID_ARGUMENT", "kernel status 只接受一个内核名")
        wanted = wanted
    else:
        wanted = list(KERNELS)
    items = []
    for k in wanted:
        plan = ki.plan_one(k, cur)
        rep = _probe(k, cur)
        kctl = kernelcli.find_kctl(k) or ""
        caps = None
        if kctl:
            try:
                caps = kernelcli.capabilities(k)
            except Exception as e:  # noqa: BLE001
                caps = {"_error": f"{type(e).__name__}: {e}"}
        commands = {}
        if isinstance(caps, dict):
            cmds = caps.get("commands") if isinstance(caps.get("commands"), dict) else {}
            for name, spec in cmds.items():
                if isinstance(spec, dict):
                    commands[str(name)] = bool(spec.get("supported"))
        items.append({
            "kernel": k,
            "label": KERNEL_LABEL.get(k, k),
            "role": cur,
            "probe": rep,
            "plan": plan,
            "kctl": kctl,
            "kctl_available": bool(kctl),
            "capabilities_supported": commands,
        })
    if kernel:
        return items[0]
    return {"role": cur, "kernels": items}


def _run_blocked_reason(final: dict) -> tuple[str, str] | None:
    ks = final.get("kernels") or []
    if isinstance(ks, dict):
        ks = list(ks.values())
    blocked = [k for k in ks if isinstance(k, dict)
               and k.get("blocked") == "pty_disabled"]
    if blocked:
        names = "、".join(str(k.get("kernel") or k.get("label") or "?") for k in blocked)
        return "UNSUPPORTED", (f"已禁用 PTY 回退：{names} 只有交互式入口；"
                               "如确认要用，请显式加 --allow-pty")
    manual = [k for k in ks if isinstance(k, dict)
              and k.get("state") == "manual"]
    if manual:
        names = "、".join(str(k.get("kernel") or k.get("label") or "?") for k in manual)
        return "UNSUPPORTED", f"没有可自动执行的安装入口：{names}"
    return None


def _wait_kernel_install(ctx, task_id: str, timeout: float,
                         poll: float = 0.5) -> dict:
    from .. import kernel_install as ki
    deadline = time.time() + max(0.1, float(timeout))
    while True:
        snap = ki.snapshot(ctx, task_id)
        if snap.get("state") != "running":
            return snap
        if time.time() >= deadline:
            raise ServiceError(
                "TIMEOUT",
                f"内核安装任务 {task_id} 在 {timeout:g}s 内未结束；任务仍在后台继续，"
                "可用 kernel status / logs 查看",
                data={"run_id": task_id, "state": snap.get("state"),
                      "run": snap}, exit_code=8)
        time.sleep(poll)


@errors.trap
def install(ctx, kernels, *, role: str | None = None, actor: str = "cli",
            allow_pty: bool = False, dry_run: bool = False,
            wait: bool = True, timeout: float = 1800.0,
            poll: float = 0.5) -> dict:
    """安装内核。默认禁止 PTY；``dry_run`` 只返回 plan，不建任务/不写库。"""
    from .. import kernel_install as ki
    role_now = _require_server_role(role)
    # `--kernel all` 是 CLI help 承诺的入口：展开为四内核（xray/mihomo/sing-box/
    # hysteria2），不是把字面量 "all" 当未知内核拒绝。安装仍只创建一个任务、占一把
    # `kernels.install` 锁，目标角色始终是本实例角色（role_now）。
    wanted = _validate_kernels(kernels, allow_all=True)
    plans = [ki.plan_one(k, role_now) for k in wanted]
    pty = [p for p in plans if p.get("mode") == "pty"]
    manual = [p for p in plans if p.get("mode") == "manual"]
    # `source_missing` 的 manual 会在安装线程里先自动同步源码再重规划，不能提前拒。
    hard_manual = [p for p in manual if not p.get("source_missing")]
    if pty and not allow_pty:
        raise ServiceError(
            "UNSUPPORTED",
            "这些内核只有交互式 PTY 入口：" + "、".join(p["kernel"] for p in pty)
            + "；自动化默认禁用 PTY，如确需请显式加 --allow-pty",
            data={"role": role_now, "kernels": plans,
                  "needs_pty": [p["kernel"] for p in pty]}, exit_code=3)
    if hard_manual:
        raise ServiceError(
            "UNSUPPORTED",
            "这些内核没有可执行的自动安装入口：" + "、".join(
                f"{p['kernel']}（{p.get('reason') or '无入口'}）" for p in hard_manual),
            data={"role": role_now, "kernels": plans}, exit_code=3)
    if dry_run:
        return {"ok": True, "dry_run": True, "role": role_now,
                "kernels": plans, "would_install": wanted}
    task_id, snap = ki.start(ctx, wanted, role_now, actor, allow_pty=allow_pty)
    out = {"ok": True, "role": role_now, "run_id": task_id, "kernels": wanted,
           "allow_pty": bool(allow_pty)}
    if not wait:
        out["run"] = snap
        return out
    final = _wait_kernel_install(ctx, task_id, timeout, poll=poll)
    out["run"] = final
    blocked = _run_blocked_reason(final)
    if blocked:
        code, msg = blocked
        raise ServiceError(code, msg, data=out, exit_code=3)
    state = str(final.get("state") or "")
    if state == "succeeded":
        return out
    if state == "degraded":
        raise ServiceError("NEED_MANUAL",
                           "部分内核已安装但服务未收敛（degraded），请查看日志/服务状态",
                           data=out, exit_code=9)
    raise ServiceError("INTERNAL", f"内核安装任务结束状态：{state or 'unknown'}",
                       data=out, exit_code=1)


_KERNEL_JOB_EXIT = {
    "UNSUPPORTED": ("UNSUPPORTED", 3),
    "CONFLICT": ("CONFLICT", 5),
    "PERMISSION": ("PERMISSION_DENIED", 6),
    "PERMISSION_DENIED": ("PERMISSION_DENIED", 6),
    "DEPENDENCY_MISSING": ("DEPENDENCY_MISSING", 7),
    "MISSING_DEPENDENCY": ("DEPENDENCY_MISSING", 7),
    "TIMEOUT": ("TIMEOUT", 8),
    "NOT_FOUND": ("NOT_FOUND", 4),
    "VERSION_NOT_FOUND": ("NOT_FOUND", 4),
    "NEED_MANUAL": ("NEED_MANUAL", 9),
}


def _wait_upgrade(project: str, job_id: str, timeout: float,
                  poll: float = 0.5) -> dict:
    from .. import kernel_upgrade as ku
    deadline = time.time() + max(0.1, float(timeout))
    while True:
        job = ku.job(project, job_id)
        if job.get("state") not in ("queued", "running"):
            return job
        if time.time() >= deadline:
            raise ServiceError(
                "TIMEOUT",
                f"内核更新任务 {job_id} 在 {timeout:g}s 内未结束",
                data={"project": project, "job_id": job_id, "job": job},
                exit_code=8)
        time.sleep(poll)


def _job_error(project: str, job: dict) -> ServiceError | None:
    state = str(job.get("state") or "")
    if state in ("succeeded", "noop"):
        return None
    kstate = str(job.get("kernel_state") or "").upper()
    code, exit_code = _KERNEL_JOB_EXIT.get(kstate, ("INTERNAL", 1))
    if state == "rolled_back":
        exit_code = 1
    msg = (job.get("message") or job.get("error")
           or f"{project} 更新结束状态：{state or 'unknown'}")
    return ServiceError(code, errors.sanitize_text(str(msg)),
                        data={"project": project, "job_id": job.get("id"),
                              "state": state, "kernel_state": kstate,
                              "job": job}, exit_code=exit_code)


@errors.trap
def update(ctx, kernels, *, role: str | None = None, to: str = "",
           allow_downgrade: bool = False, reinstall: bool = False,
           from_file: str = "", sha256: str = "", check: bool = False,
           dry_run: bool = False, actor: str = "cli",
           wait: bool = True, timeout: float = 1800.0,
           poll: float = 0.5) -> dict:
    """更新内核（唯一实现：``kctl server upgrade``）。check/dry_run 只预览。"""
    from .. import kernel_upgrade as ku
    from . import locks
    cur = _require_server_role(role)
    wanted = _validate_kernels(kernels, allow_all=True)
    if check or dry_run:
        plans = {}
        for k in wanted:
            plans[k] = {"support": ku.support(k),
                        "plan": ku.plan(k, to=to,
                                        allow_downgrade=allow_downgrade)}
        unsupported = [k for k, p in plans.items() if not p["support"].get("supported")]
        if unsupported:
            raise ServiceError(
                "UNSUPPORTED",
                "这些内核没有更新能力：" + "、".join(unsupported),
                data={"role": cur, "plans": plans,
                      "unsupported": unsupported}, exit_code=3)
        return {"ok": True, "dry_run": True, "check": bool(check),
                "role": cur, "plans": plans, "to": to or "latest"}

    if len(wanted) > 1 and (from_file or sha256):
        raise ServiceError("INVALID_ARGUMENT",
                           "from_file/sha256 只能与单个 --kernel 一起使用")
    lock_handle = locks.acquire(
        "kernels.install",
        what=f"kernel update ({','.join(wanted)}/{cur})")
    results: list[dict] = []
    try:
        for k in wanted:
            try:
                out = ku.start(k, to=to, allow_downgrade=allow_downgrade,
                               reinstall=reinstall, from_file=from_file,
                               sha256=sha256, actor=actor, ip="",
                               db=getattr(ctx, "db", None), timeout=float(timeout))
                job_id = str(out.get("job_id") or "")
                job = (_wait_upgrade(k, job_id, timeout, poll=poll)
                       if wait else out)
                results.append({"project": k, "job_id": job_id, "job": job})
            except ServiceError:
                raise
            except Exception as e:  # noqa: BLE001
                raise errors.from_exception(e) from None
    finally:
        lock_handle.release()
    if not wait:
        return {"ok": True, "role": cur, "jobs": results, "wait": False}
    for row in results:
        err = _job_error(row["project"], row.get("job") or {})
        if err is not None:
            err.data["results"] = results
            raise err
    return {"ok": True, "role": cur, "updated": wanted, "results": results}


@errors.trap
def uninstall(ctx, kernel: str, *, role: str | None = None,
              actor: str = "cli", yes: bool = False,
              confirm: str | None = None, dry_run: bool = False) -> dict:
    """卸载单个内核：复用 ``uninstall.run``（备份→内核入口→清理→验证）。"""
    from .. import uninstall as uninstall_mod
    from . import locks
    cur = _require_server_role(role)
    wanted = _validate_kernels(kernel)
    if len(wanted) != 1:
        raise ServiceError("INVALID_ARGUMENT", "kernel uninstall 一次只接受一个内核")
    k = wanted[0]
    if not (yes or str(confirm or "") == "kernel.uninstall"):
        raise ServiceError(
            "CONFIRMATION_REQUIRED",
            f"卸载 {KERNEL_LABEL.get(k, k)} {cur} 侧会停止服务并清理安装目录："
            "请加 --yes 或 --confirm kernel.uninstall",
            data={"project": k, "role": cur, "confirm": "kernel.uninstall"},
            exit_code=2)
    if dry_run:
        return {"ok": True, "dry_run": True, "project": k, "role": cur,
                "would_run": "uninstall.run（先备份配置/数据 → 调内核卸载入口 → "
                             "清理残留 → 验证）",
                "note": "dry-run 未删除任何文件/服务"}
    lock_handle = locks.acquire(
        "kernels.install", what=f"kernel uninstall ({k}/{cur})")
    logs: list[str] = []
    try:
        def log_cb(stream, line):
            logs.append(errors.sanitize_text(str(line)))
        def progress_cb(pct, msg=""):
            pass
        res = uninstall_mod.run(
            {"_project": k, "_role": cur, "project": k, "role": cur},
            log_cb, progress_cb)
    finally:
        lock_handle.release()
    res = dict(res or {})
    res["logs"] = logs[-200:]
    if not res.get("ok"):
        raise ServiceError("INTERNAL",
                           res.get("error") or f"卸载 {k} 后仍有残留/失败",
                           data=res, exit_code=1)
    return res


@errors.trap
def logs(ctx, run_id: str, kernel: str = "") -> dict:
    """读取某次安装/建节点任务的日志（复用 snapshot/log_text 的落盘数据）。"""
    from .. import kernel_install as ki
    from .. import node_run
    if kernel and kernel not in KERNELS:
        raise ServiceError("INVALID_ARGUMENT", f"未知内核：{kernel}")
    row = ctx.db.q1("SELECT * FROM tasks WHERE id=?", (run_id,))
    if row is None:
        raise ServiceError("NOT_FOUND", f"未知任务：{run_id}", exit_code=4)
    action = str(row["action"] or "")
    if action == "kernels.install":
        text = ki.log_text(ctx, run_id, kernel)
    elif action == "nodes.create":
        text = node_run.log_text(ctx, run_id, kernel)
    else:
        rows = ctx.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                        (run_id,))
        text = "\n".join(str(r["line"]) for r in rows)
    return {"run_id": run_id, "action": action, "kernel": kernel,
            "log": errors.sanitize_text(text)}
