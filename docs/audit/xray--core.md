# xray--core — Automation / Control-Plane Audit

- **Repo**: `/root/deepseek/audit-pcc/xray--core` (GitHub `mi1314cat/xray--core`)
- **Commit audited**: `a1d227d` ("fix(conf): 自签 hysteria2 落定 CERT_DOMAIN")
- **Project version**: `VERSION` = `3.0.1`; `Client/VERSION` = `2.8.17`
- **Question answered**: how can a **non-interactive external process** invoke this project's features?
- **Method**: full reads of `install.sh`, `xray-panel.sh`, `uninstall_xray.sh`, `bin/xray_install.sh`, `conf/{node,share,verify,batch,share_service}.sh`, `conf/lib/{proto_ui,ui}.sh`, `tools/preset_batch.sh`, `Client/{l.sh,RUN.sh,bin/xbd}`, `Client/lib/actions.sh` dispatch layer, `Client/service/*.service`, `conf/share_client.py`. All claim lines verified by grep. Empirical probes run with `XRAY_BASE=/tmp/xaudit-empty` (this host has **no** `/root/catmi/xray`; only `/root/catmi/mihomo` exists, so nothing production was touched).

---

## 0. Source-time semantics — can you `source` these files? (asked explicitly)

This is the gating question for a control plane: "source then call function" vs "must run as subprocess".

| File | `set` flags at top | Executes on source? | Safe to `source`? |
|---|---|---|---|
| `install.sh` | `set -uo pipefail` (L54) | **YES** — top-level `case "${1:-}" in ... esac` at L663‑689 runs `main_menu` / `run_server` / `die` | **NO** |
| `xray-panel.sh` | none | **YES** — final `while true; do show_menu; done` at L1086‑1088 | **NO** (never returns) |
| `conf/node.sh` | `set -uo pipefail` (L15) | no — guarded `if [[ "${BASH_SOURCE[0]}" == "${0}" ]]` at L856 | yes |
| `conf/share.sh` | `set -uo pipefail` (L26) | no — guard at L1718 | yes (but see side effects) |
| `conf/verify.sh` | none | no — guard at L169 | yes |
| `conf/batch.sh` | `set -u` (L19) | no — guard at L1430 | yes, **but** top-level sources `tools/cdn_auto.sh` (L277‑285) and resolves `LIB_DIR` (L102) |
| `conf/Reality.sh` … `Trojan.sh`/`Shadowsocks.sh`/`hysteria2.sh` | none | no — guard + `add` branch | yes |
| `conf/vlessecn.sh` | none | **YES** — bare `config_menu` at **L500** (no guard) | **NO** |
| `conf/vlessxhttpecn.sh` | none | **YES** — bare `config_menu` at **L1429** (no guard) | **NO** |
| `conf/tunnel.sh`, `conf/sock5.sh`, `conf/http.sh` | none | **YES** — bare `config_menu` as last line (e.g. `conf/tunnel.sh` tail) | **NO** |
| `conf/mknode.sh` | none | no — `[[ "${BASH_SOURCE[0]:-$0}" == "$0" ]] && mk_run` (L953) | yes |
| `Client/bin/xbd` | `set -euo pipefail` (L9) | **YES** — `xbd_main "$@"` (L24) | **NO** |
| `Client/lib/actions.sh` | `set -euo pipefail` (L6) | no (function defs only) but `xbd` is the entry | only via `xbd` |
| `bin/xray_install.sh` | none | **YES** — numbering starts at L148 (`case "${1:-}"` → then full install) | **NO** |

**Side effects that break callers even when sourcing is "safe":**

- `set -u` / `set -e` / `pipefail` **leak into the caller's shell** (`install.sh:54`, `conf/node.sh:15`, `conf/share.sh:26`, `conf/batch.sh:19`, `Client/bin/xbd:9`, `Client/lib/actions.sh:6`).
- **EXIT trap is hijacked**: `install.sh:79` `trap cleanup EXIT`; `bin/xray_install.sh:157`; `conf/mknode.sh:951`; `Client/l.sh:97`. Sourcing any of them **replaces the caller's own EXIT trap** (silently dropping cleanup the control plane registered).
- `install.sh` re-reads `${1:-}` at source time — `source install.sh` inside a function that already has positional args will dispatch on **the caller's** `$1`.

> **Conclusion:** the only safe in-process integration is to `source` the *library-shaped* files (`conf/node.sh`, `conf/share.sh`, `conf/verify.sh`, `conf/batch.sh`, the 4 protocol scripts) **plus** accept the `set`/trap leakage. Everything else must be a **subprocess**.

**EOF behaviour is benign (verified):** `bash xray-panel.sh </dev/null` prints the menu once and exits `0`; the EOF handling is deliberate — `show_menu:585` `read -r -p … || exit 0` and `:620` `read … || exit 0`, with an explicit comment at L612‑618 that "EOF must be treated as exit, otherwise automation hangs". Same for `conf/node.sh` (no-arg → menu → EOF → exit 0, probed).

---

## 1. `install.sh` — bootstrap entry

### 1.1 Top-level menu (`main_menu`, L626‑660)

| # | Label | Action | Evidence |
|---|---|---|---|
| 1 | 服务端面板 (install + enter, or enter directly) | `run_server` | L633‑636, dispatch L649 |
| 2 | 客户端面板 / 客户端 | `run_client` | L637‑641, dispatch L650 |
| 3 | 更新到最新版本 | `run_update` → sub-menu 1) server / 2) client | L642, L557‑570 |
| 4 | 检查是否有新版本 | `check_update` (network only, no change) | L643, L207‑215 |
| 5 | 卸载 | `run_uninstall` → sub-menu 1) server / 2) client | L644, L573‑611 |
| 0 | 退出 | `return 0` | L645, L654 |

After every action: `printf '\n  回车继续...'; read -r _ || return 0` (L657‑658).

### 1.2 Non-interactive mode: **argv subcommands only** — no env flag, no `--noninteractive`, no `ASSUME_YES`

Entry dispatch, `install.sh:663‑689`:

```
server                 -> run_server            (L664-669)
update-panel|panel-update -> run_panel_update   (L670-674)
panel-rollback|rollback-panel -> run_panel_rollback (L675-677; READS on L436)
panel-status|--panel-status   -> show_panel_status  (L678-679)
client [args...]       -> run_client "$@"       (L680)
uninstall              -> run_uninstall         (L681; interactive)
--status|status        -> show_status; check_update (L682)
--check-update         -> check_update          (L683)
-h|--help              -> sed -n '2,21p'        (L684-686)
""                     -> main_menu              (L687)
*                      -> die "未知参数: $1"      (L688)
```

- **Truly non-interactive subcommands**: `update-panel`, `panel-status`, `--check-update`, `--status`, `-h`, `server` (see caveat below).
- `server` is "non-interactive until the exec": `run_server` auto-checks GitHub then `exec bash "$p"` (**L513**) → the panel's `while true` menu. So `install.sh server` **still ends in an interactive menu**.
- `run_client` (L527‑551) consumes `update|--update|-u|upgrade` (L530) and forwards everything else to `Client/l.sh` (L550). **Gotcha:** `--yes` does *not* set `force`, so on a machine where the client is already installed and `xbd` exists, `install.sh client --yes` hits `exec "$CLI_PREFIX/bin/xbd" menu` (**L534‑537**) — it drops into the interactive menu instead of updating. The working non-interactive forms are `bash install.sh client update --yes` (L530 sets `force=1`, L542‑545 strips only the `update` token and forwards `--yes` to `l.sh`) or `bash Client/l.sh --yes` directly.
- stdin piping works mechanically (all `read`s are `read -r x || return/exit`), but there is no designed key-sequence protocol and no prompt-free path for uninstall (L582‑587 requires `yes` **and** a keep-data Y/n).

