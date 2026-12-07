# PCC 2.0 UI 变更记录（PCC_UI_CHANGELOG.md）

> 本次范围：**纯前端**。后端接口、数据库、订阅协议、四个内核脚本、Share-Service 全部未改动。
> 基线提交：`8fca791` · 分支：`pcc/2.0-implementation`

---

## 1. 设计系统（新增 / 重写）

| 文件 | 变更 |
|---|---|
| `web/src/index.css` | **重写** Token 体系：新增 `--line-strong / --faint / --ok / --warn / --danger / --info / --accent-soft`；统一 `h1/h2/h3`、`.card`、`.btn*`、`.input`、`.table`、`.tag`、`.kbd`；**保留**旧类名 `.th/.td/.row/.table-wrap/.animate-in` 与终端工作区样式（其它页面仍在用） |
| `web/tailwind.config.js` | 映射全部语义色到 Tailwind（`text-ok`、`bg-danger-soft`…），新增 `line-strong`/`faint` |
| `web/src/components/ui.tsx` | **重写**：Badge 语义色改用 token（不再用 emerald/amber/red 荧光色）；新增 `PageHeader`、`Tabs`、`StatCard`、`Toolbar`；`Modal` 更轻的遮罩与更大圆角；`EmptyState` 支持 `compact`；`Toast` 适配浅色 |
| `web/index.html` | 移除 `class="dark"`（默认浅色，避免首屏闪深色） |
| `web/src/lib/store.tsx` | 主题默认值 `dark` → `light`（深色仍可在侧栏切换） |

---

## 2. 布局与导航

**`web/src/components/Layout.tsx`（重写）**

- 侧栏 228px（原 240），白底 + 1px 右边框；选中项 `accent-soft` 背景。
- 导航严格按角色（产品要求 §8）：
  - Server：总览 / 内核管理 / 一键部署 / 统一订阅 / 分享管理 / 活动与日志 / 系统设置
  - Client：总览 / 内核管理 / 订阅管理 / 代理出口 / 活动与日志 / 系统设置
- **PTY 终端降级为辅助入口**（侧栏底部），不再占主导航。
- 去掉「主机管理 / 拉取配置 / 协议工作台 / 创建节点」等重复或失效入口。
- 内容区 `max-w-[1400px]` 居中；顶栏 48px 显示页面标题 + 角色徽标。

---

## 3. 页面

### 3.1 首页 `pages/Dashboard.tsx`（重写）

结构（自上而下）：

1. **页头**：主机名 / OS / 架构 + 采集时间 + 刷新
2. **资源**：CPU、内存（含用量 GiB）、磁盘（含 GB）、网络（上下行速率 + 累计）、运行时间（含 load/swap）
3. **内核状态**：Xray / Mihomo / Sing-box 卡片（状态、版本、节点数、最近检查、进入工作区）+ **HY2 只读卡**
4. **快捷操作**：一键部署 / 内核管理 / 订阅 / 分享 / 终端（按角色与能力裁剪）
5. **告警与最近异常**：各最多 5 条

数据全部来自 `GET /api/dashboard`（真实采集并落库），无静态假数据。

### 3.2 内核列表 `pages/Cores.tsx`（重写）

- 三个完整内核卡片（官方图标、状态、版本、节点、配置校验、协议数）。
- **Hysteria2 独立一张只读卡**：只显示是否运行、状态未知时明确写「状态未知」，无进入按钮。
- 右上「扫描本机」调用既有 `POST /api/hosts/{id}/scan`。

### 3.3 内核工作区 `pages/KernelWorkspace.tsx`（**新增**）

统一一套 Tab：**概览 / 节点 / 协议 / 配置 / 服务 / 日志**，替换原 599 行的 `CoreDetail.tsx`。

