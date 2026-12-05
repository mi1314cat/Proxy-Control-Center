# Mihomo Core 技术档案

```text
项目：mihomo--core
仓库：https://github.com/mi1314cat/mihomo--core
核验分支：main
核验 commit：86e749f6164369f621a80e18d97ad99b49bbed0a
最后核验：2026-12-04
档案状态：已核验（静态代码；未在目标机执行 install/面板/引擎）
证据规范：`文件:行` 均以 HEAD 86e749f 工作树为准；`kctl.sh:行` 指仓库根 kctl.sh
```

> 四内核档案之一。跨内核对比见 `../capabilities/`；PCC 对接见 `../pcc/integration.md`；
> 本档案衍生的裁定见 `../issues/`。


## 0. 元信息表

| 项 | 值 | 核验方式 |
|---|---|---|
| 仓库 | `/root/deepseek/kernel-projects/mihomo--core`（上游 `mi1314cat/mihomo--core`） | `.git/config`、`install.sh:13` |
| 分支 | `main` | `git branch --show-current` |
| HEAD | `86e749f6164369f621a80e18d97ad99b49bbed0a`（"fix(cli): resolve source aliases on removal; declare per-provider isolation"，2026-12-04 20:03:42 +0800） | `git rev-parse HEAD` / `git show --stat` |
| 跟踪文件数 | **89**（磁盘 90 = 89 + 1 个被 `.gitignore` 忽略的 `src/lib/__pycache__/validate.cpython-310.pyc`） | `git ls-files | wc -l`、`git status --ignored` |
| 总行数 | **38960**（全部跟踪文件）；其中 `*.sh` + `*.py` = **34765** | `git ls-files -z | xargs -0 wc -l` |
| 语言构成 | 52 个 `.sh`、21 个 `.py`、12 个 `.md`、`src/VERSION`、`src/manifest.txt`、`tools/git-hooks/pre-push`、`.gitignore` | `git ls-files | sed 's/.*\.//' | sort | uniq -c` |
| 安装清单可下发文件 | **44**（`src/manifest.txt` 中 `^src/` 条目） | `grep -c '^src/' src/manifest.txt` |
| 核验日期 | 2026-12-04 | — |
| 核验方式 | 纯静态：`git log/show`、`grep -n`、`sed -n`、`wc -l`、`find`；**未执行** `install.sh`、未进面板、未动 systemd、未写仓库内任何文件 | 第 12 节 |
| 版本标记 | `src/VERSION` = `52f8a1bab29c`（12 字符内容哈希，由 `tools/git-hooks/pre-push:64-82` 写入） | `cat src/VERSION` |
| 工作区状态 | `git status --porcelain` **空**；本次分析只读 | 见结尾自证 |

> 说明：所有功能断言均给 `文件:行`，行号以 HEAD `86e749f` 工作树为准；README/`docs/` 只作旁证，不作真源。

## 1. 目录结构与职责

| 路径 | 职责 | 证据 |
|---|---|---|
| `install.sh`（706 行） | 引导器：多镜像下载、整包/逐文件、自动更新、装服务端或客户端、进面板 | `:21-42` 镜像链、`:343` `fetch_repo`、`:565` `auto_update`、`:666` `smart_entry` |
| `kctl.sh`（675 行） | 外部调用方用的 CLI 薄适配层（JSON），**不在安装清单** | `:1-25`、`manifest.txt` 44 条无 kctl |
| `src/server.sh`（1631） | 服务端面板：节点/服务/网络/CDN/分享/卸载 | `:1509` `main_menu`、`:1622` 子命令 |
| `src/client.sh`（2179） | 客户端面板：导入节点/provider/出网/分发 | `:1607` `client_menu`、`:2165` 子命令 |
| `src/core_install.sh`（874） | 内核二进制安装 + systemd unit + 基础 `config.yaml`（两端共用） | `:750-771` 基础配置、`:789-815` unit |
| `src/lib/env.sh`（1956） | 共享环境库：路径、端口、命名、Reality dest、合并/校验/重载闭环 | `:27-46` 路径、`:1231` `m_sync`、`:1522` `m_sync_reload` |
| `src/conf/all.sh`（2843） | 全协议批量生成器（`ALL_GEN_IDS` 28 档） | `:614`、`:2549-2673` |
| `src/conf/<协议>.sh` | 单协议面板：增/删/改端口/重建客户端/导出订阅 | 第 5 节 |
| `src/lib/validate.py`（1130） | 严格字段校验（listener / proxy / outbound 三套键集，方向分键） | `:143-225`、`:240-317`、`:769` |
| `src/lib/merge.py`（351） | `config.d/*.yaml` → `config.yaml` 的 listeners 合并 + 来源台账 | `:1-30`、`:261-350` |
| `src/lib/cert.sh` / `cert_sync.sh`（658 / 504） | 证书扫描/自签/配对/落位/钉扎 + LE 续期后副本同步 | `cert.sh:446/514/554`、`cert_sync.sh:108` |
| `src/lib/cdn.sh`（1064） | CDN 回源：绑定表、nginx location 渲染、安全写入、残留检查 | `:178-303`、`:316`、`:506` |
| `src/lib/fw.sh`（479） | 防火墙登记/放行/回收（含 SSH 保护） | `:114/160/103` |
| `src/lib/server_extra.sh`（1032） | 出站 / 规则集 / 端口转发（tunnel）/ SOCKS 入站 | `:348/594/744/886` |
| `src/lib/{dns,dl_route,lan_dispatch,simple_proxy,rules_bind,webui,preset,portcheck}.sh` | DNS、下载通道、LAN 分发、简易节点、分流、WebUI、预置、端口检查 | 各自 `*_menu` |
| `src/share/*` | `share.sh`(945) 面板、`share_client.py`(306) 公共服务适配、`build_sub.py`(358) 订阅合成、`link_check.py`(538) 死链闸门、`lan_server.py`(150)/`lan_config.py`(574) LAN 分发 | 各文件头注释 |
| `src/conf/XRevise.sh`（247） | **不是协议**：生成 UUID / ws path / Reality 密钥对并写 `install_info.env` | `:20 update_env`、`:71 generate_uuid`、`:78 get_reality_keypair`、`:106 generate_all_env` |
| `tests/`（14 个）、`tools/`（13 个） | 真机探针（`probe_matrix.py`/`probe_protos.py`）与静态关卡（`check_wiring.sh`/`check_menu_ids.sh`/`check_manifest.sh` 等） | `tests/probe_matrix.py:1-10`、`tools/check_all.sh:1-20` |

**文件规模（前 12 大，行）**：`conf/all.sh` 2843 / `client.sh` 2179 / `lib/env.sh` 1956 / `server.sh` 1631 / `conf/VLESS.sh` 1549 / `lib/validate.py` 1130 / `conf/Trojan.sh` 1092 / `lib/cdn.sh` 1064 / `lib/server_extra.sh` 1032 / `conf/hysteria2.sh` 998 / `share/share.sh` 945 / `core_install.sh` 874（`wc -l` 实测）。

**模块调用关系（谁调谁）**

