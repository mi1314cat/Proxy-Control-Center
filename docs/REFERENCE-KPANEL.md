# 参考研究：KPanel 与 kejilion.sh（值得学 / 不该照搬）

> **研究日期**：2026-12-07（UTC，`date -u` 实测）。
> **研究对象**：`kejilion/KPanel`（Web 面板）+ `kejilion/sh`（终端一键脚本，即 `bash <(curl -sL kejilion.sh)` 的真身）。
> **方法**：GitHub API 取实测值 + 两个仓库 `--depth 1` 浅克隆后**直读源码与文档**（KPanel 读 `docs/architecture.md`、`docs/ecosystem-parity.md`、`internal/agent`、`internal/contract`、`deploy/`；脚本读 `kejilion.sh` 1.3 MB 全文的菜单、协议常量与 `KPANEL_*` 交互接口）。所有数字均可复现，命令见文末附录。
> **边界**：**只读**。没有在本机启动任何服务，没有连 RN/CC，没有执行两个项目的任何脚本。本文不含对方实现代码（引用的 `KPANEL_PROGRESS` 之类是**协议字面量**，非代码片段）。
> **读者**：项目负责人 + 后续接手的子代理。第 2/3 节是判断，第 4/5 节是可直接派活的结论。

---

## 1. 两个项目速览

### 1.1 定位与实测数据

| 项 | **KPanel**（Web 面板） | **kejilion.sh**（终端面板） |
|---|---|---|
| 一句话定位 | 面向**单管理员 Linux 主机**的通用运维工作台：系统 / 站点（Nginx+LDNMP）/ 应用市场 / Docker / 文件 / 终端 / 体检 / 集群 / AI | 单文件全能 Shell 工具箱：系统 / BBR / Docker / LDNMP 建站 / 应用市场 / 备份迁移 / 安全防护 |
| 仓库 | https://github.com/kejilion/KPanel | https://github.com/kejilion/sh |
| ★ / Fork | **547** / 144（open issues 37） | **3,588** / 1,076（open issues 88） |
| License | **AGPL-3.0**（强 copyleft，见 §3 N1） | **Apache-2.0** |
| 主语言 | Go（11.0 MB）> TypeScript（6.1）> Vue（3.6）> JS（1.9）> CSS（0.46）> Shell（0.30）> Python（0.10） | Shell（9.2 MB）> Python（0.44）> Awk |
| 栈 | 后端 Go（无 CGO 单文件二进制）+ 前端 **Vue 3 + TypeScript + Vite**（构建产物由 Go 直接托管，生产机不跑 Node）；状态用带进程锁 + 原子落盘的 JSON Store | 无框架：单个 `kejilion.sh`（**37,495 行 / 1,302,906 字节 / 742 个函数**），ANSI 彩色 TUI 菜单 |
| 规模 | **1,744 个 `.go` / 360,653 行**；**184 个 `.vue` / 195,552 行**（.ts+.vue）；**3,388 个 Go 测试函数**；`docs/` **441 个文件** | 单文件 3.7 万行；另有 `cn/en/ir/jp/kr/ru/tw` **7 份整脚本翻译副本**（各约 3.75 万行）；`tests/` 30 个冒烟测试 |
| 创建 / 最近 push | 2026-07-27 / **2026-12-04**（最近提交 `docs(release): record KPanel v1.31.1 stable acceptance`） | 2023-05-08 / **2026-11-24** |
| 近 30 天提交 | **201** | **17** |
| 发版节奏 | **366 个 release（含 RC）**，当前 `VERSION`=**1.31.1**；`docs/release-v*.md` 为每个版本留验收档 | 版本号就是文件第 2 行的 `sh_v="4.5.21"`，靠 `00. 脚本更新` 自更新 |
| 官网 | https://kpanel.kejilion.sh/ | https://kejilion.sh |

> 抓取方式：`api.github.com/repos/kejilion/{KPanel,sh}`（star/fork/license/pushed_at/languages/size），`/releases?per_page=1` 的 `Link: ...page=366` 得 release 总数，`search/commits?q=repo:...+committer-date:>2026-11-07` 得近 30 天提交数。**数值为 2026-12-07 UTC 实测**，会随时间变化。

**一句话结论**：KPanel 不是"把 shell 脚本套个网页"，而是一套**把脚本能力当成外部契约来消费**的架构；kejilion.sh 是那个契约的**生产方**。两者真正的分界线是 `KPANEL_*_PROTOCOL_VERSION` 常量（§1.6）。

### 1.2 架构：他到底怎么把"终端里的一堆 shell 功能"变成 Web

**没有"Web 进程 exec shell"这回事。** 边界是两段进程：

```text
浏览器 ──HTTPS/REST/SSE──▶ paneld（Docker，非 root，uid 65532，rootfs 只读）
                                   │  HTTP+JSON over Unix Socket
                                   ▼
                         kejilion-agent（宿主机 root systemd 服务）
                                   ├─ /proc、系统状态
                                   ├─ Docker Engine API
                                   ├─ /home/web 实际产物
                                   └─ 固定动作调用本机 kejilion.sh 协议
```

