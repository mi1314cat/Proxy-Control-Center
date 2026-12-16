"""协议下拉（P1：项目清单 + 内核 schema 的真实可用性）。

真机 v0.2.97：
  * Xray 下拉 9 项：项目清单 8 项 + 动作枚举里的 `socks`；
    `reality` / `socks5` 的 schema 探测为不可用，`socks5` 与 `socks` 语义重复；
  * Sing-box 11 项全可建；
  * Mihomo 11 正式 + 2 个旧别名（`vless-ws` / `tuicv5`），但默认选中的是别名
    `vless-ws`，不是正式协议 `vless`。

这里用**真实 manifest** 跑 `protocolChoices.ts` 的纯函数（不是手捏协议表）：
  * 同义写法归一：同一份清单有 `socks` 时 `socks5` 归一为 `socks`；
  * 不可用项保留在清单里但带 `supported=false`，页面 `disabled` 不是可选项；
  * 默认值跳过不可用项，并优先正式协议（Mihomo `vless-ws` → `vless`）；
  * 探测列表不再重复探测已被动作/schema 覆盖的协议（Xray 只探测 `reality`）。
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
MANIFESTS = os.path.join(ROOT, "manifests", "projects")
WEB = os.path.join(ROOT, "web", "src")
CHOICES = os.path.join(WEB, "lib", "protocolChoices.ts")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def _manifest(project: str) -> dict:
    with open(os.path.join(MANIFESTS, f"{project}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _inputs(project: str) -> dict:
    doc = _manifest(project)
    proj = doc["project"]
    action = next(a for a in doc["actions"] if a["id"] == "node.create.machine")
    return {
        "projectProtocols": proj["roles"]["server"]["protocols"],
        "actionValues": action["params"]["proto"]["values"],
        "actionDefault": action["params"]["proto"].get("default", ""),
    }


def run_ts(body: str, args: list) -> dict:
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const args = JSON.parse(process.argv[3] || '[]')\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-protochoices-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    try:
        proc = subprocess.run(
            [NODE, "--no-warnings", "--experimental-strip-types", path,
             CHOICES, json.dumps(args, ensure_ascii=False)],
            capture_output=True, text=True, timeout=120)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if proc.returncode != 0:
        err = (proc.stderr or "") + (proc.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((proc.stdout or "").strip().splitlines()[-1])


@unittest.skipUnless(NODE, "没有 node，跳过协议下拉真值测试")
class ProtocolChoiceTests(unittest.TestCase):
    def _build(self, project: str, support: dict | None = None) -> dict:
        inp = _inputs(project)
        return run_ts("""
          const [projectProtocols, actionValues, support] = args;
          const choices = m.buildProtocolChoices({
            projectProtocols, actionValues, support: support || undefined,
          });
          return {
            values: choices.map((c) => c.value),
            groups: m.groupProtocolChoices(choices).map((g) => ({
              group: g.group, values: g.items.map((c) => c.value),
            })),
            supported: Object.fromEntries(choices.map((c) => [c.value,
              c.supported === undefined ? null : c.supported])),
          };
        """, [inp["projectProtocols"], inp["actionValues"], support])

    def test_xray_has_8_choices_and_socks5_is_normalized(self):
        out = self._build("xray", {"reality": {"supported": False},
                                   "socks": {"supported": True}})
        self.assertEqual(len(out["values"]), 8, out)
        self.assertIn("socks", out["values"])
        self.assertNotIn("socks5", out["values"], "socks5 与 socks 必须归一，不能重复")
        self.assertEqual(out["groups"], [{
            "group": "protocol",
            "values": ["vless", "vmess", "trojan", "shadowsocks", "hysteria2",
                       "reality", "socks", "http"],
        }], "Xray 8 项都在正式协议组")
        self.assertIs(out["supported"]["reality"], False)
        self.assertIs(out["supported"]["socks"], True)

    def test_singbox_has_11_formal_protocols(self):
        out = self._build("sing-box")
        self.assertEqual(len(out["values"]), 11, out)
        self.assertEqual(out["groups"][0]["group"], "protocol")
        self.assertEqual(len(out["groups"]), 1)

    def test_mihomo_keeps_11_formal_and_2_aliases(self):
        out = self._build("mihomo", {
            "vmess": {"supported": True}, "shadowsocks": {"supported": True},
            "snell": {"supported": True}, "mieru": {"supported": True},
            "sudoku": {"supported": True},
        })
        self.assertEqual(len(out["values"]), 13, out)
        by_group = {g["group"]: g["values"] for g in out["groups"]}
        self.assertEqual(len(by_group["protocol"]), 11)
        self.assertEqual(by_group["alias"], ["vless-ws", "tuicv5"])

    def test_default_skips_aliases_and_unavailable_protocols(self):
        inp = _inputs("mihomo")
        out = run_ts("""
          const [projectProtocols, actionValues, actionDefault] = args;
          const choices = m.buildProtocolChoices({ projectProtocols, actionValues });
          return { picked: m.pickDefaultProtocol(choices, actionDefault) };
        """, [inp["projectProtocols"], inp["actionValues"], inp["actionDefault"]])
        self.assertEqual(out["picked"], "vless",
                         "Mihomo 默认必须是正式 vless，不是旧别名 vless-ws")

        xinp = _inputs("xray")
        out = run_ts("""
          const [projectProtocols, actionValues] = args;
          const choices = m.buildProtocolChoices({
            projectProtocols, actionValues,
            support: { reality: { supported: false } },
          });
          return { picked: m.pickDefaultProtocol(choices, "reality") };
        """, [xinp["projectProtocols"], xinp["actionValues"]])
        self.assertEqual(out["picked"], "vless",
                         "不可用的 reality 不得作为默认值")

    def test_socks5_request_normalizes_to_socks(self):
        xinp = _inputs("xray")
        out = run_ts("""
          const [projectProtocols, actionValues] = args;
          const choices = m.buildProtocolChoices({
            projectProtocols, actionValues, explicit: "socks5",
          });
          return {
            values: choices.map((c) => c.value),
            picked: m.pickDefaultProtocol(choices, "socks5"),
          };
        """, [xinp["projectProtocols"], xinp["actionValues"]])
        self.assertNotIn("socks5", out["values"])
        self.assertEqual(out["picked"], "socks")

    def test_probe_lists_do_not_reprobe_known_protocols(self):
        xinp = _inputs("xray")
        m_inp = _inputs("mihomo")
        s_inp = _inputs("sing-box")
        out = run_ts("""
          const [xray, mihomo, singbox] = args;
          return {
            xray: m.protocolsToProbe(xray.projectProtocols, xray.actionValues),
            mihomo: m.protocolsToProbe(mihomo.projectProtocols, mihomo.actionValues),
            singbox: m.protocolsToProbe(singbox.projectProtocols, singbox.actionValues),
          };
        """, [xinp, m_inp, s_inp])
        self.assertEqual(out["xray"], ["reality"],
                         "socks5 已由可建的 socks 覆盖，不应再单独探测/标不可用")
        self.assertNotIn("vless", out["mihomo"],
                         "vless-ws 别名已覆盖正式 vless")
        self.assertEqual(out["singbox"],
                         ["vmess", "shadowtls", "naive", "snell", "reality"])


class ProtocolDropdownWiringTests(unittest.TestCase):
    def test_unavailable_options_are_disabled_not_selectable(self):
        for name, src in (("KernelWorkspace.tsx", _read("pages", "KernelWorkspace.tsx")),
                          ("NodeRun.tsx", _read("components", "NodeRun.tsx"))):
            with self.subTest(file=name):
                self.assertRegex(src, r"<option[^>]*value=\{c\.value\}[^>]*disabled=\{missing\}",
                                 "不可用协议必须是 disabled，不能还能选中")
                self.assertIn("内核 schema 未提供，暂不可建", src)

    def test_support_is_merged_into_choices_and_defaults(self):
        kw = _read("pages", "KernelWorkspace.tsx")
        nr = _read("components", "NodeRun.tsx")
        self.assertIn("support: nodeProtoSupport", kw)
        self.assertIn("pickDefaultProtocol", kw)
        self.assertIn("protocolsToProbe", kw)
        self.assertIn("support: customProtoSupport", nr)
        self.assertIn("pickDefaultProtocol", nr)
        self.assertIn("protocolsToProbe", nr)
        self.assertIn("c.supported === false", kw)
        self.assertIn("c.supported === false", nr)


if __name__ == "__main__":
    unittest.main()
