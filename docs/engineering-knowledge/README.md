# PCC 工程知识库

> **这是 PCC 生态的长期工程档案。任何新会话在处理 PCC 或四个内核之前，先读这里。**
>
> 建立时间：2026-12-04 · 维护方式：随开发同步更新 · 归属仓库：`mi1314cat/Proxy-Control-Center`

---

## 0. 一分钟版

| 问题 | 答案 |
|---|---|
| 这是什么 | PCC 统一管理面 + 四个独立代理内核项目（sing-box / mihomo / xray / hysteria2）+ 一个外部分享服务 |
| 谁是主开发仓库 | **只有 PCC**。四个内核是生产项目，改动需单独批准 |
| 本阶段做了什么 | 四内核全面只读复审 + PCC 架构档案 + 能力矩阵 + 问题台账 + 决策记录 |
| 最大的发现 | ①`kctl.sh` 没随安装下发，CLI 通道生产不可用 ②mihomo `CLIENT_ROOT` 回落会写坏服务端配置 ③sing-box `VERSION` 失效导致热更新断死 |
| 修改了什么 | 只有本目录（`docs/engineering-knowledge/`）。四个内核一行未改 |

---

## 1. 新会话必读流程（强制）

1. 读本文件
2. 读 `project-map.md`（全景 + 路径 + 部署）
3. 读与本次任务相关的档案（见 §3 索引）
4. **核对版本**：本库记录的 commit 与当前仓库 HEAD 是否一致
   ```bash
   git -C /root/deepseek/kernel-projects/sing-box-core rev-parse --short HEAD   # b20c374
   git -C /root/deepseek/kernel-projects/mihomo--core   rev-parse --short HEAD   # 86e749f
   git -C /root/deepseek/kernel-projects/xray--core     rev-parse --short HEAD   # 38ac5fe
   git -C /root/deepseek/kernel-projects/hysteria2-core rev-parse --short HEAD   # 515dee0
   ```
5. 版本变了 → 只重新核验**受影响的结论**，并在档案头部把 `档案状态` 改为「部分核验」/「过期」
6. 再开始工作

**禁止**：只读 README 就以为理解了项目；把历史结论当事实；把内核官方支持当成脚本已实现。

## 2. 证据规则（本库的硬约束）

每条重要结论必须能落到：

```
结论 · 项目 · 仓库版本(commit) · 代码位置(file:line) · 实现入口(函数/命令) · 验证情况 · 核验时间 · 备注
```

- 只写 `文件:行` 不够，代码变了要重新核对引用位置
- 没证据的写进 `issues/unverified.md`，**不许**写进 `verified.md`
- 描述内核时区分五种状态：`已实现并验证` / `已实现未验证` / `理论支持` / `不支持` / `未核实`
- 描述客户端能力时区分五类：`A 不存在` / `B 仅菜单交互` / `C 有非交互入口` / `D 可薄包装` / `E 必须改内核`

## 3. 索引

### 内核档案（每个项目的完整技术档案）

| 文件 | 内容 |
|---|---|
| `cores/sing-box.md` | 目录/脚本/服务端/客户端/协议矩阵/调用链/配置机制/接口/kctl/问题/稳定模块 |
| `cores/mihomo.md` | 同上（注意 §11 的 P0 项） |
| `cores/xray.md` | 同上（服务端 + 独立客户端 `Client/xbd`） |
| `cores/hysteria2.md` | 同上（单协议 + 120 个函数全表） |

### 能力矩阵

| 文件 | 回答什么 |
|---|---|
| `capabilities/protocol-matrix.md` | 四家到底实现了哪些协议/传输/组合（**唯一权威**） |
| `capabilities/server-capabilities.md` | 服务端哪些能力能自动化（A–E 分类） |
| `capabilities/client-capabilities.md` | 客户端同上 + 五分类裁定 |
| `capabilities/cli-interface.md` | `kctl.sh` 契约、四家状态、**分发现状**、风险 |

### 机制说明

| 文件 | 回答什么 |
|---|---|
| `architecture/config-management.md` | 配置在哪、谁生成、能不能手改、怎么回滚、PCC 禁改清单 |
| `architecture/subscription-flow.md` | 四合一订阅从内核产物到客户端应用的完整链路 |
| `architecture/deployment-flow.md` | 一键部署四阶段 + 各家限制 |
| `architecture/service-management.md` | systemd 单元名、重载语义、状态判定的坑 |
| `architecture/egress-and-lan.md` | `proxy-panel` 语义清单、系统出网三道护栏与失败/回滚矩阵、四内核局域网入口（含 HY2 缺什么） |

### PCC 自身

| 文件 | 内容 |
|---|---|
| `pcc/architecture.md` | 定位、双角色、分层、manifest、数据模型、安全、边界 |
| `pcc/backend.md` | 47 个模块清单 + 86 条路由 + 执行器 + 遗留 |
| `pcc/frontend.md` | 15 个页面 + 路由角色隔离 |
| `pcc/server-client-roles.md` | 双角色能力矩阵 + 真机部署 |
| `pcc/integration.md` | **PCC 怎么调内核、哪些路径不可用、不该做什么** |

### 问题与决策

