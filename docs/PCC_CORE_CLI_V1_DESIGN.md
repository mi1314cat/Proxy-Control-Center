# PCC Core CLI Interface v1.0 设计报告

> 任务性质：**只读审计 + 架构设计**。本次未修改任何仓库代码、未改动任何服务器配置、未执行安装/卸载/重启、未提交 Git。
> 审计时间：2026-12-04
> PCC 仓库实际状态：分支 `pcc/2.0-implementation`，HEAD **`25dc2eb`**（不是任务描述里的 `76d5b27`，后者落后 3 个提交）
> 四个内核仓库：`/root/deepseek/phase0-audit/src/{sing-box-core,mihomo--core,xray--core,hysteria2-core}`，各自 HEAD 见附录 A
> 审计方式：4 个子代理并行只读审计 + 主 Agent 逐条核实（下文每条结论都标注了「已核实」或「未核实」）

---

## 第一部分：现状审计

### 1.1 Sing-box Core

**结论：四家里接口最成熟的，改造需求最小，甚至可能为零。**

| 能力 | 证据 | 核实 |
|---|---|---|
| 服务端 argv 分支 | `src/sing-box.sh:311-320`：`init/check/reload/restart/status/list/node/batch/artifacts/menu` | 已核实 |
| 客户端 argv 分支 | `src/client/client.sh:2409-2427`，**17 个**子命令：`install/uninstall/init/add/list/del/update/check/start/stop/restart/reload/status/service/settings/install-ui/info`，并带用法行 | 已核实 |
| 协议模块约定 | `src/conf/*.sh` 末尾 `case`：`add/list/del/check` | 已核实（reality.sh） |
| 客户端非交互导入 | `client.sh:1179-1192`：读 **`SB_SUBS_PREFIX`** 环境变量；未设置且 stdin 非 tty 时**明确报错并给出用法**，不静默 | 已核实 |
| 多来源隔离 | 节点落盘 `node-<prefix>-<tag>.json`（`client.sh:1283-1285` 写 `.json/.txt/.meta`，`.meta` 记录 `source:"share"`）；订阅台账 `subscriptions.json` 含 `prefix`；更新时按前缀清理 `node-"$pre"-*`（`client.sh:1449`） | 已核实 |
| 下载通道非交互 | `sb_pick_proxy()`（`client.sh:232`）内有 `[[ -t 0 ]] || return 0` → 非交互自动直连 | 已核实 |
| 服务器标识 | `SB_SERVER_NAME`，`lib.sh:528-554`，落盘 `share-state/server-name` | 已核实（Agent A 报告） |
| **JSON 输出** | **无**。`list_configs` 等人读文本走 stderr（`conf/reality.sh:194` 的 `>&2`） | 已核实 |
| 证书外部覆盖 | `conf/batch.sh:258` **无条件重置** `SB_BATCH_CERT=real; SB_BATCH_CERT_CRT="" …` | 已核实 |
| 节点删除非交互 | 协议模块 `del` 读编号+确认（交互）；无 `del <proto> <idx>` | 已核实（Agent A） |

> **纠正 Agent A 的一处错误**：A 报告称「多来源无天然隔离，tag 冲突直接覆盖」。实际代码里 sing-box 客户端**已有前缀命名空间**（`$pre`），且导入外部订阅时强制要求前缀（`client.sh:1170-1192` 注释明确写「不加前缀会与本机已有节点重名，重名的后果是静默覆盖旧节点」）。**隔离机制已存在**，缺的是"对外暴露成稳定接口"。

### 1.2 Mihomo Core

**结论：比预期好——非交互导入和节点名前缀都已存在，不需要新造 `M_SERVER_NAME`。**

| 能力 | 证据 | 核实 |
|---|---|---|
| 客户端 argv | `src/client.sh:2161-2179`：`init` / `uninstall` / **`sub <url>`** / 其它→`client_menu`；**有 `BASH_SOURCE` 守卫**（可被 source 调用） | 已核实 |
| 订阅导入 | `client.sh:902` `node_add()`，`:910` 无参时 `read`；`sub <url>` 走 argv 传入 | 已核实 |
| 非交互命名 | **`CLIENT_SUB_NAME`**（`client.sh:972,1038,1057`） | 已核实 |
| **节点名前缀** | **`M_TAG_PREFIX` 已存在**（`src/lib/env.sh:592`，默认 `M-`；`:465` 注释「要改前缀设 M_TAG_PREFIX 即可」） | 已核实 |
| 订阅台账 | `$CLI_ROOT/subscriptions.json`，函数 `subs_get/subs_put/subs_del`（`client.sh:177-188,337,359`） | 已核实 |
| Provider | `gen_config()` 生成 `proxy-providers`（`client.sh:495-505`），文件在 `conf/providers/*.yaml` | 已核实 |
| 配置重建 | **`apply_change()`（`client.sh:408-420`）= `gen_config()` 全量重建 + 严格校验 + 失败回滚 + 重启** | 已核实 |
| 服务端 merge | `src/lib/merge.py:24-35,290-325`，`config.d/*.yaml` 合并进 `config.yaml` | 已核实（存在） |
| 全协议非交互开关 | `src/conf/all.sh:79-95`：`--quick/--dry-run/--only/--no-tls/--fp/…` | 已核实（Agent B） |
| `ts.sh` | **仓库中不存在**（仅 `src/server.sh:7-13` 提及为旧版对比） | 已核实 |
| JSON 输出 | 客户端无；`src/share/link_check.py --json`、`share_client.py` 有 | 已核实（Agent B） |

