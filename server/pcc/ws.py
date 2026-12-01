"""Minimal server-side RFC 6455 WebSocket (stdlib only).

Scope is deliberately small: handshake, masked client frames, fragmentation,
ping/pong, close and a hard frame-size cap.  No extensions, no
permessage-deflate, no client-side implementation.  ~200 lines.

The parts that matter for a terminal and that are easy to get wrong:

  * client frames MUST be masked, server frames MUST NOT be;
  * RSV1-3 must be zero (we never negotiate an extension);
  * control frames must be unfragmented and <= 125 bytes;
  * a fragmented message is only complete on the final continuation frame and
    the assembled size is capped (a loop of small frames is also a DoS);
  * a close frame must be echoed with the same status code, and the payload
    may be empty or >= 2 bytes (1 byte is a protocol error);
  * the handshake response must contain exactly the 101 status plus
    Upgrade/Connection/Sec-WebSocket-Accept (and the negotiated subprotocol).
"""
from __future__ import annotations

import base64
import hashlib
import struct
import threading

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
VALID_OPCODES = frozenset({OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG})
CONTROL_OPCODES = frozenset({OP_CLOSE, OP_PING, OP_PONG})
MAX_FRAME = 1 << 20          # 1 MiB hard cap, we never need more for a terminal
MAX_MESSAGE = 2 << 20        # assembled fragmented message cap
MAX_CONTROL = 125            # RFC 6455 §5.5


class WSError(Exception):
    """握手/协议错误（调用方应当用 1002 关闭连接）。"""


class WSProtocolError(WSError):
    """对端违反 RFC 6455。"""


def accept_key(key: str) -> str:
    """RFC 6455 section 4.2.2 response key."""
    return base64.b64encode(hashlib.sha1(key.encode("ascii", "replace") +
                                        GUID).digest()).decode("ascii")


def _read_exact(rfile, n: int) -> bytes:
    """Read exactly n bytes; short read == peer closed (partial frame across
    reads is handled by the buffered reader blocking until n bytes arrive)."""
    if n == 0:
        return b""
    chunks = []
    got = 0
    while got < n:
        data = rfile.read(n - got)
        if not data:
            raise EOFError("websocket peer closed")
        chunks.append(data)
        got += len(data)
    return b"".join(chunks)