### 1.3 Existing-installation detection (`install.sh:189‑195`)

```
srv_installed()  — L189-193: [[ -x "$SRV_ROOT/xrayls" ]]  OR  [[ -d "$SRV_ROOT/conf" && -n "$(ls -A …)" ]]
cli_installed()  — L194:     [[ -d "$CLI_PREFIX" ]]
srv_service()    — L195:     systemctl is-active xrayls
```
Rationale is documented at L183‑188: an older installer wrote `$SRV_ROOT/config.json`, so keying on that file reported "not installed" right after a successful install.

### 1.4 Paths / env overrides (L69‑74, L265‑271)

| Var | Default | Line |
|---|---|---|
| `XRAY_RAW` | `https://raw.githubusercontent.com/mi1314cat/xray--core/main` | L69 |
| `XRAY_BASE` → `SRV_ROOT` | `/root/catmi/xray` | L70 |
| `XBD_PREFIX` → `CLI_PREFIX` | `/opt/xray-browser-dialer` | L71 |
| `XRAY_FETCH_BUDGET` | `75` s | L74 |
| `XRAY_UPDATE_BUDGET` | `20` s (`PANEL_BUDGET`) | L270 |
| `XRAY_NO_UPDATE=1` | skip the entry update check | L480 |

### 1.5 What it installs/creates where

- **Server**: does **not** install the kernel itself. It (a) fetches/keeps a **managed panel copy** and (b) execs the panel.
  - Managed copy: `$SRV_ROOT/.panel/xray-panel.sh`, `$SRV_ROOT/.panel/VERSION`, `$SRV_ROOT/.panel/install.sh`, backups in `$SRV_ROOT/.panel/prev/` (`PANEL_DIR/PANEL_MANAGED/PANEL_PREV` at L265‑267; written in `panel_autoupdate` L345‑378; ≤5 backups, `PANEL_KEEP_PREV=5` L271).
  - Kernel/base-conf/systemd unit are installed by `bin/xray_install.sh` (see §2.1), which the panel invokes from menu 7→1.
  - Comment at `xray-panel.sh:173‑174` is authoritative: *"全新安装时 install.sh 只取面板和卸载脚本, conf/ 树由面板按需取"* — **only the panel + uninstaller are persisted; the `conf/` script tree is fetched on demand into `/tmp/.xray-panel.XXXXXX/`** (`xray_cache_dir`, `xray-panel.sh:114‑117`).
- **Client**: delegates entirely to `Client/l.sh` (L548‑550) → `/opt/xray-browser-dialer` (see §3).

---

## 2. SERVER role

### 2.1 How the server is installed — `bin/xray_install.sh`

`bash bin/xray_install.sh` **with no arguments runs a fully non-interactive 6-step install** (L148‑153: `""` → fall through to the main flow). Argv surface:

```
rollback [version]   -> rollback_core "${2:-}"   L149   (no version => READS stdin, L116-118)
list-backups         -> list_core_backups        L150
""                   -> full install             L151
*                    -> error exit 2             L152
```

On-disk layout (`bin/xray_install.sh:34‑45`):

| Path | Content |
|---|---|
`/root/catmi/xray` (`INSTALL_DIR`, overridable by `XRAY_INSTALL_DIR`) | root |
`$INSTALL_DIR/xrayls` | kernel binary (`BIN`, L38) — copied from `/usr/local/bin/xray` (L273) or from the release zip (L305‑308) |
`$INSTALL_DIR/conf/` | **node fragments**, `00-base.json` written here (L45 `BASE_CONF`) |
`$INSTALL_DIR/log/` `$INSTALL_DIR/out/` | logs / client products (L36‑37) |
`$INSTALL_DIR/backup/core/` | kernel backups, keep 5 (L40, L65) |
`/etc/systemd/system/xrayls.service` | unit (`SERVICE_FILE`, L42) |

Service unit content (`gen_unit`, L402‑418):
```
[Service]
ExecStart=${BIN} -confdir ${CONF_DIR}
WorkingDirectory=${INSTALL_DIR}
Restart=on-failure
```
→ **the running config is a *directory* merged by `-confdir`, not one file.** There is no `$INSTALL_DIR/config.json` in current installs (this is explicitly noted at `conf/node.sh:583‑585`).

Test-mode guard: if `XRAY_INSTALL_DIR != /root/catmi/xray`, systemd install/start is **skipped** (L420‑423) — useful for a control plane that wants a dry rehearsal.

### 2.2 Node data model — a directory of separate files

- One JSON fragment per node: `$CONF_DIR/<proto>-NN.json`, prefixes `reality`, `trojan`, `ss2022`, `hysteria`, `vless-tcp-mlkem`, `vless-xhttp`, `tunnel`, `socks`, `http` (`PROTO=` in each script: `Reality.sh:61`, `Trojan.sh:61`, `Shadowsocks.sh:63`, `hysteria2.sh:35`, `vlessecn.sh:47`, `vlessxhttpecn.sh:48`, `tunnel.sh:155`, `sock5.sh:34`, `http.sh:34`).
- Indexing is "first free slot", not max+1: `get_next_index` in `conf/lib/proto_ui.sh:107‑126`.
- Aggregation for read/delete: `conf/lib/nodes.py` (one process for all fragments; `conf/node.sh:83`).

### 2.3 Creating a node — which function/script, and the protocol list *actually* reachable

Panel path: `show_menu` → 1) `add_node_menu` (`xray-panel.sh:597`) → `xray-panel.sh:977‑1083`:

| Menu | Action (script) | `add` argv entry? |
|---|---|---|
1 Tunnel | `conf/tunnel.sh` | **no** (bare `config_menu`) |
2 Hysteria2 | `conf/hysteria2.sh` | **yes** — `add` / `sync-products` (hysteria2.sh:1084‑1089) |
3 SOCKS5 | `conf/sock5.sh` | **no** |
4 HTTP | `conf/http.sh` | **no** |
5 VLESS-ECN (tcp+ML-KEM) | `conf/vlessecn.sh` | **no** |
6 VLESS-xHTTP | `conf/vlessxhttpecn.sh` | **no** |
7 Reality | `conf/Reality.sh` | **yes** — `add` (Reality.sh:578‑583) |
8 Shadowsocks-2022 | `conf/Shadowsocks.sh` | **yes** (Shadowsocks.sh:592‑597) |
9 Trojan | `conf/Trojan.sh` | **yes** (Trojan.sh:551‑556) |
10 固定 Argo | `conf/GDargo.sh` | no |
11 临时 Argo | `conf/lsargo.sh` | no |
12 全协议一键生成 | `conf/batch.sh` | see §4 |
13 预置档位建节点 | `conf/mknode.sh` | interactive only |
14 预置批量生成 | `tools/preset_batch.sh <specs>` | **yes** (positional specs) |
15 上下行分离 | `tools/split_menu.sh` | no |
16 分离节点自检 | `tools/xhttp_doctor.sh <log>` | read-only |

Per-menu `systemctl restart xrayls.service` happens **in the panel**, not in the protocol script: `xray-panel.sh:1012,1017,1022,1030,1035,1040,1045,1050,1055,1060,1065` (menu 12 deliberately does not — comment at L1069).

**Non-interactive node creation is possible for 4 protocols** because those scripts contain a batch guard in their shared read helper:

