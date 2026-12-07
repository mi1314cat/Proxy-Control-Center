"""PTY 会话：forkpty + 控制终端 + winsize + 精确退出状态。

设计意图（先说清楚，免得白名单被当成"沙箱"）：PTY 是用来**跑内核自带的
菜单脚本**的 —— ``bash /var/lib/proxy-control-center/projects/<内核>/xxx-panel.sh``。
它**不是**"给登录用户一个受限 shell"，也**不是**"能拦住内核脚本开后门"的沙箱：
如果内核菜单脚本自己 ``exec bash`` 或调用 ``source <(curl …)``，那是内核脚本的
能力，不是白名单失效。白名单只负责一件事：**不能从上层 API 直接塞一个
``rm -rf /`` 进来**。

这一层只做「真终端」，不判断动作是否允许（那是 manager 的事），但保留三道
兜底护栏：

  * 程序白名单（``program_allow``）：默认**只允许**两类启动方式：
      1. 直接执行脚本（``argv[0]`` 以 ``.sh``/``.bash`` 结尾）；
      2. 解释器（``bash``/``sh``/``dash``/``zsh``/``ksh``）执行一个**存在的
         绝对路径脚本**，且该脚本位于 ``pty_script_roots()`` 白名单目录下。
    「用一个参数就能跑任意命令」的包装器（``env`` / ``python`` / ``xargs`` /
    ``timeout`` / ``sudo`` …）**一律拒绝**，即使调用方把它们写进
    ``program_allow`` 也一样 —— 老实现只比 ``argv[0]`` 的 basename，于是
    ``["env", "rm", "-rf", "/"]`` 与 ``["bash", "-c", "..."]`` 都算"合法"，
    白名单形同虚设（情报报告 D2 的"声明与实现偏差"）。
  * ``ssh`` **不在默认白名单里**：它是远端 PTY 的传输包装，只由
    ``transport.build_pty_launch()`` 生成（固定 ``-tt`` + 一条远端命令），
    由 manager 显式放行（``PTY_TRANSPORT_ALLOW``）。
  * ``guard`` 回调：上层（manager）可以注入额外校验，在 fork 之前调用。
  * 显式 ``program_allow=False`` 关闭白名单：只给**测试/特权限定场景**用，
    生产路径永远不要传它。

**子进程保持 root**（``forkpty`` 之后直接 ``execvpe``，没有 setuid/setgid）：
内核操作（写 ``/etc``、调 systemd、改 ``/etc/hysteria``）要求 root，降权会让
产品的核心功能失效。代价是「PTY 层任何一处越权 = root」，所以
  * 每一处 ``forkpty`` 都写 ``pty.spawn`` 审计，且**显式记录以 root 运行**
    （``uid``/``euid``/``is_root`` 字段）；
  * 启动方式被上面两道白名单收窄；
  * 文档落点见 ``docs/26-security-hardening.md``（§PTY 以 root 运行）与
    ``docs/05-known-issues.md`` §2.3「执行器需要 root」。

几条容易踩的终端语义，这里逐条落实：

  * 子进程是 ``setsid()`` 后的会话首进程，控制终端就是这个 pty —— 所以
    ^C/^Z/^\\ 的作业控制、``TIOCSWINSZ`` 触发的 SIGWINCH 都是内核行为。
  * 父进程读循环必须把 ``EIO`` 当成「从端已关闭」的正常 EOF（Linux 上
    slave 端最后一个 fd 关闭后读 master 就是 EIO），不能当异常抛出。
  * 退出状态同时保留 ``exit_code``（被信号杀死时为 128+N）与 ``exit_signal``
    （N），并记录退出原因，供断线重连提示使用。
  * 子进程 exec 前必须把信号处置恢复默认：systemd / 后台 shell 留下的
    ``SIG_IGN`` 会跨 ``execve`` 存活，导致 bash 永远收不到 ^C，也收不到
    SIGWINCH（窗口大小变了却重绘不了）。``subprocess`` 只恢复
    SIGPIPE/SIGXFZ/SIGXFSZ，PTY 实现必须自己补全，包括 SIGWINCH。
  * fd 关闭必须幂等且与写线程互斥：否则 ``os.close`` 之后 fd 号可能被别的
    线程复用，一次迟到的 ``os.write`` 会写到别人的 fd 上。
"""
from __future__ import annotations

