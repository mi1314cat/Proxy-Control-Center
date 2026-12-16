"""订阅 TTL/次数口径（P1：0/负不静默、默认跟 CLI 的 30 天/20 次一致）。

用户偏好：「时间/次数正数，0/负不静默」。
v0.2.97 Web 的旧行为：
  * `ttlDays='30'`、`maxSyncs='0'`，文案写「0 = 永久 / 0 = 不限」；
  * 提交时 `Number(x) || 0`，空/0/负都静默落成 0（永久或不限次）；
  * 后端 `POST /api/subscriptions` 也把缺省/0 当永久。

现在：
  * `subscriptionLimits.ts` 做纯函数校验（真值用 node 跑，不是源码断言）；
  * 默认 30 天 / 20 次；
  * 0/负数/空值给出人话错误，不提交；
  * 永久/不限次必须显式勾选 + window.confirm + 后端 confirm 令牌。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
LIMITS = os.path.join(WEB, "lib", "subscriptionLimits.ts")
PAGE = os.path.join(WEB, "pages", "Subscription.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def run_ts(body: str, args: list) -> dict:
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const args = JSON.parse(process.argv[3] || '[]')\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-sublimits-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    try:
        proc = subprocess.run(
            [NODE, "--no-warnings", "--experimental-strip-types", path,
             LIMITS, json.dumps(args, ensure_ascii=False)],
            capture_output=True, text=True, timeout=120)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if proc.returncode != 0:
        err = (proc.stderr or "") + (proc.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((proc.stdout or "").strip().splitlines()[-1])


@unittest.skipUnless(NODE, "没有 node，跳过订阅口径真值测试")
class SubscriptionLimitsTests(unittest.TestCase):
    def _build(self, ttl: str, max_syncs: str, permanent: bool) -> dict:
        return run_ts("""
          const [ttlDays, maxSyncs, permanent] = args;
          return m.buildSubscriptionLimits({ ttlDays, maxSyncs, permanent });
        """, [ttl, max_syncs, permanent])

    def test_defaults_are_positive_30_and_20(self):
        self.assertEqual(
            run_ts("""
              return { ttl: m.DEFAULT_SUBSCRIPTION_TTL_DAYS,
                       max: m.DEFAULT_SUBSCRIPTION_MAX_SYNCS,
                       confirm: m.PERMANENT_SUBSCRIPTION_CONFIRM };
            """, []),
            {"ttl": 30, "max": 20, "confirm": "subscribe.permanent"})
        out = self._build("30", "20", False)
        self.assertTrue(out["ok"])
        self.assertEqual((out["ttl_days"], out["max_syncs"]), (30, 20))
        self.assertFalse(out["permanent"])
        self.assertNotIn("confirm", out)

    def test_zero_negative_and_blank_are_rejected_not_silent(self):
        cases = [("0", "20", False), ("30", "0", False), ("-1", "20", False),
                 ("30", "-2", False), ("", "20", False), ("30", "", False),
                 ("abc", "20", False), ("30", "1.5", False)]
        for ttl, max_syncs, permanent in cases:
            with self.subTest(ttl=ttl, max_syncs=max_syncs):
                out = self._build(ttl, max_syncs, permanent)
                self.assertFalse(out["ok"], out)
                self.assertTrue(out.get("error"))
                self.assertNotIn("ttl_days", out)

    def test_permanent_requires_explicit_flag_and_confirmation_token(self):
        out = self._build("0", "0", True)
        self.assertTrue(out["ok"])
        self.assertTrue(out["permanent"])
        self.assertEqual(out["confirm"], "subscribe.permanent")


class SubscriptionPageWiringTests(unittest.TestCase):
    def setUp(self):
        self.src = _read(PAGE)

    def test_defaults_are_30_days_and_20_syncs(self):
        self.assertIn("String(DEFAULT_SUBSCRIPTION_TTL_DAYS)", self.src)
        self.assertIn("String(DEFAULT_SUBSCRIPTION_MAX_SYNCS)", self.src)
        self.assertNotIn("useState('0')", self.src)

    def test_ui_no_longer_guides_to_permanent_with_zero(self):
        self.assertNotIn("0 = 永久", self.src)
        self.assertNotIn("0 = 不限", self.src)
        self.assertIn("buildSubscriptionLimits", self.src)
        self.assertIn("window.confirm", self.src)
        self.assertIn("confirm: limits.confirm", self.src)

    def test_zero_fallbacks_are_gone(self):
        self.assertNotIn("Number(ttlDays) || 0", self.src)
        self.assertNotIn("Number(maxSyncs) || 0", self.src)


if __name__ == "__main__":
    unittest.main()
