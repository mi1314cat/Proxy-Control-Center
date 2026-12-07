# 中继到底在做什么：两套认证，客户端只填一次

> 用户真实场景（原话整理）：
> ```
> CC（客户端）──HY2 隧道──> RN（中继服务端）───> 目标服务器:某端口（该端口本身是一个 HY2 节点）
> ```
> 他的问题：**"这里面有两套密码和认证，客户端这边怎么配置？"**
>
> 本文的每条结论都不是推出来的：**配着一份真实内核实现**（`hy2-panel-b.sh:relay_render_client_config`
> + `kctl.sh server relay ...`）和**RN 真机的只读探测输出**逐条核对过，证据见 §7。

---

## 1. 一句话结论

> **中继只搬 TCP/UDP 字节流。整条链路上只有一个 `auth:` —— 就是 CC 连 RN 那一次（隧道认证）。
> 目标服务自己的认证不会被中继"代填"，也用不到：它等你真正用那个本地端口时才由你的应用提供。**

所以"两套认证"是**两个层次**，不是"要配对填两次"：客户端**只在最外层配一次**隧道认证，
内层（目标）的账号密码由最终使用那个本地端口的应用自己提供。

## 1.1 PCC 首屏只问三件事（生成的是**转发配置**，不是新节点）

用户原话（第 2 次提问，说明上一版还是没讲清）：

> "我在我的感觉中，就是选一个节点，然后再选择一个 IP 和端口；或者我直接丢给你一个节点
> （把另一个服务器的节点信息放进去），你也可以帮我；我也可以选择 IP 和端口。
> 它是不是会生成一个新的客户端配置？我是不是还要有，就相当于多了一个新的节点？"

**先回答那个疑问：不是给客户端 App 新增一个节点。** PCC 生成的是**一份转发客户端配置**
（`client-relay.yaml`）—— 它不是新增节点，而是一个独立的转发进程：

```
你的电脑                                    RN（HY2 服务端）
  应用 ──► 127.0.0.1:<本机端口> ──隧道──► 去连 <目标 host:port>
            由 hysteria 客户端进程转发
```

* 它在你电脑上开**一个本地端口**，把流量经隧道送到远端目标；
* **客户端 App 里不会多出一个节点** —— 多的只是这一个本地端口（一个独立的转发进程）；
* 所以"我是不是多了一个节点"的答案是：**不是**，你多的是一个本地入口。

首屏（默认展开的）就只有三件事，别的全在「高级（默认折叠）」里：

| # | 问什么 | 怎么填 | 数据来源 |
|---|---|---|---|
| ① | **用哪个节点连出去** | 下拉选（显示 节点名 + 地址 + ECH / obfs 标记） | `kctl server nodes --json`（只读） |
| ② | **要访问的地址** | `host:port`（**服务端视角**），或**直接粘贴一个节点链接** | 用户输入 / 链接解析 |
| ③ | **本机端口** | 默认自动挑一个空闲端口，可以改 | `kctl server ports free --count 1`（只读探测，不是 bind） |

点「生成」后拿到的东西（**只读**，不写任何文件、不重启任何服务）：

* `client-relay.yaml`（可复制 / 可下载）：**隧道那一半原样来自** `kctl server node export
  --format hysteria`（`server` / `auth` / `tls.sni` / `tls.ech` / `obfs` / `hopInterval`），
  PCC 只在末尾**追加**一段 `tcpForwarding` / `udpForwarding`；
* 一句人话结论：**在你电脑上运行它，然后访问 `127.0.0.1:<本机端口>` 就等于访问 `<目标>`**；
* 运行命令：`hysteria client -c client-relay.yaml`；
* 默认**脱敏**（auth / obfs 只显示前缀）：要能直接跑，勾「包含完整凭据」= 管理员操作 + 写审计
  （`--reveal`）。这份文件含节点口令，等同于密码，别外发。

### ② 的两个输入口（粘贴解析规则，逐条写死）

