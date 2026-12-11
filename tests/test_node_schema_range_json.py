"""R2-P · PCC 字段类型支持：`json` 类型 + `port` 区间（R2 契约 §4）。

这一条线是给内核 R2-2（mihomo `port: "a-b"`）和 R2-3（xray `fallbacks` 数组，
`type:"json"`）铺路的：内核自报新字段/新属性，PCC 必须**能渲染 + 能提前拦截**，
否则这两项在面板上根本填不进去。

锁死的口径（`handoff/design-2026-12-12/R2-CONTRACT.md` §4）：

  1. `port` **只有**字段带 `range:true` 时才接受字符串 `"a-b"`：
     `1024 <= a <= b <= 65535` 且 `b-a <= 200`；合法后**原样（字符串）提交**；
     不合法 → 文案含"区间"与两端数值；
  2. **没有 `range:true` 的 port 字段行为完全不变**：仍是 1-65535 的单个整数，
     传 `"30500-30510"` 仍然拒绝（老行为不许被这次改动放大）；
  3. `json` 类型允许 dict / list / 合法 JSON 字符串；字符串必须 `json.loads` 成功，
     否则报"必须是合法 JSON"；**合法后原样提交**（不在 PCC 里改写结构 ——
     `fallbacks` 的数组顺序就是优先级）；
  4. 未知 `type` 维持"按 text 画"，不新增报错；
  5. 前端：`json` → `<textarea>`（等宽、≥4 行、失焦/提交前校验）、
     `port + range:true` → 文本输入（不是 `type="number"`），
     且新增 hook 一律在早退之前无条件调用（React #310 那条红线）。

后端部分用 monkeypatch 打桩（不连真机、不碰宿主 kctl）；前端部分两条腿走路：
真值（node 直读 `nodeSchema.ts`）+ 源码扫描（`NodeSchemaForm.tsx` 的渲染与 hook 顺序）。
"""
from __future__ import annotations

import copy
import json
import os
import re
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


# ----------------------------------------------------------------- 造字段/文档
def port_field(**kw) -> dict:
    """`port` 字段（默认不带 range = 老行为）。"""
    field = {"name": "port", "label": "端口", "type": "port", "default": None,
             "group": "basic"}
    field.update(kw)
    return field


def json_field(**kw) -> dict:
    """`json` 字段（形状照 xray `fallbacks` 那条）。"""
    field = {"name": "fallbacks", "label": "回落 (fallbacks)", "type": "json",
             "default": None, "group": "advanced", "advanced": True,
             "required": False, "help": "按 name/alpn/path 分流的回落数组"}
    field.update(kw)
    return field


def doc_of(fields: list[dict], proto: str = "vless") -> dict:
    """`node_schema.get()` 返回形状的最小文档（`supported:true` + 字段表）。"""
    return {"supported": True, "project": "mihomo", "proto": proto,
            "kernel": "mihomo", "fields": fields, "presets": [], "meta": {}}


def _validate(fields: list[dict], params: dict, proto: str = "vless"):
    """→ (clean, errors)，并把错误文案并成一串方便断言。"""
    clean, errors = node_schema.validate(doc_of(fields, proto), params)
    text = "；".join(str(e.get("message") or "") for e in errors)
    return clean, errors, text