> **对用户问题的直接回答**：**不需要新增 `M_SERVER_NAME`**。`M_TAG_PREFIX` 已能满足"多台服务器节点名不撞"的需求（如 `M_TAG_PREFIX=hk-`）。若坚持要独立语义（服务器标识 ≠ 标签前缀），最小改动是在 `env.sh:592` 改为 `local pfx="${M_SERVER_NAME:-${M_TAG_PREFIX-M-}}"` —— 但**不建议**，因为会让节点名在两种语义间摇摆，且需迁移已生成产物。
>
> **重大风险（必须记录）**：`gen_config()` **全量重建 config.yaml**。任何用户对 `config.yaml` 里 `proxy-groups`/`rules` 的手工修改，下一次导入/更新都会被覆盖。这不是 bug，是该项目的既有设计（配置由脚本生成），但对"多来源导入"是好消息：**每次导入都是幂等重建，不会残留半份配置**。

### 1.3 Xray Core

**结论：客户端 xbd 的接口面最宽（26 个顶层命令），几乎不需要改造；服务端写入类缺口最多。**

| 能力 | 证据 | 核实 |
|---|---|---|
| xbd 顶层命令 | `Client/lib/actions.sh:3003-3042`，**26 个**业务命令 + `help`：`install/update/uninstall/node/sub/start/stop/restart/dialer/apply/port/ports/status/diagnose/panel/browser/ech/proxy/xray/export/cert/selftest/share/menu/multi/family` | 已核实 |
| 节点子命令 | `actions.sh:364-379`：`add/import`、`list/ls`、`use/select`、`remove/rm`、`check`、`browser`、`probe`、`sub`、`prune`、`sub-refresh`、`import-file` | 已核实（Agent C） |
| 节点导入 stdin | `actions.sh:391`：`if [ -z "$raw" ] && [ ! -t 0 ]; then raw=$(cat); fi` | 已核实 |
| 状态 JSON | `Client/lib/state.py:424`：`as_json = "--json" in argv` | 已核实 |
| 配置生成器 | `Client/lib/genconfig.py:1230` argparse：`--node/--all-nodes/--nodes-dir/--output/--mode/--validate-with`；`:1391` 输出 `{"ok": True, ...}` | 已核实 |
| 节点文件格式 | `$PREFIX/nodes/node-*.json` + `current` 符号链接（`state.py:113,126-128`）；字段见 `node.py:26 DEFAULT_NODE`（含 `group`） | 已核实（Agent C） |
| 运行配置 | `$PREFIX/runtime/xray-client.json`，由 `genconfig.py` 生成；重载 = `systemctl restart`（`actions.sh:1362` 等） | 已核实（Agent C） |
| 服务端节点查询 | `conf/lib/nodes.py` 输出 `{"nodes":…}` JSON；`conf/node.sh:856` argv：`list/show/rename/delete/delete-all/orphans` | 已核实（Agent C） |
| 服务端分享 | `conf/share.sh:1718` 有守卫 + argv：`create/list/refresh/ensure-subscription/…` | 已核实 |
| 服务器标识 | `X_SERVER_NAME`（`conf/batch.sh:546`），双落盘 `.server-name` + `naming.py` NAME_CACHE（`conf/lib/naming.py:56`） | 已核实 |
| 服务端节点创建 | `conf/mknode.sh` **纯交互**（`case "$1"` 只在内部函数，无顶层分发） | 已核实 |
| 证书/DNS | `conf/cert.sh`、`conf/dns.sh` **无 argv 入口**（尾部直接进菜单） | 已核实 |
| 来源隔离 | 节点 JSON 有 `group` 字段，但**不是"导入来源"语义**；无按来源批量删除 | 已核实（Agent C） |

### 1.4 Hysteria2 Core

**结论：结构上最不适合也最不需要改造。建议只加"只读状态适配层"，不动脚本。**

