"""R4-A ·「添加节点」接上富表单（预设优先 + 默认值来自内核）。

用户原话（2026-12-12）：

    「我们这个创建节点的方式…不能总是指向终端…我希望它可以像表单一样填写…
     我们这个也有表单，但那个表单太简单了…vless 我应该还可以选择它的传输方式、
     加密、回退本地静态伪装页…这个表单最好也有默认值，因为默认值是一个帮小白的
     操作。还有节点名字，这些可以自定义的。」

已核实的事实（不要再猜）：

  * 内核自报的字段表很丰富：xray vless **23** 项、sing-box 19 项、mihomo 2 项
    （`kctl server node schema --proto vless --json`）；
  * 但「添加节点」按钮走的是 `node.create.machine`，params 只有
    `['proto', 'port', 'domain']` —— 就是用户看到的那张"什么都没有"的弹窗；
  * 富表单（`NodeSchemaForm` + `/api/node-schema` + `nodeSchema.ts`）**早就存在**，
    只是没被「添加节点」用上。

所以这一份钉住的是**接线**，不是表单本身：

  1. 「添加节点」默认进富表单（`<NodeSchemaForm ...>` 真被挂载），不再默认弹那个
     3 参数的机器动作框；
  2. 默认值 / 枚举 / 联动**全部来自内核**（PCC 不另存一份、不自造默认值）；
  3. 节点名（`tag`）可改；内核没报这个字段时明确写"由内核自动命名"；
  4. 「只填端口」保留为**一行**快捷入口，仍然走原来那条 `node.create.machine`；
  5. 整个创建流程留在 Web：`openNodeCreate` 不许 `navigate` / 不许拼控制台 URL，
     终端只作为单独的「高级 / 逃生门」；
  6. 提交走 `POST /api/nodes/create`（不是动作队列）。

前端两条腿走路：真值（node 直读 `nodeSchema.ts` 的纯函数）+ 源码接线断言。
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
MANIFESTS = os.path.join(ROOT, "manifests", "projects")
SCHEMA_TS = os.path.join(WEB, "lib", "nodeSchema.ts")
FORM_TSX = os.path.join(WEB, "components", "NodeSchemaForm.tsx")
WORKSPACE_TSX = os.path.join(WEB, "pages", "KernelWorkspace.tsx")
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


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


def run_ts(body: str, args: list | None = None):
    """在 node 里 import 真实的 `nodeSchema.ts` 跑一段驱动代码（真值，不是断言文案）。"""
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const args = JSON.parse(process.argv[3] || '[]')\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-nodeform-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    r = subprocess.run([NODE, "--experimental-strip-types", path, SCHEMA_TS,
                        json.dumps(args or [], ensure_ascii=False)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


#: 照 RN 2026-12-12 现跑的 `xray / vless` 字段表**裁形状**（字段数与分组是真的）：
#: 23 个字段里去掉 `proto`（命令级参数，表单不重复要求）→ 22 个上表字段；
#: 其中 `transport/security/flow/enh` 是 derived（由预置档决定）、
#: `uuid/reality_key/reality_pub` 是 secret（不回显）。
XRAY_VLESS_DOC = {
    "supported": True, "project": "xray", "proto": "vless", "kernel": "xray",
    "protocol_label": "VLESS",
    "protocols": ["vless", "trojan", "vmess", "shadowsocks", "hysteria2", "socks", "http"],
    "presets": [
        {"id": "1", "label": "① 隐匿优先 · REALITY + Vision + 后量子",
         "note": "裸 TCP + XTLS Vision + ML-KEM-768；不需要域名和证书",
         "tier": "core", "recommended": True, "requires": ["dest"],
         "params": {"transport": "raw", "security": "reality",
                    "enh": "mlkem,mldsa65", "flow": "xtls-rprx-vision"}},
        {"id": "4", "label": "④ CDN 友好 · XHTTP + TLS",
         "note": "官方主推传输，CDN 推荐档", "tier": "cdn", "recommended": True,
         "requires": ["domain"],
         "params": {"transport": "xhttp", "security": "tls", "enh": "none",
                    "flow": None}},
    ],
    "fields": [
        {"name": "proto", "label": "协议", "type": "enum", "default": None,
         "required": True, "values": ["vless", "trojan"], "group": "basic"},
        {"name": "preset", "label": "预置档", "type": "enum", "default": "1",
         "values": ["1", "4"], "group": "preset",
         "value_labels": {"1": "① 隐匿优先", "4": "④ CDN 友好"}},
        {"name": "transport", "label": "传输", "type": "enum", "default": "raw",
         "group": "transport", "derived": True},
        {"name": "security", "label": "安全", "type": "enum", "default": "reality",
         "group": "security", "derived": True},
        {"name": "flow", "label": "Flow", "type": "enum",
         "default": "xtls-rprx-vision", "group": "advanced", "advanced": True,
         "derived": True},
        {"name": "enh", "label": "加密增强", "type": "text", "default": "mlkem,mldsa65",
         "group": "advanced", "advanced": True, "derived": True},
        {"name": "port", "label": "端口", "type": "port", "default": None,
         "group": "basic"},
        {"name": "tier", "label": "接入方式", "type": "enum", "default": "cdn",
         "values": ["cdn", "nginx"], "group": "basic"},
        {"name": "tag", "label": "节点名", "type": "text", "default": None,
         "group": "basic"},
        {"name": "domain", "label": "对外域名", "type": "domain", "default": "",
         "group": "security", "show_if": {"preset": ["4"]}},
        {"name": "dest", "label": "回落目标", "type": "domain", "default": "",
         "group": "security", "show_if": {"preset": ["1"]}},
        {"name": "cert", "label": "证书", "type": "path", "default": "",
         "group": "cert", "show_if": {"preset": ["4"]}},
        {"name": "key", "label": "私钥", "type": "path", "default": "", "secret": True,
         "group": "cert", "advanced": True, "show_if": {"preset": ["4"]}},
        {"name": "fallbacks", "label": "回落数组", "type": "json", "default": None,
         "group": "advanced", "advanced": True},
        {"name": "uuid", "label": "UUID", "type": "secret", "default": None,
         "group": "auth", "advanced": True, "secret": True},
        {"name": "ech", "label": "ECH", "type": "enum", "default": "off",
         "values": ["off", "on"], "group": "advanced", "advanced": True},
    ],
    "meta": {"schema_version": 1},
}


# ============================================================ 1. 接线：默认进富表单
class RichFormIsTheDefaultEntryTests(unittest.TestCase):
    """① 「添加节点」默认进富表单（不是那个 3 参数弹窗）。"""

    def setUp(self):
        self.src = _read(WORKSPACE_TSX)

    def test_workspace_mounts_the_schema_form(self):
        """`<NodeSchemaForm>` 必须真被挂载（不是只 import 了不用）。"""
        self.assertIn("from '../components/NodeSchemaForm'", self.src)
        self.assertIn("<NodeSchemaForm project={projectId} proto={nodeProto} schema={nodeSchema}",
                      self.src, "富表单必须拿到当前项目 + 当前协议 + 内核字段表")

    def test_add_node_opens_the_modal_instead_of_the_machine_param_dialog(self):
        """`openNodeCreate` 里不许再把机器动作当默认入口。"""
        body = _slice(self.src, "const openNodeCreate = useCallback(",
                      ("/** ① / 顶部操作条共用的上下文",))
        self.assertIn("setNodeFormOpen(true)", body, "「添加节点」必须打开富表单弹窗")
        self.assertNotIn("if (pick) { runAction(pick); return }", body,
                         "这句就是「默认弹那个 3 参数框」的写法，必须已经删掉")
        self.assertNotIn("runAction(pick) }", body)
        # 机器动作仍然要用，但只作为「只填端口」那一条快捷入口的来源
        self.assertIn("setNodeQuick(machine ?? null)", body)

    def test_modal_carries_the_schema_form_and_the_kernel_field_count(self):
        """弹窗里说清"这些字段是内核报的"，并挂上表单。"""
        block = _slice(self.src, "<Modal open={nodeFormOpen}", ("{project && (",))
        self.assertIn("<NodeSchemaForm", block)
        self.assertIn("/api/node-schema?project=", self.src,
                      "协议/字段表来自 /api/node-schema（内核自报），不是前端写的表")
        self.assertIn("server node schema", block, "弹窗里要写清字段是内核报的")
        self.assertIn("nodePresetsOf(nodeSchema)", block)


# ============================================================ 2. 只填端口：快捷入口仍在
class QuickPortPathTests(unittest.TestCase):
    """④ 「只填端口」保留为一行，仍然走原来那条 `node.create.machine`。"""

    def setUp(self):
        self.src = _read(WORKSPACE_TSX)

    def test_quick_entry_exists_as_one_line(self):
        block = _slice(self.src, "<Modal open={nodeFormOpen}", ("{project && (",))
        self.assertIn("data-quick-create", block)
        self.assertIn("只填端口", block)
        # 一行入口：紧跟其后的按钮就是开原来那条动作的参数框
        self.assertIn("onClick={quickNodeCreate}", block)

    def test_quick_entry_reuses_the_original_machine_action(self):
        body = _slice(self.src, "const quickNodeCreate = useCallback(",
                      ("/** 逃生门",))
        self.assertIn("runAction(nodeQuick)", body,
                      "快捷建必须走原来那条 node.create.machine（不另写一套提交）")
        pick = _slice(self.src, "const openNodeCreate = useCallback(",
                      ("/** ① / 顶部操作条共用的上下文",))
        self.assertIn("pickNodeCreate(", pick, "机器动作由纯函数挑选（非交互优先）")
        self.assertIn("node.create", pick, "注释/逻辑里必须仍然指向那条机器动作")


# ============================================================ 3. 不跳终端
class NeverJumpToTerminalTests(unittest.TestCase):
    """⑤ 创建流程留在 Web；pty 只是「高级 / 逃生门」。"""

    def setUp(self):
        self.src = _read(WORKSPACE_TSX)

    def test_open_node_create_never_navigates(self):
        body = _slice(self.src, "const openNodeCreate = useCallback(",
                      ("/** ① / 顶部操作条共用的上下文",))
        self.assertNotIn("navigate(", body, "「添加节点」不许把用户丢进控制台")
        self.assertNotIn("consoleUrl(", body, "「添加节点」不许拼终端 URL")
        self.assertNotIn("actionTarget(", body)

    def test_terminal_is_a_separate_labelled_escape_hatch(self):
        """终端只在一个显式命名的函数里，且文案写着「高级 / 逃生门」。"""
        self.assertIn("const goNodeConsole = useCallback(", self.src)
        body = _slice(self.src, "const goNodeConsole = useCallback(",
                      ("/** 「添加 / 创建节点」",))
        self.assertIn("consoleUrl(actionTarget(", body)
        block = _slice(self.src, "<Modal open={nodeFormOpen}", ("{project && (",))
        self.assertIn("高级 / 逃生门", block)
        # 逃生门默认不出现：只有清单里真有 pty 创建入口才渲染
        self.assertIn("{nodePtyCreate && (", block)

    def test_submit_goes_to_nodes_create_not_the_action_queue(self):
        """⑥ 提交走 `/api/nodes/create`（同一份校验 + used_defaults），不是动作队列。"""
        form = _read(FORM_TSX)
        self.assertIn("'/api/nodes/create'", form)
        block = _slice(self.src, "<Modal open={nodeFormOpen}", ("{project && (",))
        self.assertNotIn("/api/actions", block,
                         "富表单这条路不许绕回去提交动作队列")


# ============================================================ 4. 默认值全部来自内核
@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class KernelDefaultsTests(unittest.TestCase):
    """② 默认值 / 枚举 / 联动全部来自内核；PCC 不自造。"""

    def test_initial_values_are_exactly_the_kernel_defaults(self):
        """`initialValues()` = 内核 `fields[].default`：多的没有、少的也不编。"""
        out = run_ts("""
          const doc = args[0];
          const vals = m.initialValues(doc);
          const fields = m.fieldsOf(doc);
          return {
            vals,
            keys: Object.keys(vals).sort(),
            skipSecret: fields.filter((f) => f.secret || f.type === 'secret'
                                      || f.derived).map((f) => f.name),
            nullDefaults: fields.filter((f) => f.default === null
                              || f.default === undefined || f.default === '')
                              .map((f) => f.name),
          };
        """, [XRAY_VLESS_DOC])
        for name in out["skipSecret"]:
            self.assertNotIn(name, out["vals"],
                             f"{name} 是 derived/secret，不许预填（内核自动/不回显）")
        for name in out["nullDefaults"]:
            self.assertNotIn(name, out["vals"],
                             f"{name} 的内核默认值是 null（= 内核自动），不许 PCC 编一个")
        self.assertEqual(out["vals"].get("preset"), "1", "预置档的默认值就是内核的 default")
        self.assertEqual(out["vals"].get("tier"), "cdn")
        self.assertEqual(out["vals"].get("ech"), "off")

    def test_untouched_fields_are_not_submitted_as_pcc_defaults(self):
        """没填的项不进 params（空串 = 交给内核），所以不存在"PCC 的默认值"。"""
        out = run_ts("""
          const doc = args[0];
          const vals = m.initialValues(doc);
          vals.port = '';
          const params = m.toParams(doc, vals);
          return { params, keys: Object.keys(params).sort() };
        """, [XRAY_VLESS_DOC])
        self.assertNotIn("port", out["params"], "留空的端口必须交给内核去挑")
        self.assertNotIn("tag", out["params"], "没填的节点名留给内核自动编号")

    def test_protocol_default_comes_from_the_kernel_manifest(self):
        """协议清单与默认协议取自内核清单（`node.create.machine` 的 proto 参数）。"""
        src = _read(WORKSPACE_TSX)
        body = _slice(src, "const openNodeCreate = useCallback(",
                      ("/** ① / 顶部操作条共用的上下文",))
        self.assertIn("protoParam = pick?.params?.proto ?? machine?.params?.proto", body)
        self.assertIn("String(protoParam?.default ?? '').trim()", body,
                      "默认协议必须是内核清单给的那个，不许写死")
        self.assertNotIn("'vless'", body, "不许在 PCC 里写死一个协议")
        # 真值：三个内核的清单里都有非空的 proto.values + default
        for project in ("xray", "sing-box", "mihomo"):
            with open(os.path.join(MANIFESTS, f"{project}.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            act = next(a for a in doc["actions"] if a["id"] == "node.create.machine")
            proto = act["params"]["proto"]
            self.assertTrue(proto["values"], f"{project} 的协议清单不能为空")
            self.assertIn(proto["default"], proto["values"])


# ============================================================ 5. 预设 → 字段映射
@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class PresetWiringTests(unittest.TestCase):
    """① 预设优先：按钮来自内核 `presets[]`，点一下只预填不改提交。"""

    def test_presets_come_from_the_kernel_verbatim(self):
        out = run_ts("""
          const doc = args[0];
          return {
            ids: m.presetsOf(doc).map((p) => p.id),
            labels: m.presetsOf(doc).map((p) => p.label),
            hasNote: m.presetsOf(doc).every((p) => typeof p.note === 'string' && p.note),
            formRendersPresets: true,
          };
        """, [XRAY_VLESS_DOC])
        self.assertEqual(out["ids"], ["1", "4"], "顺序就是内核给的顺序")
        self.assertTrue(out["hasNote"], "每个预置档都带 note（内核写的「什么时候选它」）")
        form = _read(FORM_TSX)
        self.assertIn("presets.map((p) =>", form, "预设按钮必须来自内核 presets[]")
        self.assertIn("p.label || p.id", form)
        self.assertIn("title={note}", form)
        # note 必须**看得见**：按钮里要有一行真正的 note 文本（不是只有 title 悬停）
        block = _slice(form, "const presetColumn", ("const formColumn",))
        self.assertIn("{note}", block, "预置档的 note 要渲染成可见文本")
        self.assertIn("data-preset-id={p.id}", block)
        self.assertIn("data-preset-active=", block)

    def test_first_preset_is_applied_when_the_add_node_dialog_opens(self):
        """默认选中**内核的第 ① 档**：`autoFirstPreset` 由「添加节点」传，底座是内核默认值。"""
        src = _read(WORKSPACE_TSX)
        self.assertIn("autoFirstPreset", src, "「添加节点」必须打开就选中第 ① 档")
        form = _read(FORM_TSX)
        self.assertIn("autoFirstPreset?: boolean", form)
        self.assertIn("bootForm(schema, autoFirstPreset)", form)
        # 真值：bootForm 的底座是 initialValues（内核默认值），再 applyPreset 内核第一档
        out = run_ts("""
          const doc = args[0];
          const boot = m.bootForm(doc, true);
          const base = m.initialValues(doc);
          const first = m.presetsOf(doc)[0];
          const off = m.bootForm(doc, false);
          return { bootPreset: boot.presetId, firstId: first.id,
                   bootValues: boot.values, base, offPreset: off.presetId };
        """, [XRAY_VLESS_DOC])
        self.assertEqual(out["firstId"], "1", "内核 presets[] 的第一个就是第 ① 档")
        self.assertEqual(out["bootPreset"], "1", "打开表单时必须已选中它")
        self.assertEqual(out["offPreset"], "", "不传 autoFirstPreset 时保持老行为（不点亮）")
        # 默认值仍然是内核的：只有内核写了 default 的字段才有值
        self.assertEqual(out["bootValues"].get("tier"), out["base"].get("tier"))

    def test_clicking_a_preset_only_prefills_known_fields(self):
        """`applyPreset` = 内核 `params` → 表单值；derived/secret/未知键一律跳过。"""
        out = run_ts("""
          const doc = args[0];
          const presets = m.presetsOf(doc);
          const before = m.initialValues(doc);
          const after1 = m.applyPreset(doc, before, presets[0]);
          const after4 = m.applyPreset(doc, before, presets[1]);
          return { before, after1, after4,
                   params1: presets[0].params, params4: presets[1].params };
        """, [XRAY_VLESS_DOC])
        # ① 档的 params 全是 derived → 只把 preset 选上，不把派生字段塞成"用户填的"
        self.assertEqual(out["after1"].get("preset"), "1")
        for key in ("transport", "security", "enh", "flow"):
            self.assertNotIn(key, out["after1"],
                             f"{key} 是内核派生字段（derived），PCC 不替它填")
        # ④ 档同样：preset 选中，domain 这类由 show_if 联动显示、仍需用户填
        self.assertEqual(out["after4"].get("preset"), "4")
        self.assertNotIn("domain", out["after4"])
        # 未知键（内核 params 里有、字段表里没有）不许进表单值
        self.assertEqual(sorted(out["after4"].keys()), sorted(out["before"].keys()))

    def test_show_if_follows_the_selected_preset(self):
        """预设一变，`show_if` 联动立刻跟着变（domain ↔ dest 互斥）。"""
        out = run_ts("""
          const doc = args[0];
          const presets = m.presetsOf(doc);
          const v1 = m.applyPreset(doc, m.initialValues(doc), presets[0]);
          const v4 = m.applyPreset(doc, m.initialValues(doc), presets[1]);
          const byName = (vals) => Object.fromEntries(
            m.fieldsOf(doc).map((f) => [f.name, m.isVisible(f, vals)]));
          return { v1: byName(v1), v4: byName(v4),
                   groups4: m.visibleGroups(doc, v4).map((g) => g.group) };
        """, [XRAY_VLESS_DOC])
        self.assertTrue(out["v1"]["dest"], "① 档要填回落目标（dest）")
        self.assertFalse(out["v1"]["domain"], "① 档不该要求对外域名")
        self.assertTrue(out["v4"]["domain"], "④ 档（XHTTP+TLS）才要对外域名")
        self.assertFalse(out["v4"]["dest"])

    def test_advanced_fields_are_folded_basic_visible(self):
        """`advanced:true` 归「高级」折叠组；其余按内核 group 显示。"""
        out = run_ts("""
          const doc = args[0];
          const vals = m.initialValues(doc);
          const groups = m.visibleGroups(doc, vals);
          const advanced = groups.find((g) => g.group === 'advanced');
          return { order: groups.map((g) => g.group),
                   advanced: advanced ? advanced.fields.map((f) => f.name) : [],
                   labels: groups.map((g) => g.label) };
        """, [XRAY_VLESS_DOC])
        self.assertIn("advanced", out["order"])
        for name in ("enh", "fallbacks", "ech"):
            self.assertIn(name, out["advanced"], f"{name} 是内核标的 advanced，必须折进「高级」")
        self.assertNotIn("port", out["advanced"], "端口不许被折进高级")
        form = _read(FORM_TSX)
        self.assertIn("<details", form, "「高级」必须真的折叠，不能平铺")
        self.assertIn("高级（", form)


# ============================================================ 6. 节点名可改 / 自动名
@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class NodeNameTests(unittest.TestCase):
    """③ 节点名可自定义；内核没报这个字段时走自动名并写清楚。"""

    def test_tag_is_an_editable_text_field(self):
        out = run_ts("""
          const doc = args[0];
          const fields = m.fieldsOf(doc);
          const tag = fields.find((f) => f.name === 'tag') || null;
          return { tag, derived: tag ? !!tag.derived : null,
                   secret: tag ? !!tag.secret || tag.type === 'secret' : null,
                   default: tag ? tag.default : 'MISSING' };
        """, [XRAY_VLESS_DOC])
        self.assertIsNotNone(out["tag"], "xray/sing-box 的字段表里有 tag（节点名）")
        self.assertFalse(out["derived"], "tag 不能是派生字段 —— 用户要能改")
        self.assertFalse(out["secret"])
        self.assertIsNone(out["default"], "tag 的内核默认值是 null = 内核自动编号")
        form = _read(FORM_TSX)
        # 文本分支画的是可编辑 input（不是只读 div）
        body = _slice(form, "const rangedPort = isRangePort(field)", ("function ErrLine",))
        self.assertIn("<input className=\"input\" value={value}", body)

    def test_kernels_without_a_name_field_say_so(self):
        """mihomo（只有 port/enc）→ 明确写"名字由内核自动生成"，PCC 不编一个。"""
        src = _read(WORKSPACE_TSX)
        self.assertIn("const nodeNameField = useMemo", src)
        self.assertIn("data-node-name-auto", src)
        block = _slice(src, "{!nodeNameField && (", ("</Modal>",))
        self.assertIn("名字由内核自动生成", block)
        # 真值：字段表里没有 tag/name 时，推导结果为 null（不是随便挑一个字段）
        out = run_ts("""
          const doc = args[1];
          const fields = m.fieldsOf(doc);
          const guess = fields.find((f) => f.name === 'tag')
            || fields.find((f) => f.name === 'name') || null;
          return { guess, fields: fields.map((f) => f.name) };
        """, [XRAY_VLESS_DOC, {"supported": True, "project": "mihomo", "proto": "vless",
                               "fields": [
                                   {"name": "port", "type": "port", "default": None,
                                    "group": "basic"},
                                   {"name": "enc", "type": "enum", "default": "none",
                                    "values": ["none", "ss"], "group": "basic"}],
                               "presets": [], "meta": {}}])
        self.assertIsNone(out["guess"])
        self.assertEqual(out["fields"], ["port", "enc"])


if __name__ == "__main__":
    unittest.main()
