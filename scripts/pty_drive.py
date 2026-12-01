#!/usr/bin/env python3
"""用标准库驱动 PCC 的网页终端（RFC6455 客户端），用来验收「原项目交互菜单」。

它做四件事：登录 → 建 PTY 会话 → 连 WebSocket → 按顺序发送按键并记录原始输出。
适合在服务器上直接跑通验收（不需要浏览器）。

用法:
  python3 scripts/pty_drive.py BASE HOST PROJECT/ACTION [首屏等待秒] [按键...]

  例：打开 rn 的 xray 节点菜单并立刻返回（安全，不改状态）
    python3 scripts/pty_drive.py http://127.0.0.1:8790 HOST_ID xray/node.delete 5 '0\n'
  例：真删除一个测试节点（会改目标机！）
    python3 scripts/pty_drive.py ... xray/node.delete 5 '3\n' '9\n' 'yes\n'

环境变量：PCC_USER / PCC_PASS（默认 admin / Pcc-SelfTest-2026!x）。

流程:
  1) 登录拿 Cookie + CSRF
  2) POST /api/pty/sessions（高风险动作需要 confirm=action_id）拿 ticket
  3) 手写 RFC6455 握手连 /ws/pty?ticket=...
  4) 收 2.5s 输出 → 打印 ANSI 剥掉的菜单 → 依次发 TICK（默认 [b"\x03"]）
"""
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import time
import base64
import urllib.parse
import urllib.request

BASE = sys.argv[1].rstrip("/")
HOST_ID = sys.argv[2]
ACTION = sys.argv[3]
WAIT = float(sys.argv[4]) if len(sys.argv) > 4 else 2.5
TICKS = [t.encode().decode("unicode_escape").encode("latin1") for t in sys.argv[5:]] or [b"\x03"]
USER = os.environ.get("PCC_USER", "admin")
PW = os.environ.get("PCC_PASS", "Pcc-SelfTest-2026!x")

ANSI = re.compile(rb"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>]")


class Http:
    def __init__(self, base):
        self.base = base
        self.cookies = {}
        self.csrf = ""
        self.last_csrf = ""

    def urlopen(self, req):
        ctx = None
        if self.base.startswith("https://"):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return urllib.request.urlopen(req, timeout=30, context=ctx)

    def call(self, method, path, body=None, raw=False, _retry=2):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.cookies:
            req.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        if self.csrf:
            req.add_header("X-CSRF-Token", self.csrf)
        try:
            resp = self.urlopen(req)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            if _retry and e.code in (401, 403):
                self.call("POST", "/api/auth/login", {"username": USER, "password": PW})
                self.csrf = self.last_csrf
                return self.call(method, path, body, raw, _retry - 1)
            raise SystemExit(f"{method} {path} -> HTTP {e.code}: {detail}")
        with resp as r:
            for v in (r.headers.get_all("Set-Cookie") or []):
                pair = v.split(";")[0]
                if "=" in pair:
                    ck, cv = pair.split("=", 1)
                    self.cookies[ck.strip()] = cv.strip()
            payload = r.read()
        data = payload if raw else json.loads(payload.decode())
        if isinstance(data, dict) and data.get("csrf"):
            self.last_csrf = data["csrf"]
        return data


def ws_connect(host, port, path, tls: bool, cookie):
    sock = socket.create_connection((host, port), timeout=20)
    if tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        sock = ctx.wrap_socket(sock, server_hostname=host)
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
           f"Sec-WebSocket-Version: 13\r\nCookie: {cookie}\r\n\r\n")
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise SystemExit("handshake failed: connection closed")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    status = head.split(b"\r\n")[0].decode()
    if "101" not in status:
        raise SystemExit(f"handshake rejected: {status}")
    return sock, rest


def send_frame(sock, data: bytes, opcode: int = 0x1):
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    header = bytes([0x80 | opcode])
    n = len(data)
    if n < 126:
        header += bytes([0x80 | n])
    elif n < 65536:
        header += bytes([0x80 | 126]) + n.to_bytes(2, "big")
    else:
        header += bytes([0x80 | 127]) + n.to_bytes(8, "big")
    sock.sendall(header + mask + masked)


def recv_frames(sock, budget: float):
    """收帧直到超时；返回 (文本列表, 是否收到 exit)。"""
    out, closed = [], False
    end = time.time() + budget
    sock.settimeout(0.3)
    buf = b""
    while time.time() < end:
        try:
            chunk = sock.recv(65536)
        except (socket.timeout, TimeoutError):
            continue
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        while len(buf) >= 2:
            b0, b1 = buf[0], buf[1]
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            off = 2
            if length == 126:
                if len(buf) < 4:
                    break
                length = int.from_bytes(buf[2:4], "big")
                off = 4
            elif length == 127:
                if len(buf) < 10:
                    break
                length = int.from_bytes(buf[2:10], "big")
                off = 10
            if len(buf) < off + length:
                break
            payload, buf = buf[off:off + length], buf[off + length:]
            if opcode == 0x8:
                closed = True
            elif opcode in (0x1, 0x2):
                out.append(payload.decode("utf-8", "replace"))
    return out, closed


def main():
    http = Http(BASE)
    login = http.call("POST", "/api/auth/login", {"username": USER, "password": PW})
    http.csrf = login["csrf"]
    http.last_csrf = login["csrf"]
    # ACTION 支持 "action_id" 或 "project/action_id"（同名动作跨内核时必须区分）
    want_proj, _, want_act = ACTION.rpartition("/") if "/" in ACTION else ("", "", ACTION)
    acts = http.call("GET", f"/api/pty/actions?host_id={HOST_ID}")["actions"]
    hit = next((a for a in acts
                if a["action_id"] == want_act and (not want_proj or a["project_id"] == want_proj)),
               None)
    if hit is None:
        raise SystemExit(f"{ACTION} not offered for this host")
    body = {"host_id": HOST_ID, "project_id": hit["project_id"],
            "action_id": want_act, "role": hit["role"], "params": json.loads(
                os.environ.get("PCC_PTY_PARAMS", "{}") or "{}"),
            "cols": 100, "rows": 30}
    if hit["requires_confirm"]:
        body["confirm"] = want_act
    sess = http.call("POST", "/api/pty/sessions", body)
    print(f"session={sess.get('session_id')} ticket={str(sess.get('ticket'))[:8]}… "
          f"ws={sess.get('ws')}")
    url = urllib.parse.urlsplit(BASE)
    cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
    sock, _rest = ws_connect(url.hostname, url.port or (443 if url.scheme == "https" else 80),
                             sess["ws"], url.scheme == "https", cookie)
    text, _ = recv_frames(sock, WAIT)
    joined = ANSI.sub(b"", "".join(text).encode("utf-8", "replace")).decode("utf-8", "replace")
    print("---- 原始输出（未截断） ----")
    print(repr(joined[:800]))
    print("---- 原始菜单输出 ----")
    for line in joined.replace("\r", "").splitlines():
        s = line.rstrip()
        if s:
            print("  | " + s[:120])
    for i, tick in enumerate(TICKS):
        print(f"---- 发送 {tick!r} ----")
        send_frame(sock, tick, opcode=0x2)   # 二进制帧 = 原始按键字节（xterm.js 同款）
        text, closed = recv_frames(sock, 3.0)
        joined = ANSI.sub(b"", "".join(text).encode("utf-8", "replace")).decode("utf-8", "replace")
        for line in joined.replace("\r", "").splitlines()[-12:]:
            s = line.rstrip()
            if s:
                print("  | " + s[:120])
        if closed:
            break
    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
