# Xray Core 技术档案

```text
项目：xray--core
仓库：https://github.com/mi1314cat/xray--core
核验分支：main
核验 commit：38ac5fee87dfcf806765b5df1fa514d344e5e199
最后核验：2026-12-04
档案状态：已核验（静态代码为主；未在目标机执行任何脚本）
注意：本项目含一个独立的客户端子项目 Client/（xbd），服务端与客户端是两套体系
```

> 四内核档案之一。跨内核对比见 `../capabilities/`；PCC 对接见 `../pcc/integration.md`。


## 0. 元信息表

| 项 | 值 | 核验命令/依据 |
|---|---|---|
| 仓库 | `/root/deepseek/kernel-projects/xray--core` | — |
| 分支 | `main` | `git branch --show-current` |
| HEAD SHA | `38ac5fee87dfcf806765b5df1fa514d344e5e199`（短 `38ac5fe`） | `git rev-parse HEAD` |
| HEAD 提交 | `feat(cli): register imported subscriptions so sources stay separable` | `git show --stat 38ac5fe` |
| 文件数 | **156** | `git ls-files \| wc -l` = `find . -path ./.git -prune -o -type f -print \| wc -l` = 156 |
| 总行数 | **72949** | `git ls-files -z \| xargs -0 wc -l \| tail -1` |
| 核验日期 | 2026-12-04 | — |
| 核验方式 | 只读静态审阅：`read`/`grep`/`git log`/`git show`/`tar tzf`（解包到 `/tmp`）。**未**执行 `install.sh`、任何 `conf/*.sh`、任何 `systemctl`、任何 `git commit/push/checkout/stash` | — |
| 工作区状态 | `git status --porcelain` 输出为空 | 结束时复核 |
| 版本号 | 根 `VERSION`=3.0.1；`Client/VERSION`=2.8.17 | `cat VERSION Client/VERSION` |

> 计数口径说明：`tools/check_libs.sh` 单文件 7874 行，占总行数 10.8%；`Client/xbd-client.tar.gz`（1028–1246 行按 wc 计）为**二进制发布包**被提交进 git，会污染行数统计。

---

## 1. 目录结构与职责

| 路径 | 实际用途（代码证据） |
|---|---|
| `install.sh`(688) | 唯一引导器：角色参数 `server/client/uninstall/update-panel/panel-rollback/panel-status/--status`（`install.sh:640-686`）。**只取面板与卸载脚本，不铺 `conf/`**（`_get` 调用点仅 508/548/590/603 行） |
| `xray-panel.sh`(1088) | 服务端 SSH 面板本体（主菜单 12 项，`xray-panel.sh:537` `show_menu`） |
| `uninstall_xray.sh`(?) | 服务端卸载，`--keep-data` 保留 `conf/`+`out/`（`install.sh:596-601` 传参） |
| `bin/xray_install.sh`(688) | 内核二进制安装/更新/回退 + `conf/00-base.json` + `xrayls.service`（`gen_unit:402`） |
| `conf/` | **节点/功能脚本集合**：每个协议一个独立脚本，写自己的片段 JSON |
| `conf/lib/` | 共享库（.sh 交互层 + .py 生成层）。⚠️ **不存在 `conf/lib.sh` 这个文件**（`find . -name lib.sh` 无结果），任务书中的 `conf/lib.sh` 实为目录 `conf/lib/` |
| `unused/` | **空占位**：仅 `.gitkeep`（1 字节）。无任何待清理代码 |
| `bin/` | 仅 `xray_install.sh` 一个文件。不含 xray 二进制 |
| `tools/` | 自检/测试/运维工具，**多数可非交互调用**（见 §9） |
| `docs/` | 设计/审计/对照文档，与代码存在已核实的偏差（见 §11） |
| `Client/` | 独立的**客户端管理项目**（自带 VERSION 2.8.17、自己的 systemd 单元、自己的发布压缩包） |
| `Client/bin/xbd`(24) | 24 行纯转发壳：`. lib/core.sh; . lib/actions.sh; xbd_main "$@"` |
| `Client/lib/` | 客户端业务层（`actions.sh` 3930、`node.py` 1526、`genconfig.py` 1420、`subs.py` 503、`web/panel.py` 4012） |
| `Client/xbd-client.tar.gz/.tar.xz` | **发布产物已入库**；已校验 `.gz` 的 sha256 与 `.sha256` 文件一致，且包内 `lib/actions.sh`、`lib/subs.py`、`lib/node.py`、`bin/xbd`、`VERSION` 与源码 **逐字节相同**（`cmp -s` 全 SAME） |
| `xargo.sh`(?) | 早期 Argo（Cloudflare Tunnel）安装/引导脚本，**不在主菜单调用链上**：`xray-panel.sh` 内无任何 `xargo` 引用 |

`xargo.sh` 结论：属于历史遗留的独立入口，主面板走的是 `conf/GDargo.sh`（固定 Argo）与 `conf/lsargo.sh`（临时 Argo）；`xargo.sh` 未被 `install.sh`/`xray-panel.sh`/`conf/*` 任一脚本引用。

---

## 2. 核心脚本说明

| 脚本 | 行数 | 职责 | 关键入口 |
|---|---|---|---|
| `install.sh` | 688 | 引导/面板自更新/回退/卸载分发 | `run_server:463`、`panel_autoupdate:330`、`run_panel_rollback:418`、`main_menu:626` |
| `xray-panel.sh` | 1088 | 服务端菜单 + 远端按需取脚本 | `show_menu:537`、`xray_fetch:120`、`xray_ensure_lib:178`、`xray_run:207` |
| `uninstall_xray.sh` | 486 | 只删本工具装的东西 | `dir_is_ours:69`、`_ngx_roots:183` |
| `conf/lib/`(目录) | 26 文件 | 见下 | — |
| `conf/batch.sh` | 1430 | 全协议一键生成（4 协议）+ xHTTP 扩展 + REALITY+XHTTP + 分离组合 | `BATCH_PROTOS:43`、主循环 `781`、调用协议脚本 `793` |
| `conf/share.sh` | 1735 | 分享链接/令牌/服务/产物重建 | `share_create:341`、`share_refresh_all:603`、`x_rebuild_products:956`、`share_change_fp:980`、`x_switch_addr_family:1015` |
| `conf/outbound.sh` | 2578 | 出站管理（direct/reject/socks5/http/vmess/vless/trojan/ss/hy2） | `menu:134`、`wizard_vmess:1335`、`write_outbound` |
| `conf/mknode.sh` | 952 | 预置档位建节点（preset→deploy），**纯交互** | `mk_ask_protocol:360`、`mk_run`（末尾唯一入口，不转发 argv） |
| `conf/node.sh` | 866 | 节点列表/查看/改名/删除/nginx 清理 | `node_list:83`、`node_delete:515`、`node_delete_all:677`、`node_menu:815` |
| `conf/lib/nodes.py` | 1348 | 服务端节点注册表：扫描片段的**唯一事实来源** | `collect:262`、`main:291`（`json` 输出）、`share_target:433`、`build_share_link:847`、`verify_against_products:1309` |
| `Client/bin/xbd` | 24 | 客户端 CLI 入口壳 | `xbd_main "$@"` |
| `Client/lib/actions.sh` | 3930 | 客户端全部子命令实现 + SSH 菜单 | `xbd_main ~3056`、`cmd_node:363`、`cmd_node_subscription:921`、`cmd_apply:1462`、`cmd_status:1984`、`cmd_menu:3717` |
| `Client/lib/node.py` | 1526 | URI/JSON/YAML → 统一节点模型；反向 `build_link` | `parse_vless:309`、`parse_vmess:358`、`parse_trojan:390`、`parse_shadowsocks:435`、`parse_hysteria2:478`、`parse_xray_json:523`、`parse_mihomo_yaml:671`、`build_link:1350` |
| `Client/lib/web/panel.py` | 4012 | **Web 面板后端**（不是 SSH 菜单），动作白名单 + argv 传参 | `act_import:596`、`act_group_delete:468`、`act_node_group_set:442`、`import subs:51` |

