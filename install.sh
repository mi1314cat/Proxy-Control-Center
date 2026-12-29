#!/usr/bin/env bash
# PCC v2 one-click installer. Only management: installs PCC itself;
# kernels are installed later from the panel via their own installers.
#
# 统一布局（/root/catmi 方案，CATMI_ROOT 可改根）：
#   服务端 /root/catmi/pcc/server/{pcc2,server,etc,state,bin/pcc}  端口 8788
#   客户端 /root/catmi/pcc/client/{pcc2,server,etc,state,bin/pcc}  端口 8789
#   systemd 单元仍在 /etc/systemd/system/{pcc-server,pcc-client}.service
#   命令软链 /usr/local/bin/pcc 与 /usr/local/bin/pcc-{server,client}
#   旧路径 /opt/proxy-control-center(-client)、/etc/proxy-control-center、
#   /var/lib/proxy-control-center 更新时迁移（管理员登录原样保留）+ 软链兼容。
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
case "$ROLE" in server) PORT=8788; UNIT=pcc-server; LEGACY_ROOT=/opt/proxy-control-center;;
  client) PORT=8789; UNIT=pcc-client; LEGACY_ROOT=/opt/proxy-control-center-client;;
  *) echo "角色只能 server|client" >&2; exit 2;; esac
CATMI_ROOT="${CATMI_ROOT:-/root/catmi}"
# 隔离/测试覆盖（默认与生产一致）
PORT="${PCC_INSTALL_PORT:-$PORT}"
ROOT="${PCC_INSTALL_ROOT:-$CATMI_ROOT/pcc/$ROLE}"
UNIT="${PCC_INSTALL_UNIT:-$UNIT}"
STATE_DIR="${PCC_STATE_DIR:-$ROOT/state}"
ETC_DIR="${PCC_ETC_DIR:-$ROOT/etc}"
UNIT_DIR="${PCC_UNIT_DIR:-/etc/systemd/system}"
BIN_PATH="${PCC_BIN_PATH:-/usr/local/bin/pcc}"
LEGACY_ROOT="${PCC_LEGACY_ROOT:-$LEGACY_ROOT}"
LEGACY_ETC="${PCC_LEGACY_ETC:-/etc/proxy-control-center}"
LEGACY_STATE="${PCC_LEGACY_STATE:-/var/lib/proxy-control-center}"
# 旧布局迁移只在默认布局时自动做；隔离覆盖绝不碰真实旧路径，
# 测试可用 PCC_MIGRATE_LEGACY=1 + PCC_LEGACY_* 指到临时树验证。
if [ -n "${PCC_MIGRATE_LEGACY:-}" ]; then
  DO_MIGRATE="$PCC_MIGRATE_LEGACY"
elif [ "$CATMI_ROOT" = "/root/catmi" ] && [ "$ROOT" = "$CATMI_ROOT/pcc/$ROLE" ] \
     && [ "$STATE_DIR" = "$ROOT/state" ] && [ "$ETC_DIR" = "$ROOT/etc" ]; then
  DO_MIGRATE=1
else
  DO_MIGRATE=0
fi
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
for f in pcc2/server.py pcc2/core.py pcc2/cli.py pcc2/proxy_switch.py pcc2/oplog.py pcc2/web.html pcc2/login.html server/main.py; do
  [ -s "$SRC/$f" ] || { echo "源文件缺失: $f，拒绝安装" >&2; exit 1; }
done
python3 -m py_compile "$SRC/pcc2/server.py" "$SRC/pcc2/core.py" "$SRC/pcc2/cli.py" \
  "$SRC/pcc2/proxy_switch.py" "$SRC/pcc2/oplog.py" "$SRC/server/main.py" \
  || { echo "源码语法校验失败，拒绝安装" >&2; exit 1; }

