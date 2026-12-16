"""At-rest protection for sensitive values in the ``settings`` table.

Only subscription sources/tokens are encrypted here (the CC side may hold
other settings in plaintext).  The wrapping primitive is the project's existing
per-install master key (``CONFIG.secret_path``, 0600) + ``security.wrap_secret``
with a fresh random context nonce per value, so ciphertexts are authenticated
and never reuse a keystream.

Stored format::

    {"pcc_atrest": 1, "alg": "hmac-sha256-keystream", "nonce": "...", "data": "..."}

Legacy plaintext JSON is still accepted on read; callers migrate it on the
next load/save.  The master key, plaintext tokens and wrapped values are never
written to logs or the repository.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading

from . import security
from .config import CONFIG

ALG = "hmac-sha256-keystream"
MARKER = "pcc_atrest"
MODES = ("auto", "off", "required")
_WARNED: set[str] = set()
_LOCK = threading.Lock()


class AtRestError(RuntimeError):
    """Encryption/decryption failed (messages never contain secrets)."""


def _mode() -> str:
    mode = (getattr(CONFIG, "settings_encryption", "auto") or "auto").strip().lower()
    return mode if mode in MODES else "auto"


def _master_key(*, create: bool) -> bytes:
    path = CONFIG.secret_path
    if create:
        try:
            key = security.load_or_create_master_key(path)
        except Exception as e:  # noqa: BLE001
            raise AtRestError(f"cannot load master key: {type(e).__name__}") from None
        try:
            os.chmod(os.path.dirname(path), 0o700)
        except OSError:
            pass
        try:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            pass
        return key
    raw = security.read_master_key(path)
    if raw is None:
        raise AtRestError("master key missing")
    return raw


def _context(key: str, nonce: str) -> str:
    return f"pcc-settings-v1|{key}|{nonce}"


def is_encrypted(raw) -> bool:
    try:
        doc = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except Exception:  # noqa: BLE001
        return False
    return isinstance(doc, dict) and doc.get(MARKER) == 1


def encode_setting(key: str, obj) -> str:
    """Serialise a settings value, encrypting it when available.

    mode=off      -> plaintext JSON (explicit compatibility switch)
    mode=auto     -> encrypt; if the master key is unavailable fall back to
                     plaintext with a warning that never contains values
    mode=required -> encrypt or raise AtRestError
    """
    plaintext = json.dumps(obj, ensure_ascii=False)
    if _mode() == "off":
        return plaintext
    try:
        master = _master_key(create=True)
        nonce = secrets.token_hex(12)
        blob = security.wrap_secret(
            master, _context(key, nonce), plaintext.encode("utf-8"))
        return json.dumps({"pcc_atrest": 1, "alg": ALG, "nonce": nonce,
                           "data": blob}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        if _mode() == "required":
            raise AtRestError(
                f"settings encryption required but failed: {type(e).__name__}") from None
        _warn_once(key, e)
        return plaintext


def decode_setting(key: str, raw: str):
    """Decode a settings value; returns ``(obj, was_encrypted)``.

    Plaintext JSON is returned untouched with ``False`` so callers can migrate
    it.  An encrypted value with a bad/tampered MAC, wrong key or malformed
    envelope raises ``AtRestError`` (no secret material in the message).
    """
    if raw is None or raw == "":
        raise ValueError("empty settings value")
    try:
        doc = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise ValueError("settings value is not JSON") from None
    if not (isinstance(doc, dict) and doc.get(MARKER) == 1):
        return doc, False
    if doc.get("alg") != ALG:
        raise AtRestError("unsupported settings encryption algorithm")
    nonce = doc.get("nonce")
    blob = doc.get("data")
    if not isinstance(nonce, str) or not isinstance(blob, str) or not nonce or not blob:
        raise AtRestError("malformed encrypted settings value")
    try:
        master = _master_key(create=False)
        plain = security.unwrap_secret(master, _context(key, nonce), blob)
    except Exception as e:  # noqa: BLE001
        raise AtRestError(
            f"settings decryption failed: {type(e).__name__}") from None
    if plain is None:
        raise AtRestError("settings authentication failed")
    try:
        return json.loads(plain.decode("utf-8")), True
    except Exception:  # noqa: BLE001
        raise AtRestError("decrypted settings are not valid JSON") from None


def _warn_once(key: str, exc: Exception) -> None:
    with _LOCK:
        if key in _WARNED:
            return
        _WARNED.add(key)
    sys.stderr.write(
        f"[pcc] settings-at-rest fallback to plaintext key={key} "
        f"({type(exc).__name__})\n")
