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

PCC_VERSION="0.2.0"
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
DEPLOY_TAG="${PCC_DEPLOY_TAG:-}"
NO_COLOR="${NO_COLOR:-}"
ASSUME_YES=0
PURGE=0
FORCE_ROLE_SWITCH=0
WITH_KERNELS=0
MODE=""
PCC_SRC="${PCC_SRC:-}"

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
die()  { printf '%s[错误]%s %s\n' "$C_ERR" "$C_RESET" "$*" >&2; exit 1; }
step() { printf '\n%s▸ %s%s\n' "$C_BOLD" "$*" "$C_RESET"; }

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

# 确认框也用数字：1=是，2=否（默认否）。旧脚本喂 "y" 仍然认，但不再宣传。
confirm() {
  [[ "$ASSUME_YES" == 1 ]] && return 0
  local prompt="${1:-继续？}" ans
  say "  $prompt"
  say "   ${C_ACC}[1]${C_RESET} 是    ${C_ACC}[2]${C_RESET} 否（默认）"
  printf '  请选择 [1/2]: '
  read -r ans || return 1
  case "$ans" in
    1|y|Y|yes) return 0 ;;
    *) return 1 ;;
  esac
}

# ---------------------------------------------------------------- 监听地址（暴露面）
# 设计原则：**绝不静默回环**。
#   - 交互式安装：必须明确选「仅本机 / 局域网 / 公网」，不选就用最安全的默认值；
#   - 非交互安装：默认回环，PCC_BIND 可覆盖；对外地址（0.0.0.0 / :: / 公网 IP）
#     必须由 --allow-public 显式放行，否则**拒绝安装**并说明；
#   - 公网选项：红色危险提示 + 输入 PUBLIC 二次确认。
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
  2) 用 --bind <本机内网IP> 只绑定某一块网卡（例如 --bind 192.0.2.10）。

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
      say "  确认要公网监听？请输入 PUBLIC 继续（其它任意输入 = 取消）："
      local ans=""
      read -r -p "  > " ans || ans=""
      if [[ "$ans" != "PUBLIC" ]]; then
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
  local bind="${1:-}" scope="${2:-}" ip
  if [[ -n "${PCC_ACCESS_HOST:-}" ]]; then printf '%s' "$PCC_ACCESS_HOST"; return 0; fi
  case "$bind" in
    127.*|"::1"|"[::1]"|localhost|"") 
      if [[ "$scope" == "lan" ]]; then
        ip="$(primary_lan_addr)"
        [[ -n "$ip" ]] && { printf '%s' "$ip"; return 0; }
      fi
      if [[ "$scope" == "public" ]]; then printf '<公网IP或域名>'
      else printf '<服务器IP或域名>'; fi
      ;;
    0.0.0.0|"::")
      if [[ "$scope" == "lan" ]]; then
        ip="$(primary_lan_addr)"
        [[ -n "$ip" ]] && { printf '%s' "$ip"; return 0; }
      fi
      printf '<公网IP或域名>'
      ;;
    *) printf '%s' "$bind" ;;
  esac
}

panel_scheme_of() { local c; c="$(env_val "$1" PCC_TLS_CERT)"; [[ -n "$c" ]] && printf https || printf http; }

