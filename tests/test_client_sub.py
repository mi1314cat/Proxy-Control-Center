"""Client 侧订阅消费 + Egress 测试。

用一个本机临时 HTTP 服务模拟 Server 的 /sub 端点，验证：
  * URL 解析与保存
  * ticket 走 Authorization 头（不进查询参数）
  * dry-run 只校验不落盘
  * 代理不可用时**明确失败**，绝不静默直连
  * 控制 API 端口不会被当成出口
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

_ORIG = None


def _setup(role_value: str, tmp: str) -> None:
    global _ORIG
    from pcc.config import CONFIG
    if _ORIG is None:
        _ORIG = {"role": CONFIG.role, "etc_dir": CONFIG.etc_dir,
                 "data_dir": CONFIG.data_dir, "state_dir": CONFIG.state_dir}
    CONFIG.role = role_value
    CONFIG.etc_dir = os.path.join(tmp, "etc")
    CONFIG.data_dir = os.path.join(tmp, "data")
    CONFIG.state_dir = os.path.join(tmp, "data", "state")


def _restore() -> None:
    if not _ORIG:
        return
    from pcc.config import CONFIG
    for k, v in _ORIG.items():
        setattr(CONFIG, k, v)


class _FakeServer:
    """模拟 Server 端的 /sub/<token> 与 /sub/<token>/<kernel>。"""

    def __init__(self):
        self.seen_auth: list[str] = []
        self.seen_paths: list[str] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # 静音
                pass

            def do_GET(self):
                outer.seen_paths.append(self.path)
                if self.headers.get("Authorization"):
                    outer.seen_auth.append(self.headers["Authorization"])
                token_ok = "/sub/tok123" in self.path
                if not token_ok:
                    self.send_response(404); self.end_headers(); return
                if self.path.rstrip("/").endswith("/sub/tok123"):
                    body = json.dumps({
                        "sync_ticket": "tk_abc",
                        "syncs_used": 1, "syncs_max": 0,
                        "kernels": [{"id": k, "available": True, "count": 1}
                                    for k in ("xray", "mihomo", "sing-box", "hysteria2")],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body); return
                kernel = self.path.rsplit("/", 1)[-1]
                if not (self.headers.get("Authorization") or "").startswith("Bearer tk_abc"):
                    self.send_response(401); self.end_headers(); return
                body = json.dumps({"ok": True, "kernel": kernel}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-clientsub-")
        _setup("client", self.tmp)
        from pcc.config import CONFIG
        from pcc.db import Database
        CONFIG.ensure_dirs()
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self._envs = []

    def tearDown(self):
        for k in self._envs + ["PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"]:
            os.environ.pop(k, None)
        _restore()


class ParseUrlTests(Base):
    def test_parse_ok(self):
        from pcc import client_sub
        base, token = client_sub.parse_url("https://h/pcc/sub/abc")
        self.assertEqual(base, "https://h/pcc/sub")
        self.assertEqual(token, "abc")

    def test_rejects_bad(self):
        from pcc import client_sub
        for bad in ("", "ftp://x/sub/a", "https://h/abc", "https://h/sub"):
            with self.assertRaises(ValueError, msg=bad):
                client_sub.parse_url(bad)


class MultiSourceTests(Base):
    """多来源（多台服务端）隔离的回归测试。"""

    def test_legacy_single_config_migrates_to_source(self):
        from pcc import client_sub
        cfg = client_sub.SubConfig(url="https://a.example/sub/tok1", token="tok1",
                                   label="旧配置")
        client_sub.save(self.db, cfg)
        srcs = client_sub.load_sources(self.db)
        self.assertEqual(len(srcs), 1)
        self.assertEqual(srcs[0].url, "https://a.example/sub/tok1")
        self.assertEqual(srcs[0].label, "旧配置")

    def test_upsert_and_remove_sources(self):
        from pcc import client_sub
        a = client_sub.Source(id="s1", label="A", url="https://a/sub/x", token="x")
        b = client_sub.Source(id="s2", label="B", url="https://b/sub/y", token="y")
        client_sub.upsert_source(self.db, a)
        client_sub.upsert_source(self.db, b)
        self.assertEqual([s.id for s in client_sub.load_sources(self.db)], ["s1", "s2"])
        client_sub.upsert_source(self.db, client_sub.Source(id="s1", label="A2",
                                                            url="https://a/sub/x", token="x"))
        self.assertEqual(client_sub.get_source(self.db, "s1").label, "A2")
        self.assertTrue(client_sub.remove_source(self.db, "s1"))
        self.assertEqual([s.id for s in client_sub.load_sources(self.db)], ["s2"])
        self.assertFalse(client_sub.remove_source(self.db, "nope"))

    def test_dedupe_is_idempotent_excluding_own_fragment(self):
        """重复同步不能把 tag 越加越长（必须排除自己上一次写的片段）。"""
        import json
        from pcc import client_sub
        d = os.path.join(self.tmp, "sbconf")
        os.makedirs(d, exist_ok=True)
        # 另一个来源的片段，占用 SB-a
        with open(os.path.join(d, "90-pcc-other.json"), "w") as fh:
            json.dump({"outbounds": [{"type": "direct", "tag": "SB-a"}]}, fh)
        content = json.dumps({"outbounds": [{"type": "vless", "tag": "SB-a"},
                                            {"type": "direct", "tag": "SB-b"}]})
        t1, r1 = client_sub._dedupe_singbox_outbounds(content, conf_dir=d,
                                                      prefix="hk", exclude="90-pcc-hk.json")
        self.assertEqual(len(r1), 1)          # 只有 SB-a 与别人的冲突
        # 把自己上次的结果写成自己的片段后再跑一次，tag 必须不变
        with open(os.path.join(d, "90-pcc-hk.json"), "w") as fh:
            fh.write(t1)
        t2, r2 = client_sub._dedupe_singbox_outbounds(t1, conf_dir=d,
                                                      prefix="hk", exclude="90-pcc-hk.json")
        tags1 = [o["tag"] for o in json.loads(t1)["outbounds"]]
        tags2 = [o["tag"] for o in json.loads(t2)["outbounds"]]
        self.assertEqual(tags1, tags2, "重复同步不应再改 tag")
        self.assertEqual(len(r2), 0)

    def test_names_extraction_for_conflict_detection(self):
        from pcc import client_sub
        sb = '{"outbounds":[{"tag":"n1"},{"tag":"n2"}]}'
        self.assertEqual(client_sub._names_in("sing-box", sb), ["n1", "n2"])
        xr = "vless://x@h:443#aaa\ntrojan://y@h:443#bbb"
        self.assertEqual(client_sub._names_in("xray", xr), ["aaa", "bbb"])
        mh = "proxies:\n  - name: m1\n    type: ss\n"
        self.assertEqual(client_sub._names_in("mihomo", mh), ["m1"])

    def test_fragment_support_only_singbox(self):
        from pcc import client_sub
        self.assertIn("sing-box", client_sub.FRAGMENT_SUPPORT)
        self.assertNotIn("mihomo", client_sub.FRAGMENT_SUPPORT)
        self.assertNotIn("xray", client_sub.FRAGMENT_SUPPORT)


class NormalizeContentTests(Base):
    def test_hy2_json_envelope_is_unwrapped(self):
        """实测 bug：HY2 下发 JSON 信封，直接应用会被判"缺少 server"。"""
        from pcc import client_sub
        envelope = json.dumps({
            "format": "hy2-client-yaml",
            "hysteria": "server: 1.2.3.4:59860\nauth: pw\ntls:\n  sni: e.com\n",
            "mihomo": "proxies:\n  - name: x\n",
            "nodes": [{"name": "n1", "hysteria": "server: 1.2.3.4:59860\nauth: pw\n"}],
        })
        text, nodes = client_sub.normalize_content("hysteria2", envelope)
        self.assertTrue(text.startswith("server:"))
        self.assertIn("auth:", text)
        self.assertNotIn("proxies:", text)
        self.assertEqual(len(nodes), 1)

    def test_hy2_plain_yaml_passthrough(self):
        from pcc import client_sub
        raw = "server: 1.2.3.4:59860\nauth: pw\n"
        text, nodes = client_sub.normalize_content("hysteria2", raw)
        self.assertEqual(text, raw)
        self.assertEqual(nodes, [])

    def test_other_kernels_untouched(self):
        from pcc import client_sub
        raw = '{"outbounds": []}'
        text, nodes = client_sub.normalize_content("sing-box", raw)
        self.assertEqual(text, raw)


class EgressDiscoverTests(Base):
    def _kernel_dir(self, kernel: str, files: dict[str, str]) -> str:
        d = os.path.join(self.tmp, "k-" + kernel)
        os.makedirs(d, exist_ok=True)
        for rel, content in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(content)
        key = f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR"
        os.environ[key] = d
        self._envs.append(key)
        return d

    def test_mihomo_mixed_port_is_candidate_and_api_excluded(self):
        from pcc import egress
        self._kernel_dir("mihomo", {"config.yaml": (
            "mixed-port: 7890\n"
            "external-controller: 127.0.0.1:9090\n"
            "socks-port: 7891\n")})
        usable, excluded = egress.discover()
        ports = {(c.scheme, c.port) for c in usable if c.kernel == "mihomo"}
        self.assertIn(("http", 7890), ports)
        self.assertIn(("socks5", 7891), ports)
        self.assertTrue(all(c.scheme != "controller" for c in usable),
                        "控制 API 不能出现在可选出站里")
        self.assertTrue(any(c.scheme == "controller" for c in excluded))

    def test_singbox_inbounds(self):
        from pcc import egress
        self._kernel_dir("sing-box", {"config.json": json.dumps({"inbounds": [
            {"type": "mixed", "listen_port": 2080},
            {"type": "clash_api", "listen_port": 19090},
        ]})})
        usable, excluded = egress.discover()
        ports = {(c.scheme, c.port) for c in usable if c.kernel == "sing-box"}
        self.assertIn(("http", 2080), ports)
        self.assertNotIn(("controller", 19090), ports)
        self.assertTrue(any(c.port == 19090 and c.scheme == "controller" for c in excluded))

    def test_hysteria2_socks_listen(self):
        from pcc import egress
        self._kernel_dir("hysteria2", {"current.yaml":
                                       "socks5:\n  listen: 127.0.0.1:59002\n"})
        usable, _ = egress.discover()
        self.assertTrue(any(c.kernel == "hysteria2" and c.port == 59002 for c in usable))


    def test_singbox_fragment_config_dir(self):
        """CC 实测：sing-box 是分片配置（00-mixed.json），不能只看 config.json。"""
        from pcc import egress
        d = self._kernel_dir("sing-box", {
            "conf/00-mixed.json": json.dumps({"inbounds": [
                {"type": "mixed", "listen_port": 2080}]}),
            "conf/01-clash.json": json.dumps({"inbounds": [
                {"type": "clash_api", "listen_port": 19090}]}),
        })
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        self._envs.append("PCC_SINGBOX_CONF_DIR")
        usable, excluded = egress.discover()
        ports = {(c.scheme, c.port) for c in usable if c.kernel == "sing-box"}
        self.assertIn(("http", 2080), ports)
        self.assertTrue(any(c.port == 19090 and c.scheme == "controller" for c in excluded))

    def test_xray_conf_dir_override(self):
        from pcc import egress
        d = self._kernel_dir("xray", {
            "conf/in-01.json": json.dumps({"inbounds": [
                {"protocol": "http", "port": 10808},
                {"protocol": "socks", "port": 1080}]}),
        })
        os.environ["PCC_XRAY_CONF_DIR"] = os.path.join(d, "conf")
        self._envs.append("PCC_XRAY_CONF_DIR")
        usable, _ = egress.discover()
        ports = {(c.scheme, c.port) for c in usable if c.kernel == "xray"}
        self.assertIn(("http", 10808), ports)
        self.assertIn(("socks5", 1080), ports)


class EgressStateTests(Base):
    def test_direct_is_default_and_settable(self):
        from pcc import egress
        st = egress.load_state(self.db)
        self.assertEqual(st.choice, "direct")
        st = egress.set_choice(self.db, "direct")
        self.assertTrue(st.verified_ok)

    def test_unknown_choice_rejected(self):
        from pcc import egress
        with self.assertRaises(ValueError):
            egress.set_choice(self.db, "clash")

    def test_dead_proxy_does_not_silently_fall_back(self):
        """代理不可用时 opener_for 必须抛错，而不是直连成功。"""
        from pcc import egress
        st = egress.load_state(self.db)
        st.choice = "mihomo"
        st.candidate = {"kernel": "mihomo", "host": "127.0.0.1", "port": 9,
                        "scheme": "http", "url": "http://127.0.0.1:9"}
        st.verified_ok = False
        egress.save_state(self.db, st)
        with self.assertRaises(RuntimeError):
            egress.opener_for(self.db)

    def test_verify_closed_port(self):
        from pcc import egress
        res = egress.verify(egress.Candidate("x", "127.0.0.1", 9, "http"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["stage"], "tcp")


class SyncTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = _FakeServer()
        self.url = f"http://127.0.0.1:{self.srv.port}/sub/tok123"

    def tearDown(self):
        self.srv.close()
        super().tearDown()

    def test_save_and_dry_run_sync(self):
        from pcc import client_sub
        cfg = client_sub.load(self.db)
        cfg.url = self.url
        base, token = client_sub.parse_url(self.url)
        cfg.token = token
        client_sub.save(self.db, cfg)

        out = client_sub.sync(self.db, ["xray", "mihomo"], dry_run=True)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["manifest"]["syncs_used"], 1)
        stages = {r["kernel"]: r["stage"] for r in out["results"]}
        self.assertEqual(stages, {"xray": "dry-run", "mihomo": "dry-run"})

    def test_ticket_sent_in_authorization_header(self):
        from pcc import client_sub
        cfg = client_sub.load(self.db)
        cfg.url = self.url
        cfg.token = client_sub.parse_url(self.url)[1]
        client_sub.save(self.db, cfg)
        client_sub.sync(self.db, ["xray"], dry_run=True)
        self.assertTrue(any(a.startswith("Bearer tk_abc") for a in self.srv.seen_auth),
                        f"ticket 必须走 Authorization 头，实际: {self.srv.seen_auth}")
        # 通道请求里不应出现 ticket 查询参数
        channel_calls = [p for p in self.srv.seen_paths if p.endswith("/xray")]
        self.assertTrue(channel_calls)
        self.assertFalse(any("ticket=" in p for p in channel_calls))

    def test_404_token_reports_clearly(self):
        from pcc import client_sub
        cfg = client_sub.load(self.db)
        cfg.url = f"http://127.0.0.1:{self.srv.port}/sub/wrongtoken"
        cfg.token = "wrongtoken"
        client_sub.save(self.db, cfg)
        with self.assertRaises(ValueError) as cm:
            client_sub.sync(self.db, ["xray"], dry_run=True)
        self.assertIn("404", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class SummarizeResultsTests(unittest.TestCase):
    """同步回执必须真实：不允许"跑过一遍"就写已同步（虚假成功反馈回归）。"""

    def setUp(self):
        from pcc import client_sub
        self.s = client_sub.summarize_results

    def test_all_ok(self):
        self.assertEqual(self.s([{"ok": True}, {"ok": True}]), "已同步（2/2）")

    def test_partial(self):
        got = self.s([{"ok": True}, {"ok": False, "stage": "unsupported",
                                     "message": "mihomo 不支持安全写入"}])
        self.assertTrue(got.startswith("部分成功（1/2"), got)

    def test_all_failed_shows_first_reason(self):
        got = self.s([{"ok": False, "message": "服务端没有该通道内容"}])
        self.assertTrue(got.startswith("失败："), got)
        self.assertIn("通道内容", got)

    def test_empty_is_not_success(self):
        self.assertNotIn("已同步", self.s([]))

    def test_dry_run_never_claims_synced(self):
        got = self.s([{"ok": True}], dry_run=True)
        self.assertIn("预览", got)
        self.assertNotIn("已同步", got)
