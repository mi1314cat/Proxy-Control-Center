#!/usr/bin/env bash
# =============================================================================
# PCC 单测：**在干净容器里跑**（可重复、与宿主无关的发布门禁）
#
# 为什么不是 `ssh 测试机 'python3 -m unittest discover -s tests'`：
#   套件里有一批用例依赖宿主环境（宿主装了哪些内核、/proc 可不可读、openssl 版本、
#   有没有 git/jq/node/yaml）。同一份代码在开发机 3181 例全绿、在 RN 宿主 35 失败 + 17 错误。
#   把跑法钉在镜像 + 固定挂载布局里，结果才只反映代码。
#
# 用法（在仓库根目录，或任意目录用绝对路径）：
#   bash scripts/run_tests_container.sh                    # 全量
#   bash scripts/run_tests_container.sh tests.test_ports   # 只跑一个模块（秒级，排障用）
#   bash scripts/run_tests_container.sh tests.test_certs.CertScanTests.test_expired
#   PCC_TEST_REBUILD=1 bash scripts/run_tests_container.sh # 强制重建镜像
#
# 退出码：容器里 unittest 的退出码原样返回（0 = 全绿）。可直接当门禁。
#
# 环境变量：
#   PCC_TEST_IMAGE     镜像 tag，默认 pcc-test:py310（固定名，团队标准跑法）
#   PCC_TEST_REBUILD   1 = 强制 docker build（默认只在镜像不存在时构建）
#   PCC_TEST_WS        父目录（里面有 pcc/、kernel-projects/、argo-project/）；
#                      默认 = 仓库的上一级
#   PCC_KERNEL_PROJECTS / PCC_ARGO_PROJECTS  单独指定相邻源码树（覆盖 PCC_TEST_WS）
#   PCC_TEST_TMPDIR    容器内 TMPDIR 的宿主目录（默认 仓库上一级/.pcc-test-tmp，
#                      结束时自动删除；**绝不落到宿主 /tmp**）
#   PCC_TEST_NETWORK   docker --network，默认 bridge（用例里有本地回环服务）
#   PCC_TEST_DOCKER    docker 可执行文件，默认 docker
#
# 挂载布局（只读不到别的机器状态）：
#   /ws/pcc              ← 本次工作树（含 .git：两条 git 用例需要）
#   /ws/kernel-projects  ← 相邻内核源码树（"依赖仓库相邻"的用例靠它）
#   /ws/argo-project     ← 相邻 argo 源码树
#   /pcc-tmp             ← TMPDIR（所有临时中间产物，任务结束即删）
# =============================================================================
set -uo pipefail

if [[ -t 1 ]]; then G=$'\033[38;5;78m'; Y=$'\033[38;5;214m'; R=$'\033[0m'; E=$'\033[38;5;203m'; D=$'\033[2m'; else
  G=""; Y=""; R=""; E=""; D=""; fi
ok()   { printf '%s[完成]%s %s\n' "$G" "$R" "$*"; }
info() { printf '%s[信息]%s %s\n' "$Y" "$R" "$*"; }
die()  { printf '%s[错误]%s %s\n' "$E" "$R" "$*" >&2; exit 1; }

SELF="${BASH_SOURCE[0]}"
REPO="$(cd "$(dirname "$SELF")/.." && pwd)"
[[ -d "$REPO/tests" ]] || die "找不到 tests/：$REPO（请在仓库内运行本脚本）"

# ⚠ 镜像里的 node **必须 ≥ 22.6**（tests/Dockerfile 从 node:22-slim 拷二进制）：
#   套件有 8 个模块直接 `node --experimental-strip-types` 跑 web/src/**/*.ts，
#   另有 test_argo_params 真跑 tsc。装 Debian 自带的 node（20/18）会把这批用例从
#   “无 node → 跳过”变成 **46 条红**（bad option / ERR_UNKNOWN_FILE_EXTENSION，
#   2026-12-13 在 RN 容器实测）。别为了省事先 apt install nodejs。
IMAGE="${PCC_TEST_IMAGE:-pcc-test:py310}"
DOCKER_BIN="${PCC_TEST_DOCKER:-docker}"
NETWORK="${PCC_TEST_NETWORK:-bridge}"

WS="${PCC_TEST_WS:-$(dirname "$REPO")}"
[ -n "${PCC_KERNEL_PROJECTS:-}" ] && KERNEL_PROJECTS="$PCC_KERNEL_PROJECTS" || KERNEL_PROJECTS="$WS/kernel-projects"
[ -n "${PCC_ARGO_PROJECTS:-}" ] && ARGO_PROJECTS="$PCC_ARGO_PROJECTS" || ARGO_PROJECTS="$WS/argo-project"

TMP_HOST="${PCC_TEST_TMPDIR:-$WS/.pcc-test-tmp}"
TMP_CREATED=0

command -v "$DOCKER_BIN" >/dev/null 2>&1 || die "找不到 docker（$DOCKER_BIN）"
"$DOCKER_BIN" info >/dev/null 2>&1 || die "docker 不可用（没有权限或 daemon 没起）"

# ---------------------------------------------------------------- 镜像（只构一次）
# 构建上下文用 tests/（只有几百 KB）：Dockerfile 里没有任何 COPY，镜像内容全靠运行时挂载，
# 没必要把 200MB 的仓库（含 node_modules）推给 dockerd。
if [[ "${PCC_TEST_REBUILD:-0}" == "1" ]] || ! "$DOCKER_BIN" image inspect "$IMAGE" >/dev/null 2>&1; then
  info "构建镜像 $IMAGE（apt/pip 只在这里跑一次，之后复用镜像）"
  "$DOCKER_BIN" build -t "$IMAGE" -f "$REPO/tests/Dockerfile" "$REPO/tests" \
    || die "镜像构建失败：$IMAGE"
  ok "镜像就绪：$IMAGE"
