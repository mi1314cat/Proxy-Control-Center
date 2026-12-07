# Hysteria2 Core 技术档案

```text
项目：hysteria2-core
仓库：https://github.com/mi1314cat/hysteria2-core
核验分支：main
核验 commit：515dee0e7bad349f680def759aa3eeaab31c94c2
最后核验：2026-12-04
档案状态：已核验（静态代码；未在目标机执行任何脚本）
证据规范：`@行号` 均指对应文件的行号；文件清单见 §1
```

> 本档案是四内核档案之一。跨内核对比见 `../capabilities/`，PCC 对接见
> `../pcc/integration.md`，本档案衍生的历史问题裁定见 `../issues/`。


## 0. 元信息表

| 项 | 值 | 证据/说明 |
|---|---|---|
| 仓库 | `/root/deepseek/kernel-projects/hysteria2-core` | `git rev-parse --show-toplevel` |
| 分支 | `main` | `git branch --show-current` |
| HEAD SHA | `515dee0`（完整 `515dee0e7bad349f680def759aa3eeaab31c94c2`） | `git rev-parse HEAD` |
| 文件数 | 7（无子目录、无 .github、无测试） | `ls -la` |
| 总行数 | 4917 | `wc -l` 汇总 |
| 核验日期 | 2026-12-04 | `date +%F` |
| 核验方式 | 纯静态只读审读：`read`/`grep`/`sed`/`wc`/`git log`。**未执行任何脚本**（不 source、不跑面板、不动 systemd、不写仓库） | 见 §9/§12 |
| 最近提交 | `515dee0 feat(cli): 新增 kctl.sh`；前两条为 `Update hy2-panel-b.sh` | `git log --oneline -3` |
| 工作区状态 | 干净（`git status --porcelain` 0 行） | 交付前复核 |

---

## 1. 目录结构与职责（7 文件）

| 文件 | 行数 | 可执行 | 职责 | 关键证据 |
|---|---|---|---|---|
| `hy2-panel-b.sh` | 3541 | 否(`-rw-r--r--`) | **现行主入口**，v2.1.6。服务端多节点 + 本机客户端 + 状态诊断 + 系统内核，120 个函数 | 版本串 `2.1.6` @155；`main "$@"` @3541 |
| `hy2-panel.sh` | 689 | 否 | **旧版单体面板** v1.1.0，单节点 + 客户端查看 + 中继，33 个函数；功能是 -b 的子集 | 版本串 `1.1.0` @35；`main "$@"` @689 |
| `fast-hy2.sh` | 183 | 否 | 一次性"快速安装"：装内核→自签 EC 证书→随机密码→选端口/IP→写服务端+客户端配置→重启。无菜单、无函数式 main | 无 `main()`（grep 0 次）；顶层顺序执行 @1-183 |
| `kctl.sh` | 345 | 是(`-rwx--x--x`) | PCC Core CLI v1.0 **只读薄适配层**：参数校验→读既有产物/系统状态→输出 JSON；写操作一律 `UNSUPPORTED` | 头注释 @2-19；`role: server` @159 |
| `log.sh` | 75 | 否 | 给 systemd 加日志：写 `override.conf` 重定向 stdout/err 到 `/root/hy2/logfile.txt`，生成清理脚本 + cron | @5-9, @29-33, @48-72 |
| `unlog.sh` | 42 | 否 | 名义上"取消日志"：**只重写清理脚本并加每日 cron，不移除 override** | 全文无 `override`（grep 0 次） |
| `README.md` | 42 | — | 安装入口 + 手工 systemctl 备忘。**与本项目实际主入口不符**（见 §11） | @6, @10, @15 |

---

## 2. 核心脚本说明

| 关系 | 结论 | 证据 |
|---|---|---|
| 主入口 | `hy2-panel-b.sh`（3541 行 / 120 函数 / 4 个一级菜单）；`hy2-panel.sh` 为旧版（689 行 / 33 函数 / 7 项菜单） | 菜单体 @3488-3523 vs @642-678 |
| 是否互相调用 | **无**。两脚本互不 `source`、不 exec；`hy2-panel-b.sh` 内提到 `hy2-panel` 仅为文案/注释 | grep `hy2-panel` 命中 @798,1231,2013,3528（全部非调用） |
| 功能重叠 | 大量重复函数（`install_hysteria`/`uninstall_hysteria`/`update_hysteria`/`modify_config`/`relay_*`/`client_menu`/`gen_selfsigned_cert`/`create_client_config`/`server_port` 等），-b 为超集并新增多节点/客户端/分流/总状态 | 同名函数两侧均在（如 `modify_config` @3276 vs @545） |
| 唯一交叉引用 | 两个脚本的 `create_shortcut` 都把 `catmihy2` 快捷方式指向 **旧版** `hy2-panel.sh` 的远程 URL（非 -b） | @796-800；旧版 @104-108 |
| 配置路径 | 服务端 default 节点 `/etc/hysteria/config.yaml`；新节点 `/etc/hysteria/<name>.yaml`；证书 `/etc/hysteria/server.crt/.key`、`server-<name>.crt/.key`、`cert-<domain>.crt`/`key-<domain>.key`、`ech.pem`/`ech-<name>.pem` | @1056-1058, @1092, @1325-1326, @459-463, @896, @1360 |
| 客户端产物 | 服务端导出 `/root/catmi/hy2/nodes/<name>/{client.yaml,share.txt}`；本机客户端 `/root/catmi/hy2_client/{current.yaml,nodes/*.yaml}`；镜像片段 `/root/catmi/hy2/config.yaml` | @1060, @1145-1146, @1678-1691, @1029 |
| 证书来源 | ①自签（panel-b: `openssl req -x509 -newkey rsa:2048` + SAN；旧版/fast: EC prime256v1）②扫描本机既有证书（CF Origin/mihomo/acme.sh/nginx/v2ray-agent/docker-nginx，共 8 条路径+去重+过期剔除+在用标旗）③手动路径。外部证书会复制进 `/etc/hysteria/` 并 chown hysteria | @783-792, @92-100, @41-45, @281-377, @383-499 |
| 面板自身持久化 | `/root/catmi/hy2/bw.env`（带宽默认值，`chmod 600`）；`flock /tmp/hy2-panel.lock` 单实例保护 | @29-56, @3528-3532 |

---

## 3. 服务端功能（全部只能交互，无 argv 入口）

