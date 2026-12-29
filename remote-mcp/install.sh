#!/bin/bash
# remote-mcp 一键安装：HTTPS MCP 远程执行服务（SSH 通道不可用时的绕行）
# 用法: bash install.sh [--public] [--port 8799] [--uninstall] [--status] [--rotate-token]
set -euo pipefail
DIR=/root/catmi/remote-mcp; PORT=8799; BIND=127.0.0.1; ACTION=install
RAW_BASE="https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/remote-mcp"
while [ $# -gt 0 ]; do case "$1" in
  --public) BIND=0.0.0.0;; --port) PORT="$2"; shift;;
  --uninstall) ACTION=uninstall;; --status) ACTION=status;;
  --rotate-token) ACTION=rotate;; *) echo "未知参数: $1" >&2; exit 2;;
esac; shift; done
[ "$(id -u)" = 0 ] || { echo "请用 root 运行"; exit 1; }

case "$ACTION" in
uninstall)
  systemctl disable --now remote-mcp 2>/dev/null || true
  rm -f /etc/systemd/system/remote-mcp.service; systemctl daemon-reload
  read -r -p "同时删除 $DIR（含 token/审计）? [y/N] " a
  [ "$a" = y ] && rm -rf "$DIR"
  echo "已卸载 remote-mcp"; exit 0;;
status)
  systemctl status remote-mcp --no-pager || true
  curl -s -m 5 "http://127.0.0.1:$PORT/health" || true; echo; exit 0;;
rotate)
  TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')
  python3 - "$TOKEN" <<'PY'
import json,sys
p="/root/catmi/remote-mcp/config.json"; c=json.load(open(p)); c["token"]=sys.argv[1]
json.dump(c,open(p,"w"),indent=1)
PY
  chmod 600 "$DIR/config.json"; systemctl restart remote-mcp
  echo "新 TOKEN（只显示一次，填入安全框，勿发聊天）: $TOKEN"; exit 0;;
esac

# 依赖检查
command -v python3 >/dev/null || { apt-get update -qq && apt-get install -y -qq python3 curl; }
command -v curl >/dev/null || apt-get install -y -qq curl
mkdir -p "$DIR/bin"
# 获取服务端：本地同目录优先，否则从 GitHub raw 拉取
SRC="$(dirname "$0")/bin/remote_mcp_server.py"
if [ -f "$SRC" ]; then cp "$SRC" "$DIR/bin/"
else curl -fsSL "$RAW_BASE/bin/remote_mcp_server.py" -o "$DIR/bin/remote_mcp_server.py"; fi
python3 -m py_compile "$DIR/bin/remote_mcp_server.py"

NEW_TOKEN=""
if [ ! -f "$DIR/config.json" ]; then
  NEW_TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')
  BIND="$BIND" PORT="$PORT" python3 - "$NEW_TOKEN" <<'PY'
import json,os,sys
cfg={"bind":os.environ["BIND"],"port":int(os.environ["PORT"]),"token":sys.argv[1],
 "allow_prefixes":["hostname","whoami","uptime","df","free","systemctl status",
  "systemctl restart pcc","systemctl restart remote-mcp","curl -s http://127.0.0.1",
  "ls","cat /root/catmi","tar","python3","bash /root/catmi","sha256sum"],
 "audit_log":"/root/catmi/remote-mcp/audit.log"}
json.dump(cfg,open("/root/catmi/remote-mcp/config.json","w"),indent=1)
PY
  chmod 600 "$DIR/config.json"
fi

cat > /etc/systemd/system/remote-mcp.service <<UNIT
[Unit]
Description=Remote MCP exec service
After=network.target
[Service]
Environment=REMOTE_MCP_CONFIG=$DIR/config.json
ExecStart=/usr/bin/python3 $DIR/bin/remote_mcp_server.py
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload; systemctl enable --now remote-mcp

# 防火墙：仅 --public 时放行，并强提示 TLS
if [ "$BIND" = "0.0.0.0" ] && command -v ufw >/dev/null; then ufw allow "$PORT/tcp" >/dev/null || true; fi

sleep 1
HEALTH=$(curl -s -m 5 "http://127.0.0.1:$PORT/health" || echo FAIL)
IP=$(curl -s -m 5 https://api.ipify.org || hostname -I | awk '{print $1}')
echo "================ remote-mcp 安装结果 ================"
echo "health: $HEALTH"
echo "监听: $BIND:$PORT  目录: $DIR  服务: systemctl status remote-mcp"
if [ -n "$NEW_TOKEN" ]; then
  echo "TOKEN（只显示这一次！复制填入 Muse 安全框，勿发普通聊天）:"
  echo "$NEW_TOKEN"
else echo "TOKEN: 沿用已有 config.json（轮换: bash install.sh --rotate-token）"; fi
echo "连接地址（二选一）:"
echo "  A. Argo 隧道（推荐）: cloudflared tunnel --url http://127.0.0.1:$PORT"
echo "     或 named 隧道子域名指向 127.0.0.1:$PORT，得到 https://<域名>/mcp"
echo "  B. 公网直连（须 TLS 反代）: https://$IP:$PORT/mcp（裸 HTTP 明文禁止传 token）"
echo "把上面 https 地址 + TOKEN 一起填入安全框即可远程。卸载: bash install.sh --uninstall"
echo "====================================================="
