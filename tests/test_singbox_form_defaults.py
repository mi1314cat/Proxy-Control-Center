"""Sing-box Web 表单默认值 / 预置体验核对（对照 RN 2026-12-16 真字段表）。

RN 上 `kctl server node schema --proto vless` 当前返回：**19 字段 / 9 预置**。
这份测试用同一组字段名/默认值/预置参数驱动 NodeSchemaForm 的纯函数层，证明：
  * 打开「添加节点」时 `bootForm(autoFirstPreset)` 会选中第 ① 档 `tcp-vision`；
  * 字段默认值来自内核：server_addr=auto / access_mode=direct / cert=reality /
    transport=tcp / mux=false / flow=vision；
  * 第 ① 档没有必填缺失（表单不会一打开就红）；
  * 点 CDN 档 `ws-cdn` 会应用 access_mode=cdn / cert=real / transport=ws，
    并如实要求真证书字段（cert_file / key_file）——不假装能直接提交。

不启动服务、不连 RN；只跑 TS 纯函数。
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
NODE = shutil.which("node")

_OLD_NODE = ("ERR_UNKNOWN_FILE_EXTENSION", "Unknown file extension",
             "ERR_UNSUPPORTED_ESM_URL_SCHEME", "Cannot use import statement",
             "Unexpected token 'export'")


def run_ts(body: str, args: list | None = None):
    driver = (
        "import { pathToFileURL } from 'node:url'\n"
        "const m = await import(pathToFileURL(process.argv[2]).href)\n"
        "const args = JSON.parse(process.argv[3] || '[]')\n"
        "const out = (() => {\n" + body + "\n})()\n"
        "console.log(JSON.stringify(out))\n"
    )
    tmp = tempfile.mkdtemp(prefix="pcc-sbform-")
    try:
        path = os.path.join(tmp, "driver.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(driver)
        r = subprocess.run([NODE, "--experimental-strip-types", path, SCHEMA_TS,
                            json.dumps(args or [], ensure_ascii=False)],
                           capture_output=True, text=True, timeout=120)
    finally:
        shutil.rmtree(tmp, True)
    if r.returncode != 0:
        err = (r.stderr or "") + (r.stdout or "")
        if any(k in err for k in _OLD_NODE):
            raise unittest.SkipTest(f"node 不支持 .ts 直读：{err[-200:]}")
        raise AssertionError(f"node 驱动失败：{err[-800:]}")
    return json.loads((r.stdout or "").strip().splitlines()[-1])


def _field(name, type_, default=None, **kw):
    d = {"name": name, "label": kw.pop("label", name), "type": type_,
         "default": default}
    d.update(kw)
    return d


#: 与 RN 现跑字段表同名的 19 项（保留决定表单行为的默认值/show_if/required_if）
SINGBOX_VLESS_DOC = {
    "supported": True, "project": "sing-box", "proto": "vless", "kernel": "sing-box",
    "protocol_label": "VLESS",
    "presets": [
        {"id": "tcp-vision", "label": "① 隐匿优先 · REALITY",
         "params": {"transport": "tcp", "mux": False, "flow": "vision", "cert": "reality"}},
        {"id": "grpc-video", "label": "② gRPC 伪装 · REALITY",
         "params": {"transport": "grpc", "mux": True, "cert": "reality"}},
        {"id": "grpc-dl", "label": "③ gRPC 高并发 · REALITY",
         "params": {"transport": "grpc", "mux": True, "cert": "reality"}},
        {"id": "h2-video", "label": "④ HTTP/2 伪装 · REALITY",
         "params": {"transport": "http", "mux": True, "cert": "reality"}},
        {"id": "ws-cdn", "label": "⑤ CDN 网页党 · 真证书",
         "params": {"transport": "ws", "mux": True, "cert": "real", "access_mode": "cdn"}},
        {"id": "ws-cdn-ech", "label": "⑥ CDN + ECH · 网页党",
         "params": {"transport": "ws", "mux": True, "cert": "real", "ech": True,
                    "access_mode": "cdn"}},
        {"id": "h2-cdn-ech", "label": "⑦ CDN + ECH · 视频党",
         "params": {"transport": "http", "mux": True, "cert": "real", "ech": True,
                    "access_mode": "cdn"}},
        {"id": "grpc-cdn", "label": "⑧ CDN · gRPC 档",
         "params": {"transport": "grpc", "mux": True, "cert": "real",
                    "access_mode": "cdn"}},
        {"id": "grpc-cdn-ech", "label": "⑨ CDN + ECH · gRPC 档",
         "params": {"transport": "grpc", "mux": True, "cert": "real", "ech": True,
                    "access_mode": "cdn"}},
    ],
    "fields": [
        _field("port", "port", None, group="basic", label="监听端口"),
        _field("server_name", "text", None, group="basic", label="节点名前缀"),
        _field("server_addr", "text", "auto", group="basic", label="对外地址"),
        _field("access_mode", "enum", "direct", group="basic", label="接入方式",
               values=["direct", "cdn", "cdn-nginx"]),
        _field("cert", "enum", "reality", group="security", label="证书模式",
               values=["reality", "self", "real"]),
        _field("domain", "domain", None, group="security", label="域名 / 证书名"),
        _field("cert_file", "path", None, group="cert", label="证书文件",
               show_if={"cert": ["real"]}, required_if={"cert": ["real"]}),
        _field("key_file", "path", None, group="cert", label="私钥文件",
               show_if={"cert": ["real"]}, required_if={"cert": ["real"]}),
        _field("transport", "enum", "tcp", group="transport", label="传输",
               values=["tcp", "ws", "grpc", "http", "httpupgrade"]),
        _field("tr_path", "path", None, group="transport", label="传输路径",
               show_if={"transport": ["ws", "http", "httpupgrade"]}),
        _field("tr_svc", "text", None, group="transport", label="gRPC service_name",
               show_if={"transport": ["grpc"]}),
        _field("tr_host", "text", None, group="transport", label="Host 头",
               show_if={"transport": ["ws", "grpc", "http", "httpupgrade"]}),
        _field("listen_addr", "text", None, group="advanced", label="监听地址",
               advanced=True),
        _field("flow", "enum", "vision", group="advanced", label="流控 (XTLS Vision)",
               values=["vision", "none"], advanced=True, show_if={"cert": ["reality"]}),
        _field("mux", "bool", False, group="advanced", label="多路复用 (multiplex)",
               advanced=True),
        _field("fragment", "bool", False, group="advanced", label="TLS 分片 (fragment)",
               advanced=True),
        _field("ech", "bool", False, group="advanced", label="ECH 加密 ClientHello",
               advanced=True),
        _field("utls_fp", "text", "chrome", group="advanced", label="uTLS 指纹",
               advanced=True),
        _field("preset", "text", "none", group="preset", label="预置方案",
               advanced=True),
    ],
    "meta": {"schema_version": 1},
}


@unittest.skipUnless(NODE, "没有 node，跳过 TS 真值测试")
class SingBoxFormDefaultsTests(unittest.TestCase):
    def test_schema_shape_is_19_fields_9_presets(self):
        self.assertEqual(len(SINGBOX_VLESS_DOC["fields"]), 19)
        self.assertEqual(len(SINGBOX_VLESS_DOC["presets"]), 9)

    def test_boot_applies_first_preset_and_kernel_defaults(self):
        out = run_ts("""
          const doc = args[0];
          const boot = m.bootForm(doc, true);
          return { presetId: boot.presetId, values: boot.values,
                   issues: m.localValidate(doc, boot.values),
                   params: m.toParams(doc, boot.values) };
        """, [SINGBOX_VLESS_DOC])
        self.assertEqual(out["presetId"], "tcp-vision", "必须亮起内核第 ① 档")
        self.assertEqual(out["values"].get("server_addr"), "auto")
        self.assertEqual(out["values"].get("access_mode"), "direct")
        self.assertEqual(out["values"].get("cert"), "reality")
        self.assertEqual(out["values"].get("transport"), "tcp")
        self.assertEqual(out["values"].get("mux"), "false")
        self.assertEqual(out["values"].get("flow"), "vision")
        self.assertEqual(out["values"].get("preset"), "tcp-vision")
        self.assertEqual(out["issues"], [], "默认档不能一打开就报缺少必填")
        # bool 字段提交为 true/false；空值（端口 / 证书路径等）交给内核
        self.assertIs(out["params"].get("mux"), False)
        self.assertNotIn("port", out["params"])
        self.assertNotIn("cert_file", out["params"])

    def test_cdn_preset_applies_fields_and_requires_real_cert(self):
        out = run_ts("""
          const doc = args[0];
          const p = m.presetsOf(doc).find((x) => x.id === 'ws-cdn');
          const vals = m.applyPreset(doc, m.initialValues(doc), p);
          return { values: vals, issues: m.localValidate(doc, vals) };
        """, [SINGBOX_VLESS_DOC])
        self.assertEqual(out["values"].get("transport"), "ws")
        self.assertEqual(out["values"].get("access_mode"), "cdn")
        self.assertEqual(out["values"].get("cert"), "real")
        self.assertEqual(out["values"].get("mux"), "true")
        fields = sorted(i["field"] for i in out["issues"])
        self.assertEqual(fields, ["cert_file", "key_file"],
                         "CDN 档必须显式要真证书，不能假装能直接提交")


if __name__ == "__main__":
    unittest.main()
