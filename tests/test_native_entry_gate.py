"""「原生入口探测」为什么只有 Xray 能点 —— 门控测试（问题 3）。

用户原话：
    「原生入口探测这里我只能点 Xray，其他三个是灰色的，点不了，无法探测。」

真机根因（RN 2026-12-08，证据 /tmp/nodes-install/B-api-deploy-status-before.json）：
    /api/deploy/status 原样返回：
        xray      available=true   source=cache   （**只有它**有源码缓存回退）
        mihomo    available=false  no_entry  已安装但缺少全协议入口：/root/catmi/mihomo 下没有 src/conf/all.sh
        sing-box  available=false  no_entry  …下没有 sing-box.sh / conf/batch.sh
        hysteria2 available=false  no_entry  /etc/hysteria 下没有 kctl.sh
    而这三个内核的脚本**就在源码缓存里**（/var/lib/proxy-control-center/projects/
    <kernel>/…）—— 也就是说"装了但入口脚本不在安装目录"被当成了"没有入口"，
    于是三个复选框 disabled，用户只能点 Xray。

修复要同时满足两件事（用户明确要求）：
  1. **能探测就允许点**（哪怕只有部分信息）——回退源码缓存，四个都能点；
  2. 真不能点时，**按钮上写明具体原因**（该内核未安装 / 入口脚本缺失 / 下载壳 /
     kctl 声明不支持），不许只给一个灰按钮。

本文件按"四种门控原因"逐条断言：文案 + 可点性 + severity。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

#: 假 kctl：`capabilities --json` 声明 server.node.create **不支持**（真机上
#: xray/mihomo/sing-box 的 kctl 就是这么说的，见 C-kctl-caps-json.txt）
KCTL_UNSUPPORTED = """#!/bin/bash
if [ "$1" = "capabilities" ]; then
  echo '{"ok":true,"code":"OK","message":"ok","data":{"schema":1,"role":"server","commands":{"server.node.create":{"supported":false,"reason":"协议模块为交互式菜单，需上游增加 add --json 参数"}}}}'
  exit 0
fi
exit 0
"""

KCTL_OK = """#!/bin/bash
if [ "$1" = "capabilities" ]; then
  echo '{"ok":true,"code":"OK","message":"ok","data":{"schema":1,"role":"server","commands":{"server.node.create":{"supported":true,"since":2}}}}'
  exit 0
