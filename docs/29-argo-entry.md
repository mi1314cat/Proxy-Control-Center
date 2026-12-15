# Argo 能挂什么（公网入口）与 ENC

> 版本：PCC 2.1 · 对应 R6-C。相关代码：`server/pcc/argo_attach.py`、
> `server/pcc/api_argo.py::entry_options`、`web/src/pages/ArgoWorkspace.tsx`。
> 实测证据：`xray--core` 预置表 + RN 真机（建节点 → `decryption` 落地 → 整树
> `kctl server config validate` 通过）。

## 0. 一句话

Argo 隧道只承载**能过 HTTP 的传输**（ws / httpupgrade / xhttp），所以「哪个内核 ×
哪个协议 × 哪个传输」能挂是**硬判据**，不是"都可以勾、挂了才知道"。
这一页说明判据、为什么 Reality / Hysteria2 永远不行，以及 ENC（ML-KEM）为什么能挂、
但它与回落（fallbacks）为什么互斥。

## 1. 判据只有一份：`argo_attach.WHITELIST`

```
内核        能挂的协议              能挂的传输
xray        vless / vmess / trojan  ws / httpupgrade / xhttp
mihomo      vless / trojan          ws
sing-box    vless / vmess / trojan  ws
hysteria2   ——（UDP/QUIC）          ——
```

外加两条：`security=reality` 不合格；`security` 只允许 `""` / `none` / `tls`。

`GET /api/argo/entry-options` 把这份白名单**和内核自报的字段表**拼成前端能直接渲染的
清单（不复制第二份表）：

```json
{"ok": true, "data": {
  "kernel": [{"id": "xray", "label": "Xray", "protocols": [
    {"id": "vless", "label": "VLESS",
     "transports": ["ws", "httpupgrade", "xhttp"],
     "enc": true, "fallback": true,
     "port": true, "domain": true, "tier": "cdn",
     "options": [
       {"label": "④ CDN 友好 · XHTTP + TLS", "transport": "xhttp",
        "security": "tls", "enc": false, "fallback": true, "params": {"preset": "4"}},
       {"label": "⑤ CDN + ECH + 后量子", "transport": "xhttp",
        "security": "tls", "enc": true, "fallback": false, "params": {"preset": "5"}}]}]}],
  "tunnels": [{"name": "default", "mode": "quick", "domain": "tunnel.example.com",
               "running": true, "routes": 3}],
  "landing": {"running": true, "port": 18080},
  "notes": ["Reality 挂不上：……", "ENC（ML-KEM 会话加密）能挂：……"]}}
```

要点：

* `options[].params` 是**可以直接提交**的 params（原样进 `POST /api/nodes/create`）。
  xray 的 `transport`/`security`/`enh` 是派生字段（只读），"选 xhttp + ENC"落到提交
  参数上就是"选预置 ⑤"——这个映射只有内核知道，所以清单是**读内核字段表算出来的**。
* `options` 里出现过的组合，一定过 `argo_attach.judge()`。页面因此**不可能**列出
  Reality / Hysteria2 / 裸 TCP（数据源上就没有，不是按钮灰了）。
* `tunnels` / `landing` 是真实读数（argo 的隧道列表 + 本机伪装页进程状态），不猜。

## 2. 为什么 Reality 挂不上

Reality 的价值是"跟目标站真握手来伪装 TLS"：握手由**源站**完成。走 Cloudflare 时 TLS
在边缘就终结了（橙云），源站这一侧根本收不到那个 ClientHello —— Reality 整套用不上，
挂上去只会"看起来挂了，其实连不通"。所以 `security=reality` 是硬判据。

## 3. 为什么 Hysteria2 挂不上

Hysteria2 走 **UDP/QUIC**，而 Cloudflare 的 CDN（橙云与 tunnel 都是）**不转发 UDP**。
这不是配置问题，是传输层不支持。同理 tuic、mkcp 这些 UDP 家族一律不行。

