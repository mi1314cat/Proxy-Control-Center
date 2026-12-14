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
