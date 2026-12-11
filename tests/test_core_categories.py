"""组件分类：**代理内核 / 共享服务 / 隧道**（用户 2026-12-11 的明确要求）。

用户原话：
    「这个内核指的是我们的主要的代理内核。那些服务应该叫**共享服务**。
      **Argo 也是单独的功能**，我想要用的时候我才会用。」

背景：`/api/cores` 过去把 6 个项目（四内核 + share-service + argo）放在同一个
列表里，前端一锅端显示成"内核 5/6 个"，安装 / 删除 / 更新动作也混在一起。

所以这个文件钉住四件事：
  ① 每个项目在清单里**显式声明** category（4 kernel / 1 service / 1 tunnel）；
  ② `/api/cores` 每行都带 `category` + `category_label`，**内核计数只算 kernel**；
  ③ 前端源码：内核页只渲染 `category=kernel`；共享服务 / 隧道各自独立一块；
  ④ Argo 未安装时**不自动安装**（没有隐式 dispatch，只有用户点按钮才派发）。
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

from pcc import actions, api_system, batch, categories, inventory, kernel_install  # noqa: E402

MANIFESTS = os.path.join(ROOT, "manifests")
WEB = os.path.join(ROOT, "web", "src")
CORES_PAGE = os.path.join(WEB, "pages", "Cores.tsx")
DASHBOARD_PAGE = os.path.join(WEB, "pages", "Dashboard.tsx")
CORE_CARDS = os.path.join(WEB, "lib", "coreCards.ts")
SERVICE_BLOCK = os.path.join(WEB, "components", "SharedServiceBlock.tsx")
TUNNEL_BLOCK = os.path.join(WEB, "components", "TunnelBlock.tsx")
CHECKER_DIR = os.path.join(ROOT, "scripts")
NODE = shutil.which("node")

EXPECT = {
    "xray": "kernel",
    "mihomo": "kernel",
    "sing-box": "kernel",
    "hysteria2": "kernel",
    "share-service": "service",
    "argo": "tunnel",
}
LABELS = {"kernel": "内核", "service": "共享服务", "tunnel": "隧道"}

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _reg() -> actions.Registry:
    return actions.Registry(MANIFESTS)


# =========================================================================== ① 清单
class ProjectCategoryTests(unittest.TestCase):
    """每个项目的 category 必须在清单里**显式**写出来，且只有四个内核。"""

    @classmethod
    def setUpClass(cls):
        cls.reg = _reg()

    def test_registry_has_no_errors(self):
        self.assertEqual(self.reg.errors, [])

    def test_each_project_category_is_explicit_in_the_manifest(self):
        """不是靠前端/probe 猜：manifests/projects/*.json 里必须有 category 字段。"""
        for pid, want in EXPECT.items():
            path = os.path.join(MANIFESTS, "projects", f"{pid}.json")
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)["project"]
            self.assertEqual(raw.get("category"), want, f"{pid} 清单缺显式 category")
            self.assertIn(raw.get("category"),
                          (categories.CATEGORY_KERNEL, categories.CATEGORY_SERVICE,
                           categories.CATEGORY_TUNNEL), pid)

    def test_registry_reports_exactly_four_kernels_one_service_one_tunnel(self):
        got = {p.id: p.category for p in self.reg.projects()}
        self.assertEqual(got, EXPECT)
        self.assertEqual(sum(1 for c in got.values() if c == "kernel"), 4,
                         "内核只有四个：xray / mihomo / sing-box / hysteria2")
        self.assertEqual(sum(1 for c in got.values() if c == "service"), 1)
        self.assertEqual(sum(1 for c in got.values() if c == "tunnel"), 1)

    def test_labels(self):
        for pid, cat in EXPECT.items():
            proj = self.reg.project(pid)
            self.assertEqual(proj.category_label, LABELS[cat], pid)
        self.assertEqual(categories.label("kernel"), "内核")
        self.assertEqual(categories.label("service"), "共享服务")
        self.assertEqual(categories.label("tunnel"), "隧道")

    def test_public_project_listing_carries_category(self):
        for p in self.reg.projects():
            pub = p.to_public()
            self.assertEqual(pub["category"], p.category)
            self.assertEqual(pub["category_label"], LABELS[p.category])

    def test_kernel_scope_of_install_and_batch_is_the_four(self):
        """一键安装 / 全协议生成**只**作用于 category=kernel 的四个项目。"""
        kernel_ids = {p.id for p in self.reg.projects() if p.category == "kernel"}
        self.assertEqual(set(batch.KERNELS), kernel_ids)
        self.assertEqual(set(kernel_install.KERNELS), kernel_ids)

    def test_render_count_helpers_never_return_non_kernels(self):
        for pid, cat in EXPECT.items():
            self.assertEqual(categories.of_project(self.reg, pid), cat)
            self.assertEqual(categories.is_kernel(self.reg, pid), cat == "kernel")


# =========================================================================== ② API
class ApiCoresCategoryTests(unittest.TestCase):
    """`GET /api/cores`：每行带分类；内核计数只算 category=kernel。"""

    def setUp(self):
        from pcc.db import Database
        self.tmp = tempfile.mkdtemp(prefix="pcc-cats-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        now = 1_700_000_000
        self.db.insert("hosts", {"id": "local", "name": "local", "kind": "local",
                                 "enabled": 1, "last_scan_at": now,
                                 "created_at": now, "updated_at": now})
        self.rows = [("xray", 1), ("mihomo", 1), ("sing-box", 1), ("hysteria2", 1),
                     ("share-service", 1), ("argo", 0)]
        for pid, installed in self.rows:
            self.db.insert("cores", {
                "host_id": "local", "project_id": pid, "role": "server",
                "installed": installed, "node_count": 0,
                "service_status": "active" if pid == "share-service" else "inactive",
            })
        self.reg = _reg()
        self.ctx = _Ctx(self.db, self.reg)
        self.app = _app(self.ctx)

    def _get(self, path: str) -> dict:
        from pcc.web import Request
        req = Request()
        req.method = "GET"
        req.path = path
        req.body = b""
        req.ctx = {"user": {"id": 1, "username": "tester", "role": "admin"},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = self.app.handle(req)
        body = resp.body
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8", "replace")
        return body if isinstance(body, dict) else json.loads(body)

    def test_every_row_has_category_and_label(self):
        body = self._get("/api/cores")
        self.assertEqual(len(body["cores"]), 6)
        for row in body["cores"]:
            self.assertIn("category", row, row["project_id"])
            self.assertEqual(row["category"], EXPECT[row["project_id"]])
            self.assertEqual(row["category_label"], LABELS[EXPECT[row["project_id"]]])

    def test_counts_only_kernel(self):
        body = self._get("/api/cores")
        self.assertEqual(body["counts"], {"kernel": 4, "service": 1, "tunnel": 1})
        self.assertEqual(body["kernel_count"], 4,
                         "「内核 N 个」只算 category=kernel，不能把服务/隧道算进去")

    def test_kernel_rows_are_exactly_the_four_proxy_kernels(self):
        body = self._get("/api/cores")
        kernels = sorted(r["project_id"] for r in body["cores"]
                         if r["category"] == "kernel")
        self.assertEqual(kernels, ["hysteria2", "mihomo", "sing-box", "xray"])

    def test_host_cores_endpoint_also_carries_category(self):
        body = self._get("/api/hosts/local/cores")
        for row in body["cores"]:
            self.assertEqual(row["category"], EXPECT[row["project_id"]])

    def test_category_counts_summary_matches_dashboard_card(self):
        rows = [{"project_id": pid, "role": "server", "installed": bool(inst),
                 "service_status": "active" if pid == "share-service" else "inactive"}
                for pid, inst in self.rows]
        out = categories.summarize(self.reg, rows, "server")
        self.assertEqual(out["kernel"]["total"], 4)
        self.assertEqual(out["kernel"]["installed"], 4)
        self.assertEqual(out["service"]["total"], 1)
        self.assertEqual(out["service"]["running"], 1)
        self.assertEqual(out["tunnel"]["total"], 1)
        self.assertEqual(out["tunnel"]["installed"], 0, "Argo 没装就是没装")
        self.assertEqual(out["tunnel"]["running"], 0)
        # 客户端实例上共享服务 / 隧道没有意义 → total 0，不虚报
        client = categories.summarize(self.reg, rows, "client")
        self.assertEqual(client["service"]["total"], 0)
        self.assertEqual(client["tunnel"]["total"], 0)

    def test_scan_counts_are_kernel_only(self):
        """清点回执：`cores` 字段旧实现=探测到的 6 行；现在只算四个内核。"""
        snap = {"cores": [
            {"project_id": pid, "role": "server", "installed": bool(inst)}
            for pid, inst in self.rows
        ], "nodes": [], "enumerated": [], "certs": []}
        host = {"id": "local", "transport": "local"}
        out = inventory.persist_snapshot(self.ctx, host, snap)
        # `cores` 是组件行数（四内核 + 服务 + 隧道）；
        # 「内核 N」只能读 kernels（category=kernel）。
        self.assertEqual(out["cores"], 6)
        self.assertEqual(out["kernels"], 4, "「扫描完成：内核 N」只能是四个")
        self.assertEqual(out["services"], 1)
        self.assertEqual(out["tunnels"], 1)
        self.assertEqual(out["installed_kernels"], 4)
        self.assertEqual(out["installed_cores"], 5)   # 旧口径：全部已装组件行
        self.assertEqual(out["components"], 6)

    def test_dashboard_endpoint_returns_split_counts(self):
        """仪表盘：/api/dashboard 必须把三类分开返回（不合并成一个数）。"""
        src = _read(os.path.join(ROOT, "server", "pcc", "api_system.py"))
        self.assertIn('"core_counts": categories.summarize(', src)
        self.assertIn('"category": row_cat', src)
        self.assertIn('"category_label": categories.label(row_cat)', src)


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        return None


class _Ctx:
    def __init__(self, db, reg):
        self.db = db
        self.reg = reg
        self.auth = _Auth()
        self.hub = None
        self.cfg = None
        self.pty = None
        self.ws_routes = []
        self.probes = {}

    def host_or_404(self, host_id: str) -> dict:
        row = self.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            from pcc.util import not_found
            raise not_found(f"unknown host '{host_id}'")
        return dict(row)


def _app(ctx):
    from pcc.web import App, Router
    router = Router()
    api_system.register(router, ctx)
    return App(router, _Auth())


# =========================================================================== ③ 前端
class FrontendSplitTests(unittest.TestCase):
    """内核页只渲染 category=kernel；共享服务 / 隧道各自独立一块。"""

    @classmethod
    def setUpClass(cls):
        cls.cores = _read(CORES_PAGE)
        cls.dash = _read(DASHBOARD_PAGE)
        cls.cards = _read(CORE_CARDS)
        cls.service = _read(SERVICE_BLOCK)
        cls.tunnel = _read(TUNNEL_BLOCK)

    @staticmethod
    def _checker():
        if CHECKER_DIR not in sys.path:
            sys.path.insert(0, CHECKER_DIR)
        import check_ui_copy
        return check_ui_copy

    def _code(self, src: str) -> str:
        """去掉注释后的源码（注释里写"不要 useEffect"不构成副作用）。"""
        return self._checker().strip_comments(src)

    def _visible(self, src: str) -> str:
        """用户可见文案（字符串字面量 + JSX 文本）。"""
        mod = self._checker()
        return "\n".join(mod.visible_strings(mod.strip_comments(src)))

    def test_kernel_page_only_renders_category_kernel(self):
        self.assertIn("c.category === 'kernel'", self.cores,
                      "内核区只渲染 category=kernel（不能把服务/隧道画进内核卡）")
        self.assertIn(".filter((c) => c.category === 'kernel')", self.cores,
                      "内核卡在渲染前必须按 category 过滤")
        self.assertIn("cards.map(", self.cores)

    def test_kernel_page_title_says_proxy_kernels_with_count(self):
        self.assertIn('title="代理内核（4）"', self.cores,
                      '内核页标题必须是「代理内核（4）」')
        for word in ("共享服务", "隧道"):
            self.assertIn(word, self.cores, f"页面要单独给出「{word}」区块")

    def test_kernel_page_mounts_both_extra_blocks(self):
        self.assertIn("<SharedServiceBlock", self.cores)
        self.assertIn("<TunnelBlock", self.cores)
        # 共享服务/隧道只在服务端实例上有意义
        self.assertIn("currentRole === 'server'", self.cores)

    def test_shared_service_block_is_separate_and_own_actions(self):
        self.assertIn("rowsOfCategory(cores, 'service'", self.service,
                      "共享服务块只列 category=service")
        self.assertIn("共享服务（", self.service)
        for action in ("service.start", "service.stop", "service.status",
                       "core.update_project"):
            self.assertIn(action, self.service, f"共享服务缺自己的动作 {action}")
        visible = self._visible(self.service)
        for forbidden in ("安装内核", "更新内核", "卸载内核", "内核版本"):
            self.assertNotIn(forbidden, visible,
                             f"共享服务块里不许出现内核文案：{forbidden}")

    def test_tunnel_block_is_separate_and_opt_in(self):
        self.assertIn("rowsOfCategory(cores, 'tunnel'", self.tunnel,
                      "隧道块只列 category=tunnel")
        self.assertIn("隧道（Argo）——按需启用", self.tunnel)
        self.assertIn("未安装（需要时再装）", self.tunnel,
                      "未安装时只显示这一行 + 安装按钮")
        self.assertNotIn("安装内核", self.tunnel)

    def test_tunnel_is_not_auto_installed(self):
        """④ Argo 未安装时**不自动安装**：没有 useEffect / api.post 隐式派发。"""
        code = self._code(self.tunnel)   # 注释不算：注释里提到 useEffect 不构成副作用
        self.assertNotIn("useEffect", code,
                         "隧道块不许有效果钩子（进页面就动 = 自动安装/自动启动）")
        self.assertNotIn("api.post", code)
        self.assertNotIn("/api/actions", code)
        self.assertEqual(code.count("'argo.install'"), 1,
                         "安装动作只允许出现在 TUNNEL_ACTIONS 常量里")
        idx = self.tunnel.index("安装（按需）")
        button = self.tunnel[max(0, idx - 400):idx]
        self.assertIn("onClick={onInstall}", button,
                      "安装按钮必须绑定用户点击，不能靠副作用触发")
        self.assertIn("const onInstall", code)

    def test_dashboard_writes_three_counts_separately(self):
        self.assertIn("core_counts", self.dash,
                      "仪表盘读后端的分类计数（不再自己合并成一个数）")
        for label in ('label="内核"', 'label="共享服务"', 'label="隧道"'):
            self.assertIn(label, self.dash, f"仪表盘统计卡缺 {label}")
        self.assertIn("CategoryStat", self.dash)

    def test_core_cards_expose_category(self):
        self.assertIn("category: CoreCategory", self.cards)
        self.assertIn("category: categoryOf(", self.cards)
        self.assertIn("export const CORE_CATEGORIES", self.cards)
        self.assertIn("export function rowsOfCategory", self.cards)


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试（源码自查仍在跑）")
class CategoryHelpersTruthTests(unittest.TestCase):
    """真值：node 直接 import `coreCards.ts`，断言分类过滤与计数。"""

    def _run(self, body: str):
        driver = (
            "import { pathToFileURL } from 'node:url'\n"
            "const m = await import(pathToFileURL(process.argv[2]).href)\n"
            "const out = (() => {\n" + body + "\n})()\n"
            "console.log(JSON.stringify(out))\n"
        )
        tmp = tempfile.mkdtemp(prefix="pcc-cat-")
        path = os.path.join(tmp, "driver.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(driver)
        proc = subprocess.run([NODE, "--no-warnings", path, CORE_CARDS],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            if any(sig in proc.stderr for sig in _OLD_NODE):
                raise unittest.SkipTest(f"node 太旧：{proc.stderr[:120]}")
            raise AssertionError(proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_split_rows_and_counts(self):
        out = self._run("""
          const rows = [
            { project_id: 'xray', role: 'server', installed: true, category: 'kernel',
              service_status: 'active' },
            { project_id: 'mihomo', role: 'server', installed: true, category: 'kernel',
              service_status: 'inactive' },
            { project_id: 'sing-box', role: 'server', installed: true, category: 'kernel',
              service_status: 'active' },
            { project_id: 'hysteria2', role: 'server', installed: false,
              category: 'kernel', service_status: null },
            { project_id: 'share-service', role: 'server', installed: true,
              category: 'service', service_status: 'active' },
            { project_id: 'argo', role: 'server', installed: false, category: 'tunnel',
              service_status: 'inactive' },
          ]
          return {
            cards: m.buildCoreCards(rows, 'server').map(c => c.id),
            cardCats: m.buildCoreCards(rows, 'server').map(c => c.category),
            service: m.rowsOfCategory(rows, 'service', 'server').map(r => r.project_id),
            tunnel: m.rowsOfCategory(rows, 'tunnel', 'server').map(r => r.project_id),
            counts: m.categoryCounts(rows, 'server'),
            fallback: ['argo', 'share-service', 'xray', 'weird']
              .map(pid => m.categoryOf({ project_id: pid })),
          }
        """)
        self.assertEqual(out["cards"], ["xray", "mihomo", "sing-box", "hysteria2"],
                         "内核卡永远只有四个代理内核")
        self.assertEqual(out["cardCats"], ["kernel"] * 4)
        self.assertEqual(out["service"], ["share-service"])
        self.assertEqual(out["tunnel"], ["argo"])
        self.assertEqual(out["counts"]["kernel"]["total"], 4)
        self.assertEqual(out["counts"]["kernel"]["installed"], 3)
        self.assertEqual(out["counts"]["service"]["total"], 1)
        self.assertEqual(out["counts"]["tunnel"]["installed"], 0)
        self.assertEqual(out["fallback"], ["tunnel", "service", "kernel", "kernel"])


# =========================================================================== 文案门禁
class CopyCategoryRuleTests(unittest.TestCase):
    """`scripts/check_ui_copy.py`：把隧道 / 共享服务叫成「内核」必须报警。"""

    def setUp(self):
        if CHECKER_DIR not in sys.path:
            sys.path.insert(0, CHECKER_DIR)
        import check_ui_copy
        self.mod = check_ui_copy

    def _kinds(self, source: str) -> list[str]:
        with tempfile.NamedTemporaryFile("w", suffix=".tsx", encoding="utf-8",
                                         delete=False) as fh:
            fh.write(source)
            path = fh.name
        try:
            return [h["kind"] for h in self.mod.scan_file(path)]
        finally:
            os.unlink(path)

    def test_catches_mixed_naming(self):
        for text in ("<span>Argo 内核</span>",
                     "<span>隧道内核</span>",
                     "<span>分享服务内核</span>",
                     "<span>share-service 内核</span>"):
            self.assertIn("category-mixing", self._kinds(f"const A = () => {text}\n"),
                          text)

    def test_allows_honest_disclaimer(self):
        kinds = self._kinds(
            "const A = () => <span>隧道不是代理内核，装它不会生成节点</span>\n")
        self.assertNotIn("category-mixing", kinds)

    def test_no_mixed_naming_in_web_sources(self):
        report = self.mod.scan([WEB])
        bad = {p: [h for h in hits if h["kind"] == "category-mixing"]
               for p, hits in report.items()}
        bad = {p: h for p, h in bad.items() if h}
        self.assertEqual(bad, {}, "前端文案里不许把隧道/共享服务叫成内核")


if __name__ == "__main__":
    unittest.main()