- **概览**：服务状态、安装/版本、节点数、配置校验、目录与路径、最后检查；右侧「协议」「常用操作」。
- **节点**：表格（勾选、名称、协议、传输、地址、端口、状态、来源）+ 搜索 + **批量删除（二次确认）** + 「添加节点」。
- **协议**：展示该项目清单里的协议（**不硬编码统一列表**），创建入口来自 manifest 的 `nodes` 组动作。
- **配置**：校验/备份/恢复（调用原项目动作）+ 配置路径 + 明确说明「不在 Web 直接编辑原始文件」。
- **服务**：启停/重启（走 manifest 动作，高风险需确认）+ 状态。
- **日志**：通过原项目日志动作读取。

所有写操作最终都走 `POST /api/actions`（manifest 白名单），不重写协议生成逻辑。

**HY2 例外**：`/cores/hysteria2` 不再渲染 Tab，只给只读状态页 + SSH 提示；实测页面 **0 个 Tab、0 个操作按钮**。

### 3.4 创建节点（Web-first）

- 「添加节点」打开 `ActionRunner` 弹窗（既有组件），**优先选择带参数的 `.batch` 非交互动作**（如 `node.create.batch`），PTY 菜单只作兜底。
- **新增中文参数标签映射**（`components/ActionRunner.tsx`）：`protocol→协议`、`port→端口`、`server_addr→服务器地址`、`domain→域名`、`dry_run→仅预览` 等 30+ 项；原始 key 作为 hint 保留。
- 弹窗内展示动作标题、风险徽标、置信度、说明，参数按 manifest schema 渲染（enum/bool/port/string/path/multiline）。

### 3.5 订阅

- `pages/Subscription.tsx`：补 `PageHeader`（原来没有 h1）；四通道状态卡 + 订阅列表 + 创建向导 + 访问记录。
- `pages/ClientSubPanel.tsx`：补 `PageHeader`（Client 角色），保存链接 / 同步全部 / 单内核 / 预览。

---

## 4. 删除的页面（去重与清理）

| 删除文件 | 原因 | 替代 |
|---|---|---|
| `pages/Hosts.tsx`、`pages/HostDetail.tsx` | 多主机 Agent 时代残留，与双角色架构冲突 | 本机 identity（`selfhost`） |
| `pages/Pull.tsx` | 一次性密钥模型已被四合一订阅取代 | `/subscription` |
| `pages/Studio.tsx`、`pages/Create.tsx` | 与内核工作区重复（都调 `/api/pty/actions`） | 内核工作区「协议」Tab |
| `pages/Nodes.tsx` | 节点列表已并入内核工作区 | 工作区「节点」Tab |
| `pages/Clients.tsx`、`pages/LanDistribution.tsx` | 客户端观测页与新导航不符，且大量依赖旧主机模型 | 内核工作区（按角色） |
| `pages/ServerInfo.tsx` | 无路由引用的死代码 | — |
| `pages/CoreDetail.tsx` | 被 599 行的单页堆叠实现，改为工作区 | `KernelWorkspace.tsx` |

**保留的组件与页面**（未重写）：
`Login`、`ChangePassword`、`NodeConsole`（真实双向 PTY）、`Operations`、`Security`、`Settings`、
`Sharing`、`Deploy`、`Egress`、`ActionRunner`/`TaskDrawer`、`Terminal`、`KernelIcon`、`lib/api.ts`、`lib/store.tsx`。

---

## 5. 路由变化

```
/                    总览
/cores               内核列表（3 完整 + HY2 只读）
/cores/:projectId    内核工作区（HY2 为只读页）
/deploy              一键部署（Server）
/subscription        订阅（Server 统一订阅 / Client 订阅管理）
/sharing             分享管理（Server）
/egress              代理出口（Client）
/operations          活动与日志
/settings            系统设置
/security            安全与审计
/console             原生菜单 / 终端（辅助）
*                    → /
```

---

## 6. HY2 调整说明（只调 UI，不动后端）

- 首页：只读卡片（状态 / 版本 / 「请通过 SSH 管理」），无进入按钮。
- 内核列表：只读卡，无链接。
- `/cores/hysteria2`：只读状态页，无 Tab、无操作按钮。
- 订阅：**后端仍保留 HY2 通道**（见 `PCC_UI_API_GAPS.md` §4），UI 未删除任何订阅能力，也未改动订阅数据。