| 问题 | 他的答案（含机制名） |
|---|---|
| 是否有 API 层 | 有，三层：浏览器 → `paneld` 公开 REST → Agent 本地 Unix Socket。Agent **只监听** `/run/kejilion-panel/agent.sock`，**不开 TCP**；`paneld` 容器不挂 Docker Socket、不挂宿主机 `/`、不持任意 Shell |
| 是否 exec shell | 只有两处，都是**受控入口**：① 固定动作 → `systemd-run --no-block` 起独立 worker（不吃 Agent 生命周期）；② 宿主机 PTY（登录 Shell）。业务写操作**不走 shell**，走 `internal/agent` 的类型化适配器（文件 / Docker API / 站点事务） |
| 怎么防命令注入 | 三条硬规则：① 写操作只有一个信封 `SystemActionRequest`——`action` 字段**选中唯一一组类型化字段**，HTTP 解码器**拒绝未知 JSON 字段**，"任意命令"根本没有字段可放；② 事务前置校验："请求中不得出现任意命令、Shell、绝对目标路径或 Nginx 配置片段"；③ 文件 API 自己拒绝 KPanel 数据目录、符号链接与内核虚拟文件系统写入，路径必须落在受管根内 |
| 权限模型 | **单管理员 + 认证门**，不是 RBAC：`Role` 只有 `admin`，但登录侧有密码 + TOTP + Passkey（WebAuthn）、登录限速、Session、审计。**"权限"体现在能力清单而不是角色**：37 条 `Capability{ID, Enabled, Reason, Methods}`，每条由运行时探测决定开关 |
| 只读降级 | `AgentHealth{Status, ReadOnly, Reasons[]}`：Agent 可整体进入只读态并**带原因**；前端顶部 `AgentBanner` 只在此刻出现（离线 / 协议不兼容 / 只读三态，各带标题 + 详情） |
| 并发正确性 | 每个资源带**基于真实产物算出的 `resourceVersion`**；写操作必须携带期望版本，不匹配返回冲突而不是静默覆盖 |
| 长任务边界 | Worker 由 `systemd-run`/OpenRC 托管，PTY 执行受信任入口，原始 ANSI 输出写**有界**日志，输入只从该任务的 `0600` FIFO 读并做长度 + NUL 校验 |

### 1.3 功能清单（按主题分组，标注我们有没有）

> "我们" = PCC。判定依据见 `docs/PROJECT-REVIEW.md` §2。

| 主题 | KPanel 有 | 我们有 | 判定 |
|---|---|---|---|
| 系统 | 概览、进程、systemd 服务、日志、磁盘分区、内核/时区/swap/DNS 调优（12 个 tuning item）、软件包、病毒扫描 | 部分（只读探测 + 内核相关写） | **我们没有**：分区管理、swap/时区/DNS 类调优、进程树 |
| 网络 | 网卡流量、端口占用、防火墙管理器（国家/IP/端口段放行）、SSH 登录防护 | 部分（HY2 端口放行三后端 + 复查回滚） | **我们有但不该学**：按国家放行（把 GeoIP 当授权条件） |
| 应用 | 应用市场（catalog 动态拉取 + 与脚本互认安装状态）、本地应用、Compose 部署 | 无（我们不做建站/装应用） | **我们没有、也不该补**：与 PCC 定位无关 |
| 容器 | Docker 全量（容器/镜像/网络/卷/Prune/Compose）、任意容器有界控制台、镜像更新检查 | 无 | **不该学**：把 Docker 纳进来等于重做一个面板 |
| 内核管理 | **无**（不管理 xray/mihomo/sing-box/hysteria2） | **有，且是核心**（四核探测 + kctl 写操作 + manifest 白名单动作 + PTY） | **我们有他没有**——这是 PCC 的护城河 |
| 订阅分享 | 只有**文件分享**（token 链接）与**集群公开分享**；**没有**代理订阅链接、没有节点导出 | **有**（四格式节点分享 + 订阅链接 + ECH 闸门 + 订阅管理） | **我们有他没有**；他的 token 分享可借（§2 V8） |
| 体检诊断 | 双层：原生探针（CPU/内存/磁盘/路由/延迟/测速/IP 质量）+ 第三方脚本增值；**版本化体检分 · v1**（性能 45% / 网络 55%） | 有（HY2 一键体检 14 项 + doctor） | **我们有但不如他规范**（§2 V5） |
| 安全 | TOTP/Passkey、登录限速、审计、`redact` 脱敏包、供应链 pin（image digest + agent sha256）、脚本可信性校验 | 有（脱敏、加固单元、证书核验） | 各有侧重；**他的"脚本可信性校验"我们没有**（§2 V2） |
| 监控 | 历史监控 + 检查项 + 通知、站点流量 | 部分（活动/任务/PTY） | **我们没有**：指标历史 |
| AI | 多 Provider/多模型 + 结构化工具直接读已掌握状态，默认人工确认 | 无 | **不该学**（§3 N5） |
| 其它 | 内置 Chromium 浏览器组件、音乐/相册/影院、虚拟机（含 VNC）、桌面模式 | 无 | **不该学**（§3 N4） |

### 1.4 交互设计