| 能力 | 证据 | 核实 |
|---|---|---|
| 脚本性质 | `hy2-panel-b.sh` 是**本地真脚本**（150KB），不是 curl 壳；`hy2-panel.sh` 23KB；另有 `fast-hy2.sh/log.sh/unlog.sh` | 已核实 |
| 入口 | 末尾 `main "$@"`，但 `main()` **不读参数**，直接进 `while true; do show_menu; done` | 已核实 |
| 守卫 | **无 `BASH_SOURCE` 守卫**（`grep -c BASH_SOURCE` = 0）→ 不能被安全 source | 已核实 |
| 已有函数 | `node_list()`(:1432)、`node_show_client()`(:1485)、`client_status()`(:2040)、`client_node_list()`(:2043)、`client_show_current()`(:2364) —— 都能产出状态，但输出是人读文本 | 已核实 |
| 并发保护 | `main()` 内 `flock -n 9` (`/tmp/hy2-panel.lock`) | 已核实 |
| 版本 | `version_detection` 在 PCC manifest 中为空，实测 `project_version` 常为 NULL | 已核实（PCC 侧） |

> 对用户问题的回答：**`status --json` 值得加，但不要改这个脚本**。做法是独立 `kctl.sh`（约 30 行 bash：`systemctl is-active` + 读 `/etc/hysteria/*.yaml` 的 `listen`/`tls` + `hysteria version`），完全不 source 面板，零风险。若要加 argv 分发，需要给脚本加守卫 + `case "$1"`（约 10 行），属于"小范围修改"，可选。

### 1.5 PCC 当前调用方式

| 维度 | 事实 | 证据 | 核实 |
|---|---|---|---|
| 路径发现 | **硬编码候选目录** + 环境变量覆盖 | `batch.py:26-33 INSTALL_DIRS`、`_dir_for()` `:127-133`；`client_sub.py:28-37 CLIENT_PATHS`；`egress.py:52-63 CONF_CANDIDATES`；`api_panels.py:24-33` | 已核实 |
| 入口探测 | 按内核分支 + 拒绝 curl 壳 | `batch.py:168-260 detect()`、`_is_wrapper()` | 已核实 |
| 执行方式 | **argv 数组，从不过 shell** | `exec/base.py:95-110 check_argv()`；`exec/local.py:21,33` | 已核实 |
| 输出处理 | `Popen` + `communicate(timeout)`；超时 `exit_code=124` + `timed_out`；`killpg` 终止进程组 | `exec/local.py:33-57`、`base.py:56-110` | 已核实 |
| 任务与日志 | `POST /api/actions` → hub 建任务；`GET /api/tasks/{id}`、`/logs?after=`、SSE `/api/events` | `api_tasks.py:24-80`、`runner.py:196-230` | 已核实 |
| PTY 判定 | `pty/manager.py route_for()`：`kind=pty` → PTY；未知 kind **抛错拒绝**（保守） | `pty/manager.py:26-83` | 已核实 |
| PTY 依赖面 | 152 个动作中 **40 个 pty**：各内核 `panel.open(.client)`、`core.install.server/client`、`core.update_kernel`、`core.uninstall.server/client`、`node.create`、`node.delete`、`node.batch_create`；无 `.sh` 后缀的入口只有 Xray 客户端的 `bin/xbd`（显式 `interpreter=bash`） | manifests 统计（`python3 scripts/build_manifests.py`） | 已核实 |
| 内核专用代码 | `detect()`、`_fill_command()`、`CLIENT_PATHS`、`_runtime_config_dir()`、`_target_file()`、`sub_content` 四个采集器、`egress` 四个发现器、`api_panels` 三个探测器、`readers` 四个 probe | 见第二部分表 | 已核实 |
| 正在变成"第二个配置生成器" | `client_apply.py:336-420` 直接把订阅内容写进内核配置文件（`os.replace`），仅对 sing-box 有效，其余已被 preflight 拦下 | `client_apply.py` | 已核实 |

---

## 第二部分：接口能力矩阵

**五档定义**
- ✅ **原生**：现成 argv，PCC 直接调用，零改动
- 🟡 **薄适配**：只需在项目里加一个 `kctl.sh`（只调现有函数/解析现有文件），不改底层
- 🟠 **小改**：需要给现有脚本加少量参数/守卫（≤30 行，不动算法）
- 🔴 **结构改动**：需要改数据模型/目录结构/生成器（本次不建议做）
- ⛔ **不建议**：风险高于收益