```bash
# conf/lib/proto_ui.sh:51-62
safe_read() {
    local prompt="$1" default="$2" input
    if [[ "${X_BATCH:-0}" == "1" || ! -t 0 ]]; then     # <-- guard
        print_info "Batch 模式: ${prompt} = ${default}"
        echo "$default"; return
    fi
    ...
```
and `safe_read_port` (`proto_ui.sh:66‑98`) additionally allocates from the batch port ledger when `batch_alloc_port` exists (L80‑83).

> **Caveat 1 — unguarded `read`s remain in the 4 "batch-capable" scripts.** `conf/Reality.sh:296` and `:307` are bare `read yn` (flow / ML-KEM downgrade prompts), `conf/Trojan.sh:269`, `conf/Shadowsocks.sh:272,301,316`, `conf/hysteria2.sh:660` (`ask_port_hopping`). They are **not** guarded by `X_BATCH`, they only become harmless because stdin is closed: EOF makes `yn` empty, which selects the default branch. **A control plane must pass `</dev/null`** — feeding a pipe with keystrokes would silently flip options.

> **Caveat 2 — real-network + writes outside `$XRAY_BASE`.** `Reality.prepare_env` (`Reality.sh:155‑186`) does `source <(curl …One-click-script/A/update_env.sh)` (L158), `bash <(curl …domains.sh)` (L163), `bash <(curl …conf/XRevise.sh)` (L167) and `update_env /root/catmi/catmi.env` (L160). Same shape in `Trojan.sh:277‑284`, `Shadowsocks.sh:321‑328`, `GDargo.sh:114‑122`. So "create a Reality node" = **remote code execution + writes to the shared `/root/catmi/catmi.env`**.

### 2.4 Deleting a node — `conf/node.sh`

CLI (`conf/node.sh:856‑865`):
```
list | show <tag> | rename <tag> <newname> | delete <tag> | delete-all | orphans | menu
```
`node_delete` (`node.sh:515‑574`) order is deliberate (documented L4‑13): nginx cleanup → `mv` fragment to `<file>.del-bak` → `validate_and_reload` → **only then** revoke share tokens (`revoke_shares_for`, L564) → delete `out/<tag>.yaml`. On validation failure it rolls the fragment back (L559‑562).

**Confirmation is required and is a plain stdin read** (no tty test): `node.sh:533` `ui_confirm "删除节点 $tag ?"` → `conf/lib/ui.sh:155‑165`, which reads one line and accepts `yes|YES|y|Y`. `node_delete_all` likewise at `node.sh:696`. So `printf 'yes\n' |` is sufficient — no pty needed.

**Hazard inside delete:** `validate_and_reload` (`node.sh:577‑611`) picks the validator with `command -v xray || echo /usr/local/bin/xray` (L578) — i.e. the **system** binary, not `$XRAY_BASE/xrayls`. If those differ in version, a delete can be validated by the wrong kernel.

### 2.5 Config validation (read-only, non-interactive)

```bash
# authoritative, matches the unit's own start line
/root/catmi/xray/xrayls run -test -confdir /root/catmi/xray/conf
# project wrapper
bash conf/verify.sh check          # conf/verify.sh:169-176 -> validate_config (L68-91)
```
`validate_config` prefers `-confdir` when `conf/*.json` exists, else falls back to `-c $INSTALL_DIR/config.json` (`conf/verify.sh:75‑82`), and greps for `Configuration OK.` (L83). `bash conf/verify.sh` **with no args** is interactive (`verify_xray`, L152‑164: prompts `read rr` for restart). `bash conf/verify.sh restart` = non-interactive restart (L117‑147).

### 2.6 Service name & uninstall entry

- Service: **`xrayls`** / `xrayls.service` (`bin/xray_install.sh:41`, `install.sh:195`). A legacy `xray` name is probed by `conf/lib/service.sh:43‑86` (`x_svc_resolve`).
- Uninstall entry: `uninstall_xray.sh` — from panel menu 7) → 3) (`xray-panel.sh:385` `xray_run uninstall_xray.sh`) or `install.sh uninstall` → 1) (L581‑596).
- `uninstall_xray.sh` argv (L52‑63): `--yes|-y`, `--dry-run|-n`, `--keep-data`, `--purge-backups`, `-h`. **Fully non-interactive.**
- Safety gate: `dir_is_ours` (L69‑72) requires `xrayls` / `conf` / `config.json` / `.panel` inside; refuses symlinked `$SRV_ROOT` (L74‑78); `--dry-run` exits before any mutation (L126‑129).

---

## 3. CLIENT role

### 3.1 Install entry

- `bash Client/l.sh [--yes|-y] [--vless <uri>] [--no-start] [--ref <branch>] [--proxy <url>] [--prefix <dir>]` (`l.sh:98‑130`, help L120‑131).
- `l.sh` = downloader + verifier: picks `.tar.xz`/`.tar.gz` (`l.sh:30‑36`), 5 mirror dirs (`l.sh:49‑56`), verifies SHA256 as a **pair from the same mirror** (`l.sh:262‑300`), then `XBD_PREFIX="$PREFIX" bash "$WORKDIR/src/RUN.sh" ${PASS_ARGS[@]}` (`l.sh:314`).
- Non-interactive switch: `--yes|-y` sets `AUTO_YES=1` (`l.sh:103`); proxy prompt is skipped when non-tty or `AUTO_YES=1` (`l.sh:192‑193`).
- `Client/RUN.sh` (in-package installer): `--vless/--yes/--no-start/--prefix` (L175‑180); with `--yes` and no role it installs then **exits 0 without entering the panel** (L185‑190, comment L166‑171 explains this fixes `l.sh --yes` always exiting 1).

### 3.2 Run entry / CLI surface

`/opt/xray-browser-dialer/bin/xbd` (`Client/bin/xbd:1‑24`, `set -euo pipefail`, sources `lib/core.sh` + `lib/actions.sh`, calls `xbd_main "$@"`).

`xbd_main` (`Client/lib/actions.sh:2998‑3044`) — **27 subcommands, all argv-driven**:
`install | update | uninstall | node | sub | start | stop | restart | dialer | apply | port | ports | status | diagnose | panel | browser | ech | proxy | xray | export | cert | selftest | share | menu | multi | family`.

Key detail for a control plane — `actions.sh:3035‑3040`:
```bash
"")
  # 直接敲 xbd 时: 在终端里进面板, 管道/脚本里给用法。
  if [ -t 0 ] && [ -t 1 ]; then cmd_menu
  else xbd_usage; fi ;;
```
→ `xbd` with no args is **tty-aware** and safe in automation. Only `xbd menu` / `cmd_menu` is unconditionally interactive (`actions.sh:3717`).

### 3.3 Service names (`Client/lib/core.sh:33‑38`, unit files in `Client/service/`)

| Unit | Purpose | File |
|---|---|---|
`xray-client.service` | the single Xray instance (SOCKS+HTTP) | `Client/service/xray-client.service` |
`browser-dialer-panel.service` | Web panel | `Client/service/browser-dialer-panel.service` |
`chromium-browser-dialer.service` | Browser Dialer runtime | `Client/service/chromium-browser-dialer.service` |
`xbd-share.service` | config distribution server (`share_server.py`) | `Client/service/xbd-share.service` |
`browser-dialer-health.service` + `.timer` | 30 s heartbeat self-heal | `Client/service/browser-dialer-health.timer` |

Note `PartOf=xray-client.service` on Chromium (restart coupling is intentional).

### 3.4 Config location

`Client/lib/core.sh:11‑15,25‑33` under `XBD_PREFIX=/opt/xray-browser-dialer`:

| Var | Path | Notes |
|---|---|---|
`XBD_CONF` | `config/` | `ports.env`, `panel.env`, `multi.env`, `network.env`, `share.env` |
`XBD_NODES` | `nodes/` | `node-NNN-*.json` + `current` symlink |
`XBD_RUNTIME` | `runtime/` | generated `xray-client.json` (validated output) |
`XBD_GENERATED` | `generated/` | `xbd export` output |
`XBD_LOGS` | `logs/` | |
`kernels/` | `kernels/` | for `xbd xray install-local` (offline) |

### 3.5 Node import / list

| Task | Invocation | Evidence |
|---|---|---|
Import URI/JSON/YAML (multi-line, multiple) | `xbd node add "<uri|json|yaml>"` | `actions.sh:363‑371` |
Import from **stdin** | `cat nodes.txt \| xbd node add` (falls back to `raw=$(cat)` when non-tty) | `actions.sh:381` |
Import subscription | `xbd node sub <url> [group]` | `actions.sh:923‑1005` |
Import from file | `xbd node import-file <path>` | `actions.sh:376` |
List (machine-readable) | `xbd node list` → `python3 lib/nodelist.py` | `actions.sh:1093‑1095` |
Switch | `xbd node use <n>` | `actions.sh:1133` |
Delete | `xbd node remove <n>` | `actions.sh:371` |

Filtering on import is automatic: unsupported protocols and duplicates are skipped (`nodefilter.py`, `actions.sh:439‑441`); `--keep-unsupported` / `XBD_KEEP_UNSUPPORTED=1` overrides.

### 3.6 Batch config generation (client side)

There is **no dedicated batch generator** on the client. The closest supported primitives:

- **Many nodes in one call**: `xbd node add` accepts multiple URIs / a whole subscription (`actions.sh:373‑441`).
- **Whole-config generation for all nodes at once**: `xbd multi on` then `xbd apply` — multi-outbound mode puts *all* nodes into one config (`actions.sh:3800+`, and `cmd_apply` L1490‑1497 `--all-nodes --nodes-dir`); validated with `--validate-with "$XBD_XRAY"` (`actions.sh:1478,1498`) → kernel `run -test` inside `genconfig.py:1368`.
- **Export**: `xbd export` writes `generated/{mihomo.yaml,links.txt,env.sh}` (`actions.sh:2731‑2783`).

→ client "batch_generate" = **SUPPORTED via composition** (`node add` ×N → `multi on` → `apply`), not a single verb.

---

## 4. Full-protocol / batch generation (server) — exact paths

Two distinct entry points, both real CLI programs:

### (A) `conf/batch.sh` — "全协议一键生成 (Batch Generator)"

- Header contract, `conf/batch.sh:3‑17`.
- Protocol list actually orchestrated (`batch.sh:43‑44`):
  ```bash
  BATCH_PROTOS=(Reality Trojan Shadowsocks hysteria2)
  BATCH_FRAG_PREFIX=(reality trojan ss2022 hysteria)
  ```
  plus xHTTP/CDN and 3 uplink/downlink-split combos driven through `preset_batch.sh` (`batch.sh:869‑1014`), controlled by `X_BATCH_XHTTP` / `X_BATCH_SPLIT` / `X_BATCH_MACKA` (L133‑135).
- **Non-interactive entry: `--auto`** (`batch.sh:1388‑1396`):
  ```bash
  main() {
      if [[ "${1:-}" == "--auto" ]]; then
          : $(( X_BATCH_PORT_START = 20000 + RANDOM % 20000 ))
          : $(( X_BATCH_PORT_END = X_BATCH_PORT_START + 2000 ))
          X_SERVER_NAME=$(_bt_server_name)
          batch_main
          return $?
      fi
  ```
- Interactive menu otherwise (`batch.sh:1405‑1429`): 1 full / **2 quick (default on Enter, `BATCH_DEF` L1386)** / 3 rebuild (destructive, `yes` on L1370) / 4 wipe-all (destructive, `yes` on L1335) / 0.
- Per-protocol call (`batch.sh:791‑794`):
  ```bash
  X_BATCH=1 X_NO_RELOAD=1 SB_BATCH=1 \
  X_BATCH_PORT_START=… X_BATCH_PORT_END=… \
      timeout "$BATCH_PROTO_TIMEOUT" bash "$SCRIPT_DIR/$proto.sh" add </dev/null
  ```
  `BATCH_PROTO_TIMEOUT=240` (L532).
- Idempotent: existing `<prefix>-NN.json` → protocol skipped (`batch.sh:784‑789`).
- **Env contract** (this is the automation surface):

| Var | Meaning | Line |
|---|---|---|
`X_BATCH=1` | batch context (protocol scripts take defaults) | L791 |
`X_BATCH_PORT_START/END` | port window | L429‑456 |
`X_BATCH_DOMAIN` | TLS/CDN domain (empty ⇒ CDN/xHTTP skipped) | L806‑822 |
`X_BATCH_XHTTP` / `X_BATCH_SPLIT` / `X_BATCH_MACKA` | enable/disable each extension block | L133‑135 |
`X_BATCH_NGINX_PROMPT=0` | suppress the site picker | L290 |
`X_BATCH_NGINX_SITE` | pick site non-interactively | L314‑327 |
`X_BATCH_REALITY_PRIVATE_KEY/PUBLIC_KEY/SHORT_ID` | reuse REALITY keys | L864‑905 |
`X_BATCH_TMP_DIR`, `X_BATCH_LOG_DIR`, `X_BATCH_RAW` | staging/log/mirror | L178, L117, L40 |
`X_BATCH_RESET_PORTS=1` | reset the shared port ledger | L768‑771 |
`X_BATCH_DEF` | which item Enter selects | L1386 |
`X_NO_SHARE_SUBSCRIBE=1` | skip the post-batch subscription | share.sh:1630 |

- Sandbox guard: `X_IS_SANDBOX` (L112‑116) suppresses nginx writes / share refresh unless `X_CD_ALLOW_NGINX=1` / `X_CD_ALLOW_SHARE=1`.
- **Backup before generation**: `backup_conf_out` (L490‑497) tars `conf out` → `$XRAY_BASE/conf-backup-batch-<ts>.tar.gz`.

### (B) `tools/preset_batch.sh` — presets (protocol × transport × encryption)

- Positional spec CLI (`tools/preset_batch.sh:134‑157`): `bash tools/preset_batch.sh vless:1 trojan:2 trojan:2:nginx`, plus `--help`, `--list`, `--recommended` (= expand core+cdn across `vless trojan vmess shadowsocks hysteria2`, L156‑172).
- Env: `X_BATCH_DOMAIN`, `X_BATCH_DOMAIN_BASE` (L201‑205), `X_BATCH_PORT_START` (L207).
- Panel menu 14 wrapper: `_preset_batch_menu` (`xray-panel.sh:925‑975`) — it does prompt (`ui_ask` for the TLS domain, L956), so the **panel** path is interactive; the **script** path is not.
- Protocol/mode matrix documented at `docs/protocol-matrix.md:23‑33` (7 protocols, 30 presets).

---

## 5. Version detection without side effects

