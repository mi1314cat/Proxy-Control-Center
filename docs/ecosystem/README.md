# PCC 生态总览（管理面 / 执行面 / 公共分享面 / 基础设施）

> 本文档描述 Proxy-Control-Center（PCC）在整个生态中的位置、目录边界、与四内核及 Share-Service 的关系，以及跨项目统一遵守的防火墙联动契约。
> 本文档只描述架构与约定，不包含任何真实服务器地址、域名、IP、账号、token 或对话记录。

## 1. 生态分层（一张图）

```
                        ┌─────────────────────────────────────────┐
                        │  PCC（proxy-control-center）            │
                        │  管理面：Web UI / API / CLI / MCP       │
                        │  审计 / 任务 / 订阅编排 / 主机与执行     │
                        └──────────────────┬──────────────────────┘
                                           │ 唯一内核契约：
                                           │ kctl.sh <命令> --json  → 单行 JSON
                                           │（manifest 声明动作面；PCC 不读内核内部实现）
          ┌──────────────┬─────────────────┼─────────────────┬────────────────┐
          ▼              ▼                 ▼                 ▼                │
     xray--core     mihomo--core      sing-box-core     hysteria2-core        │
    （执行面内核）  （执行面内核）    （执行面内核）    （执行面内核）          │
     协议/配置/      协议/配置/        协议/配置/        协议/配置/            │
     服务生命周期    服务生命周期      服务生命周期      服务生命周期          │
                                                                              │
                        ┌─────────────────────────────────────────┐           │
                        │ Share-Service（独立公共分享面）          │◄──────────┘
                        │ token / TTL / 次数 / 存储 / 公开访问     │  PCC 通过 HTTP API
                        │ 不解析任何内核配置内容                    │  创建/刷新/撤销分享
                        └─────────────────────────────────────────┘

基础设施层（不属于 PCC/内核/Share-Service 的业务代码，但被它们依赖）：
  - Argo：隧道入口层（Cloudflare Tunnel），把本地 ws/http 入站挂到域名
  - Nginx：反向代理 / TLS 终止 / 管理面入口（按部署选择）
  - catSafety：主机防火墙统一管理（ufw/nftables/iptables 后端由其内部处理）
```

## 2. 角色边界

| 层 | 角色 | 负责 | 不负责 |
|---|---|---|---|
| PCC（管理面） | 控制中心 | 主机/执行器、动作编排、状态聚合、订阅/分享索引、审计、Web/CLI/MCP | 不实现协议、不直接改内核配置文件、不替内核猜能力 |
| 四内核（执行面） | xray / mihomo / sing-box / hysteria2 | 协议生成、配置校验、服务启停、节点增删、内核自己的 kctl 接口 | 不管理其他内核、不持有 PCC 数据库、不承担分享服务存储 |
| Share-Service（公共分享面） | 独立服务 | 分享 token、TTL/max_uses、内容存储、公开下载/访问控制 | 不生成/不解析内核配置；content 对它是不可解析字节 |
| Argo（基础设施/入口层） | 隧道项目 | cloudflared 保活、域名回写、tunnel start/stop/sync/status | 不承载 UDP/QUIC（HY2 不走 CDN） |
| Nginx（基础设施） | 反代/TLS | 管理面或分享面的反向代理与证书终止 | 不参与内核协议逻辑 |
| catSafety（基础设施） | 防火墙 | 端口放行/关闭的统一入口与后端选择（ufw/nftables/iptables） | 不由 PCC/Share-Service 直接操作底层防火墙命令 |

## 3. PCC 目录与子项目（本仓库）

