"""本机执行器：直接在本机跑原项目的脚本（不需要任何常驻 Agent）。"""
from __future__ import annotations

import os
import signal
import subprocess
import time

from .base import ExecError, ExecResult, Executor, check_argv


class LocalExecutor(Executor):
    name = "local"

    def __init__(self, target: str = "localhost"):
        self.target = target

    def run(self, argv: list[str], *, env: dict | None = None,
            cwd: str | None = None, timeout: int = 600,
            stdin_data: str | None = None) -> ExecResult:
        argv = check_argv(argv)
        if cwd and not os.path.isdir(cwd):
            raise ExecError(f"cwd does not exist: {cwd}")
        full_env = dict(os.environ)
        full_env.setdefault("PCC_NONINTERACTIVE", "1")
        full_env.setdefault("PCC_ASSUME_YES", "1")
        full_env.setdefault("DEBIAN_FRONTEND", "noninteractive")
        if env:
            full_env.update({k: str(v) for k, v in env.items() if v is not None})

        t0 = time.time()
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, env=full_env,
                stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, errors="replace", start_new_session=True)
        except FileNotFoundError:
            raise ExecError(f"program not found: {argv[0]}")
        except PermissionError:
            raise ExecError(f"permission denied: {argv[0]}")

        timed_out = False
        try:
            out, err = proc.communicate(input=stdin_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except Exception:
                out, err = "", ""
        dur = time.time() - t0
        return ExecResult(
            exit_code=124 if timed_out else (proc.returncode or 0),
            stdout=out or "", stderr=err or "", duration=dur,
            timed_out=timed_out, backend=self.name, target=self.target, argv=argv)

    def probe(self) -> dict:
        return {"backend": "local", "target": self.target, "available": True}


def _terminate(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
