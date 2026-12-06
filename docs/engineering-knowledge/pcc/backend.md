# PCC 后端档案

```text
项目：Proxy-Control-Center
核验 commit：3e8b5f7（分支 pcc/2.1-optimization；阶段二前三批已完成）
最后核验：2026-12-04
档案状态：已核验（静态代码；未做运行时验证）
```

后端 = `server/`，Python 3.10+ **纯标准库**。共 64 个 `.py`（`server/pcc/` 50 + 子包）/ ~16.5k 行。

## 1. 模块清单（`server/pcc/`，47 个）

### 1.1 HTTP 与传输

| 模块 | 行 | 职责 |
|---|---|---|
| `web.py` | 627 | 手写 HTTP 框架：路由、JSON、SSE、静态文件、CSRF |
| `ws.py` | 307 | 服务端 RFC6455 WebSocket（标准库实现） |
| `hub.py` | 171 | 任务派发 + 浏览器事件总线 |
| `auth.py` | 200 | 浏览器会话认证（**已取消 Agent 签名认证**） |
| `security.py` | 177 | 口令/会话/签名原语（scrypt、HMAC 密钥流） |
| `context.py` | 43 | 传给每个 API 模块的共享上下文 |

### 1.2 API 模块（18 个，共 90 条路由）

| 模块 | 行 | 路由前缀 |
|---|---|---|
| `api_auth.py` | 150 | `/api/health`、`/api/bootstrap`、`/api/setup`、`/api/auth/*`、`/api/me*` |
| `api_system.py` | 446 | `/api/projects`、`/api/dashboard`、`/api/cores`、`/api/nodes`、`/api/shares`、`/api/backups`、`/api/system` |
| `api_tasks.py` | 210 | `POST /api/actions`、任务查询、`/api/events`(SSE) |
| `api_hosts.py` | 184 | `/api/hosts*`、`/api/hosts/{id}/metrics`、`/certs`、`/check` |
| `api_pty.py` | 391 | `/api/pty/sessions*`（网页终端） |
| `api_clients.py` | 320 | `/api/hosts/{id}/clients*`、`/lan` |
| `api_client.py` | 460 | `/api/client/subscription*`（Client 角色订阅消费）、`/api/client/egress*`（含 `off` 救命、`test-all`、`doctor`）、`/api/client/lan*`；`GET /api/client/subscriptions` 另带 `kernel_sources`（内核侧来源实况） |
| `api_deploy.py` | 153 | `/api/deploy/{status,plan,run,verify}`（Server 角色一键部署） |
| `api_sub.py` | 91 | `GET /sub/{token}`、`GET /sub/{token}/{kernel}`（public） |
| `api_sub_admin.py` | 238 | `/api/subscriptions*`（签发/撤销/日志） |
| `api_share_live.py` | 106 | `/api/shares/live*`（**直连 Share-Service**，不走本地镜像） |
| `api_panels.py` | 269 | `/api/panels`（原生 Web 面板探测） |
| `api_prefs.py` | 108 | `/api/site`、`/api/me/profile`、`/api/me/avatar` |
| `api_pull.py` | 214 | `/api/pull-keys*`、`/api/pull/{key}`（一次性拉取，1.x 遗留路径） |
| `api_configs.py` | 78 | **2.1 新增**：配置原文只读查看（`/api/hosts/{id}/configs`、`/config`）+ 备份归档列表（`/backups`） |
| `api_clients/`(`clients/`) | 2444 | 四客户端抽象：`base.py` / `xray.py` / `others.py` / `probe.py` / `redact.py` |

### 1.3 内核探测与调用（PCC 的"手"）

| 模块 | 行 | 职责 |
|---|---|---|
| `readers.py` | 1054 | **只读**探测四内核 + Share-Service；探测不到就留 `None` + `last_error`，绝不造假 |
| `inventory.py` | 251 | 清点：本机直接 import `detect_all()`；SSH 把 readers 源码经 stdin 喂远端 `python3 -`，**零安装** |
| `scripts.py` | 1074 | 解析目标机上原项目脚本的真实路径；探测以 base64 单行 `python3 -c` 发到目标机执行 |
| `kernelcli.py` | 221 | 内核统一 CLI 消费端：只做 `kctl.sh <args> --json` + JSON/schema/退出码校验 |
| `transport.py` | 163 | hosts 行 → Executor（local/ssh） |
| `remote.py` | 173 | 远端执行 builtin |
| `runner.py` | 375 | 服务端任务执行器 |
| `spec.py` | 195 | manifest 动作规格 + 参数校验（服务端版） |
| `actions.py` | 295 | manifest 装载与动作目录 |

### 1.4 业务能力