| 功能 | 文件:行 | 函数 | 非交互 | 只能交互 |
|---|---|---|---|---|
| 安装（整机初始化/重装） | @805-933 | `install_hysteria` | 否 | 是（域名/证书/端口/特性/公网IP 共 ≥6 次 read） |
| 卸载 | @2395-2436 | `uninstall_hysteria` | 否 | 是（`read confirm` @2403，须 y） |
| 更新内核 | @2439-2454 | `update_hysteria` | 否 | 是（无参数，直接拉 `get.hy2.sh` 并重启所有实例） |
| 状态 | @3488-3491, @3373-3472 | `show_menu`/`show_status_overview` | 否（屏幕渲染） | 是 |
| 新增节点 | @1310-1429 | `node_add` | 否 | 是（名称/域名/证书/端口/跳跃/obfs/ECH/拥塞） |
| 删除节点 | @1547-1561 | `node_menu` case 4 | 否 | 是（须输入大写 `DEL`） |
| 列表 | @1432-1451, @1453-1481 | `node_list`/`node_pick` | 否（文本） | 是 |
| 配置生成 | @936-983, @1373-1400 | `create_server_config`/`node_add` heredoc | 否 | 是（值来自交互全局变量） |
| 端口管理 | @186-214 | `generate_port` | 否 | 是（`read -p` @193，占用检测 UDP+TCP） |
| 证书 | @383-499 | `ask_cert` | 否 | 是（3 选 1 + 路径/序号） |
| 重启 | @2760-2797, @1523-1546 | `server_ctl_menu`/`node_menu` 3 | 否 | 是（选节点→选 1/2/3） |
| 配置检查 | @1576-1646 | `validate_node_cfg` | **逻辑可非交互**（`$1` 传文件、返回 0/1、错误进 stdout），但**无独立入口** | 是（仅被菜单调用 @1532,1539,3011,1408） |
| 分享链接 | @1121-1296 | `node_export_client` | 同上：`$1=节点名`，纯文件写 + stdout | 是（由菜单 5/6 触发） |
| 分流 ACL/出站 | @2843-3031 | `shunt_menu` 等 7 函数 | 否 | 是（逐项 read，`shunt_add_rule` 甚至读原始规则串） |
| 日志 | @3475-3485 | `server_logs` | 否 | 是（`read` 节点名） |

---

## 4. 客户端功能（本项目**有**客户端管理能力，全部为菜单型）

**关键裁定（必答）**：`main()` **不读取任何参数**；`hy2-panel.sh`/`hy2-panel-b.sh`/`fast-hy2.sh` **均无 `BASH_SOURCE` 守卫**（三文件 grep 计数 0），`kctl.sh` 仅用 `BASH_SOURCE[0]` 取脚本目录（@94）且同样**无 source 守卫**。故三面板脚本不可 source（会启动菜单）；`kctl.sh` 被 source 时顶层 dispatch 在无参分支执行 `exit 2`（@340-343），会**终止调用方 shell**。

| 客户端能力项 | 分类 | 证据 | 说明 |
|---|---|---|---|
| 内核安装/更新（本机作客户端） | **B 仅菜单交互** | @1706-1743 定义；@2307 调用 | 3 选 1，`read -p "选择 (默认1)"` @1716 |
| 节点导入（粘贴 `hysteria2://`） | **B**，但解析器可薄包装 | `client_parse_uri` @1746-1823 是**纯函数**：入参 URI，stdout 出 yaml 片段，无交互；交互在 @1826-1926 | 手写 query 解析，规避 `parse_qsl` 把 base64 `+` 当空格 @1768 |
| 节点导入（已有 yaml 文件） | **B** | @1920-1924 | 仅 `cp` |
| 节点列表/切换/删除 | **B** | @2043-2070 / @2357-2363 / @3235-3242 | 切换=复制到 `current.yaml`（@2360） |
| 多来源/多订阅导入 | **A 不存在** | grep `订阅|subscri|subconverter` 全仓仅命中注释 @56；无 URL 拉取、无订阅解析、无定时刷新 | 只能手工粘贴单条 URI 或单文件 |
| 订阅链接生成/托管 | **A 不存在** | 全仓无 `subscription`/`probe` 端点；分享链接仅单条写 `share.txt` @1294 | 服务端 `client_menu` 3 仅 `cat` 各 `share.txt` @3265-3267 |
| 配置生成（原生客户端 yaml） | **B**，生成器可包装 | `create_client_config` @986-1053、`cli_traffic_block` @728-748、`node_export_client` @1229-1272 | 纯 heredoc + 全局变量 |
| 本地代理监听（socks5/http） | **B** | @2143-2199（含端口占用预检、0.0.0.0 二次确认） | awk 就地改 `current.yaml` @2183-2190 |
| 带宽/拥塞/Chrome Parrot 调优 | **B** | @1929-1975、@3208-3232 | python 就地删块+追加 @1953-1968 |
| 健康检查（进程/监听/HTTP/SOCKS/UDP/IPv4/IPv6） | **B**，检查逻辑可包装 | @2075-2140（全 `curl`+`ss`+python UDP DNS，只读） | 出口 IP 一致性判定 @2103-2107 |
| 客户端服务启停 | **B** | @2010-2040 | `hysteria-client.service` 由脚本生成 @2011-2025 |
| 中继 tcpForwarding/udpForwarding | **B** | @2478-2725（`relay_gen_config` @2543 由 `relay.conf` 文本驱动，可包装） | 生成 `hysteria-relayclient.service` @2631-2646 |
| 局域网 mihomo 出站片段 | **B** | @2204-2247 | 写 `hy2_client/out/mihomo-lan-hy2.yaml` |
| 客户端 ACL/分流、客户端订阅 | **A 不存在** | `shunt_*` 只改**服务端**节点 yaml（@2843-3031 全部传入 `$nf=/etc/hysteria/*.yaml`）；客户端 yaml 无 acl/outbounds 生成 | — |
| 非交互参数入口（argv 子命令） | **C 不存在**（仅 kctl 只读） | 三面板 `main()` 体无 `$1`（@3526-3539 / @681-687）；`main "$@"` 传参但不消费 | 唯一非交互入口：`kctl.sh version|status|capabilities` |
| JSON 输出（面板侧） | **A 不存在** | grep `json` 仅命中 python import @1749 | 全部人类可读文本 |
| argv 分发、订阅聚合、多来源 | **E 必须改内核** | 需在 `main` 之前分包 | 非薄包装可解 |

---

## 5. 协议能力矩阵（唯一协议 Hysteria2，按能力项拆行）

