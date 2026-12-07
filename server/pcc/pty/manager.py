"""PTY 会话管理器：动作路由 + 并发上限 + 归属校验 + 一次性票据 + 审计 + 生命周期。

安全边界（与需求 §4.4 对应）：
  * 网页终端**不是任意 Shell**：只能启动 manifest 里登记过的 pty 动作。
  * 每个会话有唯一 id、发起人、动作、开始时间、退出码，全部写审计。
  * 并发会话数有上限；单会话有最大时长与空闲超时（防挂死占资源）。
  * 会话与用户绑定：别的用户看不到也写不进你的会话。
  * WS 连接票据一次性 + 120s 过期：URL 泄漏也换不来第二路终端。

**动作路由**（本次审计新增，供 api_pty / runner 共同调用）
  * ``is_interactive_kind(exec_dict)`` / ``route_for(exec_dict)``：
    判断一条 manifest 动作该走交互式 PTY 还是非交互执行器。
  * ``ensure_pty_action(...)``：PTY 侧用，拒绝把 builtin/argv/script 塞进终端。
  * ``ensure_runner_action(...)``：runner 侧用，拒绝把交互式动作塞进无 TTY 的
    执行器（比"先建任务、执行时再失败"更早、更准确）。
  * ``audit_routes(registry)``：扫 manifest，找出分类可疑的动作（只读诊断）。
"""
from __future__ import annotations

import os
import re
import secrets
import threading
import time

from .. import util
from ..exec.base import ExecError, check_argv, interpolate
from .session import PTY_TRANSPORT_ALLOW, PtyError, PtySession

SESSION_PREFIX = "pty_"
DEFAULT_TICKET_TTL = 120.0
SESSION_HISTORY = 32          # 保留最近多少个已结束会话（断线重连提示用）
SWEEP_GRACE = 1.0             # 子进程刚退出时给收尾线程留的宽限
SPAWN_TIMEOUT = 120.0          # 占位条目最长允许处于"正在 fork"状态

# --------------------------------------------------------------------------- 路由分类
INTERACTIVE_KINDS = frozenset({"pty"})
NONINTERACTIVE_KINDS = frozenset({"builtin", "argv", "script"})
# 这些字段一旦出现，就说明动作是"驱动菜单/需要人机交互"的，即使 kind 写的是 script
INTERACTIVE_MARKERS = ("steps", "initial_wait", "interactive", "requires_tty", "tty")

# 只需要人工在菜单里点的动作族（仅用于诊断，不参与硬判定）
MENU_ACTION_RE = re.compile(
    r"(^|\.)(node\.(create|delete|batch_create)|core\.(install|uninstall|repair_install))($|\.)")

ROUTE_PTY = "pty"
ROUTE_RUNNER = "runner"


def route_for(exec_dict) -> str:
    """返回动作应走的执行路径：``pty`` 或 ``runner``。

    判定顺序（单一事实来源，api_pty / runner / 测试都调它）：
      1. ``kind == "pty"`` → 交互式
      2. ``kind`` 属于 builtin/argv/script，但带有交互标记（非空 steps、
         initial_wait、interactive/requires_tty/tty 为真）→ 交互式
      3. 其余 builtin/argv/script → 非交互
      4. 未知/缺失 kind → 抛 PtyPolicyError（宁可拒绝，不猜）
    """
    ex = exec_dict if isinstance(exec_dict, dict) else {}
    kind = str(ex.get("kind") or "").strip().lower()
    if kind in INTERACTIVE_KINDS:
        return ROUTE_PTY
    if kind in NONINTERACTIVE_KINDS:
        for marker in INTERACTIVE_MARKERS:
            val = ex.get(marker)
            if marker == "steps":
                if isinstance(val, (list, tuple)) and len(val) > 0:
                    return ROUTE_PTY
            elif val not in (None, False, "", 0, "0"):
                return ROUTE_PTY
        return ROUTE_RUNNER
    raise PtyPolicyError(
        f"unknown exec kind {kind!r}: 无法判定该走 PTY 还是非交互执行器")


def is_interactive_kind(exec_dict) -> bool:
    """动作是否必须走交互式 PTY（未知 kind 保守地按交互式处理）。"""
    try:
        return route_for(exec_dict) == ROUTE_PTY
    except PtyPolicyError:
        return True


