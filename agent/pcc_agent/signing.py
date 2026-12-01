"""Signing helpers + the signed HTTP transport used by the agent."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import socket
import ssl
import time
import urllib.parse


# --------------------------------------------------------------------------- encoding
def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_nonce() -> str:
    return b64e(os.urandom(16))


def signing_string(method: str, path: str, ts: int, nonce: str, body: bytes) -> bytes:
    return b"\n".join([
        method.upper().encode(), path.encode(), str(int(ts)).encode(), nonce.encode(),
        hashlib.sha256(body or b"").hexdigest().encode(),
    ])


def sign(secret: bytes, method: str, path: str, ts: int, nonce: str, body: bytes) -> str:
    msg = signing_string(method, path, ts, nonce, body)
    return b64e(hmac.new(secret, msg, hashlib.sha256).digest())


def cert_pin(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


# --------------------------------------------------------------------------- errors
class TransportError(Exception):
    def __init__(self, message: str, status: int = 0, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload

    @property
    def code(self) -> str:
        if isinstance(self.payload, dict):
            return ((self.payload.get("error") or {}).get("code")) or ""
        return ""



# --------------------------------------------------------------------------- client
class AgentClient:
    def __init__(self, base_url: str, agent_id: str = "", secret: bytes | None = None,
                 pin: str = "", insecure: bool = False, ca_file: str = "",
                 pin_sink=None, timeout: int = 70):
        self.base_url = base_url.rstrip("/")
        self.agent_id = agent_id
        self.secret = secret
        self.pin = (pin or "").lower()
        self.insecure = insecure
        self.ca_file = ca_file
        self.pin_sink = pin_sink  # callable(pin) -> None, called on TOFU
        self.timeout = timeout

    # ------------------------------------------------------------------ conn
    def _make_conn(self, url: str):
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme == "https":
            port = parts.port or 443
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            try:
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            except Exception:
                pass
            if self.pin:
                # A pinned certificate IS the trust anchor: chain/hostname checks
                # are replaced by an exact SHA-256 fingerprint match. This is
                # stronger than CA trust for a single-server deployment and it is
                # the only way a self-signed certificate can be used safely.
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            elif self.insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            else:
                ctx.check_hostname = True
                ctx.verify_mode = ssl.CERT_REQUIRED
                if self.ca_file:
                    ctx.load_verify_locations(self.ca_file)
                else:
                    ctx.load_default_certs()
            return http.client.HTTPSConnection(host, port, timeout=self.timeout,
                                               context=ctx), parts
        if parts.scheme != "http":
            raise TransportError(f"unsupported scheme {parts.scheme}")
        return http.client.HTTPConnection(host, parts.port or 80,
                                          timeout=self.timeout), parts

    def _verify_peer_pin(self, sock) -> None:
        try:
            der = sock.getpeercert(binary_form=True) or b""
        except Exception:
            return
        if not der:
            return
        got = cert_pin(der)
        if not self.pin:
            # trust-on-first-use: remember the fingerprint we saw
            self.pin = got
            if self.pin_sink:
                try:
                    self.pin_sink(got)
                except Exception:
                    pass
            return
        if not hmac.compare_digest(got, self.pin):
            try:
                sock.close()
            except Exception:
                pass
            raise TransportError(
                f"server certificate pin mismatch (expected {self.pin[:16]}…, "
                f"got {got[:16]}…) - refusing to talk to this server")

    # ------------------------------------------------------------------ request
    def request(self, method: str, path: str, body: dict | None = None,
                signed: bool = True, timeout: int | None = None) -> dict:
        url = self.base_url + path
        raw = json.dumps(body).encode() if body is not None else b""
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "pcc-agent/1", "Connection": "close"}
        if signed:
            if not (self.agent_id and self.secret):
                raise TransportError("agent is not enrolled")
            ts = int(time.time())
            nonce = new_nonce()
            headers.update({
                "X-PCC-Agent": self.agent_id,
                "X-PCC-Ts": str(ts),
                "X-PCC-Nonce": nonce,
                "X-PCC-Sig": sign(self.secret, method, path, ts, nonce, raw),
            })
        conn = None
        status = 0
        data = b""
        try:
            conn, parts = self._make_conn(url)
            if timeout:
                try:
                    conn.timeout = timeout
                except Exception:
                    pass
            conn.connect()
            if isinstance(conn, http.client.HTTPSConnection) and conn.sock is not None:
                self._verify_peer_pin(conn.sock)
            qpath = parts.path + (("?" + parts.query) if parts.query else "")
            conn.request(method.upper(), qpath, body=raw or None, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            data = resp.read()
        except TransportError:
            raise
        except (socket.timeout, TimeoutError):
            raise TransportError("request timed out", status=0)
        except ssl.SSLError as e:
            raise TransportError(f"TLS error: {e}", status=0)
        except (ConnectionError, OSError) as e:
            raise TransportError(f"network error: {e}", status=0)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        if status == 204 or not data:
            return {}
        try:
            payload = json.loads(data)
        except Exception:
            raise TransportError(
                f"invalid JSON from server (HTTP {status})", status=status,
                payload={"raw": data[:400].decode("utf-8", "replace")})
        if status >= 400:
            msg = "server error"
            if isinstance(payload, dict):
                msg = (payload.get("error") or {}).get("message") or msg
            raise TransportError(f"HTTP {status}: {msg}", status=status, payload=payload)
        return payload

    # ------------------------------------------------------------------ verbs
    def get(self, path: str, **kw) -> dict:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw) -> dict:
        return self.request("POST", path, body if body is not None else {}, **kw)
