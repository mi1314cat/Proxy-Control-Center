"""建节点表单里四个「内核可选能力」跟着 kctl capabilities 走的契约测试（问题 1）。

用户反馈的原话：PCC 建节点表单里这三项**仍然是死的**——
    端口跳跃：默认关闭 区间默认 30000-31000  不可设置
    ECH：    默认关闭                        不可设置
    拥塞控制：默认 默认/自动，BBR profile standard  不可设置
而内核侧 `kctl.sh server node create` 早就支持
`--hop / --ech / --ech-domain / --congestion / --bbr-profile`（kctl.sh:31-34、:190-191），
capabilities 里也声明了这些开关。

根因：PCC 的 `create` 块把这四项写死成静态文案。所以这里要钉死：

  1. **新 kctl**（options 里四个开关都在）→ `create.fields.*.supported` 全是 True，
     默认值/枚举/区间/ECH 版本闸门**从 capabilities 读**（不是前端或 PCC 自己写死）；
     `constraints.unsupported_fields` 被清空；
  2. **旧 kctl**（options 里一个都没有）→ 四个字段仍然 supported=False，并且
     `reason` 说清"缺哪个开关、要升级什么"；`unsupported_fields` 保持原样；
  3. **旧 kctl 收到新选项**（用户拿新前端连旧机器 / 直接打 API）→ 409 明说，
     绝不静默丢弃用户填的值；
  4. `--hop` 起点 ≠ `--port` → **后端 400 且一次 kctl 都不调**（连 capabilities 都不查）；
     前端同样拦（`web/src/lib/hy2CreateForm.ts`，这里用 node 真跑它的纯函数）。

假 kctl 只按 argv 输出写死 JSON、并把每次调用记进文件，所以"有没有调 kctl""调了什么"
都是可断言的事实。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"
ENV_REC = "PCC_TEST_HY2OPT_REC"
ENV_DATA = "PCC_TEST_HY2OPT_DATA"

#: 与面板 `__node_create` 机器入口的成功 payload 同构（字段名逐字对齐）
CREATED_OK = {
    "ok": True, "created": True, "started": False, "name": "tokyo",
    "file": "/etc/hysteria/tokyo.yaml", "cert": "/etc/hysteria/server-tokyo.crt",
    "key": "/etc/hysteria/server-tokyo.key", "sni": "bing.com", "port": 18443,
    "obfs": False, "bandwidth": "", "unit": "hysteria-server@tokyo.service",
    "unit_template": True, "validated": True,
    "client_yaml": "/root/catmi/hy2/nodes/tokyo/client.yaml",
}

#: 新 kctl 的 capabilities —— 逐字照抄 hysteria2-core/kctl.sh:186-204
CAPS_NEW = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth", "--hop", "--ech", "--ech-domain",
                        "--congestion", "--bbr-profile", "--cert-mode"],
            "defaults": {"cert_mode": "auto", "ech": "off",
                         "congestion": "未设置(内核默认)",
                         "bbr_profile": "未设置(内核按 standard)",
                         "hop": "未开启(单端口)"},
            "note": ("复用面板 create_server_config / node_add_noninteractive；创建后不启停服务。"
                     "--hop 起始-结束: 1024≤起≤止≤65535 且跨度≤10000, 起点即主监听端口"
                     "(--port 可省略, 给了就必须等于起点); "
                     "--ech on|off: 面板用真内核版本判闸, 需 ≥2.12.3(--ech-domain 指定外层 public-name); "
                     "--congestion bbr|reno + --bbr-profile standard|aggressive|conservative"
                     "(仅 bbr; 内核字段名 bbrProfile, reno 带 profile → exit 2); "
                     "--cert-mode copy|link|auto"),
        },
    },
}

#: 旧 kctl 的 capabilities：只有升级前那 7 个开关
CAPS_OLD = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {
            "supported": True, "since": 2, "isolated": False,
            "options": ["--name", "--domain", "--cert", "--key", "--port",
                        "--obfs", "--bandwidth"],
        },
    },
}

_FAKE_KCTL = """#!/bin/bash
rec="${PCC_TEST_HY2OPT_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\\n' "$*" >> "$rec"; fi
d="${PCC_TEST_HY2OPT_DATA:-}"
case "$*" in
  *"capabilities"*) cat "$d/caps.json" ;;
  *"server node create"*) cat "$d/create.json"; exit "$(cat "$d/create.rc")" ;;
  *)
    # nodes / relay list / shunt show 等只读命令：回一个空 but ok 的 payload，
    # 让 overview 的 create 块能真跑出来（不关心别的字段）。
    printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{},"meta":{"schema":1,"project":"hysteria2"}}' ;;