def ensure_pty_action(exec_dict, *, where: str = "") -> None:
    """PTY 侧护栏：非交互动作不允许占用网页终端。"""
    if is_interactive_kind(exec_dict):
        return
    raise PtyKindDenied(
        f"{where + ': ' if where else ''}动作 kind={(exec_dict or {}).get('kind')!r} "
        f"是非交互式的，不能开网页终端；请走 /api/actions 任务执行")


def ensure_runner_action(exec_dict, *, where: str = "") -> None:
    """runner 侧护栏：交互式动作不允许进无 TTY 的执行器。"""
    if not is_interactive_kind(exec_dict):
        return
    raise PtyPolicyError(
        f"{where + ': ' if where else ''}动作需要交互式终端（kind="
        f"{(exec_dict or {}).get('kind')!r}），不能交给非交互执行器；"
        f"请用 POST /api/pty/sessions 打开网页终端")


def action_route(act) -> str:
    """从 actions.Action / spec.ActionSpec 上取路由。"""
    return route_for(getattr(act, "exec", None) or {})


# --------------------------------------------------------------------------- 错误类型
class PtyDenied(Exception):
    """动作不在白名单 / 参数不合法 / 超限 / 票据无效。基类带 HTTP 语义。"""
    status = 403


class PtyKindDenied(PtyDenied):
    """动作 kind 与执行路径不匹配（PTY 拿到了非交互动作）。"""
    status = 403


class PtyPolicyError(PtyDenied):
    """交互式动作试图走非交互路径，或 kind 无法判定。"""
    status = 409


class PtyCapExceeded(PtyDenied):
    """并发会话超限。"""
    status = 429


class PtyNotFound(PtyDenied):
    """会话不存在（结束/从未创建）。"""
    status = 404


class PtyOwnerMismatch(PtyDenied):
    """会话属于别的用户。"""
    status = 403


class PtyTicketError(PtyDenied):
    """票据无效 / 已用过 / 过期。"""
    status = 403


class PtySpawnError(PtyDenied):
    """forkpty / exec 环境失败（配置、路径、权限问题，属于服务端错误）。"""
    status = 500


def args_needs_shell(argv: list[str]) -> bool:
    """argv 只有脚本路径时返回 True（用于判断是否补 bash 兜底）。"""
    return len(argv) == 1 and argv[0].endswith((".sh", ".bash"))


# --------------------------------------------------------------------------- 诊断
def audit_routes(registry) -> dict:
    """只读诊断：把 registry 里的动作按路由分类，并标出可疑分类。

    返回 ``{"pty": [...], "runner": [...], "suspects": [...], "notes": [...]}``；
    每项是 ``{"project_id", "action_id", "kind", "reason"}``。``suspects`` 是
    确定的分类错误（菜单族动作走了非交互路径 / kind 无法判定），应当为空；
    ``notes`` 只是"入口脚本像交互面板，请人工确认"的软提示。
    这不改动任何 manifest，只给 Lead/测试一个可执行的核对入口。
    """
    out = {"pty": [], "runner": [], "suspects": [], "notes": []}
    for proj in registry.projects():
        for act in proj.actions():
            ex = act.exec or {}
            try:
                route = route_for(ex)
            except PtyPolicyError as e:
                out["suspects"].append({
                    "project_id": proj.id, "action_id": act.id,
                    "kind": ex.get("kind"), "reason": str(e)})
                continue
            item = {"project_id": proj.id, "action_id": act.id,
                    "kind": ex.get("kind")}
            out[route].append(item)
            kind = str(ex.get("kind") or "").strip().lower()
            # builtin 是控制中心里的 Python 实现，天然不需要 TTY，不参与判定
            if route != ROUTE_RUNNER or kind not in ("script", "argv"):
                continue
            # 硬发现：菜单族动作（不带 .batch 后缀）被登记成非交互脚本形态
            if MENU_ACTION_RE.search(act.id or "") and \
                    not (act.id or "").endswith(".batch"):
                out["suspects"].append({
                    **item, "reason": "菜单类动作却登记为非交互 kind；"
                                     "执行器没有 TTY，会读不到输入"})
            # 软提示：入口脚本像交互面板（install/server/client/all.sh），
            # 但可能已带子命令参数实现非交互，交给人确认
            elif re.search(r"/(install|uninstall|panel|server|client|all)\.sh$",
                           str(ex.get("path") or "")):
                out["notes"].append({
                    **item, "reason": "入口脚本可能进入交互面板，确认它已带批次子命令"})
    return out