`conf/lib/` 内部职责分组：

| 组 | 文件 | 作用 |
|---|---|---|
| 交互层(.sh) | `ui.sh` `print.sh` `read.sh` `proto_ui.sh` | 统一菜单/表格/提问/EOF 守卫 |
| 端口(.sh) | `ports.sh` | `x_random_free_port:96`、`x_alloc_port:137`、`x_port_suggest:271` |
| 网络/证书(.sh) | `addr.sh` `cert.sh` `fetch.sh` `verify.sh` `service.sh` `naming.sh` | 公网地址探测、证书查找、镜像取文件、内核校验、服务控制 |
| 生成层(.py) | `node_build.py`(792) `deploy.py`(1093) `preset.sh`(541) | 协议片段构建 → 落盘 → 元数据；预置档位表 |
| 产物层(.py) | `products.py` `to_mihomo.py` `hy2_products.py` `share_payload.py` `share_meta.py` `nodes.py` | 客户端产物（YAML/JSON/TXT）、分享载荷 |
| nginx/DNS(.py) | `nginx_apply.py`(1638) `dns_edit.py` | 站点/回源配置、DNS 编辑 |
| 令牌(.py) | `token_store.py` | 分享令牌存储 |

---

## 3. 服务端功能

| 功能 | 文件:行 | 函数 | 非交互？ |
|---|---|---|---|
| 安装内核 | `bin/xray_install.sh:268` | `install_core`（含 `ensure_cmds:203`、架构判定 `asset_arch:258`） | **是**（`bash bin/xray_install.sh` 直跑即装，无菜单） |
| 卸载 | `install.sh:573` → `uninstall_xray.sh:69` | `run_uninstall` / `dir_is_ours` | 半：`install.sh uninstall` 仍会问两次（`yes` 确认 + 是否保留数据） |
| 更新内核 | `bin/xray_install.sh:244/248/268` | `current_version`→`latest_version`→`install_core` | **是**（幂等：已最新则跳过） |
| 内核回退 | `bin/xray_install.sh:106` | `rollback_core`（`list_core_backups:94`） | **是**（`list-backups`/`rollback` 子命令，`xray-panel.sh:672` 调用） |
| 状态查询 | `xray-panel.sh:314/320`、`conf/verify.sh:96` | `xray_panel_version`/`xray_node_count`/`xray_status` | 部分：`bash conf/verify.sh status` 可非交互 |
| 节点创建 | `conf/*.sh` 的 `add_config` | 见 §5 | 半：Reality/Trojan/SS/hy2 有 `add` 入口但**不收参数**；`tools/preset_batch.sh` **完全非交互** |
| 节点删除 | `conf/node.sh:515` | `node_delete`（先校验、吊销分享、失败回滚） | **是**：`bash conf/node.sh delete <tag>` |
| 节点列表 | `conf/node.sh:83` / `conf/lib/nodes.py:291` | `node_list` / `main` | **是**：`python3 conf/lib/nodes.py <conf> json` |
| 节点改名 | `conf/node.sh:202` | `node_rename`（片段/文件名/分享元数据/令牌引用四处同步） | **是**（`rename <tag> <new>`） |
| 配置生成 | 各 `add_config` 写 `conf/<proto>-NN.json`；合并由内核 `-confdir` 完成 | — | 见 §7 |
| 端口管理 | `conf/lib/ports.sh:22/96/113/137/271` | `x_collect_used_ports`/`x_random_free_port`/`x_next_range_port`/`x_alloc_port`/`x_port_suggest` | **是**（纯函数库，被 `proto_ui.sh` source） |
| 证书 | `conf/cert.sh:182/266/318/334/372` + `conf/lib/cert.sh`(726) | `_cr_do_check`/`_cr_do_list`/`_cr_do_who`/`_cr_do_gc`/`_cr_do_migrate` | 否：菜单项 `5) 证书管理`，逐项 `ui_pick` 交互 |
| 配置检查 | `conf/verify.sh:68` | `validate_config`（`xrayls run -test -c confdir` 优先，无则 `config.json`） | **是**：`bash conf/verify.sh check` |
| 重启 | `conf/verify.sh:117` | `restart_xrayls` | **是**：`bash conf/verify.sh restart` |
| 分享链接 | `conf/share.sh:341` + `conf/lib/nodes.py:847` + `conf/lib/share_payload.py:34` | `share_create`/`build_share_link`/`build_links` | 半：`bash conf/share.sh refresh` 可非交互；`create` 走提问 |
| 主机标识 | `xray-panel.sh:296` / `conf/node.sh:768` | `_srv_ask_name` / `node_naming_menu` | 否（只在菜单里，且已从节点管理移出为主菜单外的二级项） |
| 反向代理 | `conf/fd/xrayserver-reverse.sh:483`、`conf/fd/xrayclient-reverse.sh:372` | `gen_client_conf:85`、`merge_routing:142` | 否 |

---

## 4. 客户端功能（五分类：A 不存在 / B 仅菜单交互 / C 有非交互参数入口 / D 可薄包装 / E 必须改内核）

| 功能 | 类 | 依据（file:line） |
|---|---|---|
| 客户端安装 | **C** | `Client/l.sh` 支持 `--vless "<uri>" --yes`（`l.sh:8-10`、`XBD_PREFIX`/`XBD_REF`/`XBD_ARCHIVE` 环境变量 `l.sh:20-27`）；`install.sh client` 已装则直接 `exec xbd menu`（`install.sh:534`） |
| 节点导入 | **C** | `xbd node add "<uri\|json\|yaml>"`（`actions.sh:363/385`）；多行 stdin 亦可（`actions.sh:394`）；`--keep-unsupported` 存档 |
| 订阅获取 | **C** | `xbd node sub <url> [组名]`（`actions.sh:921`）、`xbd sub` 顶层别名（`actions.sh:3010`）、`xbd node sub-refresh <url>`（`actions.sh:1067`） |
| 多来源管理（台账 `runtime/subs.json`） | **B/D** | 数据层完备：`subs.py` 有 `add_sub:107`/`set_nodes:130`/`stamp_group:167`/`drop_sub:216`/`group_nodes:235`，CLI 有 `add`/`bind`/`bind-latest`/`drop`/`list`（`subs.py:438-503`）。但 **`xbd` 没有任何 sub/group 子命令**（`xbd_main` 分支表 `actions.sh:~3056` 无 `sub-list/sub-rm`）；只有 Web 面板能删分组（`panel.py:468`）→ 现状 B，可薄包装成 D |
| 去重 | **C** | 两条导入路径都过 `nodefilter.py`（`actions.sh:1052` `_sub_filter`、`actions.sh:401-411` 注释）；`xbd node prune` 清「订阅里已不存在」（`actions.sh:377`） |
| 删除（按节点） | **C** | `xbd node remove <编号\|文件名>`（`actions.sh:1373`），并**拒绝删除当前节点**（`actions.sh:1384`） |
| 删除（按来源） | **D** | 数据已具备：组名导入 → `subs.py bind-latest` 把新文件写进该组 `nodes[]`（`actions.sh:945/976`）；删除由 `kctl.sh:295 cmd_client_remove` 精读 `nodes[]` 逐文件删，或 `panel.py:468` |
| 配置生成与合并 | **C** | `xbd apply` → `genconfig.py` **全量重建** `runtime/xray-client.json`（`actions.sh:1462-1502`，`--output` 必填 `genconfig.py:1243`） |
| 配置检查 | **C** | `xbd apply` 内建 `--validate-with "$XBD_XRAY"`（`actions.sh:1483/1500`）；`xbd diagnose`、`xbd node check`、`genconfig.py --validate-with`（`genconfig.py:1250`） |
| 启动与重载 | **C** | `xbd start/stop/restart`（`actions.sh:1642-1660`）；单元 `xray-client.service`（`Client/service/xray-client.service:11`） |
| LAN HTTP-SOCKS 分发 | **C** | 同一实例双入站：socks `--port-normal`(1080) + http `--http-port`(10809 lan) （`genconfig.py:653-690`，`actions.sh:1478-1479`）；`--listen` 默认取 LAN IP（`core.sh:201` `detect_lan_ip`）；改端口 `xbd port lan-http`（`actions.sh:1873`） |
| 配置分发（URL 拉配置） | **C** | `xbd share new/list/url/off`（`actions.sh` share 分支）+ `share_server.py:125 build_config` + `xbd-share.service` |
| 状态查询 JSON | **D** | `state.py:424` 原生支持 `--json`，但 `cmd_status` **只透传 `--quick`**（`actions.sh:2004-2005`），`xbd status --json` 的 `--json` 被丢弃 → 需薄包装直调 `python3 state.py --json` |