---

## 7. 追加：站点标题、账户资料、内核安装、分享 Tab（本轮）

| 需求 | 实现 |
|---|---|
| 网页标题自定义 | 新增 `GET/PUT /api/system/settings` + `GET /api/site`；设置页「站点标题」卡；侧栏与登录页同步显示；保存后即时生效 |
| 修改用户名 / 头像 / 密码 | 新增 `PATCH /api/me/profile`、`POST /api/me/avatar`；设置页「我的账户」卡：7 种头像配色 + 最多 4 字文字、用户名编辑、改密（改密后强制重新登录） |
| 一键部署遇到未安装内核 | `batch.detect()` 新增 `state`：`ready / no_entry / not_installed`；部署页面顶部新增「内核与服务安装」面板，可一键安装缺失内核（调用原项目 `core.install.server`） |
| 客户端一键安装 | Client 导航新增「一键安装」(`/setup`)：只安装三个客户端内核与服务文件（`core.install.client`），不含协议/节点 |
| HY2 只显示是否运行 | 未安装则**完全不渲染**（首页/内核列表）；已安装时只显示运行中/未运行，不再有多余解释 |
| 内核工作区缺分享 | 工作区新增「分享」Tab：分享动作 + 该内核分享记录（provider = 内核） |
| 分享管理页多余条目 | 只显示 xray / mihomo / sing-box，过滤掉 share-service 等非内核条目 |

新增后端（最小增量，均为新增接口，**未改既有接口语义**）：
`server/pcc/prefs.py`、`server/pcc/api_prefs.py`；`batch.detect` 增加 state 字段；
`/api/me` 增加 `avatar`。

## 7.1 追加：分享重做、对外地址、整机出口

| 用户反馈 | 处理 |
|---|---|
| 分享链接是 `server-example` 而不是 IP | 新增 `resolve_public_base()`：优先站点设置 → server.env → 自动探测公网 IP；**内网短名（无点）自动判为不可用并换成公网 IP**。实测 RN 解析为 `https://203.0.113.10:18788`。设置页新增「对外地址」，订阅页顶部显示当前对外地址 |
| 服务端"分享"体验怪 | 改成对齐原面板的**分享管理**：分享服务状态（可达/不可达）+ 列表（Token/类型/已用上限/到期/状态/链接）+ 操作（改次数/改有效期/停用/启用/撤销）+「生成分享」进原生菜单。数据来自 Share-Service 实时接口 `GET /api/shares/live`、`POST /api/shares/live/action`，不再读从未写入的本地 `shares` 表 |
| 客户端"分享"其实是局域网分享 | 客户端分享 Tab 改为**局域网分发**：读 `/api/hosts/{id}/lan`，显示本机局域网地址、分发服务名/状态/端口/pid、**可直接复制的真实链接**、token 文件位置；只读展示 + 刷新，不接管原项目分发服务 |
| 出口要"整台机"而不是只 PCC | Egress 新增**作用范围**：`仅 PCC 自身` / `整台机器`。整机模式写入 `/etc/environment.d/90-pcc-proxy.conf` + `/etc/profile.d/90-pcc-proxy.sh` 并同步 systemd manager 环境；关闭即删除并 `unset-environment`。**不碰 iptables/TUN**，已在 UI 与 CLI 明确说明"只对新启动且读环境变量的进程生效，已运行进程需重启" |

新增后端：`server/pcc/api_share_live.py`；`egress.py` 增加 `SCOPES/apply_system/clear_system/system_status`；
`api_sub_admin.resolve_public_base`；`api_client` egress 支持 `scope`；CLI `proxyctl egress system on|off`。

## 7.2 追加：订阅拉取失败的三层根因修复

用户反馈「客户端创建订阅 500 / 服务端没有拉取记录」。排查后是**三个独立问题叠加**：

