"""R6-B：接入方式（`tier`）的枚举**显示标签** —— 值不变，只改看得见的文字。

用户口径（原话）："它这个接入方式就写0.0.0或者是127.0.0.1。这样我就能知道哪些是
直连的，哪些是过Nginx CDN的。"，而面板以前直接把内核的 `cdn` / `nginx` 显示出来。

**契约不变**（这是本轮最要紧的一条）：`values` 仍然是 `["cdn","nginx"]`，提交的
也仍然是 `cdn` / `nginx`；内核在字段上多给一个**可选**元数据 `value_labels`
（`{值: 标签}`，只在 enum 上生效，不填就与以前逐字节一致），PCC 照它显示。

本文件钉住四条：

  1. **透传**：`server/pcc/node_schema.py` 不编字段、不删键 —— 内核给的
     `value_labels` 原样出现在 `get()` 的 `fields[]` 里；没给就没有这个键；
  2. **显示逻辑**（node 直读 `web/src/lib/nodeSchema.ts` 跑真值）：
     有标签显示标签、缺标签/空标签/对不上的值**退回原值**，不报错不白屏；
  3. **提交仍是原值**：`toParams()` 交出去的是 `cdn` / `nginx`，**不是**标签文本；
     后端 `validate()` 收到标签文本必须**拒绝**（证明标签只是显示）；
  4. **渲染层用同一份逻辑**：`NodeSchemaForm.tsx` 的 `<option>` 走
     `enumOptionLabel()`、`value` 仍是原值。

node < 22 时真值测试退化成源码断言，不空转。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernelcli, node_schema  # noqa: E402

WEB = os.path.join(ROOT, "web", "src")
SCHEMA_TS = os.path.join(WEB, "lib", "nodeSchema.ts")
FORM_TSX = os.path.join(WEB, "components", "NodeSchemaForm.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")

#: 内核（xray）现在给的 tier 字段 —— 标签文本与 kctl.sh 的 `value_labels` 一致
TIER_FIELD = {
    "name": "tier", "label": "接入方式", "type": "enum", "default": "cdn",
    "required": False, "values": ["cdn", "nginx"], "group": "basic",
    "value_labels": {"cdn": "0.0.0.0（直连 / CDN 回源）",
                     "nginx": "127.0.0.1（经 nginx 转发）"},
    "help": "接入方式",
}

#: 内核返回的整份 data（形状照 `kctl server node schema --json`）
SCHEMA_DATA = {
    "kernel": "xray", "proto": "vless", "protocol_label": "VLESS",
    "protocols": ["vless", "trojan"],
    "presets": [{"id": "1", "label": "① 隐匿优先", "tier": "core",
                 "params": {"transport": "ws", "security": "reality",
                            "enh": "", "flow": None}}],
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum", "default": "1",
         "group": "preset", "values": ["1"],
         "value_labels": {"1": "① 隐匿优先"}},
        TIER_FIELD,
        # 没写标签的枚举：形状必须与以前一模一样（向后兼容的对照组）
        {"name": "security", "label": "安全层", "type": "enum", "default": "tls",
         "group": "security", "values": ["tls", "reality"], "derived": True},
        # 非 enum：标签在这里没有意义（内核侧只在 enum 上生效）
        {"name": "port", "label": "监听端口", "type": "port", "default": None,
         "group": "basic"},
    ],
    "meta": {"schema": 1},
}

CAPS_OK = {"commands": {"server.node.schema": {"supported": True}}}


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def run_ts(body: str):
    """node 里 import `nodeSchema.ts` 并跑一段 IIFE（`m` = 模块命名空间）。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-value-labels-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    r = subprocess.run([NODE, "--experimental-strip-types", path, SCHEMA_TS],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


def _doc(fields=None) -> dict:
    return {"supported": True, "project": "xray", "proto": "vless",
            "kernel": "xray", "presets": copy.deepcopy(SCHEMA_DATA["presets"]),
            "fields": copy.deepcopy(fields if fields is not None
                                    else SCHEMA_DATA["fields"]),
            "meta": copy.deepcopy(SCHEMA_DATA["meta"])}


# ------------------------------------------------------------------ 透传
class SchemaPassthroughTests(unittest.TestCase):
    """`value_labels` 是内核自报的字段元数据：PCC 只透传，不编也不删。"""

    def setUp(self):
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project: copy.deepcopy(CAPS_OK)
        kernelcli.call = lambda project, *args, **kw: {
            "ok": True, "code": "OK", "message": "ok",
            "data": copy.deepcopy(SCHEMA_DATA),
        }

    def tearDown(self):
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()

    def test_value_labels_passes_through_verbatim(self):
        doc = node_schema.get("xray", "vless")
        self.assertTrue(doc["supported"])
        by = {f["name"]: f for f in doc["fields"]}
        self.assertEqual(by["tier"]["value_labels"],
                         TIER_FIELD["value_labels"], "标签必须原样透传")
        self.assertEqual(by["tier"]["values"], ["cdn", "nginx"],
                         "枚举值一个字节都不许改（标签不是值）")
        self.assertEqual(by["tier"]["default"], "cdn")
        # 既有的消费方（预置档的 ①…）不许回归
        self.assertEqual(by["preset"]["value_labels"], {"1": "① 隐匿优先"})

    def test_fields_without_value_labels_gain_nothing(self):
        by = {f["name"]: f for f in node_schema.get("xray", "vless")["fields"]}
        self.assertNotIn("value_labels", by["security"],
                         "没写标签的枚举不许凭空多一个键（老内核=老形状）")
        self.assertNotIn("value_labels", by["port"], "非 enum 字段更没有这个键")

    def test_missing_value_labels_is_not_an_error(self):
        """老内核（完全没有这个键）也要能正常出字段表，不许 UNSUPPORTED。"""
        data = copy.deepcopy(SCHEMA_DATA)
        for f in data["fields"]:
            f.pop("value_labels", None)
        kernelcli.call = lambda project, *args, **kw: {
            "ok": True, "code": "OK", "message": "ok", "data": data,
        }
        doc = node_schema.get("xray", "vless")
        self.assertTrue(doc["supported"])
        self.assertNotIn("value_labels",
                         {k for f in doc["fields"] for k in f})


# ------------------------------------------------------------- 显示逻辑真值
@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class EnumLabelTruthTests(unittest.TestCase):
    """`enumOptionLabel()`：有标签用标签，缺/空/对不上**一律退回原值**。"""

    def test_kernel_labels_are_used(self):
        out = run_ts("""
          const f = """ + json.dumps(TIER_FIELD, ensure_ascii=False) + """;
          return {
            cdn: m.enumOptionLabel(f, 'cdn'),
            nginx: m.enumOptionLabel(f, 'nginx'),
          };
        """)
        self.assertIn("0.0.0.0", out["cdn"])
        self.assertIn("CDN", out["cdn"])
        self.assertIn("127.0.0.1", out["nginx"])
        self.assertIn("nginx", out["nginx"])

    def test_fallback_to_raw_value(self):
        out = run_ts("""
          const f = """ + json.dumps(TIER_FIELD, ensure_ascii=False) + """;
          return {
            noLabels: m.enumOptionLabel({ name: 'tier', values: ['cdn'] }, 'cdn'),
            unknown: m.enumOptionLabel(f, 'special'),
            emptyLabel: m.enumOptionLabel(
              { name: 'x', value_labels: { a: '   ' } }, 'a'),
            notString: m.enumOptionLabel(
              { name: 'x', value_labels: { a: 42 } }, 'a'),
            noField: m.enumOptionLabel(undefined, 'cdn'),
          };
        """)
        self.assertEqual(out["noLabels"], "cdn", "没标签就显示原值")
        self.assertEqual(out["unknown"], "special", "标签里没有的值显示原值")
        self.assertEqual(out["emptyLabel"], "a", "空标签不许显示成空白选项")
        self.assertEqual(out["notString"], "a", "标签不是字符串就当没有")
        self.assertEqual(out["noField"], "cdn")

    def test_submit_still_sends_the_raw_value(self):
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          return {
            cdn: m.toParams(doc, { tier: 'cdn' }).tier,
            nginx: m.toParams(doc, { tier: 'nginx' }).tier,
            labelAsValue: m.toParams(doc, {
              tier: '0.0.0.0（直连 / CDN 回源）' }).tier,
          };
        """)
        self.assertEqual(out["cdn"], "cdn")
        self.assertEqual(out["nginx"], "nginx", "提交的必须是原值，不是标签文本")
        self.assertEqual(out["labelAsValue"], "0.0.0.0（直连 / CDN 回源）",
                         "toParams 原样交出去（真正拦它的是内核/后端校验）")


class BackendStillValidatesRawValuesTests(unittest.TestCase):
    """后端枚举校验只看 `values`：标签文本**必须**被拒（否则就是两套口径）。"""

    def test_label_text_is_rejected_by_validate(self):
        doc = _doc()
        clean, errors = node_schema.validate(doc, {"tier": "cdn"})
        self.assertEqual(clean, {"tier": "cdn"})
        self.assertEqual(errors, [])

        clean, errors = node_schema.validate(
            doc, {"tier": "0.0.0.0（直连 / CDN 回源）"})
        self.assertEqual(errors[0]["field"], "tier")
        self.assertIn("cdn", errors[0]["message"])
        self.assertIn("nginx", errors[0]["message"])


# ------------------------------------------------------------- 渲染层源码
class FrontendSourceTests(unittest.TestCase):
    """`NodeSchemaForm.tsx` 只许显示标签，`value` 与提交路径不许跟着变。"""

    def test_enum_options_use_the_helper(self):
        src = _read(FORM_TSX)
        self.assertIn("enumOptionLabel(field, v)", src,
                      "enum 下拉的显示文字必须走同一份逻辑")
        self.assertIn("<option key={v} value={v}>", src,
                      "option 的 value 必须仍是内核原值")
        self.assertNotIn("labels[v] ?? v", src,
                         "标签逻辑不许在组件里再抄一份（会和 helper 漂移）")

    def test_type_documents_value_labels(self):
        src = _read(SCHEMA_TS)
        self.assertIn("value_labels?: Record<string, string>", src)
        self.assertIn("export function enumOptionLabel", src)