| 能力 | sing-box | mihomo | xray | hysteria2 |
|---|---|---|---|---|
| `version --json` | 🟡 适配（读 VERSION/内核 `version`） | 🟡 适配 | 🟡 适配 | 🟡 适配（`hysteria version`） |
| `status --json` | 🟡 适配（`client.sh status` 文本→解析，或读单元+配置） | 🟡 适配（`systemctl` + `subscriptions.json`） | ✅ `xbd status --json` | 🟡 适配（独立脚本，不 source） |
| `capabilities --json` | 🟡 新增（纯静态声明） | 🟡 新增 | 🟡 新增 | 🟡 新增 |
| `client list --json` | 🟡 读 `nodes/` + `subscriptions.json` | 🟡 读 `subscriptions.json` + `providers/` | ✅ `xbd node list`（需加 `--json` 格式化） | ⛔ 不需要 |
| `client import --url` | ✅ **`SB_SUBS_PREFIX=<p> client.sh add <url>`** | ✅ **`CLIENT_SUB_NAME=<n> client.sh sub <url>`** | ✅ **`xbd node sub <url>`**（无来源标记） | ⛔ 不需要 |
| `client remove --source-id` | 🟡 按前缀删 `node-<pre>-*` + 改 `subscriptions.json` | 🟡 source `client.sh` 调 `subs_del` + 删 provider + `apply_change` | 🟠 需 xbd 支持按 `group`/来源删，或适配层遍历 `nodes/*.json` 逐个 `xbd node remove` | ⛔ 不需要 |
| `client apply/check` | ✅ `check`、`restart` | ✅ `apply_change`（source 调用） | ✅ `xbd apply`、`genconfig.py --validate-with` | ⛔ |
| `server nodes --json` | 🟡 读 `config/*.json` | 🟡 读 `conf/config.d/*.yaml` | ✅ `conf/lib/nodes.py` JSON | 🟡 读 `/etc/hysteria/*.yaml` |
| `server node create` | 🟠 协议脚本 `add` 交互，需 `add --proto … --json` | 🟠 同左 | 🔴 `mknode.sh` 纯交互，字段多 | ⛔ |
| `server node remove` | 🟠 `del` 交互，需 `del <proto> <idx>` | 🟠 同左 | ✅ `node.sh delete <tag>` | ⛔ |
| `service start/stop/restart` | ✅ 已有 | ✅ 已有 | ✅ 已有 | 🟡 适配（systemctl） |
| `share list --json` | 🟡 适配 | 🟡 `link_check.py --json` | ✅ `share.sh list` | ⛔ |
| `deploy plan/apply`（全协议批量） | ✅ `sing-box.sh batch` + `SB_BATCH_*` | ✅ `all.sh --quick/--only/--dry-run` | ✅ `batch.sh` + `X_BATCH_*` | ⛔ 无批量入口 |
| 证书外部指定 | 🟠 `batch.sh:258` 无条件重置 | ✅ `CERTS_DIR` 可用 | 🟠 无证书参数 | ⛔ 不涉及 |
| 节点名前缀 | ✅ `SB_SERVER_NAME` | ✅ **`M_TAG_PREFIX`（已存在）** | ✅ `X_SERVER_NAME` | ⛔ |

---

## 第三部分：统一 CLI 规范（v1）

### 3.1 落点与命名

**推荐每个项目根目录新增一个文件：`kctl.sh`**（kernel control）。

不叫 `pcc.sh` 的理由：接口不该以其消费者命名——将来别的管理面板（或用户手工）也能用。若你更喜欢 `pcc.sh`，可用符号链接或首行注释说明，功能一致。

```
<project-root>/kctl.sh        # 唯一新增的入口（可执行）
```

**硬性约束**：`kctl.sh` 内部**只允许**：
1. 参数解析与校验；
2. 调用本项目**已存在**的脚本/函数（`bash -n`/子进程/source 已有守卫的脚本）；
3. 读取本项目**自己的**配置文件/产物（只读，用于组装 JSON）；
4. 格式化 JSON 到 stdout；
5. 返回标准退出码。

**禁止**：在 `kctl.sh` 里重新实现协议生成、配置合并、证书处理。

### 3.2 命令组织

```
kctl.sh version            [--json]
kctl.sh capabilities       [--json]
kctl.sh status             [--json] [--role server|client]

kctl.sh client list        [--json]
kctl.sh client import      --url <URL> | --file <PATH>
                           [--source-id <ID>] [--name <NAME>] [--prefix <P>]
                           [--dry-run] [--json]
kctl.sh client remove      --source-id <ID> [--json]
kctl.sh client apply       [--json]
kctl.sh client check       [--json]

kctl.sh server nodes       [--json]
kctl.sh server node create --protocol <P> [--dry-run] [--json]
kctl.sh server node remove --id <ID> [--json]

kctl.sh service status|start|stop|restart [--json]
kctl.sh share list         [--json]
```

