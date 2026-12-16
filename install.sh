#!/usr/bin/env bash
# Proxy Control Center 2.0 - 统一安装 / 更新 / 卸载管理器（双角色）
#
#   bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
#
# 只安装/管理系统中心本身（Server Web 或 Client Web），
# 不安装、不修改、不卸载四个代理内核 —— 那些由 Web UI 通过原生脚本按需调用。
#
# 两个角色互斥：一台机器只允许装其中一个（除非显式 --force-role-switch）。
#
# 角色不再"每次问一遍"：已安装角色从安装本身留下的事实推断（systemd 单元 /
# BUILD_INFO 的 role= / server.env|client.env 的 PCC_ROLE=），多来源冲突才让
# 用户用数字选一次；菜单按本机状态动态生成（装过 → 第一项就是"进入我的面板"）。
set -uo pipefail

PCC_VERSION="0.2.98"
PCC_CODENAME="atlas-2"
REPO_SLUG="mi1314cat/Proxy-Control-Center"
REPO_URL="https://github.com/${REPO_SLUG}"

# ---------------------------------------------------------------- defaults
ROLE="${PCC_ROLE:-}"
ROLE_OVERRIDE=""               # --role / 菜单「角色设置」显式指定的角色（不落盘）
ROLE_SOURCE="detect"           # detect | flag | menu（仅用于提示，不是元数据）
# 监听地址：默认**不预设**，由 resolve_bind 决定（交互式询问 / 非交互式默认回环）。
# 两个来源，后者供非交互安装覆盖默认值：
#   --bind ADDR      显式地址（BIND_SOURCE=flag）
#   PCC_BIND=ADDR    环境变量，等价于 --bind（BIND_SOURCE=env）
BIND="${PCC_BIND:-}"
BIND_SOURCE=""
[[ -n "$BIND" ]] && BIND_SOURCE="env"
BIND_SCOPE=""                 # loopback | lan | public（resolve_bind 填）
ALLOW_PUBLIC="${PCC_ALLOW_PUBLIC:-0}"   # 1 = 显式允许对外监听（--allow-public）
INTERACTIVE="${PCC_INTERACTIVE:-}"      # "" = 自动判定；1/0 = 强制
PORT=""                       # 空 = 用角色默认
PORT_RANGE=""
PUBLIC_URL=""
BASE_PATH=""
ADMIN_USER="admin"
ADMIN_PASS=""
ADMIN_PASS_STDIN=0
WANT_TLS="off"                # off | existing | self-signed
TLS_CERT=""
TLS_KEY=""
TLS_MODE="${PCC_TLS_MODE:-auto}"   # auto | off | require
TLS_DOMAIN="${PCC_TLS_DOMAIN:-}"
HSTS_MAX_AGE="${PCC_HSTS_MAX_AGE:-15552000}"
DEPLOY_TAG="${PCC_DEPLOY_TAG:-}"
NO_COLOR="${NO_COLOR:-}"
ASSUME_YES=0
PURGE=0
FORCE_ROLE_SWITCH=0
WITH_KERNELS=0
MODE=""
NO_WEB="${PCC_NO_WEB:-0}"     # 1 = 跳过 Web UI 静态产物（headless；API 与 /sub 仍在）
PCC_SRC="${PCC_SRC:-}"
# ---------------------------------------------------------------- 供应链 pin
# 联网取源码时**只认已发布的 tag**：跟随 main 意味着上游一改（或分支漂移），
# 用户 `--mode update` 就把没审过的代码装到 root 机器上（同类产品有 9.8 分 CVE 的先例）。
#   PCC_PIN_REF  发布版 tag（默认见下）；想装别的发布版显式覆盖
#   PCC_PIN_SHA  可选：40 位提交 SHA，设置后 pin 解析结果必须与它逐字符相等
# 本地已有源码（--src / 安装根自带 / 仓库内直接跑）不受影响。
#
# ⚠️ 发布纪律：**每次打新 tag 就同步改这一行**，让它指向最新发布版。
#    否则 `bash <(curl …/main/install.sh)` 这种"裸装"会装到上一个版本，
#    而 BUILD_INFO 里的 pin= 也会记成旧 tag（本轮 v0.2.2 就踩到过一次）。
PCC_PIN_REF="${PCC_PIN_REF:-pcc-v0.2.98}"
PCC_PIN_SHA="${PCC_PIN_SHA:-}"
# 本次实际安装的提交（resolve_src 解析后填入，写进 BUILD_INFO）
SRC_COMMIT=""
# 管理员密码的结局：沿用（kept）/ 本次重设（reset）/ 本次新建并打印（GENERATED_PASS）
ADMIN_PASSWORD_KEPT=0
ADMIN_PASSWORD_RESET=0
GENERATED_PASS=""

# ---------------------------------------------------------------- 安装日志（install / update）
# 用户问题（原话）："我希望这里面都有一个日志……从我们安装开始就有那个日志吗？
# 还是说我要进到 WEB 界面才会有？"
#
# 答案与实现：install.sh **第一步**就写日志 —— 不依赖 Web、不依赖服务启动：
#   1) 文件层：$DATA/logs/install-<UTC>.log（数据目录还没建时先写 /var/log/pcc-install，
#      装完再搬过去）。装失败也一定有文件 —— 这恰恰是排障最需要的。
#   2) DB 层：装完调 CLI 把摘要写进 oplog（kind=install|update），所以**一进 Web 就能看到**。
# 行格式：结构化事件 = JSON Lines（行首 "{"），其余行 = 原样控制台转录。
# 字段/保留策略/接口见 docs/23-install-log.md。
INSTALL_LOG_DIR_FALLBACK="${PCC_INSTALL_LOG_DIR:-/var/log/pcc-install}"
INSTALL_LOG=""                 # 当前日志文件的绝对路径（空 = 还没开始）
INSTALL_LOG_ID=""              # install-<UTC 时间戳>，与文件名一致
INSTALL_LOG_MODE=""            # install | update
INSTALL_LOG_ARGV=""            # 掩码后的命令行（--admin-pass 的值绝不落盘）
INSTALL_LOG_OPEN=0             # tee 是否已接管 stdout/stderr
INSTALL_LOG_CLOSED=0           # 已收尾（防止 EXIT trap 重复写）
INSTALL_LOG_STEP=""            # 当前阶段名（失败时写进日志）
INSTALL_LOG_STEP_EPOCH=""
INSTALL_LOG_LAST_STEP=""
INSTALL_LOG_TEE_PID=""
INSTALL_LOG_SECRET_FD=1        # 密码这类只给屏幕看的内容走这个 fd（3 = 原始终端）

# 旧架构遗留（仅用于清理）
AGT_ROOT="${PCC_AGENT_PREFIX:-/opt/proxy-control-center-agent}"
AGT_UNIT="pcc-agent.service"

# ---------------------------------------------------------------- presentation
if [[ -t 1 && -z "$NO_COLOR" ]]; then
  C_RESET=$'\033[0m'; C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'
  C_ACC=$'\033[38;5;111m'; C_OK=$'\033[38;5;78m'; C_WARN=$'\033[38;5;214m'
  C_ERR=$'\033[38;5;203m'; C_HEAD=$'\033[38;5;177m'
else
  C_RESET=""; C_BOLD=""; C_DIM=""; C_ACC=""; C_OK=""; C_WARN=""; C_ERR=""; C_HEAD=""
fi

say()  { printf '%s\n' "$*"; }
info() { printf '%s[信息]%s %s\n' "$C_ACC" "$C_RESET" "$*"; }
ok()   { printf '%s[完成]%s %s\n' "$C_OK" "$C_RESET" "$*"; }
warn() { printf '%s[注意]%s %s\n' "$C_WARN" "$C_RESET" "$*"; }
die()  {
  printf '%s[错误]%s %s\n' "$C_ERR" "$C_RESET" "$*" >&2
  # 失败原文 + 失败步骤进日志（安装日志的核心用途：用户描述不清时靠它定位）
  install_log_fail "$*"
  exit 1
}
step() { printf '\n%s▸ %s%s\n' "$C_BOLD" "$*" "$C_RESET"; }

#: 只给屏幕看、**绝不进安装日志**的内容（初始密码 / 重设的新密码）。
#: 日志文件是会被下载、会被贴给维护者的，不能赌"反正没人看"：日志走 fd1（tee），
#: 这里直接写安装开始时保存下来的原始终端 fd3（没开日志时就是普通 stdout）。
say_secret() { local fd="${INSTALL_LOG_SECRET_FD:-1}"; printf '%s\n' "$*" >&"$fd"; }

banner() {
  printf '%s' "$C_HEAD"
  cat <<'EOF'
   ____   ____ ____
  |  _ \ / ___/ ___|   Proxy Control Center
  | |_) | |  | |      统一代理基础设施管理平台
  |  __/| |__| |___
  |_|    \____\____|
EOF
  printf '%s' "$C_RESET"
  printf '  %sv%s (%s)%s\n' "$C_DIM" "$PCC_VERSION" "$PCC_CODENAME" "$C_RESET"
}

need_root() { [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "请用 root 运行（sudo bash install.sh）"; }
have() { command -v "$1" >/dev/null 2>&1; }

# 确认框只要 Y/N（默认 N，回车即取消）。
#
# 用户反馈原话："你让我确认，我一般就是 Y 跟 N，不要让我输特别多。像我这种防呆
# 的东西，要确认的就一个 Y/N 就好了，一般这东西就能防止错误。"
# 所以：不再要求输入 PUBLIC / DELETE-KERNELS 这类长字符串，也不再让用户在
# 1/2 编号和 y/n 之间猜。非法输入重问（最多 3 次），用完仍非法 → 当作"否"
# （安全侧默认：拿不准就不做）。
confirm_yn() { # $1=问题文本（建议以"？"结尾） -> 0=是 1=否
  [[ "${ASSUME_YES:-0}" == 1 ]] && return 0
  local prompt="${1:-继续？}" ans="" tries=0
  while (( tries < 3 )); do
    tries=$((tries + 1))
    printf '  %s[y/N]: ' "$prompt"
    read -r ans || { say ""; return 1; }
    ans="${ans//[[:space:]]/}"
    case "$ans" in
      y|Y|yes|YES|Yes|yEs) return 0 ;;
      n|N|no|NO|No|"")     return 1 ;;
      *) (( tries < 3 )) && warn "请输入 y 或 n（回车 / 其它任意输入一律按「否」处理）" ;;
    esac
  done
  return 1
}

# 兼容旧调用名：语义不变，只是确认方式统一成 Y/N。
confirm() { confirm_yn "${1:-继续？}"; }

# ================================================================ 安装日志（install / update）
# 为什么装在 shell 里做，而不是等 Web 起来再采集：
#   用户原话："从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面才会有？"
#   而 oplog 表是**服务端**采集 tasks/audit 生成的 —— 服务没起来之前一片空白。
#   所以在 install.sh 里先写文件（不依赖任何进程），装完再把摘要并进 oplog。
#
# 日志行两种形态（详见 docs/23-install-log.md）：
#   1) 结构化事件：**JSON Lines**，行首是 "{"，字段 ts/level/mode/role/event/step/msg/detail
#   2) 其余行：原样保留的控制台转录（命令输出、错误原文）
# 失败也一定有日志：EXIT trap 会补一条 abort 事件（退出码 + 失败步骤 + 排障建议）。
install_log_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
install_log_ms()  { date +%s%3N 2>/dev/null || date +%s000; }

