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


#: **标识符**（SSH 用户名、主机台账名、登录用户名）的 ASCII 形状。
#:
#: 这类值会被拼进命令名 / 台账键，内核与 systemd 侧都按 ASCII 约定，所以保持严格。
#: **显示名不要用这个**：见 `display_name_error`。
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,62}$")


def is_safe_name(s: str) -> bool:
    return bool(s) and bool(NAME_RE.match(s))


#: 显示名（节点名 / listener 名 / 标签 / prefix）的长度上限。
#:
#: 128 而不是 63：内核自己的 listener 名是"国旗 + 主机名 + 协议后缀"
#: （`🇺🇸 M-VLESS05-TLS-WS`），按 ASCII 数数本来就不对；这也不是文件名字段。
DISPLAY_NAME_MAX = 128

#: 显示名里出现时**一律拒绝**的字符：路径分隔符（能把名字变成路径）。
PATH_SEP_CHARS = ("/", "\\")

#: 非法字符的统一人话（任务日志、接口错误都用它，不再说 invalid format）。
BAD_NAME_CHARS = "名字里有非法字符（不能包含 / 或控制字符）"


def display_name_error(value) -> str:
    """显示名不合法时返回**中文人话**原因；"" = 通过。

    为什么需要它（RN 2026-12-10，P0-1）：`spec.py` 过去对 `kind:"name"` 套
    `^[A-Za-z0-9][A-Za-z0-9._@-]{0,62}$`，而 mihomo 的 listener 名带国旗前缀
    （`🇺🇸 M-VLESS05-TLS-WS`）—— **19/19 个节点**因此删不掉：任务 0s 失败在 PCC
    自己的前置校验上，而内核 `kctl server node remove --name '🇺🇸 …'` 直接成功。
    PCC 没理由比内核更严。

    这些名字最终作为**单独一个 argv** 交给内核（argv / builtin 两条路都不经 shell），
    不是路径片段，所以只挡真正危险的形状：

      * 空 / 纯空白；
      * 首尾空白（用户看不见，粘贴时常带进来）；
      * 长度 > `DISPLAY_NAME_MAX`；
      * 以 `-` 开头（getopt 会当成参数：注入式名字）；
      * 含 `/`、`\\`（路径分隔符 —— 名字会变成"路径"）；
      * 含控制字符（C0/C1/DEL，含 NUL/换行/制表）与 Unicode 行/段分隔符；
      * 恰好是 `.` 或 `..`（目录引用）。

    emoji、中日韩、空格、`@ . _ - + : · ( ) [ ] ,` 等常见符号全部放行。
    Unicode 格式符（`Cf`，例如 emoji 组合序列里的 ZWJ）也放行，否则 `👨‍👩‍👧` 会被误杀。
    路径类字段（小节名/文件名/`kind:"path"`）**不适用**本函数，继续用 `NAME_RE`/`safe_join`。
    """
    s = "" if value is None else str(value)
    if not s or not s.strip():
        return "名字不能为空，也不能全是空白"
    if s != s.strip():
        return "名字首尾不能有空白（粘贴时容易带进来）"
    if len(s) > DISPLAY_NAME_MAX:
        return f"名字太长（最多 {DISPLAY_NAME_MAX} 个字符，现在 {len(s)} 个）"
    if s.startswith("-"):
        return "名字不能以 - 开头（会被当成命令行参数）"
    if s in (".", ".."):
        return "名字不能是 . 或 .."
    for ch in s:
        if ch in PATH_SEP_CHARS:
            return f"{BAD_NAME_CHARS}：{ch!r} 是路径分隔符，名字里不能带路径"
        if unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp"):
            return f"{BAD_NAME_CHARS}：U+{ord(ch):04X} 是控制字符"
    return ""


def is_safe_display_name(value) -> bool:
    """显示名（节点名/标签/prefix）是否可用 —— 与 `display_name_error` 同一口径。"""
    return display_name_error(value) == ""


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