else
  info "复用已有镜像 $IMAGE${D}（要重建：PCC_TEST_REBUILD=1）$R"
fi

# ---------------------------------------------------------------- 工作区布局
[[ -f "$REPO/server/main.py" ]] || die "不像 PCC 仓库根：$REPO"

# 期望的容器内布局（与生产默认一致）：
#   /ws/pcc  /ws/kernel-projects  /ws/argo-project
# 两种挂载法都支持：
#   ① 仓库本身就叫 `pcc` 且父目录里有 kernel-projects/ argo-project/ → 整父目录一次挂进来
#      （推荐：宿主上是 <WS>/{pcc,kernel-projects,argo-project} 同级布局）
#   ② 否则 → 仓库与两棵源码树分别挂到 /ws/ 下（不挑宿主目录名）
MOUNTS=()
if [[ "$(basename "$REPO")" == "pcc" && -d "$KERNEL_PROJECTS" && -d "$ARGO_PROJECTS" ]]; then
  MOUNTS+=(-v "$WS":/ws)
  info "父目录整挂：$WS → /ws（pcc / kernel-projects / argo-project 一次到位）"
else
  MOUNTS+=(-v "$REPO":/ws/pcc)
  for pair in "kernel-projects:$KERNEL_PROJECTS" "argo-project:$ARGO_PROJECTS"; do
    name="${pair%%:*}"; path="${pair#*:}"
    if [[ -d "$path" ]]; then
      MOUNTS+=(-v "$path":/ws/"$name")
      info "挂载 $name → $path"
    else
      printf '%s[警告]%s 没有 %s（%s）—— 依赖“仓库相邻”的用例会按“缺”走\n' \
        "$Y" "$R" "$name" "$path"
    fi
  done
fi

if [[ ! -e "$REPO/.git" ]]; then
  printf '%s[警告]%s 工作树里没有 .git —— 两条 git 用例（源码提交解析 / 泄漏门禁）会跳过\n' "$Y" "$R"
fi

mkdir -p "$TMP_HOST" || die "无法创建 TMPDIR：$TMP_HOST"
if [[ -z "$(ls -A "$TMP_HOST" 2>/dev/null)" ]]; then TMP_CREATED=1; fi
MOUNTS+=(-v "$TMP_HOST":/pcc-tmp)

# 只在目录**真的挂进来了**时才把 PCC 自己的环境变量指过去：
# 指到不存在的路径会让"没装/没同步源码"的两条代码路径产生不一样的结果。
ENVS=(-e TMPDIR=/pcc-tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1)
[[ -d "$KERNEL_PROJECTS" ]] && ENVS+=(-e PCC_KERNEL_PROJECTS=/ws/kernel-projects)
[[ -d "$ARGO_PROJECTS" ]] && ENVS+=(-e PCC_ARGO_PROJECTS=/ws/argo-project)

cleanup() {
  # 只清自己造的目录，且只删内容（规矩：删内容不删容器目录）
  if [[ "${PCC_TEST_KEEP_TMP:-0}" != "1" ]]; then
    rm -rf "$TMP_HOST" 2>/dev/null || true
    [[ $TMP_CREATED -eq 1 ]] && rmdir "$TMP_HOST" 2>/dev/null || true
  fi
}
trap cleanup EXIT

# ---------------------------------------------------------------- 跑
if [[ $# -gt 0 ]]; then
  TEST_CMD=(python3 -m unittest "$@")
else
  TEST_CMD=(python3 -m unittest discover -s tests)
fi

info "仓库：$REPO"
info "命令：${TEST_CMD[*]}"
info "TMPDIR（宿主）：$TMP_HOST"
echo "${D}---------------------------------------------------------------${R}"

T0=$(date +%s)
"$DOCKER_BIN" run --rm \
  --network "$NETWORK" \
  "${MOUNTS[@]}" \
  -w /ws/pcc \
  "${ENVS[@]}" \
  "$IMAGE" \
  bash -c 'set -o pipefail
    for b in openssl jq git node; do
      command -v "$b" >/dev/null || { echo "[fatal] 镜像缺 $b（tests/Dockerfile 应装 openssl/jq/git/nodejs）"; exit 97; }
    done
    # tsc 在仓库里（运行时才挂进来），不在镜像里：有就先报一次版本，没有也照跑（用例会自己跳过）
    if [ -x web/node_modules/.bin/tsc ]; then
      printf "tsc %s\n" "$(web/node_modules/.bin/tsc --version 2>&1 | head -1)"
    else
      echo "[warn] 没有 web/node_modules/.bin/tsc —— test_argo_params 的 tsc 用例会按“前端依赖未安装”跳过"
    fi
    exec "$@"' _ "${TEST_CMD[@]}"
RC=$?
T1=$(date +%s)
echo "${D}---------------------------------------------------------------${R}"
if [[ $RC -eq 0 ]]; then
  ok "容器内全绿：exit=0，耗时 $((T1-T0)) 秒"
else
  printf '%s[失败]%s 容器内测试未通过：exit=%s，耗时 %s 秒\n' "$E" "$R" "$RC" "$((T1-T0))"
fi
exit $RC
