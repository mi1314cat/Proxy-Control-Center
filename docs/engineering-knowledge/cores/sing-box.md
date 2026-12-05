# Sing-box Core 技术档案

```text
项目：sing-box-core
仓库：https://github.com/mi1314cat/sing-box-core
核验分支：main
核验提交：b20c37471b925fe9a8ede290ce42ad4c77855a21
最后核验：2026-12-04
档案状态：已核验（静态 + 用真实内核 sing-box 1.14.1 对同形产物做 check -c）
特别说明：本档案区分「服务端能生成」「客户端能导入」两条链路 —— 二者并不等价
```

> 四内核档案之一。跨内核对比见 `../capabilities/`；PCC 对接见 `../pcc/integration.md`。


> 所有功能断言均给 `文件:行`，行号以 HEAD `b20c374` 工作树为准。README / `design/architecture-design.md` 只作旁证，不作真源；凡引用文档必写成"文档声称，代码证据为…"。

## 0. 元信息表

| 项 | 值 | 核验方式 |
|---|---|---|
| 仓库 | `/root/deepseek/kernel-projects/sing-box-core`（上游 `mi1314cat/sing-box-core`） | `install.sh:12` `REPO=` |
| 分支 | `main` | `git rev-parse --abbrev-ref HEAD` |
| HEAD | `b20c37471b925fe9a8ede290ce42ad4c77855a21`（"feat(cli): 新增 kctl.sh —— 供外部调用方使用的统一 CLI 薄适配层"，2026-12-04 17:54:46 +0800） | `git rev-parse HEAD` / `git log -1` |
| 提交数 | 137 | `git rev-list --count HEAD` |
| 跟踪文件数 | **45** | `git ls-files \| wc -l` |
| 总行数 | **22117**（`src/` 19172 = `src/conf` 15057 + `src/client` 3787 + `src/sing-box.sh` 328；根 2226；`tools/` 578；`design/` 141） | `git ls-files \| xargs wc -l` |
| 核验日期 | 2026-12-04 | — |
| 核验方式 | ①静态：`git log/show`、`grep -n`、`sed -n`、`wc -l`、`python3` 读文件；②**真实内核校验**：用现成的 `sing-box 1.14.1`（`/opt/sb-client/core/sing-box`）对生成器同形 JSON 执行 `check -c`，全部产物写在 `/tmp/kb/sbx`；③实跑 `kctl.sh version/capabilities --json`、`src/client/to_sb.py`（仅 stdout）。**未执行** `install.sh`、未进面板、未动 systemd、未写仓库内任何文件 | 第 9、12 节 |
| 版本标记 | 根 `VERSION` = `63f7afcfa0e3`（`src/` 内容哈希前 12 位，`tools/gen_version.sh:5-9`）；**实测 `src/` 当前哈希 = `7cb1ed5ef45a`** → 已过期 | `find src -type f \| sort -z \| xargs -0 cat \| sha1sum` |
| 工作区状态 | `git status --porcelain` **空** | 见结尾 |

## 1. 目录结构与职责

| 路径 | 行数 | 职责（一行） | 证据 |
|---|--:|---|---|
| `VERSION` | 1 | `src/` 内容哈希，`install.sh` 的"是否有更新"探针 | `tools/gen_version.sh:5-9`、`install.sh:188-196` |
| `install.sh` | 496 | 引导器：取码→依赖→装服务端/客户端→交面板；含代理探测、VERSION 比对、自动更新 | `:105` `deps_check`、`:123` `fetch`、`:184` `fetch_soft`、`:251` `auto_update`、`:486` 模式分发 |
| `kctl.sh` | 506 | 外部调用方 CLI 薄适配层（JSON + 退出码），**不在 install.sh 拷贝清单内** | `:1-25`、`install.sh:164-170` `rsync_files` |
| `src/sing-box.sh` | 328 | 服务端主入口：主菜单、子菜单、`CLI 模式` 分支 | `:151` `show_menu`、`:306` CLI 分支 |
| `src/conf/lib.sh` | 3747 | 公共库：路径/UI/地址族/证书/传输抽象/预置表/ECH/mux/CDN 收尾/校验/备份/防火墙/服务 | `:12-20` 路径、`:2307` `sb_check`、`:2378` `backup_config` |
| `src/conf/reality.sh` | 260 | VLESS-REALITY（vision/grpc/h2）独立入口 | `:51` `add_config`、`:155` `write_out` |
| `src/conf/vless.sh` / `vmess.sh` | 347 / 402 | VLESS / VMess：REALITY+TLS × 传输(ws/grpc/http/httpupgrade/tcp) | `vless.sh:87`、`vmess.sh:72` |
| `src/conf/trojan.sh` | 339 | Trojan：TLS / Reality × 传输 | `:75` `add_config` |
| `src/conf/shadowsocks.sh` | 156 | SS-2022（aes-128/256、chacha20）+ mux | `:10` `add_config` |
| `src/conf/hysteria2.sh` | 468 | Hysteria2：obfs salamander、UDP 端口跳跃(DNAT)、ECH | `:124` `add_config` |
| `src/conf/tuic.sh` | 203 | TUIC v5（congestion_control 语义修正） | `:52` `add_config` |
| `src/conf/anytls.sh` | 481 | AnyTLS：自签/真证书/Reality/padding/迁移旧形态 | `:187` `add_config`、`:356` `migrate_legacy_anyreality` |
| `src/conf/naive.sh` | 187 | NaiveProxy（HTTP/2 CONNECT）inbound；产物出厂前检测 cronet | `:20` `add_config`、`:121-126` |
| `src/conf/shadowtls.sh` | 146 | ShadowTLS v3 + 内层 SS-2022（双 inbound，detour） | `:11` `add_config`、`:32-47` |
| `src/conf/snell.sh` | 419 | sing-box 原生 Snell v5/v6（多用户 userkey、obfs、reuse） | `:61/75/93` 生成器、`:126` `add_config`、`:242` `edit_config` |
| `src/conf/portforward.sh` | 150 | 端口转发：`direct` inbound + `03-route.json` 按 inbound 路由 | `:18` `ensure_route_rule`、`:28` `add_config` |
| `src/conf/batch.sh` | 838 | 全协议一键生成（11 协议）、覆盖重建、全部清空；env 驱动 | `:29` `PROTOS`、`:199` `batch_main`、`:90` `wipe_all_nodes` |
| `src/conf/cdn.sh` | 332 | CDN 判定/nginx location 渲染/证书可信判定 | `:31-46`、`:66` `cdn_config_supported`、`:186` `cdn_gen_nginx_conf` |
| `src/conf/cdn_menu.sh` / `cdn_node.sh` / `cdn_nginx.sh` | 351 / 90 / 141 | CDN 菜单、`.cdn.json/.yaml` 产物、nginx 站点探测 | `cdn_menu.sh:4`、`cdn_node.sh:1-9`、`cdn_nginx.sh:1-20` |
| `src/conf/cdn_apply.py` / `cdn_prune.py` | 279 / 108 | 幂等插入/替换 location（带标记、可回滚）、清理孤儿 location | 文件头 `:1-30` |
| `src/conf/outbound.sh` | 1250 | 服务端出站管理：手动表单 16 类、分享链接导入、远程配置导入 | `:226-412` `ob_form_*`、`:516` `share_add`、`:598` `ob_commit` |
| `src/conf/outbound_uri.py` / `outbound_remote.py` | 777 / 280 | 分享链接→出站 JSON 解析器；远程配置拉取 + detour 闭包 | `outbound_uri.py:710-724`、`outbound_remote.py:1-30` |
| `src/conf/dns.sh` | 304 | DNS 管理：DoH 服务器增删、final、防广告、fakeip；改前快照 + 失败回滚 | `:98` `dns_edit` |
| `src/conf/ruleset.sh` | 312 | rule-set 管理 + `03-route.json` 分流规则 | `:43` `apply_edit`、`:219` `init_route` |
| `src/conf/artifacts.sh` | 241 | 客户端产物查看器（JSON/YAML/链接/聚合/合并 YAML/全量 YAML 分享） | `:190` `show_menu`、`:236` CLI |
| `src/conf/share.sh` | 764 | 分享链接：聚合 profile、创建/刷新/吊销，走公共分享服务 | `:125` `gen_full_profile`、`:243` `create_share`、`:557` `share_refresh_all` |
| `src/conf/share_client.py` | 325 | 公共分享服务（外部项目）HTTP 适配 + `ensure`（下载并执行远程安装器） | `:177-190` `cmd_ensure` |
| `src/conf/to_mihomo.py` | 438 | `sb_client-*.json` → mihomo YAML（唯一转换真源，含 snell/naive/shadowtls） | `:64` `conv`、`:367` `write_single` |
| `src/conf/addr_family.py` | 348 | 产物地址族切换（只改"确实指向本机"的地址，含 vmess base64） | 文件头 `:1-25`、`:228/242` |
| `src/conf/core.sh` | 239 | 内核安装/更新/版本/卸载 + systemd unit 生成（事务化） | `:88` `do_install`、`:118` `install_service`、`:141` `do_update` |
| `src/conf/uninstall.sh` | 278 | 面板自身卸载（列影响清单、SSH 保护、保留公共分享服务） | `:264` CLI、`:268` `menu` |
| `src/conf/fw_apply.sh` | 57 | 开机清理"已关端口残留"（配合 `.fw-closed-ports`） | 文件头 `:1-20` |
| `src/client/client.sh` | 2428 | 客户端面板 + CLI（install/init/add/list/del/update/check/start/…） | `:2409-2423` 派发 |
| `src/client/to_sb.py` | 978 | 订阅/URI/YAML/JSON → sing-box 出站（含"写不出就拒绝"闸门） | `:783` `convert`、`:764` `URI_RE` |
| `src/client/sub_server.py` | 381 | LAN 配置分发 HTTP（`/sub/<token>`、`/tun`），每请求实时合并 | `:85` `load_config`、`:352` `main` |
| `tools/check_share_links.sh` | 568 | 分享链接回归断言（hy2 obfs、vmess 片段、mihomo 0 节点类） | 文件头 `:1-30` |
| `tools/gen_version.sh` | 10 | 生成 `VERSION`（内容哈希） | `:5-9` |
| `design/architecture-design.md` | 141 | Phase 1 架构设计（**历史文档**，路径写 `/opt/sb-panel`，与代码 `/root/catmi/sing-box` 不一致） | `:8-12` vs `lib.sh:12` |

