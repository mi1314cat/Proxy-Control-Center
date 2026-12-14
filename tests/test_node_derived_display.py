"""R6-D：派生只读字段的**读数**必须跟着当前选中的预置档走（修"表单读数撒谎"）。

现象（RN 真机，Playwright 实测 2026-12-14）：「添加节点」默认预置 ①（raw + reality +
`mlkem,mldsa65`），点「④ CDN 友好 · XHTTP + TLS」之后「预置档」已经变成 4，但
「传输」仍显示 `raw`、「安全层」仍显示 `reality`、「加密增强」仍显示
`mlkem,mldsa65` —— 用户以为在建 REALITY 节点，内核实际按 ④（xhttp + tls）建。

根因：派生字段（`transport`/`security`/`enh`/`flow`，`derived:true`）在表单里按
**字段 `default`** 渲染，而那个 default 属于**内核默认预置 ①**。选中别的预置档时，
该显示的是该档 `presets[].params` 里的值。

锁死的口径（本文件用 node 直读 `web/src/lib/nodeSchema.ts` 跑真值）：

  1. 有选中预置档且该档带 `params[字段名]` → **显示它**（④ → xhttp / tls）；
  2. 该档没带这个键 → 退回字段 `default`（没有预置表的内核走这条，行为不变）；
  3. 都没有 → `（用内核默认）`；
  4. 空值 / 内核哨兵 `none` → `（无）`，**绝不**退回 default（那正是这次要修的谎）；
  5. **只改显示**：提交仍走 `toParams()`，派生字段一个都不提交，`applyPreset()`
     也不会把派生值写进表单值 —— 后端与内核的契约完全不动。

node < 22 时真值测试退化成源码断言，不空转。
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
sys.path.insert(0, os.path.join(ROOT, "server"))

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
    tmp = tempfile.mkdtemp(prefix="pcc-derived-display-")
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


#: 形状照真实的 `kctl server node schema --proto vless`（预设表第 6 列就是 enh）
DOC = {
    "supported": True, "project": "xray", "proto": "vless", "kernel": "xray",
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum",
         "values": ["1", "4", "10"], "default": "1", "group": "preset"},
        {"name": "transport", "label": "传输", "type": "enum",
         "values": ["raw", "tcp", "xhttp", "ws"], "default": "raw",
         "group": "transport", "derived": True},
        {"name": "security", "label": "安全层", "type": "enum",
         "values": ["none", "tls", "reality"], "default": "reality",
         "group": "security", "derived": True},
        {"name": "enh", "label": "加密增强（预置第 6 列）", "type": "text",
         "default": "mlkem,mldsa65", "group": "advanced",
         "advanced": True, "derived": True},
        {"name": "flow", "label": "Flow", "type": "enum",
         "values": ["xtls-rprx-vision"], "default": None, "group": "advanced",
         "advanced": True, "derived": True},
        # 不是派生字段：它本来就该可写、可改，不受这套显示逻辑影响
        {"name": "xhttp_mode", "label": "XHTTP 模式", "type": "enum",
         "values": ["stream-up", "packet-up", "stream-one", "auto"]},
    ],
    "presets": [
        {"id": "1", "label": "① 隐匿优先 · REALITY + Vision + 后量子",
         "params": {"transport": "raw", "security": "reality",
                    "enh": "mlkem,mldsa65", "flow": None}},
        {"id": "4", "label": "④ CDN 友好 · XHTTP + TLS",
         "params": {"transport": "xhttp", "security": "tls",
                    "enh": "none", "flow": None}},
        {"id": "10", "label": "⑩ VLESS TCP + TLS + Vision",
         "params": {"transport": "tcp", "security": "tls",
                    "enh": "vision", "flow": "xtls-rprx-vision"}},
    ],
    "meta": {"schema": 1},
}


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class DerivedDisplayTruthTests(unittest.TestCase):
    """`derivedDisplay()`：显示值按选中预置档走，空/哨兵显示 `（无）`。"""

    def test_preset_4_shows_its_own_values(self):
        """用户报的那一幕：选了 ④ 就必须显示 xhttp / tls，不再是 ① 的 raw / reality。"""
        out = run_ts("""
          const doc = """ + json.dumps(DOC, ensure_ascii=False) + """;
          const by = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const g = (n, pid) => m.derivedDisplay(by[n], doc, pid);
          return {
            transport: g('transport', '4'),
            security: g('security', '4'),
            enh: g('enh', '4'),
            flow: g('flow', '4'),
          };
        """)
        self.assertEqual(out["transport"], "xhttp")
        self.assertEqual(out["security"], "tls")
        self.assertEqual(out["enh"], "（无）", "④ 没有加密增强：哨兵 none 要读成『无』")
        self.assertEqual(out["flow"], "（无）")

    def test_preset_1_keeps_its_own_values(self):
        out = run_ts("""
          const doc = """ + json.dumps(DOC, ensure_ascii=False) + """;
          const by = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const g = (n, pid) => m.derivedDisplay(by[n], doc, pid);
          return {
            transport: g('transport', '1'),
            security: g('security', '1'),
            enh: g('enh', '1'),
            flow: g('flow', '1'),
          };
        """)
        self.assertEqual(out["transport"], "raw")
        self.assertEqual(out["security"], "reality")
        self.assertEqual(out["enh"], "mlkem,mldsa65",
                         "① 的增强标记必须原样显示")
        self.assertEqual(out["flow"], "（无）")

    def test_flow_and_enh_follow_the_preset_too(self):
        out = run_ts("""
          const doc = """ + json.dumps(DOC, ensure_ascii=False) + """;
          const by = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const g = (n, pid) => m.derivedDisplay(by[n], doc, pid);
          return {
            transport: g('transport', '10'),
            security: g('security', '10'),
            enh: g('enh', '10'),
            flow: g('flow', '10'),
          };
        """)
        self.assertEqual(out["transport"], "tcp")
        self.assertEqual(out["security"], "tls")
        self.assertEqual(out["enh"], "vision", "⑩ 的标记不是 ① 的 mlkem")
        self.assertEqual(out["flow"], "xtls-rprx-vision")

    def test_falls_back_to_field_default(self):
        """没有预置表（mihomo/hysteria2 那种）或选不中 → 与以前完全一样。"""
        out = run_ts("""
          const doc = """ + json.dumps(DOC, ensure_ascii=False) + """;
          const by = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const noPresets = { ...doc, presets: [] };
          const partial = { ...doc, presets: [
            { id: '4', params: { security: 'tls' } }] };
          return {
            unknownId: m.derivedDisplay(by.transport, doc, '404'),
            emptyId: m.derivedDisplay(by.transport, doc, ''),
            noPresets: m.derivedDisplay(by.enh, noPresets, '1'),
            missingKey: m.derivedDisplay(by.transport, partial, '4'),
            missingKey2: m.derivedDisplay(by.enh, partial, '4'),
            noDefault: m.derivedDisplay(
              { name: 'not_in_params', type: 'text', derived: true },
              doc, '4'),
            objectParam: m.derivedDisplay(
              by.transport, { ...doc, presets: [
                { id: '4', params: { transport: { net: 'ws' } } }] }, '4'),
            notDerived: m.isVisible(by.xhttp_mode, {}),
          };
        """)
        self.assertEqual(out["unknownId"], "raw", "选不中预置档时退回字段 default")
        self.assertEqual(out["emptyId"], "raw")
        self.assertEqual(out["noPresets"], "mlkem,mldsa65")
        self.assertEqual(out["missingKey"], "raw", "该档没带这个键就退回 default")
        self.assertEqual(out["missingKey2"], "mlkem,mldsa65")
        self.assertEqual(out["noDefault"], "（用内核默认）",
                         "预置没这个键、字段也没默认值时的兜底文案")
        self.assertEqual(out["objectParam"], "（用内核默认）",
                         "预置里塞对象时不许显示 [object Object]")
        self.assertTrue(out["notDerived"], "xhttp_mode 是可写字段，不受影响")

    def test_display_only_nothing_is_submitted(self):
        """只改显示：派生字段不进 params，applyPreset 也不改表单值。"""
        out = run_ts("""
          const doc = """ + json.dumps(DOC, ensure_ascii=False) + """;
          const p4 = doc.presets.find((p) => p.id === '4');
          const applied = m.applyPreset(doc, {}, p4);
          return {
            params: m.toParams(doc, { preset: '4', transport: 'raw' }),
            applied,
            initial: m.initialValues(doc),
          };
        """)
        self.assertEqual(out["params"], {"preset": "4"},
                         "派生字段一个都不提交（transport 填了也被 toParams 丢掉）")
        self.assertEqual(out["applied"], {"preset": "4"},
                         "applyPreset 只预填可写字段，不许把派生值塞进来")
        self.assertEqual(out["initial"], {"preset": "1"},
                         "初始值只有内核默认（派生字段留空给显示逻辑）")


class DerivedDisplaySourceTests(unittest.TestCase):
    """渲染层：派生字段的显示值由表单按当前预置档算好传下去，不许再直接读 default。"""

    def _has(self, src: str, needle: str, why: str) -> None:
        self.assertTrue(needle in src, f"{why}（缺：{needle}）")

    def test_form_derives_the_text_from_the_selected_preset(self):
        src = _read(FORM_TSX)
        self._has(src, "derivedDisplay(f, schema, pid)",
                  "显示值必须按选中预置档算")
        self._has(src, "(values.preset || activePreset || '').trim()",
                  "选中档取 values.preset（下拉与按钮都会改它）")
        self._has(src, "derived={derivedText}", "算好的显示值传给 Row")

    def test_row_uses_the_computed_text(self):
        src = _read(FORM_TSX)
        self._has(src, "const shown = derived?.[field.name] ?? toText(field.default)",
                  "Row 先用表单算好的值，拿不到才退回 default")
        self._has(src, "derived?: Record<string, string>", "Row 的 prop 形状")
        self.assertNotIn("const shown = toText(field.default)", src,
                         "旧写法（永远读内核默认预置的 default）不许留着")

    def test_helper_is_exported_and_documented(self):
        src = _read(SCHEMA_TS)
        self._has(src, "export function derivedDisplay", "纯函数导出（node 可直读）")
        self._has(src, "NO_VALUE_MARKERS", "内核哨兵 none 的处理集中在一处")
