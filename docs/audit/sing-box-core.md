# sing-box-core — Control-Plane Invocation Audit

- **Repo under audit:** `/root/deepseek/audit-pcc/sing-box-core` (GitHub `mi1314cat/sing-box-core`)
- **Audited revision:** `45c7c57672fc3716cba900204d75c7033a07f5dd` (2026-12-01 00:37:27 +0800), worktree clean
- **`VERSION` file:** `63f7afcfa0e3`
- **Method:** static read of every file listed in scope + one **read-only behavioural dry-run** of `src/conf/batch.sh` with `SB_ROOT=/tmp/sb-audit` (no repo file was created, modified or deleted; verified `git status --porcelain` empty after).
- **Convention used below:** `SUPPORTED` = a non-interactive argv/env-only invocation exists that needs no stdin; `INTERACTIVE_ONLY` = the only path consumes stdin (but the exact prompt sequence is given, so a caller *can* pipe answers); `ABSENT` = no such feature.

---

## 0. Executive summary (what a control plane can actually do today)

| Fact | Evidence |
|---|---|
| Two roles, two independent roots: **server** `$SRV_ROOT=/root/catmi/sing-box`, **client** `$CLIENT_ROOT=/opt/sb-client`. Not `/opt/sing-box-core`. | `install.sh:11-13` |
| Server has a real CLI dispatcher (`sing-box.sh <verb>`), 10 verbs only — **no `node`/`uninstall`/`share` verbs**. | `src/sing-box.sh:306-322` |
| Every protocol module has its own argv CLI `add\|list\|del\|check`. | `reality.sh:236-240`, `vless.sh:336`, `vmess.sh:392`, `trojan.sh:329`, `anytls.sh:456`, `hysteria2.sh:444`, `tuic.sh:192`, `shadowsocks.sh:145`, `naive.sh:177`, `shadowtls.sh:136` |
| Node creation **is** scriptable, but only through the module CLI **plus the `SB_BATCH` env family**; without `SB_BATCH` the address question is answered by EOF and yields an empty server address in the client artifact. | `lib.sh:417-445` (guard at 426) vs. `vless.sh:90`, `reality.sh:57` |
| `batch.sh` has **no argv generator verb** (`wipe\|main`, everything else falls through to the menu). | `batch.sh:820-825` |
| There is **no** `ASSUME_YES` / `NONINTERACTIVE` global, **no** `getopts` anywhere in the repo. The only non-interactive switches are `SB_BATCH*`, `SB_NONINTERACTIVE`, `SB_NO_RELOAD`, `SB_FORCE_TLS_REALTY`, `SB_SUBS_PREFIX`, `uninstall.sh --force` (which does not force anything). | repo-wide grep; `uninstall.sh:264` |
| `install.sh server` is **broken on any systemd host** (`ARROW: unbound variable`, `set -u`), aborting before service enable / base config / check / start. | `install.sh:9`, `install.sh:317` |
| `batch.sh` **always exits 0**, even when all 10 protocols fail. | `batch.sh:816` + dry-run (`exit=0` with `全协议批量验证失败`) |

---

## 1. `install.sh` (496 lines)

### 1.1 Paths and environment (overridable)

```
install.sh:11  SRV_ROOT="${SRV_ROOT:-/root/catmi/sing-box}"
install.sh:12  CLI_ROOT="${CLI_ROOT:-/opt/sb-client}"
install.sh:13  SRC_DIR="${SRC_DIR:-$SRV_ROOT/src-upstream}"
```
`SB_ROOT` is **not** consulted by `install.sh` — it is exported by `lib.sh:12` and every downstream call passes `SB_ROOT="$SRV_ROOT"` explicitly (`install.sh:290,331,335,384`).

### 1.2 Menu structure (option → action)

| Entry | Line | Action |
|---|---|---|
| `1)` / `server` | 485, 492 | `do_server` → server install + panel |
| `2)` / `client` | 486, 493 | `do_client` → client install + panel |
| `0)` / exit | 487, 494 | `exit 0` |
| anything else | 495 | `err "无效选项 $MODE"; exit 1` |

The menu is skipped entirely when `$1` is non-empty:
```
install.sh:480  MODE="${1:-}"
install.sh:481  if [[ -z "$MODE" ]]; then   # interactive menu, read at 489
```

### 1.3 Non-interactive mode presence

- Real, but coarse: only `server` and `client` are accepted (`install.sh:491-496`).
- **`install.sh update` is advertised in README.md:47 but does not exist** → falls into `*)` → `err` + exit 1. `update` is only reachable implicitly through `auto_update` (see 1.4).
- Two hard gates that abort a non-interactive run:
  - `fetch` → `die` on network failure (`install.sh:134,142`), before mode dispatch (`install.sh:476`).
  - `deps_check` installs missing packages **without asking** (`install.sh:110-120`, `apt-get install -y` at 115).
- Interactive remnants in the "non-interactive" paths:
  - proxy picker is TTY-guarded: `[[ -t 0 ]] || return 0` (`install.sh:91`) — safe under pipes/cron.
  - `read -r -p "按回车进入管理面板..." _` at `install.sh:383` (server) and `install.sh:445` (client) → under `</dev/null` returns immediately, then hands off to the interactive panel (`install.sh:384`, `446`), which itself exits on the first EOF (`src/sing-box.sh:184`).

### 1.4 Existing-install detection

```
install.sh:470-473
if [[ -d /run/systemd/system ]] && systemctl is-active sing-box && [[ -x "$SRV_ROOT/sing-box.sh" ]]; then
    existing; exit $?
fi
```
`existing()` (`install.sh:450-468`) prints status, then calls `auto_update` (silently updates scripts from GitHub, `install.sh:251-278`), then enters the panel. Consequence: **on an already-running server, `install.sh server` never reinstalls** — it silently updates scripts and opens the panel. Client-side detection is separate and local (`install.sh:390`, `[[ -f "$CLI_ROOT/conf/00-mixed.json" ]]`).

### 1.5 Install locations (definitive)

| Thing | Path | Evidence |
|---|---|---|
| Server root | `/root/catmi/sing-box` | `install.sh:11`, `lib.sh:12` |
| Server configs | `$SRV_ROOT/config/*.json` | `install.sh:283`, `lib.sh:13` |
| Server modules / panel | `$SRV_ROOT/conf/*`, `$SRV_ROOT/sing-box.sh` | `install.sh:284-286` |
| Server binary | `$SRV_ROOT/sing-box` | `lib.sh:16` |
| Server artifacts | `$SRV_ROOT/out`, `$SRV_ROOT/backup`, `$SRV_ROOT/share/shares` | `install.sh:283`, `lib.sh:14-15`, `share.sh:13-14` |
| Upstream source cache | `$SRV_ROOT/src-upstream` (git clone/tarball) | `install.sh:13,124-145` |
| Client root | `/opt/sb-client` | `install.sh:12`, `client.sh:274` |
| Client entrypoint | `/usr/local/bin/sb-client` | `install.sh:393-394` |
| Client conf / nodes / ui / share-state | `$CLIENT_ROOT/{conf,nodes,ui,share-state}` | `client.sh:276-293` |
| Client helper scripts | `$CLIENT_ROOT/share-state/{to_sb.py,sub_server.py}` | `install.sh:399-404` |

---

## 2. SERVER role

### 2.1 Install path (and its defect)

`do_server` (`install.sh:281-385`):

```
install.sh:283  mkdir -p "$SRV_ROOT"/{conf,config,out,backup,share/shares}
install.sh:284  cp -rf "$SRC_DIR/src/conf/." "$SRV_ROOT/conf/"
install.sh:285-286  cp sing-box.sh + chmod +x
install.sh:288-292  if no binary: (cd $SRV_ROOT && SB_ROOT=$SRV_ROOT bash conf/core.sh install)
install.sh:293-328  systemd unit written (294-306), daemon-reload/enable (325-326)
install.sh:316-324  share service bootstrap:
install.sh:317        printf '  %s 公共分享服务: ' "$ARROW"      <-- ★ unbound
install.sh:330-333  first-time base config via  sing-box.sh init
install.sh:335-342  SB_ROOT=... bash sing-box.sh check   (die on failure)
install.sh:349-351  systemctl restart sing-box + is-active
install.sh:383-384  read; bash sing-box.sh
```

