# Proxy Control Center

**一个管理入口，四个独立内核，一个独立分享服务 —— 全部通过适配器调用原项目已有功能。**

Proxy Control Center 是个人代理基础设施的统一控制中心：服务端 + Agent + Web UI。
它**不是**第五个代理内核，也**不是**四套旧项目的代码分叉。协议生成、配置校验、服务管理
仍然由原项目完成，本项目管理中心只负责统一控制、展示、操作、监控与审计。

```
Web UI  →  Adapter  →  原项目脚本 / 原项目服务  →  结果回传
```

---

## 它管理什么

**四个代理内核**：

| 内核 | 仓库 | 服务端管理 |
|---|---|---|
| Xray | `mi1314cat/xray--core` | ✅ |
| Mihomo | `mi1314cat/mihomo--core` | ✅ |
| Sing-box | `mi1314cat/sing-box-core` | ✅ |
| Hysteria2 | `mi1314cat/hysteria2-core` | ✅ |

**一个独立服务**（不是内核）：

| 服务 | 仓库 |
|---|---|
| 分享服务 | `mi1314cat/Share-Service` |

服务端面板只管这四个内核的服务端 + 分享服务；**客户端不进面板**，
客户端通过一次性密钥把配置拉走（见下文「配置拉取」）。

---

## 快速开始

在准备做控制中心的机器上：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
```

菜单里选 **1（安装服务端）** 或 **3（服务端 + 本机 Agent）**。
在需要被管理的其它机器上运行同一个脚本，选 **2（安装客户端 Agent）**，
填入控制中心地址与注册令牌。

安装完成后：

- Web 入口：默认 `https://<host>:8788`（首次安装自动生成自签证书）
- 命令行入口：`proxyctl`
- 服务端单元：`pcc-server.service`
- Agent 单元：`pcc-agent.service`

> 默认监听 `127.0.0.1`。要远程访问，请用 SSH 隧道或反向代理，**不要把管理 API 直接暴露到公网**。
> 安装器在 `--bind 0.0.0.0` 时会提示这一点。

### 非交互安装

```bash
# 只装服务端
bash install.sh --mode server --bind 127.0.0.1 --port 8788 \
  --admin-user admin --admin-pass '你的强密码'

# 只装 Agent（令牌在 Web UI「主机管理 → 令牌」或 proxyctl t 生成）
bash install.sh --mode agent --server https://cc.example:8788 \
  --token <TOKEN> --host-id <HOST_ID> --pin <服务端证书 SHA256>

# 单机部署（服务端 + 本机 Agent）
bash install.sh --mode both

# 运维
bash install.sh --mode update-server
bash install.sh --mode status
bash install.sh --mode diag
bash install.sh --mode uninstall-server      # 保留数据库
bash install.sh --mode uninstall-server --purge   # 连数据库一起删
```

---

## 三种部署模式

| 模式 | 装什么 | 适用 |
|---|---|---|
| **A** | 仅服务端（Web/API/DB）+ 本机受限执行 Agent | 有独立管理机 |
| **B** | 仅 Agent | 已有控制中心，纳管更多机器 |
| **C** | 服务端 + Agent（同机，逻辑仍独立） | 只有一台 VPS |

Agent 永远只发起**出站**连接（HTTPS 长轮询），被管理机器不需要开放任何管理端口。
以后把 Agent 拆到别的机器不需要改架构。

---

## 关键设计

### 1. 不重新实现协议

所有能力都映射到原项目**已经存在**的入口。例子：

| 操作 | 实际调用 |
|---|---|
| Sing-box 校验配置 | `bash <root>/sing-box.sh check`（原项目自己的检查器） |
| Sing-box 建节点 | `SB_BATCH=1 SB_SERVER_ADDR=… bash src/conf/<proto>.sh add` |
| Sing-box 全协议 | `printf '2\n' \| SB_NONINTERACTIVE=1 bash conf/batch.sh` |
| Mihomo 校验 | `<root>/mihomo -t -d <root>/conf` |
| Mihomo 全协议 | `bash src/conf/all.sh --quick` |
| Xray 校验 | `<root>/xrayls run -test -confdir <root>/conf` |
| Xray 全协议 | `X_BATCH=1 bash conf/batch.sh --auto` |
| 分享操作 | 现有 Share-Service 的 `/api/v1/shares`（provider 命名空间） |
| 服务启停 | `systemctl …` 原项目自己的单元 |

### 2. Manifest 驱动的有限命令面

`manifests/projects/*.json` 是唯一描述「怎么调用原项目」的地方。
Agent 只执行清单里登记的动作，参数按清单 schema 校验，命令以 **argv 数组**执行，
从不拼接 shell 字符串。清单里没有的动作，Agent 一律拒绝。

每个动作都带 `confidence`：`verified` / `experimental` / `unverified`。
原项目只能靠交互式菜单完成的操作会被标成 `experimental`，UI 上同样标出，
并且永远需要人工确认。

