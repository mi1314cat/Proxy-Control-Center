# mihomo--core — Control-Plane Callability Audit

- Repo: `/root/deepseek/audit-pcc/mihomo--core` (GitHub `mi1314cat/mihomo--core`)
- Revision audited: `f79fe962056a1ef3d0f0f84c52341f4b9cf21835` (branch `main`, 2026-12-01)
- Method: static read of every file in `src/`, `install.sh`, `tools/`, `docs/handover/`; plus
  *executed* source-behaviour probes (section 9) against temporary roots (`/tmp/aud_*`) so the host
  install tree was never touched. No repo file was modified.
- Legend: **SUPPORTED** = a non-interactive invocation exists today · **INTERACTIVE_ONLY** = only
  reachable through a `read`-driven menu · **ABSENT** = no code path at all.

---

## 0. One-paragraph verdict

The project is a **menu-first TUI**: 6 of the 13 requested capabilities already have real
non-interactive entry points (`install_server`, `install_client`, `update_kernel`,
`batch_generate`, `config_validate`, `share_generate`), one is read-only achievable
(`node_list_read` via `build_sub.py --list`), one exists only in systemd
(`start/stop/restart`), and the remaining five (`uninstall_server`, `uninstall_client`,
`update_project_scripts`, `node_create`, `node_delete`) are prompt-driven only. There is **no
`ASSUME_YES` / `NONINTERACTIVE` / `getopts` anywhere** in the code base (grep over `src/` and
`install.sh` returns zero hits); the only "batch" surface is `src/conf/all.sh`'s argv+env flags.
`src/client.sh` is the one panel that is safe to `source` (explicit `BASH_SOURCE` guard);
`src/server.sh` is **not** — sourcing it immediately starts the interactive main menu, and
`source src/server.sh init` calls `exit 0`, killing the caller's shell.

---

## 1. `install.sh` — bootstrap

### 1.1 Menu structure

`menu()` (`install.sh:428-443`), drawn only when neither role is installed (`smart_entry`, see 1.3):

| option | action | evidence |
|---|---|---|
| `1` | `install_server` then `enter_panel "$SRV_ROOT" server.sh` | `install.sh:437` |
| `2` | `install_client` then `enter_panel "$CLI_ROOT" client.sh` | `install.sh:438` |
| `3` | both, then client panel | `install.sh:439` |
| `0` | `exit 0` | `install.sh:440` |
| other | `err "无效选项"` (no retry loop, falls through to end of `menu()`) | `install.sh:441` |

### 1.2 Non-interactive mode — argv subcommands only (no env switch)

```bash
case "${1:-}" in
    server)  install_server; enter_panel "$SRV_ROOT" server.sh ;;
    client)  install_client; enter_panel "$CLI_ROOT" client.sh ;;
    all)     install_server; install_client; enter_panel "$CLI_ROOT" client.sh ;;
    install) menu ;;
    *)       smart_entry ;;
esac
```
`install.sh:699-705`. Documented in the file header, `install.sh:5-7`.

There is **no** `--yes`, `ASSUME_YES`, `NONINTERACTIVE`, or `getopts` parsing anywhere
(`grep -rn 'ASSUME_YES|NONINTERACTIVE|getopts' src/ install.sh` → 0 hits). Prompts are guarded
individually with `[[ -t 0 ]]` (`install.sh:197` proxy prompt, `core_install.sh:236`,
`core_mgmt.sh:224`, `all.sh:2071/2170/2419`).

Tunables that *are* honoured as environment variables:

| var | meaning | evidence |
|---|---|---|
| `REPO_RAW` | primary raw base | `install.sh:13` |
| `REPO_PROXY` | cfgithub worker base | `install.sh:26` |
| `SRC_CACHE_FILE` | last-good mirror cache | `install.sh:40` |
| `SRV_ROOT` | server install dir (default `/root/catmi/mihomo`) | `install.sh:42` |
| `CLI_ROOT` | client install dir (default `/root/catmi/mihomo-client`) | `install.sh:43` |
| `INSTALL_DIR`, `SERVICE_NAME` | passed through to `core_install.sh` | `install.sh:396-397`, `414-415` |

Important: `install.sh server|client|all` is non-interactive *for the install part* but always ends
in `enter_panel`, i.e. it `exec`s the panel binary (`install.sh:634-642`). With stdin closed the
panel prints its status block and exits at the first `read` EOF (`server.sh:1568`,
`client.sh:1633`), so `bash install.sh server </dev/null` terminates — but it *does* run
`auto_update` first (network probe, up to ~3×5 s, `install.sh:478-494`).

### 1.3 Existing-install detection (this is the "enter panel" path)

`smart_entry()` `install.sh:665-695`, readiness = panel script exists:

| state | behaviour | evidence |
|---|---|---|
| both installed | 4-item chooser: `1` server panel, `2` client panel, `3` reinstall/other side, `0` exit | `install.sh:670-685` |
| client only | `enter_panel "$CLI_ROOT" client.sh` (no prompt) | `install.sh:686-688` |
| server only | `enter_panel "$SRV_ROOT" server.sh` (no prompt) | `install.sh:689-691` |
| none | `menu()` | `install.sh:692-694` |

`_panel_ready() { [[ -f "$1/src/$2" ]]; }` — `install.sh:663`. Note this is a *file existence*
test, not a service test: a half-populated directory counts as "installed".

### 1.4 Install locations / layout

`core_install.sh` (shared by both roles) creates and fills:

```
/root/catmi/mihomo                  SRV_ROOT      install.sh:42
  mihomo                            kernel        core_install.sh:785-786
  mihomo.bak                        previous kernel (rollback)  core_install.sh:782-783
  mihomo.log, error-mihomo.log      service stdout/stderr       core_install.sh:804-805
  conf/config.yaml                  merged kernel config        core_install.sh:746
  conf/config.d/<mproto>-<NN>.yaml  one fragment per node       core_install.sh:655
  conf/certs/                       cert copies (SAFE_PATHS)    core_install.sh:655
  out/                              client artifacts + share txt core_install.sh:655
  install_info.env                  SRV_ENV, public IP/UUID/keys env.sh:36
  src/                              panel scripts (downloaded)   install.sh:394
  src/lib/, src/conf/, src/share/   per src/manifest.txt        src/manifest.txt:1-49
  settings.env                      port overrides (read if present) install.sh:107, core_install.sh:91
  .fw-ports / .fw-closed-ports      firewall registry           fw.sh:111-112
  .dl-route (+ .dl-route.custom)    download-channel choice     core_install.sh:199
  .fp .hy2-bandwidth .addr-family   artifact state files        env.sh:764,791,848
  .version-check                    auto-update probe timestamp install.sh:571
  nodes.bak.<ts>/                   wipe_all_nodes backup        server.sh:458
/root/catmi/mihomo-client           CLI_ROOT      install.sh:43
  conf/providers/<group>.yaml       one proxy-provider per import client.sh:42
  nodes/<group>.txt                 source URL of each group     client.sh:43,1019
  subscriptions.json                subscription registry        client.sh:47
  settings.env/.secret/.fw-ports/share-state/                   client.sh:21,453, lan_dispatch.sh:34
/root/catmi/mihomo-kernels          manual kernel upload dir      core_install.sh:369
```

### 1.5 Non-sourceability of `install.sh`

`install.sh:11` sets `set -uo pipefail` (verified: it leaks `-u` into the caller), `install.sh:61`
`die`s (i.e. `exit 1`) on non-root, and the file ends in the argv dispatcher (`install.sh:699-705`)
which executes on source. Probe result in §9.3: `source ./install.sh </dev/null` printed the
install menu and answered `无效选项:` — **sourcing it runs the installer**.

---

## 2. SERVER role

### 2.1 Server install

Two layers, both callable non-interactively:

1. `bash install.sh server` (`install.sh:700`) → `fetch_repo` + `core_install.sh` + panel.
2. The kernel-only layer, directly:
   ```bash
   INSTALL_DIR=/root/catmi/mihomo SERVICE_NAME=mihomo bash src/core_install.sh
   ```
   `install.sh:396-397`, `core_install.sh:13-15`.

`core_install.sh` behaviour: arch detect `core_install.sh:292-306`; tag resolve with 4 fallbacks
(`core_install.sh:313-352`); `MIHOMO_FORCE_TAG` pins a version (`321-324`); local-kernel fast paths
`MIHOMO_LOCAL_BIN` (`484-504`) and `$KERNEL_DIR` (`507-519`); **idempotent skip** when a working
kernel is present unless `MIHOMO_SKIP_IF_PRESENT=0` (`472-482`); sha256 verify when available
(`619-643`); smoke test `mihomo -v` (`648-651`); writes base `conf/config.yaml` only if missing
(`746-774`); writes systemd unit and starts it (`790-829`).

Service names:

| unit | role | evidence |
|---|---|---|
| `mihomo` | server | `core_install.sh:14`, `server.sh:24` |
| `mihomo-client` | client | `install.sh:414`, `client.sh:45` |
| `proxy-share-service` | **shared public** share service (M/SB/X) — never uninstalled by this repo | `server.sh:804-821`, `share.sh:21` |
| `mihomo-share` | legacy local share unit, only cleaned up | `env.sh:47`, `share.sh:838-843` |
| `mihomo-client-share` | client-side share unit (uninstall target) | `client.sh:1674` |
| `mihomo-cert-sync.timer` | daily 03:30 cert copy sync | `cert_sync.sh:86-87`, `481-484` |

### 2.2 Node creation — which function/script per protocol

`add_node()` `server.sh:235-293` builds a two-section menu and then:

| menu # | protocol | executable path | evidence |
|---|---|---|---|
| 1 | Reality (VLESS+Reality) | `bash src/conf/Reality.sh add` | `server.sh:156`, `282-287` |
| 2 | VLESS | `bash src/conf/VLESS.sh add` | same |
| 3 | Trojan | `bash src/conf/Trojan.sh add` | same |
| 4 | Hysteria2 | `bash src/conf/hysteria2.sh add` | same |
| 5 | TUIC v5 | `bash src/conf/TUIC.sh add` | same |
| 6 | AnyTLS | `bash src/conf/AnyTLS.sh add` | same |
| 7 | VMess (no dedicated script) | `_all_run --only "vmess-reality,vmess-grpc"` | `server.sh:194-203`, `272-279` |
| 8 | Shadowsocks | `_all_run --only "ss"` | same |
| 9 | Snell | `_all_run --only "snell"` | same |
| 10 | 全协议一键生成 | `all_menu` → `src/conf/all.sh` | `server.sh:258-269` |

Every protocol script accepts the `add` subcommand and does `add_config; m_sync_reload; exit 0`
(`VLESS.sh:1541-1549`, identical block at the tail of `Reality.sh`, `Trojan.sh`, `TUIC.sh`,
`AnyTLS.sh`, `hysteria2.sh`). `add_config` is interactive (§10.1). `src/conf/XRevise.sh` is **not**
a node panel — it regenerates `install_info.env` (`XRevise.sh:247`, entry `generate_all_env`).

After creation: firewall open for new ports (`server.sh:209-218`, `288`) and share-content refresh
(`server.sh:226-233`, `292`).

### 2.3 Node file layout — one file per node (authoritative)

```
conf/config.d/<mproto>-<NN>.yaml     # fragment; listener name inside is the node tag
out/<mproto>_<proto>_client-<NN>.yaml  # client artifact (batch naming)
out/<proto>_client-<NN>.yaml           # client artifact (single-protocol naming)
out/<proto>_share-<NN>.txt             # one-line share URI
```
Fragment↔artifact naming and the two naming schemes are documented at `env.sh:1555-1565` and
`all.sh:707-716`. The ledger `conf/config.d/.managed.json` records which listeners were injected,
so deleting a fragment removes the listener (`merge.py:14-21`, `merge.py:298-312`, `merge.py:340`).

### 2.4 Config merge mechanism

`src/lib/merge.py`, single data source:

```bash
python3 /root/catmi/mihomo/src/lib/merge.py --conf /root/catmi/mihomo/conf
```
- CLI: `--conf <dir>` (required), `--rebuild` (drop hand-added listeners) — `merge.py:259-266`.
- Input: `config.d/*.yaml` (`merge.py:63-78`), merged into `config.yaml` (non-`listeners` keys
  preserved, `merge.py:301-306`); top-level keys from fragments merged too (`merge.py:322-326`).
- Deletion semantics via `.managed.json` (`merge.py:298-312`).
- Writes atomically and keeps `config.yaml.bak` (`merge.py:330-342`).
- Exit codes: `5` missing `config.d`, `7` write failure (`merge.py:270-277`, `334-338`).

### 2.5 Validation command (4 gates)

`update_config()` `server.sh:617-678` — the canonical "validate + reload":

| gate | command | evidence |
|---|---|---|
| 1/4 merge | `python3 <lib>/merge.py --conf <conf>` | `server.sh:627` |
| 2/4 strict fields | `python3 <lib>/validate.py --conf <conf>` | `server.sh:631` |
| 3/4 certificate presence/pairing | `cert_verify_referenced <config.yaml> <config.d/*.yaml>` (bash fn, `cert.sh:291`) | `server.sh:641-645` |
| 4/4 kernel syntax | `<root>/mihomo -t -d <conf>` | `server.sh:648` |
| then | `m_sync_reload` (reload, else restart, else rollback) | `server.sh:677`, `env.sh:1483-1506` |

`validate.py` CLI: `--conf <dir> [--bin <mihomo>]`, exit 0/1/2 (`validate.py:857-899`).
`m_sync()` (the quieter 3-gate variant used by `m_sync_reload`) is `env.sh:1196-1217`.

### 2.6 Rollback mechanisms (four independent ones)

| layer | mechanism | evidence |
|---|---|---|
| config apply | backup `config.yaml` → `mktemp`, restore + restart on failure | `env.sh:1484-1505` |
| bulk wipe | `nodes.bak.<ts>/` (nodes **and** `out/` artifacts) restored on merge/`-t` failure | `server.sh:458-509` |
| batch `--force` rebuild | staging dir `.rebuild-bak`, `rebuild_commit` / `rebuild_rollback` | `all.sh:135-188`, `all.sh:2670-2718` |
| kernel | `mihomo.bak` restore + `systemctl restart` if service dies after install | `core_install.sh:779-829`; `server.sh:1098-1113` |

### 2.7 Service control / uninstall entries

- Start/stop/restart: **menu only** — `svc_menu()` `server.sh:918-945` (1 start, 2 stop, 3 restart,
  4 status, 5 enable, 6 manual kernel upload).
- Uninstall: `uninstall_service()` `server.sh:757-798` → 3 modes; `_uninstall_all()`
  `server.sh:854-911` requires the literal string `DELETE` (`server.sh:873-876`).
- Argv entry: `bash src/server.sh uninstall` → same interactive function (`server.sh:1620-1621`).
- Safety: unit ownership check by grepping the unit for `SRV_ROOT` (`server.sh:826-835`);
  refuses to delete `proxy-share-service` (`server.sh:804-849`).

### 2.8 `merge.py` / `envtool.py` CLIs