**Defect (blocking for automation):** `ARROW` is never assigned anywhere in the repo (single occurrence: `install.sh:317`; `grep -rn ARROW` → 1 hit). With `set -u` at `install.sh:9`, bash aborts the whole script there (`ARROW: unbound variable`, exit 1 — behaviour verified in a standalone reproduction). The enclosing `if [[ -f "$SRV_ROOT/conf/share_client.py" ]]` is **always true** on a fresh install because `share_client.py` was just copied at line 284. Therefore, on every systemd host the sequence stops **before** `systemctl daemon-reload/enable` (325-326), **before** base-config seeding (330-333), **before** `sing-box check` (335) and **before** `systemctl restart` (349). The unit file itself has already been written (294-306).
A second, cosmetic-but-real bug in the same block: `close_port 9292` (`install.sh:361`) is undefined repo-wide (`grep -rn close_port` → only this call), so that line would print `command not found` (it is unreachable today because line 317 aborts first).

### 2.2 Per-protocol node creation: argv or prompts?

Every protocol module is a standalone executable with the **same 4-verb CLI**, guarded so that sourcing does not trigger it:

```
reality.sh:235   if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
reality.sh:236-240   case "${1:-}" in add) add_config;; list) list_configs;; del) delete_config;; check) sb_check;;
reality.sh:241-258   *) interactive while-loop menu
```
Same shape in `hysteria2.sh:444`, `anytls.sh:456`, `vless.sh:336`, `shadowsocks.sh:145`, `tuic.sh:192`, `vmess.sh:392`, `trojan.sh:329`, `naive.sh:177`, `shadowtls.sh:136`.
Note: the design doc (`design/architecture-design.md:90`) promises `add | list | del | modify | regen`; **`modify` and `regen` are ABSENT** in every module.

`add` itself never takes argv. It prompts (or reads env). Prompt set for a typical module (`vless.sh:87-135`):

| # | Prompt | Function / guard | Env override |
|---|---|---|---|
| 1 | server address menu (1 IPv4 / 2 IPv6 / 3 manual) | `ask_server_addr` `lib.sh:417`; **batch branch at `lib.sh:426-433`** | `SB_SERVER_ADDR` (only when `SB_BATCH` set) |
| 2 | node name prefix | `sb_ask_server_name_hook` `lib.sh:576` → `sb_ask_server_name` `lib.sh:526` → `safe_read` | `SB_SERVER_NAME`, `SB_NO_NAME_PROMPT` |
| 3 | listen port | `safe_read_port` `lib.sh:110`; batch branch `lib.sh:112-114` | `SB_BATCH_PORT_START/END` |
| 4 | preset scheme | `sb_ask_preset` `lib.sh:1764`, **returns early at 1771 when `SB_BATCH`** | — |
| 5 | transport (ws/grpc/http/httpupgrade/tcp) | `sb_ask_transport` `lib.sh:873`, **batch branch at 879** | `SB_BATCH_TRANSPORT` |
| 6 | cert scheme (real / self-sign / REALITY) | `vless.sh:20-85` (`ask_cert`), raw `read` at `vless.sh:45` | `SB_BATCH_CERT`, `SB_BATCH_CERT_CRT/KEY/DOMAIN`, `SB_FORCE_TLS_REALTY` |
| 7 | access mode (direct / CDN / CDN+nginx) | `ask_access_mode` `lib.sh:2099`; batch forced to `direct` at `2137-2140`, or `cdn-nginx` at `2127-2130` | `SB_BATCH_CDN` |
| 8 | flow (vision) | `sb_ask_flow` `lib.sh:1615`, batch branch 1625 | `SB_BATCH_FLOW` |
| 9 | multiplex tier | `sb_ask_multiplex` `lib.sh:1905`, batch branch 1930 | `SB_BATCH_MUX`, `SB_BATCH_MUX_PROFILE` |
| 10 | ECH | `sb_ask_ech` `lib.sh:1241`, batch branch 1248 | `SB_BATCH_ECH` |
| 11 | uTLS fingerprint (artifact render) | `ask_utls_fingerprint` `lib.sh:3047` | `SB_UTLS_FP` |

**Working non-interactive node-create invocation (the only safe contract):**

```bash
cd /root/catmi/sing-box
SB_ROOT=/root/catmi/sing-box \
SB_BATCH=1 SB_NO_RELOAD=1 \
SB_SERVER_ADDR=203.0.113.7 SB_LISTEN_ADDR=:: \
SB_BATCH_PORT_START=30000 SB_BATCH_PORT_END=30100 \
SB_BATCH_TRANSPORT=ws \
SB_BATCH_CERT=self \
bash conf/vless.sh add </dev/null
```
Empirically confirmed shape (dry-run logs `/tmp/batch-reality.log`, `/tmp/batch-vless.log`): under `SB_BATCH=1` every `safe_read` prints `(batch→默认: …)` and returns its default, every bare `read` hits EOF and takes the `*)`/empty branch, and the module proceeds to `write_config` → `sb_check`. With `SB_BATCH` **unset**, `ask_server_addr`'s `read` fails and the function hits `|| { echo; return 0; }` (`lib.sh:436`), returning an **empty server address** → the generated `out/sb_client-*.json` contains a broken node. So `SB_BATCH=1` is mandatory for a control plane.

Artifact/verification tail of every `add` (e.g. `reality.sh:126-151`):
```
reality.sh:126  backup_config config
reality.sh:127  write_config "$file" "$json"      # jq -e validation, lib.sh:2295
reality.sh:128-132  sb_check || rm -f "$file"     # whole-dir check, rollback single file
reality.sh:133  sb_reload                        # skipped when SB_NO_RELOAD=1 (lib.sh:2959)
reality.sh:146  write_out ...                    # out/sb_client-<tag>.json + mihomo yaml + sb_share-<tag>.txt
reality.sh:147  open_port "$listen_port"         # firewall mutation
```

### 2.3 Node file layout

- Server inbound config: `$SB_CONFIG_DIR/<proto>-NN.json` (`reality.sh:86`, `lib.sh:811`), index from `get_next_index` (`lib.sh:2268-2285`, zero-padded `%02d`).
- Inbound `tag` ≠ filename: `tag="${PROTO}${idx}"` plus form suffix (`reality.sh:86-87`, `tag_form_suffix` `lib.sh:2244-2266`), e.g. file `vmess-01.json` with tag `vmess01-TLS`.
- Client artifacts (per node): `out/sb_client-<tag>.json`, `out/sb_client-<tag>.yaml` (mihomo), `out/sb_share-<tag>.txt`, `out/sb_links-all.txt`, `out/sb_meta-<tag>.json` (`reality.sh:155-181`, `lib.sh:3470-3475`).
- Aggregate: `out/sb_client-all.json` (+ `.yaml`) via `gen_full_profile` (`share.sh:125-190`).
- Shared REALITY keypair: `out/reality-keys.json` (`reality.sh:12-29`); self-signed certs: `$SB_ROOT/cert` (`lib.sh:3211-3222`).
- Backups: `$SB_BACKUP_DIR/<timestamp>` (`lib.sh:2364-2370`), plus `$SB_ROOT/backup/scripts-*` for script rollback (`install.sh:218-233`).

### 2.4 Config assembly and validation

```
service:  ExecStart=$SRV_ROOT/sing-box -D $SRV_ROOT -C $SRV_ROOT/config run
          (install.sh:300; core.sh:124 writes the same shape, but with LimitNOFILE
           and AmbientCapabilities at core.sh:128-130 and After=network.target)
validate: "$SB_BIN" check -D "$SB_ROOT" -C "$SB_CONFIG_DIR"
          (lib.sh:2311, lib.sh:2291 quiet variant, lib.sh:2355 for a candidate binary)
CLI:      SB_ROOT=... bash sing-box.sh check     (src/sing-box.sh:310, exit code propagated at 321)
```
`sb_check` deliberately also validates every client artifact with `check -c` (`lib.sh:2321`, `2328-2350`) — so `config_validate` fails if any `out/sb_client-*.json` is invalid, not just the server configs.

### 2.5 Service names

