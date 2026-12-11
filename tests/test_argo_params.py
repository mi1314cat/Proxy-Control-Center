"""`tunnel.start` 的参数精简 + `advanced` / `show_if`（R3-A §1.3 / §1.4）。

用户原话（P2）："创建隧道让我填的东西太多，只要名字和端口"。
这份测试把"精简"钉成可执行的事实，而不是一句文案：

  1. 参数**只有** name/port/mode/token/domain/proto/timeout（`creds` 已删）——
     与契约 §1.3 的 JSON 逐个对齐；
  2. 默认视图只露 name + port；mode/token/domain/proto/timeout 全部 `advanced`；
  3. token/domain 只在 `mode=named` 时出现（`show_if`）；
  4. exec 带 `--name {name}`，token **只走环境变量**（不进 argv）；
  5. 新增 route.add / route.remove / tunnel.attach.node / tunnel.attach.service，
     并且**没有**"删除隧道"动作（argo 当前版本没有 `tunnels remove`）。

外加一段真行为测试：把 `web/src/lib/actionParams.ts` 用仓库自带的 tsc 转成 JS，
在 node 里跑 `splitParams` / `collectParams` / `showIfMet` / `autoTunnelName` ——
纯逻辑不许只靠"源码里有这个字符串"来证明。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions, spec as pccspec  # noqa: E402

MANIFESTS = os.path.join(ROOT, "manifests")
ARGO_MANIFEST = os.path.join(MANIFESTS, "projects", "argo.json")
WEB = os.path.join(ROOT, "web")


def _load_manifest() -> dict:
    with open(ARGO_MANIFEST, encoding="utf-8") as fh:
        return json.load(fh)


def _action(manifest: dict, action_id: str) -> dict:
    for a in manifest["actions"]:
        if a["id"] == action_id:
            return a
    raise AssertionError(f"清单里没有动作 {action_id}")


class StartParamsTests(unittest.TestCase):
    """契约 §1.3 的参数表（钉死）。"""

    def setUp(self):
        self.manifest = _load_manifest()
        self.start = _action(self.manifest, "tunnel.start")
        self.params = self.start["params"]

    def test_param_set_is_exactly_the_contracted_seven(self):
        self.assertEqual(list(self.params), ["name", "port", "mode", "token",
                                             "domain", "proto", "timeout"])
        # 老的 7 参数里 `creds` 被删掉了（P2：填太多；凭据只留 token 一条路）
        self.assertNotIn("creds", self.params)

    def test_only_port_is_required_and_name_is_optional_in_practice(self):
        self.assertTrue(self.params["port"]["required"])
        self.assertNotIn("required", self.params["name"])
        self.assertEqual(self.params["port"]["kind"], "port")
        self.assertEqual(self.params["port"]["default"], 8080)

    def test_advanced_covers_everything_but_name_and_port(self):
        advanced = {k for k, v in self.params.items() if v.get("advanced")}
        self.assertEqual(advanced, {"mode", "token", "domain", "proto", "timeout"})
        for k in ("name", "port"):
            self.assertFalse(self.params[k].get("advanced"), k)

    def test_show_if_only_on_named_only_fields(self):
        cond = {k: v.get("show_if") for k, v in self.params.items() if v.get("show_if")}
        self.assertEqual(cond, {"token": {"mode": ["named"]},
                                "domain": {"mode": ["named"]}})

    def test_exec_has_name_flag_and_no_creds_flag(self):
        args = self.start["exec"]["args"]
        self.assertEqual(args[:2], ["tunnel", "start"])
        self.assertEqual(args[args.index("--port") - 2:args.index("--port") + 2],
                         ["--name", "{name}", "--port", "{port}"])
        self.assertNotIn("--creds", args)
        self.assertEqual(args[-1], "--json")

    def test_token_only_travels_in_the_environment(self):
        self.assertEqual(self.start["exec"]["env"], {"ARGO_TUNNEL_TOKEN": "{token}"})
        self.assertNotIn("{token}", self.start["exec"]["args"])

    def test_defaults_are_really_submitted(self):
        """不展开「高级」也要能执行：默认值必须落进 argv。"""
        act = actions.Registry(MANIFESTS).project("argo").action("tunnel.start")
        spec = pccspec.ActionSpec("argo", act.raw)
        clean = pccspec.validate_params(spec, {"port": 8080})
        argv, env, _cwd = pccspec.build_argv(spec, {**clean, "_install_dir": "/opt/argo"})
        self.assertEqual(argv[argv.index("--tunnel") + 1], "quick")
        self.assertEqual(argv[argv.index("--proto") + 1], "http2")
        self.assertEqual(argv[argv.index("--timeout") + 1], "45")
        self.assertEqual(argv[argv.index("--name") + 1], "default")
        self.assertEqual(env.get("ARGO_TUNNEL_TOKEN"), "")

    def test_named_mode_flags_are_passed_through(self):
        act = actions.Registry(MANIFESTS).project("argo").action("tunnel.start")
        spec = pccspec.ActionSpec("argo", act.raw)
        clean = pccspec.validate_params(spec, {
            "name": "tunnel-01", "port": 9000, "mode": "named",
            "token": "tok-XYZ", "domain": "app.example.com",
            "proto": "quic", "timeout": 60})
        argv, env, _cwd = pccspec.build_argv(spec, {**clean, "_install_dir": "/opt/argo"})
        self.assertEqual(argv[argv.index("--name") + 1], "tunnel-01")
        self.assertEqual(argv[argv.index("--tunnel") + 1], "named")
        self.assertEqual(argv[argv.index("--domain") + 1], "app.example.com")
        self.assertEqual(argv[argv.index("--proto") + 1], "quic")
        self.assertFalse(any("tok-XYZ" in a for a in argv), "token 不许进 argv")
        self.assertEqual(env.get("ARGO_TUNNEL_TOKEN"), "tok-XYZ")


class NewActionsTests(unittest.TestCase):
    """§1.3 新增的四个动作 + 明确不做的"删除隧道"。"""

    def setUp(self):
        self.manifest = _load_manifest()
        self.reg = actions.Registry(MANIFESTS).project("argo")
        self.ids = [a.id for a in self.reg.actions()]

    def test_route_add_and_remove_exist_with_the_contracted_flags(self):
        add = _action(self.manifest, "route.add")
        args = add["exec"]["args"]
        self.assertEqual(args[:3], ["route", "add", "--name"])
        self.assertIn("--host", args)
        self.assertIn("--origin-port", args)
        self.assertNotIn("--name", _action(self.manifest, "route.remove")["exec"]["args"][3:])
        rm = _action(self.manifest, "route.remove")
        self.assertIn("--host", rm["exec"]["args"])
        self.assertIn("--name", rm["exec"]["args"])

    def test_attach_actions_cover_kernel_node_and_local_service(self):
        node = _action(self.manifest, "tunnel.attach.node")
        self.assertIn("--node", node["exec"]["args"])
        self.assertIn("--project", node["exec"]["args"])
        self.assertEqual(node["params"]["project"]["values"],
                         ["xray", "mihomo", "sing-box"])
        svc = _action(self.manifest, "tunnel.attach.service")
        self.assertIn("local-service", svc["exec"]["args"])
        self.assertIn("--service", svc["exec"]["args"])
        self.assertIn("--host", svc["exec"]["args"])

    def test_new_actions_say_named_only_in_their_description(self):
        for aid in ("route.add", "route.remove", "tunnel.attach.node", "tunnel.attach.service"):
            desc = _action(self.manifest, aid)["description"]
            self.assertIn("named", desc, f"{aid} 必须说清「只有 named 才有意义」")

    def test_every_card_action_takes_a_tunnel_name(self):
        """卡片上的按钮只作用于这一条：stop/restart/sync/domain/rollback/journal/status
        都要有 `name` 参数并翻成 `--name`。"""
        for aid in ("tunnel.stop", "tunnel.restart", "tunnel.sync", "tunnel.domain",
                    "tunnel.rollback", "tunnel.journal", "tunnel.status"):
            act = _action(self.manifest, aid)
            self.assertIn("name", act["params"], aid)
            self.assertIn("--name", act["exec"]["args"], aid)

    def test_there_is_no_delete_tunnel_action(self):
        """argo 当前版本的 kctl 只有 `tunnels list`，没有 remove —— 不许在 UI 上造一个。"""
        for aid in self.ids:
            self.assertNotIn(aid, ("tunnel.remove", "tunnel.delete", "tunnel.destroy"))
        mixed = [a for a in self.manifest["actions"]
                 if a["id"].startswith("tunnel.") and "remove" in a["id"]]
        self.assertEqual(mixed, [], "隧道级不许有 remove；只有 route.remove（ingress 路由）")

    def test_panel_open_stays_an_escape_hatch(self):
        panel = _action(self.manifest, "panel.open")
        self.assertEqual(panel["exec"]["kind"], "pty")
        self.assertIn("逃生门", panel["description"])


class ParamLogicBehaviourTests(unittest.TestCase):
    """把 `web/src/lib/actionParams.ts` 真跑起来（tsc → node），不靠字符串断言。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pcc-r3a-ts-")
        src = os.path.join(WEB, "src", "lib", "actionParams.ts")
        tsc = os.path.join(WEB, "node_modules", ".bin", "tsc")
        if not (os.path.isfile(tsc) and os.path.isfile(src)):
            raise unittest.SkipTest("web/node_modules 里没有 tsc（前端依赖未安装）")
        proc = subprocess.run(
            [tsc, src, "--outDir", cls.tmp, "--module", "commonjs",
             "--target", "ES2020", "--skipLibCheck"],
            capture_output=True, text=True, cwd=WEB)
        if proc.returncode != 0:
            raise AssertionError(f"tsc 编译 actionParams.ts 失败：{proc.stdout}{proc.stderr}")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _node(self, script: str) -> str:
        mod = os.path.join(self.tmp, "actionParams.js")
        code = f"const m = require({json.dumps(mod)});\n{script}"
        proc = subprocess.run(["node", "-e", code], capture_output=True, text=True)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr.strip())
        return proc.stdout.strip()

    def test_split_params_keeps_only_name_and_port_visible(self):
        out = self._node("""
const params = {
  name:   { kind: 'string', default: 'default' },
  port:   { kind: 'port', default: 8080, required: true },
  mode:   { kind: 'enum', values: ['quick','named'], default: 'quick', advanced: true },
  token:  { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
  domain: { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
  proto:  { kind: 'enum', values: ['http2','quic'], default: 'http2', advanced: true },
  timeout:{ kind: 'int', default: 45, advanced: true },
};
const s = m.splitParams(params, {});
console.log(JSON.stringify({
  main: s.main.map(([k]) => k),
  advanced: s.advanced.map(([k]) => k),
  hidden: s.hidden.map(([k]) => k),
}));
""")
        got = json.loads(out)
        self.assertEqual(got["main"], ["name", "port"], "默认视图只能有名字 + 端口")
        self.assertEqual(got["advanced"], ["mode", "proto", "timeout"],
                         "mode=quick 时 token/domain 不该出现在高级里")
        self.assertEqual(got["hidden"], ["token", "domain"])

    def test_show_if_reveals_token_and_domain_when_mode_is_named(self):
        out = self._node("""
const params = {
  name:   { kind: 'string', default: 'default' },
  port:   { kind: 'port', default: 8080 },
  mode:   { kind: 'enum', default: 'quick', advanced: true },
  token:  { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
  domain: { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
};
const s = m.splitParams(params, { mode: 'named' });
console.log(JSON.stringify({ advanced: s.advanced.map(([k]) => k), hidden: s.hidden.map(([k]) => k) }));
""")
        got = json.loads(out)
        self.assertEqual(got["advanced"], ["mode", "token", "domain"])
        self.assertEqual(got["hidden"], [])

    def test_show_if_falls_back_to_the_manifest_default_of_the_other_param(self):
        out = self._node("""
const params = {
  mode:  { kind: 'enum', default: 'named' },
  token: { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
};
console.log(m.showIfMet(params.token, params, {}) ? 'shown' : 'hidden');
""")
        self.assertEqual(out, "shown", "show_if 要看对方参数的**当前值或默认值**")

    def test_hidden_and_collapsed_params_still_submit_their_defaults(self):
        out = self._node("""
const params = {
  name:   { kind: 'string', default: 'default' },
  port:   { kind: 'port', default: 8080 },
  mode:   { kind: 'enum', default: 'quick', advanced: true },
  token:  { kind: 'string', default: '', advanced: true, show_if: { mode: ['named'] } },
  timeout:{ kind: 'int', default: 45, advanced: true },
};
console.log(JSON.stringify(m.collectParams(params, { port: 9000 })));
""")
        got = json.loads(out)
        self.assertEqual(got, {"name": "default", "port": 9000, "mode": "quick",
                               "token": "", "timeout": 45},
                         "折叠/隐藏的参数也要按默认值提交")

    def test_auto_tunnel_name_follows_the_old_panel_numbering(self):
        out = self._node("""
console.log(JSON.stringify([
  m.autoTunnelName([], 'named'),
  m.autoTunnelName(['default', 'tunnel-01'], 'named'),
  m.autoTunnelName(['tunnel-01', 'tunnel-02'], 'named'),
  m.autoTunnelName([], 'quick'),
  m.autoTunnelName(['default'], 'quick'),
]));
""")
        self.assertEqual(json.loads(out),
                         ["tunnel-01", "tunnel-02", "tunnel-03", "default", "default"],
                         "named 自动编号 tunnel-0N；quick 只有 default（argo 的硬规则）")

    def test_param_value_prefers_user_input_over_default(self):
        out = self._node("""
const p = { port: { kind: 'port', default: 8080 } };
console.log(JSON.stringify([m.paramValue(p.port, {}, 'port'), m.paramValue(p.port, { port: 9000 }, 'port')]));
""")
        self.assertEqual(json.loads(out), [8080, 9000])


if __name__ == "__main__":
    unittest.main()