| What | Safe command | Evidence |
|---|---|---|
Project version (repo) | `cat VERSION` → `3.0.1` | file |
Client package version | `cat Client/VERSION` → `2.8.17` | file |
Installed **panel** version | `bash install.sh panel-status` → prints `当前版本` | `install.sh:449‑460`; `panel_ver` L300‑305 reads `$SRV_ROOT/.panel/VERSION` only (deliberate: L293‑299 explains why it must not borrow from other dirs) |
Installed **server kernel** | `$SRV_ROOT/xrayls version \| head -1 \| awk '{print $2}'` | `xray-panel.sh:314‑319`; `bin/xray_install.sh:68‑73` `_core_version_of` |
Kernel version, client side | `xbd xray version` → `lib/xrayup.py version` | `actions.sh:2676` |
Service state | `systemctl is-active xrayls` | `install.sh:195` |
Newer version available | `bash install.sh --check-update` | **network**, prints only (`install.sh:207‑215`) |

**Do NOT use** `bash install.sh --status` for a pure read: it calls `show_status` **and then `check_update`** (`install.sh:682`), which performs a full mirror chain fetch (`_remote_version` L200‑205, budget `FETCH_BUDGET=75 s`). `panel-status` is the offline variant.

`xray_panel_version` is intentionally cheap (no network, no python) — comment at `xray-panel.sh:312‑313`.

---

## 6. Share / subscription integration

**Architecture (important):** token/TTL/max-uses storage lives in a **separate common service** `proxy-share-service` shared by all three kernels; Xray only generates the payload. See `conf/share.sh:4‑23`.

| Piece | Detail | Evidence |
|---|---|---|
Adapter | `conf/share_client.py`, `SHARE_PROVIDER=xray` | `share_client.py:63` |
Transport | HTTP to `http://127.0.0.1:<port>` | `share_client.py:104‑105` |
Port discovery | `/run/proxy-share-service/port` → `$ETC/env` → `9443` | `share_client.py:67‑68,92‑101` |
Admin auth | `Authorization: Bearer` from `/etc/proxy-share-service/admin.token` | `share_client.py:66,124‑128` |
Install-if-absent | `share_client.py ensure` → runs the Share-Service installer | `share_client.py:70‑72,177‑198` |
API | `POST/GET/PUT/DELETE /api/v1/shares[?provider=xray]`, `GET /api/v1/health` | `share_client.py:155‑289` |
Public URL | `http://<host>:<port>/share/<token>` | `conf/share.sh:478`; doc L21‑23 |
**Inconsistency** | `_share_url()` still builds `<base>/sub/<token>` | `conf/share.sh:1485` vs `:478` → **do not trust `_share_url`; use `/share/`** |
Local node↔share metadata | `$XRAY_BASE/out/share/<tag>.json` (sidecar, schema 1) | `conf/share.sh:30`; `conf/lib/share_meta.py:1‑31` (SCHEMA=1) |
Legacy local token store | `$XRAY_BASE/out/share/tokens/*.json`, migrated by `share_migrate` | `conf/share.sh:1155,1166,1246` |
Payload format | base64 subscription lines, schema versioned (`PAYLOAD_SCHEMA`) | `conf/lib/share_payload.py`; `share.sh:425‑440` |

**CLI (`conf/share.sh:1718‑1735`):**
```
create [pick|--all] | list | refresh | ensure-subscription | migrate
switch-family v4|v6 | switch-family-menu | change-fp | rebuild-products
clean | retag <old> <new> | affected <tag> | menu
```
**Non-interactive switches found:**
- `SHARE_AUTO=1` + `SHARE_AUTO_NAME` / `SHARE_AUTO_MAX_USES` / `SHARE_AUTO_TTL_HOURS` → `share_create` skips **all** prompts (`share.sh:388‑404`).
- `bash conf/share.sh ensure-subscription` → find-or-create the "all nodes" subscription, no prompts (`share.sh:1617‑1715`); opt out with `X_NO_SHARE_SUBSCRIBE=1` (L1630).
- `bash conf/share.sh refresh` — used as the post-mutation hook (`xray-panel.sh:234‑236`).
- Service management `conf/share_service.sh ensure|status|port|health` (L254‑261).

---

## 7. Capability matrix

Legend: **S** = SUPPORTED non-interactively · **S\*** = supported but needs piped stdin / caveats · **I** = INTERACTIVE_ONLY · **—** = ABSENT.

### Server

| Capability | Value | Exact invocation | Evidence |
|---|---|---|---|
| install_server | **S** | `bash bin/xray_install.sh` (kernel+base conf+unit+start) **then** `bash install.sh update-panel` (managed panel copy) | `bin/xray_install.sh:148‑153`; `install.sh:405‑416` |
| install_client | **S** | `bash Client/l.sh --yes`; update path: `bash install.sh client update --yes` (`install.sh client --yes` alone falls into the menu once installed) | `l.sh:103,314`; `install.sh:530‑550` |
| uninstall_server | **S** | `bash uninstall_xray.sh --yes [--keep-data] [--dry-run]` | `uninstall_xray.sh:52‑63,132‑142` |
| uninstall_client | **S** | `bash /opt/xray-browser-dialer/uninstall-xray-client.sh --yes` or `xbd uninstall --yes` | `uninstall-xray-client.sh:26,51,224`; `actions.sh:2310‑2316` |
| update_project_scripts | **S** (panel only) | `bash install.sh update-panel` — nothing else is persisted; `conf/*.sh` is re-fetched on demand | `install.sh:670‑674`; `xray-panel.sh:173‑174` |
| update_kernel | **S** | `bash bin/xray_install.sh` (idempotent, skips when latest, backs up to `backup/core/`) | `bin/xray_install.sh:312‑338,327‑328` |
| kernel_rollback | **S** | `bash bin/xray_install.sh rollback <version>` ; list: `… list-backups` | `bin/xray_install.sh:149‑150,106‑142` |
| start / stop (server) | **—** as project entry | use `systemctl start\|stop xrayls`; library helpers exist but have no CLI: `x_svc_start`/`x_svc_stop` | `conf/lib/service.sh:145‑147`; no caller |
| restart (server) | **S** | `bash conf/verify.sh restart` | `conf/verify.sh:173,117‑147` |
| node_create | **S\*** | 4 protocols: `X_BATCH=1 bash conf/Reality.sh add </dev/null` (same for trojan/ss2022/hysteria2); all presets: `bash tools/preset_batch.sh <proto:idx[:tier]> …` | `proto_ui.sh:51‑62`; `Reality.sh:578‑583`; `preset_batch.sh:174‑180` |
| node_delete | **S\*** | `printf 'yes\n' \| bash conf/node.sh delete <tag>` (also `delete-all`, `rename`) | `node.sh:856‑865,533,696` |
| batch_generate | **S** | `bash conf/batch.sh --auto` (with §4 env) ; presets: `bash tools/preset_batch.sh …` | `batch.sh:1388‑1396` |
| config_validate | **S** | `/root/catmi/xray/xrayls run -test -confdir /root/catmi/xray/conf` or `bash conf/verify.sh check` | `bin/xray_install.sh:458`; `verify.sh:169‑176,68‑91` |
| node_list_read | **S** | `bash conf/node.sh list` (plain table) ; `… list` uses `lib/nodes.py` | `node.sh:83,856‑857` |
| share_generate | **S** | `bash conf/share.sh ensure-subscription` or `SHARE_AUTO=1 bash conf/share.sh create --all` | `share.sh:1617,388‑404` |
| share_list | **S** | `bash conf/share.sh list` | `share.sh:1721,489` |
| node_enable_service | n/a | service restart is done by the panel, not the protocol script | `xray-panel.sh:1012` |

### Client