`xbd` 是什么（确定结论）：

- `xbd` = **Xray 客户端的唯一 CLI 入口**（24 行壳 + `lib/actions.sh`），同时是 SSH 菜单（`xbd menu`）。
- 顶层命令 **26 个**：`install update uninstall node sub start stop restart dialer apply port ports status diagnose panel browser ech proxy xray export cert selftest share menu multi family`（`actions.sh:~3056` 分支表实际计数 26，`kctl.sh:13-14` 的「26 个顶层命令」表述**准确**）。
- `node` 子命令 12 个：`add/import simple/local latency/ping/delay list/ls use/select use-as remove/rm check browser/bd probe/test sub/subscription prune/clean sub-refresh/refresh import-file`（`actions.sh:363-382`）。

**`xbd node sub <url> <组名>` 的第二个参数是否真是「来源登记开关」：是，但只负责「登记」，不负责「删除」**。

| 环节 | 证据 |
|---|---|
| 传了组名才登记 | `cmd_node_subscription` 第二位置参数 `sub_name`，仅当非空才调 `subs.py add`（`actions.sh:923/944-945`）；注释明写「不传则只导入节点、不登记」（`kctl.sh:274-276` 提交 38ac5fe 引入） |
| 登记时机早于导入 | 「先注册订阅、再导入节点」（`actions.sh:938-941`）——避免中途失败留下无归属节点 |
| 归属怎么落到文件 | 导入前快照已有文件名（`actions.sh:929-931`），导入后 `subs.py bind-latest <prefix> <gid> <before...>` 把**新增文件**写进该组 `nodes[]` 并给每个节点文件盖 `group` 字段（`actions.sh:976`、`subs.py:167/460-476`） |
| 登记了什么 | `{id, name, prefix, url, kind, nodes[], added_at, last_ok, last_error}`，`schema=1`，落盘 `<prefix>/runtime/subs.json`，写临时文件 + `os.replace` 原子替换（`subs.py:31/35/107-127/63-72`） |
| 能否「按来源删除」 | **`xbd` 本身不能**。`subs.py drop` 存在（`subs.py:216`、CLI `subs.py:485-495`）但**没有任何 xbd 子命令调用它**（全仓库 `subs.py` 调用点仅 `actions.sh:945/976/1391/3436/3449`，无 `drop`）；按来源删除实际由 `panel.py:468 act_group_delete` 或 `kctl.sh:295` 完成 |

---

## 5. 协议能力矩阵（区分「上游 xray 支持」与「本项目已实现」）

| 协议/组合 | 服务端生成脚本:行 | 客户端解析/生成:行 | 传输 | TLS/Reality | CDN | 状态 | 证据 |
|---|---|---|---|---|---|---|---|
| VLESS + REALITY + Vision + ML-KEM | `conf/Reality.sh:280`（JSON 340-380） | `node.py:309` `parse_vless` / `genconfig.py:562` | raw(tcp) | REALITY | ✗ 裸 TCP 不走橙云 | **已实现** | `Reality.sh:314` `flow="xtls-rprx-vision"`；`Reality.sh:331` tag `REALITY-N` |
| VLESS + raw + none（后量子裸 TCP） | `preset.sh:371` ③ → `mknode.sh` → `deploy.py` | 同上 | raw | none | ✗ | **已实现** | `preset.sh:366` `X_PRESETS` 行③ |
| VLESS + TCP + TLS + Vision | `preset.sh:376` ⑩ | 同上 | raw | TLS | ✗ | **已实现** | 预置⑩ |
| VLESS + XHTTP + TLS(+ECH) | `conf/vlessxhttpecn.sh:659` `add_config` | `node.py:309` / `genconfig.py:505` `xhttpSettings` | xhttp | TLS | **✓** | **已实现** | `vlessxhttpecn.sh:49` `PROTO_NAME="VLESS-XHTTP/WS-ECH-MLKEM"`；`generate_ech:233` |
| VLESS + XHTTP + REALITY（auto / 上下行分离） | `preset.sh:375/378` ⑥⑪ + `tools/split_menu.sh` | `genconfig.py:520` `downloadSettings` | xhttp | REALITY | ✓ | **已实现** | `preset.sh:68` `_P_REALITY_TRANSPORTS="raw tcp xhttp grpc"` |
| VLESS + WS + TLS | `conf/vlessxhttpecn.sh:500-514`（`VLESS_TRANSPORT=ws`）、`conf/GDargo.sh:99`、`conf/lsargo.sh:99` | `genconfig.py:526` `wsSettings` | websocket | TLS | ✓ | **已实现（官方已弃用）** | `preset.sh:373` ⑦「官方已弃用」 |
| VLESS + gRPC + TLS / + REALITY | `preset.sh:385/389` ⑧⑫ | `genconfig.py:541` `grpcSettings`、`node.py:591` | grpc | TLS / REALITY | 有限 | **已实现（弃用警告）** | `preset.sh:68` |
| VLESS + HTTPUpgrade + TLS | `preset.sh:386` ⑨ | `genconfig.py:547` | httpupgrade | TLS | ✓ | **已实现** | — |
| VLESS + mKCP | **无生成器** | `node.py:129` 仅别名归一 | mkcp | — | — | **已排除** | `preset.sh:63-66` 注释：内核 26.3.27 拒收 `kcpSettings.header/seed`；`tools/check_libs.sh:3475` 断言 `mkcp:N` |
| VLESS + H2 | **无生成器** | `conf/node.sh:366` 仅显示残留 | h2 | — | — | **不可用** | `compat.py:44-46`：26.x 已移除 h2/h3/http/quic |
| VMess（xhttp/ws/grpc/httpupgrade/tcp + TLS） | `preset.sh:380-385` → `deploy.py` / `node_build.py:625` | `node.py:358` `parse_vmess`；`nodes.py` `build_share_link` vmess 分支(≈1108) | 同上 | TLS | ✓(HTTP 类) | **已实现** | `batch.sh:937-960` 注释「预设展开含 VMess」 |
| Trojan（+REALITY / xhttp / ws / grpc） | `conf/Trojan.sh:246` `PROTO=trojan`(:61)；预置 `preset.sh:377-380` | `node.py:390`；`genconfig.py` trojan 分支 | tcp/xhttp/ws/grpc | REALITY/TLS | ✓(HTTP 类) | **已实现** | `Trojan.sh:61` |
| Shadowsocks 2022（reality/tls/none） | `conf/Shadowsocks.sh:256` `PROTO=ss2022`(:63) | `node.py:435` `parse_shadowsocks` | tcp | reality/tls/none | ✗ | **已实现** | 分享 `ss://base64`（`nodes.py:1047`） |
| Socks5（none/tls） | `conf/sock5.sh:203` `PROTO=socks`(:34) | `node.py:593`/`genconfig.py:593`（简易出站） | tcp | none/tls | ✗ | **已实现** | `nodes.py:1102` 生成 `socks5://` |
| HTTP 代理（none/tls） | `conf/http.sh:214` `PROTO=http`(:34) | 同上 | tcp | none/tls | ✗ | **已实现** | `xray-panel.sh:1005` 修正了 3)/4) 串位 |
| Hysteria2（UDP + TLS） | `conf/hysteria2.sh:747` `add_config` | `node.py:478` `parse_hysteria2` | hysteria(UDP) | TLS | ✗ | **已实现** | `preset.sh:389`；`hysteria2.sh:873` `brutalUp/Down` |
| WireGuard | **无** | **无** | — | — | — | **未实现** | 全仓库仅 3 处提及：`compat.py:32`（上游清单注释）、`addr.sh:17`（网卡注释）、`check_libs.sh:2691-2695`（**断言必须抛 ValueError**）。`compat.py:37` `XRAY_PROTOCOLS` 不含 wireguard |
| Tunnel（dokodemo 式端口转发） | `conf/tunnel.sh:199` `PROTO=tunnel`(:153) | **无客户端模型**（不产生 outbound / 分享链接） | tcp/udp | 无 | ✗ | **已实现（仅转发）** | `tunnel.sh:229-241` 写 `settings.address/port/network` |
| Argo 隧道（固定/临时） | `conf/GDargo.sh`（固定域名）、`conf/lsargo.sh`（随机域名） | 客户端按 WS+TLS 节点收 | ws | TLS | **✓ Cloudflare** | **已实现** | `GDargo.sh:32-33` 生成 ws path/uuid；`lsargo.sh:133` 生成 vless-ws 链接 |
| 上下行分离（4 种组合） | `preset.sh:170` `_P_SPLIT_MODES="cdn-cdn cdn-reality reality-reality reality-cdn"` + `tools/split_menu.sh`(266) | `genconfig.py:520` `downloadSettings` | xhttp | TLS/REALITY | ✓ | **已实现** | `batch.sh:1014` 调 `preset_batch.sh`；`xhttp_doctor.sh:196` 诊断 |
| 反向代理（入口/回连） | `conf/fd/xrayserver-reverse.sh`、`conf/fd/xrayclient-reverse.sh` | — | 自定义 | — | — | **已实现** | `xray-panel.sh:625` `reverse_menu` |

