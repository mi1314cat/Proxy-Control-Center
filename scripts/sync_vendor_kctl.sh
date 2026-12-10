#!/usr/bin/env bash
# 把四个内核仓库根的 kctl.sh（以及 hysteria2 的面板 hy2-panel-b.sh）原样复制到
# vendor/kctl/<project>/，并重写 sources.json。
#
# 另外把 **Argo（隧道管理）** 的整棵代码树（kctl.sh + install.sh + lib/ + panel/）复制到
# vendor/argo/ —— argo 的 kctl.sh 自己 `source lib/*.sh`，单文件分发必然跑不起来，
# 所以它的发布产物是"一棵树"而不是"一个文件"（见 argo docs/PCC-INTEGRATION.md §8）。
# argo 取 **HEAD 的内容**（git archive），不是工作树：未提交的改动不该被发布出去。
#
# 设计要点：
#   * **只复制与算 sha，绝不修改内容** —— vendor 里的是发布产物，改动回内核仓库。
#   * 内核仓库工作树脏就**拒绝**（否则发布出去的是半成品；上一次真踩过：
#     hysteria2-core 的 rev 12 在脏工作树里躺了很久，谁复制谁把未审的代码发出去）。
#   * 幂等：内容没变时 sha256 相同，sources.json 里只有 generated_at 会变。
#
# 用法：
#   bash scripts/sync_vendor_kctl.sh                 # 从 ../kernel-projects 复制
#   KERNEL_PROJECTS=/path/to/kernel-projects bash scripts/sync_vendor_kctl.sh
set -uo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$HERE/vendor/kctl"
#: 整目录项目（argo）的发布版根：与 vendor/kctl 平级，语义不同（一棵树 vs 一个文件）
OUT_ARGO="$HERE/vendor/argo"

# 内核仓库根：显式 KERNEL_PROJECTS 优先；否则在几个常见相邻位置里找。
find_kp() {
  local c
  for c in "${KERNEL_PROJECTS:-}" \
           "$HERE/../kernel-projects" \
           "$HERE/../../kernel-projects" \
           "$HERE/../../../kernel-projects"; do
    [[ -n "$c" && -d "$c/hysteria2-core" ]] && { ( cd "$c" && pwd ); return 0; }
  done
  return 1
}
KP="$(find_kp)" || KP="${KERNEL_PROJECTS:-$HERE/../kernel-projects}"

# argo 仓库根：显式 ARGO_PROJECT_DIR 优先；否则在相邻位置找（本机开发树就是 ../argo-project）。
find_argo() {
  local c
  for c in "${ARGO_PROJECT_DIR:-}" \
           "$HERE/../argo-project" \
           "$HERE/../../argo-project" \
           "$HERE/../../../argo-project"; do
    [[ -n "$c" && -f "$c/kctl.sh" && -d "$c/.git" ]] && { ( cd "$c" && pwd ); return 0; }
  done
  return 1
}
ARGO="$(find_argo)" || ARGO=""