| Capability | Value | Exact invocation | Evidence |
|---|---|---|---|
| install_client | **S** | `bash Client/l.sh --yes [--prefix D] [--no-start] [--vless URI]` | `l.sh:98‑130,314` |
| uninstall_client | **S** | `xbd uninstall --yes` / `uninstall-xray-client.sh --yes` | `actions.sh:2310,2342` |
| update_project_scripts | **S** | `xbd update` (re-runs `l.sh --yes` from GitHub; `XBD_UPDATE_LOCAL=1` to copy locally) | `actions.sh:2257‑2272` |
| update_kernel | **S** | `xbd xray check` / `xbd xray update` (in `xrayup.py`); offline: `xbd xray install-local` | `actions.sh:2673‑2695` |
| start / stop / restart | **S** | `xbd start` / `xbd stop [--all]` / `xbd restart` | `actions.sh:3011‑3013` |
| node_create | **S** | `xbd node add "<uri\|json\|yaml>"` (multi-line / multiple), `xbd node sub <url>`, `xbd node import-file <path>` | `actions.sh:363‑381,923` |
| node_delete | **S** | `xbd node remove <n\|name>` | `actions.sh:371,1106‑1131` |
| batch_generate | **S\*** (composed) | `xbd node sub <url>` (N nodes) → `xbd multi on` → `xbd apply` | `actions.sh:1478,1490‑1497,3800` |
| config_validate | **S** | `xbd apply` (regenerate + kernel `run -test` + atomic replace) or `python3 lib/genconfig.py --validate-with <xray> …` | `genconfig.py:1356‑1373`; `actions.sh:1478` |
| node_list_read | **S** | `xbd node list` | `actions.sh:1093‑1095` |
| share_generate | **S** | `xbd share new` / `list` / `url <token>` / `off <token>` | `actions.sh:3700‑3712` |
| anything in the panel | **I** | `xbd menu` → 9 sections (`actions.sh:3057‑3099`) | requires tty for usability |

### Exact prompt sequence for the truly interactive paths (if a pty is used)

| Path | Prompt order |
|---|---|
`install.sh` (no args) | `选择:` (0‑5) → then per-action prompts → `回车继续...` (`install.sh:646,657`) |
`install.sh` 1) server | panel: `请选择 [0-12]:` (`xray-panel.sh:585`) → `1)` add node → `请选择:` (`:1004`) → protocol menu (**which itself awaits `ui_ask`/`read` in the protocol script**) → `按回车键返回主菜单...` (`:620`) |
`install.sh` 5)1) uninstall | `选择:` → `确认卸载服务端? 输入 yes:` → `保留节点配置 conf/ 与产物 out/? [Y/n]:` (`install.sh:579‑587`) |
`panel` 7) 1) install kernel | `请选择 [0-3]:` (L380) → then `run_xray_install` prints 6 sections, no prompt |
`panel` 1) 13) preset node | protocol pick → preset pick (`mknode.sh:489‑499`) |
`conf/node.sh delete` | exactly one line: `输入 yes 确认 (回车=取消):` (`ui.sh:158‑162`) |
`conf/batch.sh` (no `--auto`) | `请输入选项 [0-4, 回车=2]:` → `端口范围 (如 20000-25000, 回车=自动选择):` (`batch.sh:1414,410`) |

---

## 8. Risks & hazards

### 8.1 Destructive / data-losing

1. **`uninstall_xray.sh` without `--keep-data`** → `rm -rf "$SRV_ROOT"` (`L301`). Removes `conf/` (all node fragments), `out/` (all client products), `out/share/` metadata, `.panel/`, `install_info.env`, `backup/core/`. It **does** tar a backup first (`L144‑170`: `conf out share share-state .panel install_info.env config.json` → `$(dirname $SRV_ROOT)/xray-uninstall-backup-<ts>.tar.gz`), and if the backup fails it demands an extra `yes` (`L164‑168`).
2. **`uninstall_xray.sh` also deletes `LEGACY_DIRS=(/etc/xrayls /usr/local/bin/xrayls)`** (`L49,304‑306`). Named-legacy only; it will **not** touch `/usr/local/bin/xray` (the real Xray) — but note `bin/xray_install.sh` *copies from* `/usr/local/bin/xray` (L273), so that file is shared with the official installer.
3. **Certificates survive** — explicitly promised and true: it only lists `$(dirname SRV_ROOT)/certs` as "will not be touched" (`L121`) and never removes `certs/`. Cert dirs in play: `/root/catmi/xray/certs`, `/root/catmi/certs`, `/root/catmi/cloudflare/certs`, `/home/web/certs` (`conf/lib/cert.sh:322‑324`, `479`). **No code path in `uninstall_xray.sh` deletes any of them.** There *is*, however, recycling logic in the cert subsystem with its own warning about a past incident that emptied `/home/web/certs` (`conf/lib/cert.sh:260‑270`) — treat `conf/cert.sh` "回收" as off-limits for automation until reviewed.
4. **`conf/batch.sh` menu item 4) "清空全部节点"** → `clear_all_nodes` (`L1320‑1356`): deletes every fragment with a non-empty `inbounds` (`wipe_all_nodes`, L729‑739), wipes `$SHARE_DIR/*.json`, wipes **all files directly in `out/`** (`find "$OUT_DIR" -maxdepth 1 -type f -delete`, L736), then prunes nginx locations. Guarded by literal `yes` (`L1335`). Item 3) rebuild (`rebuild_all`, L1357+) is the same plus regeneration with **new ports/UUIDs/passwords** → all issued share links become invalid.
5. **Node delete is transactional but not free**: `node_delete` restarts `xrayls` (`node.sh:603`) and revokes matching share tokens (`node.sh:564`). Share token revocation happens **only after** a successful reload (deliberate, documented `node.sh:4‑13`).
6. **`install.sh` 5)2) client uninstall** runs the client uninstaller with **no flags** (`install.sh:598‑606`) → interactive confirm. Non-interactive entry must be `xbd uninstall --yes`.
7. **`Client uninstall` gate**: with a non-default `XBD_PREFIX`, `cmd_uninstall` refuses and returns 1 (`actions.sh:2322‑2337`) because the systemd unit names are global — this protects a test install from deleting production units. Do not "fix" this by force.
8. **`wipe`/`rebuild` also touch nginx** (`prune_nginx_after_wipe`, `batch.sh:1301‑1322`) and reload it (`uninstall_xray.sh:252‑271`). Suppress in test with `X_IS_SANDBOX` / `X_CD_ALLOW_NGINX=0`.

### 8.2 Silent-write / cross-project hazards

9. **`XRAY_BASE` misconfiguration = writes to production.** `batch.sh` documents a real incident (its own comment, `L46‑67`): only honoring `XRAY_BASE_DIR` once caused a gate run to create `reality-03.json` in the **production** `/root/catmi/xray/conf`. It now accepts `XRAY_BASE_DIR`, `XRAY_BASE`, `XRAY_CONF_DIR`, `XRAY_OUT_DIR` and reports mismatches. A control plane MUST pass `XRAY_BASE` **and** verify (`X_IS_SANDBOX`) before any generate.
10. **Shared `/root/catmi/catmi.env`**: node creation rewrites it (`Reality.sh:160` `update_env "$CATMIENV_FILE" mode xray`; also `Trojan/Shadowsocks/GDargo`). Other `catmi` kernels read that file.
11. **`install_info.env`** in `$XRAY_BASE` is rewritten by `conf/XRevise.sh` (invoked from every `prepare_env`) and read by share/addr logic (`batch.sh:825`, `Reality.sh:170`, `cert.sh:467`).
12. **Remote code execution during node creation**: `source <(curl …)` from `github.com/mi1314cat/One-click-script` (`Reality.sh:158‑159,163,167` and siblings). A control plane inherits whatever those scripts do — including arbitrary writes and package installs.
13. **Wrong-binary validation**: `node.sh:578` prefers `command -v xray` (system) over `$XRAY_BASE/xrayls`.

