# 出网与局域网接入（egress / LAN）

```text
适用角色：PCC Client（CC）
最后核验：2026-12-06（CC 实机只读核对 + 仓库测试）
代码：server/pcc/system_egress.py、server/pcc/egress.py、server/pcc/lan.py、
      server/pcc/api_client.py、proxyctl、web/src/pages/Egress.tsx
测试：tests/test_egress_system.py（45）、tests/test_egress_lan.py（28）
```

这篇文档回答三件事：

1. 用户原来用的 `proxy-panel` 到底**认为什么算可用、什么算坏**（语义清单，不是抄代码）；
2. PCC 的**系统级出网**怎么做、护栏在哪、失败了会怎样（失败/回滚矩阵）；
3. 各内核的**局域网接入入口**（含 HY2）读什么、怎么算"已开放"、内核缺什么。

---

## 0. 两个概念别混

| | 系统出网（System Egress） | 局域网接入（LAN Access） |
|---|---|---|
| 服务谁 | **本机**（PCC 自己 + CC 上之后新启动的服务） | **局域网里的其他设备**（手机/电视/另一台电脑） |
| 实现 | 写 `environment.d` / `profile.d` 环境变量 | 内核自己监听 `0.0.0.0` / LAN IP，设备直接连 |
| PCC 会不会自己起端口 | 不会（不建 TUN、不做透明代理） | 不会（只读内核配置；开放动作交给内核能力） |
| 失败后果 | 本机可能上不了 GitHub（所以要自检+回滚） | 某台设备连不上，本机不受影响 |
| 代码 | `system_egress.py` + `egress.py` | `lan.py` |

---

## 1. `proxy-panel` 语义清单（只读研究结论）

对象：CC 上 `/usr/local/bin/proxy-panel`（单文件 Python，1697 行，v1.0.0，md5 `66a0ef90…`）。
下面行号以该文件为准。

### 1.1 它认为"哪些端口是代理候选"

- 发现：`ss -lntpH` → 兜底 `netstat -lntp` → 再兜底直接读 `/proc/net/tcp{,6}`（`LISTEN=0A`，
  小端十六进制地址自己解码）——**不依赖任何代理 API**（L401-468）。
- 过滤：固定排除表 `EXCLUDE_PORTS`（22/80/443/53/面板/Clash 控制口…）L73-77。
- "进程看起来像代理"（`PROXY_PROCS`：xray/mihomo/sing-box/hysteria…）但探测不通的，
  **照样列出来**，标 `last_ok=false` + 备注"代理进程在跑，但请求不通"——目的是让人
  看见"哪个代理挂了"，而不是从列表里消失（L79-86、L516-522）。
- 监听地址 → 拨号地址：`0.0.0.0` / `::` / `*` 一律折成 `127.0.0.1`（`dial_host` L392-398）。
  → **它没有"局域网入口"这个概念**，通配绑定只当本机用。
- 协议未定时 `scheme=auto`：先按 `http` 试，再按 `socks5h` 试（L345-360）。

### 1.2 它认为"什么算可用"

- **判活 = 通过该端口真的拿到了 HTTP 响应**，不是 TCP 通。
  `curl -x <proxy> --noproxy "" -o /dev/null -w "%{http_code} %{time_total}"`（L256-292）。
  没有 curl 时退化为"只做协议握手"，并在注释里承认"不验证真实出网"（L295-314）。
- 判定口径：`connected = code not in ("000","")` —— 也就是 **403/404 也算通**
  （只要代理能把 HTTP 响应带回来）。PCC 用的是更严的 **2xx/3xx**（见 §2）。
- 探测目标（按顺序，任一成功即通过）：
  1. `https://github.com/`
  2. `https://raw.githubusercontent.com/git/git/master/README.md`
  3. `https://www.gstatic.com/generate_204`