## 2. 核心脚本说明

| 脚本 | 入口 | 职责 | 关键点 |
|---|---|---|---|
| `VERSION` | — | 内容哈希版本探针 | 由 `tools/gen_version.sh` 手工生成，提交前跑；当前与 `src/` 不符（§11-1） |
| `install.sh` | `$1`=`1\|server\|2\|client\|0`（`:486-492`） | 取码→依赖→安装→面板 | 无 `update` 子命令（文档声称见 §11-10）；服务已装时先走 `existing()`→`auto_update()` |
| `src/sing-box.sh` | 无参=主菜单；`$1`∈`init\|check\|reload\|restart\|status\|list\|node\|batch\|artifacts\|menu`（`:306-320`） | 服务端面板与 CLI | `run_module`（`:20`）缺模块时从 GitHub 现场 `curl \| bash` |
| `src/conf/lib.sh` | 被 source | 公共库（无独立 main） | 141 个函数；`SB_*` 路径可被环境覆盖（`:12-20`） |
| `src/conf/core.sh` | `install [ver]\|install-pre\|update\|status\|service\|uninstall`（`:218-238`） | 内核生命周期 + unit | 事务：下载→新内核 `check` 现有配置→替换→失败回滚 |
| `src/client/client.sh` | 无参=面板；子命令见 `:2409-2423` | 客户端面板与 CLI | **无 `apply` 子命令**（§11-6） |
| `src/conf/batch.sh` | `wipe` / 无参=菜单（`:832-836`） | 全协议批量 | `SB_BATCH*` 环境变量 + `read` 覆写（`lib.sh:3273-3311`） |
| `src/conf/share.sh` | `create\|create-all\|create-yaml\|regen-aggregate\|list\|check\|revoke-tag\|del\|toggle\|regen`（`:681-706`） | 聚合 profile + 分享生命周期 | 所有节点增删的"收口点"：12 个协议脚本各 2 处（add/delete）调 `sb_regen_aggregate`（实测 24 处） |
| `src/client/to_sb.py` | `to_sb.py <file> [--prefix P] [--compat-report R]`（`:936`） | 订阅 → 出站 | 退出码 `0`=有产出 / `1`=0 节点 / `2`=用法 |
| `src/client/sub_server.py` | `--port --token-file --config-dir`（`:352-360`） | LAN 分发服务 | 绑定 `0.0.0.0`（`:23`），只认 `/sub/<token>[/tun]` |
| `src/conf/outbound_uri.py` | `<分享链接>` / `--schemes`（`:727`） | 服务端出站链接解析 | `SUPPORTED_SCHEMES` 8 项，无 anytls（§11-8） |
| `kctl.sh` | `version\|capabilities\|status\|client *\|server *\|service *`（`:474-505`） | 外部 CLI 薄适配 | 见 §10 |

## 3. 服务端功能

| 功能 | 实现文件:行 | 函数 | 非交互? |
|---|---|---|---|
| 安装内核 | `src/conf/core.sh:88` | `do_install` | **C**：`core.sh install <ver>` 全自动（需网络） |
| 卸载内核 | `src/conf/core.sh:190` | `do_uninstall` | **B**：`read -p "确认? [y/N]"`（`:211`） |
| 完全卸载面板 | `src/conf/uninstall.sh:264` | `do_uninstall`（`FORCE=1`） | **C**：`--force`；`--wipe` 只在注释里（§11-10） |
| 更新内核 | `src/conf/core.sh:141` | `do_update` | **C**：全程无提问，失败回滚 |
| 版本查询 | `src/conf/core.sh:66`、`lib.sh:3023` | `core_status` / `sb_current_version` | **C**（纯读） |
| 状态 | `src/sing-box.sh:53` | `sys_status` | **C**（输出到 stderr，无 JSON） |
| 配置检查 | `lib.sh:2307` + `:2328` | `sb_check` / `sb_check_client_artifacts` | **C**：`sing-box.sh check`，exit 0/1 |
| 节点创建（12 类） | `reality.sh:51`、`vless.sh:87`、`vmess.sh:72`、`trojan.sh:75`、`shadowsocks.sh:10`、`hysteria2.sh:124`、`tuic.sh:52`、`anytls.sh:187`、`naive.sh:20`、`shadowtls.sh:11`、`snell.sh:126`、`portforward.sh:28` | `add_config` | **B**：`add` 子命令存在但全流程 `read`（`safe_read*` 无参数化）；**仅批量** `batch.sh` 有 env 通道 **C** |
| 节点删除 | `reality.sh:198`（其余同构） | `delete_config` | **B**：读"编号"+`y/N` 两次确认 |
| 节点列表 | `reality.sh:184` | `list_configs` | **C**（读）；输出人读文本到 stderr |
| 配置生成 | 各 `add_config` 内 `write_config`（`lib.sh:2295`） | `write_config` | — 内部调用 |
| 端口管理 | `lib.sh:2709` `open_port` / `:2890` `close_node_port` / `:2702` `fw_log_port` / `:2531` `sb_fw_purge_orphans` | 同左 | **B**（随节点自动执行）；孤儿清理需菜单确认 |
| 证书 | `lib.sh:3112` `sb_scan_certs`、`:3182` `sb_ask_cert`、`:763` `pick_trusted_cert`、`:3225` `sb_selfgen_cert` | 同左 | **B**：交互选证书；批量走 `SB_BATCH_CERT*` **C** |
| 重启/应用配置 | `lib.sh:2972` `sb_reload` / `:3012` `sb_restart` | 同左 | **C**：`sing-box.sh reload\|restart` |
| 分享链接 | `share.sh:243` `create_share` | `create_share` | **C**：`share.sh create <tag> [max_uses] [ttl]`；依赖外部服务 |
| CDN/nginx | `cdn.sh:186`、`cdn_menu.sh:4`、`cdn_apply.py` | `cdn_gen_nginx_conf` / `cdn_auto_insert` | **B**（菜单 10）；CLI 仅 `cdn.sh nginx\|certs\|nodes\|artifacts\|remove` |
| DNS 管理 | `dns.sh:115/144/179/185/233`，回滚 `:98` | `add_server`/`del_server`/`set_final`/`ads_*`/`fakeip_*` | **B** |
| 规则集/分流 | `ruleset.sh:75/136/219`、`lib.sh:3393` `sb_ensure_ruleset` | `add_ruleset`/`del_ruleset`/`init_route` | **B** |
| 出站管理（服务端） | `outbound.sh:457` `manual_add`、`:566` `share_add`、`:598` `ob_commit` | 同左 | **B**（表单逐项提问） |
| 客户端产物导出 | `artifacts.sh:190` 菜单、`:236` CLI | `merged_yaml`/`single_yaml`/`links_all_view` | **C**：`artifacts.sh merged\|json\|yaml\|links\|path` |
| 地址族 / uTLS 指纹切换 | `lib.sh:3532` `sb_switch_addr_family`、`:3615` `sb_switch_utls_fingerprint`（调 `addr_family.py`） | 同左 | **B**（菜单 9→9/10） |
| 备份/回滚 | `lib.sh:2378` `backup_config` | 同左 | 内部；CLI 无入口 |
| 日志 | `lib.sh:3021` `sb_journal` | 同左 | **C**（纯读） |
| 防火墙孤儿清理 | `lib.sh:2531` `sb_fw_purge_orphans` + `fw_apply.sh:1-20` | 同左 | **B**（菜单 5→6，需确认） |