| 能力项 | 服务端生成 | 客户端生成 | 状态 | 证据 |
|---|---|---|---|---|
| `listen` 单端口 | 是 | — | 已实现未验证 | @954 |
| 端口跳跃（区间监听 `:s-e`） | 是，含 6 道防呆（格式/范围/跨度/占用/iptables 冲突） | 是（`ports:`+`hop-interval: 10`；链接 `mport`） | 已实现未验证 | @508-549, @939, @1004, @1220-1226 |
| `transport.udp.hopInterval`（原生客户端） | — | 是（30s） | 已实现未验证 | @1222-1224, @1810 |
| obfs / salamander | 是（`openssl rand -hex 16`） | 是（`obfs:` 块 + 链接 `obfs=salamander&obfs-password=`，URI 编码） | 已实现未验证 | @555-566, @943-946, @1007-1012, @1805-1806 |
| ECH（`ech.keyPath` + 链接 `ech=`） | 是（`hysteria ech --public-name`，版本闸门 ≥2.12.3） | 是（`tls.ech` + 链接参数，注释声明 mihomo/v2rayN 不支持） | 已实现未验证 | @573-625, @894-909, @1018-1021, @1170-1179 |
| SNI 派生规则 | 真证书→证书域名，自签→伪装域名 | 同源 | 已实现未验证 | @996, @1136-1140 |
| `insecure` / `pinSHA256` / `fingerprint` | 链接 `insecure=` + `pin=` | 校验通过则 0，自签则 1+pin | 已实现未验证 | @987-1000, @1181-1189, @1798-1801 |
| 带宽 up/down（Brutal 触发条件） | 可选（`CLIENT_AS_SERVER_LIMIT` 方向互换） | 是（默认 45/150） | 已实现未验证 | @640-650, @752-780, @1023-1027, @28-30 |
| `congestion.type` bbr/reno + `profile` | 是 | 是 | 已实现未验证 | @655-692, @740-743 |
| `disableLossCompensation` | 是 | 是 | 已实现未验证 | @767-768, @738 |
| `ignoreClientBandwidth` | 是 | — | 已实现未验证 | @765-766, @1200-1201 |
| Chrome Parrot（`quic.disableChromeParrot`） | — | 是（默认开；Ed25519 证书会警告） | 已实现未验证 | @744-746, @3208-3232, @1337-1338 |
| QUIC 参数（窗口/超时/流数/PMTU） | 是（固定 8M/20M/30s/1024/false） | — | 已实现未验证 | @973-980, @1393-1399 |
| masquerade proxy（`rewriteHost`） | 是 | — | 已实现未验证 | @964-968 |
| `alpn=h3` | — | 是（链接 + mihomo 字段） | 已实现未验证 | @1042-1046, @1248-1249 |
| ACL（`acl.inline`）+ outbounds（socks5/http） | 是（服务端分流） | **不支持** | 服务端已实现未验证 / 客户端不支持 | @2956-2983, @2904-2954 |
| socks5+http 本地入口 | — | 是（默认 `LANIP:26542/26543`） | 已实现未验证 | @1267-1271, @1851-1856 |
| tcp/udpForwarding 中继 | — | 是（原生客户端专用） | 已实现未验证 | @2543-2589 |
| 订阅/JSON 契约 | 不支持 | 不支持 | 不支持 | §4 证据 |

> 状态列口径：本任务为只读静态核验，凡"代码存在 + 路径自洽"一律记 `已实现未验证`，不虚标"已验证"。需在目标机跑 §12 命令后才可升级为"已实现并验证"。

---

## 6. 菜单与调用链

**hy2-panel-b.sh 主菜单（@3496-3520）**

| 菜单项 | 函数 | 行 | 配置写入 | 服务操作 |
|---|---|---|---|---|
| 1 服务端 | `server_menu` | @2732 | — | — |
| 1-1 多节点管理 | `node_menu` | @1502 | 见下 | 见下 |
| 1-2 服务端日志 | `server_logs` | @3475 | — | `journalctl -u hysteria-server[@name]` |
| 1-3 服务管理 | `server_ctl_menu` | @2760 | — | `systemctl start/stop/restart hysteria-server[.service/@name]` |
| 1-4 查看客户端配置 | `client_menu` | @3248 | — | — |
| 1-5 分流管理 | `shunt_menu` | @2843 | 就地改节点 yaml `acl:/outbounds:` | `shunt_apply`→`validate_node_cfg`→restart @3008-3016 |
| 2 客户端 | `client_dashboard` | @3065 | — | — |
| 2-1 节点管理 | `cli_node_menu` | @3105 | `hy2_client/nodes/*.yaml` | — |
| 2-2 当前节点设置 | `cli_node_settings` | @3132 | 改 `current.yaml` | 提示手动重启 |
| 2-3 代理设置 | `client_ports_edit` | @2143 | `current.yaml` 的 socks5/http listen | 条件 restart @2192-2193 |
| 2-4 客户端服务 | `client_ctl_menu` | @2324 | 生成 unit @2011 | `enable --now`/stop/restart/status |
| 2-5 诊断 | `cli_diag_menu` | @3176 | — | `client_health`/`client_do_proxy_probe` |
| 2-6 日志 | `client_do_logs` | @2341 | — | `journalctl -u hysteria-client` |
| 2-7 内核管理 | `cli_kernel_menu` | @3193 | 写 `/usr/local/bin/hysteria` | — |
| 2-8 带宽默认值 | `bw_menu` | @58 | `bw.env` @39-56 | 可选 restart @135 |
| 2-9 中继管理 | `relay_menu` | @2687 | `relay.conf`/`client-relay.yaml`/unit | `restart/enable` relay @2656 |
| 3 状态与诊断 | `diag_menu` | @2811 | — | `systemctl --failed` @2832 |
| 4 系统与内核 | `sys_kernel_menu` | @3045 | — | install/update/uninstall |
| s / c / b | `show_status_overview` / `client_dashboard` / `bw_menu` | @3373/@3065/@58 | — | — |

**多节点子菜单（@1504-1567）**：1 `node_list`(@1432)｜2 `node_add`(@1310，写 `/etc/hysteria/<n>.yaml` + `hysteria-server@<n>.service` enable @1412)｜3 启停（`node_pick`→`validate_node_cfg`→systemctl @1523-1546）｜4 删除（备份 `/tmp/hy2-node-del-bak/` @1553-1554 → stop/disable → `rm` 配置/证书/ECH → `daemon-reload` @1555-1559）｜5 `node_export_all`(@1298)｜6 `node_show_client`(@1485)｜7 `server_edit_config`(@2800→`modify_config` @3276)。

**hy2-panel.sh 与 hy2-panel-b.sh 的关系**：旧版 7 项菜单（@642-678：安装/卸载/更新/重启/客户端管理/修改配置/查状态）与 -b 的服务端子集一一对应；-b 改名重排为 4 个一级域并把 `install` 下沉到"4→3"。**-b 不调用旧版，旧版不含多节点/客户端/分流/总状态**。两版 `create_shortcut` 都外链旧版 URL（@798 / @106），即用户按 README 或 `catmihy2` 装到的永远是 v1.1.0。

**hy2-panel-b.sh 全函数表（120 个，`行号:函数`，每行 3 个）**