- 明确写下的禁忌：**不要用 `api.github.com` 做健康检查**——出口 IP 被限流会返 403，
  看起来像"代理坏了"，其实是通的（L66-70 注释）。
- 失败归类成人话（`short_err` L317-334）：超时/太慢、拒绝连接、连不上、TLS 握手失败、
  "不像代理"（414 / invalid / empty reply）、域名解析失败。
- 测速：并发 10 线程测全部条目，最快的标 ★（`probe_all` L363-388、`render_table` L763-813）。

### 1.3 它认为"什么算坏"

- 当前代理探测失败 → 报坏，并**建议**切到当前最快的可用项（`doctor` L955-1047）。
- 同时测一次**直连** github：直连也通 → 提示"其实不太需要代理"；直连不通 → 确认需要代理。
- 当前 shell 的 `http_proxy` 与面板记录不一致 → 视为问题，提示 `eval "$(proxy-panel env)"`。
- `git config --global http.proxy` 有值但探测不通 → 视为问题。
- 非登录 shell 拿不到代理（`.bashrc` 没 source 那个 profile）→ 视为问题，提示 `install --rc`。

### 1.4 它切换时"写什么、不写什么"

写：
- 系统文件：root → `/etc/profile.d/proxy.sh`；非 root → `~/.config/proxy-panel/env.sh`（L59-61、L229-234）。
- 内容：`export http_proxy/https_proxy/all_proxy/ftp_proxy/HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/no_proxy/NO_PROXY`；
  `off` 时写 `unset …` 并把 `no_proxy` 留在内网（L577-615）。
- 备份到 `~/.config/proxy-panel/backups/<时间戳>-<文件名>.bak`，只留最近 30 份（L558-574）。
- `git config --global http.proxy|https.proxy`（默认开启，L618-634）。
- `npm config set proxy|https-proxy`（默认关闭，L636-647）。
- docker：**只改已存在的** `/etc/systemd/system/docker.service.d/http-proxy.conf` 里的
  `Environment=` 行（不新建），改了要重启 docker（L650-673）。
- 生效：新 shell 自动 source；当前 shell 要 `eval "$(proxy-panel env)"`（L700-706、L936-954）。

**不写**：
- `/etc/environment.d/*`（所以 systemd 管理的服务、非登录进程拿不到代理）；
- iptables/nftables/TUN/路由表；
- sshd、`/etc/hosts`、DNS 解析器、防火墙（它根本不碰，也没有这些代码路径）。

### 1.5 自动故障切换（`proxy-panel auto`）怎么判活

- 每 `auto_interval`（默认 30s）只测**当前项**，且只测第一个目标 `https://github.com/`、超时 5s。
- 挂了 → 并发测全部条目 → 选**最快且 ok** 的切过去（`cmd_auto` L1139-1171）。
- 全都挂了 → 只打印"当前无可用代理"，**保持现状不动**：
  它不会自动回退直连，也不会回滚——这条正是 PCC 要补的（§2）。

### 1.6 它对 PCC 的启示（做/不做）

| proxy-panel 的做法 | PCC 的决定 |
|---|---|
| 只写 `/etc/profile.d` | **不够**：Systemd 服务/非登录进程拿不到 → PCC 同时写 `/etc/environment.d`（且**不带 export**） |
| 切换**前**不预检（允许切到不通的端口，只 warn） | PCC **先真连验证，不通就拒绝切换** |
| 写文件后只 probe 一次并 warn，**不回滚** | PCC **写后自检 + 自动回滚**（逐字节恢复） |
| 只测第一个目标就算 ok | PCC 要求 `github.com` 与 `raw.githubusercontent.com` **都** 2xx/3xx |
| 403/404 也算"connected" | PCC 只认 **2xx/3xx**（3xx 是 GitHub 常见的重定向） |
| 把 `0.0.0.0` 折回 `127.0.0.1`，没有 LAN 概念 | PCC 的 LAN 卡片**专门**区分"仅本机 / 全部网卡 / 局域网地址" |
| 全挂时不回退 | PCC 有「一键恢复直连」+ `proxyctl egress off` 救命通道 |
| 默认改 `git config --global` | PCC **默认不改**用户 git/npm 配置（`PCC_EGRESS_SYNC_GIT/NPM` 才开） |