import errno
import fcntl
import os
import select
import signal
import struct
import termios
import threading
import time

# 同一尺寸的重复 resize 直接丢弃；不同尺寸在 50ms 内合并成一次 ioctl，
# 避免浏览器每像素一次 resize 打出 TIOCSWINSZ/SIGWINCH 风暴。
RESIZE_MIN_INTERVAL = 0.05

#: 允许的解释器（``argv[0]`` 的 basename）。它们必须配一个白名单目录下的
#: 真实脚本路径（``argv[1]``），不能配 ``-c``/``-s``/``--version`` 这类开关。
INTERPRETERS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})

#: 「一个参数就能执行任意命令」的包装器：**永远拒绝**，即使调用方显式
#: 把它们写进 program_allow。老白名单里有 env/python，等于开了一扇任意
#: 命令的门（``["env", "rm", "-rf", "/"]`` 只比 argv[0] 也能过）。
WRAPPER_DENY = frozenset({
    "env", "python", "python2", "python3", "perl", "ruby", "node", "nodejs",
    "php", "lua", "xargs", "nice", "ionice", "stdbuf", "timeout", "nohup",
    "setsid", "sudo", "su", "doas", "busybox", "flock", "chroot", "unshare",
    "nsenter", "systemd-run", "script", "expect", "sshpass", "watch", "parallel",
})

#: 远端 PTY 的传输包装：只由 transport.build_pty_launch 生成，manager 显式放行。
PTY_TRANSPORT_ALLOW = frozenset({"ssh"})

#: 默认白名单 = 解释器。``ssh`` 不在默认集合里（见上）。
DEFAULT_PROGRAM_ALLOW = INTERPRETERS

SCRIPT_SUFFIXES = (".sh", ".bash")

#: 解释器可执行脚本的默认根目录（``PCC_PTY_SCRIPT_ROOTS`` 可覆盖/追加）。
DEFAULT_SCRIPT_ROOTS = (
    "/root/catmi",
    "/opt/proxy-control-center",
    "/var/lib/proxy-control-center/projects",
)


def script_roots() -> tuple[str, ...]:
    """解释器允许执行的脚本根目录（去重、绝对路径优先）。

    除配置里的 ``PCC_PTY_SCRIPT_ROOTS`` 外，**总是**包含
    ``PCC_LOCAL_SCRIPTS_BASE``（原项目源码目录）与 ``PCC_ROOT``，否则
    运维用非默认目录装内核时，合法菜单会被自己的白名单挡住。
    """
    raw = ""
    extra: list[str] = []
    try:
        from ..config import CONFIG
        raw = getattr(CONFIG, "pty_script_roots", "") or ""
        for attr in ("local_scripts_base", "install_root"):
            value = (getattr(CONFIG, attr, "") or "").strip()
            if value:
                extra.append(value)
    except Exception:  # noqa: BLE001 —— 配置不可读时只用默认值，宁可少放行
        raw = ""
    roots: list[str] = []
    for part in str(raw).replace(",", ":").split(":"):
        part = part.strip()
        if part:
            roots.append(part)
    roots.extend(extra)
    roots.extend(DEFAULT_SCRIPT_ROOTS)
    out: list[str] = []
    for r in roots:
        r = os.path.abspath(os.path.expanduser(r)).rstrip("/") or "/"
        if r not in out:
            out.append(r)
    return tuple(out)


def _within(path: str, roots: tuple[str, ...]) -> bool:
    """``path`` 是否落在某个根目录内（按路径分量比较，不做字符串前缀）。"""
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root).rstrip("/") or "/"
        if real == base or real.startswith(base + "/"):
            return True
    return False


class PtyError(Exception):
    """PTY 启动/使用失败（不是子进程自身的非零退出码）。"""


