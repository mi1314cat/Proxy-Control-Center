# 架构设计

## 1. 总体结构

```
┌──────────────────────────────────────────────────────────────────┐
│                        Control Center Server                     │
│  Web UI (React/Tailwind, 静态)   REST API   SSE   SQLite         │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │ 用户认证 · 主机管理 · 任务调度 · 节点索引 · 审计 · 指标    │  │
│  │ Manifest Registry（有限命令面 / 参数校验 / 风险分级）      │  │
│  └────────────────────────────────────────────────────────────┘  │
└───────────────▲──────────────────────────┬───────────────────────┘
                │ HTTPS 长轮询（出站）      │ 反向代理 / SSH 隧道（建议）
                │ 签名 + nonce              │
   ┌────────────┴───────────┐   ┌───────────┴────────────┐
   │   Agent (host: rn)     │   │   Agent (host: cc)     │
   │  readers / executor    │   │  readers / executor    │
   └────────────┬───────────┘   └───────────┬────────────┘
                │ 调用原项目入口             │
      ┌─────────┴─────────┐        ┌────────┴────────┐
      │ Xray  Mihomo      │        │ Xray client     │
      │ Sing-box HY2      │        │ Mihomo client   │
      │ Share-Service     │        │ SB/HY2 client   │
      └───────────────────┘        └─────────────────┘
```

四个被管理的代理内核与分享服务**始终独立运行**，管理中心不代理流量、不碰内核实现。

---

## 2. 四个不能混淆的概念

| 概念 | 部署位置 | 职责 |
|---|---|---|
| **Control Center Server** | 一台机器（模式 A/C） | Web UI、API、DB、任务、索引、审计 |
| **Control Center Agent** | 每台被管理机器（模式 B/C） | 探测、执行、上报 |
| **Proxy Core Server** | 任意机器 | 原项目的服务端角色 |
| **Proxy Core Client** | 任意机器 | 原项目的客户端角色 |

「管理中心服务端已安装」不代表任何内核已安装；「某内核客户端已安装」也不代表其服务端已安装。
数据模型用 `cores(host_id, project_id, role)` 三元组表达，角色缺失就是 `installed=0`。

---

## 3. 通信协议

Agent 只做**出站**连接，避免为每台机器开放管理端口。

| 端点 | 方法 | 用途 |
|---|---|---|
| `/api/agent/enroll` | POST | 用一次性令牌换取 `agent_id` + 32 字节密钥（令牌在有效期内可重试） |
| `/api/agent/poll` | POST | 长轮询取任务（默认挂起 25s） |
| `/api/agent/task/{id}/start` | POST | 声明开始 |
| `/api/agent/task/{id}/log` | POST | 批量日志（客户端 0.4s / 40 行聚合） |
| `/api/agent/task/{id}/progress` | POST | 进度 |
| `/api/agent/task/{id}/finish` | POST | 终态 + 结果 |
| `/api/agent/inventory` | POST | 内核 / 节点 / 分享 / 指标快照 |
| `/api/agent/rotate` | POST | 自助轮换密钥 |

每个请求都带：

```
X-PCC-Agent:  agent_id
X-PCC-Ts:     unix 秒（±300s 内有效）
X-PCC-Nonce:  随机数（服务端 10 分钟内去重，防重放）
X-PCC-Sig:    base64(HMAC-SHA256(secret, METHOD\nPATH\nTS\nNONCE\nsha256(body)))
```

签名覆盖方法、路径、时间戳、nonce 与 body 哈希，因此路径篡改、重放、body 篡改都会失败。

### 浏览器侧

- 会话：HttpOnly + SameSite=Lax Cookie，DB 里只存 `sha256(token)`
- 写操作：`X-CSRF-Token` 双提交
- 实时：`GET /api/events` SSE（任务状态 + 日志游标 + 心跳）

---

## 4. Manifest：唯一的能力来源

`manifests/projects/<id>.json`（由 `scripts/build_manifests.py` 生成）。

> **为什么是 JSON 而不是 YAML**：服务端与 Agent 都坚持零第三方依赖，
> 而标准库没有 YAML 解析器。字段名与最初设想的 YAML schema 一一对应，
> 用 JSON 换取「安装即用、不需要 pip」。如需 YAML，可加一层转换而不改 schema。

