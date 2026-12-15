"""四内核 `kctl.sh` 的分发与状态（PCC 侧，纯标准库）。

背景（2026-12-07 核实的真实状况）
--------------------------------
四个内核仓库的根目录都有 `kctl.sh`（PCC 的 Core CLI 适配层），但它**不保证**落到
安装机上：xray / mihomo / sing-box 的安装器会顺手落一份，hysteria2 **完全不会**
（面板只读 `$INSTALL_DIR/kctl.sh`）。结果是 RN 只有 2/4、CC 0/4，PCC 界面看着支持、
实际全走回退路径。

本模块把"分发"变成 PCC 安装器的一部分：
  * `vendor/kctl/<project>/kctl.sh` 是**发布产物**（来自内核仓库，原样复制，见
    `vendor/kctl/README.md` / `sources.json`）。
  * 目标目录**只用 manifest 解析**：`manifests/projects/<id>.json` 的
    `project.roles.<role>.install_dir`。不在代码里硬编码 `/root/catmi/*`
    （唯一例外：`kernelcli._CANDIDATES` 的历史兜底，本模块不依赖它）。
  * 只往**真实存在**的安装目录放；不存在 = 该内核在这个角色下没装 → 如实跳过。
    （这一限制**只保留给内核**：内核安装根由内核安装器自己创建。整目录项目
    argo 这类 manifest 声明 `bootstrap: true` 的，冷机允许先创建安装根再铺树，
    否则面板的安装动作执行 `{_install_dir}/install.sh` 永远是 exit 127。）
  * 同 sha256 不覆盖（不刷 mtime）；不同则先 `.bak-<epoch>` 再原子替换。
  * 任何失败都只是 warn：kctl 是可选通道，**不能让 PCC 安装失败**。

命令行（可独立运行，不依赖 pcc 包）
----------------------------------
    python3 server/pcc/kctldist.py dist   --role server [--dry-run] [--json]
    python3 server/pcc/kctldist.py status [--probe] [--json]

`dist` 永远以 0 退出（除非参数错误）：每个目标的成败都在结果里，由调用方打印。
`status` 只读。
"""
from __future__ import annotations

import argparse
import hashlib
import re
import json
import os
import shutil
import subprocess
import sys
import time

#: 与 kernelcli.PROJECTS 一致；这里再写一遍是为了让本文件能独立运行（不 import 包）
PROJECTS = ("xray", "mihomo", "sing-box", "hysteria2")
ROLES = ("server", "client")

#: 单个目标的状态取值（会出现在输出与 JSON 里，别随手改名）
ACTION_CREATE = "create"          # 目标目录在、kctl 不在 → 新建
ACTION_UPDATE = "update"          # 在但 sha256 与发布版不同 → 覆盖（留 .bak）
ACTION_UPTODATE = "uptodate"      # 在且 sha256 相同 → 不动
SKIP_NO_VENDOR = "skip-no-vendor"      # 发布版里没有这个项目
SKIP_ABSENT = "skip-absent"            # 安装目录不存在 = 该内核没装
SKIP_EMPTY = "skip-empty"              # 目录在但是空的（占位残留）→ 视为没装
SKIP_NO_INSTALL_DIR = "skip-no-install-dir"  # manifest 没给 install_dir
SKIP_SYNTAX = "skip-syntax"            # 发布版过不了 bash -n（绝不落地）
SKIP_BROKEN = "skip-broken"            # 目标机上的旧文件异常（如不是普通文件）
SKIP_NO_MARKER = "skip-no-marker"      # 发布版附件缺内容契约（如面板里没有 __HY2_JSON__）
SKIP_REQUIRED_MISSING = "skip-required-missing"  # 发布版树缺**必备**文件（如 argo 缺 install.sh）

#: 与 kctl.sh 走**同一条分发链**的附件：{project: ({name, marker, why}, ...)}
#:
#: 为什么需要：hysteria2 的 kctl.sh 只是 PCC 的适配层，**写命令全部转交给上游面板**
#: `hy2-panel-b.sh`（`__HY2_JSON__` 机器入口）。面板不由任何内核安装器下发，
#: PCC 以前也不下发 —— 于是"kctl 落到了 /root/catmi/hy2/、面板没落"的机器上，
#: `kctl server config validate` 必然回 `MISSING_DEPENDENCY: 缺少可用的 hy2-panel-b.sh`
#: （RN 2026-12-08 一键建节点只勾 Hysteria2 失败，就是这个）。
#: `marker` = 该附件成立的最小内容契约：落地前 grep 复核，宁可没有也不放老面板
#: （2.1.6 之前的面板没有机器入口，kctl 一调就静默进交互菜单）。
ARTIFACTS = {
    "hysteria2": (
        {"name": "hy2-panel-b.sh", "marker": "__HY2_JSON__",
         "why": "kctl 的写命令全部转交给面板；内核安装器从不下发它"},
    ),
}

#: 需要"动文件"的动作（其余都是跳过/无操作）
WRITE_ACTIONS = (ACTION_CREATE, ACTION_UPDATE)

#: 备份后缀：<dest>.bak-<epoch>（与内核安装器的 kctl.sh.bak-<epoch> 同款，便于一把 ls 找回来）
BAK_STAMP = ".bak-"

# ---------------------------------------------------------------- 整目录项目
#: **整目录**分发的项目：`kctl.sh` 自己 `source lib/*.sh`，只拷一个文件过去必然跑不起来。
#: 与四内核（`vendor/kctl/<id>/kctl.sh` 单文件）刻意分开：
#:   * 发布版根 = `vendor/<id>/`（不在 `vendor/kctl/` 里，语义不同：一棵树 vs 一个文件）
#:   * 落点      = manifest `project.roles.<role>.install_dir`（argo: /opt/argo）
#:   * 粒度      = **逐文件**同一套 create/update/uptodate/skip + `.bak-<epoch>`，
#:                 sha256 一样就不动（不刷 mtime）；失败只 warn，绝不挡安装。
#:   * 收哪些    = 只收 kctl 真正依赖的三处（kctl.sh / lib/ / panel/），
#:                 docs/tests 之类不进发布产物（装上也没用，还会让"sha 变了"莫名其妙）。
TREE_PROJECTS = ("argo",)
#: 项目 id → 发布版目录名（`vendor/<dir>/`）。现在只有 argo，留成表是为了将来加隧道项目。
TREE_VENDOR_DIRS = {"argo": "argo"}
#: 发布版树里要分发的顶层项。`install.sh` 必须在（R1 真机缺陷 #1）：
#: manifest 的 `argo.install` 执行 `{_install_dir}/install.sh`，而 install.sh 又是
#: 唯一会把 /opt/argo 铺全的入口 —— vendor 里没有它 = 面板永远装不上（exit 127）。
TREE_PATH_ENTRIES = ("kctl.sh", "install.sh", "lib", "panel")
TREE_EXCLUDE_DIRS = (".git", "__pycache__", "node_modules", "tests", "docs")
TREE_SKIP_SUFFIX = (".bak", ".tmp", ".swp", ".orig", "~")

#: 整目录项目的**必备**文件核心集：缺任何一个，发布版就是不完整的 ——
#: 过去的做法是"缺了就静默跳过"，结果面板点安装只得到一个没有解释的 exit 127
#: （R1 真机 2026-12-10）。现在改为逐条报 `skip-required-missing`（失败级），
#: 并让 `status()["trees"][id]["distributable"]` 为 false。
#:
#: `lib/*.sh` 不在这里硬编码，而是从 `kctl.sh` / `install.sh` 的 source 行里解析
#: （`tree_required()`）：入口脚本引用哪个库，哪个库就是必备的 —— 既不会漏，
#: 也不会因为新增一个库就要求发布版里有个用不到的旧名字。
TREE_REQUIRED_CORE = {
    "argo": ("kctl.sh", "install.sh"),
}
LIB_REF_RE = re.compile(r"lib/([A-Za-z0-9._-]+\.sh)")
#: 角色声明了 `bootstrap: true` 时，安装根不存在也允许**先铺发布版树**
#: （manifest 的 install 动作执行 `{_install_dir}/install.sh`，冷机没有这一步
#: 必然 exit 127；铺完 installer 会自己把目录补全）。默认关闭，只有明确声明才做。
TREE_BOOTSTRAP_ACTION = ACTION_CREATE