| 模块 | 行 | 职责 |
|---|---|---|
| `batch.py` | 588 | 四核一键全协议部署编排（探测入口 → 规划端口/证书 → 顺序调用原生脚本 → 逐个校验） |
| `buildins.py`→`builtins.py` | 1018 | 组合操作（读状态、调原生入口；**不生成配置**） |
| `subscriptions.py` | 540 | 四合一订阅：额度计数、ticket、通道分发 |
| `sub_content.py` | 386 | 订阅内容源：读内核产物，标注 `format`，找不到就 `available=false + reason` |
| `client_sub.py` | 1429 | 客户端消费：拉取 → 格式校验 → 原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚；导入三通道 kctl / 片段 / native-cli |
| `client_apply.py` | 499 | 四内核客户端配置应用引擎（导入/校验/原子替换/回滚） |
| `egress.py` | 640 | 出口候选发现 + PCC 自身出站（进程内 ProxyHandler）+ `set_choice` 护栏（先真连验证，整机作用域要 consent） |
| `system_egress.py` | 900 | **整机代理**：真连探测（dns/tcp/proxy/tls/http 五阶段）+ 写后自检 + 快照回滚 + 写入白名单（只许 environment.d/profile.d）+ `clear()` 救命通道 |
| `lan.py` | 520 | 各内核**局域网接入**入口只读视图（HY2/mihomo/sing-box/xray）+ `open_to_lan`（只调内核 `client.lan`，缺能力如实说） |
| `certs.py` | 501 | 证书只读扫描（SAN、指纹比对、自签/可信/Reality 判定），不写证书 |
| `ports.py` | 301 | 统一端口规划（每内核连续块，块间 GAP=8，TCP/UDP 分开核查） |
| `configs.py` | 210 | **2.1 新增**：只读配置查看引擎（白名单 + realpath 越界防护 + 默认脱敏 + 执行器读取） |
| `activity.py` | 105 | **2.1 新增**：首页最近活动聚合（tasks + audit 时间线） |
| `kernel_sources.py` | 285 | **2.1 新增**：sing-box 内核侧订阅来源**只读**聚合（`subscriptions.json` + `nodes/` + `90-pcc-*.json`），角色非 client / 目录缺失 / 台账损坏一律 `available=false + reason` |
| `prefs.py` / `role.py` / `selfhost.py` / `version.py` | 90/98/121/22 | 偏好、角色与能力矩阵、本机身份、版本 |
| `config.py` / `db.py` / `util.py` / `proc.py` | 158/513/217/97 | 配置、SQLite、工具、子进程流式读取 |

## 2. 执行模型

三种执行器，全部只走 **argv 数组**，从不拼 shell：

| 执行器 | 用途 | 关键约束 | 位置 |
|---|---|---|---|
| Local | 本机命令 | 不经过 shell；`start_new_session`；超时 124 | `exec/local.py` |
| SSH | 远端命令 | `ssh -T -o BatchMode=yes`；主机白名单 + 程序白名单；`shlex.join` 保 argv 边界 | `exec/ssh.py` |
| PTY | 驱动原生交互菜单 | `ssh -tt` / forkpty；`stty size` 生效；`^C` 送 SIGINT | `pty/session.py`、`pty/manager.py` |

任务状态机：`queued → dispatched → running → succeeded | failed | cancelled | timeout`。
服务端 reaper 兜底超时；日志逐行入库并推 SSE。

## 3. 与内核代码的边界（三条硬规则，写在代码注释里）

1. `sub_content.py` —— **PCC 不生成任何代理配置，只读原生产物**；找不到就如实报不可用
2. `batch.py` —— **PCC 不重写内核的批量脚本**，只编排与校验
3. `kernelcli.py` + `client_sub.cli_import_supported()` —— **内核必须显式声明
   `client.import.isolated=true`** 才允许把导入交给 kctl.sh，否则回退 PCC 自己的片段路径
4. `client_sub._apply_via_native_cli()` —— kctl 不可用时的第三优先路径：只有
   **显式客户端根 + 真实客户端布局 + client 角色**三者同时成立才直调内核自带的
   非交互入口（mihomo `client.sh sub` / xray `xbd node sub`），且成功后必须在内核
   自己的 provider / `subs.json` 台账里复核到本次结果；服务端布局（V-30）一律拒绝

## 4. 已知的遗留与命名滞后

| 项 | 说明 |
|---|---|
| `agent/` 目录已从本分支删除 | `main` 分支仍有；本分支无 `agent/` |
| `egress.py` 的 docstring 仍写 "Agent Egress" | 命名滞后于「取消 Agent」的决定 |
| `api_pull.py` / `pull-keys` | 1.x 的一次性拉取路径，2.0 主线改走四合一订阅；代码仍在 |
| `api_hosts.py` 仍可建 `kind=remote` 主机 | 与 `selfhost.py` 的「不再纳管远端」表述冲突，见 `../issues/unverified.md` U-05 |
| `server/pcc/proc.py` 与 `main` 分支的 `agent/pcc_agent/proc.py` 同源 | 两条血脉的历史痕迹 |

## 5. 测试

`python3 -m unittest discover -s tests` → **524 项 / 27s 全绿**（2026-12-05 实测）。
26 个测试文件，覆盖 batch/certs/client_apply/client_sub/clients/exec/kernelcli/manifests/
ports/pty/readers/remote/scripts/security/sub_content/subscriptions/ws 等。
