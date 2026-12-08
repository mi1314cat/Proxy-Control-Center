"""WebSocket + PTY 端到端测试（真实 HTTP 服务器 → 101 升级 → 双向终端）。

这条链路是 Phase 3 的核心：网页里必须能真实操作原项目交互菜单。
测试使用一个临时 demo manifest（pty 指向 /tmp 下的演示脚本），
不触碰真实 manifest，也不启动任何原项目菜单。
"""
import base64
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

DEMO_SCRIPT = r"""#!/bin/bash
printf "\033[36m=== Demo Menu ===\033[0m\n"
printf "1) create\n2) quit\n"
printf "choose: "
read c
case "$c" in
  1) printf "\nname: "; read n; printf "\033[32m[OK] created %s\033[0m\n" "$n";;
  *) echo bye;;
esac
exit 0
"""

DEMO_MANIFEST = {
    "manifest_version": 1,
    "project": {
        "id": "demo", "kind": "kernel", "name": "Demo",
        "repository": "https://example.invalid/demo", "summary": "pty ws demo",
        "roles": {"server": {"supported": True, "install_dir": "/tmp",
                             "config_path": "/tmp", "service_name": "",
                             "protocols": ["demo"]},
                  "client": {"supported": False, "protocols": []}},
        "capabilities": {}, "version_detection": {},
        "protocols": {"server": ["demo"], "client": []},
    },
    "actions": [{
        "id": "node.create", "title": "Demo menu", "role": "server",
        "group": "nodes", "risk": "low", "confidence": "verified", "params": {},
        "exec": {"kind": "pty", "path": "", "args": [], "steps": [], "env": {},
                 "initial_wait": 0.5},
    }, {
        "id": "core.uninstall.server", "title": "Demo uninstall", "role": "server",
        "group": "lifecycle", "risk": "critical", "requires_confirm": True,
        "confidence": "experimental", "params": {},
        "exec": {"kind": "pty", "path": "", "args": [], "steps": [], "env": {},
                 "initial_wait": 0.5},
    }],
}