#: JSON 字符串转义（事件行是 JSON Lines，值里的引号/换行必须先转义）
_json_str() {
  local s="${1-}"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"; s="${s//$'\r'/\\r}"; s="${s//$'\t'/\\t}"
  printf '%s' "$s"
}
#: 数字/布尔/null 原样输出，其它一律按字符串加引号
_json_val() {
  local v="${1-}"
  # ★ 数字判定必须与 **JSON 的数字文法**一致：`^-?(0|[1-9][0-9]*)(\.[0-9]+)?$`。
  #   以前写成 `^-?[0-9]+(\.[0-9]+)?$`，于是 `0341409`（前导零）被当成数字裸写，
  #   产出的就是**非法 JSON** —— 消费方（面板 / 测试 / 任何 json.loads）会整行丢弃。
  #   2026-12-14 真实踩到：某个提交号恰好以 0 开头，安装日志里的 context 事件
  #   **静默消失**（日志看起来正常，其实少了一条）。前导零只能当字符串发。
  if [[ "$v" == "true" || "$v" == "false" || "$v" == "null" \
        || "$v" =~ ^-?(0|[1-9][0-9]*)(\.[0-9]+)?$ ]]; then
    printf '%s' "$v"
  else
    printf '"%s"' "$(_json_str "$v")"
  fi
}
#: 拼 detail 对象：参数成对出现（k v k v …）
_json_obj() {
  local out="" k v
  while [[ $# -ge 2 ]]; do
    k="$1"; v="$2"; shift 2
    [[ -n "$out" ]] && out+=","
    out+="\"$(_json_str "$k")\":$(_json_val "$v")"
  done
  printf '{%s}' "$out"
}

install_log_event() { # $1=level $2=step $3=event $4=msg [$5=detail_json]
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local level="${1:-info}" step="${2-}" event="${3-}" msg="${4-}" detail="${5-}"
  [[ -n "$detail" ]] || detail="{}"
  printf '{"ts":%s,"at":"%s","level":"%s","mode":"%s","role":"%s","event":"%s","step":"%s","msg":"%s","detail":%s}\n' \
    "$(date +%s)" "$(install_log_utc)" "$(_json_str "$level")" \
    "$(_json_str "${INSTALL_LOG_MODE:-}")" "$(_json_str "${ROLE:-}")" \
    "$(_json_str "$event")" "$(_json_str "$step")" "$(_json_str "$msg")" \
    "$detail" >>"$INSTALL_LOG" 2>/dev/null || true
}

# 阶段（phase）：成对写开始/结束 + 真实耗时。用"下一步开始时自动收上一步"的写法，
# 避免漏写 end（安装脚本是多分支的，漏一个 end 会让摘要一直显示"未收尾"）。
install_log_phase_begin() { # $1=阶段名
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  [[ -n "${INSTALL_LOG_STEP:-}" ]] && install_log_phase_end "$INSTALL_LOG_STEP" 0
  INSTALL_LOG_STEP="$1"
  INSTALL_LOG_STEP_EPOCH="$(install_log_ms)"
  install_log_event info "$1" phase "阶段开始：$1" "$(_json_obj phase start)"
}

install_log_phase_end() { # $1=阶段名 [$2=rc]
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local step="${1:-}" rc="${2:-0}" res="ok" ms=0
  [[ -z "$step" ]] && return 0
  if [[ -n "${INSTALL_LOG_STEP_EPOCH:-}" ]]; then
    ms=$(( $(install_log_ms) - INSTALL_LOG_STEP_EPOCH ))
    (( ms < 0 )) && ms=0
  fi
  (( rc != 0 )) && res="failed"
  install_log_event "$([[ "$res" == "failed" ]] && echo error || echo info)" \
    "$step" phase "阶段结束：$step" \
    "$(_json_obj phase end result "$res" duration_ms "$ms" rc "$rc")"
  INSTALL_LOG_LAST_STEP="$step"
  [[ "${INSTALL_LOG_STEP:-}" == "$step" ]] && INSTALL_LOG_STEP=""
  INSTALL_LOG_STEP_EPOCH=""
}

#: die() 调用：把**错误原文**和失败步骤写进日志（用户描述不准时靠这条定位）
INSTALL_LOG_ERROR=""
install_log_fail() { # $1=错误原文
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  INSTALL_LOG_ERROR="$1"
  install_log_event error "${INSTALL_LOG_STEP:-fail}" error "失败：$1" \
    "$(_json_obj failed_step "${INSTALL_LOG_STEP:-}" \
        last_step "${INSTALL_LOG_LAST_STEP:-}" message "$1")"
}

#: 当前上下文下的真实 Web 入口（与 print_entry_block 同一口径，不另外编一个地址）
install_entry_url() {
  local proto="http" scope="${BIND_SCOPE:-}" host
  [[ "${WANT_TLS:-off}" != "off" && -n "${TLS_CERT:-}" ]] && proto="https"
  [[ -z "$scope" ]] && scope="$(bind_scope_of "${BIND:-}")"
  host="$(entry_host_for "${BIND:-}" "$scope")"
  [[ -n "$host" ]] || host="<未确定公网地址>"
  printf '%s://%s:%s%s' "$proto" "$host" "${PORT:-?}" "${BASE_PATH:-}"
}

#: 安装/更新上下文：角色 / 版本 / commit / 监听 / 入口 / 目录 —— 排障第一眼要看的
install_log_context() {
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local commit=""
  if [[ -n "${SRC_DIR:-}" && -d "${SRC_DIR}/.git" ]]; then
    commit="$(git -C "$SRC_DIR" rev-parse --short HEAD 2>/dev/null || true)"
  fi
  if [[ -z "$commit" && -n "${ROOT:-}" && -f "${ROOT:-}/BUILD_INFO" ]]; then
    commit="$(env_val "$ROOT/BUILD_INFO" commit)"
  fi
  install_log_event info context context "上下文：角色/版本/入口/目录" \
    "$(_json_obj role "${ROLE:-}" version "$PCC_VERSION" commit "$commit" \
        bind "${BIND:-}" bind_scope "${BIND_SCOPE:-$(bind_scope_of "${BIND:-}")}" \
        entry_url "$(install_entry_url)" unit "${UNIT:-}" \
        data_dir "${DATA:-}" etc_dir "${ETC:-}" root "${ROOT:-}" \
        mode "${INSTALL_LOG_MODE:-install}" src "${SRC_DIR:-}")"
}

#: 失败时的**可复制**排障建议（写进日志，也打到屏幕上）
install_log_hints() {
  local unit="${UNIT:-pcc-server.service}" port="${PORT:-8788}"
  local -a tips=(
    "bash install.sh --mode diag          # 本机完整诊断（角色/端口/服务/kctl 分发状态）"
    "systemctl status $unit --no-pager    # 服务状态与最近输出"
    "journalctl -u $unit -n 80 --no-pager # 启动失败的真实原因"
    "ss -lntp | grep :$port               # 端口是否被别的进程占用"
    "proxyctl admin show-initial          # 还没改过初始密码时查初始凭据"
    "proxyctl admin password show         # 终端查最近一次设置的密码（仅 root）"
  )
  local tip
  for tip in "${tips[@]}"; do
    install_log_event warn hint hint "$tip" "$(_json_obj unit "$unit" port "$port")"
    warn "$tip"
  done
  say "  ${C_DIM}完整安装日志（可直接复制）：${C_RESET}${INSTALL_LOG}"
}

#: 开始记录（幂等）。$1=mode(install|update)
#: 数据目录已存在就直接写 $DATA/logs；否则先写 /var/log/pcc-install，收尾时再搬。
install_log_begin() {
  local mode="${1:-install}"
  if [[ -n "${INSTALL_LOG:-}" ]]; then
    [[ -n "${INSTALL_LOG_MODE:-}" ]] || INSTALL_LOG_MODE="$mode"
    return 0
  fi
  local ts dir
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  INSTALL_LOG_ID="install-$ts"
  dir="$INSTALL_LOG_DIR_FALLBACK"
  mkdir -p "$dir" 2>/dev/null || dir="/tmp/pcc-install"
  mkdir -p "$dir" 2>/dev/null || dir="/tmp"
  if ! : >"$dir/$INSTALL_LOG_ID.log" 2>/dev/null; then
    dir="/tmp"
    if ! : >"$dir/$INSTALL_LOG_ID.log" 2>/dev/null; then
      warn "安装日志创建失败（/var/log 与 /tmp 都不可写）——本次仍继续，但排障信息会少一份"
      return 0
    fi
  fi
  INSTALL_LOG="$dir/$INSTALL_LOG_ID.log"
  chmod 700 "$dir" 2>/dev/null || true
  chmod 600 "$INSTALL_LOG" 2>/dev/null || true
  INSTALL_LOG_MODE="$mode"
  INSTALL_LOG_OPEN=1
  # fd3/fd4 保存"原始终端"：密码这类内容只给屏幕看，绝不进可下载的日志。
  exec 3>&1 4>&2
  INSTALL_LOG_SECRET_FD=3
  local fifo
  fifo="$(mktemp -u "${TMPDIR:-/tmp}/pcc-install-log.XXXXXX" 2>/dev/null \
          || echo "/tmp/pcc-install-log.$$")"
  if mkfifo "$fifo" 2>/dev/null; then
    tee -a "$INSTALL_LOG" <"$fifo" &          # 屏幕 + 文件双写
    INSTALL_LOG_TEE_PID=$!
    exec >"$fifo" 2>&1
    rm -f "$fifo"
  else
    # 拿不到 FIFO 就不接管 stdout：宁可少转录，也不能让交互安装"静默"
    INSTALL_LOG_OPEN=0
    exec 3>&- 4>&-
    INSTALL_LOG_SECRET_FD=1
  fi
  trap install_log_on_exit EXIT
  # 开始时间 + 系统信息（发行版/内核/架构/python/CPU/内存）—— 排障的基线
  local distro="unknown" kernel="" arch="" python="" cores="" mem="" host=""
  if [[ -r /etc/os-release ]]; then
    distro="$( . /etc/os-release 2>/dev/null; printf '%s' "${PRETTY_NAME:-${ID:-unknown}}" )"
  fi
  kernel="$(uname -r 2>/dev/null || true)"
  arch="$(uname -m 2>/dev/null || true)"
  host="$(hostname 2>/dev/null || true)"
  python="$(python3 --version 2>&1 || true)"
  cores="$(nproc 2>/dev/null || true)"
  mem="$(free -m 2>/dev/null | awk '/^Mem:/{print $2}' || true)"
  install_log_event info begin begin "安装日志开始（install.sh 第一步）" \
    "$(_json_obj mode "$mode" version "$PCC_VERSION" pid "$$" \
        argv "${INSTALL_LOG_ARGV:-}" script "${BASH_SOURCE[0]:-install.sh}" \
        distro "$distro" kernel "$kernel" arch "$arch" python "$python" \
        hostname "$host" cores "$cores" mem_mb "$mem" started_at "$(date +%s)")"
  info "安装日志：${INSTALL_LOG}"
  [[ "$INSTALL_LOG" == "$dir"/* ]] && info "（装完会搬到数据目录 logs/，可在 Web「运维中心 → 操作日志」按来源=安装/更新查）"
}

#: 把摘要写进 oplog（CLI 入口在 oplog.py，装完立刻跑，不需要 Web 已启动）
install_log_seed() { # $1=退出码
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local rc="${1:-0}" result="ok" root="${ROOT:-}" data="${DATA:-}" out="" src_rc=0
  (( rc != 0 )) && result="failed"
  local -a extra=()
  [[ -n "$data" ]] && extra=(--data-dir "$data" --log-path "$(install_log_final_path)")
  if [[ ! -d "$root/server/pcc" ]]; then root="${SRC_DIR:-$root}"; fi
  install_log_event info seed seed "写入 oplog（安装日志摘要）" \
    "$(_json_obj log "$(install_log_final_path)" result "$result" role "${ROLE:-}")"
  if [[ ! -d "$root/server/pcc" ]]; then
    install_log_event warn seed seed "跳过 oplog 摄入：找不到 pcc 包（日志文件本身已写好）" '{}'
    return 0
  fi
  out="$( cd "$root" 2>/dev/null && PCC_ENV_FILE="${ENVFILE:-}" PYTHONPATH="$root/server" \
      python3 -m pcc.oplog seed --file "$INSTALL_LOG" --role "${ROLE:-}" \
        --mode "${INSTALL_LOG_MODE:-install}" --result "$result" --exit-code "$rc" \
        ${extra[@]+"${extra[@]}"} 2>&1 )"
  src_rc=$?
  if [[ $src_rc -ne 0 && -n "${SRC_DIR:-}" && "$root" != "$SRC_DIR" && -d "$SRC_DIR/server/pcc" ]]; then
    # 已安装的那份 pcc 还是旧版（没有 seed 子命令）时，用源码目录里的那份再试一次
    out="$( cd "$SRC_DIR" 2>/dev/null && PCC_ENV_FILE="${ENVFILE:-}" \
        PYTHONPATH="$SRC_DIR/server" python3 -m pcc.oplog seed --file "$INSTALL_LOG" \
        --role "${ROLE:-}" --mode "${INSTALL_LOG_MODE:-install}" --result "$result" \
        --exit-code "$rc" ${extra[@]+"${extra[@]}"} 2>&1 )"
    src_rc=$?
  fi
  if [[ $src_rc -ne 0 ]]; then
    install_log_event warn seed seed "oplog 摄入失败（rc=$src_rc）：${out:0:400}" \
      "$(_json_obj rc "$src_rc" output "${out:0:400}")"
    warn "oplog 摄入失败（日志文件仍然完整：$INSTALL_LOG）"
  else
    install_log_event info seed seed "已写入 oplog：${out:0:400}" '{}'
  fi
  return 0
}

#: 这份日志**收尾后会落在哪**（供 oplog 记录"完整日志路径"；搬迁前就先算出来）
install_log_final_path() {
  local target="${DATA:-}"
  [[ -n "$target" && -n "${INSTALL_LOG:-}" ]] || { printf '%s' "${INSTALL_LOG:-}"; return 0; }
  target="$target/logs"
  case "$INSTALL_LOG" in "$target"/*) printf '%s' "$INSTALL_LOG"; return 0 ;; esac
  mkdir -p "$target" 2>/dev/null || { printf '%s' "$INSTALL_LOG"; return 0; }
  printf '%s/%s' "$target" "$(basename "$INSTALL_LOG")"
}

#: 数据目录可用了就把日志搬过去（$DATA/logs/install-*.log）
install_log_adopt() {
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local target="${DATA:-}"
  [[ -n "$target" ]] || return 0
  target="$target/logs"
  case "$INSTALL_LOG" in "$target"/*) return 0 ;; esac
  mkdir -p "$target" 2>/dev/null || return 0
  local dest="$target/$(basename "$INSTALL_LOG")"
  if mv -f "$INSTALL_LOG" "$dest" 2>/dev/null \
     || { cp -f "$INSTALL_LOG" "$dest" 2>/dev/null && rm -f "$INSTALL_LOG"; }; then
    INSTALL_LOG="$dest"
    chmod 600 "$INSTALL_LOG" 2>/dev/null || true
  fi
  return 0
}

#: 静默 wait：进程**已退出/已被回收/不是本 shell 的子进程**时视为成功（返回 0）。
#:
#: 现场（2026-12-11 全新安装验收，安装其实是成功的）：
#:     /dev/fd/63: line 488: wait_for: No record of process 345287
#: 这行是 bash 内部的 job-control 噪音（`wait_for` 是 bash 自己的 C 函数名；
#: 另一变体是 `wait: pid N is not a child of this shell`）。它被 tee 抄进安装
#: 日志，用户看到"安装成功"旁边挂着一行 No record of process —— 以为装坏了。
#:
#: 所以所有 wait 一律走这里：非本 shell 子进程直接跳过，真子进程才 wait 且吞掉 stderr；
#: 只有 bash 说"它已经不是我的子进程了"（rc=127）才当成已结束成功。
#:
#: ⚠ 不要再用 `kill -0 "$pid"` 当"还在不在"的判据（2026-12-12 R5-T 实测）：
#: bash 的 SIGCHLD 处理会**先把后台子进程回收**掉（内核里 pid 消失），但 bash 自己
#: 仍记着它的退出码。先探活就会在"已回收但有真退出码"这个窗口里直接 return 0，
#: **把安装失败吞成成功**（1 核容器 200 次里 30 次）。正确做法是先 wait。
#: 用法：wait_for <pid> [own=1|0]；返回：wait 得到的退出码，进程已不在 → 0。
wait_for() { # $1=pid $2=是否本 shell 直接子进程（默认 1）
  local pid="${1:-}" own="${2:-1}" rc=0
  [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] || return 0
  # 不是本 shell 的直接子进程（例如在后代 shell / 管道子进程里起的后台进程）：
  # 本 shell 永远 wait 不到它，调 wait 只会打 "pid N is not a child of this shell"。
  [[ "$own" == "1" ]] || return 0
  # 直接 wait：bash 记得已回收子进程的退出码，真失败必须如实传出去。
  wait "$pid" 2>/dev/null || rc=$?
  # 127 = bash 认为它已不是本 shell 的子进程（已回收 / 已易主 / 从来没有过）：
  # 静默成功 —— 原始诉求是别让用户看到 "No record of process" 这类 job-control 噪音。
  (( rc == 127 )) && rc=0
  return "$rc"
}

#: 恢复终端、等 tee 落盘、搬文件（幂等）
install_log_close() {
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  if [[ "${INSTALL_LOG_OPEN:-0}" == 1 ]]; then
    INSTALL_LOG_OPEN=0
    exec 1>&3 2>&4
    exec 3>&- 4>&-
    INSTALL_LOG_SECRET_FD=1
    if [[ -n "${INSTALL_LOG_TEE_PID:-}" ]]; then
      local tee_pid="$INSTALL_LOG_TEE_PID" killer=""
      INSTALL_LOG_TEE_PID=""
      # 写端已关 → tee 读到 EOF 后自己退出；wait 立刻返回。兜底 2 秒后强杀，
      # 避免某些子进程继承 fd1 时把安装卡在这里。
      ( sleep 2; kill -TERM "$tee_pid" 2>/dev/null ) &
      killer=$!
      # 一律走 wait_for：tee 已退出/已被回收时静默成功（见函数注释里的现场原文）
      wait_for "$tee_pid" || true
      kill "$killer" 2>/dev/null || true
      wait_for "$killer" || true
    fi
  fi
  install_log_adopt
  return 0
}

#: 收尾（幂等）：失败补 abort + 排障建议，然后写 oplog、关日志、打印路径
install_log_finalize() { # $1=退出码
  local rc="${1:-0}"
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  [[ "${INSTALL_LOG_CLOSED:-0}" == 1 ]] && return 0
  INSTALL_LOG_CLOSED=1
  local failed="${INSTALL_LOG_STEP:-${INSTALL_LOG_LAST_STEP:-}}"
  if (( rc != 0 )); then
    [[ -n "${INSTALL_LOG_STEP:-}" ]] && install_log_phase_end "$INSTALL_LOG_STEP" 1
    local why="${INSTALL_LOG_ERROR:-}"
    [[ -n "$why" ]] || why="（没有捕获到错误原文，见上方转录）"
    install_log_event error abort abort \
      "中止：退出码 $rc；最后一步 ${failed:-未知}；原因：$why" \
      "$(_json_obj exit_code "$rc" failed_step "$failed" \
          last_step "${INSTALL_LOG_LAST_STEP:-}" reason "$why" role "${ROLE:-}")"
    install_log_hints
  else
    [[ -n "${INSTALL_LOG_STEP:-}" ]] && install_log_phase_end "$INSTALL_LOG_STEP" 0
    install_log_event info done done "完成" \
      "$(_json_obj exit_code 0 entry_url "$(install_entry_url)" role "${ROLE:-}" \
          unit "${UNIT:-}" result ok)"
  fi
  install_log_seed "$rc"
  install_log_close
  say ""
  say "  ${C_DIM}安装日志${C_RESET} : ${INSTALL_LOG}"
  say "  ${C_DIM}查看${C_RESET}     : ${C_ACC}proxyctl oplog list${C_RESET} / ${C_ACC}proxyctl oplog show ${INSTALL_LOG_ID}${C_RESET}"
  say "  ${C_DIM}Web${C_RESET}      : 运维中心 → 操作日志（来源=安装/更新）可展开看摘要与下载原文"
  return 0
}

#: EXIT trap：装失败/被打断也一定有收尾记录（退出码 + 失败步骤 + 最后转录）
install_log_on_exit() {
  local rc=$?
  trap - EXIT
  install_log_finalize "$rc"
}

#: 命令行里可能带 --admin-pass SECRET：写日志前先掩码
install_log_argv_masked() {
  local out="" a mask=0
  for a in "$@"; do
    if (( mask == 1 )); then out+=" ***"; mask=0; continue; fi
    case "$a" in
      --admin-pass)    out+=" --admin-pass"; mask=1 ;;
      --admin-pass=*)  out+=" --admin-pass=***" ;;
      *)               out+=" $a" ;;
    esac
  done
  printf '%s' "${out# }"
}

#: kctl 分发的**逐核结果**（四核各一行；读操作，不写文件）
#: 附件（hysteria2 的 hy2-panel-b.sh）也在这里报：面板与 kctl.sh 是同一条链，
#: 只报 kctl 会让"kctl 在、面板缺"看起来像正常（现场就这么误判过）。
install_log_kctl_state() { # $1=role $2=manifests $3=vendor $4=helper
  [[ -n "${INSTALL_LOG:-}" ]] || return 0
  local role="$1" mdir="$2" vdir="$3" helper="$4" pid state label dest arts n=0
  while IFS=$'\t' read -r pid state label dest arts; do
    [[ -z "$pid" ]] && continue
    n=$((n + 1))
    if [[ -n "$arts" ]]; then
      install_log_event info kctl kctl "kctl ${pid}：${label}（附件 ${arts}）" \
        "$(_json_obj project "$pid" result "$state" dest "$dest" role "$role" artifacts "$arts")"
    else
      install_log_event info kctl kctl "kctl ${pid}：${label}" \
        "$(_json_obj project "$pid" result "$state" dest "$dest" role "$role")"
    fi
  done < <(python3 - "$helper" "$mdir" "$vdir" "$role" <<'PY' 2>/dev/null
import importlib.util, sys
helper, mdir, vdir, role = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
LABELS = {"uptodate": "已是最新", "stale": "落后于发布版",
          "missing": "缺失（该装但没装）", "present": "已安装（无发布版可比）",
          "not-installed": "未安装", "no-install-dir": "manifest 未声明"}
try:
    spec = importlib.util.spec_from_file_location("pcc_kctldist", helper)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    doc = mod.status(mdir, vdir)
except Exception:
    raise SystemExit(0)
for pid, item in (doc.get("projects") or {}).items():
    row = next((r for r in item.get("installs") or [] if r.get("role") == role), None)
    if row is None:
        continue
    state = str(row.get("state") or "")
    arts = "，".join("%s=%s" % (a.get("name") or "", LABELS.get(str(a.get("state") or ""),
                                                         str(a.get("state") or "")))
                     for a in (row.get("artifacts") or [])) if row.get("artifacts") else ""
    print("%s\t%s\t%s\t%s\t%s" % (pid, state, LABELS.get(state, state),
                                    row.get("path") or "", arts))
PY
  )
  (( n == 0 )) && install_log_event warn kctl kctl "拿不到 kctl 逐核状态（见上方分发输出）" '{}'
  return 0
}

# ---------------------------------------------------------------- 监听地址（暴露面）
# 设计原则：**绝不静默回环**。
#   - 交互式安装：必须明确选「仅本机 / 局域网 / 公网」，不选就用最安全的默认值；
#   - 非交互安装：默认回环，PCC_BIND 可覆盖；对外地址（0.0.0.0 / :: / 公网 IP）
#     必须由 --allow-public 显式放行，否则**拒绝安装**并说明；
#   - 公网选项：红色危险提示 + 一个 Y/N 二次确认（不再要求输入 PUBLIC）。
is_wildcard() { [[ "$1" == "0.0.0.0" || "$1" == "::" || "$1" == "[::]" || "$1" == "*" ]]; }
is_loopback() { [[ "$1" == 127.* || "$1" == "::1" || "$1" == "[::1]" || "$1" == localhost ]]; }

# 私有/内网地址（10/8、172.16/12、192.168/16、169.254/16、fc00::/7、fe80::/10）
is_private_addr() {
  [[ "$1" =~ ^10\. ]] && return 0
  [[ "$1" =~ ^192\.168\. ]] && return 0
  [[ "$1" =~ ^172\.(1[6-9]|2[0-9]|3[01])\. ]] && return 0
  [[ "$1" =~ ^169\.254\. ]] && return 0
  [[ "$1" =~ ^(fc|fd)[0-9a-fA-F]{2}: ]] && return 0
  [[ "$1" =~ ^fe80: ]] && return 0
  return 1
}

bind_scope_of() { # $1=地址 -> loopback|lan|public|unknown
  [[ -z "$1" ]] && { printf 'unknown'; return 0; }
  if is_wildcard "$1"; then printf 'public'
  elif is_loopback "$1"; then printf 'loopback'
  elif is_private_addr "$1"; then printf 'lan'
  # 绑公网 IP（或无法判断的主机名）等于对外暴露：按 public 处理，安全侧从严
  else printf 'public'
  fi
}

bind_scope_label() { # 供输出用的人类可读标签
  case "${1:-${BIND_SCOPE:-}}" in
    loopback) printf '仅本机' ;;
    lan)      printf '局域网可访问' ;;
    public)   printf '公网可达' ;;
    *)        printf '未确定' ;;
  esac
}

# 检测本机可用的非回环 IPv4：每行 "网卡名 地址"。检测不到就输出空。
detect_lan_addrs() {
  local out=""
  if have ip; then
    out="$(ip -4 -o addr show scope global 2>/dev/null | awk '{print $2" "$4}' | cut -d/ -f1)"
  fi
  if [[ -z "$out" ]] && have hostname; then
    out="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -v '^127\.' | grep -v '^$' | awk '{print "? "$1}')"
  fi
  printf '%s\n' "$out" | grep -v '^[[:space:]]*$' || true
}

detect_interactive() {
  case "${INTERACTIVE:-}" in
    1|yes|true)  INTERACTIVE=1; return 0 ;;
    0|no|false)  INTERACTIVE=0; return 0 ;;
  esac
  if [[ "${ASSUME_YES:-0}" == 1 || ! -t 0 ]]; then INTERACTIVE=0; else INTERACTIVE=1; fi
}

# ---------------------------------------------------------------- 访问入口 vs 监听地址
# 用户反馈原话："他的入口不是公网地址" —— `0.0.0.0` 是**监听地址**（技术事实：所有
# 网卡），不是用户能在浏览器里敲的**访问入口**。两个概念从此分开打印：
#
#   Web 入口 : http://203.0.113.9:8788（公网可达）      ← 给人用，必须是具体地址
#   监听地址 : 0.0.0.0:8788（所有网卡）  ⚠ 公网可达     ← 技术事实，可以是通配地址
#
# 入口主机按顺序回退（探测不到就明说"未能确定"，绝不瞎编一个 0.0.0.0）：
#   1) PCC_ACCESS_HOST（显式覆盖，运维/测试用）
#   2) PCC_PUBLIC_IP（显式指定公网地址）
#   3) 联网探测公网 IPv4：api.ipify.org → ifconfig.me（curl --max-time 5）
#   4) `ip route get 1.1.1.1` 的 src（本机路由）—— 私有地址按"网卡地址"对待
#   5) 本机网卡地址（primary_lan_addr）
#   6) 都拿不到 → 占位符 + "未能确定公网地址" 提示
# PCC_NO_NET_PROBE=1 跳过 3)/4) 两步（离线环境、单元测试用，避免测试去连外网）。
PCC_PUBLIC_IP_CACHE=""
PCC_PUBLIC_IP_PROBED=0

is_ipv4() { [[ "${1:-}" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

detect_public_ipv4() { # -> 公网 IPv4（拿不到就输出空串）
  if [[ "${PCC_PUBLIC_IP_PROBED:-0}" == 1 ]]; then printf '%s' "${PCC_PUBLIC_IP_CACHE:-}"; return 0; fi
  local ip=""
  if [[ -n "${PCC_PUBLIC_IP:-}" ]]; then
    ip="${PCC_PUBLIC_IP}"
  elif [[ "${PCC_NO_NET_PROBE:-0}" != 1 ]] && have curl; then
    local url
    for url in "https://api.ipify.org" "https://ifconfig.me/ip"; do
      ip="$(curl -4 -fsS --max-time "${PCC_NET_PROBE_TIMEOUT:-5}" "$url" 2>/dev/null || true)"
      ip="${ip//[[:space:]]/}"
      is_ipv4 "$ip" && break
      ip=""
    done
  fi
  if [[ -z "$ip" ]] && [[ "${PCC_NO_NET_PROBE:-0}" != 1 ]] && have ip; then
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null \
          | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
    # 路由 src 拿到的是私有地址（NAT/云内网）时不算"公网"：交给网卡地址回退
    is_private_addr "$ip" && ip=""
  fi
  is_ipv4 "$ip" || ip=""
  is_loopback "$ip" && ip=""
  PCC_PUBLIC_IP_CACHE="$ip"
  PCC_PUBLIC_IP_PROBED=1
  printf '%s' "$ip"
}

entry_host_for() { # $1=bind $2=scope -> 给人用的访问入口主机（空串=完全探测不到）
  local bind="${1:-}" scope="${2:-}" ip
  if [[ -n "${PCC_ACCESS_HOST:-}" ]]; then printf '%s' "$PCC_ACCESS_HOST"; return 0; fi
  case "$bind" in
    0.0.0.0|"::"|"[::]"|"*"|"")
      ip="$(detect_public_ipv4)"
      [[ -n "$ip" ]] && { printf '%s' "$ip"; return 0; }
      # 探测不到公网：用本机网卡地址（至少比 0.0.0.0 可操作）
      ip="$(primary_lan_addr 2>/dev/null || true)"
      [[ -n "$ip" ]] && { printf '%s' "$ip"; return 0; }
      printf ''
      ;;
    *) printf '%s' "$bind" ;;   # 绑定具体地址（回环 / 内网 / 公网 IP）就直接用它
  esac
}

listen_scope_desc() { # $1=bind $2=scope -> 监听地址的人类可读说明
  local bind="${1:-}" scope="${2:-}"
  if is_wildcard "$bind"; then printf '所有网卡'
  elif [[ "$scope" == loopback ]]; then printf '仅本机回环'
  elif [[ "$scope" == lan ]]; then printf '局域网可访问'
  elif [[ "$scope" == public ]]; then printf '公网可达'
  else printf '未确定'
  fi
}

# 三处输出（安装完成摘要 / 菜单「进入我的面板」/ proxyctl status）共用这一段，
# 保证"我到底该在浏览器里敲什么"永远只有一个答案。
# $1=proto $2=bind $3=port $4=base $5=scope [$6=缩进]
print_entry_block() {
  local proto="${1:-http}" bind="${2:-}" port="${3:-?}" base="${4:-}" scope="${5:-}"
  local ind="${6:-  }" host note listen fqdn
  host="$(entry_host_for "$bind" "$scope")"
  case "$scope" in
    loopback) note="（仅本机）" ;;
    lan)      note="（局域网可访问）" ;;
    public)   note="（公网可达）" ;;
    *)        note="" ;;
  esac
  local unknown=0
  # 通配绑定 + 拿不到公网 IP（也没显式覆盖）→ 必须明说"未能确定"，哪怕已经
  # 回落到网卡地址（用户反馈：不要编一个看起来像入口的地址）
  if [[ -z "${PCC_ACCESS_HOST:-}" ]] && is_wildcard "$bind"; then
    [[ -z "$(detect_public_ipv4)" ]] && unknown=1
  fi
  if [[ -z "$host" ]]; then host="<你的公网IP或域名>"; unknown=1; fi
  say "${ind}Web 入口 : ${C_ACC}${proto}://${host}:${port}${base}${C_RESET}${note}"
  listen="$(listen_scope_desc "$bind" "$scope")"
  if [[ "$scope" == public ]]; then
    say "${ind}监听地址 : ${bind}:${port}（${listen}）  ${C_ERR}⚠ 公网可达${C_RESET}"
  else
    say "${ind}监听地址 : ${bind}:${port}（${listen}）"
  fi
  if [[ "$unknown" == 1 ]]; then
    say "${ind}  ${C_WARN}未能确定公网地址，请用你实际的公网 IP 或域名访问${C_RESET}"
  fi
  # 机器有域名（hostname -f 有值、不是 localhost、能解析）时额外给一行提示
  fqdn="$(hostname -f 2>/dev/null || true)"
  if [[ -n "$fqdn" && "$fqdn" != "localhost" && "$fqdn" == *.* && "$fqdn" != "$host" ]]; then
    if ! have getent || getent hosts "$fqdn" >/dev/null 2>&1; then
      say "${ind}  ${C_DIM}（如已配置域名/反代，用你的域名访问）${C_RESET}"
    fi
  fi
}

warn_public_exposure() { # $1=地址
  local addr="${1:-$BIND}"
  printf '%s' "$C_ERR"
  say ""
  say "  ⚠  你选择了「公网」监听（$addr）：管理面板的登录页将对整个互联网可见。"
  if is_wildcard "$addr"; then
    say "     0.0.0.0 表示**所有网卡**（含公网网卡）；只想给内网用请改成内网 IP。"
  fi
  say "     继续之前请确认这四条："
  say "     1) 必须配置 TLS（或前置 Nginx/Caddy 反代并由反代终止 TLS）；"
  say "        纯 http 直连会让密码、会话 Cookie 在链路上明文传输。"
  say "     2) 必须使用强密码（≥16 位随机串；本安装器生成的初始密码就是随机串），"
  say "        并在首次登录后立即改掉。"
  say "     3) 暴露面风险：公网上的新端口通常几分钟内就会被扫描器发现并开始撞库，"
  say "        日志会被刷、账号会被锁，面板本身也可能被打挂。"
  say "     4) 建议先看安全章节再决定：docs/03-operations.md 1.4「访问控制」、"
  say "        docs/02-architecture.md 7「安全模型」。"
  printf '%s' "$C_RESET"
  say "     更稳的做法：只监听回环，用 Nginx/Caddy 反代到 443，或临时用 SSH 隧道。"
}

public_refusal_text() { # $1=flag|env
  local shown="PCC_BIND"
  [[ "${1:-}" == "flag" ]] && shown="--bind"
  local kind="对外监听地址（$BIND）"
  is_wildcard "$BIND" && kind="通配监听地址（$BIND = 所有网卡）"
  cat <<EOF
拒绝安装：$shown 指定了$kind—— 这会把管理面板暴露到回环之外，
但没有任何显式确认。非交互安装默认只监听 127.0.0.1。

确实要对外监听，请二选一：
  1) 加 --allow-public 明确表示你已知晓风险（并自行确保 TLS/反代 + 强密码）：
       PCC_BIND=0.0.0.0 bash install.sh --mode server --yes --allow-public
  2) 用 --bind <本机内网IP> 只绑定某一块网卡（例如 --bind 10.0.0.10）。

安全章节：docs/03-operations.md 1.4「访问控制」、docs/02-architecture.md 7「安全模型」。
EOF
}

# 统一出口：确定 BIND、算出暴露面，并对「对外地址」做确认/拒绝。
finalize_bind() { # $1=地址
  BIND="${1:-127.0.0.1}"
  BIND_SCOPE="$(bind_scope_of "$BIND")"
  case "$BIND_SCOPE" in
    public)
      [[ "${ALLOW_PUBLIC:-0}" == 1 ]] && return 0
      if [[ "${INTERACTIVE:-0}" != 1 ]]; then
        die "$(public_refusal_text "${BIND_SOURCE:-env}")"
      fi
      warn_public_exposure "$BIND"
      # 二次确认只要一个 Y/N（不再要求输入 PUBLIC）。
      local proto_word="明文 HTTP"
      [[ "$WANT_TLS" != "off" && -n "${TLS_CERT:-}" ]] && proto_word="HTTPS（自签/已有证书）"
      local shown_port="${PORT:-${DEFAULT_PORT:-8788}}"
      printf '%s' "$C_ERR"
      say "  ⚠ 公网可达：${BIND}:${shown_port} 将对整个互联网开放（${proto_word}）"
      say "    需要配置 TLS/反代 + 强密码"
      printf '%s' "$C_RESET"
      if confirm_yn "确认继续？"; then
        ALLOW_PUBLIC=1
      else
        info "已取消公网监听 —— 改用最安全的默认值：仅监听本机 127.0.0.1"
        BIND="127.0.0.1"; BIND_SCOPE="loopback"
        return 0
      fi
      ALLOW_PUBLIC=1
      ;;
    lan)
      warn "局域网内其它设备（手机／另一台电脑）都能访问这个面板；只在可信网络里这么做，并请配置 TLS/反代。"
      ;;
  esac
  return 0
}

ask_bind_lan() { # 列出本机网卡地址让用户选
  local -a addrs=()
  local line
  while IFS= read -r line; do [[ -n "$line" ]] && addrs+=("$line"); done < <(detect_lan_addrs)
  local n="${#addrs[@]}" i ans=""
  say ""
  say "  检测到本机这些网卡地址（内网 / 公网都在里面）："
  if (( n > 0 )); then
    for ((i = 0; i < n; i++)); do
      say "    $((i + 1))) ${addrs[$i]%% *}  ${addrs[$i]##* }"
    done
    say "    0) 手动输入其它地址"
    read -r -p "  绑定到哪一个 [1]: " ans || ans=""
    [[ -z "$ans" ]] && ans=1
    if [[ "$ans" == 0 ]]; then
      read -r -p "  请输入要绑定的内网 IP: " ans || ans=""
      finalize_bind "${ans:-127.0.0.1}"
    elif [[ "$ans" =~ ^[0-9]+$ ]] && (( ans >= 1 && ans <= n )); then
      finalize_bind "${addrs[$((ans - 1))]##* }"
    else
      warn "无效选择：$ans —— 使用第一个检测到的地址"
      finalize_bind "${addrs[0]##* }"
    fi
  else
    warn "没有检测到内网地址（本机可能只有回环）。请手动输入要绑定的 IP。"
    read -r -p "  请输入要绑定的内网 IP（留空 = 仅本机）: " ans || ans=""
    finalize_bind "${ans:-127.0.0.1}"
  fi
}

ask_bind_public() {
  finalize_bind "0.0.0.0"
}

ask_bind_interactive() {
  say ""
  say "  ${C_BOLD}这个 Web 面板要如何被访问？${C_RESET}"
  say "    1) 仅本机（127.0.0.1，最安全，需 SSH 隧道或 Nginx 反代）  ← 默认"
  say "    2) 局域网（绑定本机内网 IP，例如 192.168.x.x）"
  say "    3) 公网（0.0.0.0，任何人可访问）"
  local ans=""
  read -r -p "  请选择 [1]: " ans || ans=""
  case "$ans" in
    ""|1) finalize_bind "127.0.0.1" ;;
    2) ask_bind_lan ;;
    3) ask_bind_public ;;
    *) warn "无效选择：$ans —— 使用最安全的默认值，仅监听本机"; finalize_bind "127.0.0.1" ;;
  esac
}

resolve_bind() {
  detect_interactive
  # 1) 显式地址（--bind / PCC_BIND）：非交互且通配 → finalize_bind 里直接拒绝
  if [[ -n "${BIND:-}" ]]; then
    finalize_bind "$BIND"
    return 0
  fi
  # 2) 非交互安装：默认回环（安全），但要明确告知可以怎么改
  if [[ "${INTERACTIVE:-0}" != 1 ]]; then
    info "非交互安装：默认只监听回环 127.0.0.1（改地址用 --bind 或 PCC_BIND，公网需 --allow-public）"
    finalize_bind "127.0.0.1"
    return 0
  fi
  # 3) 交互式：明确询问
  ask_bind_interactive
}

# ---------------------------------------------------------------- role layout
role_paths() {
  case "$ROLE" in
    server)
      ROOT="/opt/proxy-control-center"
      ETC="/etc/proxy-control-center"
      DATA="/var/lib/proxy-control-center"
      UNIT="pcc-server.service"
      ENVFILE="$ETC/server.env"
      DEFAULT_PORT=8788
      ROLE_LABEL="服务端 Web（Server）"
      ;;
    client)
      ROOT="/opt/proxy-control-center-client"
      ETC="/etc/proxy-control-center-client"
      DATA="/var/lib/pcc-client"
      UNIT="pcc-client.service"
      ENVFILE="$ETC/client.env"
      DEFAULT_PORT=8789
      ROLE_LABEL="客户端 Web（Client）"
      ;;
    *) die "未知角色: '$ROLE'（只允许 server 或 client）" ;;
  esac
  OTHER_UNIT="pcc-client.service"; OTHER_ROLE="client"
  [[ "$ROLE" == "client" ]] && { OTHER_UNIT="pcc-server.service"; OTHER_ROLE="server"; }
}

# ---------------------------------------------------------------- 角色检测（从安装事实推断）
# 设计取舍：**不新增一份角色元数据**。已安装角色只从安装本身留下的三类事实推断：
#
#   1) systemd 单元  /etc/systemd/system/pcc-server.service | pcc-client.service
#   2) 安装根        /opt/proxy-control-center{,-client}/BUILD_INFO 的 role=
#   3) 环境文件      /etc/proxy-control-center{,-client}/{server,client}.env 的 PCC_ROLE=
#
# 多个来源**互相印证**时直接用；来源之间给出**不同角色** = 冲突，交给用户用数字
# 选一次（绝不按优先级猜，猜错的代价是"更新/卸载到错角色"）。
#
# PCC_DETECT_ROOT 只给测试/演练用：把上面三类路径整体挪到临时树里（默认空 = 真实系统）。
# 真实安装/更新/卸载写哪、装到哪，仍然只由 role_paths() 决定，不受它影响。
DETECT_ROOT="${PCC_DETECT_ROOT:-}"
DETECT_STATE=""                # installed | stale | conflict | absent
DETECT_ROLE=""
DETECT_ROLES=""
DETECT_EVIDENCE=""

role_label_of() {
  case "$1" in
    server) printf '服务端（Server）' ;;
    client) printf '客户端（Client）' ;;
    *)      printf '%s' "${1:-未知}" ;;
  esac
}

pcc_unit_path() { printf '%s/etc/systemd/system/pcc-%s.service' "$DETECT_ROOT" "$1"; }
pcc_root_path() {
  case "$1" in
    server) printf '%s/opt/proxy-control-center' "$DETECT_ROOT" ;;
    client) printf '%s/opt/proxy-control-center-client' "$DETECT_ROOT" ;;
  esac
}
pcc_etc_path() {
  case "$1" in
    server) printf '%s/etc/proxy-control-center' "$DETECT_ROOT" ;;
    client) printf '%s/etc/proxy-control-center-client' "$DETECT_ROOT" ;;
  esac
}
pcc_env_path() { # $1=role -> 该角色的环境文件（server.env / client.env）
  case "$1" in
    server) printf '%s/server.env' "$(pcc_etc_path server)" ;;
    client) printf '%s/client.env' "$(pcc_etc_path client)" ;;
  esac
}

env_val() { sed -n "s/^$2=//p" "$1" 2>/dev/null | head -1; }

# 逐条列出角色证据，一行一条：来源<TAB>角色<TAB>路径
# 来源取值：unit（systemd 单元）/ build_info（BUILD_INFO 的 role=）/ env（*env 的 PCC_ROLE）
pcc_role_evidence() {
  local r f v
  for r in server client; do
    f="$(pcc_unit_path "$r")"
    [[ -f "$f" ]] && printf 'unit\t%s\t%s\n' "$r" "$f"
  done
  for r in server client; do
    f="$(pcc_root_path "$r")/BUILD_INFO"
    [[ -f "$f" ]] || continue
    v="$(env_val "$f" role)"
    [[ -n "$v" ]] && printf 'build_info\t%s\t%s\n' "$v" "$f"
  done
  for f in "$(pcc_etc_path server)/server.env" "$(pcc_etc_path client)/client.env" \
           "$(pcc_etc_path server)/client.env" "$(pcc_etc_path client)/server.env"; do
    [[ -f "$f" ]] || continue
    v="$(env_val "$f" PCC_ROLE)"
    [[ -n "$v" ]] && printf 'env\t%s\t%s\n' "$v" "$f"
  done
}

pcc_evidence_label() {
  case "$1" in
    unit)       printf 'systemd 单元' ;;
    build_info) printf 'BUILD_INFO  ' ;;
    env)        printf '环境文件    ' ;;
    *)          printf '%s' "$1" ;;
  esac
}

# 检测结果放在 DETECT_*：
#   absent    没有任何证据（没装过，或彻底清干净了）
#   installed 检测到唯一角色，且它的单元文件存在
#   stale     检测到唯一角色，但单元文件不在（卸载保留数据后的残留）
#   conflict  来源之间角色不一致 → 需要用户选
pcc_detect_role() {
  local src role path
  DETECT_EVIDENCE="$(pcc_role_evidence)"
  DETECT_ROLES=""
  DETECT_ROLE=""
  DETECT_STATE=""
  while IFS=$'\t' read -r src role path; do
    [[ -z "$role" ]] && continue
    case " $DETECT_ROLES " in *" $role "*) ;; *) DETECT_ROLES="${DETECT_ROLES:+$DETECT_ROLES }$role" ;; esac
  done <<< "$DETECT_EVIDENCE"
  if [[ -z "$DETECT_EVIDENCE" ]]; then DETECT_STATE=absent; return 0; fi
  case "$DETECT_ROLES" in
    "")  DETECT_STATE=conflict; return 0 ;;                # 有证据但角色值不可识别
    *" "*) DETECT_STATE=conflict; return 0 ;;              # 两个来源各说各的
    *)   DETECT_ROLE="$DETECT_ROLES" ;;
  esac
  if [[ -f "$(pcc_unit_path "$DETECT_ROLE")" ]]; then DETECT_STATE=installed
  else DETECT_STATE=stale
  fi
  return 0
}

pcc_print_evidence() {
  local src role path
  while IFS=$'\t' read -r src role path; do
    [[ -z "$role" ]] && continue
    printf '     %s  %s  %s\n' "$(pcc_evidence_label "$src")" "$(role_label_of "$role")" "$path"
  done <<< "$DETECT_EVIDENCE"
}

# 冲突时用数字选角色：1=服务端 2=客户端。最多问 3 次，避免死循环。
pick_role_number() { # $1=动作名（标题用）
  local op="${1:-操作}" tries=0 ans
  say "  ${C_WARN}检测到角色冲突：多个来源给出的角色不一致，需要你选一次。${C_RESET}"
  say "  证据："
  pcc_print_evidence
  while (( tries < 3 )); do
    tries=$((tries + 1))
    say "   ${C_ACC}[1]${C_RESET} 服务端（Server）    ${C_ACC}[2]${C_RESET} 客户端（Client）"
    printf '  为「%s」选择角色 [1/2]: ' "$op"
    read -r ans || return 1
    case "$ans" in
      1) ROLE=server; return 0 ;;
      2) ROLE=client; return 0 ;;
      *) warn "无效选择：${ans:-空} —— 请输入 1 或 2" ;;
    esac
  done
  return 1
}

# 需要角色的操作入口：**不再手打角色**（检测值直接用，冲突才数字选）。
# 优先级：显式 --role / 菜单角色设置 > 唯一检测值 > 冲突时数字选一次 > 报错。
resolve_role() { # $1=动作名
  local op="${1:-操作}"
  if [[ -n "$ROLE_OVERRIDE" ]]; then
    ROLE="$ROLE_OVERRIDE"; role_paths; return 0
  fi
  pcc_detect_role
  case "$DETECT_STATE" in
    installed|stale)
      ROLE="$DETECT_ROLE"
      ;;
    conflict)
      pick_role_number "$op" || die "未选择角色，「$op」已取消"
      ;;
    *)
      die "没有检测到已安装的 PCC 角色（「$op」）。先安装，或用 --role server|client 显式指定。"
      ;;
  esac
  role_paths
}

set_role_override() { # $1=server|client
  ROLE_OVERRIDE="$1"; ROLE="$1"; ROLE_SOURCE="menu"
  ok "本次会话按 $(role_label_of "$1") 操作（不写标记文件，退出即失效）"
}

clear_role_override() { ROLE_OVERRIDE=""; ROLE_SOURCE="detect"; ok "已恢复自动检测"; }

role_override_label() {
  if [[ -n "$ROLE_OVERRIDE" ]]; then printf '手动指定 → %s' "$(role_label_of "$ROLE_OVERRIDE")"
  else printf '自动检测 → %s' "$(role_label_of "${DETECT_ROLE:-未检测到}")"; fi
}

# 标题行：所有子流程都显示"正在操作：<角色>"，替代以前手打角色的追问
op_title() { # $1=动作 $2=role
  printf '  %s正在操作：%s%s   %s（%s；角色来自本机检测，不再询问）%s\n' \
    "$C_BOLD" "$(role_label_of "$2")" "$C_RESET" "$C_DIM" "${1:-操作}" "$C_RESET"
}

# 运行态：真实问 systemd（tests 里可以把 systemctl 定义成函数来打桩）
unit_state() { # $1=role -> active|inactive|failed|activating|unknown
  local st
  st="$(systemctl is-active "pcc-$1.service" 2>/dev/null || true)"
  st="${st%%$'\n'*}"
  printf '%s' "${st:-unknown}"
}

unit_state_label() {
  case "$(unit_state "$1")" in
    active)       printf '运行中' ;;
    activating)   printf '启动中' ;;
    deactivating) printf '停止中' ;;
    inactive)     printf '未运行' ;;
    failed)       printf '失败' ;;
    *)            printf '未知' ;;
  esac
}

role_version() { # $1=role -> BUILD_INFO / install-info 里的 version
  local f v
  f="$(pcc_root_path "$1")/BUILD_INFO"
  if [[ -f "$f" ]]; then
    v="$(env_val "$f" version)"
    [[ -n "$v" ]] && { printf '%s' "$v"; return 0; }
  fi
  f="$(pcc_etc_path "$1")/install-info"
  if [[ -f "$f" ]]; then
    v="$(env_val "$f" version)"
    [[ -n "$v" ]] && { printf '%s' "$v"; return 0; }
  fi
  printf '?'
}

# 内核清单：只认 manifest 登记的 + 安装目录**真实存在**（与 kctl 下发同一判据）。
# 输出每行三列：id<TAB>名称<TAB>安装目录<TAB>1|0（0 = 该角色登记了但本机没装）
kernel_scan() { # $1=manifests 根 $2=role
  command -v python3 >/dev/null 2>&1 || return 0
  python3 - "$1" "$2" <<'PY'
import glob, json, os, sys
mdir, role = sys.argv[1], sys.argv[2]
for f in sorted(glob.glob(os.path.join(mdir, "projects", "*.json"))):
    try:
        d = json.load(open(f, encoding="utf-8"))
    except Exception:
        continue
    p = d.get("project") or {}
    r = (p.get("roles") or {}).get(role) or {}
    if not r.get("supported"):
        continue
    idir = (r.get("install_dir") or "").strip()
    name = (p.get("name") or p.get("id") or "").strip()
    print("\t".join([str(p.get("id", "")), name, idir, "1" if idir and os.path.exists(idir) else "0"]))
PY
}

# manifests 根：安装根优先（真实部署），其次源码目录（从仓库里跑 install.sh 时）
manifests_root() { # $1=role
  local d here
  here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
  for d in "$(pcc_root_path "$1")/manifests" "${SRC_DIR:-}/manifests" "$here/manifests"; do
    [[ -n "$d" && -d "$d" ]] && { printf '%s' "$d"; return 0; }
  done
  printf ''
}

kernel_count() { # $1=role -> 已装内核个数
  local role="$1" root out c=0 id name dir exists
  root="$(manifests_root "$role")"
  [[ -z "$root" ]] && { printf '0'; return 0; }
  out="$(kernel_scan "$root" "$role" 2>/dev/null || true)"
  while IFS=$'\t' read -r id name dir exists; do
    [[ "$exists" == 1 ]] && c=$((c + 1))
  done <<< "$out"
  printf '%s' "$c"
}

# ---------------------------------------------------------------- 面板访问方式（真实可用）
# 「进入我的面板」必须给出**当前真实可用**的访问方式，而不是一个猜测的地址。
# 数据源：server.env / client.env 的 PCC_BIND / PCC_PORT / PCC_BIND_SCOPE（+ PCC_TLS_CERT
# 决定 scheme）；运行态来自 systemctl is-active。三种绑定三套文案：
#   仅回环 → 本机地址 + 一行 SSH 隧道命令
#   局域网 → 内网 IP 直连
#   公网   → 公网地址 + TLS/反代提醒
primary_lan_addr() {
  local line addr
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    addr="${line##* }"
    is_private_addr "$addr" && { printf '%s' "$addr"; return 0; }
  done < <(detect_lan_addrs)
  # 没有私有地址就用第一个非回环地址（公网 IP 也行）
  detect_lan_addrs | head -1 | awk '{print $NF}'
}

access_host() { # $1=bind $2=scope -> 展示/命令里用的主机名
  local bind="${1:-}" scope="${2:-}" h
  h="$(entry_host_for "$bind" "$scope")"
  [[ -n "$h" ]] && { printf '%s' "$h"; return 0; }
  [[ "$scope" == "public" ]] && printf '<公网IP或域名>' || printf '<服务器IP或域名>'
}

panel_scheme_of() { local c; c="$(env_val "$1" PCC_TLS_CERT)"; [[ -n "$c" ]] && printf https || printf http; }

panel_url() { # $1=envfile -> 入口 URL（通配绑定时给探测到的具体地址，与安装时打印一致）
  local envf="$1" bind port base host
  bind="$(env_val "$envf" PCC_BIND)"; port="$(env_val "$envf" PCC_PORT)"; base="$(env_val "$envf" PCC_BASE_PATH)"
  host="$(access_host "$bind" "$(env_val "$envf" PCC_BIND_SCOPE || true)")"
  printf '%s://%s:%s%s' "$(panel_scheme_of "$envf")" "$host" "${port:-?}" "$base"
}

panel_access_report() { # $1=role：打印可用的访问方式（三种绑定三套文案）
  local role="${1:-$DETECT_ROLE}" envf bind port base scope scheme host unit
  envf="$(pcc_env_path "$role")"
  if [[ ! -f "$envf" ]]; then
    warn "找不到 $envf —— 配置缺失，无法给出可用的访问方式。"
    return 1
  fi
  bind="$(env_val "$envf" PCC_BIND)"; port="$(env_val "$envf" PCC_PORT)"; base="$(env_val "$envf" PCC_BASE_PATH)"
  port="${port:-?}"
  scheme="$(panel_scheme_of "$envf")"
  scope="$(env_val "$envf" PCC_BIND_SCOPE)"
  [[ -z "$scope" ]] && scope="$(bind_scope_of "$bind")"
  host="$(access_host "$bind" "$scope")"
  unit="pcc-$role.service"

  say ""
  say "  ${C_BOLD}$(role_label_of "$role") 面板${C_RESET}"
  say "  运行状态 : $(unit_state_label "$role")   ${C_DIM}(systemctl is-active $unit)${C_RESET}"
  # 「入口」与「监听地址」分开：入口给人敲，监听地址是技术事实（三处口径一致）
  print_entry_block "$scheme" "$bind" "$port" "$base" "$scope"
  case "$scope" in
    loopback)
      say "  远程访问 : 在你自己的电脑上开一条 SSH 隧道，然后浏览器打开上面的入口"
      say "    ${C_ACC}ssh -N -L $port:127.0.0.1:$port root@$host${C_RESET}"
      say "    ${C_DIM}把 $host 换成你 SSH 登录用的地址；隧道保持前台运行，Ctrl-C 结束${C_RESET}"
      ;;
    lan)
      say "    ${C_DIM}同一局域网内的手机/电脑直接打开上面的入口；跨网访问请用 SSH 隧道或反代 + TLS${C_RESET}"
      ;;
    public)
      say "  公网地址 : ${C_ACC}$scheme://$host:$port$base${C_RESET}"
      printf '%s' "$C_WARN"
      say "    ⚠ 这是对外暴露的地址：请务必配置 TLS（或前置 Nginx/Caddy 反代终止 TLS"
      say "      到 127.0.0.1:$port），否则密码与会话 Cookie 在链路上明文传输。"
      printf '%s' "$C_RESET"
      ;;
  esac
  if [[ -f "$(pcc_etc_path "$role")/initial-admin" ]]; then
    say "  ${C_WARN}初始密码尚未修改：proxyctl admin show-initial${C_RESET}"
  fi
}

# ---------------------------------------------------------------- port helpers
# 已登记监听的端口（TCP+UDP 各自的命名空间分开记录）
LISTEN_TCP=" "
LISTEN_UDP=" "
collect_listeners() {
  local out
  out="$(ss -lntH 2>/dev/null || true)"
  while read -r _ _ _ local_addr _; do
    [[ -z "${local_addr:-}" ]] && continue
    LISTEN_TCP+="${local_addr##*:} "
  done <<< "$out"
  out="$(ss -lnuH 2>/dev/null || true)"
  while read -r _ _ _ local_addr _; do
    [[ -z "${local_addr:-}" ]] && continue
    LISTEN_UDP+="${local_addr##*:} "
  done <<< "$out"
}

port_in_use() { # $1=port
  [[ "$LISTEN_TCP" == *" $1 "* || "$LISTEN_UDP" == *" $1 "* ]]
}

# 真实 bind 验证：不能因为 ss 显示空闲就直接认定可用
port_bindable() { # $1=port
  python3 - "$BIND" "$1" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
cands = []
if host in ("0.0.0.0", "::", ""):
    cands = [("0.0.0.0", port, socket.AF_INET), ("::", port, socket.AF_INET6)]
else:
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    cands = [(host, port, fam)]
for h, p, af in cands:
    s = socket.socket(af, socket.SOCK_STREAM)
    try:
        # 与真实服务一致：允许 TIME_WAIT 端口复用；"被监听"由 ss 检查负责
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((h, p))
    except OSError as e:
        print(f"EADDRINUSE {h}:{p} {e}" if e.errno == 98 else f"ERROR {h}:{p} {e}")
        sys.exit(1)
    finally:
        s.close()
print("OK")
PY
}

port_pick() { # $1=preferred $2=range_end(optional) -> echoes port
  local p="$1" end="${2:-}"
  collect_listeners
  while :; do
    if ! port_in_use "$p"; then
      local res; res="$(port_bindable "$p" 2>&1)"
      if [[ "$res" == "OK" ]]; then printf '%s' "$p"; return 0; fi
      [[ "$res" == ERROR* ]] && { warn "端口 $p 无法绑定：$res"; return 1; }
    fi
    [[ -z "$end" || "$p" -ge "$end" ]] && break
    p=$((p + 1))
  done
  return 1
}

resolve_port() {
  local want="${PORT:-$DEFAULT_PORT}" end=""
  # 重装/升级：如果目标端口正是**本机这个角色的服务**此刻在监听的端口，那不算冲突
  # —— 我们马上要重启的就是它。不做这一步的话，每次重装都会因为"端口被自己占着"
  # 自动挪到下一个空端口（8788 → 8789 → …），用户的书签/反代/防火墙全部失效。
  local own
  own="$(sed -n 's/^PCC_PORT=//p' "$ENVFILE" 2>/dev/null | head -1)"
  if [[ "$want" == "${own:-}" && -n "${own:-}" ]] \
     && [[ "$(systemctl is-active "$UNIT" 2>/dev/null || true)" == "active" ]]; then
    PORT="$want"
    info "沿用当前端口 $PORT（本机 $UNIT 正监听着它，重装会重启该服务）"
    return 0
  fi
  if [[ -n "$PORT_RANGE" ]]; then
    want="${PORT_RANGE%%-*}"
    end="${PORT_RANGE##*-}"
    [[ "$end" =~ ^[0-9]+$ ]] || end=""
  else
    end=$((want + 200))
  fi
  local chosen
  if chosen="$(port_pick "$want" "$end")"; then
    PORT="$chosen"
    if [[ "$chosen" != "$want" ]]; then
      info "端口 $want 已被监听，已自动选用 $chosen"
    fi
  else
    die "在 $want..${end} 范围内找不到可用端口（不会无限重试，请用 --port/--port-range 指定）"
  fi
  # 二次确认：拿锁前再验一次，缩小竞态窗口
  [[ "$(port_bindable "$PORT" 2>&1)" == "OK" ]] || die "端口 $PORT 在绑定验证时失败"
}

# ---------------------------------------------------------------- source
resolve_src() {
  if [[ -n "$PCC_SRC" ]]; then
    SRC_DIR="$PCC_SRC"
    SRC_COMMIT="$(git -C "$SRC_DIR" rev-parse HEAD 2>/dev/null || echo "${PCC_SRC_COMMIT:-unknown}")"
    return 0
  fi
  local here; here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
  if [[ -f "$here/server/main.py" ]]; then
    SRC_DIR="$here"
    SRC_COMMIT="$(git -C "$here" rev-parse HEAD 2>/dev/null || echo "${PCC_SRC_COMMIT:-unknown}")"
    return 0
  fi
  local tmp; tmp="$(mktemp -d /tmp/pcc-src.XXXXXX)"
  info "从 GitHub 获取源码（$REPO_SLUG，发布版 ${PCC_PIN_REF}）"
  have git \
    || die "未找到本地源码，且系统没有 git。请用 --src DIR 指定源码目录。"
  # --branch 同时接受分支名与 tag；这里默认给的是 tag，分支漂移就影响不到已发布的安装。
  git clone --depth 1 --branch "$PCC_PIN_REF" "https://github.com/${REPO_SLUG}.git" "$tmp/src" >/dev/null 2>&1 \
    || die "无法获取发布版 ${PCC_PIN_REF}（tag 不存在或网络失败）。可用 PCC_PIN_REF=<tag> 指定其它发布版，或用 --src DIR 离线安装。"
  SRC_DIR="$tmp/src"
  CLEANUP_SRC=1
  SRC_COMMIT="$(git -C "$SRC_DIR" rev-parse HEAD 2>/dev/null || true)"
  [[ -n "$SRC_COMMIT" ]] || die "源码提交无法解析：$SRC_DIR（git 仓库不完整？）"
  if [[ -n "$PCC_PIN_SHA" && "$SRC_COMMIT" != "$PCC_PIN_SHA" ]]; then
    die "源码完整性校验失败：期望提交 ${PCC_PIN_SHA}，实际 ${SRC_COMMIT}（发布版 ${PCC_PIN_REF} 可能被移动；请核对 sha 或换 pin）"
  fi
}

cleanup_src() { [[ "${CLEANUP_SRC:-0}" == 1 && -n "${SRC_DIR:-}" ]] && rm -rf "$SRC_DIR" || true; }
trap cleanup_src EXIT

detect_os() {
  [[ -f /etc/os-release ]] || warn "无法识别发行版，继续尝试"
  have python3 || die "缺少 python3"
  python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,8) else 1)' \
    || die "需要 Python 3.8+"
  have systemctl || die "需要 systemd（systemctl）"
}

# ---------------------------------------------------------------- password
gen_password() {
  python3 - <<'PY'
import secrets, string
# 去掉会被 shell 解释的 ^ & * 等，避免复制粘贴出错
alphabet = string.ascii_letters + string.digits + "!@%+=_-"
print("".join(secrets.choice(alphabet) for _ in range(20)))
PY
}

read_admin_pass() {
  if [[ "$ADMIN_PASS_STDIN" == 1 ]]; then
    IFS= read -r ADMIN_PASS || true
    [[ -n "$ADMIN_PASS" ]] || die "--admin-pass-stdin 没有读到内容"
  fi
}

# ---------------------------------------------------------------- env file
write_env() {
  local proto="http"
  [[ "$WANT_TLS" != "off" && -n "$TLS_CERT" ]] && proto="https"
  # 对外地址用**访问入口**（通配绑定时是探测到的具体地址），不是 0.0.0.0
  local shown; shown="$(entry_host_for "$BIND" "${BIND_SCOPE:-$(bind_scope_of "$BIND")}")"
  [[ -n "$shown" ]] || shown="<你的公网IP或域名>"
  local default_url="$proto://${shown}:${PORT}${BASE_PATH}"
  local url="${PUBLIC_URL:-$default_url}"
  {
    echo "# Proxy Control Center ${ROLE} configuration (managed by install.sh)"
    echo "PCC_ROLE=${ROLE}"
    echo "PCC_BIND=${BIND}"
    echo "PCC_BIND_SCOPE=${BIND_SCOPE:-$(bind_scope_of "$BIND")}"
    echo "PCC_PORT=${PORT}"
    echo "PCC_BASE_PATH=${BASE_PATH}"
    echo "PCC_DATA_DIR=${DATA}"
    echo "PCC_ETC_DIR=${ETC}"
    echo "PCC_ROOT=${ROOT}"
    echo "PCC_PUBLIC_BASE_URL=${url}"
    echo "PCC_COOKIE_SECURE=$([[ "$proto" == "https" ]] && echo 1 || echo 0)"
    echo "PCC_TLS_CERT=${TLS_CERT}"
    echo "PCC_TLS_KEY=${TLS_KEY}"
    echo "PCC_TLS_MODE=${TLS_MODE:-auto}"
    echo "PCC_TLS_DOMAIN=${TLS_DOMAIN:-}"
    echo "PCC_HSTS_MAX_AGE=${HSTS_MAX_AGE:-15552000}"
    echo "PCC_BEHIND_PROXY=$([[ "$BIND" == "127.0.0.1" || "$BIND" == "::1" ]] && echo 1 || echo 0)"
    echo "PCC_TRUST_PROXY_HEADER=$([[ "$BIND" == "127.0.0.1" || "$BIND" == "::1" ]] && echo 1 || echo 0)"
    echo "PCC_METRICS_RETENTION_DAYS=${PCC_METRICS_RETENTION_DAYS:-30}"
  } > "$ENVFILE"
  chmod 600 "$ENVFILE"
  chown root:root "$ENVFILE" 2>/dev/null || true
}

# 证书/私钥预检：缺文件、不配对、过期、不可解析都直接失败，不静默落到 HTTP。
validate_tls_pair() {
  local cert="${1:-}" key="${2:-}" out detail
  [[ -n "$cert" && -n "$key" ]] || die "需要 --cert 与 --key"
  [[ -f "$cert" && -f "$key" ]] || die "证书或私钥不存在：$cert / $key"
  out="$(python3 "$SRC_DIR/server/pcc/cert_preflight.py" \
        --cert "$cert" --key "$key" --domain "${TLS_DOMAIN:-}" \
        --profile direct --json 2>/dev/null)" || {
    detail="$(printf '%s' "${out:-}" | python3 -c 'import sys,json
try:
    d=json.load(sys.stdin); print("%s: %s" % (d.get("code","?"), d.get("reason","")))
except Exception:
    print("预检未通过")' 2>/dev/null)"
    die "TLS 证书预检失败：${detail:-预检未通过}"
  }
  return 0
}

# ---------------------------------------------------------------- web 静态产物
# 「升级后登录白屏」的根因之一：dist 里的文件名带内容 hash，而旧的安装逻辑
# `rm -rf $ROOT/web` 后整体重铺 —— 旧版 index.html（浏览器缓存/另一个标签页）
# 仍会去请求 Dashboard-<旧hash>.js，命中 404，React.lazy 加载失败后整树卸载。
#
# 现在的策略（三选一里的 **assets.old/ + 静态路由兜底**，理由见下）：
#   * 铺新版之前，把当前 web/ 整个暂存到临时目录；
#   * 铺好新版后，把旧 dist/assets 原样放到 dist/assets.old/；
#   * assets.old 每次升级整体替换 —— 只保留「当前版 + 上一版」共 2 个版本，
#     不会无限膨胀，也不需要额外的版本清单/清理任务；
#   * server/pcc/web.py 的 serve_static 在 assets/<file> 未命中时回退到
#     assets.old/<file>，旧 hash 依然 200（immutable 缓存，文件名即指纹）。
# 为什么不用「合并进 assets/」：那需要记录每个版本的文件集合才能在第 3 次
# 升级时清掉最老一版，一旦清单损坏就会累积或误删；独立目录的边界更清楚。
install_web_dist() { # [$1=源 dist 目录] [$2=安装根]
  local src="${1:-${SRC_DIR:-}/web/dist}"
  local root="${2:-${ROOT:-}}"
  if [[ -z "$root" ]]; then
    warn "install_web_dist: 没有安装根，跳过前端产物安装"
    return 1
  fi
  if [[ ! -d "$src" ]]; then
    # 没有新前端时保留现有 UI —— 铺空目录等于把能用的面板弄没；
    # 但全新机器上确实没有可保留的，必须如实说"不可用"。
    if [[ -d "$root/web/dist" ]]; then
      warn "未找到已构建前端（web/dist），保留现有 Web UI 不动"
    else
      warn "未找到已构建前端（web/dist），Web UI 将不可用"
    fi
    return 0
  fi

  local stash="" rc=0
  if [[ -d "$root/web" ]]; then
    stash="$(mktemp -d "${TMPDIR:-/tmp}/pcc-web-dist.XXXXXX")" || stash=""
    if [[ -n "$stash" ]]; then
      cp -a "$root/web/." "$stash/" 2>/dev/null || true
    else
      warn "无法创建临时目录，本次不保留旧版前端资源"
    fi
  fi

  rm -rf "$root/web"
  mkdir -p "$root/web"
  if ! cp -a "$src" "$root/web/dist" 2>/dev/null; then
    rc=1
    rm -rf "$root/web"
    if [[ -n "$stash" ]]; then
      cp -a "$stash/." "$root/web/" 2>/dev/null || true
      warn "复制前端产物失败，已恢复上一版前端"
    else
      warn "复制前端产物失败"
    fi
  elif [[ -n "$stash" && -d "$stash/dist/assets" ]]; then
    # 只留最近一个旧版本：先删掉上一次的 assets.old 再整体放入
    rm -rf "$root/web/dist/assets.old"
    mkdir -p "$root/web/dist/assets.old"
    cp -a "$stash/dist/assets/." "$root/web/dist/assets.old/" 2>/dev/null || true
    info "已保留上一版前端资源：web/dist/assets.old（旧页面缓存仍可加载）"
  fi
  [[ -n "$stash" ]] && rm -rf "$stash"
  return "$rc"
}

# ---------------------------------------------------------------- kctl 分发
# 四内核的 kctl.sh 是 PCC 的 Core CLI 适配层，必须**留在内核安装根**上让
# kernelcli 按路径找到。但内核自己的安装器不保证下发（hysteria2 完全不下发），
# 实测两台测试机只有 2/4 与 0/4 —— 界面看着支持，实际全走回退路径。
#
# 所以 PCC 自己带一份发布产物（vendor/kctl/，来自内核仓库原样复制，
# 见 vendor/kctl/README.md 与 sources.json），安装/更新时补到内核安装目录里。
#
# 三条硬约束（与内核安装器的 kctl_land 同款）：
#   1) 路径**全部来自 manifest**（project.roles.<role>.install_dir），不硬编码；
#   2) 只往**真实存在**的内核安装目录放 —— 不存在就是没装，如实跳过；
#   3) **失败只 warn**，绝不让 PCC 安装失败；覆盖前留 .bak-<epoch>。
#
# 真正的落地逻辑在 server/pcc/kctldist.py（可单测、也可被 proxyctl kctl status 复用）。
install_vendor() {
  local d
  [[ -d "$SRC_DIR/vendor" ]] || return 0
  for d in vendor; do
    rm -rf "$ROOT/$d"
    if ! cp -a "$SRC_DIR/$d" "$ROOT/$d" 2>/dev/null; then
      warn "复制 $d 失败（kctl 分发与 proxyctl kctl status 会受影响，PCC 本身不受影响）"
    fi
  done
}

kctl_distribute() { # $1=server|client
  local role="${1:-$ROLE}"
  local helper="" mdir="" vdir=""
  local c
  for c in "$ROOT/server/pcc/kctldist.py" "$SRC_DIR/server/pcc/kctldist.py"; do
    [[ -f "$c" ]] && { helper="$c"; break; }
  done
  if [[ -z "$helper" ]]; then
    warn "kctl 分发：找不到分发模块 server/pcc/kctldist.py —— 跳过（PCC 不受影响）"
    install_log_event warn kctl kctl "kctl 分发跳过：找不到 kctldist.py" \
      "$(_json_obj result skipped reason missing-kctldist)"
    return 0
  fi
  for c in "$ROOT/vendor/kctl" "$SRC_DIR/vendor/kctl"; do
    [[ -d "$c" ]] && { vdir="$c"; break; }
  done
  if [[ -z "$vdir" ]]; then
    warn "kctl 分发：发布版目录 vendor/kctl 缺失 —— 跳过（PCC 不受影响）"
    install_log_event warn kctl kctl "kctl 分发跳过：vendor/kctl 缺失" \
      "$(_json_obj result skipped reason missing-vendor)"
    return 0
  fi
  mdir="$ROOT/manifests"
  [[ -d "$mdir" ]] || mdir="$SRC_DIR/manifests"

  local out rc
  out="$(python3 "$helper" dist --role "$role" --manifests "$mdir" --vendor "$vdir" 2>&1)"
  rc=$?
  # kctldist 的 dist 约定永远 0；这里仍然兜一层，防止解释器/环境问题拽倒安装
  if [[ $rc -ne 0 ]]; then
    warn "kctl 分发执行失败（rc=$rc）—— 不影响 PCC 安装："
    printf '%s\n' "$out" | sed 's/^/    /' >&2
    install_log_event warn kctl kctl "kctl 分发执行失败（rc=$rc）" \
      "$(_json_obj result failed rc "$rc")"
    return 0
  fi
  printf '%s\n' "$out"
  # 逐核结果（四核各一行）进日志：用户问"kctl 到底下发到哪几个内核了"
  install_log_kctl_state "$role" "$mdir" "$vdir" "$helper"
  return 0
}

# ---------------------------------------------------------------- install
# 数据目录/配置目录/数据库的权限收口（安装与更新都走这里）。
# 为什么必须放在安装器里：手工 chmod 过的机器，下一次 `--mode update` 不会自动继承，
# 实测客户端机上就出现过"手工改成 0700、更新一次又变回 0755"。所以每次安装/更新都重设一遍。
tighten_data_perms() {
  chmod 700 "$DATA" "$ETC" 2>/dev/null || true
  local f
  for f in "$DATA/pcc.db" "$DATA/pcc.db-wal" "$DATA/pcc.db-shm"; do
    [[ -f "$f" ]] && chmod 600 "$f" 2>/dev/null || true
  done
  return 0
}

install_role() {
  need_root; detect_os
  role_paths
  install_log_begin install      # ★ 第一步就记日志（不依赖 Web/服务）
  step "安装 $ROLE_LABEL"

  # 角色互斥
  if [[ -f "/etc/systemd/system/$OTHER_UNIT" && "$FORCE_ROLE_SWITCH" != 1 ]]; then
    die "本机已安装 $OTHER_ROLE 角色（/etc/systemd/system/$OTHER_UNIT）。
  双角色不允许装在同一台机器上。确认要切换请加 --force-role-switch。"
  fi

  # 监听地址：必须在任何写盘动作之前定下来（交互询问 / 非交互默认回环 / 通配拒绝）
  step "选择访问方式"
  install_log_phase_begin "bind"
  resolve_bind
  install_log_phase_end "bind"
  info "监听地址 $BIND（$(bind_scope_label)），端口待检测"
  install_log_context        # 角色/版本/commit/入口/目录：排障第一眼要看的

  install_log_phase_begin "source"
  resolve_src
  install_log_phase_end "source"

  install_log_phase_begin "prepare_dirs"
  mkdir -p "$ROOT" "$DATA" "$ETC" "$DATA/state"
  chmod 755 "$ROOT"; chmod 700 "$DATA" "$ETC"; tighten_data_perms
  install_log_phase_end "prepare_dirs"

  install_log_phase_begin "port"
  resolve_port
  info "使用端口 $PORT（已通过真实 bind 验证）"
  install_log_phase_end "port"

  # 备份旧配置
  install_log_phase_begin "backup_config"
  if [[ -d "$ETC" ]]; then
    local bdir="/root/pcc-install-backup-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$bdir"
    cp -a "$ETC/." "$bdir/" 2>/dev/null || true
    [[ -f "/etc/systemd/system/$UNIT" ]] && cp -a "/etc/systemd/system/$UNIT" "$bdir/" 2>/dev/null || true
    info "已备份旧配置到 $bdir"
  fi
  install_log_phase_end "backup_config"

  install_log_phase_begin "copy_files"
  info "复制程序文件到 $ROOT"
  rm -rf "$ROOT/server"
  cp -a "$SRC_DIR/server" "$ROOT/server"
  cp -a "$SRC_DIR/manifests" "$ROOT/manifests" 2>/dev/null || mkdir -p "$ROOT/manifests"
  # 回填脚本随安装根分发（只复制这一个运维脚本，不带测试/开发脚本）。
  mkdir -p "$ROOT/scripts"
  install -m 0755 "$SRC_DIR/scripts/landing_tls_backfill.py" \
    "$ROOT/scripts/landing_tls_backfill.py" 2>/dev/null || true
  # 前端产物单独处理：保留上一版 assets（升级后旧缓存仍能加载，见 install_web_dist）
  if [[ "$NO_WEB" == 1 ]]; then
    info "已按 --no-web 跳过 Web UI 静态产物（headless：API 与 /sub 订阅端点仍由 pcc-server 提供）"
    [[ -n "$ROOT" ]] && rm -rf "$ROOT/web/dist" 2>/dev/null || true
  else
    install_web_dist "$SRC_DIR/web/dist" "$ROOT"
  fi
  install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl 2>/dev/null || true
  install -m 0755 "$SRC_DIR/pcc" /usr/local/bin/pcc 2>/dev/null || true
  # 把安装器自己也放到安装根：`proxyctl status|diag` 会调 `install.sh --mode ...`，
  # 必须用**本机这一份**，不能去 GitHub 拉 main（离线/版本不一致都会出事）。
  install -m 0755 "$SRC_DIR/install.sh" "$ROOT/install.sh" 2>/dev/null || true
  install_vendor
  find "$ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  install_log_phase_end "copy_files"

  install_log_phase_begin "build_info"
  # commit 必须始终有值：空字符串等于"装了什么版本不可追溯"，正是 P9 的成因。
  local commit="${SRC_COMMIT:-${PCC_SRC_COMMIT:-}}"
  if [[ -z "$commit" ]]; then
    warn "源码目录没有 git 元数据（打包目录？），本次无法记录提交；请用 PCC_SRC_COMMIT=<sha> 显式提供"
    commit="unknown"
  fi
  printf 'version=%s\nrole=%s\ncommit=%s\npin=%s\ninstalled_at=%s\n' \
    "$PCC_VERSION" "$ROLE" "$commit" "${PCC_PIN_REF:-local}" "$(date -u +%FT%TZ)" > "$ROOT/BUILD_INFO"
  install_log_phase_end "build_info"

  # TLS：默认不生成自签。只有显式 --self-signed 才生成。
  install_log_phase_begin "tls"
  case "${TLS_MODE:-auto}" in
    auto|off|require) ;;
    *) die "PCC_TLS_MODE 只接受 auto|off|require（收到: ${TLS_MODE:-}）" ;;
  esac
  case "$WANT_TLS" in
    existing)
      validate_tls_pair "$TLS_CERT" "$TLS_KEY"
      ;;
    self-signed)
      warn "按显式要求生成自签证书（不推荐；仅限内网自测）"
      local tlsdir="$ETC/tls"; mkdir -p "$tlsdir"; chmod 700 "$tlsdir"
      local cn; cn="$(hostname -f 2>/dev/null || hostname)"
      openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
        -keyout "$tlsdir/server.key" -out "$tlsdir/server.crt" \
        -subj "/CN=$cn" -addext "subjectAltName=DNS:$cn,IP:127.0.0.1" >/dev/null 2>&1 \
        || die "生成自签证书失败"
      TLS_CERT="$tlsdir/server.crt"; TLS_KEY="$tlsdir/server.key"
      validate_tls_pair "$TLS_CERT" "$TLS_KEY"
      ;;
    off|"")
      WANT_TLS="off"; TLS_CERT=""; TLS_KEY=""
      ;;
    *) die "未知 --tls 取值: $WANT_TLS" ;;
  esac
  install_log_phase_end "tls"

  install_log_phase_begin "write_env"
  write_env
  install_log_phase_end "write_env"

  install_log_phase_begin "render_unit"
  ensure_kernel_write_dirs
  render_unit
  install_log_phase_end "render_unit"

  install_log_phase_begin "start_service"
  systemctl daemon-reload
  systemctl enable "$UNIT" >/dev/null 2>&1 || true
  systemctl restart "$UNIT"
  sleep 1.5
  if ! systemctl is-active --quiet "$UNIT"; then
    journalctl -u "$UNIT" -n 30 --no-pager || true
    die "$UNIT 启动失败（见上方日志）"
  fi
  ok "$UNIT 已启动"
  install_log_phase_end "start_service"

  # 端口文件（供其它组件与排障读取）
  mkdir -p "/run/pcc-$ROLE" 2>/dev/null || true
  echo "$PORT" > "$DATA/port" 2>/dev/null || true
  echo "$PORT" > "/run/pcc-$ROLE/port" 2>/dev/null || true

  install_log_phase_begin "bootstrap_admin"
  bootstrap_admin
  install_log_phase_end "bootstrap_admin"
  write_tag "$ROLE"

  # 四内核 kctl.sh 下发（manifest 解析落点；失败只 warn，见 kctl_distribute）
  step "内核 CLI 适配层（kctl.sh）"
  install_log_phase_begin "kctl_distribute"
  kctl_distribute "$ROLE"
  install_log_phase_end "kctl_distribute"

  install_log_phase_begin "install_info"
  cat > "$ETC/install-info" <<EOF
version=$PCC_VERSION
role=$ROLE
installed_at=$(date -u +%FT%TZ)
source=$SRC_DIR
bind=$BIND
bind_scope=${BIND_SCOPE:-$(bind_scope_of "$BIND")}
port=$PORT
base_path=$BASE_PATH
tls=${WANT_TLS}
unit=$UNIT
EOF
  install_log_phase_end "install_info"

  install_log_phase_begin "summary"
  print_summary
  install_log_phase_end "summary"
  # 收尾：写 oplog 摘要 → 关日志 → 打印日志路径（菜单模式下也能马上回到菜单）
  install_log_finalize 0
}

# ---------------------------------------------------------------- 管理员密码状态
# 用户反馈原话："我一开始选择了删除然后重新安装，但它没有告知我密码，导致我现在
# 还要去那边找密码。" —— 根因不是"没生成密码"，而是**已有管理员时安装器什么都没说**。
# 所以：任何一次安装结束，输出都必须能回答"我现在到底该用哪个密码"。
print_admin_state_kept() { # 沿用原密码（本次未改动）
  local user="${1:-${ADMIN_USER:-admin}}"
  say ""
  say "  ${C_BOLD}管理员账户${C_RESET}   : ${user}（已存在，沿用原密码 —— 本次未改动）"
  say "  重置密码     : ${C_ACC}sudo proxyctl admin reset-password${C_RESET}"
  say "  如忘记密码   : 同上命令可重置（会立即吊销所有会话）"
  if [[ -f "$ETC/initial-admin" ]]; then
    say "  当前密码     : 仍是首次安装时打印的那一个（${C_ACC}sudo proxyctl admin show-initial${C_RESET} 可再看）"
  else
    say "  当前密码     : 是你上次在 Web/CLI 里改过的那个（初始密码文件已销毁，无法找回）"
  fi
}

reset_admin_password() {
  # $1=可选新密码。空则：交互式 → 让用户输两次；非交互 → 生成随机并打印一次。
  local pw="${1:-}" pw2="" tries=0 confirmed=0
  [[ -z "$pw" && -n "${ADMIN_PASS:-}" ]] && pw="$ADMIN_PASS"
  if [[ -z "$pw" && "${INTERACTIVE:-0}" == 1 && -t 0 ]]; then
    while (( tries < 3 )); do
      tries=$((tries + 1))
      say "  ${C_DIM}密码要求：至少 10 位，且至少两种字符类型（大小写/数字/符号）${C_RESET}"
      printf '  新密码: '
      if ! read -rs pw; then say ""; warn "已取消重设密码（没有读到输入）"; return 1; fi
      say ""
      printf '  再输一次: '
      if ! read -rs pw2; then say ""; warn "已取消重设密码（没有读到输入）"; return 1; fi
      say ""
      if [[ -z "$pw" ]]; then warn "密码不能为空"; continue; fi
      if [[ "$pw" != "$pw2" ]]; then warn "两次输入不一致，请重试"; continue; fi
      confirmed=1
      break
    done
    [[ "$confirmed" == 1 ]] || { warn "已取消重设密码（3 次都没输对）"; return 1; }
  fi
  local generated=0
  [[ -z "$pw" ]] && { pw="$(gen_password)"; generated=1; }
  if ! ( cd "$ROOT" && PCC_ENV_FILE="$ENVFILE" python3 server/main.py admin reset-password \
            --admin-user "$ADMIN_USER" --admin-pass "$pw" --source install ); then
    warn "重设密码失败（多半是不满足密码强度要求，详见上面的输出）"
    return 1
  fi
  ADMIN_PASSWORD_RESET=1
  say ""
  say "  ${C_OK}新密码已生效：所有会话已吊销，需要用新密码重新登录${C_RESET}"
  say "  管理员账户   : ${ADMIN_USER}"
  # 新密码只给屏幕看：安装/更新日志是会被下载的，不能把密码写进去
  say_secret "  新密码       : ${C_WARN}${pw}${C_RESET}   ${C_DIM}(只显示这一次，请立刻保存)${C_RESET}"
  [[ "$generated" == 1 ]] && say "  ${C_DIM}（这是随机生成的；以后可用 sudo proxyctl admin reset-password 再改）${C_RESET}"
  say "  再次修改     : ${C_ACC}sudo proxyctl admin reset-password${C_RESET}"
  return 0
}

bootstrap_admin() {
  local created=0
  # 已有管理员时：默认**保留原密码**，避免重装/升级把用户密码冲掉
  local existing=0
  existing="$( ( cd "$ROOT" && PCC_ENV_FILE="$ENVFILE" python3 server/main.py admin count 2>/dev/null ) || echo 0 )"
  existing="${existing//[^0-9]/}"
  if [[ -n "$existing" && "$existing" -gt 0 ]]; then
    if [[ "${RESET_ADMIN_PASSWORD:-0}" == 1 ]]; then
      # --reset-admin-password：显式要求重设 → 直接走 admin reset-password 并把新密码
      # 打印一次。以前这条路径会落到 `init`，输出还写着"本次新建"，对已有账户是误导。
      info "已有管理员账户（$ADMIN_USER）：按 --reset-admin-password 重设密码"
      reset_admin_password && return 0
      warn "重设没有完成 —— 继续沿用原密码"
      ADMIN_PASSWORD_KEPT=1
      print_admin_state_kept
      return 0
    fi
    # ★ 核心修复：这里原来只 say 一句"保留原密码不变"，用户装完仍然不知道密码是哪个。
    if [[ "${INTERACTIVE:-0}" == 1 && "${ASSUME_YES:-0}" != 1 ]]; then
      say ""
      info "检测到已有管理员账户（$ADMIN_USER）：数据库里已有密码，安装不会改动它。"
      if confirm_yn "是否现在重设一个新密码？"; then
        reset_admin_password && return 0
        warn "重设没有完成 —— 继续沿用原密码"
      fi
    else
      # 非交互（--yes / 无 TTY）：不问，但**必须**把密码状态讲清楚
      info "检测到已有管理员账户（$ADMIN_USER）：非交互安装，不改动密码。"
    fi
    ADMIN_PASSWORD_KEPT=1
    print_admin_state_kept
    return 0
  fi
  read_admin_pass
  if [[ -z "$ADMIN_PASS" ]]; then
    ADMIN_PASS="$(gen_password)"
    created=1
    GENERATED_PASS="$ADMIN_PASS"
  fi
  info "初始化管理员账户"
  if ! ( cd "$ROOT" && PCC_ENV_FILE="$ENVFILE" python3 server/main.py init \
          --admin-user "$ADMIN_USER" --admin-pass "$ADMIN_PASS" --must-change ); then
    warn "管理员初始化失败（可能已存在）。可用 proxyctl admin reset-password 重置。"
    ADMIN_PASSWORD_KEPT=1
    print_admin_state_kept
    return 0
  fi
  # 全新初始化（含 --purge 之后的重装）：密码只在这里出现一次，必须打印 + 落盘
  local shown; shown="$(entry_host_for "$BIND" "${BIND_SCOPE:-$(bind_scope_of "$BIND")}")"
  [[ -n "$shown" ]] || shown="<你的公网IP或域名>"
  local proto="http"
  [[ "$WANT_TLS" != "off" && -n "$TLS_CERT" ]] && proto="https"
  if [[ "$created" == 1 ]]; then
    umask 077
    cat > "$ETC/initial-admin" <<EOF
username=$ADMIN_USER
password=$ADMIN_PASS
created_at=$(date -u +%FT%TZ)
must_change=1
url=$proto://${shown}:${PORT}${BASE_PATH}
EOF
    chmod 600 "$ETC/initial-admin"
    chown root:root "$ETC/initial-admin" 2>/dev/null || true
    say ""
    say "  ${C_BOLD}管理员账户${C_RESET}   : ${ADMIN_USER}（本次新建）"
    say_secret "  初始密码     : ${C_WARN}${ADMIN_PASS}${C_RESET}   ${C_DIM}(首次登录强制修改)${C_RESET}"
    say "  凭据文件     : ${ETC}/initial-admin（0600，仅 root 可读）"
    say "  再次查看     : ${C_ACC}sudo proxyctl admin show-initial${C_RESET}"
    say "  ${C_DIM}首次登录会被强制要求改密码；改完这个文件自动销毁。${C_RESET}"
  else
    # 密码由用户自己给（--admin-pass / --admin-pass-stdin）：不落盘，但必须说清用哪个
    say ""
    say "  ${C_BOLD}管理员账户${C_RESET}   : ${ADMIN_USER}（本次新建，密码由你指定）"
    say "  密码         : 就是你在安装时给出的那一个（安装器不打印、不落盘）"
    say "  如忘记密码   : ${C_ACC}sudo proxyctl admin reset-password${C_RESET}（会立即吊销所有会话）"
  fi
  # 服务端重启让 must_change 生效（init 已直接写库，其实立即生效）
  systemctl restart "$UNIT" >/dev/null 2>&1 || true
  sleep 1
}

print_summary() {
  local proto="http"
  [[ "$WANT_TLS" != "off" && -n "$TLS_CERT" ]] && proto="https"
  local scope="${BIND_SCOPE:-}"
  [[ -z "$scope" ]] && scope="$(bind_scope_of "$BIND")"
  say ""
  say "──────────────────────────────────────────────"
  say "${C_BOLD}$ROLE_LABEL 已就绪${C_RESET}"
  # 「访问入口」与「监听地址」分开打印，与菜单/proxyctl status 用同一段实现
  print_entry_block "$proto" "$BIND" "$PORT" "$BASE_PATH" "$scope"
  say "  管理员   : ${C_BOLD}$ADMIN_USER${C_RESET}"
  # 密码状态必须显式写出来（用户反馈：重装后不知道密码是哪个）
  if [[ -n "${GENERATED_PASS:-}" ]]; then
    say_secret "  初始密码 : ${C_WARN}$GENERATED_PASS${C_RESET}   ${C_DIM}(首次登录强制修改)${C_RESET}"
    say "  再次查看 : ${C_ACC}sudo proxyctl admin show-initial${C_RESET}   ${C_DIM}(改密后该文件销毁)${C_RESET}"
  elif [[ "${ADMIN_PASSWORD_RESET:-0}" == 1 ]]; then
    say "  密码状态 : ${C_OK}已按你的选择重设新密码${C_RESET}   ${C_DIM}(上面打印的新密码；所有会话已吊销)${C_RESET}"
  elif [[ "${ADMIN_PASSWORD_KEPT:-0}" == 1 ]]; then
    say "  密码状态 : ${C_WARN}沿用原密码（本次安装未改动）${C_RESET}"
    say "  重置密码 : ${C_ACC}sudo proxyctl admin reset-password${C_RESET}   ${C_DIM}(会立即吊销所有会话)${C_RESET}"
  fi
  # 终端任何时候都能查「最近一次设置的密码」（root-only 副本，Web 永不返回）
  say "  终端查密码 : ${C_ACC}sudo proxyctl admin password show${C_RESET}   ${C_DIM}(仅 root，Web 永不显示)${C_RESET}"
  say "  数据目录 : $DATA"
  say "  服务单元 : $UNIT"
  say "  环境文件 : $ENVFILE"
  case "$scope" in
    loopback)
      say "${C_WARN}  仅本机可访问。远程访问请用 Nginx 反代或 SSH 隧道：${C_RESET}"
      say "    ssh -N -L $PORT:127.0.0.1:$PORT root@<本机>"
      say "    反代示例：docs/03-operations.md 1.5「反向代理」"
      ;;
    lan)
      say "${C_WARN}  局域网内其它设备可直接访问上面的 Web 入口。${C_RESET}"
      say "    请只在可信网络里这么做；跨网访问仍建议 Nginx 反代 + TLS。"
      say "    改为仅本机：编辑 $ENVFILE 的 PCC_BIND=127.0.0.1 后重启 $UNIT。"
      ;;
    public)
      printf '%s' "$C_ERR"
      say "  ⚠  公网可达警告：${BIND}:${PORT} 对整个互联网开放。"
      say "     - 必须配置 TLS（或反代到 443 终止 TLS），否则密码/会话明文传输；"
      say "     - 必须使用强密码，并尽快修改初始密码；"
      say "     - 面板会被扫描器探测，请关注登录失败日志。"
      printf '%s' "$C_RESET"
      say "     安全章节：docs/03-operations.md 1.4「访问控制」、docs/02-architecture.md 7「安全模型」"
      ;;
  esac
  say "──────────────────────────────────────────────"
}

write_tag() {
  [[ -n "$DEPLOY_TAG" ]] || return 0
  printf '%s %s %s\n' "$1" "$(date -u +%FT%TZ)" "$DEPLOY_TAG" >> "$ETC/DEPLOY-TAGS"
}

# ---------------------------------------------------------------- 内核可写目录
# ProtectSystem=full 下 ReadWritePaths 里的路径**必须已存在**，否则带 `-` 前缀的
# 条目会被 systemd 忽略（启动时不挂载可写子挂载），之后再 mkdir 就是 EROFS：
# 真机实测 hysteria2 官方安装器报
#   Install /etc/hysteria/config.yaml ... cannot create ... Read-only file system
# 所以安装/更新 unit 之前先把内核要用的目录建好（幂等）。
ensure_kernel_write_dirs() {
  install -d -m 0755 /etc/hysteria /etc/mihomo /etc/sing-box 2>/dev/null || true
  # Argo（cloudflared 隧道）：/etc/argo 放 argo.conf + token.env(0600)，
  # /var/lib/argo 放 state/日志/订阅快照。R1 真机（2026-12-10）实测：这两个目录
  # 不在 ReadWritePaths 里 → 面板点安装时 argo 的 install.sh 在 `mkdir /etc/argo`
  # 直接 EROFS（install.sh 自己建目录时已经太晚：unit 的沙箱在建之前就定了）。
  # 目录必须**先存在**（带 `-` 前缀的 ReadWritePaths 条目要求路径存在，否则
  # unit 起不来：status=226/NAMESPACE）；权限按 argo 自己的口径 0750。
  install -d -m 0750 /etc/argo /var/lib/argo 2>/dev/null || true
  # hysteria 官方安装器会 `useradd -r -d /var/lib/hysteria -m hysteria`。
  # useradd 要锁 /etc/passwd、写 /etc/shadow：在 ProtectSystem=full 的沙箱里是
  # EROFS（真机实测 "useradd: cannot lock /etc/passwd"）。这里在**沙箱外**先按
  # 官方同样的参数建好（已存在就跳过），既不放开 /etc/passwd，也让一键安装能过。
  if ! id -u hysteria >/dev/null 2>&1; then
    useradd -r -d /var/lib/hysteria -m hysteria 2>/dev/null || true
  fi
}

# ---------------------------------------------------------------- update
# 渲染并写入 systemd 单元。
# ★ 安装和**更新**都必须调用它：否则加固项（如 ReadWritePaths）永远进不到已有安装。
render_unit() {
  role_paths
  install -m 0644 /dev/stdin "/etc/systemd/system/$UNIT" <<EOF
[Unit]
Description=Proxy Control Center ${ROLE_LABEL}
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $ROOT/server/main.py serve
EnvironmentFile=-$ENVFILE
Environment=PYTHONUNBUFFERED=1
Environment=PCC_ENV_FILE=$ENVFILE
Restart=on-failure
RestartSec=3
LimitNOFILE=65536
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
# 整机出口要写 systemd/pam 的全局代理环境。不加这条，
# ProtectSystem=full 会让 /etc 只读，写入报 EROFS（实测踩过）。
# 内核写操作（HY2 建节点会往 /etc/hysteria 复制证书、写节点 yaml）必须可写，
# 否则子进程继承 ProtectSystem=full 的只读 /etc，cp 直接 EROFS（实测：
# 内核报"证书复制失败: /home/web/certs/…"，真实原因是 /etc 只读）。
# 内核安装器要写的路径（全部是 root 级、却**不在** $DATA/$ETC 里）：
#   /usr/local/bin        xray / hysteria 官方安装器落地二进制
#   /usr/local/etc        xray 官方安装器的配置目录
#   /etc/systemd/system   四个内核都要写自己的 service 单元
#   /etc/mihomo /etc/sing-box /etc/hysteria  内核默认安装目录
#   /etc/argo /var/lib/argo  Argo 的配置与状态目录（安装器要 mkdir + 写 conf/token）
#   /opt                  xray 客户端(/opt/xray-browser-dialer)、sb 客户端(/opt/sb-client)
#                         以及 argo 的安装根 /opt/argo
# 不加这些，ProtectSystem=full 会让"一键安装"在最后一步报
# "Read-only file system"（真机实测：xray/mihomo/hysteria2 三个内核全挂在这）。
ReadWritePaths=$DATA $ETC -/usr/local/bin -/usr/local/etc -/etc/systemd/system -/etc/mihomo -/etc/sing-box -/etc/hysteria -/etc/argo -/var/lib/argo -/opt -/etc/environment.d -/etc/profile.d
RuntimeDirectory=pcc-$ROLE
RuntimeDirectoryMode=0700
StateDirectory=pcc-$ROLE
# 数据目录默认按 0755 建（systemd 的默认值），而 pcc.db 里有会话哈希与全量拓扑，
# 同机非 root 用户不该可读。真正管得住的是 StateDirectoryMode：手工 chmod 会在
# 下次启动被 systemd 盖回去（实测：stop → chmod 700 → start，又变回 0755）。
StateDirectoryMode=0700

[Install]
WantedBy=multi-user.target
EOF
}

update_role() {
  need_root; role_paths
  [[ -f "/etc/systemd/system/$UNIT" ]] || die "$ROLE_LABEL 未安装（找不到 $UNIT）"
  install_log_begin update        # ★ 更新也有一份日志（source=update）
  op_title "更新" "$ROLE"
  # 更新不改监听/端口，但日志里必须能回答"这台机器现在是什么状态"
  BIND="$(env_val "$ENVFILE" PCC_BIND)"
  PORT="$(env_val "$ENVFILE" PCC_PORT)"
  BIND_SCOPE="$(env_val "$ENVFILE" PCC_BIND_SCOPE)"
  [[ -n "$BIND_SCOPE" ]] || BIND_SCOPE="$(bind_scope_of "$BIND")"
  TLS_CERT="$(env_val "$ENVFILE" PCC_TLS_CERT)"
  WANT_TLS="off"; [[ -n "$TLS_CERT" ]] && WANT_TLS="existing"
  install_log_phase_begin "source"
  resolve_src
  install_log_phase_end "source"
  step "更新 $ROLE_LABEL"
  install_log_phase_begin "backup_config"
  local bdir="/root/pcc-update-backup-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bdir"
  cp -a "$ETC/." "$bdir/etc" 2>/dev/null || true
  [[ -f "$DATA/pcc.db" ]] && cp -a "$DATA/pcc.db" "$bdir/pcc.db" 2>/dev/null || true
  tighten_data_perms
  install_log_phase_end "backup_config"

  install_log_phase_begin "copy_files"
  rm -rf "$ROOT/server"
  cp -a "$SRC_DIR/server" "$ROOT/server"
  # ★ 必须先删再拷：cp -a src dst 在 dst 存在时会变成 dst/src，
  #   导致 manifest 更新永远不生效（实测：协议清单一直停在旧版本）。
  rm -rf "$ROOT/manifests"
  cp -a "$SRC_DIR/manifests" "$ROOT/manifests" 2>/dev/null || true
  mkdir -p "$ROOT/scripts"
  install -m 0755 "$SRC_DIR/scripts/landing_tls_backfill.py" \
    "$ROOT/scripts/landing_tls_backfill.py" 2>/dev/null || true
  # 前端产物单独处理：保留上一版 assets（升级后旧缓存仍能加载，见 install_web_dist）
  if [[ "$NO_WEB" == 1 ]]; then
    info "已按 --no-web 跳过 Web UI 静态产物（headless：API 与 /sub 订阅端点仍由 pcc-server 提供）"
    [[ -n "$ROOT" ]] && rm -rf "$ROOT/web/dist" 2>/dev/null || true
  else
    install_web_dist "$SRC_DIR/web/dist" "$ROOT"
  fi
  install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl 2>/dev/null || true
  install -m 0755 "$SRC_DIR/pcc" /usr/local/bin/pcc 2>/dev/null || true
  # 把安装器自己也放到安装根：`proxyctl status|diag` 会调 `install.sh --mode ...`，
  # 必须用**本机这一份**，不能去 GitHub 拉 main（离线/版本不一致都会出事）。
  install -m 0755 "$SRC_DIR/install.sh" "$ROOT/install.sh" 2>/dev/null || true
  install_vendor
  find "$ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  install_log_phase_end "copy_files"

  install_log_phase_begin "build_info"
  # commit 也写进 BUILD_INFO：安装/操作日志里"这次更到哪个提交"才对得上。
  # 源码目录不是 git 仓库（--src 指向打包目录）时保留旧 commit，别把已知信息抹成空；
  # 旧 commit 也空（历史遗留的空 BUILD_INFO）时写 unknown，绝不写空字符串。
  local ucommit="" prev_commit=""
  prev_commit="$(env_val "$ROOT/BUILD_INFO" commit)"
  ucommit="${SRC_COMMIT:-${PCC_SRC_COMMIT:-}}"
  [[ -n "$ucommit" ]] || ucommit="$prev_commit"
  [[ -n "$ucommit" ]] || ucommit="unknown"
  printf 'version=%s\nrole=%s\ncommit=%s\npin=%s\nupdated_at=%s\n' \
    "$PCC_VERSION" "$ROLE" "$ucommit" "${PCC_PIN_REF:-local}" "$(date -u +%FT%TZ)" > "$ROOT/BUILD_INFO"
  install_log_phase_end "build_info"
  install_log_context          # 角色/版本/commit/监听/入口/目录

  # 重新渲染单元：让加固项/环境变量的变更也能到达已安装的实例
  cp -a "/etc/systemd/system/$UNIT" "$bdir/unit.before" 2>/dev/null || true
  install_log_phase_begin "render_unit"
  ensure_kernel_write_dirs
  render_unit
  systemctl daemon-reload
  install_log_phase_end "render_unit"

  install_log_phase_begin "start_service"
  systemctl restart "$UNIT"
  sleep 1.5
  if ! systemctl is-active --quiet "$UNIT"; then
    journalctl -u "$UNIT" -n 30 --no-pager || true
    die "更新后启动失败。备份在 $bdir"
  fi
  ok "已更新并重启 $UNIT（备份：$bdir）"
  install_log_phase_end "start_service"

  # 四内核 kctl.sh 下发（PCC 服务已在跑，这一步失败也不影响它 —— 只 warn）
  step "内核 CLI 适配层（kctl.sh）"
  install_log_phase_begin "kctl_distribute"
  kctl_distribute "$ROLE"
  install_log_phase_end "kctl_distribute"

  install_log_finalize 0
}

# ---------------------------------------------------------------- uninstall
uninstall_role() {
  need_root; role_paths
  [[ -f "/etc/systemd/system/$UNIT" ]] || { warn "$UNIT 不存在"; return 0; }
  op_title "卸载" "$ROLE"
  if [[ "$PURGE" != 1 ]]; then
    say "将停止并移除 $UNIT，但保留数据库与配置（$DATA / $ETC）。"
  else
    say "${C_ERR}--purge：将删除 $ROOT、$DATA、$ETC 与 $UNIT。${C_RESET}"
  fi
  confirm "确认卸载 $ROLE_LABEL？" || { info "已取消"; return 0; }

  local bdir="/root/pcc-uninstall-backup-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bdir"
  cp -a "$ETC/." "$bdir/etc" 2>/dev/null || true
  [[ -f "$DATA/pcc.db" ]] && cp -a "$DATA/pcc.db" "$bdir/pcc.db" 2>/dev/null || true
  info "已备份到 $bdir"

  systemctl stop "$UNIT" >/dev/null 2>&1 || true
  systemctl disable "$UNIT" >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/$UNIT"
  systemctl daemon-reload
  if [[ "$PURGE" == 1 ]]; then
    rm -rf "$ROOT" "$DATA" "$ETC"
    ok "已彻底删除（备份仍在 $bdir）"
  else
    ok "已移除服务，数据保留：$DATA / $ETC"
  fi

  if [[ "$WITH_KERNELS" == 1 ]]; then
    remove_kernels
  fi
}

# ---------------------------------------------------------------- 内核清理（可选）
# 只清理**本项目清单里登记的**内核单元与目录，逐条列出并要求输入确认词。
# 不做通配匹配，避免误删用户自己的其它服务。
remove_kernels() {
  need_root
  local mdir="$SRC_DIR/manifests/projects"
  [[ -d "$mdir" ]] || mdir="$ROOT/manifests/projects"
  if [[ ! -d "$mdir" ]]; then
    warn "找不到 manifests，无法确定内核清单；已跳过内核清理"
    return 0
  fi

  local -a units=() paths=()
  while IFS=$'\t' read -r k svc idir cfgdir; do
    [[ -z "$svc" ]] && continue
    units+=("$svc")
    [[ -n "$idir" ]] && paths+=("$idir")
    [[ -n "$cfgdir" && "$cfgdir" != "$idir" ]] && paths+=("$cfgdir")
  done < <(python3 - "$mdir" "$ROLE" <<'PYEOF'
import json, glob, sys, os
mdir, role = sys.argv[1], sys.argv[2]
for f in sorted(glob.glob(os.path.join(mdir, "*.json"))):
    try:
        d = json.load(open(f, encoding="utf-8"))
    except Exception:
        continue
    p = d.get("project") or {}
    r = (p.get("roles") or {}).get(role) or {}
    if not r.get("supported"):
        continue
    svc = (r.get("service_name") or "").strip()
    idir = (r.get("install_dir") or "").strip()
    cfg = (r.get("config_path") or "").strip()
    if svc or idir:
        print("\t".join([p.get("id", ""), svc, idir, cfg]))
PYEOF
)

  if [[ ${#units[@]} -eq 0 ]]; then
    info "该角色没有登记需要清理的内核"
    return 0
  fi

  say ""
  say "${C_ERR}以下内核服务与目录将被停止并删除：${C_RESET}"
  local u
  for u in "${units[@]}"; do
    if systemctl list-unit-files "$u" >/dev/null 2>&1 && [[ -n "$(systemctl list-unit-files "$u" 2>/dev/null | head -1)" ]]; then
      say "  单元  $u  ($(systemctl is-active "$u" 2>/dev/null | head -1))"
    else
      say "  单元  $u  ${DIM}(未安装)${C_RESET}"
    fi
  done
  # 去重：配置文件如果已经在某个安装目录里，就不再单列（删除父目录时一并删掉）
  local -a show=()
  local pd q in_parent
  for pd in "${paths[@]}"; do
    in_parent=0
    for q in "${paths[@]}"; do
      [[ "$pd" == "$q" ]] && continue
      case "$pd" in "$q"/*) in_parent=1 ;; esac
    done
    [[ $in_parent -eq 0 ]] && show+=("$pd")
  done
  for pd in "${show[@]}"; do
    [[ -e "$pd" ]] && say "  目录  $pd  ($(du -sh "$pd" 2>/dev/null | cut -f1))" || say "  目录  $pd ${DIM}(不存在)${C_RESET}"
  done
  say ""
  if [[ "${PCC_KERNEL_RM_DRYRUN:-0}" == "1" ]]; then
    info "PCC_KERNEL_RM_DRYRUN=1：只列出，不删除"
    return 0
  fi
  warn "这会删除这些内核的配置与节点（包含你手工建的内容）。"
  # 只要 Y/N（原来是手打 DELETE-KERNELS —— 用户明确反对让人输长字符串）
  confirm_yn "确认删除上面列出的内核？" \
    || { info "已取消内核清理（PCC 本身已卸载）"; return 0; }

  local kb="/root/pcc-kernel-backup-$(date +%Y%m%d-%H%M%S).tar.gz"
  local -a exist=()
  for pd in "${paths[@]}"; do [[ -e "$pd" ]] && exist+=("$pd"); done
  if [[ ${#exist[@]} -gt 0 ]]; then
    tar czf "$kb" "${exist[@]}" 2>/dev/null && info "已备份到 $kb"
  fi

  for u in "${units[@]}"; do
    systemctl stop "$u" >/dev/null 2>&1 || true
    systemctl disable "$u" >/dev/null 2>&1 || true
    local f="/etc/systemd/system/$u"
    [[ -f "$f" ]] && rm -f "$f"
    # 模板单元（如 hysteria-server@.service）与其实例
    # 模板单元：hysteria-server.service -> hysteria-server@.service，
    # 并把它的实例（hysteria-server@xxx.service）一并停用删除
    local base="${u%.service}"
    local tpl="${base}@.service"
    if [[ -f "/etc/systemd/system/$tpl" ]]; then
      while read -r inst; do
        [[ -z "$inst" ]] && continue
        systemctl stop "$inst" >/dev/null 2>&1 || true
        systemctl disable "$inst" >/dev/null 2>&1 || true
        say "  已停止并移除实例 $inst"
      done < <(systemctl list-units --all --plain --no-legend "${base}@*" 2>/dev/null | awk '{print $1}')
      systemctl disable "$tpl" >/dev/null 2>&1 || true
      rm -f "/etc/systemd/system/$tpl"
      say "  已移除模板 $tpl"
    fi
    say "  已停止并移除 $u"
  done
  systemctl daemon-reload
  for pd in "${paths[@]}"; do
    [[ -e "$pd" ]] && rm -rf "$pd" && say "  已删除 $pd"
  done
  ok "内核清理完成（备份：${kb}）"
}

cleanup_legacy_agent() {
  need_root
  step "清理旧架构遗留 Agent"
  local found=0
  if [[ -f "/etc/systemd/system/$AGT_UNIT" ]]; then
    systemctl stop "$AGT_UNIT" >/dev/null 2>&1 || true
    systemctl disable "$AGT_UNIT" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$AGT_UNIT"; found=1
  fi
  for d in "$AGT_ROOT" /etc/proxy-control-center-agent; do
    if [[ -d "$d" ]]; then
      [[ "$PURGE" == 1 ]] && rm -rf "$d" || info "保留 $d（--purge 才删除）"
      found=1
    fi
  done
  systemctl daemon-reload
  [[ "$found" == 1 ]] && ok "已处理遗留项" || ok "没有发现遗留 Agent"
}

# ---------------------------------------------------------------- status/diag
status_all() {
  say "${C_BOLD}Proxy Control Center 状态${C_RESET}"
  local any=0
  for r in server client; do
    ROLE="$r"; role_paths
    if [[ -f "/etc/systemd/system/$UNIT" ]]; then
      any=1
      local st port bind role_v scope
      st="$(systemctl is-active "$UNIT" 2>/dev/null || true)"
      [[ -z "$st" ]] && st="unknown"
      port="$(sed -n 's/^PCC_PORT=//p' "$ENVFILE" 2>/dev/null)"
      bind="$(sed -n 's/^PCC_BIND=//p' "$ENVFILE" 2>/dev/null)"
      role_v="$(sed -n 's/^PCC_ROLE=//p' "$ENVFILE" 2>/dev/null)"
      scope="$(sed -n 's/^PCC_BIND_SCOPE=//p' "$ENVFILE" 2>/dev/null)"
      [[ -z "$scope" ]] && scope="$(bind_scope_of "$bind")"
      say ""
      say "  ${C_BOLD}$r${C_RESET}  unit=$UNIT  state=$st  role=${role_v:-?}"
      # 与安装完成摘要 / 菜单「进入我的面板」同一段实现：入口 ≠ 监听地址
      print_entry_block "$(panel_scheme_of "$ENVFILE")" "$bind" "${port:-?}" \
                        "$(sed -n 's/^PCC_BASE_PATH=//p' "$ENVFILE" 2>/dev/null)" "$scope" "    "
      say "    data=$DATA  etc=$ETC"
      if [[ -f "$ETC/initial-admin" ]]; then
        say "    ${C_WARN}初始密码尚未修改${C_RESET}（现在该用的密码：${C_ACC}proxyctl admin show-initial${C_RESET}）"
      else
        say "    ${C_DIM}初始密码已被修改（initial-admin 已销毁）—— 用你最后一次设置的密码；忘了就 reset-password${C_RESET}"
      fi
    fi
  done
  [[ "$any" == 0 ]] && warn "本机没有安装任何角色"
}

diag_all() {
  say "${C_BOLD}系统诊断${C_RESET}"
  say "  host: $(hostname)  os: $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")"
  say "  cpu: $(nproc) core(s)  mem: $(free -m | awk '/^Mem:/{print $2}')MB"
  say "  python: $(python3 --version 2>&1)"
  local r
  for r in server client; do
    ROLE="$r"; role_paths
    [[ -f "$ENVFILE" ]] || continue
    say ""
    say "  --- $r ---"
    say "  env: $ENVFILE"
    sed -E 's/^(PCC_TLS_KEY)=.*/\1=***/' "$ENVFILE" | sed 's/^/    /'
    [[ -f "$ROOT/BUILD_INFO" ]] && sed 's/^/    /' "$ROOT/BUILD_INFO"
    # 四核 kctl 分发状态（只读）：装完 kctl 想确认到底落没落地，看这一段
    if [[ -f "$ROOT/server/pcc/kctldist.py" ]]; then
      python3 "$ROOT/server/pcc/kctldist.py" status \
        --manifests "$ROOT/manifests" --vendor "$ROOT/vendor/kctl" 2>/dev/null | sed 's/^/    /' || true
    fi
    ( cd "$ROOT" && PCC_ENV_FILE="$ENVFILE" python3 server/main.py diag 2>&1 | sed 's/^/    /' ) || true
  done
}

# ---------------------------------------------------------------- menu（按本机状态动态生成）
# 状态先行：装过 → 第一项就是"进入我的面板"；没装 → 第一项才是安装。
# 所有选择都是数字（1/2/…，0 = 退出/返回）；只有端口、密码、路径这类**必须填
# 具体值**的场景才手输。
# 角色不再问：用检测值，标题行写明"正在操作：<角色>"。
read_choice() { # $1=最大编号；结果写入 CHOICE；无效输入最多重问 3 次
  local max="$1" tries=0 ans
  CHOICE=""
  while (( tries < 3 )); do
    tries=$((tries + 1))
    printf '  请选择 [0-%s]: ' "$max"
    read -r ans || return 1
    if [[ "$ans" =~ ^[0-9]+$ ]] && (( ans <= max )); then CHOICE="$ans"; return 0; fi
    warn "无效选择：${ans:-空} —— 请输入 0-$max 之间的数字"
  done
  return 1
}

pause_return() {
  say ""
  printf '  按回车返回菜单…'
  read -r _ 2>/dev/null || return 1
}

proxyctl_bin() {
  if have proxyctl; then printf 'proxyctl'; return 0; fi
  local here; here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
  [[ -f "$here/proxyctl" ]] && { printf '%s' "$here/proxyctl"; return 0; }
  printf ''
}

run_ctl() { # 优先已安装的 proxyctl（与菜单保持同一套实现），没有就用仓库里那一份
  local b; b="$(proxyctl_bin)"
  if [[ -z "$b" ]]; then
    warn "找不到 proxyctl（用 Web 面板或重装 PCC 后再试）"
    return 1
  fi
  if [[ "$b" == "proxyctl" ]]; then proxyctl "$@"; else bash "$b" "$@"; fi
}

render_menu_absent() {
  local stale=""
  if [[ -n "$DETECT_EVIDENCE" ]]; then
    stale="（检测到残留配置：$(role_label_of "$DETECT_ROLE")，服务未安装）"
  fi
  say ""
  say "  ${C_BOLD}本机状态：未安装 PCC${C_RESET}${C_DIM}${stale}${C_RESET}"
  say "   ${C_ACC}[1]${C_RESET} 安装服务端（Server）—— 管理端"
  say "   ${C_ACC}[2]${C_RESET} 安装客户端（Client）—— 被管理端"
  say "   ${C_ACC}[3]${C_RESET} 系统诊断"
  say "   ${C_ACC}[4]${C_RESET} 系统状态"
  say ""
  say "   ${C_ACC}[0]${C_RESET} 退出"
}

render_menu_installed() {
  local role="${1:-$DETECT_ROLE}" envf k
  envf="$(pcc_env_path "$role")"
  k="$(kernel_count "$role")"
  say ""
  say "  ${C_BOLD}本机状态：$(role_label_of "$role")· v$(role_version "$role") · $(panel_url "$envf") · $(unit_state_label "$role") · 内核 $k 个${C_RESET}"
  say "   ${C_ACC}[1]${C_RESET} 进入我的面板"
  say "   ${C_ACC}[2]${C_RESET} 更新 PCC"
  if (( k > 0 )); then
    say "   ${C_ACC}[3]${C_RESET} 管理内核（$k 个已装）"
  else
    say "   ${C_ACC}[3]${C_RESET} 管理内核（0 个已装 —— 去 Web 部署）"
  fi
  say "   ${C_ACC}[4]${C_RESET} 账户与密码"
  say "   ${C_ACC}[5]${C_RESET} Web 端口管理"
  say "   ${C_ACC}[6]${C_RESET} 运行日志"
  say "   ${C_ACC}[7]${C_RESET} 系统诊断"
  say "   ${C_ACC}[8]${C_RESET} 卸载"
  say "   ${C_ACC}[9]${C_RESET} 角色设置（$(role_override_label)）"
  say ""
  say "   ${C_ACC}[0]${C_RESET} 退出"
}

render_menu_conflict() {
  say ""
  say "  ${C_BOLD}本机状态：检测到角色冲突${C_RESET}"
  say "  ${C_DIM}多个来源给出的角色不一致 —— 不猜，请你选一次${C_RESET}"
  say "  证据："
  pcc_print_evidence
  say ""
  say "   ${C_ACC}[1]${C_RESET} 按服务端（Server）继续"
  say "   ${C_ACC}[2]${C_RESET} 按客户端（Client）继续"
  say ""
  say "   ${C_ACC}[0]${C_RESET} 退出（先手工清理掉多余的来源）"
}

# ---- 子流程：全部直接用检测到的角色，不再追问角色
menu_update() { # $1=role
  local role="${1:-$DETECT_ROLE}"
  ROLE="$role"; role_paths
  update_role
}

menu_diag() {
  local role="${1:-}"
  if [[ -n "$role" ]]; then ROLE="$role"; role_paths; op_title "系统诊断" "$role"; fi
  diag_all
}

menu_logs() {
  local role="${1:-$DETECT_ROLE}" n=150
  ROLE="$role"; role_paths
  op_title "运行日志" "$role"
  run_ctl logs "$n" || journalctl -u "$UNIT" -n "$n" --no-pager 2>/dev/null || warn "读不到 $UNIT 日志"
}

menu_admin() {
  local role="${1:-$DETECT_ROLE}"
  ROLE="$role"; role_paths
  while true; do
    say ""
    op_title "账户与密码" "$role"
    say "   ${C_ACC}[1]${C_RESET} 账户状态（是否需要改密）"
    say "   ${C_ACC}[2]${C_RESET} 查看用户名与密码（仅终端可见）"
    say "   ${C_ACC}[3]${C_RESET} 重置密码（撤销全部会话）"
    say "   ${C_ACC}[4]${C_RESET} 撤销全部会话"
    say "   ${C_ACC}[5]${C_RESET} 关闭并删除已保存的密码"
    say ""
    say "   ${C_ACC}[0]${C_RESET} 返回"
    read_choice 5 || return 0
    case "$CHOICE" in
      1) run_ctl admin status ;;
      2) run_ctl admin password show; pause_return || return 0 ;;
      3) run_ctl admin reset-password --source terminal; pause_return || return 0 ;;
      4) run_ctl admin kick-all ;;
      5) run_ctl admin password forget; pause_return || return 0 ;;
      0) return 0 ;;
    esac
  done
}