```json
{
  "manifest_version": 1,
  "project": {
    "id": "sing-box",
    "name": "Sing-box",
    "repository": "https://github.com/mi1314cat/sing-box-core",
    "accent": "#10b981",
    "summary": "…",
    "roles": {
      "server": {
        "supported": true,
        "install_dir": "/root/catmi/sing-box",
        "config_path": "/root/catmi/sing-box/config",
        "service_name": "sing-box.service",
        "protocols": ["vless", "hysteria2", "anytls", "..."],
        "notes": "…"
      },
      "client": { "supported": true, "...": "..." }
    },
    "capabilities": {
      "node_create": { "status": "supported", "invoke": "SB_BATCH=1 conf/<proto>.sh add" },
      "install_server": { "status": "experimental", "defect": "install.sh:317 $ARROW" }
    },
    "version_detection": { "project_version": "VERSION", "engine_version": "sing-box version" },
    "notes": "审计备注"
  },
  "actions": [ … ]
}
```

### 动作（action）

```json
{
  "id": "service.restart",
  "title": "重启服务",
  "role": "server",
  "group": "service",
  "risk": "medium",
  "confidence": "verified",
  "requires_confirm": false,
  "requires_backup": false,
  "timeout": 900,
  "params": { "lines": { "kind": "int", "min": 10, "max": 4000, "default": 200 } },
  "exec": { "kind": "builtin", "name": "service.control", "args": { "op": "restart" } }
}
```

### exec 的四种形态

| kind | 语义 | 示例 |
|---|---|---|
| `argv` | 直接 `exec` 一个程序 | `systemctl <op> <unit>` |
| `script` | `interpreter path args…` | `bash {_scripts}/src/conf/all.sh --quick` |
| `builtin` | Agent 内的 Python 组合逻辑 | `config.validate`、`project.sync`、`share.list` |
| `pty` | 驱动交互式菜单（脚本化 keystroke） | `hy2-panel-b.sh` 的 `1 → 1 → 2` |

**所有 `argv` / `script` 都以数组传递，从不经过 shell。** 参数占位符 `{name}` 只做字符串
替换（已按 schema 校验），因此不存在命令注入面。

内置占位符由 Agent 注入：

- `{_scripts}` → Agent 维护的原项目源码缓存 `/var/lib/proxy-control-center-agent/projects/<id>`
- `{_install_dir}` → 探测到的安装目录
- `{_service}` → 探测到的 systemd 单元

### 参数类型

`string / int / bool / enum / port / path / name / multiline`，加 `required`、`values`、
`min`、`max`、`maxlen`、`pattern`、`multiple`、`default`。
`name` 限定 `[A-Za-z0-9][A-Za-z0-9._@-]{0,62}`，`path` 必须是绝对路径且不含 `..`。

### 风险与确认

| risk | 需要确认 | 需要备份 | 并发限制 |
|---|---|---|---|
| low | 否 | 否 | — |
| medium | 否 | 否 | — |
| high | 是 | 视动作 | 同主机串行 |
| critical | 是 | 是 | 同主机串行 |

服务端要求 `confirm` 字段等于动作 id（而不是一个布尔），避免「点错确认」跨动作复用。

### dry-run

所有变更类动作都声明 `dry_run` 参数。Agent 会打印**即将执行的完整 argv 与环境变量**并直接返回，
不执行任何命令。这是验证参数映射、以及在不需要动生产的前提下审查动作的主要手段。

---

## 5. 数据库（SQLite，WAL）

| 表 | 作用 | 关键约束 |
|---|---|---|
| `users` / `sessions` | 账户与会话 | 会话只存 token 哈希 |
| `hosts` | 主机 | `name` 唯一；`kind` = local/remote |
| `enroll_tokens` | 注册令牌 | 只存哈希；有效期可重试 |
| `agents` | Agent 凭据 | 密钥包装后存储；按 host 轮换 |
| `cores` | 内核实例 | `UNIQUE(host_id, project_id, role)` |
| `nodes` | 节点**索引** | `UNIQUE(host_id, project_id, role, node_key)` |
| `shares` | 分享**索引** | 由 Share-Service 镜像而来，只读 |
| `tasks` / `task_logs` | 任务与日志 | 日志按 `seq` 递增，SSE 用游标 |
| `audit` | 审计 | 所有变更类操作 |
| `metrics` | 资源采样 | 按天保留 |
| `backups` | 备份记录 | 实际文件在主机上 |

