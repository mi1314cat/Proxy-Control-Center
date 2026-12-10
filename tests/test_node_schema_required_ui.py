"""自定义建节点的**必填判定**（用户视角走查 P0-2，RN 2026-12-10）。

现象：只填了端口，「一键部署 → 自定义」的红字是

    缺少必填项：节点名（tag） —— 片段名/文件名。留空 = x-<协议><两位编号>-<安全>…
    缺少必填项：REALITY 伪装目标（dest） —— …

而内核 schema 里这两项 `required:false / required_if:null`、页面自己也写着
"留空 = 内核默认" —— 于是这张表**永远提交不了**。

根因：`isRequired = !!f.required || matches(values, f.required_if)`，而
`matches(values, undefined)` 返回 `true`（那是给 `show_if` 用的"空条件=满足"），
于是**所有没写 `required_if` 的字段都变成必填**。

锁死的口径（本文件用 node 直接 import `web/src/lib/nodeSchema.ts` 跑真值）：

  1. 没有 `required_if` 且 `required !== true` → **不必填**；
  2. 显式 `required: true` → 必填；
  3. `required_if` 命中 → 必填；不命中 → 不必填；
  4. `show_if` 的"空条件=显示"语义**不许**跟着变（没写 show_if 仍然显示）；
  5. 整张表只填端口时，`localValidate()` 不再报 tag/dest。

node < 22 时退化成源码断言，测试不空转。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
SCHEMA_TS = os.path.join(WEB, "lib", "nodeSchema.ts")
FORM_TSX = os.path.join(WEB, "components", "NodeSchemaForm.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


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
    tmp = tempfile.mkdtemp(prefix="pcc-nodeschema-")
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


#: 形状照内核契约：两项 `required:false`（walkthrough 里被判成必填的就是它们）
def _doc() -> dict:
    return {
        "supported": True, "project": "xray", "proto": "vless",
        "fields": [
            {"name": "proto", "type": "enum", "required": True,
             "values": ["vless", "trojan"]},
            {"name": "preset", "type": "enum", "values": ["1", "2"], "default": "1"},
            {"name": "port", "type": "port", "default": None},
            {"name": "tag", "label": "节点名", "type": "text",
             "required": False, "required_if": None,
             "default": None, "help": "片段名/文件名。留空 = 内核自动起名"},
            {"name": "dest", "label": "REALITY 伪装目标", "type": "domain",
             "required": False, "default": None,
             "show_if": {"security": ["reality"]},
             "help": "留空 = 内核默认"},
            {"name": "security", "type": "enum", "values": ["reality", "tls"],
             "default": "reality"},
            {"name": "domain", "type": "domain",
             "required_if": {"security": ["tls"]},
             "help": "证书域名"},
            {"name": "ech", "type": "bool", "default": False},
            {"name": "opt_in", "type": "text",
             "required_if": {"ech": ["on"]}, "help": "开了 ECH 才要"},
        ],
        "presets": [],
    }


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class IsRequiredTruthTests(unittest.TestCase):
    def test_fields_without_required_if_are_optional(self):
        """P0 的正题：`required:false` + 没有 `required_if` → 不必填。"""
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          const values = { preset: '1', port: '34001', security: 'reality' };
          const byName = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          return {
            tagEmpty: m.isRequired(byName.tag, {}),
            tagWithValues: m.isRequired(byName.tag, values),
            destEmpty: m.isRequired(byName.dest, {}),
            destWithValues: m.isRequired(byName.dest, values),
            echOptIn: m.isRequired(byName.opt_in, { ech: 'false' }),
            explicit: m.isRequired(byName.proto, {}),
          };
        """)
        self.assertFalse(out["tagEmpty"], "没写 required_if 的字段被判成必填 = 永远提交不了")
        self.assertFalse(out["tagWithValues"])
        self.assertFalse(out["destEmpty"])
        self.assertFalse(out["destWithValues"])
        self.assertFalse(out["echOptIn"], "required_if 没命中就不该拦")
        self.assertTrue(out["explicit"], "显式 required:true 必须仍然拦")

    def test_required_if_hit_blocks(self):
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          const byName = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          return {
            hit: m.isRequired(byName.domain, { security: 'tls' }),
            miss: m.isRequired(byName.domain, { security: 'reality' }),
            emptyCondition: m.isRequired({ name: 'x', required: false, required_if: {} }, {}),
            emptyAllowed: m.isRequired(
              { name: 'x', required: false, required_if: { a: [] } }, { a: '1' }),
            boolOn: m.isRequired(byName.opt_in, { ech: 'true' }),
          };
        """)
        self.assertTrue(out["hit"], "required_if 命中时必须拦")
        self.assertFalse(out["miss"])
        self.assertFalse(out["emptyCondition"])
        self.assertFalse(out["emptyAllowed"])
        self.assertTrue(out["boolOn"], "内核写 on/off、表单写 true/false 都要认")

    def test_show_if_semantics_untouched(self):
        """`show_if` 的"空条件=显示"不许跟着改（改了整张表会消失）。"""
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          const byName = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const groups = m.visibleGroups(doc, { security: 'reality' });
          return {
            noShowIf: m.isVisible(byName.tag, {}),
            withShowIfHit: m.isVisible(byName.dest, { security: 'reality' }),
            withShowIfMiss: m.isVisible(byName.dest, { security: 'tls' }),
            visibleNames: groups.flatMap((g) => g.fields.map((f) => f.name)),
          };
        """)
        self.assertTrue(out["noShowIf"])
        self.assertTrue(out["withShowIfHit"])
        self.assertFalse(out["withShowIfMiss"])
        self.assertIn("tag", out["visibleNames"])
        self.assertNotIn("proto", out["visibleNames"], "协议是命令级参数，不进表单")

    def test_only_port_filled_validates_clean(self):
        """P0 的验收口径：只填端口，`localValidate` 必须 0 条错误。"""
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          const values = { preset: '1', port: '34001', security: 'reality', ech: 'false' };
          const issues = m.localValidate(doc, values);
          const bad = m.localValidate(doc, { port: '0' });
          return {
            issues: issues.map((i) => i.field),
            messages: issues.map((i) => i.message),
            badFields: bad.map((i) => i.field),
          };
        """)
        self.assertEqual(out["issues"], [], f"只填端口不该被拦：{out['messages']}")
        self.assertIn("port", out["badFields"], "端口越界仍然要拦（别把校验一起关掉）")

    def test_missing_truly_required_field_is_still_blocked(self):
        """显式 required:true 的字段留空 → 仍然报"缺少必填项"。"""
        out = run_ts("""
          const doc = """ + json.dumps(_doc(), ensure_ascii=False) + """;
          doc.fields.find((f) => f.name === 'tag').required = true;
          const issues = m.localValidate(doc, { port: '34001', security: 'reality' });
          return { fields: issues.map((i) => i.field), text: issues[0]?.message || '' };
        """)
        self.assertEqual(out["fields"], ["tag"])
        self.assertIn("缺少必填项", out["text"])


class SourceGuardTests(unittest.TestCase):
    """源码断言：口径只在 `isRequired()` 一处，不许再退回 `matches()`。"""

    def test_required_does_not_reuse_show_if_matches(self):
        src = _read(SCHEMA_TS)
        self.assertIn("function hasRequiredIf", src)
        self.assertIn("if (!hasRequiredIf(f)) return false", src)
        self.assertNotIn("return !!f.required || matches(values, f.required_if)", src)

    def test_form_labels_only_use_is_required(self):
        """`NodeSchemaForm` 的星号也必须走同一条判定（否则红字和星号各说各话）。"""
        src = _read(FORM_TSX)
        self.assertIn("isRequired(field, values)", src)