- 命令层级固定两层（`<域> <动作>`），域只有 `client/server/service/share`。
- 未实现的命令**必须存在**并返回 `UNSUPPORTED`（而不是"command not found"），这样 PCC 可以统一探测。
- 参数一律 `--kebab-case`；布尔用 `--flag`（无值）。
- 所有写操作必须有 `--dry-run`。

### 3.3 JSON 输出契约

成功：
```json
{
  "ok": true,
  "code": "OK",
  "message": "",
  "data": {},
  "meta": {
    "schema": 1,
    "project": "sing-box",
    "project_version": "1.x",
    "role": "client",
    "duration_ms": 128,
    "ts": "2026-12-04T10:00:00Z"
  }
}
```

失败：
```json
{
  "ok": false,
  "code": "UNSUPPORTED",
  "message": "当前内核不支持 client.remove",
  "data": null,
  "meta": { "schema": 1, "project": "hysteria2", "role": "server" }
}
```

**强制规则**
1. `--json` 时 **stdout 只允许一行完整 JSON**；任何日志/进度/警告 → **stderr**。
2. `data` 里禁止出现：订阅 token、密码、私钥、完整订阅 URL（脱敏为 `host + /sub/***`）。
3. 数字与布尔用原生 JSON 类型，不要把 `"true"` 写成字符串。
4. 时间统一 ISO-8601 UTC 字符串（不用 epoch，除明确标注 `*_ts`）。
5. 顶层键固定为这 5 个，新增信息一律放 `data`/`meta`。

### 3.4 退出码与错误码

| 退出码 | code | 含义 |
|---|---|---|
| 0 | `OK` | 成功（含幂等无变化） |
| 2 | `INVALID_ARGUMENT` | 参数缺失/非法 |
| 3 | `UNSUPPORTED` | 本项目不支持该命令（**必须显式返回**） |
| 4 | `NOT_FOUND` | 目标不存在（node/source/service） |
| 5 | `CONFLICT` | 状态冲突（重名、正在运行、锁占用） |
| 6 | `PERMISSION_DENIED` | 非 root / 权限不足 |
| 7 | `DEPENDENCY_MISSING` | 缺内核二进制/依赖/转换器 |
| 8 | `TIMEOUT` | 内部操作超时 |
| 1 | `INTERNAL` | 其它未分类错误 |

- **幂等**：`client remove` 删不存在的 source → `ok:true, data.removed=false`，退出 0（不报 NOT_FOUND），避免编排脚本反复重试。
- `client import` 同 `--source-id` 重复执行 → 覆盖该来源，退出 0。

### 3.5 版本与能力发现

`capabilities` 输出（PCC 用它决定 UI 是否显示按钮）：
```json
{
  "ok": true, "code": "OK",
  "data": {
    "schema": 1,
    "commands": {
      "client.import": {"supported": true, "since": 1, "modes": ["url","file"]},
      "client.remove": {"supported": false, "reason": "需要按来源删除的底层入口"},
      "client.list":   {"supported": true, "since": 1},
      "server.node.create": {"supported": false, "reason": "协议脚本为交互式"}
    },
    "prefix_support": {"client": "SB_SUBS_PREFIX", "server": "SB_SERVER_NAME"}
  },
  "meta": { "schema": 1, "project": "sing-box" }
}
```

- `schema` 为**整数**接口大版本；破坏性变更才 +1。
- 小改动（新增命令）只改 `capabilities`，不动 `schema`。
- PCC 启动时缓存一次，失败则降级为"仅只读"。

### 3.6 安全与回滚

1. 所有写操作前自动备份：`<project>/backup/kctl-<ts>/`（至少包含将被改写的配置文件）。
2. 写操作失败必须**自动回滚**并返回 `INTERNAL` + `data.rollback=true`。
3. `--dry-run` 不得产生任何写入（含备份目录也不要建）。
4. 不得在 JSON/stdout 打印敏感值。
5. 需要 root 的命令先自检 `EUID`，否则 `PERMISSION_DENIED`。

---

## 第四部分：各项目最小改造方案

### 4.1 Sing-box：**只加一个文件**

| 项 | 内容 |
|---|---|
| 新增 | `kctl.sh`（约 150 行）：解析参数 → 调 `src/client/client.sh` / `src/sing-box.sh` → 读 `nodes/`、`subscriptions.json`、`config/*.json` 组装 JSON |
| 修改 | **无需修改任何现有文件**（`client import` 用 `SB_SUBS_PREFIX`，`client list` 读台账，`status` 读单元） |
| 底层改动 | 无 |
| 风险 | 低。唯一风险是解析 `client.sh list` 的文本输出——建议**不解析文本**，直接读 `nodes/node-*.json` 与 `subscriptions.json`（项目自己的数据结构，稳定） |
| 兼容性 | 完全兼容，原菜单不变 |
| 测试 | `kctl.sh capabilities --json` / `client import --url <测试订阅> --prefix t1 --dry-run` / 真导入后 `client list --json` 数量与 `nodes/` 一致 / `client remove --source-id t1` 后确认 `node-t1-*` 全消失、其他来源不受影响 |
| 可选小改 | 给 `conf/*.sh` 的 `list` 加 `--json`（不做也能用） |