客户端侧「传输 → 生成分支」覆盖表（`genconfig.py:_stream_settings`，仅列已核实分支）：

| 传输 | 客户端生成分支 | 状态 |
|---|---|---|
| `xhttp` | `genconfig.py:505` `xhttpSettings` + `:520 downloadSettings`（上下行分离） | ✓ |
| `websocket` | `genconfig.py:526` `wsSettings`（自动补 `?ed=N`，注释说明 BD 路径下缺 ed 必失败） | ✓ |
| `grpc` | `genconfig.py:541` `grpcSettings.serviceName` | ✓ |
| `httpupgrade` | `genconfig.py:547` `httpupgradeSettings` | ✓ |
| `tcp` + `header_type=http` | `genconfig.py:543` `tcpSettings.header.type` | ✓（遗留形态） |
| `raw`/`tcp` 裸 | 不写 `network` 特化段 | ✓ |
| `mkcp` | **无分支**：`compat.py:50` 认它「受支持」，但 `genconfig.py` 无 `kcpSettings` → 客户端与服务端判断不一致 | ⚠ 不一致 |
| `h2`/`quic` | `compat.py:44-46` 直接判不支持（内核 26.x 移除） | ✗ |

**矩阵结论**：项目**实际实现 7 类代理协议**（VLESS/VMess/Trojan/Shadowsocks/Hysteria2/SOCKS/HTTP）+ 1 个转发协议（tunnel），与 `docs/protocol-matrix.md:11`「支持的协议 7 个」一致；**WireGuard 与 mKCP 明确不实现**（前者从未进入 `XRAY_PROTOCOLS`，后者因内核移除被主动删除），H2/QUIC 因内核 26.x 移除而不可用。

---

## 6. 菜单与调用链

主菜单 `xray-panel.sh:537 show_menu` → `case` 分发（`xray-panel.sh:583-605`）：

| 项 | 文案 | 函数 | 脚本 | 配置写入 | 服务操作 |
|---|---|---|---|---|---|
| 1 | 添加节点 | `add_node_menu:977` | 见下表 | 各协议片段 | 多数项后 `systemctl restart xrayls` |
| 2 | 节点管理 | — | `xray_run conf/node.sh` | 改/删片段、`share_meta` | `node_delete`→`validate_and_reload:575` |
| 3 | 路由与出站 | `route_menu:348` → `_route_menu_dispatch:339` | `conf/outbound.sh` / `conf/split.sh` / `reverse_menu:625` | `conf/out-*.json`、`conf/split-*.json`、`conf/fd/*.env` | 各脚本自管 |
| 4 | 分享管理 | — | `conf/share.sh` | `conf/share/*`、`out/*_share-*.txt` | `ensure_share`（share_client.py） |
| 5 | 证书管理 | `conf/cert.sh` | `cert.sh` + `lib/cert.sh` | `certs/` | 无 |
| 6 | Nginx 站点管理 | `conf/nginx_site.sh` | + `lib/nginx_apply.py` | `/etc/nginx/conf.d/*`（经 py） | `nginx -t` + reload |
| 7 | 安装/更新内核 | `kernel_menu:367` | `bin/xray_install.sh`、`uninstall_xray.sh` | `conf/00-base.json`、`xrayls.service` | `daemon-reload`+`restart` |
| 8 | 服务与配置 | `service_menu:392` | `conf/verify.sh`、`client_menu:697` | `runtime` 产物 | `systemctl status` / `restart_xrayls:117` |
| 9 | DNS 管理 | — | `conf/dns.sh` | `00-base.json` 的 dns 段 | 重启 |
| 10 | 日志 | — | `conf/logs.sh` | — | 读 `log/*.log` |
| 11 | 自检与体检 | `maint_menu:498` | `tools/check_libs.sh`、`tools/port-check.sh`、`_srv_check_fragments:521` | — | 无 |
| 12 | 更新面板脚本 | `panel_self_menu:471` | `_panel_self_run:461` → `.panel/install.sh` | `.panel/` | 下次进门生效 |
| 0 | 退出 | `exit 0` | — | — | — |

「添加节点」子菜单 `add_node_menu:977`（16 项）：