裸 TCP / gRPC / h2 也过不了：CDN 只承载 HTTP 语义的流量（ws / httpupgrade / xhttp）。

## 4. ENC（VLESS ML-KEM）为什么**能**挂

R6 更正了一条旧结论（旧代码里 ENC 被当成"直连特性"排除，那是错的）：

* ENC 是 VLESS 协议的**内层**加密（`decryption=mlkem768x25519plus…`），与外层 TLS
  由谁终结**无关**：Cloudflare 终结外层 TLS，源站照样可以再带一层 VLESS 层加密。
* 内核预置表本来就有这一档（`vless|xhttp|tls|⑤ CDN + ECH + 后量子|…|mlkem,ech`）。
* 真机验证：`kctl server node create --proto vless --preset 5 … --no-reload` 成功，
  回执 `effective.enh = "mlkem,ech"`，片段里 `decryption` 真落地，
  `kctl server config validate` 整树通过。

所以 `judge()` 不再因为 ENC 拒绝；`entry-options` 里 xray VLESS 的 `enc=true`。

## 5. ENC 与回落（fallbacks）互斥

内核原文（`xray--core/kctl.sh`）：

```
"fallbacks" can not be used together with "decryption"
```

两样一起填时，回落**不会**写进配置（只回 warnings）——于是"我配了伪装页回落"这句话
是假的。所以：

* `judge()` 对"带 ENC + 带回落"的节点仍判**不合格**，理由用这条互斥（不是"ENC 过不了
  CDN"）；`expected()` / `attach_result()` 会同时看 `fallbacks` 数组、
  老字段 `fallback_dest` / `fallback_port`（它们语义等价）。
* 「新建公网入口」里勾了 ENC 就不提供回落入口，并在开关旁边写明原因；
  需要回落就选**同一传输里不带 ENC 的档位**（xray VLESS XHTTP 的 ④ 就是那一档）。

## 6. 页面上怎么走一遍

`内核与隧道 → Argo 隧道 → 新建公网入口`：

1. 选**内核**（只列白名单里非空的）；
2. 选**协议**（只列这个内核能挂的）；
3. 选**传输**（只列这个内核+协议允许的）；
4. 选隧道（域名来自隧道）/ 填端口（可留空，内核自己挑）/ 需要时勾 ENC；
5. 「创建并挂上」→ `POST /api/nodes/create`（带 `attach_argo: {tunnel, host}`）。

回执如实展示：入口叫什么、端口多少、挂到了哪个域名、那条隧道现在有几条 ingress 路由；
挂不上时**原样**显示 `argo.reason`（例如"Argo 未安装"、"域名对不上"），不写成"失败"。

## 7. 别忘了回源端口

Argo 把公网流量导到隧道的**回源端口**（默认 `127.0.0.1:18080`）。那个口上没人监听
→ 域名一直 502，而面板上一切"正常"。`overview.origin_check` 专门盯这件事；
伪装页没起或端口错位时，页面顶部会直接说。

## 8. Argo 回源 = landing：已登记 path 才反代

**拓扑（不引入 nginx）**：`cloudflared → 127.0.0.1:<landing 端口> → landing`。
landing 对**已登记的非根 path 前缀**流式反代到 `127.0.0.1:<节点端口>`，其余路径
仍走原来的静态伪装页（按 Host / path 选页、默认页，不改、不 404）。

### 8.1 `landing.proxies` 的形状

设置项 `landing.proxies` 是 JSON（复用 settings，无 DB 迁移）：

```json
{
  "/k7Qp2mX9aB3cD4eF": {
    "project": "xray", "node": "xray-vless-xhttp-xxxx",
    "host": "tunnel.example.com",
    "port": 30443, "scheme": "https", "sni": "node.example.com"
  }
}
```

归一化规则全部走 `landing.normalize_bind_path`：