```bash
python3 src/lib/merge.py    --conf <confdir> [--rebuild]
python3 src/lib/envtool.py  set <file> <key> <value>
python3 src/lib/envtool.py  get <file> <key>
python3 src/lib/envtool.py  load <file>          # key<TAB>value
```
Evidence: `merge.py:259-266`; `envtool.py:5-13` (docstring), `envtool.py:108-124` (dispatch).
`envtool.py` never sources/evals, uses `flock` + atomic replace, and auto-sets
`PUBLIC_IP_VERIFIED=1` when `PUBLIC_IP` is written (`envtool.py:80-90`). Bash wrappers:
`env.sh:135-147` — note the argument order is `<file> <key> [value]`.

---

## 3. CLIENT role

### 3.1 Entry points

| action | invocation | evidence |
|---|---|---|
| install | `bash install.sh client` → `INSTALL_DIR=$CLI_ROOT SERVICE_NAME=mihomo-client bash src/core_install.sh` | `install.sh:409-426` |
| init base config (non-interactive) | `bash src/client.sh init` | `client.sh:2155-2160` |
| panel | `bash src/client.sh` | `client.sh:2167-2168` |
| import subscription (semi-) | `bash src/client.sh sub <url-or-path>` | `client.sh:2164-2166` |
| uninstall | `bash src/client.sh uninstall` (interactive) | `client.sh:2162-2163` |

`client.sh` **is** sourceable: the entire dispatcher is wrapped in
`if [[ "${BASH_SOURCE[0]}" == "${0}" ]]` (`client.sh:2154`). Verified in §9.1. Its own test harness
relies on this (`tests/test_client.sh:55-56`).

Loaded settings: `settings.env` is parsed with a whitelist regex, never sourced
(`client.sh:21-39`) — `KEY="VALUE"` only.

### 3.2 Service / config location

- Service `mihomo-client` (`client.sh:45`), unit written by `core_install.sh:790-809`.
- `conf/config.yaml` generated by `gen_config()` (`client.sh:439-…`), validated by
  `apply_change()`: strict fields → `mihomo -t` → restart, rollback on failure
  (`client.sh:408-434`, rollback `client.sh:394-405`).
- Proxy providers: `conf/providers/<group>.yaml` (`client.sh:42`), plus `nodes/<group>.txt`
  with the source URL (`client.sh:1019`), registry `subscriptions.json` (`client.sh:47`).

### 3.3 Node import / list

- Import: `node_add()` `client.sh:897-1102`. `$1` is the source (URL or file) so the CLI can drive
  it (`client.sh:898-906`); prompts are suppressed when `CLIENT_SUB_NAME` is set
  (`client.sh:967-971` same-name in-place update, `1033-1035` skip the auto-refresh question,
  `1052-1054` take the group name from the env var).
  Subscriptions are registered with `subs_put` (`client.sh:1072-1088`) and refreshed by
  `node_update()` `client.sh:1337-1383` (per-URL re-pull, keeps old nodes on failure).
- List: `node_list()` `client.sh:1104-1116` — prints group name, node count, source. Menu item 4.
- Delete: `node_delete()` `client.sh:1244-1276` — pick group index, then literal `yes`.
- Rename: `node_rename()` `client.sh:1278-1335`.

### 3.4 "Batch" client config generation

Two distinct things exist:

1. **Full client config for this host** — `apply_change`/`gen_config` rebuild the single
   `conf/config.yaml` from *all* providers at once (`client.sh:439-476`), i.e. one config covering
   every imported group. Non-interactive via `bash src/client.sh init`.
2. **LAN distribution config** (config for *other* devices) — `lan_config.py`:
   ```bash
   python3 src/share/lan_config.py --root /root/catmi/mihomo-client [--out FILE] [--count]
   ```
   `lan_config.py:536-542`. It re-merges on every request and strips host-local sections
   (`lan_dispatch.sh:1-31`, `lan_dispatch.sh:59-…`). Menu wrapper: client menu 12
   (`client.sh:1620`, `1647`), plus `lan_server.py` HTTP front end.

### 3.5 Service control (client)

`svc_menu()` `client.sh:1782-1804` — 1 start, 2 stop, 3 restart, 4 status, 5 enable, 6 kernel
upload. Also `systemctl restart` is issued implicitly inside `apply_change` (`client.sh:428-429`)
and `set_bind` (`client.sh:2137-2142`).

---

## 4. `src/conf/all.sh` — full-protocol batch

### 4.1 Invocation

```bash
BASE_DIR=/root/catmi/mihomo MIHOMO_BIN=/root/catmi/mihomo/mihomo SELF_DIR=<src>/conf \
  bash src/conf/all.sh [--dry-run|--quick|--force|--no-tls|--self-sign] \
                       [--only <ids>] [--fp <name>] [--dest <domain>]
```
Server wrapper does exactly this: `_all_run()` `server.sh:364-368`; menu mapping
`all_menu()` `server.sh:299-334` (`1` dry-run, `2 --quick`, `3` interactive, `4` rebuild,
`5 --no-tls`, `6 --only` picker, `7 --self-sign`).

### 4.2 Is it non-interactive? — **Yes with `--quick` (or without a TTY)**

- Arg parser: `all.sh:62-99`; unknown arg → `exit 2` (`all.sh:91-94`).
- Every prompt is either flag-driven or `[[ -t 0 ]]`-guarded:
  - port range: `ALL_PORT_RANGE` env → `--quick` → TTY prompt → non-TTY default
    (`all.sh:2413-2428`, `ask_port_range` only at `all.sh:2420`);
  - self-sign certificate question: `all.sh:2071`, `2170`, `2115`, `2131`, `2175`;
  - CDN/nginx question: `all.sh:2345`, `2370`, `2382`.
- `--dry-run` writes nothing and exits 0 (`all.sh:139`, `734`, `2597-2600`).
- Batch env knobs (documented `all.sh:25-36`): `CLIENT_FP`, `ALL_CERT_MODE=real|self|none`,
  `XHTTP_MODE`, `XHTTP_PAD`, `VMESS_PAD`, `ALL_PORT_BASE`, `ALL_PORT_RANGE`, `ALL_REALITY_DEST`,
  `ALL_XHTTP_SPLIT`, plus opt-ins `ALL_MKCP`, `ALL_VMESS`, `ALL_PLAIN`, `ALL_CDN_GRPC` and
  `NO_SHARE=1` (`all.sh:2690`).
- Valid ids for `--only` (must match or the run aborts): `all.sh:611`, checked by
  `check_only_tokens` `all.sh:619-632`, called at `all.sh:1925`.
- Preflight: `ensure_env` requires an executable kernel and `install_info.env` (else it shells
  `XRevise.sh`; failure → `exit 1`, `all.sh:447-456`), `ensure_reality` (`all.sh:458-482`), and
  `PUBLIC_IP` must resolve or it exits (`all.sh:2287`).
- Epilogue: `m_sync_reload` (reload/restart/rollback, `all.sh:2670`), then **auto share creation**
  `share_gen_tag_auto all 1 24` unless `NO_SHARE=1` (`all.sh:2686-2700`), then optional CDN wiring
  (`all.sh:2705`, `_all_cdn_wire` `all.sh:2609-…`).
- Exit code: `0` all good, `1` if any protocol failed or validation failed (`all.sh:2712`, `2718`).

Not sourceable: ends in `exit` (`all.sh:2600`, `2712`, `2718`); verified in §9.4.

---

## 5. Version detection

| object | how | evidence |
|---|---|---|
| project | `src/VERSION`, single line, 12 hex chars — currently `91f85f27ec8f` | `src/VERSION:1` |
| project (generated) | `sha1sum` of concatenated `src/manifest.txt` entries (`src/VERSION` excluded), `cut -c1-12`, written by the pre-push hook | `tools/git-hooks/pre-push:64-84` |
| installed vs remote | fetch remote `src/VERSION` (3 bases, 5 s each) and `cmp` local; 300 s throttle in `<root>/.version-check` | `install.sh:478-494`, `569-585` |
| kernel (short) | `<root>/mihomo -v \| awk 'NR==1' \| awk '{print $3}'` | `server.sh:68`, `client.sh:1394` |
| kernel (semver) | `<bin> -v \| head -1 \| grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+'` | `core_mgmt.sh:68-73` |
| kernel (latest remote) | GitHub API → mirror API → 302 redirect → `git ls-remote` | `core_install.sh:313-352`, `core_mgmt.sh:22-65` |
| version compare | `sort -V` tail comparison | `core_mgmt.sh:76-80` |