# ============================================================ port + range:true
class RangePortTests(unittest.TestCase):
    """§4.3-1/2：`range:true` 的 port 收 `a-b`，越界/倒置/超跨度/非数字全拒。"""

    def test_range_port_passes_and_keeps_the_string(self):
        """① 契约 §4.3-1：`"30500-30510"` 通过，且**原样字符串**提交。"""
        clean, errors, text = _validate(
            [port_field(range=True)], {"port": "30500-30510"})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["port"], "30500-30510")
        self.assertIsInstance(clean["port"], str,
                              "区间必须原样当字符串交给内核（不改写成列表/数字）")

    def test_range_port_accepts_spaces_and_boundaries(self):
        """边界值算准：`1024-1224`（跨度正好 200）通过；`1024-1225`（201）拒绝。"""
        clean, errors, text = _validate(
            [port_field(range=True)], {"port": " 1024 - 1224 "})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["port"], "1024-1224", "只去首尾空白，结构原样")
        _clean, errors, text = _validate(
            [port_field(range=True)], {"port": "1024-1225"})
        self.assertEqual([e["field"] for e in errors], ["port"])
        self.assertIn("区间", text)
        self.assertIn("1024", text)
        self.assertIn("1225", text)

    def test_range_port_accepts_a_single_port_too(self):
        """区间字段也吃单个端口（内核语义：`"30500"` 与 `"30500-30510"` 都合法）。"""
        clean, errors, text = _validate(
            [port_field(range=True)], {"port": "30500"})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["port"], 30500, "单端口仍规范成 int（老口径）")
        clean, errors, _text = _validate(
            [port_field(range=True)], {"port": 30500})
        self.assertEqual(errors, [])
        self.assertEqual(clean["port"], 30500)

    def test_range_port_reversed_is_rejected_with_both_numbers(self):
        """② `"30510-30500"` 倒置 → 拒绝，文案含"区间"与两端数值。"""
        _clean, errors, text = _validate(
            [port_field(range=True)], {"port": "30510-30500"})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["field"], "port")
        self.assertIn("区间", text)
        self.assertIn("30510", text)
        self.assertIn("30500", text)
        self.assertIn("倒置", text)

    def test_range_port_over_span_is_rejected(self):
        """② 跨度超限：`30500-30800`（300）与 `1024-65535`（64511）都拒。"""
        for value in ("30500-30800", "1024-65535"):
            _clean, errors, text = _validate(
                [port_field(range=True)], {"port": value})
            self.assertEqual(len(errors), 1, f"{value} 应该被拒：{text}")
            self.assertEqual(errors[0]["field"], "port")
            self.assertIn("区间", text)
            a, b = value.split("-")
            self.assertIn(a, text)
            self.assertIn(b, text)
            self.assertIn("跨度", text)

    def test_range_port_out_of_bounds_is_rejected(self):
        """`1024` 下界与 `65535` 上界都要卡住（两端数值都在文案里）。"""
        for value, nums in (("80-90", ("80", "90")),
                            ("65530-65600", ("65530", "65600"))):
            _clean, errors, text = _validate(
                [port_field(range=True)], {"port": value})
            self.assertEqual(len(errors), 1, f"{value} 应该被拒：{text}")
            self.assertIn("区间", text)
            for n in nums:
                self.assertIn(n, text)
            self.assertIn("越界", text)

    def test_range_port_garbage_is_rejected(self):
        """② `"abc"` 与各种写坏的区间 → 拒绝，且文案说清要 `a-b`。"""
        for value in ("abc", "30500-", "-30510", "30500-30510-30520", "30500~30510"):
            _clean, errors, text = _validate(
                [port_field(range=True)], {"port": value})
            self.assertEqual(len(errors), 1, f"{value} 应该被拒：{text}")
            self.assertEqual(errors[0]["field"], "port")
            self.assertIn("区间", text)
            self.assertIn("端口", text)

    def test_range_true_only_applies_to_port_type(self):
        """`range:true` 不是万能豁免：`int` 字段带 range 仍只收整数。"""
        _clean, errors, text = _validate(
            [{"name": "port", "label": "端口", "type": "int", "range": True}],
            {"port": "30500-30510"})
        self.assertEqual([e["field"] for e in errors], ["port"])
        self.assertIn("必须是整数", text)
        self.assertNotIn("区间", text, "非 port 类型不该被区间文案带偏")


# ==================================================== 老行为：没有 range 的 port
class PlainPortTests(unittest.TestCase):
    """§4.3-3：没有 `range` 的 port 字段行为**完全不变**（传区间仍然拒绝）。"""

    def test_plain_port_still_rejects_a_range(self):
        _clean, errors, text = _validate([port_field()], {"port": "30500-30510"})
        self.assertEqual(len(errors), 1, "没有 range:true 的 port 不许接受区间")
        self.assertEqual(errors[0]["field"], "port")
        self.assertIn("必须是整数", text)
        self.assertIn("30500-30510", text, "文案要把用户填的原值带回去")

    def test_plain_port_integer_rules_unchanged(self):
        """0 / 70000 / `"abc"` / 30001 的错误与规范化都跟以前一字不差。"""
        _clean, errors, _text = _validate([port_field()], {"port": 70000})
        self.assertIn("1-65535", errors[0]["message"])
        _clean, errors, _text = _validate([port_field()], {"port": "abc"})
        self.assertIn("必须是整数", errors[0]["message"])
        _clean, errors, _text = _validate([port_field()], {"port": 0})
        self.assertIn("1-65535", errors[0]["message"])
        clean, errors, _text = _validate([port_field()], {"port": "30001"})
        self.assertEqual(errors, [])
        self.assertEqual(clean["port"], 30001, "数字字符串仍规范化成 int")

    def test_range_false_is_same_as_no_range(self):
        _clean, errors, _text = _validate(
            [port_field(range=False)], {"port": "30500-30510"})
        self.assertEqual([e["field"] for e in errors], ["port"])
        self.assertIn("必须是整数", errors[0]["message"])


