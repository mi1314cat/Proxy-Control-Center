"""Minimal server-side RFC 6455 WebSocket (stdlib only).

Scope is deliberately small: handshake, masked client frames, fragmentation,
ping/pong, close and a hard frame-size cap.  No extensions, no permessage-deflate,
no client-side implementation.  ~150 lines.
"""
from __future__ import annotations

import base64
import hashlib
import struct
import threading

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MAX_FRAME = 1 << 20          # 1 MiB hard cap, we never need more for a terminal
MAX_MESSAGE = 2 << 20


class WSError(Exception):
    pass


def accept_key(key: str) -> str:
    """RFC 6455 section 4.2.2 response key."""
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + GUID).digest()).decode("ascii")


def _read_exact(rfile, n: int) -> bytes:
    data = rfile.read(n)
    if data is None or len(data) != n:
        raise EOFError("websocket peer closed")
    return data


def read_frame(rfile):
    """Return (fin, opcode, payload). Client frames MUST be masked."""
    b0, b1 = _read_exact(rfile, 2)
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _read_exact(rfile, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _read_exact(rfile, 8))[0]
        if length >> 63:
            raise WSError("invalid 64-bit payload length")
    if not (b1 & 0x80):
        raise WSError("client frame is not masked")
    if length > MAX_FRAME:
        raise WSError(f"frame too large: {length}")
    mask = _read_exact(rfile, 4)
    if length:
        raw = bytearray(_read_exact(rfile, length))
        # XOR with the 4-byte mask (fast enough for terminal-sized frames)
        for i in range(length):
            raw[i] ^= mask[i & 3]
        payload = bytes(raw)
    else:
        payload = b""
    return fin, opcode, payload


def encode_frame(opcode: int, payload: bytes = b"", fin: bool = True) -> bytes:
    """Server -> client frame: never masked."""
    n = len(payload)
    head = bytearray([(0x80 if fin else 0) | opcode])
    if n < 126:
        head.append(n)
    elif n < 65536:
        head.append(126)
        head += struct.pack("!H", n)
    else:
        head.append(127)
        head += struct.pack("!Q", n)
    return bytes(head) + payload


def handshake(handler, subprotocol: str | None = None) -> None:
    """Validate the upgrade request and send the 101 response (caller checks auth)."""
    if (handler.headers.get("Upgrade") or "").lower() != "websocket":
        raise WSError("missing Upgrade: websocket")
    if "upgrade" not in (handler.headers.get("Connection") or "").lower():
        raise WSError("missing Connection: Upgrade")
    if (handler.headers.get("Sec-WebSocket-Version") or "") != "13":
        raise WSError("unsupported websocket version")
    key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if not key:
        raise WSError("missing Sec-WebSocket-Key")
    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept_key(key))
    offered = [p.strip() for p in (handler.headers.get("Sec-WebSocket-Protocol") or "").split(",")]
    if subprotocol and subprotocol in offered:
        handler.send_header("Sec-WebSocket-Protocol", subprotocol)
    handler.end_headers()


class WSConn:
    """One upgraded connection. recv() hides fragmentation and control frames."""

    def __init__(self, sock, rfile):
        self.sock = sock
        self.rfile = rfile
        self._lock = threading.Lock()
        self.closed = False

    def _send(self, data: bytes) -> None:
        with self._lock:
            if self.closed:
                return
            self.sock.sendall(data)

    def send_binary(self, payload: bytes) -> None:
        if payload:
            self._send(encode_frame(OP_BINARY, payload))

    def send_text(self, text: str) -> None:
        self._send(encode_frame(OP_TEXT, text.encode("utf-8")))

    def send_close(self, code: int = 1000, reason: str = "") -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.sock.sendall(encode_frame(OP_CLOSE, struct.pack("!H", code) + reason.encode()))
            except OSError:
                pass

    def recv(self):
        """Return ('text'|'binary'|'close', payload). Pings are answered in place."""
        fragments: list[bytes] = []
        frag_op = None
        total = 0
        while True:
            fin, op, payload = read_frame(self.rfile)
            if op == OP_PING:
                self._send(encode_frame(OP_PONG, payload))
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                self.send_close()
                return "close", payload
            if op in (OP_TEXT, OP_BINARY):
                if frag_op is not None:
                    raise WSError("interleaved data frames")
                if fin:
                    return ("text" if op == OP_TEXT else "binary"), payload
                frag_op, fragments, total = op, [payload], len(payload)
                continue
            if op == OP_CONT:
                if frag_op is None:
                    raise WSError("continuation without a start frame")
                fragments.append(payload)
                total += len(payload)
                if total > MAX_MESSAGE:
                    raise WSError("message too large")
                if fin:
                    data = b"".join(fragments)
                    return ("text" if frag_op == OP_TEXT else "binary"), data
                continue
            raise WSError(f"unsupported opcode {op}")
