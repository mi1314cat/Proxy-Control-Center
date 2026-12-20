# Proxy Control Center

**一个管理入口，四个独立内核，一个独立分享服务 —— 全部通过适配器调用原项目已有功能。**

Proxy Control Center 是个人代理基础设施的统一控制中心：服务端 + Web UI + 执行器。
它**不是**第五个代理内核，也**不是**四套旧项目的代码分叉。协议生成、配置校验、服务管理
仍然由原项目完成，本项目管理中心只负责统一控制、展示、操作、监控与审计。

```
Web UI  →  Adapter  →  执行器（本机 argv / SSH / PTY）  →  原项目脚本 / 原项目服务  →  结果回传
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

菜单**按本机状态动态生成**：第一次进来选 **1（安装服务端）**；已经装过的话，
第一项直接是 **1（进入我的面板）**，更新/卸载/端口/账户都在后面，全部数字选择。
被管理的其它服务器**什么都不用装**：在 Web UI 里加主机、执行方式选 SSH 即可
（目标机只需要能免密登录）。内网客户端机要装客户端 Web，选 **2（安装客户端）**。

- **不再问角色**：安装/更新/卸载/端口/账户/诊断都用同一套「已安装角色」推断 ——
  systemd 单元 / `BUILD_INFO` 的 `role=` / `server.env`|`client.env` 的 `PCC_ROLE=`，
  多来源冲突才用数字选一次（1=服务端 2=客户端）。`--role` 仍可用，但不必填。
- **「进入我的面板」给你现在真能打开的地址**：仅回环给 `http://127.0.0.1:8788` +
  `ssh -N -L 8788:127.0.0.1:8788 root@<服务器>` 一行隧道命令；局域网给内网 IP 直连；
  公网给公网地址 + TLS/反代提醒。

安装完成后：

- Web 入口：按**实际选择的访问方式**显示 —— 仅本机 `http://127.0.0.1:8788`、
  局域网 `http://192.168.x.x:8788`、公网 `http://0.0.0.0:8788`（后者会打红色警告）
- 命令行入口：`proxyctl` / `pcc` / `pcc-pull`
- 服务端单元：`pcc-server.service`
- 被管理机器上：**没有任何常驻组件**

> 安装器**不会静默**把你锁在回环，也不会默认暴露出去：交互式安装会明确问
> 「仅本机 / 局域网 / 公网」，选公网会先给红色危险提示、再要求输入 `PUBLIC` 二次确认。
> 非交互安装默认只监听 `127.0.0.1`（最安全）；要远程访问请用 Nginx 反代或 SSH 隧道，
> 详见 [docs/03-operations.md](docs/03-operations.md) 1.4「访问控制」。
> **不要把管理 API 直接暴露到公网。**

### 非交互安装

```bash
# 只装服务端（非交互默认仅监听回环，最安全）
bash install.sh --mode server --yes --port 8788 \
  --admin-user admin --admin-pass '你的强密码'

# 绑定某块内网网卡（显式地址，不需要额外开关）
PCC_BIND=10.0.0.10 bash install.sh --mode server --yes

# 公网监听：对外地址（0.0.0.0 / :: / 公网 IP）必须显式 --allow-public，
# 否则安装器在写任何文件之前就拒绝
PCC_BIND=0.0.0.0 bash install.sh --mode server --yes --allow-public

# 客户端角色
bash install.sh --mode client --yes

# 运维（角色自动检测；--role 只在需要显式覆盖时给）
bash install.sh --mode update
bash install.sh --mode status
bash install.sh --mode diag
bash install.sh --mode uninstall                           # 保留数据库
bash install.sh --mode uninstall --purge                   # 连数据库一起删

# 显式覆盖（脚本/自动化；与菜单里的「角色设置」等价）
bash install.sh --mode update --role server
proxyctl --role client admin status
```

---

## 命令行（`pcc`）

`pcc` 是不依赖 Web UI 的终端入口（与 Web 共用同一套服务层实现）。`--json` 时 stdout 只输出一行 JSON；破坏性操作需要 `--yes` / `--confirm`。

```bash
# 只读状态/验收
pcc status
pcc verify --scope pcc

# 内核（all = xray/mihomo/sing-box/hysteria2）
pcc kernel status
pcc kernel install --kernel all
pcc kernel update --kernel xray --check

# 节点（字段表来自内核 kctl schema）
pcc node schema --kernel xray
pcc node create --kernel xray --proto vless --param port=443
pcc node create --kernel xray --proto vless --param port=443 --cdn argo --host <your-domain> --tunnel default
pcc node delete --kernel xray --name <node-name> --yes

# 订阅 / 分享（默认不打印完整 token/链接）
pcc subscribe create --label demo --channels xray,mihomo --ttl-days 30 --max-syncs 20
pcc share create --kernel xray --node <node-name> --show-link
```