---

## 2. PCC 系统出网：三道护栏

### 2.1 允许写什么

| 路径 | 格式 | 谁读 |
|---|---|---|
| `/etc/environment.d/90-pcc-proxy.conf`（`PCC_ETC_DIR` 可换根） | systemd 环境文件：`KEY=VALUE`，**不能带 `export`** | systemd 用户/系统会话 |
| `/etc/profile.d/90-pcc-proxy.sh` | shell：**必须带 `export`** | 登录 shell |

可选（默认关，`PCC_EGRESS_SYNC_GIT=1` / `PCC_EGRESS_SYNC_NPM=1`）：
`git config --global http.proxy|https.proxy`、`npm config set proxy|https-proxy`。

**禁止清单**（`system_egress.FORBIDDEN_WRITES`，写入前按路径前缀硬拒）：
`/etc/ssh`、`/etc/hosts`、`/etc/resolv.conf`、`/etc/nsswitch.conf`、
`/etc/systemd/resolved.conf*`、`/etc/systemd/system`、`/etc/systemd/network`、
`/etc/iptables`、`/etc/nftables.conf`、`/etc/ufw`、`/etc/firewalld`、`/etc/NetworkManager`、
`/etc/netplan`、`/etc/sysctl.conf`、`/etc/sysctl.d`、`/etc/cron*`、`/etc/passwd`、`/etc/shadow`、
`/etc/sudoers*`、`/proc/sys/net`。所有写入只走 `write_file()`，它先过白名单。

默认 `no_proxy`（内网永远直连）：
`localhost,127.0.0.1,::1,::ffff:127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.0.2.0/16,.local`

### 2.2 三个动作的时序

```text
① 先验证（写之前）
   probe_targets(http://<cand>) ：DNS → TCP → 代理握手 → TLS → HTTPS GET
   github.com 与 raw.githubusercontent.com 都要 2xx/3xx
   不过 → EgressRefused(stage)，**一个字节都不写**

② 写入 + 自检
   快照（两个文件逐字节 + 权限；可选 git 值）
   → 模板自检（env 里不能有 export；profile 要能被 bash -n 解析）
   → 原子写（tmp + rename，0644）
   → **自检**：重新解析磁盘上的文件 → 用解析出的环境变量起子进程 → 再请求同一组 URL
   失败 → 按快照逐字节恢复 + 撤 systemd 环境 → rolled_back=true

③ 成功后才扩散副作用
   systemctl set-environment（只影响新启动的服务）→ 可选 git/npm → 记状态与历史
```

自检为什么"按文件内容"而不是"按内存里的字符串"：`environment.d` 写成
`export https_proxy=…` 时，systemd 得到的是名叫 `export https_proxy` 的变量，
真正的 `https_proxy` 不存在——只有重新解析文件才抓得到这种错误。
（测试用"故意写坏文件的写函数"复现了这个 bug，见 `test_export_bug_is_caught_after_write_and_rolled_back`。）

### 2.3 失败/回滚矩阵