menu_port() {
  local role="${1:-$DETECT_ROLE}" np start
  ROLE="$role"; role_paths
  while true; do
    say ""
    op_title "Web 端口管理" "$role"
    say "   ${C_ACC}[1]${C_RESET} 查看当前端口与入口地址"
    say "   ${C_ACC}[2]${C_RESET} 修改端口（手输新端口）"
    say "   ${C_ACC}[3]${C_RESET} 自动选一个可用端口"
    say ""
    say "   ${C_ACC}[0]${C_RESET} 返回"
    read_choice 3 || return 0
    case "$CHOICE" in
      1) run_ctl port show; pause_return || return 0 ;;
      2)
        printf '  请输入新端口（1-65535）: '
        read -r np || return 0
        if [[ ! "$np" =~ ^[0-9]+$ ]] || (( np < 1 || np > 65535 )); then
          warn "端口必须是 1-65535 的数字：${np:-空}"
          continue
        fi
        run_ctl port set "$np"; pause_return || return 0
        ;;
      3)
        start="$(env_val "$ENVFILE" PCC_PORT)"; start="${start:-8788}"
        run_ctl port pick "$start"; pause_return || return 0
        ;;
      0) return 0 ;;
    esac
  done
}

menu_kernels() {
  local role="${1:-$DETECT_ROLE}" root out k
  ROLE="$role"; role_paths
  while true; do
    root="$(manifests_root "$role")"
    out=""
    [[ -n "$root" ]] && out="$(kernel_scan "$root" "$role" 2>/dev/null || true)"
    k=0
    while IFS=$'\t' read -r _id _name _dir exists; do [[ "$exists" == 1 ]] && k=$((k + 1)); done <<< "$out"
    say ""
    op_title "管理内核" "$role"
    say "  已装内核：$k 个"
    if [[ -z "$out" ]]; then
      say "   ${C_DIM}（找不到 manifests/projects，无法列出内核登记表）${C_RESET}"
    else
      local id name dir exists mark
      while IFS=$'\t' read -r id name dir exists; do
        [[ -z "$id" ]] && continue
        if [[ "$exists" == 1 ]]; then mark="${C_OK}已装${C_RESET}"; else mark="${C_DIM}未装${C_RESET}"; fi
        say "   - ${C_BOLD}${name}${C_RESET}  $mark  ${C_DIM}${dir}${C_RESET}"
      done <<< "$out"
    fi
    if (( k == 0 )); then
      say "   ${C_WARN}本机还没有装内核。内核部署在 Web 面板里做：${C_RESET}"
      say "     $(panel_url "$ENVFILE")  →  内核管理 → 一键部署"
    else
      say "   管理入口：$(panel_url "$ENVFILE")  →  内核管理"
    fi
    say ""
    say "   ${C_ACC}[1]${C_RESET} 刷新内核清单"
    say "   ${C_ACC}[2]${C_RESET} kctl 适配层分发状态（只读）"
    say "   ${C_ACC}[3]${C_RESET} 打印 Web 入口与访问方式"
    say ""
    say "   ${C_ACC}[0]${C_RESET} 返回"
    read_choice 3 || return 0
    case "$CHOICE" in
      1) continue ;;
      2) run_ctl kctl status; pause_return || return 0 ;;
      3) panel_access_report "$role"; pause_return || return 0 ;;
      0) return 0 ;;
    esac
  done
}

