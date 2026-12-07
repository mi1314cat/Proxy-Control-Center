"""`requires_backup` 的真快照（PCC 2.1 · 安全收尾 D2）。

历史问题：manifest 把动作标成 `requires_backup: true`，但 PCC **什么都不做** ——
前端只有一句"请先在配置页点一次备份"的提示。标记是愿望，不是行为。于是
`config.restore` / 各内核 `core.uninstall.*` 这类"最该有退路"的动作，实际执行时
可能一份归档都没有。

现在的行为（本模块就是唯一实现）：
  * 派发**之前**（`POST /api/actions` 的 builtin/script 动作、`POST /api/pty/sessions`
    的交互式动作）由 PCC 自己调用既有的 `config.backup` builtin 打一次快照；
  * 快照失败 → 抛 `BackupFailed`，调用方**拒绝执行**（不再"带病放行"）；
  * `dry_run` 不执行任何东西，因此也不做快照（与被跳过的那次确认同一个口径）。

边界（与 D-004 一致）：
  * 复用内核**既有的**产物与 PCC 既有的 `config.backup` builtin，不新写打包逻辑；
  * 快照落在 PCC 自己的归档目录（`builtins._backup_dirs()`），不往内核目录写东西；
  * 远端主机（transport=ssh）用同一个 builtin 在目标机上跑，路径判定仍在目标机完成；
  * 不猜：拿不到主机执行方式、仓储不可用、项目未安装 —— 一律失败并说明原因，
    因为"备份没做成却继续删"比"多问一句"危险得多。
"""
from __future__ import annotations

import time

from . import builtins as _bi


class BackupFailed(RuntimeError):
    """快照没做成。调用方必须拒绝派发，并把 message 原样给用户看。"""

    def __init__(self, message: str, detail: dict | None = None):
        self.detail = detail or {}
        super().__init__(message)


def _is_pcc_uninstall(action) -> bool:
    """PCC 编排的卸载动作（builtin core.uninstall）才允许"无内容可备份"。"""
    ex = getattr(action, "exec", None) or {}
    return (str(getattr(action, "id", "") or "").startswith("core.uninstall.")
            and str(ex.get("kind") or "") == "builtin"
            and str(ex.get("name") or "") == "core.uninstall")


def _empty_for_uninstall(action, err: "BackupFailed") -> dict | None:
    """半删状态下没有配置可备份：返回一条"空快照"而不是拒绝卸载。"""
    if not _is_pcc_uninstall(action):
        return None
    if (err.detail or {}).get("code") != "nothing_to_backup":
        return None
    return {"path": "", "size": 0, "paths": [], "empty": True,
            "project_id": (err.detail or {}).get("project_id", ""),
            "role": (err.detail or {}).get("role", "server"),
            "note": "没有可备份的配置/证书（安装已半删），继续执行卸载"}


def _reraise(err: "BackupFailed"):
    raise err


def effective_role(role: str | None) -> str:
    """`role="any"` 的动作按 server 归档（与 runner 的 `_role` 兜底一致）。"""
    r = (role or "").strip().lower()
    return r if r in ("server", "client") else "server"