| 文件 | 用途 |
|---|---|
| `issues/verified.md` | 51 条已确认问题（P0/P1/P2/P3），带 `file:line` |
| `issues/unverified.md` | 未证实说法 + 复现条件。**不能据此开工** |
| `issues/resolved.md` | 9 条已修复 + 判断演变记录 |
| `decisions/architecture-decisions.md` | D-001~D-012 决策 + P-01~P-04 待决 |

### 历史

| 文件 | 内容 |
|---|---|
| `history/development-changelog.md` | 51 个提交的阶段划分 + 5 次事故 |
| `history/knowledge-changelog.md` | 本知识库自身的变更记录 |

---

## 4. 当前版本快照（2026-12-04）

| 对象 | 版本 | 状态 |
|---|---|---|
| PCC | 分支 `pcc/2.0-implementation` @ `4f40a2d` | 409 测试通过；部署代码与仓库逐字节一致 |
| sing-box-core | `main` @ `b20c374` | 45 文件 / 22,117 行 / 工作区干净 |
| mihomo--core | `main` @ `86e749f` | 89 文件 / 38,960 行 / 工作区干净 |
| xray--core | `main` @ `38ac5fe` | 156 文件 / 72,949 行 / 工作区干净 |
| hysteria2-core | `main` @ `515dee0` | 7 文件 / 4,917 行 / 工作区干净 |

> ⚠️ PCC 的 `origin/main`（`d1a89a0`）是**祖辈分支**，落后 51 个提交，含已废弃的 `agent/` 架构。
> **不要合并它。**

---

## 5. 维护规则

### 开发前
- 找到相关功能的既有实现，确认是否已有原生能力
- 检查 `issues/verified.md` 是否已有同类问题
- 检查 `decisions/` 是否已有相反决策

### 开发中，遇到以下情况**必须**更新本库
| 触发 | 更新到 |
|---|---|
| 发现以前未知的功能 | 对应 `cores/*.md` + 能力矩阵 |
| 确认某项功能不存在 | `cores/*.md` 的「不支持」行 + 搜索证据 |
| 确认配置会被全量重建 | `architecture/config-management.md` |
| 发现新风险 | `issues/verified.md`（新 V-xx，编号只增不改） |
| 历史判断被推翻 | `issues/unverified.md` 改裁定 + `resolved.md` 记演变 |
| 旧的「未证实」被证实 | `unverified.md` 移到 `verified.md`，两边同时改 |
| 确认了一项产品/架构决定 | `decisions/` 新增 D-xx |
| 内核版本变了 | 档案头部 commit + `档案状态` |

### 开发后
1. 更新对应档案 → 2. 更新能力矩阵 → 3. 更新问题台账 → 4. 更新变更记录 → 5. 更新决策
没有产生新知识就不要为更新而更新。

### 编号规则
- 问题：`V-xx` 全库唯一，**只增不改不重排**
- 未证实：`U-xx`；决议：`D-xx`；待决：`P-xx`；已解决：`R-xx`

---

---

## 7. 写入与推送纪律（安全红线）

本仓库与四个内核仓库都是**公开可推送**的，因此文档与代码里**一律不得出现可识别的环境信息**：

| 禁止写入 | 举例（真实值已用占位符替换） | 应写成 |
|---|---|---|
| 公网/内网 IP | `10.x.x.x`、`192.168.x.x` | `<server-ip>` / `<client-lan-ip>` |
| 主机名 | 机房前缀 + 哈希串、设备主机名 | `<server-host>` / `<client-host>` |
| SSH 别名 | `ssh <masked>` | `ssh <server-alias>` |
| 系统指纹组合 | 发行版 + 内核 + 架构 + 主机名 组合 | 仅保留"Debian 13 / x86_64"这类通用描述 |
| 凭据 | PAT、密码、私钥、订阅 token | `<GITHUB_TOKEN>` / `<token>` |

另外两条：
1. **不要把对话内容写进仓库**（任务来源、审批过程、用户原话）。
2. 推送前自查：`grep -rnE '([0-9]{1,3}\.){3}[0-9]{1,3}|github_pat_|ghp_' <要提交的文件>`。
   四个内核仓库自带 `tools/scrub.py` / `tools/prepush_check.sh` 做同类检查，PCC 侧暂无闸门，靠人工。

> 历史背景：2026-12-05 曾把某台机器的 LAN IP、主机名与 SSH 别名写进本知识库并推送，
> 发现后已对 `pcc/2.1-optimization` 分支做历史重写（18 个提交）并 force-push 清除。
> 快照/镜像若抓过旧提交，仍可能留有痕迹——这是公开仓库的固有风险。

## 6. 三条铁律（写在这里，防止以后忘）

1. **先确认能力存在，再讨论新增。** 很多"要开发的功能"其实内核已经有了，只是藏在菜单里。
2. **不要把「有个 add 子命令」当成非交互入口。** sing-box/mihomo/xray 的 `add` 内部还会 `read`，
   无 TTY 会失败或读到空值。
3. **PCC 永不生成代理配置。** 只在 sing-box 客户端写自己的独立片段 `90-pcc-<prefix>.json`，
   且必须可幂等删除。这条是事故换来的（`issues/resolved.md` R-01）。
