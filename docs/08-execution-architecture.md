# 执行架构（Phase 2）：本机执行器 + SSH 执行器，取消常驻 Agent

## 1. 决策

被管理机器上**不再安装任何常驻 PCC 服务**。

```
Proxy Control Center
├── Web UI (React)
├── Backend (Python 标准库)
│   ├── Exec 抽象层 ──┬── LocalExecutor（本机直接跑）
│   │                 └── SSHExecutor（密钥认证，远端零安装）
│   ├── PTY Session Manager（Phase 3，网页终端）
│   └── Adapters: xray / mihomo / sing-box / hysteria2 / share-service
└── SQLite（任务、节点索引、审计、拉取密钥）
```

对比旧架构：

| | 旧（本次取消） | 新 |
|---|---|---|
| 被管机器安装 | 常驻 `pcc-agent.service` + 密钥 + enroll | **什么都不装** |
| 通信方向 | Agent 出站长轮询 | 服务端主动 SSH（按需） |
| 身份 | 每机 32 字节密钥 + HMAC + nonce | 主机白名单 + SSH Key |
| 复杂度 | 两套部署系统 + 密钥轮换 | 一套 |

## 2. 已有 Agent 代码的三分类（审计后清理，不粗暴删除）

| 类别 | 具体内容 | 处置 |
|---|---|---|
| **可转为本机执行** | `agent/pcc_agent/readers.py` 全部 `probe_*`、`scan_certs`、`system_info`、`metrics`；`builtins.py` 的 `service.control` / `config.validate` / `config.backup` / `logs` / `share.*` / `bundle.build` | **搬到服务端** `server/pcc/probes/`，通过 Executor 执行 |
| **执行能力（保留）** | `executor.py` 的 argv/script/builtin/pty 四种形态、manifest 校验、参数插值 | 保留为「动作层」，后端换成 Exec / PTY Session |
| **纯 Agent 特有（删除）** | enroll 端点与令牌、HMAC 签名握手、nonce 防重放、密钥包装（`wrap_secret`）、长轮询 `poll`、`agents` 表、`api_agent.py` 的 inventory/poll/task 端点 | Phase 2 末删除，保留数据库迁移说明 |

> 注意：`api_pull.py` 的一次性拉取密钥**不属于** Agent 架构，它服务的是「客户端拉配置」，需要保留。

## 3. 执行器接口（已实现并测试）

`server/pcc/exec/`：

```python
Executor.run(argv, env=, cwd=, timeout=, stdin_data=) -> ExecResult
Executor.probe() -> dict          # 可用性自检
```

- `LocalExecutor`：`subprocess` + `start_new_session`，argv 直传，**从不经过 shell**
- `SSHExecutor`：`ssh -T -o BatchMode=yes -o ConnectTimeout=… -p PORT user@host <remote>`
- `HostRegistry`：主机白名单；`executor_for(name)` 决定用哪个后端；未登记主机直接拒绝
- `DEFAULT_PROGRAM_ALLOW`：远端可执行程序白名单（bash/systemctl/journalctl/xray/mihomo/sing-box/hysteria/…），不在名单一律拒绝

### 3.1 一个必须记录的坑：ssh 会丢失 argv 边界

本地 `argv` 传给 `ssh` 后，sshd 会把远端命令**用空格拼成一串**交给登录 shell。
所以 `ssh host bash -c 'echo a; echo b'` 会被拆坏（实测：`host=` 那行丢失、
`ls | wc -l` 返回 118 而不是 12）。

**解决**：远端命令整体 `shlex.join(remote)` 成一条经过正确转义的字符串。
这既是唯一安全做法，也保留了「不拼接用户输入」的保证 —— 因为 `shlex.quote`
把任何元字符都转义掉了。

实测（真实主机 rn）：

```
probe: available=True (2.25s)
exec : host=server-example | x86_64
systemctl is-active sing-box → active
xray conf count → 12                      ← 修复前是 118
注入串 "a; rm -rf /tmp/never" → 原样输出，未执行
curl → program not in SSH allowlist
```

## 4. 安全模型