menu_uninstall() {
  local role="${1:-$DETECT_ROLE}"
  ROLE="$role"; role_paths
  uninstall_role || true
  ROLE_OVERRIDE=""      # 卸完回到"未安装"分流
  return 0
}

menu_role_override() {
  while true; do
    say ""
    say "  ${C_BOLD}角色设置${C_RESET}"
    say "  当前：$(role_override_label)"
    say "  ${C_DIM}检测只读三类安装事实（systemd 单元 / BUILD_INFO / 环境文件），不写任何标记文件。${C_RESET}"
    say "   ${C_ACC}[1]${C_RESET} 手动指定为服务端（Server）"
    say "   ${C_ACC}[2]${C_RESET} 手动指定为客户端（Client）"
    say "   ${C_ACC}[3]${C_RESET} 恢复自动检测"
    say ""
    say "   ${C_ACC}[0]${C_RESET} 返回"
    read_choice 3 || return 0
    case "$CHOICE" in
      1) set_role_override server; return 0 ;;
      2) set_role_override client; return 0 ;;
      3) clear_role_override; return 0 ;;
      0) return 0 ;;
    esac
  done
}

menu_absent_action() { # $1=编号（1-4）
  case "$1" in
    1) ROLE=server; role_paths; install_role ;;
    2) ROLE=client; role_paths; install_role ;;
    3) menu_diag ;;
    4) status_all ;;
  esac
  pause_return || return 0
  return 0
}

