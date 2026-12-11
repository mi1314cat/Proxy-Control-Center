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
from unittest import mock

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
                    kernels = [{"id": k, "available": True, "count": 1}
                               for k in ("xray", "mihomo", "sing-box")]
                    # 新版服务端会声明"该通道仅服务端可用"（hy2 内核没有订阅概念）
                    kernels.append({
                        "id": "hysteria2", "available": True, "count": 1,
                        "client_import": {
                            "supported": False, "server_only": True,
                            "reason": "hysteria2-core 的 kctl.sh 声明 client.import 不支持",
                            "hint": "该通道仅服务端可用：请在 hy2 客户端面板手工导入",
                        }})
                    body = json.dumps({
                        "sync_ticket": "tk_abc",
                        "syncs_used": 1, "syncs_max": 0,
                        "kernels": kernels,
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

    def test_server_only_channel_is_not_attempted_and_not_a_failure(self):
        """HY2 通道：服务端声明「仅服务端可用」→ 不尝试导入，也不算失败。

        2026-12-11 验收现场：CC 侧报 hysteria2「没有可用的导入通道」，用户以为订阅坏了。
        真相是内核没有订阅/导入概念 —— 现在服务端在 manifest 里说清，客户端据此跳过。
        """
        from pcc import client_sub
        cfg = client_sub.load(self.db)
        cfg.url = self.url
        cfg.token = client_sub.parse_url(self.url)[1]
        client_sub.save(self.db, cfg)
        out = client_sub.sync(self.db, ["xray", "hysteria2"], dry_run=False)
        by = {r["kernel"]: r for r in out["results"]}
        self.assertEqual(by["hysteria2"]["stage"], "server_only")
        self.assertTrue(by["hysteria2"]["by_design"])
        self.assertIn("仅服务端可用", by["hysteria2"]["message"])
        self.assertFalse(by["hysteria2"]["ok"])
        # 数字上：一个可导入成功 + 一个设计内跳过 → 整体不算失败
        self.assertEqual(out["server_only_count"], 1)
        saved = client_sub.load_sources(self.db)
        self.assertTrue(saved, "来源必须落库")
        # 回执里必须看得见"hy2 是设计内跳过"，而不是只留一句失败让人以为全坏了
        self.assertIn("仅服务端可用", saved[0].last_result or "")
        # 且**没有**去拉 hy2 通道内容（不该浪费一次请求/一次扣额度）
        self.assertFalse(any(p.endswith("/hysteria2") for p in self.srv.seen_paths))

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


class NativeCliTests(Base):
    """T-E1：kctl.sh 不可用时的「内核原生 CLI 直调」路径。

    全部用临时目录伪造内核布局；`_run` 一律替换成假命令，
    **绝不调用真实内核**（本机也不存在真实客户端安装）。
    """

    def _source(self, prefix: str = "rn"):
        from pcc import client_sub
        return client_sub.Source(id="s1", label="RN", prefix=prefix,
                                 url="https://srv.example/sub/tok")

    def _fake_mihomo(self, *, server_layout: bool = False) -> str:
        """造一个 mihomo 根（两种角色的**真实**布局）。

        ★ 2026-12-11 验收根因：真机上 `core_install.sh` 对**两端**都建
          `conf/config.d`，`src/client.sh` 与 `src/server.sh` 也两边都在
          （同一个仓库、同一份 manifest.txt）。真正的差别是客户端专属物：
          `conf/providers/`（订阅 provider）与 `settings.env`（本地端口设置）。
          所以"服务端布局"必须造**真实的服务端形态**（没有客户端专属物），
          而不是"在客户端根上加 server.sh"——那种目录在真机上不存在。
        """
        name = "mihomo" if server_layout else "mihomo-client"
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "src"))
        with open(os.path.join(root, "src", "client.sh"), "w", encoding="utf-8") as fh:
            fh.write("# fake mihomo client entry\n")
        with open(os.path.join(root, "src", "server.sh"), "w", encoding="utf-8") as fh:
            fh.write("# fake mihomo server entry\n")
        os.makedirs(os.path.join(root, "conf", "config.d"), exist_ok=True)
        if server_layout:
            # 服务端真的会有的东西：节点片段 + 分享产物；没有 providers/settings.env
            with open(os.path.join(root, "conf", "config.d", "vless-01.yaml"),
                      "w", encoding="utf-8") as fh:
                fh.write("listeners:\n  - name: vless-01\n")
            os.makedirs(os.path.join(root, "out", "share"), exist_ok=True)
            os.makedirs(os.path.join(root, "listeners"), exist_ok=True)
        else:
            os.makedirs(os.path.join(root, "conf", "providers"))
            with open(os.path.join(root, "settings.env"), "w", encoding="utf-8") as fh:
                fh.write("PORT_MIXED=7890\n")
        return root

    def _fake_xray(self) -> str:
        root = os.path.join(self.tmp, "xray-client")
        os.makedirs(os.path.join(root, "bin"))
        os.makedirs(os.path.join(root, "runtime"))
        os.makedirs(os.path.join(root, "nodes"))
        xbd = os.path.join(root, "bin", "xbd")
        with open(xbd, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env bash\n")
        os.chmod(xbd, 0o755)
        return root

    # ---------------------------------------------------------------- 预检
    def test_no_client_layout_is_rejected(self):
        from pcc import client_sub
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (empty,)}):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["via"], "native-cli")
        self.assertEqual(r["stage"], "preflight")
        self.assertIn("客户端布局", r["message"])

    def test_server_layout_is_rejected(self):
        """V-30 回归：只有服务端布局时必须拒绝，绝不能把服务端根当客户端根。"""
        from pcc import client_sub
        root = self._fake_mihomo(server_layout=True)
        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "preflight")
        self.assertIn("服务端", r["message"])
        self.assertNotEqual(r.get("detail", {}).get("root"), root)

    def test_non_client_role_is_rejected(self):
        from pcc import client_sub
        from pcc.config import CONFIG
        root = self._fake_mihomo()
        CONFIG.role = "server"
        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "preflight")
        self.assertIn("client", r["message"])

    def test_native_cli_available_requires_layout_and_role(self):
        from pcc import client_sub
        from pcc.config import CONFIG
        root = self._fake_mihomo()
        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}):
            self.assertTrue(client_sub.native_cli_available("mihomo"))
            CONFIG.role = "server"
            self.assertFalse(client_sub.native_cli_available("mihomo"))

    # ---------------------------------------------------------------- mihomo
    def test_mihomo_success_passes_argv_env_and_prefix(self):
        from pcc import client_sub
        root = self._fake_mihomo()
        calls = []

        def fake_run(argv, timeout=30, env=None):
            calls.append({"argv": argv, "timeout": timeout, "env": env})
            self.assertIsInstance(argv, list)
            url = argv[-1]
            with open(os.path.join(root, "conf", "providers", "rn.yaml"),
                      "w", encoding="utf-8") as fh:
                fh.write("proxies:\n  - name: n1\n")
            with open(os.path.join(root, "subscriptions.json"),
                      "w", encoding="utf-8") as fh:
                json.dump({"subscriptions": [{"prefix": "rn", "url": url}]}, fh)
            return 0, "[OK] 已写入 provider"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["stage"], "done")
        self.assertEqual(r["via"], "native-cli")
        self.assertEqual(len(calls), 1)
        one = calls[0]
        self.assertEqual(one["argv"][0], "bash")
        self.assertEqual(one["argv"][1], os.path.join(root, "src", "client.sh"))
        self.assertEqual(one["argv"][2], "sub")
        self.assertIn("127.0.0.1", one["argv"][3])
        self.assertIn("/rn", one["argv"][3])
        self.assertEqual(one["timeout"], 240)
        self.assertEqual(one["env"]["CLIENT_ROOT"], root)
        self.assertEqual(one["env"]["CLI_ROOT"], root)
        self.assertEqual(one["env"]["CLIENT_SUB_NAME"], "rn")
        self.assertEqual(one["env"]["M_NO_SRV_DIRS"], "1")

    def test_mihomo_nonzero_reports_real_output_tail(self):
        from pcc import client_sub
        root = self._fake_mihomo()

        def fake_run(argv, timeout=30, env=None):
            return 1, "stdout noise\n[Error] provider rejected: bad yaml"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "native-cli")
        self.assertIn("provider rejected", r["message"])
        self.assertLessEqual(len(r["detail"]["output_tail"]), 400)

    def test_mihomo_zero_exit_without_provider_is_rejected(self):
        """内核返回 0 但 provider 文件没出现 → 必须 ok=False（防假成功）。"""
        from pcc import client_sub
        root = self._fake_mihomo()

        def fake_run(argv, timeout=30, env=None):
            return 0, "[OK] 假装成功"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "mihomo",
                                                 "proxies: []", "text/yaml")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "verify")
        self.assertIn("没有出现", r["message"])

    # ---------------------------------------------------------------- xray
    def test_xray_success_registers_group_via_argv(self):
        from pcc import client_sub
        root = self._fake_xray()
        calls = []

        def fake_run(argv, timeout=30, env=None):
            calls.append({"argv": argv, "timeout": timeout, "env": env})
            if argv[1:3] == ["node", "sub"]:
                url = argv[3]
                with open(os.path.join(root, "runtime", "subs.json"),
                          "w", encoding="utf-8") as fh:
                    json.dump({"schema": 1,
                               "subs": [{"prefix": "rn", "name": "RN", "url": url,
                                         "nodes": ["n1.json"]}]}, fh)
            return 0, "ok"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"xray": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "xray",
                                                 "vless://x@h:443#n1", "text/plain")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["stage"], "done")
        self.assertEqual(len(calls), 2)
        first, second = calls
        self.assertEqual(first["argv"][0], os.path.join(root, "bin", "xbd"))
        self.assertEqual(first["argv"][1:3], ["node", "sub"])
        self.assertIn("127.0.0.1", first["argv"][3])
        self.assertEqual(first["argv"][4], "rn")          # 组名 = PCC 指定的 prefix
        self.assertEqual(first["timeout"], 240)
        self.assertEqual(first["env"]["XBD_PREFIX"], root)
        self.assertEqual(first["env"]["CLIENT_SUB_NAME"], "rn")
        self.assertEqual(second["argv"], [os.path.join(root, "bin", "xbd"), "apply"])

    def test_xray_zero_exit_without_ledger_is_rejected(self):
        from pcc import client_sub
        root = self._fake_xray()

        def fake_run(argv, timeout=30, env=None):
            return 0, "ok"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"xray": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "xray",
                                                 "vless://x@h:443#n1", "text/plain")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "verify")
        self.assertIn("subs.json", r["message"])

    def test_xray_nonzero_reports_real_output_tail(self):
        from pcc import client_sub
        root = self._fake_xray()

        def fake_run(argv, timeout=30, env=None):
            return 1, "xbd: 订阅里没有解析出节点"

        with mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"xray": (root,)}), \
                mock.patch.object(client_sub, "_run", side_effect=fake_run):
            r = client_sub._apply_via_native_cli(self._source(), "xray",
                                                 "vless://x@h:443#n1", "text/plain")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["stage"], "native-cli")
        self.assertIn("没有解析出节点", r["message"])


