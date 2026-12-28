#!/usr/bin/env bash
# PCC v2 one-click installer. Only management: installs PCC itself;
# kernels are installed later from the panel via their own installers.
set -euo pipefail
ROLE="${1:-}"
if [ -z "$ROLE" ]; then
  if [ -t 0 ]; then
    echo "PCC 统一管理 v2"; echo " 1) 服务端"; echo " 2) 客户端"; echo " 0) 退出"
    read -rp "选择: " c
    case "$c" in 1) ROLE=server;; 2) ROLE=client;; 0) exit 0;; *) echo "无效选择" >&2; exit 2;; esac
  else
    echo "用法: install.sh server|client" >&2; exit 2
  fi
fi
case "$ROLE" in server) PORT=8788; ROOT=/opt/proxy-control-center; UNIT=pcc-server;;
  client) PORT=8789; ROOT=/opt/proxy-control-center-client; UNIT=pcc-client;;
  *) echo "角色只能 server|client" >&2; exit 2;; esac
# 隔离/测试覆盖（默认与生产一致）
PORT="${PCC_INSTALL_PORT:-$PORT}"
ROOT="${PCC_INSTALL_ROOT:-$ROOT}"
UNIT="${PCC_INSTALL_UNIT:-$UNIT}"
STATE_DIR="${PCC_STATE_DIR:-/var/lib/proxy-control-center}"
ETC_DIR="${PCC_ETC_DIR:-/etc/proxy-control-center}"
UNIT_DIR="${PCC_UNIT_DIR:-/etc/systemd/system}"
BIN_PATH="${PCC_BIN_PATH:-/usr/local/bin/pcc}"
[ "$(id -u)" = 0 ] || { echo "需要 root" >&2; exit 1; }

# 下载先尊重代理、失败直连重试：失效的 http_proxy 不能让一键装不上。
dl_tarball() { # <dest-dir>; each attempt extracts into a fresh dir so
  # a partial first download can never mix with the retry.
  local url="https://codeload.github.com/mi1314cat/Proxy-Control-Center/tar.gz/refs/heads/main"
  local attempt
  for attempt in curl curl-noproxy wget wget-noproxy; do
    local td; td="$(mktemp -d)"
    case "$attempt" in
      curl) command -v curl >/dev/null 2>&1 && curl -fsSL --max-time 180 "$url" 2>/dev/null | tar -xz -C "$td" --strip-components=1 2>/dev/null ;;
      curl-noproxy) command -v curl >/dev/null 2>&1 && curl -fsSL --noproxy '*' --max-time 180 "$url" 2>/dev/null | tar -xz -C "$td" --strip-components=1 2>/dev/null ;;
      wget) command -v wget >/dev/null 2>&1 && wget -qO- --timeout=180 "$url" 2>/dev/null | tar -xz -C "$td" --strip-components=1 2>/dev/null ;;
      wget-noproxy) command -v wget >/dev/null 2>&1 && wget -qO- --no-proxy --timeout=180 "$url" 2>/dev/null | tar -xz -C "$td" --strip-components=1 2>/dev/null ;;
    esac
    if [ -s "$td/pcc2/core.py" ]; then cp -a "$td/." "$1/"; rm -rf "$td"; return 0; fi
    rm -rf "$td"
  done
  return 1
}

SRC="$(cd "$(dirname "$0")" 2>/dev/null && pwd || echo /nonexistent)"
# 旧缓存教训：本地目录（已安装目录/旧解压包）照装只会装回旧文件。
# 默认永远拉远端最新；下载失败才回落本地源码并明示。开发调试本地
# 改动用 PCC_USE_LOCAL_SRC=1。
if [ "${PCC_USE_LOCAL_SRC:-}" = 1 ] && [ -d "$SRC/pcc2" ]; then
  echo "PCC_USE_LOCAL_SRC=1：使用本地源码 $SRC"
else
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  if dl_tarball "$TMP"; then
    SRC="$TMP"
  elif [ -d "$SRC/pcc2" ]; then
    echo "警告：下载远端失败，回落本地源码 $SRC（可能是旧版）" >&2
  else
    echo "下载 PCC 仓库失败" >&2; exit 1
  fi
fi
# 启动前校验：源完整且语法过关才动现网。
for f in pcc2/server.py pcc2/core.py pcc2/cli.py pcc2/proxy_switch.py pcc2/web.html server/main.py; do
  [ -s "$SRC/$f" ] || { echo "源文件缺失: $f，拒绝安装" >&2; exit 1; }
done
python3 -m py_compile "$SRC/pcc2/server.py" "$SRC/pcc2/core.py" "$SRC/pcc2/cli.py" \
  "$SRC/pcc2/proxy_switch.py" "$SRC/server/main.py" \
  || { echo "源码语法校验失败，拒绝安装" >&2; exit 1; }

