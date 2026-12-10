"""微交互与清爽化（2026-12-10 用户反馈）的验收测试。

用户原话：
    「美化的包括这些动作，比如我点击下载时，它有一个下载动画；
      最好做得清爽一点；可以借鉴成熟产品的 UI 方案。」

页面不能被单测渲染（仓库不引 jsdom），所以这里钉的是**源码级契约**：
  1. `AsyncButton` 四态 `idle / loading / success / error` 只有一份实现，
     loading 时用隐形占位保住宽度、并 `disabled + pointer-events:none`；
  2. `useDownload()` 是**唯一**的 `fetch → blob → a[download] → revoke` 实现
     （全仓库只允许 `lib/download.ts` 出现 `createObjectURL`）；
  3. 四页首屏用专用骨架屏（总览 / 内核 / 节点表 / 订阅），真实内容 150ms 淡入；
  4. Toast 三态（成功 / 失败 / 警告）、右上角 180ms 滑入、3s 自动消失、最多 3 条；
  5. `prefers-reduced-motion: reduce` 覆盖全部新动效；
  6. 表格清爽化：hover 120ms、选中行 2px 主色条、表头 sticky、行内操作 hover 才出。

改这些文件时请同步改这里（或反过来）：这是"用户点下去有反馈"的门禁。
"""
from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def _css() -> str:
    return _read("index.css")


def _src_files() -> list[str]:
    out: list[str] = []
    for base, dirs, files in os.walk(WEB):
        dirs[:] = [d for d in dirs if d not in {"node_modules", "dist", "__pycache__"}]
        for name in files:
            if name.endswith((".ts", ".tsx")):
                out.append(os.path.join(base, name))
    return out