| 上游 | 下游 | 关系 |
|---|---|---|
| `install.sh` | `src/core_install.sh`、`src/manifest.txt` | 下载后 `bash core_install.sh`，清单决定下载集合(`install.sh:343-385/392-408`) |
| `server.sh` / `client.sh` | `lib/env.sh` → `ui/core_mgmt/fw/cert/preset/cdn/dns/server_extra` | 一次 source 带入全部库(`env.sh:16-46`、`:1553-1580`) |
| `server.sh` | `conf/<协议>.sh`、`conf/all.sh`、`share/share.sh` | 以 `bash <script> add` 子命令调用，不 source(`server.sh:288-292/369-373`) |
| `conf/<协议>.sh` | `env.sh` 的合并/校验/重载 | 协议脚本只写片段，合并与重载由 `m_sync`/`m_sync_reload` 统一 |
| `client.sh` | `lib/{dl_route,simple_proxy,lan_dispatch,rules_bind,webui,portcheck}` | 循环 source(`client.sh:135-141`) |
| `share.sh` | `share_client.py`、`build_sub.py`、`link_check.py` | 分享内容由 M 生成、生命周期归公共服务(`share.sh:154-160`) |
| `kctl.sh` | `client.sh`（source / `sub` 子命令）、内核 CLI | 只适配，不实现协议(`kctl.sh:1-12`) |

## 2. 核心脚本说明

| 文件 | 入口函数 | 职责 | 关键约束（注释自述） |
|---|---|---|---|
| `install.sh` | `smart_entry:666` / `case "${1}"`:698 | 下载清单文件、装内核、进面板 | 清单是唯一真源；自动更新失败**不得**挡住进面板(`:565-576`) |
| `src/server.sh` | `main_menu:1509`；`init`/`uninstall`:1622-1629 | 服务端全部功能；`init` = `ensure_dirs` + `merge.py` | 两个子命令是给 `core_mgmt.sh` 调的，曾因未实现而递归开面板(`:1600-1620`) |
| `src/client.sh` | `client_menu:1607`；`init`/`uninstall`/`sub`:2165-2179 | 客户端面板；`sub <src>` = `node_add "$@"` | `sub` 是"总链接分发"的非交互入口(`:903-905`) |
| `src/lib/env.sh` | 被 source，无 main | 路径常量、端口协商、命名、Reality dest、`m_sync`/`m_sync_reload` | 客户端必须 `M_NO_SRV_DIRS=1` 再 source(`:57-70`)，否则会在服务端路径建目录树 |
| `src/conf/all.sh` | 参数解析`:79-95` → `gen:653` | 28 档批量生成，端口顺延，失败不中断 | `gen` 第 5 参是**管理协议名**，决定片段文件名(`:639-652`) |
| `src/conf/<协议>.sh` | 各 `add_config`：`VLESS.sh:1073`、`Trojan.sh:542`、`hysteria2.sh:630`、`TUIC.sh:269`、`AnyTLS.sh:413`、`Reality.sh:292`、`Snell.sh:71`、`Mieru.sh:172`、`Sudoku.sh:182` | 单节点生成 + 管理 | 端口必须走 `m_safe_read_port`，EOF 即退出(`env.sh:629-657`) |
| `src/lib/validate.py` | `main():1087` | 严格字段校验，比 `mihomo -t` 更严 | 键集按方向分开(`:565/:769/:919`) |
| `src/lib/merge.py` | `main():261` | listeners 合并 + `.managed.json` 台账 + 原子写 + `.bak` | old∪new 的旧行为已由台账修正(`:1-30`) |
| `src/share/share.sh` | `share_menu:825`；`share_gen_tag_auto:891` | 分享增删停启 | token/TTL/max_uses 归公共服务，M 只做内容与展示 |
| `src/lib/core_mgmt.sh` | `core_menu:325` | 内核版本/安装/更新/脚本更新/切换端 | 脚本更新按 `manifest.txt` 拉全量(`:148-230`) |

**加载顺序（重要，错序即故障）**：`ui.sh` → `core_mgmt.sh` → `fw.sh` → `cert.sh` → `preset.sh` → `cdn.sh` → `dns.sh` → `server_extra.sh`（`env.sh:16-46`、`:1553-1580`）。`env.sh` 在末尾统一带入后四者，理由是"只在 server.sh 里 source 时协议脚本拿不到"(`env.sh:1549-1552`)。

## 3. 服务端功能（实现位置 / 函数 / 是否非交互）

| 功能 | 实现文件:行 | 函数 | 非交互？ |
|---|---|---|---|
| 安装 | `install.sh:392`、`core_install.sh:1`（`INSTALL_DIR`/`SERVICE_NAME`） | `install_server` | **是**：`bash install.sh server`(`:699`) |
| 卸载 | `server.sh:765` / `:862` | `uninstall_service` → `_uninstall_all` | 否：三档 + 输入 `DELETE`(`:880-884`) |
| 内核更新 | `core_mgmt.sh:99` | `core_do_update` | 否：远端不比本地新时 `read` 确认(`:108-112`) |
| 脚本更新 | `core_mgmt.sh:148` | `core_update_scripts`（全成功才覆盖） | 部分：重载询问仅 TTY(`:236-241`) |
| 状态 | `server.sh:55` / `:114` / `:737` | `status_block` / `node_count` / `sys_info` | 否（仅显示） |
| 节点创建（单协议） | `server.sh:240` → `conf/<p>.sh add` | `add_node` | 否 |
| 节点创建（批量） | `server.sh:304/369` → `all.sh` | `all_menu`/`_all_run` | **是**：`all.sh --quick/--only/--dry-run`(`all.sh:79-95`) |
| 节点删除 | `server.sh:398`；`Snell.sh:280`、`Mieru.sh:304`、`Sudoku.sh:431` 等 | `manage_node`/`delete_config` | 否 |
| 节点列表 | `server.sh:127` | `list_nodes`（读 `config.d/*.yaml`） | 否 |
| 配置生成/合并 | `merge.py:261-350`；`server.sh:625` | `update_config` | 否（`bash server.sh init` 可只合并，`:1623-1627`） |
| 端口管理 | `env.sh:233/251/318/347`；各脚本 `random_port`（`VLESS.sh:216`） | `m_port_allowed`/`m_free_port`/`m_resolve_ports` | 函数级可调用，无 CLI |
| 证书 | `cert.sh:446/514/554/291`；`cert_sync.sh:108` | `scan_certs`/`generate_cert`/`ask_cert`/`cert_verify_referenced` | 否；自签走 openssl(`cert.sh:530-548`)，不自建 ACME |
| 重启/重载 | `server.sh:926`；`env.sh:1522` | `svc_menu`/`m_sync_reload`（先 reload 退 restart，失败回滚） | 否 |
| 配置检查 | `server.sh:625-676` 四道关：merge → validate → 证书落位 → `mihomo -t` | `update_config` | 否 |
| 分享链接 | `server.sh:1125` → `share.sh:825/183` | `install_share`/`share_create` | 部分：`share_gen_tag_auto:891` 无交互 |
| 查看分享内容 | `server.sh:688` | `show_client_files` | 否 |
| 出站/规则集/端口转发 | `server_extra.sh:348/594/744` | `outbound_add`/`ruleset_add`/`pfwd_add` | 否 |
| SOCKS 入站 | `server_extra.sh:886` | `socks_add` | 否 |
| CDN 回源 | `cdn.sh:912/506/242` | `cdn_menu`/`cdn_apply_domain`/孤儿清理 | 否 |
| 拉取外部订阅 | `server.sh:546` | `pull_node`（裸链接提示对方导出 YAML，`:574`） | 否 |