mkdir -p "$ROOT" "$STATE_DIR" "$ETC_DIR" "$UNIT_DIR"
# 备份旧代码，健康检查失败自动回滚（更新不重启/装坏无回滚是 SB 同类坑）。
BACKUP=""
if [ -d "$ROOT/pcc2" ]; then
  BACKUP="$(mktemp -d)"
  cp -r "$ROOT/pcc2" "$BACKUP/pcc2"
  [ -d "$ROOT/server" ] && cp -r "$ROOT/server" "$BACKUP/server" || true
  [ -f "$ETC_DIR/$ROLE.env" ] && cp "$ETC_DIR/$ROLE.env" "$BACKUP/role.env" || true
  [ -f "$UNIT_DIR/$UNIT.service" ] && cp "$UNIT_DIR/$UNIT.service" "$BACKUP/unit.service" || true
  [ -f "$BIN_PATH" ] && cp "$BIN_PATH" "$BACKUP/pcc-bin" || true
  [ -f "$ROOT/VERSION" ] && cp "$ROOT/VERSION" "$BACKUP/VERSION" || true
fi
rm -rf "$ROOT/pcc2" "$ROOT/server"
cp -r "$SRC/pcc2" "$ROOT/pcc2"
mkdir -p "$ROOT/server"; cp "$SRC/server/main.py" "$ROOT/server/main.py"
cp "$SRC/install.sh" "$ROOT/install.sh" 2>/dev/null || true
cp "$SRC/VERSION" "$ROOT/VERSION" 2>/dev/null \
  || sed -n 's/^VERSION = "\(.*\)"/\1/p' "$SRC/pcc2/core.py" > "$ROOT/VERSION"
printf 'role=%s\nversion=%s\n' "$ROLE" "$(cat "$ROOT/VERSION")" > "$ROOT/BUILD_INFO"
# 保留旧 env 里的未知键（如 PCC_TELEGRAM_TOKEN），不静默丢配置。
OLD_ENV=""
[ -f "$ETC_DIR/$ROLE.env" ] && OLD_ENV="$(grep -Ev '^(PCC_ROLE|PCC_PORT|PCC_BIND|PCC_STATE_DIR)=' "$ETC_DIR/$ROLE.env" || true)"
cat > "$ETC_DIR/$ROLE.env" <<EOF
PCC_ROLE=$ROLE
PCC_PORT=$PORT
PCC_BIND=0.0.0.0
PCC_STATE_DIR=$STATE_DIR
EOF
[ -n "$OLD_ENV" ] && printf '%s\n' "$OLD_ENV" >> "$ETC_DIR/$ROLE.env"
chmod 600 "$ETC_DIR/$ROLE.env"
cat > "$UNIT_DIR/$UNIT.service" <<EOF
[Unit]
Description=PCC 统一管理 v2 ($ROLE)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
ExecStart=/usr/bin/python3 $ROOT/server/main.py serve
EnvironmentFile=$ETC_DIR/$ROLE.env
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF
cat > "$BIN_PATH" <<EOF
#!/usr/bin/env bash
export PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=$STATE_DIR
exec python3 $ROOT/server/main.py "\$@"
EOF
chmod +x "$BIN_PATH"
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1 || true
INIT_OUT="$(PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=$STATE_DIR \
  python3 "$ROOT/server/main.py" init)"
systemctl restart "$UNIT"
HEALTH=""
for i in $(seq 1 20); do
  # 校验内容而非仅有响应：端口被别的程序占着时不能假成功。
  H="$(curl -fsS --noproxy '*' --max-time 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null || true)"
  case "$H" in *'"ok": true'*'"role": "'"$ROLE"'"'*) HEALTH="$H"; break;; esac
  sleep 0.5
done
if [ -z "$HEALTH" ]; then
  echo "PCC 健康检查失败" >&2
  if [ -n "$BACKUP" ]; then
    echo "回滚旧版代码并重启" >&2
    rm -rf "$ROOT/pcc2" "$ROOT/server"
    cp -r "$BACKUP/pcc2" "$ROOT/pcc2"
    [ -d "$BACKUP/server" ] && cp -r "$BACKUP/server" "$ROOT/server" || true
    [ -f "$BACKUP/role.env" ] && cp "$BACKUP/role.env" "$ETC_DIR/$ROLE.env" || true
    [ -f "$BACKUP/unit.service" ] && cp "$BACKUP/unit.service" "$UNIT_DIR/$UNIT.service" || true
    [ -f "$BACKUP/pcc-bin" ] && cp "$BACKUP/pcc-bin" "$BIN_PATH" || true
    [ -f "$BACKUP/VERSION" ] && cp "$BACKUP/VERSION" "$ROOT/VERSION" || true
    systemctl daemon-reload || true
    systemctl restart "$UNIT" || true
  fi
  exit 1
fi
[ -n "$BACKUP" ] && rm -rf "$BACKUP"
echo "$HEALTH"
# 产物地址必须是本机公网 IP：先直连探测（走代理会拿到代理出口 IP），
# 失败再走代理，最后网卡地址；绝不打印 127.0.0.1 当入口。
IP="$(curl -fsS --noproxy '*' --max-time 5 https://api.ipify.org 2>/dev/null \
  || curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null \
  || hostname -I | awk '{print $1}')"
echo "PCC v2 $ROLE 已启动: http://$IP:$PORT  用户名 admin"
echo "$INIT_OUT"
echo "终端面板: pcc    非交互: pcc projects|status <项目>|four install --dry-run"
echo "出网代理切换（客户端）: pcc proxy use <端口>|off|status|doctor|speedtest <端口>"