# 返回码：0 = 退出整个菜单；1 = 回到外层重新检测/重绘（卸载、角色设置之后）
menu_installed_loop() {
  local role
  while true; do
    if [[ -n "$ROLE_OVERRIDE" ]]; then
      role="$ROLE_OVERRIDE"; DETECT_ROLE="$role"; DETECT_STATE=installed
    else
      role="$DETECT_ROLE"
    fi
    [[ -z "$role" ]] && return 1
    render_menu_installed "$role"
    read_choice 9 || return 0
    case "$CHOICE" in
      1) panel_access_report "$role"; pause_return || return 0 ;;
      2) menu_update "$role"; pause_return || return 0 ;;
      3) menu_kernels "$role" ;;
      4) menu_admin "$role" ;;
      5) menu_port "$role" ;;
      6) menu_logs "$role"; pause_return || return 0 ;;
      7) menu_diag "$role"; pause_return || return 0 ;;
      8) menu_uninstall "$role"; return 1 ;;
      9) menu_role_override; return 1 ;;
      0) return 0 ;;
    esac
  done
}

menu() {
  local rc=0
  while true; do
    banner
    if [[ -n "$ROLE_OVERRIDE" ]]; then
      DETECT_STATE=installed; DETECT_ROLE="$ROLE_OVERRIDE"
    else
      pcc_detect_role
    fi
    case "$DETECT_STATE" in
      conflict)
        render_menu_conflict
        read_choice 2 || return 0
        case "$CHOICE" in
          0) return 0 ;;
          1) set_role_override server ;;
          2) set_role_override client ;;
        esac
        menu_installed_loop; rc=$?
        (( rc == 0 )) && return 0
        ;;
      installed)
        menu_installed_loop; rc=$?
        (( rc == 0 )) && return 0
        ;;
      *)
        render_menu_absent
        read_choice 4 || return 0
        [[ "$CHOICE" == 0 ]] && return 0
        menu_absent_action "$CHOICE"
        ;;
    esac
  done
}

