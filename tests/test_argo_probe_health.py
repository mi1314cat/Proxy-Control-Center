"""F-1：`probe_argo()` 在 `status` 读不到时的半可用语义（R3-A §1.5）。

真机现象（用户实测、我也复现过）：systemd 里 `argo-tunnel.service` 明明是
**active**，面板的 Argo 那一行却写「已停止」。根因在 `readers.probe_argo`：

    running = sdata.get("running")            # status 失败 → sdata 是 {}
    rep.service_status = "active" if running else "inactive"

`version` 成功、`status` 失败时 `running` 是 None → 落下 `inactive`。
于是"读不到"被画成了"已停止"，比"未知"更误导人。

契约要求（§1.5）：只有 `status` 读不到时 → `state_health` 半可用 +
`health_reason` 写清「argo status 读不到：<原因>」，**不许**写 inactive；
上一轮的 domain / last_error 也不许留着冒充这一次的读数。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import readers  # noqa: E402

#: 只认三种模式的假 kctl：normal / no-status / status-no-running / no-cloudflared
FAKE_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
MODE="${FAKE_ARGO_MODE:-normal}"
_a=()
for a in "$@"; do [ "$a" = "--json" ] || _a+=("$a"); done
emit(){ printf '%s\n' "$1"; }
cmd="${_a[0]:-}"
CF_JSON=true
[ "$MODE" = "no-cloudflared" ] && CF_JSON=false
case "$cmd" in
  version)
    emit "{\"ok\":true,\"code\":\"OK\",\"message\":\"argo version\",\"data\":{\"name\":\"argo\",\"version\":\"0.2.0\",\"schema\":1,\"unit\":\"argo-tunnel.service\",\"supervisor\":\"systemd\",\"cloudflared\":{\"installed\":$CF_JSON,\"path\":\"/opt/argo/bin/cloudflared\",\"version\":\"cloudflared version 2026.12.0\"}}}"
    ;;
  status)
    if [ "$MODE" = "no-status" ]; then printf 'argo: status unavailable\n' >&2; exit 1; fi
    if [ "$MODE" = "status-no-running" ]; then
      emit '{"ok":true,"code":"OK","message":"argo status","data":{"domain":"tunnel.example.com","mode":"quick"}}'
    else
      emit '{"ok":true,"code":"OK","message":"argo status","data":{"running":true,"domain":"tunnel.example.com","mode":"quick","stale":false,"reconnects":3,"uptime_s":120}}'
    fi
    ;;
  *) printf '{"ok":false,"code":"UNKNOWN","message":"unexpected"}\n'; exit 1 ;;
esac
exit 0
'''

#: 前端 `StatusPill` 把哪些值画成「已停止」—— 探测结果绝不能是这些
STOPPED_LOOKING = ("inactive", "dead", "disabled")


class _ProbeBase(unittest.TestCase):
    mode = "normal"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-r3a-probe-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "argo")
        os.makedirs(self.root, exist_ok=True)
        kctl = os.path.join(self.root, "kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write(FAKE_KCTL)
        os.chmod(kctl, 0o755)
        backup = {k: os.environ.get(k) for k in ("ARGO_ROOT", "ARGO_PREFIX", "FAKE_ARGO_MODE")}

        def restore():
            for k, v in backup.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["ARGO_ROOT"] = self.root
        os.environ.pop("ARGO_PREFIX", None)
        os.environ["FAKE_ARGO_MODE"] = self.mode

class NormalProbeTests(_ProbeBase):
    """对照组：status 读得到的时候仍然是 active + ok（别把 F-1 修成永远未知）。"""

    def test_status_ok_still_reads_running_and_domain(self):
        rep = readers.probe_argo()
        self.assertTrue(rep.installed)
        self.assertEqual(rep.service_status, "active")
        self.assertEqual(rep.domain, "tunnel.example.com")
        self.assertEqual(rep.state_health, readers.HEALTH_OK)


class StatusUnreadableTests(_ProbeBase):
    """F-1 的负向：`status` 坏掉，`version` 还好。"""

    mode = "no-status"

    def test_service_status_is_not_inactive(self):
        rep = readers.probe_argo()
        self.assertTrue(rep.installed)
        self.assertNotEqual(rep.service_status, "inactive",
                            "F-1：status 读不到 ≠ 隧道已停止")
        self.assertEqual(rep.service_status, "",
                         "读不到就留空（前端画「未知」），不编一个状态")
        self.assertNotIn(rep.service_status, STOPPED_LOOKING)

    def test_state_health_is_half_installed_with_a_reason(self):
        rep = readers.probe_argo()
        self.assertEqual(rep.state_health, readers.HEALTH_HALF)
        self.assertTrue(rep.health_reason, "半可用必须有一句原因")
        self.assertIn("argo status 读不到", rep.health_reason)

    def test_no_stale_domain_or_error_is_faked(self):
        rep = readers.probe_argo()
        self.assertEqual(rep.domain, "", "domain 不许拿上一次的读数冒充这一次")
        self.assertEqual(rep.last_error, "")
        self.assertTrue(rep.note, "要给一句下一步看哪里（systemd 单元才是事实）")
        self.assertIn("systemd", rep.note)

    def test_version_block_still_reports_what_it_can(self):
        """半可用不代表什么都不说：版本与 cloudflared 仍是真读数。"""
        rep = readers.probe_argo()
        self.assertEqual(rep.project_version, "0.2.0")
        self.assertIn("2026.12.0", rep.engine_version)


class StatusWithoutRunningTests(_ProbeBase):
    """status 回了、但没有 `running` 字段（老版本/半截回执）—— 同样不许写 inactive。"""

    mode = "status-no-running"

    def test_missing_running_field_is_unknown_not_stopped(self):
        rep = readers.probe_argo()
        self.assertEqual(rep.service_status, "")
        self.assertEqual(rep.state_health, readers.HEALTH_HALF)
        self.assertIn("running", rep.health_reason)


class CloudflaredMissingTests(_ProbeBase):
    """回归：装了 argo 没装 cloudflared → 半可用 + 原因里点名 cloudflared。"""

    mode = "no-cloudflared"

    def test_missing_cloudflared_is_half_installed(self):
        rep = readers.probe_argo()
        self.assertEqual(rep.state_health, readers.HEALTH_HALF)
        self.assertIn("cloudflared", rep.health_reason)


if __name__ == "__main__":
    unittest.main()