`status_block` shows "未安装/未知" when the binary is missing (`server.sh:67-69`).

---

## 6. Share / subscription integration

### 6.1 Architecture

Nodes → `build_sub.py` builds a `proxies:` document → `share_client.py` POSTs it to the **central**
`proxy-share-service` → link `http://<host>:<port>/share/<token>`, TTL seconds + max-uses
(`share.sh:1-13`, `share_client.py:1-30`).

- Data dir on the host: `SHARE_DIR=$SRV_ROOT/share` (`env.sh:39`); legacy records in
  `$SHARE_DIR/shares/*.json` (`share.sh:54`), migrated into the service (`share.sh:723`).
- Central service state lives outside this repo: `/etc/proxy-share-service/{env,admin.token}` and
  `/run/proxy-share-service/port` (`share_client.py:41-46`).
- Format: Mihomo-native `proxies:` YAML, `text/yaml; charset=utf-8` (`share_client.py:283`,
  `build_sub.py:11-19`); response is directly usable as a `proxy-provider` by mihomo.
- URL products: `out/share_tag-<tag>.txt` (`share.sh:915-916`), `out/share_addr.txt`.
- Aggregated export of all links: `export_all_nodes()` `server.sh:1143-1225`, with a stale-link gate
  (`m_share_links_stale_list`, `env.sh:501-519`) that **refuses** to publish links whose
  host:port is not currently listening (`server.sh:1177-1186`).

### 6.2 Non-interactive generation (exists)

```bash
bash src/share/share.sh auto all 1 24 </dev/null      # tag, max_uses, ttl_hours
```
`share_gen_tag_auto()` `share.sh:886-921`; direct-run branch `share.sh:931-940`.

⚠ Two dispatchers exist in `share.sh` (`share.sh:871-874` runs `share_menu`, then
`share.sh:931-940` handles `auto`). With a TTY, `bash share.sh auto` shows the **menu first** and
only reaches `auto` after the menu exits. With stdin closed the menu breaks out at
`share.sh:852` and `share.sh:866` and the auto path runs. Always pass `</dev/null`.

Lower-level, fully non-interactive:

```bash
python3 src/share/share_client.py create --type node --content-file F --ttl N --max-uses M --meta '{"tag":"all"}'
python3 src/share/share_client.py list --type node | delete --token T | get --token T | health | port | ensure
```
`share_client.py:266-302`.

Subscription builder (read-only with `--list`/`--list-tags`):

```bash
python3 src/share/build_sub.py --out-dir /root/catmi/mihomo/out [--tag all] [-o sub.yaml] \
        [--conf-dir /root/catmi/mihomo/conf] [--import-dir ...] [--providers-dir ...] \
        [--list | --list-tags]
```
`build_sub.py:217-229`; stale-artifact filtering needs `--conf-dir` (`build_sub.py:238-270`).

### 6.3 Gaps found

- `share.sh` defines `SHARE_PROVIDERS_DIR` for client-side sharing (`share.sh:26-28`) but **no
  caller ever sets it** (grep: only the definition). Client share is dormant.
- `server.sh:_ca_regen_sub()` looks for `build_sub.py` next to `M_LIB` (which is `src/lib`,
  `server.sh:16`) — `[[ -f "$M_LIB/build_sub.py" || -f "$M_LIB/share/build_sub.py" ]]` — while the
  file lives in `src/share/`. Both tests fail, so it `return 0`s and the advertised
  "订阅已重新生成" step silently does nothing (`server.sh:1424-1429`).

---

## 7. Capability matrix

Status: **S** = SUPPORTED (non-interactive today) · **I** = INTERACTIVE_ONLY · **A** = ABSENT.

| # | capability | status | exact invocation / prompt sequence | evidence |
|---|---|---|---|---|
| 1 | `install_server` | **S** (with caveat) | `SRV_ROOT=/root/catmi/mihomo bash install.sh server </dev/null` — installs, then opens the panel which exits on EOF. Kernel-only: `INSTALL_DIR=/root/catmi/mihomo SERVICE_NAME=mihomo bash src/core_install.sh` | `install.sh:391-407,700`; `core_install.sh:13-15,472-482` |
| 2 | `install_client` | **S** (same caveat) | `CLI_ROOT=/root/catmi/mihomo-client bash install.sh client </dev/null`; kernel-only: `INSTALL_DIR=… SERVICE_NAME=mihomo-client bash src/core_install.sh` | `install.sh:409-426,701` |
| 3 | `uninstall_server` | **I** | `bash src/server.sh uninstall` → `1) 仅卸载服务 / 2) 卸载服务+节点 / 3) 彻底删除` (`read -r mode`), mode 3 then asks literal `DELETE`. Post-install of nothing else. No argv/env bypass exists. | `server.sh:757-798` (prompt `779`), `server.sh:854-876` (`DELETE` `873-876`), `server.sh:1620-1621` |
| 4 | `uninstall_client` | **I** | `bash src/client.sh uninstall` → `1) 仅卸载服务 / 2) 彻底删除` → literal `DELETE` | `client.sh:1671-1697` (prompt `1687`), `client.sh:1722-1743` |
| 5 | `update_project_scripts` | **I** in-script; **S** via sourcing | menu: `安装/内核管理 → 6`. Non-interactive equivalent: `bash -c 'source src/lib/core_mgmt.sh; core_update_scripts /root/catmi/mihomo'` (the reload prompt is `[[ -t 0 ]]`-guarded → silently returns when stdin is closed). Also performed implicitly and silently by `install.sh`'s `auto_update` on every `install.sh <role>` run. | `core_mgmt.sh:146-238` (`[[ -t 0 ]]` `224`, `exec` `237`), `core_mgmt.sh:360`; `install.sh:564-632` |
| 6 | `update_kernel` | **S** | `MIHOMO_SKIP_IF_PRESENT=0 MIHOMO_FORCE_TAG=v1.19.32 INSTALL_DIR=/root/catmi/mihomo SERVICE_NAME=mihomo bash src/core_install.sh` (omit `MIHOMO_FORCE_TAG` for "latest"). `bash src/core_install.sh` alone is a no-op when a working kernel exists. | `core_install.sh:321-324,472-482`; menu variant `core_mgmt.sh:97-117` |
| 7 | `start/stop/restart` | **A** in-script · **S** via systemd | script: menu only (`svc_menu` 1/2/3). Real interface: `systemctl start|stop|restart|enable mihomo` (server) / `mihomo-client` (client). | `server.sh:918-945`; `client.sh:1782-1804`; unit names `server.sh:24`, `client.sh:45` |
| 8 | `node_create` | **I** per-protocol · **S** via batch | per-node: `bash src/conf/<Proto>.sh add` → prompts (see §10.1). No flags/env accepted. Batch: `bash src/conf/all.sh --quick --only <ids> </dev/null` (new node numbers auto-assigned). | `server.sh:282-287`; `VLESS.sh:1536-1545` + `add_config` `VLESS.sh:1073-1263`; `all.sh:62-99,652-780` |
| 9 | `node_delete` | **I** | per-node: `server → 3) 管理节点 → <proto>` then protocol menu `<n>) 删除配置` → `请输入要删除的编号` (`read num`). Bulk: `管理节点 → 7) 清空全部节点` → literal `yes`. | `server.sh:393-419`; `VLESS.sh:1292-1332` (prompt `1299-1301`); `server.sh:431-455` (`yes` `453-455`) |
| 10 | `batch_generate` | **S** | `BASE_DIR=/root/catmi/mihomo MIHOMO_BIN=/root/catmi/mihomo/mihomo bash src/conf/all.sh --quick </dev/null` (add `NO_SHARE=1` to skip auto share, `--dry-run` to preview, `--only a,b` to subset). | `all.sh:62-99,2413-2428,2670-2718`; wrapper `server.sh:364-368` |
| 11 | `config_validate` | **S** | `python3 src/lib/merge.py --conf /root/catmi/mihomo/conf && python3 src/lib/validate.py --conf /root/catmi/mihomo/conf && /root/catmi/mihomo/mihomo -t -d /root/catmi/mihomo/conf` (server) / `--conf /root/catmi/mihomo-client/conf` + `mihomo-client -t` (client). Note merge.py **writes** `config.yaml`. | `server.sh:617-678`; `env.sh:1196-1217`; `client.sh:374-381,417-426` |
| 12 | `node_list_read` | **S (read-only, not via panel)** | `python3 src/share/build_sub.py --out-dir /root/catmi/mihomo/out --conf-dir /root/catmi/mihomo/conf --list` (or `--list-tags` for machine use); raw `ls conf/config.d` + `out/`. Panel `list_nodes` is interactive only. Client: `ls conf/providers/*.yaml` + `nodes/*.txt`, or menu 4. | `build_sub.py:217-229,281-303`; `server.sh:127-146,1585`; `client.sh:1104-1116` |
| 13 | `share_generate` | **S** | `bash src/share/share.sh auto all 1 24 </dev/null` (stdout tail = URL) or `python3 src/share/share_client.py create --type node --content-file F --ttl 86400 --max-uses 1 --meta '{"tag":"all"}'`. Interactive alternative: menu 12 → 1. | `share.sh:886-940`; `share_client.py:279-290`; `server.sh:1117-1121,1582` |