### 4.2 Mihomo：**只加一个文件（利用 source 守卫）**

| 项 | 内容 |
|---|---|
| 新增 | `kctl.sh`（约 180 行）。因为 `src/client.sh` **有 `BASH_SOURCE` 守卫**，`kctl.sh` 可以 `source` 它后直接调用 `subs_get/subs_put/subs_del/gen_config/apply_change/node_add` |
| 修改 | **无需修改现有文件** |
| 节点名前缀 | **不需要 `M_SERVER_NAME`**，直接用 `M_TAG_PREFIX`（已存在）。若要独立语义，最小改动：`src/lib/env.sh:592` 改 `local pfx="${M_SERVER_NAME:-${M_TAG_PREFIX-M-}}"`（🟠 小改，约 1 行）——**建议先不做** |
| 风险 | 中低。`apply_change()` 会 `gen_config()` 全量重建 `config.yaml` 并重启服务；必须文档化"客户端 config.yaml 是生成物，不要手改" |
| 兼容性 | 完全兼容 |
| 测试 | `client import` 两次（幂等：provider 数不增）/ `client remove --source-id` 后确认该 provider 消失且其他组不受影响 / `mihomo -t` 校验通过 / 服务重启成功 |
| 需额外确认（未核实） | `subs_del` 是否连带清理 `providers/*.yaml` —— **需读代码或实测确认**，否则 remove 会残留空 provider |

### 4.3 Xray：**客户端几乎零改动；来源隔离需一个小决定**

| 项 | 内容 |
|---|---|
| 新增 | `kctl.sh`（约 200 行） |
| 客户端 | `xbd node sub <url>`、`node add`（支持 stdin）、`node list`、`node remove <n>`、`apply`、`status --json`、`genconfig.py` 全部现成 → **零改动** |
| 来源隔离 | 两个方案（需你选）：<br>**A（推荐，PCC 侧）**：`kctl.sh` 维护 `nodes/.kctl-sources.json`（source→node 名映射），remove 时按映射逐个 `xbd node remove`。**不改 xbd**。<br>**B（上游侧）**：给 `xbd node sub/add` 加 `--group <source>`，写入 node JSON 已有 `group` 字段。约 10-15 行改动，语义更干净，但改的是你的成熟项目 |
| 服务端 | `server nodes --json` = `conf/lib/nodes.py <conf_dir> json`（现成）；`server node remove` = `conf/node.sh delete <tag>`（现成）；`server node create` = **需改 `conf/mknode.sh` 加 argv**（🟠，字段多、风险中） |
| 风险 | 客户端低；服务端 `mknode.sh` 改造中（协议字段组合多，易漏参数） |
| 兼容性 | 完全兼容 |
| 测试 | `node sub` 导入后 `nodes/` 数量正确 / `apply` 后 `runtime/xray-client.json` 有效（`xray -test`）/ 按来源 remove 后仅该来源节点消失 |

### 4.4 Hysteria2：**建议只加只读状态**

| 项 | 内容 |
|---|---|
| 新增 | `kctl.sh`（约 30-40 行，**不 source 面板**）：`systemctl is-active`、读 `/etc/hysteria/*.yaml` 的 `listen`/`tls.sni`、`hysteria version` |
| 修改 | **不改**。若要 argv 分发，需加守卫 + `case`（🟠 约 10 行），**不建议** |
| 支持范围 | 只实现 `version`/`status`/`capabilities`，其余命令一律 `UNSUPPORTED` |
| 风险 | 极低 |
| 测试 | `kctl.sh status --json` 与 `systemctl is-active` 一致；未安装时返回 `data.installed=false` 而不是报错 |

### 4.5 明确"完全不用改"的项目

- **mihomo**：若接受 `M_TAG_PREFIX`（已存在）作为节点名前缀 → **零文件修改**，只加 `kctl.sh`。
- **xray 客户端**：若接受方案 A（PCC 侧维护来源映射）→ **零文件修改**。
- **hysteria2**：只读状态 → **零文件修改**。
- **sing-box**：**零文件修改**。

> 也就是说：**四个项目都可以做到"只新增 `kctl.sh`，不改任何现有文件"**。需要改底层才能拿到的只有：xray 服务端 `node create`、三家协议脚本的 `del <proto> <idx>`、sing-box 证书外部指定。这些都可以延后。

---

## 第五部分：PCC 接入方案

### 5.1 新增一层，替换散落的探测