**`nodes` 不是第二份真实配置。** 它只保存展示字段与 `source_config_ref`（指向原项目文件），
`PATCH /api/nodes/{id}` 只允许改显示名与备注。

节点索引的同步规则：Agent 的 inventory 会带上 `enumerated: [{project_id, role}]`，
服务端**只对本次真正枚举过的 (项目, 角色) 做删除对齐**，不会因为某个项目探测失败就清空它的节点。

---

## 6. 任务模型

```
queued → dispatched → running → succeeded | failed | cancelled | timeout
```

- 服务端 `POST /api/actions` 是**唯一**创建任务的入口：校验主机在线 → 校验动作存在 →
  校验角色 → 校验参数 → 风险确认 → 并发检查 → 入库
- Agent 侧再校验一次（同一份 manifest），因此服务端被攻破也不能让 Agent 执行清单外的命令
- 超时由服务端 reaper 兜底（默认 3600s），进程由 Agent 按 `task_max_runtime` 与动作 `timeout` 双重限制
- 日志逐行入库并推 SSE；`task_logs.seq` 让断线重连不丢日志

---

## 7. 安全模型

| 面 | 措施 |
|---|---|
| 密码 | scrypt（n=2^14, r=8, p=1）+ 16 字节盐；强度校验 |
| 登录 | 失败计数 + 锁定窗口；未知用户也走一次假校验，避免时序侧信道 |
| 会话 | 随机 32 字节、DB 存哈希、绝对过期 + 空闲过期、改密即全失效 |
| CSRF | 每会话 token + 写方法强制校验 |
| Agent 身份 | HMAC 签名 + 时间戳 + nonce 去重 |
| 密钥静态存储 | 主密钥（`/etc/proxy-control-center/server.secret`, 0600）派生的 HMAC 密钥流包装 |
| 主密钥创建 | `O_EXCL` 原子创建，避免安装器与服务并发创建出两把不同的钥匙 |
| 命令执行 | manifest 白名单 + 参数 schema + argv 数组 + 无 shell |
| 路径 | `safe_join` 拒绝越界；`path` 参数校验 |
| 输出 | `redact()` 对 `passw/secret/token/private/uuid/psk/auth` 等键脱敏 |
| 卸载/删除 | 高风险动作强制 `confirm=action_id` + 影响预览 |
| 暴露面 | 默认 `127.0.0.1`；TLS 支持 CA 校验 / 指纹固定 |

### 已知的安全边界（如实说明）

- Agent 以 root 运行（它必须能调用原项目的安装器），因此**控制中心一旦被攻破，
  等价于获得被管理主机的 root**。缓解：默认只监听回环、强密码、审计、最小动作面。
- 注册令牌在有效期内可重复使用（为了在网络丢包时能重试）。
  每次使用都会吊销该主机旧的 Agent 凭据，因此同一时刻只有一个密钥有效。
- `--insecure` 仅用于实验；生产建议 `--pin`（指纹固定）或真实证书。
- pty 动作本质上是「按脚本敲键盘」，原项目菜单顺序变化会导致它失败。
  所以它们全部标为 `experimental` 并保留完整转录。

---

## 8. 隔离与升级边界

管理中心与原项目之间只有两种耦合：

1. **文件与 systemd**（读取）：路径、单元名、配置目录
2. **入口契约**（调用）：manifest 里登记的命令与参数

因此原项目新增协议时：

- 若沿用既有入口（如 `conf/<proto>.sh add`）→ 管理中心**不需要修改**，只是协议下拉多一项
- 若改了路径/参数/菜单顺序 → Adapter 失败并**明确报错**，不会静默沿用旧逻辑
- 需要新能力 → 在 manifest 增加一个 action，不改代码

`confidence` 字段让这种演化是可观测的：升级后跑一次 dry-run 与 `config.validate`
就能确认契约是否仍然成立。
