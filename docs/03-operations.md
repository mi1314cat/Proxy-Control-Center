# 运维手册

## 1. 安装

### 1.1 交互式（推荐）

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
```

菜单**按本机当前状态动态生成**（状态先行 + 全数字选择）：

没装过 PCC（第一次进来）：

```
 本机状态：未安装 PCC
   [1] 安装服务端（Server）—— 管理端
   [2] 安装客户端（Client）—— 被管理端
   [3] 系统诊断
   [4] 系统状态

   [0] 退出
```

已经装了（再进来就是运维，第一项直接是面板）：

```
 本机状态：服务端（Server）· v0.2.0 · http://127.0.0.1:8788 · 运行中 · 内核 0 个
   [1] 进入我的面板
   [2] 更新 PCC
   [3] 管理内核（0 个已装 —— 去 Web 部署）
   [4] 账户与密码
   [5] Web 端口管理
   [6] 运行日志
   [7] 系统诊断
   [8] 卸载
   [9] 角色设置（自动检测 → 服务端（Server））

   [0] 退出
```

这个菜单**只管管理中心自己**。四个代理内核的安装/卸载在 Web UI 的「内核管理」里，
两者互不隐含。

**角色记忆**：更新 / 卸载 / 端口 / 账户 / 诊断 / 日志**都不再问**「server 还是 client」。
已安装角色从安装本身留下的事实推断（不新增元数据文件）：

| 来源 | 路径 |
|---|---|
| systemd 单元 | `/etc/systemd/system/pcc-server.service`、`pcc-client.service` |
| 安装根 | `/opt/proxy-control-center{,-client}/BUILD_INFO` 的 `role=` |
| 环境文件 | `/etc/proxy-control-center{,-client}/{server,client}.env` 的 `PCC_ROLE=` |

多个来源互相印证 → 直接用；来源之间**冲突** → 菜单提示冲突并让你用数字选一次
（1=服务端 2=客户端），绝不按优先级猜。需要长期覆盖时用 `--role server|client`
（或 `PCC_CTL_ROLE=… proxyctl …`），菜单里的「角色设置」也能只在本会话内改。

**「进入我的面板」给的是当前真实可用的访问方式**（来自 `PCC_BIND`/`PCC_PORT`/
`PCC_BIND_SCOPE` + `systemctl is-active`）：

| 绑定 | 输出 |
|---|---|
| 仅回环 | `http://127.0.0.1:8788` + 一行 `ssh -N -L 8788:127.0.0.1:8788 root@<服务器>` |
| 局域网 | `http://<内网IP>:<端口>`，可同网直连 |
| 公网 | `http://<公网IP>:<端口>` + TLS/反代提醒 |

选 1/2 之后，安装器紧接着会问**访问方式**（见 §1.4）：不会默认回环，也不会默认
暴露，必须明确选一次。安装完成后按实际绑定打印入口，例如「仅本机」「局域网可访问」
「公网可达 —— 请务必配置 TLS/反代」。

### 1.2 模式

| 模式 | 命令 | 结果 |
|---|---|---|
| 服务端 | `--mode server` | `pcc-server.service` + 数据库 + Web |
| 客户端 | `--mode client` | `pcc-client.service` + 客户端 Web |
| 更新 | `--mode update`（`--role` 可省略，缺省用检测值） | 覆盖程序文件，保留数据与配置 |
| 卸载 | `--mode uninstall [--purge]`（`--role` 可省略） | 移除单元；`--purge` 连数据一起删 |
| 只读 | `--mode status` / `--mode diag` | 不改任何文件 |
| 兼容 | `--mode cleanup-agent` | 清理旧架构遗留的 `pcc-agent.service` 与目录（菜单已移除，仅保留 CLI） |

早期设计里的常驻 Agent 已整体取消（执行走本机/SSH），新装机器不需要 `cleanup-agent`；
只有老版本装过 Agent 的机器还需要它，所以保留 CLI、从菜单里去掉。