- Server: `sing-box.service` (`install.sh:294`, `core.sh:118`, `lib.sh:17` `SB_SERVICE=sing-box`).
- Deprecated/removed: `sing-box-share.service` — actively disabled and deleted during install (`install.sh:357-363`) and listed for cleanup in `uninstall.sh:15`.
- Server shares now ride the **external** `proxy-share-service` (see §6).

### 2.6 Uninstall entry (server)

- Menu path: `sing-box.sh` → `core_menu` option `7` → `run_module uninstall.sh` (`src/sing-box.sh:103,113`). No `uninstall` verb exists in the `sing-box.sh` CLI switch (`src/sing-box.sh:308-319`) → **ABSENT at top level**.
- Direct: `bash conf/uninstall.sh` (menu, `uninstall.sh:265-277`) or `bash conf/uninstall.sh --force` (`uninstall.sh:264`).
- `--force` **does not** skip confirmation: it only sets `FORCE=1`, which is never read; `do_uninstall` still reads at `uninstall.sh:182`. `--wipe` is documented (`uninstall.sh:5`) but **ABSENT** (no reference anywhere).
- Kernel-only uninstall: `bash conf/core.sh uninstall` (`core.sh:236`) → prompts at `core.sh:207`; preserves `config/`, `out/`, `cert/` (`core.sh:199-204`).

---

## 3. CLIENT role

### 3.1 Install / run

Two layers:

1. `install.sh client` → `do_client` (`install.sh:387-447`): copies `client.sh` to `/usr/local/bin/sb-client` (393), `to_sb.py`/`sub_server.py` into `$CLIENT_ROOT/share-state` (399-404), installs kernel via `CLIENT_ROOT=$CLI_ROOT bash /usr/local/bin/sb-client install` (409), then either refresh-only (already installed, 412-419) or `sb-client init` (421), then `sb-client install-ui` (427).
2. `client.sh` itself has a full CLI (`client.sh:2315-2333`):
   `install | uninstall | init | add <url|file> | list | del <tag> | update | check | start | stop | restart | reload | status | service | settings | install-ui | info`.
   With **no argv** it enters the panel (`client.sh:2311-2313`).

### 3.2 Service names and config location

```
client.sh:318  SB_UNIT_NAME="sb-client"          -> /etc/systemd/system/sb-client.service
client.sh:319  SB_UNIT_ADHOC="sb-client-adhoc"   -> transient fallback (no systemd)
client.sh:929  SUB_UNIT="sb-client-sub"          -> config-distribution service (port 9293)
client.sh:437  ExecStart=$CLIENT_BIN run -D $CLIENT_CONF -C $CLIENT_CONF
client.sh:463  cfg_check: "$CLIENT_BIN" check -D "$CLIENT_CONF" -C "$CLIENT_CONF"
```
Paths (`client.sh:274-301`): `CLIENT_ROOT=/opt/sb-client`, `CLIENT_BIN=$CLIENT_ROOT/core/sing-box`, `CLIENT_CONF=$CLIENT_ROOT/conf`, `CLIENT_NODE_DIR=$CLIENT_ROOT/nodes`, `CLIENT_UI=$CLIENT_ROOT/ui`. Defaults are env-overridable and **also** sourced from `/etc/sb-client.env` (`client.sh:19`). Ports: `PORT_MIXED=2080`, `PORT_CLASH=19090`, `BIND_LAN=0.0.0.0`, `CLASH_LISTEN=0.0.0.0` (`client.sh:279-282`).

`do_init` (`client.sh:687-709`) is fully non-interactive: writes `00-mixed.json`, `01-clash.json`, `02-dns.json`, regenerates the selector, installs the unit, then starts.

### 3.3 Node import

`client.sh add <share-url | local json>` (`client.sh:1124-1190+`):
- URL branch fetches with proxy auto-detect (`client.sh:1131-1148`), local branch copies the file (1150).
- Native sing-box JSON is accepted as-is; anything else goes through `share-state/to_sb.py` (1158-1201).
- **Non-interactive requirement:** for foreign formats from a URL, a node-name prefix is mandatory. If stdin is closed and `SB_SUBS_PREFIX` is unset it **fails with an explicit message** (`client.sh:1176-1187`). Correct unattended form:
  ```bash
  SB_SUBS_PREFIX=mysrv client.sh add 'https://…'
  ```
- Registration of subscriptions: `$CLIENT_ROOT/subscriptions.json` (`client.sh:288`, `1230-1239`).

### 3.4 Batch client config generation

There is **no** "generate N client configs" CLI on the client. The closest constructs are:
- `regen_selector` (`client.sh:712-…`): merges `nodes/node-*.json` into `conf/90-outbounds.json` — triggered by `init`, `add`, `del`, `update`.
- `gen_sub_config` (`client.sh:868+`): snapshot at `share-state/sub.json` for the status page only.
- `sub_server.py`: live merge per request (see §6.2).

Server-side batch client artifact generation is `gen_full_profile` (`share.sh:125`) + the per-node `write_out` in each protocol module.

### 3.5 `sub_server.py` role (client-side config distribution)

`src/client/sub_server.py` (382 lines) = a single-purpose HTTP server that hands the client's **merged but inbound-less** config to other LAN devices.

- Bind fixed to `0.0.0.0` (`sub_server.py:23`), path prefix `/sub/` (`:24`), default port `9293` (`:354`, `client.sh:289`).
- Routes: `/sub/<token>` (outbounds+dns+route) and `/sub/<token>/tun` (adds a `tun` inbound, `sub_server.py:54-61,126-155`).
- Auth = bearer-in-path token, re-read per request (`sub_server.py:309-319`); wrong/missing token → **404** (`:290-297`). Token file `$CLIENT_ROOT/share-state/sub-token`, 32 hex, mode 600 (`client.sh:897-910`).
- Merge semantics: every `.json` under `conf/` is `dict.update`-merged, then `inbounds` and `experimental` are stripped (`sub_server.py:98-113`) — i.e. the LAN peer never receives the local mixed/clash inbound or UI path.
- CLI: `--port`, `--token-file`, `--config-dir` (`sub_server.py:353-357`). Unit: `sb-client-sub.service` with `ExecStart=/usr/bin/env python3 <sub_server> --port N --token-file F --config-dir D` (`client.sh:932-950`).

---

## 4. `src/conf/batch.sh` — full-protocol batch generator (825 lines)

### 4.1 Invocation contract

```
batch.sh:820-825
case "${1:-}" in
    wipe)  wipe_all_nodes ;;
    main)  main ;;
    *)     main ;;
esac
```
There is **no generator argv verb.** `bash conf/batch.sh`, `bash conf/batch.sh main`, and `bash conf/batch.sh anything` all land in the interactive menu:

```
batch.sh:794-818  main()
  1) batch_main                       (ask everything)
  2) export SB_BATCH_QUICK=1; batch_main        (only port range asked)
  3) export SB_BATCH_OVERWRITE=1 SB_BATCH_QUICK=1; batch_main   (force overwrite)
  4) wipe_all_nodes
  0) return
batch.sh:802  read -r -p "请输入选项 [0-4]: " c || { echo; exit 0; }
batch.sh:816  read -r -p "按回车键返回主菜单..." _ || { echo; exit 0; }
```
`bash conf/batch.sh wipe` → `wipe_all_nodes` (`batch.sh:88-180`) → **requires the literal string `yes`** (`batch.sh:117-121`).

### 4.2 Env contract actually honoured

