"""R6-A：`fallback_dest`（回落目标）与伪装页的联动 —— 「用伪装页」按钮。

用户原话："回落这个选择里面，它并没有与我们自己的那个回落伪装页面做一个联动…
至少要有一个按钮，让我点一下我们这个伪装服务。" 拍板是**两个都要**：
① 一个按钮点一下自动回退到伪装页；② 仍然可以自由手填。

本文件钉住五条（口径见 `docs/` 里 R6 的任务卡）：

  1. **填什么**：伪装页在跑 → 填**纯端口**（xray 的 `kctl.sh` 本机硬闸认
     `18080` = `127.0.0.1:18080`），旁边的小字是
     `127.0.0.1:<端口>（伪装页实际端口）`；用的是**实际监听端口**（`bound` 优先）；
  2. **不能填时必须说话**：伪装页没启动 / 读不到状态 / 端口不可用 → `blocked`
     带一句明确原因，按钮禁用（**不许**点了没反应、不许静默失败）；
  3. **档位互斥**：当前预置档带 ML-KEM 会话加密时，内核与 fallbacks 硬互斥
     （填了也不写进配置）→ 按钮禁用并说清，判据只读内核给的预置表；
  4. **不自动提交**：按钮只调 `onChange()` 填值（和手输同一个入口），
     提交的仍是普通表单值；
  5. **字段名不许猜**：解析用的是 `/api/landing/status` 真有的键
     （`running` / `bound` / `port` / `reason`），本文件对后端源码做一次断言。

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

from pcc import node_schema  # noqa: E402

WEB = os.path.join(ROOT, "web", "src")
SCHEMA_TS = os.path.join(WEB, "lib", "nodeSchema.ts")
FORM_TSX = os.path.join(WEB, "components", "NodeSchemaForm.tsx")
LANDING_PY = os.path.join(ROOT, "server", "pcc", "landing.py")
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
    tmp = tempfile.mkdtemp(prefix="pcc-fallback-landing-")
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


#: 从「添加节点」表单的角度看，伪装页状态就是下面四种之一（都来自真后端）。
RUNNING = {"running": True, "port": 18080, "bound": 18080,
           "bind": "127.0.0.1:18080"}
STOPPED = {"running": False, "port": 18080, "bound": 0,
           "reason": "静态服务未启动（POST /api/landing/start 或面板上点启动）"}


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class LandingFillTruthTests(unittest.TestCase):
    """`landingFallbackDest()`：填什么 / 什么时候不填，全在这一处。"""

    def test_running_fills_the_bound_port(self):
        out = run_ts("""
          return m.landingFallbackDest(""" + json.dumps(RUNNING) + """);
        """)
        self.assertEqual(out["value"], "18080",
                         "xray 收纯端口（等价 127.0.0.1:18080），别写成 URL")
        self.assertEqual(out["blocked"], "")
        self.assertEqual(out["note"], "127.0.0.1:18080（伪装页实际端口）")

    def test_bound_wins_over_configured_port(self):
        """回退到 18081 时，`port` 是**配置值**、`bound` 才是真听到的那个。"""
        out = run_ts("""
          return m.landingFallbackDest({ running: true, port: 18080, bound: 18081 });
        """)
        self.assertEqual(out["value"], "18081")
        self.assertIn("127.0.0.1:18081", out["note"])

    def test_port_only_status_still_works(self):
        out = run_ts("""
          return m.landingFallbackDest({ running: true, port: 18080 });
        """)
        self.assertEqual(out["value"], "18080")

    def test_stopped_is_blocked_with_a_reason(self):
        out = run_ts("""
          return m.landingFallbackDest(""" + json.dumps(STOPPED, ensure_ascii=False)
                     + """);
        """)
        self.assertEqual(out["value"], "", "没启动就一个值都不许填")
        self.assertIn("伪装页没启动", out["blocked"])
        self.assertIn("启动伪装页", out["blocked"], "要告诉用户下一步去哪点")
        self.assertIn("静态服务未启动", out["blocked"], "后端原因要带上，别吞掉")
        self.assertIn("手填", out["blocked"], "手填照旧这句话必须说")

    def test_read_error_is_blocked_and_mentions_the_error(self):
        out = run_ts("""
          return m.landingFallbackDest(undefined, '403 role_denied');
        """)
        self.assertEqual(out["value"], "")
        self.assertIn("403 role_denied", out["blocked"])
        self.assertIn("手填", out["blocked"])

    def test_unknown_status_is_blocked_not_silent(self):
        out = run_ts("""
          return m.landingFallbackDest(null);
        """)
        self.assertEqual(out["value"], "")
        self.assertIn("正在确认", out["blocked"])

    def test_unusable_ports_are_blocked(self):
        out = run_ts("""
          const bad = [
            { running: true, bound: 0 },
            { running: true, bound: 70000 },
            { running: true, bound: '17777x' },
            { running: true, bound: 18080.5 },
            {},
          ];
          return bad.map((s) => m.landingFallbackDest(s));
        """)
        for one in out:
            self.assertEqual(one["value"], "", "端口不可用就不许填")
            self.assertTrue(one["blocked"], "禁用必须带原因（禁止静默）")

    def test_preset_blocks_fallback_when_mlkem(self):
        """内核：VLESS 会话加密(ML-KEM) 与 fallbacks 硬互斥 → 填了也不生效。"""
        doc = {
            "supported": True, "proto": "vless", "fields": [], "presets": [
                {"id": "4", "label": "TLS 档", "params": {"enh": ""}},
                {"id": "8", "label": "后量子档", "params": {"enh": "mlkem"}},
                {"id": "9", "label": "多标记", "params": {"enh": "vision, MLKEM"}},
            ],
        }
        out = run_ts("""
          const doc = """ + json.dumps(doc, ensure_ascii=False) + """;
          return {
            plain: m.presetBlocksFallback(doc, '4'),
            mlkem: m.presetBlocksFallback(doc, '8'),
            combined: m.presetBlocksFallback(doc, '9'),
            unknown: m.presetBlocksFallback(doc, '404'),
            empty: m.presetBlocksFallback(doc, ''),
            noDoc: m.presetBlocksFallback(undefined, '8'),
          };
        """)
        self.assertFalse(out["plain"])
        self.assertTrue(out["mlkem"], "mlkem 档不许让用户以为回落生效了")
        self.assertTrue(out["combined"], "第 6 列是逗号分隔的多标记")
        self.assertFalse(out["unknown"])
        self.assertFalse(out["empty"])
        self.assertFalse(out["noDoc"])


class SubmitPathTests(unittest.TestCase):
    """按钮只是手填的快捷方式：值进的是同一个表单字段、同一条提交路径。

    ⚠ `show_if` 只能引用**非派生**字段：xray 的 security/transport 是 `derived`，
    PCC 前后端都不把派生字段放进联动求值，所以回落字段的可见性挂在 `preset` 上
    （内核 2026-12-14 从 `{"security":["tls"]}` 改成 `{"preset":[TLS 档]}` ——
    否则这个字段永远不显示，「用伪装页」按钮也就永远看不见）。
    """

    def _doc(self) -> dict:
        return {"supported": True, "project": "xray", "proto": "vless",
                "kernel": "xray", "presets": [],
                "fields": [
                    {"name": "preset", "type": "enum", "default": "4",
                     "values": ["1", "4"], "group": "preset"},
                    {"name": "fallback_dest", "label": "回落目标（单条 · 老字段）",
                     "type": "text", "default": "", "group": "security",
                     "advanced": True, "wired": True,
                     "show_if": {"preset": ["4"]},
                     "help": "只收本机端口"},
                ]}

    def test_pure_port_is_submitted_as_a_string(self):
        doc = self._doc()
        clean, errors = node_schema.validate(doc, {"fallback_dest": "18080"})
        self.assertEqual(errors, [])
        self.assertEqual(clean["fallback_dest"], "18080",
                         "内核收纯端口；PCC 不许改写成 127.0.0.1:18080")

    def test_value_is_dropped_when_the_tier_does_not_take_fallbacks(self):
        """非 TLS 档：字段按 show_if 丢弃（与表单"看不见"同一口径），不是报错。"""
        doc = self._doc()
        clean, errors = node_schema.validate(
            doc, {"preset": "1", "fallback_dest": "18080"})
        self.assertEqual(errors, [])
        self.assertNotIn("fallback_dest", clean)

    def test_field_is_visible_only_for_fallbacks_capable_presets(self):
        """字段看得见 = 按钮看得见；只在能带回落的档位出现（否则白占一格）。"""
        out = run_ts("""
          const doc = """ + json.dumps(self._doc(), ensure_ascii=False) + """;
          const ids = (v) => m.visibleGroups(doc, v)
            .flatMap((g) => g.fields.map((f) => f.name));
          return { tls: ids({ preset: '4' }), reality: ids({ preset: '1' }) };
        """)
        self.assertIn("fallback_dest", out["tls"], "TLS 档必须看得见回落目标")
        self.assertNotIn("fallback_dest", out["reality"],
                         "REALITY 档不该出现回落目标（内核用 target）")

    def test_filled_value_goes_through_to_params(self):
        out = run_ts("""
          const doc = """ + json.dumps(self._doc(), ensure_ascii=False) + """;
          return {
            empty: m.toParams(doc, { preset: '4' }),
            filled: m.toParams(doc, {
              preset: '4', fallback_dest: '18080' }),
            hidden: m.toParams(doc, {
              preset: '1', fallback_dest: '18080' }),
          };
        """)
        self.assertEqual(out["empty"], {"preset": "4"},
                         "没填 = 不提交（绝不写默认值）")
        self.assertEqual(out["filled"], {"preset": "4", "fallback_dest": "18080"},
                         "填了就照原样提交纯端口字符串")
        self.assertEqual(out["hidden"], {"preset": "1"},
                         "非 TLS 档不提交回落（与内核 show_if 一致）")


class LandingStatusFieldNamesTests(unittest.TestCase):
    """字段名不是猜的：`/api/landing/status` 的后端回执真有这几个键。"""

    def test_status_doc_exposes_running_port_bound(self):
        src = _read(LANDING_PY)
        for key in ('"running": running', '"port": port', '"bound": bound'):
            self.assertIn(key, src, f"landing.status() 必须给出 {key}（解析靠它）")
        self.assertIn('"reason"', src, "没启动时的原因也要给（按钮据此说明）")


class FormSourceTests(unittest.TestCase):
    """渲染层：按钮在 `fallback_dest` 旁边，禁用必带可见原因，点击只调 onChange。"""

    def _has(self, src: str, needle: str, why: str) -> None:
        # 用 assertTrue 而不是 assertIn：后者失败时会把 20KB 源码整段打进日志
        self.assertTrue(needle in src, f"{why}（缺：{needle}）")

    def test_checkbox_lives_next_to_fallback_dest(self):
        src = _read(FORM_TSX)
        self._has(src, "const LANDING_API = '/api/landing/status'",
                  "伪装页状态的取数口")
        self._has(src, "api.get<LandingStatusLite>(LANDING_API)",
                  "进页面读一次伪装页状态")
        self._has(src, "field.name === 'fallback_dest'", "只挂在回落目标这一格")
        self._has(src, "回源到本机伪装页", "勾选文案")
        self._has(src, "landingFallbackDest(landing?.status, landing?.error)",
                  "填什么由纯逻辑算（可被 node 真值测试覆盖）")
        self._has(src, "presetBlocksFallback(schema, presetNow)",
                  "档位互斥的判据也走同一份纯逻辑")
        self._has(src, "data-landing-checkbox={field.name}", "勾选控件")

    def test_disabled_reason_is_visible_not_only_a_tooltip(self):
        src = _read(FORM_TSX)
        self._has(src, "disabled={!canFill}", "不能填时勾选必须禁用")
        self._has(src, "data-landing-note={field.name}",
                  "原因必须渲染出来（只写在 title 里等于点了没反应）")
        self._has(src, "title={why ||", "悬停也再说一遍")

    def test_check_only_fills_the_value(self):
        src = _read(FORM_TSX)
        self._has(src, "onChange={(e) => { if (canFill) onChange(e.target.checked ? fill.value : '') }}",
                  "勾选只能填/清值：不许直接提交、不许静默合并")
        self._has(src, "data-landing-input={field.name}",
                  "输入框必须还在（手填完全照旧）")
        self._has(src, "fallbacks", "高级 JSON 回落数组仍然保留")
