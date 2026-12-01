"""Small shared helpers: ids, time, json, safe path handling."""
from __future__ import annotations

import json
import os
import re
import secrets
import string
import time
import unicodedata


# --------------------------------------------------------------------------- time
def now() -> float:
    return time.time()


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now() if ts is None else ts))


def iso_to_ts(s: str | None) -> float | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return time.mktime(time.strptime(s, fmt)) - time.timezone
        except Exception:
            continue
    return None


# --------------------------------------------------------------------------- ids
_ALNUM = string.ascii_lowercase + string.digits


def new_id(prefix: str = "", n: int = 12) -> str:
    body = "".join(secrets.choice(_ALNUM) for _ in range(n))
    return f"{prefix}_{body}" if prefix else body


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


# --------------------------------------------------------------------------- json
def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(s, default=None):
    if s is None or s == "":
        return default
    if isinstance(s, (dict, list)):
        return s
    try:
        return json.loads(s)
    except Exception:
        return default


# --------------------------------------------------------------------------- strings
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def slug(s: str, maxlen: int = 64) -> str:
    """Conservative identifier used for names that reach argv/paths."""
    s = unicodedata.normalize("NFKD", str(s))
    s = _SLUG_RE.sub("-", s).strip("-.")
    return s[:maxlen] or "unnamed"


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,62}$")


def is_safe_name(s: str) -> bool:
    return bool(s) and bool(NAME_RE.match(s))


# --------------------------------------------------------------------------- paths
def safe_join(base: str, *parts: str) -> str:
    """Join under base and refuse traversal / absolute escapes."""
    base_abs = os.path.abspath(base)
    target = os.path.abspath(os.path.join(base_abs, *[str(p) for p in parts]))
    if target != base_abs and not target.startswith(base_abs + os.sep):
        raise ValueError(f"path escapes base: {target!r} not under {base_abs!r}")
    return target


def mask_secret(value: str | None, keep: int = 4) -> str:
    if not value:
        return ""
    v = str(value)
    if len(v) <= keep * 2:
        return "*" * len(v)
    return f"{v[:keep]}{'*' * max(4, len(v) - keep * 2)}{v[-keep:]}"


_SECRET_KEY_RE = re.compile(
    r"(passw|secret|token|private|priv_key|apikey|api_key|authorization|uuid|psk|auth)",
    re.IGNORECASE,
)


def redact(obj, depth: int = 0):
    """Recursively redact secrets from dicts/lists destined for logs or API output."""
    if depth > 8:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, str) and _SECRET_KEY_RE.search(str(k)):
                out[k] = mask_secret(v)
            else:
                out[k] = redact(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [redact(v, depth + 1) for v in obj[:500]]
    return obj


def human_bytes(n) -> str:
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024
    return f"{n:.1f}TiB"


def human_duration(seconds) -> str:
    try:
        s = int(float(seconds))
    except Exception:
        return "-"
    if s < 0:
        return "-"
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    out = []
    if d:
        out.append(f"{d}d")
    if h:
        out.append(f"{h}h")
    if m:
        out.append(f"{m}m")
    if not out:
        out.append(f"{s}s")
    return " ".join(out)


# --------------------------------------------------------------------------- errors
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, detail=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail


def bad_request(msg: str, detail=None) -> ApiError:
    return ApiError(400, "bad_request", msg, detail)


def not_found(msg: str = "not found") -> ApiError:
    return ApiError(404, "not_found", msg)


def forbidden(msg: str = "forbidden") -> ApiError:
    return ApiError(403, "forbidden", msg)


def conflict(msg: str, detail=None) -> ApiError:
    return ApiError(409, "conflict", msg, detail)


def unauthorized(msg: str = "unauthorized") -> ApiError:
    return ApiError(401, "unauthorized", msg)


def _hget(host, key: str, default=None):
    """sqlite3.Row 没有 .get()，这里统一取字段，兼容 Row 与 dict。"""
    try:
        if isinstance(host, dict):
            return host.get(key, default)
        val = host[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if val is None else val


def host_reachable(host, now: float | None = None) -> tuple[bool, str]:
    """主机是否可被控制中心触达（不再依赖 Agent 心跳）。

    local → 恒可达（PCC 自己就在这台机器上）
    ssh   → 最近一次成功扫描在 5 分钟内算可达（否则提示先扫描一次）
    """
    ts = time.time() if now is None else float(now)
    tr = str(_hget(host, "transport", "") or "").strip().lower()
    addr = str(_hget(host, "address", "") or "").strip().lower()
    if tr not in ("local", "ssh"):
        # 没写 transport：只有本机地址才算可达，远程地址必须显式配置
        if addr and addr not in ("127.0.0.1", "::1", "localhost"):
            return False, ("该主机地址是远程地址但未配置执行方式(transport)；"
                           "请在主机详情里设为 ssh")
        return True, "本机执行器"
    if tr != "ssh":
        return True, "本机执行器"
    last = float(_hget(host, "last_scan_at", 0) or 0)
    if last and ts - last < 300:
        return True, "SSH 执行器（最近一次扫描成功）"
    return False, "该 SSH 主机还没有最近的成功扫描；请先点一次「扫描」确认可达"