# ================================================================ json 类型
class JsonFieldTests(unittest.TestCase):
    """§4.3-4：dict / list / 合法 JSON 字符串通过；`"{bad"` 拒绝。"""

    def test_json_dict_passes_verbatim(self):
        value = {"dest": 80, "name": "example.com", "xver": 1}
        clean, errors, text = _validate([json_field()], {"fallbacks": value})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["fallbacks"], value)
        self.assertIsInstance(clean["fallbacks"], dict)

    def test_json_list_passes_and_keeps_order(self):
        """`fallbacks` 的数组顺序就是优先级 —— 通过后必须逐项、按原序。"""
        value = [{"dest": 80},
                 {"name": "example.com", "alpn": "h2", "path": "/vl",
                  "dest": "127.0.0.1:10001", "xver": 1}]
        clean, errors, text = _validate([json_field()], {"fallbacks": value})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["fallbacks"], value)
        self.assertEqual([f.get("dest") for f in clean["fallbacks"]],
                         [80, "127.0.0.1:10001"], "顺序不许被重排/去重")

    def test_json_string_that_parses_is_submitted_as_the_string(self):
        """合法 JSON 字符串：**原样提交字符串**，不在 PCC 里换成对象。"""
        text_in = '[{"dest": 80}, {"name": "example.com", "alpn": "h2"}]'
        clean, errors, text = _validate([json_field()], {"fallbacks": text_in})
        self.assertEqual(errors, [], text)
        self.assertEqual(clean["fallbacks"], text_in)
        self.assertIsInstance(clean["fallbacks"], str)

    def test_json_bad_string_is_rejected(self):
        clean, errors, text = _validate([json_field()], {"fallbacks": "{bad"})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["field"], "fallbacks")
        self.assertIn("必须是合法 JSON", text)
        self.assertNotIn("fallbacks", clean, "非法 JSON 不许混进提交")

    def test_json_rejects_non_json_types(self):
        """bool / int 既不是对象数组也不是字符串：如实拒绝（不猜用户想要什么）。"""
        for value in (True, 30500):
            _clean, errors, text = _validate([json_field()], {"fallbacks": value})
            self.assertEqual(len(errors), 1, f"{value!r} 应该被拒：{text}")
            self.assertIn("必须是合法 JSON", text)

    def test_empty_json_is_left_to_the_kernel(self):
        """`[]` / 空串 = 没填（老口径：交给内核默认值，不算填了）。"""
        clean, errors, _text = _validate([json_field()], {"fallbacks": []})
        self.assertEqual(errors, [])
        self.assertEqual(clean, {}, "空数组等于没给")
        clean, errors, _text = _validate([json_field()], {"fallbacks": ""})
        self.assertEqual(errors, [])
        self.assertEqual(clean, {})

    def test_unknown_type_still_renders_as_text(self):
        """未知 `type` 维持"按 text 画"，不新增报错（契约 §4.1 第三行）。"""
        fields = [{"name": "extra", "label": "附加", "type": "yamlish"}]
        clean, errors, _text = _validate(fields, {"extra": "a: 1"})
        self.assertEqual(errors, [])
        self.assertEqual(clean["extra"], "a: 1")
        # 未知类型仍按 text 的"必须是字符串"拦（老行为，不是为 json 新加的错）
        _clean, errors, text = _validate(
            [{"name": "extra", "label": "附加", "type": "yamlish"}],
            {"extra": {"a": 1}})
        self.assertIn("必须是字符串", text)
        self.assertNotIn("JSON", text)