| 场景 | 检出点 | 写文件了吗 | 动作 | 返回 |
|---|---|---|---|---|
| 地址不是 `http(s)://` | `parse_proxy_url` | 否 | 拒绝 | `EgressRefused(stage=scheme)`，`applied=false` |
| 地址缺主机/端口 | `parse_proxy_url` | 否 | 拒绝 | `stage=url` |
| 代理域名解析不了 | `_connect` | 否 | 拒绝 | `stage=dns` |
| TCP 连不上 | `_connect` | 否 | 拒绝 | `stage=tcp` |
| 代理要认证(407) / CONNECT 非 2xx | `_http_tunnel` | 否 | 拒绝 | `stage=proxy` |
| SOCKS5 无认证被拒 / rep≠0 | `_socks5_tunnel` | 否 | 拒绝 | `stage=proxy`（附 rep 含义） |
| TLS 握手失败 | `wrap_socket` | 否 | 拒绝 | `stage=tls` |
| HTTP 非 2xx/3xx | `probe_url` | 否 | 拒绝 | `stage=http`（带状态码） |
| 只过一个目标 | `probe_targets`（严格） | 否 | 拒绝 | `stage=http`，`passed/total` 明细 |
| 写文件失败（权限/磁盘） | `write_file` | 部分 | 回滚快照 | `rolled_back=true`，`stage=write` |
| 模板不合法（例如误加 export） | 写前模板自检 | 否 | 拒绝 | `stage=format` |
| 写入后 env 文件带了 export | 写后自检（解析磁盘） | 是 | 逐字节回滚 | `rolled_back=true`，`stage=format` |
| `profile.d` 语法错 | `bash -n` | 是 | 逐字节回滚 | `rolled_back=true`，`stage=format` |
| 自检时按文件变量请求失败 | 子进程自检 | 是 | 逐字节回滚 | `rolled_back=true`，`stage=selftest` |
| 回滚后内容对不上 | `_restore().verified` | 是 | 报错不掩盖 | `rollback.errors[]` + `verified=false` |
| 整机作用域没带 `consent` | `set_choice` | 否 | 拒绝 | `ValueError`（状态不变） |
| SOCKS5 端口选为整机出口 | `set_choice` | 否 | 拒绝 | `stage=scheme`（http_proxy 语义不支持） |
| `proxyctl egress off` 时文件已写坏 | `clear`（不读内容） | — | 删除 + 撤 systemd env + 测直连 | `removed[]` / `errors[]` / `direct{ok}` |

页面上的"回滚记录"来自 `state.last_apply` + `state.history`（`action=rollback|refused`）。

### 2.4 救命通道（Web / 数据库全挂了也能用）

```bash
proxyctl egress off      # 删两个文件 + systemctl unset-environment + 置直连
                         # + 测一次直连 github + 顺手清理"已经失效的 git 代理"
proxyctl egress doctor   # 体检：文件格式 / export 坑 / systemd 环境 / 直连
```

`off` 为什么还要管 git：`git config --global http.proxy` **不走环境变量**，proxy-panel 会写它；
如果它指向一个已经死掉的端口，删掉 environment.d 也救不回 `git clone`。所以 `off` 会探测一次
那个地址——通就保留（可能用户有意配的），不通/格式坏就清掉并打印。

`off` 的关键设计：**先做文件层，再尽力更新数据库**。它不解析文件内容、不校验状态，
只做删除 + 撤销，所以"文件被写坏到无法解析"时依然有效。`archive` 语义上：
删掉这两个文件 = 环境变量层恢复直连（已在运行的进程仍需重启才丢代理变量）。

---

## 3. 局域网接入（含 HY2）

### 3.1 读什么、怎么算"已开放"

| 内核 | 配置来源 | 判据 |
|---|---|---|
| hysteria2 | `/root/catmi/hy2_client/current.yaml`（`PCC_KERNEL_HYSTERIA2_DIR` 可覆盖） | `socks5: {listen: H:P}` / `http: {listen: H:P}` |
| mihomo | `<dir>/conf/config.yaml` | `mixed-port`/`port`/`socks-port` + `allow-lan` + `bind-address`；**没写 allow-lan 按 false（仅本机）** |
| sing-box | `<dir>/conf/*.json`（或 `-C/-D` 指向的目录） | `inbounds[].listen`；**省略 listen = 0.0.0.0（全部网卡）** |
| xray | `<dir>/conf/*.json` → systemd 单元 → `/opt/xray-browser-dialer/runtime` | `inbounds[].listen`；**省略 listen = 0.0.0.0** |