**服务端落盘产物**：`conf/config.d/<proto>-NN.yaml`（唯一真源）、`conf/config.yaml`（生成物）、`conf/config.d/.managed.json`、`conf/certs/`、`out/<proto>_client-NN.yaml` + `out/<proto>_share-NN.txt`、`out/share_tag-<tag>.txt`、`share/`、`.fw-ports`、`.fw-closed-ports`、`install_info.env`、`mihomo.log`/`error-mihomo.log`（`env.sh:27-46`、`fw.sh:111-112`、`server.sh:1125-1240`）。

**失败处理与回滚矩阵**

| 失败点 | 行为 | 证据 |
|---|---|---|
| 片段写入失败 | 协议脚本 `return 1`，`add_node` 不再往下走（不合并、不重启） | `server.sh:291-292` |
| merge 失败 | 保留原 `config.yaml`，不重载 | `env.sh:1236-1239` |
| validate 失败 | 同上，且回写 mktemp 备份 | `env.sh:1241-1244`、`:1543-1547` |
| `mihomo -t` 失败 | 同上 | `env.sh:1246-1250` |
| reload 失败 | 退级 `restart`；仍失败则回写配置再 restart 一次 | `env.sh:1526-1541` |
| 证书缺失/不配对 | 第 3 关直接拒绝（内核 `-t` 不查证书，必须自己查） | `server.sh:648-661` |
| 客户端三关失败 | 回写 `config.yaml` 备份并报错，服务保持旧配置 | `client.sh:408-437` |
| 内核启动失败 | 回滚 `mihomo.bak` 并打印 journal | `core_install.sh:816-830` |
| 脚本更新中断 | 先落临时目录，任一文件失败即"面板未做任何修改" | `core_mgmt.sh:206-211` |

## 4. 客户端功能归类（A/B/C/D/E）

判定口径：A=功能不存在；B=只能菜单交互；C=已有非交互参数入口；D=可薄包装（不改内核）；E=必须改内核。

| 功能 | 类 | 依据（文件:行） |
|---|---|---|
| 安装 | **C** | `install.sh:410` `install_client`；`bash install.sh client`(`:700`) |
| 节点导入（分享链接/订阅/文件） | **C** | `client.sh:2165-2176` `sub` → `node_add:902`；`kctl.sh:354` 再包一层 |
| 订阅获取（一次性 vs 自动） | **B/C** | 拉取走 `dl_curl_code`(`client.sh:925`)；`http-auto` 需交互选(`:1030-1050`)，`CLIENT_SUB_NAME` 在场则跳过(`:1036-1040`) |
| 订阅更新 | **B** | `node_update:1347` 遍历 `subscriptions.json` 全量重拉，无 CLI |
| 多来源管理 | **B/D** | 台账 `subs_get:179`/`subs_put:337`/`subs_del:359`；只读视图可外部化（`kctl.sh:289` 已读同一文件） |
| 去重 | **A** | 全仓无节点级去重：`_add_from_file:764-899` 只做字段过滤；仅服务端 `Mieru.sh:428`、`Snell.sh:404`、`Sudoku.sh:515` 按 name 去重 |
| 删除 | **B/C** | `node_delete:1254`（整组 + `yes` 确认）；`kctl.sh:444` 复用 |
| 配置生成与合并 | **D** | `apply_change:408` + `gen_config:439`（全量重建 `conf/config.yaml`），无 argv 但可 source 调用（`kctl.sh:549`） |
| 配置检查 | **C** | `check_menu:1816`；`kctl.sh:525` `client check` = `mihomo -t -d conf` |
| 启动/停止/重载 | **B/C** | `svc_menu:1792`；`kctl.sh:606/670` `service restart`；配置变更自动 `systemctl restart`(`client.sh:432`) |
| LAN HTTP 配置分发 | **B/D** | `lan_dispatch.sh:144`/`:107`；`lan_server.py` 要求 `LAN_TOKEN` 必填；无 CLI → 可薄包装 |
| provider 管理（增删/启停/优先级） | **B/D** | provider 由目录 + 台账推导(`gen_config:479-560`)；无单独启停开关 → 改模板即可，不需改内核 |
| 节点测速 | **B** | `node_test:1487` 走内核 API(`api():1485`) → 可外部化为 D |

**客户端明确做不到的事**（均为代码事实，不是缺菜单）：① 导入 `vless://` 单条裸链接：`node_add:914-920` 只认 `http(s)://` 与本地文件，裸 URI 必须整份文件且每行都是 URI(`:775-800`)；② 内核不认的协议类型（`naive`/`remote`/`fakeip` 等）被静默剔除(`:826-860`)；③ 同名节点去重（见上表 A）；④ 手工改 `config.yaml` 保不住（全量重建，`:753`）。

## 5. 协议能力矩阵

> 客户端**不做协议解析**：订阅被原样存成 `type: file` 的 proxy-provider，由内核自己的解析器消费（`client.sh:764-800` 注释："不自己写转换器"）。客户端唯一按协议判断的两处是字段白名单 `validate.py:240-317` 与死链闸门 `link_check.py:66-77`。**"服务端能生成"与"客户端能用"之间只隔 `validate.py` 的键集**——两侧不匹配的症状是内核静默丢节点，而非报错。

