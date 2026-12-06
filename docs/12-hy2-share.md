# HY2 单节点分享（配置导出 + 订阅链接）与中继服务端可写

> 版本：PCC 2.1 · 对应内核 `hysteria2-core` 提交 `71f978a` / `45db27f`（`kctl server node export`、
> `kctl server relay server set|show`）。
>
> 三件用户需求：① 单节点分享（M/SB/X 都能连）② ECH 闸门 ③ 中继向导第 1 步可编辑。

## 1. 端点

| 方法 | 路径 | 作用 | 写？ |
|---|---|---|---|
| GET | `/api/client/hysteria2/node/export?node=&format=&host=&reveal=1` | 四类客户端片段 + 分享链接 | 只读 |
| POST | `/api/client/hysteria2/node/export` | 生成/复用**单节点订阅链接**（每种内核一份） | 写分享服务 |
| GET | `/api/client/hysteria2/relay/server` | 中继服务端（`relay-server.conf`）现状 | 只读 |
| POST | `/api/client/hysteria2/relay/server` | 写 `relay-server.conf`（`kctl server relay server set`） | 写文件 |

鉴权：`GET` 走默认 `user` 角色；两个 `POST` 需要 `auth="admin"` + 能力闸门
（导出/订阅 = `nodes.manage`，中继服务端 = `nodes.manage`（server）/ `cores.client.edit`（client））。
能力缺失（老 kctl）→ **409 + reason**，前端置灰并显示原因。

## 2. 导出契约（内核 → PCC → UI）

`kctl server node export --name N --format <hysteria|mihomo|sing-box|xray|share-url|all> [--host H] [--reveal]`

| 格式 | 产物 | 备注 |
|---|---|---|
| `hysteria` | 原生客户端 yaml | `tls.ech` 是 **base64 字符串**；端口跳跃体现在 `server: host:起-止` + `transport.udp.hopInterval` |
| `mihomo` | `proxies:` 片段 | `ports` + `hop-interval` + `ech-opts.config`(base64) |
| `sing-box` | `outbounds` JSON | `server_ports:["起:止"]`（**冒号**）+ `hop_interval` + `tls.ech.config`(**PEM**) |
| `xray` | ❌ 恒 `supported:false` | xray 没有 hysteria2 出站（实测 `unknown config id: hysteria2`） |
| `share-url` | `hysteria2://` URI | 含 `insecure`/`sni`/`alpn`/`obfs`/`upmbps`/`downmbps`/`mport`/`ech` |

PCC **不生成任何片段**：`formats[].config` 是内核原样输出，PCC 只做排序/补标签/脱敏标记透传。

## 3. ECH 闸门（实测口径，不是猜的）

内核实测（v2.12.3 / mihomo 1.19.32 / sing-box 1.14.7 / xray 26.11.9，证据见内核 `docs/ECH-GATE.md`）：

* 节点开 ECH **不是访问控制**：不配 `tls.ech` 的 hysteria/mihomo/sing-box **照样连上**（SNI 明文）；
* 三家都能**真的**用上 ECH（给错的 ECH 配置 → `CRYPTO_ERROR 0x150 (remote): tls: internal error`）；
* xray 没有 hysteria2 出站 → 与 ECH 无关地不可用。

所以 UI 不是"非 hysteria 全灰"，而是：**能带 `tls.ech` 的三张卡给配置 + 打「ECH 已下发」徽标**，
xray 那张置灰并写明原因。这个选择写死在 `Hy2ShareDrawer.tsx`，并用 `tests/test_hy2_share.py`
的 `ExportContractTest.test_ech_clients_surface_per_client_support` 盯住契约。

## 4. 订阅链接（走用户自己的分享服务）

* 内容 = 上面某一格式的**单节点**片段，`provider=hysteria2`、`type=node`、
  `meta={kernel, node, format, source:"kctl-node-export"}`；
* `scope` 恒为 `single-node`（内容就是这一个节点）；
* **幂等**：同节点同格式已发布 → 复用原链接（`created:false`），不重复建；
* 可单独撤销：复用既有 `share.manage` / `/api/shares/live/action`（`revoke`/`regenerate`/`ttl`/`max_uses`）；
* `xray` / `hysteria` 原生：`supported:false` + reason（前者没有 HY2 出站，后者没有订阅机制）——
  **不给假链接**；
* 分享服务不可用（没装 / health 非 200）→ `available:false` + 每个格式一条 reason。

**不要把两种订阅混用**：PCC 的四合一 `/sub/<token>/<内核>` 里，
xray 通道显式丢弃 `hysteria2://`、mihomo/sing-box 通道只读各自项目的产物，
所以**不含** hysteria2-core 建的 HY2 节点。单节点分享必须走本页的分享服务链接。

## 5. 中继服务端（第 1 步从空白变可编辑）

以前第 1 步只读，根因是**内核没有任何命令能写 `relay-server.conf`**（本版之前 relay 只有只读命令）。
现在 `POST /api/client/hysteria2/relay/server` → `kctl server relay server set`：

* 写 `$INSTALL_DIR/relay-server.conf`（面板 `relay_server_info` 直接 source 的同一个文件）；
* 内核先备份到 `/tmp/hy2-relay-server-bak`（失败拒绝写）→ 原子写（0600）→ 内容没变则幂等跳过；
* `--from-node` 由内核抄 `127.0.0.1:首端口` + auth + 证书 SAN，并记 `RS_NODE`（渲染时靠它抄 obfs/ECH/跳跃）；
* **不重启**：响应 `pending_apply:true`，界面必须提示"还要第 3 步应用"。

## 6. 测试

`tests/test_hy2_share.py`（31 项）：argv 契约、脱敏/`--reveal`、四格式与 xray 拒绝、ECH 每客户端支持、
订阅创建/复用/汇总 reason、`scope` 不冒充 all-nodes、中继服务端 show 不回显口令、
`--auth` 在 argv 回显里打码、参数校验零 kctl 调用、能力缺失 409、前端源码契约（两段式开关 +
"请勿公开发布"警示 + 只调内核端点）。
