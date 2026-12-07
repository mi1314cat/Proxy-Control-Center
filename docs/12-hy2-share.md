# HY2 单节点分享（配置导出 + 订阅链接）与中继服务端可写

> 版本：PCC 2.1 · 对应内核 `hysteria2-core` 提交 `71f978a` / `45db27f` / `464bef7`（`kctl server node export`、
> `kctl server relay server set|show`；`464bef7` 是 **xray 导出** + 更正「xray 不支持 HY2」的错误结论）。
>
> 三件用户需求：① 单节点分享（M/SB/X 都能连）② ECH 闸门 ③ 中继向导第 1 步可编辑。

## 1. 端点

| 方法 | 路径 | 作用 | 写？ |
|---|---|---|---|
| GET | `/api/client/hysteria2/node/export?node=&format=&host=&reveal=1` | 四类客户端片段 + 分享链接 | 只读 |
| POST | `/api/client/hysteria2/node/export` | 生成/复用**订阅链接**（`scope=single` 单节点 / `scope=all` 全节点） | 写分享服务 |
| GET | `/api/client/hysteria2/relay/server` | 中继服务端（`relay-server.conf`）现状 | 只读 |
| POST | `/api/client/hysteria2/relay/server` | 写 `relay-server.conf`（`kctl server relay server set`） | 写文件 |

鉴权：`GET` 默认 `user` 角色，但 **`reveal=1` 需要管理员**（非 admin → 403，且写审计
`auth.node_export_reveal`，detail 含 project/node/format）；两个 `POST` 需要 `auth="admin"`
+ 能力闸门（导出/订阅 = `nodes.manage`，中继服务端 = `nodes.manage`（server）/
`cores.client.edit`（client））。能力缺失（老 kctl）→ **409 + reason**，前端置灰并显示原因。

**默认脱敏的完整含义**：`masked=true` 时 `formats[].config` 与 `share_url`（含 userinfo 与
`obfs-password`）里的口令都换成前缀；内核若漏脱敏，PCC 会把该口令从整份响应里抹掉并给
`credentials_scrubbed_in`。分享抽屉首帧**不带** `reveal`（默认脱敏），要明文必须用户主动
勾选「显示完整凭据」（管理员，会记录审计）。

## 2. 导出契约（内核 → PCC → UI）

`kctl server node export --name N --format <hysteria|mihomo|sing-box|xray|share-url|all> [--host H] [--reveal]`

> `xray` 这一格以前被判成"不支持"——**那条结论已经作废**：它是把协议名写成 `hysteria2`
> 得出的（Xray 侧协议名是 `hysteria`）。改对之后 CC 真机 xray 26.3.27 直接 204。
> 逐条字段契约与否定实验见内核 `docs/XRAY-HY2-EXPORT.md`。

| 格式 | 产物 | 备注 |
|---|---|---|
| `hysteria` | 原生客户端 yaml | `tls.ech` 是 **base64 字符串**；端口跳跃体现在 `server: host:起-止` + `transport.udp.hopInterval` |
| `mihomo` | `proxies:` 片段 | `ports` + `hop-interval` + `ech-opts.config`(base64) |
| `sing-box` | `outbounds` JSON | `server_ports:["起:止"]`（**冒号**）+ `hop_interval` + `tls.ech.config`(**PEM**) |
| `xray` | **整份客户端配置** | 协议名是 `hysteria`（`version:2`，**不是** hysteria2）；`network/method="hysteria"`；auth 只在 `hysteriaSettings.auth`；带宽 `finalmask.quicParams.brutalUp/brutalDown`（带单位）；端口跳跃 `finalmask.quicParams.udpHop{ports,interval(秒,必填≥5)}`；混淆 `finalmask.udp[{type:salamander}]`；ECH `tlsSettings.echConfigList`。需 xray **≥26.3.27**（CC 真机实测 204） |
| `share-url` | `hysteria2://` URI | 含 `insecure`/`sni`/`alpn`/`obfs`/`upmbps`/`downmbps`/`mport`/`ech` |

PCC **不生成任何片段**：`formats[].config` 是内核原样输出，PCC 只做排序/补标签/脱敏标记透传。

## 3. ECH 闸门（实测口径，不是猜的）

内核实测（v2.12.3 / mihomo 1.19.32 / sing-box 1.14.7 / xray 26.3.27，证据见内核
`docs/ECH-GATE.md` 与 `docs/XRAY-HY2-EXPORT.md`）：

* 节点开 ECH **不是访问控制**：不配 `tls.ech` 的 hysteria/mihomo/sing-box/xray **照样连上**（SNI 明文）；
* 四家都能**真的**用上 ECH（给错的 ECH 配置 → `CRYPTO_ERROR 0x150`）；
* **xray 也支持 ECH**（字段 `tlsSettings.echConfigList`）：填假值 → `CRYPTO_ERROR 0x150 malformed ECHConfigList`，填真值 → 204。

所以 UI 不是"非 hysteria 全灰"，而是：**能带 `tls.ech` 的卡都给配置 + 打「ECH 已下发」徽标**
（当前四张都能）。这个选择写死在 `Hy2ShareDrawer.tsx`，并用 `tests/test_hy2_share.py`
的 `ExportContractTest.test_ech_clients_surface_per_client_support` 盯住契约。