| 维度 | 他怎么做 | 证据 |
|---|---|---|
| 导航层级 | **一级侧栏 12 项、无二级折叠**：概览 / AI / 站点 / 应用 / Docker / 虚拟机 / 文件 / 终端 / 体检 / 集群 / 活动 / 设置。其余层次全部落在页内 Tab 与抽屉里 | `components/layout/AppShell.vue` 的 `navigation` 数组就 12 条 |
| 路由加载 | 36 条路由全部 `() => loadNavigationRoute(...)` 懒加载 + 侧栏 hover/空闲期**串行预热**（间隔 120ms），避免点击时白屏 | `AppShell.vue::prefetchNavigation` |
| 双模式 | 桌面模式（窗口/任务栏/分屏）与经典模式（侧栏+表单）**共享同一账户、同一 Agent、同一状态**，切的是界面不是系统 | `docs/desktop-icon-workspace.md` |
| 危险操作 | **不靠"输入固定确认词"当授权**：后端明确注释"Confirmation text is accepted for backward compatibility but **is not an authorization gate**"；前端的确认框**用一句话说清爆炸半径**（例：清空 iptables 全部规则与自定义链"可能影响网站、容器和其他服务"）；并有页面直接写"请核对目标和影响，**无需输入固定确认文字**" | `internal/dockerx/maintenance.go`、`FirewallManagerDialog.vue`、`DiskPartitionDialog.vue` |
| 长任务 | 任务列表是独立路由（`/activity?tab=jobs`）；进度**离开页面仍在跑**；Web 遇 502/503/504 **保持原业务状态并自动重连**；只有任务记录明确 `succeeded`/`failed` 才允许结束进度、关闭输入 | `docs/architecture.md`「后台交互任务」四条 |
| 错误呈现 | 统一 `Problem` 信封：`type/title/status/code/detail/requestId/retryable/fieldErrors` —— **`retryable` 与 `requestId` 是给界面用的**（决定是否显示"重试"、能否复制诊断号） | `internal/contract/types.go` |
| 全局状态 | `AgentBanner`：只在异常时出现一条，标题 + 详情 + 语气色（danger/warning），`role="status"` | `AgentBanner.vue` |
| i18n | zh-CN 为**键集合与回退真源**，en-US 必须满足同一 `LocaleMessages` 类型（**不允许多键少键**）；`{0}`/`{1}` 位置占位；英文按路由懒加载；**命令、路径、日志、终端、第三方原始错误保持原文不翻译** | `docs/internationalization.md`；三份词表 1,410–1,427 行 |
| 终端脚本的交互 | 一级菜单一页 17 组、编号 0–102（`系统工具` 子菜单编到 **102**）；`k` 命令有**中英双语别名**（`k 安装`/`k install`）；`k info` 打印整页命令用法 | `kejilion.sh:36953+`、`k_info()` |
| 终端里的危险操作 | **输入 `yes` 才继续**，最高风险做**两次确认**（"第一次确认：输入 yes 确认继续"）；这是**防手滑**（终端循环里一个回车就执行），不是安全边界 | `kejilion.sh:23764/24347/24852` |

### 1.5 部署与升级

| 维度 | KPanel | kejilion.sh |
|---|---|---|
| 安装入口 | **用终端脚本装**：`bash <(curl -fsSL https://kejilion.sh) app kpanel` —— 面板是脚本应用市场里的一个 app | `curl -sS -O https://kejilion.pro/kejilion.sh && chmod +x && ./kejilion.sh`；安装后即 `/usr/local/bin/k` + `/usr/bin/k` 符号链接 |
| 依赖 | 无运行时依赖：Go 单文件二进制（无 CGO）+ 静态前端；容器镜像按 digest 拉取 | 无依赖（POSIX shell + 常用命令），但**功能本身会装东西**（Docker、Nginx、MySQL…） |
| 是否 root 常驻 | **拆分**：Web `paneld` 非 root 容器（`read_only` 根、`cap_drop: ALL`、`pids_limit 128`、`mem_limit 256m`、`no-new-privileges`、内网 + 出口分开的两个网络）；**root 只给 Agent**，且 Agent 有 9 个 capability 白名单 + `SystemCallFilter` + `ReadOnlyPaths` 保护面板状态 | **整个脚本以 root 跑**，逐功能检查 `[ "$EUID" -eq 0 ]` 并在非 root 时提示 |
| 安装器自律 | `deploy/install.sh` 强制 `--agent-sha256` 与 `image@sha256`，支持 `--dry-run`，usage 里明确写"**只创建 KPanel 自己的文件与服务，不改 kejilion.sh、/home/web、Nginx 配置、防火墙规则或既有站点**" | 无安装器概念，脚本就地改系统 |
| 升级 | ① 面板自更新**只对"由脚本应用市场托管"的安装开放**（否则回 503 `self_update_unavailable`），且是**事务式**：有 `transaction` 目录与 `Recover()` 启动恢复；② 否则走 `k app kpanel` 复用脚本原生流程 | `00. 脚本更新`：只取远端前 200 字节 grep 出版本号（不整包下载）→ 比对 `sh_v` → 可选开 **cron 每天 02:00 自动更新** |
| 供应链 | 第三方脚本下载用 **commit + SHA256 双固定**（`KPANEL_SYSTEM_TUNING_MIRROR_COMMIT` + `..._SHA256`），校验失败即删 | 同左（这套常量就写在脚本里，供 KPanel 复用） |

### 1.6 与 `kejilion.sh` 的关系：两套逻辑怎么防漂移

**结论：Web 版不复用脚本的"逻辑"，只复用脚本的"协议"。** 四条机制，从粗到细：

1. **脚本侧自声明协议版本**。`kejilion.sh` 顶部与各功能区出口带版本常量：`KPANEL_WEB_CERTIFICATE_PROTOCOL_VERSION="1"`、`KPANEL_APP_CONCURRENCY_PROTOCOL_VERSION="1"`、`KPANEL_LOCAL_APPS_PROTOCOL_VERSION="1"`、`KPANEL_SYSTEM_TUNING_PROTOCOL_VERSION="1"`…… 全文 **698 处 `KPANEL_*`** 引用。KPanel 看到常量 + 对应函数名都存在，才认为这项能力可用。
2. **发现时校验"这个脚本是不是可信的那一个"**：固定候选路径 `/usr/local/bin/k`（**不接受调用方传路径**）→ `EvalSymlinks`+`Abs`+`Clean` → 必须是常规文件、1 KB–4 MB、**组/其他不可写**（`perm & 022 == 0`）→ 所有者与**从它到 `/` 的每一级父目录**都可信 → 内容含 license 标记 → 内容**同时包含**要求的协议常量与函数名。任一不满足 = 该能力不可用（fail-closed）。
3. **不给机器接口就先别开 Web 写**。`docs/architecture.md` 原话层意思：脚本没有机器接口时**先改造 `kejilion.sh`，再开放对应 Web 写入**；需要写脚本已定义的外联配置时，要么调脚本的非交互协议、要么消费同一权威模板、要么用双方共享的生成器——**"直接写入共享目录不代表可以另写一套配置"**。
4. **能力清单把"缺协议"变成用户可执行的一句话**。37 条 `Capability` 里 9 条的 `Reason` 直接点名脚本：`请更新本机 kejilion.sh 以启用体检协议` / `kejilion.sh 网站删除协议不可用` / `当前脚本不支持访问密码管理，请先更新配套脚本`。

