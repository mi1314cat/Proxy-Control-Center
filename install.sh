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
dl_tarball() { # <dest-dir>
  local url="https://codeload.github.com/mi1314cat/Proxy-Control-Center/tar.gz/refs/heads/main"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 180 "$url" 2>/dev/null | tar -xz -C "$1" --strip-components=1 2>/dev/null && return 0
    curl -fsSL --noproxy '*' --max-time 180 "$url" 2>/dev/null | tar -xz -C "$1" --strip-components=1 2>/dev/null && return 0
  fi
  if command -v wget >/dev/null 2>&1; then
    wget -qO- --timeout=180 "$url" 2>/dev/null | tar -xz -C "$1" --strip-components=1 2>/dev/null && return 0
    wget -qO- --no-proxy --timeout=180 "$url" 2>/dev/null | tar -xz -C "$1" --strip-components=1 2>/dev/null && return 0
  fi
  return 1
}

SRC="$(cd "$(dirname "$0")" && pwd)"
# 从已安装目录运行 = 旧缓存，照装只会装回旧文件；强制拉远端。
if [ ! -d "$SRC/pcc2" ] || [ "$SRC" = "$ROOT" ]; then
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  dl_tarball "$TMP" || { echo "下载 PCC 仓库失败" >&2; exit 1; }
  SRC="$TMP"
fi
# 启动前校验：源完整且语法过关才动现网。
for f in pcc2/server.py pcc2/core.py pcc2/cli.py pcc2/web.html server/main.py; do
  [ -s "$SRC/$f" ] || { echo "源文件缺失: $f，拒绝安装" >&2; exit 1; }
done
python3 -m py_compile "$SRC/pcc2/server.py" "$SRC/pcc2/core.py" "$SRC/pcc2/cli.py" \
  "$SRC/server/main.py" || { echo "源码语法校验失败，拒绝安装" >&2; exit 1; }

mkdir -p "$ROOT" "$STATE_DIR" "$ETC_DIR" "$UNIT_DIR"
# 备份旧代码，健康检查失败自动回滚（更新不重启/装坏无回滚是 SB 同类坑）。
BACKUP=""
if [ -d "$ROOT/pcc2" ]; then
  BACKUP="$(mktemp -d)"
  cp -r "$ROOT/pcc2" "$BACKUP/pcc2"
  [ -d "$ROOT/server" ] && cp -r "$ROOT/server" "$BACKUP/server" || true
fi
rm -rf "$ROOT/pcc2" "$ROOT/server"
cp -r "$SRC/pcc2" "$ROOT/pcc2"
mkdir -p "$ROOT/server"; cp "$SRC/server/main.py" "$ROOT/server/main.py"
cp "$SRC/install.sh" "$ROOT/install.sh" 2>/dev/null || true
cp "$SRC/VERSION" "$ROOT/VERSION" 2>/dev/null || echo 2.0.1 > "$ROOT/VERSION"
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
  HEALTH="$(curl -fsS --noproxy '*' --max-time 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null)" && break
  sleep 0.5
done
if [ -z "$HEALTH" ]; then
  echo "PCC 健康检查失败" >&2
  if [ -n "$BACKUP" ]; then
    echo "回滚旧版代码并重启" >&2
    rm -rf "$ROOT/pcc2" "$ROOT/server"
    cp -r "$BACKUP/pcc2" "$ROOT/pcc2"
    [ -d "$BACKUP/server" ] && cp -r "$BACKUP/server" "$ROOT/server" || true
    systemctl restart "$UNIT" || true
  fi
  exit 1
fi
[ -n "$BACKUP" ] && rm -rf "$BACKUP"
echo "$HEALTH"
IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null \
  || curl -fsS --noproxy '*' --max-time 5 https://api.ipify.org 2>/dev/null \
  || hostname -I | awk '{print $1}')"
echo "PCC v2 $ROLE 已启动: http://$IP:$PORT  用户名 admin"
echo "$INIT_OUT"
echo "终端面板: pcc    非交互: pcc projects|status <项目>|four install --dry-run"
