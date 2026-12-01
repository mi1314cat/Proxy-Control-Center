#!/usr/bin/env bash
# 清理测试部署。默认保留数据库；--purge 连数据一起删。
# 这个脚本只删本项目装的东西，不碰四个代理内核与分享服务。
set -uo pipefail

PURGE=0
[[ "${1:-}" == "--purge" ]] && PURGE=1

SRV_ROOT="${PCC_ROOT:-/opt/proxy-control-center}"
AGT_ROOT="${PCC_AGENT_PREFIX:-/opt/proxy-control-center-agent}"
DATA_DIR="${PCC_DATA_DIR:-/var/lib/proxy-control-center}"
ETC_DIR="${PCC_ETC_DIR:-/etc/proxy-control-center}"
AGT_ETC="${PCC_AGENT_ETC:-/etc/proxy-control-center-agent}"
AGT_STATE="${PCC_AGENT_STATE:-/var/lib/proxy-control-center-agent}"

if [[ -t 1 ]]; then G=$'\033[38;5;78m'; Y=$'\033[38;5;214m'; R=$'\033[0m'; D=$'\033[2m'; E=$'\033[38;5;203m'; else
  G=""; Y=""; R=""; D=""; E=""; fi
ok() { printf '%s[完成]%s %s\n' "$G" "$R" "$*"; }
info() { printf '%s[信息]%s %s\n' "$Y" "$R" "$*"; }
die() { printf '%s[错误]%s %s\n' "$E" "$R" "$*" >&2; exit 1; }

[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "需要 root"

echo "将要删除："
echo "  单元   : pcc-server.service（+ 旧架构残留 pcc-agent.service）"
echo "  程序   : $SRV_ROOT  $AGT_ROOT"
echo "  凭据   : $AGT_ETC"
[[ $PURGE -eq 1 ]] && echo "  ${E}$DATA_DIR  $ETC_DIR  $AGT_STATE （--purge）$R"
echo
echo "不会触碰：四个代理内核、/etc/hysteria、/var/lib/proxy-share-service、证书"
echo
read -r -p "确认继续？[y/N] " a || true
[[ "$a" =~ ^[Yy]$ ]] || { info "已取消"; exit 0; }

systemctl stop pcc-server pcc-agent 2>/dev/null || true   # pcc-agent 仅清理旧架构残留
systemctl disable pcc-server pcc-agent 2>/dev/null || true
rm -f /etc/systemd/system/pcc-server.service /etc/systemd/system/pcc-agent.service
systemctl daemon-reload

if [[ -f "$ETC_DIR/DEPLOY-TAGS" ]]; then
  info "本机部署标记："; sed 's/^/    /' "$ETC_DIR/DEPLOY-TAGS"
fi

rm -rf "$SRV_ROOT" "$AGT_ROOT" "$AGT_ETC"
rm -f /usr/local/bin/proxyctl

if [[ $PURGE -eq 1 ]]; then
  rm -rf "$DATA_DIR" "$ETC_DIR" "$AGT_STATE"
  ok "已完全删除（含数据库与配置）"
else
  ok "已删除程序与单元；数据库保留在 $DATA_DIR"
  echo "  ${D}如需彻底清理：bash $0 --purge${R}"
fi

echo
echo "以下内容需要人工确认后再手动处理："
echo "  1. 测试期临时放行的防火墙端口（本项目不会自动改防火墙）："
echo "     ufw status numbered | grep -E 'pcc|18788'"
echo "  2. 测试用的 SSH 隧道单元（例如 pcc-test-tunnel.service）"
echo "  3. /root/pcc-test、/root/pcc-new 等临时目录"
echo "  4. 若曾在某主机上手动作业，检查 /var/lib/proxy-control-center-agent/backups/ 是否需要保留"
echo
echo "  四个代理内核与分享服务完全未受影响。"
