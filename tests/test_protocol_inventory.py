"""协议 / CDN 只读盘点脚本（`scripts/inventory_protocols.py`）的测试。

它出的就是 `docs/27-protocol-inventory.md` 那张总表的数据，所以两件事必须钉住：

  1. **只读**：一个盘点脚本要是会写文件/reload 服务，那它就不是盘点而是改动。
     这里扫源码，禁止 `open(..., "w")` / `os.remove` / `systemctl` / `chmod` 之类。
  2. **数字口径**：mihomo 的 `config.yaml` 与 `config.d/*.yaml` 是同一批节点的两份
     （上次 52 = 两边相加 + 幻影）；去重后必须还是真实条数。CDN 判定要能区分
     "回环 + nginx 回源（真 CDN 前置）" 与 "监听 0.0.0.0（不是 CDN 前置）"，
     还要能标出"回源端口没人听（必然 502）"。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "inventory_protocols.py")

try:  # 盘点的 mihomo 那一半是 YAML；脚本里 `import yaml` 失败会静默降级成"零个 listener"
    import yaml as _yaml  # noqa: F401
    _HAVE_YAML = True
except ImportError:  # pragma: no cover —— 由 tests/Dockerfile 保证有；缺了解释原因并跳过
    _HAVE_YAML = False

SS_TCP = """LISTEN 0      4096   127.0.0.1:25504      0.0.0.0:*
LISTEN 0      4096           *:20000            *:*
"""
SS_UDP = """UNCONN 0      0              *:30000       *:*
"""


def _load(env: dict):
    """按给定的目录环境变量重新导入一次脚本（它的路径常量在 import 时求值）。"""
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location("inventory_protocols_test", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return mod


class SourceContractTests(unittest.TestCase):
    def setUp(self):
        with open(SCRIPT, encoding="utf-8") as fh:
            self.src = fh.read()

    def test_syntax(self):
        compile(self.src, SCRIPT, "exec")

    def test_read_only_by_construction(self):
        """不允许写文件 / 改权限 / 动服务 —— 盘点脚本只许看（按 AST 判，不靠字符串）。

        只扫字面量会被文档串里的"不 reload/restart 任何服务"误伤，也会漏掉
        换个写法就绕过去的调用；所以直接看它到底调了谁。
        """
        import ast
        tree = ast.parse(self.src)
        banned_attr = {"remove", "unlink", "rename", "replace", "chmod", "chown",
                       "makedirs", "mkdir", "symlink", "rmtree", "move", "copy",
                       "copyfile", "copy2"}
        # `run()` 内部那一句 subprocess.run 是唯一允许的（它的入参由调用方保证是 ss）
        allowed = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "run":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        allowed.add(id(sub))
        problems = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if id(node) in allowed:
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (
                fn.attr if isinstance(fn, ast.Attribute) else "")
            if isinstance(fn, ast.Name) and name == "open":
                mode = None
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    mode = str(node.args[1].value)
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                        mode = str(kw.value.value)
                if mode and any(c in mode for c in "wax+"):
                    problems.append(f"open(mode={mode})")
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                mod = fn.value.id
                if mod in ("os", "shutil") and name in banned_attr:
                    problems.append(f"{mod}.{name}()")
                if mod == "subprocess" and name in ("run", "Popen", "call", "check_output"):
                    problems.append(f"subprocess.{name}()（只允许经 run() 跑 ss）")
            if isinstance(fn, ast.Name) and name == "run" and node.args:
                first = node.args[0]
                if isinstance(first, (ast.List, ast.Tuple)):
                    if not (first.elts and isinstance(first.elts[0], ast.Constant)
                            and first.elts[0].value == "ss"):
                        problems.append("run() 只允许跑 ss")
                # 变量入参（for proto, args in ...）静态看不出来，靠下面的
                # "危险命令字面量"这条兜住
        # 任何字符串常量都不许是改系统的命令（systemctl / nginx -s reload / iptables …）
        danger = {"systemctl", "nginx", "iptables", "ufw", "nft", "docker",
                  "service", "kill", "reboot", "shutdown", "bash", "sh"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.strip().lower()
                # 只判"像一条命令"的串（带空格），避免误伤 dict key（如 "nginx" 站点名）
                if " " in low and low.split()[0] in danger:
                    problems.append(f"命令字面量：{node.value!r}")
        self.assertEqual(problems, [], f"盘点脚本里出现了改动动作：{problems}")
        self.assertIn('"ss"', self.src)

    def test_documented_paths_are_overridable(self):
        for var in ("PCC_INV_XRAY_DIR", "PCC_INV_SB_DIR", "PCC_INV_MIHOMO_DIR",
                    "PCC_INV_HY2_ETC", "PCC_INV_NGINX_CONF"):
            self.assertIn(var, self.src)

    def test_doc_exists_and_quotes_the_script(self):
        doc = os.path.join(ROOT, "docs", "27-protocol-inventory.md")
        self.assertTrue(os.path.isfile(doc))
        with open(doc, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("scripts/inventory_protocols.py", text)
        self.assertIn("| 内核 | 节点/标签 | 协议 | 传输 | 安全 | 端口 | 监听? | CDN 前置 |",
                      text, "总表必须真的在文档里")


class FixtureScanTests(unittest.TestCase):
    """造一棵假的内核树，断言解析口径（不碰真机）。"""

    def setUp(self):
        if not _HAVE_YAML:
            # 不是"这里老失败"：盘点脚本读 mihomo 的 config.yaml / config.d 要用 YAML 解析器，
            # 缺了它脚本会静默降级（mihomo 零条），断言必然假红。镜像（tests/Dockerfile）
            # 里装了 PyYAML，所以容器门禁上这条不会跳过。
            self.skipTest("缺 PyYAML：盘点 mihomo 配置需要 YAML 解析器（镜像应装 PyYAML）")
        self.tmp = tempfile.mkdtemp(prefix="pcc-inv-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.xray = os.path.join(self.tmp, "xray")
        self.sb = os.path.join(self.tmp, "sb")
        self.mihomo = os.path.join(self.tmp, "mihomo")
        self.hy2 = os.path.join(self.tmp, "hy2")
        self.nginx = os.path.join(self.tmp, "nginx")
        for d in (self.xray, self.sb, self.mihomo, self.hy2, self.nginx):
            os.makedirs(d, exist_ok=True)
        # xray：一条 CDN 形态（回环 + xhttp，TLS 在 nginx），一条直连 REALITY
        self._w(os.path.join(self.xray, "cdn-01.json"), {
            "inbounds": [{"protocol": "vless", "tag": "cdn-01", "listen": "127.0.0.1",
                          "port": 25504,
                          "streamSettings": {"network": "xhttp", "security": "none",
                                             "xhttpSettings": {"path": "/abc"}}}]})
        self._w(os.path.join(self.xray, "reality-01.json"), {
            "inbounds": [{"protocol": "vless", "tag": "reality-01", "listen": "0.0.0.0",
                          "port": 25500,
                          "streamSettings": {"network": "tcp", "security": "reality",
                                             "realitySettings": {"dest": "a:443"}}}]})
        # sing-box：一个文件里两个 inbound（shadowtls 那种）
        self._w(os.path.join(self.sb, "mixed-01.json"), {
            "inbounds": [
                {"type": "shadowtls", "tag": "st", "listen": "::", "listen_port": 14527},
                {"type": "shadowsocks", "tag": "ss-in", "listen": "127.0.0.1",
                 "listen_port": 14528,
                 "transport": {"type": "ws", "path": "/w"},
                 "tls": {"enabled": True}},
            ]})
        # mihomo：config.yaml 与 config.d 是同一批节点的两份（去重后 2 条）
        self._w(os.path.join(self.mihomo, "config.yaml"), {
            "listeners": [
                {"name": "M-A", "type": "vless", "listen": "0.0.0.0", "port": 20000,
                 "reality-config": {"dest": "a:443"}},
                {"name": "M-B", "type": "vless", "listen": "0.0.0.0", "port": 20006,
                 "ws-path": "/ws", "certificate": "/x/cert.pem"},
            ]})
        os.makedirs(os.path.join(self.mihomo, "config.d"), exist_ok=True)
        for i, name in enumerate(("M-A", "M-B")):
            self._w(os.path.join(self.mihomo, "config.d", f"n{i}.yaml"), {
                "listeners": [{"name": name, "type": "vless", "listen": "0.0.0.0",
                               "port": 20000 + i * 6}]})
        self._w(os.path.join(self.hy2, "node1.yaml"), {
            "listen": ":30000",
            "tls": {"cert": "/etc/hysteria/c.pem"},
            "auth": {"type": "password"}})
        # nginx：一条指向活端口、一条指向死端口
        self._w_text(os.path.join(self.nginx, "site.conf"), """
