"""内核发布版同步（`vendor/kctl`）+ 漂移提示（R5-S）的单元测试。

覆盖契约 §2.3 要的五类，外加几条"不谎报"的硬规矩：

1. **漂移判定**：一致 / 落后 N 个提交 / 仓库被回退（发布版更新）/ 历史被改写
   （commit 不在同一条历史上）/ 没有源码仓库 / 读不到 HEAD；
2. **不谎报一致**：任何读不到的分支都必须是 `known=false` + `drift=None`，
   **不许**出现 `drift=false`（这条是验收重点，单独一个用例逐个断言）；
3. **同步回执形状**：每核 旧 commit → 新 commit / 字节数 / 是否变化 / status；
4. **脏仓库拒绝**：内核仓库工作树有未提交改动 → 整批拒绝，`vendor/` 一个字节都不动；
5. `sources.json` 的字段与仓库里现存那份**结构一致**（它是 kctldist 的直接输入，
   字段漂了会静默把发布版判成"被改过"）。

全部用临时目录里的**假内核仓库**（真 git init + 真提交），不碰真机、不写仓库里的
`vendor/`。需要 git；没有 git 的机器上整类跳过（同步本身也依赖 git）。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kctldist, vendor_sync as vs  # noqa: E402

REAL_VENDOR = os.path.join(ROOT, "vendor", "kctl")
REAL_MANIFESTS = os.path.join(ROOT, "manifests")
GIT = shutil.which("git")
need_git = unittest.skipUnless(GIT, "需要 git（读内核仓库的 commit）")

KCTL = "#!/usr/bin/env bash\n# {pid} 的假 kctl（同步只复制、不执行）\necho ok\n"
PANEL = "#!/usr/bin/env bash\n# __HY2_JSON__ v9.9.9\nexit 0\n"
ARGO_FILES = {
    "kctl.sh": "#!/usr/bin/env bash\necho argo\n",
    "install.sh": "#!/usr/bin/env bash\necho install\n",
    "lib/common.sh": "#!/usr/bin/env bash\ncommon() { :; }\n",
    "panel/menu.sh": "#!/usr/bin/env bash\necho menu\n",
}


def _git(repo: str, *args: str) -> str:
    proc = subprocess.run([GIT, "-C", repo, *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} 失败: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _init_repo(path: str, files: dict) -> str:
    """建一个真 git 仓库并提交一次，返回首提交 sha（local user 配置，不依赖全局）。"""
    os.makedirs(path, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "pcc-tests@example.invalid")
    _git(path, "config", "user.name", "PCC Tests")
    for rel, text in files.items():
        _write(os.path.join(path, rel), text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD")


def _commit(repo: str, files: dict, message: str = "update") -> str:
    for rel, text in files.items():
        _write(os.path.join(repo, rel), text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _tree_hashes(root: str) -> dict:
    out = {}
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(dirpath, name)
            with open(path, "rb") as fh:
                import hashlib
                out[os.path.relpath(path, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


@need_git
class _Base(unittest.TestCase):
    """每个用例一份独立的 假内核仓库树 + 空 vendor 目录（类级模板只建一次，省时间）。"""

    _tpl: str | None = None

    @classmethod
    def setUpClass(cls):
        cls._tpl = tempfile.mkdtemp(prefix="pcc-vs-tpl-")
        kp = os.path.join(cls._tpl, "kernel-projects")
        for pid, dirname in vs.KERNEL_DIRS:
            files = {"kctl.sh": KCTL.format(pid=pid)}
            if pid == "hysteria2":
                files["hy2-panel-b.sh"] = PANEL
            _init_repo(os.path.join(kp, dirname), files)
        _init_repo(os.path.join(cls._tpl, "argo-project"), dict(ARGO_FILES))

    @classmethod
    def tearDownClass(cls):
        if cls._tpl:
            shutil.rmtree(cls._tpl, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-vs-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(os.path.join(self._tpl, "kernel-projects"),
                        os.path.join(self.tmp, "kernel-projects"),
                        symlinks=True)
        shutil.copytree(os.path.join(self._tpl, "argo-project"),
                        os.path.join(self.tmp, "argo-project"), symlinks=True)
        self.kp = os.path.join(self.tmp, "kernel-projects")
        self.argo = os.path.join(self.tmp, "argo-project")
        self.vdir = os.path.join(self.tmp, "vendor", "kctl")
        self.repo = lambda pid: os.path.join(self.kp, vs.DIR_OF[pid])

    # ---------------------------------------------------------------- helpers
    def sync(self, **kw):
        kw.setdefault("kernel_projects", self.kp)
        kw.setdefault("argo_projects", self.argo)
        kw.setdefault("vendor_dir", self.vdir)
        return vs.sync(**kw)

    def status(self, *, kp: str | None = None, argo: str | None = None):
        return vs.status(vendor_dir=self.vdir,
                         kernel_projects=self.kp if kp is None else kp,
                         argo_projects=self.argo if argo is None else argo)

    def row(self, doc: dict, kernel: str) -> dict:
        for r in doc["kernels"] + doc["trees"]:
            if r["kernel"] == kernel:
                return r
        raise AssertionError(f"没有 {kernel} 这一行")

    def sources(self) -> dict:
        with open(os.path.join(self.vdir, "sources.json"), encoding="utf-8") as fh:
            return json.load(fh)


# =========================================================================== 漂移判定
class VendorStatusTest(_Base):

    def test_consistent_after_first_sync(self):
        """同步一次之后：五条全部一致，headline 说"全部一致"。"""
        self.assertTrue(self.sync()["ok"])
        doc = self.status()
        self.assertEqual(doc["summary"]["consistent"], 5, doc["headline"])
        self.assertEqual(doc["summary"]["drift"], 0)
        self.assertEqual(doc["summary"]["unreadable"], 0)
        row = self.row(doc, "xray")
        self.assertTrue(row["known"])
        self.assertFalse(row["drift"])
        self.assertEqual(row["behind_by"], 0)
        self.assertEqual(row["vendor_commit"], row["repo_commit"])
        self.assertIn("全部一致", doc["headline"])

    def test_behind_counts_commits(self):
        """内核仓库往前走了 2 个提交 → 落后 2 个提交（behind_by 必须真的是 2）。"""
        self.sync()
        for i in (1, 2):
            _commit(self.repo("mihomo"), {"kctl.sh": KCTL.format(pid=f"mihomo-{i}")},
                    f"step {i}")
        row = self.row(self.status(), "mihomo")
        self.assertTrue(row["known"])
        self.assertTrue(row["drift"])
        self.assertEqual(row["behind_by"], 2)
        self.assertIn("落后 2 个提交", row["why"])
        # 其余内核不受影响（不能因为一个落后就把所有人算成落后）
        self.assertFalse(self.row(self.status(), "xray")["drift"])

    def test_head_rewound_is_drift_not_consistent(self):
        """仓库被回退：发布版比 HEAD 新 → 仍是 drift（不许因为"数不出落后"放过）。"""
        self.sync()
        _commit(self.repo("sing-box"), {"kctl.sh": KCTL.format(pid="sing-box-b")})
        self.sync()                                                # 发布版追到第 2 个提交
        _git(self.repo("sing-box"), "reset", "--hard", "HEAD~1")   # 内核仓库回退到第 1 个
        row = self.row(self.status(), "sing-box")
        self.assertTrue(row["known"])
        self.assertTrue(row["drift"], row)
        self.assertEqual(row["behind_by"], 0)
        self.assertGreaterEqual(row["ahead_by"], 1)
        self.assertIn("发布版比内核仓库 HEAD 新", row["why"])

    def test_unrelated_history_is_drift_without_count(self):
        """sources.json 记的 commit 不在这条历史上 → drift=True 且 behind_by=None（不猜 0）。"""
        self.sync()
        doc = self.sources()
        doc["projects"]["hysteria2"]["commit"] = "0" * 40
        with open(os.path.join(self.vdir, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        row = self.row(self.status(), "hysteria2")
        self.assertTrue(row["known"])
        self.assertTrue(row["drift"])
        self.assertIsNone(row["behind_by"])
        self.assertIn("不在同一条历史", row["why"])

    def test_missing_commit_record_is_unknown(self):
        """sources.json 没有这个内核的记录 → known=False（不是"一致"）。"""
        self.sync()
        doc = self.sources()
        doc["projects"].pop("xray")
        with open(os.path.join(self.vdir, "sources.json"), "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        row = self.row(self.status(), "xray")
        self.assertFalse(row["known"])
        self.assertIsNone(row["drift"])
        self.assertIn("sources.json", row["why"])

    def test_missing_repo_is_unknown_never_consistent(self):
        """没有内核源码仓库 → 每一行 known=False、drift=None，headline 说读不到。"""
        self.sync()
        missing = os.path.join(self.tmp, "no-such-kernel-projects")
        doc = self.status(kp=missing, argo=os.path.join(self.tmp, "no-argo"))
        for row in doc["kernels"] + doc["trees"]:
            self.assertFalse(row["known"], row)
            self.assertIsNone(row["drift"], row)
            self.assertTrue(row["why"], row)
            self.assertIn("读不到", row["why"])
        self.assertEqual(doc["summary"]["unreadable"], 5)
        self.assertEqual(doc["summary"]["consistent"], 0)
        self.assertNotIn("全部一致", doc["headline"])
        self.assertIn("读不到", doc["headline"])

    def test_non_git_dir_is_unknown(self):
        """有目录但没有 .git（拷来的源码包）→ 如实说不是 git 仓库。"""
        self.sync()
        shutil.rmtree(os.path.join(self.repo("xray"), ".git"))
        row = self.row(self.status(), "xray")
        self.assertFalse(row["known"])
        self.assertIsNone(row["drift"])
        self.assertIn("不是 git 仓库", row["why"])

    def test_dirty_repo_flagged_in_status(self):
        """工作树脏：status 里带 dirty + 一句"同步会被拒绝"（不是静默放过）。"""
        self.sync()
        _write(os.path.join(self.repo("xray"), "kctl.sh"), "#!/usr/bin/env bash\n# dirty\n")
        row = self.row(self.status(), "xray")
        self.assertTrue(row["dirty"])
        self.assertTrue(row["dirty_files"])
        self.assertIn("会被如实拒绝", row["why"])

    def test_untracked_file_is_warning_not_dirty(self):
        """未跟踪文件（例如刚放进去还没提交的说明文档）：不算脏，但状态里要说一声。"""
        self.sync()
        _write(os.path.join(self.repo("xray"), "AGENTS.md"), "# 笔记\n")
        row = self.row(self.status(), "xray")
        self.assertFalse(row["dirty"], row)
        self.assertEqual(row["dirty_files"], [])
        self.assertTrue(row["untracked"])
        self.assertIn("AGENTS.md", " ".join(row["untracked_files"]))

    def test_env_override_points_at_other_repos(self):
        """没显式传路径时按 env 找（PCC_KERNEL_PROJECTS）。"""
        old = {k: os.environ.get(k) for k in vs.ENV_KERNEL_PROJECTS}
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) if v is not None
                                 else os.environ.pop(k, None) for k, v in old.items()])
        os.environ["PCC_KERNEL_PROJECTS"] = self.kp
        doc = vs.status(vendor_dir=self.vdir)
        self.assertEqual(doc["kernel_projects"]["path"], os.path.abspath(self.kp))
        self.assertEqual(doc["kernel_projects"]["source"], "env:PCC_KERNEL_PROJECTS")

    def test_explicit_missing_path_does_not_fall_back(self):
        """显式指定的目录不存在 → 如实报错，**不**悄悄回落到相邻的真仓库。"""
        missing = os.path.join(self.tmp, "typo-kernel-projects")
        doc = vs.status(vendor_dir=self.vdir, kernel_projects=missing)
        self.assertEqual(doc["kernel_projects"]["path"], "")
        self.assertEqual(doc["kernel_projects"]["source"], "param")
        self.assertEqual(doc["kernel_projects"]["probed"], [os.path.abspath(missing)])


# =========================================================================== 同步
class VendorSyncTest(_Base):

    def test_receipt_shape(self):
        """回执逐核：旧→新 commit、字节数、是否变化、status；附件与 argo 各一条。"""
        res = self.sync()
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["refused"])
        self.assertEqual([r["kernel"] for r in res["kernels"]], list(vs.PROJECTS))
        for row in res["kernels"]:
            for key in ("kernel", "old_commit", "new_commit", "old_commit_short",
                        "new_commit_short", "bytes", "old_bytes", "changed",
                        "status", "sha256"):
                self.assertIn(key, row)
            self.assertGreater(row["bytes"], 0)
            self.assertEqual(row["old_commit"], "")       # 首次同步没有旧记录
            self.assertEqual(row["status"], "synced")
            self.assertTrue(row["changed"])
            self.assertEqual(row["bytes"], os.path.getsize(
                os.path.join(self.vdir, row["kernel"], "kctl.sh")))
        self.assertEqual([r["kernel"] for r in res["trees"]], ["argo"])
        self.assertEqual(res["trees"][0]["status"], "synced")
        self.assertGreater(res["trees"][0]["files"], 0)
        self.assertEqual([r["name"] for r in res["artifacts"]], ["hy2-panel-b.sh"])
        self.assertEqual(len(res["changed"]["kernels"]), 4)
        self.assertIn("已同步", res["summary"])
        self.assertTrue(res["sources"]["written"])

    def test_receipt_reports_old_then_new_commit_on_update(self):
        """第二次同步：回执里 old_commit 是上一次的 commit，new_commit 是仓库新 HEAD。"""
        first = self.sync()
        old_sha = {r["kernel"]: r["new_commit"] for r in first["kernels"]}
        new_sha = _commit(self.repo("xray"), {"kctl.sh": KCTL.format(pid="xray-v2")})
        res = self.sync()
        row = next(r for r in res["kernels"] if r["kernel"] == "xray")
        self.assertEqual(row["old_commit"], old_sha["xray"])
        self.assertEqual(row["new_commit"], new_sha)
        self.assertTrue(row["commit_changed"])
        self.assertTrue(row["changed"])
        self.assertEqual(row["status"], "synced")
        # 没动过的内核照样出现在回执里，并且如实说"未变化"
        same = next(r for r in res["kernels"] if r["kernel"] == "mihomo")
        self.assertFalse(same["changed"])
        self.assertEqual(same["status"], "uptodate")

    def test_second_sync_is_idempotent(self):
        """连着同步两次：第二次一个文件都不变，sources.json 不重写。"""
        self.sync()
        before = _tree_hashes(os.path.join(self.tmp, "vendor"))
        res = self.sync()
        self.assertTrue(res["ok"])
        self.assertEqual(res["changed"]["count"], 0)
        self.assertFalse(res["sources"]["written"])
        self.assertIn("已是最新", res["summary"])
        self.assertEqual(before, _tree_hashes(os.path.join(self.tmp, "vendor")))

    def test_dirty_repo_refused_and_nothing_written(self):
        """脏仓库 → 整批拒绝：回执说清哪个内核哪几行，vendor 一个字节都不写。"""
        _write(os.path.join(self.repo("mihomo"), "kctl.sh"),
               "#!/usr/bin/env bash\n# 未提交的改动\n")
        res = self.sync()
        self.assertFalse(res["ok"])
        self.assertTrue(res["refused"])
        self.assertTrue(res["refusals"])
        first = res["refusals"][0]
        self.assertEqual(first["kernel"], "mihomo")
        self.assertIn("未提交改动", first["reason"])
        self.assertTrue(first["files"])
        self.assertIn("kctl.sh", " ".join(first["files"]))
        self.assertIn("拒绝", res["summary"])
        # 一个字节都不动：vendor 目录里连 sources.json 都没有
        self.assertFalse(os.path.exists(os.path.join(self.vdir, "sources.json")))
        self.assertFalse(os.path.exists(os.path.join(self.vdir, "xray", "kctl.sh")))

    def test_dirty_refusal_keeps_previous_vendor_intact(self):
        """已经同步过一次的发布版，遇到脏仓库也必须原样不动（不许写一半）。"""
        self.sync()
        before = _tree_hashes(os.path.join(self.tmp, "vendor"))
        _commit(self.repo("xray"), {"kctl.sh": KCTL.format(pid="xray-v2")})
        _write(os.path.join(self.repo("sing-box"), "kctl.sh"), "# dirty\n")
        res = self.sync()
        self.assertTrue(res["refused"])
        self.assertEqual(before, _tree_hashes(os.path.join(self.tmp, "vendor")))
        # 回执照样能看出"如果没被拒绝，xray 会变成哪个 commit"
        self.assertEqual(res["kernels"], [])

    def test_untracked_files_only_warn_and_still_sync(self):
        """只有未跟踪文件时不拒绝：照常同步，并把它们放进 warnings（不隐瞒）。"""
        _write(os.path.join(self.repo("xray"), "AGENTS.md"), "# 笔记\n")
        _write(os.path.join(self.repo("mihomo"), "scratch.md"), "# 草稿\n")
        res = self.sync()
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["refused"])
        self.assertEqual(len(res["changed"]["kernels"]), 4)
        reasons = " ".join(w["reason"] for w in res["warnings"])
        self.assertIn("未跟踪文件", reasons)
        self.assertIn("xray", json.dumps(res["warnings"], ensure_ascii=False))

    def test_missing_kernel_root_refused(self):
        """读不到内核源码仓库根 → 拒绝并说清找过哪些位置（不伪造成功）。"""
        res = vs.sync(vendor_dir=self.vdir,
                      kernel_projects=os.path.join(self.tmp, "nope"))
        self.assertFalse(res["ok"])
        self.assertTrue(res["refused"])
        self.assertIn("读不到内核源码仓库根", res["refusals"][0]["reason"])
        self.assertIn("拒绝", res["summary"])
        self.assertFalse(os.path.exists(os.path.join(self.vdir, "xray", "kctl.sh")))

    def test_artifact_marker_missing_refused(self):
        """hy2 面板缺 __HY2_JSON__ → 拒绝（发布了也不会被内核认）。"""
        _commit(self.repo("hysteria2"),
                {"hy2-panel-b.sh": "#!/usr/bin/env bash\n# 没有机器入口的老面板\n"})
        res = self.sync()
        self.assertTrue(res["refused"])
        reasons = " ".join(r["reason"] for r in res["refusals"])
        self.assertIn("__HY2_JSON__", reasons)

    def test_dry_run_writes_nothing(self):
        """dry_run 只算"会不会变"，不写文件（连 sources.json 都不建）。"""
        res = self.sync(dry_run=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertTrue(all(r["changed"] for r in res["kernels"]))
        self.assertFalse(res["sources"]["written"])
        self.assertFalse(os.path.exists(self.vdir))
        self.assertIn("预演", res["summary"])

    def test_argo_missing_keeps_previous_tree_record(self):
        """找不到 argo 仓库：四内核照常同步，argo 那段记录**原样保留**（不能丢来历）。"""
        self.sync()
        before = self.sources()["trees"]["argo"]
        res = self.sync(argo_projects=os.path.join(self.tmp, "no-argo"))
        self.assertTrue(res["ok"])
        tree = res["trees"][0]
        self.assertEqual(tree["status"], "unreadable")
        self.assertIn("原样保留", tree["why"])
        after = self.sources()["trees"]["argo"]
        self.assertEqual(after["commit"], before["commit"])
        self.assertEqual(len(after["files"]), len(before["files"]))
        # 状态里这条也必须说"读不到"，不许因为记录还在就显示成一致
        row = self.row(self.status(argo=os.path.join(self.tmp, "no-argo")), "argo")
        self.assertFalse(row["known"])
        self.assertIsNone(row["drift"])

    def test_sources_json_shape_matches_repo(self):
        """生成的 sources.json 与仓库里现存那份**字段结构一致**（kctldist 直接消费它）。"""
        real_path = os.path.join(REAL_VENDOR, "sources.json")
        if not os.path.isfile(real_path):
            self.skipTest("仓库里没有 vendor/kctl/sources.json 可比对")
        with open(real_path, encoding="utf-8") as fh:
            real = json.load(fh)
        self.sync()
        mine = self.sources()
        for key in ("_comment", "schema", "generated_at", "projects", "artifacts", "trees"):
            self.assertIn(key, mine)
        for pid in vs.PROJECTS:
            self.assertEqual(set(mine["projects"][pid]), set(real["projects"][pid]), pid)
        self.assertEqual(set(mine["artifacts"]["hysteria2"][0]),
                         set(real["artifacts"]["hysteria2"][0]))
        self.assertEqual(set(mine["trees"]["argo"]), set(real["trees"]["argo"]))
        self.assertEqual(set(mine["trees"]["argo"]["files"][0]),
                         set(real["trees"]["argo"]["files"][0]))

    def test_kctldist_still_consumes_synced_sources(self):
        """同步写出来的 sources.json 要能被 kctldist 直接吃：四核可分发 + 附件 sha 对得上。"""
        self.sync()
        doc = kctldist.status(REAL_MANIFESTS, self.vdir)
        for pid in vs.PROJECTS:
            self.assertTrue(doc["projects"][pid]["distributable"], pid)
            self.assertFalse(doc["projects"][pid]["vendor"]["tampered"], pid)
            self.assertEqual(doc["projects"][pid]["vendor"]["commit"],
                             self.sources()["projects"][pid]["commit"])
        arts = kctldist.read_artifact_sources(self.vdir)
        self.assertEqual(arts["hysteria2"][0]["requires_marker"], "__HY2_JSON__")
        self.assertEqual(arts["hysteria2"][0]["sha256"],
                         kctldist.sha256_file(os.path.join(
                             self.vdir, "hysteria2", "hy2-panel-b.sh")))

    def test_repository_url_from_remote(self):
        """来历只信内核仓库真实 remote；没有 remote 才退回默认地址。"""
        _git(self.repo("xray"), "remote", "add", "origin",
             "git@github.com:example-org/xray-fork.git")
        self.sync()
        self.assertEqual(self.sources()["projects"]["xray"]["repo"],
                         "https://github.com/example-org/xray-fork")
        self.assertEqual(self.sources()["projects"]["mihomo"]["repo"],
                         "https://github.com/mi1314cat/mihomo--core")

    def test_builtin_returns_refusal_honestly(self):
        """builtin 包装：被拒绝时抛错（任务失败），不返回"成功"。

        注入一律走**环境变量**（发布版目录与内核仓库根都从 env 读），不 `patch`
        模块属性：全量套件里有别的用例先 import 过 `pcc.builtins`，靠 patch 会不稳，
        而 env 是谁读都一样。仓库脏 → builtin 必须抛错，且日志里留下"拒绝"。
        """
        from pcc import builtins
        fn = builtins.BUILTINS["core.sync_vendor"]
        _write(os.path.join(self.repo("xray"), "kctl.sh"), "# dirty\n")
        logs = []
        env = {"PCC_KCTL_VENDOR": self.vdir,
               "PCC_KERNEL_PROJECTS": self.kp,
               "PCC_ARGO_PROJECTS": self.argo}
        with unittest.mock.patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                fn({"project_id": "xray"},
                   lambda stream, line: logs.append((stream, line)),
                   lambda pct, note="": None)
        self.assertTrue(any("拒绝" in line for _s, line in logs))


# =========================================================================== 端点
class _Auth:
    """最小 auth 桩：只决定这个请求是 admin 还是普通用户（与其它 API 测试同一套）。"""

    def __init__(self, role: str = "admin"):
        self.role = role

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        if req.ctx.get("user", {}).get("role") != "admin":
            from pcc.util import forbidden
            raise forbidden("admin required")


class _DB:
    """只记审计的假库：端点里 audit 是旁路，不该影响结论。"""

    def __init__(self):
        self.rows = []

    def audit(self, user, action, **kw):
        self.rows.append({"user": user, "action": action, **kw})


class _Ctx:
    def __init__(self, db):
        self.db = db
        self.ws_routes = []


class VendorApiTest(_Base):
    """两个端点的接线：只读三态 / 同步回执 / 拒绝是结论不是 500 / 非管理员 403。"""

    def _call(self, method, path, body=None, role="admin", query=None):
        from pcc import api_vendor
        from pcc.util import ApiError
        from pcc.web import App, Request, Router
        router = Router()
        self.db = _DB()
        api_vendor.register(router, _Ctx(self.db))
        app = App(router, None)
        app.auth = _Auth(role)
        req = Request()
        req.method = method
        req.path = path
        req.query = query or {}
        req.body = json.dumps(body).encode() if body is not None else b""
        req.ctx = {"user": {"id": 1, "username": "tester", "role": role}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if resp.content_type.startswith("application/json") and isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                pass
        return resp.status, payload

    def _vendor_env(self):
        """把默认发布版目录钉在临时目录（kctldist 认 PCC_KCTL_VENDOR）。"""
        old = os.environ.get("PCC_KCTL_VENDOR")
        os.environ["PCC_KCTL_VENDOR"] = self.vdir
        self.addCleanup(lambda: os.environ.pop("PCC_KCTL_VENDOR", None)
                        if old is None else os.environ.__setitem__("PCC_KCTL_VENDOR", old))

    def test_status_endpoint_shape(self):
        self._vendor_env()
        self.sync()
        status, doc = self._call("GET", "/api/kernels/vendor-status",
                                 query={"kernel_projects": [self.kp],
                                        "argo_projects": [self.argo]})
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["ok"])
        for key in ("kernels", "trees", "summary", "headline", "vendor_dir"):
            self.assertIn(key, doc)
        self.assertEqual(len(doc["kernels"]), 4)
        self.assertEqual(len(doc["trees"]), 1)
        row = doc["kernels"][0]
        for key in ("kernel", "vendor_commit", "repo_commit", "drift", "behind_by", "why"):
            self.assertIn(key, row)
        self.assertFalse(row["drift"])
        self.assertEqual(row["behind_by"], 0)

    def test_status_endpoint_says_unreadable_not_consistent(self):
        """读不到源码仓库 → drift=null + known=false，headline 不许说"全部一致"。"""
        self._vendor_env()
        self.sync()
        # "PCC 装在没有内核源码的机器上"的真实形态：目录在，但里面没有内核仓库
        empty = os.path.join(self.tmp, "empty-kernel-projects")
        os.makedirs(empty, exist_ok=True)
        status, doc = self._call("GET", "/api/kernels/vendor-status",
                                 query={"kernel_projects": [empty],
                                        "argo_projects": [empty]})
        self.assertEqual(status, 200, doc)
        self.assertTrue(all(r["known"] is False for r in doc["kernels"]))
        self.assertTrue(all(r["drift"] is None for r in doc["kernels"]))
        self.assertNotIn("全部一致", doc["headline"])
        self.assertEqual(doc["summary"]["consistent"], 0)

    def test_sync_endpoint_refusal_is_200_with_reason(self):
        """脏仓库：端点返回 200 + ok=false + refusals（不是 500，也不伪造成功）。"""
        self._vendor_env()
        _write(os.path.join(self.repo("xray"), "kctl.sh"), "# dirty\n")
        status, res = self._call("POST", "/api/kernels/vendor-sync",
                                 body={"kernel_projects": self.kp,
                                       "argo_projects": self.argo})
        self.assertEqual(status, 200, res)
        self.assertFalse(res["ok"])
        self.assertTrue(res["refused"])
        self.assertIn("xray", json.dumps(res["refusals"], ensure_ascii=False))
        self.assertEqual([r["action"] for r in self.db.rows], ["kernel.vendor_sync"])
        self.assertEqual(self.db.rows[0]["result"], "refused")

    def test_sync_endpoint_receipt_and_audit(self):
        """正常同步：回执逐核 旧→新 / 字节数，审计记一条 ok。"""
        self._vendor_env()
        status, res = self._call("POST", "/api/kernels/vendor-sync",
                                 body={"kernel_projects": self.kp,
                                       "argo_projects": self.argo})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["kernels"]), 4)
        self.assertTrue(all(r["changed"] for r in res["kernels"]))
        self.assertEqual(self.db.rows[0]["result"], "ok")
        self.assertEqual(self.db.rows[0]["detail"]["changed"], res["changed"]["count"])

    def test_sync_endpoint_requires_admin(self):
        """非管理员 → 403（同步会改 PCC 自己的发布版，只能管理员点）。"""
        self._vendor_env()
        status, res = self._call("POST", "/api/kernels/vendor-sync", body={},
                                 role="user")
        self.assertEqual(status, 403, res)

    def test_sync_endpoint_rejects_missing_dir(self):
        """路径覆盖填错 → 400（不悄悄回落到别的目录）。"""
        self._vendor_env()
        status, res = self._call("POST", "/api/kernels/vendor-sync",
                                 body={"kernel_projects": os.path.join(self.tmp, "typo")})
        self.assertEqual(status, 400, res)
        self.assertEqual(res["code"], "bad_request")


if __name__ == "__main__":
    unittest.main()