| 你粘贴的东西 | 解析结果 | 说明 |
|---|---|---|
| `hysteria2://auth@1.2.3.4:59860/?sni=…&obfs=salamander#name` | `1.2.3.4:59860` | userinfo / path / query / fragment 全部忽略 |
| `hysteria2://auth@1.2.3.4/?mport=59860-59875` | `1.2.3.4:59860` | 端口跳跃取**区间第一个** |
| `socks5://user:pass@10.0.0.6:1080` | `10.0.0.6:1080` | socks5 / socks5h / socks 都认 |
| `127.0.0.1:22` / `[::1]:443` | 原样 | 直接写 `host:port`（IPv6 用方括号） |
| `https://example.com/x` | **拒绝** | `只认 hysteria2:// 或 socks5://`（这里要的是中继目标，不是网页） |
| `hysteria2://auth@host`（没端口） | **拒绝** | 没有端口就没法确定要转发到哪 |
| `host:70000` | **拒绝** | 端口要 1-65535 |

解析失败一律**给出具体原因**，绝不猜一个地址出来；链接里的 auth / SNI / obfs **用不到**
（中继只搬字节流，不解析对面的认证）。

### 真正下发到本机（会重启）仍然在「高级」里

首屏的「生成」**只读**。要把映射真正写进本机的中继客户端（`hysteria-relayclient.service`），
展开「高级（默认折叠）」：那里才是三步 —— 中继服务端（`relay-server.conf`）→ 映射表
（多映射 / UDP / 端口跳跃）→ 应用（`kctl server relay apply`，唯一会重启的一步，失败自动回滚）。

| # | 认证 | 谁在验 | 配在哪 | PCC 上的位置 |
|---|---|---|---|---|
| ① | **隧道认证**：CC → RN 的那个 HY2 节点自己的 `auth` / `obfs` / `ECH` / `SNI` | RN 上的 hysteria 服务端 | `relay-server.conf`（一份） | 「中继与分流」**第 1 步**（可点「从我的节点导入」自动抄） |
| ② | **目标认证**：目标端口上的服务（如果它本身也是 HY2 / socks 代理）自己的账号密码 | 目标服务自己 | **不在中继里** | **不填**（见 §3） |

## 2. 数据怎么走（三段）

```
   ┌──────────── CC（你的电脑）────────────┐        ┌──────────── RN（中继服务端）────────────┐
   │                                        │        │                                          │
   │  应用（浏览器/psql/…）                 │        │   hysteria 服务端（监听 UDP 59860-59875）│
   │      │ 连 127.0.0.1:18080               │        │        ▲                                 │
   │      ▼                                 │        │        │ ① 隧道认证（auth/obfs/ECH/SNI） │
   │  hysteria-relayclient.service          │        │        │                                 │
   │    tcpForwarding:                      │  HY2   │        │                                 │
   │      listen: 127.0.0.1:18080  ─────────┼─隧道──▶│  服务端替客户端去连 remote                │
   │      remote: 127.0.0.1:10000  ─────────┼───────▶│        │                                 │
   │                                        │        │        ▼                                 │
   │  （同一个进程还自带 socks5:1080）       │        │   目标 127.0.0.1:10000 = 另一个 HY2 节点  │
   └────────────────────────────────────────┘        │        │ ② 目标自己的认证（如果它要）    │
                                                     │        ▼                                 │
                                                     │   目标服务自己的 auth                    │
                                                     └──────────────────────────────────────────┘
```

关键点：**`remote` 是"从 RN 看"的地址**。`127.0.0.1:10000` 指 RN 自己机器上的 10000
（也就是那个"本身是 HY2 节点"的端口）；`10.0.0.6:443` 指 RN 内网里的另一台机器。

## 3. 客户端到底填什么（逐字段，两个真实例子）

PCC 第 2 步的「用我的场景生成配置」就是按这张表算的；它**只往表单里填值，不写文件**
（写文件仍然是 `kctl server relay mapping add`，生效仍然要走第 3 步「应用」）。

### 例子 A：目标是 RN 本机上的那个 HY2 节点（端口 10000）

| 字段 | 填什么 | 为什么 |
|---|---|---|
| 协议 | `tcp` | 中继的 `tcpForwarding` 搬的是 TCP 字节流；HY2 自己走 UDP 是**隧道**的事，不影响这里 |
| 本地端口 | `10000`（或任意 ≥1024 的空闲端口） | CC 上监听，本机没被占用即可；`kctl server relay mapping add` 会先探测冲突 |
| 远端地址 | `127.0.0.1:10000` | **RN 视角**的回环；不是 CC 的 127.0.0.1 |
| 隧道认证（第 1 步） | 从节点导入 → `127.0.0.1:59860` + auth + SNI | 只配这一次 |
| 目标的账号密码 | **不填** | 中继不解析它；你连接 `127.0.0.1:10000` 时，由你的 HY2 客户端自己填 |