`scope` 三值：`loopback`（127.0.0.1/::1）、`wildcard`（0.0.0.0/::）、`lan`（绑了具体内网 IP）。
只有后两者给「局域网 URL」：`socks5://<LAN IP>:<port>` / `http://<LAN IP>:<port>`（混合端口两个都给）。
URL 还会用**局域网 IP 反连一次**（`tcp_probe`），连不通就标 `未应答`，不假装可用。

### 3.2 CC 实机现状（2026-12-06 只读核对）

| 内核 | 监听 | 结论 |
|---|---|---|
| mihomo | `*:7890`（mixed，`allow-lan: true`、`bind-address: '*'`） | 已对局域网开放 |
| sing-box | `0.0.0.0:2080`（mixed inbound） | 已对局域网开放 |
| xray | `192.0.2.178:1080`（socks）、`192.0.2.178:10809`（http） | 已对局域网开放 |
| **hysteria2** | **无**：`hysteria-client.service` 不存在、`/root/catmi/hy2_client/` 不存在、`/etc/hysteria` 不存在（只有服务端 `hysteria-server`，且 disabled） | **客户端未安装 → 没有 LAN 入口** |

所以用户说的"HY2 也应该有局域网入口"在 CC 上的真实答案是：**先得有 HY2 客户端**，
然后内核客户端配置里把 `socks5.listen` 从 `127.0.0.1:<port>` 改成 `0.0.0.0:<port>`。

### 3.3 内核缺什么（`client.lan`）

- 四个内核项目当前都**没有** `client.lan` 这个能力；CC 上也**根本没有部署 kctl.sh**
  （实机核对：`/root/catmi/*/kctl.sh` 全部缺失）。
- HY2 的 `kctl.sh` 更彻底：`client *`（list/import/remove/check/apply）全部
  `supported: false`，原文是"HY2 由 SSH 手工管理，PCC 仅只读"。
- 因此 PCC 的「开放到局域网」按钮只做一件事：**查内核能力**。
  有 `client.lan` → 调 `kctl.sh client lan on --json`；
  没有 → 返回 `needs_kernel_support=true` + 建议命令，**不写任何内核配置**。

建议给内核补的非交互入口（PCC 已按这个键预留）：

```bash
kctl.sh client lan --listen 0.0.0.0:26542 --json
# data: {listen, changed, service, restarted, verified}
```

在此之前用户可用的手工路径（卡片的 `suggested_commands` 就是这么给的）：

```bash
bash /root/catmi/hy2/hy2-panel-b.sh client   # 2 客户端 → 3 代理设置 → SOCKS5 监听改 0.0.0.0:26542
systemctl restart hysteria-client.service
ss -lntp | grep 26542                        # 自检：应当是 0.0.0.0:26542
```

**PCC 不写** `/root/catmi/hy2_client/current.yaml`：它在
`cores/hysteria2.md` §"PCC 不得直改的文件"里。

### 3.4 安全提示（页面上必须显示）

- 这是**给局域网设备**的入口，不是 PCC 的出网；
- **公网不要暴露**：不要在路由器/防火墙上把该端口映射出去；
- HY2 的 SOCKS5 端口**不能**当整机代理（`http_proxy` 语义不支持 SOCKS5，PCC 会拒绝）。

---

### 3.5 三类 inbound：代理入口 / TUN / 控制口（2026-12 CC 只读核对）

用户原话："客户端 Sing-box 的局域网分发，它其实有两个链接，我记得还有一个，
**后面有一个 TUN 的东西**。"

旧实现只把 `inbounds[].listen` 是 `mixed/socks/http` 的当入口，其余类型被**静默丢掉** ——
于是"sing-box 还有一条 TUN"在页面上根本不存在。现在 `lan.classify_inbound()` 分三类：