| 协议 | 服务端生成脚本:行 | 客户端解析/生成:行 | 传输 | TLS/Reality | CDN | 状态 | 证据/备注 |
|---|---|---|---|---|---|---|---|
| VLESS | `VLESS.sh:1073`；listener `:413`；客户端产物 `:439` | `validate.py:241`；`link_check.py:66` | ws/xhttp/grpc/h2/tcp（`server.sh:175`） | 仅 TLS（无 Reality 分支） | 是（`all.sh:2624/2599`） | 已实现并验证 | `VLESS.sh:381-385` 按 transport 生成 5 种 URI |
| VLESS+Reality | `Reality.sh:292`；listener `:374`；客户端 `:415` | `validate.py:241`（`reality-opts`） | tcp/grpc/xhttp | Reality | 否 | 已实现并验证 | `Reality.sh:435` `&security=reality`；`all.sh:2549-2551` 三档 |
| VMess | 无独立脚本；`all.sh:1228/1287/1348/1384` | `validate.py:246` | ws/grpc/tcp/mkcp/mekya | TLS 或 Reality | 是（`cdn-m-ws/grpc`） | 已实现未验证（仅批量入口） | `server.sh:196-204` `BATCH_PROTO_ONLY=("vmess-reality,vmess-grpc")` |
| Trojan | `Trojan.sh:542`；listener `:637`；客户端 `:663` | `validate.py:252` | tcp/ws/grpc（`server.sh:176`） | TLS 或 Reality | 是（`all.sh:2625/2642`） | 已实现并验证 | `Trojan.sh:202-205` 两种 URI |
| Shadowsocks | 无独立脚本；`all.sh:1860` `g_shadowsocks` | `validate.py:255` | TCP+UDP | 无 | 否 | 已实现未验证 | `all.sh:1864-1881` 生成 `type: shadowsocks` + `type: ss` |
| Hysteria2 | `hysteria2.sh:630`；listener `:456`；客户端 `:684` | `validate.py:257` | QUIC/UDP | TLS（+可选 obfs） | 否（`cdn.sh:126`） | 已实现并验证 | `hysteria2.sh:514` `hysteria2://`；`client.sh:1166` 记 obfs=none 导致整组 0 节点 |
| TUIC v5 | `TUIC.sh:269`；listener `:324`；客户端 `:345` | `validate.py:263` | QUIC/UDP | 仅 TLS | 否 | 已实现并验证 | `server.sh:178` "不支持 Reality"；`TUIC.sh:357` |
| AnyTLS | `AnyTLS.sh:413`；listener `:505`；客户端 `:521` | `validate.py:271` | TCP | 仅 TLS | 否 | 已实现并验证 | `AnyTLS.sh:690`；PROJECT_STATUS 记曾漏 `DOMAIN=` 致 `sni:` 空 |
| NaiveProxy | **无** | `_add_from_file` 把 `type: naive` 当未知类型剔除(`client.sh:826-860`) | — | — | — | **不支持** | `server.sh:191`；全仓 `naive` 仅 2 处注释 |
| ShadowTLS | **无生成器** | `validate.py:147-183` 各 listener 含 `shadow-tls` 子块；`:875-893` 校验其键集 | 封装在 TCP 协议上 | `shadow-tls` 子块 | 否 | 理论支持（内核疑有 `listener/inbound/shadowtls.go`，无菜单） | **矛盾**：`server.sh:191` 称服务端不支持 vs `validate.py:875` 按 listener 校验 |
| Snell | `Snell.sh:71`；listener `:195`；客户端 `:212` | `validate.py:275`、`_check_snell_common:596`（`SNELL_VERSIONS={1..6}`） | TCP+UDP | 无 | 否 | 已实现并验证（v4/v6） | `all.sh:2662-2664`；v6 需内核 ≥ v1.19.34(`all.sh:669`) |
| Mieru | `Mieru.sh:172`；listener `:247`；客户端 `_render_client:125` | `validate.py:285`（proxy 用 `username/password/port-range`，非 `users`） | TCP/UDP 或端口区间 | 无 | 否 | 已实现并验证 | `mierus://`(`Mieru.sh:99-115`)、`link_check.py:74` |
| Sudoku | `Sudoku.sh:182`；listener `:346` | `validate.py:289`（`aead-method`、HTTPMask 两套写法） | TCP + HTTPMask | 可选 http-mask-tls | 否 | 已实现并验证 | `Sudoku.sh:75/88` |
| WireGuard | **无入站 listener** | `validate.py:280` 仅 proxy；`server_extra.sh:326/457` 只作**出站** | — | — | — | 不支持（入站） | 全仓 `wireguard` 仅出站菜单 |
| 端口转发 | `server_extra.sh:744` `pfwd_add`，`:799` 写 `type: tunnel` | 客户端无关（入站） | TCP/UDP | 无 | 否 | 已实现并验证 | `validate.py:214-225` 记"必须 `tunnel`，写 `direct` 会被内核拒绝" |
| CDN 系列 | `all.sh:963` `g_cdn_tier`；`:2624-2646` 6 档；`xhttp-cdn` `:1089` | 无专用代码：CDN 节点即普通 ws/grpc/xhttp，仅 host 为边缘域名 | ws/grpc/xhttp | 边缘 TLS + ECH | — | 已实现（真机结论未核实） | `cdn.sh:49/126` 明确其余协议过不了 CF |
| SSH | **无** | `validate.py:281` 仅 proxy 类型 | — | — | — | 不支持（无生成器） | `grep -rn ssh src/conf/` 只命中 sshd 注释 |

**服务端 ↔ 客户端匹配核对**（逐个协议核 `listeners` 键集与 `proxies` 键集是否同源）

| 协议 | listener `type` | proxy `type` | 字段集来源 | 匹配结论 |
|---|---|---|---|---|
| VLESS | `vless`(`VLESS.sh:413`) | `vless`(`:439`) | `validate.py:144` / `:241` | 一致（proxy 侧多 `client-fingerprint`/`servername`） |
| Reality | `vless`(`Reality.sh:374`) | `vless`(`:415`) | `:144`/`:241` | 一致，`reality-config` ↔ `reality-opts` 两侧键名不同但都有白名单（`validate.py:860-874`） |
| Trojan | `trojan`(`:637`) | `trojan`(`:663`) | `:154`/`:252` | 一致 |
| Hysteria2 | `hysteria2`(`:456`) | `hysteria2`(`:684`) | `:159`/`:257` | 一致（listener 独有 `masquerade`、proxy 独有 `up/down`） |
| TUIC | `tuic`(`:324`) | `tuic`(`:345`) | `:166`/`:263` | 一致（proxy 侧 `udp-over-stream*` 为 outbound 专有） |
| AnyTLS | `anytls`(`:505`) | `anytls`(`:521`) | `:171`/`:271` | 一致 |
| SS | `shadowsocks`(`all.sh:1866`) | `ss`(`all.sh:1876`) | `:176`/`:255` | 一致（**注意两侧类型名不同**，`link_check.py:72` 同时认 `ss`/`shadowsocks`） |
| Snell | `snell`(`:195`) | `snell`(`:212`) | `:178`/`:275` | 一致（listener 有 `psk/users`，proxy 有 `psk/version`） |
| Mieru | `mieru`(`:247`) | `mieru`(`Mieru.sh:135`) | `:184`/`:285` | **曾不一致**：proxy 表曾误挂 listener 的 `users`，现按 outbound 源码改正(`:281-284` 注释) |
| Sudoku | `sudoku`(`:346`) | `sudoku`(`Sudoku.sh:101` 渲染) | `:188`/`:289` | 一致（`httpmask` 有对象/平铺两套兼容写法） |
| 端口转发 | `tunnel`(`server_extra.sh:799`) | 无对应 proxy | `:214-225` | 入站专属，正确 |

**协议缺口与原因**（"缺"必须能说出理由，否则会重复搬错）

| 缺项 | 类别 | 原因（代码证据） | 补齐代价 |
|---|---|---|---|
| NaiveProxy / ShadowTLS 生成器 | 服务端 | `server.sh:191` 自述内核只能做出站；`validate.py:875` 又暗示内核有 shadowtls 入站 → 至少 ShadowTLS 属"可能可补" | 新增 `conf/*.sh` + `all.sh` 档位 + validate 键对照 |
| WireGuard 入站 | 服务端 | 无 listener 实现痕迹，仅出站菜单(`server_extra.sh:326`) | 若内核有 listener/wireguard 需先验证 |
| SSH 代理 | 两端 | 无生成器；`validate.py:281` 仅把 `ssh` 列为 proxy 类型 | 加生成器即可（内核侧已有 outbound） |
| VMess / SS 单协议面板 | 两端 | 故意不搬脚本，走 `all.sh --only`(`server.sh:192-204` 注释) | 若需面板级管理，需补 `conf/VMess.sh`/`SS.sh` |
| xhttp-split（上下行分离） | 批量档位 | 已实现(`all.sh:1670`)，但仅在 `--only`/手动档位，默认批次不开 | 改默认集即可 |
| mKCP / Mekya | 批量档位 | 列出但默认不生成，需 `ALL_MKCP=1`(`all.sh:612-614`) | 同上 |