| # | 函数 | 函数 | 函数 |
|---|---|---|---|
| 1 | 33:load_bw_env | 39:save_bw_env | 58:bw_menu |
| 2 | 115:bw_apply_to_current | 144:show_banner | 160:print_info |
| 3 | 164:print_error | 168:print_ok | 172:print_warning |
| 4 | 177:uri_encode | 186:generate_port | 217:select_masq_domain |
| 5 | 245:extract_cert_domain | 257:cert_not_expired | 262:cert_is_trusted |
| 6 | 267:find_key_for_cert | 276:clean_input2 | 281:scan_certs |
| 7 | 383:ask_cert | 508:ask_port_hopping | 555:ask_obfs |
| 8 | 573:ask_ech | 628:cert_key_type | 640:bw_read_field |
| 9 | 655:ask_srv_congestion | 696:ask_cli_traffic | 728:cli_traffic_block |
| 10 | 752:srv_cc_block | 783:gen_selfsigned_cert | 795:create_shortcut |
| 11 | 805:install_hysteria | 936:create_server_config | 986:create_client_config |
| 12 | 1062:ensure_node_dirs | 1066:sanitize_node_name | 1078:scan_nodes |
| 13 | 1091:node_file | 1096:node_get | 1113:detect_public_ip |
| 14 | 1121:node_export_client | 1298:node_export_all | 1310:node_add |
| 15 | 1432:node_list | 1453:node_pick | 1485:node_show_client |
| 16 | 1502:node_menu | 1576:validate_node_cfg | 1649:validate_client_cfg |
| 17 | 1681:detect_lan_ip | 1693:ensure_client_dirs | 1697:hy_client_arch |
| 18 | 1706:client_kernel_install | 1746:client_parse_uri | 1826:client_node_import_menu |
| 19 | 1929:cc_traffic_tune | 1977:client_node_pick | 2010:client_ensure_unit |
| 20 | 2029:client_start | 2038:client_stop | 2039:client_restart |
| 21 | 2040:client_status | 2043:client_node_list | 2072:client_logs |
| 22 | 2075:client_health | 2143:client_ports_edit | 2204:client_write_lan_mihomo |
| 23 | 2226:show_proxy_snippet | 2251:cc_addr_free | 2258:cc_find_free |
| 24 | 2271:cc_client_module | 2324:client_ctl_menu | 2341:client_do_logs |
| 25 | 2347:client_kernel_version | 2357:client_node_switch | 2364:client_show_current |
| 26 | 2381:client_do_proxy_probe | 2395:uninstall_hysteria | 2439:update_hysteria |
| 27 | 2457:server_port | 2458:server_password | 2459:server_domain |
| 28 | 2460:client_server | 2463:view_client_config | 2478:relay_list |
| 29 | 2493:relay_add | 2517:relay_del | 2526:relay_server_info |
| 30 | 2543:relay_gen_config | 2592:relay_server_set | 2631:relay_service_unit |
| 31 | 2648:relay_start | 2665:relay_stop | 2674:relay_status |
| 32 | 2687:relay_menu | 2732:server_menu | 2760:server_ctl_menu |
| 33 | 2800:server_edit_config | 2811:diag_menu | 2843:shunt_menu |
| 34 | 2876:shunt_show | 2904:shunt_add_outbound | 2956:shunt_add_rule |
| 35 | 2985:shunt_del_rule | 3008:shunt_apply | 3018:shunt_clear |
| 36 | 3035:sys_kernel_version | 3045:sys_kernel_menu | 3065:client_dashboard |
| 37 | 3105:cli_node_menu | 3132:cli_node_settings | 3176:cli_diag_menu |
| 38 | 3193:cli_kernel_menu | 3208:cli_parrot_toggle | 3235:client_node_delete |
| 39 | 3248:client_menu | 3276:modify_config | 3373:show_status_overview |
| 40 | 3475:server_logs | 3488:show_menu | 3526:main |

---

## 7. 配置生成与合并机制

| 维度 | 结论 | 证据 |
|---|---|---|
| 写入方式 | **全量 heredoc 重建**：`create_server_config` @953-981、`node_add` @1373-1400、`create_client_config` @1029-1049、`node_export_client` @1229-1272 | 均为 `cat > file <<EOF` |
| 是否覆盖手工修改 | **是**。default 节点重装/重生成即整体覆盖；`modify_config` 只 sed 局部行 | @953, @3311-3347 |
| 安装前备份 | 有：`/tmp/hysteria-preinst-<mmddhhmmss>.tar.gz`（含 `/etc/hysteria` + `$INSTALL_DIR`），打印精确恢复命令 | @818-820 |
| 卸载前备份 | `/tmp/hysteria-uninstall-bak/hysteria-<mmddhhmm>.tar.gz` | @2410-2412 |
| 删除节点前备份 | `/tmp/hy2-node-del-bak/node-<n>-<mmddhhmm>.tar.gz` | @1553-1554 |
| 回滚机制 | **无自动回滚/无版本栈**，仅"手工 `tar -C / -xzf` 还原" | @820 文案 |
| 校验方式 | `validate_node_cfg`：yaml.safe_load 深校验 → listen 格式/越界 → cert/key 存在且 hysteria 用户可读 → obfs 密码缺字段 → ech keyPath 存在 → 端口与其它节点/非 hysteria 进程冲突；返回 `errs>0?1:0` | @1576-1646 |
| 校验触发点 | 新增节点启动前 / 节点启停重启 / 菜单 5 手工验证 / 分流应用（共 5 处）；**default 节点的 `install_hysteria` 与 `modify_config` 不校验**（install 体内 validate=0） | @1408, @1532, @1539, @1545, @3011 |
| 客户端校验 | `validate_client_cfg`：server/auth/sni(或 ECH)/ECH 版本 | @1649-1672 |
| 局部改写的实现 | 混合 `sed -i`（@3291-3294, @3311-3347）与 `python3` re 块（@1953-1968, @2927-2949, @2971-2981, @3020-3028） | 非幂等，依赖固定格式 |
| **PCC 不得直改的文件** | `/etc/hysteria/config.yaml`、`/etc/hysteria/<node>.yaml`、`/etc/hysteria/server*.crt/.key`、`cert-*` 与 `key-*`、`ech*.pem`；`/root/catmi/hy2/config.yaml`、`bw.env`、`relay.conf`、`relay-server.conf`、`nodes/<n>/share.txt`；`/root/catmi/hy2_client/current.yaml`、`nodes/*.yaml`；`/usr/local/bin/catmihy2`；`/etc/systemd/system/hysteria-{client,relayclient}.service`；`/etc/systemd/system/hysteria-server.service.d/override.conf` | 上列各写入点 |

---

## 8. 更新与运行机制

