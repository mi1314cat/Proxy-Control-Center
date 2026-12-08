# 四内核协议与 CDN 配置盘点（现场只读）

> **2026-12-08 下午更新（修复后复测）**：下面 §0–§3 是当天上午的**只读快照**，其中
> 两条"配置问题"已经修好，读本文时以本节为准：
>
> | 上午的问题 | 现状 | 怎么修的 | 证据 |
> |---|---|---|---|
> | mihomo 9 条 TLS 监听没起来（SAFE_PATHS 拒绝外部证书） | **已修**，18/18 监听 | mihomo 内核单元渲染加 `Environment=SAFE_PATHS=<conf>:<证书库>`（`src/core_install.sh`，可用 `MIHOMO_SAFE_PATHS` 覆盖），RN 上按同内容应用并重启 | 16 TCP + 2 UDP；20005–20010/20013 逐一 `openssl s_client` 握手成功；20011/20012 为 TUIC/Hysteria2 的 UDP |
> | nginx 4 个残留回源块 → 502 | **已清** | 按 `# >>> xray-core BEGIN/END` 标记删 4 块，保留活的 25504 块；`nginx -t` + reload | 配置里 4 个端口 0 处残留；25504/45136/30029/53783 仍在监听；reload 后无新的 connection refused |
> | mihomo 3 条带 "CDN" 的节点名不副实 | **仍在**（改名或补 nginx 回源二选一，需产品决定） | — | 见 §3.2 |
>
> 未验证：公网 CDN 那一跳的端到端（需要真实客户端）。

数据来源：RN 真机 `2026-12-08T10:0x UTC` 一次只读扫描，脚本
`scripts/inventory_protocols.py`（`python3 scripts/inventory_protocols.py --pretty`）。
**只读**：没有写任何内核配置、没有 reload/restart 任何服务、没有碰防火墙。

## 0. 一句话结论

- **实际生成的协议条目 42 条**：xray 7 / sing-box 15 / mihomo 18 / hysteria2 2
  （hysteria2 里 1 条是 `/etc/hysteria/config.yaml` 样例，不是真节点）。
- **mihomo 复核 = 18**（`config.yaml` 18 条 listeners；`config.d/` 18 个分片与它同名单，
  去重后仍是 18）。上次的 52 是"两边相加 + 幻影"，已不复现。
- **真在工作的 CDN 前置只有 4 条**：xray 1 条（`vless+xhttp`，TLS 在 nginx 终止）、
  sing-box 3 条（`*-TLS-CDN`，ws+TLS 只监听回环 + nginx 三条回源路径都活着）。
- **判为"配置有问题"的 3 类**（全部只读发现，未修）：
  1. **mihomo 9 个 TLS 监听全部没起来**（证书路径被 mihomo 的 SAFE_PATHS 拒绝）；
  2. **nginx 有 4 个残留回源块指向已删除节点的端口**（31827/31830/31831/31833）→ 502；
  3. **mihomo 3 条名字带 CDN 的节点其实不是 CDN 前置**（监听 0.0.0.0、nginx 无回源）。
- hysteria2 两个节点均**未启动**（`hysteria-server.service` / `@pcc-hy2` 都是
  disabled+inactive）—— 这是"建完不自动启动"的设计结果，不是配置错误。

## 1. 逐内核统计（实际生成的条目）

| 内核 | 条目 | 文件 | 协议分布 | 传输分布 | 安全 |
|---|---|---|---|---|---|
| xray | 7 | `conf/*.json` 7 个 | vless×4、trojan×1、shadowsocks×1、hysteria×1 | xhttp×3、tcp×2、hysteria(QUIC)×1、ss×1 | reality×4、tls×2、none×1 |
| sing-box | 15 | `config/*.json` 14 个（shadowtls-01 里有 2 个 inbound） | anytls×2、shadowsocks×2、trojan×2、vless×2、vmess×2、hysteria2/naive/shadowtls/snell/tuic 各 1 | ws×5、tcp×9、quic×1 | tls×8、reality×4、none×4 |
| mihomo | 18 | `conf/config.yaml`（`conf/config.d/` 18 个分片与它同名单，**去重后还是 18**） | vless×7、trojan×4、snell×2、anytls/hysteria2/mieru/sudoku/tuic 各 1 | ws×3、xhttp×3、grpc×2、tcp×10 | tls×9、reality×5、none×4 |
| hysteria2 | 2 | `/etc/hysteria/*.yaml` | hysteria2×2（`config.yaml` 是样例：`# listen: :443` 被注释、acme 域名是 `your.domain.net`） | quic | TLS（QUIC） |

