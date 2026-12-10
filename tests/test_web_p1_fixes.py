"""Web 侧三条 P1（用户视角走查 2026-12-10）。

  * P1-3「建完节点数不刷新」：任务成功后要 `POST /api/hosts/<id>/scan`
    （`NodeSchemaForm` 早有，任务这条路没有），且**只在 node.* 动作上扫**。
  * P1-4「添加节点落到批量弹窗」：xray 的「添加」应指向 `node.create.machine`，
    不是 `*batch*`；规则与后端"优先非交互"同一条（纯函数，真跑）。
  * P1-5「自定义默认态看着选了 Xray 其实 state 为空」：下拉必须有真默认值
    （`activeProject`），「读取字段表」不再无故灰掉。

`nodeCreateChoice.ts` 用 node 真跑（不是源码断言）；页面接线用源码断言兜底。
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
MANIFESTS = os.path.join(ROOT, "manifests", "projects")
WEB = os.path.join(ROOT, "web", "src")
CHOICE_TS = os.path.join(WEB, "lib", "nodeCreateChoice.ts")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def _manifest_candidates(project: str) -> list[dict]:
    """真实 manifest 里"像创建"的动作，形状 = 前端 `ActionDef` 的字段。"""
    with open(os.path.join(MANIFESTS, f"{project}.json"), encoding="utf-8") as fh:
        doc = json.load(fh)
    out = []
    for a in doc.get("actions") or []:
        aid = str(a.get("id") or "")
        if not aid or not ("create" in aid or "add" in aid):
            continue
        out.append({
            "id": aid,
            "exec_kind": str((a.get("exec") or {}).get("kind") or ""),
            "supported": (a.get("supported") if isinstance(a.get("supported"), bool)
                          else None),
            "params": a.get("params") or {},
        })
    return out


def run_ts(body: str, args: list[str] | None = None):
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const args = JSON.parse(process.argv[3] || '[]')\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-createchoice-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    r = subprocess.run([NODE, "--experimental-strip-types", path, CHOICE_TS,
                        json.dumps(args or [], ensure_ascii=False)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class CreateChoiceTests(unittest.TestCase):
    """用**真实 manifest 数据**跑挑选规则（不是手捏的假清单）。"""

    def _pick(self, project: str) -> dict:
        cands = _manifest_candidates(project)
        return run_ts("""
          const cands = args[0];
          const pick = m.pickNodeCreate(cands, (a) => a.exec_kind === 'pty');
          const ranked = [...cands].sort((a, b) => {
            const ka = m.rankNodeCreate(a, (x) => x.exec_kind === 'pty');
            const kb = m.rankNodeCreate(b, (x) => x.exec_kind === 'pty');
            return ka[0] - kb[0] || ka[1] - kb[1] || ka[2] - kb[2]
              || ka[3].localeCompare(kb[3]);
          }).map((a) => a.id);
          return { pick: pick && pick.id, ranked };
        """, [cands])

    def test_xray_add_points_at_machine_not_batch(self):
        """P1-4 的正题：xray 有 machine / pty / batch，必须选 `node.create.machine`。"""
        out = self._pick("xray")
        self.assertEqual(out["pick"], "node.create.machine", out["ranked"])
        self.assertNotIn("batch", str(out["pick"]))

    def test_mihomo_and_singbox_also_machine(self):
        for project in ("mihomo", "sing-box"):
            self.assertEqual(self._pick(project)["pick"], "node.create.machine", project)

    def test_hysteria2_falls_back_to_single_pty_not_batch(self):
        """HY2 没有非交互建节点：仍然选单节点入口（pty），不选批量。"""
        out = self._pick("hysteria2")
        self.assertEqual(out["pick"], "node.create")
        self.assertTrue(all("batch" not in x for x in out["ranked"][:1]))

    def test_unsupported_machine_loses_to_supported_other(self):
        out = run_ts("""
          const cands = [
            { id: 'node.create.machine', exec_kind: 'builtin', supported: false },
            { id: 'node.create.batch', exec_kind: 'script', supported: true },
          ];
          const pick = m.pickNodeCreate(cands, () => false);
          return { pick: pick && pick.id };
        """)
        self.assertEqual(out["pick"], "node.create.batch",
                         "明确不可用的动作只能当兜底，别把唯一能跑的入口挤掉")

    def test_no_candidates_returns_null(self):
        out = run_ts("""
          return { empty: m.pickNodeCreate([]), nil: m.pickNodeCreate(null) };
        """)
        self.assertIsNone(out["empty"])
        self.assertIsNone(out["nil"])


class ActionRunnerRescanTests(unittest.TestCase):
    """P1-3：任务成功后清点一次节点（否则徽标停在旧数字，点刷新也不变）。"""

    def test_task_success_triggers_scan(self):
        src = _read("components", "ActionRunner.tsx")
        self.assertIn("export async function rescanHost", src)
        self.assertIn("/scan", src)
        # 只在 node.* 动作成功后扫：服务重启之类不该反复跑 kctl
        self.assertIn("/^node\\./", src)
        self.assertIn("t.state === 'succeeded'", src)

    def test_drawer_reports_settled_once(self):
        src = _read("components", "ActionRunner.tsx")
        self.assertIn("settledRef", src)
        self.assertIn("settledCbRef.current?.(t)", src)

    def test_workspace_reloads_nodes_without_full_page_loading(self):
        page = _read("pages", "KernelWorkspace.tsx")
        self.assertIn("onSettled", page)
        self.assertIn("reloadNodes", page)
        self.assertIn("void reloadNodes()", page)


class DeployCustomDefaultTests(unittest.TestCase):
    """P1-5：自定义区的默认态必须有真值（不能"看着选了 Xray，其实 state 为空"）。"""

    def test_project_select_uses_real_default(self):
        src = _read("components", "NodeRun.tsx")
        self.assertIn("const activeProject = customProject || def?.kernels[0] || ''", src)
        self.assertIn("value={activeProject}", src)
        self.assertNotIn("value={customProject}", src)

    def test_schema_button_is_not_silently_disabled(self):
        src = _read("components", "NodeRun.tsx")
        self.assertNotIn("disabled={schemaBusy || !customProject || !customProto}", src)
        self.assertIn("disabled={schemaBusy}", src)

    def test_missing_proto_has_a_visible_reason(self):
        src = _read("components", "NodeRun.tsx")
        self.assertIn("还没填协议 id", src)

    def test_schema_form_uses_active_project(self):
        src = _read("components", "NodeRun.tsx")
        self.assertIn("<NodeSchemaForm project={activeProject}", src)


if __name__ == "__main__":
    unittest.main()
