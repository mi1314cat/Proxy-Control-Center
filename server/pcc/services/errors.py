"""共享服务层的错误码与退出码契约（CLI 唯一映射表）。

退出码（与 automation-audit §3.7 建议一致，CLI 顶层固定）：

    0 OK / 1 INTERNAL / 2 INVALID_ARGUMENT / 3 UNSUPPORTED / 4 NOT_FOUND
    5 CONFLICT / 6 PERMISSION_DENIED / 7 DEPENDENCY_MISSING / 8 TIMEOUT
    9 NEED_MANUAL

注意：kctl 的 6 也是权限，但 install-preset.sh 的 6 是 NEED_MANUAL；两者都
必须经过本模块映射，**不能把子进程退出码直接透传给 CLI**。
"""
from __future__ import annotations

import functools
import re

EXIT_CODES = {
    "OK": 0,
    "INTERNAL": 1,
    "INVALID_ARGUMENT": 2,
    "UNSUPPORTED": 3,
    "NOT_FOUND": 4,
    "CONFLICT": 5,
    "PERMISSION_DENIED": 6,
    "DEPENDENCY_MISSING": 7,
    "TIMEOUT": 8,
    "NEED_MANUAL": 9,
}

#: 显式确认缺失（破坏性/永久链接）沿用 2：是调用参数问题，不是服务故障。
EXIT_CODES["CONFIRMATION_REQUIRED"] = 2


class ServiceError(Exception):
    """服务层结构化失败。CLI 转成 JSON 信封 + 退出码，API 可转 HTTP。"""

    def __init__(self, code: str, message: str = "", *, data=None,
                 exit_code: int | None = None, http_status: int = 400):
        self.code = code if code in EXIT_CODES else "INTERNAL"
        self.message = str(message or "")
        self.data = data if isinstance(data, dict) else {}
        self.exit_code = int(exit_code if exit_code is not None
                             else EXIT_CODES.get(self.code, 1))
        self.http_status = int(http_status)
        super().__init__(self.message or self.code)

    def to_dict(self) -> dict:
        out = {"ok": False, "code": self.code, "message": self.message,
               "data": self.data}
        return out


def _api_status_to_exit(status: int, code: str) -> tuple[str, int]:
    code = str(code or "")
    if code in ("confirmation_required",):
        return "CONFIRMATION_REQUIRED", 2
    if code in ("unsupported", "not_supported", "nothing_to_create",
                "upgrade_unsupported"):
        return "UNSUPPORTED", 3
    if code in ("backup_failed", "need_manual"):
        return "NEED_MANUAL", 9
    if code in ("share_create_failed", "share_content_unavailable",
                "client_config_unavailable", "invalid_token"):
        return "DEPENDENCY_MISSING" if status >= 500 else "NOT_FOUND", 7 if status >= 500 else 4
    if status in (401, 403):
        return "PERMISSION_DENIED", 6
    if status == 404:
        return "NOT_FOUND", 4
    if status in (409,):
        return "CONFLICT", 5
    if status in (408, 504):
        return "TIMEOUT", 8
    if status in (400, 422, 428):
        return "INVALID_ARGUMENT", 2
    if status >= 500:
        return "INTERNAL", 1
    return "INTERNAL", 1


_KCTL_TO_EXIT = {
    "UNSUPPORTED": 3,
    "NOT_FOUND": 4,
    "CONFLICT": 5,
    "PERMISSION": 6,
    "PERMISSION_DENIED": 6,
    "DEPENDENCY_MISSING": 7,
    "MISSING_DEPENDENCY": 7,
    "TIMEOUT": 8,
    "INVALID_ARGUMENT": 2,
    "NEED_MANUAL": 9,
    "NEED_MANUAL_ACTION": 9,
}


def from_exception(exc: BaseException, *, context: str = "") -> ServiceError:
    """把现有领域/API 异常统一映射为 ``ServiceError``。"""
    if isinstance(exc, ServiceError):
        return exc
    try:
        from ..util import ApiError
    except Exception:  # noqa: BLE001
        ApiError = ()  # type: ignore
    try:
        from ..kernelcli import CliError
    except Exception:  # noqa: BLE001
        CliError = ()  # type: ignore
    try:
        from ..node_schema import ParamsError, Unsupported
    except Exception:  # noqa: BLE001
        ParamsError = Unsupported = ()  # type: ignore

    if isinstance(exc, ApiError):
        code, exit_code = _api_status_to_exit(int(getattr(exc, "status", 500) or 500),
                                              getattr(exc, "code", ""))
        msg = str(getattr(exc, "message", "") or exc)
        return ServiceError(code, sanitize_text(msg),
                            data=(getattr(exc, "detail", None)
                                  if isinstance(getattr(exc, "detail", None), dict) else {}),
                            exit_code=exit_code,
                            http_status=int(getattr(exc, "status", 400) or 400))
    if isinstance(exc, CliError):
        kcode = str(getattr(exc, "code", "") or "INTERNAL").upper()
        exit_code = _KCTL_TO_EXIT.get(kcode, 1)
        code = {2: "INVALID_ARGUMENT", 3: "UNSUPPORTED", 4: "NOT_FOUND",
                5: "CONFLICT", 6: "PERMISSION_DENIED",
                7: "DEPENDENCY_MISSING", 8: "TIMEOUT"}.get(exit_code, "INTERNAL")
        return ServiceError(code, sanitize_text(str(getattr(exc, "message", "") or exc)),
                            data={"project": getattr(exc, "project", ""),
                                  "kctl_code": kcode},
                            exit_code=exit_code)
    if ParamsError and isinstance(exc, ParamsError):
        return ServiceError("INVALID_ARGUMENT", sanitize_text(str(exc)),
                            data={"errors": getattr(exc, "errors", [])})
    if Unsupported and isinstance(exc, Unsupported):
        return ServiceError("UNSUPPORTED", sanitize_text(str(exc)),
                            data={"reason": getattr(exc, "reason", ""),
                                  "kctl_code": getattr(exc, "code", "")})
    msg = sanitize_text(f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__)
    if context:
        msg = f"{context}: {msg}"
    return ServiceError("INTERNAL", msg)


def trap(fn):
    """装饰器：服务层公开函数统一把底层异常转成 ``ServiceError``。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ServiceError:
            raise
        except Exception as e:  # noqa: BLE001 —— facade 边界统一映射
            raise from_exception(e) from None
    return wrapper


#: 不把完整 token/URL/私钥片段带进错误文本/日志（列表/回执局部）。
_SECRET_PATTERNS = (
    (re.compile(r"(/sub/)[A-Za-z0-9_\-]{16,}"), r"\1<redacted>"),
    (re.compile(r"(/share/)[A-Za-z0-9_\-]{16,}"), r"\1<redacted>"),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "<redacted>"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1<redacted>"),
    (re.compile(r"(?i)\b(password|passwd|token|secret)\s*([=:])\s*([^\s,;]+)"),
     r"\1\2<redacted>"),
)


def sanitize_text(text: str) -> str:
    """错误/日志文本脱敏：token、分享/订阅 URL、长 hex、口令字段。"""
    out = str(text or "")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out
