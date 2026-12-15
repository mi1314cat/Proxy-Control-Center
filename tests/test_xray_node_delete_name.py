"""xray 节点删除：`node_key` 是片段文件名，内核只认 tag（最终验证 B3，P0）。

真机证据（`handoff/verify-2026-12-10/FINAL-VERIFY.md` §B3）：

  * 节点页「删除选中」→ 任务 `task_untf4ryr9xgh1y` **failed**：
    `没有这个节点: x-vless01-REALITY-CDN.json`；
  * 任务参数是 `{"name":"x-vless01-REALITY-CDN.json"}`，日志第 3 行
    `$ kctl.sh server node remove --name x-vless01-REALITY-CDN.json --json`；
  * 手填 tag（不带 `.json`）走「高级动作」→ **succeeded**。

根因：`api_system._dispatch_node_delete` 里 `name = node_key or name`，而 xray 的
`node_key` 就是 `conf/` 下的片段文件名；mihomo / sing-box / hysteria2 的
`node_key == tag`，所以只有 xray 炸。

这里把修好后的行为钉死：

  1. **派发前归一化**：`name`/`tag` 优先，其次 `node_key` 去已知扩展名
     （`.json/.yaml/.yml/.conf`），最后才是原值；派发的参数与日志里
     **绝不会**再出现 `--name …json`；
  2. 派发的 name 写进任务日志与回执（`dispatched`），一眼可辨；
  3. **兜底重试只一次**：内核回「没有这个节点」时换一次写法
     （去扩展名 ⇄ 加扩展名），第二次还失败就如实 failed，不循环；
  4. 节点页每行有「删除这个节点」图标按钮，走**同一条**后端链路。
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
WEB = os.path.join(ROOT, "web", "src")

#: 真机上的形状：tag = 片段文件名去扩展名
XRAY_TAG = "x-vless01-REALITY-CDN"
XRAY_FILE = "x-vless01-REALITY-CDN.json"

#: fake kctl.sh（绝不碰宿主机真正的 /root/catmi）：
#:   * 把 argv 原样记进 `FAKE_KCTL_LOG`；
#:   * `capabilities` 说「支持 server.node.remove」；
#:   * `server node remove` 前 `FAKE_KCTL_FAILS` 次返回「没有这个节点」，之后成功。
_FAKE_KCTL = """#!/usr/bin/env bash
set -u
{ echo "RUN"; for a in "$@"; do printf '%s\\n' "$a"; done; echo "---"; } >> "$FAKE_KCTL_LOG"
case "${1:-}" in
  capabilities)
    printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{"commands":{"server.node.remove":{"supported":true}}},"meta":{"schema":1,"project":"xray"}}'
    ;;
  server)
    if [ "${2:-}" = "node" ] && [ "${3:-}" = "remove" ]; then
      n=0
      if [ -f "${FAKE_KCTL_STATE:-/nonexistent}" ]; then n=$(cat "$FAKE_KCTL_STATE"); fi
      n=$((n + 1))
      printf '%s\\n' "$n" > "${FAKE_KCTL_STATE:-/dev/null}"
      name=""
      prev=""
      for a in "$@"; do
        if [ "$prev" = "--name" ]; then name="$a"; fi
        prev="$a"
      done
      if [ "$n" -le "${FAKE_KCTL_FAILS:-0}" ]; then
        printf '{"ok":false,"code":"NOT_FOUND","message":"删除节点失败: [X] 没有这个节点: %s","data":{},"meta":{"schema":1,"project":"xray"}}\\n' "$name"
        exit 4
      fi
      printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{"removed":true},"meta":{"schema":1,"project":"xray"}}'
      exit 0
    fi
    printf '%s\\n' '{"ok":true,"code":"OK","message":"","data":{},"meta":{"schema":1,"project":"xray"}}'
    ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"UNSUPPORTED","message":"nope","meta":{"schema":1,"project":"xray"}}'
    ;;