panel_url() { # $1=envfile -> 入口 URL（通配绑定显示主机名，与安装时打印一致）
  local envf="$1" bind port base host
  bind="$(env_val "$envf" PCC_BIND)"; port="$(env_val "$envf" PCC_PORT)"; base="$(env_val "$envf" PCC_BASE_PATH)"
  case "$bind" in
    0.0.0.0|"::"|"") host="$(hostname -f 2>/dev/null || hostname)" ;;
    *) host="$bind" ;;
  esac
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
  say "  监听地址 : $bind:$port   ${C_DIM}$(bind_scope_label "$scope")${C_RESET}"
  case "$scope" in
    loopback)
      say "  本机地址 : ${C_ACC}$scheme://127.0.0.1:$port$base${C_RESET}"
      say "  远程访问 : 在你自己的电脑上开一条 SSH 隧道，然后浏览器打开上面的地址"
      say "    ${C_ACC}ssh -N -L $port:127.0.0.1:$port root@$host${C_RESET}"
      say "    ${C_DIM}把 $host 换成你 SSH 登录用的地址；隧道保持前台运行，Ctrl-C 结束${C_RESET}"
      ;;
    lan)
      say "  局域网地址 : ${C_ACC}$scheme://$host:$port$base${C_RESET}"
      say "    ${C_DIM}同一局域网内的手机/电脑直接打开；跨网访问请用 SSH 隧道或反代 + TLS${C_RESET}"
      ;;
    public)
      say "  公网地址 : ${C_ACC}$scheme://$host:$port$base${C_RESET}"
      printf '%s' "$C_WARN"
      say "    ⚠ 这是对外暴露的地址：请务必配置 TLS（或前置 Nginx/Caddy 反代终止 TLS"
      say "      到 127.0.0.1:$port），否则密码与会话 Cookie 在链路上明文传输。"
      printf '%s' "$C_RESET"
      ;;
    *)
      say "  入口 : $scheme://$host:$port$base"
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
  [[ -n "$PCC_SRC" ]] && { SRC_DIR="$PCC_SRC"; return 0; }
  local here; here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
  if [[ -f "$here/server/main.py" ]]; then SRC_DIR="$here"; return 0; fi
  local tmp; tmp="$(mktemp -d /tmp/pcc-src.XXXXXX)"
  info "从 GitHub 获取源码（$REPO_SLUG）"
  if have git; then
    git clone --depth 1 "https://github.com/${REPO_SLUG}.git" "$tmp/src" >/dev/null 2>&1 \
      || die "git clone 失败"
  else
    die "未找到本地源码，且系统没有 git。请用 --src DIR 指定源码目录。"
  fi
  SRC_DIR="$tmp/src"
  CLEANUP_SRC=1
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
  local shown="$BIND"
  [[ "$BIND" == "0.0.0.0" || "$BIND" == "::" ]] && shown="$(hostname -f 2>/dev/null || hostname)"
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
    echo "PCC_BEHIND_PROXY=$([[ "$BIND" == "127.0.0.1" || "$BIND" == "::1" ]] && echo 1 || echo 0)"
    echo "PCC_TRUST_PROXY_HEADER=$([[ "$BIND" == "127.0.0.1" || "$BIND" == "::1" ]] && echo 1 || echo 0)"
    echo "PCC_METRICS_RETENTION_DAYS=${PCC_METRICS_RETENTION_DAYS:-30}"
  } > "$ENVFILE"
  chmod 600 "$ENVFILE"
  chown root:root "$ENVFILE" 2>/dev/null || true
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
    return 0
  fi
  for c in "$ROOT/vendor/kctl" "$SRC_DIR/vendor/kctl"; do
    [[ -d "$c" ]] && { vdir="$c"; break; }
  done
  if [[ -z "$vdir" ]]; then
    warn "kctl 分发：发布版目录 vendor/kctl 缺失 —— 跳过（PCC 不受影响）"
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
    return 0
  fi
  printf '%s\n' "$out"
  return 0
}

# ---------------------------------------------------------------- install
install_role() {
  need_root; detect_os
  role_paths
  step "安装 $ROLE_LABEL"

  # 角色互斥
  if [[ -f "/etc/systemd/system/$OTHER_UNIT" && "$FORCE_ROLE_SWITCH" != 1 ]]; then
    die "本机已安装 $OTHER_ROLE 角色（/etc/systemd/system/$OTHER_UNIT）。
  双角色不允许装在同一台机器上。确认要切换请加 --force-role-switch。"
  fi

  # 监听地址：必须在任何写盘动作之前定下来（交互询问 / 非交互默认回环 / 通配拒绝）
  step "选择访问方式"
  resolve_bind
  info "监听地址 $BIND（$(bind_scope_label)），端口待检测"

  resolve_src
  mkdir -p "$ROOT" "$DATA" "$ETC" "$DATA/state"
  chmod 755 "$ROOT"; chmod 700 "$DATA" "$ETC"

  resolve_port
  info "使用端口 $PORT（已通过真实 bind 验证）"

  # 备份旧配置
  if [[ -d "$ETC" ]]; then
    local bdir="/root/pcc-install-backup-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$bdir"
    cp -a "$ETC/." "$bdir/" 2>/dev/null || true
    [[ -f "/etc/systemd/system/$UNIT" ]] && cp -a "/etc/systemd/system/$UNIT" "$bdir/" 2>/dev/null || true
    info "已备份旧配置到 $bdir"
  fi

  info "复制程序文件到 $ROOT"
  rm -rf "$ROOT/server" "$ROOT/web"
  cp -a "$SRC_DIR/server" "$ROOT/server"
  cp -a "$SRC_DIR/manifests" "$ROOT/manifests" 2>/dev/null || mkdir -p "$ROOT/manifests"
  if [[ -d "$SRC_DIR/web/dist" ]]; then
    mkdir -p "$ROOT/web"; cp -a "$SRC_DIR/web/dist" "$ROOT/web/dist"
  else
    warn "未找到已构建前端（web/dist），Web UI 将不可用"
  fi
  install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl 2>/dev/null || true
  install_vendor
  find "$ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

  local commit=""
  [[ -d "$SRC_DIR/.git" ]] && commit="$(git -C "$SRC_DIR" rev-parse --short HEAD 2>/dev/null || true)"
  printf 'version=%s\nrole=%s\ncommit=%s\ninstalled_at=%s\n' \
    "$PCC_VERSION" "$ROLE" "$commit" "$(date -u +%FT%TZ)" > "$ROOT/BUILD_INFO"

  # TLS：默认不生成自签。只有显式 --self-signed 才生成。
  case "$WANT_TLS" in
    existing)
      [[ -n "$TLS_CERT" && -n "$TLS_KEY" ]] || die "--tls-existing 需要 --cert 与 --key"
      [[ -f "$TLS_CERT" && -f "$TLS_KEY" ]] || die "证书或私钥不存在：$TLS_CERT / $TLS_KEY"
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
      ;;
    off|"")
      WANT_TLS="off"; TLS_CERT=""; TLS_KEY=""
      ;;
    *) die "未知 --tls 取值: $WANT_TLS" ;;
  esac

  write_env

  render_unit

  systemctl daemon-reload
  systemctl enable "$UNIT" >/dev/null 2>&1 || true
  systemctl restart "$UNIT"
  sleep 1.5
  if ! systemctl is-active --quiet "$UNIT"; then
    journalctl -u "$UNIT" -n 30 --no-pager || true
    die "$UNIT 启动失败（见上方日志）"
  fi
  ok "$UNIT 已启动"

  # 端口文件（供其它组件与排障读取）
  mkdir -p "/run/pcc-$ROLE" 2>/dev/null || true
  echo "$PORT" > "$DATA/port" 2>/dev/null || true
  echo "$PORT" > "/run/pcc-$ROLE/port" 2>/dev/null || true

  bootstrap_admin
  write_tag "$ROLE"

  # 四内核 kctl.sh 下发（manifest 解析落点；失败只 warn，见 kctl_distribute）
  step "内核 CLI 适配层（kctl.sh）"
  kctl_distribute "$ROLE"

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
  print_summary
}