# ============================================================
# 旧布局迁移 → $CATMI_ROOT/pcc/$ROLE（管理员登录/状态原样保留）
# 冲突（新旧两边都有且不同）在动任何文件之前中止。
# ============================================================
migrate_conflict() { # <legacy-file> <target-file>
  if [ -f "$1" ] && [ -f "$2" ] && ! cmp -s "$1" "$2"; then
    echo "迁移冲突: $1 与 $2 内容不同，中止（请人工确认保留哪份登录态）" >&2
    exit 1
  fi
}
migrate_dir() { # <legacy> <target> <label>：整目录迁移 + 旧路径软链
  local legacy="$1" target="$2" label="$3"
  [ "$legacy" != "$target" ] || return 0
  if [ -L "$legacy" ]; then
    if [ "$(readlink -f "$legacy" 2>/dev/null)" = "$(readlink -f "$target" 2>/dev/null)" ]; then
      echo "$label: $legacy 已是软链 → $target"; return 0
    fi
    echo "警告: $label 旧路径 $legacy 是指向别处的软链，保留不动" >&2; return 0
  fi
  if [ -d "$legacy" ]; then
    mkdir -p "$(dirname "$target")"
    if [ ! -e "$target" ]; then
      mv "$legacy" "$target"; echo "$label: 已迁移 $legacy → $target"
    else
      cp -a -n "$legacy/." "$target/"; rm -rf "$legacy"
      echo "$label: 已合并迁移 $legacy → $target"
    fi
  fi
  mkdir -p "$target" "$(dirname "$legacy")"
  ln -sfn "$target" "$legacy"
  echo "$label: 旧路径软链 $legacy → $target"
}
do_migrate_legacy() {
  [ "$DO_MIGRATE" = 1 ] || return 0
  echo "旧布局迁移到 $ROOT（登录态原样保留）"
  # 预检冲突：env / 管理员状态 / v1 数据库
  migrate_conflict "$LEGACY_ETC/$ROLE.env" "$ETC_DIR/$ROLE.env"
  migrate_conflict "$LEGACY_STATE/pcc2.json" "$STATE_DIR/pcc2.json"
  migrate_conflict "$LEGACY_STATE/pcc.db" "$STATE_DIR/pcc.db"
  # 迁移瞬间停服务：运行中进程按旧路径写状态会把旧目录重新建出来。
  # 后面安装流程会 restart 并健康检查，失败走回滚重启。
  if command -v systemctl >/dev/null 2>&1 \
     && systemctl is-active --quiet "$UNIT" 2>/dev/null; then
    systemctl stop "$UNIT" || true
    echo "已暂停 $UNIT 进行迁移（装完自动重启）"
  fi
  migrate_dir "$LEGACY_ROOT" "$ROOT" "代码"
  # etc 按角色文件迁移：另一角色的 env 还在旧目录时不能整目录搬走
  mkdir -p "$ETC_DIR"
  if [ -f "$LEGACY_ETC/$ROLE.env" ] && [ ! -L "$LEGACY_ETC" ]; then
    [ -f "$ETC_DIR/$ROLE.env" ] || mv "$LEGACY_ETC/$ROLE.env" "$ETC_DIR/$ROLE.env"
    echo "配置: 已迁移 $LEGACY_ETC/$ROLE.env → $ETC_DIR/$ROLE.env"
  elif [ -L "$LEGACY_ETC" ] && [ -f "$LEGACY_ETC/$ROLE.env" ] \
       && [ "$(readlink -f "$LEGACY_ETC")" != "$(readlink -f "$ETC_DIR")" ]; then
    # 旧 etc 软链指向另一角色 etc 且里面有本角色 env：只取走本角色文件
    [ -f "$ETC_DIR/$ROLE.env" ] || mv "$LEGACY_ETC/$ROLE.env" "$ETC_DIR/$ROLE.env"
    echo "配置: 已迁移 $ROLE.env → $ETC_DIR/$ROLE.env"
  fi
  if [ -d "$LEGACY_ETC" ] && [ ! -L "$LEGACY_ETC" ] \
     && [ -z "$(ls -A "$LEGACY_ETC" 2>/dev/null)" ]; then
    rmdir "$LEGACY_ETC"; ln -sfn "$ETC_DIR" "$LEGACY_ETC"
    echo "配置: 旧路径软链 $LEGACY_ETC → $ETC_DIR"
  elif [ ! -e "$LEGACY_ETC" ] && [ ! -L "$LEGACY_ETC" ]; then
    mkdir -p "$(dirname "$LEGACY_ETC")"; ln -sfn "$ETC_DIR" "$LEGACY_ETC"
    echo "配置: 旧路径软链 $LEGACY_ETC → $ETC_DIR"
  elif [ -d "$LEGACY_ETC" ] && [ ! -L "$LEGACY_ETC" ]; then
    echo "配置: $LEGACY_ETC 仍有其他文件，保留真实目录（本角色 env 已在 $ETC_DIR）"
  fi
  migrate_dir "$LEGACY_STATE" "$STATE_DIR" "状态/登录"
}
do_migrate_legacy

mkdir -p "$ROOT" "$STATE_DIR" "$ETC_DIR" "$UNIT_DIR" "$(dirname "$BIN_PATH")"
# 统一根权限：catmi 0751（o+x 穿透，其它项目服务用户需穿过；0750 掐死 xray landing），pcc/角色根 0750，etc/state 0700
if [ "$ROOT" = "$CATMI_ROOT/pcc/$ROLE" ]; then
  mkdir -p "$CATMI_ROOT/pcc" 2>/dev/null || true
  chmod 0751 "$CATMI_ROOT" 2>/dev/null || true
  chmod 0750 "$CATMI_ROOT/pcc" 2>/dev/null || true
