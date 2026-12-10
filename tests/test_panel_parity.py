"""`scripts/check_panel_parity.py` 的回归测试：三种漂移各造一次。

为什么用**临时假仓库**而不是真内核：
  * 真内核面板文案天天改，测试不能跟着抖；
  * 三种漂移（missing_in_web / stale_action / terminal_only）互相独立，
    只有造假仓库才能把它们**一次一个**地摆出来，断言不会互相掩盖。

假仓库的形状和真仓库一致：`<pcc>/manifests/projects/<k>.json` +
`<kernels>/<dir>/{kctl.sh, <面板脚本>}`。脚本按 CLI 跑（子进程），
所以这里验的是**用户真正会跑的那条命令**，不是内部函数。

跑法：``python3 -m unittest tests.test_panel_parity -v``
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_panel_parity.py"

#: 与 scripts/check_panel_parity.py 的 DEFAULT_KERNELS 对齐。
KERNELS = {
    "xray": ("xray--core", "xray.json", "xray-panel.sh"),
    "mihomo": ("mihomo--core", "mihomo.json", "src/server.sh"),
    "sing-box": ("sing-box-core", "sing-box.json", "src/sing-box.sh"),
    "hysteria2": ("hysteria2-core", "hysteria2.json", "hy2-panel-b.sh"),
}

#: 干净基线：能力表里两条功能命令，manifest 各有动作，面板各有对应菜单项。
BASE_COMMANDS = {
    "version": {"supported": True, "since": 1},
    "status": {"supported": True, "since": 1},
    "capabilities": {"supported": True, "since": 1},
    "service.control": {"supported": True, "since": 1},
    "server.nodes": {"supported": True, "since": 1},
}

BASE_ACTIONS = [
    {
        "id": "service.start",
        "title": "启动服务",
        "exec": {"kind": "builtin", "name": "service.control", "args": {"op": "start"}},
    },
    {
        "id": "server.nodes",
        "title": "节点列表",
        "exec": {"kind": "builtin", "name": "server.nodes"},
    },
]

#: 面板菜单：两项都能被上面的 kctl 命令覆盖（"服务管理"→service.control，
#: "节点列表"→server.nodes）。`ui_menu` 是 xray / mihomo 的写法，这里统一用。
BASE_PANEL = """#!/usr/bin/env bash
show_menu() {
    ui_menu 1 "服务管理"
    ui_menu 2 "节点列表"
    ui_menu 0 "退出"
}
"""


def write_kctl(directory: Path, commands: dict) -> None:
    """造假 kctl：`capabilities --json` 只回一张能力表，别的子命令一律 UNSUPPORTED。"""
    payload = json.dumps({
        "ok": True, "code": "OK", "message": "ok",
        "data": {"schema": 1, "role": "server", "commands": commands},
        "meta": {"schema": 1, "project": "fixture"},
    }, ensure_ascii=False)
    script = (
        "#!/usr/bin/env bash\n"
        'case "${1:-}" in\n'
        "  capabilities)\n"
        "    cat <<'JSON'\n"
        f"{payload}\n"
        "JSON\n"
        "    exit 0 ;;\n"
        "esac\n"
        'printf \'%s\\n\' \'{"ok":false,"code":"UNSUPPORTED","message":"no",'
        '"data":null}\' >&2\n'
        "exit 3\n"
    )
    path = directory / "kctl.sh"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


def build_repo(base: Path, *, extra_command: str = "",
               extra_action: dict | None = None,
               extra_menu: str = "",
               caps_source: str = "run") -> tuple[Path, Path]:
    """造一份"四核都干净"的假工作区，再按参数注入一处漂移。"""
    pcc = base / "pcc"
    kernels = base / "kernels"
    (pcc / "manifests" / "projects").mkdir(parents=True)
    kernels.mkdir(parents=True)

    for name, (dirname, manifest, panel) in KERNELS.items():
        kdir = kernels / dirname
        kdir.mkdir(parents=True)
        panel_path = kdir / panel
        panel_path.parent.mkdir(parents=True, exist_ok=True)
        panel_path.write_text(BASE_PANEL + extra_menu, encoding="utf-8")

        commands = json.loads(json.dumps(BASE_COMMANDS))
        if extra_command:
            commands[extra_command] = {"supported": True, "since": 1}
        write_kctl(kdir, commands)

        actions = json.loads(json.dumps(BASE_ACTIONS))
        if extra_action:
            actions.append(extra_action)
        (pcc / "manifests" / "projects" / manifest).write_text(
            json.dumps({"manifest_version": 1, "project": name,
                        "actions": actions}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    if caps_source == "static":
        # kctl 跑不起来（沙箱/目标机没装），但源码里能静态解析出 commands 字典。
        for name, (dirname, *_rest) in KERNELS.items():
            kdir = kernels / dirname
            (kdir / "kctl.sh").write_text(
                "#!/usr/bin/env bash\n"
                "echo 'kctl: 本机未安装' >&2\n"
                "exit 7\n"
                'cmd_capabilities() {\n'
                '  python3 - <<\'PY\'\n'
                "cmds = {\n"
                '    "service.control": {"supported": True, "since": 1},\n'
                '    "server.nodes": {"supported": True, "since": 1},\n'
                "}\n"
                "PY\n"
                "}\n",
                encoding="utf-8",
            )
    return pcc, kernels


def run_check(pcc: Path, kernels: Path, *extra: str) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT),
         "--pcc-root", str(pcc),
         "--kernel-projects", str(kernels),
         *extra],
        capture_output=True, text=True, timeout=120,
        # 不联网：连代理变量都不给，脚本内部也只跑本地 kctl。
        env={k: v for k, v in os.environ.items()
             if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")},
    )
    return proc.returncode, proc.stdout, proc.stderr


class PanelParityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="panel-parity-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ---------------------------------------------------------------- 基线
    def test_clean_repo_exits_zero(self) -> None:
        pcc, kernels = build_repo(self.tmp)
        code, out, err = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 0, f"stdout={out}\nstderr={err}")
        doc = json.loads(out)
        self.assertFalse(doc["drift"])
        self.assertEqual(doc["totals"], {"missing": 0, "stale": 0, "terminal_only": 0})
        for k in doc["kernels"]:
            self.assertEqual(k["counts"]["missing"], 0, k)
            self.assertEqual(k["counts"]["stale"], 0, k)
            self.assertEqual(k["counts"]["terminal_only"], 0, k)
        # 默认也要写出一张表（panel-parity.md 在 PCC 根）
        md = (pcc / "panel-parity.md").read_text(encoding="utf-8")
        self.assertIn("面板一致性检查", md)
        self.assertIn("| 内核 |", md)

    # -------------------------------------------------------- 漂移 1：missing
    def test_missing_in_web(self) -> None:
        pcc, kernels = build_repo(self.tmp, extra_command="server.relay.apply")
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 1, out)
        doc = json.loads(out)
        missing = {m for k in doc["kernels"] for m in k["missing"]}
        self.assertIn("server.relay.apply", missing)
        self.assertEqual(doc["totals"]["missing"], 4)   # 四个假内核各多一条
        md = (pcc / "panel-parity.md").read_text(encoding="utf-8")
        self.assertIn("### missing_in_web", md)
        self.assertIn("server.relay.apply", md)

    # ---------------------------------------------------------- 漂移 2：stale
    def test_stale_action_from_kctl_argv(self) -> None:
        pcc, kernels = build_repo(self.tmp, extra_action={
            "id": "node.delete.machine",
            "title": "删除节点（机器）",
            "exec": {"kind": "argv", "program": "{_install_dir}/kctl.sh",
                     "args": ["server", "node", "remove", "--name", "demo"]},
        })
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 1, out)
        doc = json.loads(out)
        stale = {s for k in doc["kernels"] for s in k["stale"]}
        self.assertIn("server.node.remove", stale)
        md = (pcc / "panel-parity.md").read_text(encoding="utf-8")
        self.assertIn("### stale_action", md)
        self.assertIn("server.node.remove", md)

    def test_stale_action_from_requires_capability(self) -> None:
        pcc, kernels = build_repo(self.tmp, extra_action={
            "id": "server.node.remove",
            "title": "删除节点",
            "requires_capability": "server.node.remove",   # 能力表里没有这条
            "exec": {"kind": "builtin", "name": "node.delete.machine"},
        })
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 1, out)
        doc = json.loads(out)
        stale = {s for k in doc["kernels"] for s in k["stale"]}
        self.assertIn("server.node.remove", stale)

    def test_declared_capability_that_exists_is_not_stale(self) -> None:
        """门控声明命中了真实命令 → 不算漂移（别把正常门控当坏链）。"""
        pcc, kernels = build_repo(self.tmp, extra_action={
            "id": "server.nodes",
            "title": "节点列表",
            "requires_capability": "server.nodes",
            "exec": {"kind": "builtin", "name": "server.nodes"},
        })
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["totals"]["stale"], 0)

    # ----------------------------------------------------- 漂移 3：terminal only
    def test_terminal_only(self) -> None:
        pcc, kernels = build_repo(self.tmp, extra_menu='    ui_menu 9 "开机自启"\n')
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 1, out)
        doc = json.loads(out)
        only = {t for k in doc["kernels"] for t in k["terminal_only"]}
        self.assertIn("开机自启", only)
        self.assertEqual(doc["totals"]["terminal_only"], 4)
        md = (pcc / "panel-parity.md").read_text(encoding="utf-8")
        self.assertIn("### terminal_only", md)
        self.assertIn("开机自启", md)

    # -------------------------------------------------------------- 兜底路径
    def test_static_capabilities_fallback(self) -> None:
        """kctl 跑不起来时静态解析源码，仍然要能出结果（不装内核也能查）。"""
        pcc, kernels = build_repo(self.tmp, caps_source="static")
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        for k in doc["kernels"]:
            self.assertEqual(k["caps_source"], "static", k)
            self.assertFalse(k["counts"]["missing"], k)

    # ------------------------------------------------------------ 输出卫生
    def test_report_masks_paths_and_ips(self) -> None:
        pcc, kernels = build_repo(
            self.tmp,
            extra_menu='''
    ui_menu 8 "/root/secret/panel.sh 10.20.30.40 example.com"
''')
        code, out, _ = run_check(pcc, kernels, "--json")
        self.assertEqual(code, 1, out)
        md = (pcc / "panel-parity.md").read_text(encoding="utf-8")
        self.assertNotIn("/root/secret", md)
        self.assertNotIn("10.20.30.40", md)
        self.assertNotIn("example.com", md)
        self.assertIn("<path>", md)


if __name__ == "__main__":
    unittest.main()
