"""内核发布版（`vendor/kctl/<kernel>/kctl.sh` 与 `vendor/argo/`）的漂移判定与同步。

## 为什么要有这个模块

`vendor/` 里放的是**内核仓库的发布副本**（`vendor/kctl/sources.json` 记每一份的
commit / sha256 / 字节数），PCC 只分发、不改内容。问题是：内核发了新版，没人知道
—— 用户原话："某个内核如果更新了，它可能有些东西不一样了…如果我们这边没有同步，
就很难受"。所以这里提供两件事：

1. **漂移判定**（`status()`，纯只读）：拿 `sources.json` 记的 commit 与内核仓库
   当前的 `git rev-parse HEAD` 比，得出「一致 / 落后 N 个提交 / 读不到源码仓库」。
   读不到就**如实说读不到**（`known=False`、`drift=None`、带 `why`），绝不报一致。
2. **同步**（`sync()`）：把内核仓库工作树的 `kctl.sh`（hysteria2 还有面板）与 argo
   的整棵树（`git archive HEAD`）复制进 `vendor/`，并重写 `sources.json`。

## 与 `scripts/sync_vendor_kctl.sh` 的关系（**重要，不许悄悄漂移**）

仓库里原来只有那个 bash 脚本会写 `vendor/`。契约要求"不要 shell 出去跑整个脚本，
要在 Python 里调用同一份逻辑"。本模块就是那份逻辑的 Python 实现，逐条对齐脚本：

* 同一组 git 命令（`rev-parse HEAD` / `rev-parse --short` / `log -1 --format=%cI,%s` /
  `config --get remote.origin.url` / `archive HEAD`）；
* 同一份"内核仓库工作树脏 → 整批拒绝、一个文件都不动"的前置校验（脚本踩过坑：
  hysteria2-core 的 rev 12 在脏工作树里躺了很久，谁复制谁把未审代码发出去）；
* `sources.json` 的字段与结构照抄（`projects` / `artifacts` / `trees` 三段同样的键），
  附件 `hy2-panel-b.sh` 的 `requires_marker` 也照抄。

**为什么不能干脆让脚本 import 本模块**：本轮契约 §3 的可改清单里没有 `scripts/`，
所以脚本一个字都没动；两处实现靠测试对齐（`tests/test_vendor_sync.py` 对
`vendor/kctl/sources.json` 的现有结构做结构性断言）。要合并成一份，正确做法是
把 `scripts/sync_vendor_kctl.sh` 改成 `python3 -m pcc.vendor_sync` 的壳。

**本模块相对脚本的三处刻意差异**（都是为了"别让人看不出真假"）：

* 一个文件都没变时**不重写 `sources.json`**（脚本每次都刷 `generated_at`，同步完
  仓库还是脏的，用户会以为"又变了什么"）；
* 找不到 argo 仓库时**保留** `sources.json` 里原有的 `trees.argo` 记录（脚本会把
  它整段删掉，而 `vendor/argo/` 的文件还在 —— 于是发布版看起来像被人改过）；
* **未跟踪文件降级为警告**：脚本的 `git status --porcelain` 把 `?? 未跟踪文件`
  也算脏，于是一个刚放进仓库、还没来得及提交的说明文档就能让同步整批失败
  （本工作区的每个仓库都有一份这样的 `AGENTS.md`）。内核只复制 `kctl.sh` 与附件
  两处、argo 走 `git archive HEAD`，未跟踪文件**不可能是发布内容**，所以这里把它
  列进回执的 `warnings` 并继续；**已跟踪**文件的任何改动仍然整批拒绝（那才可能
  发布出半成品）。

## 边界

* 只读内核仓库的**工作树 / HEAD**：不 fetch、不 pull、不 checkout、不提交；
* 只写 `vendor/` 下的东西（`kctl.sh`、附件、`vendor/argo/`、`sources.json`）；
* 内核仓库脏、文件缺失、没有 git → **整批拒绝**并说清哪个内核、哪几行脏。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import time

from . import kctldist

SCHEMA = 1

#: project id → 内核仓库目录名（与 `manifests/projects/<id>.json` 的 project.id 一致）
KERNEL_DIRS: tuple[tuple[str, str], ...] = (
    ("xray", "xray--core"),
    ("mihomo", "mihomo--core"),
    ("sing-box", "sing-box-core"),
    ("hysteria2", "hysteria2-core"),
)
PROJECTS: tuple[str, ...] = tuple(pid for pid, _ in KERNEL_DIRS)
DIR_OF: dict[str, str] = dict(KERNEL_DIRS)

#: project id → 除 `kctl.sh` 之外必须一起发布的附件（同一内核仓库、同一 commit）
#:   hysteria2: kctl 的写命令全部转交给上游面板 `hy2-panel-b.sh`
ARTIFACTS: dict[str, tuple[str, ...]] = {"hysteria2": ("hy2-panel-b.sh",)}
#: 附件成立的最小内容契约（缺标记 = 版本太旧，落地也不会被内核认）
ARTIFACT_MARKERS: dict[tuple[str, str], str] = {
    ("hysteria2", "hy2-panel-b.sh"): "__HY2_JSON__",
}

#: 整目录项目（argo）：kctl.sh 自己 `source lib/*.sh`，单文件分发跑不起来
TREE_PROJECTS: tuple[str, ...] = ("argo",)
TREE_PATH_ENTRIES: tuple[str, ...] = ("kctl.sh", "install.sh", "lib", "panel")

#: 内核仓库根的环境变量（第一个非空者胜；与脚本的 `KERNEL_PROJECTS` 兼容）
ENV_KERNEL_PROJECTS: tuple[str, ...] = ("PCC_KERNEL_PROJECTS", "KERNEL_PROJECTS")
#: argo 仓库根的环境变量（与脚本的 `ARGO_PROJECT_DIR` 兼容）
ENV_ARGO_PROJECTS: tuple[str, ...] = ("PCC_ARGO_PROJECTS", "ARGO_PROJECT_DIR")


# --------------------------------------------------------------------------- 工具
def _sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _sha256_file(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return ""


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def _git(repo: str, args: list[str], timeout: float = 30.0):
    """跑一条只读 git 命令；git 缺失/超时/不是仓库都返回 None（不抛）。"""
    try:
        return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                              text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_out(repo: str, *args: str) -> str:
    proc = _git(repo, list(args))
    if proc is None or proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def have_git() -> bool:
    return bool(shutil.which("git"))


def vendor_dir_of(vendor_dir: str | None = None) -> str:
    return vendor_dir or kctldist.default_vendor_dir()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --------------------------------------------------------------------------- 仓库定位
def _repo_candidates(name: str) -> list[str]:
    """仓库根的候选位置（相对 PCC 安装根向上找，与脚本完全一致的三个位置）。"""
    root = kctldist.repo_root()
    return [os.path.normpath(os.path.join(root, up, name))
            for up in ("..", os.path.join("..", ".."), os.path.join("..", "..", ".."))]


def _explicit_dir(explicit: str) -> tuple[str, str, list[str]] | None:
    if not explicit:
        return None
    path = os.path.abspath(os.path.expanduser(explicit))
    return (path, "param", [path]) if os.path.isdir(path) else ("", "param", [path])


def _find_dir(name: str, env_keys: tuple[str, ...], *,
              marker_dir: str = "", need_file: str = "") -> tuple[str, str, list[str]]:
    """在 env / 相邻位置里找一个仓库根，返回 `(path, source, probed)`。

    `path == ""` = 找不到（`probed` 是找过的位置，供"读不到"那句话用）。
    显式指定（env）却不存在时**不回落**：用户以为自己指定了哪份，就得报哪份。
    """
    for key in env_keys:
        raw = (os.environ.get(key) or "").strip()
        if not raw:
            continue
        path = os.path.abspath(os.path.expanduser(raw))
        return (path, f"env:{key}", [path]) if os.path.isdir(path) else ("", f"env:{key}", [path])
    probed: list[str] = []
    for cand in _repo_candidates(name):
        probed.append(cand)
        if not os.path.isdir(cand):
            continue
        if marker_dir and not os.path.isdir(os.path.join(cand, marker_dir)):
            continue
        if need_file and not os.path.isfile(os.path.join(cand, need_file)):
            continue
        return cand, "nearby", probed
    return "", "nearby", probed


def kernel_projects_dir(explicit: str = "") -> tuple[str, str, list[str]]:
    """内核仓库根（`kernel-projects/` 那一层）。优先级：显式参数 > env > 相邻位置。"""
    found = _explicit_dir(explicit)
    if found is not None:
        return found
    return _find_dir("kernel-projects", ENV_KERNEL_PROJECTS, marker_dir=DIR_OF["hysteria2"])


def argo_projects_dir(explicit: str = "") -> tuple[str, str, list[str]]:
    """argo 仓库根（整目录项目；找不到只影响 argo 那一段，不影响四内核）。"""
    found = _explicit_dir(explicit)
    if found is not None:
        return found
    hit = _find_dir("argo-project", ENV_ARGO_PROJECTS, marker_dir=".git", need_file="kctl.sh")
    if hit[0]:
        return hit
    # 目录名不叫 argo-project 时再宽松找一次：兄弟目录里"有 kctl.sh + .git"的那个
    root = kctldist.repo_root()
    for up in ("..", os.path.join("..", "..")):
        parent = os.path.normpath(os.path.join(root, up))
        try:
            entries = sorted(os.listdir(parent))
        except OSError:
            continue
        for name in entries:
            if name in ("kernel-projects", "proxy-control-center"):
                continue
            cand = os.path.join(parent, name)
            if (os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "kctl.sh"))
                    and os.path.isdir(os.path.join(cand, ".git"))):
                return cand, "nearby", hit[2] + [cand]
    return hit


# --------------------------------------------------------------------------- 仓库快照
def repo_snapshot(pid: str, repo: str) -> dict:
    """某个仓库的**只读**快照：commit / 时间 / 主题 / 是否脏（脏文件逐行列出）。"""
    info = {"kernel": pid, "repo": repo or "", "exists": bool(repo) and os.path.isdir(repo),
            "is_git": False, "readable": False, "commit": "", "commit_short": "",
            "commit_date": "", "commit_subject": "", "dirty": False,
            "dirty_files": [], "untracked": False, "untracked_files": [], "why": ""}
    if not info["exists"]:
        info["why"] = f"内核源码仓库不存在：{repo or '（没找到内核仓库根）'}"
        return info
    if not os.path.isdir(os.path.join(repo, ".git")):
        info["why"] = f"不是 git 仓库（没有 .git）：{repo}"
        return info
    info["is_git"] = True
    if not have_git():
        info["why"] = "本机没有 git 可执行文件，读不到内核仓库的 commit"
        return info
    # 一次 git 拿全四个字段（逐个 `git rev-parse` 要起 3 个进程，太贵；
    # 数据完全一样：%H 全 sha / %h 短 sha / %cI ISO 时间 / %s 主题）
    raw = _git_out(repo, "log", "-1", "--format=%H%n%h%n%cI%n%s")
    parts = raw.split("\n") if raw else []
    commit = parts[0].strip() if parts else ""
    if not commit:
        info["why"] = f"读不到 HEAD（仓库可能损坏或还没有提交）：{repo}"
        return info
    info.update(readable=True, commit=commit,
                commit_short=(parts[1].strip() if len(parts) > 1 else "") or commit[:7],
                commit_date=parts[2].strip() if len(parts) > 2 else "",
                commit_subject="\n".join(parts[3:]).strip() if len(parts) > 3 else "")
    lines = [ln for ln in _git_out(repo, "status", "--porcelain").splitlines() if ln.strip()]
    # `??` = 未跟踪文件（不在 git 的账上，也进不了内核的发布集合：内核只复制
    # kctl.sh/附件，argo 走 git archive HEAD）→ 只当警告，不当"脏"。
    tracked = [ln for ln in lines if not ln.startswith("??")]
    untracked = [ln[3:].strip() for ln in lines if ln.startswith("??")]
    info["dirty"] = bool(tracked)
    info["dirty_files"] = tracked[:20]
    info["untracked"] = bool(untracked)
    info["untracked_files"] = untracked[:20]
    return info


def repo_info(pid: str, kp_dir: str) -> dict:
    """内核仓库快照（`kp_dir` 是 `kernel-projects/` 那层，按 DIR_OF 拼目录名）。"""
    return repo_snapshot(pid, os.path.join(kp_dir, DIR_OF.get(pid, pid)) if kp_dir else "")


def _ahead_behind(repo: str, base_commit: str, head_commit: str) -> dict:
    """`head` 相对 `base` 的领先/落后提交数（拿不到就说拿不到，绝不猜 0）。

    * `behind_by` = base（发布版）落后 head（内核仓库）多少个提交
      —— 界面上那句「落后 N 个提交」就是它；
    * `ahead_by`  = base 比 head 新多少个提交（仓库被回退/换过时才出现）；
    * 两者都不在对方历史里（历史被改写）→ 两个都是 None + `why`。
    """
    out = {"behind_by": None, "ahead_by": None, "linear": False, "why": ""}
    if not (base_commit and head_commit):
        out["why"] = "缺少可比对的 commit"
        return out
    if not have_git():
        out["why"] = "本机没有 git 可执行文件"
        return out
    fwd = _git(repo, ["merge-base", "--is-ancestor", base_commit, head_commit])
    if fwd is not None and fwd.returncode == 0:
        out["linear"] = True
        raw = _git_out(repo, "rev-list", "--count", f"{base_commit}..{head_commit}")
        out["behind_by"] = int(raw) if raw.isdigit() else None
        raw = _git_out(repo, "rev-list", "--count", f"{head_commit}..{base_commit}")
        out["ahead_by"] = int(raw) if raw.isdigit() else None
        return out
    back = _git(repo, ["merge-base", "--is-ancestor", head_commit, base_commit])
    if back is not None and back.returncode == 0:
        out["linear"] = True
        raw = _git_out(repo, "rev-list", "--count", f"{head_commit}..{base_commit}")
        out["ahead_by"] = int(raw) if raw.isdigit() else None
        out["behind_by"] = 0
        return out
    out["why"] = ("发布版记录的 commit 与内核仓库 HEAD 不在同一条历史上"
                  "（仓库被改写或换了仓库），数不出提交数")
    return out


def _drift_row(pid: str, vendor_commit: str, info: dict) -> dict:
    """把「发布版记录的 commit」与「仓库 HEAD」比成一行结论。**纯判定，不猜**。"""
    row = {
        "kernel": pid,
        "repo": info.get("repo") or "",
        "repo_readable": bool(info.get("readable")),
        "vendor_commit": vendor_commit or "",
        "vendor_commit_short": (vendor_commit or "")[:7],
        "repo_commit": info.get("commit") or "",
        "repo_commit_short": info.get("commit_short") or "",
        "repo_commit_date": info.get("commit_date") or "",
        "repo_commit_subject": info.get("commit_subject") or "",
        # known=False 就是"判不了"：绝不写成 drift=False（那等于谎报一致）
        "known": False,
        "drift": None,
        "behind_by": None,
        "ahead_by": None,
        "dirty": bool(info.get("dirty")),
        "dirty_files": list(info.get("dirty_files") or ()),
        "untracked": bool(info.get("untracked")),
        "untracked_files": list(info.get("untracked_files") or ()),
        "why": "",
    }
    if not vendor_commit:
        row["why"] = ("sources.json 里没有这个内核的 commit 记录"
                      "（发布版来历不明：先跑一次同步把它补上）")
        return row
    if not info.get("readable"):
        row["why"] = info.get("why") or "读不到内核源码仓库"
        return row
    row["known"] = True
    counts = _ahead_behind(info["repo"], vendor_commit, info["commit"])
    row["behind_by"] = counts["behind_by"]
    row["ahead_by"] = counts["ahead_by"]
    if info["commit"] == vendor_commit:
        row["drift"] = False
        row["why"] = "一致：发布版就是内核仓库当前 HEAD"
    else:
        row["drift"] = True
        if counts["behind_by"]:
            row["why"] = (f"落后 {counts['behind_by']} 个提交：内核仓库已经往前走了，"
                          f"发布版还停在 {row['vendor_commit_short']}")
        elif counts["ahead_by"]:
            row["why"] = (f"发布版比内核仓库 HEAD 新 {counts['ahead_by']} 个提交"
                          f"（仓库被回退或换过，需要人工确认后再同步）")
        else:
            row["why"] = counts["why"] or f"commit 不同（发布版 {row['vendor_commit_short']}）"
    if row["dirty"]:
        row["why"] = (row["why"] + "；注意：内核仓库工作树有未提交改动，"
                      "同步会被如实拒绝（发布产物不能来自脏工作树）")
    return row


# --------------------------------------------------------------------------- 漂移状态
def status(vendor_dir: str | None = None, *, kernel_projects: str = "",
           argo_projects: str = "") -> dict:
    """只读：每个内核（含 argo）的「发布版 commit vs 内核仓库 HEAD」。

    返回 `kernels` / `trees` / `summary` / `headline`。任何一项读不到都写
    `known=False` + `why`，**不写 drift=False**（"读不到"不等于"一致"）。
    """
    vdir = vendor_dir_of(vendor_dir)
    kp, kp_src, kp_probed = kernel_projects_dir(kernel_projects)
    ar, ar_src, ar_probed = argo_projects_dir(argo_projects)
    sources = kctldist.read_sources(vdir)
    tree_sources = kctldist.read_tree_sources(vdir)
    kernels = []
    for pid in PROJECTS:
        meta = sources.get(pid) or {}
        if kp:
            info = repo_info(pid, kp)
        else:
            info = {"kernel": pid, "repo": "", "readable": False, "commit": "",
                    "why": "读不到内核源码仓库根（找过：" + "、".join(kp_probed) + "）"}
        row = _drift_row(pid, str(meta.get("commit") or ""), info)
        row["vendor_bytes"] = int(meta.get("bytes") or 0)
        kernels.append(row)
    trees = []
    for pid in TREE_PROJECTS:
        meta = tree_sources.get(pid) or {}
        if ar:
            info = repo_snapshot(pid, ar)
        else:
            info = {"kernel": pid, "repo": "", "readable": False, "commit": "",
                    "why": "读不到 argo 源码仓库根（找过：" + "、".join(ar_probed) + "）"}
        row = _drift_row(pid, str(meta.get("commit") or ""), info)
        row["kind"] = "tree"
        row["vendor_files"] = len(meta.get("files") or ())
        trees.append(row)
    rows = kernels + trees
    consistent = sum(1 for r in rows if r["known"] and not r["drift"])
    drifted = sum(1 for r in rows if r["known"] and r["drift"])
    unreadable = sum(1 for r in rows if not r["known"])
    return {
        "schema": SCHEMA,
        "generated_at": _now(),
        "vendor_dir": vdir,
        "kernel_projects": {"path": kp, "source": kp_src, "probed": kp_probed},
        "argo_projects": {"path": ar, "source": ar_src, "probed": ar_probed},
        "kernels": kernels,
        "trees": trees,
        "summary": {"total": len(rows), "consistent": consistent,
                    "drift": drifted, "unreadable": unreadable},
        # 给界面一句话：读不到源码仓库时**必须**说读不到，不许说"一致"
        "headline": _headline(consistent, drifted, unreadable),
    }


def _headline(consistent: int, drifted: int, unreadable: int) -> str:
    total = consistent + drifted + unreadable
    if total and consistent == total:
        return f"全部一致（{consistent}/{total}）：发布版就是内核仓库当前 HEAD"
    parts = []
    if drifted:
        parts.append(f"{drifted} 个落后")
    if unreadable:
        parts.append(f"{unreadable} 个读不到源码仓库")
    if not parts:
        return "没有可比对的发布版记录"
    text = "，".join(parts)
    if drifted:
        text += "：内核仓库有更新，发布版还没跟上（点「同步」拉齐）"
    if unreadable:
        text += "；读不到的不等于一致"
    return text


# --------------------------------------------------------------------------- 同步
def _repo_url(repo: str, dirname: str) -> str:
    """仓库的来历 URL：只信内核仓库**真实的 remote**，没有才退回默认地址。"""
    remote = _git_out(repo, "config", "--get", "remote.origin.url")
    if remote.startswith("git@"):
        url = "https://github.com/" + remote.split(":", 1)[1]
    elif remote.startswith("http"):
        url = remote
    else:
        url = f"https://github.com/mi1314cat/{dirname}"
    return url.removesuffix(".git")


def _tree_files(root: str) -> list[str]:
    """发布版树里**该分发**的相对路径（与 kctldist.tree_files 同一口径）。"""
    out: list[str] = []
    for entry in TREE_PATH_ENTRIES:
        path = os.path.join(root, entry)
        if os.path.isfile(path):
            out.append(entry)
            continue
        if not os.path.isdir(path):
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if fn.startswith(".") or fn.endswith((".bak", ".tmp", ".swp", "~")):
                    continue
                out.append(os.path.relpath(os.path.join(dirpath, fn), root)
                           .replace(os.sep, "/"))
    return sorted(out)


def _archive_tree(repo: str, dest: str) -> tuple[bool, str, list[str]]:
    """把 argo 的 `git archive HEAD …` 解开到 `dest`（整棵树发布，取**已提交**内容）。

    走 `git archive` 而不是拷工作树：工作树里有未提交改动时，发布出去的必须是
    已提交的内容（脚本同一条理由）。用内存 bytes + `tarfile` 解包，不落临时目录。
    """
    if not have_git():
        return False, "本机没有 git 可执行文件", []
    try:
        proc = subprocess.run(
            ["git", "-C", repo, "archive", "HEAD", *TREE_PATH_ENTRIES],
            capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"git archive 调用失败：{exc}", []
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        return False, (f"git archive 失败（HEAD 里缺 {'/'.join(TREE_PATH_ENTRIES)}？）："
                       f"{err}"), []
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tar:
            members = []
            for m in tar.getmembers():
                name = m.name.lstrip("./")
                # 安全：不许绝对路径 / 上跳（发布产物只会落到 vendor/argo 下面）
                if not name or name.startswith("/") or ".." in name.split("/"):
                    continue
                if not (m.isfile() or m.isdir()):
                    continue
                members.append(m)
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            os.makedirs(dest, exist_ok=True)
            # 新版本 Python 要求显式 filter；老版本没有这个参数
            try:
                tar.extractall(dest, members=members, filter="data")
            except TypeError:
                tar.extractall(dest, members=members)
    except (tarfile.TarError, OSError) as exc:
        return False, f"解包 git archive 失败：{exc}", []
    # 执行位：脚本对 kctl.sh / install.sh 与 lib、panel 下的 *.sh 一律 chmod 0755。
    # git archive 只带 git 记的权限（很多库文件是 0644），不补的话每次同步都会
    # 在 git 里多出一条"模式变了"的噪音 —— 内容一个字都没变却被记成改动。
    for rel in _tree_files(dest):
        if not rel.endswith(".sh"):
            continue
        path = os.path.join(dest, rel)
        try:
            mode = os.stat(path).st_mode
            if not (mode & 0o111):
                os.chmod(path, mode | 0o111)
        except OSError:
            pass
    tops = sorted({m.name.lstrip("./").split("/")[0] for m in members})
    return True, "", tops


def _copy_if_changed(src: str, dest: str) -> dict:
    """内容不同才覆盖（与脚本的 `cmp -s` 一致：相同就不刷 mtime），并补执行位。"""
    new = _read_bytes(src)
    old = _read_bytes(dest) if os.path.isfile(dest) else b""
    changed = new != old
    if changed:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(new)
    try:
        mode = os.stat(dest).st_mode
        if not (mode & 0o111):
            os.chmod(dest, mode | 0o111)
    except OSError:
        pass
    return {"changed": changed, "bytes": len(new), "old_bytes": len(old),
            "sha256": _sha256(new), "old_sha256": _sha256(old) if old else ""}


def _read_sources_doc(vdir: str) -> dict:
    path = os.path.join(vdir, "sources.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh) or {}
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _refusal(kernel: str, reason: str, files: list[str] | None = None) -> dict:
    row = {"kernel": kernel, "reason": reason}
    if files:
        row["files"] = files
    return row


def _preflight(pid: str, kp_dir: str) -> tuple[dict, list[dict], list[dict]]:
    """同步前的逐核体检：返回 `(仓库快照, 拒绝项, 警告项)`。

    拒绝项 = 会发布半成品（已跟踪文件的未提交改动 / 缺文件 / 读不到）；
    警告项 = 与发布内容无关但值得说一声（未跟踪文件、argo 按 HEAD 发布 …）。
    """
    info = repo_info(pid, kp_dir)
    refusals: list[dict] = []
    warnings: list[dict] = []
    if not info["exists"]:
        refusals.append(_refusal(pid, f"内核源码仓库不存在：{info['repo']}"))
        return info, refusals, warnings
    if not info["is_git"]:
        refusals.append(_refusal(pid, f"不是 git 仓库（没有 .git）：{info['repo']}"))
        return info, refusals, warnings
    if not info["readable"]:
        refusals.append(_refusal(pid, info["why"] or "读不到 HEAD"))
        return info, refusals, warnings
    if info["dirty"]:
        refusals.append(_refusal(
            pid,
            "内核仓库工作树有未提交改动 → 拒绝复制（发布产物不能来自脏工作树，"
            "先把内核仓库提交干净）",
            info["dirty_files"]))
    # 未跟踪文件不在发布集合里 → 只提醒，不拦（见模块注释的"三处刻意差异"）
    if info.get("untracked"):
        warnings.append(_refusal(
            pid, f"仓库里有 {len(info.get('untracked_files') or [])} 个未跟踪文件，"
                 "不在本次发布范围（不影响复制）",
            info.get("untracked_files")))
    kctl = os.path.join(info["repo"], "kctl.sh")
    if not os.path.isfile(kctl):
        refusals.append(_refusal(pid, f"找不到 {kctl}"))
    for name in ARTIFACTS.get(pid, ()):
        apath = os.path.join(info["repo"], name)
        if not os.path.isfile(apath):
            refusals.append(_refusal(pid, f"找不到发布版附件 {apath}"))
            continue
        marker = ARTIFACT_MARKERS.get((pid, name), "")
        if marker and marker.encode() not in _read_bytes(apath):
            refusals.append(_refusal(
                pid, f"附件 {name} 里没有 {marker} 标记（版本太旧，落地也不会被内核认）"))
    return info, refusals, warnings


def _copy_one(pid: str, name: str, info: dict, vdir: str, dry_run: bool) -> dict:
    src = os.path.join(info["repo"], name)
    dest = os.path.join(vdir, pid, name)
    if dry_run:
        new, old = _read_bytes(src), (_read_bytes(dest) if os.path.isfile(dest) else b"")
        return {"changed": new != old, "bytes": len(new), "old_bytes": len(old),
                "sha256": _sha256(new), "old_sha256": _sha256(old) if old else ""}
    return _copy_if_changed(src, dest)


def sync(dry_run: bool = False, vendor_dir: str | None = None, *,
         kernel_projects: str = "", argo_projects: str = "",
         log_cb=None, progress_cb=None) -> dict:
    """把内核仓库的发布文件复制进 `vendor/` 并重写 `sources.json`。

    回执（每个内核一条）：`old_commit` / `new_commit` / `bytes` / `old_bytes` /
    `changed`（内容真的变了）/ `commit_changed` / `status`（synced | uptodate）。
    内核仓库脏 / 缺文件 / 读不到 → **整批拒绝**：`ok=False`、`refused=True`、
    `refusals` 里逐条写清哪个内核、哪几行脏，`vendor/` 一个字节都不动。
    """
    def log(stream: str, line: str) -> None:
        if log_cb:
            log_cb(stream, line)

    def progress(pct: int, note: str = "") -> None:
        if progress_cb:
            progress_cb(pct, note)

    vdir = vendor_dir_of(vendor_dir)
    progress(2, "locate")
    kp, kp_src, kp_probed = kernel_projects_dir(kernel_projects)
    ar, ar_src, ar_probed = argo_projects_dir(argo_projects)
    base = {"schema": SCHEMA, "generated_at": _now(), "dry_run": bool(dry_run),
            "vendor_dir": vdir,
            "kernel_projects": {"path": kp, "source": kp_src, "probed": kp_probed},
            "argo_projects": {"path": ar, "source": ar_src, "probed": ar_probed}}
    if not kp:
        return {**base, "ok": False, "refused": True,
                "refusals": [_refusal(
                    "*", "读不到内核源码仓库根（找过：" + "、".join(kp_probed) + "）："
                         "PCC 装在没有内核源码的机器上，同步无从谈起")],
                "warnings": [], "kernels": [], "artifacts": [], "trees": [],
                "changed": {"kernels": [], "artifacts": [], "trees": [], "count": 0},
                "sources": {"path": os.path.join(vdir, "sources.json"),
                            "written": False, "unchanged": True},
                "summary": "拒绝同步：读不到内核源码仓库"}

    # ---- 1) 整体体检：任何一个内核脏或缺失都不动手（避免"复制一半"）
    progress(10, "preflight")
    infos: dict[str, dict] = {}
    refusals: list[dict] = []
    warnings: list[dict] = []
    for pid in PROJECTS:
        info, bad, notes = _preflight(pid, kp)
        infos[pid] = info
        refusals.extend(bad)
        warnings.extend(notes)
        log("meta", f"体检 {pid}: " + (bad[0]["reason"] if bad
                                       else f"干净 {info['commit_short']}"))
    if refusals:
        progress(100, "refused")
        return {**base, "ok": False, "refused": True, "refusals": refusals,
                "warnings": warnings, "kernels": [], "artifacts": [], "trees": [],
                "changed": {"kernels": [], "artifacts": [], "trees": [], "count": 0},
                "sources": {"path": os.path.join(vdir, "sources.json"),
                            "written": False, "unchanged": True},
                "summary": "拒绝同步：" + "；".join(
                    f"{r['kernel']} {r['reason']}" for r in refusals[:5])}

    # ---- 2) 复制四个内核的单文件（+ 附件）
    old_doc = _read_sources_doc(vdir)
    old_projects = old_doc.get("projects") if isinstance(old_doc.get("projects"), dict) else {}
    old_artifacts = old_doc.get("artifacts") if isinstance(old_doc.get("artifacts"), dict) else {}
    old_trees = old_doc.get("trees") if isinstance(old_doc.get("trees"), dict) else {}

    new_projects: dict[str, dict] = {}
    kernel_rows: list[dict] = []
    artifact_rows: list[dict] = []
    #: sources.json 的 `artifacts` 段（**不是**回执行：字段要能被 kctldist 直接消费）
    sources_artifacts: dict[str, list[dict]] = {}
    for idx, pid in enumerate(PROJECTS):
        info = infos[pid]
        progress(20 + idx * 12, f"copy {pid}")
        res = _copy_one(pid, "kctl.sh", info, vdir, dry_run)
        blob = _read_bytes(os.path.join(info["repo"], "kctl.sh"))
        new_projects[pid] = {
            "repo": _repo_url(info["repo"], DIR_OF[pid]),
            "worktree": f"kernel-projects/{DIR_OF[pid]}",
            "commit": info["commit"],
            "commit_short": info["commit_short"],
            "commit_date": info["commit_date"],
            "commit_subject": info["commit_subject"],
            "path": "kctl.sh",
            "bytes": len(blob),
            "sha256": _sha256(blob),
            "schema": 1,
        }
        old_commit = str((old_projects.get(pid) or {}).get("commit") or "")
        row = {
            "kernel": pid,
            "old_commit": old_commit,
            "old_commit_short": old_commit[:7],
            "new_commit": info["commit"],
            "new_commit_short": info["commit_short"],
            "commit_changed": bool(old_commit and old_commit != info["commit"]),
            "commit_date": info["commit_date"],
            "commit_subject": info["commit_subject"],
            "bytes": res["bytes"],
            "old_bytes": res["old_bytes"],
            "changed": bool(res["changed"]),
            "sha256": res["sha256"],
            "old_sha256": res["old_sha256"],
            "status": "synced" if res["changed"] else "uptodate",
        }
        kernel_rows.append(row)
        log("meta", f"{pid}: {row['old_commit_short'] or '(无记录)'} → "
                    f"{row['new_commit_short']}，{row['bytes']}B，"
                    + ("已更新" if row["changed"] else "已是最新"))
        for name in ARTIFACTS.get(pid, ()):
            ares = _copy_one(pid, name, info, vdir, dry_run)
            ablob = _read_bytes(os.path.join(info["repo"], name))
            artifact_rows.append({
                "kernel": pid, "name": name, "path": f"{pid}/{name}",
                "bytes": len(ablob), "old_bytes": ares["old_bytes"],
                "sha256": _sha256(ablob), "changed": bool(ares["changed"]),
                "old_commit": old_commit, "old_commit_short": old_commit[:7],
                "new_commit": info["commit"],
                "new_commit_short": info["commit_short"],
                "commit_short": info["commit_short"],
                "requires_marker": ARTIFACT_MARKERS.get((pid, name), ""),
                "status": "synced" if ares["changed"] else "uptodate",
            })
            # sources.json 里的附件记录**不是**回执行：它要能被 kctldist 直接消费
            # （read_artifact_sources 认 sha256 / bytes / commit …），字段与脚本一致。
            sources_artifacts.setdefault(pid, []).append({
                "name": name,
                "path": f"{pid}/{name}",
                "bytes": len(ablob),
                "sha256": _sha256(ablob),
                "repo": new_projects[pid]["repo"],
                "worktree": f"kernel-projects/{DIR_OF[pid]}",
                "commit": info["commit"],
                "commit_short": info["commit_short"],
                "commit_date": info["commit_date"],
                "commit_subject": info["commit_subject"],
                "requires_marker": ARTIFACT_MARKERS.get((pid, name), ""),
                "schema": 1,
            })

    # ---- 3) argo：整棵树（取 HEAD 的内容）
    tree_rows: list[dict] = []
    new_trees: dict[str, dict] = {}
    for pid in TREE_PROJECTS:
        progress(75, f"copy {pid}")
        old_meta = old_trees.get(pid) if isinstance(old_trees.get(pid), dict) else {}
        old_commit = str(old_meta.get("commit") or "")
        if not ar:
            # 读不到 argo 仓库：vendor/argo 与 sources.json 里的记录**原样保留**
            # （脚本会把 trees 整段删掉，而 vendor/argo 的文件还在 → 看起来像被改过）
            if old_meta:
                new_trees[pid] = old_meta
            tree_rows.append({
                "kernel": pid, "old_commit": old_commit,
                "old_commit_short": old_commit[:7], "new_commit": "",
                "new_commit_short": "", "commit_changed": False, "bytes": 0,
                "old_bytes": 0, "changed": False, "files": 0, "status": "unreadable",
                "why": "读不到 argo 源码仓库根（找过：" + "、".join(ar_probed) + "）："
                       "vendor/argo 与 sources.json 的 argo 记录原样保留",
            })
            log("stderr", f"{pid}: " + tree_rows[-1]["why"])
            continue
        info = repo_snapshot(pid, ar)
        dest = kctldist.tree_vendor_root(pid, vdir)
        if not info["readable"]:
            if old_meta:
                new_trees[pid] = old_meta
            tree_rows.append({
                "kernel": pid, "old_commit": old_commit,
                "old_commit_short": old_commit[:7], "new_commit": "",
                "new_commit_short": "", "commit_changed": False, "bytes": 0,
                "old_bytes": 0, "changed": False, "files": 0, "status": "unreadable",
                "why": info["why"] or "读不到 argo 仓库",
            })
            log("stderr", f"{pid}: " + tree_rows[-1]["why"])
            continue
        old_files = [r for r in (old_meta.get("files") or ()) if isinstance(r, dict)]
        old_bytes = sum(int(r.get("bytes") or 0) for r in old_files)
        old_shas = {str(r.get("path") or ""): str(r.get("sha256") or "") for r in old_files}
        if dry_run:
            # 预演不解包：只比 commit（解包会动 vendor/argo，那就不是预演了）
            files = _tree_files(dest) if os.path.isdir(dest) else []
            file_rows = [{"path": rel, "bytes": 0, "sha256": ""} for rel in files]
            ok, why, tops = True, "", list(TREE_PATH_ENTRIES)
            changed = info["commit"] != old_commit
        else:
            ok, why, tops = _archive_tree(info["repo"], dest)
            if not ok:
                if old_meta:
                    new_trees[pid] = old_meta
                tree_rows.append({
                    "kernel": pid, "old_commit": old_commit,
                    "old_commit_short": old_commit[:7], "new_commit": "",
                    "new_commit_short": "", "commit_changed": False, "bytes": 0,
                    "old_bytes": 0, "changed": False, "files": 0,
                    "status": "failed", "why": why,
                })
                log("stderr", f"{pid}: {why}")
                continue
            files = _tree_files(dest)
            file_rows, total = [], 0
            for rel in files:
                blob = _read_bytes(os.path.join(dest, rel))
                total += len(blob)
                file_rows.append({"path": rel, "bytes": len(blob), "sha256": _sha256(blob)})
            new_shas = {r["path"]: r["sha256"] for r in file_rows}
            changed = bool(new_shas != old_shas or info["commit"] != old_commit)
        if not file_rows and ok and not dry_run:
            # 解包成功但一个文件都没有 = 发布版树是空的，这是失败不是"没变化"
            tree_rows.append({
                "kernel": pid, "old_commit": old_commit,
                "old_commit_short": old_commit[:7], "new_commit": "",
                "new_commit_short": "", "commit_changed": False, "bytes": 0,
                "old_bytes": 0, "changed": False, "files": 0,
                "status": "failed",
                "why": f"git archive 解出来是空的（HEAD 里没有 {'/'.join(TREE_PATH_ENTRIES)}）",
            })
            new_trees[pid] = old_meta or {}
            log("stderr", f"{pid}: " + tree_rows[-1]["why"])
            continue
        new_trees[pid] = {
            # 来历只信真实 remote；没有 remote 时用**项目 id**（argo）而不是目录名，
            # 与脚本一致（否则本地克隆出来的一次同步会凭空改掉 sources.json 里的 repo）
            "repo": _repo_url(info["repo"], pid),
            "worktree": "../" + os.path.basename(info["repo"].rstrip("/")),
            "commit": info["commit"],
            "commit_short": info["commit_short"],
            "commit_date": info["commit_date"],
            "commit_subject": info["commit_subject"],
            "path": f"vendor/{pid}/（整目录：kctl.sh + install.sh + lib/ + panel/）",
            "files": file_rows,
            "schema": 1,
        }
        tree_rows.append({
            "kernel": pid, "old_commit": old_commit,
            "old_commit_short": old_commit[:7],
            "new_commit": info["commit"], "new_commit_short": info["commit_short"],
            "commit_changed": bool(old_commit and old_commit != info["commit"]),
            "bytes": sum(int(r.get("bytes") or 0) for r in file_rows),
            "old_bytes": old_bytes, "changed": bool(changed),
            "files": len(file_rows), "tops": tops,
            "status": "synced" if changed else "uptodate",
        })
        log("meta", f"{pid}: {old_commit[:7] or '(无记录)'} → {info['commit_short']}，"
                    f"{len(file_rows)} 个文件 / "
                    f"{sum(int(r.get('bytes') or 0) for r in file_rows)}B，"
                    + ("已更新" if changed else "已是最新")
                    + ("（工作树有未提交改动：按 HEAD 发布）" if info["dirty"] else ""))

    # ---- 4) sources.json（内容没变就不写，免得"同步完仓库还是脏的"）
    progress(90, "sources.json")
    new_doc = {
        "_comment": (old_doc.get("_comment") or
                     "发布产物清单：vendor/kctl/<project>/kctl.sh（及 artifacts 里的附件，"
                     "如 hysteria2 面板）的来历。由人工/脚本从四个内核仓库原样复制，"
                     "PCC 只负责分发，不改内容。改动请回内核仓库，"
                     "然后重跑 scripts/sync_vendor_kctl.sh 更新本文件。"),
        "schema": 1,
        "generated_at": old_doc.get("generated_at") or _now(),
        "projects": new_projects,
        "artifacts": sources_artifacts,
        "trees": {k: v for k, v in new_trees.items() if v},
    }

    def _body(doc: dict) -> str:
        return json.dumps({k: doc.get(k) or {} for k in ("projects", "artifacts", "trees")},
                          ensure_ascii=False, sort_keys=True)

    same_body = _body(new_doc) == _body(old_doc)
    written = False
    if not dry_run and not same_body:
        new_doc["generated_at"] = _now()
        os.makedirs(vdir, exist_ok=True)
        path = os.path.join(vdir, "sources.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(new_doc, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        written = True

    changed_kernels = [r["kernel"] for r in kernel_rows if r["changed"]]
    changed_arts = [f"{r['kernel']}/{r['name']}" for r in artifact_rows if r["changed"]]
    changed_trees = [r["kernel"] for r in tree_rows if r["changed"]]
    progress(100, "done")
    return {
        **base,
        "ok": True,
        "refused": False,
        "refusals": [],
        "warnings": warnings,
        "kernels": kernel_rows,
        "artifacts": artifact_rows,
        "trees": tree_rows,
        "changed": {"kernels": changed_kernels, "artifacts": changed_arts,
                    "trees": changed_trees,
                    "count": len(changed_kernels) + len(changed_arts) + len(changed_trees)},
        "sources": {"path": os.path.join(vdir, "sources.json"),
                    "written": written, "unchanged": same_body},
        "summary": _summary_text(kernel_rows, artifact_rows, tree_rows, dry_run),
    }


def _summary_text(kernel_rows: list[dict], artifact_rows: list[dict],
                  tree_rows: list[dict], dry_run: bool) -> str:
    rows = kernel_rows + artifact_rows + tree_rows
    total = len(rows)
    if not total:
        return "没有可比对的发布版"
    changed = [r for r in rows if r.get("changed")]
    if not changed:
        return f"已是最新（{total} 项发布版与内核仓库一致，没有改动）"
    names = []
    for r in changed:
        who = f"{r.get('kernel')}/{r.get('name')}" if r.get("name") else r.get("kernel")
        names.append(f"{who} {r.get('old_commit_short') or '?'}→"
                     f"{r.get('new_commit_short') or '?'}")
    head = "预演（未改动）" if dry_run else "已同步"
    return f"{head} {len(changed)}/{total} 项：" + "、".join(names)
