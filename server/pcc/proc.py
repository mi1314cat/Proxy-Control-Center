"""Streaming subprocess helpers shared by builtins."""
from __future__ import annotations

import os
import signal
import subprocess
import time


def run_stream(argv: list[str], log_cb, timeout: int = 600, env_extra: dict | None = None,
               cwd: str | None = None, stdin_data: str | None = None,
               label: str = "") -> dict:
    """Run argv (never a shell string), streaming every line to log_cb."""
    if not argv or not argv[0]:
        raise RuntimeError("empty command")
    env = dict(os.environ)
    env.setdefault("PCC_NONINTERACTIVE", "1")
    env.setdefault("PCC_ASSUME_YES", "1")
    env.setdefault("DEBIAN_FRONTEND", "noninteractive")
    if env_extra:
        env.update({k: str(v) for k, v in env_extra.items()})
    log_cb("meta", f"$ {' '.join(argv)}" + (f"   [{label}]" if label else ""))
    t0 = time.time()
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, errors="replace", start_new_session=True)
    except FileNotFoundError:
        return {"exit_code": 127, "error": f"not found: {argv[0]}", "duration_sec": 0,
                "stdout_tail": []}
    except PermissionError:
        return {"exit_code": 126, "error": f"not executable: {argv[0]}",
                "duration_sec": 0, "stdout_tail": []}
    lines: list[str] = []
    timed_out = False
    if stdin_data is not None and proc.stdin:
        try:
            proc.stdin.write(stdin_data)
            proc.stdin.close()
        except Exception:
            pass
    deadline = time.time() + timeout
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = line.rstrip("\n")
            lines.append(clean)
            if len(lines) > 20000:
                lines = lines[-10000:]
            log_cb("stdout", clean)
            if time.time() > deadline:
                timed_out = True
                _terminate(proc)
                break
        code = proc.wait(timeout=max(1, int(deadline - time.time())))
    except subprocess.TimeoutExpired:
        _terminate(proc)
        code = 124
        timed_out = True
    dur = round(time.time() - t0, 2)
    if timed_out:
        log_cb("meta", f"! timed out after {timeout}s")
    log_cb("meta", f"exit={code} ({dur}s)")
    return {"exit_code": code, "duration_sec": dur, "stdout_tail": lines[-60:],
            "timed_out": timed_out}


def _terminate(proc) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=8)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass


def capture(argv: list[str], timeout: int = 15) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace")
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except FileNotFoundError:
        return 127, f"not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)