读法（按任务要求）：xray 从 `inbounds[].protocol/tag/port/streamSettings.{network,security}`、
sing-box 从 `inbounds[].{type,tag,listen_port,transport,tls}`、mihomo 从 `listeners[]`
（`type`/`port`/`ws-path`/`xhttp-config`/`grpc-service-name`/`reality-config`/`certificate`）、
hysteria2 从 `listen`/`tls`/`obfs`/`auth`。

## 2. 总表（42 条，逐条）

判定列含义：

- **监听?** = `ss -H -ltn` / `ss -H -lun` 里真的有这个端口（TCP 或 UDP 任一）。
- **CDN 前置** = 监听在回环 `127.0.0.1`/`::1`（外部无法直连）**且**（nginx 有指向它的回源
  location，或 ws/grpc/xhttp + TLS/REALITY）。监听 `0.0.0.0`/`::` 的一律不算。
- **CDN 反代** = nginx 里 `proxy_pass`/`grpc_pass` 到该端口的 location；✅ = 该端口在监听，
  ❌ = 端口没人听（访问该路径必然 502）。

| 内核 | 节点/标签 | 协议 | 传输 | 安全 | 端口 | 监听? | CDN 前置 | CDN 反代（路径→回源端口） |
|---|---|---|---|---|---|---|---|---|
| xray | `REALITY-01` | vless | tcp | reality | 25500 | ✅ | — | — |
| xray | `TROJAN-01` | trojan | tcp | reality | 25501 | ✅ | — | — |
| xray | `SS2022-01` | shadowsocks | tcp | none | 25502 | ✅ | — | — |
| xray | `hysteria-01` | hysteria | hysteria | tls | 25503 | ✅ | — | — |
| xray | `vless-xhttp-tls-25504` | vless | xhttp | none（TLS 在 nginx 终止） | 25504 | ✅ | ✅ | `/2375aa80957a`→25504 ✅ |
| xray | `vless-xhttp-reality-25505` | vless | xhttp | reality | 25505 | ✅ | — | — |
| xray | `vless-xhttp-reality-25506` | vless | xhttp | reality | 25506 | ✅ | — | — |
| sing-box | `shadowtls01-TLS` | shadowtls | tcp | none | 14527 | ✅ | — | — |
| sing-box | `shadowtls01-TLSinner` | shadowsocks | tcp | none | 14528 | ✅ | — | — |
| sing-box | `reality01-REALITY` | vless | tcp | REALITY | 30026 | ✅ | — | — |
| sing-box | `hysteria201-TLS` | hysteria2 | quic | tls | 30027 | ✅ | — | — |
| sing-box | `anytls01-TLS` | anytls | tcp | tls | 30028 | ✅ | — | — |
| sing-box | `vless01-TLS-CDN` | vless | ws | tls | 30029 | ✅ | ✅ | `/3c9a31bb`→30029 ✅ |
| sing-box | `shadowsocks01-plain` | shadowsocks | tcp | none | 30030 | ✅ | — | — |
| sing-box | `tuic01-TLS` | tuic | quic | tls | 30031 | ✅ | — | — |
| sing-box | `snell01-plain` | snell | tcp | none | 32440 | ✅ | — | — |
| sing-box | `anytls02-REALITY` | anytls | tcp | REALITY | 41445 | ✅ | — | — |
| sing-box | `trojan01-TLS-CDN` | trojan | ws | tls | 45136 | ✅ | ✅ | `/7ad7094a`→45136 ✅ |
| sing-box | `trojan02-REALITY` | trojan | ws | REALITY | 48975 | ✅ | — | — |
| sing-box | `vmess02-REALITY` | vmess | ws | REALITY | 51197 | ✅ | — | — |
| sing-box | `vmess01-TLS-CDN` | vmess | ws | tls | 53783 | ✅ | ✅ | `/ee98e47c`→53783 ✅ |
| sing-box | `naive01-TLS` | naive | tcp | tls | 59180 | ✅ | — | — |
| mihomo | `M-VLESS01-REALITY` | vless | tcp | REALITY | 20000 | ✅ | — | — |
| mihomo | `M-VLESS02-REALITY-gRPC` | vless | grpc | REALITY | 20001 | ✅ | — | — |
| mihomo | `M-VLESS03-REALITY-XHTTP` | vless | xhttp | REALITY | 20002 | ✅ | — | — |
| mihomo | `M-Trojan01-REALITY` | trojan | tcp | REALITY | 20003 | ✅ | — | — |
| mihomo | `M-Trojan02-REALITY-gRPC` | trojan | grpc | REALITY | 20004 | ✅ | — | — |
| mihomo | `M-Trojan03-TLS` | trojan | tcp | tls | 20005 | ❌ | — | — |
| mihomo | `M-VLESS01-TLS-WS` | vless | ws | tls | 20006 | ❌ | — | — |
| mihomo | `M-VLESS02-TLS-XHTTP` | vless | xhttp | tls | 20007 | ❌ | — | — |
| mihomo | `M-VLESS03-TLS-XHTTP-CDN` | vless | xhttp | tls | 20008 | ❌ | — | — |
| mihomo | `M-VLESS04-CDN-WS` | vless | ws | tls | 20009 | ❌ | — | — |
| mihomo | `M-Trojan04-CDN-WS` | trojan | ws | tls | 20010 | ❌ | — | — |
| mihomo | `M-Hysteria201-TLS` | hysteria2 | tcp | tls | 20011 | ❌ | — | — |
| mihomo | `M-TUIC01-TLS` | tuic | tcp | tls | 20012 | ❌ | — | — |
| mihomo | `M-AnyTLS01-TLS` | anytls | tcp | tls | 20013 | ❌ | — | — |
| mihomo | `M-Snell01-plain` | snell | tcp | none | 20014 | ✅ | — | — |
| mihomo | `M-Snell02-plain-v6` | snell | tcp | none | 20015 | ✅ | — | — |
| mihomo | `M-Mieru01-plain` | mieru | tcp | none | 20016 | ✅ | — | — |
| mihomo | `M-Sudoku01-plain` | sudoku | tcp | none | 20017 | ✅ | — | — |
| hysteria2 | `config` | hysteria2 | quic | TLS（QUIC） | — | ❌ | — | — |
| hysteria2 | `pcc-hy2` | hysteria2 | quic | TLS（QUIC） | 30000 | ❌ | — | — |