| 面 | 措施 |
|---|---|
| 主机 | `HostRegistry` 白名单，未登记主机不可达（`host not in allowlist`） |
| 程序 | `DEFAULT_PROGRAM_ALLOW` 白名单，按 basename 校验 |
| 命令构造 | argv 数组；远端 `shlex.join`；**不做字符串拼接** |
| SSH | `BatchMode=yes`（绝不交互要密码）、`ConnectTimeout`、`-T` 不分配 tty（PTY 走独立路径） |
| 审计 | 每次执行记录 host / action / argv / exit code / 时长 |
| 危险操作 | manifest 风险分级 + `confirm` 字段 + 影响预览（沿用现有机制） |

## 5. 已验证 / 未验证

| 项 | 状态 |
|---|---|
| LocalExecutor 基础执行、退出码、超时、env、stdin | ✅ 已验证（单测） |
| argv 元字符不被 shell 解释 | ✅ 已验证 |
| SSHExecutor 连真实主机、多命令、systemctl、文件枚举 | ✅ 已实测 |
| ssh 远端 argv 边界丢失问题 | ✅ 已发现并修复 |
| 主机/程序白名单拒绝 | ✅ 已验证 |
| SSH Key 之外的认证方式 | ❌ 未支持（按要求只用 Key） |
| SSH 交互 TTY（PTY over SSH） | ⏳ Phase 3 |
| Agent 代码实际删除 | ✅ 已完成（agent/ 整包、api_agent、agents/enroll_tokens 表、签名接口） |
| 把 readers/builtins 迁到服务端本机执行 | ✅ 已完成（server/pcc/{readers,proc,builtins,spec}.py） |
| 无 Agent 时真实任务执行 | ✅ 已验证（rn 上 config.validate → Configuration OK，exit 0） |
| dry_run 只预览不执行 | ✅ 已验证（node.create dry-run 只打印 argv/env，节点数不变） |

## 6. 单测

`tests/test_exec.py`（20 个用例）：argv 校验、控制字符拒绝、shell 元字符不解释、
退出码透传、超时、env、stdin、白名单、Registry、ssh 参数形状。

全量：**129 个测试通过**（含 host_reachable 的 Row/dict 回归）。

---

## 7. 取消 Agent 的最终落地（实施记录）

原先设计里「每台被管理机器装一个常驻 Agent」已整体移除。落地后的执行面只有四条路径：

| 路径 | 代码 | 说明 |
|---|---|---|
| 本机非交互 | `pcc.runner` + `pcc.proc` + `pcc.builtins` | argv 直执行（`start_new_session`，超时 124），builtin 在进程内实现 |
| 远程非交互 | `pcc.exec.ssh.SSHExecutor` | `ssh -T`，`shlex.join` 保证远端 argv 边界，BatchMode |
| 交互菜单 | `pcc.pty.*` + `pcc/ws.py` | 本机 `forkpty`；SSH 主机用本地 `ssh -tt` 包一层，浏览器 xterm.js 直连 |
| 一键拉取 | `client/pcc-pull.py` | 零依赖单文件，一次性密钥，TLS 指纹固定 |

同一个动作规格（`pcc/spec.py`）被三处共用：`runner`（任务）、`pty/manager`（交互菜单）、
`api_tasks`（下发前的参数校验）。因此不存在「网页能跑、任务不能跑」的两套语义。

删除清单（可核对 `git log 1c45eee`）：

- `agent/`（main.py、pcc_agent/{config,signing,executor,readers,builtins,proc}.py）
- `server/pcc/api_agent.py`；`hub.next_task_for/agent_started/agent_online`；`security.agent_sign*`
- `auth.enroll_agent/authenticate_agent/revoke_agent/rotate_agent/issue_enroll_token`
- `agents`、`enroll_tokens` 两张表（升级时 `DROP TABLE IF EXISTS` 自动清理）
- `POST /api/hosts/{id}/enroll-token`、`…/agents/*` 接口；前端「令牌 / 轮换密钥」弹窗与 Agent 标签页

`online` 的语义随之改变：不再看 Agent 心跳，而是执行器可达性
（本机恒可达；SSH 主机看最近 5 分钟内的成功扫描）。`util.host_reachable` 返回
`(可达, 原因)`，UI 直接展示原因。