### 例子 B：目标是 RN 内网里另一台机器上的服务

| 字段 | 填什么 |
|---|---|
| 协议 | `tcp`（网页/面板/SSH/数据库）或 `udp`（DNS/游戏/QUIC） |
| 本地端口 | `18080` |
| 远端地址 | `10.0.0.6:80`（**RN 能直连的内网 IP**，不是 CC 的内网） |
| 目标的账号密码 | 不填；用本地端口时由应用自己填 |

### 生成出来的配置长什么样（内核 `relay_render_client_config` 的真实形状）

```yaml
server: 127.0.0.1:59860      # = relay-server.conf 的 RS_ADDR（隧道入口）
auth: <隧道认证>             # ★ 整份配置里只有这一个 auth
tls:
  sni: <证书域名>            # 必须等于证书 SAN，否则 QUIC 握手直接失败
  insecure: true             # 中继模板写死（已知降级）
socks5:
  listen: 127.0.0.1:1080     # 顺带给的本地 socks5（也走同一条隧道）
tcpForwarding:
  - listen: 127.0.0.1:10000  # CC 上监听
    remote: 127.0.0.1:10000  # RN 视角的目标
udpForwarding: []
```

## 4. 为什么"目标认证不用在中继里填"（三条硬证据，不是推理）