## 4. 客户端功能

| 功能 | 归类 | 依据（文件:行） |
|---|---|---|
| 安装客户端 | **C** | `client.sh:582` `do_install`；`client.sh install` 无提问；`install.sh:340` 另有一套安装流程 |
| 节点导入（分享 URL/URI/本地文件） | **C** | `client.sh:1124` `add_node`；CLI `add <url>`；非交互需 `SB_SUBS_PREFIX`（`:1186-1196`） |
| 订阅获取与更新（单条/全部） | **C**（仅"全部"） | `sub_update_one:1430` 需菜单选编号；`client.sh update`（`:2417`）重拉全部 `.txt` 里的 http 源，无需输入 → 薄包装可用 |
| 多来源管理（登记/列出/删除/补登记） | **B** | `subs_menu:1363` 两段式编号交互；无 argv/环境入口；数据层 `subs_*`（`:1788-1824`）可被外部调用 |
| 去重 | **D**（数据层已存在） | `add_node` 按前缀去重（`:1233-1240`）、`subs_put:1792` 同 id 覆盖、`regen_selector` 按 tag 去重（`:720-723`）；只需调用 `subscriptions.json` API |
| 删除节点 | **C**（单节点）/**B**（全删） | `del_node:1922` 带 tag 参数；`client.sh del <tag>`；`del_all_nodes:1909` 需菜单确认 |
| 配置生成与合并 | **C** | `regen_selector:712` 重写 `conf/90-outbounds.json`；`do_init:687` |
| 配置检查 | **C** | `client.sh check` → `client_check_cli:2103`；exit 0/1 |
| 启动与重载 | **C** | `do_start:1931`/`do_stop:1953`/`do_restart:1964`/`do_reload:1965`；`client.sh {start\|stop\|restart\|reload}` |
| LAN HTTP-SOCKS 分发（本机 mixed 入站） | **C** | `write_mixed_conf:624` 默认 `BIND_LAN=0.0.0.0:2080`（`:281`）；由 `do_init` 落盘 |
| LAN 配置分发（订阅 URL 给其它设备） | **B**（菜单 19） | `sub_menu:1074`、`sub_start:955`、`sub_server.py:352`；**无** `client.sh sub` 子命令；但 `sub_server.py` 自身 argv 完整 → **D**（薄包装直接起进程即可） |
| 客户端卸载 | **C** | `do_uninstall:544`；`client.sh uninstall`（无确认，直接删目录） |

## 5. 协议能力矩阵

行号：服务端=生成 inbound/链接的位置；客户端=`to_sb.py` 解析分支（URI 路径）或 JSON 产物直通（`:817-830`）。**"验证"= 用 `sing-box 1.14.1` 对本仓库同形 JSON 实跑 `check -c` 通过（`/tmp/kb/sbx`），非真机连通性。**

| 协议 | 服务端生成 | 客户端解析/生成 | 传输 | TLS/Reality | CDN | 状态 | 证据 |
|---|---|---|---|---|---|---|---|
| VLESS（tcp/vision） | `vless.sh:87`，JSON `:244` | `to_sb.py:657`（`_std_uri`），`URI_RE:764` | 裸 TCP | TLS / Reality 均可 | 否（裸） | 已实现并验证 | `vless.sh:235/242`；kernel check pass |
| VLESS+Reality（独立入口） | `reality.sh:51`，JSON `:155-177` | `to_sb.py:657`；reality 解析 `:699-712` | vision/grpc/h2 | **仅 Reality** | 否 | 已实现并验证 | `reality.sh:91-110`（transport 注入）、`:145` 链接 |
| VLESS/VMess/Trojan + WS | `lib.sh:940-958`、`vless.sh:242` | `to_sb.py:730-737` | ws（含 UA/Host） | TLS/Reality | 是（真证书） | 已实现并验证 | `lib.sh:966-975`、`cdn.sh:66` |
| + gRPC | `lib.sh:958`、`reality.sh:117` | `to_sb.py:738-740` | grpc（service_name 随机） | TLS/Reality | 是（需 h2） | 已实现并验证 | `lib.sh:957`、`cdn.sh:31-33` |
| + H2（`transport.type=http`） | `lib.sh:957`（`http`）、`reality.sh:119` | `to_sb.py:741-744`（`net in (h2,http)`） | http/2 | TLS/Reality | 是（需 h2） | 已实现并验证 | `reality.sh:142`（`type=h2`） |
| + HTTPUpgrade | `lib.sh:941/958/1008`（链接 `type=httpupgrade`） | **拒绝**：`to_sb.py:189`、`:260`、`:750` | httpupgrade | TLS | 是 | **服务端已实现；客户端经链接 100% 丢弃** | 实测：链接导入 `成功=0 跳过=1`，原因"本转换器不会写 transport 'httpupgrade'" |
| XHTTP | **不存在** | **不存在** | — | — | — | **不支持**（全仓库仅 8 处提及，全在"写不出/不降级"注释里） | `grep -rni xhttp`；`to_sb.py:189,750` |
| VMess | `vmess.sh:72`，链接 `:317` | `to_sb.py:470`→`_vmess_uri:499` | ws/grpc/h2/httpupgrade/tcp | TLS/Reality | 是 | 已实现并验证 | `vmess.sh:281-320`；vmess reality inbound check pass |
| Trojan | `trojan.sh:75`，链接 `:215/:224` | `to_sb.py:661` | 同上 | TLS/Reality | 是 | 已实现并验证 | `trojan.sh:136-183`（reality 分支 `tls.enabled=true`） |
| Shadowsocks 2022 | `shadowsocks.sh:10`；链接 `:79` | `to_sb.py:643` | 裸 TCP | 无 TLS | 否 | 已实现并验证 | 仅 aes-128/256、chacha20（`:26-31`）；`udp_over_tcp:true` 实测被 1.14.1 接受 |
| Hysteria2 | `hysteria2.sh:124`；链接 `:340` | `to_sb.py:663` | QUIC(h3) | TLS（+obfs salamander） | 否 | 已实现并验证 | `server_ports` 区间实测通过；**自签 pin 丢失**（§11-5） |
| TUIC v5 | `tuic.sh:52`；链接 `:120` | `to_sb.py:691` | QUIC(h3) | TLS | 否 | 已实现并验证 | `congestion_control` 枚举修正（`:72-79`）；`allow_insecure=1` 可被解析 |
| AnyTLS | `anytls.sh:187`；链接 `:288/290/292` | `to_sb.py:694` | 裸 TCP | TLS / **Reality** | 否 | TLS 形态已验证；**Reality 经链接被降级**（§11-2） | anytls inbound(check pass)、outbound(check pass)；链接实测丢 `pbk/sid` |
| NaiveProxy | `naive.sh:20`；链接 `:94`（`naive+https://`） | **不支持该 scheme**（`URI_RE:764` 无 naive） | h2 CONNECT | TLS | 否 | 服务端 inbound 已验证；**客户端 outbound 不可用**（cronet 缺失，实测 FATAL） | naive inbound check pass；`sing-box check` naive outbound → `cronet: library not found`；`lib.sh:2337-2346` 明确跳过校验 |
| ShadowTLS v3 | `shadowtls.sh:11`（双 inbound detour）；链接 `:60` | **不支持该 scheme**；JSON 产物可导入（2 outbounds + detour） | 裸 TCP | 伪装 TLS 握手 | 否 | 服务端已验证；客户端仅 JSON 路径 | 双 inbound check pass；`to_sb.py:764`、`client.sh:1207-1215`（detour 闭包） |
| Snell v5/v6 | `snell.sh:61/75/126`；链接 `:93-108` | `to_sb.py:605`（`_std_uri` snell 分支） | 裸 UDP/TCP | 无 TLS | 否 | 已实现并验证 | v5/v6 inbound、v4/v6 outbound（含 userkey）check pass；服务端 v5↔客户端 v4 |
| 端口转发 | `portforward.sh:28`（`direct` inbound + override） | 不经过客户端（服务端功能） | — | 无 | 否 | 已实现并验证 | `direct` inbound + route check pass |
| CDN 系列 | `cdn.sh:186` 渲染 location；`cdn_node.sh` 产 `.cdn.json/.yaml`；`cdn_apply.py` 插入 | 客户端用 `.cdn.*` 产物或域名链接 | ws/grpc/h2/httpupgrade | 真证书必需 | 是 | 已实现未验证（需 Cloudflare + nginx 实链） | `cdn.sh:19-25/66-76`；`cdn_config_supported` 需"真签证书" |
| 服务端出站（从链接） | `outbound.sh:566` `share_add` | `outbound_uri.py:710-724` | — | — | — | ss/vmess/vless/trojan/hy2/tuic/snell 可解析；**anytls 不支持** | 帮助文案 `outbound.sh:568` 也不列 snell（UI/实现漂移） |

### 5.1 服务端 ↔ 客户端 字段级不一致（逐个核对结果）

| 不一致点 | 服务端写什么 | 客户端读什么 | 后果 | 证据 |
|---|---|---|---|---|
| AnyTLS Reality | 链接带 `pbk`/`sid` | anytls 分支只读 `sni`/`insecure` | 导入成纯 TLS，必连不上 | `anytls.sh:288` / `to_sb.py:717-720` |
| HTTPUpgrade | `&type=httpupgrade` | 归入"写不出"闸门拒绝 | 0 节点 | `lib.sh:1008` / `to_sb.py:750` |
| naive / shadowtls scheme | `naive+https://`、`shadowtls://` | `URI_RE` 不含二者 | 整份判"未知" | `naive.sh:94`、`shadowtls.sh:60` / `to_sb.py:764` |
| 自签 pin | `pinSHA256=<hex>`（vless 连 insecure 都不写） | 无任何 pin/insecure 映射 | 严格校验失败 | `hysteria2.sh:341`、`trojan.sh:224`、`vless.sh:242` / `to_sb.py:699-720` |
| VLESS TLS flow | `$flow_link` 无条件拼（`:242`） | vless 分支读 `flow` | 一致（已修） | `to_sb.py:657-690` |
| Snell 版本 | 服务端 v5 ↔ 客户端 v4；v6↔v6 | snell 分支 `version` 原样 | 一致 | `snell.sh:93` / `to_sb.py:605-642` |

## 6. 菜单与调用链

主菜单（`src/sing-box.sh:151-201`）：

| 项 | 菜单→函数 | 脚本 | 配置写入 | 服务操作 |
|---|---|---|---|---|
| 1 | `core_menu:94` → `init_base:202` / `run_module core.sh` | `conf/core.sh` | `write_config 00-log.json/00-direct.json`（`sing-box.sh:206-212`） | `sb_restart`/`sb_reload`（`:216`） |
| 2 | `add_node_menu:261` → 12 个模块 | `conf/{reality,vless,vmess,trojan,shadowsocks,hysteria2,tuic,anytls,naive,shadowtls,snell,batch}.sh` | `SB_CONFIG_DIR/<proto>-NN.json`（各 `write_config`） | 模块内 `sb_check`+`sb_reload`（如 `reality.sh:127-133`） |
| 3 | `run_module share.sh`（`:191`） | `conf/share.sh` | 不写 config；`out/sb_client-all.json`（`share.sh:125`） | 调外部分享服务（`share_client.py`） |
| 4 | `net_menu:121` | `portforward.sh`/`dns.sh`/`ruleset.sh`/`outbound.sh` | `03-route.json`、`01-dns.json`、`02-rule-set.json`、`90-outbounds.json`（服务端出站） | 各自 `sb_reload` |
| 5 | `service_menu:29` | systemctl 直调 | — | start/stop/restart/status/`sb_fw_purge_orphans` |
| 6 | `check_all:66` | — | — | `sb_check`→`sb_restart`（`:75-78`） |
| 7 | `sb_journal 100`（`:193`） | — | — | `journalctl` |
| 8 | `list_configs:242` | — | — | 纯读 |
| 9 | `run_module artifacts.sh`（`:195`） | `conf/artifacts.sh` | 仅 `out/sb_client-all.yaml` | 无 |
| 10 | `run_module cdn.sh cdn_menu`（`:196`） | `cdn.sh`+`cdn_menu.sh` | nginx 站点片段（`cdn_apply.py`） | `nginx -t`/reload 由 `cdn_apply.py` 决定（`:1-30`） |
| 0 | `clear; exit 0`（`:197`） | — | — | — |

子菜单要点：节点菜单 0-13（`:263-273`，13=清空 `batch.sh wipe`）；服务菜单 0-6（`:31-37`）；网络 0-4（`:123-127`）；产物 0-11（`artifacts.sh:191-202`）；CDN 0-9（`cdn_menu.sh:4-16`）。

### 6.1 客户端菜单调用链（`client.sh:2313` 起，19 项）

| 项 | 函数 | 写入 | 服务操作 |
|---|---|---|---|
| 1 | `do_install:582` | `core/sing-box`、`/etc/systemd/system/sb-client.service` | `systemctl enable` |
| 2 | `do_init:687` | `conf/00-mixed.json`、`01-clash.json`、`02-dns.json`、`90-outbounds.json` | `do_service_install` + `do_start` |
| 3 | `add_node:1124` | `nodes/node-<tag>.{json,txt,meta}`、`subscriptions.json` | `apply_change:827` → `do_reload`/`do_start` |
| 4 | `add_local_proxy:1716` / `add_snell_manual:1634` | 同上 | `apply_change` |
| 5 | `subs_menu:1363` | `subscriptions.json`、`nodes/*` | 1)→`sub_update_one:1430`；2)`sub_delete_nodes:1570`；3)`sub_delete_one:1586`；4)`sub_update_all:1481`；5)`sub_backfill:1498` |
| 6 | `del_node_menu:1898`→`del_node:1922` | 删 `nodes/*` | `apply_change` |
| 7 | `del_all_nodes:1909` | 清空 `nodes/` | `apply_change` |
| 8 | `print_nodes:1874` | **不写**（注释明确避免 `regen_selector` 副作用，`:2385-2389`） | 无 |
| 9 | `update_node:1601` | 重拉 `.txt` 里的 http 源 | `apply_change` |
| 10-13 | `do_start:1931`/`do_stop:1953`/`do_restart:1964`/`do_status:1989` | — | systemd/进程 |
| 14 | `do_info:2037` | — | Clash API/WebUI |
| 15 | `check_menu:2078` | — | `cfg_check:462` |
| 16 | `settings_menu:2106` | `00-mixed.json`/`01-clash.json` | `apply_change` |
| 17 | `do_reload:1965` | — | 重启（sing-box 无热重载） |
| 18 | `do_uninstall:544` | 删目录/入口/unit | 停服 |
| 19 | `sub_menu:1074` | `share-state/sub-token`、`/etc/systemd/system/sb-client-sub.service` | 起 `sub_server.py` |

## 7. 配置生成与合并机制

| 项 | 事实 | 证据 |
|---|---|---|
| 服务端配置目录 | `/root/catmi/sing-box/config`（可 `SB_CONFIG_DIR` 覆盖） | `lib.sh:12-17` |
| 单节点分片 | 一节点一文件 `<proto>-NN.json`，`sing-box -C` 按顶层键合并 | `core.sh:125`（`-D $SB_ROOT -C $SB_CONFIG_DIR run`） |
| 固定分片 | `00-log.json`、`00-direct.json`、`00-http.json`、`01-dns.json`、`02-rule-set.json`、`03-route.json`（服务端）；`00-mixed.json`、`01-clash.json`、`02-dns.json`、`90-outbounds.json`（客户端） | `sing-box.sh:206-212`、`lib.sh:3348-3351`、`portforward.sh:12`、`client.sh:624-680/712` |
| 生成器入口 | 协议脚本 `add_config` → `write_config`（jq 语法校验 + `jq .` 落盘） | `lib.sh:2295-2304` |
| 是否全量重建 | **单节点文件不全量重建**（增量写/删）；**聚合产物全量重建**：`out/sb_client-all.json`（`share.sh:125`）、`conf/90-outbounds.json`（`client.sh:712`） | 同左 |
| 是否覆盖手工修改 | **会**：`90-outbounds.json` 每次 `regen_selector` 全量重写；`write_config` 整文件覆盖；`jq` 编辑型（dns/ruleset/outbound）保留其它字段 | `client.sh:712-826`、`lib.sh:2295` |
| 备份 | `backup_config config|kernel|all` → `backup/YYYYmmdd-HHMMSS`，仅保留最近 5 份；12 个协议脚本写盘前调用 | `lib.sh:2378-2389`、`reality.sh:126`、`vless.sh:198` |
| 回滚 | ①写后 `sb_check` 失败 → **删掉本次文件**（不是恢复旧版）；②`dns.sh`/`ruleset.sh` 编辑型有 `old` 快照 + 运行期失败回滚；③内核更新有二进制回滚 | `reality.sh:128-131`、`dns.sh:98-113`、`core.sh:160-186` |
| 校验命令 | `bash src/sing-box.sh check`（= `sing-box check -D $SB_ROOT -C $SB_CONFIG_DIR` + 逐个 `out/sb_client-*.json`） | `lib.sh:2307-2364` |
| 分享收口 | 节点增删后 `sb_regen_aggregate`（`lib.sh:2605`）→ `share.sh regen-aggregate` → `gen_full_profile` + `share_refresh_all` | `lib.sh:2605-2618`、`share.sh:691-700` |
| **PCC 不得直改的文件**（派生/生成物，手改会被覆盖或导致不一致） | `config/00-log.json`、`00-direct.json`、`00-http.json`、`01-dns.json`、`02-rule-set.json`、`03-route.json`、`config/<proto>-NN.json`（应由模块改） | 同上 |
| 同上（客户端） | `conf/90-outbounds.json`（`regen_selector` 全量重写）、`nodes/node-*.{json,txt,meta}`、`subscriptions.json`（`subs_put` 覆写）、`share-state/sub.json` | `client.sh:712/1788-1824/869` |
| 同上（out/） | `out/sb_client-<tag>.json/.yaml/.cdn.*`、`out/sb_client-all.json/.yaml`、`out/sb_share-<tag>.txt`、`out/sb_links-all.txt`、`out/sb_meta-<tag>.json`、`out/reality-keys.json` | `reality.sh:178-180`、`share.sh:125`、`hysteria2.sh:372` |
| 同上（系统侧） | `/etc/systemd/system/{sing-box,sb-client,sb-client-sub}.service`、`/etc/sb-client.env`、nginx 站点片段（带标记块，`cdn_apply.py`） | `core.sh:118-136`、`client.sh:426-449/932-953`、`cdn_apply.py:1-30` |
| 同上（防火墙台账） | `$SB_ROOT/.fw-ports`、`.fw-closed-ports`（`install.sh` 也写同一份） | `lib.sh:2702`、`fw_apply.sh:1-20`、`install.sh:30-34` |

### 7.1 合并语义与已知陷阱（决定"能不能手改"）

| 陷阱 | 事实 | 证据 |
|---|---|---|
| 按顶层键覆盖 | `sing-box -C` 对同名**顶层键**后者覆盖前者，不做深合并 | `client.sh:883-886` 注释、`lib.sh:3266`（`sub.json` 同语义） |
| `route` 只能写在一个片段 | 分片各写一个 `route` 会互相整段冲掉（实测 rules 变 0 条） | `client.sh:810-820` 注释 |
| `default_domain_resolver` 必须是引用 | 只能引用 `dns.servers` 里的 `tag`，不能内联 | `client.sh:812-818` |
| 文件名顺序不稳 | 合并顺序随文件名变动，不能靠"放在前面"解决冲突 → 因此把 `route` 收到单一文件 | `client.sh:819-820` |
| rule-set 鸡生蛋 | `01-dns.json` 引用 tag 而 `02-rule-set.json` 未定义 → 一切写盘全回滚；已改为按 tag 幂等补齐 | `lib.sh:3332-3346` |
| 1.14.6+ 显式 direct | 路由引用的 `direct` 出站必须显式存在，否则 FATAL | `client.sh:734-741`、`sub_server.py:118-124` |
| 服务端 `-D/-C` | 运行与校验必须同一组参数（`-D $SB_ROOT -C $SB_CONFIG_DIR`），否则证书/规则路径解析漂移 | `core.sh:125`、`lib.sh:2313` |

## 8. 更新与运行机制

| 项 | 事实 | 证据 |
|---|---|---|
| 服务端 unit | `/etc/systemd/system/sing-box.service`，`ExecStart=$SB_BIN -D $SB_ROOT -C $SB_CONFIG_DIR run`，`ExecReload=/bin/kill -HUP`，`AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW`，`LimitNOFILE=65536` | `core.sh:118-136` |
| 客户端 unit | `/etc/systemd/system/sb-client.service`，`ExecStart=$CLIENT_BIN run -D $CLIENT_CONF -C $CLIENT_CONF`，`LimitNOFILE=1048576` | `client.sh:426-449` |
| LAN 分發 unit | `/etc/systemd/system/sb-client-sub.service`，`ExecStart=python3 sub_server.py --port --token-file --config-dir` | `client.sh:932-953` |
| **热重载真相** | sing-box **不支持 SIGHUP**，`systemctl reload` 返回 0 但配置不生效；`sb_reload` 因此强制 `restart` | `lib.sh:2988-3010`（含实测记录）；unit 里的 `ExecReload` 是历史残留（§11-9） |
| 二进制路径 | 服务端 `$SB_ROOT/sing-box`（`lib.sh:16`）；客户端 `$CLIENT_ROOT/core/sing-box`（`client.sh:275`） | 同左 |
| 客户端内核来源 | `do_install` 从 GitHub releases 下载 tar.gz 并解到 `core/` | `client.sh:582-615` |
| VERSION 机制 | `VERSION`= `src/` 内容 sha1 前 12 位；`install.sh` 只比 `VERSION` 文件字节，相同即"已最新"（不拉 git） | `tools/gen_version.sh:5-9`、`install.sh:188-196` |
| 更新流程（脚本） | `fetch_soft`/`fetch`：有 `.git` 则 `fetch+reset --hard`，否则整包 / clone 到 `$SRV_ROOT/src-upstream`，再 `rsync_files` 覆盖 `conf/`+`sing-box.sh`+`VERSION` | `install.sh:123-149`、`:164-170`、`:184-249` |
| 更新流程（内核） | `do_update`：查最新 stable → 下载 → 新内核 `check` 现有配置 → 停服 → 换二进制 → 起服 → 失败回滚 | `core.sh:141-188` |
| 更新流程（面板内） | `core_menu → 6) update_scripts`：`git -C src-upstream fetch` + `reset --hard` + 拷 `src/sing-box.sh`、`src/conf/` | `sing-box.sh:82-100` |
| 版本查询 | GitHub API `releases/latest`，403 时退回 `releases/latest` 重定向 | `core.sh:48-57` |

## 9. 非交互式调用能力

| 入口 | argv | 环境变量 | 输出 | 退出码 | 幂等性 |
|---|---|---|---|---|---|
| `src/sing-box.sh` | `init\|check\|reload\|restart\|status\|list\|node\|batch\|artifacts\|menu`（`:306-320`） | `SB_ROOT/SB_CONFIG_DIR/SB_OUT_DIR/SB_BIN/SB_SERVICE` | 人读文本→**stderr** | 透传（`:322`）；但未知子命令 **exit 0**（§11-7） | `init` 幂等（`:204-214` 只在文件缺失时写）；`check` 纯读 |
| `conf/core.sh` | `install [ver]\|install-pre\|update\|status\|service\|uninstall` | 同上 | 文本 | 分支返回值 | `update` 已最新则跳过并 exit 0 |
| `conf/<proto>.sh` | `add\|list\|del\|check` | `SB_BATCH*`、`SB_PRESET_*` | 文本 | 分支返回值 | `list`/`check` 幂等；`add` 每次新增 |
| `conf/batch.sh` | `wipe\|main`（`:832-836`） | `SB_NONINTERACTIVE=1`、`SB_BATCH_PORT_START/END`、`SB_BATCH_CERT{,_CRT,_KEY,_DOMAIN}`、`SB_BATCH_CDN{,_DOMAIN}`、`SB_BATCH_TRANSPORT`、`SB_BATCH_MUX{,_PROFILE}`、`SB_BATCH_HOP`、`SB_BATCH_OVERWRITE`、`SB_BATCH_ANSWERS`、`SB_LISTEN_ADDR`、`SB_SERVER_ADDR`、`SB_NO_RELOAD` | 文本 | — | 已有节点默认跳过；`SB_BATCH_OVERWRITE=1` 覆盖（`:807-825`） |
| `conf/share.sh` | `create <tag> [max] [ttl]`、`create-all`、`create-yaml`、`regen-aggregate`、`list`、`check`、`revoke-tag`、`del`、`toggle`、`regen` | `SHARE_PROVIDER`、`SHARE_ETC`、`SHARE_SERVICE_INSTALL_URL` | 文本/JSON（`share_client.py`） | 分支返回值 | `create` 非幂等（每次新 token）；`regen-aggregate` 幂等 |
| `conf/artifacts.sh` | `json\|yaml\|share\|all\|links\|merged\|share-yaml\|single\|path` | — | 文本 | — | 幂等 |
| `conf/cdn.sh` | `nginx\|certs\|nodes\|artifacts\|remove` | — | 文本 | — | `cdn_apply.py` 幂等（标记块替换） |
| `conf/uninstall.sh` | `--force` | `SB_ROOT` | 文本 | 分支返回值 | 非幂等（删除） |
| `src/client/client.sh` | `install\|uninstall\|init\|add <url>\|list\|del <tag>\|update\|check\|start\|stop\|restart\|reload\|status\|service\|settings\|install-ui\|info`（`:2409-2423`） | `CLIENT_ROOT`、`CLIENT_BIN`、`CLIENT_CONF`、`SB_SUBS_PREFIX`、`DNS_*`、`PORT_*`、`BIND_LAN`、`/etc/sb-client.env` | 文本（stderr 为主） | 0/1 | `init` 覆写片段（幂等）；`add` 非幂等但按前缀去重 |
| `src/client/to_sb.py` | `<file> [--prefix P] [--compat-report R]`（`:936-975`） | — | **stdout=JSON**，stderr=报告 | `0` 有节点 / `1` 0 节点 / `2` 用法 | 纯函数 |
| `src/client/sub_server.py` | `--port --token-file --config-dir`（`:352-360`） | — | HTTP | `1`=token 空/目录不存在 | 长驻服务 |
| `kctl.sh` | 见 §10 | `SINGBOX_ROOT`、`KCTL_ROLE`、`CLIENT_ROOT` | **stdout=JSON**（`--json`） | 0/1/2/3/4/5/6/7/8（`:21`） | `client remove` 声明幂等（`:378-382`） |
| JSON 输出覆盖 | **仅 `kctl.sh`**。其余全部人读文本；`share_client.py`/`outbound_uri.py` 是内部 JSON，不作为对外契约 | — | — | — | — |

### 9.1 实测记录（2026-12-04）

| 调用 | 结果 | 结论 |
|---|---|---|
| `SINGBOX_ROOT=<repo> bash kctl.sh version --json` | `{"ok":true,...,"project_version":"63f7afcfa0e3","core_version":"unknown"}`，rc=0 | 版本来自 `VERSION` 文件而非 HEAD（§11-1） |
| `bash kctl.sh capabilities --json` | `role:"unknown"`、`client.*:supported true`、`client.import.modes:["url","file"]`、`server.node.create:false`，rc=0 | 与实现矛盾（§10） |
| `to_sb.py <vless reality 链接>` | `格式=share-uri 共=1 成功=1`，`tls.reality` 完整 | VLESS/Reality 链路一致 |
| `to_sb.py <vless httpupgrade 链接>` | `成功=0 跳过=1`，原因"不会写 transport 'httpupgrade'" | §11-3 |
| `to_sb.py <anytls reality 链接>` | `成功=1`，`tls` **无 reality** | §11-2 |
| `to_sb.py <naive+https / shadowtls 链接>` | `格式=未知 共=0` | §11-4 |
| `sing-box check` 对 12 类服务端 inbound 同形 JSON | 全部通过（reality 用真实 keypair） | 服务端生成逻辑可信 |
| `sing-box check` 对 naive 出站 | `FATAL ... cronet: library not found` | naive 客户端产物不可用（1.14.1 官方版） |

## 10. kctl.sh 状态

| 项 | 事实 | 证据 |
|---|---|---|
| 实际行数 | **506**（`wc -l` 实测，非文档声称） | `wc -l kctl.sh` |
| 定位 | 自述"薄适配层：不实现协议生成/配置合并/证书逻辑，可随时删除" | `:1-8` |
| 调用的原生脚本/函数 | `sing-box.sh`（存在性判定）、`src/client/client.sh`（`add`/`check`/`apply`）、`systemctl`、`VERSION`、`config/*.json`、`nodes/node-*.json`、`subscriptions.json`；**不 source `lib.sh`**（bash 函数一个也没复用） | `:128-131`、`:270-271`、`:411`、`:437-438`、`:256-257` |
| 新写逻辑（非薄） | ①JSON 信封 + `_human` 渲染（`:55-112`）；②`cmd_client_list` 自建 python 重新推导订阅↔节点映射（`:239-277`）；③`cmd_client_remove` 自建 python 删节点+重写 `subscriptions.json`（`:362-393`）；④`cmd_client_import` 自建前缀推导（`:264-266`）；⑤`cmd_status` 节点计数（`:196-206`）；⑥`detect_role`/`bin_path` | 同左 |
| 重复实现 | ③ ≈ `client.sh:1586 sub_delete_one`（但**不做 `regen_selector`、不 `apply_change`**）；④ ≈ `client.sh:1825 subs_guess_prefix`（算法不同：kctl 取主机名首段去端口，client 取 `*.*.*` 第二段）；⑤ ≈ `client.sh:522 node_count`（算法不同，见下） | `:266` vs `client.sh:1825-1839` |
| 计数语义错误 | 服务端 `node_count = ls config/*.json \| wc -l`，把 `00-log/00-direct/00-http/01-dns/02-rule-set/03-route` 全算成节点；`server nodes` 只排除 `00-` 前缀，仍会把 `01-dns` 等当节点（`protocol` 为空） | `:203`、`:417-431` |
| 配置安全风险 | ①`CLIENT_ROOT_DIR` 回退到 `ROOT`（`:128-131`）：在**源码目录**运行 kctl 时 `ROOT=仓库`，`client import` 会把 `nodes/`、`share-state/`、`conf/90-outbounds.json` 写进仓库；②`cmd_client_remove` 无锁改写 `subscriptions.json`（`.kctl-tmp` + `os.replace`），与面板并发写无互斥（对比 `share.sh:17` 有 `.share.lock`）；③`/tmp/.kctl-*.$$` 明文中间文件，多用户机器可预测 | 同左 |
| capabilities 声明 | `role`、`commands{version,status,capabilities,client.list,client.import,client.remove,server.nodes,server.node.create(unsupported),service.control}`、`prefix{client:SB_SUBS_PREFIX,server:SB_SERVER_NAME}`、`client_root`；`schema=1`，`since=1` | 实跑 `kctl.sh capabilities --json`、`:170-192` |
| **是否声明 isolated** | **否**。全文件无 `isolated` 键（`grep -n isolated kctl.sh` 0 命中）；也没有 `dry_run`、`requires_root`、`mutating` 之类写操作声明 | 同左 |
| 与实现矛盾 | ①`client.import.modes=["url","file"]`，但 `--file` 被明确 `UNSUPPORTED` 拒绝（`:237-244`）；②`client.*` 只要 `src/client/client.sh` 存在就 `supported:true`，与"是否装了客户端"无关（`:166-168`）；③头部用法写了 `--file`（`:14`）；④派发接受 `client check\|apply`（`:489-490`），capabilities 里没有这两项，且 **`client.sh` 根本没有 `apply` 子命令** → `kctl client apply` 恒失败（§11-6） | 同左 |
| 参数健壮性 | `--url` 只给键不给值 → `shift 2` 越界失败、`$1` 不变 → **死循环**；`--prefix`/`--source-id` 同构 | `:287-290` |

### 10.1 命令 → 原生调用 → 写入物

| kctl 命令 | 实际调用 | 读 | 写 |
|---|---|---|---|
| `version` | 无（直读 `VERSION`）+ `sing-box version` | `VERSION` | — |
| `capabilities` | 无（仅 `[[ -f ]]` 探测） | `client.sh`/`sing-box.sh` 存在性 | — |
| `status` | `systemctl is-active/is-enabled` | `nodes/node-*.json` 或 `config/*.json` | — |
| `client list` | 内联 python | `subscriptions.json`、`nodes/*.meta` | — |
| `client import` | `bash client.sh add <url>`（`SB_SUBS_PREFIX`） | — | 由 client.sh 决定（`nodes/`、`subscriptions.json`、`90-outbounds.json`） |
| `client remove` | 内联 python（**不调 client.sh**） | `subscriptions.json` | 删 `nodes/node-<prefix>*`，重写 `subscriptions.json`（不重建 90-outbounds，§11-6） |
| `client check` | `bash client.sh check` | 全部 `conf/*.json` | — |
| `client apply` | `bash client.sh apply` → **子命令不存在** | — | 失败 |
| `server nodes` | 内联 python | `config/*.json`（含非节点分片） | — |
| `server node` | 无 | — | 返回 `UNSUPPORTED`（自带说明） |
| `service *` | `systemctl` | — | — |

## 11. 已确认的问题

| # | 现象 | 位置 | 影响 | 证据 |
|---|---|---|---|---|
| 1 | `VERSION` 与 `src/` 实际内容不符：文件 `63f7afcfa0e3`，实测 `7cb1ed5ef45a`（`c5bc554..HEAD` 有 6 个改 `src/` 的提交，`VERSION` 只在 `c5bc554` 更新过） | `VERSION`、`tools/gen_version.sh:5-9`、`install.sh:188-196` | 已装机器每次进面板都判"已是最新"并 `return 10`，**热更新链断死**（snell/分享/mihomo YAML 等新功能永远拉不到），而界面显示"当前已是最新版本" | 手工按同公式计算 vs `cat VERSION`；`git log --oneline -- VERSION` |
| 2 | AnyTLS+Reality 分享链接被客户端导成**纯 TLS**：`anytls.sh:288` 发 `pbk/sid`，`to_sb.py` 的 anytls 分支只读 `sni/insecure`（`:717-720`），`pbk/sid` 被丢 | `anytls.sh:288` vs `to_sb.py:717-720` | 节点导入后**必然连不上**，但报告 `成功=1 跳过=0`，用户看不出问题（预置 ③④ 两个方案全中） | 实测 `to_sb.py` 输出：`tls` 只有 `enabled/server_name`，无 `reality` |
| 3 | HTTPUpgrade 传输服务端能建、链接能发，客户端转换器**明确拒绝** | `lib.sh:941/958/1008`（服务端）、`to_sb.py:189/260/750` | 本仓库自己的 httpupgrade 节点经单节点链接导入 → `成功=0 跳过=1`，0 节点；仅 JSON 产物路径可用 | 实测链接：`本转换器不会写 transport 'httpupgrade'` |
| 4 | `naive+https://` 与 `shadowtls://` 不在 `URI_RE`，整份文件判"未知格式" | `to_sb.py:764`、`naive.sh:94`、`shadowtls.sh:60` | 两类节点的**单节点分享链接完全不可导入**（不是"跳过 1 条"，是格式识别失败 → 0 节点）；`naive+https` 只有 mihomo 侧语义 | 实测：`格式=未知 共=0` |
| 5 | 自签证书的 pin / insecure 在链接→客户端路径上丢失：`to_sb.py` 全文件**无** `pinSHA256`/`certificate_public_key_sha256` 处理（grep 0 命中）；`vless.sh:242` 的自签链接连 `insecure` 都不写（同函数 `:237` 的 JSON 却写 `"insecure": true`） | `vless.sh:237` vs `:242`；`hysteria2.sh:341`；`trojan.sh:224`；`to_sb.py:699-720` | 自签节点的单节点链接导入后严格校验 TLS → 连不上；vless 尤其严重（链接与自家产物自相矛盾） | grep + 实测 vless/hy2 链接输出无 pin/insecure |
| 6 | `kctl client apply` 调用了不存在的子命令；`client remove` 不重建聚合 | `kctl.sh:437-438` vs `client.sh:2409-2423`；`kctl.sh:362-393` vs `client.sh:1586-1599` | `apply` 恒 `INTERNAL` 失败；`remove` 后 `conf/90-outbounds.json` 仍含已删节点（内核启动即加载幽灵节点），需人工跑 `client.sh` 触发 `regen_selector` | `client.sh` case 分支无 `apply`，落到 `*) ... exit 1` |
| 7 | `sing-box.sh` CLI 透传多传了子命令名；未知子命令 exit 0 | `src/sing-box.sh:317`（`run_module artifacts.sh "$@"`，`$1` 仍是 `artifacts`）、`:319-320` | `sing-box.sh artifacts json` 落到 `artifacts.sh` 的 `*) show_menu` → 变成交互菜单（自动化卡死）；拼错子命令时退出码 0，被调用方误判成功 | `artifacts.sh:236-247` 的 case 无 `artifacts` 分支 |
| 8 | 服务端"从分享链接加出站"不支持 anytls（客户端支持），且帮助文案与实际解析器不一致 | `outbound_uri.py:710-724`、`outbound.sh:568` | 客户端能吃的 anytls 链接，服务端出站吃不了；snell 解析器存在但 UI 不列 | `SUPPORTED_SCHEMES` 8 项无 anytls；`PARSERS` 有 snell |
| 9 | unit 里的 `ExecReload=/bin/kill -HUP` 与"sing-box 不支持 SIGHUP"并存 | `core.sh:125`、`client.sh:440` vs `lib.sh:2988-3005` | 任何人（含 PCC）执行 `systemctl reload sing-box` 得到 exit 0 而配置**未生效**；代码已改成 restart，但 unit 仍留着诱导入口 | 同左 |
| 10 | 文档/注释与代码不符三处：`uninstall.sh` 宣称 `--wipe` 但只实现 `--force`；README 宣称 `install.sh update` 但 `MODE` 无 update 分支；`trojan.sh:20` 注释称"Reality = TLS enabled false"而实际 `tls.enabled=true` | `uninstall.sh:5` vs `:264`；`README.md:47` vs `install.sh:486-492`；`trojan.sh:20` vs `:155` | `--wipe` 静默不做（用户以为数据已删）；`install.sh update` 在未装服务的机器上 `die "无效选项"` exit 1 | 同左 |
| 11 | README 称"35 个预置方案"，实际 **37**（vless 9 + vmess 8 + trojan 7 + anytls 4 + ss 3 + hy2 2 + tuic 2 + naive 2） | `README.md:7/114` vs `lib.sh:1675-1731` | 文档计数错误（同表内各行相加本身即 37） | 解析 `SB_PRESETS` 数组实测计数 |
| 12 | 分享能力依赖**仓库外**的 `proxy-share-service`，`ensure` 直接下载并 `bash` 执行远程安装脚本（无校验和） | `share_client.py:177-190`、`:70-73` | 分享功能不可在本仓库内验证/复现；供应链面（远程脚本以 root 执行）；卸载不清理该服务（`uninstall.sh:12-14` 明示） | 同左 |
| 13 | ShadowTLS 内层 SS 固定用 `listen_port+1`，无占用/冲突检查 | `shadowtls.sh:32-47`（`:36` `$((listen_port+1))`） | 若 +1 恰被其它 inbound 占用，`sing-box check` 不报（bind 只在运行期），表现为该节点或另一节点启动失败 | 同左 |
| 14 | 死代码：`sys_info`、`client_info_menu` 定义后**从无调用**；`shadowsocks.sh:17-19` 的 `arch=armv6` + `[[ "x86" == "$arch" ]]` 恒假分支 | `src/sing-box.sh:142/247`（grep 仅定义）；`shadowsocks.sh:17-19` | 维护噪音；`shadowsocks.sh` 的 arch 死代码容易误导后续改动 | `grep -rn "client_info_menu\|sys_info"` 仅 2 处定义 |
| 15 | `install.sh` 自带一份 `open_port`，与 `lib.sh:2709` 的防火墙抽象**分叉**：`install.sh` 版只放行 tcp、只认 ufw/firewalld/iptables，**没有 nft 分支**，却写同一份 `.fw-ports` 台账 | `install.sh:28-48` vs `lib.sh:2709-2760`（nft 分支） | 纯 nft 主机上安装期放行的端口可能只落到 iptables（nft 原生规则不可见）；且两套实现会长久漂移 | 同左（`install.sh:27` 注释自认"自带一份"） |
| 16 | `share.sh` 在**顶层**执行 `mkdir -p "$SB_ROOT/share/shares"` + `touch .share.lock`，被 source/每次调用都产生副作用 | `share.sh:14-17` | 存储已迁到公共服务，本地目录纯属遗留；任何 `bash share.sh …`（含只读 `list`/`check`）都会在 `$SB_ROOT` 下建目录，`check` 不是纯读 | 同左 |
| 17 | `client.sh list` 子命令读操作里调用 `regen_selector`（写 `90-outbounds.json`），而菜单项 8 恰恰用注释禁止了同一行为 | `client.sh:2411` vs `:2385-2389` | `client.sh list` 变成写操作：只读巡检会重写配置并留下"配置已变、运行实例未变"的中间态 | 同左 |

## 12. 未证实的问题（一律 未核实）

| # | 说法 | 为什么无法证实 | 复现所需条件 |
|---|---|---|---|
| 1 | AnyTLS / Hysteria2 / TUIC 真机连通性（README 多处"8/8、3/3 实测"） | 文档声称，代码证据为 `anytls.sh:212-221` 注释；本次只做离线 `check`，**未建立真实连接** | 两台机器（一端服务端一端内核客户端）+ 防火墙放行 + 真实证书；`nc/curl` 或用 sing-box 客户端拨测 |
| 2 | AnyTLS 的 ALPN 是否必需（注释称"与 ALPN 无关"） | 同上，需要真实握手对比 4 种 alpn 组合 | 同 #1，分别删/加 `alpn` 各测 |
| 3 | ShadowTLS 内层端口 +1 冲突是否真会发生 | `check` 不做 bind；需要同机多节点且端口相邻命中 | 连续建 2 个 shadowtls 且第二个 `listen_port` = 第一个+1（可手工写配置复现） |
| 4 | naive 客户端产物在"带 cronet 的内核"上可用性 | 本机 1.14.1 官方版无 cronet（实测 outbound `FATAL cronet: library not found`）；带 cronet 的自编译内核不存在 | 自编译 `with_naive_outbound + cronet` 的 sing-box，`check`/实连各一次 |
| 5 | 内核 ECH（hysteria2/tuic/anytls）在 1.14.2 的具体行为 | 需真 `generate ech-keypair` 的 PEM 与真实 TLS 连接；本次未生成 ECH 配置 | `sing-box generate ech-keypair <域>` → 内联到产物 → 实连 |
| 6 | brutal（tcp-brutal 模块）可用性（README 称"模块基本不存在"） | 需加载 out-of-tree 内核模块；本环境无 | `modprobe tcp_brutal` + 开 `multiplex.brutal` 实测 |
| 7 | CDN 实链（Cloudflare → nginx → sing-box 双层 TLS）可用性 | 需要真实域名、Cloudflare 代理、nginx 站点；本环境无 | 按 `cdn.sh:100-140` 插入 location + CF 橙云 + 客户端连域名 |
| 8 | 分享服务 max_uses/TTL 的"先扣后发 + 双层互斥"原子语义 | 服务实现不在本仓库（外部项目），`share_client.py` 只是 HTTP 客户端 | 部署 `proxy-share-service` 后并发拉取同一 token 计数 |
| 9 | `kctl.sh` 与 PCC 的实际集成状态（是否被外部调用方采用） | 仓库内无调用方、无约定文档；capabilities 自述 schema=1 无对照实现 | 需要 PCC 侧代码或运行日志 |
| 10 | 面板与 `kctl.sh` 并发写 `subscriptions.json` 的实际后果 | 需要并发复现（kctl 无锁，面板 `subs_put` 也非原子） | 双进程同时 `subs_put`/`cmd_client_remove`，检查丢记录概率 |
| 11 | `to_sb.py` 对 mihomo YAML 中 `httpupgrade` 的判定（`v2ray-http-upgrade`）是否覆盖所有厂商写法 | 只静态读了 `transport_from_clash:254-298`，未拿真实订阅样本 | 收集 3 家订阅的 httpupgrade 写法逐个跑 |
| 12 | `sing-box.sh node` / `batch` 子命令在真实 TTY 下的行为 | 会进入交互菜单，本次不允许进入面板（只读约束） | 交互式终端执行 |

## 13. 当前不建议修改的稳定模块

| 模块 | 理由 |
|---|---|
| `lib.sh` 地址族/证书/传输抽象（`:216-1060`、`:3112-3245`） | 被 12 个协议脚本共同调用；含大量"实测踩坑"注释与幂等守卫；改一处会同时影响全部协议（尤其 `sb_transport_json_*` 与 `sb_transport_link_params` 三处必须同步） |
| `sb_check` + `sb_check_client_artifacts`（`:2307-2364`） | 唯一闸门：写盘后必过；naive/cronet 的"跳过但不误杀"逻辑精细，改动易变成"任何协议都建不出来"或"坏产物静默进订阅" |
| `share.sh regen-aggregate` 收口点（`:691-700`） | 24 处调用依赖它；顺序（先重建聚合再刷新内容）不能反，注释已说明反了会"刷新成功但没变化" |
| `to_mihomo.py`（438 行） | 跨内核 YAML 唯一真源，含 snell userkey/mihomo 能力差异判定（`:157-163`）、httpupgrade 映射（`:300-304`）；改了要重跑 3 家内核 |
| 客户端 `regen_selector`（`client.sh:712-826`） | 全量重建 `90-outbounds.json`；`direct` 出站补齐、`default_domain_resolver`、route 合并三坑都在注释里固化；改错直接"配置检查 FATAL" |
| `close_node_port` / `fw_detect_backend` / SSH 保护（`lib.sh:2402-2960`） | 删端口涉及失联风险；`22/80/443/3306…` 白名单与 `.fw-ports` 台账是防误删的核心，动它等于拿 SSH 连通性冒险 |
| `batch.sh` 的 `read` 覆写与覆盖/回滚（`lib.sh:3273-3311`、`batch.sh:90-198`） | 事故复盘产物（连续 32 次空读取强制退出、逐协议清理）；重写极易回到"批量把旧节点产物堆在 out/"的老状态 |
| `client.sh add_node` 的 detour 闭包与前缀去重（`:1124-1345`） | 直接决定 shadowtls 双 outbound 是否能连、订阅分组是否错乱；注释记录了两次真实事故（假 tag 拆词、前缀扫全量取错） |

---

**自证**：本次分析仅读取 `git ls-files` 内的 45 个文件；唯一写操作是 `/tmp/kb/cores-sing-box.md`、`/tmp/kb/matrix-sing-box.md` 与 `/tmp/kb/sbx/` 下的临时校验样本。仓库 `git status --porcelain` 为空。

---

## 14. 主 Agent 复核记录（2026-12-04）

独立抽查了本档案中最影响外部判断的几处，全部复现：

| 抽查项 | 结论 | 复核方式 |
|---|---|---|
| `VERSION` 与 `src/` 实际内容不符 → 热更新链断死 | ✅ 成立 | `cat VERSION` = `63f7afcfa0e3`；`find src -type f \| sort \| xargs cat \| sha1sum` = `7cb1ed5ef45a…` |
| `kctl.sh` 服务端节点计数把固定分片算成节点 | ✅ 成立 | `kctl.sh:203` `nodes="$(ls "$ROOT"/config/*.json \| wc -l)"`，`00-log/00-direct/00-http/01-dns/02-rule-set/03-route` 全被计入 |
| `kctl client apply` 调用不存在的子命令 | ✅ 成立 | `kctl.sh:490` 派发 `apply`，`src/client/client.sh:2409-2423` 的分支表无 `apply` → 落到 `*)` 退出 1 |
| `to_sb.py` 完全无 `pinSHA256` / 证书公钥钉扎处理 | ✅ 成立 | `grep -ci 'pinsha256\|certificate_public_key' src/client/to_sb.py` = 0 |
| HTTPUpgrade 被转换器明确拒绝 | ✅ 成立 | `to_sb.py:32/260/273/750` 明写"写不出来的传输：xhttp / mkcp / httpupgrade … 绝不静默当 tcp" |
| `naive+https://` / `shadowtls://` 不在 `URI_RE` | ✅ 成立 | `to_sb.py:764` 正则只含 `vmess\|vless\|trojan\|ss\|socks5?\|http\|hysteria2\|hy2\|tuic\|anytls\|snell` |
| AnyTLS 的 reality 参数（`pbk`/`sid`）不被解析 | ✅ 成立 | `to_sb.py:717-720` 的 `anytls` 分支只写 `server_name` + `insecure` |
| 前缀逻辑仅在「转换分支」内（K2 根因） | ✅ 成立（且本档案给出了比旧报告更完整的因果） | `client.sh:1157` 的 `if ! sing-box check …` 分支内才取 `SB_SUBS_PREFIX` 并 `to_sb.py --prefix`；**但原生分支末尾仍会登记订阅**，前缀由"从 tag 首段猜"得出（`:1316-1336`）→ 两台服务器都得到 `SB` 这个前缀，后一次登记覆盖前一次，且 `node-SB-*` 通配删除会连带删掉另一台的节点 |
