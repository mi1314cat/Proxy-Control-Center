#!/usr/bin/env bash
# Proxy Control Center - 统一安装 / 更新 / 卸载管理器
#
#   bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
#
# 这个脚本只管理系统中心本身（服务端 / Agent），
# 不会安装、修改或卸载四个代理内核 —— 那些在 Web UI 里按需操作。
set -euo pipefail

PCC_VERSION="0.1.0"
PCC_CODENAME="atlas"
REPO_SLUG="mi1314cat/Proxy-Control-Center"
REPO_URL="https://github.com/${REPO_SLUG}"
RAW_BASE="https://raw.githubusercontent.com/${REPO_SLUG}/main"
TBALL_URL="https://codeload.github.com/${REPO_SLUG}/tar.gz/refs/heads/main"

SRV_ROOT="${PCC_ROOT:-/opt/proxy-control-center}"
AGT_ROOT="${PCC_AGENT_PREFIX:-/opt/proxy-control-center-agent}"
DATA_DIR="${PCC_DATA_DIR:-/var/lib/proxy-control-center}"
ETC_DIR="${PCC_ETC_DIR:-/etc/proxy-control-center}"
AGT_ETC="${PCC_AGENT_ETC:-/etc/proxy-control-center-agent}"
AGT_STATE="${PCC_AGENT_STATE:-/var/lib/proxy-control-center-agent}"
SRV_UNIT="pcc-server.service"
AGT_UNIT="pcc-agent.service"

DEPLOY_TAG="${PCC_DEPLOY_TAG:-}"
NO_COLOR="${NO_COLOR:-}"
ASSUME_YES=0
MODE=""
BIND="127.0.0.1"
PORT="8788"
PUBLIC_URL=""
ADMIN_USER="admin"
ADMIN_PASS=""
WANT_TLS="auto"
SERVER_URL=""
ENROLL_TOKEN=""
HOST_ID=""
TLS_PIN=""
INSECURE=0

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
╔══════════════════════════════════════════╗
║          Proxy Control Center            ║
║       Unified Proxy Management           ║
╚══════════════════════════════════════════╝
EOF
  printf '%s' "$C_RESET"
  printf '%s  v%s (%s) · 管理中心安装与管理%s\n' "$C_DIM" "$PCC_VERSION" "$PCC_CODENAME" "$C_RESET"
}

need_root() { [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "请用 root 运行（sudo bash install.sh）"; }

confirm() {
  local prompt="$1"
  if [[ "$ASSUME_YES" == "1" ]]; then return 0; fi
  local ans
  read -r -p "$prompt [y/N] " ans || true
  [[ "$ans" =~ ^[Yy]$ ]]
}

have() { command -v "$1" >/dev/null 2>&1; }

detect_os() {
  local id="" like=""
  [[ -r /etc/os-release ]] && . /etc/os-release
  OS_ID="${ID:-unknown}"; OS_NAME="${PRETTY_NAME:-${NAME:-unknown}}"
  ARCH="$(uname -m)"
  case "$OS_ID" in
    ubuntu|debian|linuxmint|raspbian|devuan|kali) OS_FAMILY=debian ;;
    centos|rhel|rocky|almalinux|fedora|openEuler) OS_FAMILY=rhel ;;
    alpine) OS_FAMILY=alpine ;;
    *) OS_FAMILY=unknown ;;
  esac
}

check_python() {
  if ! have python3; then
    die "缺少 python3。Debian/Ubuntu: apt-get install -y python3"
  fi
  local v
  v="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
  local major="${v%%.*}" minor="${v##*.}"
  if (( major < 3 || (major == 3 && minor < 8) )); then
    die "需要 Python 3.8+（当前 $v）"
  fi
  info "Python $v"
}

# ---------------------------------------------------------------- source tree
SRC_DIR=""