bootstrap_admin() {
  local created=0
  # 已有管理员时：默认**保留原密码**，避免升级把用户密码冲掉
  local existing=0
  existing="$( ( cd "$ROOT" && PCC_ENV_FILE="$ENVFILE" python3 server/main.py admin count 2>/dev/null ) || echo 0 )"
  existing="${existing//[^0-9]/}"
  if [[ -n "$existing" && "$existing" -gt 0 && "${RESET_ADMIN_PASSWORD:-0}" != 1 ]]; then
    info "已存在管理员账户，保留原密码不变"
    info "如需重置：proxyctl admin reset-password"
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
    return 0
  fi
  if [[ "$created" == 1 ]]; then
    local proto="http"
    [[ "$WANT_TLS" != "off" && -n "$TLS_CERT" ]] && proto="https"
    local shown="$BIND"
    [[ "$BIND" == "0.0.0.0" || "$BIND" == "::" ]] && shown="$(hostname -f 2>/dev/null || hostname)"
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
  # 入口地址按**实际绑定**显示：回环 / 局域网 / 公网三种文案必须可区分
  local shown="$BIND"
  local entry_note=""
  case "$scope" in
    loopback) entry_note="（仅本机）" ;;
    lan)      entry_note="（局域网可访问）" ;;
    public)   entry_note="（公网可达 —— 请务必配置 TLS/反代）" ;;
  esac
  say ""
  say "──────────────────────────────────────────────"
  say "${C_BOLD}$ROLE_LABEL 已就绪${C_RESET}"
  say "  Web 入口 : ${C_ACC}$proto://${shown}:${PORT}${BASE_PATH}${C_RESET}${entry_note}"
  say "  监听地址 : $BIND   ${C_DIM}$(bind_scope_label "$scope")${C_RESET}"
  say "  管理员   : ${C_BOLD}$ADMIN_USER${C_RESET}"
  if [[ -n "${GENERATED_PASS:-}" ]]; then
    say "  初始密码 : ${C_WARN}$GENERATED_PASS${C_RESET}   ${C_DIM}(首次登录必须修改)${C_RESET}"
    say "  查询命令 : ${C_ACC}sudo proxyctl admin show-initial${C_RESET}"
  fi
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
      say "${C_WARN}  局域网内其它设备可直接访问（http://$BIND:$PORT$BASE_PATH）。${C_RESET}"
      say "    请只在可信网络里这么做；跨网访问仍建议 Nginx 反代 + TLS。"
      say "    改为仅本机：编辑 $ENVFILE 的 PCC_BIND=127.0.0.1 后重启 $UNIT。"
      ;;
    public)
      printf '%s' "$C_ERR"
      say "  ⚠  公网可达警告：$BIND:$PORT 对整个互联网开放。"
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
ReadWritePaths=$DATA $ETC -/etc/hysteria -/etc/environment.d -/etc/profile.d
RuntimeDirectory=pcc-$ROLE
StateDirectory=pcc-$ROLE