usage() {
  cat <<EOF
Proxy Control Center 安装管理器 v$PCC_VERSION（双角色）

用法:
  bash install.sh                      交互式菜单（按本机状态动态生成，推荐）
  bash install.sh --mode server        安装服务端（Server，管理端）
  bash install.sh --mode client        安装客户端（Client，被管理端）
  bash install.sh --mode update        更新**已安装的角色**（角色自动检测，不再询问）
  bash install.sh --mode update --role server
                                       显式指定角色（脚本/文档兼容用，可省略）
  bash install.sh --mode uninstall [--purge] [--with-kernels]
                        --purge         连 PCC 的数据/配置一起删
                        --with-kernels  同时停止并删除本项目清单里登记的内核
                                        （会逐条列出，然后只要一个 y/N 确认）
  bash install.sh --mode status | diag

  兼容保留（已从菜单移除）：--mode cleanup-agent
                        清理旧架构遗留的 pcc-agent.service 与目录；老版本装过
                        Agent 的机器仍可用这条命令清理，新装机器不需要它。

角色（默认自动检测，不需要再手选）:
  已安装角色从安装本身留下的事实推断，不新增元数据文件：
    1) systemd 单元  /etc/systemd/system/pcc-server.service | pcc-client.service
    2) 安装根        /opt/proxy-control-center{,-client}/BUILD_INFO 的 role=
    3) 环境文件      /etc/proxy-control-center{,-client}/{server,client}.env 的 PCC_ROLE=
  来源互相印证 → 直接用；来源之间**冲突** → 菜单里用数字选一次（1=服务端 2=客户端）。
  --role server|client   显式覆盖检测结果（脚本/自动化；缺省时用检测值）