resolve_src() {
  if [[ -n "${PCC_SRC:-}" && -d "${PCC_SRC}/server/pcc" ]]; then
    SRC_DIR="$PCC_SRC"; return 0
  fi
  local self_dir=""
  if [[ -n "${BASH_SOURCE[0]:-}" && "${BASH_SOURCE[0]}" != /dev/fd/* && -f "${BASH_SOURCE[0]}" ]]; then
    self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [[ -d "$self_dir/server/pcc" ]]; then SRC_DIR="$self_dir"; return 0; fi
  fi
  step "获取项目源码"
  local tmp
  tmp="$(mktemp -d /tmp/pcc-src.XXXXXX)"
  if have curl; then
    info "下载 $TBALL_URL"
    if curl -fsSL --max-time 180 "$TBALL_URL" -o "$tmp/src.tgz"; then
      tar xzf "$tmp/src.tgz" -C "$tmp"
      local d
      d="$(find "$tmp" -maxdepth 2 -type d -name 'Proxy-Control-Center*' | head -1)"
      [[ -n "$d" && -d "$d/server/pcc" ]] || die "下载的源码包结构异常"
      SRC_DIR="$d"; return 0
    fi
  fi
  if have git; then
    info "改用 git clone"
    git clone --depth 1 "$REPO_URL" "$tmp/repo" >/dev/null 2>&1 || die "无法获取源码"
    SRC_DIR="$tmp/repo"; return 0
  fi
  die "无法获取源码：请安装 curl 或 git，或用 PCC_SRC=/path 指定本地目录"
}

# ---------------------------------------------------------------- tag marker
write_tag() {
  local component="$1"
  [[ -z "$DEPLOY_TAG" ]] && return 0
  mkdir -p /etc/proxy-control-center
  echo "$component $DEPLOY_TAG $(date -u +%FT%TZ)" >> /etc/proxy-control-center/DEPLOY-TAGS
  info "已标记部署: $component / $DEPLOY_TAG（便于测试后清理）"
}

# ---------------------------------------------------------------- server install
install_server() {
  need_root; detect_os; check_python
  step "安装管理中心服务端"

  mkdir -p "$SRV_ROOT" "$DATA_DIR" "$ETC_DIR" /var/lib/proxy-control-center/state
  chmod 755 "$SRV_ROOT"; chmod 700 "$DATA_DIR" "$ETC_DIR"

  info "复制程序文件到 $SRV_ROOT"
  rm -rf "$SRV_ROOT/server" "$SRV_ROOT/web" "$SRV_ROOT/manifests"
  cp -a "$SRC_DIR/server" "$SRV_ROOT/server"
  cp -a "$SRC_DIR/manifests" "$SRV_ROOT/manifests"
  if [[ -d "$SRC_DIR/web/dist" ]]; then
    mkdir -p "$SRV_ROOT/web"
    cp -a "$SRC_DIR/web/dist" "$SRV_ROOT/web/dist"
  else
    warn "未找到已构建的前端（web/dist），Web UI 将不可用"
  fi
  [[ -f "$SRC_DIR/proxyctl" ]] && install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl
  local commit=""
  if [[ -d "$SRC_DIR/.git" ]] && command -v git >/dev/null 2>&1; then
    commit="$(git -C "$SRC_DIR" rev-parse --short HEAD 2>/dev/null || true)"
  fi
  printf 'version=%s\ncommit=%s\ninstalled_at=%s\n' \
    "$PCC_VERSION" "$commit" "$(date -u +%FT%TZ)" > "$SRV_ROOT/BUILD_INFO"
  find "$SRV_ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

  if [[ "$WANT_TLS" != "off" ]]; then
    local tlsdir="$ETC_DIR/tls"
    mkdir -p "$tlsdir"; chmod 700 "$tlsdir"
    if [[ ! -f "$tlsdir/server.crt" ]]; then
      info "生成自签证书（生产环境请换成可信证书）"
      local cn; cn="$(hostname -f 2>/dev/null || hostname)"
      openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
        -keyout "$tlsdir/server.key" -out "$tlsdir/server.crt" \
        -subj "/CN=$cn" -addext "subjectAltName=DNS:$cn,IP:127.0.0.1" >/dev/null 2>&1 \
        || warn "openssl 生成证书失败，服务端将使用 HTTP"
    fi
    [[ -f "$tlsdir/server.crt" ]] && TLS_CERT="$tlsdir/server.crt" && TLS_KEY="$tlsdir/server.key"
  fi

  write_server_env
  install -m 0644 /dev/stdin "/etc/systemd/system/$SRV_UNIT" <<EOF
[Unit]
Description=Proxy Control Center Server
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $SRV_ROOT/server/main.py serve
EnvironmentFile=-$ETC_DIR/server.env
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
LimitNOFILE=65536
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ReadWritePaths=$DATA_DIR $ETC_DIR

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable "$SRV_UNIT" >/dev/null 2>&1 || true
  systemctl restart "$SRV_UNIT"
  sleep 1.2
  if ! systemctl is-active --quiet "$SRV_UNIT"; then
    journalctl -u "$SRV_UNIT" -n 25 --no-pager || true
    die "服务端启动失败，请查看上面的日志"
  fi
  ok "服务端已启动: $SRV_UNIT"

  # administrator
  local pass="$ADMIN_PASS"
  if [[ -z "$pass" ]]; then
    pass="$(python3 - <<'PY'
import secrets, string
alphabet = string.ascii_letters + string.digits + "!@#%^&*"
print("".join(secrets.choice(alphabet) for _ in range(20)))
PY
)"
    GENERATED_PASS="$pass"
  fi
  info "初始化管理员账户"
  ( cd "$SRV_ROOT" && python3 server/main.py init --admin-user "$ADMIN_USER" --admin-pass "$pass" ) \
    || warn "管理员初始化失败（可能已存在）。可在 proxyctl 中重置。"

  cat > "$ETC_DIR/install-info" <<EOF
version=$PCC_VERSION
installed_at=$(date -u +%FT%TZ)
source=$SRC_DIR
bind=$BIND
port=$PORT
tls=${TLS_CERT:-none}
unit=$SRV_UNIT
EOF
  write_tag "server"

  print_server_summary
}

write_server_env() {
  local proto="http"
  [[ -n "${TLS_CERT:-}" && -n "${TLS_KEY:-}" ]] && proto="https"
  local scheme_host="$BIND"
  [[ "$BIND" == "0.0.0.0" || "$BIND" == "::" ]] && scheme_host="$(hostname -f 2>/dev/null || hostname)"
  PUBLIC_URL="${PUBLIC_URL:-$proto://$scheme_host:$PORT}"
  cat > "$ETC_DIR/server.env" <<EOF
# Proxy Control Center server configuration (managed by install.sh)
PCC_BIND=$BIND
PCC_PORT=$PORT
PCC_DATA_DIR=$DATA_DIR
PCC_ETC_DIR=$ETC_DIR
PCC_ROOT=$SRV_ROOT
PCC_PUBLIC_BASE_URL=$PUBLIC_URL
PCC_COOKIE_SECURE=$([[ "$proto" == "https" ]] && echo 1 || echo 0)
PCC_TLS_CERT=${TLS_CERT:-}
PCC_TLS_KEY=${TLS_KEY:-}
PCC_AGENT_OFFLINE_AFTER=${PCC_AGENT_OFFLINE_AFTER:-90}
PCC_METRICS_RETENTION_DAYS=${PCC_METRICS_RETENTION_DAYS:-30}
EOF
  chmod 600 "$ETC_DIR/server.env"
}

print_server_summary() {
  local proto="http"
  [[ -n "${TLS_CERT:-}" && -n "${TLS_KEY:-}" ]] && proto="https"
  local shown="$BIND"
  [[ "$BIND" == "0.0.0.0" || "$BIND" == "::" ]] && shown="$(hostname -f 2>/dev/null || hostname)"
  local pin=""
  if [[ -n "${TLS_CERT:-}" && -f "$TLS_CERT" ]]; then
    pin="$(openssl x509 -in "$TLS_CERT" -noout -fingerprint -sha256 2>/dev/null \
      | sed 's/.*=//; s/://g' | tr 'A-F' 'a-f')"
  fi
  printf '\n'
  say "──────────────────────────────────────────────"
  say "${C_BOLD}管理中心已就绪${C_RESET}"
  say "  Web 入口 : ${C_ACC}$proto://${shown}:${PORT}${C_RESET}"
  say "  管理员   : ${C_BOLD}$ADMIN_USER${C_RESET}"
  if [[ -n "${GENERATED_PASS:-}" ]]; then
    say "  初始密码 : ${C_WARN}$GENERATED_PASS${C_RESET}   ${C_DIM}(仅显示一次，请立即保存)${C_RESET}"
  fi
  say "  数据目录 : $DATA_DIR"
  say "  服务单元 : $SRV_UNIT"
  [[ -n "$pin" ]] && say "  证书指纹 : $pin   ${C_DIM}(Agent enroll --pin 使用)${C_RESET}"
  if [[ "$BIND" == "127.0.0.1" ]]; then
    say "${C_WARN}  当前只监听回环地址。远程访问请用 SSH 隧道或反向代理。${C_RESET}"
  else
    say "${C_WARN}  当前监听在 $BIND —— 管理 API 已可被外部访问。${C_RESET}"
    say "${C_DIM}  建议改为 127.0.0.1 + 反向代理（见 docs/03-operations.md），"
    say "  或限制来源 IP：ufw allow from <你的IP> to any port $PORT${C_RESET}"
  fi
  say "──────────────────────────────────────────────"
  say "  下一步：proxyctl  →  3) 安装本机 Agent（模式 C）"
  say "──────────────────────────────────────────────"
}

# ---------------------------------------------------------------- agent install
install_agent() {
  need_root; check_python
  step "安装管理中心客户端 Agent"

  [[ -n "$SERVER_URL" ]] || die "缺少 --server（控制中心地址）"
  [[ -n "$ENROLL_TOKEN" ]] || die "缺少 --token（注册令牌）"
  [[ "$ENROLL_TOKEN" =~ ^[A-Za-z0-9_-]{16,}$ ]] || die "注册令牌格式不正确"

  mkdir -p "$AGT_ROOT" "$AGT_ETC" "$AGT_STATE"/{projects,backups}
  chmod 700 "$AGT_ETC" "$AGT_STATE"

  info "复制 Agent 到 $AGT_ROOT"
  rm -rf "$AGT_ROOT/pcc_agent" "$AGT_ROOT/manifests" "$AGT_ROOT/main.py"
  cp -a "$SRC_DIR/agent/pcc_agent" "$AGT_ROOT/pcc_agent"
  cp -a "$SRC_DIR/agent/main.py" "$AGT_ROOT/main.py"
  cp -a "$SRC_DIR/manifests" "$AGT_ROOT/manifests"
  find "$AGT_ROOT" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

  cat > "$AGT_ETC/agent.env" <<EOF
# Proxy Control Center Agent (managed by install.sh)
PCC_SERVER_URL=$SERVER_URL
PCC_MANIFESTS=$AGT_ROOT/manifests
PCC_ALLOW_PTY=1
PCC_POLL_WAIT=25
EOF
  chmod 600 "$AGT_ETC/agent.env"

  info "向控制中心注册"
  local args=(enroll --server "$SERVER_URL" --token "$ENROLL_TOKEN" --force)
  [[ -n "$HOST_ID" ]] && args+=(--host-id "$HOST_ID")
  [[ "$INSECURE" == "1" ]] && args+=(--insecure)
  [[ -n "$TLS_PIN" ]] && args+=(--pin "$TLS_PIN")
  if ! python3 "$AGT_ROOT/main.py" "${args[@]}"; then
    die "注册失败。请确认控制中心可达、令牌未过期。"
  fi

  install -m 0644 /dev/stdin "/etc/systemd/system/$AGT_UNIT" <<EOF
[Unit]
Description=Proxy Control Center Agent
Documentation=$REPO_URL
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $AGT_ROOT/main.py run
EnvironmentFile=-$AGT_ETC/agent.env
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
# The agent must be able to drive the original projects' installers.
NoNewPrivileges=no

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable "$AGT_UNIT" >/dev/null 2>&1 || true
  systemctl restart "$AGT_UNIT"
  sleep 1.5
  if systemctl is-active --quiet "$AGT_UNIT"; then
    ok "Agent 已启动: $AGT_UNIT"
  else
    journalctl -u "$AGT_UNIT" -n 25 --no-pager || true
    die "Agent 启动失败，请查看上面的日志"
  fi
  ok "Agent 已连接 $SERVER_URL"
  write_tag "agent"
}

# ---------------------------------------------------------------- local agent (mode C)
install_local_agent() {
  step "注册本机 Agent（模式 C）"
  local proto="http"
  [[ -n "${TLS_CERT:-}" && -n "${TLS_KEY:-}" ]] && proto="https"
  local local_url
  if [[ "$proto" == "https" ]]; then
    local_url="https://127.0.0.1:$PORT"
    local pin=""
    [[ -f "$ETC_DIR/tls/server.crt" ]] && pin="$(openssl x509 -in "$ETC_DIR/tls/server.crt" \
      -noout -fingerprint -sha256 2>/dev/null | sed 's/.*=//; s/://g' | tr 'A-F' 'a-f')"
  else
    local_url="http://127.0.0.1:$PORT"
    local pin=""
  fi

  # create (or reuse) the local host record
  local hid
  hid="$( cd "$SRV_ROOT" && python3 - <<PY
import sys
sys.path.insert(0, "server")
from pcc.config import CONFIG
CONFIG.ensure_dirs()
from pcc.db import Database
from pcc import util
db = Database(CONFIG.db_path); db.init()
row = db.q1("SELECT id FROM hosts WHERE kind='local' LIMIT 1")
if row:
    print(row["id"])
else:
    hid = util.new_id("host", 10)
    now = util.now()
    db.insert("hosts", {"id": hid, "name": "local", "kind": "local", "enabled": 1,
                        "address": "127.0.0.1", "created_at": now, "updated_at": now,
                        "notes": "control center host (mode C)"})
    print(hid)
PY
)"
  [[ -n "$hid" ]] || die "无法创建本机主机记录"
  info "本机主机 ID: $hid"

  local tok
  tok="$( cd "$SRV_ROOT" && python3 - <<PY
import sys
sys.path.insert(0, "server")
from pcc.config import CONFIG
CONFIG.ensure_dirs()
from pcc.db import Database
from pcc import auth
db = Database(CONFIG.db_path); db.init()
am = auth.AuthManager(db)
print(am.issue_enroll_token("$hid", ttl=1800, label="local agent install"))
PY
)"
  [[ -n "$tok" ]] || die "无法签发注册令牌"

  SERVER_URL="$local_url"; ENROLL_TOKEN="$tok"; HOST_ID="$hid"
  TLS_PIN="$pin"
  if [[ "$proto" == "https" ]]; then INSECURE=1; fi   # loopback + pinned
  install_agent
}

# ---------------------------------------------------------------- pull-only client
install_pull_client() {
  need_root; check_python
  step "安装拉取客户端（仅 CLI，不装守护进程）"

  mkdir -p "$AGT_ROOT" "$AGT_ETC" "$AGT_STATE"/{projects,backups}
  cp -a "$SRC_DIR/agent/pcc_agent" "$AGT_ROOT/pcc_agent"
  cp -a "$SRC_DIR/agent/main.py" "$AGT_ROOT/main.py"
  cp -a "$SRC_DIR/manifests" "$AGT_ROOT/manifests"
  find "$AGT_ROOT" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

  [[ -f "$SRC_DIR/proxyctl" ]] && install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl

  if [[ -n "${SERVER_URL:-}" ]]; then
    cat > "$AGT_ETC/agent.env" <<ENVEOF
# Pull-only client (no daemon). Managed by install.sh
PCC_SERVER_URL=$SERVER_URL
PCC_MANIFESTS=$AGT_ROOT/manifests
ENVEOF
    chmod 600 "$AGT_ETC/agent.env"
  fi
  [[ -n "${TLS_PIN:-}" ]] && python3 -c "
import sys; sys.path.insert(0, '$AGT_ROOT')
from pcc_agent.config import AgentConfig
c = AgentConfig(); c.save_pin('$TLS_PIN')
print('pinned server certificate')
"
  write_tag "pull-client"
  printf '\n'
  say "──────────────────────────────────────────────"
  say "${C_BOLD}拉取客户端已就绪${C_RESET}"
  say "  在控制中心生成一条密钥，然后执行："
  say "    ${C_ACC}proxyctl pull <密钥>${C_RESET}"
  say "  只拉某个内核：${C_DIM}proxyctl pull <密钥> --kernels xray${C_RESET}"
  say "  使用说明：    ${C_DIM}proxyctl pull --help${C_RESET}"
  say "  ${C_DIM}本机不安装守护进程、不注册 Agent；局域网分发仍由原项目自己负责。${C_RESET}"
  say "──────────────────────────────────────────────"
}

# ---------------------------------------------------------------- remote host (SSH)
ssh_host_hint() {
  cat <<'HINT'

远程主机通过 SSH 纳管，**不需要在目标机安装任何东西**。

  1) 在控制中心这台机器上，确保能免密登录目标机：
       ssh-copy-id -i ~/.ssh/id_ed25519.pub root@<目标IP>
       ssh -o BatchMode=yes root@<目标IP> true   # 能返回 0 才算通

  2) 打开 Web UI → 主机管理 → 添加主机，填名称与地址；
     然后在主机详情里设置执行方式：
       传输方式: ssh
       SSH 用户: root
       SSH 端口: 22
       SSH 密钥: /root/.ssh/id_ed25519

  3) 点「扫描」即可读取该机的四个内核状态、节点与证书。

  安全：只允许 manifest 登记的动作；SSH 使用 BatchMode（绝不交互要密码）；
        程序有白名单；每次执行都写审计。

HINT
}

update_pull_client() {
  need_root
  step "更新拉取客户端"
  [[ -d "$AGT_ROOT" ]] || die "未检测到拉取客户端（$AGT_ROOT）"
  rm -rf "$AGT_ROOT/pcc_agent.new"
  cp -a "$SRC_DIR/agent/pcc_agent" "$AGT_ROOT/pcc_agent.new"
  rm -rf "$AGT_ROOT/pcc_agent" && mv "$AGT_ROOT/pcc_agent.new" "$AGT_ROOT/pcc_agent"
  cp -a "$SRC_DIR/agent/main.py" "$AGT_ROOT/main.py"
  rm -rf "$AGT_ROOT/manifests" && cp -a "$SRC_DIR/manifests" "$AGT_ROOT/manifests"
  [[ -f "$SRC_DIR/proxyctl" ]] && install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl
  find "$AGT_ROOT" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  ok "拉取客户端已更新（无常驻服务）"
}

# ---------------------------------------------------------------- update / uninstall
update_server() {
  need_root
  step "更新管理中心服务端"
  local was_active=0
  systemctl is-active --quiet "$SRV_UNIT" && was_active=1
  local old_env=""
  [[ -f "$ETC_DIR/server.env" ]] && old_env="$(cat "$ETC_DIR/server.env")"
  local old_ver=""
  [[ -f "$ETC_DIR/install-info" ]] && old_ver="$(sed -n 's/^version=//p' "$ETC_DIR/install-info")"

  # keep identity + settings, just swap code
  rm -rf "$SRV_ROOT/server.new"
  cp -a "$SRC_DIR/server" "$SRV_ROOT/server.new"
  rm -rf "$SRV_ROOT/server"
  mv "$SRV_ROOT/server.new" "$SRV_ROOT/server"
  rm -rf "$SRV_ROOT/manifests" && cp -a "$SRC_DIR/manifests" "$SRV_ROOT/manifests"
  if [[ -d "$SRC_DIR/web/dist" ]]; then
    rm -rf "$SRV_ROOT/web/dist"
    mkdir -p "$SRV_ROOT/web"
    cp -a "$SRC_DIR/web/dist" "$SRV_ROOT/web/dist"
  fi
  [[ -f "$SRC_DIR/proxyctl" ]] && install -m 0755 "$SRC_DIR/proxyctl" /usr/local/bin/proxyctl
  [[ -n "$old_env" ]] && printf '%s\n' "$old_env" > "$ETC_DIR/server.env" && chmod 600 "$ETC_DIR/server.env"
  find "$SRV_ROOT/server" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

  systemctl daemon-reload
  if (( was_active )); then systemctl restart "$SRV_UNIT"; fi
  sed -i "s/^version=.*/version=$PCC_VERSION/" "$ETC_DIR/install-info" 2>/dev/null || true
  ok "服务端已更新 ${old_ver:-?} → $PCC_VERSION（数据库与配置未改动）"
}

update_agent() {
  need_root
  step "更新管理中心客户端 Agent"
  [[ -d "$AGT_ROOT" ]] || die "未检测到 Agent 安装（$AGT_ROOT）"
  local was_active=0
  systemctl is-active --quiet "$AGT_UNIT" && was_active=1
  local old_env=""
  [[ -f "$AGT_ETC/agent.env" ]] && old_env="$(cat "$AGT_ETC/agent.env")"
  rm -rf "$AGT_ROOT/pcc_agent.new"
  cp -a "$SRC_DIR/agent/pcc_agent" "$AGT_ROOT/pcc_agent.new"
  rm -rf "$AGT_ROOT/pcc_agent" && mv "$AGT_ROOT/pcc_agent.new" "$AGT_ROOT/pcc_agent"
  cp -a "$SRC_DIR/agent/main.py" "$AGT_ROOT/main.py"
  rm -rf "$AGT_ROOT/manifests" && cp -a "$SRC_DIR/manifests" "$AGT_ROOT/manifests"
  [[ -n "$old_env" ]] && printf '%s\n' "$old_env" > "$AGT_ETC/agent.env" && chmod 600 "$AGT_ETC/agent.env"
  find "$AGT_ROOT" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  if (( was_active )); then systemctl restart "$AGT_UNIT"; fi
  ok "Agent 已更新（注册凭据保持不变）"
}

uninstall_server() {
  need_root
  step "卸载管理中心服务端"
  local purge=0
  [[ "${1:-}" == "--purge" ]] && purge=1
  say "  将停止并删除: $SRV_UNIT, $SRV_ROOT/server, $SRV_ROOT/web, $SRV_ROOT/manifests"
  say "  数据库目录: $DATA_DIR"
  if (( purge )); then
    say "  ${C_ERR}--purge: 数据库与全部历史记录也会删除${C_RESET}"
  else
    say "  默认保留数据库与配置（可重新安装后继续使用）"
  fi
  confirm "继续卸载服务端？" || { info "已取消"; return 0; }

  systemctl stop "$SRV_UNIT" 2>/dev/null || true
  systemctl disable "$SRV_UNIT" 2>/dev/null || true
  rm -f "/etc/systemd/system/$SRV_UNIT"
  systemctl daemon-reload
  rm -rf "$SRV_ROOT/server" "$SRV_ROOT/web" "$SRV_ROOT/manifests"
  rmdir "$SRV_ROOT" 2>/dev/null || true
  if (( purge )); then
    rm -rf "$DATA_DIR" "$ETC_DIR"
    rm -f /usr/local/bin/proxyctl
    ok "服务端与数据已完全删除"
  else
    ok "服务端已卸载；数据库保留在 $DATA_DIR"
  fi
  # never touches the agent, the four proxy cores, or the share service
  say "  ${C_DIM}四个代理内核与分享服务未受影响${C_RESET}"
}

uninstall_agent() {
  need_root
  step "卸载管理中心客户端 Agent"
  local purge=0
  [[ "${1:-}" == "--purge" ]] && purge=1
  say "  将停止并删除: $AGT_UNIT, $AGT_ROOT"
  (( purge )) && say "  ${C_ERR}--purge: 凭据与本地备份也会删除${C_RESET}"
  confirm "继续卸载 Agent？" || { info "已取消"; return 0; }
  systemctl stop "$AGT_UNIT" 2>/dev/null || true
  systemctl disable "$AGT_UNIT" 2>/dev/null || true
  rm -f "/etc/systemd/system/$AGT_UNIT"
  systemctl daemon-reload
  rm -rf "$AGT_ROOT"
  if (( purge )); then rm -rf "$AGT_ETC" "$AGT_STATE"; fi
  ok "Agent 已卸载"
  say "  ${C_DIM}本机的四个代理内核完全未受影响${C_RESET}"
}

# ---------------------------------------------------------------- status / diag
status_all() {
  detect_os
  say ""
  say "${C_BOLD}Proxy Control Center 状态${C_RESET}"
  say "  系统      : $OS_NAME ($ARCH)"
  for pair in "$SRV_UNIT:服务端:$SRV_ROOT" "$AGT_UNIT:遗留Agent:$AGT_ROOT"; do
    local unit="${pair%%:*}" rest="${pair#*:}" label="${rest%%:*}" root="${rest#*:}"
    if [[ -f "/etc/systemd/system/$unit" ]]; then
      local st; st="$(systemctl is-active "$unit" 2>/dev/null || true)"
      local en; en="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
      printf '  %-10s: %s（%s，%s）\n' "$label" \
        "$([[ "$st" == active ]] && printf '%s运行中%s' "$C_OK" "$C_RESET" || printf '%s%s%s' "$C_ERR" "${st:-unknown}" "$C_RESET")" \
        "$en" "$root"
    else
      printf '  %-10s: %s未安装%s\n' "$label" "$C_DIM" "$C_RESET"
    fi
  done
  if [[ -f "$ETC_DIR/install-info" ]]; then
    say ""
    say "  ${C_DIM}安装信息：${C_RESET}"
    sed 's/^/    /' "$ETC_DIR/install-info"
  fi
  if [[ -f "$ETC_DIR/server.env" ]]; then
    say "  ${C_DIM}监听：${C_RESET} $(sed -n 's/^PCC_BIND=//p' "$ETC_DIR/server.env"):$(sed -n 's/^PCC_PORT=//p' "$ETC_DIR/server.env")"
  fi
  if [[ -f /etc/proxy-control-center/DEPLOY-TAGS ]]; then
    say "  ${C_WARN}本机带有测试标记：${C_RESET}"
    sed 's/^/    /' /etc/proxy-control-center/DEPLOY-TAGS
  fi
  say ""
}

diag_all() {
  step "系统诊断"
  detect_os
  say "  系统        : $OS_NAME"
  say "  架构        : $ARCH"
  say "  Python      : $(python3 -V 2>&1 || echo '缺失')"
  say "  systemd     : $(systemctl --version 2>/dev/null | head -1 || echo '不可用')"
  say "  磁盘 /      : $(df -h / 2>/dev/null | awk 'NR==2{print $4" 可用 / "$2" 总"}')"
  say "  内存        : $(free -h 2>/dev/null | awk 'NR==2{print $3" 已用 / "$2" 总"}')"
  if [[ -d "$SRV_ROOT" ]]; then
    say ""
    say "  ${C_BOLD}服务端自检${C_RESET}"
    ( cd "$SRV_ROOT" && python3 server/main.py diag 2>&1 | sed 's/^/    /' ) || warn "自检失败"
  fi
  if [[ -d "$AGT_ROOT" ]]; then
    say ""
    say "  ${C_BOLD}Agent 自检${C_RESET}"
    ( cd "$AGT_ROOT" && python3 main.py diag 2>&1 | sed 's/^/    /' ) || warn "Agent 自检失败"
  fi
  say ""
  say "  ${C_DIM}提示：这里只看管理中心自身。四个代理内核的状态在 Web UI 的「内核管理」。${C_RESET}"
}

# ---------------------------------------------------------------- menu
menu() {
  while true; do
    banner
    say ""
    say "  ${C_BOLD}管理中心安装与管理${C_RESET}"
    say ""
    say "  1. 安装管理中心服务端（Web UI + API）"
    say "  2. 安装拉取客户端（内网客户端机，仅 CLI，无常驻）"
    say "  3. 添加远程主机（SSH 纳管说明）"
    say "  4. 更新管理中心服务端"
    say "  5. 更新拉取客户端"
    say "  6. 卸载管理中心服务端"
    say "  7. 清理遗留 Agent（旧架构残留）"
    say "  8. 查看管理中心状态"
    say "  9. 系统诊断"
    say ""
    say "  0. 退出"
    say ""
    local choice
    read -r -p "  请选择 [0-9]: " choice || exit 0
    case "$choice" in
      1) resolve_src; install_server ;;
      2) resolve_src; install_pull_client ;;
      3) ssh_host_hint ;;
      4) resolve_src; update_server ;;
      5) resolve_src; update_pull_client ;;
      6) uninstall_server ;;
      7) uninstall_agent ;;   # 仅用于清理旧架构留下的常驻 Agent
      8) status_all ;;
      9) diag_all ;;
      p|P) resolve_src; install_pull_client ;;
      0|q|Q) exit 0 ;;
      *) warn "无效选项"; sleep 0.6 ;;
    esac
    say ""
    read -r -p "  按回车返回菜单…" _ || true
  done
}