def _strip_comments(text: str) -> str:
    """去掉 TS 注释：注释是写给维护者的，不算用户可见文案。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _all_sources() -> dict[str, str]:
    with_sources: dict[str, str] = {}
    for path in _src_files():
        with open(path, encoding="utf-8") as fh:
            with_sources[path] = fh.read()
    return with_sources


ASYNC = _read("components", "AsyncButton.tsx")
DOWNLOAD_HOOK = _read("lib", "download.ts")
DOWNLOAD_BTN = _read("components", "DownloadButton.tsx")
UI = _read("components", "ui.tsx")
SKELETON = _read("components", "Skeleton.tsx")


class AsyncButtonTests(unittest.TestCase):
    """四态按钮：状态机、宽度稳定、防连点、时长上限。"""

    def test_four_phases_are_declared_once(self):
        self.assertIn(
            "export type AsyncPhase = 'idle' | 'loading' | 'success' | 'error'", ASYNC)
        self.assertEqual(ASYNC.count("export function AsyncButton("), 1)
        # 页面不许自己再写一份异步按钮/四态
        duplicates = [p for p, text in _all_sources().items()
                      if "export function AsyncButton(" in text]
        self.assertEqual(len(duplicates), 1, "AsyncButton 只允许一份实现")

    def test_each_phase_has_its_own_rendering(self):
        for marker in ("phase === 'loading'", "phase === 'success'", "phase === 'error'"):
            self.assertIn(marker, ASYNC, f"缺 {marker} 的分支")
        # success 是对勾，error 是感叹号（语义图标，不是文字）
        self.assertIn("<Check", ASYNC)
        self.assertIn("<AlertCircle", ASYNC)

    def test_loading_keeps_width_and_blocks_clicks(self):
        # 隐形占位保住 idle 时的宽度（loading 只盖一层绝对定位的转圈）
        self.assertIn("invisible", ASYNC)
        self.assertIn("absolute inset-0", ASYNC)
        self.assertIn("disabled={disabled || busy}", ASYNC)
        # 设计系统里 .btn 已经 disabled:pointer-events-none（loading 时不响应点击）
        self.assertIn("disabled:pointer-events-none", _css())

    def test_timers_are_within_the_300ms_rule(self):
        self.assertIn("const DEFAULT_SUCCESS_MS = 1200", ASYNC)
        self.assertIn("const DEFAULT_ERROR_MS = 2500", ASYNC)
        # 抖动是唯一的一次性动画，240ms ≤ 300ms
        self.assertRegex(_css(), r"pcc-shake 240ms")

    def test_download_progress_bar_is_optional_and_indeterminate(self):
        self.assertIn("showBar = busy && progress !== undefined", ASYNC)
        self.assertIn("is-indeterminate", ASYNC)
        css = _css()
        self.assertIn(".async-bar.is-indeterminate > i", css)
        # 30% 宽度来回滑，1.2s 一轮（≤1.5s 口径）
        self.assertRegex(css, r"\.async-bar\.is-indeterminate > i \{[^}]*width: 30%")
        self.assertRegex(css, r"pcc-indet 1\.2s")

    def test_pages_use_the_shared_async_button(self):
        for rel in (("pages", "Dashboard.tsx"), ("pages", "Cores.tsx"),
                    ("pages", "Subscription.tsx"), ("pages", "Sharing.tsx"),
                    ("pages", "KernelWorkspace.tsx"),
                    ("components", "ActionRunner.tsx")):
            with self.subTest(page="/".join(rel)):
                self.assertIn("AsyncButton", _read(*rel), f"{rel} 还没接四态按钮")


class DownloadHookTests(unittest.TestCase):
    """下载动画：唯一实现、进度、成功态、失败人话。"""

    def test_create_object_url_lives_in_exactly_one_file(self):
        offenders = []
        for path, text in _all_sources().items():
            n = len(re.findall(r"(?<![\w.])URL\.createObjectURL\(", text))
            m = len(re.findall(r"(?<![\w.])URL\.revokeObjectURL\(", text))
            if n or m:
                offenders.append((os.path.relpath(path, WEB), n, m))
        self.assertEqual(
            offenders, [("lib" + os.sep + "download.ts", 1, 1)],
            "`fetch → blob → a[download] → revoke` 只允许在 lib/download.ts 里实现一次")

    def test_hook_is_the_whole_flow(self):
        for marker in ("export function useDownload",
                       "export function saveBlob",
                       "a.download = filename",
                       "await fetch(withBase(req.url)",
                       "credentials: 'same-origin'"):
            self.assertIn(marker, DOWNLOAD_HOOK)
        self.assertIn("getReader()", DOWNLOAD_HOOK, "有 Content-Length 时要读真实进度")
        self.assertIn("onProgress(null)", DOWNLOAD_HOOK, "长度未知时要退回 indeterminate")

    def test_download_button_reuses_the_hook(self):
        self.assertIn("useDownload()", DOWNLOAD_BTN)
        self.assertIn("state={dl.phase}", DOWNLOAD_BTN)
        self.assertIn("progress={dl.progress}", DOWNLOAD_BTN)
        self.assertNotIn("createObjectURL", DOWNLOAD_BTN)

    def test_failure_copy_explains_the_cause(self):
        # 用户点名："不要'失败了'三个字"——每种失败原因都要能照做
        for marker in ("登录状态已过期（401）", "没有下载这份内容的权限（403）",
                       "服务端没有这份文件（404）", "请求太频繁（429）",
                       "服务端读取超时", "导出太大（413）", "连不上服务端"):
            self.assertIn(marker, DOWNLOAD_HOOK, f"缺一条失败人话：{marker}")
        self.assertNotIn("失败了", _strip_comments(DOWNLOAD_HOOK))
        # 下载成功短暂显示「✓ 已下载」
        self.assertIn("successLabel = '已下载'", DOWNLOAD_BTN)

    def test_download_buttons_cover_the_four_named_places(self):
        cases = {
            ("components", "Hy2ShareDrawer.tsx"): "DownloadBtn",
            ("components", "Hy2RelayWizard.tsx"): "DownloadButton",
            ("pages", "KernelWorkspace.tsx"): "DownloadButton",
            ("pages", "Operations.tsx"): "DownloadButton",
        }
        for rel, marker in cases.items():
            with self.subTest(file="/".join(rel)):
                self.assertIn(marker, _read(*rel), f"{rel} 的下载还没接统一 hook")


class SkeletonTests(unittest.TestCase):
    """四页首屏骨架 + 150ms 淡入。"""

    def test_four_dedicated_skeletons_exist(self):
        for name in ("DashboardSkeleton", "CoresSkeleton",
                     "NodeTableSkeleton", "SubscriptionSkeleton"):
            self.assertIn(f"export function {name}(", SKELETON)
        self.assertIn("className={clsx('skel'", SKELETON)
        self.assertIn("fade-in-150", SKELETON)

    def test_the_four_pages_use_them(self):
        cases = {
            ("pages", "Dashboard.tsx"): "DashboardSkeleton",
            ("pages", "Cores.tsx"): "CoresSkeleton",
            ("pages", "KernelWorkspace.tsx"): "NodeTableSkeleton",
            ("pages", "Subscription.tsx"): "SubscriptionSkeleton",
        }
        for rel, name in cases.items():
            with self.subTest(page="/".join(rel)):
                src = _read(*rel)
                self.assertIn(name, src, f"{rel} 没有专用骨架")
                self.assertIn(f"<{name} />", src, f"{rel} 声明了骨架但没渲染")

    def test_content_fades_in_after_load(self):
        for rel in (("pages", "Dashboard.tsx"), ("pages", "Cores.tsx"),
                    ("pages", "KernelWorkspace.tsx"), ("pages", "Subscription.tsx")):
            with self.subTest(page="/".join(rel)):
                self.assertIn("fade-in-150", _read(*rel), f"{rel} 加载完没有淡入")
        self.assertRegex(_css(), r"\.fade-in-150 \{ animation: pcc-fade-in 150ms")


class ToastTests(unittest.TestCase):
    """成功 / 失败 / 警告三态、右上角 180ms 滑入、3s、最多 3 条。"""

    def test_three_tone_kinds(self):
        self.assertIn("export type ToastKind = 'ok' | 'err' | 'warn' | 'info'", UI)
        for tone in ("ok", "err", "warn"):
            self.assertIn(f"t.kind === '{tone}'", UI, f"toast 缺 {tone} 语义")
        # 复用现有 push()，不另造通知机制
        self.assertEqual(UI.count("export function ToastProvider("), 1)
        self.assertIn("push('err'", UI)

    def test_ttl_and_stack_limit(self):
        self.assertIn("const TOAST_TTL_MS = 3000", UI)
        self.assertIn("const TOAST_MAX = 3", UI)
        self.assertIn("slice(-TOAST_MAX)", UI)

    def test_slides_in_from_the_top_right(self):
        self.assertIn("fixed right-4 top-4", UI)
        self.assertIn("toast-in", UI)
        self.assertRegex(_css(), r"\.toast-in \{ animation: pcc-toast-in 180ms")


class ReducedMotionTests(unittest.TestCase):
    """全部新动效都要能被系统「减少动态效果」关掉。"""

    def _block(self) -> str:
        css = _css()
        i = css.index("@media (prefers-reduced-motion: reduce)")
        return css[i:css.index("\n}", i)]

    def test_microinteractions_are_disabled(self):
        block = self._block()
        for selector in (".async-btn.is-error", ".async-bar.is-indeterminate > i",
                         ".toast-in", ".fade-in-150", ".skel", ".row-actions"):
            self.assertIn(selector, block, f"reduce 模式没关掉 {selector}")
        self.assertIn("animation: none !important", block)
        self.assertIn(".async-bar > i { transition: none !important; }", block)


class TablePolishTests(unittest.TestCase):
    """清爽化：行 hover 120ms、选中主色条、sticky 表头、行内操作 hover 才出。"""

    def setUp(self):
        self.css = _css()

    def test_sticky_header(self):
        self.assertIn("sticky top-0", self.css)
        self.assertIn(".table thead th", self.css)

    def test_row_hover_is_120ms_and_selection_has_a_bar(self):
        self.assertRegex(self.css, r"\.table tbody tr \{[^}]*transition-duration: 120ms")
        self.assertIn(".table tbody tr.is-selected td:first-child", self.css)
        self.assertIn("inset 2px 0 0", self.css)

    def test_row_actions_reveal_and_touch_is_always_visible(self):
        self.assertIn(".row-actions", self.css)
        self.assertIn("tr:hover .row-actions", self.css)
        self.assertIn("tr:focus-within .row-actions", self.css)
        self.assertIn("@media (hover: none)", self.css)
        # 危险图标按钮统一红色
        self.assertIn(".icon-action.is-danger", self.css)

    def test_pages_adopt_row_actions_and_selected_rows(self):
        self.assertIn("<RowActions>", _read("pages", "Subscription.tsx"))
        self.assertIn("<RowActions>", _read("pages", "Sharing.tsx"))
        workspace = _read("pages", "KernelWorkspace.tsx")
        self.assertIn("<RowActions>", workspace)
        self.assertIn("'is-selected'", workspace)

    def test_icon_sizes_are_two_steps(self):
        # Spinner 支持 14 / 16 两档，页面不再 12/13/14/16 混用
        self.assertIn("size = 16", UI)
        self.assertIn("style={{ width: size, height: size }}", UI)
        self.assertIn("iconSize = 14", ASYNC)


if __name__ == "__main__":
    unittest.main()