| 路径 | 职责 | 与生态关系 |
|---|---|---|
| `server/pcc/` | 服务端核心（API、认证、审计、执行器、读模型、MCP） | 管理面主体 |
| `server/pcc/api_*.py` | 按领域拆分的 HTTP API（auth/hosts/deploy/configs/sub/pull/share_live/argo/tunnel/hy2/mcp/...） | 对 Web/CLI 暴露控制面 |
| `server/pcc/services/` | 业务服务层（kernels/nodes/subscriptions/shares/verify/cdn/locks/...） | PCC 自己的编排逻辑，不直连内核内部 |
| `server/pcc/exec/` | 执行器（本机 argv / SSH） | 只执行 manifest 白名单动作，不拼 shell |
| `server/pcc/readers.py` | 探测/读模型（probe_*） | “看见”内核/Argo/Share-Service 的状态 |
| `server/pcc/kctldist.py`、`vendor/` | kctl 分发与 vendor 同步 | 把内核/Argo 的 kctl 版本铺到目标安装根 |
| `manifests/projects/*.json` | 动作清单（xray/mihomo/sing-box/hysteria2/argo/share-service） | 描述“怎么调用原项目”的唯一契约面 |
| `web/` | Web UI 静态资源 | 管理面前端 |
| `client/` | 客户端侧拉取/应用辅助 | 一次性密钥拉配置（`pcc-pull`），无常驻 agent |
| `agent/` | 兼容/遗留目录（当前架构不依赖常驻 agent） | 以实际代码为准，不作为新能力落点 |
| `scripts/` | 构建/校验/同步/验收脚本 | manifest 检查、vendor 同步、e2e、teardown 等 |
| `docs/` | 设计/运维/审计/验收文档 | 本文档位于 `docs/ecosystem/` |
| `install.sh`、`pcc`、`proxyctl` | 安装器与 CLI 入口 | 部署与运维入口 |
| `tests/` | pytest 测试 | 回归与契约保护 |

### 3.1 PCC 与四内核的关系（执行面）

- 四内核是**独立项目、独立服务单元、独立配置权威**；PCC 只做管理与编排。
- PCC 侧固定落点：`manifests/projects/<kernel>.json`（动作面） + `server/pcc/readers.py`（探测） + `vendor/kctl/<kernel>/`（分发） + `mcp_tools.py/api_mcp.py`（能力暴露）。
- 节点在 PCC 里是索引，不是第二份真实配置；删除必须走原项目删除入口。
- 服务启停优先走内核 `kctl`；kctl 缺失/旧版时由 PCC 执行器按 manifest 直调原项目 systemd 单元（不拼 shell）。

### 3.2 PCC 与 Share-Service 的关系（公共分享面）

- Share-Service 独立运行、独立存储（`/var/lib/proxy-share-service/...`），PCC 不重建其数据库、不改 token、不动订阅地址。
- PCC 通过 Share-Service 管理 API 做创建/刷新/撤销/索引；`provider` 隔离不同内核记录。
- Share-Service 的 `content` 对服务本身不透明；内核/PCC 负责生成内容，Share-Service 负责分发与生命周期控制。

### 3.3 PCC 与 Argo / Nginx / catSafety（基础设施）

- **Argo**：PCC 通过 `vendor/argo/` 分发的 `kctl.sh`（argv）调用 `tunnel.*` 能力；域名真源以 `kctl status` 为准，PCC 不读 Argo 内部状态文件。
- **Nginx**：可作为 PCC 管理面或 Share-Service 的反代/TLS 入口；PCC 只给出接入约定，不把 Nginx 当业务组件内嵌。
- **catSafety**：统一防火墙入口（见第 4 节契约）。PCC/内核/Share-Service 只调用 catSafety，不直接改 ufw/nftables/iptables。

## 4. 防火墙联动契约（统一遵守）

本契约适用于：xray / mihomo / sing-box / hysteria2 / pcc / share-service。目标是“有 catSafety 就统一托管放行；没有也不破坏原逻辑”。

### 4.1 检测与调用（唯一约定）

```sh
# 检测：命令存在 或 api.sh 存在 即视为 catSafety 可用
if command -v catSafety >/dev/null 2>&1 || [ -f /opt/catSafety/api.sh ]; then
  # shell 集成优先：source 后调用函数（幂等，v2 契约：owner 在前）
  [ -f /opt/catSafety/api.sh ] && . /opt/catSafety/api.sh
  catsafety_open  <owner> <portspec...>            # 如: catsafety_open pcc tcp:443
  catsafety_close <owner> <portspec...>            # 如: catsafety_close pcc tcp:443
  # 兼容命令形式（无 api.sh 函数时，v2：owner 在前）
  # catSafety port open  <owner> <port> --proto <tcp|udp|both>
  # catSafety port close <owner> <port> --proto <tcp|udp|both>
else
  echo "[hint] catSafety not installed; skip firewall auto-open (continue)." >&2
  # 继续原逻辑（不报错、不阻断）
fi
```