say()  { printf '%s\n' "$*"; }
ok()   { printf '[完成] %s\n' "$*"; }
warn() { printf '[注意] %s\n' "$*" >&2; }
die()  { printf '[错误] %s\n' "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }
have git    || die "需要 git（要读内核仓库的 commit）"
have python3 || die "需要 python3"

# project id -> 内核仓库目录名（与 manifests/projects/<id>.json 的 project.id 一致）
PAIRS=(
  "xray:xray--core"
  "mihomo:mihomo--core"
  "sing-box:sing-box-core"
  "hysteria2:hysteria2-core"
)

# project id -> 除 kctl.sh 之外**必须一起发布**的附件（同一内核仓库根、同一 commit）
#   hysteria2: kctl 的写命令全部转交给上游面板 hy2-panel-b.sh（含 __HY2_JSON__
#   机器入口的 2.1.6+ 版本）。面板不由任何内核安装器下发，PCC 以前也不下发 →
#   真机上 `kctl server config validate` 必然 MISSING_DEPENDENCY（RN 2026-12-08）。
ARTIFACTS=(
  "hysteria2:hy2-panel-b.sh"
)

[[ -d "$KP" ]] || die "找不到内核仓库根: $KP（用 KERNEL_PROJECTS=... 指定）"

# 先整体体检：任何一个内核仓库脏或缺失都不动手，避免"复制一半"。
declare -A REPO=() COMMIT=() SHORT=() CDATE=() CSUBJ=() SRC=()
for pair in "${PAIRS[@]}"; do
  id="${pair%%:*}"; dir="${pair##*:}"; repo="$KP/$dir"
  [[ -d "$repo/.git" ]] || die "$id: 不是 git 仓库: $repo"
  dirty="$(git -C "$repo" status --porcelain 2>/dev/null)"
  if [[ -n "$dirty" ]]; then
    warn "$id: 内核仓库工作树有未提交改动："
    printf '%s\n' "$dirty" | sed 's/^/    /' >&2
    die "$id: 拒绝复制（先把内核仓库提交干净）—— 发布产物不能来自脏工作树"
  fi
  [[ -f "$repo/kctl.sh" ]] || die "$id: 找不到 $repo/kctl.sh"
  for art in "${ARTIFACTS[@]}"; do
    [[ "${art%%:*}" == "$id" ]] || continue
    [[ -f "$repo/${art##*:}" ]] || die "$id: 找不到 $repo/${art##*:}（发布版附件缺失）"
  done
  REPO[$id]="$repo"
  SRC[$id]="$repo/kctl.sh"
  COMMIT[$id]="$(git -C "$repo" rev-parse HEAD)"
  SHORT[$id]="$(git -C "$repo" rev-parse --short HEAD)"
  CDATE[$id]="$(git -C "$repo" log -1 --format=%cI)"
  CSUBJ[$id]="$(git -C "$repo" log -1 --format=%s)"
done

mkdir -p "$OUT"
for pair in "${PAIRS[@]}"; do
  id="${pair%%:*}"
  mkdir -p "$OUT/$id"
  if cmp -s "${SRC[$id]}" "$OUT/$id/kctl.sh"; then
    say "  未变化 $id/kctl.sh  ${SHORT[$id]}"
  else
    cp -f "${SRC[$id]}" "$OUT/$id/kctl.sh"
    chmod 0755 "$OUT/$id/kctl.sh"
    say "  已复制 $id/kctl.sh  ${SHORT[$id]}"
  fi
  chmod 0755 "$OUT/$id/kctl.sh" 2>/dev/null || true
  # 附件（原样复制，与 kctl.sh 同一 commit）
  for art in "${ARTIFACTS[@]}"; do
    [[ "${art%%:*}" == "$id" ]] || continue
    aname="${art##*:}"
    if cmp -s "${REPO[$id]}/$aname" "$OUT/$id/$aname"; then
      say "  未变化 $id/$aname  ${SHORT[$id]}"
    else
      cp -f "${REPO[$id]}/$aname" "$OUT/$id/$aname"
      say "  已复制 $id/$aname  ${SHORT[$id]}"
    fi
    chmod 0755 "$OUT/$id/$aname" 2>/dev/null || true
  done
done

# ---------------------------------------------------------------- argo（整目录）
# argo 的 kctl.sh 依赖 lib/*.sh 与 panel/：只拷 kctl.sh 到 /opt/argo 会得到一个
# "文件在、跑不起来"的半成品。所以这里同步**整棵树**，且取 HEAD 的内容
# （git archive）：工作树里有未提交改动时不会把半成品发布出去。
if [[ -n "$ARGO" ]]; then
  if [[ -n "$(git -C "$ARGO" status --porcelain 2>/dev/null)" ]]; then
    warn "argo: 工作树有未提交改动 —— 按 HEAD 发布（vendor 只收已提交的内容）"
  fi
  ARGO_COMMIT="$(git -C "$ARGO" rev-parse HEAD)"
  ARGO_SHORT="$(git -C "$ARGO" rev-parse --short HEAD)"
  rm -rf "$OUT_ARGO"
  mkdir -p "$OUT_ARGO"
  # 只收 kctl 真正依赖的几处：kctl.sh + install.sh + lib/ + panel/。
  # ★ install.sh 必须在内（R1 真机缺陷 #1）：manifest 的 argo.install 执行的是
  #   `{_install_dir}/install.sh`，vendor 树里没有它 → 面板点安装必然 exit 127，
  #   而 install.sh 又是唯一会把 /opt/argo 铺全的入口（鸡生蛋）。
  #   docs/tests 之类仍然不进发布产物（装上也没用，还会让"sha 变了"莫名其妙）。
  if ! git -C "$ARGO" archive HEAD kctl.sh install.sh lib panel | tar -x -C "$OUT_ARGO" 2>/dev/null; then
    warn "argo: git archive 失败（HEAD 里缺 kctl.sh/install.sh/lib/panel？）—— 跳过 argo 分发"
    rmdir "$OUT_ARGO" 2>/dev/null || true
    ARGO=""
  else
    chmod 0755 "$OUT_ARGO/kctl.sh" "$OUT_ARGO/install.sh" 2>/dev/null || true
    find "$OUT_ARGO/lib" "$OUT_ARGO/panel" -type f -name '*.sh' -exec chmod 0755 {} + 2>/dev/null || true
    say "  已复制 vendor/argo/（整目录）$ARGO_SHORT"
  fi
else
  warn "找不到 argo 仓库（可用 ARGO_PROJECT_DIR=... 指定）—— vendor/argo 原样保留"
fi

# 重写 sources.json（字段与上一版保持一致，只更新值）
python3 - "$KP" "$OUT" "${ARGO:-}" "${OUT_ARGO:-}" <<'PY'
import hashlib
import json
import os
import subprocess
import sys
import time

kp, out = sys.argv[1], sys.argv[2]
argo_repo = sys.argv[3] if len(sys.argv) > 3 else ""
argo_vendor = sys.argv[4] if len(sys.argv) > 4 else ""
PAIRS = [("xray", "xray--core"), ("mihomo", "mihomo--core"),
         ("sing-box", "sing-box-core"), ("hysteria2", "hysteria2-core")]
doc_path = os.path.join(out, "sources.json")
old = {}
try:
    with open(doc_path, encoding="utf-8") as fh:
        old = (json.load(fh) or {}).get("projects") or {}
except Exception:
    old = {}

def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True).stdout.strip()

