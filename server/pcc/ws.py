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

Cross-site WebSocket hijacking is checked **here**, not per route:
``check_origin()`` is invoked by the HTTP framework before any ws route runs
(so a hostile Origin never burns a one-shot PTY ticket) and once more inside
``handshake()``. ``Origin: null`` is always refused; same-origin is decided by
comparing the Origin host against Host/X-Forwarded-Host/X-Real-Host,
``PCC_PUBLIC_BASE_URL`` and any extra ``PCC_ALLOWED_ORIGINS`` entries.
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


class OriginDenied(WSError):
    """Origin 不在同源白名单里（CSWSH）。调用方应当回 403 而不是 400。"""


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
    """Read a header from an HTTPMessage, a plain dict, or a handler with ``.headers``.

    ``check_origin()`` 接收的是「headers 对象」本身（dict / HTTPMessage），
    而 ``handshake()`` 接收的是 handler；两种形态都要认。
    """
    headers = handler if hasattr(handler, "get") else (
        getattr(handler, "headers", None) or {})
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


# --------------------------------------------------------------------------- origin
#: ``Origin: null`` 是"沙箱 iframe / file:// / 一部分非浏览器客户端"的取值。
#: 它不代表同源，也不带任何可比对的主机名 —— 一律拒绝（CSWSH 的典型入口就是它）。
NULL_ORIGIN = "null"

#: 反代常见的"原始 Host"头。反代把 Host 改写成上游地址时，真正的对外域名在
#: 这些头里；只比 Host 会把合法的同源升级判成跨站（表现为终端打不开）。
HOST_HEADERS = ("host", "x-forwarded-host", "x-real-host")


def _host_key(value: str) -> str:
    """把 ``host[:port]`` / ``https://host[:port]`` 归一成 ``host``（小写、去端口）。"""
    v = (value or "").strip().lower()
    if not v:
        return ""
    if "//" in v:
        try:
            from urllib.parse import urlsplit
            v = (urlsplit(v).hostname or "").lower()
        except ValueError:
            return ""
    else:
        host, sep, port = v.rpartition(":")
        if sep and port.isdigit():
            v = host
    return v.strip("[]").rstrip(".")


def allowed_origins() -> set[str]:
    """``PCC_ALLOWED_ORIGINS`` 里追加的额外来源（逗号分隔，主机或完整 origin）。

    用途：面板/反代部署在**另一个域名**上（例如前端走 CDN、后端直连 IP），
    或者在自动化测试里显式放行。默认空集合 —— 默认只认同源。
    """
    try:
        from .config import CONFIG
        raw = (getattr(CONFIG, "allowed_origins", "") or "")
    except Exception:  # noqa: BLE001 —— 配置不可读时退回"只认同源"
        return set()
    out = set()
    for part in raw.replace(";", ",").split(","):
        key = _host_key(part)
        if key:
            out.add(key)
    return out


def check_origin(headers) -> tuple[bool, str]:
    """WebSocket 升级的 Origin 校验（CSWSH 防护，**框架层统一执行**）。

    ``headers`` 可以是 ``BaseHTTPRequestHandler.headers``（HTTPMessage）或普通
    dict；``_header()`` 两种都认。

    规则：
      1. 没有 ``Origin`` → 放行（非浏览器客户端；有意的可用性取舍，见
         ``docs/05-known-issues.md``）。浏览器发 WS 一定带 Origin。
      2. ``Origin: null`` / 非法 URL / 没有主机名 → 拒绝。
      3. 回环地址（``127.0.0.1``/``localhost``/``::1``）→ 放行：本机直连、
         本机测试、``ssh -L`` 转发都走这条路。
      4. 否则 ``Origin`` 的主机必须命中「同源候选集合」之一：
         Host / X-Forwarded-Host / X-Real-Host、``PCC_PUBLIC_BASE_URL`` 的主机、
         ``PCC_ALLOWED_ORIGINS`` 追加项。
    返回 ``(是否放行, 原因)``；原因只用于日志/错误信息，不含凭据。
    """
    origin = _header(headers, "Origin")
    if not origin:
        return True, "no origin header"
    if origin.strip().lower() == NULL_ORIGIN:
        return False, "origin is 'null'"
    from urllib.parse import urlsplit
    try:
        u = urlsplit(origin)
    except ValueError:
        return False, "origin is not a valid URL"
    hostname = (u.hostname or "").lower()
    if not hostname:
        return False, "origin has no host"
    if hostname in ("127.0.0.1", "localhost", "::1"):
        return True, "loopback"
    cands: set[str] = set()
    for name in HOST_HEADERS:
        raw = (_header(headers, name) or "").strip()
        if raw:
            cands.add(_host_key(raw.split(",")[0]))
    try:
        from .config import CONFIG
        public = (getattr(CONFIG, "public_base_url", "") or "").strip()
    except Exception:  # noqa: BLE001
        public = ""
    if public:
        cands.add(_host_key(public))
    cands |= allowed_origins()
    cands.discard("")
    if hostname.rstrip(".") in cands:
        return True, "same origin"
    return False, f"origin {hostname!r} is not in {sorted(cands)}"


def handshake(handler, subprotocol: str | None = None) -> str | None:
    """Validate the upgrade request and send the 101 response (caller checks auth).

    Returns the selected subprotocol (None when the client did not offer it).

    Origin 校验在这里**再查一次**（第一道在 ``web.App`` 分发前的框架层，
    见 ``web._Handler._try_ws``）：手里有 ``handler`` 的调用方即使绕过框架
    直接握手，也不会漏掉 CSWSH 这道闸。
    """
    ok, why = check_origin(getattr(handler, "headers", None))
    if not ok:
        raise OriginDenied(f"bad origin: {why}")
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