esac
"""


class _Base(unittest.TestCase):
    caps = CAPS_NEW

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2opts-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_REC, ENV_DATA)}
        os.environ[ENV_REC] = self.rec
        kernelcli.invalidate()
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        self._write_kctl(self.caps)

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _write_kctl(self, caps) -> None:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        docs = {
            "caps.json": {"ok": True, "code": "OK", "message": "", "data": caps,
                          "meta": {"schema": 1, "project": "hysteria2"}},
            "create.json": {"ok": True, "code": "OK", "message": "created",
                            "data": CREATED_OK, "meta": {"schema": 1, "project": "hysteria2"}},
        }
        for name, doc in docs.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        with open(os.path.join(data, "create.rc"), "w", encoding="utf-8") as fh:
            fh.write("0")
        os.environ[ENV_DATA] = data
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir

    # ---------------------------------------------------------------- helpers
    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def create_calls(self) -> list[str]:
        return [c for c in self.calls() if "server node create" in c]

    def _app(self):
        from pcc import api_hy2
        from pcc.web import App, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                return None

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        return app

    def call(self, body, method="POST", path="/api/client/hysteria2/node",
             query=None):
        from pcc.util import ApiError
        from pcc.web import Request
        req = Request()
        req.method = method
        req.path = path
        req.query = query or {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        app = self._app()
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body

    def overview(self) -> dict:
        status, body = self.call(None, method="GET",
                                 path="/api/client/hysteria2/overview")
        self.assertEqual(status, 200, body)
        return body


# ===================================================================== 新 kctl
class NewKctlOptionsTest(_Base):
    """新 kctl（4 个 option 都在）→ 字段可填，默认值/约束来自 capabilities。"""

    def test_four_fields_are_settable(self):
        create = self.overview()["create"]
        self.assertTrue(create["available"], create)
        fields = create["fields"]
        for key, flag in (("hop", "--hop"), ("ech", "--ech"),
                          ("congestion", "--congestion"),
                          ("bbr_profile", "--bbr-profile")):
            self.assertTrue(fields[key]["supported"], f"{key} 应当可设置：{fields[key]}")
            self.assertEqual(fields[key]["flag"], flag)
            self.assertEqual(fields[key]["reason"], "")
        # 四个都支持了，就不该再出现在"不可设置"名单里
        self.assertEqual(create["constraints"]["unsupported_fields"], [])
        # 旧字段仍然在（前端与老断言都还读它）
        self.assertEqual(create["constraints"]["port_max"], 65535)

    def test_defaults_and_constraints_come_from_capabilities(self):
        """默认值必须等于 kctl 自己声明的 defaults（不是 PCC/前端另写一份）。"""
        create = self.overview()["create"]
        self.assertEqual(create["caps_defaults"]["hop"], "未开启(单端口)")
        fields = create["fields"]
        self.assertEqual(fields["hop"]["default"], "未开启(单端口)")
        self.assertEqual(fields["ech"]["default"], "off")
        self.assertFalse(fields["ech"]["default_on"])
        self.assertEqual(fields["congestion"]["default"], "未设置(内核默认)")
        self.assertEqual(fields["bbr_profile"]["default"], "未设置(内核按 standard)")
        # --hop 的区间/跨度（kctl.sh:1337-1340）
        hop = fields["hop"]["constraints"]
        self.assertEqual((hop["min"], hop["max"], hop["span_max"]), (1024, 65535, 10000))
        self.assertTrue(hop["start_equals_port"])
        self.assertEqual(hop["range_hint"], "30000-31000")
        # 枚举（从 capabilities 的 note 解析）
        self.assertEqual(fields["congestion"]["values"], ["bbr", "reno"])
        self.assertEqual(fields["bbr_profile"]["values"],
                         ["standard", "aggressive", "conservative"])
        self.assertEqual(fields["ech"]["values"], ["on", "off"])
        # ECH 的内核版本闸门（kctl.sh:198 的 note）
        self.assertEqual(fields["ech"]["constraints"]["min_engine_version"], "2.12.3")

    def test_all_four_options_reach_kctl(self):
        status, body = self.call({
            "name": "tokyo", "port": 18443, "domain": "bing.com",
            "hop": "18443-19443", "ech": True, "ech_domain": "cloudflare.com",
            "congestion": "bbr", "bbr_profile": "aggressive",
        })
        self.assertEqual(status, 200, body)
        create = self.create_calls()
        self.assertEqual(len(create), 1, self.calls())
        argv = create[0]
        self.assertIn("--hop 18443-19443", argv)
        self.assertIn("--ech on", argv)
        self.assertIn("--ech-domain cloudflare.com", argv)
        self.assertIn("--congestion bbr", argv)
        self.assertIn("--bbr-profile aggressive", argv)
        # 顺序与 kctl 用法行一致（--hop → --ech → --ech-domain → --congestion → --bbr-profile）
        order = [argv.index(x) for x in ("--hop", "--ech ", "--ech-domain",
                                         "--congestion", "--bbr-profile")]
        self.assertEqual(order, sorted(order), argv)
        # 回显给用户的结果里能核对"到底生效了什么"
        self.assertEqual(body["node"]["hop"], "18443-19443")
        self.assertEqual(body["node"]["ech"], "on")
        self.assertEqual(body["node"]["ech_domain"], "cloudflare.com")
        self.assertEqual(body["node"]["congestion"], "bbr")
        self.assertEqual(body["node"]["bbr_profile"], "aggressive")

    def test_untouched_options_are_not_sent(self):
        """四项都不碰 → argv 里一个都不出现（旧 kctl 收到的命令与升级前完全一样）。"""
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 200, body)
        argv = self.create_calls()[0]
        for flag in ("--hop", "--ech", "--ech-domain", "--congestion", "--bbr-profile"):
            self.assertNotIn(flag, argv)

    def test_hop_start_must_equal_port(self):
        """`--hop` 起点 ≠ `--port`：后端拦（400），而且**一次 kctl 都不调**。"""
        for hop, port in (("30000-31000", 18443), ("18444-19443", 18443),
                          ("1000-2000", 18443)):
            status, body = self.call({"name": "tokyo", "port": port,
                                      "domain": "bing.com", "hop": hop})
            self.assertEqual(status, 400, body)
            self.assertEqual(body["code"], "bad_request")
            self.assertIn("起点必须等于监听端口", body["message"])
            # 说清"怎么改"：两个数字都要出现
            self.assertIn(str(port), body["message"])
        self.assertEqual(self.calls(), [], "校验失败时一次都不该调 kctl")

    def test_hop_low_start_is_rejected(self):
        status, body = self.call({"name": "tokyo", "port": 1000,
                                  "domain": "bing.com", "hop": "1000-2000"})
        self.assertEqual(status, 400, body)
        self.assertIn("1024", body["message"])
        self.assertEqual(self.calls(), [])

    def test_hop_span_is_capped(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com",
                                  "hop": "18443-28500"})       # 跨度 10057 > 10000
        self.assertEqual(status, 400, body)
        self.assertIn("跨度", body["message"])
        self.assertEqual(self.calls(), [])

    def test_ech_domain_requires_ech_on(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com",
                                  "ech_domain": "cloudflare.com"})
        self.assertEqual(status, 400, body)
        self.assertIn("ECH", body["message"])
        self.assertEqual(self.calls(), [])

    def test_bbr_profile_requires_bbr(self):
        """reno 带 profile / 没选 congestion 就填 profile → 400（内核会 exit 2）。"""
        for congestion in ("", "reno"):
            status, body = self.call({"name": "tokyo", "port": 18443,
                                      "domain": "bing.com",
                                      "congestion": congestion,
                                      "bbr_profile": "standard"})
            self.assertEqual(status, 400, body)
            self.assertIn("bbr", body["message"])
        self.assertEqual(self.calls(), [])

    def test_unknown_enum_values_are_rejected_with_the_list(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com", "congestion": "cubic"})
        self.assertEqual(status, 400, body)
        self.assertIn("bbr", body["message"])
        self.assertIn("reno", body["message"])
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com", "congestion": "bbr",
                                  "bbr_profile": "turbo"})
        self.assertEqual(status, 400, body)
        self.assertIn("aggressive", body["message"])
        self.assertEqual(self.calls(), [])


# ===================================================================== 旧 kctl
class OldKctlOptionsTest(_Base):
    """旧 kctl（一个 option 都没有）→ 仍然"不可设置"，且文案说明原因。"""

    caps = CAPS_OLD

    def test_fields_stay_settable_false_with_reason(self):
        create = self.overview()["create"]
        self.assertTrue(create["available"], "旧 kctl 仍然可以建节点")
        fields = create["fields"]
        for key in ("hop", "ech", "congestion", "bbr_profile"):
            self.assertFalse(fields[key]["supported"], fields[key])
            reason = fields[key]["reason"]
            self.assertTrue(reason, f"{key} 不支持时必须给出原因")
            self.assertIn(fields[key]["flag"], reason, reason)
            self.assertIn("升级", reason, reason)
        # 前端唯一用来画"不可设置"的名单保持原样（旧 kctl 确实一个都不认）
        self.assertEqual(create["constraints"]["unsupported_fields"],
                         ["port_hopping", "ech", "congestion", "bbr_profile"])

    def test_requesting_a_new_option_is_refused_not_dropped(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com",
                                  "hop": "18443-19443"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "option_unsupported")
        self.assertIn("--hop", body["message"])
        self.assertIn("升级", body["message"])
        # 明确拒绝 = 一次创建都没发生（用户不会以为"开了"其实没开）
        self.assertEqual(self.create_calls(), [])
        self.assertEqual(body["detail"]["unsupported"][0]["field"], "hop")

    def test_old_kctl_still_creates_without_the_options(self):
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com"})
        self.assertEqual(status, 200, body)
        argv = self.create_calls()[0]
        for flag in ("--hop", "--ech", "--congestion", "--bbr-profile"):
            self.assertNotIn(flag, argv)

    def test_ech_off_is_not_treated_as_requesting_ech(self):
        """`ech: false` / 空 = 用内核默认，旧 kctl 不该因此被拒。"""
        status, body = self.call({"name": "tokyo", "port": 18443,
                                  "domain": "bing.com", "ech": False})
        self.assertEqual(status, 200, body)


# ===================================================================== 前端纯函数
def _find_node() -> str:
    return shutil.which("node") or ""


def _find_tsc() -> str:
    cand = os.path.join(ROOT, "web", "node_modules", ".bin", "tsc")
    return cand if os.path.isfile(cand) else ""


class FrontendFormTest(unittest.TestCase):
    """`web/src/lib/hy2CreateForm.ts` 的纯函数**真跑一遍**（tsc 编成 commonjs 再 node）。

    "前端拦"不能只靠 grep 源码：用户要求的是"起点 ≠ 端口时表单拦住并给人话解释"，
    那就把这个规则当函数跑。没有 node/tsc 的环境跳过（不假装通过）。
    """

    @classmethod
    def setUpClass(cls):
        cls.node = _find_node()
        cls.tsc = _find_tsc()
        cls.tmp = tempfile.mkdtemp(prefix="pcc-hy2form-")
        cls.js = ""
        if not (cls.node and cls.tsc):
            return
        src = os.path.join(ROOT, "web", "src", "lib", "hy2CreateForm.ts")
        proc = subprocess.run(
            [cls.tsc, "--target", "es2019", "--module", "commonjs",
             "--strict", "--outDir", cls.tmp, src],
            capture_output=True, text=True)
        path = os.path.join(cls.tmp, "hy2CreateForm.js")
        if proc.returncode == 0 and os.path.isfile(path):
            cls.js = path
        cls.compile_err = (proc.stderr or "")[-800:]

    def _run(self, body: str) -> dict:
        if not self.js:
            self.skipTest(f"没有可用的 node/tsc 工具链：{getattr(self, 'compile_err', '')}")
        script = os.path.join(self.tmp, "probe.js")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("const m = require(%r);\n" % self.js)
            fh.write("const out = (() => {%s})();\n" % body)
            fh.write("process.stdout.write(JSON.stringify(out));\n")
        proc = subprocess.run([self.node, script], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        return json.loads(proc.stdout)

    def test_hop_start_must_equal_port(self):
        out = self._run("""
          const x = {hopOn: true, hopStart: '30000', hopEnd: '31000',
                     echOn: false, echDomain: '', congestion: '', bbrProfile: ''};
          return {bad: m.checkHop(x, '18443'),
                  ok: m.checkHop({...x, hopStart: '18443', hopEnd: '19443'}, '18443')};
        """)
        self.assertTrue(out["bad"], "起点 ≠ 端口必须报错")
        self.assertIn("起点必须等于监听端口", out["bad"][0])
        self.assertEqual(out["ok"], [], "起点 = 端口时不该报错")

    def test_hop_span_and_bounds(self):
        out = self._run("""
          const base = {hopOn: true, echOn: false, echDomain: '',
                        congestion: '', bbrProfile: ''};
          return {
            span: m.checkHop({...base, hopStart: '18443', hopEnd: '28500'}, '18443'),
            low: m.checkHop({...base, hopStart: '80', hopEnd: '90'}, '80'),
            order: m.checkHop({...base, hopStart: '19000', hopEnd: '18443'}, '19000'),
            off: m.checkHop({...base, hopOn: false, hopStart: '1', hopEnd: '2'}, '18443'),
          };
        """)
        self.assertTrue(any("跨度" in e for e in out["span"]), out["span"])
        self.assertTrue(any("≥1024" in e for e in out["low"]), out["low"])
        self.assertTrue(any("起点不能大于终点" in e for e in out["order"]), out["order"])
        self.assertEqual(out["off"], [])

    def test_profile_requires_bbr(self):
        out = self._run("""
          const x = {hopOn: false, hopStart: '', hopEnd: '', echOn: false,
                     echDomain: '', congestion: 'reno', bbrProfile: 'standard'};
          return {reno: m.checkCongestionSemantics(x),
                  bbr: m.checkCongestionSemantics({...x, congestion: 'bbr'}),
                  none: m.checkCongestionSemantics({...x, congestion: ''})};
        """)
        self.assertTrue(any("只能和拥塞控制 bbr 一起用" in e for e in out["reno"]), out["reno"])
        self.assertEqual(out["bbr"], [])
        self.assertTrue(out["none"], "没选 bbr 就填 profile 必须拦")

    def test_body_only_carries_supported_and_filled_fields(self):
        out = self._run("""
          const x = {hopOn: true, hopStart: '18443', hopEnd: '19443',
                     echOn: true, echDomain: 'cloudflare.com',
                     congestion: 'bbr', bbrProfile: 'aggressive'};
          const all = {hop: {supported: true}, ech: {supported: true},
                       congestion: {supported: true}, bbr_profile: {supported: true}};
          const old = {hop: {supported: false}, ech: {supported: false},
                       congestion: {supported: false}, bbr_profile: {supported: false}};
          return {all: m.buildExtrasBody(x, all), old: m.buildExtrasBody(x, old),
                  empty: m.buildExtrasBody({...x, hopOn: false, echOn: false,
                                           echDomain: '', congestion: '',
                                           bbrProfile: ''}, all)};
        """)
        self.assertEqual(out["all"]["hop"], "18443-19443")
        self.assertEqual(out["all"]["ech"], "on")
        self.assertEqual(out["all"]["ech_domain"], "cloudflare.com")
        self.assertEqual(out["all"]["congestion"], "bbr")
        self.assertEqual(out["all"]["bbr_profile"], "aggressive")
        self.assertEqual(out["old"], {}, "旧 kctl 上一个新选项都不许发")
        self.assertEqual(out["empty"], {})


class FrontendWiringTest(unittest.TestCase):
    """前端源码自查：四个控件 + 每个都带 Help（FEATURES.zh.md 章节）+ "默认：…" 小字。"""

    def _src(self) -> str:
        with open(os.path.join(ROOT, "web", "src", "components", "Hy2Workspace.tsx"),
                  encoding="utf-8") as fh:
            return fh.read()

    def _lib(self) -> str:
        with open(os.path.join(ROOT, "web", "src", "lib", "hy2CreateForm.ts"),
                  encoding="utf-8") as fh:
            return fh.read()

    def test_four_controls_are_wired_to_capabilities(self):
        src = self._src()
        # 四个控件都挂在 capabilities 派生的 fields 上（不是写死）
        for key in ("fHop?.supported", "fEch?.supported", "fCong?.supported",
                    "fBbr?.supported"):
            self.assertIn(key, src)
        # 端口跳跃的标签在「填个数自动挑」改造里从"区间"改成了「端口跳跃（可选）」；
        # 这里同时接受两种写法（旧前端/新前端都算接上了 capabilities）
        for label in ("端口跳跃", "ECH（加密 SNI", "拥塞控制", "BBR profile"):
            self.assertIn(label, src)
        # 每个控件都带说明（Help，来源 FEATURES.zh.md）与"默认：…"
        for field in ("hop", "ech", "congestion", "bbr"):
            self.assertIn(f'<CreateHelp field="{field}" />', src)
        for label in ("默认：", "默认："):
            self.assertIn(label, src)
        # 旧 kctl 的降级：不可设置只由 supported 决定
        self.assertIn("extraUnsupported", src)

    def test_help_texts_point_at_features_doc(self):
        src = self._src()
        for section in ("§3.2", "§3.4", "§3.8"):
            self.assertIn(section, src)
        # 文案不能再声称"kctl 不接受"（那是旧事实，已修）
        self.assertNotIn("kctl 没有 --congestion 参数", src)
        self.assertNotIn("不接受跳跃参数", src)

    def test_lib_mirrors_the_kernel_rules(self):
        lib = self._lib()
        self.assertIn("1024", lib)
        self.assertIn("spanMax", lib)
        self.assertIn("起点必须等于监听端口", lib)
        self.assertIn("只能和拥塞控制 bbr 一起用", lib)


if __name__ == "__main__":
    unittest.main()