# ====================================================== create：argv 原样透传
class CreatePassthroughTests(unittest.TestCase):
    """PCC 是"透传 + 提前拦"，不是"翻译器"：到内核的 argv 必须逐字对得上。"""

    def setUp(self):
        self.calls = []
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project: {"commands": {
            "server.node.schema": {"supported": True},
            "server.node.create.params": {"supported": True},
        }}

        def fake(project, *args, **kw):
            self.calls.append((project, tuple(args), kw))
            if "schema" in args:
                return {"ok": True, "code": "OK", "message": "ok",
                        "data": {"kernel": "mihomo", "proto": "vless",
                                 "fields": [port_field(range=True), json_field()]}}
            return {"ok": True, "code": "OK", "message": "created",
                    "data": {"kernel": "mihomo", "node": "r2mh-hy201",
                             "protocol": "vless", "port": "20500-20502"}}

        kernelcli.call = fake

    def tearDown(self):
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()

    def test_range_and_json_are_forwarded_verbatim(self):
        doc = doc_of([port_field(range=True), json_field()])
        fallbacks = [{"dest": 80},
                     {"name": "example.com", "alpn": "h2", "path": "/vl",
                      "dest": "127.0.0.1:10001", "xver": 1}]
        res = node_schema.create(
            "mihomo", "vless",
            {"port": "20500-20502", "fallbacks": fallbacks}, schema=doc)
        self.assertEqual(len(self.calls), 1, "给了 schema 就不该再探一次")
        argv = self.calls[0][1]
        self.assertEqual(argv[:6], ("server", "node", "create", "--proto",
                                    "vless", "--params"))
        payload_text = argv[6]
        payload = json.loads(payload_text)
        self.assertEqual(payload["port"], "20500-20502")
        self.assertIn('"port": "20500-20502"', payload_text,
                      "区间必须是字符串，不能变成数字")
        self.assertEqual(payload["fallbacks"], fallbacks)
        self.assertEqual(res["submitted"], ["fallbacks", "port"])
        self.assertEqual(res["port"], "20500-20502", "回执照内核的话说")

    def test_bad_range_never_reaches_the_kernel(self):
        doc = doc_of([port_field(range=True), json_field()])
        with self.assertRaises(node_schema.ParamsError) as cm:
            node_schema.create("mihomo", "vless",
                               {"port": "30510-30500"}, schema=doc)
        self.assertEqual(cm.exception.errors[0]["field"], "port")
        self.assertIn("区间", cm.exception.errors[0]["message"])
        self.assertEqual(self.calls, [], "提前拦截就不该调内核")

    def test_bad_json_never_reaches_the_kernel(self):
        doc = doc_of([port_field(range=True), json_field()])
        with self.assertRaises(node_schema.ParamsError) as cm:
            node_schema.create("mihomo", "vless",
                               {"fallbacks": "{bad"}, schema=doc)
        self.assertEqual(cm.exception.errors[0]["field"], "fallbacks")
        self.assertIn("必须是合法 JSON", cm.exception.errors[0]["message"])
        self.assertEqual(self.calls, [])


# ============================================================ 前端：源码断言
def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _slice(src: str, start: str, ends: tuple[str, ...] = ()) -> str:
    """从 `start` 切到最近的 `ends`（都找不到就切到文件尾）。"""
    i = src.index(start)
    j = len(src)
    for end in ends:
        k = src.find(end, i + len(start))
        if k != -1:
            j = min(j, k)
    return src[i:j]


#: 这些 hook 的名字出现即算"组件里的一次 hook 调用"
_HOOK_RE = re.compile(
    r"\b(useState|useEffect|useMemo|useCallback|useRef|useReducer|useContext"
    r"|useLayoutEffect|useImperativeHandle|useTransition|useDeferredValue)\s*\(")

#: JSX 形态的早退（`return (` 后换行接 `<`，或 `return <`）。
#: 不能只写 `return (` —— `useEffect` 的清理函数 `return () => {…}` 会假阳性。
_EARLY_RETURN_RE = re.compile(r"^[ \t]*return[ \t]*(?:<|\([ \t]*\n[ \t]*<)", re.M)