| 项 | 值 | 证据 |
|---|---|---|
| 内核二进制 | `/usr/local/bin/hysteria`（`get.hy2.sh` 安装）；kctl 额外探测 `/usr/bin`、`$HY2_ROOT/hysteria`、`command -v` | @1691, @1719-1723；kctl @96-102 |
| systemd 单元 | ①`hysteria-server.service`（default 节点）②`hysteria-server@<name>.service`（官方模板实例）③`hysteria-client.service`（脚本生成 @2011-2025，`ExecStart=… client -c current.yaml`）④`hysteria-relayclient.service`（@2632-2645） | 见左 |
| 单元文件位置 | `/etc/systemd/system/`（客户端/中继为脚本写入）；`log.sh` 写 `/etc/systemd/system/hysteria-server.service.d/override.conf` | @2011, @2632；log.sh @5-6 |
| 更新流程 | `bash <(curl -fsSL --max-time 120 https://get.hy2.sh/)` → 遍历 `hysteria-server@*` restart → restart `hysteria-client` → restart default | @2439-2454 |
| 启停 aggregate | 卸载/更新用 `systemctl list-units "hysteria-server@*" --type=service [--all] --no-legend` 遍历 | @2421, @2451 |
| `log.sh` 作用 | 建 `/root/hy2/logfile.txt`(664) → 写 override `StandardOutput/StandardError=append:` → `daemon-reload` → restart → status → 生成 `/usr/local/bin/cleanup_logs.sh` → cron `0 1 */3 * *`（去重） | log.sh @18-72 |
| `unlog.sh` 作用 | 仅重写同一 cleanup 脚本 + cron `0 1 * * *`；**不移除 override、不还原 journald 输出**（"取消"不完整） | unlog.sh @15-39；grep `override` = 0 |
| cleanup 实际行为 | `find "$LOG_FILE" -type f -mtime +7 -exec rm -f {} \;` 对单文件只在整文件 >7 天时删除，**不裁剪内容**（与注释意图不符） | log.sh @58；unlog.sh @25 |
| 并发保护 | `flock -n 9` on `/tmp/hy2-panel.lock`（可由 `HY2_PANEL_LOCK` 覆盖），失败 exit 1 | @3526-3532 |

---

## 9. 非交互式调用能力

| 维度 | 结论 | 证据 |
|---|---|---|
| argv | **不支持**。`main "$@"` 有传参，但 `main()` 体从不引用 `$1`/`$@`；`fast-hy2.sh` 连 `main` 都没有 | @3526-3541, @681-689, fast @1-183 |
| 子命令 | 无。所有分支靠 `read` 选号 | `read -p`/`read -r` 共 119 处 |
| 环境变量 | 少量且非契约：`BW_ENV_FILE`、`CLIENT_BW_UP/DOWN`、`CLIENT_AS_SERVER_LIMIT`、`SRV_IGNORE_CBW_ON`、`HY2_PANEL_LOCK`、`NODE_PUBLIC_IP`、`CLIENT_LAN_IP`（kctl: `HY2_ROOT`） | @29-30, @1114, @1268, @3528；kctl @98 |
| JSON 输出 | 面板**无**；仅 `kctl.sh` 有 `--json`（全局预扫描 @27-33） | kctl @36-91 |
| 退出码 | 面板：`exit 1` 非 root / `exit 130` EOF / `exit 0` 菜单 0；**无业务码** | @11, @3509, @3511 |
| 幂等性 | **非幂等**：重装覆盖配置、`bw_apply_to_current` 反复删块再追加、`client_ports_edit` 依赖固定 yaml 结构 | @121-131, @1958-1960 |
| 结论 | 面板层零非交互能力；唯一可编排入口是 `kctl.sh`（只读） | §10 |

---

## 10. kctl.sh 状态

> **2026-12-05 增补**：内核侧 `kctl.sh` 在 `3d6f6a1`（分支 `pcc/2.1-min-fixes`）新增了两条
> **只读**命令 —— `server relay list --json`（`relay.conf` / `relay-server.conf` /
> `client-relay.yaml` / `hysteria-relayclient.service` 的结构化状态 + `ready`）与
> `server shunt show --name N --json`（某节点 `acl` + `outbounds`，含 `mode` 与 `default`）。
> 两者都不回显凭据（只给 `auth_set` / `has_username` / `has_password`，`http` 出站的
> `url` 里 `user:pass@` 会脱敏成 `***@`）。
> **PCC 侧的消费方**：`server/pcc/hy2.py` + `GET /api/client/hysteria2/overview`。
> 下表是 `515dee0` 时点的核验结果，除"只读能力清单变长"外其余结论不变。
> 写命令仍是 `UNSUPPORTED`；HY2 的所有写操作继续走面板 PTY 菜单（D-006 修订块）。
>
> **增补（2.1 · Web 建节点）**：上句"写操作全部 UNSUPPORTED"对 **`service *` / `client *`**
> 仍然成立，但 **建节点**早就有一条非交互写入口了 —— `kctl.sh server node create`
> （`kctl.sh:912-` → 机器入口 `hy2-panel-b.sh __node_create` → `node_add_noninteractive`，
> 复用面板的 `create_server_config`）。它**要 root**、要 `--name`/`--port` 以及
> `--domain` 或 `--cert/--key` 二选一，可选 `--obfs` / `--bandwidth up:down`。
> **2.1 追加（PCC 建节点表单跟着 capabilities 走）**：内核 `kctl.sh` 后来补了
> `--hop 起-止` / `--ech on|off [--ech-domain D]` / `--congestion bbr|reno` /
> `--bbr-profile standard|aggressive|conservative` / `--cert-mode copy|link|auto`
> （`kctl.sh:31-34`、`:190-191`、`:1332-1372`）。PCC 的判定口径是**只看 capabilities**：
> `options` 里出现某个开关 → 对应字段可设置；默认值读
> `capabilities.server.node.create.defaults`；枚举、`--hop` 的区间/跨度、ECH 的版本闸门
> （≥2.12.3）从同一段的 `note` 解析（解析不到才用 `server/pcc/hy2.py` 里标注了 kctl.sh
> 出处的兜底值）。**旧 kctl（options 里一个都没有）仍显示"不可设置 + 原因"**；请求里带了
> 新选项时 PCC 回 409 明确拒绝，绝不静默丢弃。`--hop` 的起点必须等于 `--port`
> （内核 exit 2 拒绝），前端联动 + 校验、后端再拦一次（400，零 kctl 调用）。
> PCC 现在把这条路接成 `POST /api/client/hysteria2/node`（`server/pcc/api_hy2.py`）：
> PCC **不生成 yaml、不写 `/etc/hysteria`**，只做参数校验 + 透传 + 把内核的
> code/message 原样显示；表单默认值取自面板"回车即用"的值（`server/pcc/hy2.py`
> `CREATE_DEFAULTS`，每项标注 `hy2-panel-b.sh:行号`）。建完**不会自动启动**。
>
> **增补（2026-12-07 · RN 运行态：内核已升级到 2.14.0）**：目标机 RN 的 hysteria 内核已从
> `v2.12.3`（commit `e1366b17`）升级到 **`v2.14.0`**（commit `c2b181e0`，`linux/amd64`，
> sha256 `fc25edff9948708cb00a4ff01f3bccde677660aca050133bb1ad46c6860362d2`；旧版备份
> `/usr/local/bin/hysteria-2.12.3.bak`，sha256 `8c7a68a9…`，一键回滚脚本
> `/root/hy2-upgrade-backups/rollback-2.12.3.sh`）。3 个现役节点 `hnode1401` / `hnode2113` /
> `rnhy2-1` 全部重启验证通过（单节点断流 2.4–2.6s，真实客户端 `connected to server` 并拿到出口 IP），
> `kctl server doctor` 报 `core: 2.14.0`、0 error（warn 仍是既有的 firewall.range_hint / ipv6.quic）。
> **对本档案结论的影响**：2.14.0 把 ACL 换成 expr 引擎（`acl.rules` / `acl.rulesFile`，可按
> `auth.id`、`client.ip` 匹配；legacy `acl.file`/`acl.inline` 仍兼容），于是**按用户分流在 RN 上
> 从"写入被版本闸拒绝 / 静默不生效"变成真正可用**：真内核实测 alice→IPv6 出口、bob→IPv4 出口
> （同一节点、同一目标，`--match user` 由 kctl 写入 `acl.rules`）；同一份配置在 2.12.3 备份二进制上
> 仍被静默忽略（alice 照样走 v4），说明硬闸的必要性不变。本档案其余静态审读结论（kctl 只读边界、
> 面板函数契约等）**不受内核升级影响**，仍是 `515dee0` 时点的事实。证据：`/tmp/hy2-upgrade/`（RN）。

