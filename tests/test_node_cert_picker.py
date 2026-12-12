"""证书选择器（R4-B / P0-2）：`type=path` 的证书/私钥字段 → 选证书自动填路径 + 域名。

用户原话：「选择证书也是，像我的那个创建，它会自动去识别我那个里面的证书，
然后就不需要我手输域名。」（`handoff/design-2026-12-12/R4-REQUIREMENTS.md` §1.3 / §6 ③）

锁死的口径（本文件用 node 直接 import `web/src/lib/nodeSchema.ts` 跑真值）：

  1. 只接管 **`type=="path"` 且名字是证书/私钥** 的字段（`cert`/`key`/`cert_file`/
     `key_file`…）：`tr_path`（传输路径）、`fallback_path`（回落路径）、
     `reality_key`（secret）、sing-box 那个 `cert: enum` 都**不许**被当成证书选择器；
  2. 选中一张证书 → 填 `cert_file`+`key_file`（按 `.crt/.cer/.pem`、`.key/.pem`
     配对），并把 `domain`/`sni`/`server_name`（字段表里有哪个填哪个）填成证书域名；
  3. **配对不上不许瞎填**：私钥路径缺失或扩展名不像私钥 → 一个字段都不填 + 原因
     （绝不按文件名猜一个私钥路径）；通配符证书（`*.example.com`）与不像域名的 CN
     （RN 上真有一条 `domain: "Common"`）**不填域名**，只说明原因；
  4. 保留手输路径（文本框常在）；清单读不到 → 降级成原来的文本框 + 一句原因，不崩；
  5. **证书/私钥内容永不到前端**：前端只有路径与域名，页面源码与 `dist` 里不该出现
     任何 PEM 正文；后端 `certs` 路由的 SELECT 也只取五个字段；
  6. 已有能力（预设按钮 / 内核默认值 / advanced 折叠 / show_if / json / secret 不回显 /
     `used_defaults` 回执）**一个都不许弄丢**，`NodeSchemaForm` 的对外 props 不改。

node < 22 时退化成源码断言，测试不空转。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
SRC = os.path.join(WEB, "src")
SCHEMA_TS = os.path.join(SRC, "lib", "nodeSchema.ts")
FORM_TSX = os.path.join(SRC, "components", "NodeSchemaForm.tsx")
API_HOSTS = os.path.join(ROOT, "server", "pcc", "api_hosts.py")
DIST = os.path.join(WEB, "dist")
NODE = shutil.which("node")

#: node < 22 时 `--experimental-strip-types` 不认 .ts（照老测试的做法退化成源码断言）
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
    tmp = tempfile.mkdtemp(prefix="pcc-certpicker-")
    path = os.path.join(tmp, "driver.mjs")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(driver)
    r = subprocess.run([NODE, "--experimental-strip-types", path, SCHEMA_TS],
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


# ---------------------------------------------------------------- 真机形状的测试数据
#: xray：`cert`/`key` 是 `type:path`、group=cert（RN 上现读的字段表就长这样）
def xray_doc() -> dict:
    return {
        "supported": True, "project": "xray", "proto": "vless",
        "fields": [
            {"name": "proto", "type": "enum", "values": ["vless"], "required": True},
            {"name": "preset", "type": "enum", "values": ["1", "2"], "default": "1"},
            {"name": "port", "type": "port", "default": None},
            {"name": "tag", "type": "text", "group": "basic", "default": None},
            {"name": "domain", "label": "域名", "type": "domain", "group": "security"},
            {"name": "cert", "label": "真证书路径", "type": "path", "group": "cert",
             "help": "真证书路径（PEM）。必须与 key 成对给出"},
            {"name": "key", "label": "私钥路径", "type": "path", "group": "cert",
             "help": "与 cert 配对的私钥路径"},
            {"name": "fallback_path", "type": "path", "group": "security"},
            {"name": "reality_key", "type": "secret", "advanced": True},
            {"name": "fallbacks", "type": "json", "advanced": True, "default": []},
        ],
        "presets": [{"id": "1", "label": "REALITY+Vision", "params": {"preset": "1"}}],
    }


#: sing-box：`cert` 是 enum（自带/自签），真正的路径字段是 `cert_file`/`key_file`；
#: 域名两样都有（`domain` + `server_name`）
def singbox_doc() -> dict:
    return {
        "supported": True, "project": "sing-box", "proto": "vless",
        "fields": [
            {"name": "port", "type": "port"},
            {"name": "server_name", "type": "text", "group": "basic"},
            {"name": "access_mode", "type": "enum", "values": ["direct", "cdn"]},
            {"name": "cert", "type": "enum", "values": ["existing", "self"],
             "group": "security"},
            {"name": "domain", "label": "域名", "type": "domain", "group": "security"},
            {"name": "cert_file", "label": "证书路径", "type": "path", "group": "cert"},
            {"name": "key_file", "label": "私钥路径", "type": "path", "group": "cert"},
            {"name": "tr_path", "type": "path", "group": "transport"},
        ],
        "presets": [],
    }


#: RN 上 `GET /api/hosts/local/certs` 的**真实形状**（域名/路径照抄，见报告 §真机）
CERTS = {
    "moontv": {"domain": "moontv.example.com",
               "cert_path": "/etc/hysteria/cert-moontv.example.com.crt",
               "key_path": "/etc/hysteria/key-moontv.example.com.key",
               "expires_at": "Mar  7 11:42:14 2027 GMT",
               "source_dir": "/etc/hysteria"},
    # mihomo 伪装证书：RN 上 6 条都是 key_path=None（扫描时没有配对私钥）
    "no_key": {"domain": "www.apple.com",
               "cert_path": "/root/catmi/mihomo/conf/certs/cert-www.apple.com.crt",
               "key_path": None,
               "expires_at": "Dec  8 09:05:00 2036 GMT",
               "source_dir": "/root/catmi/mihomo/conf/certs"},
    "wildcard": {"domain": "*.example.com", "cert_path": "/root/certs/wild.pem",
                 "key_path": "/root/certs/wild.key",
                 "expires_at": "2027-01-01T00:00:00Z"},
    # RN 真的有这一条：default_server.crt 的 CN 是 "Common"（不是域名）
    "bogus_cn": {"domain": "Common", "cert_path": "/home/web/certs/default_server.crt",
                 "key_path": "/home/web/certs/default_server.key",
                 "expires_at": "Dec  3 12:40:17 2041 GMT"},
    "combined": {"domain": "bundle.example.com", "cert_path": "/root/certs/bundle.pem",
                 "key_path": "/root/certs/bundle.pem"},
}


def _section(src: str, start: str, end: str) -> str:
    i = src.find(start)
    assert i >= 0, f"源码里找不到起点：{start}"
    j = src.find(end, i + len(start))
    assert j > i, f"源码里找不到终点：{end}"
    return src[i:j]


# ============================================================== 1. 纯逻辑（真值）
@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class CertPickerLogicTests(unittest.TestCase):
    def test_pair_success_fills_cert_key_and_domain(self):
        """配对成功：xray 的 cert/key 与 sing-box 的 cert_file/key_file 都要填上。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          const sb = {json.dumps(singbox_doc(), ensure_ascii=False)};
          const cert = {json.dumps(CERTS["moontv"], ensure_ascii=False)};
          const a = m.applyCertSelection(xray, {{ preset: '1' }}, cert);
          const b = m.applyCertSelection(sb, {{}}, cert);
          return {{ a, b }};
        """)
        a, b = out["a"], out["b"]
        self.assertEqual(a["error"], "")
        self.assertEqual(a["values"]["cert"], CERTS["moontv"]["cert_path"])
        self.assertEqual(a["values"]["key"], CERTS["moontv"]["key_path"])
        self.assertEqual(a["values"]["domain"], "moontv.example.com")
        self.assertEqual(a["values"]["preset"], "1", "已有值不该被证书覆盖")
        self.assertEqual(set(a["filled"]), {"cert", "key", "domain"})

        self.assertEqual(b["error"], "")
        self.assertEqual(b["values"]["cert_file"], CERTS["moontv"]["cert_path"])
        self.assertEqual(b["values"]["key_file"], CERTS["moontv"]["key_path"])
        self.assertEqual(b["values"]["domain"], "moontv.example.com")
        self.assertNotIn("cert", b["filled"],
                         "sing-box 的 cert 是 enum（自带/自签），不是路径字段")
        self.assertNotIn("tr_path", b["filled"], "传输路径不是证书")

    def test_pair_failure_reports_instead_of_guessing(self):
        """配对失败要报错，且**不许**瞎填（不按文件名猜私钥、不半填）。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          const noKey = {json.dumps(CERTS["no_key"], ensure_ascii=False)};
          const badKey = {{ domain: 'a.example.com',
            cert_path: '/root/certs/a.pem', key_path: '/root/certs/README.txt' }};
          const badCert = {{ domain: 'a.example.com',
            cert_path: '/root/certs/README.txt', key_path: '/root/certs/a.key' }};
          return {{
            noKey: m.applyCertSelection(xray, {{}}, noKey),
            badKey: m.applyCertSelection(xray, {{}}, badKey),
            badCert: m.applyCertSelection(xray, {{}}, badCert),
            pairNoKey: m.pairCertKey(noKey),
          }};
        """)
        no_key = out["noKey"]
        self.assertTrue(no_key["error"], "没有私钥必须报错，不能静默当成成功")
        self.assertIn("私钥", no_key["error"])
        self.assertEqual(no_key["filled"], [], "配对失败时一个字段都不该被填")
        self.assertNotIn("cert", no_key["values"])
        self.assertNotIn("key", no_key["values"])
        self.assertNotIn("/root/catmi/mihomo", no_key["values"].get("key", ""))

        self.assertTrue(out["pairNoKey"]["ok"] is False)
        self.assertIn("扩展名不像私钥", out["badKey"]["error"])
        self.assertEqual(out["badKey"]["filled"], [])
        self.assertIn("扩展名不像证书文件", out["badCert"]["error"])
        self.assertEqual(out["badCert"]["filled"], [])

    def test_domain_autofill_covers_domain_sni(self):
        """「不用手输域名」：字段表里有 domain / sni 就填（都是真域名槽位）。"""
        out = run_ts(f"""
          const cert = {json.dumps(CERTS["moontv"], ensure_ascii=False)};
          const doc = {{ supported: true, project: 'x', proto: 'vless', fields: [
            {{ name: 'sni', type: 'text' }},
            {{ name: 'domain', type: 'domain' }},
            {{ name: 'cert_file', type: 'path' }},
            {{ name: 'key_file', type: 'path' }},
          ] }};
          const res = m.applyCertSelection(doc, {{ domain: 'old.example.net' }}, cert);
          return {{ res, issues: m.localValidate(doc, res.values) }};
        """)
        res = out["res"]
        for name in ("domain", "sni"):
            self.assertEqual(res["values"][name], "moontv.example.com",
                             f"{name} 应被证书域名覆盖（旧值 old.example.net 要换掉）")
        self.assertEqual(out["issues"], [], "自动填出来的值必须能过本地校验")
        self.assertIn("域名已按证书填成", res["note"])

    def test_server_name_is_only_a_fallback_domain_slot(self):
        """sing-box 的 `server_name` 是**节点名前缀**：有 domain/sni 时不许动它。

        只有字段表里压根没有 domain/sni 的内核，才把 `server_name` 当域名槽位。
        """
        out = run_ts(f"""
          const cert = {json.dumps(CERTS["moontv"], ensure_ascii=False)};
          const singbox = {json.dumps(singbox_doc(), ensure_ascii=False)};
          const onlyServerName = {{ supported: true, project: 'x', proto: 'vless',
            fields: [ {{ name: 'server_name', type: 'text' }},
                      {{ name: 'cert_file', type: 'path' }},
                      {{ name: 'key_file', type: 'path' }} ] }};
          return {{
            singbox: m.applyCertSelection(singbox, {{ server_name: 'pcc' }}, cert),
            fallback: m.applyCertSelection(onlyServerName, {{}}, cert),
          }};
        """)
        self.assertEqual(out["singbox"]["values"]["domain"], "moontv.example.com")
        self.assertEqual(out["singbox"]["values"]["server_name"], "pcc",
                         "sing-box 的节点名前缀不许被证书域名覆盖")
        self.assertNotIn("server_name", out["singbox"]["filled"])
        self.assertEqual(out["fallback"]["values"]["server_name"], "moontv.example.com",
                         "没有 domain/sni 的内核才拿 server_name 当域名槽位")

    def test_wildcard_and_bogus_cn_do_not_fill_domain(self):
        """通配符证书与不像域名的 CN：路径照填，域名**不替你猜**。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          const wild = {json.dumps(CERTS["wildcard"], ensure_ascii=False)};
          const cn = {json.dumps(CERTS["bogus_cn"], ensure_ascii=False)};
          return {{ wild: m.applyCertSelection(xray, {{}}, wild),
                    cn: m.applyCertSelection(xray, {{}}, cn) }};
        """)
        wild, cn = out["wild"], out["cn"]
        self.assertEqual(wild["values"]["cert"], CERTS["wildcard"]["cert_path"])
        self.assertNotIn("domain", wild["values"], "通配符不许直接当 SNI 填")
        self.assertIn("通配符", wild["note"])
        self.assertIn("*.example.com", wild["note"])

        self.assertEqual(cn["values"]["cert"], CERTS["bogus_cn"]["cert_path"])
        self.assertNotIn("domain", cn["values"], "CN=Common 不是域名，不许填进去")
        self.assertIn("不像对外域名", cn["note"])
        self.assertIn("Common", cn["note"])

    def test_manual_path_still_works(self):
        """手输路径必须仍然可用（机器上可能有没被扫描到的证书）。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          const manual = {{
            cert: '/root/manual/example.com.crt',
            key: '/root/manual/example.com.key',
            domain: 'manual.example.com',
          }};
          return {{
            params: m.toParams(xray, manual),
            issues: m.localValidate(xray, manual),
            cleared: m.applyCertSelection(xray, manual, null),
          }};
        """)
        self.assertEqual(out["params"]["cert"], "/root/manual/example.com.crt")
        self.assertEqual(out["params"]["key"], "/root/manual/example.com.key")
        self.assertEqual(out["params"]["domain"], "manual.example.com")
        self.assertEqual(out["issues"], [], "手输的合法路径仍然要能提交")
        self.assertTrue(out["cleared"]["error"], "没选证书时要说明")
        self.assertEqual(out["cleared"]["values"],
                         {"cert": "/root/manual/example.com.crt",
                          "key": "/root/manual/example.com.key",
                          "domain": "manual.example.com"},
                         "没选证书（清空选择）不该动用户手输的值")
        self.assertEqual(out["cleared"]["filled"], [])

    def test_non_cert_path_fields_not_taken_over(self):
        """路径语义不是证书的字段（以及 secret/enum）不许被选择器接管。"""
        out = run_ts("""
          const role = (f) => m.certFieldRole(f);
          return {
            cert: role({ name: 'cert', type: 'path' }),
            key: role({ name: 'key', type: 'path' }),
            certFile: role({ name: 'cert_file', type: 'path' }),
            keyFile: role({ name: 'key_file', type: 'path' }),
            upper: role({ name: 'CERT_FILE', type: 'path' }),
            trPath: role({ name: 'tr_path', type: 'path' }),
            fallbackPath: role({ name: 'fallback_path', type: 'path' }),
            realityKey: role({ name: 'reality_key', type: 'secret' }),
            enumCert: role({ name: 'cert', type: 'enum' }),
            derivedCert: role({ name: 'cert', type: 'path', derived: true }),
            secretCertPath: role({ name: 'key', type: 'path', secret: true }),
            textKey: role({ name: 'key', type: 'text' }),
            empty: role(null),
          };
        """)
        self.assertEqual(out["cert"], "cert")
        self.assertEqual(out["key"], "key")
        self.assertEqual(out["certFile"], "cert")
        self.assertEqual(out["keyFile"], "key")
        self.assertEqual(out["upper"], "cert", "字段名大小写不同也该认出证书")
        for name in ("trPath", "fallbackPath", "realityKey", "enumCert",
                     "derivedCert", "textKey", "empty"):
            self.assertEqual(out[name], "", f"{name} 不该被证书选择器接管")
        # xray 的 `key` 是 `type=path, secret=true`：路径字段照旧接管，
        # 但页面上用密码框显示（不回显明文），内容仍然不进前端
        self.assertEqual(out["secretCertPath"], "key")

    def test_secret_key_path_is_filled_but_masked(self):
        """xray 的 `key` 被内核标成 secret：仍然自动填（成对给出），但页面不回显明文。"""
        doc = {"supported": True, "project": "xray", "proto": "vless", "fields": [
            {"name": "cert", "type": "path", "group": "cert"},
            {"name": "key", "type": "path", "group": "cert", "secret": True,
             "advanced": True},
            {"name": "domain", "type": "domain", "group": "security"},
            {"name": "reality_key", "type": "secret", "advanced": True},
        ]}
        out = run_ts(f"""
          const doc = {json.dumps(doc, ensure_ascii=False)};
          const cert = {json.dumps(CERTS["moontv"], ensure_ascii=False)};
          const res = m.applyCertSelection(doc, {{}}, cert);
          return {{ res, params: m.toParams(doc, res.values),
                    initial: m.initialValues(doc) }};
        """)
        res = out["res"]
        self.assertEqual(res["values"]["key"], CERTS["moontv"]["key_path"],
                         "私钥**路径**要跟着证书一起填（内核要求 cert/key 成对）")
        self.assertEqual(res["values"]["cert"], CERTS["moontv"]["cert_path"])
        self.assertEqual(out["params"]["key"], CERTS["moontv"]["key_path"],
                         "填好的私钥路径要能提交给内核")
        self.assertNotIn("reality_key", res["values"],
                         "真正的 secret（REALITY 私钥）不许被证书逻辑碰")
        self.assertNotIn("reality_key", out["initial"],
                         "secret 字段仍然不预填默认值")
        # 组件层：secret 的路径框用密码框（不回显明文路径）
        block = _section(_read(FORM_TSX), "const certRole = certFieldRole(field)",
                         "if (field.derived)")
        self.assertIn("type={field.secret ? 'password' : 'text'}", block)
        self.assertIn("data-cert-secret", block)

    def test_option_label_shows_domain_expiry_and_path_tail(self):
        """下拉一行 = 域名 + 到期 + 路径尾段（只给路径，不给内容）。"""
        out = run_ts(f"""
          return {{
            moontv: m.certOptionLabel({json.dumps(CERTS["moontv"], ensure_ascii=False)}),
            noKey: m.certOptionLabel({json.dumps(CERTS["no_key"], ensure_ascii=False)}),
          }};
        """)
        label = out["moontv"]
        self.assertIn("moontv.example.com", label)
        self.assertIn("2027-03-07", label)
        self.assertIn("cert-moontv.example.com.crt", label)
        self.assertNotIn("/etc/hysteria", label, "只给路径尾段，不铺一整条长路径")
        self.assertIn("无配对的私钥", out["noKey"], "缺私钥要在下拉里就看得出来")

    def test_format_expiry_variants(self):
        """`certs.expires_at` 是 openssl 原文（RN 上就是这样），也要能显示成日期。"""
        out = run_ts("""
          return {
            openssl1: m.formatCertExpiry('Dec  3 12:40:17 2041 GMT'),
            openssl2: m.formatCertExpiry('Mar  7 11:42:14 2027 GMT'),
            iso: m.formatCertExpiry('2027-03-07T00:00:00Z'),
            epoch: m.formatCertExpiry(1790000000),
            ms: m.formatCertExpiry(1790000000000),
            junk: m.formatCertExpiry('not-a-date'),
            empty: m.formatCertExpiry(''),
            nullv: m.formatCertExpiry(null),
          };
        """)
        self.assertEqual(out["openssl1"], "2041-12-03")
        self.assertEqual(out["openssl2"], "2027-03-07")
        self.assertEqual(out["iso"], "2027-03-07")
        self.assertRegex(out["epoch"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(out["epoch"], out["ms"])
        self.assertEqual(out["junk"], "", "认不出来就留空，不编一个日期")
        self.assertEqual(out["empty"], "")
        self.assertEqual(out["nullv"], "")

    def test_combined_pem_is_allowed_and_annotated(self):
        """证书与私钥是同一个 PEM 文件：允许，但要说明一句。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          return m.applyCertSelection(xray, {{}},
            {json.dumps(CERTS["combined"], ensure_ascii=False)});
        """)
        self.assertEqual(out["error"], "")
        self.assertEqual(out["values"]["cert"], "/root/certs/bundle.pem")
        self.assertEqual(out["values"]["key"], "/root/certs/bundle.pem")
        self.assertIn("同一个 PEM", out["note"])

    def test_doc_without_cert_fields_is_reported(self):
        """字段表里没有证书字段：要说明，不许假装填了。"""
        out = run_ts(f"""
          const doc = {{ supported: true, project: 'mihomo', proto: 'vless', fields: [
            {{ name: 'port', type: 'port' }}, {{ name: 'enc', type: 'text' }} ] }};
          return m.applyCertSelection(doc, {{}},
            {json.dumps(CERTS["moontv"], ensure_ascii=False)});
        """)
        self.assertIn("没有证书/私钥路径字段", out["error"])
        self.assertEqual(out["filled"], [])

    def test_component_brain_still_works(self):
        """回归：表单用的那套纯逻辑（预设/默认值/联动/json/secret）仍然照旧工作。"""
        out = run_ts(f"""
          const xray = {json.dumps(xray_doc(), ensure_ascii=False)};
          const base = m.initialValues(xray);
          const withPreset = m.applyPreset(xray, base,
            {{ id: '1', params: {{ preset: '1', domain: 'preset.example.com' }} }});
          const groups = m.visibleGroups(xray, withPreset)
            .map((g) => ({{ group: g.group, fields: g.fields.map((f) => f.name) }}));
          return {{
            base,
            withPreset,
            groups,
            jsonCoerce: m.coerce(xray.fields.find((f) => f.name === 'fallbacks'), '[1,2]'),
            secretDefault: 'reality_key' in base,
            secretParams: m.toParams(xray, {{ reality_key: 'SECRET-XYZ' }}),
            certValues: m.applyCertSelection(xray, withPreset,
              {json.dumps(CERTS["moontv"], ensure_ascii=False)}).values,
          }};
        """)
        # 默认值：内核给了就预填（preset=1），secret 一律留空（不回显）
        self.assertEqual(out["base"]["preset"], "1")
        self.assertFalse(out["secretDefault"], "secret 字段不许预填默认值")
        # 预设：点一下只预填、不提交（值进了表单，但没有悄悄变成别的东西）
        self.assertEqual(out["withPreset"]["domain"], "preset.example.com")
        self.assertEqual(out["withPreset"]["preset"], "1")
        # 分组：advanced 折叠与 show_if 联动都还在
        groups = {g["group"]: g["fields"] for g in out["groups"]}
        self.assertIn("advanced", groups)
        self.assertIn("reality_key", groups["advanced"])
        self.assertIn("cert", groups["cert"])
        # json 字段仍是解析后提交；secret 仍按"只提交用户填的"走
        self.assertEqual(out["jsonCoerce"]["value"], [1, 2])
        self.assertEqual(out["secretParams"]["reality_key"], "SECRET-XYZ")
        # 证书选择器不碰 secret，也不碰已有值（预设填好的值原样保留）
        self.assertNotIn("reality_key", out["certValues"])
        self.assertEqual(out["certValues"]["preset"], "1")
        self.assertEqual(out["certValues"]["cert"], CERTS["moontv"]["cert_path"])
        self.assertEqual(out["certValues"]["domain"], "moontv.example.com")


# ====================================================== 2. 降级 / 不泄漏 / 别弄丢
class FormSourceGuardTests(unittest.TestCase):
    """组件层的源码断言（.tsx 里有 JSX/React，node 直读不了，只能钉源码）。"""

    @classmethod
    def setUpClass(cls):
        cls.form = _read(FORM_TSX)
        cls.lib = _read(SCHEMA_TS)

    def test_unreadable_list_degrades_to_plain_textbox(self):
        """读不到证书清单 → 只留文本框 + 一句原因；空清单也给一句人话。"""
        block = _section(self.form, "const certRole = certFieldRole(field)",
                         "if (field.derived)")
        self.assertIn("data-cert-select", block, "证书字段要渲染选择器")
        self.assertIn("data-cert-path", block, "手输路径的文本框必须还在")
        self.assertIn("{!why && (", block, "读不到清单时选择器要整块隐藏")
        self.assertIn("读不到证书清单（", block, "降级时必须说清原因")
        self.assertIn("data-cert-degraded", block)
        self.assertIn("还没扫描到证书", block, "清单为空也要一句人话")
        # 文本框在选择器之外（无条件渲染）→ 清单坏了也照样能填/能建节点
        self.assertLess(block.index("{!why && ("), block.index("data-cert-path"))
        self.assertGreater(block.index("data-cert-path"),
                           block.index("</select>"),
                           "文本框不能藏在选择器的条件里")
        # 取数只在这一处，且失败只记原因（不抛、不崩）
        self.assertIn("const CERTS_API = '/api/hosts/local/certs'", self.form)
        self.assertIn("setCertError('')", self.form)
        self.assertIn(".catch((e) => {", self.form)

    def test_manual_input_option_kept(self):
        """选择器里要有「手动输入」这一项（机器上可能有没被扫描到的证书）。"""
        block = _section(self.form, "const certRole = certFieldRole(field)",
                         "if (field.derived)")
        self.assertIn("手动输入路径", block)
        self.assertIn('option value=""', block)
        # 手输的文本仍走原来的 onChange → 值进的是同一个字段
        self.assertIn("onChange={(e) => onChange(e.target.value)}", block)

    def test_no_cert_or_key_content_reaches_frontend(self):
        """证书/私钥**内容**永不到前端：只回路径与域名，源码与 dist 里没有 PEM 正文。"""
        for text, name in ((self.form, "NodeSchemaForm.tsx"), (self.lib, "nodeSchema.ts")):
            for marker in ("-----BEGIN", "BEGIN PRIVATE KEY", "BEGIN CERTIFICATE",
                           "BEGIN RSA PRIVATE KEY", "key_content", "cert_content",
                           "readFileSync", "readFile(", "fs.readFile"):
                self.assertNotIn(marker, text, f"{name} 里出现了 {marker}：前端不许碰证书内容")
        # 证书清单只取这些键（CertEntry 的后端投影）——没有内容字段
        entry = _section(self.lib, "export interface CertEntry", "}")
        for key in ("domain", "cert_path", "key_path", "expires_at", "source_dir"):
            self.assertIn(key, entry)
        for bad in ("content", "pem", "body", "private"):
            self.assertNotIn(f"{bad}:", entry, f"CertEntry 不该有 {bad} 字段")
        # 后端路由的 SELECT 也只取这五列
        api = re.sub(r'"\s*"', "", _read(API_HOSTS))
        self.assertIn("SELECT domain, cert_path, key_path, expires_at, source_dir "
                      "FROM certs", api)
        self.assertNotIn("FROM certs_content", api)
        # 构建产物里也不许残留 PEM 正文
        asset_dir = os.path.join(DIST, "assets")
        if os.path.isdir(asset_dir):
            for fn in os.listdir(asset_dir):
                if not fn.endswith(".js"):
                    continue
                blob = _read(os.path.join(asset_dir, fn))
                for marker in ("BEGIN PRIVATE KEY", "BEGIN CERTIFICATE"):
                    self.assertNotIn(marker, blob, f"dist/{fn} 里出现了 {marker}")

    def test_existing_capabilities_preserved(self):
        """R4-B 不许弄丢 A 线依赖的既有能力（逐条钉源码）。"""
        checks = {
            "预设按钮（presetsOf）": "presetsOf(schema)",
            "预设只预填（applyPreset）": "applyPreset(schema, prev, p)",
            "预设栏渲染（presetColumn）": "const presetColumn",
            "内核默认值注入（bootForm→initialValues）": "bootForm(schema, autoFirstPreset)",
            "advanced 折叠": "advanced.fields.length > 0",
            "show_if / 分组（visibleGroups）": "visibleGroups(schema, values)",
            "json → textarea": "field.type === 'json'",
            "json 失焦校验（jsonFieldIssue）": "jsonFieldIssue(field, e.target.value)",
            "secret 不回显（password 框）": 'type="password"',
            "used_defaults 回执": "(result.used_defaults ?? []).length > 0",
            "提交前本地校验（localValidate）": "localValidate(schema, values)",
            "证书选择器接在 Row 上": "cert={certPicker}",
            "选中后批量填值": "applyCertSelection(schema, values, entry)",
            "创建后挂 Argo 隧道开关": "attachArgo && argoUsable",
        }
        for what, needle in checks.items():
            self.assertIn(needle, self.form, f"弄丢了：{what}（找不到 {needle!r}）")
        # 内核默认值这一条口径只在 lib 的 initialValues 一处（表单不再自己拼默认值）
        self.assertIn("const base = initialValues(doc)", self.lib)
        # secret 字段的默认值不预填，只在 lib 一处口径
        self.assertIn("if (f.derived || f.secret || f.type === 'secret') continue", self.lib)
        # hook 顺序红线：Row 里的 hook 必须全部早于任何早退（曾导致生产白屏 React #310）
        row = _section(self.form, "function Row(", "function ErrLine")
        first_return = row.index("return (")
        self.assertLess(row.index("useState('')"), first_return)
        self.assertLess(row.index("useEffect("), first_return)

    def test_public_props_unchanged(self):
        """A 线要复用这张表单：原有 props 一个都没改，新加的 `autoFirstPreset` 是可选的。"""
        self.assertIn("export function NodeSchemaForm({ project, proto, schema, "
                      "onCreated, autoFirstPreset = false }: {", self.form)
        for prop in ("project: string", "proto: string", "schema: NodeSchemaDoc",
                     "onCreated?: (res: NodeCreateResult) => void",
                     "autoFirstPreset?: boolean"):
            self.assertIn(prop, self.form)
        self.assertIn("export interface NodeCreateResult", self.form)
        self.assertIn("export default NodeSchemaForm", self.form)
        # 「一键部署 → 自定义」不传这个属性 → 行为必须与改动前一致
        noderun = _read(os.path.join(SRC, "components", "NodeRun.tsx"))
        self.assertNotIn("autoFirstPreset", noderun,
                         "NodeRun（一键部署→自定义）不许被这次改动改变行为")


# ================================================ 3. 预置档：note 可见 + 默认高亮第一个
def preset_doc() -> dict:
    """带"什么时候选它"的 note 的字段表（形状照内核：`presets[].note`）。"""
    return {
        "supported": True, "project": "xray", "proto": "vless",
        "fields": [
            {"name": "preset", "type": "enum", "values": ["1", "2"], "default": "1",
             "group": "preset"},
            {"name": "transport", "type": "enum", "values": ["raw", "xhttp"],
             "default": "raw", "group": "transport"},
            {"name": "enh", "type": "text", "group": "advanced"},
            {"name": "tag", "label": "节点名", "type": "text", "default": "x-01",
             "group": "basic"},
            {"name": "reality_key", "type": "secret", "default": "SHOULD-NOT-APPEAR"},
            {"name": "cert", "type": "path", "group": "cert"},
            {"name": "key", "type": "path", "group": "cert"},
            {"name": "domain", "type": "domain", "group": "security"},
        ],
        "presets": [
            {"id": "1", "label": "① 隐匿优先 · REALITY + Vision",
             "note": "全套后量子, 不需要域名和证书, 抗 DPI 最强, 新装首选",
             "params": {"transport": "raw", "enh": "mlkem,mldsa65"}},
            {"id": "2", "label": "④ CDN 友好 · XHTTP + TLS",
             "note": "官方主推传输, 可以走 Cloudflare 橙云，需要一张证书",
             "params": {"transport": "xhttp", "enh": ""}},
        ],
    }


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class PresetVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.form = _read(FORM_TSX)

    def test_preset_note_is_visible_not_only_in_title(self):
        """note（"这个预置是干什么的"）必须**渲染出来**，不能只挂在 title 上。"""
        block = _section(self.form, "const presetColumn", "const formColumn")
        self.assertIn("{note && (", block, "note 要有一行可见文本，且为空时不留空行")
        self.assertIn("{note}", block, "note 文本要真的画出来")
        self.assertIn("flex-col", block, "按钮要改成多行布局（label 一行、note 一行）")
        self.assertIn("items-start", block)
        self.assertIn("whitespace-normal", block, "note 要能换行，不能 nowrap 被截断")
        self.assertIn("h-auto", block, "多行按钮要撑开，不能被 btn-sm 的 32px 压扁")
        self.assertIn("text-left", block)
        self.assertIn("data-preset-active", block, "要能看出哪一档是选中的")

    def test_auto_first_preset_off_keeps_old_behavior(self):
        """不传 / false：与改动前一致（只有内核默认值，没有一档亮着）。"""
        out = run_ts(f"""
          const doc = {json.dumps(preset_doc(), ensure_ascii=False)};
          return {{
            off: m.bootForm(doc, false),
            undef: m.bootForm(doc),
            initial: m.initialValues(doc),
          }};
        """)
        self.assertEqual(out["off"]["presetId"], "", "默认不许自动点亮第一档")
        self.assertEqual(out["undef"]["presetId"], "")
        self.assertEqual(out["off"]["values"], out["initial"],
                         "默认初始值必须就是内核默认值（行为与改动前一致）")
        self.assertEqual(out["undef"]["values"], out["initial"])
        self.assertNotIn("enh", out["off"]["values"],
                         "预置参数不许在默认模式下被偷偷应用")

    def test_auto_first_preset_on_applies_first_preset(self):
        """`autoFirstPreset=true`：点亮**内核给的第一个**预置档，并把它的参数预填。"""
        out = run_ts(f"""
          const doc = {json.dumps(preset_doc(), ensure_ascii=False)};
          return {{ on: m.bootForm(doc, true), initial: m.initialValues(doc) }};
        """)
        on = out["on"]
        self.assertEqual(on["presetId"], "1", "亮起的必须是内核 presets[0].id")
        self.assertEqual(on["values"]["preset"], "1")
        self.assertEqual(on["values"]["transport"], "raw")
        self.assertEqual(on["values"]["enh"], "mlkem,mldsa65",
                         "预置档的参数要真的进表单（不是只亮个按钮）")
        # 底座是**内核默认值**：预置没提到的字段保持内核默认，secret 仍然不预填
        self.assertEqual(on["values"]["tag"], out["initial"]["tag"])
        self.assertNotIn("reality_key", on["values"], "secret 不因为点亮预置而被回显")

    def test_auto_first_preset_without_presets_is_safe(self):
        """字段表里没有 presets 时不许崩，退化成内核默认值。"""
        out = run_ts(f"""
          const doc = {json.dumps(preset_doc(), ensure_ascii=False)};
          doc.presets = [];
          return m.bootForm(doc, true);
        """)
        self.assertEqual(out["presetId"], "")
        self.assertEqual(out["values"]["tag"], "x-01")


# ========================================================== 4. 后端 schema 未破坏
class BackendSchemaIntactTests(unittest.TestCase):
    def setUp(self):
        server = os.path.join(ROOT, "server")
        if server not in sys.path:
            sys.path.insert(0, server)
        from pcc import node_schema  # noqa: PLC0415
        self.ns = node_schema

    def _doc(self) -> dict:
        return {"supported": True, "project": "xray", "proto": "vless",
                "fields": [
                    {"name": "cert", "label": "证书路径", "type": "path",
                     "group": "cert"},
                    {"name": "key", "label": "私钥路径", "type": "path",
                     "group": "cert"},
                    {"name": "domain", "label": "域名", "type": "domain"},
                    {"name": "reality_key", "type": "secret"},
                ]}

    def test_types_and_contract_not_changed(self):
        """后端字段类型封闭集与命令级字段没被这轮改动碰到。"""
        self.assertEqual(self.ns.FIELD_TYPES,
                         ("text", "int", "enum", "bool", "port", "domain",
                          "path", "secret", "duration", "json"))
        self.assertEqual(self.ns.COMMAND_FIELD, "proto")

    def test_cert_paths_still_validate(self):
        """证书/私钥路径照旧走 `path` 校验（以 / 开头），域名照旧校验。"""
        clean, errors = self.ns.validate(self._doc(), {
            "cert": "/root/catmi/xray/certs/self-example.com.crt",
            "key": "/root/catmi/xray/certs/self-example.com.key",
            "domain": "example.com",
        })
        self.assertEqual(errors, [])
        self.assertEqual(clean["cert"], "/root/catmi/xray/certs/self-example.com.crt")
        self.assertEqual(clean["key"], "/root/catmi/xray/certs/self-example.com.key")

        _, bad_path = self.ns.validate(self._doc(), {"cert": "relative/cert.pem"})
        self.assertEqual([e["field"] for e in bad_path], ["cert"])
        self.assertIn("必须以 / 开头", bad_path[0]["message"])

        _, bad_domain = self.ns.validate(self._doc(), {"domain": "bad domain"})
        self.assertEqual([e["field"] for e in bad_domain], ["domain"])
        _, unknown = self.ns.validate(self._doc(), {"certz": "/x"})
        self.assertEqual([e["field"] for e in unknown], ["certz"])
        self.assertIn("未知参数", unknown[0]["message"])

    def test_secret_masking_unchanged(self):
        """审计脱敏只抹 secret（路径不是密钥内容，照旧可见）。"""
        masked = self.ns.mask_params(self._doc(), {
            "reality_key": "PRIVATE-SECRET",
            "cert": "/x/a.pem",
            "key": "/x/a.key",
        })
        self.assertEqual(masked["reality_key"], "***")
        self.assertEqual(masked["cert"], "/x/a.pem")
        self.assertEqual(masked["key"], "/x/a.key")


if __name__ == "__main__":
    unittest.main()
