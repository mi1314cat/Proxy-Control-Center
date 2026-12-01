# 当前测试部署（可一键清理）

本文件记录**本次验收在真实主机上留下的东西**，方便随时删除。
标记：`pcc-selftest-1201`

---

## 1. 部署清单

### 服务端机 `rn`（Debian 13 / x86_64）

| 内容 | 值 |
|---|---|
| 服务端单元 | `pcc-server.service`（active, enabled） |
| Agent 单元 | `pcc-agent.service`（active, enabled，本机模式 C） |
| 程序目录 | `/opt/proxy-control-center`、`/opt/proxy-control-center-agent` |
| 数据 | `/var/lib/proxy-control-center`（SQLite）、`/var/lib/proxy-control-center-agent`（源码缓存 + 配置备份） |
| 配置 | `/etc/proxy-control-center`、`/etc/proxy-control-center-agent` |
| 监听 | `0.0.0.0:18788`，自签 TLS |
| 命令行 | `/usr/local/bin/proxyctl` |
| 标记 | `/etc/proxy-control-center/DEPLOY-TAGS` |

### 客户端机 `cc`（Armbian / aarch64）

| 内容 | 值 |
|---|---|
| Agent 单元 | `pcc-agent.service`（active, enabled） |
| 程序目录 | `/opt/proxy-control-center-agent` |
| 配置 | `/etc/proxy-control-center-agent` |
| 标记 | `/etc/proxy-control-center/DEPLOY-TAGS` |

### 防火墙

`rn` 上有两条与本次测试相关的 `18788/tcp` 放行：

```
18788/tcp  ALLOW  Anywhere        # catSafety-auto        ← 不是本项目加的
18788/tcp  ALLOW  198.51.100.20    # pcc-selftest-temp-1201 ← 本项目加的（CC 的来源 IP）
```

---

## 2. 清理

### 一键（推荐）

```bash
# 服务端机
bash scripts/teardown-test.sh            # 停服 + 删单元 + 删程序，保留数据库
bash scripts/teardown-test.sh --purge    # 连数据库与配置一起删

# 客户端机
bash scripts/teardown-test.sh --purge
```

脚本**不会**碰四个代理内核、`/etc/hysteria`、`/var/lib/proxy-share-service` 和任何证书。

### 手动等价命令

```bash
# 两台机器都执行
systemctl disable --now pcc-server pcc-agent 2>/dev/null
rm -f /etc/systemd/system/pcc-server.service /etc/systemd/system/pcc-agent.service
systemctl daemon-reload
rm -rf /opt/proxy-control-center /opt/proxy-control-center-agent
rm -rf /etc/proxy-control-center-agent
rm -f /usr/local/bin/proxyctl
# 需要彻底清理时再加：
rm -rf /var/lib/proxy-control-center /etc/proxy-control-center /var/lib/proxy-control-center-agent
```

```bash
# 服务端机：删掉本项目加的防火墙规则
ufw delete allow from 198.51.100.20 to any port 18788 proto tcp
# 如果想彻底关闭该端口的公网暴露（包含 catSafety 自动加的那条）：
ufw status numbered | grep 18788     # 先看编号
# ufw delete <编号>
```

---

## 3. 清理后应当保留的东西

- 四个代理内核的安装目录、systemd 单元、配置、证书：**原样未动**
- `/var/lib/proxy-share-service/`（分享数据、token、已发出的链接）：**原样未动**
- `/root/catmi/*`（Xray / Mihomo / Sing-box / HY2 的生产目录）：**原样未动**

测试期间唯一触碰过生产配置的动作是：

1. `config.validate`（只读）
2. `config.backup`（只读，产物在 `/var/lib/proxy-control-center-agent/backups/`）
3. `journalctl`（只读）
4. 沙箱建节点：`SB_ROOT=/root/pcc-sandbox-sb`（已删除；它额外加过的
   `ufw allow 39091` 已删除）

---

## 4. 访问方式

```bash
# 服务端机上
proxyctl w

# 或直接 SSH 隧道
ssh -N -L 8788:127.0.0.1:18788 root@<rn>
# 浏览器打开 https://127.0.0.1:8788 （自签证书需信任）
```

管理员：`admin` / 安装时设置的密码。

> ⚠ 当前 `PCC_BIND=0.0.0.0`，因为被测的客户端机走公网直连。
> 生产建议改成 `127.0.0.1` + 反向代理（见 `docs/03-operations.md` §1.5），
> 或至少把防火墙限制到固定来源 IP。