网络（暴露面）:
  --bind ADDR            监听地址。交互式安装会明确询问；非交互安装默认 127.0.0.1。
                         0.0.0.0 / :: 与公网 IP 都属于对外暴露，必须同时给
                         --allow-public，否则安装器在写任何文件之前就拒绝。
  --allow-public         明确允许对外监听（公网）。请自行配置 TLS/反代与强密码。
  环境变量 PCC_BIND=ADDR 等价于 --bind，供非交互/自动化安装覆盖默认回环；
                         PCC_BIND=0.0.0.0（或公网 IP）却没有 --allow-public 时会被拒绝。
  环境变量 PCC_INTERACTIVE=0|1  强制交互/非交互判定（默认看 stdin 是否 TTY）
  --port PORT            首选端口（默认 server=8788 client=8789）
  --port-range A-B       端口自动避让的搜索范围
  --base-path /pcc       经 Nginx 反代到子路径时设置
  --public-url URL       对外访问地址（用于展示与订阅链接）

账户:
  --admin-user NAME      管理员用户名（默认 admin）
  --admin-pass PASS      指定密码（不推荐，会进 shell 历史）
  --admin-pass-stdin     从 stdin 读密码（推荐）

TLS（默认不生成任何证书）:
  --tls-existing --cert F --key F    复用已有证书
  --self-signed                      显式生成自签（仅内网自测）
  --tls-mode auto|off|require        auto=有证书就启用（默认）；require=无TLS/反代拒启动；off=禁用
  --tls-domain D                     校验证书 SAN 是否覆盖域名 D

