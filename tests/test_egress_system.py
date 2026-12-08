"""系统级出网（整机代理）的三道护栏 + 救命通道 —— 逐条钉死。

用户红线（原话）：
    "我不希望 PCC 客户端这边使用了之后，我的 CC 服务器无法连接 GitHub 之类的。"

所以这里测的不是"函数返回值好看"，而是四件必须成立的事：

  1. **先验证再应用**：TCP 通不算通；必须经代理拿到 github.com 与
     raw.githubusercontent.com 的 2xx/3xx。失败要能说清卡在 DNS / TCP / PROXY / TLS / HTTP。
     → 用本机假代理（HTTP CONNECT / SOCKS5）覆盖每个阶段，不依赖外网。
  2. **写后自检 + 自动回滚**：写到 `environment.d` 里的东西**再按文件内容测一次**；
     失败则逐字节恢复写前内容，并返回 `rolled_back=True`。
  3. **文件格式的坑**：`environment.d` 不许带 `export`、`profile.d` 必须带 `export`。
     用一个"故意写坏"的写函数复现当年的 bug，断言它被自检抓住并回滚。
  4. **救命通道**：文件被写坏（乱码 / export / 被换成目录）时 `clear()` 仍然能恢复直连。

全部写入走临时根（`PCC_ETC_DIR`），**永不触碰真实 /etc**；git/npm 默认不动
（`clients={}` 显式关闭），**永不改开发者自己的 ~/.gitconfig**。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import system_egress as se  # noqa: E402


# ---------------------------------------------------------------- 假服务器
def _pipe(a: socket.socket, b: socket.socket) -> None:
    def one(src, dst):
        try:
            while True:
                chunk = src.recv(4096)
                if not chunk:
                    break
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    t = threading.Thread(target=one, args=(a, b), daemon=True)
    t.start()
    one(b, a)
    t.join(timeout=2)


class _TunnelHTTPProxy:
    """能用的 HTTP 代理（CONNECT 隧道），用来跑通"经代理 HTTP 200"的正路。"""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
            leftover = buf.split(b"\r\n\r\n", 1)[1]
            line = head.splitlines()[0]
            method, target, _ver = line.split()
            if method.upper() != "CONNECT":
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            host, _, port = target.rpartition(":")
            upstream = socket.create_connection((host, int(port)), timeout=3)
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            if leftover:
                upstream.sendall(leftover)   # CONNECT 之后紧跟的请求别丢
            _pipe(conn, upstream)
        except (OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


class _TunnelSocks5Proxy:
    """能用的 SOCKS5 代理（无认证 + 域名 CONNECT），验证 socks5 真连路径。"""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            ver, n = conn.recv(2)
            conn.recv(n)
            conn.sendall(b"\x05\x00")
            head = conn.recv(4)
            if len(head) < 4:
                return
            atyp = head[3]
            if atyp == 3:
                ln = conn.recv(1)[0]
                host = conn.recv(ln).decode()
            elif atyp == 1:
                host = socket.inet_ntoa(conn.recv(4))
            else:
                conn.sendall(b"\x05\x08\x00\x01" + b"\x00" * 6)
                return
            port = struct.unpack(">H", conn.recv(2))[0]
            upstream = socket.create_connection((host, port), timeout=3)
            conn.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
            _pipe(conn, upstream)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


class _HTTPTarget:
    """本地目标站：/ 返回 200，其它返回 404（用来验 HTTP 状态码判定）。"""

    def __init__(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                code = 200 if self.path == "/" else 404
                body = b"ok" if code == 200 else b"missing"
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        outer.hits = 0

    def close(self):
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass


class _BadProxy:
    """按脚本应答的假代理：用于 CONNECT 502 / SOCKS5 拒绝 / 200 后立刻断开。"""

    def __init__(self, reply: bytes, read_before_reply: bool = False):
        self.reply = reply
        self.read_before_reply = read_before_reply
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                if self.read_before_reply:
                    conn.settimeout(2)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                conn.sendall(self.reply)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------- 基类
class _Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pcc-egress-")
        self._old_etc = os.environ.get("PCC_ETC_DIR")
        os.environ["PCC_ETC_DIR"] = self.root
        self.paths = se.paths()
        self._patchers = [
            mock.patch.object(se, "systemd_env_present", return_value=False),
            mock.patch.object(se, "_git_get", return_value=""),
            mock.patch.object(se, "set_systemd_env", return_value=True),
            mock.patch.object(se, "unset_systemd_env", return_value=True),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        if self._old_etc is None:
            os.environ.pop("PCC_ETC_DIR", None)
        else:
            os.environ["PCC_ETC_DIR"] = self._old_etc

    # 便捷断言
    def read(self, path):
        with open(path, "rb") as fh:
            return fh.read()


def _ok_probe(host, port, scheme="http", *, targets=None, timeout=8.0):
    return {"ok": True, "stage": "http", "detail": "桩：验证通过",
            "latency_ms": 12, "results": [], "passed": 2, "total": 2}


def _fail_probe(stage: str):
    def fn(host, port, scheme="http", *, targets=None, timeout=8.0):
        return {"ok": False, "stage": stage, "detail": f"桩：卡在 {stage}",
                "latency_ms": 3, "results": [], "passed": 0, "total": 2}
    return fn


# ---------------------------------------------------------------- 1) 文件格式
class FileFormatTests(_Base):
    def test_environment_d_has_no_export_at_all(self):
        """`/etc/environment.d` 是 systemd 环境文件：**整份文件都不该出现 export**。

        （当年踩的坑：带了 export，systemd 得到的是名叫 "export https_proxy" 的变量，
        真正的 https_proxy 不存在 → 配了个寂寞。）
        """
        text = se.build_env_text("http://127.0.0.1:7890")
        self.assertNotIn("export", text)
        lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn("=", line)
            self.assertFalse(line.startswith("export"))
        env = se.parse_env_file(text)
        self.assertEqual(env["https_proxy"], "http://127.0.0.1:7890")
        self.assertEqual(env["http_proxy"], "http://127.0.0.1:7890")
        self.assertIn("192.168.0.0/16", env["no_proxy"])

    def test_profile_d_must_export(self):
        text = se.build_profile_text("http://127.0.0.1:7890")
        self.assertIn("export https_proxy=http://127.0.0.1:7890", text)
        self.assertIn("export no_proxy=", text)
        ok, why = se.check_profile_text(text)
        self.assertTrue(ok, why)

    def test_parse_rejects_export_with_line_number(self):
        with self.assertRaises(ValueError) as ctx:
            se.parse_env_file("# c\nexport https_proxy=http://x:1\n")
        self.assertIn("第 2 行", str(ctx.exception))
        self.assertIn("export", str(ctx.exception))

    def test_check_env_text_flags_missing_https_proxy(self):
        ok, why = se.check_env_text("http_proxy=http://x:1\n")
        self.assertFalse(ok)
        self.assertIn("https_proxy", why)

    def test_check_env_text_flags_bad_url(self):
        ok, why = se.check_env_text("https_proxy=socks5://x:1\n")
        self.assertFalse(ok)
        self.assertIn("https_proxy", why)

    def test_check_profile_text_flags_missing_export(self):
        ok, why = se.check_profile_text("https_proxy=http://x:1\n")
        self.assertFalse(ok)
        self.assertIn("export", why)


# ---------------------------------------------------------------- 2) 探测阶段
class ProbeStageTests(_Base):
    def test_dns_stage(self):
        """DNS 解析失败 → stage=dns。

        不能靠"随便编个域名"：本机可能装着 fake-IP 解析器（实测这台机器会把任意域名
        解析成 198.18.0.107 并连上去），那样测出来的就不是 DNS 阶段了。
        """
        def boom(*a, **kw):
            raise socket.gaierror(-2, "Name or service not known")

        with mock.patch.object(socket, "getaddrinfo", boom):
            res = se.probe_url("nonexistent.invalid", 7890, "http",
                               "https://github.com/", timeout=2)
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "dns")
        self.assertIn("无法解析", res["detail"])

    def test_tcp_stage(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        res = se.probe_url("127.0.0.1", port, "http", "https://github.com/", timeout=1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "tcp")

    def test_http_proxy_rejects_connect(self):
        bad = _BadProxy(b"HTTP/1.1 502 Bad Gateway\r\n\r\n", read_before_reply=True)
        try:
            res = se.probe_url("127.0.0.1", bad.port, "http", "https://github.com/", timeout=2)
        finally:
            bad.close()
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "proxy")
        self.assertIn("502", res["detail"])

    def test_socks5_rejects(self):
        bad = _BadProxy(b"\x05\x00\x05\x05\x00\x01" + b"\x00" * 6, read_before_reply=True)
        try:
            res = se.probe_url("127.0.0.1", bad.port, "socks5", "https://github.com/", timeout=2)
        finally:
            bad.close()
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "proxy")
        self.assertIn("refused", res["detail"].lower())

    def test_tls_stage_when_tunnel_then_close(self):
        bad = _BadProxy(b"HTTP/1.1 200 Connection established\r\n\r\n",
                        read_before_reply=True)
        try:
            res = se.probe_url("127.0.0.1", bad.port, "http", "https://github.com/", timeout=2)
        finally:
            bad.close()
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "tls")

    def test_http_ok_through_http_proxy(self):
        target = _HTTPTarget()
        proxy = _TunnelHTTPProxy()
        try:
            url = f"http://127.0.0.1:{target.port}/"
            res = se.probe_url("127.0.0.1", proxy.port, "http", url, timeout=3)
        finally:
            proxy.close()
            target.close()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["code"], 200)
        self.assertGreaterEqual(res["latency_ms"], 0)

    def test_http_error_status_is_not_ok(self):
        target = _HTTPTarget()
        proxy = _TunnelHTTPProxy()
        try:
            url = f"http://127.0.0.1:{target.port}/missing"
            res = se.probe_url("127.0.0.1", proxy.port, "http", url, timeout=3)
        finally:
            proxy.close()
            target.close()
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "http")
        self.assertEqual(res["code"], 404)

    def test_socks5_end_to_end_ok(self):
        target = _HTTPTarget()
        proxy = _TunnelSocks5Proxy()
        try:
            url = f"http://127.0.0.1:{target.port}/"
            res = se.probe_url("127.0.0.1", proxy.port, "socks5", url, timeout=3)
        finally:
            proxy.close()
            target.close()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["code"], 200)

    def test_probe_targets_requires_all_targets(self):
        """严格模式：github 通了、raw 不通 → 整体不算可用（并说明卡在哪个 URL）。"""
        target = _HTTPTarget()
        proxy = _TunnelHTTPProxy()
        try:
            ok_url = f"http://127.0.0.1:{target.port}/"
            bad_url = f"http://127.0.0.1:{target.port}/missing"
            res = se.probe_targets("127.0.0.1", proxy.port, "http",
                                   targets=(ok_url, bad_url), timeout=3)
        finally:
            proxy.close()
            target.close()
        self.assertFalse(res["ok"])
        self.assertEqual(res["passed"], 1)
        self.assertEqual(res["total"], 2)
        self.assertIn("404", res["detail"])

    def test_probe_rejects_unknown_scheme(self):
        res = se.probe_url("127.0.0.1", 1, "ftp", "https://github.com/", timeout=1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "scheme")


# ---------------------------------------------------------------- 3) 写白名单
class WriteAllowlistTests(_Base):
    def test_forbidden_paths_detected(self):
        for bad in ("/etc/ssh/sshd_config", "/etc/hosts", "/etc/resolv.conf",
                    "/etc/systemd/system/evil.service", "/etc/iptables/rules.v4",
                    "/etc/nftables.conf", "/etc/NetworkManager/conf.d/x.conf",
                    "/proc/sys/net/ipv4/ip_forward"):
            self.assertTrue(se.is_forbidden(bad), bad)

    def test_assert_writable_rejects_forbidden(self):
        for bad in ("/etc/ssh/sshd_config", "/etc/hosts", "/etc/resolv.conf"):
            with self.assertRaises(se.EgressRefused):
                se.assert_writable(bad, root=self.root)

    def test_assert_writable_rejects_path_outside_allowed_dirs(self):
        with self.assertRaises(se.EgressRefused):
            se.assert_writable(os.path.join(self.root, "passwd"), root=self.root)

    def test_write_file_allowed_inside_temp_root(self):
        path = self.paths["env_file"]
        se.write_file(path, b"https_proxy=http://x:1\n", 0o600, root=self.root)
        self.assertEqual(self.read(path), b"https_proxy=http://x:1\n")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_apply_only_writes_allowlisted_files(self):
        seen = []
        real = se.write_file

        def spy(path, data, mode=0o644, root=None):
            seen.append(os.path.abspath(path))
            return real(path, data, mode, root=root)

        with mock.patch.object(se, "write_file", spy), \
             mock.patch.object(se, "set_systemd_env", return_value=False), \
             mock.patch.object(se, "self_test",
                               return_value={"ok": True, "detail": "桩：自检通过"}):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertTrue(out["applied"], out)
        self.assertTrue(seen)
        allowed = (os.path.abspath(self.paths["env_dir"]) + os.sep,
                   os.path.abspath(self.paths["profile_dir"]) + os.sep)
        for path in seen:
            self.assertTrue(any(path.startswith(a) for a in allowed), path)


# ---------------------------------------------------------------- 4) 应用 + 回滚
class ApplyRollbackTests(_Base):
    def test_precheck_failure_writes_nothing(self):
        with self.assertRaises(se.EgressRefused) as ctx:
            se.apply("http://127.0.0.1:7890", root=self.root,
                     probe_fn=_fail_probe("dns"), clients={})
        self.assertEqual(ctx.exception.stage, "dns")
        self.assertFalse(os.path.exists(self.paths["env_file"]))
        self.assertFalse(os.path.exists(self.paths["profile_file"]))

    def test_apply_writes_correct_format(self):
        with mock.patch.object(se, "set_systemd_env", return_value=True), \
             mock.patch.object(se, "self_test",
                               return_value={"ok": True, "detail": "桩：自检通过"}):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertTrue(out["applied"])
        self.assertFalse(out["rolled_back"])
        env_text = self.read(self.paths["env_file"]).decode()
        self.assertNotIn("export", env_text)
        self.assertIn("https_proxy=http://127.0.0.1:7890", env_text)
        prof_text = self.read(self.paths["profile_file"]).decode()
        self.assertIn("export https_proxy=http://127.0.0.1:7890", prof_text)
        self.assertEqual(os.stat(self.paths["env_file"]).st_mode & 0o777, 0o644)

    def test_selftest_failure_rolls_back_byte_exact(self):
        """写前有文件 → 自检失败 → **逐字节**恢复（连有没有换行都一样）。"""
        os.makedirs(self.paths["env_dir"], exist_ok=True)
        os.makedirs(self.paths["profile_dir"], exist_ok=True)
        old_env = b"# \xe7\x94\xa8\xe6\x88\xb7\xe8\x87\xaa\xe5\xb7\xb1\xe7\x9a\x84\nhttps_proxy=http://10.9.9.9:1"
        old_prof = b"export https_proxy='http://10.9.9.9:1'  # keep-me"
        with open(self.paths["env_file"], "wb") as fh:
            fh.write(old_env)
        with open(self.paths["profile_file"], "wb") as fh:
            fh.write(old_prof)
        os.chmod(self.paths["env_file"], 0o600)

        with mock.patch.object(se, "self_test",
                               return_value={"ok": False, "stage": "selftest",
                                             "detail": "桩：写后不通"}):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertFalse(out["applied"])
        self.assertTrue(out["rolled_back"])
        self.assertEqual(out["stage"], "selftest")
        self.assertIn("已自动回滚", out["detail"])
        self.assertEqual(self.read(self.paths["env_file"]), old_env)
        self.assertEqual(self.read(self.paths["profile_file"]), old_prof)
        self.assertEqual(os.stat(self.paths["env_file"]).st_mode & 0o777, 0o600)
        self.assertTrue(out["rollback"]["verified"])

    def test_selftest_failure_deletes_newly_created_files(self):
        with mock.patch.object(se, "self_test",
                               return_value={"ok": False, "stage": "format",
                                             "detail": "桩：格式坏了"}):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertTrue(out["rolled_back"])
        self.assertFalse(os.path.exists(self.paths["env_file"]))
        self.assertFalse(os.path.exists(self.paths["profile_file"]))

    def test_export_bug_is_caught_after_write_and_rolled_back(self):
        """复现当年的坑：写文件时多加了 `export`。

        要求：**真的被抓到**（不是靠"我写得对"），回滚后返回 rolled_back=True。
        """
        real_write = se.write_file
        state = {"sabotaged": False}

        def sabotage(path, data, mode=0o644, root=None):
            if (not state["sabotaged"] and path.endswith(se.ENV_BASENAME)
                    and b"https_proxy=" in data):
                state["sabotaged"] = True
                data = data.replace(b"https_proxy=", b"export https_proxy=")
            return real_write(path, data, mode, root=root)

        with mock.patch.object(se, "write_file", sabotage):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertTrue(state["sabotaged"], "桩没有真正写坏文件")
        self.assertFalse(out["applied"])
        self.assertTrue(out["rolled_back"])
        self.assertEqual(out["stage"], "format")
        self.assertIn("export", out["detail"])
        self.assertFalse(os.path.exists(self.paths["env_file"]),
                         "回滚后不该留下坏文件")

    def test_default_selftest_is_called_with_env_targets_timeout(self):
        """默认自检走子进程：必须把 timeout 也传下去（曾经漏掉过，靠端到端才抓到）。"""
        with mock.patch.object(se, "set_systemd_env", return_value=True), \
             mock.patch.object(se, "_selftest_subprocess",
                               return_value={"ok": True, "stage": "selftest",
                                             "detail": "桩"}) as fake:
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={}, timeout=7.0)
        self.assertTrue(out["applied"], out)
        args, kwargs = fake.call_args
        self.assertEqual(args[1], se.DEFAULT_TARGETS)
        self.assertEqual(args[2], 7.0)
        self.assertEqual(args[0]["https_proxy"], "http://127.0.0.1:7890")

    def test_apply_rejects_socks5_url(self):
        with self.assertRaises(se.EgressRefused) as ctx:
            se.apply("socks5://127.0.0.1:26542", root=self.root, clients={})
        self.assertEqual(ctx.exception.stage, "scheme")
        self.assertIn("http", ctx.exception.detail.lower())

    def test_apply_missing_port_rejected(self):
        with self.assertRaises(se.EgressRefused) as ctx:
            se.apply("http://127.0.0.1", root=self.root, clients={})
        self.assertEqual(ctx.exception.stage, "url")

    def test_snapshot_restore_roundtrip(self):
        se.write_file(self.paths["env_file"], b"a=1", 0o640, root=self.root)
        snap = se.snapshot(self.root, clients={})
        se.write_file(self.paths["env_file"], b"b=2", 0o644, root=self.root)
        out = se._restore(snap, self.root)
        self.assertTrue(out["verified"], out)
        self.assertEqual(self.read(self.paths["env_file"]), b"a=1")
        self.assertEqual(os.stat(self.paths["env_file"]).st_mode & 0o777, 0o640)


# ---------------------------------------------------------------- 5) 救命通道
class RescueTests(_Base):
    def test_clear_removes_corrupted_files(self):
        os.makedirs(self.paths["env_dir"], exist_ok=True)
        os.makedirs(self.paths["profile_dir"], exist_ok=True)
        with open(self.paths["env_file"], "w", encoding="utf-8") as fh:
            fh.write("export https_proxy=http://dead:1\n\x00garbage")
        with open(self.paths["profile_file"], "w", encoding="utf-8") as fh:
            fh.write("export https_proxy='unterminated\n")
        with mock.patch.object(se, "unset_systemd_env", return_value=True):
            out = se.clear(root=self.root, clients={})
        self.assertTrue(out["cleared"], out)
        self.assertEqual(len(out["removed"]), 2)
        self.assertFalse(os.path.exists(self.paths["env_file"]))
        self.assertFalse(os.path.exists(self.paths["profile_file"]))
        self.assertFalse(out["enabled"])
        self.assertTrue(out["healthy"])

    def test_clear_is_idempotent(self):
        with mock.patch.object(se, "unset_systemd_env", return_value=True):
            once = se.clear(root=self.root, clients={})
            twice = se.clear(root=self.root, clients={})
        self.assertEqual(once["removed"], [])
        self.assertTrue(twice["cleared"])

    def test_clear_handles_file_replaced_by_directory(self):
        os.makedirs(self.paths["env_file"], exist_ok=True)
        with mock.patch.object(se, "unset_systemd_env", return_value=True):
            out = se.clear(root=self.root, clients={})
        self.assertFalse(os.path.exists(self.paths["env_file"]))
        self.assertTrue(out["cleared"])

    def test_status_reports_export_problem(self):
        os.makedirs(self.paths["env_dir"], exist_ok=True)
        with open(self.paths["env_file"], "w", encoding="utf-8") as fh:
            fh.write("export https_proxy=http://127.0.0.1:7890\n")
        st = se.status(root=self.root)
        self.assertTrue(st["env_file_has_export"])
        self.assertFalse(st["healthy"])
        self.assertFalse(st["enabled"])
        self.assertTrue(any("export" in p for p in st["problems"]))

    def test_rescue_git_proxy_clears_dead_one(self):
        """git 里配的失效代理必须被清掉，否则 `egress off` 之后 clone 还是挂。"""
        with mock.patch.object(se, "_git_get", side_effect=lambda k: "http://127.0.0.1:9"), \
             mock.patch.object(se, "sync_git") as cleared, \
             mock.patch.object(se, "probe_targets",
                               return_value={"ok": False, "detail": "TCP 连不上"}):
            out = se.rescue_client_proxies(timeout=1)
        self.assertTrue(out["git"]["present"])
        self.assertFalse(out["git"]["reachable"])
        self.assertTrue(out["git"]["cleared"])
        self.assertEqual(out["cleared"], ["git:http.proxy"])
        cleared.assert_called_once_with("")

    def test_rescue_git_proxy_keeps_working_one(self):
        with mock.patch.object(se, "_git_get", side_effect=lambda k: "http://127.0.0.1:7890"), \
             mock.patch.object(se, "sync_git") as cleared, \
             mock.patch.object(se, "probe_targets",
                               return_value={"ok": True, "detail": "HTTP 200"}):
            out = se.rescue_client_proxies(timeout=1)
        self.assertTrue(out["git"]["reachable"])
        self.assertFalse(out["git"].get("cleared"))
        self.assertEqual(out["cleared"], [])
        cleared.assert_not_called()

    def test_rescue_git_proxy_noop_when_unset(self):
        with mock.patch.object(se, "_git_get", return_value=""), \
             mock.patch.object(se, "sync_git") as cleared:
            out = se.rescue_client_proxies()
        self.assertFalse(out["git"]["present"])
        cleared.assert_not_called()

    def test_clear_rescue_git_is_wired(self):
        with mock.patch.object(se, "rescue_client_proxies",
                               return_value={"git": {"present": False}, "cleared": []}) as rescue:
            out = se.clear(root=self.root, clients={}, rescue_git=True)
        self.assertTrue(out["cleared"])
        rescue.assert_called_once()
        self.assertIn("clients", out)

    def test_doctor_lists_checks_and_forbidden_guarantee(self):
        with mock.patch.object(se, "self_test",
                               return_value={"ok": True, "detail": "x"}):
            out = se.apply("http://127.0.0.1:7890", root=self.root,
                           probe_fn=_ok_probe, clients={})
        self.assertTrue(out["applied"], out)
        res = se.doctor(root=self.root, online=False)
        ids = {c["id"] for c in res["checks"]}
        self.assertIn("env_file", ids)
        self.assertIn("forbidden", ids)
        self.assertIn("env_export", ids)
        self.assertTrue(res["ok"], res["checks"])


# ---------------------------------------------------------------- 6) set_choice 护栏
class SetChoiceGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-setchoice-")
        self._old = {k: os.environ.get(k) for k in ("PCC_ETC_DIR",)}
        os.environ["PCC_ETC_DIR"] = self.tmp
        from pcc.config import CONFIG
        self._cfg = (CONFIG.role, CONFIG.etc_dir, CONFIG.data_dir, CONFIG.state_dir)
        CONFIG.role = "client"
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.ensure_dirs()
        from pcc.db import Database
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self._patchers = [
            mock.patch.object(se, "systemd_env_present", return_value=False),
            mock.patch.object(se, "_git_get", return_value=""),
            mock.patch.object(se, "set_systemd_env", return_value=True),
            mock.patch.object(se, "unset_systemd_env", return_value=True),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        from pcc.config import CONFIG
        (CONFIG.role, CONFIG.etc_dir, CONFIG.data_dir, CONFIG.state_dir) = self._cfg
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _cand(self, scheme="http", port=7890):
        from pcc.egress import Candidate
        return Candidate("mihomo", "127.0.0.1", port, scheme, source="test")

    def test_system_scope_requires_consent_and_writes_nothing(self):
        from pcc import egress
        with mock.patch.object(egress, "verify",
                               return_value={"ok": True, "stage": "http",
                                             "detail": "桩", "latency_ms": 1}):
            with self.assertRaises(ValueError) as ctx:
                egress.set_choice(self.db, "mihomo", self._cand(),
                                  scope="system", consent=False)
        self.assertIn("consent", str(ctx.exception))
        self.assertFalse(os.path.exists(se.paths()["env_file"]))
        self.assertEqual(egress.load_state(self.db).choice, "direct")

    def test_precheck_refusal_keeps_previous_state(self):
        from pcc import egress
        with mock.patch.object(egress, "verify",
                               return_value={"ok": False, "stage": "tls",
                                             "detail": "证书错误"}):
            with self.assertRaises(se.EgressRefused) as ctx:
                egress.set_choice(self.db, "mihomo", self._cand())
        self.assertEqual(ctx.exception.stage, "tls")
        st = egress.load_state(self.db)
        self.assertEqual(st.choice, "direct")
        self.assertFalse(os.path.exists(se.paths()["env_file"]))
        self.assertTrue(any(h.get("action") == "refused" for h in st.history))

    def test_system_apply_rollback_is_reported_in_state(self):
        from pcc import egress
        with mock.patch.object(egress, "verify",
                               return_value={"ok": True, "stage": "http",
                                             "detail": "桩", "latency_ms": 1}), \
             mock.patch.object(se, "apply",
                               return_value={"applied": False, "rolled_back": True,
                                             "stage": "selftest",
                                             "detail": "写入后自检失败，已自动回滚：x",
                                             "env_file": "e", "profile_file": "p"}):
            st = egress.set_choice(self.db, "mihomo", self._cand(),
                                   scope="system", consent=True)
        self.assertEqual(st.scope, "pcc")
        self.assertTrue(st.last_apply["rolled_back"])
        self.assertIn("自动回滚", st.detail)
        self.assertTrue(any(h.get("action") == "rollback" for h in st.history))

    def test_system_apply_success_sets_scope(self):
        from pcc import egress
        with mock.patch.object(egress, "verify",
                               return_value={"ok": True, "stage": "http",
                                             "detail": "桩", "latency_ms": 1}), \
             mock.patch.object(se, "apply",
                               return_value={"applied": True, "rolled_back": False,
                                             "stage": "ok", "detail": "ok",
                                             "proxy": "http://127.0.0.1:7890",
                                             "env_file": "e", "profile_file": "p"}):
            st = egress.set_choice(self.db, "mihomo", self._cand(),
                                   scope="system", consent=True)
        self.assertEqual(st.scope, "system")
        self.assertTrue(st.last_apply["applied"])
        self.assertFalse(st.last_apply["rolled_back"])

    def test_socks5_cannot_be_system_egress(self):
        from pcc import egress
        with mock.patch.object(egress, "verify",
                               return_value={"ok": True, "stage": "http",
                                             "detail": "桩", "latency_ms": 1}):
            with self.assertRaises(se.EgressRefused) as ctx:
                egress.set_choice(self.db, "hysteria2", self._cand("socks5", 26542),
                                  scope="system", consent=True)
        self.assertEqual(ctx.exception.stage, "scheme")

    def test_direct_resets_scope_and_deletes_files(self):
        from pcc import egress
        os.makedirs(se.paths()["env_dir"], exist_ok=True)
        se.write_file(se.paths()["env_file"], b"https_proxy=http://x:1\n", root=self.tmp)
        st = egress.set_choice(self.db, "direct")
        self.assertEqual(st.scope, "pcc")
        self.assertFalse(os.path.exists(se.paths()["env_file"]))
        self.assertTrue(st.last_apply["applied"])


if __name__ == "__main__":
    unittest.main()
