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
[ "$(id -u)" = 0 ] || { echo "需要 root" >&2; exit 1; }

SRC="$(cd "$(dirname "$0")" && pwd)"
if [ ! -d "$SRC/pcc2" ]; then
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  curl -fsSL https://codeload.github.com/mi1314cat/Proxy-Control-Center/tar.gz/refs/heads/main \
    | tar -xz -C "$TMP" --strip-components=1
  SRC="$TMP"
fi
mkdir -p "$ROOT" /var/lib/proxy-control-center /etc/proxy-control-center
rm -rf "$ROOT/pcc2" "$ROOT/server"
cp -r "$SRC/pcc2" "$ROOT/pcc2"
mkdir -p "$ROOT/server"; cp "$SRC/server/main.py" "$ROOT/server/main.py"
cp "$SRC/install.sh" "$ROOT/install.sh" 2>/dev/null || true
cp "$SRC/VERSION" "$ROOT/VERSION" 2>/dev/null || echo 2.0.0 > "$ROOT/VERSION"
printf 'role=%s\nversion=2.0.0\n' "$ROLE" > "$ROOT/BUILD_INFO"
cat > /etc/proxy-control-center/$ROLE.env <<EOF
PCC_ROLE=$ROLE
PCC_PORT=$PORT
PCC_BIND=0.0.0.0
PCC_STATE_DIR=/var/lib/proxy-control-center
EOF
chmod 600 /etc/proxy-control-center/$ROLE.env
cat > /etc/systemd/system/$UNIT.service <<EOF
[Unit]
Description=PCC 统一管理 v2 ($ROLE)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
ExecStart=/usr/bin/python3 $ROOT/server/main.py serve
EnvironmentFile=/etc/proxy-control-center/$ROLE.env
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF
cat > /usr/local/bin/pcc <<EOF
#!/usr/bin/env bash
export PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=/var/lib/proxy-control-center
exec python3 $ROOT/server/main.py "\$@"
EOF
chmod +x /usr/local/bin/pcc
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1 || true
INIT_OUT="$(PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=/var/lib/proxy-control-center \
  python3 "$ROOT/server/main.py" init)"
systemctl restart "$UNIT"
for i in $(seq 1 20); do
  curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break
  sleep 0.5
done
curl -fsS "http://127.0.0.1:$PORT/api/health"; echo
IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
echo "PCC v2 $ROLE 已启动: http://$IP:$PORT  用户名 admin"
echo "$INIT_OUT"
echo "终端面板: pcc    非交互: pcc projects|status <项目>|four install --dry-run"
