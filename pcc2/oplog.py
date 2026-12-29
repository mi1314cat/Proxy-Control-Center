"""Operation log: terminal + Web actions, for quick problem location.

One JSON line per action in <state>/oplog.jsonl (0600, capped rotation).
Secrets never recorded: password/token/secret/url/cookie/csrf keys are
dropped, values truncated. Logging must never break the action itself.
"""
from __future__ import annotations

import json
import os
import threading
import time

_lock = threading.Lock()
_DROP = ("password", "passwd", "token", "secret", "cookie", "csrf",
         "url", "authorization", "key")
_MAX_BYTES = 512 * 1024


def _path(state_dir):
    return os.path.join(state_dir, "oplog.jsonl")


def _clean(value, depth=0):
    if depth > 2:
        return "…"
    if isinstance(value, dict):
        return {str(k): _clean(v, depth + 1) for k, v in value.items()
                if not any(d in str(k).lower() for d in _DROP)}
    if isinstance(value, (list, tuple)):
        return [_clean(v, depth + 1) for v in value[:8]]
    if isinstance(value, str):
        return value[:200]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def record(state_dir, source, action, ok, detail=None, duration_ms=None):
    try:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "role": os.environ.get("PCC_ROLE", ""),
            "source": source,          # web | terminal | menu
            "action": str(action)[:80],
            "ok": bool(ok),
        }
        if duration_ms is not None:
            entry["ms"] = int(duration_ms)
        if detail:
            entry["detail"] = _clean(detail)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _lock:
            os.makedirs(state_dir, exist_ok=True)
            path = _path(state_dir)
            try:
                if os.path.getsize(path) > _MAX_BYTES:
                    os.replace(path, path + ".1")
            except OSError:
                pass
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode())
            finally:
                os.close(fd)
    except Exception:
        pass  # 日志失败不能拖垮操作本身


def read(state_dir, limit=50):
    try:
        limit = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        limit = 50
    entries = []
    for path in (_path(state_dir) + ".1", _path(state_dir)):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        entries.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            continue
    return entries[-limit:]
