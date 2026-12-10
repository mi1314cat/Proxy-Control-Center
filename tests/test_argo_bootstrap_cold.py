"""冷机装 Argo：bootstrap 必须能**创建安装根**（RN 2026-12-10，PCC v0.2.60 最后一个阻断）。

真机现象
--------
`bash /opt/argo/install.sh --uninstall` 卸干净（/opt/argo 不存在）→ 面板派发
`argo.install`（confirm）→ 任务 failed / exit 127：
`bash: /opt/argo/install.sh: No such file or directory`。

真因有两条，都必须钉住：
  1. `bootstrap_for_action()` 只看 `exec.program`，而 `argo.install` 的形状是
     `{"kind":"argv","program":"bash","args":["{_install_dir}/install.sh", …]}` ——
     只读 program 得到的是 "bash"，冷机引导**永远不触发**；
  2. 即便触发，旧实现也没有"显式创建安装根 + 铺完校验必备文件"的步骤。

本文件覆盖（全部离线：临时目录 + 假 vendor 树 + 假 install.sh，不碰真 /opt）：
  ① 冷机 → 创建安装根（root:root 0755）+ 铺整棵树 + 校验通过，随后才执行 install.sh；
  ② 发布版缺必备文件 → 任务立即失败、说清缺什么、**不执行** install.sh；
  ③ 幂等：目录已存在时按 sha256 比对（相同零写入；不同先 `.bak-<ts>` 再覆盖）；
  ④ ssh 主机（非 local）→ 不尝试本地铺树，返回 `proxyctl kctl dist --bootstrap` 提示；
  ⑤ "只落已存在安装根"的限制只留给内核，argo 这类 bootstrap:true 的项目放宽。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kctldist, runner, spec, transport  # noqa: E402
from pcc.actions import Registry  # noqa: E402
from pcc.db import Database  # noqa: E402
from pcc.hub import Hub  # noqa: E402

REAL_MANIFESTS = os.path.join(ROOT, "manifests")

FAKE_KCTL = """#!/usr/bin/env bash
set -u
. "$(dirname "$0")/lib/common.sh"
printf '%s\\n' '{"ok":true,"code":"OK","data":{}}'
"""

FAKE_INSTALL = """#!/usr/bin/env bash
set -u
. "$(dirname "$0")/lib/common.sh"
# 记录"被调用"这件事与收到的 argv：任务必须**先**铺树才可能跑到这里
{
  printf 'RUN\\n'
  printf '%s\\n' "$@"
  printf '%s\\n' "CWD=$PWD"
  printf '%s\\n' '---'
} >> "${FAKE_ARGO_INSTALL_LOG:?}"
printf 'fake argo install ok\\n'
"""

FAKE_LIB = "#!/usr/bin/env bash\nARGO_LIB=1\n"
FAKE_PANEL = "#!/usr/bin/env bash\necho menu\n"


class _FakeSSH:
    """SSH 执行器桩：只记录 argv，不做网络。"""

    def __init__(self):
        self.calls: list[list[str]] = []

    def run(self, argv, env=None, cwd=None, timeout=None):
        self.calls.append(list(argv))
        return types.SimpleNamespace(exit_code=0, stdout="", stderr="",
                                     duration=0.0, timed_out=False)


class ColdBootstrapSandbox(unittest.TestCase):
    """临时 manifests + 假 vendor/argo + 真 runner：整条冷机安装链路。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-cold-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.install = os.path.join(self.tmp, "opt", "argo")
        self.manifests = os.path.join(self.tmp, "manifests")
        self.vendor_kctl = os.path.join(self.tmp, "vendor", "kctl")
        self.vendor_argo = os.path.join(self.tmp, "vendor", "argo")
        self.install_log = os.path.join(self.tmp, "install-calls.log")
        os.makedirs(self.vendor_kctl)
        self._make_manifests()
        self._make_vendor()
        self._old_env = {k: os.environ.get(k)
                         for k in ("PCC_KCTL_VENDOR", "FAKE_ARGO_INSTALL_LOG")}
        os.environ["PCC_KCTL_VENDOR"] = self.vendor_kctl
        os.environ["FAKE_ARGO_INSTALL_LOG"] = self.install_log
        self.addCleanup(self._restore_env)
        self._make_runner()

    def _restore_env(self):
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    # ---- 构造 ----------------------------------------------------------
    def _make_manifests(self, install_dir: str | None = None):
        dst = os.path.join(self.manifests, "projects")
        os.makedirs(dst, exist_ok=True)
        with open(os.path.join(REAL_MANIFESTS, "projects", "argo.json"),
                  encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["project"]["roles"]["server"]["install_dir"] = install_dir or self.install
        with open(os.path.join(dst, "argo.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        # 顺带一个内核 manifest：证明"不凭空造安装根"对它仍然生效（⑤）
        with open(os.path.join(REAL_MANIFESTS, "projects", "xray.json"),
                  encoding="utf-8") as fh:
            kdoc = json.load(fh)
        for role, row in (kdoc["project"].get("roles") or {}).items():
            if row.get("install_dir"):
                row["install_dir"] = os.path.join(self.tmp, "kernels", "xray", role)
        with open(os.path.join(dst, "xray.json"), "w", encoding="utf-8") as fh:
            json.dump(kdoc, fh, ensure_ascii=False)

    def _write(self, rel: str, text: str) -> str:
        path = os.path.join(self.vendor_argo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)
        return path

    def _make_vendor(self):
        self._write("kctl.sh", FAKE_KCTL)
        self._write("install.sh", FAKE_INSTALL)
        self._write("lib/common.sh", FAKE_LIB)
        self._write("panel/menu.sh", FAKE_PANEL)
        # 内核单文件发布版（⑤ 用）：四内核仍然"只落已存在安装根"
        xray = os.path.join(self.vendor_kctl, "xray", "kctl.sh")
        os.makedirs(os.path.dirname(xray), exist_ok=True)
        with open(xray, "w", encoding="utf-8") as fh:
            fh.write(FAKE_KCTL)
        os.chmod(xray, 0o755)

    def _make_runner(self):
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": 1, "updated_at": 1,
        })
        self.reg = Registry(self.manifests)
        self.assertFalse(self.reg.errors, self.reg.errors)
        self.hub = Hub(self.db)
        self.ctx = types.SimpleNamespace(db=self.db, hub=self.hub, reg=self.reg,
                                         cfg=None, probes={})
        self.runner = runner.Runner(self.ctx)

    # ---- 工具 ----------------------------------------------------------
    def dispatch_install(self, host_id: str = "local") -> str:
        return self.hub.create_task("argo.install", host_id, "argo", "server",
                                    {"start": True}, title="安装 Argo")

    def task(self, task_id: str) -> dict:
        from pcc.db import to_dict
        return to_dict(self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,)))

    def logs(self, task_id: str) -> str:
        rows = self.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                         (task_id,))
        return "\n".join(str(r["line"]) for r in rows)

    def install_calls(self) -> list[list[str]]:
        """假 install.sh 收到的每次调用（argv 列表）。"""
        if not os.path.exists(self.install_log):
            return []
        calls, cur = [], []
        with open(self.install_log, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                if line == "RUN":
                    cur = []
                elif line == "---":
                    calls.append(cur)
                else:
                    cur.append(line)
        return calls

    def exec_spec(self, action_id: str = "argo.install") -> dict:
        with open(os.path.join(REAL_MANIFESTS, "projects", "argo.json"),
                  encoding="utf-8") as fh:
            raw = json.load(fh)
        return [a for a in raw["actions"] if a["id"] == action_id][0]["exec"]

    # =========================================================================== ①
    def test_cold_machine_creates_root_then_installs(self):
        """① 冷机：bootstrap 创建 /opt/argo + 铺树 + 校验通过，install.sh 才被执行。"""
        self.assertFalse(os.path.exists(self.install))
        tid = self.dispatch_install()
        self.runner._run_one(tid)

        task = self.task(tid)
        self.assertEqual(task["state"], "succeeded", task.get("error"))

        # 安装根真的被创建了，且用的是 manifest 声明的属主/权限（root:root 0755）
        self.assertTrue(os.path.isdir(self.install), "bootstrap 没有创建安装根")
        self.assertEqual(stat.S_IMODE(os.stat(self.install).st_mode), 0o755)
        for rel in ("kctl.sh", "install.sh", "lib/common.sh", "panel/menu.sh"):
            self.assertTrue(os.path.isfile(os.path.join(self.install, rel)), rel)

        # 任务日志三步可见
        text = self.logs(tid)
        self.assertIn(f"bootstrap: 创建 {self.install}", text)
        self.assertIn(f"bootstrap: 铺 {len(kctldist.tree_files(self.vendor_argo))} 个文件",
                      text)
        self.assertIn("bootstrap: 校验通过", text)

        # 安装器真的跑了，且是 bootstrap 之后（假 install.sh 记录了调用）
        calls = self.install_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--yes", calls[0])
        self.assertTrue(os.path.isfile(os.path.join(self.install, "lib", "common.sh")))

    def test_real_manifest_exec_shape_triggers_bootstrap(self):
        """回归：argo.install 是 {program:bash, args:[{_install_dir}/install.sh]}。

        旧实现只看 program 得到 "bash" → 冷机引导永远不触发（exit 127 的真因）。
        """
        desc = {"_install_dir": self.install}
        res = kctldist.bootstrap_for_action("argo", "server", self.exec_spec(),
                                            desc, self.manifests, self.vendor_kctl)
        self.assertIsNotNone(res, "argo.install（program=bash + args 里的 install.sh）"
                                  "必须触发 bootstrap")
        self.assertTrue(res["ok"], res)
        self.assertTrue(os.path.isfile(os.path.join(self.install, "install.sh")))
        self.assertEqual(kctldist.installer_entry(self.exec_spec()),
                         "{_install_dir}/install.sh")

    def test_half_installed_root_is_repaired(self):
        """半落地（目录在、install.sh 缺）也要补，否则 installer 照样跑不起来。"""
        os.makedirs(self.install)
        with open(os.path.join(self.install, "kctl.sh"), "w", encoding="utf-8") as fh:
            fh.write("# stale local copy\n")
        res = kctldist.bootstrap_for_action("argo", "server", self.exec_spec(),
                                            {"_install_dir": self.install},
                                            self.manifests, self.vendor_kctl)
        self.assertIsNotNone(res)
        self.assertTrue(res["ok"], res)
        self.assertTrue(os.path.isfile(os.path.join(self.install, "install.sh")))
        # 已经装齐以后再点安装：不是冷机，返回 None（走常规 dist）
        self.assertIsNone(kctldist.bootstrap_for_action(
            "argo", "server", self.exec_spec(), {"_install_dir": self.install},
            self.manifests, self.vendor_kctl))

    # =========================================================================== ②
    def test_missing_required_file_fails_before_install_sh(self):
        """② 发布版缺 lib/common.sh → 任务立即失败、说清缺什么、不执行 install.sh。"""
        os.unlink(os.path.join(self.vendor_argo, "lib", "common.sh"))
        tid = self.dispatch_install()
        self.runner._run_one(tid)

        task = self.task(tid)
        self.assertEqual(task["state"], "failed", task)
        err = str(task.get("error") or "")
        self.assertIn("lib/common.sh", err, err)
        self.assertIn("未执行 install.sh", err)
        self.assertEqual(self.install_calls(), [], "缺必备文件时绝不能执行 install.sh")
        self.assertFalse(os.path.exists(self.install), "缺必备文件时不应创建安装根")
        logs = self.logs(tid)
        self.assertIn("bootstrap:", logs)
        self.assertNotIn("校验通过", logs)

    def test_missing_install_sh_fails_loudly(self):
        os.unlink(os.path.join(self.vendor_argo, "install.sh"))
        tid = self.dispatch_install()
        self.runner._run_one(tid)
        task = self.task(tid)
        self.assertEqual(task["state"], "failed", task)
        self.assertIn("install.sh", str(task.get("error") or ""))
        self.assertEqual(self.install_calls(), [])

    def test_post_copy_verify_catches_a_dropped_file(self):
        """铺完复核不是摆设：写入阶段"少了一个"也必须失败（而不是放 install.sh 去撞墙）。"""
        old_apply = kctldist.apply

        def dropping_apply(items, **kw):
            res = old_apply(items, **kw)
            # 模拟落地后必备文件神秘消失（权限/并发删除等）
            os.unlink(os.path.join(self.install, "lib", "common.sh"))
            return res

        kctldist.apply = dropping_apply
        try:
            res = kctldist.bootstrap_tree("argo", "server", self.install,
                                          self.manifests, self.vendor_kctl)
        finally:
            kctldist.apply = old_apply
        self.assertFalse(res["ok"], res)
        self.assertIn("lib/common.sh", res["required_missing"])
        self.assertIn("bootstrap: 校验失败", "\n".join(res["logs"]))

    # =========================================================================== ③
    def test_idempotent_second_run_writes_nothing(self):
        """③ 幂等：第二次 0 写入（不刷 mtime、不产 .bak），不同才备份覆盖。"""
        first = kctldist.bootstrap_tree("argo", "server", self.install,
                                        self.manifests, self.vendor_kctl, stamp="1")
        self.assertTrue(first["ok"], first)
        self.assertEqual(len(first["created"]), 4)
        before = {rel: os.stat(os.path.join(self.install, rel)).st_mtime_ns
                  for rel in kctldist.tree_files(self.vendor_argo)}

        again = kctldist.bootstrap_tree("argo", "server", self.install,
                                        self.manifests, self.vendor_kctl, stamp="2")
        self.assertTrue(again["ok"], again)
        self.assertEqual(again["created"], [])
        self.assertEqual(again["updated"], [])
        self.assertIn("bootstrap: 铺 0 个文件", "\n".join(again["logs"]))
        after = {rel: os.stat(os.path.join(self.install, rel)).st_mtime_ns
                 for rel in kctldist.tree_files(self.vendor_argo)}
        self.assertEqual(before, after, "sha 相同却改写了文件（零写入被破坏）")
        baks = [p for _, _, fs in os.walk(self.install) for p in fs if ".bak" in p]
        self.assertEqual(baks, [])

        # 本地改动 → 覆盖前先备份 `.bak-<stamp>`
        target = os.path.join(self.install, "lib", "common.sh")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("# local change\n")
        third = kctldist.bootstrap_tree("argo", "server", self.install,
                                        self.manifests, self.vendor_kctl, stamp="9")
        self.assertTrue(third["ok"], third)
        updated = {r["name"]: r for r in third["updated"]}
        self.assertIn("lib/common.sh", updated)
        self.assertTrue(updated["lib/common.sh"]["backup"].endswith(".bak-9"))
        with open(updated["lib/common.sh"]["backup"], encoding="utf-8") as fh:
            self.assertIn("# local change", fh.read())
        with open(target, encoding="utf-8") as fh:
            self.assertNotIn("# local change", fh.read())

    # =========================================================================== ④
    def test_ssh_host_never_copies_locally(self):
        """④ ssh 主机：不尝试本地铺树，只回明确提示。"""
        res = kctldist.bootstrap_for_action(
            "argo", "server", self.exec_spec(), {"_install_dir": self.install},
            self.manifests, self.vendor_kctl, transport="ssh")
        self.assertIsNotNone(res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["skipped"], "remote")
        self.assertIn("proxyctl kctl dist --bootstrap", res["hint"])
        self.assertFalse(os.path.exists(self.install), "远端主机的安装根不能本地创建")
        self.assertEqual(res["created"], [])

    def test_ssh_task_logs_the_hint_and_does_not_seed(self):
        """runner 接线：ssh 任务日志里能看到提示，本地安装根不被创建。"""
        self.db.insert("hosts", {
            "id": "far", "name": "far", "address": "192.0.2.10", "kind": "remote",
            "transport": "ssh", "ssh_user": "root", "ssh_port": 22,
            "notes": "", "enabled": 1, "created_at": 1, "updated_at": 1,
        })
        fake = _FakeSSH()
        old = transport.executor_for_host
        transport.executor_for_host = lambda host: fake
        try:
            tid = self.dispatch_install(host_id="far")
            self.runner._run_one(tid)
        finally:
            transport.executor_for_host = old
        logs = self.logs(tid)
        self.assertIn("proxyctl kctl dist --bootstrap", logs)
        self.assertIn("跳过本地铺树", logs)
        self.assertIn("transport=ssh", logs)
        self.assertFalse(os.path.exists(self.install),
                         "ssh 主机绝不能本地创建安装根")
        self.assertEqual(self.install_calls(), [])
        self.assertEqual(len(fake.calls), 1, fake.calls)
        self.assertIn("install.sh", " ".join(fake.calls[0]))

    # =========================================================================== ⑤
    def test_uninstall_does_not_seed_a_cold_root(self):
        """卸载动作不铺树：冷机点卸载不应先凭空造一个 /opt/argo。"""
        with open(os.path.join(REAL_MANIFESTS, "projects", "argo.json"),
                  encoding="utf-8") as fh:
            raw = json.load(fh)
        exec_spec = [a for a in raw["actions"] if a["id"] == "argo.uninstall"][0]["exec"]
        self.assertIsNone(kctldist.bootstrap_for_action(
            "argo", "server", exec_spec, {"_install_dir": self.install},
            self.manifests, self.vendor_kctl))
        self.assertFalse(os.path.exists(self.install))

    def test_kernel_roots_stay_existing_only(self):
        """⑤ "不凭空造安装根"的限制只留给内核；argo 的 bootstrap 放宽。"""
        kernel_dir = os.path.join(self.tmp, "kernels", "xray")
        items = kctldist.plan("server", self.manifests, self.vendor_kctl)
        kernels = [i for i in items if i["project"] == "xray"]
        self.assertTrue(kernels)
        self.assertTrue(all(i["action"] in (kctldist.SKIP_ABSENT,
                                            kctldist.SKIP_NO_VENDOR) for i in kernels),
                        [i["action"] for i in kernels])
        self.assertFalse(os.path.exists(kernel_dir))
        # 内核永远不走 bootstrap（即便 exec 看起来像安装器）
        self.assertIsNone(kctldist.bootstrap_for_action(
            "xray", "server", {"kind": "argv", "program": "bash",
                              "args": ["{_install_dir}/install.sh"]},
            {"_install_dir": kernel_dir}, self.manifests, self.vendor_kctl))
        self.assertFalse(os.path.exists(kernel_dir))

    def test_manifest_declares_owner_and_mode(self):
        with open(os.path.join(REAL_MANIFESTS, "projects", "argo.json"),
                  encoding="utf-8") as fh:
            role = json.load(fh)["project"]["roles"]["server"]
        self.assertEqual(role.get("install_owner"), "root:root")
        self.assertEqual(role.get("install_mode"), "0755")


if __name__ == "__main__":
    unittest.main()