配套的还有两份"防漂移纪律文件"：`docs/ecosystem-parity.md`（建任何页面/API 前必须回答的 **10 个问题**，含"哪些校验是防攻击/注入/竞态，哪些只是阻止管理员操作？**后者必须删除**"）与 `docs/external-config-sources.md`（外联配置来源登记 + 版本/摘要固定）。

**这正好命中 PCC 当前最大的真实性缺口**（`docs/PROJECT-REVIEW.md` §1 结论 3：`kctl.sh` 没随安装下发，RN 2/4、CC 0/4，一半功能在真机上是回退态而界面像"支持"）。命中的不是代码，是**机制**：PCC 有 `kernelcli.status_all()` 算出 `import_path`（cli/fragment/native-cli/unsupported），但没有把这份真相**抬到全局并给人一句"怎么办"**。

---

## 2. 它做对了什么（值得学，按价值排序）

> 每条 = 机制 + 一句"我们能怎么用"。按对 PCC 的边际价值排序，不是按他项目内部的实现规模。

**V1. 能力清单 = 运行时探测 + 可执行原因 + 方法集，而不是角色开关**
机制：`Capability{ID, Enabled, Reason, Methods}` 每次由真实探测决定（`siteWriteErr == nil`、`dockerAvailable`），禁用时 `Reason` 写成**用户能照做的一句话**（"请更新本机 kejilion.sh 以启用体检协议"），`Methods` 声明这条能力覆盖哪些 HTTP 动词；前端据此灰化入口而不是猜。
**我们能怎么用**：PCC 的 `server/pcc/kernelcli.py::status_all()` 已经算出四核 `import_path`（四档路径），把它提升为 `GET /api/system/capabilities` 的唯一真源，每条给出 `enabled/reason/tier/methods`，前端所有"内核写操作"入口统一读它——一次消灭"每张卡片各自置灰"。

**V2. 消费外部 CLI 前先验"这个文件可信且版本对"（fail-closed 六道闸）**
机制：固定路径 → 解析符号链接 → 常规文件 + 尺寸区间 → 组/其他不可写 → 所有者与每级父目录可信 → 内容含许可标记 → 内容包含**指定协议常量 + 函数名**。任何一步失败即能力不可用，绝不"先跑跑看"。
**我们能怎么用**：PCC 装 `kctl.sh` 时用同一套闸（路径白名单 + `kctl capabilities` 自报版本 vs PCC 期望版本区间），并把结果落进 V1 的能力清单；`kctl` 旧版/被替换/权限过宽都变成一条明确 `reason`，而不是运行到一半报错。

**V3. 只对"有机器接口"的能力开 Web 写；没有接口就先去改 CLI**
机制：`docs/ecosystem-parity.md` 的门禁——"没有稳定脚本接口时**登记为适配缺口**，不得先做一套 KPanel 专属实现"；"不接受参考脚本后在 Go/TS 里重新拼一份模板"；"增加的校验和事务只能包裹脚本业务，不能成为另一套默认值/模板/生命周期"。
**我们能怎么用**：给 PCC 立一条同款门禁写进工程约定：**UI 上出现某个写操作，前提是 `kctl` 有对应非交互子命令**。这条直接解释并封住"HY2 面板新入口已上线但 `kctl` 修订号还是 11"这类漂移。

**V4. 危险操作把"爆炸半径"写进确认文案；确认词不当授权**
机制：后端明确"confirmation 文本为向后兼容保留，**不是授权闸门**"，安全靠类型化参数 + 前置校验 + 校验后复查；前端确认框句式是"确认……吗？这会清空 X（包括 Y），可能影响 Z"，并有页面直写"无需输入固定确认文字"；终端侧则相反，保留 `输入 yes`（甚至两次）**当防手滑**。
**我们能怎么用**：PCC 现在只有一段 `risk` 文字（REVIEW §5.2 #5）。照抄他的句式：放行端口/删节点/apply 分流前，生成**具体影响清单**（哪个端口、哪个文件、会断几秒、撤销方式），红色主按钮唯一化；**同时明确"不引入固定确认词"**，免得又加一层只挡管理员不挡攻击的摩擦。

**V5. 体检：版本化指数 + 固定探针 + 每探针资源预算 + 部分结果语义**
机制：打分公式**带版本号**（`KPanel 体检分 · v1`，性能 45% / 网络 55%），阈值明说"是 KPanel 自己的分级，上游接口没定义"；每个探针写死资源边界（约 1.2 秒 / 64 MiB 临时文件 / 下载 8 MiB 上传 2 MiB / 3 分钟上限）；探测目标**固定**，不接受用户传 URL；失败保留已完成部分并**在日志里写明失败原因**；只映射上游 8 个字段，其余字段不落库。
**我们能怎么用**：PCC 已有 HY2 体检 14 项，但结论是"一堆布尔"。加一层 `doctor-score v1`（含公式版本 + 权重 + 每项预算 + 固定判据），并把"部分成功"显式化——这正是"界面状态必须能在机器上找到证据"（REVIEW §4.1）的落地形态。