Notes on the two "S (with caveat)" rows: `install.sh <role>` always ends in `enter_panel`
(`install.sh:634-642`) and the panel is the thing that needs stdin; with `</dev/null` the panel's
first `read` fails and it prints `非交互环境 (stdin 已关闭), 已退出` and returns
(`server.sh:1568`, `client.sh:1633`). If a control plane needs *pure* install with no panel
attempt, call `core_install.sh` directly with `INSTALL_DIR`/`SERVICE_NAME`.

---

## 8. Can the scripts be sourced and individual functions called?

| file | sourceable? | side effects at source time | evidence |
|---|---|---|---|
| `src/client.sh` | **YES** (guarded) | reads `settings.env`, `mkdir -p` **client** dirs, `source lib/env.sh` with `M_NO_SRV_DIRS=1` so no server tree is created | `client.sh:21-39`, `70-73`, `145`, guard `2154` |
| `src/server.sh` | **NO** | immediately runs `case "${1:-}"` → `main_menu` (interactive loop, prints status); with `$1=init` it calls `exit 0`, **terminating the caller**; with `$1=uninstall` it runs the interactive uninstall. Also `mkdir -p` of the server tree via `env.sh:62-64`. | `server.sh:1614-1624`; verified §9.2 |
| `src/lib/env.sh` | yes, with side effects | `source ui.sh/core_mgmt.sh/fw.sh/cert.sh/preset.sh/cdn.sh/dns.sh/server_extra.sh`; `mkdir -p $SRV_CONFIGD $SRV_CERTS $SRV_OUT` unless `M_NO_SRV_DIRS=1` | `env.sh:16-28`, `62-64`, `1515-1552` |
| `src/lib/core_mgmt.sh` | **YES** | definitions only | `core_mgmt.sh` (whole file) |
| `src/lib/ui.sh`, `fw.sh`, `cdn.sh`, `preset.sh`, `rules_bind.sh`, `simple_proxy.sh`, `dns.sh`, `dl_route.sh`, `lan_dispatch.sh`, `portcheck.sh`, `webui.sh` | yes | definitions + variable defaults only | scanned; no top-level IO |
| `src/lib/cert_sync.sh` | **NO** | ends in `case "$MODE"` → runs `main`/install | `cert_sync.sh:65,499-504` (invoked only as a subprocess, `cert.sh:108-115`) |
| `src/conf/all.sh` | **NO** | runs the whole batch, ends with `exit` | `all.sh:1910-2718` |
| `src/conf/<Proto>.sh` | **NO** | `main_menu` at EOF; `add` → `add_config; m_sync_reload; exit 0` | `VLESS.sh:1541-1549` |
| `src/share/share.sh` | **NO** | prints/enters `share_menu` then re-dispatches | `share.sh:871-874`, `931-940` |
| `install.sh` | **NO** | `set -uo pipefail`, root gate with `exit`, argv dispatcher | `install.sh:11,61,699-705` |
| `src/core_install.sh` | **NO** | `set -euo pipefail`, installs the kernel and (re)starts the unit | `core_install.sh:11,790-829` |

Practical recipe for a control plane that must call `server.sh` functions: the project's own test
harness truncates the script at the dispatcher and sources the rest
(`tests/test_server.sh:37-43`):

```bash
sed -e '/^main_menu "\$@"$/,$d' -e "s#^HERE=.*#HERE=\"$SRC\"#" src/server.sh > /tmp/server_lib.sh
source /tmp/server_lib.sh     # then: update_config, list_nodes, wipe_all_nodes, ...
```
This is the only known way to reach server-side bash functions (`update_config`, `status_block`,
`list_nodes`) without opening the menu.

---

## 9. Probes actually executed in this audit

All with `SRV_ROOT`/`CLI_ROOT` redirected to `/tmp/aud_*`; no host path was written.

1. `bash -c 'CLI_ROOT=/tmp/aud_cli; source src/client.sh </dev/null; echo rc=$?'` → `rc=0`, no panel
   output. **client.sh sourcing is silent/safe.**
2. `bash -c 'SRV_ROOT=/tmp/aud_srv; source src/server.sh </dev/null'` → printed the full
   `status_block` + main menu, then `非交互环境 (stdin 已关闭), 已退出`; `rc=0`.
   `bash -c 'source src/server.sh init'` → **caller terminated** (statement after `source` never ran).
   Confirmed `conf/`, `conf/config.d/`, `conf/certs/`, `out/` were created under `/tmp/aud_srv`.
3. `bash -c 'source ./install.sh </dev/null'` → printed the 3-option install menu and answered
   `[Error] 无效选项:` (empty read). `$-` before/after: `hBc` → `huBc`, i.e. **`-u` leaks into the
   caller**.
4. `bash -c 'source src/conf/all.sh </dev/null'` → caller terminated (batch has trailing `exit`).
5. `bash -c 'source src/lib/core_mgmt.sh </dev/null; declare -F core_update_scripts'` → function
   present, nothing executed.
6. `SRV_ROOT=/tmp/aud_srv MIHOMO_BIN=/bin/false bash src/conf/all.sh --dry-run </dev/null` → reached
   the batch banner and then `[Error] 环境变量生成失败` (`all.sh:452`), i.e. it fails closed when
   `install_info.env` cannot be produced — no half-written nodes (`config.d/` stayed empty, only
   `.managed.json` was created).

---

## 10. Prompt sequences for the interactive-only paths

### 10.1 `node_create` — single protocol (example: VLESS, `add_config` `VLESS.sh:1073-1263`)

`bash src/conf/VLESS.sh add` (or server menu `1 → 2`):

1. `请输入监听端口 (默认: <random>)` — `env.sh:632-634`; **EOF → `return 1` → "未指定端口, 已取消创建"**
   (`VLESS.sh:1094-1097`). This is the hard stop: a closed stdin creates nothing.
