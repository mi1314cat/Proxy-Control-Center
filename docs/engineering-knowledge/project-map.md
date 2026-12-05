# 项目地图（PCC 生态全景）

```text
核验日期：2026-12-04
这是「一眼看懂有哪些东西、各自在哪、谁依赖谁」的入口文件。
```

---

## 1. 五个仓库 + 一个外部分享服务

| 项目 | 仓库 | 本地路径 | 角色 |
|---|---|---|---|
| **PCC** | `mi1314cat/Proxy-Control-Center` | `/root/deepseek/pcc/proxy-control-center` | 统一管理面（本知识库归属） |
| sing-box-core | `mi1314cat/sing-box-core` | `/root/deepseek/kernel-projects/sing-box-core` | 内核项目（服务端 + 客户端） |
| mihomo--core | `mi1314cat/mihomo--core` | `/root/deepseek/kernel-projects/mihomo--core` | 内核项目（服务端 + 客户端） |
| xray--core | `mi1314cat/xray--core` | `/root/deepseek/kernel-projects/xray--core` | 内核项目（服务端 + 独立客户端 `Client/xbd`） |
| hysteria2-core | `mi1314cat/hysteria2-core` | `/root/deepseek/kernel-projects/hysteria2-core` | 内核项目（单协议，面板式） |
| Share-Service | `mi1314cat/Share-Service` | `/root/deepseek/Share-Service` | 独立分享服务，**被前四家共用** |

## 2. 依赖关系（事实）

```
         PCC (server 角色)                    PCC (client 角色)
              │                                    │
              │ 只读探测 + 调用原生入口              │ 只读探测 + 拉订阅
              ▼                                    ▼
   ┌──────────────────────┐              ┌──────────────────────┐
   │ 四个内核的服务端       │              │ 四个内核的客户端       │
   │ sing-box/mihomo/xray │              │ sing-box/mihomo/xray │
   │ /hysteria2            │              │ /(hysteria2 未装)     │
   └──────────┬───────────┘              └──────────▲───────────┘
              │ 生成客户端产物（yaml/json/uri）        │ 导入
              └──────────► 四合一订阅 /sub/{token} ───┘
                              (PCC 签发)
              │
              ▼
   proxy-share-service（独立仓库，四家通过 share_client.py 共用）
```

关键事实：

- 四个内核**互相独立**，不是 PCC 的子模块
- 四家都通过**同一个** `share_client.py` 风格适配器使用 Share-Service
- PCC 与内核的唯一耦合是「文件+systemd 只读探测」和「入口契约调用」
- 目标机**零常驻组件**（无 Agent）

## 3. 真机部署（2026-12-04 实测）

| | RN | CC |
|---|---|---|
| 系统 | Debian 13 / x86_64 | <client-os> / aarch64 |
| PCC | `pcc-server` :18788 TLS | `pcc-client` :8788 HTTP |
| 内核 | sing-box / **xrayls** / mihomo / **hysteria2（实例单元 `hysteria-server@rnhy2-1`）** / proxy-share-service | sb-client / xray-client / mihomo-client |
| 未装/未配置 | — | hysteria2 客户端（二进制在 `/usr/local/bin/hysteria`，但 `hysteria-client.service` inactive、无 `/root/catmi/hy2_client`） |
| 安装根 | `/opt/proxy-control-center` | `/opt/proxy-control-center-client` |
| 内核安装根 | `/root/catmi/{xray,mihomo,sing-box,hy2}` | `/opt/sb-client`、`/opt/xray-browser-dialer`、`/root/catmi/mihomo-client` |

SSH：`ssh <server-alias>`、`ssh <client-alias>`（大写，内网 `<client-lan-ip>`）。配置在 `/root/.ssh/config`。

## 4. 代码规模

| 项目 | 文件 | 行数 | 备注 |
|---|--:|--:|---|
| PCC 后端 | 61 `.py` | ~15.8k | `server/pcc/*` 47 + `clients/` 6 + `exec/` 4 + `pty/` 3 + `main.py` |
| PCC 前端 | 29 `.ts/tsx` | — | 15 个页面 |
| sing-box-core | 45 | 22,117 | `src/conf` 15,057 |
| mihomo--core | 89 | 38,960 | `*.sh`+`*.py` 34,765 |
| xray--core | 156 | 72,949 | 含 `Client/` 子项目 + 已入库的 tar 包（污染统计） |
| hysteria2-core | 7 | 4,917 | 单文件面板 3,541 行 |

## 5. 知识库导航

| 想知道 | 看 |
|---|---|
| 四个内核各自是什么、怎么工作 | `cores/{sing-box,mihomo,xray,hysteria2}.md` |
| 某个协议到底支不支持 | `capabilities/protocol-matrix.md` |
| 服务端/客户端能自动化到什么程度 | `capabilities/{server,client}-capabilities.md` |
| kctl.sh 能用吗 | `capabilities/cli-interface.md` |
| 配置能不能手改、怎么回滚 | `architecture/config-management.md` |
| PCC 怎么调内核 | `pcc/integration.md` |
| 哪些问题是真bug | `issues/verified.md` |
| 哪些说法还没证实 | `issues/unverified.md` |
| 为什么这么设计 | `decisions/architecture-decisions.md` |

## 6. 所属关系与修改权限（重要）

| 仓库 | 本阶段 | 长期 |
|---|---|---|
| PCC | 允许写 `docs/engineering-knowledge/`（已写） | 唯一主开发仓库 |
| 四个内核 | **只读**，一行未改 | 仍需负责人批准才可动 |
| Share-Service | 只读 | 未纳入本阶段范围 |
| 生产服务器 RN/CC | 只读（仅 systemctl status / ls / cat） | 变更需走沙箱 |

本阶段结束时四个内核仓库 `git status --porcelain` 均为空，HEAD 未变。