**订阅与 provider 的关系（关键机制）**

| 环节 | 实现 | 说明 |
|---|---|---|
| 导入落盘 | `client.sh:764-899` → `conf/providers/<name>.yaml` | 一份来源 = 一个 provider 文件；保留 `proxies:` 顶层键，或整份 URI 列表交内核解析(`:775-800`) |
| 订阅台账 | `subscriptions.json`（`subs_put:337`） | 记 `prefix/url/kind/name/imported_at`；`kind=http-auto` 才写 `type: http + interval:600` |
| 配置引用 | `gen_config:479-505` | `proxy-providers.<name> = {type:file|http, path:./providers/<name>.yaml, health-check}` |
| 分组 | `gen_config:508-560` | 每订阅一个 `select` 组 `use:[name]`；顶层 `PROXY` 只放组；`AUTO` 为 `url-test use: names` |
| 内核加载校验 | `client.sh:1010-1031` | 落盘后立刻用内核计数(`_provider_load_count:1183`)，`loaded < n_file` 即警告"一条坏条目整组归零" |
| 自动更新语义 | `client.sh:1032-1050` | 默认手动，避免每 10 分钟烧掉一次性 token 额度 |

## 6. 菜单与调用链（菜单项 → 函数 → 脚本 → 配置写入 → 服务操作）

**服务端**（`main_menu:1509`，case 在 `:1578-1605`）

| # | 菜单项 | 函数(:行) | 下游脚本/写入 | 服务操作 |
|---|---|---|---|---|
| 1 | 添加节点 | `add_node:240` | `conf/<p>.sh add` → `config.d/<p>-NN.yaml` + `out/*_client-NN.yaml` | `fw_open_port`(`:210`) + 分享刷新(`:231`) |
| 2 | 拉取节点 | `pull_node:546` | 外部订阅 → `config.d/`（裸链接提示对方导出 YAML，`:574`） | 同上 |
| 3 | 管理节点 | `manage_node:398` | 删除/改端口 → 片段重写 + `merge.py` | `m_sync_reload` |
| 4 | 安装/内核管理 | `core_menu:325` | `core_install.sh`、manifest 覆盖 | `systemctl restart`(`core_install.sh:818`) |
| 5 | 服务管理 | `svc_menu:926` | 无 | `systemctl start/stop/restart/enable` |
| 6 | 校验配置+重载 | `update_config:625` | `merge.py`→`validate.py`→证书→`mihomo -t` | `m_sync_reload` |
| 7 | 防火墙 | `fw_menu:346` | `.fw-ports` / `.fw-closed-ports` | ufw/firewalld/iptables |
| 8 | CDN 回源 | `cdn_menu:912` | `cdn_bindings.tsv` + nginx site 片段(`nginx_apply.py`) | `nginx -t` + reload |
| 9 | DNS 管理 | `dns_menu:421` | `config.yaml` 的 `dns:`（经 `dns_edit.py`） | 重载 |
| 10 | 出站/规则集/端口转发 | `extra_menu:1488` | `config.d/{outbound,ruleset,pfwd}-NN.yaml` | 合并后重载 |
| 11 | SOCKS 入站 | `socks_menu:1007` | `config.d/socks-NN.yaml` | 重载 |
| 12 | 生成分享链接 | `install_share:1125` → `share_menu:825` | `out/share_tag-*.txt`；记录存公共服务 | 公共服务 HTTP |
| 13 | 客户端产物设置 | `client_artifact_menu:1272` | 改写 `out/*` 指纹/地址（`:1313`/`:1439`） | 分享内容刷新 |
| 14 | 查看节点分享内容 | `show_client_files:688` | 只读 `out/` | 无 |
| 15 | 查看当前节点 | `list_nodes:127` | 只读 `config.d/` | 无 |
| 16 | 查看已拉取订阅 | `list_imported:604` | 只读导入区 | 无 |
| 17 | 查看日志 | `log_menu:707` | `mihomo.log` / journal | `journalctl` |
| 18 | 系统信息 | `sys_info:737` | `ss -tlnp/-ulnp` | 无 |
| 19 | 卸载服务端 | `uninstall_service:765` | 删 unit/节点/整目录(`_uninstall_all:862`) | `systemctl stop/disable` |
| 20 | 切换到客户端面板 | `switch_side:460` | 调 `install.sh client` | — |

**客户端**（`client_menu:1607`，case 在 `:1645-1672`）

| # | 菜单项 | 函数(:行) | 写入/读取 | 服务操作 |
|---|---|---|---|---|
| 1 | 初始化基础配置 | `apply_change:408` | `conf/config.yaml`（全量） | 必要时 restart |
| 2 | 添加节点 | `node_add:902` | `conf/providers/<n>.yaml` + `nodes/<n>.txt` + `subscriptions.json` | `apply_change` |
| 3 | 简易 HTTP/SOCKS 节点 | `simple_add_menu`(`simple_proxy.sh`) | provider 条目 | `apply_change` |
| 4 | 查看节点 | `node_list:1109` | 读 provider + 内核计数 | 无 |
| 5 | 更新订阅节点 | `node_update:1347` | 重拉覆盖（失败还原） | `apply_change` |
| 6 | 删除节点/整组 | `node_delete:1254` | 删 provider + `subs_del` | `apply_change` |
| 7 | 重命名节点组 | `node_rename:1288` | `mv` provider + 台账 prefix 改写 | `apply_change` |
| 8 | 节点测速 | `node_test:1487` | 读内核 API | 无 |
| 9 | 域名分流 | `rules_menu`(`rules_bind.sh`) | `config.yaml` rules（模板内） | `apply_change` |
| 10 | 启动/停止/重启 | `svc_menu:1792` | 无 | `systemctl` |
| 11 | 配置检查 | `check_menu:1816` | `mihomo -t` / `validate.py` | 无 |
| 12 | 局域网分发 | `lan_dispatch_menu:144` | `share-state/sub-token` | 起 `lan_server.py` |
| 13 | 下载通道 | `dl_route_menu`(`dl_route.sh`) | `dl-route.env` | 无 |
| 14 | 客户端设置 | `settings_menu:2065` | `settings.env` | `apply_change` |
| 15 | Web UI | `webui_menu`(`webui.sh`) | `ui/` | 重启 |
| 16 | DNS 管理 | `client_dns_menu:1598` | `config.yaml` dns | `apply_change` |
| 17 | 安装/内核管理 | `core_menu:325` | 同服务端 | restart |
| 18 | 卸载客户端 | `cli_uninstall:1681` | 删 unit/目录 | stop/disable |
| 19 | 切换到服务端面板 | `switch_side:460` | `install.sh server` | — |

## 7. 配置生成与合并机制