2. `请输入访问域名 (默认: <cert domain>)` — `VLESS.sh:1157-1159`
3. preset chooser `1..n) 不用预设, 我自己逐项配` — `preset.sh:201-235` (`safe_read`, EOF ⇒ default 1)
4. `ask_features` — transport (tcp/ws/xhttp/grpc/h2), xhttp level, client fingerprint, smux, mTLS,
   ECH: `VLESS.sh:473-589`
5. `ask_cert` — certificate source: `cert.sh:566-567` (manual crt/key paths) among scanned certs
6. `是否将域名 <domain> 的 DNS 绑定到本机 IP (y/N)` — `VLESS.sh:1186-1188`
7. (if orange-cloud) `1) 橙云 2) 灰云` — `VLESS.sh:1193-1195`

Reality adds a dest-site chooser (`m_pick_dest`, `env.sh:1160-1190`); hysteria2/TUIC/AnyTLS follow
the same shape (`TUIC.sh`, `hysteria2.sh`, `AnyTLS.sh` tails).

### 10.2 `node_delete`

- single: `server → 3) 管理节点 → 1..6) <proto>` → protocol panel → `3) 删除配置` →
  `请输入要删除的编号:` → `read num` (`VLESS.sh:1299-1301`).
- bulk: `server → 3) 管理节点 → 7) 清空全部节点` → lists what will be deleted → `请输入 yes 确认清空`
  (`server.sh:453-455`); anything else cancels.

### 10.3 `uninstall_server` (`server.sh:757-798`)

1. `1) 仅卸载服务 / 2) 卸载服务+节点 / 3) 彻底删除` → `请选择 [1-3, 回车取消]:` (`server.sh:779-780`)
2. if `3`: prints the deletion manifest → `确认彻底删除? 输入 DELETE 继续` (`server.sh:873-876`)

### 10.4 `uninstall_client` (`client.sh:1671-1697`)

1. `1) 仅卸载服务 / 2) 彻底删除` → `请选择 [1-2, 回车取消]:` (`client.sh:1687-1688`)
2. if `2`: `确认彻底删除? 输入 DELETE 继续` (`client.sh:1742-1743`)

### 10.5 `all_menu` (`server.sh:299-334`)

`1` 预览(dry-run) · `2` 快速生成(不提问) · `3` 逐项生成(问端口区间) · `4` 重建(再问 `[y/N]`,
`server.sh:356-361`) · `5` 不含证书 · `6` 只生成指定协议(再问 ids) · `7` 自签全量(再问 `[Y/n]`,
`server.sh:341-346`) · `0` 返回。

### 10.6 Driving menus anyway (project's own answer)

`tools/menu_drive.py` waits for prompt text on a PTY and answers by rule
(`tools/menu_drive.py:1-80`), and `docs/handover/deploy.md:148-166` documents the
`script -qec "bash src/conf/all.sh" /dev/null < input.txt` trick with the caveat
"启动需要约 8 秒, 输入太早会被吞". This is the sanctioned fallback, not a stable API.

---

## 11. Risks

### 11.1 Destructive / irreversible operations

| operation | blast radius | guard | evidence |
|---|---|---|---|
| `wipe_all_nodes` | deletes **all** `conf/config.d/*.yaml` + `out/*_client-*.yaml` + revokes **every** share token | backup dir + literal `yes` | `server.sh:431-531` (backup `458-464`, revoke `517-529`) |
| `uninstall_*` mode 3 | `rm -rf $SRV_ROOT` / `$CLI_ROOT` (kernel, scripts, conf, certs, share records) | literal `DELETE`; unit-ownership grep; refuses shared units | `server.sh:854-911`, `client.sh:1722-1780`, `server.sh:804-849` |
| `all.sh --force` | removes same-protocol old nodes first | staged in `.rebuild-bak`, restored if validation fails | `all.sh:135-188`, `2701-2718` |
| `core_do_uninstall` | deletes kernel binary + unit, keeps conf | `[y/N]` | `core_mgmt.sh:121-136` |
| `m_artifacts_clean_orphan` | deletes `out/` artifacts | `[y/N]` + report-first mode | `server.sh:1244-1262`, `env.sh:1866` |
| `share_revoke_all` | invalidates every issued link | no confirmation (called from wipe) | `share.sh:470-489`, `server.sh:517-529` |
| firewall | `fw_close_port` on uninstall | 3 gates: registry file, live sshd listen, system ports | `client.sh:1749-1763`, `fw.sh:82-110,199-228` |

### 11.2 Shared certificate usage (cert-sync)

- Every generated TLS/QUIC node references a **copy** of the certificate placed inside
  `conf/certs/` because mihomo's `SAFE_PATHS` will not read outside its `-d` directory
  (`cert.sh:1-70`, `cert_sync.sh:1-40`; copy step per node e.g. `VLESS.sh:1128-1140`).
  Consequence: **one node's wipe/rewrite can orphan or clobber a certificate several other nodes
  use** — the historical incidents are documented (`known-issues.md:99-116` "两个域名互相覆盖",
  `known-issues.md:246-269` "续期后没人把新证书同步").
- Renewal is handled by `cert_sync.sh` + `mihomo-cert-sync.timer` (daily 03:30): `--check` exits 2
  when a copy is stale, `--sync` only writes files (deliberately **no** restart), `--ensure` is the
  idempotent installer (`cert_sync.sh:47-60`, `86-104`).
- Callable non-interactively, no prompts at all: `bash src/lib/cert_sync.sh --check|--run|--ensure|
  --install|--uninstall` (`cert_sync.sh:88-104, 499-504`). `--install` mutates systemd
  (`cert_sync.sh:456-486`).
- `server.sh:main_menu` calls `cert_sync_ensure_timer` on every panel start (`server.sh:1510`), so
  merely entering the panel can install a timer. A control plane that runs the panel gets that side
  effect.

### 11.3 What is safe to call

Safe (read-only or scoped, idempotent):

```bash
mihomo -v ; mihomo -t -d /root/catmi/mihomo/conf
python3 src/lib/validate.py --conf /root/catmi/mihomo/conf        # read-only
python3 src/share/build_sub.py --out-dir …/out --conf-dir …/conf --list|--list-tags   # read-only
python3 src/share/share_client.py health|port|list --type node
bash src/lib/cert_sync.sh --check                                  # exit 2 = needs sync
python3 src/lib/envtool.py get <file> <key>
python3 src/share/lan_config.py --root … --count
systemctl status|is-active mihomo|mihomo-client
```

Conditionally safe (mutating but bounded and rollback-protected): `merge.py --conf …` (rewrites
`config.yaml`, keeps `.bak`), `all.sh --dry-run`, `core_install.sh` with
`MIHOMO_SKIP_IF_PRESENT=1`, `client.sh init`.

Avoid unattended: `wipe_all_nodes`, `uninstall_*` mode 3, `all.sh --force`, `share_revoke_all`,
`cert_sync.sh --install`, anything that reaches `share_menu`/`main_menu` with a TTY, and
`server.sh` / `all.sh` / `share.sh` as *sourced* files.

### 11.4 Additional audit findings (defects that affect a control plane)

1. **`server.sh` has no source guard** while `client.sh` does (`server.sh:1614` vs
   `client.sh:2154`) — asymmetric, and `init`/`uninstall` will `exit` the caller.
2. **Dead batch flag**: `preset_ask` skips prompts on `M_BATCH` (`preset.sh:205`) but nothing in the
   repo ever sets `M_BATCH` (`grep -rn M_BATCH src/` → 1 hit, the read itself).
3. **`_ca_regen_sub` is a no-op** (see §6.3) — after changing fingerprint / flag / address, the
   aggregated subscription is *not* rebuilt although the UI says it is (`server.sh:1424-1429`).