| 项 | 脚本 | 项 | 脚本 |
|---|---|---|---|
| 1 Tunnel | `conf/tunnel.sh` | 9 Trojan | `conf/Trojan.sh` |
| 2 Hysteria2 | `conf/hysteria2.sh` | 10 固定 Argo | `conf/GDargo.sh` |
| 3 SOCKS5 | `conf/sock5.sh` | 11 临时 Argo | `conf/lsargo.sh` |
| 4 HTTP | `conf/http.sh`（修正过串位，`xray-panel.sh:1005-1013`） | 12 全协议一键 | `conf/batch.sh` |
| 5 VLESS-ECN | `conf/vlessecn.sh` | 13 预置档位 | `conf/mknode.sh` |
| 6 VLESS-xHTTP | `conf/vlessxhttpecn.sh` | 14 预置批量 | `_preset_batch_menu:925` → `tools/preset_batch.sh` |
| 7 Reality | `conf/Reality.sh` | 15 上下行分离 | `tools/split_menu.sh` |
| 8 Shadowsocks-2022 | `conf/Shadowsocks.sh` | 16 分离节点自检 | `tools/xhttp_doctor.sh <access.log>` |

**面板安装在隐藏目录（事实）**：`install.sh:264-266`
```
PANEL_DIR="$SRV_ROOT/.panel"          # /root/catmi/xray/.panel
PANEL_MANAGED="$PANEL_DIR/xray-panel.sh"
PANEL_PREV="$PANEL_DIR/prev"
```
即：托管副本在 `.panel/`，历史备份在 `.panel/prev/`（`PANEL_KEEP_PREV=5`），另有同目录 `install.sh` 供面板自更新调用（`xray-panel.sh:463` 的 `_panel_self_run` 明确「本地那份优先」）。

---

## 7. 配置生成与合并机制

| 议题 | 结论 | 证据 |
|---|---|---|
| 落盘路径 | 服务端片段 `$XRAY_BASE/conf/<proto>-NN.json`；基础配置 `conf/00-base.json`；客户端产物 `out/` | `CONF_DIR` 定义见 `batch.sh:77`、`Reality.sh:87`、`node.sh:18` 等；`BASE_CONF` 见 `bin/xray_install.sh:45` |
| 生成器（服务端） | 每个协议脚本**自己拼 JSON 并写自己的文件** + `conf/lib/node_build.py:676 build` / `deploy.py`（mknode/预置路径）+ `preset.sh` 预置表 | `node_build.py:172 _stream_settings`、`760 write` |
| 合并机制 | **没有自研合并器**：靠 Xray 内核 `-confdir` 原生合并目录下所有 JSON | `bin/xray_install.sh:409` `ExecStart=${BIN} -confdir ${CONF_DIR}` |
| 是否全量重建 | **服务端否**（增量写单文件）；**客户端是**（`genconfig.py --output` 全量重写 `runtime/xray-client.json`） | `actions.sh:1477`；`genconfig.py:1243` `--output` required |
| 是否覆盖手工修改 | 服务端：改名/删除会改片段；重跑 `add_config` 不再覆盖同编号（新编号 `get_next_index`）。`00-base.json` 已存在则**拒改**：非法时直接 `die` 而不覆盖 | `bin/xray_install.sh:381-395`（「基础配置…非法且拒绝自动覆盖」） |
| 订阅台账 | `<prefix>/runtime/subs.json`，`{schema:1, subs:[{id,name,prefix,url,kind,nodes[],added_at,last_ok,last_error}]}` | `subs.py:31/35/107-127` |
| 台账生命周期 | `add_sub`（导入时按 URL 去重）→ `set_nodes/stamp_group`（导入后回填 `nodes[]` + 盖 `group`）→ `drop_sub`（删记录，默认连节点一起删，`keep_nodes=True` 只删记录） | `subs.py:107/130/167/216` |
| 备份回滚（面板） | `panel_backup:315` → `.panel/prev/`，`panel_autoupdate:330` 校验不过即 `run_panel_rollback:418` | `install.sh:315/330/418` |
| 备份回滚（内核） | `backup_current_core:75` → `$INSTALL_DIR/backup/core/<版本>`，只留最近 5 个；`rollback_core:106` | `bin/xray_install.sh:63-106` |
| 备份回滚（片段改名） | `node_rename` 先 `cp -p` 到 `.rename-bak`，失败回滚 | `conf/node.sh:213` |
| 校验命令 | `genconfig.py --validate-with <xray二进制>`：先用内核剔掉构建不出来的节点（多出站下一条坏节点会让整份配置起不来） | `genconfig.py:1250-1252`、`actions.sh:1483/1500`、`run-xray.sh:57`、`kctl.sh:354`、`check_libs.sh:5860` |
| PCC 不得直改的文件清单 | **仓库内不存在这份清单**。全仓库 `PCC` 仅 2 处：`kctl.sh:2`（标题）、`kctl.sh:365`（注释）。kctl 自我约束只有一句「既有脚本一行未改，本文件可随时删除」（`kctl.sh:7`） | `grep -rn 'PCC'` |
| 端口账本 | 批量模式端口由 `X_BATCH_PORT_START/END` 区间分配（`ports.sh:113 x_next_range_port`、`147 x_reset_batch_ports`），避免 Reality/Trojan/xhttp 抢同一端口（`batch.sh:767-768` 注释实录） | — |

片段命名 / 编号 / tag 规则（「全量重建 vs 增量写」的关键前提）：

| 协议脚本 | 片段文件 | tag | 编号来源 | 备注 |
|---|---|---|---|---|
| `Reality.sh` | `conf/reality-NN.json`（`PROTO=reality`，`:61`） | `REALITY-NN`（`:317`） | `get_next_index` | 文件名小写、tag 大写 |
| `Trojan.sh` | `conf/trojan-NN.json`（`:61`） | `TROJAN-NN`（`:303`） | `get_next_index` | — |
| `Shadowsocks.sh` | `conf/ss2022-NN.json`（`:63`） | `SS2022-NN`（`:347`） | `get_next_index` | — |
| `vlessecn.sh` | `conf/vless-tcp-mlkem-NN.json`（`:47`） | `vless-tcp-mlkem-NN`（`:320`） | `get_next_index` | tag 带连字符 |
| `vlessxhttpecn.sh` | `conf/vless-xhttp-NN.json`（`:48/789`） | `vless-xhttpNN`（`:790`） | `get_next_index` | ⚠ **tag 无连字符**，与文件名不同源 |
| `hysteria2.sh` | `conf/hysteria-NN.json`（`:35/999`，零填充） | 由片段 tag 决定 | `get_next_index` + `%02d` | 另产 `out/hy2_share-NN.txt` |
| `sock5.sh` / `http.sh` / `tunnel.sh` | `conf/{socks,http,tunnel}-NN.json` | 同 stem | `get_next_index` | 无分享元数据（`nodes.py:1097` 注释） |
| `GDargo.sh` | **`conf/argo.json`（固定名，`GDargo.sh:25`）** | 片段内固定 | 无 | ⚠ 每次运行**覆盖**，同类只能有一个 |
| `lsargo.sh` | **`conf/lsargo.json`（固定名，`lsargo.sh:18`）** | 片段内固定 | 无 | ⚠ 同上 |
| `mknode.sh`/`preset_batch.sh` | 由 `deploy.py` 决定（tag 来自预置名） | 预置名 | `deploy.py` | 与上面两套命名并存 |

后果：`nodes.py` 只能「文件名 stem 或片段 tag」二选一（`kctl.sh:373` fallback 用 `tag or base[:-5]`），因此 `vless-xhttp01` 这类 tag 与文件名 `vless-xhttp-01.json` 不一致时，删/改名必须走 `node.sh` 的 tag 解析（`node_file:163`），不能靠文件名推断。

---

## 8. 更新与运行机制