| 项 | 核验结果 | 证据 |
|---|---|---|
| 实际行数 | **345**（与任务描述一致） | `wc -l` |
| 权限 | `-rwx--x--x`（组/其他仅执行，无读权限 —— 与仓库内其它文件不一致，`git status` 干净说明已入库） | `ls -la` |
| 只读能力清单 | `version`、`capabilities`、`status`（service+nodes）、`service status` | @329-339 |
| 写操作 | `service start/stop/restart` → `UNSUPPORTED`/exit 3；`client *`、`server *` 全部 → `UNSUPPORTED`/exit 3 | @316-324, @333-338 |
| 读 systemctl 的方式 | `systemctl is-active hysteria-server.service`、`is-enabled`、`list-units --all --plain 'hysteria-server@*'`；均经 `subprocess.run(timeout=8)` | @177-194, @264-281 |
| 读配置的方式 | `glob.glob("/etc/hysteria/*.yaml")` 逐行正则取 `listen:`/`sni:`（**无 YAML 解析器**，容错为 errors="replace"） | @198-215 |
| capabilities 是否含 role | **是**：`{"schema":1,"role":"server","commands":{…}}`，注释说明"HY2 没有 PCC 侧客户端管理，固定 server" | @159（字符串 @158） |
| 为何写操作全 UNSUPPORTED | 三重代码证据：①头注释设计约束"本文件不实现配置生成/证书/服务控制"、"HY2 已被产品决策排除在 PCC 完整管理之外：仅只读" @4-9；②`cmd_capabilities` 把 12 条写命令硬编码 `supported:false, reason:"HY2 由 SSH 手工管理，PCC 仅只读"` @154-157；③`cmd_service` 的 start/stop/restart 直接 `_json_fail UNSUPPORTED … 3` @320-321，`client`/`server` 分支同样 @333-338 | 见左 |
| 额外风险 | 顶层 dispatch 无守卫：**source 时无参分支执行 `exit 2`（@343）会杀掉调用方 shell**；未知命令返回 3 而非 2（@344） | @327-345 |

---

## 11. 已确认的问题（均有代码证据）

| # | 问题 | 证据 |
|---|---|---|
| 1 | **`main()` 不读 argv**：三个面板均 `main "$@"` 但函数体无 `$1`/`$@`，`fast-hy2.sh` 无 main | @3526-3539, @681-687, fast @1-183 |
| 2 | **无 `BASH_SOURCE` 守卫**（三文件 grep=0）→ `source` 即启动交互菜单；且 -b 的 main 先 `exec 9>` 取 flock、再 `create_shortcut` 写 `/usr/local/bin/catmihy2` | @3529, @3535；grep 计数 |
| 3 | `kctl.sh` 亦无 source 守卫，source 时 `exit 2` 终止调用者 shell | @340-343 |
| 4 | `shunt_show` 的 python 块用了 `re` 却只 `import sys` → 菜单"服务端→5→1 查看当前分流"必抛 `NameError` | @2878-2891（`import sys` @2879 后直接 `re.search`） |
| 5 | `/root/catmi/hy2/config.yaml` **不是合法 YAML**：以 `  - name:` 起始且无 `proxies:` 头，中间夹 `*****` 分隔行 → 只能人读，任何解析器都会失败 | @1029-1049（分隔行 @1045） |
| 6 | 使用未定义颜色变量 `${CYAN}`（仅定义 RED/GREEN/YELLOW/BLUE/PLAIN）→ 输出空串 | 定义 @4-8；使用 @2061 |
| 7 | 死代码/空分支：`cc_client_module` 定义无调用；`if [[ ! -d "$fp" ]]; then :; fi`；`sed -i … /dev/null` | @2271；@1841；@1892 |
| 8 | 文案与代码不符：提示"默认 socks5 10808 被占用"，实际默认 26542/26543 | @1851-1853 |
| 9 | `create_shortcut` 把快捷方式指向**旧版** `hy2-panel.sh`（v1.1.0）而非 -b（v2.1.6） | @796-800；旧版 @104-108 |
| 10 | `server_port()` 正则只配 `listen: ":PORT"`，端口跳跃区间或新节点 yaml 取不到 → 中继回退地址可能为空 | @2457, @2532-2533 |
| 11 | `unlog.sh` 不移除 override → 日志重定向无法撤销 | log.sh @29-33；unlog.sh 全文 |
| 12 | cleanup 脚本 `find <file> -mtime` 逻辑错，不会裁剪 7 天前内容 | log.sh @58；unlog.sh @25 |
| 13 | `fast-hy2.sh` 无 root 检查（全仓唯一），且 `return $port` 返回值被截断(>255) | fast @1-51（无 EUID）；@29-31 |
| 14 | 卸载不对称：-b 不删 `/usr/local/bin/catmihy2` 与内核；旧版删 `catmihy2` | @2395-2436 vs @252 |
| 15 | 默认证书算法不一致：-b 用 RSA2048+SAN，旧版/fast 用 EC prime256v1，后者无 SAN | @786-788 vs @94-96 / fast @41-43 |

---

## 12. 未证实的问题（部署事实，需在目标机核实）

| 说法 | 性质 | 核实命令（只读，不改系统） |
|---|---|---|
| "客户端在 CC 上未安装该客户端" | **部署事实，非代码问题**。本仓库包含完整客户端能力，但"某台机器是否装了"只能上机查 | `systemctl status hysteria-client.service --no-pager`；`ls -l /usr/local/bin/hysteria`；`ls -l /root/catmi/hy2_client/current.yaml /root/catmi/hy2_client/nodes/`；`kctl.sh status --json`（`installed`/`service.active`/`nodes`） |
| 端口跳跃能自动配 nft/iptables | 代码只**检测**冲突（`iptables -t nat -S PREROUTING` @537-539），实际下发由内核完成，未经本仓库验证 | `hysteria version`；`iptables -t nat -S PREROUTING | grep -E 'dport'`；`nft list ruleset` |
| ECH 在 2.12.3 上 configList 提取可行 | 有失败容错（解析不到仅告警 @906），未实测 | `hysteria version`；`ls -l /etc/hysteria/ech*.pem`；`awk '/BEGIN ECH CONFIGS/,/END ECH CONFIGS/' /etc/hysteria/ech.pem` |
| Brutal/带宽真实生效 | 仅写 yaml，无实测数据 | `hysteria version`；对端 iperf3/实测吞吐 |
| mihomo 识别 `ports:`/`hop-interval`/`fingerprint` | 字段由脚本写入（@1004, @1000, @1245），兼容性未验证 | 目标端 mihomo 版本 + 配置校验 `mihomo -t -f <cfg>` |
| 第三方客户端 parse `pin=`/`ech=` | 代码注释称已做 percent-encode 规避 `+` 被吞（@176, @1176），未验证 | 用目标客户端导入 `nodes/<n>/share.txt` 试连 |
| `catmihy2`/README 安装的到底是哪版 | 代码外链旧版（见 §11-9），线上文件内容需比对 | `cat /usr/local/bin/catmihy2`；`curl -fsSL <URL> | grep -m1 'Version:'` |

