"""`kind:"name"` 的参数允许 Unicode（RN 2026-12-10，P0-1 的真根因）。

复验报告证据（`handoff/verify-2026-12-10/REVERIFY-P0.md` §1.1/§6.1）：

  * mihomo 扫描写进 `nodes.node_key` 的是内核的 **listener 名**，带国旗前缀：
    `🇺🇸 M-VLESS05-TLS-WS`（DB 里 **19/19** 个都过不了旧的 ASCII 正则）；
  * 节点页「删除选中」确认弹窗、任务派发都对，但任务 0s failed：
    `参数校验失败: parameter 'name' has an invalid name format`；
  * 同一个名字绕开 PCC 直接 `kctl server node remove --name '🇺🇸 …'` **成功**
    → 卡的是 PCC 自己的前置校验（`server/pcc/spec.py`），不是内核、不是 428/409。

这里把修好后的三条行为钉死：

  1. **允许**：Unicode 字母/数字、emoji、空格、`.` `_` `@` `-` 等常见符号；
  2. **拒绝**：路径分隔符、控制字符（含 NUL/换行）、首尾空白、`-` 开头（参数注入）、
     超长、纯空白；**路径类字段（`kind:"path"`）不放松**；
  3. **端到端**：带 emoji 的 node_key 走 `POST /api/nodes/bulk-delete`（真 Router）→
     真 runner + fake kctl → 任务 succeeded，`--name` 原样是 emoji 名，
     且任务日志里**不再**出现 name 格式校验失败。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")

#: 必须通过的名字：真实节点名长这样（emoji 国旗 + 空格 + 协议后缀、中文、纯 ASCII）
GOOD_NAMES = (
    "🇺🇸 M-AnyTLS01-TLS",
    "节点-01",
    "xray node 1",
    "a.b_c-d",
    "日本 Tokyo · 02",
    "🇺🇸 M-VLESS05-TLS-WS",
)

#: 必须拒绝的名字：每一条都是"到达内核前就该挡住"的形状
BAD_NAMES = (
    "../../etc/passwd",     # 路径穿越
    "a/b",                  # 路径分隔符
    "a\\b",                 # Windows 路径分隔符
    "a\nb",                 # 换行
    "a\x00b",               # NUL
    "a\tb",                 # 制表符
    "a" * 200,              # 超长（>128）
    "   ",                  # 纯空白
    "",                     # 空
    " padded ",             # 首尾空白（粘贴常带）
    "-rf",                  # getopt 注入式名字
    " --force",             # 首尾空白 + 以 - 开头
    "..",                   # 目录引用
)

#: 参数层的"空"是**没填**的意思（两个校验器都按未提供处理），所以参数级只测非空形状。
BAD_PARAM_NAMES = tuple(n for n in BAD_NAMES if n != "")


def _mihomo_delete_spec():
    """真实清单里的 `mihomo/node.delete.machine`（不是手搓的假 spec）。"""
    from pcc import spec as ex
    m = ex.Manifests(MANIFESTS)
    spec = m.get("mihomo", "node.delete.machine")
    assert spec is not None, "mihomo 清单里没有 node.delete.machine"
    return spec


class DisplayNameRuleTests(unittest.TestCase):
    """校验规则本身：允许什么、拒绝什么、错误文案是不是人话。"""

    def test_util_allows_unicode_names(self):
        from pcc import util
        for name in GOOD_NAMES:
            self.assertEqual(util.display_name_error(name), "", name)
            self.assertTrue(util.is_safe_display_name(name), name)

    def test_util_rejects_dangerous_names(self):
        from pcc import util
        for name in BAD_NAMES:
            why = util.display_name_error(name)
            self.assertTrue(why, f"{name!r} 应该被拒绝")
            self.assertFalse(util.is_safe_display_name(name), name)

    def test_error_text_is_human_chinese(self):
        """错误文案要能直接给用户看：人话 + 说清哪类字符不行。"""
        from pcc import util
        why = util.display_name_error("a/b")
        self.assertIn("名字里有非法字符（不能包含 / 或控制字符）", why)
        self.assertIn("路径分隔符", why)
        # 控制字符也是同一句人话，不是 python repr 或英文
        self.assertIn("名字里有非法字符（不能包含 / 或控制字符）",
                      util.display_name_error("a\nb"))
        for text in (why, util.display_name_error("a\nb"),
                     util.display_name_error("-rf"),
                     util.display_name_error("   "),
                     util.display_name_error("a" * 200)):
            for english in ("invalid name format", "invalid format", "must match"):
                self.assertNotIn(english, text)

    def test_length_boundary(self):
        """上限 128：128 个字符通过，129 被拒（emoji/中文按字符数，不按字节）。"""
        from pcc import util
        self.assertEqual(util.display_name_error("名" * 128), "")
        self.assertIn("太长", util.display_name_error("名" * 129))
        self.assertEqual(util.DISPLAY_NAME_MAX, 128)

    def test_emoji_zwj_sequence_is_not_killed(self):
        """`👨‍👩‍👧` 里的 ZWJ 是 Cf（格式符）；按"控制字符"一刀切会误杀。"""
        from pcc import util
        self.assertEqual(util.display_name_error("👨‍👩‍👧 family"), "")

    def test_spec_manifest_param_accepts_unicode(self):
        """走真清单 + 真 `spec.validate_params`（runner 用的就是这条路）。"""
        from pcc import spec as ex
        spec = _mihomo_delete_spec()
        for name in GOOD_NAMES:
            clean = ex.validate_params(spec, {"name": name})
            self.assertEqual(clean["name"], name, "名字必须原样保留（不 strip、不改写）")

    def test_spec_manifest_param_rejects_dangerous(self):
        from pcc import spec as ex
        spec = _mihomo_delete_spec()
        for name in BAD_PARAM_NAMES:
            with self.assertRaises(ex.ExecError, msg=repr(name)):
                ex.validate_params(spec, {"name": name})

    def test_spec_error_mentions_the_reason(self):
        from pcc import spec as ex
        spec = _mihomo_delete_spec()
        with self.assertRaises(ex.ExecError) as caught:
            ex.validate_params(spec, {"name": "a/b"})
        msg = str(caught.exception)
        self.assertIn("名字里有非法字符", msg)
        self.assertNotIn("invalid name format", msg)

    def test_paths_are_not_relaxed(self):
        """路径类字段仍按原规则：绝对路径 + 不许 `..`（只放宽显示名）。"""
        from pcc import spec as ex
        spec = ex.ActionSpec("demo", {
            "id": "x", "params": {"path": {"kind": "path"}}})
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"path": "conf/x.yaml"})
        with self.assertRaises(ex.ExecError):
            ex.validate_params(spec, {"path": "/etc/../passwd"})
        self.assertEqual(ex.validate_params(spec, {"path": "/etc/pcc/x.yaml"})["path"],
                         "/etc/pcc/x.yaml")


class SameRuleOnEveryEntryPointTests(unittest.TestCase):
    """`kind:"name"` 有两处实现（`spec.py` = runner / `actions.py` = /api/actions
    预览 + PTY 管理器）。两处必须同一口径，否则"预览能过、执行失败"。"""

    def _validate(self, name):
        from pcc.actions import Registry
        reg = Registry(MANIFESTS)
        self.assertFalse(reg.errors, reg.errors)
        act = reg.project("mihomo").action("node.delete.machine")
        return act.validate_params({"name": name})

    def test_actions_allows_unicode(self):
        for name in GOOD_NAMES:
            self.assertEqual(self._validate(name)["name"], name, name)

    def test_actions_rejects_dangerous(self):
        from pcc.util import ApiError
        for name in BAD_PARAM_NAMES:
            with self.assertRaises(ApiError, msg=repr(name)):
                self._validate(name)

    def test_both_validators_agree(self):
        """同一个名字，两处必须给出同样的结论（避免再次出现"两套口径"）。"""
        from pcc import spec as ex
        from pcc.actions import Registry
        spec = _mihomo_delete_spec()
        reg = Registry(MANIFESTS)
        act = reg.project("mihomo").action("node.delete.machine")
        for name in GOOD_NAMES + BAD_PARAM_NAMES:
            spec_ok = True
            try:
                ex.validate_params(spec, {"name": name})
            except Exception:  # noqa: BLE001
                spec_ok = False
            api_ok = True
            try:
                act.validate_params({"name": name})
            except Exception:  # noqa: BLE001
                api_ok = False
            self.assertEqual(spec_ok, api_ok, f"{name!r}: spec={spec_ok} api={api_ok}")

    def test_no_ascii_name_regex_left_in_server(self):
        """静态兜底：不许再有人把 ASCII-only 的 name 正则加回来。"""
        offenders = []
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, "server", "pcc")):
            if "__pycache__" in dirpath:
                continue
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fn)
                with open(path, encoding="utf-8") as fh:
                    for no, line in enumerate(fh, 1):
                        if "invalid name format" in line:
                            offenders.append(f"{os.path.relpath(path, ROOT)}:{no}")
        self.assertEqual(offenders, [],
                         "还有 kind:'name' 的 ASCII 正则残留：" + ", ".join(offenders))


# --------------------------------------------------------------------------- 端到端
_FAKE_KCTL = """#!/usr/bin/env bash
# fake kctl.sh：只把 argv 原样记下来，并回一份 schema 1 的 JSON。
set -u
{ echo "RUN"; for a in "$@"; do printf '%s\\n' "$a"; done; echo "---"; } >> "$FAKE_KCTL_LOG"
case "${1:-}" in
  capabilities) printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{"commands":{"server.node.remove":{"supported":true}}},"meta":{"schema":1,"project":"mihomo"}}' ;;
  server) printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{"removed":true},"meta":{"schema":1,"project":"mihomo"}}' ;;
  *) printf '%s\\n' '{"ok":false,"code":"UNSUPPORTED","message":"nope","meta":{"schema":1,"project":"mihomo"}}' ;;