| 单元/文件 | 内容 | 证据 |
|---|---|---|
| `xrayls.service` | `ExecStart=$INSTALL_DIR/xrayls -confdir $CONF_DIR`；`Restart=on-failure`、`RestartSec=3`、`LimitNOFILE=65536` | `bin/xray_install.sh:402-420`（单元模板 402-416） |
| 服务端二进制路径 | `/root/catmi/xray/xrayls`（`BIN="$INSTALL_DIR/xrayls"`） | `bin/xray_install.sh:38` |
| 服务端根目录 | `/root/catmi/xray`（`INSTALL_DIR`，可用 `XRAY_INSTALL_DIR` 覆盖；非默认值时**跳过 systemd 安装**，`bin/xray_install.sh:422`） | `:34` |
| 客户端前缀 | `/opt/xray-browser-dialer`（`XBD_PREFIX`） | `Client/bin/xbd:13`、`install.sh:86` |
| 客户端单元（6 个） | `xray-client.service`、`chromium-browser-dialer.service`、`browser-dialer-panel.service`、`browser-dialer-health.service`+`.timer`(30s)、`xbd-share.service` | `Client/service/*`、`core.sh:33-40` |
| 客户端面板进程 | `browser-dialer-panel.service` → `scripts/run-panel.sh` → `lib/web/panel.py` | `Client/service/browser-dialer-panel.service:9` |
| `VERSION` | 根 3.0.1（面板版本，`xray-panel.sh:431 panel_self_ver` 读 `.panel/VERSION`）；客户端 2.8.17 | `VERSION`、`Client/VERSION`、`xbd:14` |
| 服务端更新流程 | `install.sh` 进门 `panel_autoupdate`（比对 md5 → 备份 → 换新 → 语法检查 `panel_sane` → 失败回滚）；`XRAY_NO_UPDATE=1` 跳过；预算 `XRAY_UPDATE_BUDGET=20s`（`PANEL_BUDGET`） | `install.sh:330-388`、`xray-panel.sh:471` |
| 内核更新流程 | `latest_version`（GitHub API）→ 与 `current_version` 比对 → 备份旧二进制 → 下载新资产 → `-test` 校验 → 替换 → 重启 | `bin/xray_install.sh:244-348` |
| 客户端更新流程 | `xbd update` → 若存在 `$PREFIX/l.sh` 则**重新拉 GitHub 发布包**（保留节点与 config），否则把 `xbd-dist` 同步进 `PREFIX` | `actions.sh:2257-2280` |
| `xbd` 与 panel 的关系 | 二者**平级复用同一套 lib**：`xbd` 是 CLI+SSH 菜单；`panel.py` 是 Web 后端，动作白名单 + argv 调 lib（`genconfig.py`/`node.py`/`subs.py`）。面板不是 xbd 的包装，xbd 也不依赖面板 | `panel.py:51 import subs`、`panel.py:596 act_import`、`actions.sh:3717 cmd_menu` |
| 取脚本策略（服务端） | ①仓库检出目录直用 ②本次会话 `/tmp/.xray-panel.XXXXXX` 缓存 ③镜像链；`conf/lib/` 由 `_XRAY_LIB_FILES`(24 项) 清单按需铺到 `$CACHE/lib/` | `xray-panel.sh:120-206` |

---

## 9. 非交互式调用能力

| 入口 | argv | 环境变量 | 输出 | 退出码 | 幂等 |
|---|---|---|---|---|---|
| `install.sh` | `server/client/uninstall/update-panel/panel-rollback/panel-status/--status/--check-update` | `XRAY_RAW` `XRAY_BASE` `XBD_PREFIX` `XRAY_NO_UPDATE` `XRAY_UPDATE_BUDGET` `XRAY_FETCH_BUDGET` | 人读；`--status` 可被解析 | 0/1（`die` 1） | 是（已装则直接进面板） |
| `bin/xray_install.sh` | 无参数；`list-backups`、`rollback`（`xray-panel.sh:672` 调用） | `XRAY_INSTALL_DIR` | 人读 | 0/1 | 是（已最新则跳过） |
| `conf/node.sh` | `list`、`show <tag>`、`rename <tag> <new>`、`delete <tag>`、`delete-all`、`orphans`、`menu`（默认） | `XRAY_BASE`、`XRAY_CONF_DIR` | 表格；JSON 需走 `nodes.py` | 0/1 | 是 |
| `conf/lib/nodes.py` | `<conf_dir> [json\|table]` | — | **原生 JSON**（`{"nodes":[...],"unreadable":[...]}`） | 0 | 只读 |
| `conf/verify.sh` | `status`、`check`、`restart`、默认全流程 | — | 人读 | 0/1 | 是 |
| `conf/share.sh` | `create/list/refresh/clean [--apply]/migrate/retag/affected/switch-family v4\|v6/change-fp/rebuild-products/menu` | `XRAY_BASE`、`XRAY_CONF_DIR`、`XRAY_OUT_DIR` | stdout=数据通道（stderr 放提示） | 0/1 | 多为是 |
| `conf/hysteria2.sh` | `add`、`sync-products [--apply]` | `X_BATCH*` | 人读 | 0/1 | 是 |
| `conf/{Reality,Trojan,Shadowsocks}.sh` | `add`（否则菜单） | `X_BATCH=1` `X_BATCH_PORT_START/END` `X_BATCH_*` | 人读 | 0/1 | 编号自增，不幂等 |
| `conf/{vlessxhttpecn,vlessecn,sock5,http,tunnel,mknode}.sh` | **无参数入口**（总是进菜单） | — | — | — | — |
| `conf/batch.sh` | 无（全交互） | `X_BATCH_DOMAIN` `X_BATCH_REALITY_*` `X_BATCH_NGINX_SITE` `X_BATCH_PROTO_TIMEOUT` | 人读 + `log/x-batch-*.log` | 0/1 | 是（已有片段则跳过） |
| `tools/preset_batch.sh` | `<spec...>`、`--list`、`--recommended` | `X_BATCH_DOMAIN` `X_BATCH_REALITY_*` `X_BATCH_RESET_PORTS` | 人读 | 0/1 | 部分 |
| `xbd` | 26 顶层命令（见 §4） | `XBD_PREFIX` `XBD_KEEP_UNSUPPORTED` `XBD_UPDATE_LOCAL` `CLIENT_SUB_NAME` | 人读；`state.py --json` 可用 | 0/1/2（`die`） | 是 |
| `python3 Client/lib/{state,node,compat,ports,xrayup,latency,echcli}.py` | 各自 `--json` | `XBD_PREFIX` | **JSON** | 0/非0 | 只读为主 |
| `kctl.sh` | 见 §10 | `XRAY_ROOT` `KCTL_ROLE` `XBD_PREFIX` | **JSON**（`--json` 优先解析，`kctl.sh:31-37`） | 0/1/2/3/4/5/6/7/8 | 是 |

**`xbd status --json` 是否原生支持：否。**

- `state.py` 本身支持：`state.py:424` `as_json = "--json" in argv`。
- 但 `cmd_status` 只转发 `--quick`：`actions.sh:2004-2005`
  `[ "${1:-}" = "--quick" ] && quick="--quick"` → `python3 state.py $quick`。
  传 `--json` 时 `$quick` 为空 → 输出仍是人读文本。**结论：需薄包装直调 `state.py --json`。**

---

## 10. kctl.sh 状态