---

## 13. 当前不建议修改的稳定模块

| 模块 | 行 | 理由 |
|---|---|---|
| `bw.env` 语义层（默认值/方向对偶/防呆） | @28-138, @752-780 | 方向换算（client.up↔server.down）有完整注释与 0 值语义，改动易引发"限速反了"的生产事故；外部只读即可 |
| 节点 yaml 读写原语 `node_file`/`node_get` | @1091-1110 | 全项目所有读写都依赖这套 awk 固定结构契约，改一处即波及导出/列表/校验/状态 |
| `validate_node_cfg` | @1576-1646 | 唯一启动前闸门（YAML+端口+权限+冲突），是防"起了但连不上"的关键 |
| systemd 单元生成 `client_ensure_unit`/`relay_service_unit` | @2010-2027, @2631-2646 | 幂等覆盖写，字段最少且与 `ExecStart` 参数强耦合；重构收益低风险高 |
| `kctl.sh` 只读契约（capabilities/status/退出码） | @143-162, @165-250, @316-324 | 已对外承诺 `schema:1` + `role:server`，被 PCC 消费。~~任何写能力加入都会破坏"HY2 仅只读"的产品决策~~ → **修订（2026-12-05，D-006）**：产品侧已解除"UI 只读"，但 kctl 仍然**只有只读命令**，写操作继续由面板 PTY 菜单承担；因此本契约本身不需要放宽 |
| `log.sh` override 写入段 | log.sh @29-33 | 三行、systemd 原生机制，撤销问题应改 `unlog.sh` 而非本段 |
| 证书扫描/复制 `scan_certs`+`ask_cert` | @281-499 | 8 路径+去重+在用标旗+权限复制（/root 对 hysteria 不可读）已是踩坑产物；`node_export_client` 的 SNI 派生依赖 `extract_cert_domain` |

---

## 14. 与其他档案的交叉引用

| 主题 | 位置 |
|---|---|
| 四核协议能力对比 | `../capabilities/protocol-matrix.md` |
| 服务端/客户端能力总表 | `../capabilities/server-capabilities.md` / `client-capabilities.md` |
| CLI 契约与 kctl 状态 | `../capabilities/cli-interface.md` |
| 「HK2 客户端未安装」等部署事实 | `../issues/unverified.md` |
| 「HY2 只读」的架构决策（2026-12-05 已修订） | `../decisions/architecture-decisions.md` D-006 |
| PCC 的 HY2 只读聚合（节点/中继/分流） | `server/pcc/hy2.py`、`GET /api/client/hysteria2/overview`、`../issues/resolved.md` R-16 |
| PCC 实际如何调用 HY2 | `../pcc/integration.md` |

---

## 15. 出站（outbounds）：支持什么、不支持什么

> **增补（2026-12-05，PCC 2.1「出站与分流」）**。用户问了两件事：
> ① "出口那一块我们没有添加出口的东西，这个内核支持什么协议出口？"
> ② "我 gpt.com 想从指定节点出口出来，有没有方法？"
> 本节是把内核实现**逐行核对**后的答案（不是猜），PCC 的展示层
> （`server/pcc/hy2.py` 的 `SHUNT_OUTBOUND_TYPES` / `shunt_display()`、HY2 工作区的
> 「出站与分流」Tab）只消费这一份结论。

### 15.1 支持什么

**支持（面板能写进节点 yaml 的）：`socks5`、`http`**；另有一个内置的 `direct`（直连）。
`direct` 不需要写进 `outbounds` 也生效：节点没有 acl/outbounds 时，所有流量就是直连。

| 出站类型 | 面板能新增 | 认证 | UDP | 代码证据 |
|---|---|---|---|---|
| `direct` | —（内置，不用写） | — | 支持 | `hy2-panel-b.sh:2999`（注释"出站类型: direct / socks5 / http"） |
| `socks5` | ✅ 菜单「2 添加 socks5 出站」 | `username` / `password`，均可选 | 支持 | `hy2-panel-b.sh:3054` `shunt_add_outbound "$nf" socks5`，写 `socks5: {addr, username?, password?}` |
| `http` | ✅ 菜单「3 添加 http 出站」 | 账号密码写在 `url` 里（`http://user:pass@1.2.3.4:8080`） | **不支持**（会被拒绝） | 同一个函数 `$typ=http` 分支，写 `http: {url}`；`FEATURES.zh.md §3.16`「http 出站不支持 UDP」 |

补充两条实测口径：

* **凭据不回显**：面板与人读文本里能看明文，但 `kctl server shunt show --json` 只给
  `has_username` / `has_password`，`http` 出站的 `url` 里的 `user:pass@` 会脱敏成 `***@`
  （`kctl.sh` 的 `redact_url`）。PCC 的展示层也只报"有没有账号/密码"。
* **默认出口 = `outbounds` 第一项**，不是"默认直连"（`kctl.sh:838-839` 的 `note`）；
  ACL 自上而下**命中第一条就停**（`FEATURES.zh.md §3.16`）。

### 15.2 不支持什么

* **没有** VMess / VLESS / Trojan / Shadowsocks(SS/SSR) / Hysteria(2) / TUIC / WireGuard /
  Snell / mieru 等出站。判定依据不是"没找到"，而是三处正面证据：
  1. `shunt_add_outbound` 的 `$typ` 只有 `socks5` 与 `http` 两个分支（`hy2-panel-b.sh:3054-3105`），
     菜单里也只有这两项写入口（`hy2-panel-b.sh:3010-3011`）；
  2. 面板源码里 `vmess|vless|trojan|shadowsocks` **一次都没出现**（grep 计数 0），
     不会写出其它 `type:`；
  3. `FEATURES.zh.md §3.16` 原文：「本项目**没有 HY2 原生出站**，想链 HY2 时用 socks5 接下游 HY2 client」。
* **没有"HY2 → HY2"的链式出站**：想让流量从另一台 HY2 节点出去，必须在**下游机器**上跑一个
  hysteria 客户端（它会开 socks5/http 本地端口），再把这个 socks5 当本节点的出站。
* **客户端侧没有分流**：`shunt_*` 只改服务端节点 yaml（`/etc/hysteria/*.yaml`），
  客户端 yaml 里没有 acl/outbounds。