| 类型 | 归类 | 页面位置 | 给不给 URL |
|---|---|---|---|
| `mixed` / `socks` / `http` | `proxy` | 「局域网代理入口」 | **给**（`socks5://<LAN IP>:<port>` 等，带复制 + 实测可连） |
| `tun`（含 mihomo 顶层 `tun.enable: true`） | `tun` | 「TUN / 透明代理」 | **不给**（虚拟网卡，不是端口） |
| `redirect` / `tproxy` / `dns` / `dokodemo-door` / `metrics` / `api` / 未知 | `control` | 一行说明（"非代理口"） | 不给 |

`tun` 段落必须说清"它是什么 / 影响什么"：TUN 是虚拟网卡，内核把整机流量从这块网卡
抓走按路由表全量送进代理（含没配代理的 App），只对**装了这份配置的那台设备**生效，
对局域网里其它设备没有作用；`auto_route` / `strict_route` / `address` / `mtu` 原样显示。

**CC 实机（2026-12，只读）**—— sing-box 客户端真正在听的只有两个口，配置里没有 `tun`：

| 地址:端口 | 协议 | 来源文件 | 归类 |
|---|---|---|---|
| `0.0.0.0:2080` | mixed（TCP，socks+http 同口） | `/opt/sb-client/conf/00-mixed.json` | proxy → `http://192.0.2.178:2080`、`socks5://192.0.2.178:2080` |
| `0.0.0.0:19090` | clash_api 控制口 | `/opt/sb-client/conf/01-clash.json` | control（不是代理口，早已排除） |
| `0.0.0.0:9293` | HTTP 配置分发（`sb-client-sub.service`，python3） | `/opt/sb-client/share-state/sub_server.py` | 分发链接，**不是**代理口 |

用户记的"后面那个 TUN"是**分发服务的第二条链接**（同一份配置的两个变体）：

| 链接 | 返回的 `inbounds` | 用途 |
|---|---|---|
| `http://<LAN IP>:9293/sub/<token>` | `null`（不含入站） | 节点 + DNS + 路由，代理口由设备自己配 |
| `http://<LAN IP>:9293/sub/<token>/tun` | `[{type:tun, tag:tun-in, address:[172.19.0.1/30, fdfe:dcba:9876::1/126], mtu:9000, auto_route:true, strict_route:true}]` | 手机 / Windows 用：设备上建虚拟网卡，全局接管 |

所以 `/api/kernels/lan`（= `/api/client/lan`）里 sing-box 的条目**同时**包含：

- `lan_urls` / `proxy_inbounds`：`http://192.0.2.178:2080`、`socks5://192.0.2.178:2080`；
- `tun`：`present=true`、`label="TUN 模式（透明代理，作用于本机路由）"`、`what` / `affects`、
  `entries[]`（`origin=distribution`、`copyable=false`、`copy_url=""`），`copy_urls` 恒为 `[]`；
- `lan_distributions[]`：两条链接（token 只给掩码），`tun_variant=true`；
- `entries_by_kind = {proxy:1, tun:1, control:0}`。

上一页 `## 3.2` / `## 3.3` 是 2026-12-06 的快照（当时 HY2 客户端未安装、kctl 缺失）；
现在 CC 上 HY2 客户端已装（`hysteria-client.service` active，`socks5 26542` / `http 26543`），
kctl 也带 `client.lan`。

## 4. 页面结构（`/egress`，Client 角色）