projects = {}
for pid, dirname in PAIRS:
    repo = os.path.join(kp, dirname)
    path = os.path.join(out, pid, "kctl.sh")
    with open(path, "rb") as fh:
        blob = fh.read()
    # 来历必须来自**工作树真实的 remote**：以前这里优先沿用 sources.json 里的旧值，
    # 一旦某次写错（例如把 `mihomo--core` 猜成 `mihomo-core`）就会一直错下去。
    remote = git(repo, "config", "--get", "remote.origin.url").strip()
    if remote.startswith("git@"):
        url = "https://github.com/" + remote.split(":", 1)[1]
    elif remote.startswith("http"):
        url = remote
    else:
        url = f"https://github.com/mi1314cat/{dirname}"
    url = url.removesuffix(".git")
    projects[pid] = {
        "repo": url,
        "worktree": f"kernel-projects/{dirname}",
        "commit": git(repo, "rev-parse", "HEAD"),
        "commit_short": git(repo, "rev-parse", "--short", "HEAD"),
        "commit_date": git(repo, "log", "-1", "--format=%cI"),
        "commit_subject": git(repo, "log", "-1", "--format=%s"),
        "path": "kctl.sh",
        "bytes": len(blob),
        "sha256": hashlib.sha256(blob).hexdigest(),
        "schema": 1,
    }