class FrontendSourceTests(unittest.TestCase):
    """§4.3-5：`json` 画 textarea、range 的 port 不是数字框、hook 不在早退之后。"""

    def test_type_union_has_json_and_is_range_port_is_exported(self):
        src = _read(SCHEMA_TS)
        self.assertRegex(src, r"export\s+type\s+NodeFieldType[\s\S]{0,400}'json'",
                         "类型联合必须加 'json'")
        self.assertIn("export function isRangePort(", src)
        self.assertIn("f.type === 'port' && !!f.range", src,
                      "isRangePort = port 且内核写了 range:true")
        self.assertIn("range?: boolean", src, "字段形状要带上内核的新属性")

    def test_coerce_parses_json_and_returns_raw_on_failure(self):
        src = _read(SCHEMA_TS)
        self.assertIn("export function coerce(", src)
        self.assertIn("JSON.parse(text)", src)
        self.assertIn("{ value: raw, error:", src,
                      "解析失败必须**返回原串 + 错误**，不许悄悄丢掉字段")
        block = _slice(src, "export function coerce(", ("/** 轻量域名校验",))
        self.assertIn("isRangePort(f)", block, "range 的 port 要在 coerce 里走区间分支")

    def test_json_renders_as_a_monospace_textarea(self):
        src = _read(FORM_TSX)
        block = _slice(src, "if (field.type === 'json')", ("const rangedPort",))
        self.assertIn("<textarea", block)
        self.assertIn("font-mono", block, "json 要等宽字体（缩进才看得懂）")
        self.assertIn("onBlur=", block, "失焦要校验")
        self.assertIn("jsonFieldIssue(", block, "与提交前校验共用同一条文案")
        rows = re.search(r"rows=\{(\d+)\}", block)
        self.assertIsNotNone(rows, "textarea 必须写死行数")
        self.assertGreaterEqual(int(rows.group(1)), 4, "行数必须 >= 4")

    def test_range_port_is_a_text_input_not_a_number_input(self):
        src = _read(FORM_TSX)
        self.assertNotIn('type="number"', src,
                         "range 的 port 只要写成 type=number，浏览器就把 `-` 吞掉")
        self.assertIn("isRangePort(field)", src)
        self.assertIn("30500 或 30500-30510", src, "placeholder 必须是契约里那一句")
        # 非数字分支不许吃掉 `-`：只有 numeric 才过滤非数字
        self.assertIn(
            "numeric ? e.target.value.replace(/[^\\d]/g, '') : e.target.value", src)
        # 无 range 的 port 仍然是数字输入（老行为不变）
        self.assertRegex(
            src, r"const\s+numeric\s*=\s*\(field\.type === 'port' && !rangedPort\)"
                 r"\s*\|\|\s*field\.type === 'int'",
            "没有 range 的 port 必须仍然算 numeric")

    def test_hooks_are_called_before_any_early_return(self):
        """React #310 红线：早退之前必须把 hook 调完（两个函数都查）。"""
        src = _read(FORM_TSX)
        targets = {
            "NodeSchemaForm": _slice(src, "export function NodeSchemaForm(",
                                     ("function Row(",)),
            "Row": _slice(src, "function Row(", ("function ErrLine(",)),
        }
        for name, body in targets.items():
            first_return = _EARLY_RETURN_RE.search(body)
            limit = first_return.start() if first_return else len(body)
            late = [m.group(0) for m in _HOOK_RE.finditer(body) if m.start() > limit]
            self.assertEqual(late, [], f"{name} 里有 hook 落在早退之后：{late}")
            self.assertGreater(len(_HOOK_RE.findall(body)), 0,
                               f"{name} 里一个 hook 都没扫到，断言等于没写")

    def test_row_hooks_are_before_the_derived_early_return(self):
        """`Row` 的第一个早退是 `if (field.derived)`：新增 hook 必须在它上面。"""
        body = _slice(_read(FORM_TSX), "function Row(", ("function ErrLine(",))
        derived = body.index("if (field.derived)")
        hooks = [m.start() for m in _HOOK_RE.finditer(body)]
        self.assertGreater(len(hooks), 0)
        self.assertLess(max(hooks), derived, "json 的 useState 必须在 derived 早退之前")


