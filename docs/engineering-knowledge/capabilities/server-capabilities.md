# 服务端能力矩阵（四内核）

```text
核验日期：2026-12-04
分类口径（沿用任务要求的五类）：
  A 功能不存在 / B 已实现但只能菜单交互 / C 已有非交互参数入口
  D 可薄包装(不改内核) / E 必须改内核才能支持
```

---

## 1. 一页速查

| 能力 | sing-box | mihomo | xray | hysteria2 |
|---|---|---|---|---|
| 安装内核 | C `core.sh install [ver]` | C `install.sh server` | C `bin/xray_install.sh` | B 交互 |
| 卸载 | B（`read` 确认） | B（三档 + `DELETE`） | B（`install.sh uninstall` 两次提问） | B（须输入 `y`） |
| 更新内核 | C `core.sh update` | B（远端不比本地新时 `read`） | C（幂等，已最新则跳过） | B（无参数直接拉取） |
| 状态查询 | C `sing-box.sh status` | B（仅显示） | C `conf/verify.sh status` | B |
| 节点创建（单个） | B（`add` 有命令行但全流程 `read`） | B（`conf/<p>.sh add` 交互） | B（`add` 不接收参数） | B |
| 节点创建（批量） | **C** `batch.sh` + `SB_BATCH*` env | **C** `all.sh --quick/--only/--dry-run` | **C** `tools/preset_batch.sh <spec...>` | ✗ 无 |
| 节点删除 | B | B | **C** `node.sh delete <tag>` | B |
| 节点列表 | C（人读） | B（人读） | **C** `nodes.py <conf> json`（原生 JSON） | B |
| 配置生成 | 各 `add_config` 内部 | 各 `add_config` 内部 | 各 `add_config` 内部 | 全量 heredoc |
| 配置检查 | **C** `sing-box.sh check` | C（`update_config` 四道关，但需交互） | **C** `conf/verify.sh check` | B（`validate_node_cfg` 需 `$1` 但无入口） |
| 重启/重载 | **C** `reload/restart` | B | **C** `conf/verify.sh restart` | B |
| 证书 | B（批量走 `SB_BATCH_CERT*` → C） | B | B（菜单 5） | B |
| 分享链接 | **C** `share.sh create <tag> [max] [ttl]` | 部分（`share_gen_tag_auto` 无交互） | 半（`share.sh refresh` 可，`create` 提问） | 半（`node_export_client $1` 纯文件写） |
| 端口管理 | B（随节点自动；孤儿清理需确认） | 函数级（无 CLI） | **C** `conf/lib/ports.sh` 纯函数 | B |
| 出站/分流/规则集 | B | B | B | B（`shunt_*`） |
| CDN | B（`cdn.sh` 有 `nginx\|certs\|nodes\|artifacts\|remove`） | B | B（nginx 站点 + `cdn.sh`） | ✗ |
| 域名/DNS | B | B | B | ✗ |

**规律**：四个项目的「读」都能做到 C 或 D；「写」普遍停在 B。
真正的非交互写入口只有：sing-box 的批量 + 内核管理、mihomo 的批量生成、xray 的
`node.sh`/`preset_batch.sh`/`verify.sh`。

## 2. 逐项证据

### 2.1 sing-box（`b20c374`）

| 功能 | 类 | 入口 / 证据 |
|---|---|---|
| 内核安装/更新/回滚 | C | `conf/core.sh:88 do_install`、`:141 do_update`（下载→新内核 check→替换→失败回滚） |
| 服务端面板 CLI | C | `src/sing-box.sh:306-320`：`init\|check\|reload\|restart\|status\|list\|node\|batch\|artifacts\|menu` |
| 节点创建 | B | `add_config`（12 个协议脚本）全部 `safe_read*` 无参数化 |
| 批量生成 | C | `conf/batch.sh:832-836`（`wipe\|main`）+ `SB_BATCH_*` 共 15 个环境变量 |
| 配置检查 | C | `lib.sh:2307 sb_check` + `sb_check_client_artifacts` |
| 重载 | C（但注意） | `lib.sh:2972 sb_reload` **强制 restart** —— sing-box 不支持 SIGHUP，`systemctl reload` 返回 0 却不生效 |
| 分享 | C | `conf/share.sh create <tag> [max] [ttl]`（依赖仓库外的 proxy-share-service） |
| 节点列举 | C（人读）/ 需要解析 | `list_configs` 输出人读文本；结构化请用 `kctl server nodes` |
| **`sing-box.sh` 的坑** | — | 未知子命令 **exit 0**（`:319-320`）；`artifacts json` 会把 `artifacts` 当子命令透传 → 进交互菜单 |