server {
    listen 443 ssl;
    server_name example.test;
    location /live {
        grpc_pass grpc://127.0.0.1:25504;
    }
    location /dead {
        grpc_pass grpc://127.0.0.1:39999;
    }
}
""")

    def _w(self, path, doc):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def _w_text(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _mod(self):
        mod = _load({"PCC_INV_XRAY_DIR": self.xray, "PCC_INV_SB_DIR": self.sb,
                     "PCC_INV_MIHOMO_DIR": self.mihomo, "PCC_INV_HY2_ETC": self.hy2,
                     "PCC_INV_NGINX_CONF": self.nginx})

        def fake_run(cmd):
            if not isinstance(cmd, (list, tuple)):
                return ""
            return SS_TCP if cmd[-1].endswith("ltn") else SS_UDP
        mod.run = fake_run
        return mod

    def _scan(self):
        mod = self._mod()
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            mod.main()
        return json.loads(buf.getvalue())

    def test_counts_and_dedup(self):
        doc = self._scan()
        self.assertEqual(len(doc["xray"]), 2)
        self.assertEqual(len(doc["singbox"]), 2, "一个文件里的两个 inbound 都要算")
        self.assertEqual(doc["mihomo"]["live_count"], 2)
        self.assertEqual(len(doc["mihomo"]["live"]), 2,
                         "config.yaml 与 config.d 同名单 → 去重后仍是 2（不是 4）")
        self.assertEqual(len(doc["hy2"]), 1)
        self.assertEqual(doc["hy2"][0]["port"], 30000, "要从 listen 字符串里解析出端口")

    def test_cdn_front_needs_loopback(self):
        doc = self._scan()
        by = {r["name"]: r for r in doc["cdn"]}
        self.assertTrue(by["cdn-01"]["cdn_front"], "回环 + nginx 回源 = CDN 前置")
        self.assertFalse(by["reality-01"]["cdn_front"], "监听 0.0.0.0 不算 CDN 前置")
        self.assertFalse(by["M-B"]["cdn_front"], "mihomo 监听 0.0.0.0 也不算")

    def test_dead_backend_is_flagged(self):
        doc = self._scan()
        by_port = doc["nginx_proxy_by_port"]
        self.assertTrue(by_port["25504"][0]["alive"], "25504 在 ss 里 → 回源活着")
        self.assertFalse(by_port["39999"][0]["alive"], "端口没人听 → 回源必然是死的")
        # 活回源要挂到对应节点上（总表里那一列靠它）
        by = {r["name"]: r for r in doc["cdn"]}
        self.assertEqual([b["path"] for b in by["cdn-01"]["cdn_backends"]], ["/live"])
        # 死端口在总表里要有痕迹（ss 里没有 14527/14528/200xx）
        down = {r["name"] for r in doc["cdn"] if not r["listening"]}
        self.assertIn("st", down)

    def test_security_and_transport_are_read_from_config(self):
        doc = self._scan()
        by = {r["name"]: r for r in doc["cdn"]}
        self.assertEqual(by["reality-01"]["security"], "reality")
        self.assertEqual(by["reality-01"]["transport"], "tcp")
        self.assertEqual(by["ss-in"]["transport"], "ws")
        self.assertEqual(by["ss-in"]["security"], "tls")
        self.assertEqual(by["M-B"]["transport"], "ws")
        self.assertEqual(by["M-A"]["security"], "REALITY", "mihomo 的 reality-config 要认")


if __name__ == "__main__":
    unittest.main()
