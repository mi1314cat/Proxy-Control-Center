#!/usr/bin/env bash
# =============================================================================
# 仓库总检查（提交前跑这一个）
#
# 两道**阻断**门禁 + 两类**提示**，分得很清楚：
#
#   阻断（错了就不许提交）：
#     1. 隐私门禁        scripts/check_no_env_leak.py
#     2. 文案门禁        scripts/check_ui_copy.py
#     3. 一致性检查器自测 tests/test_panel_parity.py（保证"检查器"本身没坏）
#
#   提示（只 warn，不拦提交）：
#     4. 面板一致性      scripts/check_panel_parity.py → panel-parity.md
#        终端菜单文案变动频繁（改个措辞就"漂移"），所以默认**不阻断**；
#        要拿它当门禁就跑 `--strict`。
#     5. 常驻小字体检    scripts/check_ui_density.py（只统计，不判定）
#
# 为什么面板一致性默认不阻断，测试却必须阻断：
#   漂移的**判定**有粗糙成分（尤其终端菜单对照），当门禁会天天误报；
#   但"检查器自己会不会漏报三种漂移"是可以精确断言的，那部分放在
#   tests/test_panel_parity.py 里，任何一处坏掉都直接失败。
#
# 用法：
#   bash scripts/check_all.sh             # 阻断项失败 → 退出 1；漂移只 warn
#   bash scripts/check_all.sh --strict    # 漂移也当失败
#   bash scripts/check_all.sh --quiet     # 只打每个检查的结论行
# =============================================================================
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2
PY="${PYTHON:-python3}"

STRICT=0
QUIET=0
for arg in "$@"; do
    case "$arg" in
        --strict) STRICT=1 ;;
        --quiet)  QUIET=1 ;;
        -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "未知参数: $arg（可用 --strict / --quiet）" >&2; exit 2 ;;
    esac
done

fails=0
warns=0

_block() {                                  # $1=名字  $2...=命令
    local name="$1"; shift
    local out rc
    out="$("$@" 2>&1)"; rc=$?
    if (( rc == 0 )); then
        echo "[ok]   $name"
        (( QUIET )) || printf '%s\n' "$out" | tail -n 5 | sed 's/^/       /'
    else
        echo "[FAIL] $name（退出码 $rc）"
        printf '%s\n' "$out" | tail -n 40 | sed 's/^/       /'
        fails=$((fails + 1))
    fi
}

_warn() {                                   # 同上，但只记提示
    local name="$1"; shift
    local out rc
    out="$("$@" 2>&1)"; rc=$?
    if (( rc == 0 )); then
        echo "[ok]   $name"
        (( QUIET )) || printf '%s\n' "$out" | tail -n 5 | sed 's/^/       /'
    else
        echo "[warn] $name（退出码 $rc，不阻断）"
        printf '%s\n' "$out" | tail -n 25 | sed 's/^/       /'
        warns=$((warns + 1))
    fi
}

echo "== PCC 总检查 =="

_block "隐私门禁（真实 IP/域名/IPv6 不得进仓库）" \
    "$PY" scripts/check_no_env_leak.py
_block "文案门禁（用户可见文案口径）" \
    "$PY" scripts/check_ui_copy.py
_block "面板一致性检查器自测（三种漂移必须报出来）" \
    "$PY" -m unittest tests.test_panel_parity

if (( STRICT )); then
    _block "面板一致性（终端 ↔ Web ↔ kctl）" \
        "$PY" scripts/check_panel_parity.py --quiet
else
    _warn "面板一致性（终端 ↔ Web ↔ kctl）" \
        "$PY" scripts/check_panel_parity.py --quiet
fi

_warn "常驻小字体检（只统计，不判定）" \
    "$PY" scripts/check_ui_density.py

echo
if (( fails > 0 )); then
    echo "结果: 阻断项 $fails 个失败，提示 $warns 个（详见上面输出）"
    exit 1
fi
if (( STRICT )) && (( warns > 0 )); then
    echo "结果: 阻断项全过；--strict 下 $warns 个提示也算失败"
    exit 1
fi
echo "结果: 阻断项全过（提示 $warns 个，不阻断）"
exit 0