### 2.2 mihomo（`86e749f`）

| 功能 | 类 | 入口 / 证据 |
|---|---|---|
| 安装 | C | `install.sh server`（`:699`） |
| 批量生成 | C | `src/conf/all.sh:79-95`：`--dry-run/--quick/--no-tls/--self-sign/--force/--only/--fp/--dest`，28 档 |
| 只做合并 | C | `bash server.sh init`（`server.sh:1623-1627`，给 `core_mgmt.sh` 用） |
| 节点增删 | B | `server.sh:240 add_node`、`:398 manage_node` |
| 配置校验 | B（但可拆解） | `merge.py --conf` → `validate.py --conf` → 证书 → `mihomo -t` 四道关（`server.sh:625-676`） |
| 卸载 | B | `server.sh:765/862`，三档 + `DELETE` 确认 |
| 分享 | 部分 C | `share.sh:891 share_gen_tag_auto` 无交互；其余走菜单 |

### 2.3 xray（`38ac5fe`）—— 服务端自动化面最宽

| 功能 | 类 | 入口 / 证据 |
|---|---|---|
| 内核安装/更新/回滚 | C | `bin/xray_install.sh`（`:106 rollback_core`、`:244 current_version`、`:268 install_core`） |
| 节点删除 | C | `conf/node.sh delete <tag>`（`:515`，先校验、吊销分享、失败回滚） |
| 节点改名 | C | `conf/node.sh rename <tag> <new>`（片段/文件名/分享元数据/令牌四处同步） |
| 节点列表（**原生 JSON**） | C | `python3 conf/lib/nodes.py <conf> json` → `{"nodes":[...],"unreadable":[...]}` |
| 批量建节点 | C | `tools/preset_batch.sh <spec...> \| --list \| --recommended`（30 档预置） |
| 配置检查 | C | `conf/verify.sh check`（`xrayls run -test -c confdir` 优先） |
| 重启 | C | `conf/verify.sh restart` |
| 分享刷新 | C | `conf/share.sh refresh`（内容变则 update，token/URL/TTL 不变） |
| 建节点（单协议脚本） | B | `conf/{Reality,Trojan,Shadowsocks,hysteria2}.sh add` 存在但**不收参数**；其余 `vlessxhttpecn/vlessecn/sock5/http/tunnel/mknode` 无参数入口 |

### 2.4 hysteria2（`515dee0`）—— 全部 B

| 功能 | 类 | 入口 / 证据 |
|---|---|---|
| 全部服务端能力 | B | `hy2-panel-b.sh` 的 `main()` **不读 `$1`**（`:3526-3541`），119 处 `read` |
| 唯一可编排的部分 | D | `validate_node_cfg $1`（`:1576`，返回 0/1）、`node_export_client $1`（`:1121`，纯文件写）—— 但都只被菜单调用 |
| 只读 CLI | C（仅只读） | `kctl.sh version/status/capabilities/service status` |

---

## 3. 结论：PCC 能安全复用的是什么

| 可安全复用 | 不可复用（必须改内核或走 pty） |
|---|---|
| 四家的**只读**探测（状态/版本/节点列表） | 除 xray 外的节点创建 |
| sing-box / mihomo 的批量生成（env 驱动） | 四家的证书签发 |
| xray 的 `node.sh` / `preset_batch.sh` / `verify.sh` | 四家的运维菜单深层功能（DNS/规则集/出站表单） |
| 四家的配置校验器 | 任何需要"多步交互才能拼出完整参数"的操作 |

**不要把「有 `add` 子命令」当成非交互入口** —— sing-box/mihomo/xray 的 `add` 都会在
内部继续 `read`，在无 TTY 环境下会失败或读到空值。
唯一例外是 xray 的 `preset_batch.sh`（纯参数驱动）。
