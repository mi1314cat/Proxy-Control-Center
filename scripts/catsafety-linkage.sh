#!/usr/bin/env bash
# catsafety-linkage.sh — PCC 生态防火墙联动契约（参考实现 / 可 source）
#
# 用途：给 PCC/内核/Share-Service 的安装或运维脚本复用。
# 约定：
#   - owner 只能是：xray | mihomo | sing-box | hysteria2 | pcc | share-service
#   - catSafety 未安装：不报错、不阻断，打印一次提示，继续原逻辑
#   - 后端 ufw/nftables/iptables 由 catSafety 内部处理；调用侧不得直写后端
#   - SSH 端口由 catSafety 自动检测；调用侧不得写死
#
# 契约（catSafety v2）：
#   - 函数（source api.sh 后）：catsafety_open  <owner> <portspec...>
#                              catsafety_close <owner> <portspec...>
#   - CLI：catSafety port open  <owner> <port> --proto <tcp|udp|both>
#           catSafety port close <owner> <port> --proto <tcp|udp|both>
#
# 用法（source 后调用）：
#   . /path/to/catsafety-linkage.sh
#   catsafety_try_open  443 tcp xray
#   catsafety_try_close 443 tcp xray

_catsafety_detect() {
  command -v catSafety >/dev/null 2>&1 || [ -f /opt/catSafety/api.sh ]
}

_catsafety_load() {
  # api.sh 提供 catsafety_open/catsafety_close 等函数；存在则 source。
  if [ -f /opt/catSafety/api.sh ]; then
    # shellcheck disable=SC1091
    . /opt/catSafety/api.sh
  fi
}

_catsafety_hint_once() {
  if [ "${_CATSafety_HINTED:-0}" != "1" ]; then
    echo "[hint] catSafety not installed; skip firewall auto-open/close (continue)." >&2
    _CATSafety_HINTED=1
  fi
}

_catsafety_owner_ok() {
  case "${1:-}" in
    xray|mihomo|sing-box|hysteria2|pcc|share-service) return 0 ;;
    *) echo "[warn] invalid catsafety owner: ${1:-<empty>}" >&2; return 1 ;;
  esac
}

_catsafety_portspec() {
  # <port> <proto> -> portspec（v2 函数形态使用）
  local port="$1" proto="$2"
  case "$proto" in
    tcp|udp) printf '%s:%s\n' "$proto" "$port" ;;
    both|"") printf '%s\n' "$port" ;;
    *) printf '%s:%s\n' "$proto" "$port" ;;
  esac
}

# catsafety_try_open <port> [proto] [owner]
catsafety_try_open() {
  local port="${1:-}" proto="${2:-tcp}" owner="${3:-pcc}"
  [ -n "$port" ] || return 0
  _catsafety_owner_ok "$owner" || return 0
  if ! _catsafety_detect; then _catsafety_hint_once; return 0; fi
  _catsafety_load
  local portspec
  portspec="$(_catsafety_portspec "$port" "$proto")"
  if command -v catsafety_open >/dev/null 2>&1; then
    # v2: catsafety_open <owner> <portspec...>
    catsafety_open "$owner" "$portspec"
    return $?
  fi
  if command -v catSafety >/dev/null 2>&1; then
    # v2: catSafety port open <owner> <port> --proto <proto>
    catSafety port open "$owner" "$port" --proto "$proto"
    return $?
  fi
  _catsafety_hint_once
  return 0
}

# catsafety_try_close <port> [proto] [owner]
catsafety_try_close() {
  local port="${1:-}" proto="${2:-tcp}" owner="${3:-pcc}"
  [ -n "$port" ] || return 0
  _catsafety_owner_ok "$owner" || return 0
  if ! _catsafety_detect; then _catsafety_hint_once; return 0; fi
  _catsafety_load
  local portspec
  portspec="$(_catsafety_portspec "$port" "$proto")"
  if command -v catsafety_close >/dev/null 2>&1; then
    # v2: catsafety_close <owner> <portspec...>
    catsafety_close "$owner" "$portspec"
    return $?
  fi
  if command -v catSafety >/dev/null 2>&1; then
    # v2: catSafety port close <owner> <port> --proto <proto>
    catSafety port close "$owner" "$port" --proto "$proto"
    return $?
  fi
  _catsafety_hint_once
  return 0
}
