# 配置管理机制（四内核）

```text
核验日期：2026-12-04
用途：回答「谁能改这个文件」「改了会不会被覆盖」「出问题怎么回滚」
最重要的结论先给：四个内核的配置都由它们自己的脚本生成，PCC 一律不得直改。
```

---

## 1. 落盘位置与生成器

| 内核 | 服务端配置 | 客户端配置 | 生成器入口 | 合并方式 |
|---|---|---|---|---|
| **sing-box** | `/root/catmi/sing-box/config/*.json`（一片一节点） | `/opt/sb-client/conf/*.json` | 各协议 `add_config` → `lib.sh:2295 write_config`（jq 校验后落盘） | 内核 `-C <dir>` 按**顶层键**合并，**不做深合并** |
| **mihomo** | `/root/catmi/mihomo/conf/config.yaml` + `config.d/*.yaml` | `conf/config.yaml` + `providers/*.yaml` | 服务端 `merge.py`（增量）；客户端 `gen_config`（**全量重建**） | 服务端按 listener 名合并，`config.d` 覆盖；客户端从零构造 |
| **xray** | `/root/catmi/xray/conf/*.json`（一片一节点）+ `00-base.json` | `/opt/xray-browser-dialer/runtime/xray-client.json` | 各协议 `add_config`；客户端 `genconfig.py` | 内核 `-confdir` 原生合并；客户端**全量重建** |
| **hysteria2** | `/etc/hysteria/config.yaml` + `/etc/hysteria/<node>.yaml` | `/root/catmi/hy2_client/current.yaml` + `nodes/*.yaml` | `create_server_config` / `node_add` / `create_client_config`（全 heredoc） | 无合并概念，**整文件覆盖** |

## 2. 全量重建 vs 增量

| 内核 | 服务端 | 客户端 |
|---|---|---|
| sing-box | 增量（单节点文件单独写/删）；**聚合产物全量重建**（`out/sb_client-all.json`、`conf/90-outbounds.json`） | `regen_selector` **全量重写** `90-outbounds.json` |
| mihomo | 增量（`merge.py` 只重写受管键，手工 listener 保留） | `gen_config` **全量重建** `config.yaml`（文件头写"请勿手工编辑"） |
| xray | 增量（每个脚本写自己的片段；`00-base.json` 已存在则**拒改**） | `genconfig.py` **全量重建** |
| hysteria2 | 全量 | 全量 |

> **判据**：客户端侧的 `config.yaml` / `xray-client.json` / `90-outbounds.json` /
> `current.yaml` 都是**生成物**。手工改它们 = 下次任何一次导入/应用都会被抹掉。

## 3. sing-box 分片的三个硬坑（决定"能不能手工整理配置"）

| 坑 | 事实 | 证据 |
|---|---|---|
| 顶层键覆盖 | `-C` 对同名顶层键后者覆盖前者，不深合并 | `client.sh:883-886` 注释 |
| `route` 只能出现在一个片段 | 两个片段各写 `route` 会互相整段冲掉（实测 rules 变 0 条） | `client.sh:810-820` 注释 |
| 文件名顺序不稳 | 合并顺序随文件名变动，不能靠"放前面"解决冲突 | `client.sh:819-820` |
| `default_domain_resolver` 必须是 tag 引用 | 不能内联 | `client.sh:812-818` |
| 1.14.6+ 显式 direct | 路由引用的 `direct` 出站必须显式存在 | `client.sh:734-741` |

## 4. 备份与回滚

| 内核 | 备份 | 回滚 |
|---|---|---|
| sing-box | `lib.sh:2378 backup_config` → `backup/YYYYmmdd-HHMMSS`，保留最近 5 份；12 个协议脚本写盘前调用 | 写后 `sb_check` 失败 → **删掉本次文件**（不是恢复旧版）；内核更新有二进制回滚；dns/ruleset 编辑有 `old` 快照 |
| mihomo | `merge.py:326` 写 `config.yaml.bak`；`m_sync_reload` 另建 mktemp 备份 | 校验失败或重启失败 → 回写；客户端 `apply_change` 三关失败回滚 |
| xray | 面板 `.panel/prev/`（保留 5 份）；内核 `backup/core/<版本>`（保留 5 份）；改名 `cp -p .rename-bak` | 面板语法检查失败 → 自动回滚；内核可 `rollback` |
| hysteria2 | 安装/卸载/删节点前各打一次 tar.gz 到 `/tmp` | **无自动回滚**，只能手工 `tar -xzf` |

> ⚠️ sing-box 的「失败即删本次文件」不是回滚 —— 它只保证不留坏文件，
> 不保证恢复到你上一次的状态。真正的回滚要手工用 `backup/` 目录。

## 5. 校验命令（PCC 只调用，不重写）

| 内核 | 命令 |
|---|---|
| sing-box | `bash src/sing-box.sh check`（= `sing-box check -D $SB_ROOT -C $SB_CONFIG_DIR` + 逐个客户端产物） |
| mihomo | `python3 src/lib/merge.py --conf <c>` → `python3 src/lib/validate.py --conf <c>` → 证书落位 → `mihomo -t -d <c>` |
| xray | `bash conf/verify.sh check`（`xrayls run -test -c confdir` 优先）；客户端 `genconfig.py --validate-with` |
| hysteria2 | `validate_node_cfg <file>`（yaml 深校验 + 端口冲突 + 权限），返回 0/1 |

**校验的局限（必须记住）**：

- `sing-box check` **不查端口占用**，端口冲突只在启动时暴露（`client.sh:2088`）
- `mihomo -t` **不加载 provider**、不校验证书文件、不校验 bind
- 因此"校验全绿"≠"节点可用"，这是已知事实而非缺陷

## 6. PCC 绝对不得直改的文件清单（合并四家）

| 内核 | 不得直改 | 原因 |
|---|---|---|
| sing-box | `config/{00-log,00-direct,00-http,01-dns,02-rule-set,03-route}.json`、`config/<proto>-NN.json`、`conf/90-outbounds.json`、`nodes/node-*`、`subscriptions.json`、`share-state/sub.json`、`out/*` | 全是生成物；`regen_selector` / `share.sh regen-aggregate` 会整份重写 |
| mihomo | `conf/config.yaml`（两端都是生成物）、`conf/config.d/.managed.json`、`conf/providers/*.yaml`、`subscriptions.json`、`conf/certs/cert-*` | merge / gen_config / cert_sync 会覆盖；`.managed.json` 决定"删节点能不能删掉" |
| xray | `conf/<proto>-NN.json`、`conf/00-base.json`（已存在则拒改）、`runtime/subs.json`、`runtime/xray-client.json` | 全量重建或原生合并 |
| hysteria2 | `/etc/hysteria/*.yaml`、`/etc/hysteria/cert-*`/`ech*.pem`、`/root/catmi/hy2/{config.yaml,bw.env,relay.conf}`、`hy2_client/current.yaml`、`nodes/*.yaml` | 全量 heredoc 覆盖 |

**允许 PCC 自己写的唯一一类文件**：PCC 自己的状态与索引（`/var/lib/proxy-control-center`、
`/var/lib/pcc-client`），以及 sing-box 客户端的**独立片段** `90-pcc-<prefix>.json`
（不与内核产物同名、可幂等删除，见 `../decisions/architecture-decisions.md` D-004）。

## 7. 一个特殊文件：xray 的 `conf/00-base.json`

- 由 `bin/xray_install.sh:381-395` 生成
- **已存在且内容非法时 `die`，不覆盖** —— 这是刻意的保护
- 含义：如果你手工改坏了基础配置，重装内核不会帮你修，必须人工介入