1. **官方客户端配置里没有那个字段**：hysteria 2 的 `tcpForwarding` 条目只有
   `listen` / `remote`，`udpForwarding` 只有多一个 `timeout` —— 没有任何目标凭据字段
   （[Full Client Config](https://v2.hysteria.network/docs/advanced/Full-Client-Config/)）。
2. **内核生成的配置只有一个 `auth:`**：`hy2-panel-b.sh` 的 `relay_render_client_config()`
   写的 yaml 全文只有一个顶层 `auth: $RS_AUTH`（隧道认证），之后就是 `tcpForwarding` /
   `udpForwarding` 的 listen/remote 列表（`hy2-panel-b.sh:3707-3746`（auth 在 3707，两个 forwarding 在 3726/3737））。
3. **转发语义就是"搬字节"**：中继客户端把本地端口上收到的连接，经隧道交给服务端，
   服务端再去连 `remote`，两端之间只是字节流 —— 所以目标服务看到的是**一个新的连接**，
   认证发生在目标服务和"你那个应用"之间，跟中继无关。

## 5. UDP 目标：能配，但要如实说清成功率

- HY2 的**隧道**永远跑在 QUIC/UDP 上，这和"被中继的目标是 TCP 还是 UDP"是两件事。
- 目标是 UDP → 用 `udpForwarding`：内核按 `timeout: 20s` 回收会话（hysteria 默认 60s，内核模板写 20s）。
- **UDP 无连接**，所以 `kctl server relay probe --proto udp` 只能证明"去程包已发出"
  （`evidence=udp_sent_only`，`reachable=null`），**不等于通**；RN 真机输出见 §7。
- **需要目标侧配合，成功率取决于链路**：目标必须真的在监听、路径上不能丢 UDP、会话不能太长。
  长 UDP 会话（视频/游戏）可能被 20s 空闲回收。要判断真通没通，只能用真实应用跑一次。

## 6. PCC 上对应的位置

| 你要做的事 | PCC 哪里 |
|---|---|
| **最省事：选节点 → 填目标 → 生成本机端口** | 「中继与分流」**首屏三件事** → 「生成」→ 下载 `client-relay.yaml`（只读，不重启） |
| 配隧道认证（①） | 「中继与分流」→ 高级 → 第 1 步：填地址/认证/SNI，或「从我的节点导入」 |
| 生成映射（本地端口 + 远端地址 + 协议） | 第 2 步 → **「用我的场景生成配置」**：回答 3 个问题（目标在哪个网段可达 / 目标端口什么协议 / 目标本身要不要认证）→ 给出 `本地端口` 与 `远端地址` → 「填入下面的表单」 |
| 让映射生效 | 第 3 步「应用」（唯一会重启中继客户端的一步；失败自动回滚） |
| 目标自己的账号密码 | **不在这里**：用本地端口时由你的应用填 |

## 7. 三个最常见的错误

1. **远端填成"自己视角"的地址**（最高频）
   - 错：目标是 CC 内网的 `192.0.2.50:8080`，就填 `192.0.2.50:8080`。
   - 为什么错：RN 看不到 CC 的内网；它去连 `192.0.2.50` 连的是**RN 自己的内网**。
   - 对：填 RN 视角的地址（`127.0.0.1:<RN 本机端口>` 或 RN 内网 IP）。
2. **忘了放行本机防火墙 / 端口被占**
   - 映射"加成功"不等于"能用"：本地端口要能被监听（`mapping add` 会先探测冲突，被占直接 CONFLICT），
     而本地端口本身是**在 CC 上**监听 —— CC 的防火墙如果拦了它，本机应用连不上。
   - 目标侧同理：目标服务只监听 `127.0.0.1`，而你在 `remote` 里写了它的公网 IP，也连不上。
   - 若本机都放行了、公网仍不可达，再检查服务器服务商控制台上的入站规则（云安全组 / NAT 网关）：
     那是主机之外的策略，PCC 看不到也改不到，需要你自己确认（PCC 界面不再反复提示这一层）。
3. **以为中继会"代填"目标认证**
   - 错：目标本身是个 HY2/socks 代理，就把目标的账号密码填到中继服务端（第 1 步）里。
   - 为什么错：第 1 步的 auth 是**隧道认证**；中继不解析目标的认证，多填的那份只会把隧道认证改错，
     结果隧道都连不上（日志里没有 `connected to server`）。
   - 对：中继里只配隧道认证；目标的账号密码留给你连本地端口时用的那个应用。

## 8. 验证依据（本机没有起任何服务）

在 RN（`198.51.100.10`）上只用**只读**命令跑了一次（没有 `relay apply`、没有起服务）：

```bash
cd /root/catmi/hy2
./kctl.sh server relay probe --host 127.0.0.1 --port 443 --proto tcp --json
# → ok:true evidence=tcp_connect_ok reachable:true   （本机 TCP 真连成功）
./kctl.sh server relay probe --host 127.0.0.1 --port 59860 --proto udp --json
# → ok:true evidence=udp_sent_only reachable:null      （UDP 只证明去程）
./kctl.sh server relay list --json
# → relay.present=false count=0；server.source=local_default；client_config.present=false
./kctl.sh server relay mapping list --json
# → mappings=[] applied_count=0 pending_apply=false
./kctl.sh server shunt show --name rnhy2-1 --json
# → listen=":59860-59875" mode=direct shunted=false acl.present=false
#    （字段形状与 PCC「出站与分流」用的是同一份：acl/outbounds/mode/shunted）
```

配置形状的依据（源码，只读）：

- `hy2-panel-b.sh:relay_render_client_config()` —— 生成的 yaml 依次是
  `server` / `auth`（唯一一份）/ `tls.sni+insecure(+pinSHA256,+ech)` / `obfs` /
  `transport.udp.hopInterval` / `socks5.listen` / `tcpForwarding[]` / `udpForwarding[]`。
- `kctl.sh` 的 `server.relay.probe` / `server.relay.mapping.*` 契约（`--json` 输出字段同 §8 的真机输出）。

## 9. 命令速查（与当前 `kctl.sh` 一致，逐条 grep 核对过）

```bash
kctl server relay probe --host H --port P [--proto tcp|udp] [--json]   # 只读探测（UDP 仅去程）
kctl server relay mapping list [--json]
kctl server relay mapping add --local 18080 --remote 127.0.0.1:10000 --proto tcp
kctl server relay mapping remove --index 1        # 或 --local 18080
kctl server relay apply                            # ← 唯一会重启中继客户端的一步
kctl server relay server show --json               # relay-server.conf（认证只回 auth_set）
kctl server relay server set --from-node rnhy2-1   # 抄本机节点的地址/认证/证书 SAN
kctl server node export --name N --format hysteria [--reveal]  # 只读：生成配置的隧道那一半
kctl server ports free --count 1 --min 10000 --max 65000 --proto both  # 只读：挑一个空闲端口
```

- 增删映射**不重启**；只有 `apply` 会重启（失败自动回滚，0 条映射时 apply = 停止并 disable）。
- `relay-server.conf` 改完也**不会自动生效**：要再 `apply` 一次。
- 中继客户端是**独立单元**（`hysteria-relayclient.service`），和普通客户端互不影响。

## 10. 相关文档

- 中继的字段级说明与内核能力：`kernel-projects/hysteria2-core/docs/FEATURES.zh.md` §3.14 / §3.15
- 分享/导出：`docs/12-hy2-share.md`
- 体检（哪一项坏了先修哪个）：`docs/13-hy2-doctor.md`
