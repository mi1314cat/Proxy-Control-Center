"""TLS startup policy and certificate validation for the PCC Web server.

Keeps the decision logic out of ``main.py`` so tests can exercise it without
binding a port.  The actual certificate rules live in ``cert_preflight`` (the
single source of truth shared with the kernels).
"""
from __future__ import annotations

import os

from . import cert_preflight

VALID_TLS_MODES = ("auto", "off", "require")


def normalize_tls_mode(raw: str) -> str:
    mode = (raw or "auto").strip().lower() or "auto"
    return mode


def is_loopback_host(host: str) -> bool:
    """True for loopback / unix-local style bind addresses.

    Empty host means the OS default (typically all interfaces) -> not loopback.
    """
    h = (host or "").strip().strip("[]").lower()
    if not h:
        return False
    if h in ("localhost", "::1"):
        return True
    if h.startswith("127."):
        return True
    if h.startswith("::ffff:127."):
        return True
    return False


def validate_server_tls(cert: str, key: str, domain: str = "") -> dict:
    """Validate the PCC server's own cert/key pair (read-only)."""
    cert = (cert or "").strip()
    key = (key or "").strip()
    domain = (domain or "").strip().lower().rstrip(".")
    if not cert or not key:
        return {"ok": False, "code": "TLS_INCOMPLETE",
                "reason": "PCC_TLS_CERT and PCC_TLS_KEY must both be set",
                "warnings": []}
    if not os.path.exists(cert):
        return {"ok": False, "code": "CERT_MISSING",
                "reason": f"certificate not found: {cert}", "warnings": []}
    if not os.path.exists(key):
        return {"ok": False, "code": "KEY_MISSING",
                "reason": f"private key not found: {key}", "warnings": []}
    try:
        res = cert_preflight.inspect_pair(cert, key, domain=domain,
                                          profile="direct")
    except Exception as e:  # noqa: BLE001 - never leak file contents
        return {"ok": False, "code": "CERT_INVALID",
                "reason": f"certificate inspection failed: {type(e).__name__}",
                "warnings": []}
    warnings = list(res.get("warnings") or [])
    # The server key is read by the service user (root normally); surface an
    # overly-permissive private key instead of silently accepting it.
    return {
        "ok": bool(res.get("ok")),
        "code": str(res.get("code") or ""),
        "reason": str(res.get("reason") or ""),
        "warnings": warnings,
        "not_after": res.get("not_after") or "",
        "days_left": res.get("days_left"),
        "self_signed": bool(res.get("self_signed")),
    }


def resolve_server_tls(cfg) -> tuple[tuple[str, str] | None, list[str], list[str]]:
    """Resolve effective TLS config and startup diagnostics.

    Returns ``(tls_pair_or_None, errors, warnings)``.  Any error means the
    process should refuse to start instead of silently falling back to HTTP.
    """
    errors: list[str] = []
    warnings: list[str] = []
    mode = normalize_tls_mode(getattr(cfg, "tls_mode", "auto"))
    if mode not in VALID_TLS_MODES:
        errors.append(
            f"invalid PCC_TLS_MODE={mode!r} (allowed: {', '.join(VALID_TLS_MODES)})")
        return None, errors, warnings

    cert = str(getattr(cfg, "tls_cert", "") or "").strip()
    key = str(getattr(cfg, "tls_key", "") or "").strip()

    if mode == "off":
        if cert or key:
            warnings.append(
                "PCC_TLS_MODE=off: ignoring PCC_TLS_CERT/PCC_TLS_KEY "
                "(native TLS disabled, HTTP fallback)")
        _warn_posture(cfg, tls=False, errors=errors, warnings=warnings, mode=mode)
        return None, errors, warnings

    if bool(cert) != bool(key):
        errors.append(
            "PCC_TLS_CERT and PCC_TLS_KEY must be configured together "
            f"(cert={'set' if cert else 'empty'}, key={'set' if key else 'empty'})")
        return None, errors, warnings

    if cert and key:
        checked = validate_server_tls(cert, key,
                                      str(getattr(cfg, "tls_domain", "") or ""))
        warnings.extend(checked.get("warnings") or [])
        if not checked["ok"]:
            errors.append(
                f"TLS configuration rejected ({checked['code']}): {checked['reason']}")
            return None, errors, warnings
        return (cert, key), errors, warnings

    _warn_posture(cfg, tls=False, errors=errors, warnings=warnings, mode=mode)
    return None, errors, warnings


def _warn_posture(cfg, *, tls: bool, errors: list[str], warnings: list[str],
                  mode: str) -> None:
    if tls:
        return
    bind = str(getattr(cfg, "bind", "") or "")
    loopback = is_loopback_host(bind)
    behind_proxy = bool(getattr(cfg, "behind_proxy", False))
    if not loopback:
        message = (
            f"listening on non-loopback address {bind or '[all]'} without native TLS; "
            "cookies and subscription/share tokens travel in plaintext. Configure "
            "PCC_TLS_CERT/PCC_TLS_KEY or bind 127.0.0.1 behind an HTTPS reverse proxy"
        )
        if mode == "require":
            errors.append("PCC_TLS_MODE=require: " + message)
        else:
            warnings.append(message)
    elif not behind_proxy and mode == "require":
        errors.append(
            "PCC_TLS_MODE=require: loopback bind with PCC_BEHIND_PROXY=0 "
            "means there is no TLS terminator")