| # | 根因 | 证据 | 修复 |
|---|---|---|---|
| 1 | **服务端 TLS 握手阻塞 accept 循环**（最严重） | `_Server` 把监听 socket 直接 `wrap_socket`，握手在主循环里做；一个半开连接就让 `curl localhost/api/health` 返回 000，两个线程卡在 futex | 改为**每连接在工作线程里握手**，加 `handshake_timeout=10s` / `request_timeout=30s`；回归测试：10 个不握手的连接下 health 仍 0.1s 返回 |
| 2 | **自签证书无法用系统 CA 校验** | `SSLCertVerificationError: self-signed certificate` | 实现 **TOFU 指纹信任**：`CertUntrusted` 携带 SHA-256 指纹，UI 显示指纹并由用户确认后仅按指纹校验（换证书即拒绝）。`load()` 之前漏读 `pin_sha256` 的 bug 一并修掉 |
| 3 | **CC 直连 RN 公网链路抖动** | 实测握手成功率约 40%（与 TLS 版本无关）；经本地代理 1.3–1.5s 稳定 | 采纳用户建议：**优先走本地内核的 HTTP 入站**（mihomo 7890 / sing-box 2080 / xray 10808）拉订阅；本机地址自动直连；失败有限重试（4 次）；UI 显示「拉取通道」 |

附带修复：
- 订阅链接显示内网主机名 → 已改为公网 IP（见 7.1）
- 新增「重新生成链接」（`rotate`）：服务端只存哈希，旧链接一旦丢失无法还原，
  现在可随时换发并在弹窗里一次性显示新链接

## 7.3 追加：原生面板直达 + 原生功能清单

| 需求 | 实现 |
|---|---|
| 每个内核有专门管理节点的 Web UI，要一个直达按钮 | 新增 `GET /api/panels`（`server/pcc/api_panels.py`）：探测各内核自带的面板地址并给出直达入口。工作区页头加「打开原生面板」，概览加「原生 Web 面板」卡（地址 / 打开 / 复制地址 / 复制密钥） |
| 面板功能要能同步到 Web 工作区 | 新增「原生功能」Tab：把 manifest 里登记的**全部**原项目动作按 group 列出并支持搜索，避免因为导航设计而藏功能 |

探测规则（只读，不发外部请求）：

| 内核 | 依据 | 实测（CC） |
|---|---|---|
| xray | 必须有 `browser-dialer-panel.service` 且 **active** | `http://192.0.2.10:18090/` |
| mihomo | 配置里的 `external-controller` + `secret` + `external-ui`，且端口在监听 | `http://192.0.2.10:9090/ui/` |
| sing-box | 配置里的 `experimental.clash_api` 且端口在监听 | `http://192.0.2.10:19090/ui/` |

修掉的两个误判：
1. RN 上 18090 实际是**分享服务**端口，曾被误判成 xray 面板 → 现在要求单元存在且 active；
2. CC 同时存在服务端/客户端两份 mihomo 配置 → 现在遍历全部候选，优先「正在监听且启用 UI」的那份。

RN（服务端）三个内核都没有启用原生 Web 面板，接口如实返回 `supported=false` + 原因，不造假链接。

## 7.4 追加：整机出口真正生效、协议清单补全、面板凭据可见

### 用户反馈 1：点了「整机出口」没有任何变化

**不是显示问题，是真的没生效**。三层原因：

| # | 根因 | 证据 | 修复 |
|---|---|---|---|
| 1 | 服务单元 `ProtectSystem=full` 让 `/etc` 对进程只读 | 报错 `[Errno 30] Read-only file system: /etc/environment.d/...` | unit 增加 `ReadWritePaths=... -/etc/environment.d -/etc/profile.d` |
| 2 | **更新流程从不重新渲染 unit** | `update_role()` 只重启服务，不重写 unit → 加固项永远到不了已有安装 | 抽出 `render_unit()`，安装与更新都调用 |
| 3 | `scope` 字段没有持久化 | `load_state/save_state` 漏了 scope，切了也存不住 | 补齐持久化；另修 `/etc/environment.d` 不应带 `export`、回读解析兼容两种写法 |