| Var | Effect | Evidence |
|---|---|---|
| `SB_BATCH_QUICK=1` | skips address / cert / CDN / mux / hy2 / ECH / overwrite prompts | `238, 271, 334, 400, 442, 489, 513, 567` |
| `SB_NONINTERACTIVE=1` | only skips the **port-range** question (auto 20000+random .. +5000) | `294-299`; also honoured in `lib.sh:708` |
| `SB_BATCH_PORT_START` / `SB_BATCH_PORT_END` | fixed port window (highest priority) | `292-293`, exported 319 |
| `SB_BATCH_OVERWRITE=1` | wipe existing protocol configs first (skips the skip/overwrite question) | `557-559` |
| `SB_BATCH_CERT` (`real`\|`self`), `SB_BATCH_CERT_CRT/KEY/DOMAIN` | cert scheme broadcast to every module | `256-286` |
| `SB_BATCH_CDN` / `SB_BATCH_CDN_DOMAIN` | CDN for vless/vmess/trojan (`cdn-nginx` access mode) | `326-362`, `lib.sh:2127` |
| `SB_BATCH_CDN_TRANSPORTS` | `ws`, `grpc`, `ws grpc` | `480-502` |
| `SB_BATCH_ECH` | ECH on CDN nodes | `511-537` |
| `SB_BATCH_MUX` / `SB_BATCH_MUX_PROFILE` | multiplex tier for vless/vmess/trojan/ss | `387-424` |
| `SB_BATCH_HOP` / `SB_BATCH_OBFS` | hysteria2 port-hop range / salamander obfs | `435-473` |
| `SB_BATCH_TRANSPORT` | per-module transport (default `ws`) | `606`, `lib.sh:879-880` |
| `SB_NO_RELOAD=1` | suppress per-module restart; one reload at the end | `599`, `lib.sh:2959` |
| `SB_FORCE_TLS_REALTY=1` | forces REALITY form for the vmess/trojan/anytls second variant | `637`, `lib.sh:740` |
| `SB_SERVER_ADDR` / `SB_LISTEN_ADDR` | client-facing address vs bind address | `219-249`, `lib.sh:426`, `lib.sh:298` |

`README.md:185` and `README.md:343` advertise `SB_BATCH_PORT_START=… bash conf/batch.sh` / `SB_BATCH_OVERWRITE=1 … bash conf/batch.sh` as "非交互调用". **That is not true as written** — without a piped menu answer the script blocks on `batch.sh:802`.

### 4.3 What it generates (per run)

1. `init_base` (best-effort, `batch.sh:199`) → `00-log.json`, `00-direct.json`, `base config`.
2. **10 primary nodes** — `PROTOS=(reality hysteria2 anytls vless shadowsocks tuic vmess trojan naive shadowtls)` (`batch.sh:27`), each via
   `SB_BATCH=1 SB_NO_RELOAD=1 <env…> timeout 240 bash conf/<proto>.sh add </dev/null >/tmp/batch-<proto>.log` (`batch.sh:599-609`).
3. **3 REALITY variants** — `vmess/trojan/anytls` again with `SB_FORCE_TLS_REALTY=1` (`batch.sh:623-646`), → `<proto>-02.json`.
4. **CDN transport variants** — for `vless/vmess/trojan` × `grpc` (when `SB_BATCH_CDN` and >1 transport) (`batch.sh:654-698`).
5. One whole-directory `sb_check` (`batch.sh:702-706`), one `sb_reload` (`710`).
6. `prune_orphan_artifacts` (`batch.sh:44-66,768`) — deletes stale `out/sb_client-*` whose tag no longer exists.
7. `bash conf/share.sh create-all </dev/null` and prints the URL (`batch.sh:773`).
8. `sb_cdn_autosetup` — writes nginx locations (`batch.sh:781`).

Output locations: `$SB_CONFIG_DIR/<proto>-NN.json`, `$SB_OUT_DIR/sb_client-<tag>.{json,yaml}`, `$SB_OUT_DIR/sb_share-<tag>.txt`, `$SB_OUT_DIR/sb_client-all.json`, plus `/tmp/batch-*.log` per module.

### 4.4 Can it run unattended? — Yes, with a piped menu byte (verified)

Verified dry-run (repo untouched, `SB_ROOT=/tmp/sb-audit`):

```bash
printf '2\n' | SB_ROOT=/tmp/sb-audit bash src/conf/batch.sh ; echo $?   # -> 0
```
It ran through `①` address, `②` cert (fell back to self-sign: "本机没有真实证书"), port range (random branch, `batch.sh:304-307`), all 10 protocols and all 3 variants **with no further stdin**, and terminated on the EOF of `batch.sh:816`.