## 4. 订阅链接（走用户自己的分享服务）

* 内容 = 上面某一格式的**单节点**片段，`provider=hysteria2`、`type=node`、
  `meta={kernel, node, format, source:"kctl-node-export"}`；
* `scope` 恒为 `single-node`（内容就是这一个节点）；
* **幂等**：同节点同格式已发布 → 复用原链接（`created:false`），不重复建；
* **`ttl_hours` / `max_uses` 必填且必须 > 0**（1h/24h/7d × 10/100 次预设）：`/share/<token>`
  是**无认证**的，0/0 等于发布一条永不过期、无限次可取的节点口令 → 后端直接 400；
* 可单独撤销：复用既有 `share.manage` / `/api/shares/live/action`（`revoke`/`regenerate`/`ttl`/`max_uses`）；
* `xray` / `hysteria` 原生：`supported:false` + reason（xray 核心没有订阅/URL 拉取机制，
  hysteria 原生只认配置文件/链接）——**不给假链接**；
* 分享服务不可用（没装 / health 非 200）→ `available:false` + 每个格式一条 reason。

### 4.1 范围：单节点 / 全节点

`POST` 的 body 带 `scope`：

| scope | 内容 | 支持格式 |
|---|---|---|
| `single`（默认） | 这一个节点的片段，`scope:"single-node"` | mihomo / sing-box（xray/hysteria 如实不给） |
| `all` | **本机全部节点**聚合，`scope:"all-nodes"`，分享 meta 的 `node` 标记为 `all-nodes` | **只有 mihomo / sing-box** |

`all` 的实现是"逐节点 `server node export` + **只拼接**"（PCC 不生成代理配置）：

* mihomo：每份导出丢掉 `proxies:` 头行、保留缩进条目，最后只写**一个**顶层 `proxies:`
  （两个顶层 `proxies:` 会让 YAML 非法/后者覆盖前者）；
* sing-box：把各节点的 `outbounds[]` 合并进一个数组；**tag 必须唯一**，撞车直接
  `supported:false + reason`（不给"看起来像"的假配置）；
* hysteria / xray：`supported:false + reason`（一个没有订阅机制，一个是整份客户端配置，拼起来没意义）；
* 幂等：全节点同格式已发布 → 复用（`created:false`）；**节点增删后要撤销再重新生成**（内容不会自动更新）。

**不要把两种订阅混用**：PCC 的四合一 `/sub/<token>/<内核>` 里，
xray 通道显式丢弃 `hysteria2://`、mihomo/sing-box 通道只读各自项目的产物，
所以**不含** hysteria2-core 建的 HY2 节点。单节点分享必须走本页的分享服务链接。

## 5. 中继服务端（第 1 步从空白变可编辑）

以前第 1 步只读，根因是**内核没有任何命令能写 `relay-server.conf`**（本版之前 relay 只有只读命令）。
现在 `POST /api/client/hysteria2/relay/server` → `kctl server relay server set`：

* 写 `$INSTALL_DIR/relay-server.conf`（面板 `relay_server_info` 直接 source 的同一个文件）；
* 内核先备份到 `/tmp/hy2-relay-server-bak`（失败拒绝写）→ 原子写（0600）→ 内容没变则幂等跳过；
* `--from-node` 由内核抄 `127.0.0.1:首端口` + auth + 证书 SAN，并记 `RS_NODE`（渲染时靠它抄 obfs/ECH/跳跃）；
* **不重启**：界面必须提示"还要第 3 步应用"；`pending_apply` 不再是常量 —— 内核给了就透传
  （`pending_apply_source=kernel`），没给就按 `relay-server.conf` / `relay.conf` 与
  `client-relay.yaml` 的时间戳比较（`source_newer` / `target_missing` 等），比较不了才保守取 true。
* 第 1 步的状态**只认 `relay server show`**（`present/addr/auth_set/sni`）；`relay list` 的
  server 块在文件不存在时会回退到本机 default 节点（`source=local_default`），不能当真相；
  两者冲突时以 show 为准，差异写进 `wizard.notes` / `server_conflict`。第 1 步的文案指回
  本页表单（"在下方表单修改并保存，再点应用生效"），终端面板 `2 → 9 → 5` 只作为备选。

## 6. 测试

`tests/test_hy2_share.py`（31 项）：argv 契约、脱敏/`--reveal`、四格式与 xray 拒绝、ECH 每客户端支持、
订阅创建/复用/汇总 reason、中继服务端 show 不回显口令、`--auth` 在 argv 回显里打码、
参数校验零 kctl 调用、能力缺失 409、前端源码契约（只调内核端点 + "请勿公开发布"警示）。

`tests/test_hy2_share_two_step.py`（18 项，2026-12 分享抽屉简化）：两步流程（`第 1 步 / 2` /
`第 2 步 / 2` + `← 改选择`）、第一步只问「分享给谁 + 范围」、其余进「高级选项」折叠区（默认
`24h / 10 次 / 脱敏 / host 自动`）、一行"这串包含凭据，别外发"、ECH 徽标与 xray 版本提示保留；
后端 `scope=all`：逐节点导出、mihomo 单顶层 `proxies:`、sing-box outbounds 合并 + tag 唯一、
hysteria/xray 如实不给、幂等复用、坏 scope → 400 且零 kctl 调用。