### 8.3 Safe to call (read-only / no mutation)

- `bash install.sh panel-status`, `bash install.sh --check-update`, `bash install.sh -h`
- `bash uninstall_xray.sh --dry-run` (exits at L126‑129 before touching anything)
- `/root/catmi/xray/xrayls version`, `… run -test -confdir …/conf`
- `bash conf/verify.sh check` / `status`
- `bash conf/node.sh list|show <tag>|orphans`
- `bash conf/share.sh list`
- `bash conf/batch.sh` **no** — menu; `--list` does not exist there. Use `bash tools/preset_batch.sh --list` / `--help` (read-only, `preset_batch.sh:154‑155,158‑162`)
- `systemctl is-active xrayls`, `journalctl -u xrayls`
- client: `xbd status`, `xbd diagnose`, `xbd node list`, `xbd xray version`, `xbd port`, `xbd share list`, `xbd export` (writes only to `generated/`), `xbd --help`

---

## 9. Recommended control-plane call patterns

```bash
# ---- server: status (no side effects) -------------------------------------
XRAY_BASE=/root/catmi/xray
"$XRAY_BASE/xrayls" version 2>/dev/null | head -1 | awk '{print $2}'
systemctl is-active xrayls

# ---- server: validate before/after any mutation ---------------------------
"$XRAY_BASE/xrayls" run -test -confdir "$XRAY_BASE/conf"

# ---- server: list nodes (parseable) --------------------------------------
bash conf/node.sh list

# ---- server: create one Reality node (needs kernel + network) ------------
X_BATCH=1 bash conf/Reality.sh add </dev/null

# ---- server: full protocol batch, fully unattended -----------------------
X_BATCH=1 X_BATCH_PORT_START=20000 X_BATCH_PORT_END=22000 \
X_BATCH_DOMAIN=example.com X_BATCH_NGINX_PROMPT=0 \
  bash conf/batch.sh --auto

# ---- server: presets (e.g. VLESS REALITY + Trojan WS) --------------------
X_BATCH_DOMAIN=example.com bash tools/preset_batch.sh vless:1 trojan:2

# ---- server: delete a node ----------------------------------------------
printf 'yes\n' | bash conf/node.sh delete REALITY-01

# ---- server: share / subscription ---------------------------------------
bash conf/share.sh ensure-subscription
bash conf/share.sh list

# ---- everything must run from a directory holding conf/ + lib/ -----------
# install.sh only persists the panel; conf/ is fetched on demand into
# /tmp/.xray-panel.XXXXXX (xray-panel.sh:114-117,173-174). A control plane
# should keep its own checkout (as audited) or replicate xray_ensure_lib.
```

**Do not** `source` `install.sh`, `xray-panel.sh`, `bin/xray_install.sh`, `Client/bin/xbd`, `conf/vlessecn.sh`, `conf/vlessxhttpecn.sh`, `conf/{tunnel,sock5,http}.sh` — they execute or never return.

---

## 10. YAML manifest draft