* 必须以 `/` 开头；`/` 永远不登记（留给静态页）；
* 不能含 `..` / `\` / `?` / `#` / `//`；只收 `[A-Za-z0-9._~/-]`，长度 ≤ 63；
* 最长前缀优先，且必须满足路径边界（`/abc` 命中 `/abc`、`/abc/x`，不吃 `/abcd`）；
* **不按 Host 选路**（quick 隧道换域名后规则不失效）；
* 同一 path 只能属于一个节点；与 `landing.paths` 的页面前缀互相包含时拒绝登记。

### 8.2 创建节点时怎么接上

`POST /api/nodes/create` 带 `attach_argo` 时：

1. 内核字段表有 `path` 且用户没填或填了 `/` → 自动补 `/` + 24 位随机 hex
   （同名 path 会同时进节点配置、分享链接与订阅）；
2. 字段表没有 `path` 就不猜，交给创建后读回判断；
3. 创建成功后从 `kctl server nodes` 读回真实的 `path/port/security/sni`
   （读不到时退回本次创建回执 `effective`，再读不到就不登记）；
4. Argo 挂上后登记进 `landing.proxies`，回执给 `argo.landing` 与
   `argo.ready`；path 是 `/`、读不到 path/port、landing 没在跑、
   Argo 回源端口与 landing 不一致时 **`ready=false` + 具体原因**，绝不静默成功。
   `argo.landing` 里只回 `path_sha256`，不回完整 path。

`GET /api/landing/proxies` 是只读清单（admin）：
`{ok, count, proxies: {path: {project,node,host,port,scheme,sni}}, note}`。

### 8.3 安全要求（path 即口令）

* **path 就是客户端入口口令**：等价于凭据，不要截图、贴工单、写公开文档；
* oplog/审计里**不出现完整 path**：节点创建审计把 `path` 记为 `***`，landing 访问日志
  只写脱敏标签 `/~proxy/<sha256 前 16 位>`；
* 上游只允许 `127.0.0.1:<登记端口>`，`landing.proxies` 只能由节点创建流程写入；
  没有"Host → 任意端口"或用户手填 port 的入口；
* 方法白名单 `GET / HEAD / POST / OPTIONS`；`CONNECT` / `TRACE` / 其它方法不反代；
* 请求头过滤逐跳头；拒绝 `Content-Length` 与 `Transfer-Encoding` 同时出现/冲突；
  `CONNECT` 不落地（landing 不是通用代理）；
* 节点自己终结 TLS 时才走 `https`（回环上 `CERT_NONE`），`sni` 取节点元数据，
  缺省用请求 Host；上游失败如实回 **502 / 504 / 503**，不伪装成静态页"未找到"。

安全值（代码里的 `PROXY_*` 常量，改动同步本节）：

| 项 | 值 |
|---|---|
| 向上游建连超时 | `10s` |
| 建连后空闲/长连接 | `3600s`（`_Handler.timeout=15` 只约束静态页，不掐 ws/xhttp） |
| 请求体上限 | `8 MiB`（`Content-Length` 提前拒；chunked 边转边数） |
| 同时代理连接上限 | `64`（满了 503；静态页不受影响） |
| 请求/响应头上限 | `64 KiB` |

### 8.4 回退（Kill Switch）

* **只摘一个节点**：删掉 `landing.proxies` 里对应键（或设置 `{}` 再保存）；该 path
  立即回到静态页解析，landing 无需重启；
* **全量回退**：把 `landing.proxies` 设为 `{}`（空对象/空串）→ 代码走"没有登记表就
  完全走旧路径"；landing 根路径、Host 页面、默认页全部照旧（网站仍在）；
* 不涉及 `argo-project`、cloudflared、nginx 文件；Argo 本来就是 `/` → landing，
  没有需要拆除的 ingress route；
* 代码回退：撤销本次 PCC 的 `landing.py` / `api_install.py` / 测试与本文档改动即可。
