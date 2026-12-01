"""Authentication, session and signing primitives (stdlib only).

Password storage : scrypt (hashlib.scrypt) with per-password salt
Session cookies  : opaque random token, only its SHA-256 is stored
CSRF             : per-session token echoed in X-CSRF-Token
Agent identity   : agent_id + 32-byte shared secret; each request is signed with
                   HMAC-SHA256 over a canonical string. Secrets at rest are
                   wrapped with an HMAC-SHA256 keystream derived from the
                   per-install master key (HKDF-XOR construction).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time

_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


# --------------------------------------------------------------------------- base64url
def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def const_eq(a: str | bytes, b: str | bytes) -> bool:
    if isinstance(a, str):
        a = a.encode()
    if isinstance(b, str):
        b = b.encode()
    return hmac.compare_digest(a, b)


# --------------------------------------------------------------------------- passwords
def hash_password(password: str, *, n: int = _SCRYPT_N) -> str:
    if not password:
        raise ValueError("empty password")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=_SCRYPT_R, p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN, maxmem=64 * 1024 * 1024,
    )
    return f"scrypt${n}${_SCRYPT_R}${_SCRYPT_P}${b64e(salt)}${b64e(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = b64d(salt_b64)
        want = b64d(hash_b64)
        got = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p),
            dklen=len(want), maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(got, want)
    except Exception:
        return False


def password_strength_ok(pw: str) -> tuple[bool, str]:
    if len(pw) < 10:
        return False, "password must be at least 10 characters"
    if len(pw) > 200:
        return False, "password too long"
    classes = sum(bool(set(pw) & set(group)) for group in (
        "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "0123456789", "!@#$%^&*()_+-=[]{};:,.<>?/|~`\\\"'"))
    if classes < 2:
        return False, "password must mix at least two character classes"
    common = {"password", "12345678", "qwerty", "admin123", "password123", "changeme", "11111111"}
    if pw.lower() in common:
        return False, "password is too common"
    return True, ""


# --------------------------------------------------------------------------- master key
def _read_raw_key(path: str) -> bytes | None:
    """Read exactly 32 key bytes.

    Deliberately NO .strip(): a random key can legitimately begin or end with a
    whitespace byte (0x0a/0x0d/0x20/0x09). Stripping would silently truncate it
    to 31 bytes (and a file that had a trailing newline would yield a *wrong*
    32-byte key, breaking every wrapped agent secret).
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return None
    if len(raw) == 32:
        return raw
    if len(raw) > 32 and raw[32:].strip() == b"":
        return raw[:32]        # tolerate a trailing newline added by an editor
    if len(raw) > 32:
        return raw[:32]
    return None


def load_or_create_master_key(path: str) -> bytes:
    """256-bit per-install key, created exactly once with 0600 perms.

    Creation is O_EXCL and race-safe on purpose: the installer runs helper
    processes while the service is already starting, and if both created a key
    the service would keep one in memory while the file held another - every
    previously enrolled agent would then fail to unwrap its secret.
    """
    raw = _read_raw_key(path)
    if raw is not None:
        return raw
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # lost the race: whoever won already wrote the key
        for _ in range(20):
            raw = _read_raw_key(path)
            if raw is not None:
                return raw
            time.sleep(0.05)
        raise RuntimeError(f"master key file exists but is unreadable: {path}")
    except PermissionError:
        raise RuntimeError(f"cannot create master key (need root?): {path}")
    key = secrets.token_bytes(32)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
        fh.flush()
        os.fsync(fh.fileno())
    return key


def _keystream(master: bytes, context: bytes, length: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(master, context + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:length]


def wrap_secret(master: bytes, context: str, plaintext: bytes) -> str:
    ks = _keystream(master, context.encode(), len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, ks))
    tag = hmac.new(master, b"tag" + context.encode() + ct, hashlib.sha256).digest()[:16]
    return b64e(ct + tag)


def unwrap_secret(master: bytes, context: str, blob: str) -> bytes | None:
    try:
        raw = b64d(blob)
    except Exception:
        return None
    if len(raw) < 17:
        return None
    ct, tag = raw[:-16], raw[-16:]
    want = hmac.new(master, b"tag" + context.encode() + ct, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(tag, want):
        return None
    ks = _keystream(master, context.encode(), len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks))


# --------------------------------------------------------------------------- agent signatures
def agent_signing_string(method: str, path: str, ts: int, nonce: str, body: bytes) -> bytes:
    return b"\n".join([
        method.upper().encode(),
        path.encode(),
        str(int(ts)).encode(),
        nonce.encode(),
        hashlib.sha256(body or b"").hexdigest().encode(),
    ])


def agent_sign(secret: bytes, method: str, path: str, ts: int, nonce: str, body: bytes) -> str:
    msg = agent_signing_string(method, path, ts, nonce, body)
    return b64e(hmac.new(secret, msg, hashlib.sha256).digest())


def agent_verify(secret: bytes, method: str, path: str, ts: int, nonce: str, body: bytes, signature: str) -> bool:
    return const_eq(agent_sign(secret, method, path, ts, nonce, body), signature or "")


def ts_fresh(ts: int, window: int = 300) -> bool:
    return abs(time.time() - int(ts)) <= window
