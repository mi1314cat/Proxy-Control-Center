#!/usr/bin/env bash
# 把 PCC 的规范版 cert_preflight.py 同步到三个内核仓库（字节级一致）。
# 用法: bash scripts/sync_cert_preflight.sh [kernel-projects 根]
# 说明: 内核需要离线可用，所以 vendored 一份；规则只能改规范源，再跑本脚本。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PCC_ROOT="$(cd "$HERE/.." && pwd)"
SRC="$PCC_ROOT/server/pcc/cert_preflight.py"
WS="${1:-$PCC_ROOT/../../kernel-projects}"

[[ -f "$SRC" ]] || { echo "缺少规范源: $SRC" >&2; exit 1; }
[[ -d "$WS" ]] || { echo "找不到内核工作区: $WS" >&2; exit 1; }

targets=(
  "$WS/xray--core/conf/lib/cert_preflight.py"
  "$WS/mihomo--core/src/lib/cert_preflight.py"
  "$WS/sing-box-core/src/conf/cert_preflight.py"
)
for dst in "${targets[@]}"; do
  [[ -d "$(dirname "$dst")" ]] || { echo "缺少目录: $(dirname "$dst")" >&2; exit 1; }
  install -m 0644 "$SRC" "$dst"
  echo "synced: $dst"
done