## 3. CDN 这一块到底对不对

### 3.1 真的能走 CDN 的 4 条（依据：端口在回环上 + nginx 有回源 + 路径不 502）

| 内核 | 节点 | 回环端口 | nginx 回源路径 | 实测 `https://node-b.example.com<path>` |
|---|---|---|---|---|
| xray | `vless-xhttp-tls-25504` | 127.0.0.1:25504 | `/2375aa80957a`（`grpc_pass`） | 404（xhttp 对非 xhttp 请求的正常应答，**不是 502**） |
| sing-box | `vless01-TLS-CDN` | 127.0.0.1:30029 | `/3c9a31bb`（ws） | 400（缺 Upgrade 头，正常） |
| sing-box | `trojan01-TLS-CDN` | 127.0.0.1:45136 | `/7ad7094a`（ws） | 400（正常） |
| sing-box | `vmess01-TLS-CDN` | 127.0.0.1:53783 | `/ee98e47c`（ws） | 400（正常） |

这三条 sing-box CDN 节点是 SB-Panel 自动生成的那段（`# >>> SB-Panel CDN BEGIN`），
配置形态正确：`listen: 127.0.0.1` + `ws` + 自带 TLS 证书，回源走 `https://127.0.0.1:<port>`。

### 3.2 nginx 里有 4 个"死回源块" → 502（明确的配置问题）