实测（走真实 API，在服务沙箱内）：
```
scope=system  system.enabled=true  url=http://127.0.0.1:7890
/etc/environment.d 正常写入 5 个变量；systemctl show-environment 有 http/https_proxy
curl 经该代理访问 baidu → HTTP 200
关闭后：文件删除、systemd proxy 变量 = 0
```
顺带：出口校验原来只用 gstatic，国内节点访问不了会误判成"代理不可用"→ 改为**多目标探测**（gstatic/baidu/cloudflare）。

### 用户反馈 2：协议识别不全（尤其 Mihomo）

manifest 里的协议清单本身就少于项目实际能力。按各项目 `conf/*.sh` 模块证据补全：

| 内核 | 之前 | 现在 |
|---|---|---|
| Xray | 7 | **8**（+ socks5、http） |
| Mihomo | 7 | **11**（+ anytls、snell、mieru、sudoku、reality） |
| Sing-box | 9 | **11**（+ snell、reality） |

**顺带发现一个更严重的 bug**：`update_role` 用 `cp -a "$SRC/manifests" "$ROOT/manifests"`，
当目标已存在时会变成 `manifests/manifests`——**manifest 更新从来没生效过**。
已改为先 `rm -rf` 再拷贝。

### 用户反馈 3：原面板的账号密码要能在 PCC 里看到并复制

- Xray 面板是自研的，账号密码在 `/opt/xray-browser-dialer/config/panel.env`
  （`PANEL_USER` / `PANEL_PASSWORD` / `PANEL_TOKEN`）→ 已解析并展示
- Mihomo / Sing-box 的面板密钥来自各自配置的 `secret`
- 概览「原生 Web 面板」卡现在显示：地址 / 打开 / 复制地址 / **用户名 / 密码 / 密钥** / 凭据来源

## 7.5 追加：客户端多服务器隔离（防覆盖）

用户担心：两台服务器用同一套脚本，节点名会撞；两个订阅导入同一客户端会互相覆盖。

**审计结论（都是实测）**

| 问题 | 事实 |
|---|---|
| 订阅数量 | 原先只支持 **1 条**，两台服务器根本存不下 |
| 写入方式 | 整文件替换；mihomo 会连 proxy-groups/rules 一起覆盖 |
| 目标路径 | mihomo 常量写错（内核实际读 `conf/`）、xray 亦然 → 假成功 |
| 冲突检测 | 完全没有 |
| 分片能力 | **只有 sing-box 原生支持**（`-C` 合并）；mihomo 无 merge.py、xray 是单文件运行配置 |

**本次实现**

1. **多订阅来源**：`client.subscriptions` 保存列表，每条有 `label / prefix / pin / via_proxy / enabled`；
   老的单条配置自动迁移成第一个来源。
2. **按来源独立写入**：sing-box 每个来源写 `90-pcc-<前缀>.json`，互不覆盖；
   mihomo/xray **明确拒绝**（`stage=unsupported`）并说明原因，不再写错地方。
3. **tag 去重且幂等**：与其它片段冲突才加 `-<前缀>`；**排除自己上一次写的片段**，
   所以重复同步 tag 不变（实测连续 3 次完全一致）。
4. **跨来源冲突检测**：同一内核下同名节点会汇总报出，提示给来源设置不同前缀。
5. **多代理候选切换**：拉取时按候选顺序换本地代理（实测 mihomo 7890 需 40s、sing-box 2080 仅 0.5s），
   避免单点慢/坏导致整体失败。
6. UI 重做：来源列表、添加（地址/标签/前缀）、单来源预演/同步、启用停用、删除、冲突面板、结果明细。

**真机验证（CC）**：两个来源分别写入 `90-pcc-hk.json` / `90-pcc-us.json`，
各 22 个 outbound 全部去重，`sing-box check` rc=0，服务 active；重复 3 次 tag 不变。
测试痕迹（分片、来源、临时订阅）已全部清理。

## 8. 部署边界纠正（重要）

本次验收初期曾在一台**本机临时实例**（127.0.0.1:18800）上取数，违反了
「PCC 只能部署在 RN（Server）/ CC（Client），不得在第三方机器运行」的硬性要求。

已执行的纠正：

