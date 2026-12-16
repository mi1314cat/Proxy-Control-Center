"""跨进程（+ 进程内）写锁：CLI 与 pcc-server 共用同一把文件锁。

为什么不能只靠 SQLite WAL / 进程内 ``threading.Lock``：

* ``kernel_install._LOCK``、``node_run._LOCK``、``node_schema._CREATE_LOCK``
  只保护单个 Python 进程里的线程；
* CLI 是另一个进程；它与 pcc-server 同时安装内核/建节点会各跑一遍。

锁文件放在 ``<data_dir>/locks/<name>.lock``（``flock(LOCK_EX|LOCK_NB)``，
非阻塞；拿不到立刻 409/退出码 5 CONFLICT）。进程退出时内核自动释放 flock，
不会留下需要人工清理的死锁。锁目录只在已初始化的实例上创建（``pcc.db``
存在或显式 ``PCC_LOCK_DIR``）；单元测试里与本命令无关的 mock 路径不落文件。
"""
from __future__ import annotations

import errno
import json
import os
import threading
import time

try:
    import fcntl
except Exception:  # pragma: no cover - Linux/POSIX 环境预期有 fcntl
    fcntl = None

_THREAD_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


class LockHandle:
    def __init__(self, name: str, path: str = "", fd=None,
                 thread_lock: threading.Lock | None = None, meta: dict | None = None):
        self.name = name
        self.path = path
        self.fd = fd
        self.thread_lock = thread_lock
        self.meta = meta or {}
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if self.fd is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(self.fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None
        finally:
            if self.thread_lock is not None:
                try:
                    self.thread_lock.release()
                except RuntimeError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False

    def as_dict(self) -> dict:
        out = {"name": self.name}
        if self.path:
            out["path"] = self.path
        if self.meta:
            out.update(self.meta)
        return out


def _lock_dir() -> str:
    override = (os.environ.get("PCC_LOCK_DIR") or "").strip()
    if override:
        return override
    try:
        from ..config import CONFIG
        base = CONFIG.data_dir
    except Exception:  # noqa: BLE001
        return ""
    # 还没有初始化数据库的调用方（纯单元测试 / 未装实例）不创建目录；
    # 真正开始写之前 open_ctx 已经初始化过 pcc.db。
    if not base or not os.path.isfile(os.path.join(base, "pcc.db")):
        return ""
    return os.path.join(base, "locks")


def _describe(fd_path: str) -> str:
    try:
        with open(fd_path, "r", encoding="utf-8") as fh:
            raw = fh.read(512).strip()
        if not raw:
            return ""
        try:
            doc = json.loads(raw)
            who = str(doc.get("what") or "")
            pid = doc.get("pid")
            return f"{who}（pid {pid}）" if who and pid else who
        except Exception:  # noqa: BLE001
            return raw[:120]
    except OSError:
        return ""


def acquire(name: str, *, what: str = "", timeout: float = 0.0) -> LockHandle:
    """非阻塞（或有限等待）获取写锁；冲突抛 ``util.conflict``（API 409/CLI 5）。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("lock name is required")
    try:
        from .. import util
    except Exception:  # noqa: BLE001
        util = None

    def _conflict(msg: str, detail: dict):
        if util is not None:
            raise util.conflict(msg, detail)
        raise RuntimeError(msg)

    with _THREAD_GUARD:
        tlock = _THREAD_LOCKS.setdefault(name, threading.Lock())
    deadline = time.time() + max(0.0, float(timeout or 0.0))
    while True:
        if tlock.acquire(blocking=False):
            break
        if time.time() >= deadline:
            _conflict(f"写锁被占用：{name} 正在由另一个 PCC 进程/线程执行；等它结束再试",
                      {"lock": name, "scope": "in-process"})
        time.sleep(0.1)

    ldir = _lock_dir()
    fd = None
    path = ""
    try:
        if ldir:
            os.makedirs(ldir, mode=0o700, exist_ok=True)
            path = os.path.join(ldir, name + ".lock")
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            if fcntl is not None:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError as e:
                        if e.errno not in (errno.EACCES, errno.EAGAIN):
                            raise
                        if time.time() >= deadline:
                            holder = _describe(path)
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = None
                            _conflict(
                                f"写锁被占用：{name} 正在由另一个 PCC 进程执行"
                                + (f"（{holder}）" if holder else "")
                                + "；等它结束再试",
                                {"lock": name, "path": path,
                                 "holder": holder, "scope": "cross-process"})
                        time.sleep(0.1)
        # 记录持有者（排障用；不含任何凭据）
        if fd is not None:
            info = json.dumps({"pid": os.getpid(), "what": what or name,
                               "since": time.time()}, ensure_ascii=False)
            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, info.encode("utf-8"))
                os.fsync(fd)
            except OSError:
                pass
        return LockHandle(name, path=path, fd=fd, thread_lock=tlock,
                          meta={"what": what or name})
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tlock.release()
        except RuntimeError:
            pass
        raise


class _Exclusive:
    def __init__(self, name: str, what: str = "", timeout: float = 0.0):
        self._args = (name, what, timeout)
        self._handle: LockHandle | None = None

    def __enter__(self):
        self._handle = acquire(*self._args)
        return self._handle

    def __exit__(self, exc_type, exc, tb):
        if self._handle is not None:
            self._handle.release()
        return False


def exclusive(name: str, *, what: str = "", timeout: float = 0.0) -> _Exclusive:
    """``with exclusive("nodes.create"): ...`` 便捷形式。"""
    return _Exclusive(name, what, timeout)