| 项 | 结论 | 证据 |
|---|---|---|
| 落盘路径 | 服务端：`conf/config.yaml` + `conf/config.d/*.yaml` + `conf/certs/` + `out/`；客户端：`conf/config.yaml` + `conf/providers/*.yaml` + `nodes/` + `subscriptions.json` | `env.sh:27-46`、`client.sh:44-49` |
| 分片 | 服务端唯一真源是 `config.d/`（每节点一片），`config.yaml` 是生成物 | `merge.py:1-12` |
| 合并方式 | listeners 按名合并，`config.d` 覆盖；顶层 `outbounds/rulesets/rules` 走 `collect_top_keys` 同样合并 | `merge.py:288-330` |
| 是否全量重建 | 服务端**否**（只重写受管键，`ruamel` 保注释）；客户端**是**（从零构造整字典 + `os.replace`，文件头写"请勿手工编辑"） | `merge.py:270-345`、`client.sh:439/753-756` |
| 是否覆盖手工修改 | 服务端：手工 listener **保留**（不在台账即视为手工）；同名键被片段覆盖。客户端：**任何手工修改都会被下一次 `apply_change` 抹掉** | `merge.py:288-299`、`client.sh:753` |
| provider 生命周期 | 文件即 provider；删除 = `rm providers/<n>.yaml` + `subs_del`；`http-auto` 由内核每 600s 自拉；`file` 靠面板更新 | `gen_config:496-505`、`node_delete:1284` |
| 台账 | `config.d/.managed.json` 记录本次注入的 listener 名，片段消失即剔除 | `merge.py:15-18/231` |
| 备份/回滚 | `merge` 前 `config.yaml.bak`(`merge.py:326`)；`m_sync_reload` 另建 mktemp 备份，校验败或重启败即回写(`env.sh:1522-1548`)；客户端三关失败回滚(`client.sh:408-437`) | 同左 |
| 校验命令 | `python3 src/lib/merge.py --conf <conf>`；`python3 src/lib/validate.py --conf <conf>`；`<bin> -t -d <conf>`；服务端额外 `cert_verify_referenced` | `server.sh:635-666`、`env.sh:1231-1252` |
| 分享内容刷新 | 节点变更后 `share_refresh_all`（内容变则 update，token/URL/TTL 不变） | `server.sh:231`、`share.sh:684-710` |
| **PCC 不得直改的文件** | ① `conf/config.yaml` 的 `listeners`（每次 merge 覆盖）② `conf/config.d/.managed.json` ③ 客户端 `conf/config.yaml`（全量重建）④ 客户端 `conf/providers/*.yaml`（导入/更新覆盖）⑤ `conf/certs/cert-*.crt`/`key-*.key`（LE 副本由 `cert_sync` 同步）⑥ `subscriptions.json` 的 `prefix`（改则 provider 失联，`node_rename:1325-1340` 有守卫） | `merge.py:288`、`client.sh:753/193-230` |

**生成链路（一次"加节点"的完整时序）**：`add_node` → 协议脚本 `add_config` 提问 → 写 `config.d/<p>-NN.yaml`（含 `listeners:`）→ 写 `out/<p>_client-NN.yaml` 与 `out/<p>_share-NN.txt` → `fw_after_node_change` 放行端口 → `m_sync`（merge → validate → `mihomo -t`）→ `m_sync_reload`（reload 或 restart，失败回写备份）→ `m_verify_bound` 核对监听 → `_share_refresh_after_change` 刷新已发链接。证据：`server.sh:240-302`、`:210-238`、`env.sh:1231-1252`、`:1522-1548`。

## 8. 更新与运行机制

| 项 | 内容 | 证据 |
|---|---|---|
| systemd 单元 | `Type=simple`、`ExecStart=$INSTALL_DIR/mihomo -d $INSTALL_DIR/conf`、`Restart=always`、`RestartSec=3`、`LimitNOFILE=1048576`、日志追加 `mihomo.log`/`error-mihomo.log` | `core_install.sh:789-815` |
| 单元名 | 服务端 `mihomo.service`，客户端 `mihomo-client.service` | `env.sh:34`、`client.sh:46` |
| 二进制路径 | `<INSTALL_DIR>/mihomo`，旧版留存 `mihomo.bak` | `core_install.sh:776-786` |
| VERSION | `src/VERSION` = `52f8a1bab29c`，pre-push 钩子按内容哈希写入 | `src/VERSION`、`tools/git-hooks/pre-push:64-82` |
| 进面板自动更新 | `auto_update:565`：5 分钟缓存 → 12 字节探针 → 整包/逐文件 → 逐文件 `cmp` → 备份 → 覆盖 → `bash -n` 失败即回滚；网络失败**不阻塞** | `install.sh:565-632` |
| 面板内手动更新 | `core_update_scripts:148`：按 `manifest.txt` 拉全量，先落临时目录，全成功才覆盖 | `:187-230` |
| 内核更新 | `core_do_update:99`：查最新 tag → 比对 → 带 `MIHOMO_FORCE_TAG` 调 `core_install.sh` | 同左 |
| 内核 API（外部控制） | **服务端启用**：`external-controller: 127.0.0.1:9090`、`secret: ""`；**客户端启用**：`hp(bind,p_ctrl)` + 16 字节随机 secret(`gen_secret:150`)，供 `node_test` 调 `/proxies` | `core_install.sh:761-762`、`client.sh:641-648/1485` |
| 监听核对 | 变更后 `m_verify_bound` 校验 listener 真在听 | `env.sh:1461`、`m_sync_reload:1526` |

## 9. 非交互式调用能力

| 入口 | argv | 输出 | 退出码 | 幂等性 |
|---|---|---|---|---|
| `install.sh` | `server` / `client` / `all` / `install`(`:698-706`) | 人类可读 | 0/1（`die`→1） | 已装则直接进面板(`smart_entry`) |
| `src/server.sh` | `init` / `uninstall` / 其它=菜单(`:1622-1632`) | 人类可读 | 0/1 | `init` 可重复执行 |
| `src/client.sh` | `init` / `uninstall` / `sub <来源>` / 其它=菜单(`:2165-2179`) | 人类可读 | 0/1（`return 1` 不透传） | 同一 URL 重导 = 原地更新(`:969-975`) |
| `src/conf/all.sh` | `--dry-run/--quick/--no-tls/--self-sign/--force/--only <ids>/--fp/--dest`(`:79-95`) | 人类可读 + 汇总 | 0/非 0 | 仅 `--force` 删旧节点 |
| `kctl.sh` | 见第 10 节 | **单行 JSON**(`emit:69`) | 0/1/2/3/4/5/6/7/8(`:25` 自述) | remove 不存在返回 `removed:false` 且 0 |

**环境变量（有代码读取点的才有意义）**

| 变量 | 作用 | 读取点 |
|---|---|---|
| `SRV_ROOT` | 服务端根目录（默认 `/root/catmi/mihomo`） | `env.sh:28`、`server.sh:16`、`install.sh:40` |
| `CLI_ROOT` | 客户端根目录（默认 `/root/catmi/mihomo-client`） | `client.sh:18`、`install.sh:41` |
| `MIHOMO_ROOT` / `MIHOMO_CLIENT_ROOT` / `KCTL_ROLE` | kctl 根与角色覆盖 | `kctl.sh:78/95/97/136` |
| `CLIENT_SUB_NAME` | 非交互导入时的组名（跳过两处提问） | `client.sh:972/1038/1057`、`kctl.sh:397` |
| `M_TAG_PREFIX` | 节点名前缀，默认 `M-`，设空即关闭 | `env.sh:592` |
| `VMESS_PAD` / `ALL_MKCP` / `ALL_REALITY_DEST` / `M_DEFAULT_FP` | 批量生成的开关 | `all.sh:235-237`、`:34`、`env.sh:833` |
| `M_NO_SRV_DIRS` | 客户端 source `env.sh` 时禁用服务端目录创建 | `env.sh:57`、`client.sh:75` |
| `REPO_RAW` / `REPO_PROXY` / `SRC_CACHE_FILE` | 下载源覆盖 | `install.sh:13/31/39` |

