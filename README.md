# Proxy Control Center（PCC）统一管理 v2

一个管理入口管八个项目：四个内核（X Core / SB sing-box / Mihomo / HY2）、
Share-Service 公共分享、Argo 隧道、catSafety 安全门、proxy-panel 出网代理切换。
PCC 只做管理：所有功能调用各项目自己的非交互接口，不改内核配置、不模拟点菜单、
不带 vendor 副本。终端面板与 Web 面板同核心、功能对等。

## 一键安装

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh || curl -fsSL --noproxy '*' https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
```

进去选 **1 服务端**（Web 8788）或 **2 客户端**（Web 8789）。第二段 `--noproxy`
是失效代理变量时的直连兜底：`http_proxy` 指向死端口时第一段会失败，自动走直连。

- 全新安装打印初始密码（用户名 `admin`），首次登录必须改密后才能执行写操作。
- 旧版管理员自动迁移，更新安装沿用原登录，不重置密码。
- 更新就是再跑一遍一键选同角色：永远拉远端最新源码（本地旧缓存不会被装回），
  健康检查失败自动回滚旧版并重启。
- 安装完成打印的入口是本机公网 IP（直连探测，不走代理出口），不是 127.0.0.1。
- 非交互：`bash install.sh server` / `bash install.sh client`（需 root）。

> Web 面板默认监听 0.0.0.0。公网机器请用反代 + TLS 或防火墙限制来源，
> 不要把管理面板裸奔公网。

## Web 面板

登录后每个项目一张卡片，全部动作都有按钮（状态/能力/推荐配置/分享/导入/
安装更新等），写操作需确认。另有四合一（安装/分享/导入/一键全协议）、ARGO×内核矩阵、
MCP/电报接入状态、改密码。未安装的项目如实标注，缺文件的部分安装会显示
「部分缺失」及缺失路径，不假装可用。

## 终端面板与非交互

```bash
pcc                                   # 终端面板（菜单逐项与 Web 对等）
pcc projects                          # 八项目与安装状态
pcc status <项目>                     # 如 pcc status xray
pcc action <项目> <动作> [k=v] [--dry-run]
pcc matrix                            # ARGO×内核协议矩阵
pcc integrations                      # MCP/电报状态
pcc four install|share|import|all [--dry-run] [url=<导入链接>] [k=v]
```

退出码：0 成功、1 失败、2 用法错误。

## 出网代理切换（proxy-panel 模块）

客户端机器上切换出网代理端口（7890/2080/10809 这类本机代理）。切换逻辑是
PCC 独立模块 `pcc2.proxy_switch`，其他项目可直接 import 调用。一次切换全覆盖：
大小写两套代理变量（`http_proxy`…`FTP_PROXY` + `no_proxy/NO_PROXY`）写入
profile.d、`/etc/environment`、bash.bashrc 托管块、systemd manager 环境与
DefaultEnvironment、apt 配置、git 全局配置。已开的终端无法被子进程改环境，
用片段修复当前 shell：

```bash
pcc proxy use 7890                    # 切换（端口不通默认拒绝，--force 预置）
pcc proxy off                         # 关闭（清全部来源，保留其他配置）
pcc proxy status                      # 各来源逐项 + 一致性
pcc proxy doctor                      # 不一致/大小写冲突/死端口体检
pcc proxy speedtest 7890              # TCP + 经代理出口 IP + 延迟测速
eval "$(pcc proxy env 7890)"          # 修复当前已开终端
eval "$(pcc proxy env off)"
```

proxy-panel 工具本身的发现/全量测速/扫描（status/test/doctor/scan）也在
面板卡片里；工具未安装时如实报错，PCC 不代装（无独立仓库）。切换/测速走
PCC 模块，不依赖该工具。

## 项目指向（最新仓）

| 项目 | 仓库 | 接口 |
|---|---|---|
| X Core | mi1314cat/xray-panel | xcore --json |
| SB | mi1314cat/sb-panel | kctl/sbcli --json |
| Mihomo | mi1314cat/mihomo-panel | kctl/mihomo_cli --json |
| HY2 | mi1314cat/hysteria2-core | kctl --json |
| Share-Service | mi1314cat/Share-Service | panel.sh --json |
| Argo | mi1314cat/argo | kctl --json |
| catSafety | mi1314cat/catSafety | catSafety CLI（仅服务端） |
| proxy-panel | 本机客户端工具 | proxy-panel + pcc2.proxy_switch |

四合一逐个调四内核接口汇总，失败如实报；`four all` 一键全协议：xray
exposure public,cdn 全档（回落两档同占 8443 互斥，只保留 vless 回落档）、
SB `batch add --all --yes`、mihomo `batch --all --yes`、HY2 单协议推荐
建节点（salamander 随机密码/BBR/masquerade 自签，建后启动）；每内核卡片
也有「一键全协议」按钮，均为写操作需确认。HY2 无机器导入接口、UDP 不进
Argo 隧道，均如实标注。ARGO 矩阵：只承载 WS/XHTTP 类 HTTP 入站，
Reality/UDP 直连不进隧道。

## MCP 与电报

MCP：`POST /mcp` JSON-RPC，只读工具 `pcc.projects|pcc.status|pcc.matrix|
pcc.integration.status`，Bearer 令牌，默认关闭，面板内启用。
电报：预留对接 MTProxy-bot，token 只走环境变量 `PCC_TELEGRAM_TOKEN`，
不进 PCC 状态文件。

## 安全边界

响应脱敏（token/url/密码不回显）；密码 scrypt 存储、会话哈希、登出服务端
失效；写操作需登录 + CSRF + confirm，首次登录未改密禁止写操作；
仓库不含真实 IP/域名/凭据（示例 example.com）。改网络前保 SSH。

## 安装布局（统一 /root/catmi）

默认根 `CATMI_ROOT=/root/catmi`：服务端 `/root/catmi/pcc/server`（8788）、
客户端 `/root/catmi/pcc/client`（8789），各含 `{pcc2,server,etc,state,bin/pcc}`，
角色状态互不串；systemd 单元仍在 `/etc/systemd/system/pcc-{server,client}.service`，
命令软链 `/usr/local/bin/pcc`（指向最后安装角色）与 `pcc-{server,client}`。
旧路径 `/opt/proxy-control-center(-client)`、`/etc/proxy-control-center`、
`/var/lib/proxy-control-center` 更新时自动迁移（管理员登录原样保留）并留软链兼容；
权限：catmi/pcc/角色根 0750，etc/state 0700，env/状态文件 0600。
Argo 接口路径 `/root/catmi/argo/kctl.sh`（未迁移机器自动回退旧 `/opt/argo`）。