```
server/pcc/kernelcli/
  __init__.py
  base.py        # KernelClient: 调 kctl.sh，校验 schema/JSON/退出码，超时与重试
  registry.py    # 发现项目（环境变量 > 约定路径 > capabilities 探测），缓存 capabilities
```

PCC 不再硬编码 `INSTALL_DIRS` / `CLIENT_PATHS` / `CONF_CANDIDATES`，改为：
1. 按约定路径 + `PCC_KERNEL_<K>_DIR` 找项目根；
2. 执行 `kctl.sh capabilities --json`；
3. 缓存 `{project: {schema, commands, ...}}`；
4. UI 按 `commands.*.supported` 决定按钮显示。

### 5.2 执行通道

复用现有执行层（`exec/local.py`、`exec/ssh.py`，argv 数组 + 超时 124 + killpg），新增 manifest `exec.kind: "cli"`：

```json
{"kind": "cli", "command": ["client", "import"],
 "args": {"url": "{url}", "prefix": "{prefix}", "json": true}}
```

`runner` 把它翻译成 `["bash", "<project>/kctl.sh", "client", "import", "--url", ..., "--json"]`，然后解析 stdout JSON → 写入任务结果。**PCC 不再关心内核内部路径与格式**。

### 5.3 逐步收敛（不破坏现有工作区）

| 步骤 | 动作 | 回收的 PCC 代码 |
|---|---|---|
| 1 | `client_sub` 的 sing-box 分片写入 → 改为 `kctl client import` | `client_sub._apply_singbox_fragment`、`_dedupe_singbox_outbounds`（约 120 行） |
| 2 | `client_apply` 对 mihomo/xray 的"拒绝" → 改为调 `kctl` | `client_apply` 大部分（约 400 行，保留备份/回滚通用能力） |
| 3 | `detect()` / `_fill_command()` → `kctl capabilities` + `kctl deploy` | `batch.py` 的 per-kernel 分支（约 120 行） |
| 4 | `sub_content` 四个采集器 → `kctl server nodes --json` | 约 150 行 |
| 5 | `egress`/`api_panels`/`readers` 的 per-kernel 探测 → `kctl status --json` 扩展字段 | 约 200 行 |

**保留在 PCC 的**：Web UI、用户/角色/权限、任务队列与 SSE、PTY 会话管理、订阅来源台账（多服务器的上层编排）、审计日志、端口/证书规划的**编排**（不生成配置）。

**交还内核的**：节点/配置的生成、校验、合并、落盘、服务重载、原生面板信息。

### 5.4 兼容与降级

- 某项目没有 `kctl.sh` → PCC 回退到当前行为（走 manifest 动作 + PTY），UI 标注"该内核未提供结构化接口"。
- `kctl` 报 `UNSUPPORTED` → UI 隐藏对应按钮，不再显示"假按钮"。
- `schema` 不匹配 → 拒绝调用并提示升级，不做猜测性解析。

---

## 第六部分：分阶段实施计划

| 阶段 | 内容 | 改动面 | 风险 | 预估 | 验收标准 |
|---|---|---|---|---|---|
| **P0** | 冻结本规范 v1；给 **sing-box** 写 `kctl.sh`（零内核改动） | 1 新文件 | 低 | 0.5d | `capabilities/status/client list/client import/client remove` 全部 `--json` 通过；原菜单不受影响 |
| **P1** | **mihomo** `kctl.sh`（source 守卫，零内核改动，用 `M_TAG_PREFIX`） | 1 新文件 | 中低 | 1d | 幂等导入；`client remove` 后 provider 与组同时消失；`mihomo -t` 通过 |
| **P2** | **xray** `kctl.sh`（客户端零改动，方案 A 的来源映射） | 1 新文件 | 低 | 1d | 按来源删除准确；`apply` 后 `xray -test` 通过 |
| **P3** | **hysteria2** 只读 `kctl.sh` | 1 新文件 | 极低 | 0.5d | 状态与实际一致；未安装时 `installed=false` |
| **P4** | PCC 接入：`kernelcli` 层 + `exec.kind=cli`；先用 sing-box 打通 | PCC 内部 | 中（回归风险） | 1.5d | 旧 PTY 路径仍可用；sing-box 客户端导入走 CLI；389 项测试不退化 |
| **P5** | PCC 逐步替换 mihomo/xray 客户端导入 | PCC 内部 | 中 | 1d | 三个内核客户端导入都不再由 PCC 写文件 |
| **P6（延后）** | 服务端 `node create`、协议脚本 `del <proto> <idx>`、sing-box 证书外部指定 | 各内核 🟠 | 中 | 2-3d | 需单独评审 |