usage() {
  cat <<EOF
Proxy Control Center 安装管理器 v$PCC_VERSION

用法:
  bash install.sh                       交互式菜单
  bash install.sh --mode server         只安装服务端
  bash install.sh --mode pull-client    内网客户端机（仅 CLI，无常驻服务）
  bash install.sh --mode update-server
  bash install.sh --mode update-client  更新拉取客户端
  bash install.sh --mode uninstall-server [--purge]
  bash install.sh --mode status | diag

远程主机（四个代理内核所在的机器）通过 SSH 纳管，目标机不需要安装任何东西：
  bash install.sh --mode ssh-host       打印 SSH 纳管步骤

服务端选项:
  --bind ADDR        监听地址（默认 127.0.0.1；远程访问请用反向代理）
  --port PORT        监听端口（默认 8788）
  --public-url URL   对外访问地址（写入 Agent 注册命令）
  --admin-user NAME  管理员用户名（默认 admin）
  --admin-pass PASS  管理员密码（不填则随机生成并显示一次）
  --no-tls           不生成自签证书（纯 HTTP，仅建议配合反向代理/隧道）

Agent 选项:
  --server URL       控制中心地址（必填）
  --token TOKEN      注册令牌（必填）
  --host-id ID       绑定到已存在的主机记录
  --pin SHA256       固定服务端证书指纹（推荐）
  --insecure         跳过 TLS 校验（仅实验环境）

通用:
  --tag NAME         给本次部署打标记，便于测试后清理
  -y, --yes          跳过确认
  --src DIR          使用本地源码目录（离线安装）
  -h, --help         显示帮助
EOF
}