**JSON 契约（仅 `kctl.sh`，schema=1）**：成功与失败都是**单行** JSON，日志走 stderr。

```
{"ok":true,"code":"OK","message":"...","data":{...},
 {"meta":{"schema":1,"project":"mihomo","project_version":"52f8a1bab29c","role":"client"}}
{"ok":false,"code":"UNSUPPORTED","message":"未安装客户端组件","data":null,"meta":{...}}
```

证据：`kctl.sh:30-76`（`_json_fail`/`_json_ok`/`emit`）。注意 `emit` 的两个分支等价，`--json` 不改变行为（见第 11 节第 8 条）；角色探测优先级 `KCTL_ROLE` > `--role` > 目录特征(`:136-150`)。

## 10. `kctl.sh` 状态

| 项 | 结论 | 证据 |
|---|---|---|
| 实际行数 | **675**（首次提交 `d08288f` 为 647 行，HEAD 增加 28 行） | `wc -l kctl.sh`、`git show d08288f --stat` |
| 安装位置 | **不在 `src/manifest.txt`/`install.sh` 中** → 装完的机器上不存在，只存在于 git 检出或手工拷贝处 | `grep -c '^src/' src/manifest.txt`=44，无 kctl |
| 调用的原生函数 | `source "$CLIENT_SH"` 后复用 `apply_change`(`client.sh:408`)、`subs_get`/`subs_del`；`bash client.sh sub <src>` 复用 `node_add`；`bin -v` / `bin -t -d` | `kctl.sh:396/457/549/525` |
| 新写逻辑 | JSON 信封(`:30-76`)、角色/路径探测(`:82-160`)、capabilities 矩阵(`:173-225`)、provider 计数与台账视图(`:289-352`)、source-id 别名解析(`:462-486`)、临时文件 `/tmp/.kctl-{cl,sn}.$$`(`:291/569`) | 同左 |
| 重复实现 | ① 节点计数：`kctl:300-320` regex 数 `- name:` vs `m_provider_count`(`client.sh:1139`)；② remove 的删除动作 vs `node_delete:1254`；③ import 的名字推导 vs `node_add:934`；④ check vs `check_menu:1816` | 同左 |
| 配置安全风险（主） | **`CLIENT_ROOT` 回落 `ROOT`**：`/root/catmi/mihomo-client` 不存在而 `$ROOT/src/client.sh` 存在（服务端目录与 git 检出都满足）→ `CLIENT_ROOT=$ROOT`(`:103-104`)，`CLI_CONF=$ROOT/conf`、`export CLI_ROOT="$CLIENT_ROOT"`(`:457`)；`client import` 会把 provider 写进 `<ROOT>/conf/providers/` 并**全量重写 `<ROOT>/conf/config.yaml`**（`client.sh:753`）→ 服务端机器上即覆盖服务端配置 | `kctl.sh:95-121/396/457`、`client.sh:439/753` |
| 次要风险 | `emit()` 的 `if [[ "$JSON" == 1 ]]` 两分支完全相同 → `--json` 是空操作（始终 JSON）；`cmd_client_import` 只要求 `CLIENT_SH` 非空(`:355`)，不像 capabilities 那样要求 `-d "$CLI_CONF"`(`:179`)；`/tmp/.kctl-*.$$` 被 kill 会残留 | `kctl.sh:69-76/179/355` |
| capabilities 声明 | `client.import.isolated = true`、`isolation="per-provider-file"`、`modes=["url","file"]`；`server.node.create/remove=false`（理由："协议脚本为交互式，需上游参数化" / "需 node.sh delete"）；`share.list=false` | `kctl.sh:195-221` |
| prefix / M_TAG_PREFIX | capabilities 声明 `prefix:{client/server:"M_TAG_PREFIX", default:"M-", source:"src/lib/env.sh:592"}`；实际取值确在 `env.sh:592` `local pfx="${M_TAG_PREFIX-M-}"`（`-` 而非 `:-`，故设空可关闭），前缀在 `m_node_tag` 唯一出口拼接并加国旗 | `kctl.sh:216`、`env.sh:543-608` |

## 11. 已确认的问题（均有代码证据）

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| 1 | `CLIENT_ROOT` 无客户端时回落 `ROOT`，`client import` 会写进服务端/仓库目录并全量覆盖其 `conf/config.yaml` | `kctl.sh:103-104`、`:457`、`client.sh:753` | 高：误写生产配置 |
| 2 | `kctl.sh` 不在安装清单 → 有它的地方通常是开发检出，正好命中第 1 条的回落条件 | `src/manifest.txt`（44 条无 kctl） | 高：风险路径即默认路径 |
| 3 | `server.sh:188` 注释称 `ALL_GEN_IDS` "有 26 种组合"，实际 **28** | `server.sh:188` vs `all.sh:614`（逐 token 计数 28） | 中：注释漂移 |
| 4 | `docs/PROTOCOL_MATRIX.md`（2026-10-07）称默认 22 档、列 25 行，缺 snell/snell-v6/mieru/sudoku/xhttp-split，且仍列被自己"已剔除"表删掉的裸 `vless/xhttp/vmess` | `docs/PROTOCOL_MATRIX.md:12-62` vs `all.sh:614/2549-2673` | 中：协议能力被误述 |
| 5 | `README.md:13` "九种协议" 漏掉 VMess 与 Shadowsocks，而两者确有生成路径 | `README.md:13` vs `server.sh:196-204`、`all.sh:1860/1866` | 中 |
| 6 | ShadowTLS 服务端能力自相矛盾：`server.sh:191` 称内核不支持，`validate.py:875-893` 按 `listener/inbound/shadowtls.go` 校验 `shadow-tls` 子块 | 同左 | 中：判定依据冲突 |
| 7 | `SHARE_SERVICE` 默认值两处不一致（`mihomo-share` vs `proxy-share-service`），卸载路径已硬编码绕开 | `env.sh:47` vs `share.sh:21`，绕开见 `server.sh:769-773` | 中：按变量删单元会误删公共基础服务 |
| 8 | `kctl.emit()` 的 JSON 分支是死分支；`client import` 缺少 `CLI_CONF` 存在性校验（与 `e622980` 给 capabilities 补的校验不一致） | `kctl.sh:69-76/179/355` | 低-中：契约与实现不符 |
| 9 | 真机关卡（`tools/`、`tests/`）不随安装下发，现场故障无法自检 | `grep -c '^src/' src/manifest.txt` | 低 |
| 10 | `src/lib/__pycache__/` 在磁盘存在（未跟踪，gitignore 忽略），说明曾在本机执行过 `validate.py` | `git status --ignored` | 低：工作区噪声 |

## 12. 未证实的问题

> 原则：无代码/无日志证据一律标"未核实"，并写清原因与复现条件。

