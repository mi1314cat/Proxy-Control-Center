"""总览（Dashboard）的内核版本必须与 `/cores` 页**同一口径**。

RN 2026-12-09 真机现象：
  * 总览四张卡：3 张「版本未知」、mihomo 显示提交号 `b4674ccf913f`；
  * 同时 `/api/dashboard` 与 `/api/cores` 的 `engine_version` 是
    26.11.9 / 1.19.34 / 1.14.8 / v2.14.0，`/cores` 页显示正常。
根因：总览卡取 `core.project_version` 当"版本"，而 `engine_version` 就在同一行。

口径（与 `web/src/lib/coreCards.ts` 的 `buildCoreCards().version` 一致）：
    shortVersion(engine_version) || project_version
本测试钉住前端取值与后端字段，防止再次"各写一套"。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DASHBOARD = os.path.join(ROOT, "web", "src", "pages", "Dashboard.tsx")
CORE_CARDS = os.path.join(ROOT, "web", "src", "lib", "coreCards.ts")
API_SYSTEM = os.path.join(ROOT, "server", "pcc", "api_system.py")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class DashboardVersionSourceTests(unittest.TestCase):
    def setUp(self):
        self.src = _read(DASHBOARD)
        self.api = _read(API_SYSTEM)

    def test_dashboard_uses_short_engine_version_then_project_version(self):
        """两张卡（三核 + HY2）都必须按 engine → project 取值。"""
        pattern = re.compile(
            r"shortVersion\(core\?\.engine_version\)\s*\|\|\s*core\?\.project_version")
        self.assertEqual(len(pattern.findall(self.src)), 2,
                         "Dashboard 的 KernelStatusCard / SingleProtocolKernelCard "
                         "都必须用 shortVersion(engine_version) || project_version")

    def test_dashboard_no_longer_uses_project_version_as_the_version(self):
        self.assertNotRegex(
            self.src, r"\{core\?\.project_version \|\| (?:\(installed|known)",
            "旧的「project_version 当版本」写法必须消失（否则 mihomo 又显示提交号）")
        self.assertIn("import { shortVersion } from '../lib/coreCards'", self.src)

    def test_dashboard_api_carries_both_version_fields(self):
        """后端 /api/dashboard 必须同时给 engine_version 与 project_version。"""
        self.assertIn('"project_version": c["project_version"] or ""', self.api)
        self.assertIn('"engine_version": c["engine_version"] or ""', self.api)

    def test_shared_short_version_helper_is_the_single_source(self):
        cards = _read(CORE_CARDS)
        self.assertIn("export function shortVersion", cards)
        # /cores 页的 version 就是 engine → api → project；总览不能另立一套。
        self.assertIn("shortVersion(engineVersion)", cards)


@unittest.skipUnless(NODE, "本机没有 node，跳过纯函数真值测试")
class ShortVersionTruthTests(unittest.TestCase):
    """真值：RN 现场四个 engine_version 都要被归一成 /cores 页显示的样子。"""

    def test_short_version_values(self):
        driver = (
            "import { pathToFileURL } from 'node:url'\n"
            "const m = await import(pathToFileURL(process.argv[2]).href)\n"
            "console.log(JSON.stringify([\n"
            "  m.shortVersion('26.11.9'), m.shortVersion('1.19.34'),\n"
            "  m.shortVersion('1.14.8'), m.shortVersion('v2.14.0'),\n"
            "  m.shortVersion(''), m.shortVersion(null),\n"
            "]))\n"
        )
        tmp = tempfile.mkdtemp(prefix="pcc-dash-version-")
        path = os.path.join(tmp, "driver.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(driver)
        proc = subprocess.run([NODE, "--no-warnings", path, CORE_CARDS],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            if any(sig in proc.stderr for sig in _OLD_NODE):
                raise unittest.SkipTest(
                    f"node 版本太旧，不支持直接 import .ts：{proc.stderr[:120]}")
            raise AssertionError(f"node 跑 coreCards.ts 失败：\n{proc.stderr}")
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(got, ["26.11.9", "1.19.34", "1.14.8", "2.14.0", "", ""])