```yaml
project:
  id: xray
  name: xray--core
  repository: https://github.com/mi1314cat/xray--core
  version: "3.0.1"                  # VERSION
  client_version: "2.8.17"          # Client/VERSION
  install_dir: /root/catmi/xray     # XRAY_BASE (install.sh:70)
  client_install_dir: /opt/xray-browser-dialer   # XBD_PREFIX (install.sh:71)
  config_model: directory_of_json_fragments      # xrayls -confdir (bin/xray_install.sh:409)
  source_layout_note: >
    Only the panel (SRV_ROOT/.panel/) and uninstaller are persisted at install time;
    the conf/ script tree is fetched on demand (xray-panel.sh:173-174).

roles:
  server:
    supported: true
    install_entry: "bash bin/xray_install.sh"              # no args = full install
    managed_panel_entry: "bash install.sh update-panel"    # writes SRV_ROOT/.panel/
    uninstall_entry: "bash uninstall_xray.sh --yes [--keep-data] [--dry-run]"
    protocol_batch_entry: "bash conf/batch.sh --auto"      # X_BATCH_* env, see §4
    preset_batch_entry: "bash tools/preset_batch.sh <proto:idx[:tier]> ..."
    service_name: xrayls
    service_unit: /etc/systemd/system/xrayls.service
    config_path: /root/catmi/xray/conf          # merged via -confdir
    kernel_binary: /root/catmi/xray/xrayls
    log_path: /root/catmi/xray/log
    out_path: /root/catmi/xray/out
    share_meta_path: /root/catmi/xray/out/share  # <tag>.json, SCHEMA=1
    kernel_backup_path: /root/catmi/xray/backup/core
    panel_copy: /root/catmi/xray/.panel/xray-panel.sh
    protocols_supported:
      interactive_only: [tunnel, sock5, http, vlessecn, vlessxhttpecn, argo-fixed, argo-temp]
      batch_capable_add_entry: [reality, trojan, ss2022, hysteria2]
      preset_capable: [vless, trojan, vmess, shadowsocks, hysteria2]
      batch_orchestrated_by_default: [Reality, Trojan, Shadowsocks, hysteria2]
      extras_via_preset: [xhttp-cdn, split:cdn-cdn, split:cdn-reality, split:reality-cdn]

  client:
    supported: true
    install_entry: "bash Client/l.sh --yes [--prefix DIR] [--no-start] [--vless URI]"
    install_entry_via_bootstrap: "bash install.sh client --yes"   # only when NOT installed
    uninstall_entry: "xbd uninstall --yes"
    protocol_batch_entry: "xbd node sub <url> && xbd multi on && xbd apply"
    service_name: xray-client
    service_units: [xray-client.service, browser-dialer-panel.service,
                    chromium-browser-dialer.service, xbd-share.service,
                    browser-dialer-health.service, browser-dialer-health.timer]
    config_path: /opt/xray-browser-dialer/config
    nodes_path: /opt/xray-browser-dialer/nodes
    runtime_config: /opt/xray-browser-dialer/runtime/xray-client.json
    bin: /opt/xray-browser-dialer/bin/xbd
    protocols_supported:
      note: client is a proxy consumer, not a server; imports any protocol the
            Xray kernel accepts, filtering unsupported ones via nodefilter.py
      import_sources: [uri, xray-json, mihomo-yaml, subscription-url, file, stdin]

capabilities:
  install_server:
    value: supported
    invocation: "bash bin/xray_install.sh && bash install.sh update-panel"
    evidence: ["bin/xray_install.sh:148-153", "install.sh:405-416"]
  install_client:
    value: supported
    invocation: "bash Client/l.sh --yes"
    evidence: ["Client/l.sh:103", "Client/l.sh:314"]
  uninstall_server:
    value: supported
    invocation: "bash uninstall_xray.sh --yes [--keep-data] [--dry-run]"
    evidence: ["uninstall_xray.sh:52-63", "uninstall_xray.sh:126-142"]
  uninstall_client:
    value: supported
    invocation: "xbd uninstall --yes"
    evidence: ["Client/lib/actions.sh:2310-2316", "Client/uninstall-xray-client.sh:51,224"]
  update_project_scripts:
    value: supported
    invocation: "bash install.sh update-panel"   # server; "xbd update"  # client
    evidence: ["install.sh:670-674", "Client/lib/actions.sh:2257-2272"]
  update_kernel:
    value: supported
    invocation: "bash bin/xray_install.sh"       # server; "xbd xray update"  # client
    evidence: ["bin/xray_install.sh:312-338", "Client/lib/actions.sh:2676-2677"]
  start_stop_restart:
    value: partial
    invocation_server: "systemctl start|stop xrayls ; bash conf/verify.sh restart"
    invocation_client: "xbd start|stop|restart"
    evidence: ["conf/verify.sh:117-147", "conf/lib/service.sh:145-147 (no CLI caller)",
               "Client/lib/actions.sh:3011-3013"]
  node_create:
    value: supported_with_caveats
    invocation: "X_BATCH=1 bash conf/<Reality|Trojan|Shadowsocks|hysteria2>.sh add </dev/null"
    alt_invocation: "bash tools/preset_batch.sh <specs>"
    caveats: ["unguarded read in Reality.sh:296,307 / Trojan:269 / SS:272,301,316 / hy2:660 -> must be </dev/null",
              "prepare_env does source <(curl ...) and rewrites /root/catmi/catmi.env (Reality.sh:158-167)"]
    evidence: ["conf/lib/proto_ui.sh:51-62", "conf/batch.sh:791-794"]
  node_delete:
    value: supported_with_stdin_confirm
    invocation: "printf 'yes\\n' | bash conf/node.sh delete <tag>"
    evidence: ["conf/node.sh:515-574,533", "conf/lib/ui.sh:155-165"]
  batch_generate:
    value: supported
    invocation: "bash conf/batch.sh --auto"
    evidence: ["conf/batch.sh:1388-1396", "conf/batch.sh:43-44"]
  config_validate:
    value: supported
    invocation: "$SRV_ROOT/xrayls run -test -confdir $SRV_ROOT/conf"
    alt_invocation: "bash conf/verify.sh check"
    evidence: ["bin/xray_install.sh:458", "conf/verify.sh:68-91,169-176"]
  node_list_read:
    value: supported
    invocation: "bash conf/node.sh list"
    evidence: ["conf/node.sh:83,856-857"]
  share_generate:
    value: supported
    invocation: "bash conf/share.sh ensure-subscription"
    alt_invocation: "SHARE_AUTO=1 bash conf/share.sh create --all"
    evidence: ["conf/share.sh:1617-1715,388-404"]
  share_list:
    value: supported
    invocation: "bash conf/share.sh list"
    evidence: ["conf/share.sh:1721,489"]

version_detection:
  project_version:
    command: "cat VERSION"
    value_now: "3.0.1"
    evidence: ["VERSION"]
  client_version:
    command: "cat Client/VERSION"
    value_now: "2.8.17"
    evidence: ["Client/VERSION"]
  installed_panel_version:
    command: "bash install.sh panel-status"
    source_of_truth: "$SRV_ROOT/.panel/VERSION"
    evidence: ["install.sh:300-305,449-460"]
  server_kernel_version:
    command: "$SRV_ROOT/xrayls version | head -1 | awk '{print $2}'"
    evidence: ["xray-panel.sh:314-319", "bin/xray_install.sh:68-73"]
  client_kernel_version:
    command: "xbd xray version"
    evidence: ["Client/lib/actions.sh:2676"]
  remote_newer_available:
    command: "bash install.sh --check-update"
    note: network-only, mutates nothing
    evidence: ["install.sh:207-215,683"]
  warning: "do not use `install.sh --status` as a pure read: it also runs check_update (install.sh:682)"

share:
  backend: proxy-share-service (external common service)
  provider: xray
  transport: "http://127.0.0.1:<port>"
  port_sources: ["/run/proxy-share-service/port", "/etc/proxy-share-service/env SHARE_PORT", "9443"]
  admin_token_file: /etc/proxy-share-service/admin.token
  api: ["GET /api/v1/health", "GET /api/v1/shares?provider=xray", "POST /api/v1/shares",
        "PUT /api/v1/shares/<token>", "DELETE /api/v1/shares/<token>?provider=xray"]
  public_url_format: "http://<host>:<port>/share/<token>"
  local_metadata_dir: /root/catmi/xray/out/share
  metadata_format: '{"<tag>.json": sidecar, SCHEMA=1}'
  legacy_dir: /root/catmi/xray/out/share/tokens
  known_inconsistency: "_share_url emits /sub/<token> (conf/share.sh:1485) while create prints /share/<token> (conf/share.sh:478)"
  evidence: ["conf/share_client.py:63-72,92-105,155-289", "conf/share.sh:4-23,30,478,1485,1718-1735"]

safety:
  source_forbidden: [install.sh, xray-panel.sh, bin/xray_install.sh, Client/bin/xbd,
                     conf/vlessecn.sh, conf/vlessxhttpecn.sh, conf/tunnel.sh,
                     conf/sock5.sh, conf/http.sh]
  source_sets_and_traps: ["install.sh:54,79", "conf/node.sh:15", "conf/share.sh:26",
                          "conf/batch.sh:19", "Client/lib/actions.sh:6", "conf/mknode.sh:951"]
  destructive:
    - "uninstall_xray.sh without --keep-data: rm -rf $SRV_ROOT (backup made first)"
    - "conf/batch.sh menu 4 wipe-all / 3 rebuild: deletes fragments + out/* + share json, regenerates ports/uuids"
  preserved_on_uninstall: ["/root/catmi/certs", "/root/catmi/xray/certs", "/etc/nginx/*.conf (only marked blocks removed)"]
  read_only_entrypoints: ["install.sh panel-status", "install.sh --check-update",
                          "uninstall_xray.sh --dry-run", "conf/verify.sh check",
                          "conf/node.sh list|show|orphans", "conf/share.sh list",
                          "tools/preset_batch.sh --list", "xbd status|diagnose|node list"]
```

---

## 11. Summary of the ten hardest facts

1. `install.sh` has **no** `--noninteractive`/`ASSUME_YES`; only argv subcommands (`server|client|uninstall|update-panel|panel-rollback|panel-status|--status|--check-update`), and `server` still `exec`s an interactive menu (`install.sh:513`).
2. `install.sh` and `xray-panel.sh` **cannot be sourced** — `install.sh:663` runs a top-level `case`, `xray-panel.sh:1086` is `while true`.
3. `conf/vlessecn.sh:500`, `conf/vlessxhttpecn.sh:1429`, `conf/{tunnel,sock5,http}.sh` call their menu unconditionally → **unsourceable, interactive-only, no `add` entry**.
4. Real non-interactive server install exists: `bash bin/xray_install.sh` (no args).
5. Real non-interactive batch exists: `conf/batch.sh --auto` + `X_BATCH_*` env; presets via `tools/preset_batch.sh <specs>`.
6. Node create is non-interactive only for `Reality/Trojan/Shadowsocks/hysteria2` (`add` + `X_BATCH=1`/non-tty guard in `proto_ui.sh:51`), and **still contains bare `read`s** that require `</dev/null`.
7. `conf/node.sh` is a genuine CLI (`list|show|rename|delete|delete-all|orphans`); `delete` needs one piped `yes`.
8. `conf/share.sh` is a genuine CLI, with `SHARE_AUTO=1` and `ensure-subscription` as the prompt-free share path; storage is an **external** service, `provider=xray`, payload = base64 subscription.
9. `uninstall_xray.sh` is fully scriptable (`--yes/--dry-run/--keep-data/--purge-backups`), makes a tarball first, and **never deletes certs**.
10. Biggest control-plane hazards: wrong `XRAY_BASE` (documented prod-write incident, `batch.sh:46‑67`), node-create rewriting shared `/root/catmi/catmi.env` via `curl | source`, and `node.sh` validating with the **system** `xray` instead of `$XRAY_BASE/xrayls` (`node.sh:578`).