```text
[红线提示条] 只写 environment.d/profile.d；不碰 sshd/hosts/路由/DNS/防火墙
             + 「一键恢复直连」按钮
① 系统出网（整机代理）
   开关（Toggle，需要确认弹窗 = consent）
   当前出口 / 系统代理 URL / 文件格式是否正常 / 有没有 export
   两个"写入文件"与"绝不触碰"说明块
   文件问题清单（红）
   最近一次应用 + 自检结果 + 卡在哪个阶段
   体检按钮 → 检查清单（文件/格式/systemd/git/直连/proxy）
   回滚 / 拒绝记录（时间 + 阶段 + 原因）
② 局域网接入（含 HY2）—— **四内核同一套卡片模板**
   本机 LAN IP · 公网不要暴露
   每个内核一张卡，卡内分两栏：
     ①「局域网代理入口」：当前监听 / 仅本机 or 全部网卡 / 局域网 URL + 复制 + 实测可连
     ②「TUN / 透明代理」：它是什么·影响什么 + address/auto_route/mtu（**没有复制按钮**）
        + sing-box 的配置分发两条链接（`/sub/<token>` 与 `/sub/<token>/tun`，token 掩码）
   非代理口的数量与类型只给一行说明（redirect / dns / tproxy…）
   未开放 → 「开放到局域网」→ 内核没能力时展示建议命令（可复制）
③ 真连测试（proxy-panel 式）
   表格：内核 / 地址 / 协议 / GitHub 通不通 / 延迟 / 卡在哪一步
   「全部测一遍」（后端并发测所有候选）
   行内「选为出口」（SOCKS5 灰色：不给 http_proxy 用）
[被排除的端口] 控制 API / gRPC
```

---

## 5. 测试与"未验证"

- `tests/test_egress_system.py`（45）：文件格式（无 export / 有 export / bash -n）、
  五个失败阶段（本机假 HTTP/SOCKS5 代理覆盖 dns/tcp/proxy/tls/http）、
  写白名单、预检拒绝不落盘、自检失败逐字节回滚、**写坏了也能回滚**、
  救命通道（文件损坏 / 文件被换成目录）、`set_choice` 的 consent/拒绝/回滚/socks5 拒绝。
- `tests/test_lan_tun.py`（20）：三分类（proxy/tun/control）、TUN 恒不给 URL、
  代理口与 TUN 并存、mihomo `tun.enable`、控制口即使真在听也排除、
  分发两条链接（含"没有 tun 变体"与"没有分发服务"两种反向）、TUN 模板用 `ast` 读字面量
  （读不到就不显示，不编造）、只读（文件 sha256 不变）、页面结构（两栏 + TUN 段无 CopyButton）。
- `tests/test_core_card_uniform.py`（14）：四核卡片 `Object.keys` 完全一致、
  `CORE_CARD_FIELDS`/`CORE_CARD_LABELS` 单一来源、节点列一律数字、
  局域网接入解析四核共用、`shortVersion('v2.12.3')==='2.12.3'`（版本列不再一半带 v）、
  徽标随 traits 走（把 singleProtocol 换到 sing-box 上它就显示）、
  页面源码里没有按内核名分支 / 没有 HY2 独占段落。
- `tests/test_egress_lan.py`（28）：LAN IP 只取私网、四内核监听口径
  （mihomo allow-lan 默认 false、sing-box/xray 省略 listen = 0.0.0.0）、
  HY2 卡片契约、`open_to_lan` 的"缺能力就说缺 / 补了能力就真调 / 已开放就短路"、
  页面结构（三块 + consent + 救命命令 + 公网警告）。
- 端到端演练（`/tmp/pcc-egress/e2e-evidence.txt`）：本机起一个临时 CONNECT 隧道代理，
  走完整链路 `apply → 写文件 → 子进程按文件变量自检（真的访问了 GitHub）→ status → doctor → clear`。
  这一步抓到一个单测抓不到的真 bug：`self_test()` 调默认子进程自检时漏传 `timeout`，
  而单测全都注入了 `selftest_fn`，所以之前一直绿。已修 + 补测试钉住参数。
- **未验证**：真机系统级切换（本机与 CC 都禁止真跑）；真实 kctl `client.lan`
  调用（四个内核都还没这个能力）；HY2 客户端在 CC 上安装后的实际监听（当前未安装）。