### 3. 客户端用一次性密钥主动拉取

面板上生成一条密钥 → 客户端执行 `proxyctl pull <key>` → 一次拉走四个内核的客户端配置。
密钥严格一次性，用完即作废；服务端只留一条拉取日志。详见
[docs/07-config-pull.md](docs/07-config-pull.md)。

```bash
proxyctl pull <key>                    # 四个内核一起拉
proxyctl pull <key> --kernels xray     # 只拉 Xray
proxyctl pull <key> --apply            # 顺带调用原项目导入命令（Xray 已支持）
```

客户端机上的局域网分发（`xbd-share` / `sb-client-sub` / `config-share`）
保持原样，由原项目在应用配置后自行刷新，本工具不接管。

### 4. 管理中心不持有第二份真实配置

节点在管理中心只是**索引**（host / project / role / protocol / 端口 / 源配置引用）。
真实配置永远在原项目手里。删除节点必须调用原项目的删除入口；调用不了就明确报错，
不会去改配置文件假装删除成功。

### 5. 分享服务保持独立、向后兼容

Share-Service 原样运行（`proxy-share-service.service`，数据仍在
`/var/lib/proxy-share-service/shares/<provider>/`）。管理中心只读索引 + 通过它自己的
API 做启停/撤销，**不重建数据库、不改 token、不动订阅地址**。
`provider` 参数天然隔离不同内核的分享。

---

## 安全模型

- 密码：scrypt 加盐（`hashlib.scrypt`），会话只存 token 哈希
- 会话：HttpOnly + SameSite=Lax Cookie，写操作需要 `X-CSRF-Token`
- 登录失败锁定、审计日志、敏感字段脱敏
- Agent：32 字节共享密钥 + HMAC-SHA256 请求签名（时间戳 + nonce 防重放）
- Agent 密钥在服务端用主密钥派生的密钥流包装后存库，不落明文
- TLS：支持系统 CA 校验、自签 + 指纹固定（`--pin`）、或不校验（仅实验）
- 无第三方 Python 依赖 —— 只用标准库，安装面最小

---

## 目录结构

```
proxy-control-center/
├── install.sh              # 唯一安装脚本（菜单 + 非交互）
├── proxyctl                # 命令行管理入口
├── server/                 # 控制中心服务端（纯标准库 Python）
│   ├── main.py
│   └── pcc/
│       ├── config.py web.py security.py db.py auth.py hub.py actions.py
│       └── api_auth.py api_hosts.py api_agent.py api_tasks.py api_system.py api_pull.py
├── agent/                  # 被管理主机上的 Agent（纯标准库 Python）
│   ├── main.py
│   └── pcc_agent/
│       ├── config.py signing.py executor.py builtins.py readers.py proc.py
├── manifests/projects/     # 能力清单：调用什么、参数是什么、置信度多少
├── web/                    # React + TypeScript + Tailwind 前端
│   ├── src/                # 源码
│   └── dist/               # 已构建产物（安装时直接使用，无需 node）
├── scripts/                # manifest 生成器、端到端测试脚本
├── tests/                  # 单元测试
└── docs/                   # 审计报告、架构、运维、验收
```

## 文档

| 文档 | 内容 |
|---|---|
| [docs/01-audit-summary.md](docs/01-audit-summary.md) | 五个原项目的实际入口 / 路径 / 服务 / 能力审计结论 |
| [docs/audit/](docs/audit/) | 逐仓库审计全文（含 file:line 证据） |
| [docs/02-architecture.md](docs/02-architecture.md) | 架构、Adapter 契约、Manifest schema、数据库、安全模型 |
| [docs/03-operations.md](docs/03-operations.md) | 安装 / 更新 / 卸载 / 备份 / 恢复 / 生命周期 |
| [docs/04-testing.md](docs/04-testing.md) | 实际执行的验收测试与结果 |
| [docs/05-known-issues.md](docs/05-known-issues.md) | 上游缺陷与兼容策略（不修改原仓库） |
| [docs/06-test-deployment.md](docs/06-test-deployment.md) | 当前测试部署清单与一键清理 |
| [docs/07-config-pull.md](docs/07-config-pull.md) | 一次性密钥拉取模型（一个链接四个内核） |

## 开发

```bash
# 后端（无第三方依赖）
python3 server/main.py diag
python3 server/main.py serve --bind 127.0.0.1 --port 8788

# 前端
cd web && pnpm install && pnpm dev     # 开发服务器 :5173，代理 /api
cd web && pnpm build                   # 产出 web/dist

# 单元测试
python3 -m unittest discover -s tests -v

# 重新生成能力清单（改了原项目入口后）
python3 scripts/build_manifests.py
```

## 许可

个人自用项目。原项目各自的许可与实现归各自仓库所有；本项目不包含它们的代码。