| nginx location | 回源 | 端口在听? | 实测 |
|---|---|---|---|
| `/7dbfe6ba3fad` | `grpc://127.0.0.1:31827` | ❌ | 502 |
| `/cdn-cdn-31830` | `grpc://127.0.0.1:31830` | ❌ | 502 |
| `/cdn-reality-31831` | `grpc://127.0.0.1:31831` | ❌ | 502 |
| `/reality-cdn-31833` | `grpc://127.0.0.1:31833` | ❌ | 502 |

证据链：nginx 配置里这四段是 `# >>> xray-core BEGIN/END node-b.example.com|<path> >>>` 自动生成块；
而 xray 现在的 `conf/*.json` 里**没有任何 inbound 用 31827/31830/31831/31833**；
`/root/catmi/xray/out/` 里却还留着这四条的**客户端配置**
（`vless-xhttp-tls-31827.yaml`、`vless-xhttp-tls-31830-cdn-cdn.yaml`、
`vless-xhttp-tls-31831-cdn-reality.yaml`、`vless-xhttp-reality-31833-reality-cdn.yaml`）。
→ 节点被删/改名后，**服务端 nginx 回源块没被回收**，客户端配置也留在 `out/` 里。
导入这些客户端配置的人会连到一个 502 的路径。

旁证（PCC 自己的任务表）：那次批量建节点的记录还在
（`nodes.create` 建了 13 个节点，端口 31823–31833 那批），而现在 `conf/` 里只剩
25500–25506 —— 同一批节点换过端口，回源块留在旧端口上。

### 3.3 mihomo 的 "CDN" 名不副实（配置问题）

- `M-VLESS04-CDN-WS`(20009)、`M-VLESS03-TLS-XHTTP-CDN`(20008)、`M-Trojan04-CDN-WS`(20010)
  监听的是 `0.0.0.0`（不是回环）、nginx 里**没有任何**指向 200xx 的回源 location。
  → 它们既不是 CDN 前置（外部可直连），也没有反向代理入口：Cloudflare 指过来也接不上
  nginx 的 443（nginx 没有对应 location）。
- 而且这三条**现在根本没在监听**（见 3.4）。

### 3.4 mihomo 9 个 TLS 监听全灭（配置问题，最严重）

`ss` 里 mihomo 只有 20000–20004、20014–20017 在听（9 条 plain / REALITY）；
**9 条带证书的**（20005/20006/20007/20008/20009/20010/20011/20012/20013）一个都没起来。
`/root/catmi/mihomo/mihomo.log` 的原文（每次启动都刷一遍）：

```
level=error msg="Listener 🇺🇸 M-TUIC01-TLS listen err: parse certificate failed, maybe format error:
  tls: failed to find any PEM data in certificate input, or path error:
  path is not subpath of home directory or SAFE_PATHS:
  /var/lib/proxy-control-center/certs/node-b.example.com/cert-node-b.example.com.crt
  allowed paths: [/root/catmi/mihomo/conf]"
```

即：mihomo 以 `-d /root/catmi/mihomo/conf` 为 home，只允许读 home 或 `SAFE_PATHS` 里的文件；
而证书放在 `/var/lib/proxy-control-center/certs/...`（PCC 的续期目录）→ 全部被拒。
**这不是证书本身的问题**（同一张证书 nginx 与 hysteria2 都能用，`openssl` 校验通过），
是 mihomo 的路径白名单与"证书放在别处"的生成口径冲突。

### 3.5 每类的"配置是否正确"判断（各一句依据）

| 内核 | 判断 | 依据 |
|---|---|---|
| xray | ✅ 正确（1 个 CDN 节点 + 4 个直连 + 1 个 UDP hysteria） | 7 个 inbound 端口全部在 `ss` 里；唯一 CDN 节点监听回环且 nginx 路径 404≠502 |
| sing-box | ✅ 正确（3 个 CDN 节点形态标准） | 3 条 ws+TLS 只监听 `127.0.0.1`，nginx 三条回源都 400（活着）；其余按设计监听 `::` |
| mihomo | ❌ 不正确（18 条里 9 条没起来；3 条 CDN 名不副实） | `ss` 少 9 个端口 + 日志 9 条 SAFE_PATHS 拒绝；nginx 无 200xx 回源 |
| hysteria2 | ⚠️ 配置正确、服务未启用 | `kctl server config validate --name pcc-hy2` = ok；单元 disabled+inactive；30000 未监听 |
| nginx（CDN 侧） | ❌ 8 个回源块里 4 个是死的 | 31827/31830/31831/31833 无人监听，实测 502 |