**V6. 长任务四段式契约：独立 worker / 有界日志 / 重启可续 / 终态唯一**
机制：`systemd-run --no-block` 起 worker（不吃 Web 进程生命周期）→ PTY 执行受信任入口、ANSI 原文进**有界**日志、输入只从 `0600` FIFO 读且校验长度与 NUL → Agent 重启后按 backend 查原 unit / PID file，仍在跑就保留任务，明确结束且无结果才标 `interrupted` → **只有 `succeeded`/`failed` 才允许结束进度**，502/503/504 保持原状态自动重连。
**我们能怎么用**：PCC 的 `api_tasks.py` + `api_pty.py` 已有骨架，缺的是"终态唯一"与"网络抖动不改变业务状态"这两条纪律——把 `Activity` 页的进度结束条件从"请求成功"改成"任务记录说终态"，并给 `interrupted` 一个独立措辞。

**V7. 一级导航 + 页内分层（12 项封顶），不靠多级菜单藏功能**
机制：侧栏就是 12 条扁平项，二级信息用 Tab/抽屉/上下文切换；路由全部懒加载 + 侧栏预热。
**我们能怎么用**：PCC 现在是"服务端 → 1 多节点管理 → 9"三级（REVIEW §1 第 6 条：单节点导出藏在三级、中继被塞进标着"客户端管理"的菜单）。按他的口径做一次 IA 收敛：**任何功能≤2 次点击可达**，把"服务端/客户端"从导航层降级为页内 scope 切换。

**V8. 分享用"token 化只读链接 + 独立公开路由"**
机制：公开路由 `/share/:token`、`/share/file/:token` 带 `public: true, skipSessionCheck: true`，与登录态彻底分离；页面自身不持有远端凭据。
**我们能怎么用**：PCC 的订阅分享已经强于他（四格式 + 订阅链接 + ECH 闸门），但"公开只读页不继承管理员 session"这条要显式自检——订阅链接泄露的爆炸半径应当只用 token 决定，不能顺带带出任何管理面能力。

**V9. 统一错误信封，把 `retryable` / `requestId` 做成给界面用的字段**
机制：`Problem{title, status, code, detail, requestId, retryable, fieldErrors}`；前端据 `retryable` 决定显示"重试"，据 `requestId` 给"复制诊断号"。
**我们能怎么用**：PCC 有 32 处静默 `catch {}`（REVIEW §5.1 错误态 2/5）。先统一错误信封（后端已有 `error` 结构，扩 `retryable`+`request_id`），再让前端错误边界三按钮（重试 / 看日志 / 复制诊断）直接吃这两个字段——一次改动同时修 §5 的 #8。

**V10. 供应链钉死：镜像 digest + 二进制 sha256 + 第三方脚本 commit+sha256**
机制：安装器强制 `--agent-sha256` 与 `image@sha256`；下载第三方脚本用 commit + SHA256 双固定，校验失败即丢弃；面板自更新只对"由脚本托管"的安装开放且带事务回滚。
**我们能怎么用**：PCC 的 `install.sh` 已有失败隔离与证书核验，但内核二进制/`kctl.sh` 下发没有摘要钉死。给四核的下载与 `kctl.sh` 下发各加一行 sha256 期望值，天然接上 V2 的"版本对不对"。

---

## 3. 它不适合我们（不该照搬）

**N1. AGPL-3.0 的代码一行都不能进 PCC（法律边界，不是口味问题）**
KPanel 是 AGPL-3.0-only。PCC 若并进它的实现，整个分发就受 AGPL 传染（含网络服务条款）。本文只描述机制、不抄实现，就是这个原因。同理：KPanel 的 Vue 组件、`internal/agent` 任何函数体都不可参考着改写成 TS/Python（"翻译式抄袭"同样构成衍生）。**只借机制名与交互模式。**

**N2. 双模式工作台（桌面模式 + 经典模式）是把 UI 成本翻倍的奢侈品**
他为此维护了窗口几何/贴边/分屏比例的有界快照、≤760px 窄屏不写回桌面布局、跨浏览器登录恢复同布局……`docs/desktop-icon-workspace.md` 一篇就 100+ 行全是边界条件。PCC 前端 16,690 行、移动端只有 43 处 `sm:`（REVIEW §5.1），先做双模式等于在沙地上盖二楼。**该学的是"同一状态两种视图"的思路，不是"两套壳"。**

**N3. root 常驻范围过大，且他为此付出了 `ProtectSystem=false` 的代价**
他的 Agent 是 `User=root`，`ProtectSystem=false`、`ProtectHome=false`（理由写在 unit 注释里：文件管理器以 `/` 为根、`ReadWritePaths=/` 在部分 systemd 版本不生效）。也就是说：**为了"文件管理器能管整机"，他把 systemd 最强的一道只读保护让掉了**，改用应用层"类型化文件 API"当写边界。PCC 现在的 `ProtectSystem=full` + `ReadWritePaths` 白名单（`install.sh:446+`）在这一点上**比他更严**，不要为了抄"全盘文件管理"而退回去。要抄的是**拆分思路**（Web 进程降权 + 特权面单独收口），不是"根目录全开"。

**N4. 功能广度已经进入"每个都不深"的区间，还带娱乐向模块**
441 篇文档、366 个 release、内置 Chromium 浏览器、音乐/相册/影院、虚拟机 VNC、AI 助手、按国家放行防火墙……对一个**单管理员面板**而言，这是维护面而不是能力面。PCC 的定位是"四内核控制面"，抄广度等于自杀：`Hy2Workspace.tsx` 已经 4,060 行、10 个 Tab（REVIEW §5.1），再加主题就是加债。