esac
"""


class _Auth:
    """最小 admin 认证桩：`/api/nodes/*delete` 声明了 `auth="admin"`。"""

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        if (req.ctx.get("user") or {}).get("role") != "admin":
            from pcc.util import ApiError
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


class _Base(unittest.TestCase):
    """真实 DB + 真实 manifest 注册表 + 真 Router；内核能力表按需换成桩。"""

    def setUp(self):
        from pcc import api_system, kernelcli, runner
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router

        self._old_role = CONFIG.role
        CONFIG.role = "server"          # nodes.manage 只在 server 角色上有
        self._old_caps = kernelcli.capabilities
        self.tmp = tempfile.mkdtemp(prefix="pcc-xray-delname-")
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

        self._old_env: dict[str, str | None] = {}
        self._kctl_state = os.path.join(self.tmp, "kctl-state")

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        kernelcli.capabilities = self._old_caps
        kernelcli.invalidate()
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        CONFIG.role = self._old_role

    # ------------------------------------------------------------- 内核能力桩
    def caps_support_remove(self):
        from pcc import kernelcli
        kernelcli.capabilities = lambda k: {
            "commands": {"server.node.remove": {"supported": True}}}

    # ------------------------------------------------------------- fake kctl
    def install_fake_kctl(self, fails: int = 0):
        """装上 fake xray kctl（`PCC_KERNEL_XRAY_KCTL` 显式指定，find_kctl 认它）。"""
        from pcc import kernelcli
        kctl = os.path.join(self.tmp, "kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(kctl, 0o755)
        self._kctl_log = os.path.join(self.tmp, "kctl-argv.log")
        for key, val in (("PCC_KERNEL_XRAY_KCTL", kctl),
                         ("FAKE_KCTL_LOG", self._kctl_log),
                         ("FAKE_KCTL_STATE", self._kctl_state),
                         ("FAKE_KCTL_FAILS", str(fails))):
            self._old_env[key] = os.environ.get(key)
            os.environ[key] = val
        kernelcli.invalidate()

    def _kctl_calls(self) -> list[list[str]]:
        path = getattr(self, "_kctl_log", "")
        if not path or not os.path.exists(path):
            return []
        calls, cur = [], []
        with open(path, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                if line == "RUN":
                    cur = []
                elif line == "---":
                    calls.append(cur)
                else:
                    cur.append(line)
        return calls

    def _remove_calls(self) -> list[list[str]]:
        return [c for c in self._kctl_calls()
                if len(c) >= 3 and c[:3] == ["server", "node", "remove"]]

    def _removed_names(self) -> list[str]:
        names = []
        for argv in self._remove_calls():
            self.assertIn("--name", argv)
            names.append(argv[argv.index("--name") + 1])
        return names

    # ------------------------------------------------------------------ 工具
    def _insert_node(self, project_id: str, node_key: str, name: str | None,
                     node_id: str = "n0") -> None:
        self.db.insert("nodes", {
            "id": node_id, "host_id": "local", "project_id": project_id,
            "role": "server", "node_key": node_key, "name": name,
            "created_at": 1, "updated_at": 1,
        })

    def _dispatch(self, project_id: str, nodes: list[dict]) -> dict:
        from pcc import api_system
        req = types.SimpleNamespace(
            ctx={"user": {"username": "tester"}}, client_ip="127.0.0.1")
        return api_system._dispatch_node_delete(
            self.ctx, req, nodes, api_system.NODE_DELETE_CONFIRM)

    def _row(self, node_id: str) -> dict:
        return self.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))

    def _post(self, path: str, body: dict) -> dict:
        from pcc.util import ApiError
        from pcc.web import Request

        req = Request()
        req.method = "POST"
        req.path = path
        req.body = json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self.app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message,
                    "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or b""
        data = json.loads(payload.decode() or "{}") if isinstance(payload, bytes) \
            else dict(payload)
        return {"status": getattr(resp, "status", 200), **data}

    def _tasks(self) -> list[dict]:
        from pcc.db import to_dict
        return [to_dict(r) for r in self.db.q("SELECT * FROM tasks ORDER BY created_at")]

    def _task_params(self) -> list[dict]:
        return [t.get("params") or {} for t in self._tasks()]

    def _logs(self, task_id: str) -> str:
        rows = self.db.q("SELECT * FROM task_logs WHERE task_id=? ORDER BY seq",
                         (task_id,))
        return "\n".join(str(r["line"]) for r in rows)

    def _run(self, task_id: str) -> dict:
        self.runner._run_one(task_id)
        return [t for t in self._tasks() if t["id"] == task_id][0]


class NameNormalizationTests(_Base):
    """派发前的名字归一化：xray 传 tag，其余内核原样。"""

    def test_xray_fragment_filename_becomes_tag(self):
        """真实形状：xray `node_key = x.json` + `name = x` → 派发 `x`。"""
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        out = self._dispatch("xray", [dict(self._row("n0"))])
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(out["task_ids"]), 1)
        self.assertEqual(self._task_params(), [{"name": XRAY_TAG}])

    def test_xray_never_dispatches_the_json_filename(self):
        """复验报告里的 `--name x-vless01-REALITY-CDN.json` 一个字都不许再出现。"""
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        out = self._dispatch("xray", [dict(self._row("n0"))])
        tid = out["task_ids"][0]
        logs = self._logs(tid)
        params = json.dumps(self._task_params(), ensure_ascii=False)
        self.assertNotIn(f"--name {XRAY_FILE}", logs)
        # 任务参数里只能是 tag（日志里保留 node_key 原值是为了对照，不算派发参数）
        self.assertNotIn(".json", params)
        self.assertEqual(self._task_params(), [{"name": XRAY_TAG}])
        task = self._tasks()[0]
        self.assertNotIn(".json", task["title"])

    def test_dispatched_name_is_printed_with_its_source(self):
        """日志里写清实际派发的 name 和它的来源（下次一眼看出这类错位）。"""
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        tid = self._dispatch("xray", [dict(self._row("n0"))])["task_ids"][0]
        logs = self._logs(tid)
        self.assertIn(f"派发删除 name={XRAY_TAG!r}", logs)
        self.assertIn("来源：name", logs)
        self.assertIn(XRAY_FILE, logs)          # node_key 原值也留证，便于对照
        # 回执也带一份，API 调用方不用翻日志
        self._insert_node("mihomo", "reality-04", "reality-04", node_id="n1")
        out = self._dispatch("mihomo", [dict(self._row("n1"))])
        self.assertEqual(out["dispatched"][0]["name"], "reality-04")
        self.assertEqual(out["dispatched"][0]["source"], "node_key(=tag)")

    def test_mihomo_node_key_equals_tag_is_unchanged(self):
        """mihomo：`node_key == name == tag`，派发原值（不许被"归一化"改坏）。"""
        self.caps_support_remove()
        self._insert_node("mihomo", "reality-04", "reality-04")
        self._dispatch("mihomo", [dict(self._row("n0"))])
        self.assertEqual(self._task_params(), [{"name": "reality-04"}])

    def test_singbox_duplicate_tag_key_prefers_the_tag(self):
        """sing-box 重名时 node_key 会变成 `tag@file.json`：仍要派发 tag 本身。"""
        self.caps_support_remove()
        self._insert_node("sing-box", "anytls01-TLS@anytls01.json", "anytls01-TLS")
        out = self._dispatch("sing-box", [dict(self._row("n0"))])
        self.assertEqual(self._task_params(), [{"name": "anytls01-TLS"}])
        self.assertEqual(out["dispatched"][0]["source"], "name")

    def test_emoji_tag_is_unchanged(self):
        """带国旗的 mihomo listener 名不能被当作"文件名"处理。"""
        self.caps_support_remove()
        name = "🇺🇸 M-VLESS05-TLS-WS"
        self._insert_node("mihomo", name, name)
        self._dispatch("mihomo", [dict(self._row("n0"))])
        self.assertEqual(self._task_params(), [{"name": name}])

    def test_node_without_name_falls_back_to_de_extensioned_node_key(self):
        """只有 node_key（扫描漏填 name）：派发去扩展名后的 tag。"""
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, None)
        out = self._dispatch("xray", [dict(self._row("n0"))])
        self.assertEqual(self._task_params(), [{"name": XRAY_TAG}])
        self.assertEqual(out["dispatched"][0]["source"], "node_key(去扩展名)")

    def test_all_known_extensions_are_stripped(self):
        from pcc import nodename
        for filename, tag in (("a.json", "a"), ("a.yaml", "a"), ("a.yml", "a"),
                              ("a.conf", "a"), ("A.JSON", "A"),
                              ("node.v2.json", "node.v2"), ("a.txt", "a.txt"),
                              ("node.v2", "node.v2")):
            self.assertEqual(nodename.strip_known_extension(filename), tag, filename)

    def test_name_field_wins_over_a_fragment_filename_key(self):
        """xray：node_key 是片段文件名时，name（= tag）才是内核认的名字。"""
        from pcc import nodename
        self.assertEqual(
            nodename.dispatch_name({"node_key": XRAY_FILE, "name": "CC-VLESS-01"}),
            ("CC-VLESS-01", "name"))

    def test_display_name_never_overrides_a_real_tag_key(self):
        """mihomo/sing-box/hy2：node_key 本身是 tag，不能被展示用 name 覆盖。

        `PATCH /api/nodes/{id}` 只改展示元数据（name）；若拿它当内核 tag，
        用户重命名过节点后删除又会 100% 失败 —— 这是"修一个 P0 引入另一个 P0"。
        """
        from pcc import nodename
        self.assertEqual(
            nodename.dispatch_name({"node_key": "reality-04", "name": "我的展示名"}),
            ("reality-04", "node_key(=tag)"))

    def test_no_name_at_all_is_skipped_not_invented(self):
        """name 与 node_key 都空：跳过（409），不编一个名字去删。"""
        from pcc.util import ApiError
        self.caps_support_remove()
        with self.assertRaises(ApiError) as caught:
            self._dispatch("xray", [{"id": "nx", "host_id": "local",
                                     "project_id": "xray", "role": "server",
                                     "node_key": "", "name": None}])
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self._tasks(), [])


class RouteDispatchTests(_Base):
    """走真 Router：逐行删除与批量删除两条入口派发的 name 都是 tag。"""

    def test_single_node_delete_route_uses_the_tag(self):
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        out = self._post("/api/nodes/n0/delete", {"confirm": "node.delete"})
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(len(out["task_ids"]), 1)
        self.assertEqual(self._task_params(), [{"name": XRAY_TAG}])

    def test_bulk_delete_route_uses_the_tag(self):
        self.caps_support_remove()
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        out = self._post("/api/nodes/bulk-delete",
                         {"ids": ["n0"], "confirm": "node.delete"})
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(self._task_params(), [{"name": XRAY_TAG}])


class EndToEndDeleteNameTests(_Base):
    """真 Router + 真 runner + fake kctl：内核收到的 `--name` 必须是 tag。"""

    def test_dispatched_delete_reaches_kernel_with_tag(self):
        self.install_fake_kctl(fails=0)
        self._insert_node("xray", XRAY_FILE, XRAY_TAG)
        out = self._post("/api/nodes/n0/delete", {"confirm": "node.delete"})
        self.assertEqual(out["status"], 200, out)
        task = self._run(out["task_ids"][0])
        self.assertEqual(task["state"], "succeeded", task.get("error"))
        self.assertEqual(self._removed_names(), [XRAY_TAG])
        self.assertNotIn(XRAY_FILE, self._removed_names())

    def test_kernel_still_accepts_the_tag(self):
        """对照：手填 tag（高级动作）本来就通 —— 修复没有改变内核契约。"""
        self.install_fake_kctl(fails=0)
        self.db.insert("nodes", {"id": "n0", "host_id": "local", "project_id": "xray",
                                 "role": "server", "node_key": XRAY_TAG,
                                 "name": XRAY_TAG, "created_at": 1, "updated_at": 1})
        out = self._post("/api/nodes/n0/delete", {"confirm": "node.delete"})
        task = self._run(out["task_ids"][0])
        self.assertEqual(task["state"], "succeeded", task.get("error"))


class RetryOnceTests(_Base):
    """兜底：内核回「没有这个节点」→ 换一次写法，只换一次。"""

    def _queue_legacy_task(self, name: str) -> str:
        """模拟修复前入队的存量任务（参数里已经是名字，不经过归一化）。"""
        return self.hub.create_task("node.delete.machine", "local", "xray", "server",
                                    {"name": name}, title=f"删除节点 {name}")

    def test_json_name_is_retried_without_extension(self):
        self.install_fake_kctl(fails=1)
        task = self._run(self._queue_legacy_task(XRAY_FILE))
        self.assertEqual(task["state"], "succeeded", task.get("error"))
        self.assertEqual(self._removed_names(), [XRAY_FILE, XRAY_TAG])
        self.assertIn("没有这个节点", self._logs(task["id"]))
        self.assertIn("只重试这一次", self._logs(task["id"]))
        self.assertEqual((task.get("result") or {}).get("name"), XRAY_TAG)

    def test_tag_is_retried_with_extension(self):
        """反方向：tag 没命中时补扩展名再试一次。"""
        self.install_fake_kctl(fails=1)
        task = self._run(self._queue_legacy_task(XRAY_TAG))
        self.assertEqual(task["state"], "succeeded", task.get("error"))
        self.assertEqual(self._removed_names(), [XRAY_TAG, XRAY_FILE])

    def test_retries_only_once_when_both_fail(self):
        self.install_fake_kctl(fails=5)     # 每次都回「没有这个节点」
        task = self._run(self._queue_legacy_task(XRAY_TAG))
        self.assertEqual(task["state"], "failed")
        self.assertIn("没有这个节点", str(task.get("error")))
        self.assertEqual(len(self._remove_calls()), 2, self._remove_calls())

    def test_unrelated_kernel_error_is_not_retried(self):
        """不是"没有这个节点"就不换写法（别把真正的错误重试两遍）。"""
        from pcc import kernelcli
        self.caps_support_remove()

        calls: list[str] = []

        def _boom(project, *args, **kw):
            calls.append(args[args.index("--name") + 1])
            raise kernelcli.CliError("xray", "CONFLICT", "端口被占用")

        old_call = kernelcli.call
        kernelcli.call = _boom
        try:
            task = self._run(self._queue_legacy_task(XRAY_FILE))
        finally:
            kernelcli.call = old_call
        self.assertEqual(task["state"], "failed")
        self.assertEqual(calls, [XRAY_FILE], "非「没有这个节点」的失败不许重试")


class FrontendRowDeleteTests(unittest.TestCase):
    """节点页：每行一个「删除这个节点」图标按钮，走同一条删除链路。"""

    def _page(self) -> str:
        with open(os.path.join(WEB, "pages", "KernelWorkspace.tsx"),
                  encoding="utf-8") as fh:
            return fh.read()

    def test_row_has_a_delete_icon_button(self):
        page = self._page()
        self.assertIn('title="删除这个节点"', page)
        self.assertIn('aria-label="删除这个节点"', page)
        self.assertIn("<Trash2 size={13} />", page)

    def test_row_has_a_client_config_icon_button_and_modal(self):
        """节点表的每行也要有原地「客户端配置」入口，不逼用户去订阅页找。"""
        page = self._page()
        self.assertIn('title="查看客户端配置"', page)
        self.assertIn('aria-label="查看客户端配置"', page)
        self.assertIn("/api/nodes/${encodeURIComponent(n.id)}/client-config", page)
        self.assertIn("<NodeClientConfig config={clientConfig} />", page)
        self.assertIn("<Modal open={clientOpen}", page)
        # 加载/错误/内容三态都有真实处理，不拿假数据占位
        self.assertIn("正在从内核产物里读取这个节点的客户端配置", page)
        self.assertIn("没有展示任何占位数据", page)

    def test_row_button_uses_the_same_delete_chain(self):
        page = self._page()
        self.assertIn("/api/nodes/${encodeURIComponent(n.id)}/delete", page)
        self.assertIn("confirm: NODE_DELETE_CONFIRM", page)
        # 二次确认（与批量删同一套文案口径）
        self.assertIn("确认删除节点「", page)
        # 失败文案共用一份（不各写一套）
        self.assertEqual(page.count("const deleteFailed = "), 1)
        self.assertGreaterEqual(page.count("deleteFailed(e)"), 2)

    def test_row_button_is_gated_like_bulk_delete(self):
        """能力门控只在后端一处：两条入口都打 `/api/nodes[/bulk]-delete`。"""
        page = self._page()
        self.assertIn("/api/nodes/bulk-delete", page)
        self.assertIn("/api/nodes/${encodeURIComponent(n.id)}/delete", page)


if __name__ == "__main__":
    unittest.main()