### 15.3 一个域名想走指定出口：gpt.com 的配法

顺序是**先有出站、再加规则**（少一步都不生效）：

1. 在能提供出口的机器上开一个 socks5 —— 本机再跑一个 hysteria 客户端就会开 socks5；
2. 菜单 `1 服务端 → 5 分流管理 → 2 添加 socks5 出站`：名字 `socks01`，地址 `127.0.0.1:33934`；
3. 同一个菜单 `4 添加分流规则` → 自由填写 `socks01(suffix:gpt.com)`；
4. 想"其余流量仍直连"就再加一条兜底 `direct(all)`，**必须放在最后**（命中第一条就停；
   一条都不命中时走 outbounds 第一项，所以顺不顺序都会影响结果）；
5. 保存后面板 `shunt_apply` 会重启该节点（断几秒）。**分流编辑没有自动备份**，
   改之前先 `cp /etc/hysteria/<节点>.yaml /root/<节点>.yaml.bak`。

风险（`FEATURES.zh.md §3.16` 已写明，这里再钉一次）：`validate_node_cfg` **不校验 ACL/出站语义**，
出站名写错、规则语法错、geoip 库下载失败都只在重启时才炸 —— 节点可能直接起不来。

### 15.4 为什么 Web 里**当时**不能"加出站"（历史记录 · 已被 §15.5 取代）

> ⚠️ 本节是 PCC 2.1 第一期做"只读展示"时的判断留档。内核随后补齐了四条非交互写命令
> （`server shunt outbound add / rule add / rule delete / apply`），Web 里**现在能加了**，
> 现状与契约见下面 **§15.5**。本节保留是因为它记录了"当时内核到底缺什么"，
> 也是 `tests/test_hy2_egress.py` 钉住的证据。

PCC 2.1 第一期只做**只读展示**，原因全是可核对的硬事实：

| 阻塞点 | 证据 |
|---|---|
| 面板写入口是**纯交互**，无法非交互调用 | `hy2-panel-b.sh:3054 shunt_add_outbound` 逐项 `read -r`（名称 → 地址/URL → 用户名 → 密码） |
| kctl **没有写命令** | `kctl.sh:1072-1077`：`server shunt` 只有 `show`，其它操作直接 `INVALID_ARGUMENT` 并提示"增删规则请在面板『服务端→5.分流管理』里做" |
| PCC 不自己改内核配置 | 本档案 §7「PCC 不得直改的文件」；`server/pcc/hy2.py` 只调 kctl |
| 写完成必须重启节点，且无备份 | `shunt_apply`（`hy2-panel-b.sh:3159-3168`）`validate_node_cfg` → `systemctl restart`；分流编辑无自动备份 |

**内核侧要补的（一句话）**：给 kctl 增加一条非交互写命令
`kctl server shunt add-outbound|add-rule|del-rule --name N … --json`（自带 ACL 语法校验 + apply/回滚），
PCC 就能把「出站清单 + 条件 → 出口」直接做成表单。

PCC 侧的现状就是这一节的可视化：`GET /api/client/hysteria2/overview` 的 `egress` 块
（出站清单 / 规则「条件 → 出口」/ 默认出口 / 协议能力清单 / 写入口不可用的原因）。

### 15.5 写入口已补齐：Web 里"加出站 / 加规则 / 删规则 / 应用"（PCC 2.1 追加）

内核侧把 §15.4「内核侧要补的」那句话实现了，命令名跟当时的建议基本一致（`outbound add` /
`rule add` / `rule delete` / `apply`，不是连字符形态）。PCC 这边**只透传**，一个字节都不写：

| PCC 端点（全部 `admin` + `nodes.manage`，client 角色 403） | 透传的 kctl 命令 |
|---|---|
| `POST /api/client/hysteria2/shunt/outbound` `{node,tag,type,addr,port,user?,pass?}` | `server shunt outbound add --name N --tag T --type socks5\|http --addr H --port P [--user U --pass P]` |
| `POST /api/client/hysteria2/shunt/rule` `{node,match,value,outbound}` | `server shunt rule add --name N --match domain\|keyword\|ip\|regexp --value V --outbound T` |
| `DELETE /api/client/hysteria2/shunt/rule` `{node,index \| value}` | `server shunt rule delete --name N (--index I \| --value EXPR)` |
| `POST /api/client/hysteria2/shunt/apply` `{node}` | `server shunt apply --name N` |

三条硬约定（都在 `server/pcc/hy2.py` 里，测试在 `tests/test_hy2_shunt_ops.py`）：

1. **写与应用分开**：三个写命令的内核输出就是 `applied:false`（`kctl.sh` 的
   `server.shunt.outbound.add` / `rule.add` / `rule.delete` 的 `"restarts_service": false`）。
   PCC 原样透出并提示"已写入，尚未生效"，apply 是**单独一次请求**——用户要能先看再应用。
2. **出站名（tag）字符集**：`^[0-9A-Za-z_]{1,32}$`。前端 `web/src/lib/hy2ShuntForm.ts`
   做**实时**校验（带"连字符会被拒"的人话），后端 `hy2.validate_outbound()` 用同一条正则
   再拦一次并**零 kctl 调用**，内核 `shunt_tag_check()` 是最后一道闸。三处口径一致有测试钉着。
3. **口令不回显**：`command` 回显里 `--pass` 的值是 `***`；响应只给 `has_pass`
   （内核 `hy2_machine_shunt_outbound_add` 也是只回 `has_user`/`has_pass`）。

apply 的**五态**（内核 `hy2-panel-b.sh:3727-3736` / `shunt_apply_core`）与 PCC 的 HTTP 映射：

| 内核 code | 含义 | PCC HTTP |
|---|---|---|
| `OK` | 校验 + 预检 + 重启后确认 `active` | 200（`state:"OK"`） |
| `ROLLED_BACK` | 新配置起不来，已回滚到写前备份并确认 `active` | 409（detail 带 `kernel_error` / `rollback_backup`） |
| `ROLLBACK_FAILED` | 回滚后仍不 `active` | 500（detail 带备份路径 + `manual_command`） |
| `VALIDATION_FAILED` / `PREFLIGHT_FAILED` | 静态校验 / 内核预检没过（生产文件未改） | 400 |
| `RESTART_FAILED` | 重启失败且无备份可回滚 | 500 |

其余 code 的映射与「建节点」同一张表：`CONFLICT→409`、`INVALID_ARGUMENT→400`、
`NOT_FOUND→404`、`PERMISSION→403`、kctl 缺失（`DEPENDENCY_MISSING` / `MISSING_DEPENDENCY`）→`503`。

前端表单在 `web/src/components/Hy2Workspace.tsx` 的 `Hy2ShuntTab`：两个表单的每一格都有
`<Help>`（文案转写自 `FEATURES.zh.md §3.16 / §3.17`），规则表每行有「删除」，写完给
"已写入，尚未生效"横幅 + 「应用」按钮，应用结果按三态渲染。
