# hysteria2-core — Control-Plane Invocation Audit

- Repo: `/root/deepseek/audit-pcc/hysteria2-core` (GitHub `mi1314cat/hysteria2-core`, branch `main`)
- Files audited: `README.md`, `fast-hy2.sh`, `hy2-panel.sh` (689 L), `hy2-panel-b.sh` (3541 L), `log.sh`, `unlog.sh`
- Files were **read only**; nothing in the repo was modified.
- Git dates below are the author dates recorded in the repo (they read 2026 — clock skew in the repo, not in this audit).

---

## 1. Which panel is canonical: `hy2-panel-b.sh` (v2.1.6) vs `hy2-panel.sh` (v1.1.0)

**Conclusion: `hy2-panel-b.sh` is the functional/current manager. `hy2-panel.sh` is the *published distribution entry* and is now a feature subset. The two are drifting, and the shortcut generator still points at the old one — that is a real hazard for a control plane.**

| Evidence | `hy2-panel.sh` | `hy2-panel-b.sh` |
|---|---|---|
| Version string in banner | `hy2-panel.sh:35` → `Version: 1.1.0` | `hy2-panel-b.sh:155` → `Version: 2.1.6 (multi-node + client + status + bw-v2)` |
| Size / functions / prompts | 689 L, 33 funcs, 26 `read` | 3541 L, 121 funcs, 119 `read` |
| Last commit touching file | `45a0047 2026-09-16 Update hy2-panel.sh` | `c9fd256 2026-09-19 Update hy2-panel-b.sh` (newer; 7 consecutive commits 2026-09-18/19) |
| Multi-node (`hysteria-server@<name>`) | **absent** (0 occurrences) | present (16 occurrences); arch note at `hy2-panel-b.sh:1056-1059` |
| Client manager (`hysteria-client.service`) | absent (only relay client) | full: unit gen `2010-2027`, start/stop/restart `2029-2040` |
| Client-side node import (URI → yaml) | absent | `client_parse_uri` `1746`, import menu `1826-1926` |
| Config validators | absent | `validate_node_cfg` `1576-1646`, `validate_client_cfg` `1649-1672` |
| Real-cert support (scan/copy/pin) | self-signed only (`92-100`) | `scan_certs` `281`, `ask_cert` `383-500`, pin in link `992` |
| Port hopping / obfs / ECH | absent | `ask_port_hopping` `508`, `ask_obfs` `555`, `ask_ech` `573` |
| Bandwidth persisted in `bw.env` | absent | `BW_ENV_FILE` `29-49`, menu `b` `58-112` |
| Total status page / diagnostics / ACL shunt | absent | `show_status_overview` `3373`, `diag_menu` `2811`, `shunt_menu` `2843` |
| Uninstall safety (keeps panels/exports, backs up) | crude: `rm -rf /etc/hysteria "$INSTALL_DIR"` (`243-255`) | guarded: backup + `@` instance teardown + keeps `nodes/`,`out/` (`2395-2436`) |
| Project shortcut `catmihy2` target | `hy2-panel.sh:106` → `.../hy2-panel.sh` | **`hy2-panel-b.sh:798` → `.../hy2-panel.sh`** (drift: the newer panel installs a shortcut to the older panel) |
| README install command | `README.md:6` → `.../hy2-panel.sh` | never mentioned in README |

Justification: `hy2-panel-b.sh` is a strict superset of every feature in `hy2-panel.sh` (same menu scaffolding, same helper names `select_masq_domain` / `gen_selfsigned_cert` / `relay_*` / `modify_config`, plus multi-node, client role, validators, ECH/obfs/hopping, diagnostics), has the higher semantic version, and has the most recent commits. `hy2-panel.sh` is effectively a frozen 1.1.0 branch that README and `catmihy2` still serve to users, so **installed state in the field may come from either script**. A control plane must assume *v2.1.6 layout* is intended, but must tolerate v1.1.0 single-node layout because that is what the documented one-liner installs.

---

## 2. Menu structure, non-interactive mode, install dir, certs

### 2.1 Menu structure (panel-b, the canonical one)

`show_menu` `hy2-panel-b.sh:3488-3523`:

```
1. 服务端        → server_menu          (2732)
2. 客户端        → client_dashboard    (3065)
3. 状态与诊断    → diag_menu           (2811)
4. 系统与内核    → sys_kernel_menu     (3045)
0. 退出
shortcuts: s=总状态  c=客户端面板  b=带宽默认值   (3508, 3516-3518)
```

Depth map (a control plane driving stdin would need this exact path):

```
L1 1 服务端 (2732)
   1 多节点管理 (node_menu 1502)
      1 列出节点 / 状态        node_list        1432
      2 新增节点               node_add         1310
      3 节点 启/停/重启/状态   inline           1523-1546
      4 删除节点               inline (需输入 DEL) 1547-1561
      5 导出全部客户端配置     node_export_all  1298
      6 查看某节点配置+链接    node_show_client 1485
      7 修改节点配置           server_edit_config 2800
   2 服务端日志               server_logs       3475
   3 服务管理                 server_ctl_menu   2760
   4 查看客户端配置           client_menu       3248
   5 分流管理 (ACL/出站)      shunt_menu        2843
L1 2 客户端 (3065)
   1 节点管理 (3105): 导入/列表/切换/当前/删除
   2 当前节点设置 (3132): 拥塞/带宽, Chrome Parrot
   3 代理设置 (2143)  4 客户端服务 (2324)  5 诊断 (3176)
   6 日志 (2341)      8 带宽默认值 (58)   9 中继 (2687)
L1 3 状态与诊断 (2811)
L1 4 系统与内核 (3045)
   1 内核安装/升级 (update_hysteria 2439)
   2 核查内核版本 (3035)
   3 整机初始化/重装 = install_hysteria (805)
   4 卸载全部 (uninstall_hysteria 2395)
```