def _child_reset_signals() -> None:
    """Undo inherited dispositions/mask before exec.

    A service manager (or a non-interactive shell starting us with ``&``) may
    leave SIGINT/SIGQUIT as SIG_IGN.  Ignored dispositions survive execve, so
    bash would then ignore ^C forever and ``trap ... INT`` cannot even override
    it.  SIGWINCH matters just as much: if it is inherited as SIG_IGN the shell
    never learns that the window was resized.  Python's subprocess only
    restores SIGPIPE/SIGXFZ/SIGXFSZ, so a PTY implementation has to do this
    explicitly.
    """
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN,
                signal.SIGTTOU, signal.SIGHUP, signal.SIGTERM, signal.SIGCHLD,
                signal.SIGPIPE, signal.SIGXFSZ, signal.SIGWINCH):
        try:
            signal.signal(sig, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
    except (AttributeError, OSError):
        pass


def check_program(argv: list[str], program_allow=None,
                  script_roots_: tuple[str, ...] | None = None) -> None:
    """fork 之前的最小护栏：控制字符 + 程序白名单（可单测，不 fork）。

    ``program_allow``：
      * ``None`` → 默认白名单（``INTERPRETERS``）；
      * ``False`` → 显式关闭白名单（**仅测试/特权限定场景**）；
      * 集合 → 额外允许的程序名（例如 manager 给远端 PTY 传
        ``PTY_TRANSPORT_ALLOW``）；``WRAPPER_DENY`` 里的名字即使在这里也不会生效。

    规则（任一不满足就 ``PtyError``）：
      1. ``argv[0]`` 的 basename 在 ``WRAPPER_DENY`` → 拒绝（无例外）；
      2. 以 ``.sh``/``.bash`` 结尾 → 放行（内核脚本就是这样直接 exec 的）；
      3. 在 ``INTERPRETERS`` 且在白名单内 → ``argv[1]`` 必须是**存在的绝对
         路径文件**且位于 ``script_roots()`` 内；``-c``/``-s``/``--rcfile``
         这类开关一律不合格（这正是 ``["bash","-c","…"]`` 被拒的原因）；
      4. 在 ``PTY_TRANSPORT_ALLOW`` 且在白名单内 → 必须是
         ``ssh -tt <host> <一条远端命令>`` 的形态（``-tt`` 是远端正
         终端的硬要求，也说明这条 argv 是 transport 造的，不是用户输入）；
      5. 其余 → 拒绝。
    """
    if not argv:
        raise PtyError("empty argv")
    for a in argv:
        if not isinstance(a, str):
            raise PtyError(f"argv item is not a string: {a!r}")
        if "\x00" in a or "\n" in a or "\r" in a:
            raise PtyError("argv item contains a control character")
    if program_allow is False:
        return
    allow = set(DEFAULT_PROGRAM_ALLOW if program_allow is None else program_allow)
    program = argv[0]
    base = os.path.basename(program)
    if base in WRAPPER_DENY:
        raise PtyError(
            f"{base!r} is a command wrapper (it can execute arbitrary commands); "
            f"a pty session only starts kernel scripts")
    if base.endswith(SCRIPT_SUFFIXES):
        return
    if base in INTERPRETERS and base in allow:
        if len(argv) < 2:
            raise PtyError(
                f"{base!r} must be given a script path under "
                f"{', '.join(script_roots() or DEFAULT_SCRIPT_ROOTS)}; "
                f"an interactive/arbitrary-command interpreter is not allowed")
        script = argv[1]
        if not os.path.isabs(script):
            raise PtyError(
                f"{base!r} must run an absolute script path, got {script!r} "
                f"('-c'/'-s'/options are not allowed in a pty session)")
        if not os.path.isfile(script):
            raise PtyError(f"script not found: {script!r}")
        roots = script_roots_ if script_roots_ is not None else script_roots()
        if not _within(script, roots):
            raise PtyError(
                f"script {script!r} is outside the allowed script roots "
                f"({', '.join(roots)})")
        return
    if base in PTY_TRANSPORT_ALLOW and base in allow:
        if "-tt" not in argv:
            raise PtyError(
                f"{base!r} is only allowed as the pty transport wrapper "
                f"(ssh -tt …); direct {base!r} usage is rejected")
        return
    raise PtyError(
        f"program not allowed in a pty session: {base!r} "
        f"(allowed: {', '.join(sorted(allow))}, or *.sh/*.bash)")


def _default_guard(argv: list[str], program_allow,
                   script_roots_: tuple[str, ...] | None = None) -> None:
    check_program(argv, program_allow, script_roots_)


class PtySession:
    """A real terminal: the child is a session leader whose controlling tty is the pty.

    ``os.forkpty()`` calls forkpty(3), i.e. openpty + fork + login_tty (setsid +
    TIOCSCTTY + dup2).  That is what makes ^C/^Z/^\\ job control and TIOCSWINSZ
    behave like a real terminal instead of a byte pipe.
    """

    def __init__(self, argv, *, env=None, cwd=None, cols=100, rows=30,
                 max_seconds=600.0, idle_seconds=120.0, on_audit=None,
                 program_allow=None, guard=None):
        self.argv = list(argv)
        check_program(self.argv, program_allow)   # 白名单：在 fork 之前拒绝
        if guard is not None:
            guard(self.argv)
        self.cols, self.rows = max(2, int(cols)), max(1, int(rows))
        self.max_seconds = float(max_seconds)
        self.idle_seconds = float(idle_seconds)
        self.on_audit = on_audit or (lambda event, **kw: None)
        self.program_allow = program_allow
        # forkpty 之后**不降权**：子进程继承服务进程的 uid（生产上 = root）。
        # 这里在父进程里先取一份，用于 pty.spawn 审计（子进程里不能再安全地
        # 做 getuid 之外的分配，所以提前算好）。
        self.child_uid = os.getuid()
        self.child_euid = os.geteuid()
        self.child_is_root = self.child_euid == 0
        self.started_at = time.time()
        self.last_activity = self.started_at
        self.pid = 0
        self.master = -1
        self.exit_code = None
        self.exit_signal = None
        self.exit_status_raw = None
        self.exit_reason = None          # exit | signal | limit:* | closed | read_error
        self.ended_at = None
        self._io_lock = threading.RLock()      # 保护 master fd（write/resize/close）
        self._close_lock = threading.Lock()    # 保护 close 的幂等
        self._resize_lock = threading.RLock()  # 保护 pending resize 状态（可重入）
        self._resize_worker = None
        self._pending_size: tuple[int, int] | None = None
        self._resize_inflight: tuple[int, int] | None = None
        self._last_resize_at = 0.0
        self._resize_applied = 0
        self._pumping = False
        self._reaped = False
        self._closed = False
        self._spawn(env, cwd)

    # ------------------------------------------------------------------ spawn
    def _spawn(self, env, cwd) -> None:
        try:
            pid, master = os.forkpty()
        except OSError as e:
            raise PtyError(f"forkpty failed: {e}") from e
        if pid == 0:  # child: only async-signal-safe-ish work, then exec
            try:
                _child_reset_signals()
                fcntl.ioctl(0, termios.TIOCSWINSZ,
                            struct.pack("HHHH", self.rows, self.cols, 0, 0))
                if cwd:
                    os.chdir(cwd)
                child_env = dict(os.environ)
                child_env.update(env or {})
                os.execvpe(self.argv[0], self.argv, child_env)
            except BaseException as e:  # noqa: BLE001
                try:
                    os.write(2, f"pcc-pty: exec failed: {e}\r\n".encode())
                finally:
                    os._exit(127)
        self.pid, self.master = pid, master
        fl = fcntl.fcntl(self.master, fcntl.F_GETFL)
        fcntl.fcntl(self.master, fcntl.F_SETFL, fl | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(self.master)
            flags = dict(isig=bool(attrs[3] & termios.ISIG),
                         icanon=bool(attrs[3] & termios.ICANON),
                         echo=bool(attrs[3] & termios.ECHO),
                         icrnl=bool(attrs[0] & termios.ICRNL),
                         opost=bool(attrs[1] & termios.OPOST))
        except OSError as e:
            flags = f"ERR:{e}"
        # 子进程**保持 root**：内核操作要写 /etc、调 systemd，降权会让产品失效。
        # 这个事实必须进审计（谁在什么时候以什么身份跑了什么脚本），
        # 而不是只写在文档里 —— 出事时审计行是唯一能复盘的东西。
        self._audit("pty.spawn", pid=pid, argv=self.argv, cols=self.cols,
                    rows=self.rows, cwd=cwd, term=flags,
                    uid=self.child_uid, euid=self.child_euid,
                    is_root=self.child_is_root)

    def _audit(self, event: str, **kw) -> None:
        """审计回调绝不能让业务代码崩（db 满/关闭时静默丢弃）。"""
        try:
            self.on_audit(event, **kw)
        except Exception:
            pass

    # ------------------------------------------------------------------ io
    @property
    def running(self) -> bool:
        return self.exit_code is None

    def write(self, data: bytes) -> int:
        if not data or self._closed:
            return 0
        with self._io_lock:
            fd = self.master
            if fd < 0 or self.exit_code is not None:
                return 0
            try:
                n = os.write(fd, data)
            except OSError as e:
                # EIO：子进程已退出；EPIPE/EBADF：fd 已收。都不该炸掉调用方。
                if e.errno in (errno.EIO, errno.EBADF, errno.EPIPE):
                    return 0
                raise
        self.last_activity = time.time()
        return n

    # ------------------------------------------------------------------ resize
    def resize(self, cols: int, rows: int) -> None:
        """请求改变窗口大小；短时间内的多次请求会合并成一次 ioctl。

        合并策略：同尺寸直接丢弃；距上次 ioctl 已超过 50ms 就立刻执行，
        否则记下「最新尺寸」并交给后台 worker 在窗口结束后补一次。
        这样浏览器每个像素都发 resize 时，内核/子进程最多每 50ms 收一个
        SIGWINCH，不会出现风暴；而单次 resize（最常见）仍然是同步生效的。
        """
        cols = max(2, min(int(cols), 500))
        rows = max(1, min(int(rows), 300))
        with self._resize_lock:
            if self._closed or self.exit_code is not None:
                return
            if (cols, rows) == (self.cols, self.rows) and self._pending_size is None:
                return                      # 幂等：不产生多余的 TIOCSWINSZ
            self._pending_size = (cols, rows)
            now = time.time()
            if now - self._last_resize_at >= RESIZE_MIN_INTERVAL:
                pending, self._pending_size = self._pending_size, None
                self._apply_resize(*pending)
                self._last_resize_at = now
            self._ensure_resize_worker()

    def _ensure_resize_worker(self) -> None:
        with self._resize_lock:
            if self._resize_worker is not None and self._resize_worker.is_alive():
                return
            th = threading.Thread(target=self._resize_loop,
                                  name=f"pty-resize-{self.pid}", daemon=True)
            self._resize_worker = th
            th.start()

    def _resize_loop(self) -> None:
        while True:
            time.sleep(RESIZE_MIN_INTERVAL)
            with self._resize_lock:
                if self._closed or self.exit_code is not None:
                    self._pending_size = None
                    self._resize_inflight = None
                    return
                pending = self._pending_size
                self._pending_size = None
                self._resize_inflight = pending
            if pending is None:
                self._resize_inflight = None
                return
            if pending != (self.cols, self.rows):
                self._apply_resize(*pending)
                self._last_resize_at = time.time()
            with self._resize_lock:
                self._resize_inflight = None

    def _apply_resize(self, cols: int, rows: int) -> None:
        """真正下发 TIOCSWINSZ（调用方持有 _resize_lock 或 _io_lock）。"""
        with self._io_lock:
            fd = self.master
            if fd < 0 or self._closed:
                return
            try:
                fcntl.ioctl(fd, termios.TIOCSWINSZ,
                            struct.pack("HHHH", rows, cols, 0, 0))
            except OSError as e:
                # 子进程刚退出时 ioctl 可能 EIO/ENOTTY；resize 不是致命错误。
                self._audit("pty.resize.error", pid=self.pid, errno=e.errno)
                return
        self.cols, self.rows = cols, rows
        self._resize_applied += 1
        self._audit("pty.resize", pid=self.pid, cols=cols, rows=rows)

    def flush_resize(self, timeout: float = 1.0) -> tuple[int, int]:
        """等待被合并的 resize 落地（WS 握手前对一下尺寸时用）。"""
        end = time.time() + max(0.0, float(timeout))
        while time.time() < end:
            with self._resize_lock:
                if self._pending_size is None and self._resize_inflight is None:
                    break
            time.sleep(0.01)
        return self.cols, self.rows

    @property
    def resize_count(self) -> int:
        """真正下发过多少次 TIOCSWINSZ（测试用来证明没有 SIGWINCH 风暴）。"""
        return self._resize_applied

    # ------------------------------------------------------------------ read loop
    def pump(self, on_bytes) -> None:
        """读 master 直到 EOF，然后回收子进程并记录退出状态。

        调用方（WS 线程）应当在自己的线程里跑它；同一会话只允许一个 pump。
        """
        if self._pumping:
            raise PtyError("pump() already running for this session")
        self._pumping = True
        try:
            while True:
                if self._closed and self.master < 0:
                    break
                limit = self.limits_exceeded()
                if limit:
                    self.exit_reason = f"limit:{limit}"
                    self._audit("pty.limit", pid=self.pid, reason=limit)
                    self.kill(signal.SIGTERM)
                    self._wait_exit(1.0)
                    if self.exit_code is None:
                        self.kill(signal.SIGKILL)
                    break
                try:
                    r, _, _ = select.select([self.master], [], [], 0.2)
                except (OSError, ValueError):
                    # fd 被 close 掉（ValueError）或内核报错：结束读循环。
                    break
                if not r:
                    continue
                try:
                    chunk = os.read(self.master, 65536)
                except OSError as e:
                    if e.errno == errno.EINTR or e.errno == errno.EAGAIN:
                        continue
                    # EIO = slave 端已全部关闭，是正常 EOF，不是错误。
                    if e.errno == errno.EIO or e.errno == errno.EBADF:
                        break
                    self.exit_reason = self.exit_reason or "read_error"
                    self._audit("pty.read_error", pid=self.pid, errno=e.errno)
                    break
                if not chunk:
                    break
                self.last_activity = time.time()
                on_bytes(chunk)
        finally:
            self._pumping = False
            self._reap()

    # ------------------------------------------------------------------ exit
    def _wait_exit(self, timeout: float) -> bool:
        end = time.time() + max(0.0, timeout)
        while time.time() < end:
            self._reap(timeout=0.0)
            if self.exit_code is not None or self._reaped:
                return True
            time.sleep(0.02)
        return self.exit_code is not None

    def wait_for_exit(self, timeout: float = 3.0) -> bool:
        """阻塞等待子进程结束并回收；返回是否已拿到退出状态。"""
        return self._wait_exit(timeout)

    def _reap(self, timeout: float = 3.0) -> None:
        """回收子进程（幂等）。被信号杀掉时 exit_code=128+N 且记录 signal=N。"""
        if self._reaped or self.pid <= 0:
            return
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self._reaped = True       # 别人（SIGCHLD handler）已回收
                return
            except OSError:
                self._reaped = True
                return
            if pid == self.pid:
                self._reaped = True
                self.exit_status_raw = status
                code = os.waitstatus_to_exitcode(status)  # -N == killed by signal N
                if code < 0:
                    self.exit_signal = -code
                    self.exit_code = 128 + self.exit_signal
                else:
                    self.exit_code = code
                    self.exit_signal = None
                self.ended_at = time.time()
                if self.exit_reason is None:
                    self.exit_reason = "signal" if self.exit_signal else "exit"
                self._audit("pty.exit", pid=self.pid, exit_code=self.exit_code,
                            signal=self.exit_signal, reason=self.exit_reason,
                            raw_status=status)
                return
            if time.time() >= deadline:
                return
            time.sleep(0.02)

    def limits_exceeded(self) -> str | None:
        if self.exit_code is not None:
            return None
        now = time.time()
        if now - self.started_at > self.max_seconds:
            return "max_seconds"
        if now - self.last_activity > self.idle_seconds:
            return "idle"
        return None

    def kill(self, sig=signal.SIGTERM) -> None:
        if self.exit_code is not None or self.pid <= 0:
            return
        try:
            os.killpg(self.pid, sig)
        except OSError:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def close(self) -> None:
        """杀掉未结束的子进程、回收（绝不留僵尸）、幂等关闭 master fd。"""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if self.exit_code is None:
                self.exit_reason = self.exit_reason or "closed"
                self.kill(signal.SIGHUP)
                self._wait_exit(0.3)
                if self.exit_code is None:
                    self.kill(signal.SIGKILL)
                    self._wait_exit(2.0)
                # SIGKILL 之后还拿不到状态属于异常；再兜一次阻塞回收，
                # 宁可多等 1s 也不能把僵尸留给 init。
                if self.exit_code is None:
                    self._reap(timeout=1.0)
            with self._io_lock:
                fd, self.master = self.master, -1
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    # ------------------------------------------------------------------ meta
    def meta(self) -> dict:
        """会话元数据（断线重连提示 / 审计用）。"""
        return {
            "pid": self.pid,
            "argv": list(self.argv),
            "cols": self.cols, "rows": self.rows,
            "running": self.exit_code is None,
            "exit_code": self.exit_code,
            "signal": self.exit_signal,
            "raw_status": self.exit_status_raw,
            "reason": self.exit_reason,
            "started_at": self.started_at,
            "last_activity": self.last_activity,
            "ended_at": self.ended_at,
            "fd_open": self.master >= 0,
            "resize_applied": self._resize_applied,
        }