### 1.3 服务端参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--bind` | 交互式询问；非交互 `127.0.0.1` | 监听地址；`0.0.0.0`/`::`/公网 IP 必须配 `--allow-public` |
| `--allow-public` | 关 | 显式允许对外监听（公网）；不带它而给对外地址会被**拒绝安装** |
| `PCC_BIND`（环境变量） | 空 | 等价于 `--bind`，供非交互/自动化安装覆盖默认回环 |
| `--port` | `8788` | 监听端口 |
| `--public-url` | 自动 | 对外访问地址（用于展示与订阅链接） |
| `--admin-user` | `admin` | 管理员 |
| `--admin-pass` | 随机生成并显示一次 | 建议显式设置 |
| `--self-signed` | — | 显式生成自签证书（默认不生成任何证书） |
| `--tag NAME` | — | 部署标记，写入 `/etc/proxy-control-center/DEPLOY-TAGS` |
| `--src DIR` | 自动 | 使用本地源码离线安装 |

### 1.4 访问控制（安装时必须选一次）

安装器**不会静默回环**：交互式安装会问这个 Web 面板要如何被访问。

| 选择 | 监听地址 | 提示 |
|---|---|---|
| 1（默认） | `127.0.0.1` | 仅本机；远程请用 SSH 隧道或 Nginx 反代 |
| 2 | 本机某块内网网卡（列表里选，也可手输） | 局域网内其它设备可访问 |
| 3 | `0.0.0.0` | 红色危险提示 + 输入 `PUBLIC` 二次确认 |

选 3 时提示的四条：必须配置 TLS（或反代终止 TLS）、必须用强密码、暴露面风险
（扫描器几分钟内就会开始撞库）、建议先看本节与
[docs/02-architecture.md](02-architecture.md) 第 7 节「安全模型」。

非交互安装（`--yes` 或 stdin 不是 TTY）：

```bash
# 默认：只监听回环
bash install.sh --mode server --yes

# 显式地址：允许（内网网卡）
PCC_BIND=10.0.0.10 bash install.sh --mode server --yes

# 对外地址（通配或公网 IP）：必须显式放行，否则安装器在写任何文件之前就拒绝
PCC_BIND=0.0.0.0 bash install.sh --mode server --yes --allow-public
```

拒绝时的提示会说明：非交互安装默认回环、加 `--allow-public` 或改用
`--bind <内网IP>`、以及安全章节的位置。

远程访问的两种正路：

```bash
# 方式一：SSH 隧道（最简单）
ssh -N -L 8788:127.0.0.1:8788 root@<server>
# 然后浏览器打开 http://127.0.0.1:8788

# 方式二：反向代理（长期方案）
#   nginx/caddy 终止 TLS → proxy_pass 到 127.0.0.1:8788
#   并在 server.env 中把 PCC_PUBLIC_BASE_URL 设为对外地址
```

`proxyctl w` 会打印当前入口与隧道命令；`proxyctl`（无参数）的状态行也会标出
当前监听地址属于「仅本机 / 局域网可访问 / 公网可达」。

### 1.5 反向代理（长期方案，推荐）

当被管理机器与控制在公网上、或链路对高编号端口不友好时，把控制中心放到
标准端口 443 后面会稳定得多。

```nginx
# 控制中心虚拟主机：只监听回环的上游 + 正常的 TLS
server {
    listen 443 ssl http2;
    server_name cc.example.com;

    ssl_certificate     /etc/letsencrypt/live/cc.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/cc.example.com/privkey.pem;

    # SSE（任务实时日志）必须关闭缓冲并放长超时
    location / {
        proxy_pass         http://127.0.0.1:8788;
        proxy_http_version 1.1;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_buffering    off;
        proxy_read_timeout 3600s;
        client_max_body_size 8m;
    }
}
```

对应服务端配置（`/etc/proxy-control-center/server.env`）：

```ini
PCC_BIND=127.0.0.1
PCC_PORT=8788
PCC_PUBLIC_BASE_URL=https://cc.example.com
PCC_COOKIE_SECURE=1
```