| 项 | 结论 | 证据 |
|---|---|---|
| 实际行数 | **465 行**（19879 字节；任务/直觉上的「19k 行」不成立） | `wc -l kctl.sh` |
| 定位 | PCC Core CLI v1.0 薄适配层；「不实现任何协议生成/配置合并」「既有脚本一行未改，本文件可随时删除」 | `kctl.sh:2-7` |
| 调用的原生入口 | `conf/lib/nodes.py`（server nodes）、`conf/node.sh delete`、`conf/mknode.sh`（**未真正调用**，只拒绝）、`Client/bin/xbd node sub`/`apply`、`Client/lib/genconfig.py`、`Client/lib/subs.json`（**绕过 subs.py 直接读写 JSON**）、`systemctl is-active/is-enabled/start/stop/restart` | `kctl.sh:277/352/401/420/363-394/295-341/437` |
| 新写逻辑 | ① 路径发现与角色判定 `_is_root:81`、`detect_role:112` ② JSON 信封 `_json_ok/_json_fail/emit:58-83` ③ `client remove` 的**内联 Python 删文件+改台账**（`kctl.sh:307-341`）④ `server nodes` 的**只读 fallback 解析器**（`kctl.sh:375-393`）⑤ `status` 内联采集（`kctl.sh:177-206`） | 同上 |
| 重复实现 | ① 台账删除：`subs.py:216 drop_sub` 已有实现，kctl 另写一份内联版（并自行 `json.dump` 覆盖，绕过 `subs.save` 的 tmp+replace 原子写 → **崩溃风险**）② 节点列举：`nodes.py:262 collect` 已存在，kctl fallback 另写 ③ `check` 直接拼 `genconfig.py` 参数，与 `actions.sh:1476-1502` 两处维护 | `kctl.sh:307-341`、`375-393`、`346-360` |
| 风险 | ① 绕过 `subs.py` 原子写（`os.replace` 缺失，`kctl.sh:334-335` 直接 `json.dump` 到 `.kctl-tmp` 后 `os.replace` —— 实际**有** replace，但 schema 字段不校验）② `client remove` 删除后无条件 `xbd apply`，失败被 `|| true` 吞掉（`kctl.sh:341`）③ `CLIENT_SUB_NAME` 设了但**无任何代码读**（`grep` 全仓库仅 `kctl.sh:277`）④ 头注释「`xbd status --json` 原生支持」与代码不符（见 §9） | — |
| capabilities 声明 | `version/status/capabilities/client.list/client.import/client.remove/client.apply/client.check/server.nodes/server.node.create(False)/server.node.remove/service.control` | `kctl.sh:135-174` |
| 是否声明 `client.import.isolated=true` | **是**，且附 `isolation: "per-subscription-nodes-list"`、`modes:["url"]`；仅当 `has_client` 为真才为 true | `kctl.sh:154-161` |
| server nodes 双路径 | ① 主路径 `python3 $ROOT/conf/lib/nodes.py $ROOT/conf json` ② 失败则 fallback 只读解析 `conf/*.json`（跳过 `00-` 前缀） | `kctl.sh:363-394` |

**kctl 头注释「26 个顶层命令」核验：准确**（`actions.sh` `xbd_main` 分支唯一命令名计数 = 26）。

---

## 11. 已确认的问题（均有代码证据）

| # | 问题 | 证据 |
|---|---|---|
| 1 | **`xbd status --json` 不生效**：`cmd_status` 丢弃 `--json`，调用方拿到人读文本 | `actions.sh:2004-2005` vs `state.py:424` |
| 2 | **`xbd node remove` 的台账清理是死代码**：用未定义变量 `$file` 而非 `$base` 取文件名，`basename ""` 报错被 `2>/dev/null \|\| true` 吞掉 → `subs.json` 里永远残留已删节点 | `actions.sh:1391`（同函数已定义 `base`：`:1382`） |
| 3 | **`server.node.create` 被误判为不可支持**：kctl 理由「conf/mknode.sh 为纯交互菜单」，但 `tools/preset_batch.sh` 接受 `<spec...>`/`--recommended`/`--list`，是**完全非交互的服务端建节点入口** | `kctl.sh:165-167`、`458` vs `tools/preset_batch.sh:155-175` |
| 4 | **主菜单文案承诺「改端口」但服务端无此功能**：`2) 节点管理 列出/查看/改名/删除/改端口`，而 `node_menu` 六项无改端口，全仓库改端口只在客户端 `xbd port` | `xray-panel.sh:565` vs `conf/node.sh:815-844`、`actions.sh:1871-1874` |
| 5 | **生产布局下 `conf/lib/` 不存在于安装目录**：`install.sh` 只取面板+卸载脚本，`conf/` 树由面板按需取到 `/tmp/.xray-panel.XXXXXX/lib/`。因此 `kctl.sh` 的 `$ROOT/conf/lib/nodes.py` 主路径在生产上基本不命中，**fallback 才是常态** | `install.sh:508/548/590/603`（无 conf/）、`xray-panel.sh:178-206` |
| 6 | **`kctl.sh` 绕过 `subs.py` 访问台账**：`subs.py` 有 `drop_sub`/`save`（含 schema 校验与原子写），kctl 另写内联 Python 直接改 JSON | `kctl.sh:307-341` vs `subs.py:63/216` |
| 7 | **`CLIENT_SUB_NAME` 是死环境变量**：kctl 设置它，但 `xbd`/`actions.sh` 从不读取（组名只走位置参数） | `kctl.sh:277`（全仓库唯一出现） |
| 8 | **`xray-panel.sh` 主菜单注释与实现已漂移**：注释称「主菜单的 5) 去掉，后面的项整体前移」，实际 5) 仍为「证书管理」且与 6)-12) 编号一致，属历史注释未清理 | `xray-panel.sh:560-566` |
| 9 | **`conf/node.sh:366` 仍保留 h2 显示分支**，而生成层已禁止 h2（内核移除），属残留分支 | `conf/node.sh:366` vs `compat.py:44-46` |
| 10 | **`run_update` 文案「服务端 (xray-panel.sh + conf/ + 内核不动)」与实际不符**：分支只是 `FORCE_REMOTE=1; run_server`，而 `run_server` 只换面板，`conf/` 根本不会被安装 | `install.sh:559-564` vs `install.sh:463/508` |
| 11 | **`share_server.py` 只发配置，不发 SOCKS/HTTP 代理**：「LAN HTTP-SOCKS 分发」是 `genconfig.py` 的入站能力，与 `xbd share`（配置 URL 分发）是两件事，容易被混为一谈 | `share_server.py:1-10/125`、`genconfig.py:653-690` |

---

## 12. 未证实的问题（含历史说法）