1. 立即停止本机临时实例，删除其数据目录与全部临时脚本；
2. 清理本机遗留的 `/etc/proxy-control-center`、`/var/lib/proxy-control-center`
   （先备份为 `/root/deepseek/_local-pcc-residue-*.tar.gz` 再删除）；
3. 将新前端构建部署到 **RN（`pcc-server`，18788）** 与 **CC（`pcc-client`，8788）**；
4. 在 RN/CC 上重新完成验收与截图（经 SSH 隧道用浏览器查看，本机不运行 PCC）；
5. 截图用的临时管理员 `pcc-ui-review` 已从两端删除，`users` 计数恢复为 1。

核实结果：本机无 PCC 进程、无相关端口、无 `/opt|/etc|/var/lib` 下的 PCC 目录。

## 9. 未做（明确边界）

- 未改后端任何接口/表结构。
- 未实现「配置原文查看」（无对应 API，见 API 缺口）。
- 未实现 Mihomo Provider/策略组、Sing-box 订阅来源的结构化面板（后端只有 manifest 动作/PTY）。
- 深色模式沿用旧配色，未与浅色逐项对齐（任务要求浅色优先）。

---

# 2.1 · 主题与品牌可配置 / 登录页重做 / 丝滑体验（2026-12 第 3 轮）

> 基线：`2377a4f` · 分支：`pcc/2.1-optimization`
> 详情见 [PCC_THEME_BRANDING.md](./PCC_THEME_BRANDING.md)（色板清单、对比度规则、拆包数据、回滚）。

## A. 外观与品牌（设置页新开一节）

- 主色：7 个预设色板（indigo/emerald/rose/amber/violet/cyan/slate）+ 自定义 hex，
  走 CSS 变量（`--accent` / `--accent-soft` / `--accent-ink`），**`indigo` 与原有默认值逐字节一致**。
- 自定义 hex 带对比度校验：< 4.5:1 提示"文字可能看不清"并给建议值；< 2.0:1 直接拒绝。
- 主题模式：浅色 / 深色 / 跟随系统（默认仍是浅色）。
- 品牌名（侧栏顶部 + 登录页 + 浏览器标签）、副标题（登录页 + 侧栏底部）、Logo（PNG/SVG ≤200KB，
  存数据目录，不进仓库；SVG 拒绝脚本与外链）。
- 仅 admin 可改；审计 `prefs.appearance.update`（只记文件名/大小/色值，不记二进制）。
- 变更**即时生效**（`documentElement` 落变量），失败整体回滚并 toast。

## B. 登录页

- 纯 CSS/SVG 氛围插画（渐变 + 模糊光斑 + 细网格 + 微粒），零外链图片、零新依赖；
  构图参考常见"氛围插画 + 居中卡片"登录页，只借鉴思路。
- 极轻动效（卡片 0.42s 淡入、光斑 28–42s 漂移），`prefers-reduced-motion` 下静止。
- 默认开启，可在「外观与品牌」关闭（站点级），登录页右下角也能单设备关掉。
- 375px 不破版；登录/首次部署/强制改密逻辑与 CSRF 未改，改密页复用同一外壳。

## C. 丝滑体验三点

1. **首屏拆包**：`manualChunks`（react-vendor / icons / xterm / qrcode / vendor）+ 页面全部
   `React.lazy`。入口 gzip **195,086 B → 18,626 B**；登录首屏（含 react/vendor/css）
   **202,921 B → 88,679 B**，目标 ≤160KB 达成；xterm/qrcode 只在对应页面加载。
2. **路由级 loading**：顶部 2px 进度条 + 内容区骨架屏 + 外壳骨架屏，切换不再白屏。
3. **语义色收敛**：`web/src/**/*.tsx` 里 Tailwind 调色板类 **145 → 0**，
   收敛为 `.tone-ok/.tone-warn/.tone-danger/.tone-neutral`（+ `.tone-panel` / `.tone-dot`）；
   写死 hex 30 → 21（剩余全在 xterm 主题对象，xterm 只接受具体颜色值）。观感不变。