**N5. "AI 助手直连宿主机状态" 在 PCC 场景是风险放大器**
他默认"人工确认 + 高风险始终确认"，但那是在他有完整类型化动作层的前提下。PCC 的写操作还在"一半走 `kctl`、一半走回退路径"的状态（REVIEW §1），此时接 AI = 让模型去操作一个自己都不确定走哪条路的系统。**先有 V1/V2/V3 的确定性，再谈 AI。**

**N6. 一键脚本的"什么都装"风格 + 7 份整脚本翻译副本**
kejilion.sh 单文件 3.7 万行 / 742 个函数 / 一级菜单编号到 102；`cn/en/ir/jp/kr/ru/tw` 各存一份**完整翻译副本**（各约 3.75 万行），靠 `to-en.py`/`to-fa.py` 生成 + `test_cn_script_sync.sh` 做**逐字节比对**兜底。这是"翻译靠复制文件、漂移靠测试兜"的样板——对比 KPanel 的"同类型键集合 + 中文回退真源"（§1.4 i18n），高下立判。PCC 要做 i18n 就走键集合路线。
另外他默认开启**匿名统计**（`send_stats`，默认发国家/OS/架构/版本/动作到自家 API，`ENABLE_STATS=false` 才关）。机制本身可借（子 shell 异步、2 秒限流、永不阻塞 UI），**默认开**不可借。

**N7. 发版节奏不可复制**
5 个月不到（创建 2026-07-27 至 2026-12-07）发 366 个 release（含 RC）、近 30 天 201 次提交、每版一份验收档。这是**全职维护 + 已有用户基数**的产物。PCC 现在 1109 项测试 60.7s 全绿但"界面从没被会看图的人看过"（REVIEW §5 前提）——先把验收闭环补上，再谈节奏。

---

## 4. 横向对照表

> 评分口径：**◎ 强/成熟 · ○ 够用 · △ 弱/缺口 · ✗ 无**。PCC 一列依据 `docs/PROJECT-REVIEW.md` §2/§4/§5 与本轮直读代码。

| 维度 | **KPanel** | **kejilion.sh** | **PCC** | 谁强 / 我们该补什么 |
|---|---|---|---|---|
| **安装与升级** | ◎ 由终端脚本装（`app kpanel`）+ digest/sha256 钉死 + 事务式自更新（带 `Recover`）+ 安装器明确"不碰别人的文件" | ○ `curl` 单文件到 `/usr/local/bin/k` + 版本号 grep 自更新 + cron 每日自动更新；**无回滚** | ○ `install.sh` 870 行、安装与更新都重刷加固项、部署打 tag、失败隔离；**无摘要钉死、无事务回滚** | KPanel 最强 → 拓 V10 + 事务式升级；PCC 的"更新也重刷加固"比两边都细，**保留** |
| **权限** | ◎ 非 root Web + root Agent（Unix Socket、不开 TCP）+ 9 cap 白名单 + 登录限速/TOTP/Passkey + 审计 | ✗ 全脚本 root，逐功能自查 `EUID` | ○ 服务端进程 **root** 跑（`install.sh` 单元无 `User=`）+ `ProtectSystem=full` + `ReadWritePaths` 白名单；SSH 执行器默认 `root@` 远端 | KPanel 的结构更好、PCC 的 systemd 加固更严。**中期**：把"高危写"收进独立小进程；**立刻**：不加宽权限 |
| **危险操作** | ◎ 说清爆炸半径 + "确认词不是授权" + 后端校验/复查/回滚 | ○ `输入 yes`（最高风险两次确认）= 防手滑 | △ 只有一段 `risk` 文案，靠用户自己读（REVIEW §5.2 #5） | KPanel 明显强 → 拓 V4（P0） |
| **任务与日志** | ◎ 独立 worker + 有界 ANSI 日志 + `0600` FIFO 输入 + 重启按 backend 续看 + **终态唯一** + 5xx 自动重连 | ○ 后台工作区（编号任务，终端里切窗） | ○ `api_tasks.py`/`api_pty.py` 有骨架；缺"终态唯一"与"抖动不改业务状态" | 拓 V6；不用抄他的 systemd-run（我们已有 PTY 通道） |
| **内核管理** | ✗ 完全不碰（无 xray/mihomo/sing-box/hy2） | ○ 只管装（Docker/BBR/系统），不管理代理内核 | ◎ **四核探测 + `kctl` 写操作 + manifest 白名单动作 + 能力缓存**——但真机 `kctl` RN 2/4、CC 0/4 | **PCC 独有优势，别人抄不走**；短板是"能力没下发"而不是"能力不够" |
| **订阅分享** | △ 只有文件分享（token）/集群分享；无订阅链接、无节点导出 | ○ 建站分享/流量，无代理订阅 | ◎ 四格式节点分享 + 订阅链接 + ECH 闸门 + 订阅管理/分享页 | PCC 最强 → 只向 KPanel 借 V8"公开页不继承 session" |
| **体检诊断** | ◎ 版本化指数 v1 + 每探针资源预算 + 固定探测目标 + 部分结果语义 + 第三方增值分层 | ○ 一堆检测脚本（systemd 检测 + 第三方跑分），结论是终端文本 | ○ HY2 体检 14 项 + doctor，结论是布尔；**无分数版本、无预算声明** | 拓 V5（把"布尔"升级成"可解释的分"） |
| **移动端** | ○ 有桌面/经典双模式，明确 ≤760px 窄屏语义（不把手机尺寸写成电脑布局） | ✗ 终端 TUI，天然无移动端 | △ 全站 43 处 `sm:`/7 处 `md:`（16,690 行），表格靠横滚（REVIEW §5.1） | 双方都不强；**已在 REVIEW §5 覆盖**（#12），不重复立项 |
| **i18n** | ◎ 三语（zh-CN/en-US/zh-TW）；键集合**类型对齐**、中文为回退真源、`{0}` 占位、英文懒加载、命令/日志不翻译 | △ 7 份整脚本翻译副本 + python 生成器 + 字节比对测试（能跑，但漂移风险高） | ✗ 无 i18n 框架；`StatusPill` 未知状态**回落英文原文**（中英混排，REVIEW §5.2 #1） | KPanel 最强 → 拓 V-next（见 §5 建议 2 附注）；先修"回落原文"这一处最小的 |