### 2.2 Non-interactive mode: **ABSENT**

- Entrypoints ignore argv completely: `main "$@"` with `main()` taking no args — `hy2-panel-b.sh:3526-3539,3541`; `hy2-panel.sh:681-687,689`.
- No flags at all: no `--help`, `--version`, `-y`, `getopts`, `shift`, or env switch. `grep -E 'noninteract|getopts|--help'` over both panels returns nothing. The only env var honoured is `HY2_PANEL_LOCK` (`3528`) and the `BW_ENV_FILE`/`CLIENT_BW_*` defaults (`29-32`); `HY2_LISTEN` at `938` is a *local* variable, not an env switch.
- 119 blocking reads in `hy2-panel-b.sh`, 26 in `hy2-panel.sh`. Every read is `read -p` / `read -r` on stdin; several loops re-read forever (`generate_port` `186-214`, `bw_read_field` `640-650`, `ask_port_hopping` `519-542`).
- EOF is treated as an error and exits: `read -p ... || { echo "输入流被中断, 已安全退出"; exit 130; }` (`3509`, `2745`, `2823`, `3086`, `3117`, `3258`), and menu-level `read -p "按回车键继续..."` (`3522`) makes a piped run terminate immediately after one action.
- No `BASH_SOURCE` guard → the file cannot be `source`d to borrow functions; sourcing executes `main` and enters the menu (`grep -n BASH_SOURCE *.sh` → none).
- Concurrency: single-instance `flock` on `/tmp/hy2-panel.lock` (`3528-3532`) — a second concurrent invocation prints "另一个 hy2 管理面板正在运行" and `exit 1`.

Consequence: driving it non-interactively is only possible by piping a **positional answer stream** (`printf '4\n3\n...' | bash hy2-panel-b.sh`). That is unsupported, unpinned by any version marker, and one inserted prompt shifts every subsequent answer. It should NOT be used as an integration surface except as a last resort, and never unattended.

### 2.3 Install directories

| Path | Meaning | Evidence |
|---|---|---|
| `/root/catmi/hy2` | `INSTALL_DIR` — panel state: `config.yaml` (client snippet + share link), `bw.env`, `relay.conf`, `relay-server.conf`, `out/`, `nodes/<name>/{client.yaml,share.txt}` | `hy2-panel-b.sh:18,29,1060`; `hy2-panel.sh:18` |
| `/etc/hysteria` | runtime: `config.yaml` (default node), `<name>.yaml` (extra nodes), `server.crt|key`, `server-<name>.crt|key`, `ech-<name>.pem`, `cert-<domain>.crt`, `key-<domain>.key` | `936-983`, `1325-1332`, `1373-1400`, `455-464` |
| `/root/catmi/hy2_client` | client role: `nodes/*.yaml`, `current.yaml`, `out/mihomo-lan-hy2.yaml` | `1678,1690,2049,2205` |
| `/usr/local/bin/hysteria` | client kernel binary | `1691,1709,2018` |
| `/usr/local/bin/catmihy2` | shortcut (re-curls `hy2-panel.sh` each run) | `795-802` |
| `/root/hy2` | **legacy** dir used by `fast-hy2.sh` (`107`, `182`) and by `log.sh` for `logfile.txt` (`log.sh:7,18`) — distinct from `/root/catmi/hy2` |  |

### 2.4 Certificate handling