| # | 历史说法 | 判定 | 原因 / 证据 / 复现条件 |
|---|---|---|---|
| a | 「xray 客户端缺少按来源删除能力」，现称「已由 xbd 组名参数解决」 | **部分成立，表述需修正** | **能力存在但不是 xbd 提供的**：组名参数只做**登记**（`actions.sh:923/944-945/976`），`xbd` 无任何 sub/group 子命令（`grep -nE 'sub[- ]?(rm\|del\|remove\|list\|ls)' Client/lib/actions.sh` 无命中）。按来源删除实际由 `panel.py:468 act_group_delete`、`subs.py drop` CLII、或 `kctl.sh:295` 完成。**「已由 xbd 组名参数解决」不成立**；「完全缺少按来源删除」也不成立（数据模型+面板+kctl 已具备）。复现：`xbd node sub <url> <组名>` 后执行 `xbd --help` 查无删除来源的命令 |
| b | 「根目录判定要求 `conf/` 与 `bin/` 同时存在导致误判未安装」 | **不成立（就字面而言）；其「类型」的 bug 曾经真实存在且已修复** | ① 历史上 `srv_installed` 判的是 `[[ -d "$SRV_ROOT" && -f "$SRV_ROOT/config.json" ]]`（`git show d60f1c0^:install.sh` 第 77 行），要求的是 **`config.json`**，不是 `conf/`+`bin/`。② 现行为 `[[ -x "$SRV_ROOT/xrayls" ]] \|\| [[ -d conf 且非空 ]]`（`install.sh:189-193`），代码注释明确记录「原来判 config.json…刚装完也报未安装」（`install.sh:182-188`）。③ `kctl.sh:81-89 _is_root` 明确**不要求 `bin/`**，注释写着「不能要求 bin/ 存在」（`kctl.sh:83-84`）。④ `git log -S'_is_root'` 显示该函数自 kctl 首个提交 `ecdd6b7` 起就是这样，从未要求过 `conf/`+`bin/` 同时存在 |
| c | 「部分安装没有 `conf/lib/nodes.py` 导致 server nodes 报错」 | **「缺少该文件」真实；「导致 server nodes 报错」不成立（kctl 自首个提交起就有 fallback）** | ① 真实部分：`conf/lib/nodes.py` 在生产安装目录**确实通常不存在**（`install.sh` 不铺 `conf/`，由面板取到 `/tmp` 缓存，见 §11-5）；`conf/node.sh:83 node_list` 硬依赖 `$LIB_DIR/nodes.py`，缺文件时该入口会失败。② 不成立部分：`kctl.sh` 的 `cmd_server_nodes` 自 `ecdd6b7:351-380` 起就有主路径+fallback 双路径，注释即为此写的（`kctl.sh:364-365`）。复现：把 `$ROOT/conf/lib/nodes.py` 移走，`kctl.sh server nodes` 仍返回 `source: "conf/*.json (fallback)"` |
| d | 「菜单 5) 分享服务已合并进 4)」（历史变更说明） | **未核实** | 代码里 `share_service_menu` 仍在 `conf/share.sh:689`，主菜单 4) 的文案含「服务状态」，11) 曾是二级入口；但无 git 记录可直接证实该次合并的语义。**未核实**（原因：注释与提交历史不含该变更的独立 commit） |
| e | `docs/protocol-matrix.md` 称「菜单12 全协议生成 = 4 个协议脚本 + xHTTP 扩展 + REALITY+XHTTP + 分离组合」 | **成立** | `batch.sh:43 BATCH_PROTOS=(Reality Trojan Shadowsocks hysteria2)`、`937-960`（xhttp 扩展）、`946-947`（REALITY+XHTTP）、`982`（分离） |
| f | 「WireGuard 受支持」（若任何文档/口头如此声称） | **不成立，且是被刻意排除的** | `compat.py:37` 白名单不含 wireguard；`tools/check_libs.sh:2691-2695` 断言 wireguard 必须抛 `ValueError`。`compat.py:32` 的注释只是**上游 xray** 的协议清单，不代表本项目实现 |
| g | 「引入 `xargo.sh` 可做 Argo 隧道」 | **无法证实其在用** | 无任何 `install.sh`/`xray-panel.sh`/`conf/*` 引用 `xargo.sh`；Argo 实际走 `conf/GDargo.sh`/`conf/lsargo.sh` |

---

## 13. 当前不建议修改的稳定模块

| 模块 | 理由 |
|---|---|
| `xray-panel.sh:114-233`（`xray_cache_dir`/`xray_fetch`/`xray_ensure_lib`/`xray_run`） | 修复过两次真实线上事故（子 shell 丢 `_XRAY_CACHE`；`lib/` 未铺导致子菜单点不动）。任何「简化」都会重现「本地正常、公网安装坏」 |
| `bin/xray_install.sh:63-158`（内核备份/回退） | 更新内核是**不可逆**操作；备份目录 / 最近 5 份 / 按版本命名都有明确理由。改动风险远大于收益 |
| `install.sh:263-460`（`.panel` 托管副本 + 备份 + 语法检查 + 回滚） | 面板不能给自己做手术；实现只有一份。已有 `panel_sane` 兜底，`PANEL_KEEP_PREV=5` 限制磁盘 |
| `conf/lib/ports.sh`（区间分配 + 占用检测） | 解决了实测的端口互抢（`batch.sh:767-768`）。逻辑纯函数、无副作用，替换无收益 |
| `conf/lib/node_build.py` + `preset.sh:94-130`（组合白名单） | 白名单是**照内核源码报错**逐条试出来的（REALITY 仅 raw/xhttp/grpc；h2/quic 已移除；kcp 已排除）。放松白名单会造出「`-test` 过、运行期连不上」的死节点 |
| `Client/lib/genconfig.py` 的 `--validate-with` 与 `node_type_problems` 两段 | 多出站模式下**一条坏节点整份配置起不来**；这两段是唯一防线（含 ECH bool 误写事故的修复） |
| `Client/lib/subs.py` 的 `save()`（tmp+`os.replace`）与 `add → import → bind-latest` 顺序 | 顺序反了会出现「无归属节点永不入组」；非原子写会留下半个 JSON 导致台账全丢。`subs.py:63-72/938-941` 注释记录了踩坑 |
| `Client/lib/web/panel.py` 的动作白名单 + argv 传参 | 面板动作以 argv 传递参数（`panel.py:74-84`）、参数不拼 shell 字符串。改这条等于打开命令注入面 |
| `conf/lib/nodes.py`（`collect` 作为服务端唯一事实来源） | 面板表格、分享链接、`kctl server nodes`、`node.sh` 全部经它。分叉读取逻辑会立刻出现「面板 4 个节点、客户端收到 1 条」 |

---

## 14. 主 Agent 复核记录（2026-12-04）

独立抽查了本档案中影响结论的几处，全部复现：

| 抽查项 | 结论 | 复核方式 |
|---|---|---|
| `xbd node remove` 台账清理是死代码（`$file` 未定义） | ✅ 成立 | `Client/lib/actions.sh:1382` 定义的是 `base`，`:1391` 却用 `$(basename "${file:-}")`，整段被 `2>/dev/null \|\| true` 吞掉 |
| `xbd status --json` 丢弃 `--json` | ✅ 成立 | `Client/lib/actions.sh:2005` 只把 `--quick` 传下去 |
| `tools/preset_batch.sh` 是非交互服务端建节点入口 | ✅ 成立 → kctl 的 `server.node.create=false` 理由不准确 | 该脚本支持 `<spec...>` / `--list` / `--recommended` |
| `_is_root` 不要求 `bin/` | ✅ 成立 | `kctl.sh:81-88`：有 `conf` / `nodes` / `xray-panel.sh` / `Client/bin/xbd` 之一即认根 |
| `install.sh` 只取面板与卸载脚本、不铺 `conf/` | ✅ 成立（这是「生产上 kctl 主路径不命中」的根因） | `_get` 调用点仅 508/548/590/603；`conf/lib` 由 `xray-panel.sh:178-206` 取到 `/tmp` 缓存 |
| 「`node.sh` 只用 `command -v xray` 判断」 | ❌ **旧结论已过时** | `conf/node.sh:577` 现为 `command -v xray \|\| echo /usr/local/bin/xray`；注释指明真正的历史 bug 是 `-c config.json` 与单元 `-confdir` 口径不一致 |
| `install.sh --status` 会联网 | ✅ 成立 | `install.sh:682` `--status\|status) show_status; check_update ;;` |
| `conf/lib.sh` 不存在（任务书前提有误） | ✅ 成立 | 实际是目录 `conf/lib/`（26 文件）；根目录无 `conf/lib.sh` |
