"""发布身份门禁：版本号只有一个发布版口径。

背景（v0.2.96 真机）：`BUILD_INFO` 的 pin 是 pcc-v0.2.96，但 `version.py`、
`install.sh` 和 `/api/health` 都报 0.2.0，侧栏也只显示 v0.2.0，导致「实际装的是
哪个发布版」无法判断。本测试钉住：

  * `server/pcc/version.py`、`install.sh` 的默认版本、`BUILD_INFO` 三者一致；
  * 默认 pin 就是 `pcc-v<version>`；
  * `build_info()` 同时给 version/codename/commit/release/pin；
  * `/api/health` 暴露 release/pin/commit，不再是只有 version；
  * Web 侧栏/设置读的就是 API 的同一份 version（并展示 release/pin）。

新增发布版时：同步改 version.py 的 VERSION 与 install.sh 的 PCC_VERSION/PCC_PIN_REF
默认值、BUILD_INFO（本测试会拦住漏改）。这是发布门禁，不是功能测试。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def _version() -> str:
    from pcc import version
    return version.VERSION


class ReleaseIdentityGateTests(unittest.TestCase):
    def test_version_single_source(self):
        from pcc import version
        v = version.VERSION
        self.assertRegex(v, r"^\d+\.\d+\.\d+$")
        self.assertEqual(version.build_info()["release"], f"pcc-v{v}")
        install = _read("install.sh")
        self.assertIn(f'PCC_VERSION="{v}"', install,
                      "install.sh 的 PCC_VERSION 必须跟随 version.py")
        self.assertIn(f'PCC_PIN_REF="${{PCC_PIN_REF:-pcc-v{v}}}"', install,
                      "install.sh 的默认发布 pin 必须是 pcc-v<version>")
        build = _read("BUILD_INFO")
        self.assertIn(f"version={v}", build, "仓库 BUILD_INFO 必须与 version.py 对齐")
        self.assertIn(f"pin=pcc-v{v}", build, "仓库 BUILD_INFO 必须带同一发布 pin")

    def test_build_info_has_release_and_pin(self):
        from pcc import version
        info = version.build_info()
        self.assertEqual(info["version"], version.VERSION)
        self.assertEqual(info["release"], f"pcc-v{version.VERSION}")
        self.assertEqual(info["pin"], f"pcc-v{version.VERSION}")
        self.assertIn("commit", info)
        self.assertIn("protocol_version", info)

    def test_health_and_me_expose_release_identity(self):
        auth = _read("server", "pcc", "api_auth.py")
        self.assertIn('"release": info.get("release") or ""', auth)
        self.assertIn('"pin": info.get("pin") or ""', auth)
        self.assertIn('"commit": info.get("commit") or ""', auth)
        # /api/me 的 version 走 build_info()，自然带 release/pin
        self.assertIn('"version": version.build_info()', auth)

    def test_web_shows_the_same_release_identity(self):
        layout = _read("web", "src", "components", "Layout.tsx")
        settings = _read("web", "src", "pages", "Settings.tsx")
        self.assertIn("me?.version.version", layout)
        self.assertIn("me.version.pin || me.version.release", layout)
        self.assertIn("info?.server.version.pin || info?.server.version.release", settings)
        self.assertIn("info?.server.version.commit || me?.version.commit", settings)


if __name__ == "__main__":
    unittest.main()