- Self-signed generation: `gen_selfsigned_cert` `hy2-panel-b.sh:783-793` (ECDSA prime256v1, `CN=<masq domain>`, 36500 days, `chown hysteria`) to `/etc/hysteria/server.crt|key`; per-node self-signed in `node_add` uses RSA-2048 with `subjectAltName=DNS:<domain>` → `/etc/hysteria/server-<name>.crt|key`, `chmod 644/640` (`1325-1332`). Old panel: `92-100` (no chmod).
- Real certificates: `scan_certs` `281-380` searches `/root/catmi/cloudflare/certs`, `/root/catmi/mihomo/conf/certs`, `/etc/hysteria`, `/root/catmi`, `/etc/v2ray-agent/tls`, `/root/.acme.sh`, `/etc/nginx/certs`, `/home/web/certs`; `ask_cert` `383-500` offers scan / manual path, rejects expired (`cert_not_expired` `257`), and **copies** external certs into `/etc/hysteria/cert-<domain>.crt` + `key-<domain>.key` because `hysteria` user cannot read `/root` (`458-464`).
- Trust classification drives link/client differences: `cert_is_trusted` `262-265` (issuer matches LE/ZeroSSL/Sectigo/Google/DigTrust/GlobalSign/R##); trusted ⇒ `insecure=0` + normal verification, self-signed ⇒ `insecure=1` + `pin=`/`fingerprint:` SHA-256 (`986-1002`, `1181-1189`, `1277`).
- Pitfall already documented in-tree: SNI must equal the certificate CN/SAN, otherwise quic-go rejects with `CRYPTO_ERROR 0x150` (`1136-1140`).

---

## 3. SERVER role

### 3.1 Install entry

- Canonical (v2.1.6): main menu `4` → `3` → `install_hysteria` (`3045-3062`, body `805-933`).
- Published one-liner (v1.1.0): README `README.md:6` → `hy2-panel.sh` menu `1` → `install_hysteria` (`113-175`).
- Legacy quick installer: `fast-hy2.sh` (`README.md:10`), fully linear, no menu.
- What install does: anti-duplicate check + `/tmp` tar backup + confirmation (`809-833`), then `bash <(curl -fsSL --max-time 120 https://get.hy2.sh/)` (`838-841`), masquerade domain (`844`), self-signed cert (`847`), cert scheme (`850`), random password `openssl rand -base64 16` (`853`), random port 10000-20000 or user input (`856`, `186-214`), optional hopping/obfs/ECH (`859-861`), IP selection (`866-891`), ECH key generation (`895-909`), write `/etc/hysteria/config.yaml` (`912`), write client snippet + link (`915`), `systemctl enable --now` or `restart` `hysteria-server.service` (`917-922`).

### 3.2 Node creation (multi-node)

`node_add` `1310-1429`:

- name: prompt, default `hnode<HHMM>`, sanitised by `sanitize_node_name` `1066-1075` (lowercase, `[a-z0-9_-]`, ≤24 chars, rejects `config|default|hysteria|server` and empty → `__illegal__`).
- per-node yaml: `node_file` `1091-1093` → **`/etc/hysteria/<name>.yaml`** (`default` → `/etc/hysteria/config.yaml`). Written at `1373-1400`: `listen`, `tls.cert/key`, `auth.password`, `masquerade`, optional `obfs`/`ech`, `srv_cc_block`, `quic` block.
- service: `hysteria-server@<name>.service`, enabled with `systemctl enable --now` after `validate_node_cfg` (`1408-1421`). The unit template is **not created by this repo** — it relies on the official installer, which does ship `/etc/systemd/system/hysteria-server@.service` with `ExecStart=… server --config /etc/hysteria/%i.yaml` (verified against `https://get.hy2.sh/`: template written at installer line 1006, `%i` config mapping at 786-788). Therefore node yaml name and instance name must match exactly.
- exports: `node_export_client` `1121-1296` writes `/root/catmi/hy2/nodes/<name>/client.yaml` (mihomo snippet + official hysteria client block, `1229-1272`) and `share.txt` (`1294`), share link built `1277-1293`.
- comment/code mismatch to note: header says `hy2-<name>.yaml` (`1056-1057`) but code uses `<name>.yaml` (`1092`); delete removes both (`1557`).

### 3.3 Node deletion

Menu `服务端→1→4` (`1547-1561`). Requires the literal string `DEL` on stdin (`1550-1552`); refuses `default` (use main uninstall). Backs the yaml up to `/tmp/hy2-node-del-bak/`, stops/disables `hysteria-server@<name>.service`, removes `<name>.yaml`, `hy2-<name>.yaml`, `server-<name>.crt|key`, `ech-<name>.pem`, `rm -rf /root/catmi/hy2/nodes/<name>`, `daemon-reload`. No dry-run, no non-interactive path.

### 3.4 Service naming

| Unit | Scope | Where |
|---|---|---|
| `hysteria-server.service` | default node, `/etc/hysteria/config.yaml` | `917-922`, `2422`, README `26-38` |
| `hysteria-server@<name>.service` | extra nodes, `/etc/hysteria/<name>.yaml` | `1412-1417`, `1526-1556`, `2421` |
| `hysteria-client.service` | client role | `2011-2040` |
| `hysteria-relayclient.service` | TCP/UDP forwarding relay client | `2476`, `2631-2646` |

### 3.5 Config validation

`validate_node_cfg` `1576-1646` (homegrown, **not** the hysteria binary):
1. YAML parses via `python3 -c 'import yaml'` when PyYAML exists (`1582-1586`);
2. `listen` present + `^\d+(-\d+)?$` + range 1-65535 + start ≤ end (`1588-1597`);
3. cert file exists, key file exists, key readable **as user `hysteria`** via `sudo -u hysteria test -r` (`1599-1607`);
4. `obfs:` block must carry a password (`1609-1613`); `ech.keyPath` must exist (`1615-1617`);
5. port collision vs other `/etc/hysteria/*.yaml` and vs non-hysteria UDP listeners (`1619-1643`).

Return 0/1; failures print to stdout/stderr and block start (`1408-1410`, `1532-1543`). Client validator `validate_client_cfg` `1649-1672` checks `server`, `auth`, `sni` (or ECH), and ECH vs kernel ≥2.12.x. There is no `hysteria checkconfig`/`server --config` dry-run anywhere in the repo.

### 3.6 Uninstall

`uninstall_hysteria` `2395-2436`: warning banner, `y/N` confirm (`2401-2409`), backup `/tmp/hysteria-uninstall-bak/…tar.gz`, stop/disable **all** `hysteria-server@*` (enumerated via `systemctl list-units`), default server, client, relay; `rm -f` relay unit; `daemon-reload`; `rm -rf /etc/hysteria`; remove `$INSTALL_DIR/nodes` and `/out` only; panel + backup kept. Old panel version does a blanket `rm -rf /etc/hysteria "$INSTALL_DIR"` (`hy2-panel.sh:243-255`) — this destroys `cert-*`/`key-*` copies of real certificates too.

---

## 4. CLIENT role

- **Yes**, panel-b has a first-class client manager (`hysteria-client.service`); the old panel does not (only a relay client).
- Entry: main menu `2` → `client_dashboard` `3065-3102`.
- Install/run: kernel install menu `client_kernel_install` `1706-1743` (GitHub latest tarball for amd64/arm64 → `/usr/local/bin/hysteria`, or manual path), unit generated by `client_ensure_unit` `2010-2027`:
  `ExecStart=/usr/local/bin/hysteria client -c /root/catmi/hy2_client/current.yaml`, `WorkingDirectory=/root/catmi/hy2_client`, `Restart=on-failure`.
- Config location: `/root/catmi/hy2_client/current.yaml` (active) + `/root/catmi/hy2_client/nodes/<name>.yaml` (imported library); switch = `cp nodes/<n>.yaml current.yaml` (`2357-2363`).
- Node import: `client_node_import_menu` `1826-1926` — paste `hysteria2://` link (parsed by inline Python `client_parse_uri` `1746-1825`) or copy a yaml file; prompts for node name, socks5/http listen (auto-relocates on conflict via `cc_addr_free`/`cc_find_free` `2251-2269`), optional advanced traffic block; if no `current.yaml` exists it offers to activate immediately (`1903-1918`).
- Batch client config generation: `node_export_all` `1298-1305` (server side, menu `1→1→5`), and the "print every share.txt" loop in `client_menu` `3263-3268`. Client-side there is no batch import; nodes are imported one at a time.
- Client extras: health checks `client_health` `2075-2142` (process, listen ports, real egress IP equality via socks5 + http), proxy probe `2381-2392`, ports editor `2143-2199`, LAN mihomo snippet `client_write_lan_mihomo` `2204-2224`, Chrome-Parrot toggle `3208-3232`, relay forwarding `2478-2731`.

---

## 5. "完整配置生成" (full-protocol / complete config generation)

No occurrence of the string `完整` in any mode (`grep -n '完整' *.sh` → only "配置不完整" error text in relay code, `hy2-panel-b.sh:2547`, `hy2-panel.sh:359`). What actually exists:

| Generator | Output | Complete? | Evidence |
|---|---|---|---|
| `fast-hy2.sh` client block | `/root/hy2/config.yaml` — **full mihomo config**: `port/allow-lan/mode/log-level/dns/proxies/proxy-groups/rules` | ✅ truly complete (the only one) | `fast-hy2.sh:107-170` |
| `create_client_config` | `/root/catmi/hy2/config.yaml` — indented `- name: Hy2-Hysteria2` **fragment** + `********` separator + one `hysteria2://` link | ❌ snippet, not valid standalone YAML | `hy2-panel-b.sh:1029-1049`; `hy2-panel.sh:219-236` |
| `node_export_client` | `nodes/<name>/client.yaml` — two stacked blocks: mihomo `proxies:` snippet **and** official hysteria client keys (`server/auth/tls/obfs/socks5/http`) in one file | ⚠ hybrid; valid for neither consumer as-is | `1229-1272` |
| `client_write_lan_mihomo` | `hy2_client/out/mihomo-lan-hy2.yaml` — `proxies` (socks5/http pointing at this host) + `proxy-groups` + `rules` | ✅ complete mihomo config **for LAN chaining**, not for HY2 protocol egress | `2204-2224` |
| `relay_gen_config` | `$INSTALL_DIR/client-relay.yaml` — official client config with `socks5` + `tcpForwarding`/`udpForwarding` | ✅ complete native client config | `2543-2591`; `hy2-panel.sh:355-401` |
| `shunt_*` | server-side `outbounds` + `acl` appended into a node yaml | partial (server ACL) | `2876-3034` |

So "full config generation" exists only as (a) `fast-hy2.sh`'s one-shot mihomo file, (b) the relay client config, (c) the LAN mihomo file. There is no command/flag/function that emits a complete config for an arbitrary caller-supplied profile.

---

## 6. Version detection

- Project version: banner only — `hy2-panel-b.sh:155` `2.1.6 (multi-node + client + status + bw-v2)`; `hy2-panel.sh:35` `1.1.0`. There is no `VERSION=` variable, no `--version`, no version file. Read it with `grep -m1 'Version:' <script>`.
- Hysteria binary version: `hysteria version` parsed with `grep -i '^Version'` at `3038` (`sys_kernel_version`), `3376` (status page, `/usr/local/bin/hysteria`), `2350` (client `"$CLIENT_BIN" version`), `1709`; regex `[0-9]+\.[0-9]+\.[0-9]+` at `582` (ECH gate, requires ≥ 2.12.3 per `589`) and `1664-1669` (client ECH gate ≥ 2.12.x).
- No pinned/expected kernel version; whatever `get.hy2.sh` installs becomes current.

---

## 7. Capability matrix (for an external, non-interactive control plane)

Legend: **SUPPORTED** = a stable non-interactive invocation exists; **INTERACTIVE_ONLY** = only reachable through prompts / menu; **ABSENT** = no implementation at all.

| # | Capability | Status | Exact invocation / prompts | Evidence |
|---|---|---|---|---|
| 1 | `install_server` | **INTERACTIVE_ONLY** | `bash hy2-panel-b.sh` → `4` → `3`. Prompts: existing-node replace `1/2` (`822`), masquerade domain `[1-5]` (`223`), cert scheme `[1-3]` + optional path lines (`391`, `419`, `426-429`), listen port (`193`), port-hopping `y/N` (`512`), obfs `y/N` (`559`), ECH `y/N` (`577`) + public-name (`605`), cc mode `[1-3]` (`663`) + bandwidth fields (`679-689`), public IP `[1-3]` (`876`, `886`). Old panel same shape at `hy2-panel.sh:643-667`. | `805-933` |
| 2 | `install_client` | **INTERACTIVE_ONLY** | Not a separate installer — you install the client kernel + import nodes: `2`→`7`→`1` for kernel (`1706-1743`), `2`→`1`→`1`/`2` for nodes (`1826-1926`). | `3065-3102`, `1706`, `1826` |
| 3 | `uninstall_server` | **INTERACTIVE_ONLY** | `4`→`4`, then `y/N` (`2401-2408`); effectively also removes client + relay units. | `2395-2436` |
| 4 | `uninstall_client` | **ABSENT** | No client-only teardown. Client unit/config only removed as a side effect of the global uninstall (`2424-2425`). | — |
| 5 | `update_project_scripts` | **ABSENT** | No self-update. `catmihy2` re-downloads `hy2-panel.sh` on every run (`795-802`), i.e. the *panel* is always remote-latest while `hy2-panel-b.sh` (canonical) is never fetched. Nothing updates either script in place. | `795-802` |
| 6 | `update_kernel` | **INTERACTIVE_ONLY** (action itself non-interactive) | `4`→`1` → `update_hysteria` `2439-2454`: `bash <(curl -fsSL --max-time 120 https://get.hy2.sh/)` then restart all `hysteria-server@*` + client + default. No prompts in the function, but no CLI flag to reach it. | `2439-2454` |
| 7 | `start` / `stop` / `restart` | **INTERACTIVE_ONLY** via script; **SUPPORTED** via systemd directly | Script: `1`→`3` (`2760-2797`) or `2`→`4` (`2324-2339`). systemd, stable unit names: `systemctl enable --now|restart|status hysteria-server.service` (README-documented); `start|stop|restart|status` on the same unit, on `hysteria-server@<name>.service` per node, and on `hysteria-client.service`. | `README.md:26-38`, `2760-2797`, `2029-2040` |
| 8 | `node_create` | **INTERACTIVE_ONLY** | `1`→`1`→`2`. Prompts: node name (`1312-1314`), masquerade (`1319`), cert scheme (`1322`), port (`1340`), hopping (`1344`), obfs (`1346`), ECH (`1348`), congestion/bw (`1352`), "start now? y/N" (`1405`). Produces `/etc/hysteria/<name>.yaml` + `hysteria-server@<name>.service` + exports. | `1310-1429` |
| 9 | `node_delete` | **INTERACTIVE_ONLY** | `1`→`1`→`4`, pick node number, then must type literal `DEL` (`1550-1552`). Default node refused. | `1547-1561` |
| 10 | `batch_generate` | **INTERACTIVE_ONLY** | `1`→`1`→`5` → `node_export_all` → loops `node_export_client` over `scan_nodes`, writing `nodes/<n>/{client.yaml,share.txt}`. Also `1`→`4`→`3` prints all share links. | `1298-1305`, `3263-3268` |
| 11 | `config_validate` | **INTERACTIVE_ONLY** (functions exist, no entry) | `validate_node_cfg <file>` `1576-1646`, `validate_client_cfg <file>` `1649-1672`. Reachable only via `1`→`1`→`3`→`5` (`1545`) or implicitly on start (`1532`, `2030`). No CLI, and not sourceable (no guard). | `1576-1672` |
| 12 | `node_list_read` | **INTERACTIVE_ONLY** (read the filesystem instead) | `1`→`1`→`1` (`1432-1451`) / `3`→`2` (`2827`); ANSI-coloured table on stdout, no `--json`. Stable non-interactive alternative: enumerate `/etc/hysteria/*.yaml` + `systemctl is-active hysteria-server@<name>.service` (exactly what `scan_nodes`/`node_list` do). | `1078-1089`, `1432-1451` |
| 13 | `share_generate` | **INTERACTIVE_ONLY** | Link is a side effect of `node_export_client` (`1277-1294`) or `create_client_config` (`1046`); trigger only via `1`→`1`→`5`, `1`→`1`→`6`, `1`→`4`→`1/3`. Output files are quotable, so a control plane can *read* them without the menu once they exist — but cannot *regenerate* them without prompts. | `1121-1296` |

Note on stdin-driving: because `read` failures are tolerated in most leaf prompts (defaults apply) and only the top menus `exit 130` on EOF, a piped answer stream *can* complete e.g. an install; but `generate_port` (`186-214`) and `bw_read_field` (`640-650`) can loop when the random port is occupied, so an unattended pipe can hang. Do not build on it.

---

## 8. Risks

1. **No integration surface.** Zero argv/flags/env switches; 119 prompts; every action behind 2-4 nested menus; `main "$@"` discards args (`3541`). Any automation is screen-scraping by stdin, which breaks on any prompt insertion.
2. **Not sourceable.** No `BASH_SOURCE` guard, so functions (`node_export_client`, `validate_node_cfg`, …) cannot be reused without launching the UI.
3. **Single-instance lock** on a predictable `/tmp/hy2-panel.lock` (`3528-3532`) — concurrent control-plane calls fail, and a symlink pre-created in `/tmp` is a classic local-privilege hazard for a root-run script.
4. **Documentation vs code drift.** README installs `hy2-panel.sh` (v1.1.0, no multi-node); canonical code is `hy2-panel-b.sh` (v2.1.6) and even *its* `catmihy2` shortcut points at the old script (`798`). A control plane cannot rely on "the documented install" to produce v2.1.6 layout.
5. **Node file naming mismatch.** Comment says `hy2-<name>.yaml` (`1057`), code writes `<name>.yaml` (`1092`), official template maps `%i` → `/etc/hysteria/%i.yaml`. Following the comment yields a node that never starts; deletion silently removes both spellings (`1557`) and can therefore delete an unrelated file named `hy2-<name>.yaml`.
6. **Install is destructive by default.** `install_hysteria` overwrites `/etc/hysteria/config.yaml` (single-node model) after a single default-yes prompt (`809-833`); backup goes to predictable `/tmp/hysteria-preinst-*.tar.gz` (world-readable `/tmp`, no retention).
7. **Uninstall deletes all of `/etc/hysteria`** (`2430`), including copies of *real* certificates that `ask_cert` placed there (`459-464`). Old panel also wipes `/root/catmi/hy2` (`hy2-panel.sh:250-252`).
8. **No atomicity / no rollback** for node create: yaml is written, then validation, then `systemctl enable --now`; a failure leaves the file behind (`1408-1410`) and the control plane gets only human text.
9. **Logging conflicts.** `log.sh` installs a systemd override that redirects stdout/stderr to `/root/hy2/logfile.txt` (`log.sh:29-33`) — after that, `journalctl -u hysteria-server*` (used by `server_logs` `3481-3483`, `client_logs` `2072`, `relay_status` `2480`) is empty. `unlog.sh` never removes the override (`unlog.sh:1-42`), and the cron cleanup script it writes deletes the **whole file** rather than old lines (its own comment admits this, `log.sh:56-58`).
10. **Secret material in generated artifacts.** Auth passwords are in `/etc/hysteria/*.yaml`, `/root/catmi/hy2/config.yaml`, `nodes/*/client.yaml` and `share.txt`, plus the URL userinfo of every share link; also `bw.env` is chmod 600 (`48`) while the configs rely on `/root` being 0700. Share links additionally carry `pin=`/`pinSHA256`/ECH config.
11. **Validation is best-effort, not authoritative.** No `hysteria` binary check; PyYAML may be absent (`1582`); parsing relies on `awk` over the script's own layout (`1096-1110`), so hand-edited or foreign yaml can pass and then fail at start. Node start failures surface only as a hint to read journald (`1417`).
12. **`@` template dependency.** Multi-node works only if `/etc/systemd/system/hysteria-server@.service` exists (installed by `get.hy2.sh`). If someone installed the binary another way, `node_add` reports "启动失败" without this root cause (`1414-1418`).
13. **Unattended hangs.** `generate_port`/`bw_read_field`/`ask_port_hopping` loop on bad or (for ports) unlucky input; with stdin at EOF and a busy random port, install/node-add can spin indefinitely.
14. **Client-side hard-coded path** inside `client_parse_uri`: python is given `/root/catmi/hy2_client` literally (`1748`), so `CLIENT_DIR` overrides do not apply.
15. **`fast-hy2.sh` is a separate, unsynced state writer**: `/root/hy2/config.yaml`, full mihomo config, no `bw.env`, restarts before enabling (`96-100`), no uninstall; running it after the panels creates two client configs in two different directories.
16. **Unicode/ANSI everywhere**: `clear` in banner (`145`), colour codes unconditional (no `NO_COLOR`/TTY check), mixed stdout/stderr. Parsing stdout is unreliable — only `generate_port` documents the "stdout = data only" rule (`188`).
17. **`update_hysteria` blast radius**: restarts every `hysteria-server@*`, the default unit *and* the client (`2445-2453`), so a kernel update momentarily drops all tunnels on a combined server+client host.

---

## YAML manifest draft (project id: `hysteria2`)

```yaml
manifest_version: 1
project:
  id: hysteria2
  name: hysteria2-core
  repo: https://github.com/mi1314cat/hysteria2-core
  branch: main
  license: unknown
  language: [bash]
  canonical_manager: hy2-panel-b.sh
  canonical_manager_version: "2.1.6"
  legacy_manager: hy2-panel.sh
  legacy_manager_version: "1.1.0"
  distribution_entry: hy2-panel.sh        # README.md:6 + catmihy2 shortcut (hy2-panel-b.sh:798)
  non_interactive: false
  evidence:
    version_new: hy2-panel-b.sh:155
    version_old: hy2-panel.sh:35
    argv_ignored: [hy2-panel-b.sh:3541, hy2-panel.sh:689]
    prompt_count: {hy2-panel-b.sh: 119, hy2-panel.sh: 26}

runtime:
  root_required: true                      # both panels: EUID check
  evidence_root: [hy2-panel-b.sh:11, hy2-panel.sh:11]
  paths:
    install_dir: /root/catmi/hy2           # hy2-panel-b.sh:18
    nodes_out: /root/catmi/hy2/nodes       # hy2-panel-b.sh:1060
    bw_env: /root/catmi/hy2/bw.env         # hy2-panel-b.sh:29
    server_config_dir: /etc/hysteria
    default_node_config: /etc/hysteria/config.yaml
    node_config_pattern: "/etc/hysteria/{name}.yaml"   # hy2-panel-b.sh:1092
    client_dir: /root/catmi/hy2_client     # hy2-panel-b.sh:1678
    client_current: /root/catmi/hy2_client/current.yaml
    client_nodes: /root/catmi/hy2_client/nodes
    client_binary: /usr/local/bin/hysteria
    shortcut: /usr/local/bin/catmihy2
    legacy_client_dir: /root/hy2           # fast-hy2.sh:107 + log.sh:7
  systemd_units:
    default_server: hysteria-server.service
    node_server: "hysteria-server@{name}.service"
    node_unit_template: /etc/systemd/system/hysteria-server@.service   # from get.hy2.sh, NOT this repo
    client: hysteria-client.service
    relay: hysteria-relayclient.service
  ports:
    server: "random 10000-20000 or prompt"  # hy2-panel-b.sh:192-193
    client_socks5: "127.0.0.1:26542"
    client_http: "127.0.0.1:26543"
  certs:
    self_signed:
      - /etc/hysteria/server.crt
      - /etc/hysteria/server.key
    per_node_self_signed: ["/etc/hysteria/server-{name}.crt", "/etc/hysteria/server-{name}.key"]
    external_copy: ["/etc/hysteria/cert-{domain}.crt", "/etc/hysteria/key-{domain}.key"]
    scan_dirs: [/root/catmi/cloudflare/certs, /root/catmi/mihomo/conf/certs, /etc/hysteria, /root/catmi, /etc/v2ray-agent/tls, /root/.acme.sh, /etc/nginx/certs, /home/web/certs]

capabilities:
  install_server:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # then 4 -> 3"
    legacy_invoke: "bash hy2-panel.sh  # then 1"
    prompts: [existing_node_replace, masquerade_domain, cert_scheme, port, port_hopping, obfs, ech, ech_public_name, congestion, bw_up, bw_down, public_ip]
    evidence: hy2-panel-b.sh:805-933
  install_client:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 2 -> 7 -> 1 (kernel), 2 -> 1 -> 1 (import node)"
    evidence: [hy2-panel-b.sh:1706-1743, hy2-panel-b.sh:1826-1926]
  uninstall_server:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 4 -> 4, confirm y"
    evidence: hy2-panel-b.sh:2395-2436
  uninstall_client:
    status: ABSENT
    note: "client unit/config only removed inside global uninstall (hy2-panel-b.sh:2424-2425)"
  update_project_scripts:
    status: ABSENT
    note: "no self-update; catmihy2 re-downloads hy2-panel.sh each run (hy2-panel-b.sh:795-802)"
  update_kernel:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 4 -> 1"
    actual_command: "bash <(curl -fsSL --max-time 120 https://get.hy2.sh/) && systemctl restart hysteria-server*"
    evidence: hy2-panel-b.sh:2439-2454
  service_control:
    status: SUPPORTED_VIA_SYSTEMD
    invoke_default: "systemctl start|stop|restart|status hysteria-server.service"
    invoke_node: "systemctl start|stop|restart|status hysteria-server@{name}.service"
    invoke_client: "systemctl start|stop|restart|status hysteria-client.service"
    script_path_status: INTERACTIVE_ONLY
    evidence: [README.md:26-38, hy2-panel-b.sh:2760-2797, hy2-panel-b.sh:2029-2040]
  node_create:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 2"
    prompts: [node_name, masquerade_domain, cert_scheme, port, port_hopping, obfs, ech, congestion, start_now]
    outputs: ["/etc/hysteria/{name}.yaml", "hysteria-server@{name}.service", "/root/catmi/hy2/nodes/{name}/client.yaml", "/root/catmi/hy2/nodes/{name}/share.txt"]
    name_rule: "lowercase [a-z0-9_-], max 24, not in {config,default,hysteria,server}"
    evidence: hy2-panel-b.sh:1310-1429
  node_delete:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 4, pick, type DEL"
    guard: "literal DEL required; default node refused"
    evidence: hy2-panel-b.sh:1547-1561
  batch_generate:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 5"
    function: node_export_all
    evidence: hy2-panel-b.sh:1298-1305
  config_validate:
    status: INTERACTIVE_ONLY
    functions: [validate_node_cfg, validate_client_cfg]
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 3 -> 5 ; or implicitly on start"
    note: "homegrown YAML+field+port checks; hysteria binary is never asked to validate"
    evidence: [hy2-panel-b.sh:1576-1646, hy2-panel-b.sh:1649-1672]
  node_list_read:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 1"
    recommended_alternative: "glob /etc/hysteria/*.yaml + systemctl is-active hysteria-server@{name}"
    output: "ANSI table on stdout, no --json"
    evidence: hy2-panel-b.sh:1432-1451
  share_generate:
    status: INTERACTIVE_ONLY
    invoke: "bash hy2-panel-b.sh  # 1 -> 1 -> 5 (all) or 1 -> 1 -> 6 (one)"
    outputs: "/root/catmi/hy2/nodes/{name}/share.txt ; hysteria2:// link in /root/catmi/hy2/config.yaml"
    evidence: [hy2-panel-b.sh:1277-1294, hy2-panel-b.sh:1046]

read_only_artifacts:
  # safe for a control plane to read without prompts
  - /etc/hysteria/config.yaml
  - "/etc/hysteria/*.yaml"
  - /root/catmi/hy2/bw.env
  - "/root/catmi/hy2/nodes/*/share.txt"
  - "/root/catmi/hy2/nodes/*/client.yaml"
  - /root/catmi/hy2_client/current.yaml
  - "/root/catmi/hy2_client/nodes/*.yaml"

version_detection:
  project: "grep -m1 'Version:' hy2-panel-b.sh  ->  2.1.6"
  project_legacy: "grep -m1 'Version:' hy2-panel.sh  ->  1.1.0"
  kernel: "hysteria version | grep -i '^Version'"
  kernel_min_for_ech: "2.12.3"

invariants:
  - "node yaml basename must equal the systemd instance name for hysteria-server@%i.service"
  - "SNI must equal certificate CN/SAN or quic-go fails with CRYPTO_ERROR 0x150"
  - "hysteria user must be able to read the private key"
  - "default node = /etc/hysteria/config.yaml + hysteria-server.service (backward compatibility)"
  - "only one panel instance may run at a time (flock /tmp/hy2-panel.lock)"

risks:
  - id: no_noninteractive_interface
    severity: high
    detail: "argv ignored; 119 prompts; nested menus; EOF exits 130"
  - id: canonical_vs_distributed_drift
    severity: high
    detail: "README + catmihy2 install v1.1.0 hy2-panel.sh while canonical code is v2.1.6 hy2-panel-b.sh"
  - id: node_yaml_naming_mismatch
    severity: medium
    detail: "comment says hy2-<name>.yaml, code writes <name>.yaml; delete removes both"
  - id: install_overwrites_default_node
    severity: high
    detail: "install_hysteria replaces /etc/hysteria/config.yaml with default-yes confirm"
  - id: uninstall_deletes_copied_real_certs
    severity: high
    detail: "rm -rf /etc/hysteria removes cert-*/key-* copies of external certificates"
  - id: log_override_blinds_journalctl
    severity: medium
    detail: "log.sh redirects stdout/stderr to /root/hy2/logfile.txt; unlog.sh never removes the override"
  - id: lock_in_tmp
    severity: low
    detail: "predictable /tmp/hy2-panel.lock for a root-run script"
  - id: secrets_in_artifacts
    severity: medium
    detail: "auth passwords + pin/ECH in yaml, share.txt and URL userinfo"
  - id: unattended_hang
    severity: medium
    detail: "generate_port/bw_read_field loops can spin on EOF + busy random port"
  - id: template_unit_dependency
    severity: medium
    detail: "multi-node requires /etc/systemd/system/hysteria-server@.service from get.hy2.sh"

control_plane_recommendation:
  do_not: "drive the menus over stdin"
  do:
    - "read config/state from the filesystem artifacts listed above"
    - "manage lifecycle with systemctl on the documented unit names"
    - "for node create/delete, call a wrapper that the project must provide (absent today)"
  blocking_gap: "node_create / node_delete / install / batch_generate / share_generate have no non-interactive entry"
```

---

## Evidence index (file:line)

- `hy2-panel-b.sh:18,29,155,186-214,281-380,383-500,508,555,573,640-650,655-692,783-793,795-802,805-933,936-983,986-1053,1056-1060,1066-1093,1096-1110,1121-1305,1310-1429,1432-1481,1485-1570,1576-1672,1678-1743,1746-1825,1826-1926,2010-2070,2075-2142,2143-2269,2324-2392,2395-2454,2476,2478-2731,2732-2808,2811-2870,3035-3062,3065-3129,3132-3173,3176-3232,3235-3242,3248-3273,3276-3369,3373-3472,3475-3485,3488-3541`
- `hy2-panel.sh:18,35,54-63,92-110,113-175,179-236,243-266,283-521,524-542,545-638,642-689`
- `fast-hy2.sh:37,41-45,48,51,63,76-100,107-182`
- `log.sh:4-9,18-33,48-72`
- `unlog.sh:1-42`
- `README.md:6,10,20,26-38`
- `git log`: `c9fd256 2026-09-19 hy2-panel-b.sh`, `45a0047 2026-09-16 hy2-panel.sh`, `5696c18 2026-04-13 hy2-panel-b.sh created`