## 4. 需内核侧修的问题清单（本次一条都没动）

| # | 问题 | 归属 | 证据 | 建议修法 |
|---|---|---|---|---|
| 1 | mihomo 9 个 TLS 监听起不来（SAFE_PATHS 拒绝证书路径） | mihomo-core（生成证书路径的那一层） | `mihomo.log` 的 `path is not subpath of home directory or SAFE_PATHS … allowed paths: [/root/catmi/mihomo/conf]` | 生成配置时把证书放进 mihomo home（如 `<conf>/certs/`，用相对路径或 link），或显式把续期目录加入 mihomo 允许路径；两条都要覆盖"续期后仍可读" |
| 2 | nginx 残留 4 个回源块 → 502 | xray-core（删节点/改名时没回收 nginx 块） | `# >>> xray-core BEGIN/END` 四段 + `xray/out/*31827/31830/31831/31833*` 客户端配置仍在 | 删节点/改名时同步删自己的 BEGIN/END 段（或给 `nginx prune` 子命令），并清理 `out/` 里对应的客户端配置 |
| 3 | mihomo 3 条 "CDN" 节点不是 CDN 前置 | mihomo-core | 监听 `0.0.0.0`、nginx 无回源 | 要 CDN 就改回环监听 + 由面板写 nginx 回源；不打算走 CDN 就把名字里的 CDN 去掉（现在名字骗人） |
| 4 | xray `hysteria-01` 的证书是**副本**（`/root/catmi/certs/`），其它组件都用续期目录 | xray-core | 当前 sha256 与 `/home/web/certs/` 相同（暂时没漂），但续期后不会跟随 | 统一用 link，或显式复制 + 续期钩子；至少 `kctl server doctor` 要能报"副本已落后" |
| 5 | hysteria2 节点未启用（不是缺陷，需用户点「启动」） | 用户操作 | `systemctl is-enabled/is-active` 都是 no/inactive | PCC「一键建节点」结果里已给「启动节点 / 放行端口」按钮；不用改内核 |

## 5. 未验证 / 边界

- **没有从公网 CDN 侧（Cloudflare）实测**：只在本机对 nginx 发了 HTTPS 请求
  （证明 nginx→内核这一跳与路径存在），没有验证 Cloudflare→nginx 这一跳、
  `CF-Connecting-IP` 透传与 WebSocket 升级的端到端行为。
- **没有拉起 mihomo 的 TLS 监听做对照实验**（那要改配置，本次约束是只读）。
- `/etc/hysteria/config.yaml` 里的 `acme.domains: your.domain.net` 是**样例占位值**，
  谁把它当节点启动都会失败。
- 端口跳跃 / obfs / ECH 这一轮没有逐节点展开（`kctl server nodes --json` 里有，更细的
  判定在 `docs/13-hy2-doctor.md`）；本表只取与 CDN 相关的 `listen/obfs/ech`：
  两个 hysteria2 节点都是 `obfs 关 / ECH 关`。
- 数字口径：`nginx` 只解析宿主 `/home/web/conf.d/*.conf`（容器挂载），
  没有解析 `stream.d/`（四层反代）与 `waf/*.inc`。

## 6. 复跑

```bash
# 在内核安装机上（只读；非 root 也能跑）
python3 scripts/inventory_protocols.py --pretty > /tmp/inventory.json

# 只看 CDN 结论
python3 -c 'import json,sys
d=json.load(open("/tmp/inventory.json"))
[print(r["kernel"], r["name"], r["port"], "UP" if r["listening"] else "DOWN",
       "CDN" if r["cdn_front"] else "", [(b["path"], b["alive"]) for b in r["cdn_backends"]])
 for r in d["cdn"]]'
```