fi
exit 0
"""


class GateBase(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-gate-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir")}
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        self._envs = []
        # 源码缓存隔离成空目录（默认"本机没有缓存"）
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cache, exist_ok=True)
        self._setenv("PCC_SOURCE_CACHE", self.cache)
        from pcc import batch
        self.batch = batch
        batch._CAPS_CACHE.clear()
        # 安装目录探测也要隔离：宿主机上可能真有 /root/catmi/<kernel>，
        # 不隔离的话"未安装"的用例会误判成"已安装但缺入口"。
        self._dirs = mock.patch.dict(batch.INSTALL_DIRS, {
            k: [os.path.join(self.tmp, "definitely-missing", k)]
            for k in batch.KERNELS})
        self._dirs.start()

    def tearDown(self):
        self._dirs.stop()
        for k in self._envs:
            os.environ.pop(k, None)
        self.batch._CAPS_CACHE.clear()
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    def _setenv(self, key: str, value: str) -> None:
        os.environ[key] = value
        self._envs.append(key)

    def install_dir(self, kernel: str, files: dict[str, str] | None = None) -> str:
        """造一个"装过内核"的安装目录（有二进制/配置，通常**没有**入口脚本）。"""
        d = os.path.join(self.tmp, "inst", kernel)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "kernel.bin"), "w", encoding="utf-8") as fh:
            fh.write("x")
        for rel, body in (files or {}).items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        self._setenv(f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR", d)
        return d

    def cache_dir(self, kernel: str, files: dict[str, str]) -> str:
        d = os.path.join(self.cache, kernel)
        for rel, body in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        return d


class GateReasonTests(GateBase):
    """四种门控原因：文案要具体、可点性要如实。"""

    def test_reason_1_not_installed(self):
        """① 该内核未安装：不能点，原因里写清找过哪些目录。"""
        det = self.batch.detect("mihomo")
        gate = det["gate"]
        self.assertFalse(det["available"])
        self.assertFalse(gate["clickable"])
        self.assertEqual(gate["severity"], "block")
        self.assertEqual(gate["code"], "not_installed")
        self.assertEqual(gate["label"], "该内核未安装")
        self.assertIn("安装目录", gate["reason"])
        self.assertTrue(gate["fix"], "不能点时必须给出怎么修")
        self.assertIn("安装", gate["fix"])

    def test_reason_2_no_entry_script_anywhere(self):
        """② 装了但入口脚本本机与缓存都没有：不能点，原因指名脚本 + 怎么补。"""
        self.install_dir("mihomo", {"conf/config.yaml": "x"})
        det = self.batch.detect("mihomo")
        gate = det["gate"]
        self.assertFalse(det["available"])
        self.assertFalse(gate["clickable"])
        self.assertEqual(gate["code"], "no_entry")
        self.assertIn("src/conf/all.sh", gate["reason"])
        self.assertIn("源码缓存", gate["reason"])
        self.assertIn("同步原项目源码", gate["fix"])

    def test_reason_3_curl_wrapper_is_refused(self):
        """③ 入口是 curl 下载壳：拒绝执行，原因写清"壳 ≠ 审计过的脚本"。"""
        self.install_dir("xray", {"conf/batch.sh":
                                  "#!/bin/bash\nbash <(curl -fsSL https://e/x.sh)\n"})
        det = self.batch.detect("xray")
        gate = det["gate"]
        self.assertFalse(det["available"])
        self.assertFalse(gate["clickable"])
        self.assertEqual(gate["code"], "wrapper")
        self.assertIn("下载壳", gate["reason"])

    def test_reason_4_kctl_declares_unsupported_is_clickable_with_warning(self):
        """④ kctl 声明不支持：**能点**（信息不全但不挡路），severity=warn + 内核原话。"""
        self.install_dir("hysteria2", {"kctl.sh": KCTL_UNSUPPORTED,
                                       "hy2-panel-b.sh": "#!/bin/bash\nexit 0\n"})
        det = self.batch.detect("hysteria2")
        gate = det["gate"]
        self.assertTrue(det["available"])
        self.assertTrue(gate["clickable"], "信息不全也要能点（用户要求）")
        self.assertEqual(gate["severity"], "warn")
        self.assertIn("server.node.create", gate["reason"])
        self.assertIn("交互式菜单", gate["reason"], "要搬内核自己的原话，不是我们的猜测")

    def test_kctl_supported_is_plain_ok(self):
        self.install_dir("hysteria2", {"kctl.sh": KCTL_OK,
                                       "hy2-panel-b.sh": "#!/bin/bash\nexit 0\n"})
        gate = self.batch.detect("hysteria2")["gate"]
        self.assertEqual(gate["code"], "ok")
        self.assertTrue(gate["clickable"])
        self.assertEqual(gate["severity"], "ok")


class CacheFallbackTests(GateBase):
    """修复的核心：入口脚本不在安装目录、但在源码缓存里 → **能探测、能点**。"""

    def test_rn_case_all_four_clickable_via_cache(self):
        """复刻 RN 真机：四个内核都装了但都没有入口脚本；缓存里有快照。"""
        for k in ("xray", "mihomo", "sing-box", "hysteria2"):
            self.install_dir(k, {"conf/00-base.json": "{}"})
        self.cache_dir("xray", {"conf/batch.sh": "#!/bin/bash\nexit 0\n"})
        self.cache_dir("mihomo", {"src/conf/all.sh": "#!/bin/bash\nexit 0\n"})
        self.cache_dir("sing-box", {"src/conf/batch.sh": "#!/bin/bash\nexit 0\n"})
        # HY2 故意用一份"声明不支持"的 kctl：它仍然要能点，但必须带警告
        self.cache_dir("hysteria2", {"kctl.sh": KCTL_UNSUPPORTED,
                                     "hy2-panel-b.sh": "#!/bin/bash\nexit 0\n"})
        dets = {k: self.batch.detect(k) for k in self.batch.KERNELS}
        for k, det in dets.items():
            self.assertTrue(det["available"], f"{k}: {det['reason']}")
            self.assertTrue(det["gate"]["clickable"], f"{k} 应该能点")
            self.assertNotEqual(det["gate"]["severity"], "block")
            self.assertEqual(det["source"], "cache")
            self.assertTrue(det["script"].startswith(self.cache))
        # 灰度差异也要留住：HY2 的 kctl 能力受限 → warn（不是"都变绿"就完事）
        self.assertEqual(dets["hysteria2"]["gate"]["severity"], "warn")
        self.assertEqual(dets["xray"]["gate"]["code"], "cache")

    def test_local_script_wins_over_cache(self):
        """安装目录里有就用本机的（缓存只是兜底，不能反客为主）。"""
        d = self.install_dir("mihomo", {"src/conf/all.sh": "#!/bin/bash\nexit 0\n"})
        self.cache_dir("mihomo", {"src/conf/all.sh": "#!/bin/bash\necho cache\n"})
        det = self.batch.detect("mihomo")
        self.assertEqual(det["source"], "local")
        self.assertTrue(det["script"].startswith(d))

    def test_local_wrapper_is_not_silently_replaced_by_cache(self):
        """本机脚本是壳 → 拒绝；**不能**偷偷改用缓存里的另一份（那是在骗用户）。"""
        self.install_dir("sing-box", {
            "sing-box.sh": "#!/bin/bash\ncurl -fsSL https://e/x.sh | bash\n"})
        self.cache_dir("sing-box", {"sing-box.sh": "#!/bin/bash\nexit 0\n"})
        det = self.batch.detect("sing-box")
        self.assertFalse(det["available"])
        self.assertEqual(det["gate"]["code"], "wrapper")

    def test_hy2_allows_one_file_local_one_file_cached(self):
        """HY2 要两个文件：允许"kctl 在缓存、面板在本地"这种混合布局。"""
        self.install_dir("hysteria2", {"hy2-panel-b.sh": "#!/bin/bash\nexit 0\n"})
        self.cache_dir("hysteria2", {"kctl.sh": KCTL_OK})
        det = self.batch.detect("hysteria2")
        self.assertTrue(det["available"], det["reason"])
        self.assertTrue(det["script"].endswith("kctl.sh"))


class KctlFallbackTests(GateBase):
    """kctl 也要能回退到源码缓存 —— 否则"说能探测"和"点下去能干活"不自洽。"""

    def test_find_kctl_falls_back_to_source_cache(self):
        from pcc import kernelcli
        self.install_dir("hysteria2", {"hy2-panel-b.sh": "#!/bin/bash\nexit 0\n"})
        self.cache_dir("hysteria2", {"kctl.sh": KCTL_OK})
        # 把前四步的落点全部挪走，确保只有缓存这一条路
        with mock.patch.dict(kernelcli._CANDIDATES,
                             {"hysteria2": (os.path.join(self.tmp, "nope"),)}), \
                mock.patch.object(kernelcli, "_manifest_dirs", lambda p: []):
            found = kernelcli.find_kctl("hysteria2")
        self.assertTrue(found, "源码缓存里的 kctl.sh 必须能被找到")
        self.assertTrue(found.startswith(self.cache))
        # 与「原生入口探测」指的是同一份脚本（自洽性）
        self.assertEqual(self.batch.detect("hysteria2")["script"], found)


class PlanCarriesGateTests(GateBase):
    """计划与接口都要把 gate 带出去（前端才有话可说）。"""

    def test_plan_kernel_dict_has_gate(self):
        self.install_dir("mihomo", {"conf/config.yaml": "x"})
        p = self.batch.plan(32000, ["mihomo"], None)
        d = p.to_dict()
        gate = d["kernels"][0]["gate"]
        self.assertEqual(gate["code"], "no_entry")
        self.assertFalse(gate["clickable"])
        self.assertIn("源码缓存", gate["reason"])

    def test_deploy_status_endpoint_exposes_gate(self):
        """/api/deploy/status 必须把 gate 吐出来（前端只照着渲染）。"""
        self.install_dir("xray", {"conf/00-base.json": "{}"})
        self.cache_dir("xray", {"conf/batch.sh": "#!/bin/bash\nexit 0\n"})
        app, sid = self._app()
        body = self._get(app, "/api/deploy/status", sid).body
        by = {k["kernel"]: k for k in body["kernels"]}
        self.assertIn("gate", by["xray"])
        self.assertTrue(by["xray"]["gate"]["clickable"])
        self.assertEqual(by["xray"]["gate"]["code"], "cache")
        # 没装的内核：不能点 + 有原因（不是灰按钮了事）
        self.assertFalse(by["mihomo"]["gate"]["clickable"])
        self.assertTrue(by["mihomo"]["gate"]["reason"])

    def test_role_gate_present_on_client_instance(self):
        """客户端实例：角色门控也要有一段可显示的原因。"""
        self.CONFIG.role = "client"
        app, sid = self._app()
        body = self._get(app, "/api/deploy/status", sid).body
        self.assertEqual(body["role"], "client")
        self.assertIsNotNone(body["role_gate"])
        self.assertFalse(body["role_gate"]["clickable"])
        self.assertIn("客户端", body["role_gate"]["label"])

    # ---- 最小可用 app（只注册 api_deploy）
    def _app(self):
        from pcc import api_deploy
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router
        self.CONFIG.ensure_dirs()
        db = Database(self.CONFIG.db_path)
        db.init()
        db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                            "kind": "local", "transport": "local", "notes": "",
                            "enabled": 1, "created_at": 1, "updated_at": 1})
        auth = AuthManager(db)
        auth.create_user("admin", "Admin-Pass-2026!x", role="admin")
        ctx = Ctx(db=db, auth=auth, hub=Hub(db), reg=None, cfg=self.CONFIG)
        router = Router()
        api_deploy.register(router, ctx)
        sess = auth.login("admin", "Admin-Pass-2026!x", "127.0.0.1", "test")
        return App(router, auth), sess["session"]

    def _get(self, app, path: str, sid: str):
        import urllib.parse
        from pcc.web import Request, parse_cookies_into
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = "GET"
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.client_ip = "127.0.0.1"
        req.headers = {"cookie": f"pcc_session_v2={sid}"}
        parse_cookies_into(req, req.headers["cookie"])
        return app.handle(req)


if __name__ == "__main__":
    unittest.main()
