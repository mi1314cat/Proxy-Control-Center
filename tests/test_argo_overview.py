"""`/api/argo/*` —— Argo 工作区的后端读数（R3-A §1.2）。

这份测试钉住四件事，每条都对应一次真机踩过的坑：

1. **一次取齐**：`overview` 同时给出 install / tunnels / links / journal / capabilities，
   页面不必打五发请求（少了就会"刷新三次才对得上"）。
2. **不撒谎**：kctl 缺失、某条子命令坏掉 → 对应那一块 `available:false` + 人话
   `reason`，**不 500**、也不拿旧值冒充（`tunnels` 返回空列表，不是上一次的隧道）。
3. **原样透传**：`tunnels[]` / `links[]` / `events[]` 的字段与 argo 的 JSON **逐字段
   相同**（PCC 不重算 name/mode/domain/state/reconnects/origin）。
4. **缓存 ≤ 5s**：页面刷新要能立刻看到真状态，`?fresh=1` 还必须能强制穿透。

不碰真实 argo / 不碰 /opt/argo：全部用临时目录里的一棵假安装树（假 kctl.sh）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_argo, readers  # noqa: E402
from pcc.web import Router  # noqa: E402

#: 假 kctl：只回单行 JSON 信封，行为由 `FAKE_ARGO_MODE` 决定。
#:   full              ← 全部子命令正常
#:   no-tunnels        ← `tunnels list` 坏掉，其余正常（验证"只坏一块"）
#:   broken            ← 连 version 都跑不起来（kctl 在、装坏了）
#:   no-status         ← `status` 坏掉（F-1：探测侧不许写 inactive）
#:   status-no-running ← status 回了但没有 running 字段
FAKE_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
MODE="${FAKE_ARGO_MODE:-full}"
[ -n "${FAKE_ARGV_LOG:-}" ] && printf '%s\n' "$*" >>"$FAKE_ARGV_LOG"
JSON=0; _a=()
for a in "$@"; do if [ "$a" = "--json" ]; then JSON=1; else _a+=("$a"); fi; done
emit(){ printf '%s\n' "$1"; }
fail(){ printf 'fake kctl: boom\n' >&2; exit 1; }
cmd="${_a[0]:-}"; sub="${_a[1]:-}"
[ "$MODE" = "broken" ] && fail
case "$cmd" in
  version)
    emit '{"ok":true,"code":"OK","message":"argo version","data":{"name":"argo","version":"0.2.0","schema":1,"project":"argo","unit":"argo-tunnel.service","supervisor":"systemd","cloudflared":{"installed":true,"path":"/opt/argo/bin/cloudflared","version":"cloudflared version 2026.12.0"}}}'
    ;;
  status)
    [ "$MODE" = "no-status" ] && fail
    if [ "$MODE" = "status-no-running" ]; then
      emit '{"ok":true,"code":"OK","message":"argo status","data":{"domain":"tunnel.example.com","mode":"quick","stale":false,"reconnects":2,"uptime_s":60}}'
    else
      emit '{"ok":true,"code":"OK","message":"argo status","data":{"running":true,"domain":"tunnel.example.com","mode":"quick","stale":false,"reconnects":2,"uptime_s":3600}}'
    fi
    ;;
  tunnels)
    [ "$MODE" = "no-tunnels" ] && fail
    emit '{"ok":true,"code":"OK","message":"tunnels","data":{"count":1,"default_name":"default","model":"one-tunnel-many-hostnames","tunnels":[{"name":"default","mode":"quick","domain":"tunnel.example.com","state":"running","running":true,"unit":"argo-tunnel.service","uptime_s":3600,"reconnects":2,"stale":false,"pid":123,"origin":{"port":8080,"proto":"http","host":"127.0.0.1","url":"http://127.0.0.1:8080"},"hosts":[],"routes":0}]}}'
    ;;
  links)
    emit '{"ok":true,"code":"OK","message":"links","data":{"count":1,"links":[{"kind":"local-service","ref":"svc","tunnel":"default","host":"svc.example.com","path":"/","origin_port":30001,"origin":{"proto":"http","host":"127.0.0.1","url":"http://127.0.0.1:30001"},"service":"http://127.0.0.1:30001","static_dir":null,"synced_domain":null,"domain":"tunnel.example.com","updated_at":"2026-12-12T00:00:00Z"}],"path":"/var/lib/argo/links.json"}}'
    ;;
  journal)
    emit '{"ok":true,"code":"OK","message":"argo journal","data":{"tunnel":"default","keep":200,"total":2,"count":2,"events":[{"ts":"2026-12-12T00:00:00Z","event":"start","code":"OK","message":"tunnel started"},{"ts":"2026-12-12T00:01:00Z","event":"reconnect","code":"OK","message":"reconnected"}]}}'
    ;;
  capabilities)
    emit '{"ok":true,"code":"OK","message":"argo capabilities","data":{"supervisor":"systemd","unit_installed":true,"commands":{"tunnel.start":{"supported":true},"tunnel.route":{"supported":true},"tunnel.attach":{"supported":false,"reason":"未发现内核 kctl"},"tunnel.login":{"supported":true,"since":3,"default_timeout":300,"cert":"/etc/argo/cert.pem","logged_in":false,"state":"none","nonblocking":true},"tunnel.create":{"supported":true,"account":"acct-1","zone":"example.com"}},"limits":{"tunnel_name_max":32},"notes":["临时隧道域名每次重建都可能变化"]}}'
    ;;
  route)
    [ "$sub" = "list" ] || fail
    emit '{"ok":true,"code":"OK","message":"routes","data":{"tunnel":"default","mode":"quick","count":1,"routes":[{"host":"svc.example.com","path":"/","origin_port":30001,"origin_proto":"http","origin_host":"127.0.0.1","service":"http://127.0.0.1:30001","static":false,"static_dir":null,"updated_at":"2026-12-12T00:00:00Z"}],"config":null,"ingress_managed":"remote"}}'
    ;;
  health)
    hn=""
    for ((hi=0; hi<${#_a[@]}; hi++)); do
      if [ "${_a[$hi]}" = "--name" ]; then hn="${_a[$((hi+1))]:-}"; fi
    done
    if [ -n "$hn" ]; then
      emit '{"ok":true,"code":"OK","message":"argo health","data":{"tunnel":"default","running":true,"domain":"tunnel.example.com","domain_changed":false,"restarted":false,"actions":"无需处理"}}'
    else
      emit '{"ok":true,"code":"OK","message":"argo health (all)","data":{"all":true,"count":1,"tunnels":[{"name":"default","running":true,"domain":"tunnel.example.com","domain_changed":false,"restarted":false,"actions":"无需处理"}]}}'
    fi
    ;;
  *) fail ;;
esac
exit 0
'''


class ArgoFake(unittest.TestCase):
    """一棵临时 argo 安装树（假 kctl）。"""

    mode = "full"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-r3a-argo-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "argo")
        os.makedirs(self.root, exist_ok=True)
        self.kctl = os.path.join(self.root, "kctl.sh")
        with open(self.kctl, "w", encoding="utf-8") as fh:
            fh.write(FAKE_KCTL)
        os.chmod(self.kctl, 0o755)
        self._env = {k: os.environ.get(k) for k in
                     ("ARGO_ROOT", "ARGO_PREFIX", "FAKE_ARGO_MODE", "FAKE_ARGV_LOG")}

        def restore():
            for k, v in self._env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["ARGO_ROOT"] = self.root
        os.environ.pop("ARGO_PREFIX", None)
        os.environ["FAKE_ARGO_MODE"] = self.mode
        api_argo.reset_cache()

    def set_mode(self, mode: str) -> None:
        os.environ["FAKE_ARGO_MODE"] = mode
        api_argo.reset_cache()

    def remove_kctl(self) -> None:
        os.remove(self.kctl)
        api_argo.reset_cache()


# =========================================================================== 1. overview
class OverviewTests(ArgoFake):
    def test_overview_returns_every_block_in_one_call(self):
        doc = api_argo.overview()
        self.assertTrue(doc["ok"])
        self.assertTrue(doc["installed"])
        for key in ("install", "tunnels", "tunnels_meta", "links", "links_meta",
                    "journal", "journal_meta", "capabilities", "login",
                    "domain_memory"):
            self.assertIn(key, doc, key)
        self.assertTrue(doc["install"]["available"])
        self.assertEqual(doc["install"]["unit"], "argo-tunnel.service")
        self.assertEqual(doc["install"]["version"], "0.2.0")
        self.assertIn("2026.12.0", str(doc["install"]["cloudflared"]["version"]))
        self.assertTrue(doc["tunnels_meta"]["available"])
        self.assertTrue(doc["links_meta"]["available"])
        self.assertTrue(doc["journal_meta"]["available"])
        self.assertTrue(doc["capabilities"]["available"])
        # 登录摘要从 capabilities 归一化（不额外调 kctl）
        self.assertTrue(doc["login"]["available"])
        self.assertEqual(doc["login"]["state"], "none")
        self.assertIsNone(doc["login"]["url"])
        self.assertEqual(doc["domain_memory"]["key"], "acct-1:example.com")

    def test_tunnels_are_passed_through_field_by_field(self):
        """tunnels[] 必须与 argo 的 JSON 逐字段相同（契约 §1.6-2 的机器侧一半）。"""
        doc = api_argo.overview()
        self.assertEqual(len(doc["tunnels"]), 1)
        t = doc["tunnels"][0]
        self.assertEqual(t["name"], "default")
        self.assertEqual(t["mode"], "quick")
        self.assertEqual(t["domain"], "tunnel.example.com")
        self.assertEqual(t["state"], "running")
        self.assertEqual(t["reconnects"], 2)
        self.assertEqual(t["uptime_s"], 3600)
        self.assertEqual(t["stale"], False)
        self.assertEqual(t["origin"], {"port": 8080, "proto": "http",
                                       "host": "127.0.0.1", "url": "http://127.0.0.1:8080"})
        self.assertEqual(t["hosts"], [])
        self.assertEqual(t["routes"], 0)

    def test_links_and_journal_are_passed_through(self):
        doc = api_argo.overview()
        link = doc["links"][0]
        self.assertEqual(link["kind"], "local-service")
        self.assertEqual(link["tunnel"], "default")
        self.assertEqual(link["host"], "svc.example.com")
        self.assertEqual(link["origin_port"], 30001)
        self.assertEqual([e["event"] for e in doc["journal"]], ["start", "reconnect"])
        self.assertEqual(doc["journal_meta"]["total"], 2)

    def test_journal_is_limited_to_the_recent_20(self):
        """contract：`journal --limit 20`。limit 常量与 argv 都要对得上。"""
        log = os.path.join(self.tmp, "argv.log")
        os.environ["FAKE_ARGV_LOG"] = log
        api_argo.reset_cache()
        api_argo.overview()
        with open(log, encoding="utf-8") as fh:
            calls = [line.strip() for line in fh if line.strip()]
        self.assertIn(f"journal --limit {api_argo.JOURNAL_LIMIT} --json", calls)
        self.assertIn("tunnels list --json", calls)
        self.assertIn("links list --json", calls)
        self.assertIn("capabilities --json", calls)

    def test_missing_kctl_is_reported_not_500(self):
        self.remove_kctl()
        doc = api_argo.overview()
        self.assertTrue(doc["ok"], "接口本身不能因为没装就报错")
        self.assertFalse(doc["installed"])
        self.assertFalse(doc["install"]["available"])
        self.assertIn("没有 Argo", doc["install"]["reason"])
        self.assertEqual(doc["tunnels"], [])
        self.assertFalse(doc["tunnels_meta"]["available"])
        self.assertTrue(doc["tunnels_meta"]["reason"])
        self.assertFalse(doc["links_meta"]["available"])
        self.assertFalse(doc["capabilities"]["available"])

    def test_one_broken_subcommand_only_kills_its_own_block(self):
        """`tunnels list` 坏了，安装块 / 挂载 / 能力表仍然要如实可用。"""
        self.set_mode("no-tunnels")
        doc = api_argo.overview()
        self.assertTrue(doc["install"]["available"])
        self.assertEqual(doc["tunnels"], [])
        self.assertFalse(doc["tunnels_meta"]["available"])
        self.assertTrue(doc["tunnels_meta"]["reason"])
        self.assertTrue(doc["links_meta"]["available"])
        self.assertTrue(doc["capabilities"]["available"])

    def test_broken_kctl_marks_install_unavailable_with_reason(self):
        self.set_mode("broken")
        doc = api_argo.overview()
        self.assertTrue(doc["installed"])      # 文件在
        self.assertFalse(doc["install"]["available"])
        self.assertTrue(doc["install"]["reason"])

    def test_no_stale_values_after_a_failure(self):
        """先成功、再坏掉：第二次必须回空列表 + 原因，**不许**拿上一次的隧道冒充。"""
        first = api_argo.overview()
        self.assertEqual(len(first["tunnels"]), 1)
        self.set_mode("no-tunnels")
        second = api_argo.overview(force=True)
        self.assertEqual(second["tunnels"], [])
        self.assertFalse(second["tunnels_meta"]["available"])

    def test_cache_is_short_and_fresh_bypasses_it(self):
        a = api_argo.overview()
        self.assertFalse(a["cached"])
        self.assertLessEqual(a["cache_ttl"], 5.0, "契约：不许缓存 > 5s")
        b = api_argo.overview()
        self.assertTrue(b["cached"])
        c = api_argo.overview(force=True)
        self.assertFalse(c["cached"], "?fresh=1 必须穿透缓存")


# =========================================================================== 2. routes / health
class RoutesHealthTests(ArgoFake):
    def test_routes_are_passed_through(self):
        doc = api_argo.routes("default")
        self.assertTrue(doc["available"])
        self.assertEqual(doc["count"], 1)
        r = doc["routes"][0]
        self.assertEqual((r["host"], r["path"], r["origin_port"]), ("svc.example.com", "/", 30001))
        self.assertEqual(doc["ingress_managed"], "remote")

    def test_routes_failure_is_honest(self):
        self.remove_kctl()
        doc = api_argo.routes("default")
        self.assertFalse(doc["available"])
        self.assertEqual(doc["routes"], [])
        self.assertTrue(doc["reason"])

    def test_routes_rejects_a_bogus_name_before_touching_argo(self):
        doc = api_argo.routes("bad name with spaces")
        self.assertFalse(doc["available"])
        self.assertEqual(doc["routes"], [])
        self.assertIn("不合法", doc["reason"])

    def test_health_all_passes_each_tunnel_through(self):
        doc = api_argo.health()
        self.assertTrue(doc["available"])
        self.assertEqual(doc["count"], 1)
        self.assertEqual(doc["tunnels"][0]["name"], "default")
        self.assertEqual(doc["tunnels"][0]["actions"], "无需处理")

    def test_health_failure_is_honest(self):
        self.remove_kctl()
        doc = api_argo.health()
        self.assertFalse(doc["available"])
        self.assertEqual(doc["tunnels"], [])
        self.assertTrue(doc["reason"])


# =========================================================================== 3. 路由注册
class _FakeReq:
    def __init__(self, query: dict | None = None):
        self.query = {k: [v] for k, v in (query or {}).items()}

    def q(self, name, default=None):
        vals = self.query.get(name)
        return vals[0] if vals else default

    def q_int(self, name, default=0):
        try:
            return int(self.q(name, str(default)) or default)
        except Exception:
            return default

    def q_bool(self, name, default=False):
        v = (self.q(name) or '').lower()
        return default if not v else v in ('1', 'true', 'yes', 'on')


class RegistrationTests(ArgoFake):
    def test_endpoints_are_registered_and_callable(self):
        router = Router()
        api_argo.register(router, ctx=None)          # 处理器不依赖 ctx（纯只读）
        patterns = {(r.method, r.pattern) for r in router.routes}
        self.assertEqual(patterns, {
            ("GET", "/api/argo/overview"),
            ("GET", "/api/argo/login"),
            ("POST", "/api/argo/login"),
            ("POST", "/api/argo/named"),
            ("GET", "/api/argo/domain-memory"),
            ("GET", "/api/argo/routes"),
            ("GET", "/api/argo/health"),
            # 上一轮：挂载行查看节点客户端配置（只读）
            ("GET", "/api/argo/link-config"),
            # R6-C：「新建公网入口」的清单（形状与"只给能挂的"见
            # test_argo_entry_options.py —— 它要打桩内核字段表，不在这份里跑）
            ("GET", "/api/argo/entry-options"),
        })
        handlers = {r.pattern: r.handler for r in router.routes}
        ov = handlers["/api/argo/overview"](_FakeReq())
        self.assertTrue(ov["ok"])
        self.assertTrue(ov["installed"])
        routes = handlers["/api/argo/routes"](_FakeReq({"name": "default"}))
        self.assertTrue(routes["available"])
        health = handlers["/api/argo/health"](_FakeReq())
        self.assertTrue(health["available"])

    def test_overview_handler_honours_fresh_query(self):
        router = Router()
        api_argo.register(router, ctx=None)
        handler = {r.pattern: r.handler for r in router.routes}["/api/argo/overview"]
        handler(_FakeReq())
        self.assertTrue(handler(_FakeReq())["cached"])
        self.assertFalse(handler(_FakeReq({"fresh": "1"}))["cached"])


class UnitStateTruthTests(unittest.TestCase):
    """单元状态必须报**原始** systemd 态，不许把 activating 折成 active。

    2026-12-12 实测：Argo 的 `Restart=always` 单元在崩溃重启循环里报的是
    `activating (auto-restart)`，而旧的 `readers.systemd_state()` 会折成 `active`，
    页面于是写"运行中"—— 用户在面板上根本看不出隧道在反复失败。
    """

    def test_activating_is_not_flattened_to_active(self):
        from unittest import mock
        from pcc import api_argo, readers

        def fake_run(argv, timeout=4):
            if "is-active" in argv:
                return 0, "activating\n"
            return 0, "auto-restart\n"

        # kctl 路径要给一个**真实存在**的文件：`_collect_install` 在"没装"时会提前返回，
        # 压根走不到 systemd 那一段（第一版测试就是踩了这个，断言拿到 None）。
        ver = {"ok": True, "data": {"unit": "argo-tunnel.service", "version": "0.2.0"}}
        with mock.patch.object(readers, "run", side_effect=fake_run):
            block = api_argo._collect_install(ver, "/bin/sh")
        self.assertNotEqual(block.get("unit_state"), "active",
                            "activating 不许被折成 active（那是撒谎）")
        self.assertEqual(block.get("unit_state"), "activating")
        self.assertIn("重启", (block.get("unit_state_note") or ""))
        self.assertEqual(block.get("unit_substate"), "auto-restart")

    def test_helper_raw_keeps_activating(self):
        from unittest import mock
        from pcc import readers
        with mock.patch.object(readers, "run", side_effect=lambda a, timeout=4: (0, "activating\n")):
            self.assertEqual(readers.systemd_state_raw("x.service"), "activating")
            self.assertEqual(readers.systemd_state("x.service"), "active",
                             "门控口径保持旧行为（正在 activating 的服务算 active），只改展示口径")




class OriginCheckTests(unittest.TestCase):
    """回源端口 vs 伪装页端口：错位必须**说出来**（否则公网 502 没法解释）。

    2026-12-12 真机事故：landing 因为一次临时占用回退到 18081 并把设置也改成 18081，
    Argo 仍指向 18080 → 公网域名持续 502，而 argo 自己的 status/tunnels 全部"正常"。
    """

    def _fake_landing(self, running, port):
        from unittest import mock
        from pcc import landing as lm
        return mock.patch.object(lm, "status", return_value={"running": running, "port": port})

    def test_mismatch_is_reported_with_actionable_note(self):
        from pcc import api_argo
        with self._fake_landing(True, 18081):
            out = api_argo._origin_check([{"origin": {"port": 18080}}])
        self.assertTrue(out["mismatch"], "18081 在跑而 origin 是 18080，必须判为错位")
        self.assertIn("18081", out["note"])
        self.assertIn("18080", out["note"])

    def test_nothing_listening_is_reported(self):
        from pcc import api_argo
        with self._fake_landing(False, None):
            out = api_argo._origin_check([{"origin": {"port": 18080}}])
        self.assertFalse(out["listening"])
        self.assertFalse(out["mismatch"])
        self.assertIn("502", out["note"])

    def test_no_origin_port_is_not_guessed(self):
        from pcc import api_argo
        out = api_argo._origin_check([{}])
        self.assertIsNone(out["origin_port"])
        self.assertEqual(out["note"], "隧道没有报回源端口")


class LandingFallbackPersistTests(unittest.TestCase):
    """端口**回退不落盘**：一次临时占用不许把 landing 永久挪走（会让 Argo 静默 502）。"""

    def test_fallback_is_guarded_before_persist(self):
        import inspect
        from pcc import landing
        src = inspect.getsource(landing.start)
        self.assertIn("if not fallback_used:", src,
                      "回写端口必须被 'if not fallback_used' 守住")
        # 落盘那一行必须**缩进**在这个 if 里面（也就是被守卫）
        idx = src.index("if not fallback_used:")
        seg = src[idx:idx + 120]
        self.assertIn("_write_setting(SETTING_PORT", seg,
                      "写回端口要在这个守卫里面")

    def test_preferred_port_is_retried_before_fallback(self):
        """重启竞态：旧进程还占着首选端口时，要**先等**，不许立刻回退到 18081。

        2026-12-12 真机：每次 systemd 重启 pcc-server，landing 都因为 bind 失败
        立刻跑到 18081，而 Argo 回源写死 18080 → 每次升级后公网都 502。
        """
        import inspect
        from pcc import landing
        src = inspect.getsource(landing._bind_with_avoidance)
        self.assertIn("PREFERRED_RETRIES", src, "必须有首选端口重试")
        self.assertLess(src.index("PREFERRED_RETRIES"),
                        src.index("pick_free_port"),
                        "重试要发生在回退（pick_free_port）之前")
        self.assertGreaterEqual(landing.PREFERRED_RETRIES, 3)
        self.assertGreater(landing.PREFERRED_RETRY_DELAY, 0)


if __name__ == "__main__":
    unittest.main()


class PortProbeSemanticsTests(unittest.TestCase):
    """端口探测的口径必须**与被探测的服务一致**（都带 SO_REUSEADDR）。

    2026-12-12 真机：每次升级 pcc-server，landing 都从 18080 掉到 18081，
    而 Argo 回源写死 18080 → 公网 502。根因是 `ports._tcp_free` 最后那条
    "通配绑定兜底"**没带 SO_REUSEADDR**，把 TIME_WAIT 残留当成了"端口被占"；
    而真正要 bind 的 ThreadingHTTPServer 是带 SO_REUSEADDR 的。
    """

    def test_wildcard_probe_uses_reuseaddr(self):
        import inspect
        from pcc import ports
        src = inspect.getsource(ports._tcp_free)
        idx = src.index("0.0.0.0")
        tail = src[idx:]
        self.assertIn("SO_REUSEADDR", tail,
                      "通配绑定兜底必须带 SO_REUSEADDR，否则 TIME_WAIT 会被误判成占用")

    def test_landing_autostart_runs_off_the_boot_path(self):
        import inspect
        import main as srv_main
        src = inspect.getsource(srv_main._maybe_autostart_landing)
        self.assertIn("threading.Thread", src,
                      "自动拉起要放后台线程：等端口的时间不许拖慢面板启动")