---

## 5. 给 PCC 的 5 条采纳建议

> "改什么 → 借哪个机制 → 量 → 会不会打到 1109 项测试"。
> **测试冲突的口径已实测**：48 个测试文件共 **1109 个 `def test`**；其中只有 **3 个文件**（58 项）读 `web/src/`——`test_conflict_messages.py`（15，断言冲突文案）、`test_console_nav.py`（22，测纯函数 `web/src/lib/consoleNav.ts`）、`test_hy2_create_options.py`（21，用 node 真跑 `web/src/lib/hy2CreateForm.ts`）。**其余 1,051 项与前端文件无关。** 所以：改 `.tsx` 结构与样式≈零冲突；只有动那两个 `lib/*.ts` 纯函数契约或改冲突文案才会红。

| # | 改什么（具体到模块） | 借鉴哪个机制 | 量 | 与 1109 项测试冲突 |
|---|---|---|---|---|
| **1** | **能力状态条一次成型**：把 `kernelcli.status_all()` 提为 `GET /api/system/capabilities`（每核：`tier`（cli/fragment/native-cli/unsupported）、`enabled`、`reason`（**用户能照做的一句**：如"该主机的 `kctl.sh` 未安装，请部署修订号 ≥12"）、`methods`）；顶部全局条常驻"哪些能力已降级 + 一句话怎么办"；所有内核写入口读同一份 | KPanel 的 `Capability{ID,Enabled,Reason,Methods}` + `AgentBanner`（异常才出现、标题+详情+语气） | **M** | 低。读现有数据、不改 `supports()` 语义 → `test_kernelcli.py`（17）不动；不碰 `consoleNav.ts` → 不碰 `test_console_nav.py`。**注意**：别在 `role.py::capabilities()`（被 `test_capability_gates.py` 14 项锁死）里加字段，新增独立端点/新键即可 |
| **2** | **状态文案收敛**：`StatusPill` 未知状态不再回落英文原文，改"未知（raw）"；`TONE`/`Badge` 共用一张表；错误信封加 `retryable` + `requestId`，前端错误边界三按钮（重试/看日志/复制诊断） | KPanel 的 i18n"键集合类型对齐 + 中文为回退真源 + 不翻译命令/日志" + `Problem{retryable,requestId}` | **S** | 低-中。`ui.tsx` 无测试直读；**但**改文案可能触及 `test_conflict_messages.py`（15 项按 grep 命中"正在运行/conflict"）→ 只加中文兜底、不改既有句式即安全 |
| **3** | **危险操作影响清单**：放行/撤销/删除节点/apply 分流前，弹一个**生成式影响面板**（端口、将改的文件、预计断流秒数、撤销方式、失败快照回滚点），红色主按钮唯一化；**明确不引入固定确认词** | KPanel "确认框说清爆炸半径 + confirmation 不是授权闸门 + 权限在参数不在口号" | **M** | 低。属纯前端新增组件；后端已有 `risk`/回滚信息可拼装。不碰 `hy2CreateForm.ts` 即可（若在创建表单里加同款面板，则需同步 `test_hy2_create_options.py` 的 21 项纯函数断言 → 建议**先做非创建类操作**） |
| **4** | **长任务终态唯一**：`api_tasks.py` 结束条件从"HTTP 成功"改为"任务记录 `succeeded`/`failed`"；新增 `interrupted` 措辞；5xx/网络错误保持原业务状态并自动重连；日志**有界**并声明上限 | KPanel 后台交互任务四段式（worker 独立 / 有界日志 / 重启续看 / 终态唯一 + 5xx 重连） | **M** | 中。可能触及 `tests/test_activity.py` 与任务相关断言；改的是**判定条件**不是数据结构，预计 1–3 项需同步更新，需在 PR 里点明 |
| **5** | **体检升级为可解释的分**：`doctor-score v1`（版本化公式 + 权重 + 每个探针的资源预算与超时 + 固定判据），失败保留已完成部分并在日志写明原因；第三方脚本能力单列为"增值"，不进主分 | KPanel `体检分 · v1`（版本化指数、每探针预算、固定探测目标、部分结果语义、字段白名单） | **M** | 低-中。`test_hy2_doctor.py` 断言现有 14 项口径 → **只增不改**（新增 `score` 段落，保留原 14 项字段），冲突可控 |

**共同的"不做"清单**（写进本文件以免下次又被提议）：不抄双模式桌面、不抄 Docker/建站/应用市场、不引入 AI 操作宿主、不为了"文件管理全盘"退掉 `ProtectSystem=full`、不做 7 份翻译副本。

**如果只能做一条：做 #1。** 它同时修掉 REVIEW §1 结论 3（真实性缺口）、§4.2（kctl 缺失时用户看到什么）、§5.1 错误态 2/5 的一半，且**低冲突、不动生产、不改 RN/CC**。

---