# 附件（与 kctl.sh 同一 commit 一起发布的文件）；没有附件的项目不出现在这里
ARTIFACT_PAIRS = [("hysteria2", "hysteria2-core", ["hy2-panel-b.sh"])]
artifacts = {}
for pid, dirname, names in ARTIFACT_PAIRS:
    repo = os.path.join(kp, dirname)
    rows = []
    for name in names:
        apath = os.path.join(out, pid, name)
        if not os.path.isfile(apath):
            continue
        with open(apath, "rb") as fh:
            ablob = fh.read()
        rows.append({
            "name": name,
            "path": f"{pid}/{name}",
            "bytes": len(ablob),
            "sha256": hashlib.sha256(ablob).hexdigest(),
            "repo": projects.get(pid, {}).get("repo") or "",
            "worktree": f"kernel-projects/{dirname}",
            "commit": git(repo, "rev-parse", "HEAD"),
            "commit_short": git(repo, "rev-parse", "--short", "HEAD"),
            "commit_date": git(repo, "log", "-1", "--format=%cI"),
            "commit_subject": git(repo, "log", "-1", "--format=%s"),
            # 该附件成立的最小内容契约（与内核仓库同一份口径，PCC 落地前会复核）
            "requires_marker": "__HY2_JSON__" if name == "hy2-panel-b.sh" else "",
            "schema": 1,
        })
    if rows:
        artifacts[pid] = rows

# 整目录项目（argo）：vendor/argo/ 的来历 —— 一棵树的每个文件都记 sha256，
# kctldist 用它判断"发布版有没有被人改过"（与四内核的 tampered 同一口径）。
trees = {}
if argo_repo and argo_vendor and os.path.isdir(argo_vendor):
    remote = git(argo_repo, "config", "--get", "remote.origin.url").strip()
    if remote.startswith("git@"):
        url = "https://github.com/" + remote.split(":", 1)[1]
    elif remote.startswith("http"):
        url = remote
    else:
        url = "https://github.com/mi1314cat/argo"
    files = []
    for base, dirs, names in os.walk(argo_vendor):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or name.endswith((".bak", ".tmp", ".swp", "~")):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, argo_vendor).replace(os.sep, "/")
            with open(path, "rb") as fh:
                blob = fh.read()
            files.append({"path": rel, "bytes": len(blob),
                          "sha256": hashlib.sha256(blob).hexdigest()})
    trees["argo"] = {
        "repo": url.removesuffix(".git"),
        # 相对 PCC 仓库根（与本文件里内核的 "kernel-projects/..." 同一口径），
        # 不把开发机的绝对路径写进发布产物
        "worktree": "../" + os.path.basename(argo_repo.rstrip("/")),
        "commit": git(argo_repo, "rev-parse", "HEAD"),
        "commit_short": git(argo_repo, "rev-parse", "--short", "HEAD"),
        "commit_date": git(argo_repo, "log", "-1", "--format=%cI"),
        "commit_subject": git(argo_repo, "log", "-1", "--format=%s"),
        "path": "vendor/argo/（整目录：kctl.sh + install.sh + lib/ + panel/）",
        "files": files,
        "schema": 1,
    }

doc = {
    "_comment": "发布产物清单：vendor/kctl/<project>/kctl.sh（及 artifacts 里的附件，如 hy2 面板）的来历。"
                "由人工/脚本从四个内核仓库原样复制，PCC 只负责分发，不改内容。"
                "改动请回内核仓库，然后重跑 scripts/sync_vendor_kctl.sh 更新本文件。",
    "schema": 1,
    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "projects": projects,
    "artifacts": artifacts,
    # 整目录项目（argo）：字段与 projects 不同（一个项目 = 一棵树 = 多个文件）
    "trees": trees,
}
with open(doc_path, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
for pid, meta in projects.items():
    print(f'  {pid:<10} {meta["commit_short"]}  {meta["sha256"][:16]}…  {meta["bytes"]}B')
for pid, rows in artifacts.items():
    for row in rows:
        print(f'  {pid:<10} {row["commit_short"]}  {row["sha256"][:16]}…  {row["bytes"]}B  '
              f'({row["name"]})')
for pid, meta in trees.items():
    print(f'  {pid:<10} {meta["commit_short"]}  {len(meta["files"])} 个文件  '
          f'(整目录 → vendor/{pid}/)')
PY

# README 的表不自动改写（人读文档，改表要人确认），只提醒核对
ok "vendor/kctl 已与内核仓库对齐（$OUT）"
say "  提醒：改了 commit/sha 时请同步更新 vendor/kctl/README.md 第 2 节的表。"