[Install]
WantedBy=multi-user.target
EOF
}

update_role() {
  need_root; role_paths
  [[ -f "/etc/systemd/system/$UNIT" ]] || die "$ROLE_LABEL 未安装（找不到 $UNIT）"
  op_title "更新" "$ROLE"
  resolve_src
  step "更新 $ROLE_LABEL"
  local bdir="/root/pcc-update-backup-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bdir"
  cp -a "$ETC/." "$bdir/etc" 2>/dev/null || true
  [[ -f "$DATA/pcc.db" ]] && cp -a "$DATA/pcc.db" "$bdir/pcc.db" 2>/dev/null || true

  rm -rf "$ROOT/server" "$ROOT/web"
  cp -a "$SRC_DIR/server" "$ROOT/server"
  # ★ 必须先删再拷：cp -a src dst 在 dst 存在时会变成 dst/src，
  #   导致 manifest 更新永远不生效（实测：协议清单一直停在旧版本）。
  rm -rf "$ROOT/manifests"
  cp -a "$SRC_DIR/manifests" "$ROOT/manifests" 2>/dev/null || true
  [[ -d "$SRC_DIR/web/dist" ]] && { mkdir -p "$ROOT/web"; cp -a "$SRC_DIR/web/dist" "$ROOT/web/dist"; }
  install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl 2>/dev/null || true
  install_vendor
  find "$ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  printf 'version=%s\nrole=%s\nupdated_at=%s\n' "$PCC_VERSION" "$ROLE" "$(date -u +%FT%TZ)" > "$ROOT/BUILD_INFO"

  # 重新渲染单元：让加固项/环境变量的变更也能到达已安装的实例
  cp -a "/etc/systemd/system/$UNIT" "$bdir/unit.before" 2>/dev/null || true
  render_unit
  systemctl daemon-reload

  systemctl restart "$UNIT"
  sleep 1.5
  if ! systemctl is-active --quiet "$UNIT"; then
    journalctl -u "$UNIT" -n 30 --no-pager || true
    die "更新后启动失败。备份在 $bdir"
  fi
  ok "已更新并重启 $UNIT（备份：$bdir）"

  # 四内核 kctl.sh 下发（PCC 服务已在跑，这一步失败也不影响它 —— 只 warn）
  step "内核 CLI 适配层（kctl.sh）"
  kctl_distribute "$ROLE"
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
  printf "  如果确认，请输入 ${C_ERR}DELETE-KERNELS${C_RESET} ："
  local ans=""
  read -r ans || ans=""
  [[ "$ans" == "DELETE-KERNELS" ]] || { info "已取消内核清理（PCC 本身已卸载）"; return 0; }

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
      local st port bind role_v
      st="$(systemctl is-active "$UNIT" 2>/dev/null || true)"
      [[ -z "$st" ]] && st="unknown"
      port="$(sed -n 's/^PCC_PORT=//p' "$ENVFILE" 2>/dev/null)"
      bind="$(sed -n 's/^PCC_BIND=//p' "$ENVFILE" 2>/dev/null)"
      role_v="$(sed -n 's/^PCC_ROLE=//p' "$ENVFILE" 2>/dev/null)"
      say ""
      say "  ${C_BOLD}$r${C_RESET}  unit=$UNIT  state=$st"
      say "    listen=$bind:${port:-?}（$(bind_scope_label "$(bind_scope_of "$bind")")）  role=${role_v:-?}"
      say "    data=$DATA  etc=$ETC"
      if [[ -f "$ETC/initial-admin" ]]; then
        say "    ${C_WARN}初始密码尚未修改${C_RESET}（proxyctl admin show-initial）"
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
    say "   ${C_ACC}[2]${C_RESET} 查看初始用户名与密码"
    say "   ${C_ACC}[3]${C_RESET} 重置密码（撤销全部会话）"
    say "   ${C_ACC}[4]${C_RESET} 撤销全部会话"
    say ""
    say "   ${C_ACC}[0]${C_RESET} 返回"
    read_choice 4 || return 0
    case "$CHOICE" in
      1) run_ctl admin status ;;
      2) run_ctl admin show-initial ;;
      3) run_ctl admin reset-password; pause_return || return 0 ;;
      4) run_ctl admin kick-all ;;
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
                                        （会逐条列出并要求输入 DELETE-KERNELS 确认）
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

其它:
  --no-interactive       强制非交互（不问访问方式，默认回环）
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

dispatch_main