## D. 测试

- `python3 -m unittest discover -s tests`：**1191 通过**（基线 1156 + 新增 35，
  `tests/test_appearance.py`）。
- `npx tsc --noEmit` 通过；`npm run build` 通过。
- RN（`pcc-server`，18788）真机：`install.sh --mode update --role server` 后 health 200；
  `GET /api/prefs` 读到默认主题；设自定义主色后 `GET /` 200 且 HTML 含注入变量与新 chunk。

---

# Task 4 追加：登录页去特征化（伪装）与会动的角色

> 基线 `77da5be` · 分支 `pcc/2.1-optimization` · 完整说明见 `docs/ui/PCC_LOGIN_MASK.md`。

## A. 默认品牌文案中性化（一次到位，但仍可配置）

| 位置 | 旧 | 新默认 |
|---|---|---|
| 品牌名 | `Proxy Control Center` | `Console` |
| 副标题 | `统一代理基础设施` | `内部管理后台` |
| 登录页说明 | `登录以管理你的代理基础设施` | `请使用分配给你的账号登录` |
| 登录页页脚 | "…本平台不是第五个代理内核。" | **整句删除** |
| 左侧插画 | "服务端管四个内核、一键部署与统一订阅" + 四个产品名标签 | **整段删除** |
| 改密页页脚 | `proxyctl admin reset-password` | 改为"联系部署这台服务器的管理员" |
| favicon | 无 | 内联 data: SVG 中性几何标记（跟随主色） |
| `<meta description>` | 无 | 副标题 |

- 老装机里存着的旧默认值在**读取时**映射成新值（`prefs._LEGACY_NEUTRALIZE`，不写库），
  升级后不会把旧文案挂出来；用户自己起的名字不动。
- 管理页内部的业务术语**一个字没改**——只处理"未登录可见"的部分。

## B. 三套伪装预设（设置 → 外观与品牌）

`neutral 内部后台（默认）` / `ops 运维平台` / `blank 极简无文案`。
选中即一键替换品牌名/副标题/登录页文案（真源在 `prefs.MASK_PRESETS`，前端只渲染下拉）；
之后仍可手改，预设 id 会记住当前选择。

## C. 登录页角色（纯 SVG/CSS，零版权风险）

抽象小角色：圆头 + 胶囊身体 + 面部面板 + 头顶光点，全部是基础几何图形，
没有任何第三方形象/位图/外链/新依赖。动效只有漂浮 6s、呼吸 5.2s、眨眼 7.6s，
`prefers-reduced-motion` 下全部静止。默认 on，后台「登录页角色」可关；
只在 `lg` 以上左侧插画位渲染，375px 下不进 DOM（不可能遮挡表单）。

## D. 设置项 / 接口 / 审计

`PUT /api/system/appearance` 新增 `mask_preset` / `login_mascot` / `login_hint`
（均仅 admin，非 admin 403，类型错误 400）；审计 `prefs.appearance.update` 只记选择项。
`appearance` 回包新增 `mask_preset` / `login_mascot` / `login_hint` / `login_hint_custom`
（极简预设下 `login_hint` 为空串）。

## E. 体积与测试

- 入口 chunk gzip **18,608 B → 19,935 B**（+1,327 B）；登录首屏（HTML + 入口 + react +
  icons + css）**89,281 B → 90,658 B**（+1,377 B，远低于 +10KB 上限）。
  角色是纯 SVG/CSS，没有一个字节的图片。
- `python3 -m unittest discover -s tests`：**1221 通过**（基线 1191 + 新增 30，
  全在 `tests/test_appearance.py`：预设应用/暴露词 grep/角色开关/文案回退/非 admin 403/
  favicon/首屏 HTML）。
- `npx tsc --noEmit` 与 `npm run build` 均通过。
- RN（`pcc-server`，18788）真机：`install.sh --mode update --role server` 后
  health **200**、`GET /` **200**、`<title>Console</title>`、favicon 为 data: SVG、
  **首页 HTML 暴露词 0 命中**；`/api/site` 返回全中性文案。
