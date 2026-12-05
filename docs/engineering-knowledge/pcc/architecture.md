# PCC 架构档案

```text
项目：Proxy-Control-Center（PCC）
仓库：mi1314cat/Proxy-Control-Center
核验分支：pcc/2.0-implementation
核验 commit：4f40a2d（+ 本次知识库提交）
最后核验：2026-12-04
档案状态：已核验（PCC 侧为静态代码核验，未做运行时验证）
```

---

## 1. 一句话定位

PCC 是**统一管理面**：它不代理流量、不生成代理配置、不碰内核实现，只负责
「读内核真实状态、把运维意图翻译成对内核原生入口的调用、把结果呈现出来」。

## 2. 双角色、单机自治（2.0 的核心架构决定）

| 角色 | 部署机 | 管理对象 | 端口（真机） |
|---|---|---|---|
| `server` | RN | 本机的四个内核**服务端** + Share-Service | 18788（TLS） |
| `client` | CC | 本机的四个内核**客户端** + 本机出口 | 8788（HTTP） |

证据：

- `server/pcc/role.py:1-11` —— 角色在安装时写入 `PCC_ROLE`，运行期只读，
  **不允许同一台机器同时安装两种角色**。
- `server/pcc/selfhost.py:1-12` —— 「每个 PCC 实例只管理它自己所在这台机器」，
  只维护一条 `host_id='local'` 记录。
- `server/pcc/role.py:CAPABILITIES` —— 角色能力矩阵，UI 裁剪菜单、API 拒绝越权。

> ⚠️ 与旧文档的冲突：`docs/02-architecture.md` 仍描述「多主机纳管 + enroll 令牌 +
> 远端 SSH 执行器」。**代码现状是单机双角色**。SSH 执行器代码仍在
> （`server/pcc/transport.py`、`server/pcc/exec/ssh.py`、`POST /api/hosts` 可建
> `kind=remote`），但 2.0 的部署模型不使用它，属 1.x 遗留、2.0 未验证。
> 详见 `../issues/unverified.md` U-05。

## 3. 分层

```
浏览器
  │  HTTPS + Cookie 会话 + X-CSRF-Token
  ▼
server/pcc/web.py        路由（86 个 /api/*，手写 WSGI 风格路由，零第三方依赖）
  ├── api_*.py           17 个 API 模块，按域切分
  ├── hub.py             SSE 事件流（GET /api/events，游标补发）
  ├── ws.py + pty/       WebSocket + PTY（票据 120s 一次性）
  ▼
业务层
  ├── readers.py         只读探测四内核（不生成配置）
  ├── inventory.py       清点：本机直接调用 / SSH 通过 stdin 喂源码执行
  ├── scripts.py         目标机上解析原项目脚本真实路径（argv 数组，绝不拼 shell）
  ├── batch.py           四核一键部署编排器
  ├── subscriptions.py   四合一订阅签发（计数、ticket、通道分发）
  ├── sub_content.py     订阅内容源（读内核自己的产物，不生成）
  ├── client_sub.py      客户端消费订阅（拉取→校验→备份→原子替换→重启→回滚）
  ├── client_apply.py    四内核客户端配置应用引擎
  ├── kernelcli.py       内核统一 CLI 的消费端（只跑 kctl.sh，不认识内核内部）
  └── egress.py          PCC 自身出站（只影响 PCC 的 HTTPS 请求）
  ▼
执行层
  ├── exec/local.py      进程内 argv（start_new_session，超时 124）
  ├── exec/ssh.py        ssh -T -o BatchMode=yes（主机/程序白名单）
  └── pty/               forkpty + xterm.js（驱动原生交互菜单）
  ▼
数据层  SQLite WAL（db.py） + 文件（/var/lib/proxy-control-center）
```

## 4. Manifest 是唯一的能力来源

`manifests/projects/<id>.json`，由 `scripts/build_manifests.py` 生成（1011 行）。

