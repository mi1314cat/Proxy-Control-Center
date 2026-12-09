# 五个项目是一套东西：地图与维护入口

PCC 不是"独立面板"，它和四个内核仓库是一个系统：**内核负责在机器上干活，PCC 负责指挥和呈现**。
这份文档是五个仓库的总入口；每个仓库自己还有 `docs/PROJECT.md`（它是什么）、
`docs/PCC-INTEGRATION.md`（它和 PCC 怎么对接）、`docs/MAINTAINER.md`（以后改它看哪里）。

## 1. 一张图

```
                    ┌──────────────────────────────┐
                    │  PCC（proxy-control-center） │
                    │  面板 / MCP / 一键部署 / 订阅 │
                    └──────────────┬───────────────┘
                                   │ 唯一契约：
                                   │ kctl.sh <命令> --json  → 单行 JSON（schema 1）
        ┌──────────────┬───────────┴───────────┬────────────────┐
        ▼              ▼                       ▼                ▼
   xray--core     mihomo--core            sing-box-core    hysteria2-core
  conf/mknode.sh  src/conf/all.sh         src/conf/*.sh    hy2-panel-b.sh
   （Xray 面板）   （Mihomo 面板）          （SB 面板）      （HY2 面板）
```

- **内核侧**：每个仓库都带一个 `kctl.sh`（机器接口）+ 自己的人类面板（交互菜单）。
- **PCC 侧**：只通过 `kctl.sh` 调内核；不读内核内部实现，也不替它猜能力。
- **交互菜单永远保留**（逃生门）：所有参数化都是"变量非空才用参数，空值走原问答"。

## 2. 每个仓库放什么

| 仓库 | `docs/PROJECT.md` | `docs/PCC-INTEGRATION.md` | `docs/MAINTAINER.md` |
|---|---|---|---|
| `proxy-control-center` | 面板/MCP/部署的整体说明 | 见 §3，本仓库是消费方 | 发版、vendor 同步、端到端验收 |
| `xray--core` | ✅ | ✅（含受管安装判定、退出码偏差） | ✅ |
| `mihomo--core` | ✅ | ✅（含 upstream 零改动路线） | ✅ |
| `sing-box-core` | ✅ | ✅（SB_ARG_* 设计、仅 vless） | ✅ |
| `hysteria2-core` | ✅ | ✅（机器接口最全的那个） | ✅ |

## 3. PCC 侧要改的东西（四个固定落点）

1. **manifest**：`manifests/projects/<kernel>.json` —— 面板上出现哪些动作、参数、风险级；
2. **探测**：`server/pcc/readers.py` 的 `PROBES` —— PCC 怎么"看见"这台机器上装了什么；
3. **kctl 分发**：`vendor/kctl/<kernel>/kctl.sh` + `sources.json` —— 安装/更新时铺到内核安装根；
4. **MCP 工具**：`server/pcc/mcp_tools.py` + `api_mcp.py` —— 能力驱动，内核不声明就如实拒绝。

## 4. 内核升级了怎么办（例如 SB 新增一个协议）

1. 在内核仓库按 `docs/MAINTAINER.md` 的"新增协议"清单改（注册点、菜单、kctl 白名单）；
2. 内核仓库提交并推 `main`；
3. 回 PCC 跑 `bash scripts/sync_vendor_kctl.sh`（它会拒绝脏工作树，这是故意的）；
4. 如果协议名要出现在面板参数里，同步改 `manifests/projects/<kernel>.json`；
5. PCC 发版（`install.sh` 里的 pin + tag），部署到 RN 验证；
6. 真机验收：`bash handoff/kernel-adapters/verify.sh <kernel> <proto> <port>`。

## 5. 两条不能忘的部署事实

- **`kctl.sh` 走 vendor**：PCC 安装时会把 vendor 里的版本铺到内核安装根，
  所以内核只改 `kctl.sh` 不会自动上线——必须 `sync_vendor_kctl.sh` + PCC 发版；
- **内核脚本不走 vendor**：`conf/*.sh`、`src/conf/lib.sh`、`sing-box.sh` 这类必须由
  **内核自己的安装器**落地（PCC 的「内核安装/更新」就是走它）。
