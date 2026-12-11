"""升级后"登录整页白屏"的三层修复回归测试。

背景（实测证据）：
  * ``index.html`` 是 ``no-cache``，但升级 dist 会删掉旧的 hash 资源；
  * 实测旧 chunk ``GET /assets/ActionRunner-uzFuyH9U.js`` → 404；
  * ``App.tsx`` 的路由页面是 ``React.lazy`` + ``Suspense``，旧 index.html 缓存
    登录后去 import ``Dashboard-<旧hash>.js`` → 404 → 无 error boundary →
    React 整树卸载 → 白屏。

本文件锁死三层修复：
  1. ``web/src/lib/chunkRecovery.ts``：监听 ``vite:preloadError`` /
     ``unhandledrejection``，只自动 reload 一次（sessionStorage 闸门），
     再次失败渲染"版本已更新"页；
  2. ``web/src/components/ErrorBoundary.tsx`` 在 ``main.tsx`` 里包住 App，
     渲染异常显示错误摘要 + 刷新 + 复制，不再白屏；
  3. 安装/升级保留上一版 ``web/dist/assets`` 到 ``assets.old/``（只留 2 版），
     服务端静态路由兜底命中 —— 旧 hash 资源升级后仍然 200。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_SRC = os.path.join(ROOT, "web", "src")
INSTALL_SH = os.path.join(ROOT, "install.sh")
sys.path.insert(0, os.path.join(ROOT, "server"))


def _read_web(*parts: str) -> str:
    with open(os.path.join(WEB_SRC, *parts), encoding="utf-8") as fh:
        return fh.read()


class ErrorBoundarySourceTests(unittest.TestCase):
    """第二层：任何渲染异常都有兜底 UI，且确实包住了 <App/>。"""

    def test_error_boundary_component_exists(self):
        src = _read_web("components", "ErrorBoundary.tsx")
        # class 组件 + 两条 React 错误钩子（渲染期 / 提交后）
        self.assertIn("class ErrorBoundary extends React.Component", src)
        self.assertIn("getDerivedStateFromError", src)
        self.assertIn("componentDidCatch", src)
        # 用户可见的三件套：错误摘要、刷新、复制
        for needle in ("错误摘要", "刷新页面", "复制错误信息",
                       "Ctrl+Shift+R", "location.reload()"):
            self.assertIn(needle, src, f"ErrorBoundary 缺 {needle}")
        # 错误文本要能复制出来（Clipboard API + 降级）
        self.assertIn("navigator.clipboard", src)
        # chunk 404 走统一自愈，而不是显示"渲染 bug"
        self.assertIn("isChunkLoadError", src)
        self.assertIn("handleChunkError", src)

    def test_main_wraps_app_in_error_boundary(self):
        main = _read_web("main.tsx")
        # ErrorBoundary 必须包含 <App />（中间隔着 Router/Provider 也算包住）
        m = re.search(r"<ErrorBoundary>([\s\S]*?)</ErrorBoundary>", main)
        self.assertIsNotNone(m, "main.tsx 没有 <ErrorBoundary>…</ErrorBoundary>")
        self.assertIn("<App />", m.group(1), "ErrorBoundary 没有包住 <App />")
        # 监听必须在 React 挂载之前装好，否则首屏 lazy 失败时没人接住
        self.assertIn("installChunkRecovery()", main)
        self.assertLess(main.index("installChunkRecovery()"),
                        main.index("ReactDOM.createRoot"))

    def test_error_boundary_never_renders_blank_for_render_errors(self):
        src = _read_web("components", "ErrorBoundary.tsx")
        # 没有 error 才渲染 children；有 error 一定给出可见 UI
        self.assertIn("if (!error) return this.props.children", src)
        self.assertIn("页面出错了，但数据没有丢", src)


class ChunkRecoverySourceTests(unittest.TestCase):
    """第一层：旧 chunk 404 自动自愈，但绝不无限刷新。"""

    def test_listens_to_vite_preload_and_unhandled_rejection(self):
        src = _read_web("lib", "chunkRecovery.ts")
        self.assertIn("'vite:preloadError'", src)
        self.assertIn("'unhandledrejection'", src)
        self.assertIn("event.preventDefault()", src)
        # 三种浏览器/打包器的错误文案都要认
        for needle in ("Failed to fetch dynamically imported module",
                       "error loading dynamically imported module",
                       "Importing a module script failed"):
            self.assertIn(needle, src)

    def test_auto_reload_is_guarded_and_happens_once(self):
        src = _read_web("lib", "chunkRecovery.ts")
        self.assertIn("sessionStorage", src)
        self.assertIn("RELOAD_STAMP_KEY", src)
        self.assertIn("RELOAD_WINDOW_MS", src)
        # 自动刷新只有一个入口，且必须先过 shouldAutoReload 闸门
        auto = src.split("function autoReloadOnce", 1)
        self.assertEqual(len(auto), 2, "缺 autoReloadOnce：自动刷新没有统一入口")
        body = auto[1].split("export function handleChunkError", 1)[0]
        self.assertIn("shouldAutoReload()", body)
        self.assertEqual(body.count("location.reload()"), 1,
                         "自动刷新入口里应只有一次 location.reload()")
        # handleChunkError 只调用统一入口，不再自己 reload
        handler = src.split("export function handleChunkError", 1)[1]
        self.assertIn("autoReloadOnce()", handler)
        self.assertNotIn("location.reload()", handler,
                         "handleChunkError 必须走 autoReloadOnce 的闸门")
        # 全文件只有两处 reload：自动一次 + 友好页按钮一次（手动）
        self.assertEqual(src.count("window.location.reload()"), 2)

    def test_second_failure_renders_friendly_page(self):
        src = _read_web("lib", "chunkRecovery.ts")
        page = src.split("export function renderVersionUpdatedPage", 1)[1]
        for needle in ("版本已更新", "立即刷新", "assets"):
            self.assertIn(needle, page, f"友好页缺 {needle}")
        # CSP 是 script-src 'self'：按钮必须 addEventListener，不能内联 onclick
        self.assertIn("addEventListener('click'", page)
        self.assertNotIn("onclick=", page.lower())


class InstallKeepsPreviousAssetsTests(unittest.TestCase):
    """第三层：升级后旧 hash 资源仍 200（临时目录模拟两版 dist）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-web-upgrade-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- 构造"两版 dist" ---------------------------------------------------
    def _dist(self, name: str, tag: str, chunk: str) -> str:
        """建一个像 vite 产物的 dist：index.html + assets/<name>-<hash>.js。"""
        dist = os.path.join(self.tmp, name, "web", "dist")
        assets = os.path.join(dist, "assets")
        os.makedirs(assets)
        with open(os.path.join(dist, "index.html"), "w", encoding="utf-8") as fh:
            fh.write(f'<!doctype html><html><body><div id="root"></div>'
                     f'<script type="module" src="./assets/index-{tag}.js"></script>'
                     f'</body></html>')
        with open(os.path.join(assets, f"index-{tag}.js"), "w", encoding="utf-8") as fh:
            fh.write(f"console.log('index {tag}')")
        with open(os.path.join(assets, f"{chunk}-{tag}.js"), "w", encoding="utf-8") as fh:
            fh.write(f"export const tag = '{chunk}-{tag}'")
        return dist

    def _install_web_dist(self, src_dist: str, root: str) -> subprocess.CompletedProcess:
        script = ('set -uo pipefail\n'
                  'source "$1"\n'
                  'install_web_dist "$2" "$3"')
        return subprocess.run(
            ["bash", "-c", script, "_", INSTALL_SH, src_dist, root],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "NO_COLOR": "1", "TMPDIR": self.tmp})

    def test_upgrade_keeps_previous_assets_and_serves_old_chunk(self):
        root = os.path.join(self.tmp, "root")
        v1 = self._dist("src-v1", "aaaaaaaa", "Dashboard")
        v2 = self._dist("src-v2", "bbbbbbbb", "Dashboard")
        # 先在"已安装"的 root 铺 v1（模拟老版本装好的机器）
        os.makedirs(os.path.join(root, "web"))
        import shutil
        shutil.copytree(v1, os.path.join(root, "web", "dist"))

        p = self._install_web_dist(v2, root)
        self.assertEqual(p.returncode, 0, p.stderr)
        dist = os.path.join(root, "web", "dist")

        # 新版本资源就位，旧 hash 不在新 assets/ 里（vite 的真实行为）
        self.assertTrue(os.path.isfile(os.path.join(dist, "assets", "index-bbbbbbbb.js")))
        self.assertFalse(os.path.isfile(os.path.join(dist, "assets", "Dashboard-aaaaaaaa.js")))
        # 上一版整目录被保留到 assets.old/
        old = os.path.join(dist, "assets.old")
        self.assertTrue(os.path.isfile(os.path.join(old, "Dashboard-aaaaaaaa.js")),
                        "升级后没有保留上一版 assets")
        self.assertTrue(os.path.isfile(os.path.join(old, "index-aaaaaaaa.js")))
        with open(os.path.join(old, "Dashboard-aaaaaaaa.js"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "export const tag = 'Dashboard-aaaaaaaa'")

        # 服务端静态路由：旧 hash 仍 200，且沿用 immutable 缓存
        from pcc.web import serve_static
        resp = serve_static(dist, "/assets/Dashboard-aaaaaaaa.js", "GET", mount="")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"export const tag = 'Dashboard-aaaaaaaa'")
        headers = dict(resp.headers)
        self.assertIn("immutable", headers.get("Cache-Control", ""))

        # 新版本资源照常 200
        resp = serve_static(dist, "/assets/index-bbbbbbbb.js", "GET", mount="")
        self.assertEqual(resp.status, 200)

        # 真正不存在的资源仍是 404，不许伪装成 index.html（module 脚本拿到 HTML 会语法错）
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as ctx:
            serve_static(dist, "/assets/nope-deadbeef.js", "GET", mount="")
        self.assertEqual(ctx.exception.status, 404)

        # index.html 仍是 no-cache（升级即时生效，不能长缓存）
        resp = serve_static(dist, "/", "GET", mount="")
        self.assertEqual(resp.status, 200)
        self.assertEqual(dict(resp.headers).get("Cache-Control"), "no-cache")
        self.assertIn(b"index-bbbbbbbb.js", resp.body)

    def test_only_two_versions_are_kept(self):
        """连续升级两次：只留当前版 + 上一版，最老一版被清掉。"""
        root = os.path.join(self.tmp, "root")
        v1 = self._dist("src-v1", "11111111", "Dashboard")
        v2 = self._dist("src-v2", "22222222", "Dashboard")
        v3 = self._dist("src-v3", "33333333", "Dashboard")
        os.makedirs(os.path.join(root, "web"))
        import shutil
        shutil.copytree(v1, os.path.join(root, "web", "dist"))

        self.assertEqual(self._install_web_dist(v2, root).returncode, 0)
        self.assertEqual(self._install_web_dist(v3, root).returncode, 0)

        dist = os.path.join(root, "web", "dist")
        old = os.path.join(dist, "assets.old")
        # 当前版 v3
        self.assertTrue(os.path.isfile(os.path.join(dist, "assets", "index-33333333.js")))
        # 上一版 v2 保留
        self.assertTrue(os.path.isfile(os.path.join(old, "Dashboard-22222222.js")))
        # 上上版 v1 必须清掉（最多 2 个版本）
        self.assertFalse(os.path.isfile(os.path.join(dist, "assets", "Dashboard-11111111.js")))
        self.assertFalse(os.path.isfile(os.path.join(old, "Dashboard-11111111.js")))

    def test_missing_new_dist_keeps_working_ui(self):
        """新版本没带 web/dist 时，不能把上一版可用的面板删掉。"""
        root = os.path.join(self.tmp, "root")
        v1 = self._dist("src-v1", "aaaaaaaa", "Dashboard")
        os.makedirs(os.path.join(root, "web"))
        import shutil
        shutil.copytree(v1, os.path.join(root, "web", "dist"))

        p = self._install_web_dist(os.path.join(self.tmp, "nope", "web", "dist"), root)
        self.assertEqual(p.returncode, 0, p.stderr)
        dist = os.path.join(root, "web", "dist")
        self.assertTrue(os.path.isfile(os.path.join(dist, "index.html")))
        self.assertTrue(os.path.isfile(os.path.join(dist, "assets", "Dashboard-aaaaaaaa.js")))


if __name__ == "__main__":
    unittest.main()