4. **`share.sh` runs its menu before parsing `auto`** (`share.sh:871-874` vs `931-940`) — the
   documented non-interactive entry works only with a non-TTY stdin.
5. **Stale tests reference removed files**: `tests/test_client.sh:38` copies
   `src/share/share_server.py`, which no longer exists (share moved to the external service).
6. `install.sh` "installed" check is file-existence only (`install.sh:663`), so a partial download
   (e.g. `core_install.sh` succeeded, `server.sh` missing) is still reported as installed.
7. `all.sh` requires a resolvable `PUBLIC_IP` and exits otherwise (`all.sh:2287`); on a fresh box
   the first batch *must* be preceded by `XRevise.sh`/`install_info.env` provisioning
   (`all.sh:447-456`).

---

## 12. YAML manifest draft

```yaml
# Draft manifest — mihomo--core control-plane integration
id: mihomo
project: mihomo--core
repository: https://github.com/mi1314cat/mihomo--core
repository_branch: main
audited_revision: f79fe962056a1ef3d0f0f84c52341f4b9cf21835
language: [bash, python3]
privilege_required: root          # install.sh:61, core_install.sh:282
noninteractive_env_switch: none   # no ASSUME_YES / NONINTERACTIVE anywhere
invocation_styles:
  - argv_subcommand               # install.sh server|client|all, server.sh init|uninstall,
                                  # client.sh init|uninstall|sub, share.sh auto
  - flag_env_batch                # src/conf/all.sh --quick/--only/--dry-run + ALL_* env
  - stdin_eof_breaks_menus        # every menu exits on EOF (server.sh:1568, client.sh:1633)
  - interactive_only              # node create/delete, uninstall confirmation

install_dir:
  server: /root/catmi/mihomo                 # install.sh:42 (SRV_ROOT)
  client: /root/catmi/mihomo-client          # install.sh:43 (CLI_ROOT)
  kernel_upload: /root/catmi/mihomo-kernels  # core_install.sh:369
  overrides: [SRV_ROOT, CLI_ROOT, INSTALL_DIR, SERVICE_NAME, MIHOMO_KERNEL_DIR, MIHOMO_LOCAL_BIN]

services:
  server: mihomo                             # server.sh:24, core_install.sh:14
  client: mihomo-client                      # client.sh:45, install.sh:414
  shared_share_service: proxy-share-service  # NOT owned by this repo; never uninstall (server.sh:804)
  legacy_share_unit: mihomo-share            # cleanup only (share.sh:838-843)
  client_share_unit: mihomo-client-share     # client.sh:1674
  cert_sync_timer: mihomo-cert-sync.timer    # cert_sync.sh:86-87

roles:
  server:
    entry: [install.sh server, src/server.sh, src/conf/*.sh, src/conf/all.sh, src/share/share.sh]
    state_dir: /root/catmi/mihomo
    config:
      merged: conf/config.yaml
      fragments: conf/config.d/<mproto>-<NN>.yaml      # one file per node
      ledger: conf/config.d/.managed.json              # merge.py:11-20
      artifacts: out/<proto>_client-<NN>.yaml, out/<mproto>_<proto>_client-<NN>.yaml
      share_links: out/<proto>_share-<NN>.txt, out/share_tag-<tag>.txt
      certs: conf/certs
      env: install_info.env
    validation:
      - "python3 src/lib/merge.py --conf <conf>"             # server.sh:627 / merge.py:259
      - "python3 src/lib/validate.py --conf <conf>"          # server.sh:631 / validate.py:857
      - "cert_verify_referenced <config.yaml> <config.d/*>"  # server.sh:641 / cert.sh:291
      - "<root>/mihomo -t -d <conf>"                         # server.sh:648
    rollback:
      - "m_sync_reload: config.yaml mktemp backup + restore" # env.sh:1483-1506
      - "wipe_all_nodes: nodes.bak.<ts>/ + out/ backup"      # server.sh:458-509
      - "all.sh --force: .rebuild-bak staging"               # all.sh:135-188
      - "kernel: mihomo.bak + restart"                       # core_install.sh:779-829
    protocols:
      - reality        # src/conf/Reality.sh add   (VLESS+Reality: tcp/grpc/xhttp)
      - vless          # src/conf/VLESS.sh add     (ws/xhttp/grpc/h2/tcp, TLS only)
      - trojan         # src/conf/Trojan.sh add    (tcp/ws/grpc, TLS or Reality)
      - hysteria2      # src/conf/hysteria2.sh add (QUIC/UDP, TLS only)
      - tuicv5         # src/conf/TUIC.sh add      (QUIC/UDP, TLS only)
      - anytls         # src/conf/AnyTLS.sh add    (TCP, TLS only)
      - vmess          # batch only: all.sh --only vmess-reality,vmess-grpc   (server.sh:203)
      - ss             # batch only: all.sh --only ss                         (server.sh:203)
      - snell          # batch only: all.sh --only snell                      (server.sh:203)
  client:
    entry: [install.sh client, src/client.sh]
    state_dir: /root/catmi/mihomo-client
    config:
      merged: conf/config.yaml                              # gen_config client.sh:439
      providers: conf/providers/<group>.yaml                # client.sh:42
      node_sources: nodes/<group>.txt                        # client.sh:43,1019
      registry: subscriptions.json                           # client.sh:47
      settings: settings.env                                 # client.sh:21
    validation:
      - "python3 src/lib/validate.py --conf <CLI_CONF>"      # client.sh:380
      - "<CLI_BIN> -t -d <CLI_CONF>"                         # client.sh:376,422
    rollback: "_cfg_rollback (restore or delete bad config)" # client.sh:394-405
    imports: [share_link, subscription_url, local_yaml, uri_list]   # client.sh:764-895
  share:
    backend: proxy-share-service (external)                  # share_client.py:1-30
    data_dir: /root/catmi/mihomo/share                       # env.sh:39
    legacy_records: /root/catmi/mihomo/share/shares/*.json   # share.sh:54
    format: "mihomo proxies: YAML, text/yaml"                # build_sub.py:11-19
    link_template: "http://<host>:<port>/share/<token>"      # share.sh:916-918
    controls: [ttl_seconds, max_uses, enabled, meta.tag]     # share_client.py:279-290
    noninteractive_entry: "bash src/share/share.sh auto <tag> <max_uses> <ttl_hours> </dev/null"

version_detection:
  project:
    file: src/VERSION
    current: 91f85f27ec8f
    format: "12 hex chars = sha1 of concatenated src/manifest.txt entries, VERSION excluded"
    generator: tools/git-hooks/pre-push:64-84
    compare_command: "curl -fsSL <repo>/src/VERSION  vs  head -1 <root>/src/VERSION"
    cache: "<root>/.version-check (300 s TTL)"              # install.sh:569-576
  kernel:
    command: "<root>/mihomo -v"                             # server.sh:68, client.sh:1394
    short_field: "awk '{print $3}'"
    semver: "grep -oE 'v[0-9]+\\.[0-9]+\\.[0-9]+'"          # core_mgmt.sh:68-73
    latest_remote: "GitHub API -> mirror API -> 302 -> git ls-remote"  # core_install.sh:313-352
    pin_var: MIHOMO_FORCE_TAG                                # core_install.sh:321-324

capabilities:
  install_server:
    status: supported
    invocation: "SRV_ROOT=/root/catmi/mihomo bash install.sh server </dev/null"
    pure_install: "INSTALL_DIR=/root/catmi/mihomo SERVICE_NAME=mihomo bash src/core_install.sh"
    idempotent: true            # core_install.sh:472-482
    evidence: [install.sh:391-407, install.sh:700, core_install.sh:13-15, core_install.sh:472-482]
  install_client:
    status: supported
    invocation: "CLI_ROOT=/root/catmi/mihomo-client bash install.sh client </dev/null"
    pure_install: "INSTALL_DIR=/root/catmi/mihomo-client SERVICE_NAME=mihomo-client bash src/core_install.sh"
    evidence: [install.sh:409-426, install.sh:701, client.sh:2155-2160]
  uninstall_server:
    status: interactive_only
    prompts: ["1|2|3 (仅卸载服务/卸载服务+节点/彻底删除)", "DELETE"]
    evidence: [server.sh:757-798, server.sh:854-876, server.sh:1620-1621]
  uninstall_client:
    status: interactive_only
    prompts: ["1|2 (仅卸载服务/彻底删除)", "DELETE"]
    evidence: [client.sh:1671-1697, client.sh:1722-1743, client.sh:2162-2163]
  update_project_scripts:
    status: interactive_only
    in_script_path: "server|client menu -> 4) 安装/内核管理 -> 6) 更新管理脚本"
    workaround: "bash -c 'source src/lib/core_mgmt.sh; core_update_scripts /root/catmi/mihomo'"
    implicit_path: "every install.sh <role> run -> auto_update"      # install.sh:564-632
    evidence: [core_mgmt.sh:146-238, core_mgmt.sh:360, install.sh:564-632]
  update_kernel:
    status: supported
    invocation: "MIHOMO_SKIP_IF_PRESENT=0 [MIHOMO_FORCE_TAG=vX.Y.Z] INSTALL_DIR=<root> SERVICE_NAME=<svc> bash src/core_install.sh"
    evidence: [core_install.sh:321-324, core_install.sh:472-482, core_mgmt.sh:97-117]
  start_stop_restart:
    status: absent_in_script_present_in_systemd
    invocation: "systemctl start|stop|restart|enable mihomo   (client: mihomo-client)"
    in_script_path: "menu only"
    evidence: [server.sh:918-945, client.sh:1782-1804, server.sh:24, client.sh:45]
  node_create:
    status: interactive_only
    batch_alternative: "bash src/conf/all.sh --quick --only <ids> </dev/null"
    invocation_per_protocol: "bash src/conf/<Reality|VLESS|Trojan|hysteria2|TUIC|AnyTLS>.sh add"
    first_prompt: "请输入监听端口 (默认: N)"   # EOF => abort, nothing created
    evidence: [server.sh:282-287, VLESS.sh:1073-1263, env.sh:629-646, all.sh:652-780]
  node_delete:
    status: interactive_only
    per_node_prompts: ["protocol menu 3) 删除配置", "请输入要删除的编号"]
    bulk_prompts: ["管理节点 7) 清空全部节点", "yes"]
    evidence: [server.sh:393-419, VLESS.sh:1292-1332, server.sh:431-455]
  batch_generate:
    status: supported
    invocation: "BASE_DIR=/root/catmi/mihomo MIHOMO_BIN=/root/catmi/mihomo/mihomo bash src/conf/all.sh --quick </dev/null"
    options: [--dry-run, --quick, --force, --no-tls, --self-sign, --only, --fp, --dest]
    env: [CLIENT_FP, ALL_CERT_MODE, XHTTP_MODE, XHTTP_PAD, VMESS_PAD, ALL_PORT_BASE,
          ALL_PORT_RANGE, ALL_REALITY_DEST, ALL_XHTTP_SPLIT, ALL_MKCP, ALL_VMESS,
          ALL_PLAIN, ALL_CDN_GRPC, NO_SHARE]
    side_effects: [m_sync_reload, auto share link (share_gen_tag_auto), optional CDN wiring]
    exit_codes: {0: all-ok, 1: partial-or-validation-failure}
    evidence: [all.sh:62-99, all.sh:2413-2428, all.sh:2670-2718, server.sh:364-368]
  config_validate:
    status: supported
    invocation: "python3 src/lib/merge.py --conf <conf> && python3 src/lib/validate.py --conf <conf> && <root>/mihomo -t -d <conf>"
    notes: "merge.py rewrites config.yaml (keeps .bak); -t does not load providers"
    evidence: [server.sh:617-678, env.sh:1196-1217, merge.py:259-266, validate.py:857-899]
  node_list_read:
    status: supported_read_only
    invocation: "python3 src/share/build_sub.py --out-dir <out> --conf-dir <conf> --list   (or --list-tags)"
    panel_equivalent: interactive_only
    evidence: [build_sub.py:217-229, build_sub.py:281-303, server.sh:127-146]
  share_generate:
    status: supported
    invocation: "bash src/share/share.sh auto all 1 24 </dev/null"
    api_level: "python3 src/share/share_client.py create --type node --content-file F --ttl S --max-uses N --meta JSON"
    evidence: [share.sh:886-940, share_client.py:279-302, server.sh:1117-1121]

sourcing:
  safe: [src/client.sh, src/lib/core_mgmt.sh, src/lib/ui.sh, src/lib/fw.sh, src/lib/cdn.sh,
         src/lib/preset.sh, src/lib/rules_bind.sh, src/lib/simple_proxy.sh, src/lib/dns.sh,
         src/lib/dl_route.sh, src/lib/lan_dispatch.sh, src/lib/portcheck.sh, src/lib/webui.sh]
  unsafe: [src/server.sh, src/conf/all.sh, src/conf/*.sh, src/share/share.sh,
           src/core_install.sh, src/lib/cert_sync.sh, install.sh]
  server_function_recall: "sed -e '/^main_menu \"\\$@\"$/,$d' src/server.sh | source /dev/stdin"
  evidence: [client.sh:2154, server.sh:1614-1624, tests/test_server.sh:37-43, all.sh:2712-2718]

risks:
  destructive:
    - wipe_all_nodes            # server.sh:431-531 (literal yes; backup kept)
    - uninstall mode 3          # server.sh:854-911, client.sh:1722-1780 (literal DELETE)
    - all.sh --force            # all.sh:135-188 (staged rollback)
    - share_revoke_all          # share.sh:470-489 (no confirmation)
    - cert_sync.sh --install    # cert_sync.sh:456-486 (mutates systemd)
  shared_certs:
    mechanism: "per-node copy into conf/certs (SAFE_PATHS); cert_sync.timer copies renewals"
    evidence: [cert.sh:120-160, cert_sync.sh:1-60, cert_sync.sh:86-104, known-issues.md:99-116]
  safe_calls: [mihomo -v, "mihomo -t -d <conf>", "validate.py --conf", "build_sub.py --list",
               "share_client.py health|port|list", "cert_sync.sh --check", "envtool.py get",
               "systemctl status"]
  found_defects:
    - "server.sh lacks a BASH_SOURCE guard (server.sh:1614) while client.sh has one (client.sh:2154)"
    - "M_BATCH is referenced (preset.sh:205) but never set"
    - "_ca_regen_sub path is wrong -> subscription rebuild is a silent no-op (server.sh:1424-1429)"
    - "share.sh runs share_menu before parsing 'auto' (share.sh:871-874 vs 931-940)"
    - "install detection is file-existence only (install.sh:663)"
```

---

### Evidence index (most-cited files)

`install.sh` · `src/core_install.sh` · `src/server.sh` · `src/client.sh` ·
`src/lib/{env,ui,core_mgmt,cert,cert_sync,fw,preset,cdn,patch}.sh` ·
`src/lib/{merge,validate,envtool}.py` · `src/conf/{all,VLESS,Reality,Trojan,TUIC,AnyTLS,hysteria2,XRevise}.sh` ·
`src/share/{share.sh,share_client.py,build_sub.py,lan_config.py}` ·
`docs/handover/{README,architecture,deploy,known-issues}.md` · `tools/{menu_drive.py,git-hooks/pre-push}` ·
`tests/{test_server,test_client}.sh`
