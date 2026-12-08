#!/usr/bin/env bash
# 把四个内核仓库根的 kctl.sh（以及 hysteria2 的面板 hy2-panel-b.sh）原样复制到
# vendor/kctl/<project>/，并重写 sources.json。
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

# 重写 sources.json（字段与上一版保持一致，只更新值）
python3 - "$KP" "$OUT" <<'PY'
import hashlib
import json
import os
import subprocess
import sys
import time

kp, out = sys.argv[1], sys.argv[2]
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

doc = {
    "_comment": "发布产物清单：vendor/kctl/<project>/kctl.sh（及 artifacts 里的附件，如 hy2 面板）的来历。"
                "由人工/脚本从四个内核仓库原样复制，PCC 只负责分发，不改内容。"
                "改动请回内核仓库，然后重跑 scripts/sync_vendor_kctl.sh 更新本文件。",
    "schema": 1,
    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "projects": projects,
    "artifacts": artifacts,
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
PY

# README 的表不自动改写（人读文档，改表要人确认），只提醒核对
ok "vendor/kctl 已与内核仓库对齐（$OUT）"
say "  提醒：改了 commit/sha 时请同步更新 vendor/kctl/README.md 第 2 节的表。"
