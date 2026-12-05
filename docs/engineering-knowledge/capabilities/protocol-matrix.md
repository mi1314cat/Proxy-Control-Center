# 四核协议能力矩阵（唯一权威版）

```text
核验日期：2026-12-04
核验 commit：sing-box b20c374 / mihomo 86e749f / xray 38ac5fe / hysteria2 515dee0
状态口径（严格区分，不许混用）：
  已实现并验证  = 有代码 + 本人复核或真机/内核校验证据
  已实现未验证  = 代码存在、路径自洽，但未做真实连通验证
  理论支持      = 内核可能有，但本项目脚本未证实
  不支持        = 已确认本项目没有实现（附搜索证据）
  未核实        = 证据不足
重要：本表记的是「项目脚本实现了什么」，不是「内核官方支持什么」。
      PCC 的 manifests 里那份协议清单是手写常量，与本表存在漂移（见 §4）。
```

图例：`S`=服务端能生成，`C`=客户端能导入/生成，`—`=该角色不适用，`✗`=无此能力。

---

## 1. 横向总表

| 协议 | sing-box S/C | mihomo S/C | xray S/C | hysteria2 S/C |
|---|---|---|---|---|
| VLESS（裸 TCP/TLS） | ✅/✅ | ✅/✅ | ✅/✅ | — |
| VLESS + Reality | ✅/⚠️ | ✅/✅ | ✅/✅ | — |
| VLESS + Vision (XTLS) | ✅/✅ | ✗/— | ✅/✅ | — |
| VLESS + WS | ✅/⚠️ | ✅/✅ | ✅/✅ | — |
| VLESS + gRPC | ✅/⚠️ | ✅/✅ | ✅/✅ | — |
| VLESS + H2 / HTTP2 | ✅/⚠️ | ✅/✅ | ✗（内核 26.x 移除） | — |
| VLESS + HTTPUpgrade | ✅/**✗** | ✅/✅ | ✅/✅ | — |
| VLESS + XHTTP | ✗/✗ | ✅/✅ | ✅/✅ | — |
| VLESS + mKCP | ✗/✗ | ✅/✅ | ✗（刻意排除） | — |
| VLESS + 上下行分离（CDN/Reality 四组合） | ✗/✗ | ✓/— | ✅/✅ | — |
| VMess（+ws/grpc/h2/tcp） | ✅/✅ | ⚠️(仅批量)/✅ | ✅/✅ | — |
| VMess + Reality | ✅/✅ | ⚠️(仅批量)/✅ | ✅/✅ | — |
| Trojan（+TLS/Reality×传输） | ✅/✅ | ✅/✅ | ✅/✅ | — |
| Shadowsocks 2022 | ✅/✅ | ⚠️(仅批量)/✅ | ✅/✅ | — |
| Hysteria2 | ✅/✅ | ✅/✅ | ✅/✅ | ✅/⚠️（本仓自成一体） |
| TUIC v5 | ✅/✅ | ✅/✅ | ✗ | ✗ |
| AnyTLS | ✅（Reality 链接降级）/⚠️ | ✅/✅ | ✗ | ✗ |
| NaiveProxy | ✅ 服务端 / **✗ 客户端**（cronet 缺失） | ✗/✗ | ✗ | ✗ |
| ShadowTLS v3 | ✅ 服务端 / 仅 JSON（scheme 不认） | 理论支持/部分 | ✗ | ✗ |
| Snell | ✅/✅ | ✅/✅ | ✗ | ✗ |
| Mieru | ✗ | ✅/✅ | ✗ | ✗ |
| Sudoku | ✗ | ✅/✅ | ✗ | ✗ |
| SOCKS5 | ✗（客户端用 mixed） | 出站/✅ | ✅/✅ | — |
| HTTP 代理 | ✗（客户端用 mixed） | 出站/✅ | ✅/✅ | — |
| 端口转发 / tunnel | ✅（direct inbound） | ✅（tunnel） | ✅（仅转发，无客户端模型） | — |
| WireGuard（入站） | ✗ | ✗（仅出站） | ✗（刻意排除） | ✗ |
| CDN（Cloudflare 橙云） | ✅ 服务端渲染 / ⚠️ | ✅/无专用代码 | ✅/✅ | ✗ |
| Argo 隧道 | ✗ | ✗ | ✅（固定 / 临时两种） | ✗ |
| 反向代理（入口/回连） | ✗ | ✗ | ✅ | ✗ |

**⚠️ 的含义**（sing-box 客户端列多为 ⚠️，原因集中且严重）：

| 标记 | 含义 | 证据 |
|---|---|---|
| VLESS 系列 ⚠️ | 服务端发的**单节点链接**里带的 `pinSHA256`/自签 `insecure` 在 `to_sb.py` 中**完全没有映射** → 自签节点导入后严格校验 TLS 必连不上 | `to_sb.py` 无 `pinSHA256` 命中；`vless.sh:237` 的 JSON 写 `insecure:true`，`:242` 的链接连 `insecure` 都不写 |
| WS/gRPC/H2 ⚠️ | 单独可用，但若节点走 HTTPUpgrade 会被转换器**明确拒绝**（0 节点） | `to_sb.py:32/260/273/750` |
| AnyTLS ⚠️ | `pbk`/`sid`（Reality）不被解析 → 导成纯 TLS，必连不上 | `anytls.sh:288` vs `to_sb.py:717-720` |
| Hysteria2（hy2 列） | 本项目客户端只能交互导入，无订阅能力 | 见 `../cores/hysteria2.md` §4 |

## 2. 各家「独占」协议

| 协议 | 只有谁有 | 说明 |
|---|---|---|
| XHTTP / 上下行分离 / Argo / 反向代理 | **xray** | xray 的差异化能力，也是它最复杂的一层（`preset.sh:64-68` 的白名单是照内核报错逐条试出来的） |
| Mieru / Sudoku | **mihomo** | mihomo 独有；内核 ≥1.19.34 才有 Snell v6 |
| NaiveProxy 服务端 / ShadowTLS | **sing-box** | 但客户端侧都残缺（cronet / scheme） |
| Hysteria2 全功能（ECH/端口跳跃/obfs/中继） | **hysteria2-core** | 单协议项目，做得最深 |

## 3. 明确「不支持」及证据

| 断言 | 证据 |
|---|---|
| sing-box 没有 XHTTP | 全仓库 `grep -rni xhttp` 仅命中 to_sb.py 的"写不出"注释 |
| mihomo 没有 NaiveProxy 入站 | `server.sh:191` 明写"naive 内核只能做出站"；`client.sh:823-850` 把它当未知类型剔除 |
| xray 没有 WireGuard | `compat.py:37` 白名单不含；`tools/check_libs.sh:2691-2695` 断言必须抛 `ValueError` |
| xray 没有 H2/QUIC/mKCP | `compat.py:44-46`、`preset.sh:63-66`（内核 26.x 已移除） |
| hysteria2 没有订阅/多来源/JSON | 全仓 grep 仅注释命中 |
| 四家都没有「统一协议层」 | 各家的传输/安全组合白名单完全不同（见 §5） |

## 4. PCC manifests 与真实能力的漂移（必须修）

`manifests/projects/*.json` 的 `protocols` 是 `scripts/build_manifests.py` 里的**手写常量**
（`:151-153` xray、`:519` mihomo、`:704` sing-box、`:837` hysteria2），不是从代码推导。

| 项目 | manifest 声明 | 真实情况（本表） | 偏差 |
|---|---|---|---|
| sing-box | vless, vmess, trojan, shadowsocks, hysteria2, tuic, anytls, shadowtls, naive, snell, reality | 全部有服务端生成器 ✅ | 声明本身没错，但**没表达"客户端侧残缺"** |
| mihomo | vless, vmess, trojan, shadowsocks, anytls, snell, hysteria2, tuic, mieru, sudoku, reality | 一致（VMess/SS 仅批量入口） | 未标注"仅批量" |
| xray | vless, vmess, trojan, shadowsocks, hysteria2, reality, socks5, http | 一致 | **漏了** XHTTP/上下行分离/Argo/tunnel 这些真正的差异化能力 |
| hysteria2 | hysteria2 | 一致 | — |

**结论**：manifest 的协议列表**不能作为能力证据**，只能当 UI 下拉项。任何"PCC 支持某协议吗"的问题，
都必须回到本表。

## 5. 传输/安全组合白名单差异（决定"同一个链接能否跨内核"）

| 维度 | sing-box | mihomo | xray |
|---|---|---|---|
| 传输白名单 | 不在白名单即拒绝（不静默降级） | 交给内核 + `validate.py` 键集 | `raw tcp ws xhttp grpc httpupgrade hysteria` |
| Reality 允许传输 | vision/grpc/h2 | tcp/grpc/xhttp | `raw tcp xhttp grpc` |
| CDN 前提 | 真证书；裸 TCP 与 Reality 不行 | 同 | 裸 TCP 不行，自签不行 |
| 客户端转换 | `to_sb.py`（URI/YAML/JSON → outbounds） | 不做转换，直接当 provider 喂内核 | `node.py`（URI/JSON/YAML → 统一模型） |

> **跨内核互转的真实边界**：sing-box 自己有 `to_mihomo.py`（同一仓库内的 YAML 转换器），
> xray 有 `to_mihomo.py`（`conf/lib/` 内）。但 **mihomo 与 hysteria2 都不提供"转为别人格式"的入口**。
> 所以 PCC 的四合一订阅只能是"读各家的原生产物"，不能是"转成统一格式"。

## 6. 更新规则

协议新增/删除时必须同时更新：本文件 §1、对应 `cores/<name>.md` §5、
以及（如果确认要改）`scripts/build_manifests.py` 的常量 + 重新生成 manifest。