class NativeCliRoutingTests(Base):
    """sync() 的第三优先顺序：kctl → 片段 → native-cli → 拒绝。"""

    def _save_source(self, srv: "_FakeServer"):
        from pcc import client_sub
        url = f"http://127.0.0.1:{srv.port}/sub/tok123"
        src = client_sub.Source(id="s1", label="RN", prefix="rn",
                                url=url, token="tok123")
        client_sub.upsert_source(self.db, src)
        return url

    def test_sync_uses_native_cli_when_kctl_missing(self):
        from pcc import client_sub
        srv = _FakeServer()
        self.addCleanup(srv.close)
        self._save_source(srv)
        calls = []

        def fake_native(source, kernel, content="", ctype="application/json", **kw):
            calls.append((kernel, ctype))
            return {"ok": True, "stage": "done", "via": "native-cli",
                    "message": "经 mihomo 原生入口导入", "detail": {}}

        with mock.patch.object(client_sub, "cli_import_supported", return_value=False), \
                mock.patch.object(client_sub, "_apply_via_native_cli", side_effect=fake_native):
            out = client_sub.sync(self.db, ["mihomo"])
        self.assertTrue(out["ok"], out)
        self.assertEqual(calls, [("mihomo", "application/json")])
        self.assertEqual(out["results"][0]["via"], "native-cli")
        self.assertEqual(client_sub.get_source(self.db, "s1").last_result, "已同步（1/1）")

    def test_sync_rejects_with_reason_when_native_preflight_fails(self):
        from pcc import client_sub
        srv = _FakeServer()
        self.addCleanup(srv.close)
        self._save_source(srv)
        empty = os.path.join(self.tmp, "mihomo-empty")
        os.makedirs(empty)
        with mock.patch.object(client_sub, "cli_import_supported", return_value=False), \
                mock.patch.dict(client_sub._NATIVE_CLIENT_ROOTS, {"mihomo": (empty,)}):
            out = client_sub.sync(self.db, ["mihomo"])
        self.assertFalse(out["ok"], out)
        row = out["results"][0]
        self.assertFalse(row["ok"])
        self.assertEqual(row["stage"], "preflight")
        self.assertEqual(row["via"], "native-cli")
        self.assertIn("客户端布局", row["message"])