Caveats for a control plane:
- **Exit code is always 0** (the `exit 0` at `batch.sh:816` swallows `batch_main`'s `return 1`). Verified: run ended with `全协议批量验证失败` and still `exit=0`. Never trust the exit status; verify with `sing-box.sh check` + config-dir inspection.
- Fully-frozen variant without relying on EOF defaults (recommended):
  ```bash
  printf '2\n' | SB_ROOT=/root/catmi/sing-box \
    SB_NONINTERACTIVE=1 SB_BATCH_QUICK=1 \
    SB_BATCH_PORT_START=30000 SB_BATCH_PORT_END=30100 \
    SB_BATCH_TRANSPORT=ws SB_BATCH_CERT=self SB_BATCH_CDN=0 \
    SB_SERVER_NAME=srv1 bash conf/batch.sh
  ```
  (`SB_BATCH_QUICK` is also exported by menu option 2 itself, `batch.sh:810`.)
- It performs **network + firewall + nginx + share-service** side effects (§8) — not a "generate into a sandbox" operation.

---

## 5. Version detection

| Layer | Mechanism | Evidence |
|---|---|---|
| Project version | `VERSION` = first 12 hex of `sha1` over all `src/**` files' contents (not the git SHA; differs from HEAD `45c7c57…` while `VERSION` is `63f7afcfa0e3`) | `tools/gen_version.sh:1-11`, `VERSION` |
| Remote version probe | `curl -fsSL --max-time 8 "$REPO/raw/refs/heads/main/VERSION"` compared string-wise; equal ⇒ "already latest", zero download | `install.sh:190-196` |
| Installed server version | `cat "$SRV_ROOT/VERSION"` for panel version; printed by `status_block` | `install.sh:157-160`, `rsync_files` copies it at `install.sh:168` |
| Kernel version (server) | `"$SB_ROOT/sing-box" version \| head -1 \| awk '{print $3}'` | `install.sh:148`, `lib.sh:3009`, `core.sh:37` |
| Kernel version (client) | `"$CLIENT_ROOT/core/sing-box" version` | `install.sh:155,410`, `client.sh:586,613` |
| Latest upstream kernel | GitHub API `releases/latest` + redirect-tag fallback on 403 rate limit | `core.sh:39-47`, `client.sh:589-595` |
| Domain blocking | Version only affects upgrade decisions; the baseline documented is 1.14.x | `README.md`, `design/architecture-design.md:4` |

---

## 6. Share integration

### 6.1 Server side (`share.sh` 672 lines)

**Storage moved out of the repo**: `share.sh:1-9` states the store/lifecycle (token, TTL, max_uses, counters, expiry) belongs to the **public service `proxy-share-service`** (shared by M/SB/X), and SB is only a client of it. The local `$SB_ROOT/share/shares/` dir is created (`share.sh:13-16`) but is **legacy** — `batch.sh:150-157` only uses it to delete leftovers.

Adapter = `src/conf/share_client.py` (`share.sh:30`), always invoked through `_sb_share_api()` (`share.sh:50`).

**Process model / API used** (`share_client.py`):
| Item | Value | Evidence |
|---|---|---|
| Base URL | `http://127.0.0.1:<actual_port>` | `share_client.py:104-105` |
| Port discovery | `/run/proxy-share-service/port` → `/etc/proxy-share-service/env` (`SHARE_PORT=`) → `$SHARE_PORT` → `9443` | `share_client.py:64-101`; `share.sh:33-37` |
| Admin auth | `Authorization: Bearer <token>`, token file `/etc/proxy-share-service/admin.token` | `share_client.py:66,108-128` |
| Endpoints | `GET /api/v1/health`; `GET /api/v1/shares?provider=…&type=…`; `GET /api/v1/shares/<tok>?provider=…`; `POST /api/v1/shares`; `PUT /api/v1/shares/<tok>`; `DELETE /api/v1/shares/<tok>?provider=…` | `share_client.py:156,208,214,254,274,280` |
| Tenant isolation | every list/delete carries `provider=sing-box` | `share_client.py:63,205,214,280` |
| Auto-install of the service | `ensure` downloads `https://raw.githubusercontent.com/mi1314cat/Share-Service/main/install.sh` and runs `bash <file>` | `share_client.py:177-196` |

**Share URL model:** `http://<server-ip>:<public-port>/share/<token>` (`share.sh:116-120`), IPv6 bracketed by `sb_url_host`.

**Server-side CLI verbs** (`share.sh:597-…`, guarded by `[[ "${BASH_SOURCE[0]}" == "$0" ]]`):

| Verb | Line | Reads stdin? |
|---|---|---|
| `create <tag> [max_uses=1] [ttl_hours=24]` | 599 | **No** → SUPPORTED |
| `create-all [max_uses] [ttl_hours]` | 601-605 | No (calls `gen_full_profile` then `create_share all`) |
| `regen-aggregate` | 606-617 | No — the single收口 point for "refresh all share contents" |
| `list` | 618 | No (JSON array to stdout) |
| `check [tag\|all]` | 619-624 | No |
| `revoke-tag <tag>` | 625-627 | No |
| `del <idx\|token\|tag>` | 628-634 | No |
| `toggle <x>` / `regen <x>` | 635-636 | No |
| (no verb) | 637 | interactive menu (`read` at 646 etc.) |

`create_share` (`share.sh:243-310`) itself reads nothing; it (a) ensures the service, (b) **revokes every existing token with the same `meta.tag`** (`share.sh:262-285`), (c) runs a consistency check (`sb_share_consistency_check`, `share.sh:431`) and refuses to publish on mismatch, (d) POSTs the config bytes as `--type node` with `--meta '{"tag":…}'`, (e) prints the URL and tees `out/share_tag-<tag>.txt`.

### 6.2 Client side token model (distinct from server shares!)

| | Server share | Client LAN distribution |
|---|---|---|
| Server | `proxy-share-service` (external, port ≈9443) | `sub_server.py` (in-repo, port `9293`) |
| URL | `http://ip:<port>/share/<token>` | `http://ip:9293/sub/<token>` (+`/tun`) |
| Token store | service-side, admin-token API | `$CLIENT_ROOT/share-state/sub-token` (32 hex, chmod 600, `client.sh:897-910`) |
| Auth failure | service-determined | 404 (`sub_server.py:290-297,313-319`) |
| Content | `out/sb_client-<tag>.json` byte copy | live merge of `conf/*.json`, `inbounds`+`experimental` stripped |
| Unit | `proxy-share-service` | `sb-client-sub.service` (`client.sh:929`) |

---

## 7. Capability matrix

Legend: **S** = SUPPORTED (exact invocation), **I** = INTERACTIVE_ONLY (prompt sequence given), **A** = ABSENT.

| Capability | Status | Exact invocation / prompt sequence | Evidence |
|---|---|---|---|
| `install_server` | **S (defective)** | `SRV_ROOT=/root/catmi/sing-box bash install.sh server </dev/null` — installs files, kernel, unit; **aborts at line 317** before `daemon-reload/enable`, base config, `check`, `restart`. Recovery: run `bash conf/core.sh install` then `bash sing-box.sh init` then `systemctl daemon-reload && systemctl enable --now sing-box`. | `install.sh:281-385`, defect at `317` (only ARROW ref in repo), `9` (`set -u`) |
| `install_client` | **S** | `CLI_ROOT=/opt/sb-client bash install.sh client </dev/null` (proxy prompt is TTY-guarded `install.sh:91`; tail `read` at 445 exits on EOF) | `install.sh:387-447` |
| `uninstall_server` | **I** (pipeable) | `printf 'yes\ny\ny\ny\n' \| bash conf/uninstall.sh --force` — prompts in order: `confirm uninstall? (literal "yes")` → `clean fw rules? [y/N]` → `remove nginx CDN block? [Y/n]` → `delete $SRV_ROOT? [y/N]`; a 5th orphan-rule confirm appears conditionally. `--force` is a no-op flag. | `uninstall.sh:182,200,214,246,254`; `264`; `FORCE` never used |
| `uninstall_client` | **I** (pipeable) | `printf 'yes\ny\n' \| CLIENT_ROOT=/opt/sb-client client.sh uninstall` — prompts `输入 yes` then `delete $CLIENT_ROOT? [y/N]` | `client.sh:544-580` (`558`, `569`) |
| `update_project_scripts` | **S (indirect)** | Re-run `bash install.sh` (no argv) on a **running** server → `existing()` → `auto_update` (VERSION probe → git/tarball → `bash -n` + `ast.parse` sanity → auto-rollback). No `update` verb exists (`install.sh update` → error). Manual equivalent: `git -C $SRV_ROOT/src-upstream fetch && reset --hard FETCH_HEAD` + copy `src/conf`. | `install.sh:184-278`, `470-473`, gate `471`; menu-only `src/sing-box.sh:76-92` |
| `update_kernel` | **S** | `SB_ROOT=/root/catmi/sing-box bash conf/core.sh install [<ver>]` or `... bash conf/core.sh update` (no stdin; transactional: pre-check with candidate binary, rollback on failure) | `core.sh:218-233`, `77-114`, `141-191` |
| `start/stop/restart` (server) | **S for `restart` only** | `SB_ROOT=… bash sing-box.sh restart` (does `check` then `systemctl restart`, `lib.sh:2958-3005`). `start`/`stop` verbs **A** in the CLI switch → use `systemctl start\|stop sing-box`. | `src/sing-box.sh:311-312`; `lib.sh:2958,2998` |
| `start/stop/restart` (client) | **S** | `CLIENT_ROOT=/opt/sb-client client.sh start\|stop\|restart\|reload\|status` | `client.sh:2315-2333`, `1837-1893` |
| `node_create` | **S (via module, needs `SB_BATCH`)** | `cd $SRV_ROOT && SB_ROOT=$SRV_ROOT SB_BATCH=1 SB_NO_RELOAD=1 SB_SERVER_ADDR=<ip> SB_LISTEN_ADDR=:: SB_BATCH_PORT_START/END … SB_BATCH_TRANSPORT=ws SB_BATCH_CERT=self bash conf/<proto>.sh add </dev/null` — one of `reality\|hysteria2\|anytls\|vless\|shadowsocks\|tuic\|vmess\|trojan\|naive\|shadowtls`. **Not** reachable from `sing-box.sh` (its `node` verb opens the menu, `src/sing-box.sh:315`). Without `SB_BATCH` ⇒ empty server address ⇒ broken artifact. | `reality.sh:236`, `vless.sh:90-102`, `lib.sh:426-433`, `lib.sh:112-114`, `lib.sh:879-880` |
| `node_delete` | **I** (pipeable) | `printf '1\ny\n' \| bash conf/<proto>.sh del` — prompts `输入要删除的编号` then `确认删除编号 N? [y/N]`. Non-interactive "delete by tag" is **A** (no argv form). | `reality.sh:198-232` (`200`,`203`); same shape in all modules |
| `batch_generate` | **I by default; S with one piped byte** | `printf '2\n' \| SB_NONINTERACTIVE=1 SB_BATCH_PORT_START=… SB_BATCH_PORT_END=… bash conf/batch.sh` (verified: runs unattended, **exit code always 0**). Force-overwrite: `printf '3\n' \| …`. Destructive wipe: `printf 'yes\n' \| bash conf/batch.sh wipe`. | `batch.sh:810-811,794-818,820-825`, `816` (exit 0) |
| `config_validate` | **S** | server: `SB_ROOT=$SRV_ROOT bash sing-box.sh check` (exit 0/1, errors on stderr, also validates every `out/sb_client-*.json`); client: `CLIENT_ROOT=/opt/sb-client client.sh check`; per module: `bash conf/<proto>.sh check`; raw: `$SB_BIN check -D $SB_ROOT -C $SB_CONFIG_DIR` | `src/sing-box.sh:310`+`321`; `lib.sh:2307-2350`; `client.sh:2009`; `reality.sh:240` |
| `node_list_read` | **Partial** | Reliable machine-readable path is the filesystem: `jq -r '.inbounds[]\|.tag+" "+((.listen_port)\|tostring)' $SRV_ROOT/config/[0-9][0-9]-*.json`. Script-level: `bash conf/share.sh list` → JSON (needs the public service); `bash conf/<proto>.sh list` → **human text on stderr**, no stable schema (`reality.sh:184-196`). Client: `client.sh list` → tags on stdout (`client.sh:2320`). A dedicated server "node list" JSON API is **A**. | as cited |
| `share_generate` | **S** | `SB_ROOT=$SRV_ROOT bash conf/share.sh create <tag> [max_uses] [ttl_hours]` → prints `http://…/share/<token>`; all-nodes link: `bash conf/share.sh create-all [max_uses] [ttl_hours]`; refresh: `bash conf/share.sh regen-aggregate`; revoke: `bash conf/share.sh revoke-tag <tag>`. Note it revokes any prior token for the same tag, and (first run) may **auto-install** `proxy-share-service` from GitHub. | `share.sh:597-636`, `243-310`, `share_client.py:177-196` |

Additional (not requested but relevant): `bash conf/artifacts.sh json|yaml|share|all|links|merged|single|path` (`artifacts.sh:204-214`, also reachable as `sing-box.sh artifacts <verb>`, `src/sing-box.sh:317`), `bash conf/dns.sh init|show|addserver|delserver|final|ads|ads-off|fakeip|fakeip-off|check` (`dns.sh:296-303`), `bash conf/portforward.sh add|list|del|check` (`portforward.sh:127-131`), `bash conf/ruleset.sh list|add|del|route|check` (`ruleset.sh:308-311`), `bash conf/outbound.sh add|list|del|share|check|selftest|swap` (`outbound.sh:1177-1186`), `bash conf/cdn.sh nginx|certs|nodes|artifacts|remove|help` (`cdn.sh:323-330`).

---

## 8. Risks

### 8.1 Correctness traps that will silently corrupt a control-plane flow

1. **`install.sh:317` `ARROW` unbound ⇒ server install aborts mid-way** (unit written, not enabled, no config, no start). Any control plane calling `install.sh server` must treat a non-zero exit + "unit exists but disabled" as the expected failure mode, and repair explicitly.
2. **`batch.sh` exit code is always 0** (`batch.sh:816`). Success must be judged by `sing-box.sh check` + re-reading `config/` + `out/`, never by `$?`.
3. **`sing-box.sh` CLI `*)` branch exits 0** on an unknown verb (`src/sing-box.sh:319` then `exit $?` at 321).
4. **`node_create` without `SB_BATCH`** produces artifacts whose `server` is empty (`lib.sh:436` returns on EOF). Always set `SB_BATCH=1` + `SB_SERVER_ADDR`.
5. **Batch is not idempotent-by-default in a predictable way**: existing protocols are *skipped* unless `SB_BATCH_OVERWRITE=1`, and overwrite changes ports/credentials/short-ids ⇒ **all previously issued share links die** (`batch.sh:553-557`, `574-580`).
6. **Tag ≠ filename** (`lib.sh:800-814`, `lib.sh:2244-2266`). Deleting `config/<proto>-NN.json` does not delete `out/sb_client-<tag>-TLS.json` unless you resolve tags from `.inbounds[].tag` (`batch.sh:35-39`).

### 8.2 Destructive operations (never call from an unattended, unobserved loop)

| Operation | Impact | Evidence |
|---|---|---|
| `batch.sh wipe` | deletes **all** protocol configs **plus** `portforward` and `outbound` configs, all `out/sb_client-*`, all share tokens; auto-rollback only if `sb_check` fails afterwards | `batch.sh:88-180`, `98-105`, `145-157`, `159-177` |
| `conf/uninstall.sh` | stops/deletes `sing-box.service`, optionally deletes `$SRV_ROOT` (all nodes, backups, certs) | `uninstall.sh:187-258` |
| `conf/core.sh uninstall` | deletes binary + unit (keeps config) | `core.sh:193-215` |
| `<proto>.sh del` | removes config + artifacts + closes firewall port + revokes that node's shares | `reality.sh:198-232`, `lib.sh:3232` |
| `client.sh uninstall` | deletes `/opt/sb-client` incl. kernel/UI/nodes | `client.sh:544-580` |
| `batch.sh` run with `SB_BATCH_OVERWRITE=1` | silent credential rotation for 3–10 protocols | `batch.sh:566-580` |

### 8.3 Firewall / system mutations performed by "just add a node"

- `open_port` mutates nft / ufw / firewalld / iptables and writes a persistent nft file `/etc/nftables.d/zz-sb-panel.nft` plus unit `sb-panel-nft.service` (`lib.sh:2695-2760`, `2766-2770`). Called from every `add` (`reality.sh:147`) and from `install.sh:367`.
- Firewall ownership bookkeeping: `$SRV_ROOT/.fw-ports` (`install.sh:27`, `lib.sh:2692`), `$SRV_ROOT/.fw-closed-ports` (`lib.sh:2775`).
- hysteria2 port-hopping installs/clears DNAT rules (README §hy2; `hysteria2.sh:135-180`).
- `systemd` unit writes: `/etc/systemd/system/sing-box.service` (`install.sh:294`, `core.sh:118`), `sb-client.service` (`client.sh:429`), `sb-client-sub.service` (`client.sh:932`), `sb-panel-nft.service` (`lib.sh:2766`).
- Nginx site files edited during batch (`sb_cdn_autosetup`, `batch.sh:781` → `cdn.sh`), and during uninstall (`uninstall.sh:231-253`).

### 8.4 Cert sharing

- One **real** cert chosen once is broadcast to all nodes (`SB_BATCH_CERT_CRT/KEY/DOMAIN`, `lib.sh:746-761`); self-signed certs are generated per node into `$SB_ROOT/cert` (`lib.sh:3211-3222`); REALITY uses a **shared** long-term keypair `out/reality-keys.json` (`reality.sh:12-29`) which `batch.sh` explicitly preserves on overwrite (`batch.sh:555`).
- Certificates are **read** from external stores (`/etc/letsencrypt/live`, nginx sites — `lib.sh:3089,3098,619`) but not copied out; `uninstall.sh` promises never to touch them (`uninstall.sh:52`).
- Consequence for a control plane: rotating the cert choice changes every node's TLS identity at once; self-signed nodes are unusable for mihomo without SPKI pin (README TLS table).

### 8.5 Supply-chain / remote-exec surface

1. `run_module` falls back to **`bash <(curl -Ls https://github.com/mi1314cat/sb-core/raw/…/conf/<mod>)`** — a *different* repo — whenever a local module file is missing (`src/sing-box.sh:20-22`).
2. `share_client.py ensure` downloads and executes `https://raw.githubusercontent.com/mi1314cat/Share-Service/main/install.sh` (`share_client.py:183-191`); this runs automatically on any `share.sh create*` / `install.sh server` path.
3. `reality_random_domain` fetches `https://raw.githubusercontent.com/mi1314cat/One-click-script/main/domains.sh` at node-create time (`lib.sh:3017-3040`) — pure data, extracted in a subshell, but it is a network dependency of `node_create`.
4. Kernel binaries are downloaded from GitHub releases with no checksum verification (`core.sh:64-75`, `client.sh:604-611`).

### 8.6 Safely callable (read-only / idempotent)

Safe, side-effect-free reads:
```bash
cat  $SRV_ROOT/VERSION
jq   ... $SRV_ROOT/config/*.json
SB_ROOT=$SRV_ROOT   bash sing-box.sh check|status|list
CLIENT_ROOT=/opt/sb-client client.sh check|status|list|info
bash conf/<proto>.sh check
bash conf/share.sh list|check
bash conf/core.sh status
$SRV_ROOT/sing-box version
```
Idempotent, reversible mutations (safe to automate with logging):
```bash
bash conf/core.sh install [ver]        # transactional, rollback on failure
bash conf/core.sh update
bash conf/<proto>.sh add               # only with SB_BATCH + explicit SB_SERVER_ADDR
client.sh init|add|start|stop|restart|reload
bash conf/share.sh create|create-all|revoke-tag|del|regen-aggregate
```
Require human confirmation: `batch.sh wipe`, `conf/uninstall.sh`, `<proto>.sh del`, `core.sh uninstall`, `client.sh uninstall`, any `SB_BATCH_OVERWRITE=1` batch run.

---

## 9. Is sourcing the modules safe for function-level calls?

| File | Sourceable? | Evidence / caveats |
|---|---|---|
| `src/conf/lib.sh` | **YES — safe** | Pure function library (`lib.sh:1-9` states the contract). Top-level side effects only: default `SB_*` vars + `export` (`12-20`), ANSI colour init (`29-36`), one `python3` IPv6 bind probe that sets `SB_LISTEN_DEFAULT` (`273-282`). No writes, no prompts, no dispatch. **This is the recommended integration point** (`source conf/lib.sh` then call `sb_check`, `sb_ask_cert`, `write_config`, `sb_reload`, `get_next_index`, `open_port`, `cleanup_node_shares`, …). |
| Protocol modules (`reality.sh` … `shadowtls.sh`) | **YES** | Dispatch is guarded: `if [[ "${BASH_SOURCE[0]}" == "$0" ]]` (`reality.sh:235` + same line in all 10). Side effects on source: re-`source lib.sh`, set `PROTO`, `CERT_DIR`, define `add_config`/`list_configs`/`delete_config`/`write_out`. Note they **overwrite** same-named helpers (`extract_cert_domain`, `ask_cert`, `write_out`) — source only one module per shell. |
| `src/conf/core.sh` | **YES (with leakage)** | Guarded at `core.sh:218`. But it sets `set -o pipefail` (`core.sh:12`) at source time and redefines `print_info/ok/warn/error` + colours (`21-25`) and its own `SB_*` defaults (`14-19`) — will clobber a caller's logging. |
| `src/conf/share.sh` | **YES** | Guarded at `share.sh:597`. Top-level `mkdir -p "$SHARED"; touch "$SHARE_BASE/.share.lock"` (`15-16`) — creates dirs only. |
| `dns.sh` / `portforward.sh` / `ruleset.sh` / `outbound.sh` / `artifacts.sh` | **YES** | All guarded by `[[ "${BASH_SOURCE[0]}" == "$0" ]]` (`dns.sh:295`, `portforward.sh:126`, `ruleset.sh:307`, `outbound.sh:1176`, `artifacts.sh:203`). |
| `cdn.sh` | **YES (heavy)** | Guard `cdn.sh:319-320`; but at load it resolves `_conf_dir`, sources `lib.sh` **and** `cdn_menu.sh` (`cdn.sh:303-318`). |
| **`src/conf/batch.sh`** | **NO — DANGEROUS** | No source guard: `case "${1:-}" in wipe) wipe_all_nodes …;; *) main;; esac` (`batch.sh:820-825`) executes on `source`. Sourcing with the caller's `$1` empty → interactive menu; with `$1=wipe` → **wipes all nodes**. If you need `batch_main`, run it as a subprocess or `set --` a harmless value *and accept the menu prompt*. |
| **`src/conf/uninstall.sh`** | **NO** | `menu` is invoked unconditionally at `uninstall.sh:278`; also sources `lib.sh` at `21-25` and `cdn_nginx.sh` at `234`. Sourcing it drops you into the uninstall menu. |
| **`src/sing-box.sh`** | **NO** | `SB_LIB` is sourced at load (`8-10`) but the file then runs the **whole CLI dispatch / menu loop** (`306-326`). |
| **`src/client/client.sh`** | **NO** | `if [[ $# -eq 0 ]]; then while true; do show_panel; done; fi` (`2311-2313`) plus the CLI `case` (`2315-2333`) execute at source time. |
| **`install.sh`** | **NO** | Top-level `existing()` gate (`470-473`), `deps_check`/`fetch` (`475-478`) and `MODE` dispatch (`480-496`) all execute at source time. |
| Python helpers (`share_client.py`, `to_sb.py`, `to_mihomo.py`, `addr_family.py`, `cdn_*.py`, `outbound_*.py`) | **YES as CLI only** | They are `__main__` scripts (`share_client.py:324-325`); import them only for their functions, all state is module-level constants read from env/`/etc`. |

**Recommended integration shape for a control plane:** never source `sing-box.sh` / `client.sh` / `batch.sh` / `uninstall.sh` / `install.sh`; invoke them as subprocesses with explicit `SB_ROOT`/`CLIENT_ROOT` + `SB_BATCH*` env and `</dev/null`. If function-level access is wanted (faster, no repeated colour/title spam), source **only** `conf/lib.sh` (plus at most one protocol module) and call `sb_check`, `sb_reload`, `write_config`, `get_next_index`, `sb_ask_cert`, `open_port`, `cleanup_node_shares`.

---

## 10. YAML manifest draft

```yaml
# ---------------------------------------------------------------------------
# control-plane manifest draft — project id: sing-box
# every path/flag below is backed by the file:line evidence in this report
# ---------------------------------------------------------------------------
project:
  id: sing-box
  name: sing-box-core (SB-Panel)
  repo: https://github.com/mi1314cat/sing-box-core
  audited_revision: 45c7c57672fc3716cba900204d75c7033a07f5dd
  version_file: VERSION            # content-hash of src/**, value 63f7afcfa0e3
  version_scheme: sha1_first12_of_src_contents   # tools/gen_version.sh
  language: bash + python3 (stdlib only)
  kernel: SagerNet/sing-box (1.14.x baseline), downloaded from GitHub releases
  roles: [server, client]          # independent roots, independent units

paths:
  server:
    root: /root/catmi/sing-box            # install.sh:11, lib.sh:12
    entrypoint: ${server.root}/sing-box.sh
    modules: ${server.root}/conf
    config_dir: ${server.root}/config     # -C target, <proto>-NN.json
    out_dir: ${server.root}/out           # sb_client-*.json|yaml, sb_share-*.txt
    backup_dir: ${server.root}/backup
    cert_dir: ${server.root}/cert
    kernel_bin: ${server.root}/sing-box
    source_cache: ${server.root}/src-upstream
    fw_registry: ${server.root}/.fw-ports
    legacy_share_dir: ${server.root}/share/shares   # only used for cleanup
  client:
    root: /opt/sb-client                  # install.sh:12, client.sh:274
    entrypoint: /usr/local/bin/sb-client  # copy of src/client/client.sh
    conf_dir: ${client.root}/conf
    node_dir: ${client.root}/nodes
    ui_dir: ${client.root}/ui
    state_dir: ${client.root}/share-state
    kernel_bin: ${client.root}/core/sing-box
    env_file: /etc/sb-client.env          # client.sh:19

services:
  server:
    unit: sing-box.service
    exec: "${server.bin} -D ${server.root} -C ${server.root}/config run"   # install.sh:300
    service_var: SB_SERVICE
  client:
    unit: sb-client.service               # client.sh:318,429
    adhoc_unit: sb-client-adhoc           # client.sh:319
    exec: "${client.bin} run -D ${client.conf} -C ${client.conf}"          # client.sh:437
  client_sub:
    unit: sb-client-sub.service           # client.sh:929,944
    port: 9293                            # client.sh:289
  external:
    share_service: proxy-share-service    # NOT owned by this project
    admin_token: /etc/proxy-share-service/admin.token
    port_file: /run/proxy-share-service/port
    fallback_port: 9443

env_contract:
  universal:
    SB_ROOT: server root override
    SB_CONFIG_DIR: config dir override
    SB_OUT_DIR: out dir override
    SB_BIN: kernel binary override
    SB_SERVICE: unit name override
    CLIENT_ROOT: client root override
  node_create:
    required: [SB_BATCH=1, SB_SERVER_ADDR]
    optional:
      SB_LISTEN_ADDR: bind address (default "::")
      SB_NO_RELOAD: "1 suppresses per-node restart"
      SB_BATCH_PORT_START / SB_BATCH_PORT_END: port window
      SB_BATCH_TRANSPORT: ws|grpc|http|httpupgrade|tcp
      SB_BATCH_CERT: real|self
      SB_BATCH_CERT_CRT / _KEY / _DOMAIN
      SB_BATCH_CDN: "0|1"
      SB_BATCH_ECH: "0|1"
      SB_BATCH_MUX / SB_BATCH_MUX_PROFILE
      SB_BATCH_HOP / SB_BATCH_OBFS
      SB_FORCE_TLS_REALTY: "1 forces REALITY variant"
      SB_SERVER_NAME / SB_NO_NAME_PROMPT
  batch:
    required: ["piped menu byte: 1|2|3|4 on stdin"]
    optional: [SB_BATCH_QUICK, SB_NONINTERACTIVE, SB_BATCH_OVERWRITE]
    exit_code_reliable: false             # batch.sh:816 always exits 0
  client:
    SB_SUBS_PREFIX: REQUIRED to import a foreign-format subscription non-interactively
    PORT_MIXED / PORT_CLASH / BIND_LAN / CLASH_LISTEN: written to /etc/sb-client.env

capabilities:
  install_server:
    status: supported_with_defect
    invoke: "SRV_ROOT=/root/catmi/sing-box bash install.sh server </dev/null"
    defect: "install.sh:317 $ARROW unbound under set -u -> aborts before enable/init/check/start"
    recovery: ["bash conf/core.sh install", "bash sing-box.sh init",
               "systemctl daemon-reload", "systemctl enable --now sing-box"]
  install_client:
    status: supported
    invoke: "CLI_ROOT=/opt/sb-client bash install.sh client </dev/null"
  uninstall_server:
    status: interactive_only
    invoke: "printf 'yes\\ny\\ny\\ny\\n' | bash conf/uninstall.sh --force"
    notes: "--force is a no-op flag; --wipe documented but absent"
  uninstall_client:
    status: interactive_only
    invoke: "printf 'yes\\ny\\n' | CLIENT_ROOT=/opt/sb-client client.sh uninstall"
  update_project_scripts:
    status: supported
    invoke: "bash install.sh    # no argv, on a running server -> auto_update"
  update_kernel:
    status: supported
    invoke: "SB_ROOT=/root/catmi/sing-box bash conf/core.sh install [<ver>] | update"
    transactional: true
  service_control:
    server:
      restart: supported   # bash sing-box.sh restart
      start_stop: absent   # use systemctl directly
    client:
      start_stop_restart: supported   # client.sh start|stop|restart|reload
  node_create:
    status: supported
    per_protocol: [reality, hysteria2, anytls, vless, shadowsocks, tuic,
                   vmess, trojan, naive, shadowtls]
    invoke: "cd $SRV_ROOT && SB_ROOT=$SRV_ROOT SB_BATCH=1 SB_NO_RELOAD=1 SB_SERVER_ADDR=<ip> bash conf/<proto>.sh add </dev/null"
    writes: ["config/<proto>-NN.json", "out/sb_client-<tag>.json",
             "out/sb_client-<tag>.yaml", "out/sb_share-<tag>.txt"]
    side_effects: [backup_config, sing-box check, firewall open_port, optional reload]
  node_delete:
    status: interactive_only
    invoke: "printf '<idx>\\ny\\n' | bash conf/<proto>.sh del"
    absent: "delete-by-tag argv"
  batch_generate:
    status: supported_with_piped_menu
    invoke: "printf '2\\n' | SB_NONINTERACTIVE=1 SB_BATCH_PORT_START=<n> SB_BATCH_PORT_END=<m> bash conf/batch.sh"
    generates: ["10 protocol nodes", "3 REALITY variants",
                "optional grpc CDN variants", "aggregate out/sb_client-all.json",
                "share-all token"]
    exit_code_reliable: false
  config_validate:
    status: supported
    invoke: "SB_ROOT=$SRV_ROOT bash sing-box.sh check"      # server + all client artifacts
    client: "CLIENT_ROOT=/opt/sb-client client.sh check"
  node_list_read:
    status: partial
    fs_read: "jq -r '.inbounds[]?.tag' $SRV_ROOT/config/[0-9][0-9]-*.json"
    cli: "bash conf/share.sh list   # JSON, requires share service"
    absent: "dedicated node-list JSON API"
  share_generate:
    status: supported
    invoke: "SB_ROOT=$SRV_ROOT bash conf/share.sh create <tag> [max_uses] [ttl_hours]"
    variants: ["create-all", "regen-aggregate", "revoke-tag <tag>", "del", "toggle", "regen", "list", "check"]
    url_template: "http://<ip>:<public_port>/share/<token>"
    token_model:
      owner: proxy-share-service (external)
      provider_scope: sing-box
      api: "http://127.0.0.1:<port>/api/v1/shares"
      auth: "Authorization: Bearer <admin.token>"
    side_effect: "revokes every existing token with the same meta.tag"
  client_node_import:
    status: supported
    invoke: "SB_SUBS_PREFIX=<prefix> CLIENT_ROOT=/opt/sb-client client.sh add <url|file>"
  client_lan_distribution:
    status: supported
    server: "python3 /opt/sb-client/share-state/sub_server.py --port 9293 --token-file <f> --config-dir <conf>"
    routes: ["/sub/<token>", "/sub/<token>/tun"]

sourcing_policy:
  safe: [src/conf/lib.sh, src/conf/reality.sh, src/conf/vless.sh, src/conf/vmess.sh,
         src/conf/trojan.sh, src/conf/anytls.sh, src/conf/hysteria2.sh, src/conf/tuic.sh,
         src/conf/shadowsocks.sh, src/conf/naive.sh, src/conf/shadowtls.sh,
         src/conf/share.sh, src/conf/dns.sh, src/conf/portforward.sh,
         src/conf/ruleset.sh, src/conf/outbound.sh, src/conf/artifacts.sh, src/conf/cdn.sh]
  unsafe: [src/conf/batch.sh, src/conf/uninstall.sh, src/sing-box.sh,
           src/client/client.sh, install.sh]
  caveats:
    core.sh: "sourceable but sets pipefail and redefines print_*"
    protocol_modules: "one per shell; they redefine ask_cert/write_out/extract_cert_domain"

risks:
  blocking:
    - "install.sh:317 unbound $ARROW aborts server install on systemd hosts"
    - "batch.sh:816 swallows failure exit codes"
    - "sing-box.sh:319 unknown verb exits 0"
    - "node_create without SB_BATCH emits artifacts with empty server address"
  destructive:
    - "batch.sh wipe (nodes + portforward + outbound + all share tokens)"
    - "conf/uninstall.sh (may rm -rf $SRV_ROOT)"
    - "conf/core.sh uninstall"
    - "<proto>.sh del (closes firewall port, revokes shares)"
    - "client.sh uninstall (rm -rf /opt/sb-client)"
    - "batch with SB_BATCH_OVERWRITE=1 (silent credential/port rotation)"
  system_mutation:
    - "firewall: nft/ufw/firewalld/iptables + /etc/nftables.d/zz-sb-panel.nft"
    - "systemd units: sing-box, sb-client, sb-client-sub, sb-panel-nft"
    - "nginx site files via sb_cdn_autosetup / cdn.sh"
    - "hysteria2 DNAT port-hop rules"
  remote_exec:
    - "sing-box.sh:21 fetches missing conf modules from repo mi1314cat/sb-core and bash-executes them"
    - "share_client.py:183-191 downloads and runs Share-Service install.sh"
    - "lib.sh:3017-3040 fetches domains.sh at node-create time (data only)"
    - "kernel tarballs from GitHub releases without checksum verification"
  secrets:
    - "server share tokens grant config download from public port (default 9443)"
    - "client /sub/<token> exposes merged outbounds on LAN (port 9293)"
    - "clash API secret in /opt/sb-client/.clash-secret when listening non-loopback"
```

---

### Evidence index (quick lookup)

| Topic | Lines |
|---|---|
| Server CLI verbs | `src/sing-box.sh:306-322` |
| Server main menu | `src/sing-box.sh:151-200` |
| Node-type → module map | `src/sing-box.sh:261-304` |
| Batch env guards | `batch.sh:238,271,292-318,334,400,442,489,513,567` |
| Batch per-proto spawn | `batch.sh:599-609`, `623-646`, `654-698` |
| Batch menu / dispatch | `batch.sh:794-825` |
| Client CLI | `client.sh:2315-2333` |
| Client units | `client.sh:318-319,426-449,929-961` |
| Client import non-interactive rule | `client.sh:1176-1187` |
| Uninstall prompts | `uninstall.sh:182,200,214,246,254` |
| Kernel install/update | `core.sh:64-114,141-191,218-233` |
| Share adapter | `share.sh:30-120,243-310,597-636` |
| Share service API | `share_client.py:63-105,156-282` |
| LAN distribution | `sub_server.py:23-24,280-378`, `client.sh:854-961` |