**排序理由**：先 sing-box（已有全部原语）→ 用它的形态固化规范；mihomo 次之（有 source 守卫，成本最低）；xray 客户端次之（写操作风险低）；HY2 只读收尾；PCC 接入放最后，避免边改接口边改消费方。

---

## 第七部分：风险清单

### 7.1 可能影响现有协议配置

| 风险 | 涉及 | 说明与对策 |
|---|---|---|
| 给协议脚本加 `del <proto> <idx>` 时改坏交互分支 | sing-box/mihomo/xray 的 `conf/*.sh` | 只加 `case` 分支，不改已有函数体；用 `bash -n` + 逐协议 dry-run 验收 |
| `mknode.sh` 参数化后字段缺失 | xray 服务端 | 字段多（传输/安全/伪装），建议**延后**，先只用 `node.sh delete` |
| `M_SERVER_NAME` 与 `M_TAG_PREFIX` 语义重叠 | mihomo | **决定：不新增**，统一用 `M_TAG_PREFIX` |

### 7.2 可能覆盖用户现有配置

| 风险 | 涉及 | 说明与对策 |
|---|---|---|
| **`gen_config()` 全量重建 `config.yaml`** | mihomo 客户端 | 这是既有设计；导入/删除都会重建。对策：①文档写明 config.yaml 是生成物；②`kctl` 写前备份到 `backup/kctl-<ts>/`；③导入只增删 provider，不改组的定义逻辑 |
| 导入同名节点静默覆盖 | sing-box | 已由前缀机制防住；`kctl` 强制要求 prefix（缺省用 source-id），不提供"无前缀导入" |
| PCC 直接写内核配置 | PCC `client_apply` | 已在 P4/P5 收敛为调 CLI；过渡期保留 preflight 拒绝 |

### 7.3 可能破坏客户端订阅

| 风险 | 涉及 | 说明与对策 |
|---|---|---|
| 删除来源时误删其他来源节点 | sing-box / mihomo / xray | 三家都以 prefix/group 命名；`kctl client remove` **只删该 source 命名空间**；测试必须覆盖"双来源删一个" |
| `subs_del` 不清理 provider 文件（**未核实**） | mihomo | 实施前必须读 `client.sh` 的 `subs_del` 确认；若不清，`kctl` 补一步删 `providers/<name>.yaml` |
| 导入触发服务重启导致短暂断网 | mihomo / xray / sing-box | `--dry-run` 默认；真实导入前提示；PCC 侧串行化 |

### 7.4 涉及服务重载

| 项目 | 重载方式 | 风险 |
|---|---|---|
| sing-box | `client.sh restart` / `reload` | 低（有 `check` 前置） |
| mihomo | `apply_change()` → 严格校验 + 回滚 + `systemctl restart` | 中（重启期断流） |
| xray | `xbd apply` → `systemctl restart` | 中（同上） |
| hysteria2 | 本期不涉及 | — |

### 7.5 建议暂缓

1. **服务端 `node create` 全量参数化**（三家都涉及协议生成，风险最高、收益最低）。
2. **`M_SERVER_NAME`**（`M_TAG_PREFIX` 已够）。
3. **xray `cert.sh`/`dns.sh` 参数化**（纯交互菜单，与本次目标无关）。
4. **sing-box `SB_BATCH_CERT_*` 外部覆盖**（只影响"强制指定证书"，可延后）。
5. **`deploy plan/apply` 统一化**（各内核端口/证书语义差异大，先各自保留）。

---

## 附录 A：审计基线与未核实项

**仓库 HEAD**
| 项目 | 路径 | HEAD |
|---|---|---|
| PCC | `/root/deepseek/pcc/proxy-control-center` | `25dc2eb`（`pcc/2.0-implementation`，工作区干净） |
| sing-box-core | `.../src/sing-box-core` | `6238572` |
| mihomo--core | `.../src/mihomo--core` | `661118a` |
| xray--core | `.../src/xray--core` | `a1d227d` |
| hysteria2-core | `.../src/hysteria2-core` | `c9fd256` |

**本次为只读审计，以下结论需要真实执行才能确认（未核实）**
1. mihomo `client.sh sub <url>` 在完全非交互环境下是否一次成功（可能仍有一处 `read`）。
2. mihomo `subs_del` 是否连带删除 `providers/*.yaml`。
3. sing-box `client.sh add <url>` + `SB_SUBS_PREFIX` 端到端是否零交互（代码路径已确认，未实跑）。
4. xray `xbd node remove` 接受的是编号还是 name（两种都有迹象），影响 `client remove` 实现。
5. 各家 `apply_change`/`restart` 的实际耗时与断流窗口。

**验证这些项需要的条件**：在一台可丢弃的机器（或用 `--dry-run` + 临时目录）上真实执行导入/删除；本次任务禁止执行写操作，故未做。