然后用 `https://cc.example.com` 注册 Agent。这样：

- 管理端口不再单独暴露
- 复用已有的 443 与可信证书
- Agent 的 `--pin` 仍然建议启用（多一层）

> 注意：不要用 `nginx` 的 `proxy_cache` 缓存 `/api/events`，SSE 需要直通。

---

## 2. 纳管新主机

1. Web UI →「主机管理」→ 添加主机（名称、备注地址）
2. 自动弹出注册令牌（只显示一次，含 `manual_command`）
3. 在目标机器执行：

```bash
bash install.sh --mode agent \
  --server https://<控制中心地址> \
  --token <TOKEN> \
  --host-id <HOST_ID> \
  --pin <服务端证书 SHA256>
```

令牌可由 `proxyctl t` 或 Web UI 重新生成。`--pin` 可在服务端安装输出里看到。

Agent 上线后会自动上报：系统信息、四个内核的服务端/客户端安装状态、版本、
systemd 状态、节点列表、分享索引、资源指标。

---

## 3. 日常操作

### 3.1 内核生命周期（Web UI → 内核管理 → 选择项目）

区分两类更新，UI 上是两个独立按钮：

- **同步内核源码**（`core.update_project`）：`git fetch` 原仓库到 Agent 缓存（内核页
  「同步内核源码」按钮；一键安装发现源码缓存缺失时会自动先做这一步）
- **更新内核二进制**（`core.update_kernel`）：调用原项目的内核更新入口

也区分四类「安装」：

- 安装项目 / 安装内核 / 安装服务端 / 安装客户端

以及两种卸载：

- 卸载服务端 / 卸载客户端 / 完整卸载

### 3.2 配置安全

变更类动作执行前建议：

1. `config.validate`（调用原项目自己的校验器）
2. `config.backup`（在主机上打 tar.gz 快照到
   `/var/lib/proxy-control-center-agent/backups/`）
3. 再执行变更
4. 变更后再 `config.validate`

`config.restore` 会**先**给当前状态做一次安全快照，再解包覆盖，并在结果里返回
安全快照路径。归档里的路径会做 `..` / 绝对路径检查。

### 3.3 节点

- 列表是**索引**，可搜索、按主机/内核/角色/协议筛选、批量选择
- 删除节点 → 调用该项目自己的删除入口；不支持就明确报错
- 编辑只允许改显示名与备注
- 真实配置文件路径在节点详情里以 `source_config_ref` 展示

### 3.4 分享

分享页按 `provider`（内核命名空间）分组，互相隔离。支持复制链接、二维码、停用/启用、
撤销、重新生成、删除。所有写操作都通过 Share-Service 自己的 API 完成。

「重新生成」没有原子原语，实现为：读旧内容 → 建新 token → 删旧 token，
UI 明确提示旧链接会失效。

### 3.5 忘记密码 / 终端查密码

Web 端**没有**「查看密码」入口（也永远不会有）：面板能看到的只有哈希。但 SSH 终端
是本机 root 的信任边界内，那里可以查「最近一次设置的管理员密码」：

```bash
sudo proxyctl admin password show     # 用户名 / 密码 / 最近设置时间 / 来源（仅 root）
sudo proxyctl admin password forget   # 关闭并删除已保存的副本
sudo proxyctl admin reset-password    # 忘了就重设（撤销全部会话）
```

菜单：`[4] 账户与密码` → `[2] 查看用户名与密码（仅终端可见）` /
`[5] 关闭并删除已保存的密码`。

文件是 `<data_dir>/admin.recovery`（`0600`、属主 root），只保留最近一次；安装、
`proxyctl admin reset-password`、终端菜单改密、Web 改密都会覆盖写它。为什么
终端能看、Web 不能，以及威胁模型，见
[docs/28-terminal-password-recovery.md](28-terminal-password-recovery.md)。

---

## 4. 更新与卸载