## 6. 与 `docs/PROJECT-REVIEW.md` §5（Web 美化）去重

> 原则：REVIEW §5 已列的**不重复立项**，只标"已覆盖"并补它没写的。

| 本文条目 | 与 REVIEW §5 的关系 | 处理 |
|---|---|---|
| V1 能力清单 + 全局状态条 | **部分已覆盖**：§5.2 #8「`kctl` 不可用做成顶部全局条」、§6 第 1 批 ④ | **已在 REVIEW §5 覆盖**（条目的"存在性"）；本文只补**新增内容**：`Capability{ID,Enabled,Reason,Methods}` 的**数据结构**与"reason 必须是用户可执行的一句话"这条硬要求 |
| V4 危险操作影响清单 | **已覆盖**：§5.2 #5「影响清单面板 + 红色主按钮唯一化」 | **已在 REVIEW §5 覆盖**；新增的是"**不引入固定确认词**"这条判断（防止执行时跑偏成"输入节点名才许删"） |
| V7 一级导航 + 页内分层 | **未覆盖**（§5 讲视觉，§1 第 6 条只点了入口位置错） | **新增**：≤2 次点击可达 的 IA 硬指标 |
| V5 体检分数化 | **未覆盖**（§5 无体检条目，§5.2 #11 只讲图表占位） | **新增** |
| V6 任务终态唯一 | **未覆盖**（§4.2 只讲错误路径，§5.2 #7/#8 讲骨架屏与错误边界） | **新增** |
| V2/V3/V10 脚本契约与供应链 | **未覆盖**（§4 讲质量维度，未涉及外部 CLI 契约） | **新增** |
| V8 公开分享页不继承 session | **未覆盖** | **新增** |
| V9 错误信封 `retryable`/`requestId` | **部分已覆盖**：§5.2 #8 三按钮 | **已在 REVIEW §5 覆盖**（按钮）；新增的是**后端字段契约**（这是 #8 能落地的前提） |
| i18n 键集合路线 | **部分已覆盖**：§5.2 #1（状态色中文兜底）只解决"回落英文" | **已在 REVIEW §5 覆盖**（最小修复）；新增的是**"若要做完整 i18n，走键集合+中文回退真源，不做多份副本"**的路线选择 |
| 移动端 | **已覆盖**：§5.2 #12 | **已在 REVIEW §5 覆盖**，本文不重复 |
| 表格密度 / 卡片嵌套 / 骨架屏 / 对比度 / aria / 图表占位 | **已覆盖**：§5.2 #2/#3/#7/#10/#9/#11 | **已在 REVIEW §5 覆盖**，本文不提 |
| §5.3 开源借鉴表（3x-ui/metacubexd/beszel/cockpit…） | 本文与它**同层但不同对象** | 不冲突；建议把 KPanel/kejilion.sh 一句摘要并入 §5.3 的"已评估"名单，指向本文件 |

---

## 附：本轮证据清单（可复现）

```text
# 元数据（2026-12-07 UTC 实测）
curl -s https://api.github.com/repos/kejilion/KPanel        # 547★ / AGPL-3.0 / Go / pushed 2026-12-04
curl -s https://api.github.com/repos/kejilion/sh            # 3588★ / Apache-2.0 / Shell / pushed 2026-11-24
curl -s https://api.github.com/repos/kejilion/KPanel/languages
curl -sI "https://api.github.com/repos/kejilion/KPanel/releases?per_page=1"   # Link: ...page=366
curl -s "https://api.github.com/search/commits?q=repo:kejilion/KPanel+committer-date:>2026-11-07"  # 201
curl -s "https://api.github.com/search/commits?q=repo:kejilion/sh+committer-date:>2026-11-07"      # 17

# 源码（浅克隆直读，未执行其中任何脚本）
git clone --depth 1 https://github.com/kejilion/KPanel.git   # 117 MB
git clone --depth 1 https://github.com/kejilion/sh.git        # 12 MB
```

**读过的关键文件**（KPanel）：`docs/architecture.md`、`docs/ecosystem-parity.md`、`docs/diagnostics.md`、`docs/internationalization.md`、`docs/desktop-icon-workspace.md`、`internal/contract/types.go`、`internal/agent/server.go`（能力清单 37 条）、`internal/sites/recipe_jobs.go`（`findTrustedKejilionScript`）、`internal/jobcontrol/jobcontrol.go`、`internal/dockerx/maintenance.go`、`deploy/systemd/kejilion-agent.service`、`deploy/compose/compose.yml`、`deploy/install.sh`、`web/src/router.ts`、`web/src/components/layout/AppShell.vue`、`web/src/components/layout/AgentBanner.vue`、`web/src/components/common/ModalDialog.vue`。
**读过的关键文件**（kejilion.sh）：`kejilion.sh`（菜单 36953+、`k_info`、`send_stats`、`kejilion_update`、`kpanel_backup_center_dispatch`、`KPANEL_*` 协议常量 698 处）、`tests/test_cn_script_sync.sh`、`cn/en/ir/jp/kr/ru/tw/kejilion.sh`（副本尺寸）。
**PCC 侧核对**：`docs/PROJECT-REVIEW.md`、`server/pcc/kernelcli.py`（`status_all` 四档 `import_path`）、`server/pcc/role.py`、`tests/`（48 文件 / 1109 项 / 仅 3 文件读 `web/src`）、`install.sh:446+`（单元加固）。

**未做**：没有启动任何服务，没有连 RN/CC，没有执行 `install.sh` / `kejilion.sh` / 任何测试脚本；没有修改 PCC 代码。本文是唯一新增文件（另在 `docs/PROJECT-REVIEW.md` 加一行索引）。