# ---------------------------------------------------------------- arg parsing
while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="$2"; shift 2 ;;
    --bind) BIND="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --public-url) PUBLIC_URL="$2"; shift 2 ;;
    --admin-user) ADMIN_USER="$2"; shift 2 ;;
    --admin-pass) ADMIN_PASS="$2"; shift 2 ;;
    --server) SERVER_URL="$2"; shift 2 ;;
    --token) ENROLL_TOKEN="$2"; shift 2 ;;
    --host-id) HOST_ID="$2"; shift 2 ;;
    --pin) TLS_PIN="$2"; shift 2 ;;
    --tag) DEPLOY_TAG="$2"; shift 2 ;;
    --src) PCC_SRC="$2"; export PCC_SRC; shift 2 ;;
    --no-tls) WANT_TLS="off"; shift ;;
    --insecure) INSECURE=1; shift ;;
    --purge) PURGE=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -V|--version) echo "install.sh $PCC_VERSION"; exit 0 ;;
    *) die "未知参数: $1（--help 查看用法）" ;;
  esac
done

case "$MODE" in
  "") menu ;;
  server) resolve_src; install_server ;;
  agent)
    die "独立常驻 Agent 架构已取消（见 docs/08-execution-architecture.md）。
  请改用：
    · 内网客户端机：bash install.sh --mode pull-client（仅 CLI，无常驻）
    · 被管服务器：  在控制中心里添加 SSH 主机（需要该机的 ssh key 已配置）"
    ;;
  pull-client|pull) resolve_src; install_pull_client ;;
  both)
    # 同机部署：服务端自己就能在本机执行，不再需要额外的本地 Agent
    resolve_src; install_server
    ;;
  ssh-host) ssh_host_hint ;;
  update-server) resolve_src; update_server ;;
  update-client|update-agent) resolve_src; update_pull_client ;;
  uninstall-server) uninstall_server $([[ "${PURGE:-0}" == 1 ]] && echo --purge) ;;
  uninstall-agent) uninstall_agent $([[ "${PURGE:-0}" == 1 ]] && echo --purge) ;;
  status) status_all ;;
  diag) diag_all ;;
  *) die "未知模式: $MODE（--help 查看用法）" ;;
esac