def snapshot(project_id: str, role: str, *, timeout: int = 300,
             log=None) -> dict:
    """在**本机**用既有的 `config.backup` builtin 打一次快照。

    成功返回 `{path, size, paths, project_id, role, duration_ms}`；
    任何失败（未安装、没有可归档的路径、写盘失败）都抛 `BackupFailed`。
    """
    pid = (project_id or "").strip()
    side = effective_role(role)
    if not pid:
        raise BackupFailed("动作没有声明项目，无法决定备份什么")
    fn = _bi.BUILTINS.get("config.backup")
    if fn is None:                                  # pragma: no cover - 防御
        raise BackupFailed("PCC 内部缺少 config.backup 实现")

    lines: list[str] = []

    def _log(stream: str, line: str) -> None:
        lines.append(f"[{stream}] {line}")
        if log is not None:
            try:
                log(stream, line)
            except Exception:                       # noqa: BLE001 - 日志不能拖垮备份
                pass

    started = time.time()
    try:
        res = fn({"project_id": pid, "role": side}, _log, lambda *a, **k: None) or {}
    except Exception as e:                          # noqa: BLE001 - 统一成结构化失败
        detail = {"project_id": pid, "role": side, "output": lines[-20:]}
        # "没东西可备份" ≠ "备份失败"：半删状态下安装目录可能已经没了，
        # 这时挡住卸载只会让残留单元永远清不掉。guard() 只对卸载动作放行。
        if "nothing to back up" in str(e):
            detail["code"] = "nothing_to_backup"
        raise BackupFailed(f"{pid}/{side} 配置快照失败：{e}", detail)
    path = str(res.get("path") or "")
    if not path:
        raise BackupFailed(
            f"{pid}/{side} 配置快照没有产出归档文件",
            {"project_id": pid, "role": side, "output": lines[-20:]})
    return {
        "path": path,
        "size": int(res.get("size") or 0),
        "paths": list(res.get("paths") or []),
        "project_id": pid,
        "role": side,
        "duration_ms": int((time.time() - started) * 1000),
    }


def guard(*, action, project_id: str, role: str | None, host: dict | None,
          timeout: int | None = None, log=None) -> dict | None:
    """派发前闸门：`requires_backup` 的动作先做一次真快照。

    返回快照信息（调用方写进任务日志/审计）；动作没标 `requires_backup` 时返回 None。
    失败一律抛 `BackupFailed` —— **绝不允许**"备份失败但继续执行"。
    """
    if not getattr(action, "requires_backup", False):
        return None
    act_role = str(getattr(action, "role", "") or "")
    side = effective_role(role if act_role in ("", "any") else act_role)
    pid = (project_id or "").strip()
    limit = int(timeout or getattr(action, "timeout", 900) or 900)
    limit = max(30, min(limit, 600))                 # 快照不该吃掉整个动作的超时

    transport = ((host or {}).get("transport") or (host or {}).get("kind") or "local")
    transport = str(transport).strip().lower() or "local"

    if transport in ("local", "host", ""):
        try:
            info = snapshot(pid, side, timeout=limit, log=log)
        except BackupFailed as e:
            return _empty_for_uninstall(action, e) or _reraise(e)
        info["host"] = (host or {}).get("name") or "local"
        info["transport"] = "local"
        return info

    # 远端主机：同一个 builtin 在目标机上跑（与 runner 的 builtin 远端路径同源）
    from . import remote, transport as transport_mod
    try:
        executor = transport_mod.executor_for_host(dict(host or {}))
    except Exception as e:                          # noqa: BLE001
        raise BackupFailed(f"无法建立到主机的执行通道，做不了快照：{e}",
                           {"project_id": pid, "role": side, "transport": transport})
    lines: list[str] = []

    def _remote_log(stream: str, line: str) -> None:
        lines.append(f"[{stream}] {line}")
        if log is not None:
            try:
                log(stream, line)
            except Exception:                       # noqa: BLE001
                pass

    try:
        res = remote.run_builtin(
            executor, "config.backup", {"project_id": pid, "role": side},
            timeout=limit, log_cb=_remote_log,
            progress_cb=lambda *a, **k: None) or {}
    except Exception as e:                          # noqa: BLE001
        detail = {"project_id": pid, "role": side, "transport": transport,
                  "output": lines[-20:]}
        if "nothing to back up" in str(e):
            detail["code"] = "nothing_to_backup"
        err = BackupFailed(f"{pid}/{side} 远端配置快照失败：{e}", detail)
        return _empty_for_uninstall(action, err) or _reraise(err)
    path = str(res.get("path") or "")
    if not path:
        raise BackupFailed(f"{pid}/{side} 远端配置快照没有产出归档文件",
                           {"project_id": pid, "role": side, "transport": transport,
                            "output": lines[-20:]})
    return {"path": path, "size": int(res.get("size") or 0),
            "paths": list(res.get("paths") or []), "project_id": pid, "role": side,
            "host": (host or {}).get("name") or "", "transport": transport,
            "duration_ms": 0}