```bash
proxyctl update                  # 只换代码，数据库与配置不动（角色自动检测）
bash install.sh --mode update    # 同一条路径；--role 可省略

# 卸载（保留数据）
proxyctl uninstall
bash install.sh --mode uninstall

# 卸载（连数据一起）
proxyctl uninstall --purge
bash install.sh --mode uninstall --purge
```

同一条命令在任何入口都**不会再问角色**：`--role server|client` 只在需要显式覆盖
检测结果时才用（脚本/自动化）。

卸载 PCC **不会**触碰：四个代理内核、分享服务、证书。
代理内核的卸载在 Web UI 的「内核管理」里，或 `--mode uninstall --with-kernels`。

### 4.1 安装来源与完整性（供应链 pin）

联网安装**只取已发布的 tag**，不跟随 `main`。原因很直白：`main` 每天都在动，
而安装器以 root 运行；上游一旦被改或被劫持，"更新一次"就等于把没审过的代码装进 root。

```bash
# 默认取发布版 tag（install.sh 顶部的 PCC_PIN_REF）
bash install.sh --mode server

# 装别的发布版
PCC_PIN_REF=pcc-v0.2.2 bash install.sh --mode server

# 再锁死到某个提交（pin 解析结果必须逐字符相等，否则安装器直接退出）
PCC_PIN_SHA=<40 位 sha> bash install.sh --mode server

# 离线/内网：自己带源码，不走网络
bash install.sh --mode server --src /path/to/src
```

- 装完看 `BUILD_INFO`：`commit=` 必须有值（`unknown` 表示源码目录没有 git 元数据，
  正式发布不该出现），`pin=` 记录本次用的发布版。
- `proxyctl` 在本机找不到 `install.sh` 时**不再** `curl | bash`，而是要求显式校验值：

```bash
PCC_INSTALLER_SHA256=<sha256> PCC_INSTALLER_URL=<https 地址> proxyctl update
```

  没给 `PCC_INSTALLER_SHA256` 就只报错、不下载——一个可变 URL 不值得信任 root 权限。

## 5. 备份与恢复

```bash
proxyctl backup      # → /var/backups/pcc-<时间戳>.tar.gz（数据目录 + 配置）
```

恢复：

```bash
tar xzf /var/backups/pcc-<时间戳>.tar.gz -C /
systemctl restart pcc-server
```

代理内核的配置备份走各自的 `config.backup`（存在被管理主机上），
它们与原项目的目录结构一一对应。

---

## 6. 故障排查

| 现象 | 检查 |
|---|---|
| Web 打不开 | `systemctl status pcc-server`；`proxyctl w` 看监听地址 |
| 主机显示离线 | `systemctl status pcc-agent`；Agent 侧 `pcc-agent diag`；网络是否可达 |
| 任务立刻失败 | 任务抽屉里的日志；`confidence` 是否 `experimental`；原项目路径是否变了 |
| 401 凭据不可用 | 主密钥被重建过 → 重新注册该 Agent（`proxyctl t` 取新令牌） |
| 清单加载错误 | `python3 server/main.py diag`；`manifests/projects/*.json` 是否合法 JSON |
| 分享读取为空 | 主机上 `systemctl status proxy-share-service`；`/etc/proxy-share-service/admin.token` 是否存在 |

诊断命令：

```bash
bash install.sh --mode diag      # 系统 + 服务端自检 + Agent 自检
python3 /opt/proxy-control-center/server/main.py diag
python3 /opt/proxy-control-center-agent/main.py diag
```

---

## 7. 测试环境清理

安装时若带 `--tag`，标记会写入 `/etc/proxy-control-center/DEPLOY-TAGS`，
`install.sh --mode status` 会把它显示出来。

一键清理测试部署：

```bash
bash scripts/teardown-test.sh            # 停服、删单元、删程序，保留数据库
bash scripts/teardown-test.sh --purge    # 连数据库与配置一起删
```

该脚本还会提示你人工确认：防火墙里为测试临时放行的端口、
测试用的 SSH 隧道单元、以及 `/root/pcc-test` 之类的临时目录。
