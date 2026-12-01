"""PTY session: forkpty + controlling terminal + winsize + exact exit status."""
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


class PtyError(Exception):
    pass


def _child_reset_signals() -> None:
    """Undo inherited dispositions/mask before exec.

    A service manager (or a non-interactive shell starting us with ``&``) may
    leave SIGINT/SIGQUIT as SIG_IGN.  Ignored dispositions survive execve, so
    bash would then ignore ^C forever and ``trap ... INT`` cannot even override
    it.  Python's subprocess only restores SIGPIPE/SIGXFZ/SIGXFSZ, so a PTY
    implementation has to do this explicitly.
    """
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN,
                signal.SIGTTOU, signal.SIGHUP, signal.SIGTERM, signal.SIGCHLD,
                signal.SIGPIPE, signal.SIGXFSZ):
        try:
            signal.signal(sig, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
    except (AttributeError, OSError):
        pass


class PtySession:
    """A real terminal: the child is a session leader whose controlling tty is the pty.

    ``os.forkpty()`` calls forkpty(3), i.e. openpty + fork + login_tty (setsid +
    TIOCSCTTY + dup2).  That is what makes ^C/^Z/^\\ job control and TIOCSWINSZ
    behave like a real terminal instead of a byte pipe.
    """

    def __init__(self, argv, *, env=None, cwd=None, cols=100, rows=30,
                 max_seconds=600.0, idle_seconds=120.0, on_audit=None):
        if not argv:
            raise PtyError("empty argv")
        self.argv = list(argv)
        self.cols, self.rows = max(2, int(cols)), max(1, int(rows))
        self.max_seconds = float(max_seconds)
        self.idle_seconds = float(idle_seconds)
        self.on_audit = on_audit or (lambda event, **kw: None)
        self.started_at = time.time()
        self.last_activity = self.started_at
        self.pid = 0
        self.master = -1
        self.exit_code = None
        self.exit_signal = None
        self._wlock = threading.Lock()
        self._closed = False
        self._spawn(env, cwd)

    # ------------------------------------------------------------------ spawn
    def _spawn(self, env, cwd) -> None:
        pid, master = os.forkpty()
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
        import termios as _t
        try:
            attrs = _t.tcgetattr(self.master)
            flags = dict(isig=bool(attrs[3] & _t.ISIG), icanon=bool(attrs[3] & _t.ICANON),
                         echo=bool(attrs[3] & _t.ECHO), icrnl=bool(attrs[0] & _t.ICRNL),
                         opost=bool(attrs[1] & _t.OPOST))
        except OSError as e:
            flags = f"ERR:{e}"
        self.on_audit("pty.spawn", pid=pid, argv=self.argv, cols=self.cols,
                      rows=self.rows, cwd=cwd, term=flags)

    # ------------------------------------------------------------------ io
    def write(self, data: bytes) -> int:
        if not data or self._closed or self.exit_code is not None:
            return 0
        with self._wlock:
            try:
                n = os.write(self.master, data)
            except OSError as e:
                if e.errno in (errno.EIO, errno.EBADF):
                    return 0
                raise
        self.last_activity = time.time()
        return n

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(2, min(int(cols), 500)), max(1, min(int(rows), 300))
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        fcntl.ioctl(self.master, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))
        # TIOCSWINSZ makes the kernel send SIGWINCH to the foreground pgrp.
        self.on_audit("pty.resize", pid=self.pid, cols=cols, rows=rows)

    def pump(self, on_bytes) -> None:
        """Read master until EOF, then reap and record the exit status."""
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError as e:
                if e.errno in (errno.EIO, errno.EBADF):
                    break
                if e.errno == errno.EAGAIN:
                    continue
                raise
            if not chunk:
                break
            on_bytes(chunk)
        self._reap()

    def _reap(self, timeout: float = 3.0) -> None:
        end = time.time() + timeout
        while True:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == self.pid:
                code = os.waitstatus_to_exitcode(status)  # -N == killed by signal N
                if code < 0:
                    self.exit_signal = -code
                    self.exit_code = 128 - code
                else:
                    self.exit_code = code
                self.on_audit("pty.exit", pid=self.pid, exit_code=self.exit_code,
                              signal=self.exit_signal)
                return
            if time.time() > end:
                return
            time.sleep(0.05)

    def limits_exceeded(self) -> str | None:
        now = time.time()
        if now - self.started_at > self.max_seconds:
            return "max_seconds"
        if now - self.last_activity > self.idle_seconds:
            return "idle"
        return None

    def kill(self, sig=signal.SIGTERM) -> None:
        if self.exit_code is not None:
            return
        try:
            os.killpg(self.pid, sig)
        except OSError:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.exit_code is None:
            self.kill(signal.SIGHUP)
            time.sleep(0.05)
            self.kill(signal.SIGKILL)
            self._reap()
        try:
            os.close(self.master)
        except OSError:
            pass