#: 冷机 bootstrap 时安装根的属主/权限。manifest 的
#: `roles.<role>.install_owner` / `install_mode` 可覆盖；默认 root:root 0755。
DEFAULT_INSTALL_OWNER = "root:root"
DEFAULT_INSTALL_MODE = 0o755
#: bootstrap 日志前缀：任务日志里必须能一眼看到"建目录 / 铺几个 / 校验"三步
BOOTSTRAP_LOG = "bootstrap: "


# --------------------------------------------------------------------------- 路径
def repo_root() -> str:
    """PCC 安装根（$ROOT）。本文件在 `<root>/server/pcc/kctldist.py`。

    开发机直接跑时同样成立（<repo>/server/pcc/…），所以不用猜。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(here) == "pcc" and os.path.basename(os.path.dirname(here)) == "server":
        return os.path.dirname(os.path.dirname(here))
    return os.path.dirname(here)


def default_manifests_dir() -> str:
    return os.environ.get("PCC_MANIFESTS_DIR") or os.path.join(repo_root(), "manifests")


def default_vendor_dir() -> str:
    return os.environ.get("PCC_KCTL_VENDOR") or os.path.join(repo_root(), "vendor", "kctl")


def tree_vendor_root(project: str, vendor_dir: str | None = None) -> str:
    """整目录项目的发布版根：`<vendor 根的父目录>/<dir>`（默认 `vendor/argo`）。

    为什么从 `--vendor vendor/kctl` 反推：`install.sh` 与 `proxyctl` 只传了一个
    `--vendor`，而 argo 的发布产物按 argo 的对接文档放在 `vendor/argo/`（整棵树）。
    用"兄弟目录"推导，两处调用点都不用改参数，目录布局也只有一处约定。
    """
    base = os.path.dirname(os.path.abspath(vendor_dir or default_vendor_dir()))
    return os.path.join(base, TREE_VENDOR_DIRS.get(project, project))


def tree_files(root: str) -> list[str]:
    """发布版树里**该分发**的相对路径（kctl.sh / lib/ / panel/，跳过临时与备份文件）。"""
    out: list[str] = []
    for entry in TREE_PATH_ENTRIES:
        path = os.path.join(root, entry)
        if os.path.isfile(path):
            out.append(entry)
            continue
        if not os.path.isdir(path):
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in TREE_EXCLUDE_DIRS and not d.startswith("."))
            for fn in sorted(filenames):
                if fn.startswith(".") or fn.endswith(TREE_SKIP_SUFFIX):
                    continue
                out.append(os.path.relpath(os.path.join(dirpath, fn), root))
    return sorted(out)


def tree_required(project: str, root: str = "") -> tuple[str, ...]:
    """整目录项目的必备文件：核心入口 + 入口脚本真正 source 的 lib/*.sh。

    缺任何一个 = 发布版不完整（面板点安装会 exit 127 或装上跑不起来）。
    """
    core = list(TREE_REQUIRED_CORE.get(project) or ())
    refs: set[str] = set()
    if root:
        for name in ("kctl.sh", "install.sh"):
            path = os.path.join(root, name)
            if not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    refs.update(LIB_REF_RE.findall(fh.read()))
            except OSError:
                continue
    out: list[str] = []
    for rel in core + [f"lib/{r}" for r in sorted(refs)]:
        if rel not in out:
            out.append(rel)
    return tuple(out)


def tree_required_missing(project: str, root: str) -> list[str]:
    """发布版树里缺了哪些**必备**文件（逐个 os.path.isfile，不做任何写操作）。"""
    return [rel for rel in tree_required(project, root)
            if not os.path.isfile(os.path.join(root, rel))]


def tree_bootstrap_enabled(role: str, manifests_dir: str | None = None,
                           vendor_dir: str | None = None) -> dict[str, bool]:
    """哪些整目录项目在**该角色**下声明了 `bootstrap: true`（冷机先铺树的许可）。"""
    entries = load_tree_manifests(manifests_dir or default_manifests_dir())
    out: dict[str, bool] = {}
    for pid in TREE_PROJECTS:
        roles = (entries.get(pid) or {}).get("bootstraps") or {}
        out[pid] = bool(roles.get(role))
    return out


def sha256_file(path: str) -> str:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


# --------------------------------------------------------------------------- manifest
def _iter_manifests(manifests_dir: str):
    """逐个 yield `(project_dict, path)`；坏文件/坏 JSON 一律跳过（安装器不能因此死）。"""
    if not os.path.isdir(manifests_dir):
        return
    # 仓库里是 manifests/projects/*.json；也容忍直接把 projects 目录传进来
    scan = os.path.join(manifests_dir, "projects")
    if not os.path.isdir(scan):
        scan = manifests_dir
    for name in sorted(os.listdir(scan)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(scan, name)
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        project = (doc or {}).get("project") or {}
        if not isinstance(project, dict) or not str(project.get("id") or "").strip():
            continue
        yield project, path


def _mode_value(raw) -> int | None:
    """manifest 的 `install_mode` → 权限位。接受 "0755" / "755" / 493（JSON 整数）。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 0o7777 else None
    text = str(raw).strip().lower()
    if text.startswith("0o"):
        text = text[2:]
    try:
        mode = int(text, 8)
    except ValueError:
        return None
    return mode if 0 <= mode <= 0o7777 else None


def _entry(project: dict, path: str, kind: str) -> dict:
    """manifest → 分发用的紧凑条目（只留落点与单元名，不复制 manifest 其余内容）。"""
    install_dirs: dict[str, str] = {}
    services: dict[str, str] = {}
    bootstraps: dict[str, bool] = {}
    owners: dict[str, str] = {}
    modes: dict[str, int] = {}
    for role, spec in (project.get("roles") or {}).items():
        spec = spec or {}
        if not spec.get("supported"):
            continue
        d = str(spec.get("install_dir") or "").strip()
        if d:
            install_dirs[str(role)] = d
        svc = str(spec.get("service_name") or "").strip()
        if svc:
            services[str(role)] = svc
        if spec.get("bootstrap"):
            bootstraps[str(role)] = True
        owner = str(spec.get("install_owner") or "").strip()
        if owner:
            owners[str(role)] = owner
        mode = _mode_value(spec.get("install_mode"))
        if mode is not None:
            modes[str(role)] = mode
    return {"id": str(project.get("id") or "").strip(), "kind": kind,
            "install_dirs": install_dirs, "services": services,
            "bootstraps": bootstraps, "install_owners": owners,
            "install_modes": modes, "path": path}


def load_manifests(manifests_dir: str) -> dict[str, dict]:
    """读 `manifests/projects/*.json`，返回 {project_id: entry}。

    entry = {"id", "kind", "install_dirs": {role: dir}, "service": {role: unit}}
    只看 `project.kind == "kernel"`（share-service 之类不是内核，不分发 kctl；
    argo 是**整目录**项目，走 `load_tree_manifests()`，语义与这里不同）。
    读不动/坏文件一律跳过，绝不抛错（安装器不能因为 manifest 坏就死）。
    """
    out: dict[str, dict] = {}
    for project, path in _iter_manifests(manifests_dir):
        if str(project.get("kind") or "kernel").strip() != "kernel":
            continue
        entry = _entry(project, path, "kernel")
        out[entry["id"]] = entry
    return out


def load_tree_manifests(manifests_dir: str) -> dict[str, dict]:
    """整目录分发的项目（`kind == "tunnel"`，目前只有 argo）。

    与 `load_manifests()` **分开**是刻意的：四内核的"单一 kctl.sh 落点"语义不能被
    整目录项目污染（`plan()` / `status()["projects"]` 的口径不动），两边各自一张表。
    """
    out: dict[str, dict] = {}
    for project, path in _iter_manifests(manifests_dir):
        if str(project.get("kind") or "").strip() != "tunnel":
            continue
        entry = _entry(project, path, "tunnel")
        out[entry["id"]] = entry
    return out


def dirs_for(project: str, manifests_dir: str | None = None) -> list[str]:
    """某个内核在 manifest 里声明过的**全部**安装目录（两个角色，去重、保序）。

    给 `kernelcli.find_kctl()` 用：PCC 只应该在这些地方找 kctl，
    `_CANDIDATES` 那份历史硬编码只作为兜底。
    """
    entries = load_manifests(manifests_dir or default_manifests_dir())
    entry = entries.get(project) or {}
    seen: list[str] = []
    for role in ROLES + tuple(k for k in (entry.get("install_dirs") or {}) if k not in ROLES):
        d = (entry.get("install_dirs") or {}).get(role)
        if d and d not in seen:
            seen.append(d)
    return seen


def read_sources(vendor_dir: str | None = None) -> dict[str, dict]:
    """读 `vendor/kctl/sources.json`（发布版来历：commit / sha256 / bytes）。坏文件返回 {}。"""
    path = os.path.join(vendor_dir or default_vendor_dir(), "sources.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh) or {}
    except (OSError, ValueError):
        return {}
    projects = doc.get("projects")
    return projects if isinstance(projects, dict) else {}


def read_artifact_sources(vendor_dir: str | None = None) -> dict[str, list[dict]]:
    """读 `sources.json` 的 `artifacts` 段：{project: [{name, sha256, bytes, commit…}]}。

    与 `read_sources()`（projects 段）分开读：老版本 sources.json 没有这一节，
    返回 {} 就行（调用方只把它当"有没有发布版、sha 对不对"的旁证）。
    """
    path = os.path.join(vendor_dir or default_vendor_dir(), "sources.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh) or {}
    except (OSError, ValueError):
        return {}
    arts = doc.get("artifacts")
    if not isinstance(arts, dict):
        return {}
    out: dict[str, list[dict]] = {}
    for pid, rows in arts.items():
        if isinstance(rows, list):
            out[str(pid)] = [r for r in rows if isinstance(r, dict)]
    return out


def vendor_file(project: str, vendor_dir: str | None = None) -> str:
    return os.path.join(vendor_dir or default_vendor_dir(), project, "kctl.sh")


def vendor_artifact(project: str, name: str, vendor_dir: str | None = None) -> str:
    """附件的发布版路径：`vendor/kctl/<project>/<name>`。"""
    return os.path.join(vendor_dir or default_vendor_dir(), project, name)


# --------------------------------------------------------------------------- plan
def _dir_state(install_dir: str) -> str:
    """目标安装目录的可分发性：present / absent / empty。"""
    if not install_dir or not os.path.isdir(install_dir):
        return "absent"
    try:
        if not os.listdir(install_dir):
            return "empty"
    except OSError:
        return "absent"
    return "present"


def _file_has(path: str, needle: str) -> bool:
    """文件里有没有某个标记（只读，按块扫，避免把 400KB 面板一次读进内存两遍）。"""
    if not needle:
        return True
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    return False
                if needle.encode() in chunk:
                    return True
    except OSError:
        return False


def _syntax_ok(path: str) -> bool:
    """`bash -n` 过一遍：发布版坏了就绝不落地（宁可没有，也不放个跑不起来的）。"""
    try:
        proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True,
                              timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _plan_target(pid: str, role: str, install_dir: str, src: str, fname: str,
                 *, label: str, marker: str = "",
                 check_syntax: bool = True) -> dict:
    """单个落地目标（kctl.sh 或附件）该不该落。**纯只读**。

    返回字段：project / role / name / label / install_dir / source（发布版路径）/
    dest（落地路径）/ action（ACTION_* / SKIP_*）/ current_sha256 / vendor_sha256 /
    reason（人读）。
    """
    item = {"project": pid, "role": role, "name": fname, "label": label,
            "install_dir": install_dir, "source": src,
            "dest": os.path.join(install_dir, fname) if install_dir else "",
            "action": "", "current_sha256": "", "vendor_sha256": "", "reason": ""}
    if not install_dir:
        item.update(action=SKIP_NO_INSTALL_DIR,
                    reason="manifest 没有为该项目声明该角色的 install_dir")
        return item
    if not os.path.isfile(src):
        item.update(action=SKIP_NO_VENDOR, reason=f"发布版缺失：{src}")
        return item
    item["vendor_sha256"] = sha256_file(src)
    state = _dir_state(install_dir)
    if state == "absent":
        item.update(action=SKIP_ABSENT,
                    reason=f"安装目录不存在（该内核未安装）：{install_dir}")
        return item
    if state == "empty":
        item.update(action=SKIP_EMPTY, reason=f"安装目录为空（视为未安装）：{install_dir}")
        return item
    dest = item["dest"]
    if os.path.exists(dest) and not os.path.isfile(dest):
        item.update(action=SKIP_BROKEN, reason=f"目标已存在但不是普通文件：{dest}")
        return item
    item["current_sha256"] = sha256_file(dest) if os.path.isfile(dest) else ""
    if marker and not _file_has(src, marker):
        item.update(action=SKIP_NO_MARKER,
                    reason=f"发布版里没有 {marker}（版本太旧，落地也不会被内核认）：{src}")
        return item
    if check_syntax and not _syntax_ok(src):
        item.update(action=SKIP_SYNTAX, reason="发布版过不了 bash -n，拒绝落地")
        return item
    if not item["current_sha256"]:
        item.update(action=ACTION_CREATE, reason=f"安装目录里没有 {fname}，补一份")
    elif item["current_sha256"] == item["vendor_sha256"]:
        item.update(action=ACTION_UPTODATE, reason="与发布版一致")
    else:
        item.update(action=ACTION_UPDATE, reason="与本发布版不同，覆盖并保留 .bak")
    return item


def plan(role: str, manifests_dir: str | None = None,
         vendor_dir: str | None = None, *, check_syntax: bool = True) -> list[dict]:
    """算出"这一角色下四个内核各自的 kctl 该不该落地"。

    返回按 PROJECTS 顺序的 list[dict]，字段见 `_plan_target()`。
    **纯只读**：不建目录、不动文件。
    """
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_manifests(mdir)
    out: list[dict] = []
    for pid in PROJECTS:
        entry = entries.get(pid) or {}
        install_dir = (entry.get("install_dirs") or {}).get(role, "")
        out.append(_plan_target(pid, role, install_dir, vendor_file(pid, vdir), "kctl.sh",
                                label=f"kctl {pid}", check_syntax=check_syntax))
    return out


def plan_artifacts(role: str, manifests_dir: str | None = None,
                   vendor_dir: str | None = None, *,
                   check_syntax: bool = True) -> list[dict]:
    """算出"这一角色下各内核的附件（目前只有 hy2 面板）该不该落地"。字段同 `plan()`。

    与 kctl.sh 同一套 create/update/uptodate/skip 语义、同一个落点规则
    （manifest 的 install_dir）、同一份 `.bak-<epoch>` 备份约定 —— 差别只有两条：
      * 落地前多一道内容契约（`marker`，如面板里的 `__HY2_JSON__`）；
      * 名字不同（`hy2-panel-b.sh` 而不是 `kctl.sh`）。
    """
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_manifests(mdir)
    out: list[dict] = []
    for pid in PROJECTS:
        specs = ARTIFACTS.get(pid) or ()
        if not specs:
            continue
        install_dir = (entries.get(pid) or {}).get("install_dirs", {}).get(role, "")
        for spec in specs:
            name = str(spec.get("name") or "")
            out.append(_plan_target(pid, role, install_dir,
                                    vendor_artifact(pid, name, vdir), name,
                                    label=f"{pid} 附件 {name}",
                                    marker=str(spec.get("marker") or ""),
                                    check_syntax=check_syntax))
    return out


def plan_all(role: str, manifests_dir: str | None = None,
             vendor_dir: str | None = None, *,
             check_syntax: bool = True, bootstrap: bool | None = None) -> list[dict]:
    """`plan()` + `plan_artifacts()` + `plan_tree()`：这一角色要落的**全部**文件。"""
    return (plan(role, manifests_dir, vendor_dir, check_syntax=check_syntax)
            + plan_artifacts(role, manifests_dir, vendor_dir, check_syntax=check_syntax)
            + plan_tree(role, manifests_dir, vendor_dir, check_syntax=check_syntax,
                        bootstrap=bootstrap))


# --------------------------------------------------------------------------- 整目录 plan
def _plan_tree_file(pid: str, role: str, install_dir: str, root: str, rel: str,
                    *, check_syntax: bool = True, bootstrap: bool = False) -> dict:
    """整目录项目里的**单个文件**该不该落（纯只读；字段与 `_plan_target()` 对齐）。

    状态词表与四内核完全一致（create/update/uptodate/skip-*），这样 `apply()`
    与 `format_plan()` / `install.sh` 的日志解析都能原样复用。

    `bootstrap=True`（manifest 的 `roles.<role>.bootstrap`）时，安装根不存在也
    按 create 处理 —— 这是冷机点「安装 Argo」唯一的出路：面板执行的是
    `{_install_dir}/install.sh`，树先落地，installer 才有得跑（R1 缺陷 #1）。
    """
    src = os.path.join(root, rel)
    dest = os.path.join(install_dir, rel) if install_dir else ""
    item = {"project": pid, "role": role, "name": rel,
            "label": f"{pid} {rel}", "install_dir": install_dir,
            "source": src, "dest": dest, "tree": True,
            "action": "", "current_sha256": "", "vendor_sha256": "", "reason": ""}
    if not install_dir:
        item.update(action=SKIP_NO_INSTALL_DIR,
                    reason="manifest 没有为该项目声明该角色的 install_dir")
        return item
    if not os.path.isfile(src):
        item.update(action=SKIP_NO_VENDOR, reason=f"发布版缺失：{src}")
        return item
    item["vendor_sha256"] = sha256_file(src)
    state = _dir_state(install_dir)
    if state in ("absent", "empty"):
        if bootstrap:
            item["bootstrap"] = True
            item.update(action=ACTION_CREATE,
                        reason=("安装根不存在/为空：先铺发布版树（含 install.sh），"
                                f"再由面板的安装动作把它装全：{install_dir}"))
        elif state == "absent":
            item.update(action=SKIP_ABSENT,
                        reason=f"安装目录不存在（该隧道项目未安装）：{install_dir}")
        else:
            item.update(action=SKIP_EMPTY,
                        reason=f"安装目录为空（视为未安装）：{install_dir}")
        return item
    parent = os.path.dirname(dest)
    if parent and os.path.exists(parent) and not os.path.isdir(parent):
        item.update(action=SKIP_BROKEN, reason=f"目标目录位置被非目录占用：{parent}")
        return item
    if os.path.exists(dest) and not os.path.isfile(dest):
        item.update(action=SKIP_BROKEN, reason=f"目标已存在但不是普通文件：{dest}")
        return item
    item["current_sha256"] = sha256_file(dest) if os.path.isfile(dest) else ""
    if check_syntax and rel.endswith(".sh") and not _syntax_ok(src):
        item.update(action=SKIP_SYNTAX, reason="发布版过不了 bash -n，拒绝落地")
        return item
    if not item["current_sha256"]:
        item.update(action=ACTION_CREATE, reason=f"安装目录里没有 {rel}，补一份")
    elif item["current_sha256"] == item["vendor_sha256"]:
        item.update(action=ACTION_UPTODATE, reason="与发布版一致")
    else:
        item.update(action=ACTION_UPDATE, reason="与本发布版不同，覆盖并保留 .bak")
    return item


def plan_tree(role: str, manifests_dir: str | None = None,
              vendor_dir: str | None = None, *,
              check_syntax: bool = True, bootstrap: bool | None = None) -> list[dict]:
    """整目录项目（argo）这一角色下**每个文件**该不该落。**纯只读**。

    默认只往真实存在的安装根放（`/opt/argo` 不存在 = 没装 = 如实跳过）；
    `bootstrap=True` 时允许先铺树（冷机安装的必要条件，见 `_plan_tree_file`）。
    `bootstrap=None` = 按 manifest 的 `roles.<role>.bootstrap` 决定。

    发布版树缺**必备**文件（`TREE_REQUIRED`：kctl.sh / install.sh / lib/*.sh …）
    时不再静默跳过：逐条产出 `skip-required-missing`（format_plan 里显示为失败），
    因为那正是"面板点安装 exit 127"的真因。
    """
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_tree_manifests(mdir)
    out: list[dict] = []
    for pid in TREE_PROJECTS:
        entry = entries.get(pid) or {}
        install_dir = (entry.get("install_dirs") or {}).get(role, "")
        root = tree_vendor_root(pid, vdir)
        if bootstrap is None:
            boot = bool((entry.get("bootstraps") or {}).get(role))
        else:
            boot = bool(bootstrap)
        missing = tree_required_missing(pid, root)
        rels = tree_files(root) if os.path.isdir(root) else []
        if missing and rels:
            # 树在但缺必备文件：这不是"跳过"，是发布版坏了 → 每缺一个报一条
            for rel in missing:
                out.append({"project": pid, "role": role, "name": rel,
                            "label": f"{pid} {rel}（必备）", "install_dir": install_dir,
                            "source": os.path.join(root, rel), "dest": "", "tree": True,
                            "action": SKIP_REQUIRED_MISSING,
                            "reason": (f"发布版缺必备文件 {rel}：{root}。"
                                       f"manifest 的安装动作执行 {{_install_dir}}/install.sh，"
                                       f"缺它面板点安装必然失败（先重跑 "
                                       f"scripts/sync_vendor_kctl.sh）"),
                            "current_sha256": "", "vendor_sha256": ""})
        if not rels:
            # 发布版整棵缺失：给一条可见的跳过记录（而不是静默什么都不做）
            out.append({"project": pid, "role": role, "name": "",
                        "label": f"{pid}（整目录）", "install_dir": install_dir,
                        "source": root, "dest": "", "tree": True,
                        "action": SKIP_NO_VENDOR,
                        "reason": f"整目录发布版缺失：{root}", "current_sha256": "",
                        "vendor_sha256": ""})
            continue
        for rel in rels:
            item = _plan_tree_file(pid, role, install_dir, root, rel,
                                   check_syntax=check_syntax, bootstrap=boot)
            out.append(item)
    return out


# --------------------------------------------------------------------------- apply
def _atomic_install(src: str, dest: str) -> None:
    """同目录临时文件 + os.replace，避免半截文件被 PCC 读到。

    临时文件名带上目标文件名：整目录项目（argo）会在同一个目录里连落多个文件
    （kctl.sh + lib/*.sh），共用一个临时名会让后一个覆盖前一个的半成品。
    `lib/`、`panel/` 这类子目录如果不存在就建 —— 内核路径的前提是**安装根存在**
    （由 plan 阶段把关：安装根不存在 = 内核没装 = 整批跳过）；整目录项目声明了
    `bootstrap: true` 时，安装根由 `bootstrap_tree()` 先按 manifest 的属主/权限建好，
    这里只负责往里落文件。
    """
    d = os.path.dirname(dest)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(dest)}.tmp-{os.getpid()}")
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def apply(items: list[dict], *, dry_run: bool = False,
          stamp: str | None = None) -> list[dict]:
    """执行 plan() 的结果，返回带 result/backup/message 的明细。

    **绝不抛错**：每个目标独立成败；失败只是把 message 填上，调用方 warn。
    """
    stamp = stamp or str(int(time.time()))
    out: list[dict] = []
    for item in items:
        res = dict(item)
        action = item["action"]
        # 非写入动作（uptodate / skip-*）"执行"后就是它自己，别把 uptodate 也报成跳过
        res["result"] = action if action not in WRITE_ACTIONS else "pending"
        res["backup"] = ""
        res["message"] = item.get("reason", "")
        if action not in WRITE_ACTIONS:
            out.append(res)
            continue
        if dry_run:
            res["result"] = "dry-run"
            out.append(res)
            continue
        dest = item["dest"]
        try:
            if action == ACTION_UPDATE:
                bak = f"{dest}{BAK_STAMP}{stamp}"
                shutil.copy2(dest, bak)
                res["backup"] = bak
            _atomic_install(item["source"], dest)
        except OSError as exc:
            res["result"] = "failed"
            res["message"] = f"落地失败：{exc}（已存在的旧版本原样保留）"
            out.append(res)
            continue
        got = sha256_file(dest)
        if got != item["vendor_sha256"]:
            res["result"] = "failed"
            res["message"] = "落地后 sha256 与发布版不一致"
            out.append(res)
            continue
        res["result"] = "updated" if action == ACTION_UPDATE else "created"
        out.append(res)
    return out


# --------------------------------------------------------------------------- 单项目分发（安装动作调用）
def dist_project(project: str, role: str, *,
                 manifests_dir: str | None = None,
                 vendor_dir: str | None = None,
                 dry_run: bool = False) -> list[dict]:
    """只分发**一个内核**（该角色）的 kctl.sh 与附件，返回逐项结果。

    为什么要有这个入口：`install.sh` 里的 `dist` 发生在 PCC 安装当时 ——
    内核还没装（安装根不存在）→ 全部 `skip-absent`；之后面板「一键安装」
    只跑内核安装器，xray/mihomo/sing-box 的 kctl 各自来路不一（xray 自带，
    mihomo/sing-box 不落，hysteria2 完全不落），于是新机稳定缺 2~3 份 kctl
    （RN 2026-12-15 P0-1）。安装编排在每个内核装完后直接调这里补发。
    """
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    items = [i for i in plan(role, mdir, vdir) if i.get("project") == project]
    items += [i for i in plan_artifacts(role, mdir, vdir)
              if i.get("project") == project]
    if not items:
        return []
    return apply(items, dry_run=dry_run)


# --------------------------------------------------------------------------- bootstrap
def _exec_texts(exec_spec: dict) -> list[str]:
    """动作里所有"可能是路径"的文本：program / path / args（含条件参数）。"""
    ex = exec_spec or {}
    out: list[str] = []
    for key in ("program", "path"):
        val = ex.get(key)
        if isinstance(val, str):
            out.append(val)
    for row in (ex.get("args") or ()):
        if isinstance(row, str):
            out.append(row)
        elif isinstance(row, dict):
            text = row.get("arg")
            if isinstance(text, str):
                out.append(text)
    return out


def installer_entry(exec_spec: dict) -> str:
    """动作真正执行的入口（`{_install_dir}/install.sh` 这种占位）。

    为什么不能只看 `program`：`argo.install` 的形状是
    `{"kind": "argv", "program": "bash", "args": ["{_install_dir}/install.sh", "…"]}` ——
    只读 program 会得到 "bash"，于是冷机引导**永远**不触发（R1 真机 exit 127 的
    最终真因）。所以 program/path 不匹配时继续扫 args。
    """
    texts = _exec_texts(exec_spec)
    for key in ("program", "path"):
        val = (exec_spec or {}).get(key)
        if isinstance(val, str) and val.strip().startswith("{_install_dir}/"):
            return val.strip()
    for text in texts:
        text = text.strip()
        if text.startswith("{_install_dir}/"):
            return text
    return ""


def _ensure_install_root(install_dir: str, owner: str, mode: int,
                         logs: list[str]) -> bool:
    """冷机创建安装根；已存在就**绝不动它**（幂等）。

    `owner` 形如 `root:root`；非 root 进程 chown 会失败，此时按当前用户落地并在
    日志里说明（不把整次 bootstrap 判死：真正的失败由后面的校验兜住）。
    """
    if os.path.isdir(install_dir):
        logs.append(f"{BOOTSTRAP_LOG}安装根已存在 {install_dir}"
                    f"（按 sha256 比对，相同文件零写入）")
        return False
    if os.path.exists(install_dir):
        raise OSError(f"安装根被非目录占用：{install_dir}")
    os.makedirs(install_dir, mode=mode, exist_ok=True)
    try:
        os.chmod(install_dir, mode)
    except OSError:
        pass
    logs.append(f"{BOOTSTRAP_LOG}创建 {install_dir}")
    note = f"属主 {owner} 权限 {mode:04o}"
    if owner:
        try:
            import grp
            import pwd
            user, _, group = owner.partition(":")
            uid = pwd.getpwnam(user).pw_uid
            gid = grp.getgrnam(group).gr_gid if group else -1
            os.chown(install_dir, uid, gid)
        except (KeyError, OSError) as exc:
            note += f"（chown {owner} 未生效：{exc}；已按当前用户落地）"
    logs.append(f"{BOOTSTRAP_LOG}安装根权限 {note}")
    return True


def verify_install_root(project: str, install_dir: str, vendor_root: str) -> dict:
    """铺完后复核必备文件：**在**且 sha256 与发布版一致。绝不写盘。"""
    required = list(tree_required(project, vendor_root))
    missing: list[str] = []
    mismatched: list[str] = []
    for rel in required:
        dest = os.path.join(install_dir, rel)
        if not os.path.isfile(dest):
            missing.append(rel)
            continue
        if sha256_file(dest) != sha256_file(os.path.join(vendor_root, rel)):
            mismatched.append(rel)
    return {"ok": not missing and not mismatched, "required": required,
            "missing": missing, "mismatched": mismatched,
            "bad": missing + mismatched}


def bootstrap_tree(project: str, role: str, install_dir: str = "",
                   manifests_dir: str | None = None, vendor_dir: str | None = None,
                   *, stamp: str | None = None,
                   owner: str | None = None, mode: int | None = None) -> dict:
    """冷机安装前的"先铺树"（R1 真机缺陷 #1 的正解）。

    背景：manifest 的 `argo.install` 执行 `{_install_dir}/install.sh`，而
    `{_install_dir}` 只在项目**已装**时才存在 —— 鸡生蛋。PCC 以前的 dist 对
    "安装目录不存在"直接跳过，于是面板点安装只会得到 `exit 127`。
    这里按 manifest 的 `bootstrap: true` 许可，把发布版树先铺到安装根（含
    install.sh / kctl.sh / lib / panel），之后 installer 自己会把机器补全。

    冷机语义（与"只落已存在安装根"的内核口径刻意分开）：
      1. 安装根不存在 → 用 manifest 声明的属主/权限（默认 root:root 0755）**创建**；
      2. 整棵树按 sha256 比对落地（相同零写入，不同先 `.bak-<ts>` 再覆盖）；
      3. 铺完复核必备文件（kctl.sh / install.sh / lib/*.sh）：缺任何一个 →
         ok=False + required_missing，任务必须**在跑 install.sh 之前**失败。

    返回 {"ok", "install_dir", "created", "updated", "failed", "skipped",
          "logs", "verified", "required", "required_missing", "reason"}；
    **不抛错**：失败只是 ok=False + reason，由调用方如实报给用户，绝不假装成功。
    """
    logs: list[str] = []
    out = {"ok": False, "install_dir": install_dir, "created": [], "updated": [],
           "failed": [], "skipped": [], "logs": logs, "verified": False,
           "required": [], "required_missing": [], "reason": ""}
    if project not in TREE_PROJECTS:
        out["reason"] = "not-a-tree-project"
        return out
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_tree_manifests(mdir)
    entry = entries.get(project) or {}
    if not install_dir:
        install_dir = (entry.get("install_dirs") or {}).get(role, "")
        out["install_dir"] = install_dir
    if not install_dir:
        out["reason"] = "no-install-dir"
        return out
    if not (entry.get("bootstraps") or {}).get(role):
        out["reason"] = "bootstrap-not-declared"
        return out
    owner = (owner or (entry.get("install_owners") or {}).get(role)
             or DEFAULT_INSTALL_OWNER)
    mode = (mode if mode is not None
            else (entry.get("install_modes") or {}).get(role, DEFAULT_INSTALL_MODE))
    root = tree_vendor_root(project, vdir)
    required = list(tree_required(project, root))
    out["required"] = required
    missing = tree_required_missing(project, root)
    if missing:
        logs.append(f"{BOOTSTRAP_LOG}发布版缺必备文件 {'、'.join(missing)}，"
                    f"拒绝铺树（{root}）")
        out.update(reason="vendor-incomplete:" + ",".join(missing),
                   required_missing=missing)
        return out
    try:
        _ensure_install_root(install_dir, owner, mode, logs)
    except OSError as exc:
        logs.append(f"{BOOTSTRAP_LOG}创建安装根失败 {install_dir}：{exc}")
        out["reason"] = f"install-root-failed:{exc}"
        return out
    items = [i for i in plan_tree(role, mdir, vdir, bootstrap=True)
             if i.get("project") == project]
    res = apply(items, stamp=stamp)
    created = [r for r in res if r.get("result") == "created"]
    updated = [r for r in res if r.get("result") == "updated"]
    failed = [r for r in res if r.get("result") == "failed"]
    skipped = [r for r in res if str(r.get("result", "")).startswith("skip")]
    written = len(created) + len(updated)
    if written:
        logs.append(f"{BOOTSTRAP_LOG}铺 {written} 个文件")
    else:
        logs.append(f"{BOOTSTRAP_LOG}铺 0 个文件"
                    f"（{len(items)} 个已是最新，零写入）")
    for row in failed[:10]:
        logs.append(f"{BOOTSTRAP_LOG}落地失败 {row.get('name')}：{row.get('message')}")
    ver = verify_install_root(project, install_dir, root)
    out.update(created=created, updated=updated, failed=failed, skipped=skipped,
               verified=bool(ver["ok"]), required=ver["required"],
               required_missing=ver["bad"])
    if ver["ok"]:
        logs.append(f"{BOOTSTRAP_LOG}校验通过（必备文件齐全且与发布版一致："
                    f"{'、'.join(ver['required'])}）")
        out["reason"] = "" if not failed else \
            "write-failed:" + ",".join(str(r.get("name") or "?") for r in failed)
        out["ok"] = not failed
    else:
        logs.append(f"{BOOTSTRAP_LOG}校验失败，缺/不一致：{'、'.join(ver['bad'])}")
        out["reason"] = "verify-failed:" + ",".join(ver["bad"])
        out["ok"] = False
    return out


def bootstrap_for_action(project: str, role: str, exec_spec: dict,
                         exec_desc: dict, manifests_dir: str | None = None,
                         vendor_dir: str | None = None, *,
                         transport: str = "local") -> dict | None:
    """动作入口是 `{_install_dir}/install.sh` 且安装器不在时，返回 bootstrap 摘要。

    只对**整目录项目**且 manifest 声明了 `bootstrap: true` 的项目生效；
    四内核（单文件 kctl）走原来的 path_candidates 解析，不受影响。

    * `transport != "local"`：安装根在远端，PCC 无法代铺 —— 不做任何本地写操作，
      只回一条明确提示（`proxyctl kctl dist --bootstrap`），让失败可解释；
    * 卸载动作（`--uninstall`）：不铺树，冷机上直接让 installer 如实报错；
    * 已装且 `install.sh` 在：不是冷机，走常规 dist，不因缺别的文件重铺整棵树。
    """
    if project not in TREE_PROJECTS:
        return None
    entry = installer_entry(exec_spec or {})
    if not entry.startswith("{_install_dir}/"):
        return None
    rel = entry[len("{_install_dir}/"):]
    # 只给**安装器**做引导：别的动作在冷机上应该如实报"没装"，
    # 不能因为一个 tunnel.start 就凭空把 /opt/argo 铺出来（会掩盖未安装状态）。
    if rel != "install.sh":
        return None
    if any("--uninstall" in t for t in _exec_texts(exec_spec or {})):
        return None
    install_dir = str((exec_desc or {}).get("_install_dir") or "").strip()
    if not install_dir:
        return None
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entry_meta = load_tree_manifests(mdir).get(project) or {}
    if not (entry_meta.get("bootstraps") or {}).get(role):
        return None
    # 已装齐（目录在 + 必备文件全在）就不是冷机：走常规 dist，别重铺整棵树。
    # 目录在但缺 install.sh / lib/*.sh（半落地）仍然要补 —— 否则 installer 一样跑不起来。
    required = tree_required(project, tree_vendor_root(project, vdir))
    if _dir_state(install_dir) == "present" and all(
            os.path.isfile(os.path.join(install_dir, rel)) for rel in required):
        return None
    tr = (transport or "local").strip().lower()
    if tr != "local":
        hint = ("远端主机不会自动铺整目录发布版树；若安装失败请先在该主机执行 "
                "proxyctl kctl dist --bootstrap")
        return {"ok": True, "skipped": "remote", "install_dir": install_dir,
                "created": [], "updated": [], "failed": [],
                "logs": [f"{BOOTSTRAP_LOG}跳过本地铺树（transport={tr}，"
                         f"安装根在远端：{install_dir}）"],
                "hint": hint, "verified": False, "required": [],
                "required_missing": [], "reason": ""}
    return bootstrap_tree(project, role, install_dir, mdir, vdir)


# --------------------------------------------------------------------------- status
def _probe_kctl(path: str, timeout: float = 20.0) -> dict:
    """跑 `bash <kctl> version --json`（只读），拿内核自报的版本。失败返回 {ok: False}。"""
    if not (path and os.path.isfile(path)):
        return {"ok": False, "error": "文件不存在"}
    try:
        proc = subprocess.run(["bash", path, "version", "--json"],
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if not isinstance(doc, dict):
            continue
        data = doc.get("data") or {}
        return {"ok": bool(doc.get("ok")), "code": doc.get("code"),
                "schema": (doc.get("meta") or {}).get("schema"),
                "project_version": data.get("project_version"),
                "core_version": data.get("core_version")}
    return {"ok": False, "error": f"没有 JSON 输出（rc={proc.returncode}）"}


def _probe_revision(path: str, timeout: float = 40.0) -> int | None:
    """能力修订号 = capabilities 里所有 `since` 的最大值（四核都发 since）。

    hy2 的 `_KCTL_REV` 就是同一套语义（rev 12 = 多用户导出）。拿不到返回 None。
    """
    try:
        proc = subprocess.run(["bash", path, "capabilities", "--json"],
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        cmds = ((doc.get("data") or {}).get("commands") or {})
        since = [int(v.get("since")) for v in cmds.values()
                 if isinstance(v, dict) and isinstance(v.get("since"), int)]
        return max(since) if since else None
    return None


def _root_info(pid: str) -> dict:
    """发现到的安装根（只对需要探测的两个内核有意义，其余返回空 dict）。"""
    try:
        from . import kctlroot           # 延迟导入：kctlroot 也延迟 import 本模块
        if pid not in kctlroot.PROJECTS:
            return {}
        info = kctlroot.root_of(pid)
        return {"path": info.get("root") or "",
                "source": info.get("source") or "",
                "valid": bool(info.get("valid")),
                "probed": [i.get("path") for i in (info.get("probed") or [])]}
    except Exception:  # noqa: BLE001 - 探测失败只是少一段信息，不能让 status 500
        return {}


def status(manifests_dir: str | None = None, vendor_dir: str | None = None,
           *, probe: bool = False) -> dict:
    """四核 kctl 的分发状态（只读）。给 `proxyctl kctl status` 与诊断用。"""
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_manifests(mdir)
    sources = read_sources(vdir)
    art_sources = read_artifact_sources(vdir)
    out: dict[str, dict] = {}
    for pid in PROJECTS:
        src = vendor_file(pid, vdir)
        have_vendor = os.path.isfile(src)
        vsha = sha256_file(src) if have_vendor else ""
        meta = sources.get(pid) or {}
        declared_sha = str(meta.get("sha256") or "")
        installs: list[dict] = []
        entry = entries.get(pid) or {}
        for role in ROLES:
            install_dir = (entry.get("install_dirs") or {}).get(role, "")
            dest = os.path.join(install_dir, "kctl.sh") if install_dir else ""
            exists = bool(dest) and os.path.isfile(dest)
            cur = sha256_file(dest) if exists else ""
            if not install_dir:
                state = "no-install-dir"
            elif _dir_state(install_dir) != "present":
                # 目录不存在，或存在但是空的（占位残留）→ 与 plan() 口径一致：视为没装
                state = "not-installed"
            elif not exists:
                state = "missing"
            elif have_vendor and cur == vsha:
                state = "uptodate"
            elif have_vendor:
                state = "stale"
            else:
                state = "present"
            row = {"role": role, "install_dir": install_dir, "path": dest,
                   "exists": exists, "state": state, "sha256": cur,
                   "vendored": have_vendor,
                   # 附件（如 hy2 面板）也挂在角色行下面：`install.sh` 的逐核日志
                   # 与界面诊断只要看这一行就知道"kctl 在、面板在不在"
                   "artifacts": _artifact_rows(pid, role, install_dir, art_sources, vdir)}
            if probe and exists:
                row["reported"] = _probe_kctl(dest)
                row["revision"] = _probe_revision(dest)
            installs.append(row)
        out[pid] = {
            "project": pid,
            # 可分发 = 发布版文件在 + sources.json 记录的 sha256 与文件实际 sha256 一致
            "distributable": bool(have_vendor and (not declared_sha or declared_sha == vsha)),
            "vendor": {
                "path": src,
                "exists": have_vendor,
                "sha256": vsha,
                "bytes": os.path.getsize(src) if have_vendor else 0,
                "tampered": bool(declared_sha and vsha and declared_sha != vsha),
                "commit": meta.get("commit") or "",
                "commit_short": meta.get("commit_short") or "",
                "commit_date": meta.get("commit_date") or "",
                "repo": meta.get("repo") or "",
            },
            "installs": installs,
            "artifacts": _all_artifact_rows(pid, installs),
            "artifacts_ok": _artifacts_ok(pid, installs, art_sources, vdir),
            # **实际安装根**（hy2 / sing-box 由 PCC 自动探测，见 pcc/kctlroot.py）。
            # 2026-12-11 验收：面板把 HY2 落在 /etc/hysteria、kctl 默认找
            # /root/catmi/hy2，用户只能靠猜；现在 `proxyctl kctl status` 直接写出来。
            "root": _root_info(pid),
        }
    return {"schema": 1, "manifests": mdir, "vendor_dir": vdir, "projects": out,
            # 整目录项目单独一节：语义不同（一棵树 vs 一个文件），不能混进 projects
            "trees": tree_status(mdir, vdir)}


def read_tree_sources(vendor_dir: str | None = None) -> dict[str, dict]:
    """读 `sources.json` 的 `trees` 段（整目录发布版的来历：commit + 逐文件 sha）。"""
    path = os.path.join(vendor_dir or default_vendor_dir(), "sources.json")
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh) or {}
    except (OSError, ValueError):
        return {}
    trees = doc.get("trees")
    return trees if isinstance(trees, dict) else {}


def tree_status(manifests_dir: str | None = None,
                vendor_dir: str | None = None) -> dict[str, dict]:
    """整目录项目（argo）的发布版/落地状态（只读）。

    与 `_artifact_rows()` 同一套词表（missing / uptodate / stale / not-installed /
    no-install-dir），但粒度是**逐文件**：argo 的 `kctl.sh` 依赖 `lib/*.sh`，
    "只落了 kctl.sh、lib 缺了"必须能看出来（这正是整目录分发要解决的问题）。
    """
    mdir = manifests_dir or default_manifests_dir()
    vdir = vendor_dir or default_vendor_dir()
    entries = load_tree_manifests(mdir)
    sources = read_tree_sources(vdir)
    out: dict[str, dict] = {}
    for pid in TREE_PROJECTS:
        entry = entries.get(pid) or {}
        root = tree_vendor_root(pid, vdir)
        rels = tree_files(root) if os.path.isdir(root) else []
        vsha = {rel: sha256_file(os.path.join(root, rel)) for rel in rels}
        meta = sources.get(pid) or {}
        declared = {str(r.get("path") or ""): str(r.get("sha256") or "")
                    for r in (meta.get("files") or []) if isinstance(r, dict)}
        tampered = sorted(rel for rel in rels
                          if declared.get(rel) and declared[rel] != vsha.get(rel))
        installs: list[dict] = []
        for role in ROLES:
            install_dir = (entry.get("install_dirs") or {}).get(role, "")
            files: list[dict] = []
            for rel in rels:
                dest = os.path.join(install_dir, rel) if install_dir else ""
                exists = bool(dest) and os.path.isfile(dest)
                cur = sha256_file(dest) if exists else ""
                if not install_dir:
                    state = "no-install-dir"
                elif _dir_state(install_dir) != "present":
                    state = "not-installed"
                elif not exists:
                    state = "missing"
                elif cur == vsha[rel]:
                    state = "uptodate"
                else:
                    state = "stale"
                files.append({"role": role, "name": rel, "path": dest,
                              "exists": exists, "state": state, "sha256": cur,
                              "vendor_sha256": vsha[rel],
                              "bytes": (os.path.getsize(os.path.join(root, rel))
                                        if os.path.isfile(os.path.join(root, rel)) else 0)})
            states = [f["state"] for f in files]
            if not install_dir:
                role_state = "no-install-dir"
            elif _dir_state(install_dir) != "present":
                role_state = "not-installed"
            elif "missing" in states:
                role_state = "missing"
            elif "stale" in states:
                role_state = "stale"
            elif states and all(x == "uptodate" for x in states):
                role_state = "uptodate"
            else:
                role_state = "present"
            installs.append({"role": role, "install_dir": install_dir,
                             "exists": _dir_state(install_dir) == "present",
                             "state": role_state, "files": files,
                             "path": os.path.join(install_dir, "kctl.sh")
                             if install_dir else ""})
        missing = tree_required_missing(pid, root)
        out[pid] = {
            "project": pid, "kind": "tunnel",
            # 可分发 = 树在 && 必备文件齐（缺 install.sh 时"可分发"是假的）
            "distributable": bool(rels) and not missing,
            "required": list(tree_required(pid, root)),
            "required_missing": missing,
            "bootstrap": any(bool(v) for v in
                             ((entry.get("bootstraps") or {}).values())),
            "vendor": {"root": root, "exists": os.path.isdir(root),
                       "files": rels, "count": len(rels),
                       "tampered": tampered,
                       "commit": meta.get("commit") or "",
                       "commit_short": meta.get("commit_short") or "",
                       "commit_date": meta.get("commit_date") or "",
                       "repo": meta.get("repo") or ""},
            "installs": installs,
        }
    return out


def _artifact_rows(pid: str, role: str, install_dir: str,
                   art_sources: dict[str, list[dict]],
                   vdir: str) -> list[dict]:
    """附件在**单个角色**下的状态（词表与 kctl 行一致：missing/uptodate/stale/…）。"""
    declared_map = {}
    for row in art_sources.get(pid) or ():
        name = str(row.get("name") or "")
        if name:
            declared_map[name] = str(row.get("sha256") or "")
    out: list[dict] = []
    for spec in ARTIFACTS.get(pid) or ():
        name = str(spec.get("name") or "")
        src = vendor_artifact(pid, name, vdir)
        have_vendor = os.path.isfile(src)
        vsha = sha256_file(src) if have_vendor else ""
        declared_sha = declared_map.get(name, "")
        path = os.path.join(install_dir, name) if install_dir else ""
        exists = bool(path) and os.path.isfile(path)
        cur = sha256_file(path) if exists else ""
        if not install_dir:
            state = "no-install-dir"
        elif _dir_state(install_dir) != "present":
            state = "not-installed"
        elif not exists:
            state = "missing"
        elif have_vendor and cur == vsha:
            state = "uptodate"
        elif have_vendor:
            state = "stale"
        else:
            state = "present"
        out.append({"role": role, "name": name, "path": path, "exists": exists,
                    "state": state, "sha256": cur, "vendored": have_vendor,
                    "vendor_sha256": vsha,
                    "tampered": bool(declared_sha and vsha and declared_sha != vsha)})
    return out


def _all_artifact_rows(pid: str, installs: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for inst in installs:
        rows.extend(inst.get("artifacts") or ())
    return rows


def _artifacts_ok(pid: str, installs: list[dict],
                  art_sources: dict[str, list[dict]], vdir: str) -> bool:
    """该项目的附件"发布版齐、没被改过"（与 distributable 同一判据，只是看附件）。"""
    specs = ARTIFACTS.get(pid) or ()
    if not specs:
        return True
    declared = {str(r.get("name") or ""): str(r.get("sha256") or "")
                for r in art_sources.get(pid) or ()}
    for spec in specs:
        name = str(spec.get("name") or "")
        src = vendor_artifact(pid, name, vdir)
        if not os.path.isfile(src):
            return False
        vsha = sha256_file(src)
        declared_sha = declared.get(name, "")
        if declared_sha and declared_sha != vsha:
            return False
    return True


# --------------------------------------------------------------------------- 文本输出
_STATE_LABEL = {
    "uptodate": "已是最新",
    "stale": "落后于发布版",
    "missing": "缺失（该装但没装）",
    "present": "已安装（无发布版可比）",
    "not-installed": "未安装",
    "no-install-dir": "manifest 未声明",
}


def _short(sha: str) -> str:
    return (sha or "")[:12]


def _disp_width(text: str) -> int:
    """终端显示宽度：CJK/全角算 2 列（否则表格在中文标签下会歪）。"""
    import unicodedata
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1
    return width


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _disp_width(text))


def format_status(doc: dict, *, probe: bool = False) -> list[str]:
    """把 status() 的结果排成人读文本（不改调用方状态，便于单测）。"""
    lines: list[str] = []
    vendor_commits = {pid: (p["vendor"].get("commit_short") or "")
                      for pid, p in doc["projects"].items()}
    lines.append("kctl 分发状态（发布版来自 vendor/kctl，落点来自 manifests）")
    lines.append(f"  发布版目录 : {doc['vendor_dir']}")
    lines.append(f"  manifest   : {doc['manifests']}")
    lines.append("")
    for pid, item in doc["projects"].items():
        v = item["vendor"]
        if not item["distributable"]:
            head = "不可分发"
            if not v["exists"]:
                head = "不可分发（发布版缺失）"
            elif v.get("tampered"):
                head = "不可分发（vendor 文件与 sources.json 不一致）"
        else:
            head = f"可分发 {vendor_commits.get(pid) or '?'} · {_short(v['sha256'])}…"
        lines.append(f"  {_pad(pid, 11)}{head}")
        for row in item["installs"]:
            label = _STATE_LABEL.get(row["state"], row["state"])
            path = row["path"] or "—"
            extra = ""
            if row.get("reported") is not None and row["reported"].get("ok"):
                rep = row["reported"]
                rev = row.get("revision")
                extra = f"  内核自报 {rep.get('project_version') or '?'}"
                if rev is not None:
                    extra += f" · 修订号 {rev}"
            lines.append(f"    {_pad(row['role'], 8)}{_pad(label, 22)}{path}{extra}")
            # 附件（如 hy2 面板）：与 kctl 同一套状态词表，缩进再一层，
            # 让人一眼看出"kctl 在、面板缺"这种半落地状态
            for art in row.get("artifacts") or ():
                alabel = _STATE_LABEL.get(art["state"], art["state"])
                aname = art.get("name") or ""
                anote = "" if art.get("vendored") else "（发布版缺失）"
                if art.get("tampered"):
                    anote = "（发布版与 sources.json 不一致）"
                lines.append(f"      └ {_pad(aname, 20)}{_pad(alabel, 22)}"
                             f"{art.get('path') or '—'}{anote}")
        # 实际安装根：hy2 / sing-box 由 PCC 自动探测（kctlroot），其余不适用
        rt = item.get("root") or {}
        if rt:
            if rt.get("path"):
                src = f"  来源 {rt['source']}" if rt.get("source") else ""
                lines.append(f"    {'安装根':<8}{rt['path']}{src}")
            else:
                lines.append(f"    {'安装根':<8}未找到"
                             f"（探测过 {len(rt.get('probed') or [])} 个路径）")
    trees = doc.get("trees") or {}
    if trees:
        lines.append("")
        lines.append("整目录项目（kctl.sh 依赖 lib/ 与 panel/，必须整棵树一起分发）")
        for pid, item in trees.items():
            v = item.get("vendor") or {}
            if not item["distributable"]:
                missing = item.get("required_missing") or []
                if missing and v.get("exists"):
                    head = ("不可分发（发布版缺必备文件："
                            + "、".join(missing) + "）")
                else:
                    head = f"不可分发（发布版缺失：{v.get('root') or '?'}）"
            elif v.get("tampered"):
                head = "可分发（但 vendor 文件与 sources.json 不一致）"
            else:
                head = (f"可分发 {v.get('commit_short') or '?'} · "
                        f"{v.get('count') or 0} 个文件")
            lines.append(f"  {_pad(pid, 11)}{head}")
            for row in item.get("installs") or ():
                label = _STATE_LABEL.get(row["state"], row["state"])
                lines.append(f"    {_pad(row['role'], 8)}{_pad(label, 22)}"
                             f"{row.get('install_dir') or '—'}")
                for f in row.get("files") or ():
                    flabel = _STATE_LABEL.get(f["state"], f["state"])
                    lines.append(f"      └ {_pad(f.get('name') or '', 20)}"
                                 f"{_pad(flabel, 22)}{f.get('path') or '—'}")
    lines.append("")
    lines.append("  说明：install.sh --mode server|client 只会写**本机角色**那一行；"
                 "另一角色的目录存在与否跟这台机器的分发无关（不是故障）。")
    return lines


def format_plan(items: list[dict]) -> list[str]:
    lines: list[str] = []
    for item in items:
        act = item["result"] if item.get("result") else item["action"]
        dest = item["dest"] or "—"
        msg = item.get("message") or ""
        name = item.get("label") or f"kctl {item['project']}"
        if act in ("created", "updated", "create", "update"):
            head = "已更新" if act in ("updated", "update") else "已下发"
            if item.get("backup"):
                msg = f"{msg}（旧版备份 {item['backup']}）"
            lines.append(f"  {name} {head}: {dest}  {msg}".rstrip())
        elif act == "uptodate":
            lines.append(f"  {name} 已是最新: {dest}")
        elif act == "dry-run":
            lines.append(f"  {name} 预演（未改动）: {dest}")
        elif act == SKIP_REQUIRED_MISSING:
            # 发布版不完整是**错误**，不是"跳过"：它必然导致面板安装失败
            lines.append(f"  {name} 发布版缺必备文件: {msg}")
        elif act == "failed":
            lines.append(f"  {name} 失败: {dest}  {msg}")
        else:
            lines.append(f"  {name} 跳过: {msg}".rstrip())
    return lines


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="kctldist",
        description="kctl.sh 的分发（install.sh 调用）与状态（proxyctl 调用）："
                    "四内核单文件 + argo 整目录")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("dist", "plan"):
        p = sub.add_parser(name)
        p.add_argument("--role", required=True, choices=list(ROLES))
        p.add_argument("--manifests", default=default_manifests_dir())
        p.add_argument("--vendor", default=default_vendor_dir())
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--json", action="store_true")
        p.add_argument("--no-syntax-check", action="store_true",
                       help="跳过 bash -n（只给测试用）")
        p.add_argument("--bootstrap", action="store_true",
                       help="整目录项目：安装根不存在也先铺树（冷机安装用）")

    p = sub.add_parser("status")
    p.add_argument("--manifests", default=default_manifests_dir())
    p.add_argument("--vendor", default=default_vendor_dir())
    p.add_argument("--probe", action="store_true", help="额外跑一次 kctl version/capabilities（只读）")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "status":
        doc = status(args.manifests, args.vendor, probe=args.probe)
        if args.json:
            print(json.dumps(doc, ensure_ascii=False))
        else:
            print("\n".join(format_status(doc, probe=args.probe)))
        return 0

    items = plan_all(args.role, args.manifests, args.vendor,
                     check_syntax=not args.no_syntax_check,
                     bootstrap=True if args.bootstrap else None)
    if args.cmd == "plan":
        results = apply(items, dry_run=True) if args.dry_run else [
            dict(i, result=i["action"]) for i in items]
    else:
        results = apply(items, dry_run=args.dry_run)
    if args.json:
        print(json.dumps({"role": args.role, "items": results}, ensure_ascii=False))
    else:
        print("\n".join(format_plan(results)))
    # 分发**永远**返回 0：失败只 warn，不能把 PCC 安装带下来
    return 0


if __name__ == "__main__":
    sys.exit(main())