- 5 个 manifest：`xray` / `mihomo` / `sing-box` / `hysteria2` / `share-service`
- 结构：`project.roles.<server|client>` + `project.capabilities` + `actions[]`
- 动作执行形态四种：`argv` / `script` / `builtin` / `pty`（`docs/02-architecture.md:129-137`）
- 服务端与执行器**各校验一次**同一份 manifest

> ⚠️ **重要认知**：manifest 里的 `protocols` 列表是**手写常量**，不是从内核代码推导的。
> 证据：`scripts/build_manifests.py:151-153`（xray）、`:519`（mihomo）、`:704`（sing-box）、
> `:837`（hysteria2）。因此 manifest 的协议声明会与内核实际实现漂移，
> 必须以 `../cores/*.md` 的实测矩阵为准。见 `../issues/verified.md` V-06。

## 5. 数据模型要点

| 表 | 要点 |
|---|---|
| `cores` | `UNIQUE(host_id, project_id, role)` 三元组表达「哪个内核、哪个角色、装没装」 |
| `nodes` | 只是**索引**，不存真实配置；`PATCH` 只能改显示名/备注；`source_config_ref` 指向原项目文件 |
| `tasks` / `task_logs` | 日志按 `seq` 递增，SSE 用游标重连不丢 |
| `subscription_tickets` | 四合一订阅的一次性 ticket（60s，绑定通道集合） |
| `subscriptions` | 订阅签发记录（token、额度、剩余次数） |

## 6. 安全模型（代码位置）

| 面 | 措施 | 位置 |
|---|---|---|
| 密码 | scrypt(n=2^14,r=8,p=1) + 16B 盐 | `security.py` |
| 会话 | 随机 32B，DB 只存哈希，改密即全失效 | `auth.py` |
| CSRF | 每会话 token，写方法强制校验 | `web.py` |
| 命令执行 | manifest 白名单 + 参数 schema + argv 数组 + 无 shell | `spec.py` / `runner.py` |
| 输出脱敏 | `redact()` 对 passw/secret/token/private/uuid/psk/auth 键 | `util.py` |
| 主密钥 | `/etc/proxy-control-center/server.secret` 0600，`O_EXCL` 原子创建 | `security.py` |

**已知边界（如实记录）**：执行器以 root 运行，PCC 被攻破 ≈ 被管机 root。
缓解是「默认监听回环 + 强口令 + 审计 + 最小动作面」，不是技术隔离。

## 7. 与内核的两种耦合（PCC 的边界纪律）

1. **文件与 systemd 的只读探测**：路径、单元名、配置目录
2. **入口契约的调用**：manifest 登记的 argv/script/builtin/pty

硬约束（多处代码 docstring 重复声明）：

- `sub_content.py:1-12` —— PCC 不生成任何代理配置，只读原生产物
- `batch.py:1-14` —— PCC 不重写内核的批量脚本
- `builtins.py:1-6` —— 可以读、可以调用原生入口，**绝不自己生成/修改/修复配置**
- `kernelcli.py:1-16` —— 不认识任何内核内部结构，只跑 `kctl.sh` 并校验 JSON

## 8. 技术栈

Python 3.10+ 纯标准库（零 pip 依赖）／React 18 + TS + Tailwind + Vite／SQLite WAL。
后端 61 个 `.py`（`server/pcc/*.py` 47 + `clients/` 6 + `exec/` 4 + `pty/` 3 + `main.py` 1），
前端 15 个页面。

## 9. 运行形态（真机事实，2026-12-04）

| 项 | RN (server) | CC (client) |
|---|---|---|
| 单元 | `pcc-server.service` | `pcc-client.service` |
| 安装目录 | `/opt/proxy-control-center` | `/opt/proxy-control-center-client` |
| 数据目录 | `/var/lib/proxy-control-center` | `/var/lib/pcc-client` |
| 配置 | `/etc/proxy-control-center/server.env` | `/etc/proxy-control-center-client/client.env` |
| 端口 | 18788 TLS（自签） | 8788 HTTP |
| 监听 | `0.0.0.0` | `0.0.0.0` |

部署代码与仓库 `4f40a2d` **逐字节一致**（运行时文件 sha256 全等，仅裁剪了 e2e 测试脚本）。
