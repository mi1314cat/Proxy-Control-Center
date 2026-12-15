"""安装后的**服务收敛**测试（问题 1：「有两个内核没有运行起来」「HY2 没有开机自启」）。

守的是三件在真机上被证实过的事实（RN 2026-12-08，证据 /tmp/nodes-install/）：

  * `sing-box` 的安装器 `core.sh:135-136` 只 `enable`、**从不 start**
    → 单元 enabled 但 inactive(dead)，配置目录还是空的；
  * `hysteria2` 走官方 `get.hy2.sh`：只落二进制与单元文件，`enable`/`start` 都不做
    → `hysteria-server.service` + `hysteria-server@.service` 两个都是 disabled；
  * `xray`(`bin/xray_install.sh:435,466`) 与 `mihomo`(`core_install.sh:812,816`)
    自己会 enable + restart + 复查 is-active —— 这两个本来就是好的。

所以判据不能停在"安装脚本退出码 0 + installed"，必须由 PCC 自己
`enable` → `start` → 轮询 `active + MainPID≠0 稳定` → 轮询端口监听，
并把 installed / enabled / running / listening **分开报**。

本文件覆盖四种场景（用户要求）：
  1. enable 失败；
  2. start 后立刻退出（模拟 failed）；
  3. 起来了但端口没监听；
  4. 全部成功。
另外覆盖：没有 systemd 时"判不了"（不猜、不当失败）、单元文件缺失、
ExecStart 指向的二进制不存在、HY2 实例模板也要 enable、以及它如何反映到
安装结果的状态机（degraded）上。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


class FakeSystemd:
    """可编排的假 systemd：按状态机回答 enable / start / show / is-enabled。

    `mode`：
      * "ok"           enable 成功、start 后稳定 active（MainPID=4242）、有监听；
      * "enable_fail"  enable 返回 1（例如 read-only fs / 单元被 mask）；
      * "dies"         start 回 0，但下一轮就 failed（进程起来就死）；
      * "no_listen"    稳定 active，但一个端口都不监听（配置里没有入站）。
    """

    def __init__(self, mode="ok", *, unit="mihomo.service", pids_ports=None):
        self.mode = mode
        self.unit = unit
        self.calls: list[tuple[str, ...]] = []
        self.started = False
        self.enabled = False
        self.show_calls = 0
        self.pids_ports = pids_ports if pids_ports is not None else [34567]

    # ---- 被测代码唯一依赖的执行入口
    def __call__(self, *args, timeout=8.0):
        argv = tuple(a for a in args if a)
        self.calls.append(argv)
        op = argv[0] if argv else ""
        target = argv[1] if len(argv) > 1 else ""
        if op == "enable":
            if self.mode == "enable_fail":
                return 1, "Failed to enable unit: Unit file is masked."
            self.enabled = True
            return 0, ""
        if op == "is-enabled":
            return (0 if self.enabled else 1), ("enabled" if self.enabled else "disabled")
        if op in ("start", "restart"):
            self.started = True
            return 0, ""
        if op == "stop":
            self.started = False
            return 0, ""
        if op == "show":
            self.show_calls += 1
            # 真机形状（systemd 257）：Key=Value，顺序与请求无关
            if self.mode == "dies":
                if self.show_calls <= 1:
                    return 0, "MainPID=4242\nActiveState=active\nSubState=running"
                return 0, "MainPID=0\nActiveState=failed\nSubState=failed"
            if not self.started:
                return 0, "MainPID=0\nActiveState=inactive\nSubState=dead"
            return 0, "MainPID=4242\nActiveState=active\nSubState=running"
        if op == "is-active":
            if self.mode == "dies":
                return 3, "failed"
            return (0, "active") if self.started else (3, "inactive")
        return 0, ""

    def did(self, op: str) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c and c[0] == op]


class ConvergeBase(unittest.TestCase):
    UNIT_FILES = ("mihomo.service", "xrayls.service", "sing-box.service",
                  "hysteria-server.service", "hysteria-server@.service")

    def setUp(self):
        from pcc import kernel_install as ki
        self.ki = ki
        self.tmp = tempfile.mkdtemp(prefix="pcc-svc-")
        self.unit_dir = os.path.join(self.tmp, "systemd")
        os.makedirs(self.unit_dir, exist_ok=True)
        # 观察窗口压到毫秒级：测试不依赖 1.5s 的真实等待
        self._saved = {k: getattr(ki, k) for k in
                       ("SERVICE_SETTLE", "SERVICE_START_TIMEOUT",
                        "SERVICE_LISTEN_TIMEOUT", "SERVICE_POLL")}
        ki.SERVICE_SETTLE = 0.02
        ki.SERVICE_START_TIMEOUT = 0.4
        ki.SERVICE_LISTEN_TIMEOUT = 0.1
        ki.SERVICE_POLL = 0.01
        self._env = {"PCC_UNIT_DIR": self.unit_dir}
        self._env_saved = {k: os.environ.get(k) for k in self._env}
        os.environ.update(self._env)
        self._has_systemd = mock.patch.object(ki, "has_systemd", lambda: True)
        self._has_systemd.start()
        from pcc import kctldist
        self._kdist = mock.patch.object(kctldist, "dist_project",
                                       lambda *a, **kw: [])
        self._kdist.start()
        # ExecStart 指向的二进制要真的存在（否则会被"二进制不存在"分支提前拦下）
        self.bin = os.path.join(self.tmp, "kernel-bin")
        with open(self.bin, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(self.bin, 0o755)

    def tearDown(self):
        if getattr(self, "_kdist", None) is not None:
            self._kdist.stop()
        self._has_systemd.stop()
        for k, v in self._saved.items():
            setattr(self.ki, k, v)
        for k, v in self._env_saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_unit(self, name: str, exec_start: str | None = None) -> str:
        path = os.path.join(self.unit_dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=fake\n\n[Service]\n"
                     f"ExecStart={exec_start or self.bin}\n\n[Install]\n"
                     "WantedBy=multi-user.target\n")
        return path


class ConvergeTests(ConvergeBase):
    def test_all_green_enable_start_stable_and_listening(self):
        """① 全部成功：enable + start + 稳定 active + 端口监听。"""
        self.write_unit("mihomo.service")
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports",
                                  lambda unit, pid=0: list(fake.pids_ports)):
            svc = self.ki.converge_service("mihomo", "server")
        self.assertTrue(svc["judged"])
        self.assertEqual(svc["unit"], "mihomo.service")
        self.assertTrue(svc["enabled"], svc)
        self.assertTrue(svc["running"], svc)
        self.assertTrue(svc["listening"], svc)
        self.assertEqual(svc["listen_ports"], [34567])
        self.assertTrue(svc["ok"])
        self.assertEqual(svc["main_pid"], 4242)
        self.assertTrue(fake.did("enable"), "必须自己补 enable")
        self.assertTrue(fake.did("start"), "必须自己补 start")
        self.assertEqual(svc["suggestion"], "")
        self.assertIn("已安装✓", self.ki.service_summary_text(svc))

    def test_restart_flag_uses_restart_instead_of_start(self):
        """恢复过旧配置 → 必须 systemctl restart（start 对已 active 是空操作）。"""
        self.write_unit("mihomo.service")
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake),                 mock.patch.object(self.ki, "listening_ports",
                                  lambda unit, pid=0: list(fake.pids_ports)):
            svc = self.ki.converge_service("mihomo", "server", restart=True)
        self.assertTrue(svc["ok"], svc)
        self.assertTrue(fake.did("restart"), svc["actions"])
        self.assertFalse(fake.did("start"), "restart=True 不应再走 start")
        self.assertIn("restart mihomo.service", svc["actions"])

    def test_enable_failure_is_reported_not_hidden(self):
        """② enable 失败 → enabled=False 如实回报（不许因为 start 成功就说"成功"）。"""
        self.write_unit("mihomo.service")
        fake = FakeSystemd("enable_fail")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: [34567]):
            svc = self.ki.converge_service("mihomo", "server")
        self.assertFalse(svc["enabled"], svc)
        self.assertTrue(svc["running"], svc)
        self.assertFalse(svc["ok"])
        self.assertIn("enable", svc["detail"])
        self.assertIn("masked", svc["detail"], "内核/系统原文要带回来")
        self.assertTrue(svc["suggestion"], "失败必须给建议")
        self.assertIn("开机自启✗", self.ki.service_summary_text(svc))

    def test_start_then_immediately_exits_is_caught(self):
        """③ start 返回 0 但进程马上死 —— 只看返回码会误判成成功。"""
        self.write_unit("sing-box.service")
        fake = FakeSystemd("dies", unit="sing-box.service")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "_journalctl",
                                  lambda unit, lines=0: "config not found"), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: []):
            svc = self.ki.converge_service("sing-box", "server")
        self.assertTrue(svc["judged"])
        self.assertFalse(svc["running"], svc)
        self.assertFalse(svc["listening"])
        self.assertFalse(svc["ok"])
        self.assertIn("没有稳定运行", svc["detail"])
        self.assertIn("config not found", svc["detail"], "要把内核原文带出来")
        self.assertIn("初始化基础配置", svc["suggestion"],
                      "sing-box 的建议必须是它自己的成因（配置目录为空）")
        # 起来就死要**停掉**，否则 Restart=on-failure 会把机器刷成重启循环
        self.assertTrue(fake.did("stop"), svc["actions"])

    def test_running_but_not_listening_is_reported(self):
        """④ 起来了但没有任何监听端口：listening=False 也要标出来（不是"全绿"）。"""
        self.write_unit("xrayls.service")
        fake = FakeSystemd("no_listen")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: []):
            svc = self.ki.converge_service("xray", "server")
        self.assertTrue(svc["enabled"])
        self.assertTrue(svc["running"])
        self.assertFalse(svc["listening"])
        self.assertFalse(svc["ok"])
        self.assertIn("没有任何监听端口", svc["detail"])
        self.assertIn("监听✗", self.ki.service_summary_text(svc))

    def test_listening_unknown_when_ss_missing(self):
        """判不了就是 None：不许伪造 True/False（前端渲染成「?」）。"""
        self.write_unit("xrayls.service")
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: None):
            svc = self.ki.converge_service("xray", "server")
        self.assertIsNone(svc["listening"])
        self.assertTrue(svc["ok"], "判不了不能算失败")
        self.assertIn("监听?", self.ki.service_summary_text(svc))

    def test_hy2_existing_instance_units_are_enabled(self):
        """HY2 多节点：**已存在的实例单元**要一起 enable（否则重启后节点都不起）。"""
        self.write_unit("hysteria-server.service")
        self.write_unit("hysteria-server@.service",
                        exec_start=self.bin + " server --config /etc/hysteria/%i.yaml")
        self.write_unit("hysteria-server@pcc-hy2.service",
                        exec_start=self.bin + " server --config /etc/hysteria/pcc-hy2.yaml")
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: [443]):
            svc = self.ki.converge_service("hysteria2", "server")
        self.assertEqual(svc["template"], "hysteria-server@.service")
        self.assertEqual(svc["instances"], ["hysteria-server@pcc-hy2.service"])
        enabled_targets = [c[1] for c in fake.did("enable")]
        self.assertIn("hysteria-server.service", enabled_targets)
        self.assertIn("hysteria-server@pcc-hy2.service", enabled_targets,
                      "实例单元必须一起 enable")
        self.assertNotIn("hysteria-server@.service", enabled_targets,
                         "模板不能被 enable（RN 上 systemd 直接拒绝）")
        # 模板/实例都不能拿来 start（没有实例名），只 start 主单元
        started = [c[1] for c in fake.did("start")]
        self.assertEqual(started, ["hysteria-server.service"])

    def test_hy2_template_without_instances_says_why_it_cannot_enable(self):
        """没有实例时：如实说明模板不能 enable，不假装已开机自启。"""
        self.write_unit("hysteria-server.service")
        self.write_unit("hysteria-server@.service")
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake), \
                mock.patch.object(self.ki, "listening_ports", lambda unit, pid=0: [443]):
            svc = self.ki.converge_service("hysteria2", "server")
        self.assertEqual(svc["instances"], [])
        self.assertTrue(any("模板" in a and "enable" in a for a in svc["actions"]),
                        svc["actions"])
        self.assertNotIn("hysteria-server@.service",
                         [c[1] for c in fake.did("enable")])

    def test_hy2_instance_running_counts_as_running(self):
        """主单元 failed 但实例在跑 = 正常（HY2 一个节点一个 unit），不能标成没跑。"""
        self.write_unit("hysteria-server.service")
        self.write_unit("hysteria-server@.service")
        self.write_unit("hysteria-server@pcc-hy2.service")
        fake = FakeSystemd("dies")          # 主单元起来就死

        def fake_show(*args, timeout=8.0):
            argv = tuple(a for a in args if a)
            if argv[:1] == ("show",):
                target = argv[1]
                if target == "hysteria-server@pcc-hy2.service":
                    return 0, "MainPID=777\nActiveState=active\nSubState=running"
                return 0, "MainPID=0\nActiveState=failed\nSubState=failed"
            if argv[:1] == ("is-active",):
                return 3, "failed"
            return fake(*args, timeout=timeout)

        with mock.patch.object(self.ki, "_systemctl", fake_show), \
                mock.patch.object(self.ki, "_journalctl", lambda *a, **k: "udp :443 in use"), \
                mock.patch.object(self.ki, "listening_ports",
                                  lambda unit, pid=0: [10000] if "pcc-hy2" in unit else []):
            svc = self.ki.converge_service("hysteria2", "server")
        self.assertTrue(svc["running"], svc)
        self.assertTrue(svc["listening"], svc)
        self.assertEqual(svc["listen_ports"], [10000])
        self.assertEqual(svc["active_units"], ["hysteria-server@pcc-hy2.service"])
        self.assertTrue(svc["ok"], svc)
        self.assertIn("实例在跑", " ".join(svc["actions"]))
        self.assertEqual(svc["detail"], "", "实例在跑就不该再挂着主单元的报错正文")

    def test_missing_unit_file_is_reported_with_reason(self):
        """装上去了却没有任何单元文件 → 不是"判不了"，是明确缺失（带建议）。"""
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake):
            svc = self.ki.converge_service("mihomo", "server")
        self.assertTrue(svc["judged"])
        self.assertFalse(svc["running"])
        self.assertFalse(svc["ok"])
        self.assertIn("没有生成 systemd 单元", svc["detail"])
        self.assertFalse(fake.did("start"), "没有单元就不要瞎 start")

    def test_exec_start_binary_missing_is_reported(self):
        """单元在但 ExecStart 指向的二进制没了（卸载到一半）→ 说清楚。"""
        self.write_unit("mihomo.service", exec_start=os.path.join(self.tmp, "gone"))
        fake = FakeSystemd("ok")
        with mock.patch.object(self.ki, "_systemctl", fake):
            svc = self.ki.converge_service("mihomo", "server")
        self.assertEqual(svc["exec_exists"], False)
        self.assertFalse(svc["running"])
        self.assertIn("不存在", svc["detail"])

    def test_no_systemd_is_not_judged_and_not_failed(self):
        """没有 systemd 的机器：judged=False，四态全是 None（不猜、不判失败）。"""
        with mock.patch.object(self.ki, "has_systemd", lambda: False):
            svc = self.ki.converge_service("xray", "server")
        self.assertFalse(svc["judged"])
        self.assertIsNone(svc["enabled"])
        self.assertIsNone(svc["running"])
        self.assertIsNone(svc["listening"])
        self.assertFalse(svc["ok"])
        self.assertIn("判不了", self.ki.service_summary_text(svc))

    def test_show_output_is_parsed_by_key_not_by_position(self):
        """回归：systemd 257 的 `--value` 返回**属性定义顺序**（MainPID 在前）。

        按位置解析会把 MainPID 当 ActiveState、把 "inactive" 当 PID（int() 失败 → 0），
        于是**四个内核全被判成"没在跑"**（RN 2026-12-08 实测）。
        """
        self.write_unit("mihomo.service")

        def fake_show(*args, timeout=8.0):
            argv = tuple(a for a in args if a)
            if argv[:1] == ("show",):
                # 真机 Key=Value 形状，故意把 MainPID 放第一行
                return 0, "MainPID=4242\nActiveState=active\nSubState=running"
            if argv[:1] == ("is-active",):
                return 0, "active"
            return 0, ""

        with mock.patch.object(self.ki, "_systemctl", fake_show):
            info = self.ki.unit_show("mihomo.service")
        self.assertEqual(info["active_state"], "active")
        self.assertEqual(info["sub_state"], "running")
        self.assertEqual(info["main_pid"], 4242)

    def test_show_falls_back_to_is_active_when_values_are_unkeyed(self):
        """万一拿到的是 `--value` 那种无键输出：不许按位置猜，退回 is-active。"""
        def fake_show(*args, timeout=8.0):
            argv = tuple(a for a in args if a)
            if argv[:1] == ("show",):
                return 0, "0\ninactive\ndead"      # 无键 → 无法判定
            if argv[:1] == ("is-active",):
                return 3, "inactive"
            return 0, ""

        with mock.patch.object(self.ki, "_systemctl", fake_show):
            info = self.ki.unit_show("mihomo.service")
        self.assertEqual(info["active_state"], "inactive")
        self.assertEqual(info["main_pid"], 0)

    def test_unit_candidates_cover_four_kernels(self):
        """四个内核都要有可收敛的单元（与 serviceops.UNITS 同一口径）。"""
        self.assertEqual(self.ki.unit_candidates("xray", "server"), ["xrayls.service"])
        self.assertEqual(self.ki.unit_candidates("mihomo", "server"), ["mihomo.service"])
        self.assertEqual(self.ki.unit_candidates("sing-box", "server"),
                         ["sing-box.service"])
        self.assertEqual(self.ki.unit_candidates("hysteria2", "server"),
                         ["hysteria-server.service", "hysteria-server@.service"])
        # 客户端角色不能串到服务端单元
        self.assertEqual(self.ki.unit_candidates("mihomo", "client"),
                         ["mihomo-client.service"])


class InstallStateReflectsServiceTests(ConvergeBase):
    """服务没跑起来时，安装任务的状态必须是 `degraded`（不是"成功"）。"""

    def _run(self, kernel: str, svc: dict) -> dict:
        run = self.ki.InstallRun("task-test", [kernel], "server", "tester")
        run.kernels[kernel].update({
            "mode": "exec", "script": "/bin/true", "argv": ["true"],
            "install_dir": self.tmp,
        })
        from pcc.readers import CoreReport
        rep = CoreReport(kernel, "server")
        rep.installed = True
        rep.engine_version = "9.9.9"
        rep.state_health = "ok"
        with mock.patch.object(self.ki, "_PROBES", {f"{kernel}.server": lambda: rep}), \
                mock.patch.object(self.ki.InstallRun, "_exec_noninteractive",
                                  lambda _self, *a, **kw: {"ok": True, "code": 0}), \
                mock.patch.object(self.ki, "converge_service",
                                  lambda *a, **kw: dict(svc)):
            run.run()
        return run.snapshot()

    def test_not_running_install_is_degraded(self):
        snap = self._run("sing-box", {
            "judged": True, "unit": "sing-box.service", "installed": True,
            "enabled": True, "running": False, "listening": False,
            "detail": "sing-box.service 没有稳定运行", "suggestion": "先初始化基础配置",
            "ok": False, "actions": ["start sing-box.service"]})
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "degraded", k)
        self.assertEqual(snap["state"], "degraded")
        self.assertIn("没有运行", k["message"])
        self.assertIn("建议", k["message"])
        self.assertEqual(k["service"]["running"], False)
        self.assertIn("已安装但没跑起来", snap["summary"]["text"])
        self.assertEqual(snap["summary"]["degraded"], 1)

    def test_no_enable_install_says_no_autostart(self):
        snap = self._run("hysteria2", {
            "judged": True, "unit": "hysteria-server.service", "installed": True,
            "enabled": False, "running": True, "listening": True,
            "detail": "开机自启没有生效", "suggestion": "先建一个节点再启动", "ok": False})
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "degraded")
        self.assertIn("没有开机自启", k["message"])

    def test_all_green_install_succeeds_with_four_state_message(self):
        snap = self._run("mihomo", {
            "judged": True, "unit": "mihomo.service", "installed": True,
            "enabled": True, "running": True, "listening": True, "ok": True,
            "detail": "", "suggestion": "", "actions": []})
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "succeeded")
        self.assertIn("开机自启✓", k["message"])
        self.assertIn("运行中✓", k["message"])
        self.assertIn("监听✓", k["message"])
        self.assertEqual(snap["state"], "succeeded")

    def test_unjudgeable_service_does_not_degrade(self):
        """没有 systemd 的机器上装了就是成功（不能因为"判不了"把四个都标红）。"""
        snap = self._run("xray", {"judged": False, "ok": False, "detail": "没有 systemd"})
        self.assertEqual(snap["kernels"][0]["state"], "succeeded")


if __name__ == "__main__":
    unittest.main()


class Hy2SampleConfigTests(ConvergeBase):
    """HY2 的服务级配置还是上游样例时，**不要**去启动它。

    2026-12-08 RN 实测：`/etc/hysteria/config.yaml` 是 `get.hy2.sh` 落地的样例
    （`# listen: :443` 被注释 + `your.domain.net`），于是 hysteria 用内置默认 :443
    启动，而 UDP 443 被 nginx 的 HTTP/3 占着：

        FATAL  failed to load server config
        {"error": "invalid config: listen: listen udp :443: bind: address already in use"}

    PCC 不替用户改 /etc/hysteria，所以只做两件事：判定 + 不启动 + 说清原因。
    """

    SAMPLE = ("# listen: :443\n\nacme:\n  domains:\n    - your.domain.net\n"
              "  email: your@email.com\n")

    GOOD = "listen: :44300\nacme:\n  domains:\n    - real.example.com\n"

    def _write_hysteria_conf(self, body: str) -> str:
        d = tempfile.mkdtemp(prefix="pcc-hy2conf-")
        path = os.path.join(d, "config.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def test_sample_config_is_detected(self):
        from pcc import batch
        path = self._write_hysteria_conf(self.SAMPLE)
        why = batch.hy2_sample_config_reason(path)
        self.assertIn("上游样例", why)
        self.assertIn("443", why)

    def test_real_config_is_not_flagged(self):
        from pcc import batch
        self.assertEqual(batch.hy2_sample_config_reason(
            self._write_hysteria_conf(self.GOOD)), "")

    def test_converge_skips_start_and_says_why(self):
        self.write_unit("hysteria-server.service")
        self.write_unit("hysteria-server@.service")
        self._write_hysteria_conf(self.SAMPLE)
        from pcc import batch
        fake = FakeSystemd(unit="hysteria-server.service")
        with mock.patch.object(self.ki, "_systemctl", fake), \
             mock.patch.object(batch, "hy2_sample_config_reason",
                               lambda *a, **k: batch_why()):
            out = self.ki.converge_service("hysteria2", "server")
        self.assertEqual(fake.did("start"), [], "样例配置上不许真的去启动单元")
        self.assertTrue(out["judged"])
        self.assertTrue(out["skipped_start"], out)
        self.assertIn("样例", out["skipped_start"])
        self.assertFalse(any(str(a).startswith("start ") for a in out["actions"]),
                         f"不该尝试启动：{out['actions']}")
        self.assertTrue(out["suggestion"])

    def test_converge_starts_when_config_is_real(self):
        self.write_unit("hysteria-server.service")
        self.write_unit("hysteria-server@.service")
        from pcc import batch
        fake = FakeSystemd(unit="hysteria-server.service")
        with mock.patch.object(self.ki, "_systemctl", fake), \
             mock.patch.object(batch, "hy2_sample_config_reason", lambda *a, **k: ""):
            out = self.ki.converge_service("hysteria2", "server")
        self.assertTrue(fake.did("start"), "配置正常时应该真的启动")
        self.assertEqual(out["skipped_start"], "")
        self.assertTrue(any(str(a).startswith("start hysteria-server.service")
                            for a in out["actions"]), out["actions"])


def batch_why():
    return ("服务配置 /etc/hysteria/config.yaml 还是上游样例："
            "没有生效的 listen 行（hysteria 会用内置默认 :443）")
