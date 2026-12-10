"""hysteria2 面板：服务端状态聚合 + catmihy2 幂等（跑内核仓库自带的自测）。

为什么用子进程跑 bash 自测，而不是在这里重写一遍断言
----------------------------------------------------
状态行是 `hy2-panel-b.sh` 里的 bash 逻辑（`hy2_server_state_text`），要验它就
必须用**假 systemctl** 把 `list-units` / `is-active` 的三种返回摆出来：

  * 有实例 active            → 运行中（旧代码查裸单元 `hysteria-server.service`
                                → 恒显"未运行"，这是真机报告的误报本身）
  * 实例全部 inactive        → 未运行
  * systemctl 查询失败        → 判不了
  * catmihy2 已存在          → 一个字节都不动（幂等）；写不了 → 只 warn 不阻断

那份自测脚本跟面板放在一起（`hysteria2-core/tests/test_panel_server_status.sh`），
这里只是把它挂进 PCC 的 unittest 门禁。内核仓库不在本机时跳过。
"""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def kernel_projects_dir() -> Path | None:
    cands = [
        os.environ.get("KERNEL_PROJECTS", ""),
        str(ROOT.parent / "kernel-projects"),
        str(ROOT.parent.parent / "kernel-projects"),
        str(ROOT.parent.parent.parent / "kernel-projects"),
        "/root/deepseek/kernel-projects",
    ]
    for cand in cands:
        if not cand:
            continue
        p = Path(cand)
        if (p / "hysteria2-core" / "hy2-panel-b.sh").is_file():
            return p
    return None


KP = kernel_projects_dir()
SELF_TEST = (KP / "hysteria2-core" / "tests" / "test_panel_server_status.sh") if KP else None


@unittest.skipUnless(KP, "本机没有 kernel-projects/hysteria2-core，跳过面板自测")
@unittest.skipUnless(os.geteuid() == 0, "hy2 面板自身要求 root，非 root 环境跳过")
class Hy2PanelSelfTest(unittest.TestCase):
    def test_panel_server_status_self_test_passes(self):
        self.assertIsNotNone(SELF_TEST)
        assert SELF_TEST is not None
        if not SELF_TEST.is_file():
            self.skipTest(f"内核仓库里没有自测脚本：{SELF_TEST}")
        res = subprocess.run(["bash", str(SELF_TEST)], capture_output=True,
                             text=True, timeout=180)
        out = (res.stdout or "") + (res.stderr or "")
        self.assertEqual(res.returncode, 0, out[-4000:])
        self.assertIn("FAIL=0", res.stdout or "", out[-4000:])
        # 三种状态各被真的断言过（不是"跑了个空脚本就绿"）
        for marker in ("有实例 active → 运行中", "全部 inactive → 未运行",
                       "查询失败 → 判不了", "已存在时 mtime 不变"):
            self.assertIn(marker, res.stdout or "", out[-4000:])


if __name__ == "__main__":
    unittest.main()