规则（必须遵守）：
- **owner 固定按项目**：`xray` / `mihomo` / `sing-box` / `hysteria2` / `pcc` / `share-service`（与实际放行方一致，不混用）。
- **未安装 catSafety**：不得报错、不得阻断安装/启动/节点创建；继续原逻辑，并打印一次小提示（stderr 或日志均可，避免刷屏）。
- **后端选择**：ufw / nftables / iptables 由 catSafety 内部处理；上层项目不得自行探测并直写这些后端（除非项目自身既有逻辑且 catSafety 不存在时的原有兼容路径）。
- **SSH 端口**：由 catSafety 自动检测，**不得写死**（不得在调用侧硬编码 22 或其他端口白名单假设）。
- **幂等**：重复 open/close 应安全；失败要返回可诊断信息，但在“catSafety 未安装”分支不得失败。

### 4.2 PCC 侧现状与必要代码位置（不大改架构）

PCC 当前**不直接操作** ufw/nftables/iptables（这是既有安全边界）：

- `server/pcc/system_egress.py`：系统代理写入白名单，明确禁止触碰 `/etc/ufw` `/etc/firewalld` `/etc/iptables` `/etc/nftables.conf` 等（防火墙属于禁止写入路径）。
- `server/pcc/hy2.py` + `server/pcc/api_hy2.py`：HY2 端口放行/撤销的唯一写路径是 `kctl server firewall allow|deny`（PCC 透传，不自己调防火墙命令）。
- `server/pcc/node_run.py`：对无防火墙接口的内核，节点创建后标记“待手动放行端口”（manual step），不假装已放行。
- `server/pcc/batch.py`：批量流程中的防火墙相关步骤同样遵循“能力/接口存在才调用”的原则。

**统一约定（后续接入时的落点）**：
- PCC 自身若需要放行管理面/分享面端口，只允许在安装/运维脚本层接入 catSafety（shell 契约），不得在 Python 服务里直接调用 ufw/iptables/nft。
- 内核侧防火墙放行的权威仍是各内核 `kctl server firewall ...`（由内核实现决定后端）；内核实现按本契约优先委托 catSafety、无 catSafety 再回退原后端逻辑。
- 任何新增“自动放行”代码必须：检测 catSafety → 有则委托 → 无则提示并继续原逻辑；不得把 SSH 端口写死。

### 4.3 Share-Service 侧现状

- `Share-Service/src/share_service.py`、`install.sh`、`panel.sh` 当前**无端口放行/防火墙操作逻辑**（无 ufw/iptables/nftables/catSafety 调用）。
- 因此本次**无需代码接入**，仅确立契约：若未来在 `install.sh`/`panel.sh` 增加端口放行逻辑，必须按 4.1 的检测/owner/回退规则最小接入（owner=`share-service`）。

## 5. 共用功能（跨项目）

| 能力 | 归属 | 说明 |
|---|---|---|
| 节点/配置真源 | 各内核 | 内核脚本与 kctl 是配置/服务事实来源 |
| 机器可读接口 | 各内核 `kctl.sh --json` | PCC/自动化的唯一内核调用契约 |
| 分享分发 | Share-Service | 统一 token/TTL/次数/存储；PCC 只编排不存内容真源 |
| 订阅聚合 | PCC | 从内核/索引聚合订阅输出，订阅 token/管理与分享 token 分离 |
| 隧道入口 | Argo + 内核 endpoint 回写 | Argo 提供域名/隧道；内核负责 endpoint 权威回写 |
| 防火墙放行 | catSafety（统一入口） | 上层只传 port/proto/owner；后端与 SSH 保护由 catSafety 处理 |

## 6. 变更与验收提示

- 新增内核动作：先改内核 `kctl` 与 manifest，再同步 vendor；PCC 不猜能力。
- 新增防火墙放行：先确认 catSafety 契约，再决定落点（内核 kctl / 安装脚本）；禁止在 PCC Python 服务里直写防火墙。
- 涉及 Share-Service 的变更：保持 `content` 不透明、provider 隔离、管理 API 回环默认不变。