其它:
  --no-interactive       强制非交互（不问访问方式，默认回环）
  --no-web               不安装 Web UI 静态产物（headless：API 与 /sub 订阅端点
                         仍由 pcc-server 提供；可用 pcc install --no-web 再安装）
  --purge                卸载时连数据一起删
  --force-role-switch    允许在同一台机器切换角色（默认禁止）
  --tag NAME             部署标记，便于测试后清理
  --src DIR              使用本地源码
  -y, --yes              跳过确认（非交互）
EOF
}

# ---------------------------------------------------------------- args
parse_args() {   # 用 "$@" 解析，便于 tests/ 单独调用
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --mode) MODE="$2"; shift 2 ;;
      --role)
        case "${2:-}" in
          server|client) ROLE="$2"; ROLE_OVERRIDE="$2"; ROLE_SOURCE="flag"; shift 2 ;;
          *) die "--role 只接受 server 或 client（收到: ${2:-空}）" ;;
        esac ;;
      --bind) BIND="$2"; BIND_SOURCE="flag"; shift 2 ;;
      --allow-public) ALLOW_PUBLIC=1; shift ;;
      --no-interactive|--non-interactive) INTERACTIVE=0; shift ;;
      --no-web) NO_WEB=1; shift ;;
      --port) PORT="$2"; shift 2 ;;
      --port-range) PORT_RANGE="$2"; shift 2 ;;
      --base-path) BASE_PATH="$2"; shift 2 ;;
      --public-url) PUBLIC_URL="$2"; shift 2 ;;
      --admin-user) ADMIN_USER="$2"; shift 2 ;;
      --admin-pass) ADMIN_PASS="$2"; shift 2 ;;
      --admin-pass-stdin) ADMIN_PASS_STDIN=1; shift ;;
      --reset-admin-password) RESET_ADMIN_PASSWORD=1; shift ;;
      --tls-existing) WANT_TLS="existing"; shift ;;
      --cert) TLS_CERT="$2"; shift 2 ;;
      --key) TLS_KEY="$2"; shift 2 ;;
      --tls-mode) TLS_MODE="$2"; shift 2 ;;
      --tls-domain) TLS_DOMAIN="$2"; shift 2 ;;
      --self-signed) WANT_TLS="self-signed"; shift ;;
      --no-tls|--tls-off) WANT_TLS="off"; shift ;;
      --tag) DEPLOY_TAG="$2"; shift 2 ;;
      --src) PCC_SRC="$2"; shift 2 ;;
      --purge) PURGE=1; shift ;;
      --with-kernels) WITH_KERNELS=1; shift ;;
      --kernels-only) WITH_KERNELS=1; PURGE=1; shift ;;   # = --purge --with-kernels
      --force-role-switch) FORCE_ROLE_SWITCH=1; shift ;;
      -y|--yes) ASSUME_YES=1; shift ;;
      -h|--help) usage; exit 0 ;;
      -V|--version) echo "install.sh $PCC_VERSION"; exit 0 ;;
      *) die "未知参数: $1（--help 查看用法）" ;;
    esac
  done
}

# 非交互入口。抽成函数是为了让 tests/ 能 source 后单测分发逻辑（不真的安装）。
# ★ 兼容：`--mode update --role server` 仍可用；--role 缺省时用**检测值**，
#   不再要求用户选角色（用户反馈："我已经安装了服务端，它应该知道"）。
dispatch_main() {
  case "$MODE" in
    "") menu ;;
    server) ROLE=server; ROLE_OVERRIDE=""; role_paths; install_role ;;
    client) ROLE=client; ROLE_OVERRIDE=""; role_paths; install_role ;;
    update|update-server|update-client)
      case "$MODE" in
        update-server) ROLE_OVERRIDE=server ;;
        update-client) ROLE_OVERRIDE=client ;;
      esac
      resolve_role "更新"
      update_role ;;
    uninstall|uninstall-server|uninstall-client)
      case "$MODE" in
        uninstall-server) ROLE_OVERRIDE=server ;;
        uninstall-client) ROLE_OVERRIDE=client ;;
      esac
      resolve_role "卸载"
      uninstall_role ;;
    # 兼容保留（菜单已移除）：老版本装过 Agent 的机器仍需要一条清理路径
    cleanup-agent) cleanup_legacy_agent ;;
    status) status_all ;;
    diag) diag_all ;;
    agent|both|ssh-host|pull|pull-client)
      die "旧架构模式 '$MODE' 已取消。请使用 --mode server 或 --mode client。" ;;
    *) die "未知模式: $MODE（--help 查看用法）" ;;
  esac
}


# 被 source 时只提供函数定义（tests/ 用来源码做脚本级断言），不执行主流程
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi

parse_args "$@"

# 规范化 --base-path
if [[ -n "$BASE_PATH" ]]; then
  [[ "$BASE_PATH" == /* ]] || BASE_PATH="/$BASE_PATH"
  BASE_PATH="${BASE_PATH%/}"
fi

# 安装/更新：**第一步**就开始写日志（比任何安装动作都早；失败也有）。
# 菜单模式（MODE 为空）不在这里开始：用户可能只是逛菜单，进 install_role/update_role 时再开。
INSTALL_LOG_ARGV="$(install_log_argv_masked "$@")"
case "$MODE" in
  server|client)                         install_log_begin install ;;
  update|update-server|update-client)    install_log_begin update ;;
esac

dispatch_main