class _MiniWSClient:
    """最小 RFC6455 客户端（客户端帧必须 mask）。"""

    def __init__(self, port, path, cookie):
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        req = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               f"Cookie: {cookie}\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        self.status_line = buf.split(b"\r\n")[0].decode("latin-1")

    def send(self, opcode: int, payload: bytes):
        hdr = bytes([0x80 | opcode])
        ln = len(payload)
        mask = os.urandom(4)
        if ln < 126:
            hdr += bytes([0x80 | ln])
        elif ln < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack("!H", ln)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack("!Q", ln)
        self.sock.sendall(hdr + mask +
                          bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _rd(self, n):
        b = b""
        while len(b) < n:
            c = self.sock.recv(n - len(b))
            if not c:
                return None
            b += c
        return b

    def recv(self):
        h = self._rd(2)
        if not h:
            return None
        op = h[0] & 0x0F
        ln = h[1] & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", self._rd(2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", self._rd(8))[0]
        return op, self._rd(ln)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class WebSocketPtyE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.mkdtemp()
        cls.tmp = d
        script = os.path.join(d, "demo_menu.sh")
        with open(script, "w") as fh:
            fh.write(DEMO_SCRIPT)
        os.chmod(script, 0o755)
        mandir = os.path.join(d, "manifests")
        os.makedirs(os.path.join(mandir, "projects"))
        man = json.loads(json.dumps(DEMO_MANIFEST))
        for a in man["actions"]:
            a["exec"]["path"] = script
        with open(os.path.join(mandir, "projects", "demo.json"), "w") as fh:
            json.dump(man, fh)

        os.environ.update(PCC_DATA_DIR=d, PCC_ETC_DIR=os.path.join(d, "etc"),
                          PCC_ROOT=ROOT, PCC_MANIFESTS=mandir,
                          PCC_ROLE="server",
                          PCC_TLS_CERT="", PCC_TLS_KEY="")
        # 连 `pcc` 包本身一起清掉：只删 `pcc.*` 子模块会留下半清除的包对象，
        # `from pcc.config import CONFIG` 可能拿回**上一轮**（PCC_ROLE 为空时导入的）
        # 模块，于是 main.build() 报 "invalid PCC_ROLE=''" 并 SystemExit(4) ——
        # 这个 SystemExit 在 setUpClass 里会直接杀掉整个 unittest 进程，
        # 一次顺序变化就把全量结果全吃掉（2026-12-08 复现）。
        for mod in [m for m in list(sys.modules)
                    if m == "main" or m == "pcc" or m.startswith("pcc.")]:
            del sys.modules[mod]
        import main as M  # noqa: E402
        cls.ctx = M.build()
        if cls.ctx.auth.user_count() == 0:
            cls.ctx.auth.create_user("admin", "Verify-2026!x")
        app = M.build_app(cls.ctx)
        from pcc.web import _Server  # noqa: E402
        cls.srv = _Server(("127.0.0.1", 8793), app)
        cls.port = 8793
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        time.sleep(0.4)
        st, login, ck = cls._call("/api/auth/login",
                                  {"username": "admin", "password": "Verify-2026!x"})
        cls.csrf = login["csrf"]
        sess = next(c for c in ck if c.startswith("pcc_session_v2=")
                    and "Max-Age=0" not in c)
        cls.cookie = sess.split(";")[0]
        st, host, _ = cls._call("/api/hosts", {"name": "localbox",
                                               "address": "127.0.0.1"},
                                cls.cookie, cls.csrf)
        cls.host_id = host["id"]

    @classmethod
    def tearDownClass(cls):
        try:
            cls.srv.shutdown()
        except Exception:
            pass

    @classmethod
    def _call(cls, path, body=None, cookie=None, csrf=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}", method="POST",
            data=(json.dumps(body).encode() if body is not None else None))
        req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        if csrf:
            req.add_header("X-CSRF-Token", csrf)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read() or b"{}"), \
                    (r.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), []

    # ------------------------------------------------------------------ tests
    def test_non_pty_action_denied(self):
        st, body, _ = self._call("/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "no.such"}, self.cookie, self.csrf)
        self.assertEqual(st, 403)
        self.assertEqual(body["error"]["code"], "pty_denied")

    def test_ws_handshake_and_interactive_input(self):
        st, sess, _ = self._call("/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        ws = _MiniWSClient(self.port, sess["ws"], self.cookie)
        try:
            self.assertIn("101", ws.status_line)
            out = b""
            sent1 = sent2 = False
            t0 = time.time()
            while time.time() - t0 < 15:
                fr = ws.recv()
                if fr is None:
                    break
                op, data = fr
                if op in (1, 2):
                    out += data
                    if not sent1 and b"choose:" in out:
                        ws.send(1, json.dumps({"t": "input", "data": "1\n"}).encode())
                        sent1 = True
                    elif not sent2 and b"name:" in out:
                        ws.send(1, json.dumps({"t": "input",
                                               "data": "mynode\n"}).encode())
                        sent2 = True
                    elif b"[OK] created mynode" in out:
                        break
                elif op == 8:
                    break
            text = out.decode("utf-8", "replace")
            self.assertIn("Demo Menu", text)
            self.assertIn("\x1b[36m", text, "ANSI 被剥掉了")
            self.assertIn("[OK] created mynode", text,
                          f"交互未完成，输出: {text[-300:]!r}")
        finally:
            ws.close()

    def test_requires_confirm_is_enforced(self):
        """高风险 pty 动作必须带 confirm，不能从终端绕过确认。"""
        # 用真实 manifest 里的一个 requires_confirm pty 动作（hysteria2 卸载）
        st, body, _ = self._call("/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "core.uninstall.server"},
                                 self.cookie, self.csrf)
        self.assertEqual(st, 428, body)
        self.assertEqual(body["error"]["code"], "confirmation_required")

    def test_disabled_host_rejected(self):
        import sqlite3
        # 直接改库把主机禁用（同进程，无 WAL 冲突）
        c = sqlite3.connect(self.ctx.cfg.db_path)
        c.execute("UPDATE hosts SET enabled=0 WHERE id=?", (self.host_id,))
        c.commit(); c.close()
        try:
            st, body, _ = self._call("/api/pty/sessions",
                                     {"host_id": self.host_id, "project_id": "demo",
                                      "action_id": "node.create"},
                                     self.cookie, self.csrf)
            self.assertEqual(st, 403)
            self.assertEqual(body["error"]["code"], "host_disabled")
        finally:
            c = sqlite3.connect(self.ctx.cfg.db_path)
            c.execute("UPDATE hosts SET enabled=1 WHERE id=?", (self.host_id,))
            c.commit(); c.close()

    def test_ticket_is_one_shot(self):
        st, sess, _ = self._call("/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200)
        first = _MiniWSClient(self.port, sess["ws"], self.cookie)
        try:
            self.assertIn("101", first.status_line)
        finally:
            first.close()
        # 同一 ticket 再用必须 403
        second = _MiniWSClient(self.port, sess["ws"], self.cookie)
        try:
            self.assertIn("403", second.status_line)
        finally:
            second.close()


if __name__ == "__main__":
    unittest.main()
