"""`landing.autostart` 必须在服务启动时**真被兑现**。

2026-12-12 真机事故：面板上「自动拉起」是开的，但它只是存了个值，没人执行。
landing 是 pcc-server 的**子进程**，升级/重启 PCC 会把它带走，Argo 的回源端口
127.0.0.1:18080 立刻变成没人听 → 公网域名 502，而面板上的开关还写着"已开启"。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import landing  # noqa: E402
from pcc.prefs import set_setting  # noqa: E402


class LandingAutostartTests(unittest.TestCase):
    def setUp(self):
        import main as srv_main  # noqa: PLC0415
        from pcc.config import CONFIG
        from pcc.db import Database
        self.srv_main = srv_main
        self._old_data_dir = CONFIG.data_dir
        self.tmp = tempfile.mkdtemp(prefix="pcc-landing-autostart-")
        CONFIG.data_dir = self.tmp
        CONFIG.role = "server"
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.data_dir = self._old_data_dir
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _ctx(self):
        return type("Ctx", (), {"db": self.db})()

    def test_autostart_off_does_not_start(self):
        with mock.patch.object(landing, "start") as start:
            th = self.srv_main._maybe_autostart_landing(self._ctx())
            if th is not None:
                th.join(5)
        start.assert_not_called()

    def test_autostart_on_starts_landing(self):
        set_setting(self.db, landing.SETTING_AUTOSTART, "1")
        with mock.patch.object(landing, "start", return_value={"bind": "127.0.0.1:18080"}) as start:
            th = self.srv_main._maybe_autostart_landing(self._ctx())
            # 自动拉起是**后台线程**（等端口不许拖慢面板启动），所以要等它跑完再断言
            if th is not None:
                th.join(5)
        start.assert_called_once()

    def test_autostart_failure_does_not_block_boot(self):
        set_setting(self.db, landing.SETTING_AUTOSTART, "1")
        with mock.patch.object(landing, "start", side_effect=RuntimeError("port busy")):
            self.srv_main._maybe_autostart_landing(self._ctx())  # 不许抛


if __name__ == "__main__":
    unittest.main()