# ============================================================== 前端：真值跑
def run_ts(body: str):
    """node 里 import `nodeSchema.ts` 并跑一段 IIFE（`m` = 模块命名空间）。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-nodeschema-rj-")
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


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class FrontendTruthTests(unittest.TestCase):
    """与后端同一套口径的真值（node 直读 `nodeSchema.ts`）。"""

    DOC = {
        "supported": True, "project": "mihomo", "proto": "vless",
        "fields": [
            {"name": "port", "label": "端口", "type": "port", "default": None,
             "range": True},
            {"name": "plain_port", "label": "老端口", "type": "port",
             "default": None},
            {"name": "fallbacks", "label": "回落", "type": "json",
             "default": None, "advanced": True},
        ],
        "presets": [],
    }

    def test_is_range_port_matches_the_kernel_flag(self):
        out = run_ts("""
          const doc = """ + json.dumps(self.DOC, ensure_ascii=False) + """;
          const byName = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          return {
            ranged: m.isRangePort(byName.port),
            plain: m.isRangePort(byName.plain_port),
            json: m.isRangePort(byName.fallbacks),
            nothing: m.isRangePort(undefined),
          };
        """)
        self.assertTrue(out["ranged"])
        self.assertFalse(out["plain"], "没有 range 的 port 不是区间字段")
        self.assertFalse(out["json"])
        self.assertFalse(out["nothing"])

    def test_coerce_json_and_range(self):
        out = run_ts("""
          const doc = """ + json.dumps(self.DOC, ensure_ascii=False) + """;
          const byName = Object.fromEntries(doc.fields.map((f) => [f.name, f]));
          const r1 = m.coerce(byName.fallbacks, '{"dest": 80}');
          const r2 = m.coerce(byName.fallbacks, '[1, 2]');
          const r3 = m.coerce(byName.fallbacks, '{bad');
          const r4 = m.coerce(byName.port, '30500-30510');
          const r5 = m.coerce(byName.port, '30500');
          const r6 = m.coerce(byName.plain_port, '30500');
          const r7 = m.coerce(byName.plain_port, '30500-30510');
          return {
            dictValue: r1.value, dictErr: r1.error,
            listValue: r2.value, listErr: r2.error,
            badValue: r3.value, badErr: r3.error,
            rangeValue: r4.value, rangeErr: r4.error,
            singleValue: r5.value,
            plainValue: r6.value,
            plainRangeValue: r7.value, plainRangeErr: r7.error,
          };
        """)
        self.assertEqual(out["dictValue"], {"dest": 80})
        self.assertEqual(out["dictErr"], "")
        self.assertEqual(out["listValue"], [1, 2])
        self.assertEqual(out["listErr"], "")
        # 失败 → 原串 + 错误（不是 null、不是丢字段）
        self.assertEqual(out["badValue"], "{bad")
        self.assertIn("必须是合法 JSON", out["badErr"])
        # 区间原样交给内核
        self.assertEqual(out["rangeValue"], "30500-30510")
        self.assertEqual(out["rangeErr"], "")
        self.assertEqual(out["singleValue"], 30500)
        self.assertEqual(out["plainValue"], 30500)
        # 没有 range 的 port：`30500-30510` 不是数字 → 仍是原串（后端会拒）
        self.assertEqual(out["plainRangeValue"], "30500-30510")
        self.assertEqual(out["plainRangeErr"], "")

    def test_local_validate_range_and_json(self):
        out = run_ts("""
          const doc = """ + json.dumps(self.DOC, ensure_ascii=False) + """;
          const ok = m.localValidate(doc, { port: '30500-30510', fallbacks: '[{"dest": 80}]' });
          const reversed = m.localValidate(doc, { port: '30510-30500' });
          const over = m.localValidate(doc, { port: '1024-65535' });
          const bad = m.localValidate(doc, { port: 'abc' });
          const json = m.localValidate(doc, { fallbacks: '{bad' });
          const plain = m.localValidate(doc, { plain_port: '30500-30510' });
          return {
            okFields: ok.map((i) => i.field),
            reversed: reversed.map((i) => i.message),
            over: over.map((i) => i.message),
            bad: bad.map((i) => i.message),
            json: json.map((i) => i.message),
            plain: plain.map((i) => i.message),
          };
        """)
        self.assertEqual(out["okFields"], [], f"合法区间不该被拦：{out}")
        for key in ("reversed", "over", "bad"):
            self.assertEqual(len(out[key]), 1, key)
            self.assertIn("区间", out[key][0], key)
        self.assertIn("30510", out["reversed"][0])
        self.assertIn("30500", out["reversed"][0])
        self.assertIn("1024", out["over"][0])
        self.assertIn("65535", out["over"][0])
        self.assertIn("必须是合法 JSON", out["json"][0])
        # 老行为：没有 range 的 port 传区间仍然被拦
        self.assertEqual(len(out["plain"]), 1)
        self.assertIn("1-65535", out["plain"][0])

    def test_to_params_keeps_range_string_and_json_structure(self):
        out = run_ts("""
          const doc = """ + json.dumps(self.DOC, ensure_ascii=False) + """;
          const params = m.toParams(doc, {
            port: '30500-30510',
            fallbacks: '[{"dest": 80}, {"name": "example.com", "alpn": "h2"}]',
          });
          return {
            port: params.port,
            portType: typeof params.port,
            fallbacks: params.fallbacks,
            isArray: Array.isArray(params.fallbacks),
          };
        """)
        self.assertEqual(out["port"], "30500-30510")
        self.assertEqual(out["portType"], "string", "区间必须当字符串提交")
        self.assertEqual(out["fallbacks"],
                         [{"dest": 80}, {"name": "example.com", "alpn": "h2"}])
        self.assertTrue(out["isArray"], "json 字符串在提交时解析成结构（原顺序）")


if __name__ == "__main__":
    unittest.main()