class PtyManager:
    def __init__(self, db=None, max_sessions: int = 6,
                 max_seconds: float = 1800.0, idle_seconds: float = 600.0,
                 history: int = SESSION_HISTORY,
                 ticket_ttl: float = DEFAULT_TICKET_TTL,
                 on_event=None):
        self.db = db
        self.max_sessions = max(1, int(max_sessions))
        self.max_seconds = max_seconds
        self.idle_seconds = idle_seconds
        self.history = max(1, int(history))
        self.ticket_ttl = float(ticket_ttl)
        self.on_event = on_event            # 额外审计钩子（Lead 可接 hub/SSE）
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}
        self._ended: dict[str, dict] = {}
        self._ended_order: list[str] = []

    # ------------------------------------------------------------------ 审计
    def _audit(self, actor: str, sid: str, event: str, **kw) -> None:
        detail = util.redact({"session": sid, **kw})
        if self.db is not None:
            try:
                self.db.insert("audit", {
                    "ts": util.now(), "actor": actor or "system",
                    "action": f"pty.{event}", "target": sid,
                    "ip": "", "result": "ok", "detail": util.dumps(detail),
                })
            except Exception:
                pass
        if self.on_event is not None:
            try:
                self.on_event(event, {"actor": actor, "session": sid, **detail})
            except Exception:
                pass

    # ------------------------------------------------------------------ 动作解析
    @staticmethod
    def resolve_action(registry, project_id: str, action_id: str,
                       params: dict) -> tuple[object, dict]:
        """把 (project, action, params) 解析成真实动作 —— 只允许交互式动作。"""
        proj = registry.project(project_id)
        if proj is None:
            raise PtyNotFound(f"unknown project: {project_id}")
        act = proj.action(action_id)
        if act is None:
            raise PtyKindDenied(
                f"action '{action_id}' is not registered for {project_id}")
        try:
            ensure_pty_action(act.exec, where=f"{project_id}/{action_id}")
        except PtyKindDenied as e:
            raise PtyKindDenied(
                f"action '{action_id}' is '{(act.exec or {}).get('kind')}', "
                f"not an interactive action; 网页终端只运行登记过的交互菜单"
                f"（{e}）") from None
        return act, act.validate_params(params or {})

    def build_argv(self, act, params: dict, ctx: dict | None = None
                   ) -> tuple[list[str], dict]:
        """用动作自身的 exec 定义构造 argv。

        必须做占位符插值（{_scripts} / {_install_dir} / {name} …），
        否则会把字面量 `{_scripts}/hy2-panel-b.sh` 当成路径去 exec。
        插值函数与非交互执行器共用同一份，避免两套语义。
        """
        data = dict(params or {})
        for k, v in (ctx or {}).items():
            data.setdefault(k, v)
        ex = act.exec or {}
        try:
            path = interpolate(ex.get("path", ""), data)
        except ExecError as e:
            raise PtyDenied(f"exec path 插值失败: {e}") from None
        interp = ex.get("interpreter") or ""
        argv = ([interp] if interp else []) + [path]
        for a in (ex.get("args") or []):
            try:
                argv.append(interpolate(str(a), data))
            except ExecError as e:
                raise PtyDenied(f"exec 参数插值失败: {e}") from None
        env = {}
        for k, v in (ex.get("env") or {}).items():
            try:
                env[k] = interpolate(str(v), data)
            except ExecError:
                env[k] = str(v)
        # 脚本没有执行位时用 bash 兜底（git 缓存可能丢执行位）
        if args_needs_shell(argv) and not os.access(path, os.X_OK):
            argv.insert(0, "bash")
        try:
            return check_argv(argv), env
        except ExecError as e:
            raise PtyDenied(f"argv 不合法: {e}") from None

    # ------------------------------------------------------------------ 创建
    def create(self, *, actor: str, host: str, project_id: str, action_id: str,
               argv: list[str], env: dict, cwd: str | None = None,
               cols: int = 100, rows: int = 30,
               host_row: dict | None = None, exec_desc: dict | None = None,
               program_allow=None) -> str:
        """开一个真终端会话，返回 session id。

        ``exec_desc`` 给出时（manifest 的 exec 字典）会先做路由校验：
        非交互动作一律拒绝，避免 api_pty 误把 argv/script 动作接进终端。

        ``program_allow`` 透传给 ``PtySession`` 的程序白名单。默认 ``None``
        = session 层的严格白名单（解释器只跑白名单目录下的脚本）。远端主机
        的启动命令是 ``ssh -tt …``，由本方法自动放行传输包装 —— 放行点写在
        这里而不是每个调用方，避免"哪天真远端 PTY 打不开"时去改白名单。
        """

        if exec_desc is not None:
            ensure_pty_action(exec_desc, where=f"{project_id}/{action_id}")
        if not actor:
            raise PtyDenied("pty session requires an authenticated actor")

        # host_row 给出时，按 transport 决定在本地还是远端启动
        # （本机 forkpty；远程 forkpty 包住 ssh -tt，这样 Ctrl-C/窗口大小才传得过去）
        launch_argv, launch_env, launch_cwd = argv, env, cwd
        if host_row is not None:
            from ..transport import build_pty_launch
            try:
                launch_argv, launch_env, launch_cwd = build_pty_launch(
                    host_row, argv, env, cwd)
            except ExecError as e:
                raise PtyDenied(f"无法构造远端 PTY 启动命令: {e}") from None

        with self._lock:
            self._sweep_locked()
            live = self._live_count_locked()
            if live >= self.max_sessions:
                raise PtyCapExceeded(
                    f"too many concurrent terminal sessions "
                    f"({live}/{self.max_sessions})")
            sid = SESSION_PREFIX + util.new_token(9)
            entry = {
                "id": sid, "actor": actor, "host": host,
                "launch_argv": launch_argv,
                "project_id": project_id, "action_id": action_id,
                "argv": list(argv), "created_at": time.time(),
                "session": None, "closed": False,
                "ticket": "", "ticket_expires_at": 0.0,
                # 占位条目正在 fork 中；清扫线程不能把它当成失败的会话，
                # 否则并发 create 会互相清掉占位、绕过并发上限。
                "spawn_deadline": time.time() + SPAWN_TIMEOUT,
            }
            # 先占位再 fork：否则两个并发 create 会同时看到 live=cap-1 而越限
            self._sessions[sid] = entry

        launch_allow = program_allow
        if (launch_allow is None and launch_argv
                and os.path.basename(launch_argv[0]) in PTY_TRANSPORT_ALLOW):
            # 远端 PTY = 本地 forkpty 包一层 ssh -tt（由 transport 构造，不是用户输入）
            launch_allow = PTY_TRANSPORT_ALLOW
        try:
            sess = PtySession(launch_argv, env=launch_env, cwd=launch_cwd,
                              cols=cols, rows=rows,
                              max_seconds=self.max_seconds,
                              idle_seconds=self.idle_seconds,
                              program_allow=launch_allow,
                              on_audit=lambda ev, **kw: self._audit(
                                  actor, sid, ev, **kw))
        except (OSError, PtyError, ValueError) as e:
            with self._lock:
                self._sessions.pop(sid, None)
            self._audit(actor, sid, "session.spawn_failed",
                        host=host, project=project_id, action=action_id,
                        argv=argv, error=str(e))
            raise PtySpawnError(f"无法启动终端: {e}") from None

        with self._lock:
            entry["session"] = sess
            entry["spawn_deadline"] = 0.0
        self._audit(actor, sid, "session.create", pid=sess.pid, host=host,
                    project=project_id, action=action_id, argv=argv,
                    where="ssh" if launch_argv and launch_argv[0] == "ssh" else "local")
        return sid

    # ------------------------------------------------------------------ 访问
    def get(self, sid: str, actor: str | None = None) -> dict:
        with self._lock:
            entry = self._sessions.get(sid)
        if entry is None:
            raise PtyNotFound("session not found (already ended?)")
        if actor is not None and entry["actor"] != actor:
            raise PtyOwnerMismatch("session belongs to another user")
        return entry

    def list_for(self, actor: str) -> list[dict]:
        with self._lock:
            items = list(self._sessions.values())
        out = []
        for e in items:
            if e["actor"] != actor:
                continue
            meta = self._session_meta(e)
            out.append({
                "id": e["id"], "host": e["host"], "project_id": e["project_id"],
                "action_id": e["action_id"], "created_at": e["created_at"],
                "running": meta["running"], "exit_code": meta["exit_code"],
                "signal": meta["signal"], "reason": meta["reason"],
                "pid": meta["pid"], "cols": meta["cols"], "rows": meta["rows"],
            })
        return out

    # ------------------------------------------------------------------ 票据
    def issue_ticket(self, sid: str, actor: str | None = None,
                     ttl: float | None = None) -> str:
        """签发一次性 WS 票据（同一会话同时只有一个有效票据）。"""
        entry = self.get(sid, actor)
        token = secrets.token_urlsafe(24)
        with self._lock:
            entry["ticket"] = token
            entry["ticket_expires_at"] = time.time() + float(
                self.ticket_ttl if ttl is None else ttl)
        self._audit(entry["actor"], sid, "ticket.issue")
        return token

    def consume_ticket(self, sid: str, ticket: str,
                       actor: str | None = None) -> dict:
        """消费票据：无论比对成功与否都立即作废（防重放/爆破）。"""
        entry = self.get(sid, actor)
        with self._lock:
            token = entry.get("ticket") or ""
            expires_at = float(entry.get("ticket_expires_at") or 0.0)
            entry["ticket"] = ""
            entry["ticket_expires_at"] = 0.0
        if not token or not ticket or not secrets.compare_digest(
                str(token), str(ticket)):
            raise PtyTicketError("invalid or already used session ticket")
        if time.time() > expires_at:
            raise PtyTicketError("session ticket expired")
        with self._lock:
            entry["ticket_consumed"] = True
            entry["ticket_consumed_at"] = time.time()
        self._audit(entry["actor"], sid, "ticket.consume")
        return entry

    # ------------------------------------------------------------------ 关闭
    def close(self, sid: str, actor: str | None = None, sig=None) -> dict:
        entry = self.get(sid, actor)
        if sig is not None and entry.get("session") is not None:
            try:
                entry["session"].kill(sig)
            except Exception:
                pass
        return self._shutdown(entry, reason="closed")

    def reap(self, sid: str) -> dict:
        """无归属校验的内部收尾（WS 泵读到 EOF 后调用）。"""
        with self._lock:
            entry = self._sessions.get(sid)
        if entry is None:
            return {"id": sid, "exit_code": None, "signal": None,
                    "reason": "already_closed"}
        return self._shutdown(entry, reason="eof")

    def close_all_for(self, actor: str, reason: str = "session revoked") -> list[str]:
        """撤销某个用户的**全部**终端会话，返回被关闭的 session id。

        为什么需要它：终端进程不依赖浏览器会话存活。登出 / 撤销全部会话 /
        改密之后，如果终端还活着，那个 root 权限的 PTY 就一直挂在内存里（最长
        PTY_MAX 8 小时），谁能拿到 ticket 谁就还能接管。安全审计把「登出 =
        真的退出」作为硬要求，所以这三条路径都必须顺手杀掉自己的终端。
        """
        with self._lock:
            sids = [sid for sid, e in self._sessions.items() if e.get("actor") == actor]
        closed: list[str] = []
        for sid in sids:
            try:
                self._shutdown(self.get(sid), reason=reason)
                closed.append(sid)
            except Exception:  # noqa: BLE001 - 单个会话收尾失败不能阻断其它
                continue
        return closed

    def _shutdown(self, entry: dict, reason: str) -> dict:
        sid = entry["id"]
        with self._lock:
            if entry.get("closed"):
                meta = self._session_meta(entry)
                return {"id": sid, "exit_code": meta.get("exit_code"),
                        "signal": meta.get("signal"), "reason": meta.get("reason"),
                        "running": meta.get("running"), "meta": meta}
        sess = entry.get("session")
        if sess is not None:
            if sess.exit_code is None:
                sess.exit_reason = sess.exit_reason or reason
            try:
                sess.close()
            except Exception:
                pass
        meta = self._session_meta(entry)
        with self._lock:
            entry["closed"] = True
            entry["ticket"] = ""
            entry["ticket_expires_at"] = 0.0
            self._sessions.pop(sid, None)
            self._remember_locked(entry, meta)
        self._audit(entry["actor"], sid, "session.close",
                    exit_code=meta["exit_code"], signal=meta["signal"],
                    reason=meta["reason"], host=entry["host"],
                    project=entry["project_id"], action=entry["action_id"])
        return {"id": sid, "exit_code": meta["exit_code"],
                "signal": meta["signal"], "reason": meta["reason"],
                "running": meta["running"], "meta": meta}

    # ------------------------------------------------------------------ 清扫
    def sweep(self) -> list[str]:
        """清理已结束 / 超时 / 占位失败的会话，返回被清理的 id。"""
        with self._lock:
            return self._sweep_locked()

    def _sweep_locked(self) -> list[str]:
        now = time.time()
        killed: list[str] = []
        with self._lock:
            items = list(self._sessions.items())
        for sid, entry in items:
            sess = entry.get("session")
            reason = None
            if sess is None:
                # 正常 fork 只需毫秒级；超过 SPAWN_TIMEOUT 还没填上 session
                # 说明创建线程异常退出，占位必须清掉（否则名额泄漏）。
                if now >= float(entry.get("spawn_deadline") or 0):
                    reason = "spawn_failed"
            elif sess.exit_code is not None:
                # 子进程刚退出时先别抢收：收尾线程还要把最后几 KB 写回浏览器
                ended = sess.ended_at or now
                if now - ended > SWEEP_GRACE:
                    reason = sess.exit_reason or "exit"
            else:
                limit = sess.limits_exceeded()
                if limit:
                    reason = f"limit:{limit}"
            if reason is None:
                # 票据过期但 WS 从未连上：会话是"开了没人用"的孤儿。
                # 必须回收 —— 否则远端脚本（如 hy2 面板）会一直持有自己的锁，
                # 后续所有会话都撞「另一个面板正在运行」。
                if entry.get("ticket") and entry.get("ticket_expires_at") \
                        and now > float(entry["ticket_expires_at"]):
                    entry["ticket"] = ""
                    entry["ticket_expires_at"] = 0.0
                    if not entry.get("ticket_consumed"):
                        reason = "abandoned"     # 从未连过 WS
                if reason is None:
                    continue
            try:
                self._shutdown(entry, reason=reason)
            except Exception:
                pass
            killed.append(sid)
        return killed

    def _live_count_locked(self) -> int:
        n = 0
        for e in self._sessions.values():
            sess = e.get("session")
            if sess is None or sess.exit_code is None:
                n += 1
        return n

    # ------------------------------------------------------------------ 断线重连
    def reconnect_hint(self, sid: str, actor: str | None = None) -> dict:
        """会话元数据：还能不能连回去 / 退出码 / 退出原因。

        浏览器刷新或 WS 掉线后，UI 用这个决定是"重连"还是显示"已结束 + 原因"。
        """
        with self._lock:
            entry = self._sessions.get(sid)
            hist = self._ended.get(sid)
        if entry is not None:
            if actor is not None and entry["actor"] != actor:
                raise PtyOwnerMismatch("session belongs to another user")
            meta = self._session_meta(entry)
            return {
                "session": sid, "state": "running" if meta["running"] else "ended",
                "reconnectable": meta["running"],
                "host": entry["host"], "project_id": entry["project_id"],
                "action_id": entry["action_id"], "created_at": entry["created_at"],
                **meta,
            }
        if hist is not None:
            if actor is not None and hist["actor"] != actor:
                raise PtyOwnerMismatch("session belongs to another user")
            return {"session": sid, "state": "gone", "reconnectable": False, **hist}
        raise PtyNotFound("session not found (never created or already forgotten)")

    # 兼容别名：语义就是"这个会话结束了吗、为什么结束"
    def ended(self, sid: str, actor: str | None = None) -> dict:
        return self.reconnect_hint(sid, actor)

    def _session_meta(self, entry: dict) -> dict:
        sess = entry.get("session")
        if sess is None:
            base = {"pid": 0, "cols": 0, "rows": 0, "running": False,
                    "exit_code": None, "signal": None, "reason": "spawn_failed",
                    "started_at": entry["created_at"], "last_activity": entry["created_at"],
                    "ended_at": None, "argv": entry.get("argv") or [],
                    "fd_open": False, "resize_applied": 0}
            return base
        try:
            meta = sess.meta()
        except Exception:
            meta = {"pid": sess.pid, "running": sess.exit_code is None,
                    "exit_code": sess.exit_code, "signal": sess.exit_signal,
                    "reason": sess.exit_reason}
        return meta

    def _remember_locked(self, entry: dict, meta: dict) -> None:
        sid = entry["id"]
        self._ended[sid] = {
            "host": entry["host"], "actor": entry["actor"],
            "project_id": entry["project_id"], "action_id": entry["action_id"],
            "created_at": entry["created_at"], "ended_at": meta.get("ended_at"),
            "exit_code": meta.get("exit_code"), "signal": meta.get("signal"),
            "reason": meta.get("reason"), "cols": meta.get("cols"),
            "rows": meta.get("rows"), "pid": meta.get("pid"),
        }
        self._ended_order.append(sid)
        while len(self._ended_order) > self.history:
            old = self._ended_order.pop(0)
            self._ended.pop(old, None)
