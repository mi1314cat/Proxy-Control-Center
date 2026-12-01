"""PTY 会话管理器：动作白名单 + 并发上限 + 审计 + 生命周期。

安全边界（与需求 §4.4 对应）：
  * 网页终端**不是任意 Shell**：只能启动 manifest 里登记过的动作。
  * 每个会话有唯一 id、发起人、动作、开始时间、退出码，全部写审计。
  * 并发会话数有上限；单会话有最大时长与空闲超时（防挂死占资源）。
  * 会话与用户绑定：别的用户看不到也写不进你的会话。
"""
from __future__ import annotations

import os
import threading
import time

from .. import util
from .session import PtyError, PtySession

SESSION_PREFIX = "pty_"


def args_needs_shell(argv: list[str]) -> bool:
    """argv 只有脚本路径时返回 True（用于判断是否补 bash 兜底）。"""
    return len(argv) == 1 and argv[0].endswith((".sh", ".bash"))


class PtyDenied(Exception):
    """动作不在白名单 / 参数不合法 / 超限。"""


class PtyManager:
    def __init__(self, db=None, max_sessions: int = 6,
                 max_seconds: float = 1800.0, idle_seconds: float = 600.0):
        self.db = db
        self.max_sessions = max_sessions
        self.max_seconds = max_seconds
        self.idle_seconds = idle_seconds
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}

    # ------------------------------------------------------------------ 动作解析
    @staticmethod
    def resolve_action(registry, project_id: str, action_id: str,
                       params: dict) -> tuple[list[str], dict]:
        """把 (project, action, params) 解析成真实 argv —— 只允许登记的 pty 动作。"""
        proj = registry.project(project_id)
        if proj is None:
            raise PtyDenied(f"unknown project: {project_id}")
        act = proj.action(action_id)
        if act is None:
            raise PtyDenied(f"action '{action_id}' is not registered for {project_id}")
        kind = (act.exec or {}).get("kind")
        if kind != "pty":
            raise PtyDenied(
                f"action '{action_id}' is '{kind}', not a pty action; "
                f"denied (web terminal only runs registered interactive menus)")
        return act, act.validate_params(params or {})

    def build_argv(self, act, params: dict, ctx: dict | None = None
                   ) -> tuple[list[str], dict]:
        """用动作自身的 exec 定义构造 argv。

        必须做占位符插值（{_scripts} / {_install_dir} / {name} …），
        否则会把字面量 `{_scripts}/hy2-panel-b.sh` 当成路径去 exec。
        插值函数与非交互执行器共用同一份，避免两套语义。
        """
        from ..exec.base import check_argv
        from ..exec.base import interpolate   # 执行层唯一实现
        data = dict(params or {})
        for k, v in (ctx or {}).items():
            data.setdefault(k, v)
        ex = act.exec or {}
        try:
            path = interpolate(ex.get("path", ""), data)
        except Exception as e:
            raise PtyDenied(f"exec path 插值失败: {e}")
        interp = ex.get("interpreter") or ""
        argv = ([interp] if interp else []) + [path]
        for a in (ex.get("args") or []):
            argv.append(interpolate(str(a), data))
        env = {}
        for k, v in (ex.get("env") or {}).items():
            try:
                env[k] = interpolate(str(v), data)
            except Exception:
                env[k] = str(v)
        # 脚本没有执行位时用 bash 兜底（git 缓存可能丢执行位）
        if args_needs_shell(argv) and not os.access(path, os.X_OK):
            argv.insert(0, "bash")
        return check_argv(argv), env

    # ------------------------------------------------------------------ 创建
    def create(self, *, actor: str, host: str, project_id: str, action_id: str,
               argv: list[str], env: dict, cwd: str | None = None,
               cols: int = 100, rows: int = 30,
               host_row: dict | None = None) -> str:
        # host_row 给出时，按 transport 决定在本地还是远端启动
        # （本机 forkpty；远程 forkpty 包住 ssh -tt，这样 Ctrl-C/窗口大小才传得过去）
        launch_argv, launch_env, launch_cwd = argv, env, cwd
        if host_row is not None:
            from ..transport import build_pty_launch
            launch_argv, launch_env, launch_cwd = build_pty_launch(
                host_row, argv, env, cwd)
        with self._lock:
            live = [s for s in self._sessions.values() if s["session"].exit_code is None]
            if len(live) >= self.max_sessions:
                raise PtyDenied(
                    f"too many concurrent terminal sessions ({len(live)}/{self.max_sessions})")
            sid = SESSION_PREFIX + util.new_token(9)

        def audit(event: str, **kw):
            if self.db is not None:
                try:
                    self.db.insert("task_logs" if False else "audit", {
                        "ts": util.now(), "actor": actor,
                        "action": f"pty.{event}", "target": sid,
                        "ip": "", "result": "ok",
                        "detail": util.dumps(util.redact({"host": host,
                                                          "project": project_id,
                                                          "action": action_id, **kw})),
                    })
                except Exception:
                    pass

        sess = PtySession(launch_argv, env=launch_env, cwd=launch_cwd,
                          cols=cols, rows=rows,
                          max_seconds=self.max_seconds,
                          idle_seconds=self.idle_seconds, on_audit=audit)
        entry = {
            "id": sid, "actor": actor, "host": host,
            "launch_argv": launch_argv,
            "project_id": project_id, "action_id": action_id,
            "argv": argv, "created_at": time.time(), "session": sess,
            "closed": False,
        }
        with self._lock:
            self._sessions[sid] = entry
        audit("session.create", pid=sess.pid, argv=argv)
        return sid

    # ------------------------------------------------------------------ 访问
    def get(self, sid: str, actor: str | None = None) -> dict:
        with self._lock:
            entry = self._sessions.get(sid)
        if entry is None:
            raise PtyDenied("session not found (already ended?)")
        if actor is not None and entry["actor"] != actor:
            raise PtyDenied("session belongs to another user")
        return entry

    def list_for(self, actor: str) -> list[dict]:
        with self._lock:
            items = list(self._sessions.values())
        out = []
        for e in items:
            if e["actor"] != actor:
                continue
            out.append({
                "id": e["id"], "host": e["host"], "project_id": e["project_id"],
                "action_id": e["action_id"], "created_at": e["created_at"],
                "running": e["session"].exit_code is None,
                "exit_code": e["session"].exit_code,
                "pid": e["session"].pid,
            })
        return out

    def close(self, sid: str, actor: str | None = None, sig=None) -> dict:
        entry = self.get(sid, actor)
        sess = entry["session"]
        try:
            sess.kill(sig) if sig is not None else sess.kill()
        except Exception:
            pass
        try:
            sess.close()
        except Exception:
            pass
        entry["closed"] = True
        with self._lock:
            self._sessions.pop(sid, None)
        return {"id": sid, "exit_code": sess.exit_code, "signal": sess.exit_signal}

    def sweep(self) -> list[str]:
        """清理已结束或超限的会话，返回被清理的 id。"""
        killed = []
        with self._lock:
            items = list(self._sessions.items())
        for sid, entry in items:
            sess = entry["session"]
            reason = sess.limits_exceeded()
            if sess.exit_code is not None or reason:
                try:
                    sess.kill()
                    sess.close()
                except Exception:
                    pass
                with self._lock:
                    self._sessions.pop(sid, None)
                killed.append(sid)
        return killed
