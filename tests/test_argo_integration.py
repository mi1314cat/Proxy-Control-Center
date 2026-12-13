"""Argo（隧道管理）与 PCC 的对接测试 —— **能力驱动、不假成功**。

用户要求："PCC 侧一定要完美地去兼容" Argo。这份测试钉住的正是"兼容"的含义：
  1. **探测**：argo 没装就 `installed=false`（不编读数）；装了就读出
     `state/domain/last_error`，与四个内核同构地落进 `cores` 行；
  2. **动作面**：`manifests/projects/argo.json` 的 argv 形状（位置参数 + `--json`），
     风险级与"要不要确认"的口径；token **不进 argv**（走环境变量）；
  3. **MCP**：四个 `pcc.tunnel.*` 工具按 scope 裁剪；argo 未安装 / 未声明能力时
     **如实拒绝**（409），而不是回一个"成功"；
  4. **分发**：`vendor/argo/` 是**整棵树**（kctl.sh + lib/ + panel/），落点逐文件
     sha256 比对、有 `.bak`、失败只 warn；`sync_vendor_kctl.sh` 认 argo 仓库；
  5. **confirm**：`sync:argo` / `start:argo:<mode>` 必须原样回显。

不碰真实系统：全部用临时目录里的假 argo 安装树（假 kctl），不起 cloudflared、
不装 argo、不写 /opt、不写 /var/lib/argo。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions, api_mcp, api_tunnel, inventory, kctldist  # noqa: E402
from pcc import mcp, mcp_tools, readers, tunnel, util  # noqa: E402
from pcc import spec as pccspec  # noqa: E402

REAL_MANIFESTS = os.path.join(ROOT, "manifests")
ARGO_MANIFEST = os.path.join(REAL_MANIFESTS, "projects", "argo.json")
VENDOR_ARGO = os.path.join(ROOT, "vendor", "argo")


# --------------------------------------------------------------------------- 假 kctl
#: 假 argo kctl：只回单行 JSON 信封，行为由 `FAKE_ARGO_MODE` 决定。
#:  - full           ← 全能力可用（假 cloudflared 已装）
#:  - no-cloudflared ← cloudflared 未装 → tunnel.start 如实 supported=false + reason
#:  - broken         ← kctl 在但跑不起来（stderr + exit 1，无 JSON）
#: `FAKE_ARGV_LOG` 会把每次调用的 argv 追加进去（测试用它证明 token 没进 argv）。
FAKE_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
MODE="${FAKE_ARGO_MODE:-full}"
[ -n "${FAKE_ARGV_LOG:-}" ] && printf '%s\n' "$*" >>"$FAKE_ARGV_LOG"
if [ "$MODE" = "broken" ]; then printf 'argo: boom\n' >&2; exit 1; fi
JSON=0; _args=()
for a in "$@"; do if [ "$a" = "--json" ]; then JSON=1; else _args+=("$a"); fi; done
set -- "${_args[@]:-}"
emit() { printf '%s\n' "$1"; }
CF=1; START=1; REASON=""; STARTJSON=true
if [ "$MODE" = "no-cloudflared" ]; then
  CF=0; START=0; STARTJSON=false; REASON=',"reason":"cloudflared 未安装（跑 install.sh）"'
fi
if [ "$CF" = "1" ]; then
  CFJSON='{"installed":true,"path":"/usr/local/bin/cloudflared","version":"2026.1.0"}'
  CFVER='2026.1.0'
else
  CFJSON='{"installed":false,"path":null,"version":null}'
  CFVER=''
fi
case "${1:-}" in
  version)
    emit "{\"ok\":true,\"code\":\"OK\",\"message\":\"argo version\",\"data\":{\"version\":\"0.9.9\",\"schema\":1,\"unit\":\"argo-tunnel.service\",\"supervisor\":\"systemd\",\"cloudflared\":$CFJSON},\"meta\":{\"schema\":1,\"project\":\"argo\"}}"
    exit 0 ;;
  capabilities)
    emit "{\"ok\":true,\"code\":\"OK\",\"message\":\"argo capabilities\",\"data\":{\"supervisor\":\"systemd\",\"unit_installed\":true,\"cloudflared\":$CFJSON,\"commands\":{\"tunnel.start\":{\"supported\":$STARTJSON,\"since\":1,\"modes\":[\"quick\",\"named\"]$REASON},\"tunnel.stop\":{\"supported\":true,\"since\":1},\"tunnel.restart\":{\"supported\":true,\"since\":1},\"tunnel.domain\":{\"supported\":true,\"since\":1},\"tunnel.sync\":{\"supported\":true,\"since\":1,\"target\":\"pcc-subscription\"},\"tunnel.rollback\":{\"supported\":true,\"since\":1},\"tunnel.journal\":{\"supported\":true,\"since\":1,\"keep\":200},\"status\":{\"supported\":true,\"since\":1}}},\"meta\":{\"schema\":1,\"project\":\"argo\"}}"
    exit 0 ;;
  status)
    emit "{\"ok\":true,\"code\":\"OK\",\"message\":\"argo status\",\"data\":{\"running\":true,\"mode\":\"quick\",\"domain\":\"tunnel.example.com\",\"domain_age_s\":120,\"stale\":false,\"uptime_s\":600,\"reconnects\":2,\"unit_state\":\"active\",\"port\":8080,\"pid\":4242,\"next_retry_in\":0,\"last_error\":{\"code\":\"\",\"message\":\"\",\"ts\":\"\"},\"sync\":{\"target\":\"pcc-subscription\",\"updated_at\":\"2026-12-09T10:00:00Z\",\"domain\":\"tunnel.example.com\",\"path\":\"/var/lib/argo/subscription/argo-domain.json\"}},\"meta\":{\"schema\":1,\"project\":\"argo\"}}"
    exit 0 ;;
  tunnel)
    case "${2:-}" in
      start)
        emit "{\"ok\":true,\"code\":\"OK\",\"message\":\"tunnel started\",\"data\":{\"mode\":\"quick\",\"running\":true,\"supervisor\":\"systemd\",\"domain\":\"tunnel.example.com\",\"port\":8080,\"domain_changed\":true,\"synced\":true,\"argv\":\"$*\",\"token_env\":\"${ARGO_TUNNEL_TOKEN:-}\"}}"
        exit 0 ;;
      stop)
        emit '{"ok":true,"code":"OK","message":"tunnel stopped","data":{"running":false,"unit_state":"inactive","previous_pid":4242}}'
        exit 0 ;;
      restart)
        emit '{"ok":true,"code":"OK","message":"tunnel restarted","data":{"running":true,"restarted":true,"domain":"tunnel.example.com"}}'
        exit 0 ;;
      domain)
        emit '{"ok":true,"code":"OK","message":"argo domain","data":{"available":true,"domain":"tunnel.example.com","url":"https://tunnel.example.com","running":true}}'
        exit 0 ;;
      sync)
        emit '{"ok":true,"code":"OK","message":"subscription synced","data":{"synced":true,"changed":false,"domain":"tunnel.example.com","target":"pcc-subscription","path":"/var/lib/argo/subscription/argo-domain.json","previous_domain":"old.example.com","updated_at":"2026-12-09T10:00:00Z"}}'
        exit 0 ;;
    esac ;;
  journal)
    emit '{"ok":true,"code":"OK","message":"argo journal","data":{"keep":200,"total":2,"count":1,"events":[{"ts":"2026-12-09T10:00:00Z","event":"domain_changed","from":"old.example.com","to":"tunnel.example.com"}]}}'
    exit 0 ;;
esac
emit "{\"ok\":false,\"code\":\"UNSUPPORTED\",\"message\":\"fake argo: 不支持 $*\"}"
exit 3
'''


class ArgoSandbox(unittest.TestCase):
    """临时 argo 安装树（假 kctl）+ 环境变量隔离。"""

    mode = "full"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "opt-argo")
        os.makedirs(self.root)
        self.argv_log = os.path.join(self.tmp, "argv.log")
        self._write_kctl(FAKE_KCTL)
        self._env_backup = {k: os.environ.get(k) for k in
                            ("ARGO_ROOT", "ARGO_PREFIX", "ARGO_STATE_DIR",
                             "FAKE_ARGO_MODE", "FAKE_ARGV_LOG")}
        self._set_env("ARGO_ROOT", self.root)
        self._set_env("ARGO_PREFIX", "")
        self._set_env("ARGO_STATE_DIR", os.path.join(self.tmp, "state"))
        self._set_env("FAKE_ARGO_MODE", self.mode)
        self._set_env("FAKE_ARGV_LOG", self.argv_log)
        self.addCleanup(self._restore_env)

    def _set_env(self, key: str, value: str) -> None:
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)

    def _restore_env(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _write_kctl(self, text: str, name: str = "kctl.sh") -> str:
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)
        return path

    def calls(self) -> list[str]:
        if not os.path.isfile(self.argv_log):
            return []
        with open(self.argv_log, encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip()]


# =========================================================================== 1. 探测
class ProbeTests(ArgoSandbox):
    def test_probe_is_registered_like_the_kernels(self):
        """PROBES 里必须有 ("argo","server")：`core.status`/清点/落库才看得见它。"""
        self.assertIn(("argo", "server"), readers.PROBES)
        self.assertIs(readers.PROBES[("argo", "server")], readers.probe_argo)

    def test_not_installed_reports_false_and_nothing_else(self):
        """没装 = `installed=false`，其余字段留空：**不猜**在跑/域名。"""
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        rep = readers.probe_argo()
        self.assertFalse(rep.installed)
        d = rep.to_dict()
        self.assertFalse(d["installed"])
        self.assertIsNone(d["domain"])
        self.assertIsNone(d["service_status"])
        self.assertIsNone(d["last_error"])
        self.assertIsNone(d["engine_version"])
        self.assertEqual(d["project_id"], "argo")
        self.assertEqual(d["state_health"], "unknown")
        self.assertEqual(d["node_count"], 0)

    def test_full_install_reads_state_domain_and_cloudflared(self):
        rep = readers.probe_argo()
        d = rep.to_dict()
        self.assertTrue(d["installed"])
        self.assertEqual(d["service_status"], "active")
        self.assertEqual(d["domain"], "tunnel.example.com")
        self.assertEqual(d["engine_version"], "2026.1.0")   # cloudflared 版本
        self.assertEqual(d["project_version"], "0.9.9")     # argo 项目版本
        self.assertEqual(d["unit"], "argo-tunnel.service")
        self.assertEqual(d["install_dir"], self.root)
        self.assertEqual(d["state_health"], "ok")
        self.assertIn("tunnel.example.com", d["status_note"] or "")

    def test_cloudflared_missing_is_half_installed_not_ok(self):
        """装了 argo、没装 cloudflared：安装不完整 → half_installed + 原因。"""
        os.environ["FAKE_ARGO_MODE"] = "no-cloudflared"
        d = readers.probe_argo().to_dict()
        self.assertTrue(d["installed"])
        self.assertEqual(d["state_health"], "half_installed")
        self.assertIn("cloudflared", d["health_reason"] or "")
        self.assertIsNone(d["engine_version"])
        # 能力表也必须如实：tunnel.start 不可用，且带 argo 自己给的 reason
        spec = tunnel.support("start")
        self.assertFalse(spec["supported"])
        self.assertIn("cloudflared", spec.get("reason") or "")

    def test_broken_kctl_is_visible_not_silently_ok(self):
        """kctl 在但跑不起来 = 半安装（不是"已安装正常"）。"""
        os.environ["FAKE_ARGO_MODE"] = "broken"
        d = readers.probe_argo().to_dict()
        self.assertTrue(d["installed"])
        self.assertEqual(d["state_health"], "half_installed")
        self.assertIn("跑不起来", d["health_reason"] or "")
        self.assertTrue(d["last_error"])

    def test_inventory_persists_domain_into_cores_row(self):
        """`cores` 行模型同构：argo 的 domain 落库，`/api/cores` 与 MCP 都能读。"""
        from pcc.db import Database
        db = Database(os.path.join(self.tmp, "pcc.db"))
        db.init()
        now = time.time()
        host = {"id": "local", "name": "local", "kind": "local", "enabled": 1,
                "transport": "local", "created_at": now, "updated_at": now}
        db.insert("hosts", host)          # cores.host_id 有外键
        ctx = type("Ctx", (), {"db": db})()
        rep = readers.probe_argo().to_dict()
        counts = inventory.persist_snapshot(
            ctx, host, {"cores": [rep], "nodes": [], "enumerated": [],
                        "certs": [], "system": {}})
        self.assertEqual(counts["cores"], 1)
        row = db.q1("SELECT * FROM cores WHERE project_id='argo'")
        self.assertEqual(row["domain"], "tunnel.example.com")
        self.assertEqual(row["installed"], 1)
        # 四个内核没有 domain → NULL（字段在，语义不串）
        db.insert("cores", {"host_id": "local", "project_id": "xray", "role": "server",
                            "installed": 1, "node_count": 0})
        xray = db.q1("SELECT domain FROM cores WHERE project_id='xray'")
        self.assertIsNone(xray["domain"])


class CoreStatusShowsArgoTests(unittest.TestCase):
    """`pcc.core.status` / `/api/cores` 必须能看到一条"Argo 隧道"：
    installed / state / domain / last_error 与四内核同构（这是用户点名要的口径）。"""

    def setUp(self):
        from pcc.db import Database
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-core-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        now = time.time()
        self.db.insert("hosts", {"id": "local", "name": "local", "kind": "local",
                                 "enabled": 1, "created_at": now, "updated_at": now})
        self.db.insert("cores", {
            "host_id": "local", "project_id": "argo", "role": "server",
            "installed": 1, "service_status": "active",
            "domain": "tunnel.example.com", "node_count": 0,
            "last_error": "DOMAIN_TIMEOUT 曾超时一次", "last_check": now,
            "state_health": "ok",
        })
        self.ctx = type("Ctx", (), {"db": self.db})()

    def test_core_status_row_carries_domain_and_error(self):
        ro = {"id": "mcp_test", "name": "tester", "scopes": json.dumps(["ro"])}
        out = mcp_tools.core_status(self.ctx, {"project_id": "argo"}, ro)
        self.assertEqual(out["total"], 1)
        row = out["cores"][0]
        self.assertEqual(row["project_id"], "argo")
        self.assertEqual(row["installed"], 1)
        self.assertEqual(row["service_status"], "active")     # state
        self.assertEqual(row["domain"], "tunnel.example.com")
        self.assertEqual(row["last_error"], "DOMAIN_TIMEOUT 曾超时一次")
        # 白名单：仍然不回安装路径
        self.assertNotIn("install_dir", json.dumps(out, ensure_ascii=False))

    def test_api_cores_public_shape_includes_domain(self):
        from pcc.api_system import _core_public
        row = self.db.q1("SELECT * FROM cores WHERE project_id='argo'")
        pub = _core_public(row)
        self.assertEqual(pub["domain"], "tunnel.example.com")
        self.assertTrue(pub["installed"])


# =========================================================================== 2. manifest
class ManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(ARGO_MANIFEST, encoding="utf-8") as fh:
            cls.raw = json.load(fh)
        cls.reg = actions.Registry(REAL_MANIFESTS)
        cls.proj = cls.reg.project("argo")
        if cls.proj is None:
            raise AssertionError(cls.reg.errors)

    def test_project_shape(self):
        p = self.raw["project"]
        self.assertEqual(p["id"], "argo")
        self.assertEqual(p["kind"], "tunnel")       # 非内核：节点列表不会混进 argo
        self.assertEqual(p["roles"]["server"]["install_dir"], "/opt/argo")
        self.assertEqual(p["roles"]["server"]["service_name"], "argo-tunnel.service")
        self.assertFalse(p["roles"]["client"]["supported"])
        self.assertEqual(self.proj.kind, "tunnel")

    def test_action_ids_and_exec_shapes(self):
        expected = {
            "tunnel.start": "argv", "tunnel.stop": "argv",
            "tunnel.restart": "argv", "tunnel.sync": "argv",
            "tunnel.domain": "argv", "tunnel.status": "argv",
            "tunnel.journal": "argv", "tunnel.rollback": "argv",
            "tunnel.route.static": "argv",
            # R3-A（2026-12-12）：多隧道/挂载/ingress 动作。argo 的 kctl 早就有
            # `route add|remove` 与 `tunnel attach`，这里把它们登记成 PCC 动作。
            "route.add": "argv", "route.remove": "argv",
            "tunnel.attach.node": "argv", "tunnel.attach.service": "argv",
            "argo.install": "argv", "argo.uninstall": "argv",
            # R5-S（2026-12-12）：内核发布版同步动作。它挂在五个项目上（四内核 + argo），
            # 但同步本身是**全量**的（一次对齐四内核 + argo），所以这里也有一条。
            "core.sync_vendor": "builtin",
            "panel.open": "pty", "system.ping": "builtin", "system.diag": "builtin",
        }
        got = {a.id: a.exec.get("kind") for a in self.proj.actions()}
        self.assertEqual(got, expected)
        for a in self.proj.actions():
            if a.exec.get("kind") != "argv":
                continue
            # kctl 是唯一入口，落点来自安装根；每个 argv 动作都以 --json 结尾
            if a.id.startswith("argo.install") or a.id.startswith("argo.uninstall"):
                continue          # 这两个走 install.sh，不是 kctl
            self.assertEqual(a.exec["program"], "{_install_dir}/kctl.sh")
            self.assertEqual(a.exec["args"][-1], "--json",
                             f"{a.id} 的 argv 必须以 --json 结尾")
            self.assertTrue(a.exec["args"])

    def test_risk_levels_and_confirm(self):
        """风险级 + 要不要确认（PCC 的口径：会断流/改公网入口 → 要确认）。"""
        risk = {a.id: a.risk for a in self.proj.actions()}
        confirm = {a.id: a.requires_confirm for a in self.proj.actions()}
        self.assertEqual(risk["tunnel.start"], "medium")
        self.assertEqual(risk["tunnel.restart"], "medium")
        self.assertEqual(risk["tunnel.sync"], "medium")
        self.assertEqual(risk["tunnel.stop"], "low")
        self.assertEqual(risk["tunnel.domain"], "low")
        self.assertEqual(risk["tunnel.status"], "low")
        # start/restart 会短暂断流（且 start 会重写公网入口）→ 确认；
        # sync 幂等 + argo 自己会保留上一份快照 → 不确认；stop 可逆 → 不确认。
        self.assertTrue(confirm["tunnel.start"])
        self.assertTrue(confirm["tunnel.restart"])
        self.assertFalse(confirm["tunnel.sync"])
        self.assertFalse(confirm["tunnel.stop"])

    def test_start_argv_expansion_keeps_token_out_of_argv(self):
        act = self.proj.action("tunnel.start")
        spec = pccspec.ActionSpec("argo", act.raw)
        params = dict(mode="named", token="tok-SECRET-123", name="default",
                      domain="tunnel.example.com", port=8080,
                      proto="http2", timeout=45)
        clean = pccspec.validate_params(spec, params)
        argv, env, cwd = pccspec.build_argv(spec, {**clean, "_install_dir": "/opt/argo"})
        self.assertEqual(argv[0], "/opt/argo/kctl.sh")
        self.assertEqual(argv[1:3], ["tunnel", "start"])
        self.assertIn("--tunnel", argv)
        self.assertEqual(argv[argv.index("--tunnel") + 1], "named")
        self.assertEqual(argv[argv.index("--domain") + 1], "tunnel.example.com")
        self.assertIn("--json", argv)
        # ★ 凭据不落在 argv（进程列表可见）：只经环境变量交给 kctl
        self.assertFalse(any("SECRET" in a for a in argv))
        self.assertEqual(env.get("ARGO_TUNNEL_TOKEN"), "tok-SECRET-123")
        self.assertIsNone(cwd)

    def test_param_validation(self):
        act = self.proj.action("tunnel.start")
        spec = pccspec.ActionSpec("argo", act.raw)
        with self.assertRaises(Exception):
            pccspec.validate_params(spec, {"mode": "sidecar"})      # enum 外
        with self.assertRaises(Exception):
            pccspec.validate_params(spec, {"bogus": 1})             # 未知参数
        with self.assertRaises(Exception):
            pccspec.validate_params(spec, {"port": 70000})          # 端口越界
        # R3-A：`port` 按契约 §1.3 标了 required（必须给一个要暴露的端口），
        # 所以这里带上端口再看其余参数的默认值。
        clean = pccspec.validate_params(spec, {"port": 8080})
        self.assertEqual(clean["mode"], "quick")
        # spec.validate_params 不转型默认值（面板会传字符串）→ 只断言"落到了 8080"
        self.assertEqual(str(clean["port"]), "8080")
        self.assertEqual(str(clean["timeout"]), "45")

    def test_non_kernel_project_is_not_a_node_source(self):
        """argo 是隧道：`/api/nodes` 只查 kind=kernel，绝不把 argo 当节点来源。"""
        kernels = {p.id for p in self.reg.projects() if p.kind == "kernel"}
        self.assertNotIn("argo", kernels)
        self.assertIn("argo", {p.id for p in self.reg.projects()})


# =========================================================================== 3. 能力门控
class CapabilityGateTests(ArgoSandbox):
    def test_support_reflects_the_capability_table(self):
        caps = tunnel.capabilities()
        self.assertTrue(caps["ok"])
        for op in ("start", "stop", "restart", "domain", "sync"):
            self.assertTrue(tunnel.support(op, caps)["supported"], op)
        # 未安装：连 capabilities 都没有 → 一律不支持，且能说清原因
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        self.assertFalse(tunnel.support("start")["supported"])

    def test_run_refuses_when_not_installed(self):
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        with self.assertRaises(tunnel.Unsupported) as cm:
            tunnel.run("start", mode="quick")
        self.assertEqual(cm.exception.code, "not_installed")
        self.assertIn("install.sh", str(cm.exception))

    def test_run_refuses_when_capability_is_false(self):
        os.environ["FAKE_ARGO_MODE"] = "no-cloudflared"
        with self.assertRaises(tunnel.Unsupported) as cm:
            tunnel.run("start", mode="quick")
        self.assertFalse(cm.exception.code == "ok")
        self.assertIn("cloudflared", str(cm.exception))

    def test_invalid_params_are_rejected_before_argo(self):
        with self.assertRaises(tunnel.Invalid):
            tunnel.run("start", mode="sidecar")
        with self.assertRaises(tunnel.Invalid):
            tunnel.run("start", mode="quick", port="70000")
        with self.assertRaises(tunnel.Invalid):
            tunnel.run("start", mode="quick", timeout="abc")

    def test_status_is_read_only_and_honest(self):
        doc = tunnel.status(journal=3)
        self.assertTrue(doc["installed"])
        self.assertEqual(doc["state"], "running")
        self.assertEqual(doc["domain"], "tunnel.example.com")
        self.assertEqual(doc["url"], "https://tunnel.example.com")
        self.assertEqual(doc["mode"], "quick")
        self.assertEqual(doc["reconnects"], 2)
        self.assertTrue(doc["sync"]["updated_at"].startswith("2026-12-09"))
        self.assertEqual(len(doc["journal"]), 1)
        self.assertEqual(doc["supported"]["start"]["supported"], True)
        # 只读：所有调用都是 capabilities/version/status/journal
        verbs = {c.split()[0] for c in self.calls() if c}
        self.assertTrue(verbs <= {"version", "capabilities", "status", "journal"}, verbs)

    def test_broken_kctl_env_is_reported_not_blank(self):
        os.environ["FAKE_ARGO_MODE"] = "broken"
        doc = tunnel.status()
        self.assertTrue(doc["installed"])
        self.assertEqual(doc["state"], "unknown")
        self.assertTrue(doc["reason"])


# =========================================================================== 4. MCP
class _McpCtx:
    """MCP 工具只用到 ctx.db（这次测试里几乎不用），给个空壳即可。"""

    def __init__(self):
        self.db = type("DB", (), {"insert": staticmethod(lambda *a, **k: None),
                                  "q": staticmethod(lambda *a, **k: []),
                                  "q1": staticmethod(lambda *a, **k: None)})()


def _token(scopes: list[str]) -> dict:
    return {"id": "mcp_test", "name": "tester",
            "scopes": json.dumps(scopes)}


class McpTests(ArgoSandbox):
    def setUp(self):
        super().setUp()
        self.ctx = _McpCtx()
        self.ro = _token(["ro"])
        self.rw = _token(["rw"])

    def test_tools_registered_with_expected_scopes(self):
        api_mcp.TOOLS.clear()
        self.addCleanup(api_mcp.TOOLS.clear)
        api_mcp._register_read_only_tools()
        self.assertEqual(api_mcp.TOOLS["pcc.tunnel.status"]["scope"], mcp.SCOPE_RO)
        for name in ("pcc.tunnel.sync", "pcc.tunnel.start", "pcc.tunnel.stop"):
            self.assertEqual(api_mcp.TOOLS[name]["scope"], mcp.SCOPE_RW, name)
        # 隧道只装在服务端：客户端实例的 tools/list 里不该出现它们
        self.assertEqual(api_mcp.TOOLS["pcc.tunnel.status"]["roles"], ("server",))

    def test_scope_trimming_hides_write_tools_from_ro(self):
        api_mcp.TOOLS.clear()
        self.addCleanup(api_mcp.TOOLS.clear)
        api_mcp._register_read_only_tools()
        ro_names = {t["name"] for t in api_mcp._tools_for(self.ro)}
        rw_names = {t["name"] for t in api_mcp._tools_for(self.rw)}
        self.assertIn("pcc.tunnel.status", ro_names)
        self.assertNotIn("pcc.tunnel.sync", ro_names)
        self.assertNotIn("pcc.tunnel.start", ro_names)
        self.assertNotIn("pcc.tunnel.stop", ro_names)
        for name in ("pcc.tunnel.sync", "pcc.tunnel.start", "pcc.tunnel.stop"):
            self.assertIn(name, rw_names)

    def test_status_tool_is_honest_when_not_installed(self):
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        out = mcp_tools.tunnel_status(self.ctx, {}, self.ro)
        self.assertFalse(out["installed"])
        self.assertEqual(out["state"], "not-installed")
        self.assertTrue(out["reason"])
        # 字段白名单：MCP 不回安装路径
        self.assertNotIn("kctl", out)

    def test_status_tool_reports_domain_without_paths(self):
        out = mcp_tools.tunnel_status(self.ctx, {"journal": 2}, self.ro)
        self.assertEqual(out["domain"], "tunnel.example.com")
        self.assertEqual(out["running"], True)
        self.assertNotIn("kctl", out)
        self.assertNotIn("path", out.get("sync") or {})
        self.assertNotIn("path", out.get("cloudflared") or {})

    def test_start_requires_mode_scoped_confirm(self):
        with self.assertRaises(util.ApiError) as cm:
            mcp_tools.tunnel_start(self.ctx, {"mode": "quick"}, self.rw)
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("start:argo:quick", cm.exception.message)
        # 形态对、模式不对也必须拒绝（不能拿 quick 的 confirm 去开 named）
        with self.assertRaises(util.ApiError):
            mcp_tools.tunnel_start(
                self.ctx, {"mode": "named", "confirm": "start:argo:quick"}, self.rw)
        with self.assertRaises(util.ApiError):
            mcp_tools.tunnel_start(self.ctx, {"mode": "sidecar",
                                              "confirm": "start:argo:sidecar"}, self.rw)
        out = mcp_tools.tunnel_start(
            self.ctx, {"mode": "quick", "confirm": "start:argo:quick"}, self.rw)
        self.assertTrue(out["ok"])
        self.assertEqual(out["domain"], "tunnel.example.com")
        self.assertEqual(out["mode"], "quick")

    def test_start_passes_token_via_env_not_argv(self):
        out = mcp_tools.tunnel_start(
            self.ctx, {"mode": "named", "token": "tok-SECRET-123",
                       "domain": "tunnel.example.com",
                       "confirm": "start:argo:named"}, self.rw)
        self.assertTrue(out["ok"])
        # 假 kctl 把 argv 与环境变量都回在 data 里：token 只应出现在环境变量里
        raw = tunnel.run("start", mode="named", token="tok-SECRET-123")
        data = raw.get("data") or {}
        self.assertEqual(data.get("token_env"), "tok-SECRET-123")
        self.assertNotIn("SECRET", str(data.get("argv") or ""))
        start = [c for c in self.calls() if c.startswith("tunnel start")]
        self.assertTrue(start, self.calls())
        self.assertFalse(any("SECRET" in a for a in start))
        # 回复里也不回显 token
        self.assertNotIn("SECRET", json.dumps(out, ensure_ascii=False))

    def test_sync_requires_echoed_confirm(self):
        with self.assertRaises(util.ApiError) as cm:
            mcp_tools.tunnel_sync(self.ctx, {}, self.rw)
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("sync:argo", cm.exception.message)
        with self.assertRaises(util.ApiError):
            mcp_tools.tunnel_sync(self.ctx, {"confirm": "sync:mihomo"}, self.rw)
        out = mcp_tools.tunnel_sync(self.ctx, {"confirm": "sync:argo"}, self.rw)
        self.assertTrue(out["ok"])
        self.assertEqual(out["domain"], "tunnel.example.com")
        self.assertEqual(out["target"], "pcc-subscription")
        # 订阅文件路径不下发给 Agent
        self.assertNotIn("path", out)

    def test_stop_is_rw_and_idempotent_report(self):
        out = mcp_tools.tunnel_stop(self.ctx, {}, self.rw)
        self.assertTrue(out["ok"])
        self.assertFalse(out["running"])
        self.assertEqual(out["previous_pid"], 4242)

    def test_write_tools_refuse_when_capability_missing(self):
        os.environ["FAKE_ARGO_MODE"] = "no-cloudflared"
        with self.assertRaises(util.ApiError) as cm:
            mcp_tools.tunnel_start(
                self.ctx, {"mode": "quick", "confirm": "start:argo:quick"}, self.rw)
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("cloudflared", cm.exception.message)

    def test_write_tools_refuse_when_not_installed(self):
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        for fn, args in ((mcp_tools.tunnel_start,
                          {"mode": "quick", "confirm": "start:argo:quick"}),
                         (mcp_tools.tunnel_sync, {"confirm": "sync:argo"}),
                         (mcp_tools.tunnel_stop, {})):
            with self.assertRaises(util.ApiError) as cm:
                fn(self.ctx, args, self.rw)
            self.assertEqual(cm.exception.status, 409)
            self.assertEqual(cm.exception.code, "not_installed")


# =========================================================================== 5. HTTP
class _HttpCtx:
    def __init__(self):
        from pcc.actions import Registry
        self.reg = Registry(REAL_MANIFESTS)
        self.db = None
        self.hub = None
        self.probes = {}


class HttpTests(ArgoSandbox):
    def _get(self, path: str) -> dict:
        from pcc.web import App, Request, Router
        router = Router()
        api_tunnel.register(router, _HttpCtx())

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                return None

            def check_csrf(self, req):
                return None

        app = App(router, _Auth())
        req = Request()
        req.method = "GET"
        req.path = path
        req.query = {}
        req.body = b""
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        body = getattr(resp, "body", b"") or {}
        return body if isinstance(body, dict) else json.loads(body.decode() or "{}")

    def test_status_endpoint_reports_installed(self):
        doc = self._get("/api/tunnel/status")
        self.assertTrue(doc["installed"])
        self.assertEqual(doc["domain"], "tunnel.example.com")
        self.assertEqual(doc["state"], "running")
        self.assertIn("manifest", doc["actions"])
        self.assertEqual(doc["subscription"]["target"], "pcc-subscription")

    def test_status_endpoint_is_honest_when_absent(self):
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")
        doc = self._get("/api/tunnel/status")
        self.assertFalse(doc["installed"])
        self.assertEqual(doc["state"], "not-installed")
        self.assertIsNone(doc["domain"])
        self.assertTrue(doc["reason"])

    def test_journal_endpoint(self):
        doc = self._get("/api/tunnel/journal")
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["count"], 1)
        self.assertEqual(doc["events"][0]["event"], "domain_changed")


# =========================================================================== 6. kctldist 整目录
class TreeDistSandbox(unittest.TestCase):
    """临时目录 + 假 argo 仓库：vendor/argo 整棵树 → manifest 里的安装根。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-dist-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifests = os.path.join(self.tmp, "manifests")
        self.vendor_kctl = os.path.join(self.tmp, "vendor", "kctl")
        self.vendor_argo = os.path.join(self.tmp, "vendor", "argo")
        self.install = os.path.join(self.tmp, "opt", "argo")
        os.makedirs(self.vendor_kctl)
        self._make_manifests()
        self._make_vendor()

    # ---- 构造 ----------------------------------------------------------
    def _make_manifests(self):
        """真实 manifest 复制一份，把 argo 的 install_dir 改到临时树里。"""
        dst = os.path.join(self.manifests, "projects")
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(os.path.join(REAL_MANIFESTS, "projects"))):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(REAL_MANIFESTS, "projects", name),
                      encoding="utf-8") as fh:
                doc = json.load(fh)
            pid = (doc.get("project") or {}).get("id")
            for role, spec in ((doc.get("project") or {}).get("roles") or {}).items():
                if spec.get("install_dir"):
                    spec["install_dir"] = os.path.join(self.tmp, "opt", pid, role)
            with open(os.path.join(dst, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        # argo 的落点就是 /opt/argo 这一层（不是 /opt/argo/server）
        path = os.path.join(dst, "argo.json")
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["project"]["roles"]["server"]["install_dir"] = self.install
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)

    def _make_vendor(self):
        """假 argo 发布版整棵树：kctl.sh + install.sh + lib/common.sh + panel/menu.sh。

        install.sh 是**必备**的（manifest 的 argo.install 执行 {_install_dir}/install.sh），
        所以假发布版也必须带它 —— 否则测的就不是真实发布产物了。
        """
        files = {
            "kctl.sh": "#!/usr/bin/env bash\n. \"$(dirname \"$0\")/lib/common.sh\"\necho ok\n",
            "install.sh": "#!/usr/bin/env bash\n. \"$(dirname \"$0\")/lib/common.sh\"\necho install\n",
            "lib/common.sh": "#!/usr/bin/env bash\nARGO_LIB=1\n",
            "panel/menu.sh": "#!/usr/bin/env bash\necho menu\n",
        }
        for rel, text in files.items():
            path = os.path.join(self.vendor_argo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(path, 0o755)
        # 不该被分发的噪声：备份文件 / docs / 隐藏文件
        for rel in (".hidden", "kctl.sh.bak-1", "docs/README.md", "lib/old.sh.swp"):
            path = os.path.join(self.vendor_argo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x\n")

    def plan(self, role: str = "server", **kw):
        return kctldist.plan_tree(role, self.manifests, self.vendor_kctl, **kw)

    def item(self, name: str, role: str = "server") -> dict:
        for it in self.plan(role):
            if it["name"] == name:
                return it
        raise AssertionError(f"{name} 不在 plan_tree 里")

    def install_dir(self) -> str:
        """真实安装根里一定有东西（manifest/state）；空目录按 kctldist 口径=没装。"""
        os.makedirs(self.install, exist_ok=True)
        marker = os.path.join(self.install, "argo.conf")
        if not os.path.exists(marker):
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("# fake argo conf\n")
        return self.install

    # ---- 路径与发布版 ---------------------------------------------------
    def test_tree_vendor_root_is_sibling_of_vendor_kctl(self):
        self.assertEqual(kctldist.tree_vendor_root("argo", self.vendor_kctl),
                         self.vendor_argo)
        # 默认布局同样是 vendor/argo（不是 vendor/kctl/argo）
        self.assertTrue(kctldist.tree_vendor_root("argo").endswith(
            os.path.join("vendor", "argo")))

    def test_path_entries_are_distributed_including_install_sh(self):
        """整目录分发必须含 install.sh（R1 缺陷 #1：没有它面板装不上）。"""
        names = sorted(i["name"] for i in self.plan())
        self.assertEqual(names, ["install.sh", "kctl.sh", "lib/common.sh",
                                 "panel/menu.sh"])

    def test_tree_loader_is_separate_from_kernel_loader(self):
        """四内核语义不受影响：argo 只在整目录那张表里，不进 load_manifests。"""
        kernels = kctldist.load_manifests(self.manifests)
        trees = kctldist.load_tree_manifests(self.manifests)
        self.assertNotIn("argo", kernels)
        self.assertIn("argo", trees)
        self.assertEqual(trees["argo"]["install_dirs"]["server"], self.install)
        self.assertNotIn("share-service", trees)   # kind=service 不是隧道

    # ---- 落地语义 -------------------------------------------------------
    def test_absent_install_dir_is_skipped_when_bootstrap_is_off(self):
        """没声明 bootstrap 的项目照旧"不凭空造安装根"（默认口径不变）。"""
        items = self.plan(bootstrap=False)
        self.assertTrue(items)
        for it in items:
            self.assertEqual(it["action"], kctldist.SKIP_ABSENT)
        self.assertFalse(os.path.exists(self.install))

    def test_absent_install_dir_is_bootstrapped_when_manifest_allows_it(self):
        """真实 argo manifest 声明了 bootstrap：冷机先铺树，installer 才有得跑。"""
        items = self.plan()          # bootstrap=None → 按 manifest
        self.assertTrue(items)
        self.assertTrue(all(it.get("bootstrap") for it in items))
        self.assertEqual({it["action"] for it in items}, {kctldist.ACTION_CREATE})
        res = kctldist.apply(items, stamp="100")
        self.assertEqual({r["result"] for r in res}, {"created"})
        self.assertTrue(os.path.isfile(os.path.join(self.install, "install.sh")))
        self.assertTrue(os.path.isfile(os.path.join(self.install, "kctl.sh")))
        self.assertTrue(os.path.isfile(os.path.join(self.install, "lib", "common.sh")))

    def test_create_then_uptodate(self):
        self.install_dir()
        items = self.plan()
        self.assertEqual({i["action"] for i in items}, {kctldist.ACTION_CREATE})
        res = kctldist.apply(items, stamp="100")
        self.assertEqual({r["result"] for r in res}, {"created"})
        for rel in ("kctl.sh", "install.sh", "lib/common.sh", "panel/menu.sh"):
            dest = os.path.join(self.install, rel)
            self.assertTrue(os.path.isfile(dest), dest)
            self.assertTrue(os.stat(dest).st_mode & stat.S_IXUSR, dest)
        # 幂等：sha 一样就不动（不刷 mtime、不产 .bak）
        before = os.stat(os.path.join(self.install, "kctl.sh")).st_mtime_ns
        again = self.plan()
        self.assertEqual({i["action"] for i in again}, {kctldist.ACTION_UPTODATE})
        kctldist.apply(again, stamp="101")
        self.assertEqual(os.stat(os.path.join(self.install, "kctl.sh")).st_mtime_ns,
                         before)
        self.assertFalse([f for f in os.listdir(self.install) if ".bak" in f])

    def test_update_backs_up_old_copy(self):
        self.install_dir()
        kctldist.apply(self.plan())
        target = os.path.join(self.install, "lib", "common.sh")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("# local change\n")
        plan = self.plan()
        changed = [i for i in plan if i["name"] == "lib/common.sh"][0]
        self.assertEqual(changed["action"], kctldist.ACTION_UPDATE)
        res = kctldist.apply(plan, stamp="222")
        row = [r for r in res if r["name"] == "lib/common.sh"][0]
        self.assertEqual(row["result"], "updated")
        self.assertTrue(row["backup"])                    # <dest>.bak-222
        self.assertTrue(os.path.isfile(row["backup"]))
        with open(row["backup"], encoding="utf-8") as fh:
            self.assertIn("# local change", fh.read())
        with open(target, encoding="utf-8") as fh:
            self.assertNotIn("# local change", fh.read())

    def test_shipped_file_with_broken_syntax_is_refused(self):
        with open(os.path.join(self.vendor_argo, "lib", "common.sh"),
                  "w", encoding="utf-8") as fh:
            fh.write("if then fi )(\n")
        self.install_dir()
        it = self.item("lib/common.sh")
        self.assertEqual(it["action"], kctldist.SKIP_SYNTAX)
        # 其它文件照常落地（一个坏文件不拖死整棵树）
        self.assertEqual(self.item("kctl.sh")["action"], kctldist.ACTION_CREATE)

    def test_missing_vendor_tree_is_reported(self):
        shutil.rmtree(self.vendor_argo)
        items = self.plan()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["action"], kctldist.SKIP_NO_VENDOR)
        self.assertFalse(kctldist.tree_status(self.manifests, self.vendor_kctl)[
            "argo"]["distributable"])

    def test_failure_only_warns_and_keeps_old_file(self):
        """落地失败（源文件突然没了）只记 failed，不抛错，旧文件原样保留。"""
        self.install_dir()
        kctldist.apply(self.plan())
        target = os.path.join(self.install, "kctl.sh")
        # 先让目标与发布版不同（plan 会判 update），再删发布版：
        # 制造"plan 之后发布版被删"的竞态 → apply 的 copyfile 必然失败
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("# drifted\n")
        with open(target, encoding="utf-8") as fh:
            old = fh.read()
        plan = self.plan()
        self.assertEqual([i for i in plan if i["name"] == "kctl.sh"][0]["action"],
                         kctldist.ACTION_UPDATE)
        os.unlink(os.path.join(self.vendor_argo, "kctl.sh"))
        res = kctldist.apply(plan)
        row = [r for r in res if r["name"] == "kctl.sh"][0]
        self.assertEqual(row["result"], "failed")
        self.assertIn("落地失败", row["message"])
        with open(target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)

    def test_status_reports_per_file_states(self):
        self.install_dir()
        kctldist.apply(self.plan())
        doc = kctldist.tree_status(self.manifests, self.vendor_kctl)["argo"]
        self.assertTrue(doc["distributable"])
        self.assertEqual(doc["vendor"]["count"], 4)
        row = [r for r in doc["installs"] if r["role"] == "server"][0]
        self.assertEqual(row["state"], "uptodate")
        os.unlink(os.path.join(self.install, "lib", "common.sh"))
        doc = kctldist.tree_status(self.manifests, self.vendor_kctl)["argo"]
        row = [r for r in doc["installs"] if r["role"] == "server"][0]
        self.assertEqual(row["state"], "missing")
        # 而 plan 的语义一致：缺一个文件 = create，不是整棵树重来
        self.assertEqual(self.item("lib/common.sh")["action"], kctldist.ACTION_CREATE)

    def test_plan_all_includes_the_tree_and_keeps_four_kernels(self):
        items = kctldist.plan_all("server", self.manifests, self.vendor_kctl,
                                  check_syntax=False)
        projects = {i["project"] for i in items}
        for pid in ("xray", "mihomo", "sing-box", "hysteria2", "argo"):
            self.assertIn(pid, projects)
        self.assertTrue(all(i.get("tree") for i in items if i["project"] == "argo"))

    def test_status_keeps_four_projects_and_adds_trees(self):
        doc = kctldist.status(self.manifests, self.vendor_kctl)
        self.assertEqual(list(doc["projects"]), list(kctldist.PROJECTS))
        self.assertIn("argo", doc["trees"])
        # 文本输出也能看到整目录那一节
        import io
        buf = io.StringIO()
        with redirect_stdout(buf):
            kctldist.main(["status", "--manifests", self.manifests,
                           "--vendor", self.vendor_kctl])
        self.assertIn("整目录项目", buf.getvalue())


# =========================================================================== 7. vendor/sync 脚本
class VendorArtifactTests(unittest.TestCase):
    """仓库里真实的 vendor/argo 与同步脚本（离线断言，不跑内核仓库）。"""

    def test_vendor_argo_is_a_whole_tree(self):
        self.assertTrue(os.path.isfile(os.path.join(VENDOR_ARGO, "kctl.sh")))
        # R1 缺陷 #1：manifest 的 argo.install 执行 {_install_dir}/install.sh，
        # 整目录发布产物里没有它 → 面板永远 exit 127。
        self.assertTrue(os.path.isfile(os.path.join(VENDOR_ARGO, "install.sh")))
        lib = os.path.join(VENDOR_ARGO, "lib")
        self.assertTrue(os.path.isdir(lib))
        self.assertTrue(os.listdir(lib))
        self.assertTrue(os.path.isfile(os.path.join(VENDOR_ARGO, "panel", "menu.sh")))

    def test_vendor_kctl_sources_only_existing_libs(self):
        """kctl.sh 引用的每个 lib 都必须在 vendored 树里（否则落下去就跑不起来）。"""
        with open(os.path.join(VENDOR_ARGO, "kctl.sh"), encoding="utf-8") as fh:
            text = fh.read()
        referenced = {ln.split("lib/", 1)[1].split()[0].strip('"\'')
                      for ln in text.splitlines()
                      if "lib/" in ln and ln.strip().startswith(". ")}
        self.assertTrue(referenced)
        for rel in referenced:
            self.assertTrue(os.path.isfile(os.path.join(VENDOR_ARGO, "lib", rel)), rel)

    def test_sync_script_covers_argo(self):
        path = os.path.join(ROOT, "scripts", "sync_vendor_kctl.sh")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("ARGO_PROJECT_DIR", text)
        self.assertIn("vendor/argo", text)
        self.assertIn("git -C \"$ARGO\" archive", text)
        # 语法必须过（bash -n 是发布脚本的最低门槛）
        proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