> `--cdn argo` 复用已有 Argo 隧道（需 `--host`，可选 `--tunnel`）；`--create-tunnel` 本版本会明确拒绝。敏感链接/凭据默认不回显，需显式 `--show-link` / `--show-client`。

## 执行架构（不再有常驻 Agent）

| 被管机器 | 执行方式 | 目标机需要什么 |
|---|---|---|
| 控制中心所在机器 | PCC 本机执行器（argv 直接执行，不经过 shell） | 无 |
| 其它服务器 | SSH 远程执行器（Key 认证 + 强制 BatchMode + 程序白名单） | 一条可用的 SSH 公钥 |
| 内网客户端机 | 一次性密钥拉配置（`pcc-pull`，无常驻进程） | 无 |

早期设计里的「每台机器装一个常驻 Agent」已整体取消：动作、参数校验、日志与审计
都在控制中心完成，SSH 只负责把 argv 送到目标机。详见
[docs/08-execution-architecture.md](docs/08-execution-architecture.md)。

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
| 服务启停 | `kctl service start\|stop\|restart`（HY2 是 `kctl server node …`）；kctl 缺失/旧版时由 PCC 执行器直调 `systemctl …` 原项目自己的单元。**按钮内联执行 + spinner + toast，不开终端**（见 [docs/17-service-ops-direct.md](docs/17-service-ops-direct.md)） |

### 2. Manifest 驱动的有限命令面

`manifests/projects/*.json` 是唯一描述「怎么调用原项目」的地方。
执行侧（本机 / SSH / 网页终端）只执行清单里登记的动作，参数按清单 schema 校验，
命令以 **argv 数组**执行，从不拼接 shell 字符串。清单里没有的动作一律拒绝。

每个动作都带 `confidence`：`verified` / `experimental` / `unverified`。
原项目只能靠交互式菜单完成的操作会被标成 `experimental`，UI 上同样标出，
并且永远需要人工确认。

### 3. 客户端用一次性密钥主动拉取

面板上生成一条密钥 → 客户端执行 `pcc-pull --key <key>`（或 `proxyctl pull <key>`）
→ 一次拉走四个内核的客户端配置。密钥严格一次性，用完即作废；服务端只留一条拉取日志。
详见 [docs/07-config-pull.md](docs/07-config-pull.md)。

```bash
pcc-pull --key <key>                    # 四个内核一起拉
pcc-pull --key <key> --kernels xray     # 只拉 Xray
pcc-pull --key <key> --apply            # 另外放进各原项目的 out/ 目录
pcc-pull --key <key> --pin <指纹>       # 自签证书时固定指纹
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
- SSH 执行器：只用 Key 认证 + `BatchMode=yes`（绝不交互索取密码），带目标主机与程序白名单
- 每次执行都写审计（谁、哪台机、什么动作、参数脱敏、退出码）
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
│       ├── spec.py runner.py readers.py proc.py builtins.py inventory.py
│       ├── transport.py exec/（base/local/ssh）pty/（session/manager）clients/（四内核适配器）
│       └── api_auth.py api_hosts.py api_tasks.py api_system.py api_pull.py api_clients.py api_pty.py
├── client/pcc-pull.py     # 一次性拉取客户端（单文件，无常驻进程）
├── manifests/projects/     # 能力清单：调用什么、参数是什么、置信度多少
├── web/                    # React + TypeScript + Tailwind 前端
│   ├── src/                # 源码
│   └── dist/               # 已构建产物（安装时直接使用，无需 node）
├── scripts/                # manifest 生成器、端到端测试脚本、vendor/kctl 同步
├── vendor/kctl/            # 四内核 kctl.sh 的**发布产物**（原样复制，安装时下发到内核安装根）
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
| [docs/13-hy2-doctor.md](docs/13-hy2-doctor.md) | HY2 一键体检：「体检」按钮 / 14 项 / unknown≠正常 / 修复二次确认 |
| [docs/28-terminal-password-recovery.md](docs/28-terminal-password-recovery.md) | 终端能看管理员密码、Web 为什么不能（威胁模型与关闭方式） |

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
