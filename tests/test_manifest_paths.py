"""manifest 的 `exec.path` 必须指向**真机上真的存在**的文件。

为什么需要这条测试（2026-12-10 真机打脸）
-----------------------------------------
`manifests/projects/xray.json` 里三条 PTY 动作指向的文件在真机上一个都不存在：

  * `node.create`        → `{_scripts}/conf/{protocol}.sh`（conf/ 里只有 mknode.sh）
  * `node.delete`        → `{_scripts}/conf/node.sh`       （不存在）
  * `core.update_kernel` → `{_scripts}/install.sh`         （install.sh 是 curl 引导壳，不落盘）

用户在 Web 上点这三条，`scripts.resolve_script` 必然 ScriptNotFound —— 死链。
证据：`handoff/verify-2026-12-10/PANEL-AND-GATE.md` §0 / B-1 / C。本测试把
"声明 ↔ 真机文件" 的一致性钉住，防止下一次 manifest 改动又引入死链。

怎么验（临时假根 + 真实文件名交叉校验）
----------------------------------------
1. 从 `kernel-projects/{xray--core,mihomo--core,sing-box-core,hysteria2-core}`
   读**真实文件名清单** —— 内核仓库就是安装根的内容来源；
2. 按三种根各造一个临时假根（`tempfile`），文件按相对路径空建出来：
     * `{_scripts}` / `{_scripts_base}` = 源码目录，现场就是 `/root/catmi/<kernel>`
       （默认 `PCC_LOCAL_SCRIPTS_BASE=/root/catmi`，见 `server/pcc/config.py`）——
       对内核机来说**与安装根是同一个目录**，所以共用服务端安装根；
     * `{_install_dir}`(server) = 服务端安装根；
     * `{_install_dir}`(client) = 客户端安装根（xray: Client/ 摊平、sing-box: src/client/ 摊平）；
3. 对每条 `kind in (pty, script)` 的动作，把 `exec.path` 的根前缀剥成相对路径，
   断言它在对应假根里是一个**普通文件**；不存在 = 红。
4. `exec.path` 里带**参数模板**（如 `{protocol}`）的按约定跳过 —— 它展开成哪个文件
   取决于运行时参数，静态判不了（任务书明确的口径）。

xray 服务端是唯一"仓库有、真机没有"的偏差，所以它的假根用**报告里实测到的现场
清单**（`XRAY_SERVER_RN_PRESENT`），并反过来断言那批"仓库有、机器没有"的文件确实
被排除 —— 免得把测试写成自说自话。

`kernel-projects` 不在这台机器上时整组跳过（只在有内核仓库的开发/CI 机器上跑）。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_DIR = ROOT / "manifests" / "projects"

#: 四个内核 → kernel-projects 里的仓库目录名
REPO_DIRS = {
    "xray": "xray--core",
    "mihomo": "mihomo--core",
    "sing-box": "sing-box-core",
    "hysteria2": "hysteria2-core",
}

#: 服务端安装器会把内核仓库的某个子树**摊到安装根**上
#: （`<subset>/x.sh` → `<install>/x.sh`）。B-3 实测：sing-box 的入口是
#: /root/catmi/sing-box/sing-box.sh，而仓库里叫 src/sing-box.sh。
SERVER_FLATTEN = {"sing-box": ("src/",)}

#: 客户端安装根同样摊平自己的子树：xray → /opt/xray-browser-dialer/bin/xbd
#: （仓库 Client/bin/xbd）；sing-box → /opt/sb-client/client.sh（仓库 src/client/client.sh）。
CLIENT_FLATTEN = {"xray": ("Client/",), "sing-box": ("src/client/",)}

#: xray 服务端安装根上**实测存在**的文件（2026-12-10 RN，报告 §0 / B-1 / C）。
#: 报告原话：「conf/ 里只有 mknode.sh」「RN 上 xray 只有 kctl.sh」
#:          「core.update_kernel.batch → bin/xray_install.sh（文件存在）」
XRAY_SERVER_RN_PRESENT = frozenset({
    "kctl.sh",
    "bin/xray_install.sh",
    "conf/mknode.sh",
})

#: 报告说"conf/ 里是 json + lib/" ⇒ 这个目录整个在。
XRAY_SERVER_RN_PRESENT_DIRS = ("conf/lib/",)

#: 报告明确证明"仓库里有、真机安装根上没有"的文件（交叉校验用：它们必须真的是
#: 上游文件名，否则说明本测试的现场清单写错了名字，红）。
XRAY_SERVER_RN_ABSENT = (
    "install.sh",              # curl 引导壳，不落盘
    "xray-panel.sh",           # 面板从未落盘（F.1 才补）
    "conf/node.sh",            # 删除节点入口
    "conf/batch.sh",           # 批量生成入口
    "conf/Reality.sh",         # 协议脚本（conf/*.sh 只有 mknode.sh）
    "tools/check_routing_single.sh",
)

#: 只校验这两种 kind：pty = 交互菜单，script = 直接跑脚本；builtin 不落文件。
CHECKED_KINDS = ("pty", "script")

_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}

#: 假根种类：服务端脚本目录 / 客户端脚本目录 / 两个安装根
ROOT_KINDS = ("scripts", "scripts_client", "server", "client")


# --------------------------------------------------------------------------- 工具
def kernel_projects_dir() -> Path | None:
    """找 kernel-projects 根（显式 env 优先，其次相邻的几个常见位置）。"""
    here = ROOT
    cands = [
        os.environ.get("KERNEL_PROJECTS", ""),
        str(here.parent / "kernel-projects"),
        str(here.parent.parent / "kernel-projects"),
        str(here.parent.parent.parent / "kernel-projects"),
        "/root/deepseek/kernel-projects",
    ]
    for cand in cands:
        if not cand:
            continue
        p = Path(cand)
        if p.is_dir() and all((p / d).is_dir() for d in REPO_DIRS.values()):
            return p
    return None


KP = kernel_projects_dir()


def repo_files(kernel: str) -> set[str]:
    """内核仓库里的真实文件名（相对仓库根，posix 风格）。"""
    base = KP / REPO_DIRS[kernel]  # type: ignore[operator]
    out: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        rel_dir = Path(dirpath).relative_to(base).as_posix()
        for name in filenames:
            out.add(name if rel_dir == "." else f"{rel_dir}/{name}")
    return out


def _flatten(files: set[str], prefixes: tuple[str, ...]) -> set[str]:
    extra: set[str] = set()
    for f in files:
        for pref in prefixes:
            if f.startswith(pref) and len(f) > len(pref):
                extra.add(f[len(pref):])
    return extra


def server_root_files(kernel: str) -> set[str]:
    """`{_scripts}` 与 `{_install_dir}`(server) 的假根内容。"""
    repo = repo_files(kernel)
    if kernel == "xray":
        # 现场清单（**不是**整棵仓库）：报告实测服务端安装根只有这些。
        out = set(XRAY_SERVER_RN_PRESENT)
        out |= {f for f in repo
                if any(f.startswith(d) for d in XRAY_SERVER_RN_PRESENT_DIRS)}
        return out
    return repo | _flatten(repo, SERVER_FLATTEN.get(kernel, ()))


def client_root_files(kernel: str) -> set[str]:
    """`{_install_dir}`(client) 的假根内容（客户端安装根）。"""
    repo = repo_files(kernel)
    prefixes = CLIENT_FLATTEN.get(kernel)
    if not prefixes:
        # mihomo / hysteria2 的客户端由同一棵树装出来（install.sh client / 面板自建），
        # 报告没有发现偏差 → 按整棵仓库建模。
        return repo | {"kctl.sh"}
    return _flatten(repo, prefixes) | {"kctl.sh"}


def fake_roots(kernel: str) -> dict[str, set[str]]:
    server = server_root_files(kernel)
    repo = repo_files(kernel)
    return {
        # 服务端：现场 `PCC_LOCAL_SCRIPTS_BASE` 就是 /root/catmi，`{_scripts}` 与
        # 服务端安装根是**同一个目录**（报告里那三条死链正是这么断的）。
        "scripts": server,
        "server": server,
        # 客户端：`Client/...` 这类路径指的是**上游源码树**（客户端安装器从仓库取，
        # 落盘在缓存目录），服务端机根本不装客户端 → 按仓库 + 客户端安装根建模。
        "scripts_client": repo | client_root_files(kernel),
        "client": client_root_files(kernel),
    }


def build_root(files: set[str], dest: Path) -> Path:
    """在临时目录里按相对路径把文件造出来（空文件就够：断言只关心存在性）。"""
    for rel in sorted(files):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    return dest


def load_manifest(kernel: str) -> dict:
    return json.loads((MANIFEST_DIR / f"{kernel}.json").read_text(encoding="utf-8"))


def resolve_rel(exec_spec: dict, role: str) -> tuple[str, str] | None:
    """`exec.path` → (假根种类, 安装根下的相对路径)。

    返回 None = 带参数模板（`{protocol}` 这类），按约定跳过。
    """
    path = str(exec_spec.get("path") or "").strip()
    if not path:
        return None
    kind, rel = "", ""
    if path.startswith("{_install_dir}/"):
        kind, rel = ("client" if role == "client" else "server"), path[len("{_install_dir}/"):]
    elif path.startswith("{_scripts}/"):
        kind = "scripts_client" if role == "client" else "scripts"
        rel = path[len("{_scripts}/"):]
    elif path.startswith("{_scripts_base}/"):
        # 目前没有任何内核动作这么写；真出现时得按"父目录"建模，这里宁可红也不猜。
        raise AssertionError(f"exec.path 不该用 {{_scripts_base}} 拼内核脚本：{path!r}")
    else:
        raise AssertionError(
            f"exec.path 必须用 {{_install_dir}}/{{_scripts}} 声明：{path!r}")
    if "{" in rel:            # 参数模板 → 静态判不了
        return None
    return kind, rel


def iter_checked_actions(kernel: str):
    """(role, action, exec) —— 只给 pty/script 且带 exec.path 的动作。"""
    manifest = load_manifest(kernel)
    roles = (manifest.get("project") or {}).get("roles") or {}
    for act in manifest.get("actions") or []:
        ex = act.get("exec") or {}
        if str(ex.get("kind")) not in CHECKED_KINDS:
            continue
        if not str(ex.get("path") or "").strip():
            continue
        role = str(act.get("role") or "any")
        role = "server" if role == "any" else role
        yield role, act, ex, roles.get(role) or {}


# --------------------------------------------------------------------------- 测试
@unittest.skipUnless(KP, "本机没有 kernel-projects（四个内核仓库），跳过现场清单校验")
class ManifestPathTests(unittest.TestCase):
    """每条 pty/script 动作的 exec.path 都必须在对应内核的假根里存在。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="pcc-manifest-paths-")
        cls.roots: dict[str, dict[str, tuple[Path, set[str]]]] = {}
        for kernel in REPO_DIRS:
            cls.roots[kernel] = {}
            for kind, files in fake_roots(kernel).items():
                dest = Path(cls._tmp.name) / kernel / kind
                build_root(files, dest)
                cls.roots[kernel][kind] = (dest, files)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    # ---- 主断言 -----------------------------------------------------------
    def test_no_declared_path_points_at_a_missing_file(self):
        """发现"指向真机不存在文件"的 exec.path 就红。"""
        problems: list[str] = []
        checked = 0
        for kernel in REPO_DIRS:
            for role, act, ex, _role_info in iter_checked_actions(kernel):
                got = resolve_rel(ex, role)
                if got is None:
                    continue
                kind, rel = got
                checked += 1
                root, _files = self.roots[kernel][kind]
                if not (root / rel).is_file():
                    problems.append(
                        f"{kernel}/{role}/{act.get('id')} ({ex.get('kind')}): "
                        f"exec.path={ex.get('path')!r} → 真机 {kind} 根里没有 {rel}")
        self.assertGreaterEqual(checked, 15, "校验到的动作太少，测试可能没生效")
        self.assertEqual(problems, [],
                         "这些 exec.path 指向真机上不存在的文件（点了必然失败）：\n"
                         + "\n".join(problems))

    def test_only_parameter_templates_are_skipped(self):
        """跳过只能是参数模板（`{protocol}` 这类）。"""
        skipped: list[str] = []
        for kernel in REPO_DIRS:
            for role, act, ex, _ in iter_checked_actions(kernel):
                if resolve_rel(ex, role) is None:
                    skipped.append(f"{kernel}/{role}/{act.get('id')}: {ex.get('path')}")
        for item in skipped:
            self.assertIn("{protocol}", item, f"只有参数模板可以跳过：{item}")

    # ---- 现场清单的交叉校验（防止测试自说自话） ---------------------------
    def test_xray_rn_inventory_names_are_real_upstream_files(self):
        """假根里 xray 的"实测存在"清单必须都是上游真实文件名。"""
        repo = repo_files("xray")
        missing = sorted(f for f in XRAY_SERVER_RN_PRESENT if f not in repo)
        self.assertEqual(missing, [],
                         f"现场清单里的名字在上游仓库找不到（清单写错？）：{missing}")

    def test_xray_reported_absent_files_really_exist_upstream(self):
        """报告说"机器上没有"的那些文件，上游仓库里必须真的有 —— 否则是清单/报告
        对不上，而不是"真机缺文件"。这条同时证明假根是**有意**剔除了它们。"""
        repo = repo_files("xray")
        _root, files = self.roots["xray"]["scripts"]
        for rel in XRAY_SERVER_RN_ABSENT:
            self.assertIn(rel, repo, f"{rel} 不在上游仓库里，报告/清单写错了")
            self.assertNotIn(rel, files,
                             f"{rel} 不该出现在 xray 的服务端假根里（真机实测不存在）")

    def test_other_kernels_fake_roots_cover_whole_repo(self):
        """xray 有实测偏差；另外三个内核必须"仓库里有 = 假根里有"，不许偷偷减料。"""
        for kernel in ("mihomo", "sing-box", "hysteria2"):
            for kind in ("scripts", "server"):
                _root, files = self.roots[kernel][kind]
                missing = sorted(repo_files(kernel) - files)
                self.assertEqual(missing, [],
                                 f"{kernel}/{kind}: 假根缺了仓库文件 {missing[:5]}")

    def test_install_roots_are_the_flattened_subtrees(self):
        """实测入口的布局：sing-box 服务端入口在安装根、客户端入口也摊平。"""
        _root, files = self.roots["sing-box"]["server"]
        self.assertIn("sing-box.sh", files)       # /root/catmi/sing-box/sing-box.sh（B-3）
        self.assertIn("src/sing-box.sh", files)
        _root, files = self.roots["xray"]["client"]
        self.assertIn("bin/xbd", files)           # /opt/xray-browser-dialer/bin/xbd
        self.assertIn("l.sh", files)

    # ---- 三条死链的定点回归 ----------------------------------------------
    def test_xray_dead_links_are_fixed_or_delisted(self):
        """P0-1 的三条：两条改指真机入口，一条下线。"""
        manifest = load_manifest("xray")
        acts = {a["id"]: a for a in manifest["actions"]}

        create = acts["node.create"]
        self.assertEqual(create["exec"]["kind"], "pty")
        self.assertEqual(create["exec"]["path"], "{_scripts}/conf/mknode.sh",
                         "xray 建节点必须指向真机唯一存在的 conf/mknode.sh")

        upd = acts["core.update_kernel"]
        self.assertEqual(upd["exec"]["kind"], "pty")
        self.assertEqual(upd["exec"]["path"], "{_scripts}/bin/xray_install.sh",
                         "xray 内核更新必须走安装根自带的 bin/xray_install.sh")

        self.assertFalse("node.delete" in acts,
                         "conf/node.sh 在真机不存在 → node.delete 必须下线，"
                         "不能留一条点了必然失败的死链")

        # 现场"没有"的文件全钉死：谁再往 xray 的 exec.path 里塞这些就红。
        worst = sorted({str((a.get("exec") or {}).get("path"))
                        for a in manifest["actions"]
                        if any(str((a.get("exec") or {}).get("path") or "").endswith(f"/{rel}")
                               for rel in XRAY_SERVER_RN_ABSENT)})
        self.assertEqual(worst, [], f"xray 仍在引用真机不存在的入口：{worst}")

    def test_every_role_declares_an_absolute_install_dir(self):
        """`{_install_dir}` 得能落到角色声明的安装根上（不许是空/相对路径）。"""
        for kernel in REPO_DIRS:
            for role, act, _ex, role_info in iter_checked_actions(kernel):
                install_dir = str(role_info.get("install_dir") or "")
                self.assertTrue(install_dir.startswith("/"),
                                f"{kernel}/{role}/{act.get('id')}: "
                                f"角色没声明绝对 install_dir（{install_dir!r}）")


if __name__ == "__main__":
    unittest.main()