fi
chmod 0750 "$ROOT" 2>/dev/null || true
chmod 0700 "$ETC_DIR" "$STATE_DIR" 2>/dev/null || true
# 备份旧代码，健康检查失败自动回滚（更新不重启/装坏无回滚是 SB 同类坑）。
BACKUP=""
if [ -d "$ROOT/pcc2" ]; then
  BACKUP="$(mktemp -d)"
  cp -r "$ROOT/pcc2" "$BACKUP/pcc2"
  [ -d "$ROOT/server" ] && cp -r "$ROOT/server" "$BACKUP/server" || true
  [ -f "$ETC_DIR/$ROLE.env" ] && cp "$ETC_DIR/$ROLE.env" "$BACKUP/role.env" || true
  [ -f "$UNIT_DIR/$UNIT.service" ] && cp "$UNIT_DIR/$UNIT.service" "$BACKUP/unit.service" || true
  [ -e "$BIN_PATH" ] && cp "$BIN_PATH" "$BACKUP/pcc-bin" || true
  [ -f "$ROOT/VERSION" ] && cp "$ROOT/VERSION" "$BACKUP/VERSION" || true
fi
# 只换代码目录：etc/state 在角色根内，更新绝不能连带删登录态。
rm -rf "$ROOT/pcc2" "$ROOT/server"
cp -r "$SRC/pcc2" "$ROOT/pcc2"
mkdir -p "$ROOT/server"; cp "$SRC/server/main.py" "$ROOT/server/main.py"
cp "$SRC/install.sh" "$ROOT/install.sh" 2>/dev/null || true
cp "$SRC/VERSION" "$ROOT/VERSION" 2>/dev/null \
  || sed -n 's/^VERSION = "\(.*\)"/\1/p' "$SRC/pcc2/core.py" > "$ROOT/VERSION"
printf 'role=%s\nversion=%s\n' "$ROLE" "$(cat "$ROOT/VERSION")" > "$ROOT/BUILD_INFO"
# 保留旧 env 里的未知键（如 PCC_TELEGRAM_TOKEN），不静默丢配置。
OLD_ENV=""
[ -f "$ETC_DIR/$ROLE.env" ] && OLD_ENV="$(grep -Ev '^(PCC_ROLE|PCC_PORT|PCC_BIND|PCC_STATE_DIR|CATMI_ROOT)=' "$ETC_DIR/$ROLE.env" || true)"
cat > "$ETC_DIR/$ROLE.env" <<EOF
PCC_ROLE=$ROLE
PCC_PORT=$PORT
PCC_BIND=0.0.0.0
PCC_STATE_DIR=$STATE_DIR
CATMI_ROOT=$CATMI_ROOT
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
chmod 644 "$UNIT_DIR/$UNIT.service"
# 命令入口：启动器落在角色根 bin/，/usr/local/bin 只留软链；
# pcc 指向最后安装的角色，pcc-server/pcc-client 分别指向各自角色。
mkdir -p "$ROOT/bin"
cat > "$ROOT/bin/pcc" <<EOF
#!/usr/bin/env bash
export PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=$STATE_DIR CATMI_ROOT=$CATMI_ROOT
exec python3 $ROOT/server/main.py "\$@"
EOF
chmod 755 "$ROOT/bin/pcc"
rm -f "$BIN_PATH"; ln -sfn "$ROOT/bin/pcc" "$BIN_PATH"
ln -sfn "$ROOT/bin/pcc" "$(dirname "$BIN_PATH")/pcc-$ROLE"
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1 || true
INIT_OUT="$(PCC_ROLE=$ROLE PCC_PORT=$PORT PCC_STATE_DIR=$STATE_DIR CATMI_ROOT=$CATMI_ROOT \
  python3 "$ROOT/server/main.py" init)"
for f in "$STATE_DIR/pcc2.json" "$STATE_DIR/pcc.db"; do
  [ -f "$f" ] && chmod 600 "$f" || true
done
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
    if [ -f "$BACKUP/pcc-bin" ]; then rm -f "$BIN_PATH"; cp "$BACKUP/pcc-bin" "$BIN_PATH"; chmod +x "$BIN_PATH" || true; fi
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
echo "安装根: $ROOT（etc/state 在根内，单元 $UNIT_DIR/$UNIT.service）"
echo "终端面板: pcc    非交互: pcc projects|status <项目>|four install --dry-run"
echo "出网代理切换（客户端）: pcc proxy use <端口>|off|status|doctor|speedtest <端口>"