esac
"""

_EMOJI_NAME = "🇺🇸 M-VLESS05-TLS-WS"


class _Auth:
    """最小 admin 认证桩：`POST /api/nodes/bulk-delete` 声明 `auth="admin"`。"""

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        user = req.ctx.get("user") or {}
        if user.get("role") != "admin":
            from pcc.util import ApiError
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


class EmojiNodeDeleteEndToEndTests(unittest.TestCase):
    """真 Router + 真 runner + fake kctl：emoji 节点名的删除必须跑通。

    这是复验报告里失败的那条链路：DB 里 node_key 是 `🇺🇸 M-VLESS05-TLS-WS`，
    页面点了删除、任务也建了，却 0s failed 在 name 格式校验上。
    """

    def setUp(self):
        from pcc import api_system, kernelcli, runner
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router

        self._old_role = CONFIG.role
        CONFIG.role = "server"          # nodes.manage 只在 server 角色上有
        self.tmp = tempfile.mkdtemp(prefix="pcc-name-unicode-")
        # ---- fake kctl：用环境变量指定，绝不碰宿主机上真正的 /root/catmi
        #
        # 2026-12-11 删除审计 P0-1：PCC 派发前会按**真实判据**自检（mihomo 的
        # remove 要 `conf/config.d` 与 `src/conf/<面板脚本>.sh`）。这里补一份
        # "完整安装"的最小布局，否则被测的就不是"emoji 名字能否派发"，而是
        # "缺组件的安装能不能删"（后者已被 PreflightTests 覆盖）。
        os.makedirs(os.path.join(self.tmp, "conf", "config.d"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "src", "conf"), exist_ok=True)
        with open(os.path.join(self.tmp, "src", "conf", "Reality.sh"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n")
        with open(os.path.join(self.tmp, "src", "conf", "all.sh"), "w",
                  encoding="utf-8") as fh:
            fh.write("#!/bin/bash\n")
        self.kctl_log = os.path.join(self.tmp, "kctl-argv.log")
        kctl = os.path.join(self.tmp, "kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(kctl, 0o755)
        self._old_env = {k: os.environ.get(k)
                         for k in ("PCC_KERNEL_MIHOMO_KCTL", "FAKE_KCTL_LOG")}
        os.environ["PCC_KERNEL_MIHOMO_KCTL"] = kctl
        os.environ["FAKE_KCTL_LOG"] = self.kctl_log
        kernelcli.invalidate()

        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": 1, "updated_at": 1,
        })
        self.reg = Registry(MANIFESTS)
        self.assertFalse(self.reg.errors, self.reg.errors)
        self.hub = Hub(self.db)
        self.ctx = types.SimpleNamespace(db=self.db, hub=self.hub, reg=self.reg,
                                         cfg=None, probes={})
        self.runner = runner.Runner(self.ctx)

        router = Router()
        api_system.register(router, self.ctx)
        self.app = App(router, None)
        self.app.auth = _Auth()

        # 真实形状：node_key = mihomo listener 名（emoji + 空格）
        self.db.insert("nodes", {
            "id": "n0", "host_id": "local", "project_id": "mihomo", "role": "server",
            "node_key": _EMOJI_NAME, "name": _EMOJI_NAME,
            "created_at": 1, "updated_at": 1,
        })

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        kernelcli.invalidate()
        CONFIG.role = self._old_role

    # ------------------------------------------------------------------ 工具
    def _post(self, body: dict) -> dict:
        from pcc.util import ApiError
        from pcc.web import Request

        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/bulk-delete"
        req.body = json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self.app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message,
                    "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", None)
        if isinstance(payload, bytes):
            data = json.loads(payload.decode() or "{}")
        elif isinstance(payload, dict):
            data = dict(payload)
        else:
            data = {}
        return {"status": getattr(resp, "status", 200), **data}

    def _tasks(self) -> list[dict]:
        from pcc.db import to_dict
        return [to_dict(r) for r in self.db.q("SELECT * FROM tasks ORDER BY created_at")]

    def _logs(self, task_id: str) -> list[str]:
        return [str(r["line"]) for r in self.db.q(
            "SELECT * FROM task_logs WHERE task_id=? ORDER BY seq", (task_id,))]

    def _kctl_argv(self) -> list[list[str]]:
        if not os.path.exists(self.kctl_log):
            return []
        calls, cur = [], []
        with open(self.kctl_log, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                if line == "RUN":
                    cur = []
                elif line == "---":
                    calls.append(cur)
                else:
                    cur.append(line)
        return calls

    # ------------------------------------------------------------------ 断言
    def test_emoji_node_key_is_dispatched_verbatim(self):
        """接口层：任务派给 node.delete.machine，参数 `name` 原样是 emoji 名。"""
        out = self._post({"ids": ["n0"], "confirm": "node.delete"})
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(len(out["task_ids"]), 1, out)
        tasks = self._tasks()
        self.assertEqual([t["action"] for t in tasks], ["node.delete.machine"])
        self.assertEqual(tasks[0]["params"], {"name": _EMOJI_NAME})

    def test_delete_task_runs_to_success_with_fake_kctl(self):
        """执行层：任务真的 succeeded，内核收到的 --name 就是那个 emoji 名。"""
        out = self._post({"ids": ["n0"], "confirm": "node.delete"})
        tid = out["task_ids"][0]
        self.runner._run_one(tid)

        task = [t for t in self._tasks() if t["id"] == tid][0]
        self.assertEqual(task["state"], "succeeded", task.get("error"))
        self.assertIn("removed", json.dumps(task.get("result") or {}, ensure_ascii=False))

        logs = "\n".join(self._logs(tid))
        # 复验报告里的失败原文，一个字都不许再出现
        self.assertNotIn("invalid name format", logs)
        self.assertNotIn("参数校验失败", logs)
        self.assertIn(_EMOJI_NAME, logs)

        # fake kctl 收到的 argv：[server, node, remove, --name, 名字, --json]
        calls = self._kctl_argv()
        removes = [c for c in calls if len(c) > 2 and c[0] == "server"]
        self.assertEqual(len(removes), 1, calls)
        argv = removes[0]
        self.assertEqual(argv[:3], ["server", "node", "remove"])
        self.assertIn("--name", argv)
        self.assertEqual(argv[argv.index("--name") + 1], _EMOJI_NAME,
                         "名字必须原样传给内核，不能被 strip/转义/改写成 ASCII")

    def test_failure_would_be_a_real_kernel_error_not_validation(self):
        """壳子里的失败信息要说人话：缺入口 → 内核原因，不是 name 格式。"""
        # 让内核能力表说"不支持"，同一条链路必须停在能力校验、并且不建任务
        from pcc import kernelcli
        old_caps = kernelcli.capabilities          # 打完必须还原：这是进程级桩
        kernelcli.capabilities = lambda k: {"commands": {"server.node.remove": {
            "supported": False, "reason": "缺 conf/node.sh（删除入口）"}}}
        try:
            out = self._post({"ids": ["n0"], "confirm": "node.delete"})
            self.assertEqual(out["status"], 409, out)
            self.assertIn("缺 conf/node.sh", out["message"])
            self.assertNotIn("invalid name format", out["message"])
            self.assertEqual(self._tasks(), [])
        finally:
            kernelcli.capabilities = old_caps
            kernelcli.invalidate()


if __name__ == "__main__":
    unittest.main()