| # | 说法 | 判定 | 证据与原因 | 复现条件 |
|---|---|---|---|---|
| H1 | "kctl 的 `client remove` 按 source-id 只能精确匹配 prefix，导致静默不删" | **真实，且已在 HEAD 修复** | 旧实现 `rec="$(subs_get "$sid")"`，`subs_get`(`client.sh:179-190`) **只按 `prefix` 精确匹配**；`prefix` 由项目从 URL 自行推导(`client.sh:1077-1090`)，调用方传导入时的 id/name 必然对不上 → 不删文件却返回成功。修复提交 `86e749f`(HEAD)：按 `prefix/id/name` 三者解析(`kctl.sh:462-486`)、`rm` 同时试 `$prefix` 与 `$sid`(`:500`)、幂等判据接受两种命名(`:488-495`) | 回归：HEAD 上用导入时的 id/name 执行 remove，看 `provider_count` 是否下降 |
| H2 | "沙箱变量 `CLI_ROOT` 与 `CLIENT_ROOT` 混淆导致误写生产配置" | **原表述不成立；存在相邻的真实缺陷** | 所有调用点都显式令 `CLI_ROOT="$CLIENT_ROOT"`(`kctl.sh:396/457/549`)，只有一个真源，不存在"同进程内两根指向不同目录"的混淆。真正风险是 `CLIENT_ROOT` 回落到 `ROOT`(`:103-104`)，即"服务端根被当客户端根"。历史上是否**真的**写坏过生产配置：无提交/日志/测试证据 → 未核实 | `/root/catmi/mihomo-client` 不存在时，在服务端目录执行 `kctl.sh client import --url <订阅>`，检查 `<SRV_ROOT>/conf/config.yaml` 是否被客户端模板覆盖 |
| U1 | "Snell/Mieru/Sudoku 三协议已真机贯通（TCP/UDP/IPv6）" | 未核实 | 仅见 `PROJECT_STATUS.md:9-13` 与 `docs/SNELL-MIERU-SUDOKU.md`；真机证据在仓库外，本档案无法复跑 | 一台服务端 + 一台客户端，按 `tests/test_protocols.py` 跑 `-t` + 实连 |
| U2 | "客户端 30 节点中 22 个真实连通" | 未核实 | `docs/E2E_VERIFY_REPORT.md:20` 是旧 HEAD `b51e12c` 结论，非当前 `86e749f`，且无原始日志 | 在当前 HEAD 重跑该报告第四步 |
| U3 | "CDN 4 节点曾连不上，根因 Cloudflare Origin Rule/WAF" | 未核实 | 文档自认结论未定(`docs/handover/known-issues.md:26-29`：ECH 修好后即通，怀疑原先判错) | 先按排障手册 A1 排 DNS/ECH |
| U4 | "ShadowTLS / NaiveProxy 服务端内核不支持" | 部分未核实 | Naive：全仓无生成代码且 `client.sh:826-860` 视为内核不认 → 有据。ShadowTLS：`validate.py:875-893` 按 listener 校验 → "内核做不了服务端"无法证实，与代码冲突 | 用目标内核 `-t` 试一份含 `shadow-tls:` 子块的 vless listener |
| U5 | "内核默认能解析 URI 列表型 provider" | 未核实 | 依据仅 `client.sh:775-800` 注释所述"实测"；`tests/` 无该用例 | 把只含 `anytls://`/`hysteria2://` 行的文件放进 `conf/providers/`，看 `_provider_load_count` |
| U6 | "`mihomo -t` 通过即代表节点可用" | **已否证**（反向证据充分） | 代码多处明示 `-t` 不加载 provider(`client.sh:1021`)、不校验证书文件(`server.sh:650-655`)、不校验 bind(`all.sh:2324`) | — |

## 13. 当前不建议修改的稳定模块

| 模块 | 理由（代码依据） |
|---|---|
| `validate.py` 三套键集 | 逐字段对照内核源码行号标注(`:241-317`)，是"生成侧/客户端侧"唯一公共契约；改动同时影响服务端校验与客户端导入过滤(`client.sh:826-860`) |
| `merge.py` 的 `.managed.json` 台账 | 直接决定"删节点能否删掉"；`--rebuild` 是唯一安全全量重建入口(`:295-300`)。退回 old∪new 会复现"删不掉、端口继续监听"(`:1-30`) |
| `cert.sh` 的配对/落位/钉扎单一真源 | `skip-cert-verify` 曾因 8 处表达式展开成 `falsetrue` 导致整份配置被拒；现已收敛到 `cert_client_skip_verify:355` |
| `env.sh` 路径与 `M_NO_SRV_DIRS` 约定 | 两端共用同一库；客户端误建服务端目录树是实测故障(`env.sh:57-70`) |
| `manifest.txt` 单一清单 | 硬编码清单曾漏 8 个文件（`core_mgmt.sh:170-182` 记同类事故），两条更新路径均已改为读清单 |
| `share.sh` → 公共服务的边界 | "M 只存不解析、公共服务管 token/TTL/次数"是跨项目共用单元(`share_client.py:1-22`)，M 侧无权卸载(`server.sh:814-833`) |
| `all.sh` 的 `gen <mproto>` 命名规则 | 片段名=管理协议名，是"单协议面板列得出也删得掉"的唯一保障(`all.sh:639-652`) |
| `kctl.sh` 只做适配层 | 往 kctl 塞协议/合并逻辑会产生第三份真源；可接受的最小改动是修 `CLIENT_ROOT` 回落 + 补 `CLI_CONF` 校验 |

---

## 14. 主 Agent 复核记录（2026-12-04）

独立抽查了以下结论，逐条复现：

| 抽查项 | 结论 | 复核方式 |
|---|---|---|
| `CLIENT_ROOT` 无客户端时回落 `ROOT` | ✅ 成立，本档案最重要的风险项 | `kctl.sh:102-105` 原文：`if [[ ! -d "$CLIENT_ROOT" && -f "$ROOT/src/client.sh" ]]; then CLIENT_ROOT="$ROOT"; fi` |
| `kctl.sh` 不在安装清单 | ✅ 成立；真机上确实不存在（RN/CC 均无 mihomo kctl.sh） | `grep -c '^src/' src/manifest.txt` = 44；`ssh <server-alias>` 实测 `/root/catmi/mihomo/kctl.sh` 不存在 |
| H1（remove 只按 prefix 精确匹配） | ✅ 已修复 | `kctl.sh:465-495` 按 `prefix/id/name` 三元匹配；`rm` 同时删 `$prefix` 与 `$sid` 两种命名 |
| 客户端 `config.yaml` 全量重建 | ✅ 成立 | `src/client.sh:749-756` 覆写并写 "由 client.sh 自动生成, 请勿手工编辑" |
| `M_TAG_PREFIX` 默认 `M-`，用 `-` 不用 `:-` | ✅ 成立 | `src/lib/env.sh:592` `local pfx="${M_TAG_PREFIX-M-}"` |
| `server.sh` 无 `BASH_SOURCE` 守卫 | ✅ 成立 | `src/server.sh:1622` 顶层 `case "${1:-}" … *) main_menu "$@"`；`client.sh:2164` 有守卫 |
| `_ca_regen_sub` 路径判据失效 | ✅ 成立（口径需修正） | `src/server.sh:1433` 判 `$M_LIB/build_sub.py` / `$M_LIB/share/build_sub.py`，实际文件在 `src/share/build_sub.py`，两者都不命中 → `return 0` |
| `all.sh` 档位数 = 28 | ✅ 成立 | `src/conf/all.sh:614` `ALL_GEN_IDS`；`src/server.sh:189` 注释写 26 |