def read_frame(rfile):
    """Return ``(fin, opcode, payload)`` for one client frame.

    Raises ``WSProtocolError`` on any RFC 6455 violation, ``EOFError`` when the
    peer closed the TCP stream.
    """
    b0, b1 = _read_exact(rfile, 2)
    fin = bool(b0 & 0x80)
    if b0 & 0x70:
        raise WSProtocolError("reserved bits are set but no extension is negotiated")
    opcode = b0 & 0x0F
    if opcode not in VALID_OPCODES:
        raise WSProtocolError(f"unsupported opcode {opcode:#x}")
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _read_exact(rfile, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _read_exact(rfile, 8))[0]
        if length >> 63:
            raise WSProtocolError("invalid 64-bit payload length (MSB set)")
    if not (b1 & 0x80):
        raise WSProtocolError("client frame is not masked")
    if opcode in CONTROL_OPCODES:
        if not fin:
            raise WSProtocolError("control frames must not be fragmented")
        if (b1 & 0x7F) >= 126:
            # 控制帧禁止使用 126/127 扩展长度（§5.5）
            raise WSProtocolError("control frame must use a 7-bit length")
        if length > MAX_CONTROL:
            raise WSProtocolError(
                f"control frame payload too large: {length} > {MAX_CONTROL}")
    if length > MAX_FRAME:
        raise WSProtocolError(f"frame too large: {length} > {MAX_FRAME}")
    mask = _read_exact(rfile, 4)
    if length == 0:
        return fin, opcode, b""
    raw = _read_exact(rfile, length)
    # 用整数异或做掩码还原（比逐字节 Python 循环快得多，仍是标准库）
    key = (mask * (length // 4 + 1))[:length]
    payload = (int.from_bytes(raw, "big") ^
               int.from_bytes(key, "big")).to_bytes(length, "big")
    return fin, opcode, payload


def encode_frame(opcode: int, payload: bytes = b"", fin: bool = True) -> bytes:
    """Server -> client frame: never masked."""
    payload = payload or b""
    if opcode not in VALID_OPCODES:
        raise ValueError(f"cannot encode opcode {opcode:#x}")
    if opcode in CONTROL_OPCODES:
        if not fin:
            raise ValueError("control frames must not be fragmented")
        if len(payload) > MAX_CONTROL:
            raise ValueError(f"control frame payload too large: {len(payload)}")
    n = len(payload)
    if n > MAX_FRAME:
        raise ValueError(f"frame too large: {n}")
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


def _valid_close_code(code: int) -> bool:
    """RFC 6455 §7.4: 1000-1011 minus the reserved 1004/1005/1006, or 3000-4999."""
    if code in (1004, 1005, 1006):
        return False
    return 1000 <= code <= 1011 or 3000 <= code <= 4999


def _check_utf8(payload: bytes) -> None:
    """文本帧必须是合法 UTF-8（否则按 RFC 6455 §8.1 关闭连接）。"""
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        raise WSProtocolError("text frame is not valid UTF-8") from None


# --------------------------------------------------------------------------- handshake
def _header(handler, name: str) -> str:
    """Read a header from an HTTPMessage or a plain dict (case-insensitive)."""
    headers = getattr(handler, "headers", None) or {}
    try:
        val = headers.get(name)
    except Exception:  # noqa: BLE001
        val = None
    if val is None:
        try:
            val = headers.get(name.lower())
        except Exception:  # noqa: BLE001
            val = None
    return (val or "").strip()


def _tokens(value: str) -> list[str]:
    return [p.strip().lower() for p in value.split(",") if p.strip()]


def handshake(handler, subprotocol: str | None = None) -> str | None:
    """Validate the upgrade request and send the 101 response (caller checks auth).

    Returns the selected subprotocol (None when the client did not offer it).
    """
    if _header(handler, "Upgrade").lower() != "websocket":
        raise WSProtocolError("missing Upgrade: websocket")
    if "upgrade" not in _tokens(_header(handler, "Connection")):
        raise WSProtocolError("missing Connection: Upgrade")
    if _header(handler, "Sec-WebSocket-Version") != "13":
        raise WSProtocolError("unsupported websocket version (need 13)")
    key = _header(handler, "Sec-WebSocket-Key")
    if not key:
        raise WSProtocolError("missing Sec-WebSocket-Key")
    try:
        raw = base64.b64decode(key.encode("ascii"), validate=True)
    except Exception:  # noqa: BLE001
        raise WSProtocolError("Sec-WebSocket-Key is not valid base64") from None
    if len(raw) != 16:
        raise WSProtocolError("Sec-WebSocket-Key must decode to 16 bytes")

    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept_key(key))
    selected = None
    offered = _tokens(_header(handler, "Sec-WebSocket-Protocol"))
    if subprotocol and subprotocol.lower() in offered:
        selected = subprotocol
        handler.send_header("Sec-WebSocket-Protocol", selected)
    handler.end_headers()
    return selected


# --------------------------------------------------------------------------- connection
class WSConn:
    """One upgraded connection. recv() hides fragmentation and control frames."""

    def __init__(self, sock, rfile):
        self.sock = sock
        self.rfile = rfile
        self._lock = threading.Lock()
        self.closed = False
        self.close_sent = None
        self.send_failed = False

    # ------------------------------------------------------------------ send
    def _send(self, data: bytes) -> None:
        with self._lock:
            if self.closed:
                return
            try:
                self.sock.sendall(data)
            except OSError:
                # 对端已走：不要把异常抛回 PTY 读线程，让 recv() 去发现 EOF
                self.send_failed = True
                self.closed = True

    def send_binary(self, payload: bytes) -> None:
        if payload:
            self._send(encode_frame(OP_BINARY, payload))

    def send_text(self, text: str) -> None:
        self._send(encode_frame(OP_TEXT, text.encode("utf-8")))

    def send_close(self, code: int = 1000, reason: str = "") -> None:
        if not _valid_close_code(int(code)):
            code = 1000
        body = struct.pack("!H", int(code)) + reason.encode("utf-8")[:123]
        with self._lock:
            if self.closed:
                return
            self.closed = True
            self.close_sent = int(code)
            try:
                self.sock.sendall(encode_frame(OP_CLOSE, body))
            except OSError:
                self.send_failed = True

    # ------------------------------------------------------------------ recv
    def recv(self):
        """Return ``('text'|'binary'|'close', payload)``.

        Control frames are handled in place: PING is answered with PONG,
        PONG is ignored, CLOSE is echoed (same code) and returned.
        """
        frag_op = None
        fragments: list[bytes] = []
        total = 0
        while True:
            fin, op, payload = read_frame(self.rfile)
            if op == OP_PING:
                self._send(encode_frame(OP_PONG, payload))
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                self._handle_close(payload)
                return "close", payload
            if op in (OP_TEXT, OP_BINARY):
                if frag_op is not None:
                    raise WSProtocolError(
                        "new data frame while a fragmented message is open")
                if len(payload) > MAX_MESSAGE:
                    raise WSProtocolError("message too large")
                if fin:
                    if op == OP_TEXT:
                        _check_utf8(payload)
                        return "text", payload
                    return "binary", payload
                frag_op, fragments, total = op, [payload], len(payload)
                continue
            if op == OP_CONT:
                if frag_op is None:
                    raise WSProtocolError("continuation without a start frame")
                total += len(payload)
                if total > MAX_MESSAGE:
                    raise WSProtocolError("message too large")
                fragments.append(payload)
                if fin:
                    data = b"".join(fragments)
                    if frag_op == OP_TEXT:
                        _check_utf8(data)
                        return "text", data
                    return "binary", data
                continue
            raise WSProtocolError(f"unsupported opcode {op:#x}")

    def _handle_close(self, payload: bytes) -> None:
        """Echo the peer's close code; invalid payloads are a protocol error."""
        if not payload:
            self.send_close(1000, "")
            return
        if len(payload) == 1:
            raise WSProtocolError("close frame payload must be empty or >= 2 bytes")
        code = struct.unpack("!H", payload[:2])[0]
        if not _valid_close_code(code):
            raise WSProtocolError(f"invalid close code {code}")
        self.send_close(code, "")