class SummaryEdgeCaseTests(unittest.TestCase):
    """审核发现的两个边界：dry-run 空列表、节点数不变被误报。"""

    def test_dry_run_with_no_channels_is_not_preview(self):
        from pcc.client_sub import summarize_results
        got = summarize_results([], dry_run=True)
        self.assertIn("无可用通道", got)
        self.assertNotIn("预览", got)

    def test_cli_warning_only_when_nodes_drop(self):
        """节点数不变 = 正常更新（同名覆盖），不该告警；减少才告警。"""
        from pcc import client_sub
        src = __import__("inspect").getsource(client_sub._apply_via_cli)
        self.assertIn("after < before", src)
        self.assertNotIn("after <= before", src)


class MihomoClientRootLayoutTests(unittest.TestCase):
    """CC 侧客户端根探测：必须分清 mihomo **服务端**根与**客户端**根。

    2026-12-11 验收：`/root/catmi/mihomo-client` 被判成"服务端布局"而拒绝导入。
    根因是判据写成「有 conf/config.d 就是服务端」，而 `core_install.sh:655` 对
    **两端**都建 conf/config.d。真正的差别是客户端专属物。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-root-")
        _setup("client", self.tmp)
        from pcc import client_sub
        self.cs = client_sub
        self._roots = dict(client_sub._NATIVE_CLIENT_ROOTS)

    def tearDown(self):
        self.cs._NATIVE_CLIENT_ROOTS = self._roots
        _restore()

    def _mk(self, name: str, *, role: str) -> str:
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "src"))
        os.makedirs(os.path.join(root, "conf", "config.d"))
        for panel in ("client.sh", "server.sh"):     # 真机两端都有这两个面板
            with open(os.path.join(root, "src", panel), "w", encoding="utf-8") as fh:
                fh.write("# fake\n")
        if role == "client":
            os.makedirs(os.path.join(root, "conf", "providers"))
            with open(os.path.join(root, "settings.env"), "w", encoding="utf-8") as fh:
                fh.write("PORT_MIXED=7890\n")
        else:
            with open(os.path.join(root, "conf", "config.d", "vless-01.yaml"),
                      "w", encoding="utf-8") as fh:
                fh.write("listeners:\n  - name: vless-01\n")
            os.makedirs(os.path.join(root, "out", "share"))
            os.makedirs(os.path.join(root, "listeners"))
        return root

    def test_client_root_with_config_d_is_accepted(self):
        root = self._mk("mihomo-client", role="client")
        self.assertFalse(self.cs._is_server_layout("mihomo", root))
        self.assertTrue(self.cs._native_layout_ok("mihomo", root))
        self.cs._NATIVE_CLIENT_ROOTS["mihomo"] = (root,)
        got, why = self.cs._native_probe("mihomo")
        self.assertEqual(got, root, why)

    def test_server_root_is_still_rejected(self):
        root = self._mk("mihomo", role="server")
        self.assertTrue(self.cs._is_server_layout("mihomo", root))
        self.assertFalse(self.cs._native_layout_ok("mihomo", root))
        self.cs._NATIVE_CLIENT_ROOTS["mihomo"] = (root,)
        got, why = self.cs._native_probe("mihomo")
        self.assertEqual(got, "")
        self.assertIn("服务端", why)

    def test_client_root_missing_entry_names_the_file(self):
        """根对了但缺入口：要说"缺 src/client.sh"，不是"只找到服务端布局"。"""
        root = self._mk("mihomo-client", role="client")
        os.remove(os.path.join(root, "src", "client.sh"))
        self.cs._NATIVE_CLIENT_ROOTS["mihomo"] = (root,)
        got, why = self.cs._native_probe("mihomo")
        self.assertEqual(got, "")
        self.assertIn("src/client.sh", why)
        self.assertNotIn("服务端布局", why)

    def test_manifest_role_dirs_are_used(self):
        """manifest 里声明的角色目录是真源：客户端目录直接认，服务端目录直接拒。"""
        dirs = self.cs._manifest_role_dirs("mihomo")
        self.assertEqual(dirs.get("server"), "/root/catmi/mihomo")
        self.assertEqual(dirs.get("client"), "/root/catmi/mihomo-client")
