# PCC 前端档案

```text
项目：Proxy-Control-Center（web/）
核验 commit：4f40a2d
最后核验：2026-12-04
档案状态：已核验（静态结构与路由；浏览器视觉验收未做，见已知限制）
```

技术栈：React 18 + TypeScript + Tailwind + Vite。`web/src` 共 29 个文件，15 个页面。
风格：浅色优先、Hiddify 风格、移动端可用。

## 1. 目录

```
web/src/
├── App.tsx                路由 + 角色守卫
├── main.tsx / index.css
├── components/
│   ├── Layout.tsx         侧边栏（SERVER_NAV / CLIENT_NAV 两套导航）
│   ├── ActionRunner.tsx   执行 manifest 动作（参数表单 + dry-run + 风险确认）
│   ├── KernelInstall.tsx  内核安装流程
│   ├── KernelIcon.tsx     内核图标（assets/kernels/*）
│   ├── Terminal.tsx       xterm.js + WebSocket PTY
│   └── ui.tsx             基础 UI 原子组件
└── lib/
    ├── api.ts             REST 封装（自动带 CSRF、错误归一）
    ├── base.ts            基址推导
    ├── store.tsx          全局状态（me / role / site / SSE 连接）
    ├── clipboard.ts       复制
    └── terminalFit.ts     终端尺寸自适应
```

## 2. 路由与角色隔离

`App.tsx:38-61`。两条互斥的导航（`Layout.tsx:14-45`）：

| 角色 | 导航项 |
|---|---|
| **server** | 总览 `/`、内核管理 `/cores`(+`/cores/:projectId`)、一键部署 `/deploy`、统一订阅 `/subscription`、分享管理 `/sharing`、活动与日志 `/operations`、系统设置 `/settings` |
| **client** | 总览 `/`、内核管理 `/cores`(+workspace)、一键安装 `/setup`、订阅管理 `/subscription`、代理出口 `/egress`、活动与日志 `/operations`、系统设置 `/settings` |

守卫方式：路由层按 `role === 'server'` 条件挂载（`/deploy`、`/sharing` 仅 server；
`/egress` 仅 client），API 层再由 `role.py:CAPABILITIES` 二次拒绝 —— **UI 裁剪不是唯一防线**。

另有不需要导航的页面：`Login`、`Setup`、`ChangePassword`、`ClientSubPanel`、
`NodeConsole`、`Security`。

## 3. 页面清单（15）

| 页面 | 作用 | 角色 |
|---|---|---|
| `Dashboard.tsx` | 总览：资源、四核状态卡、最近活动 | 双 |
| `Cores.tsx` | 四内核状态卡（按角色只显示本角色内核） | 双 |
| `KernelWorkspace.tsx` | 单内核工作区：动作、日志、原生面板直达 | 双 |
| `Hy2Workspace.tsx` | HY2 的三块专属 UI：**节点**（磁盘真相 + 启停/删除 + 建节点表单）、**中继与分流**、**出站与分流** | 双 |
| `Deploy.tsx` | 一键全协议部署（端口规划/证书/逐步执行） | server |
| `Subscription.tsx` | server=签发管理；client=订阅消费（同路由双形态） | 双 |
| `Sharing.tsx` | 分享管理（直连 Share-Service） | server |
| `Egress.tsx` | 三块整合：①系统出网（安全开关/自检/回滚记录/体检/一键恢复直连）②局域网接入（四内核含 HY2，显示 `socks5://<LAN IP>:<port>`，缺能力给建议命令）③proxy-panel 式真连测试表（通不通/延迟/卡在哪一步/选为出口） | client |
| `Setup.tsx` | 客户端一键安装引导 | client |
| `Operations.tsx` | 活动与日志（任务、SSE 实时） | 双 |
| `Settings.tsx` | 站点标题、账户、内核路径等 | 双 |
| `Security.tsx` | 改密、会话踢出 | 双 |
| `Login.tsx` / `ChangePassword.tsx` | 认证 | — |
| `NodeConsole.tsx` | 节点控制台（终端式） | 双 |
| `ClientSubPanel.tsx` | 客户端订阅面板组件页 | client |

## 3.1 HY2 工作区：节点只有一张表（PCC 2.1）

用户实测的三句话决定了这一页的形状：

> "我尝试创建了一个，创建成功了，但它是停止的状态，为什么？"
> "我发现节点里面没有，而是在『节点与中继』里面有这个东西，这两个到底有什么区别？"
> "期望：建完能直接启动，并且一目了然。"

| 位置 | 以前 | 现在 |
|---|---|---|
| 「节点」Tab | 渲染 PCC 数据库里的 `NodeRow`（HY2 的磁盘节点不在里面 → **空的**） | 渲染 `kctl server nodes` 的**磁盘真相**：名称 / 监听（含跳跃区间）/ 状态徽标 / 单元 / 证书模式 / 首端口放行 / 启停·删除 |
| 「节点与中继」Tab | 又渲染一张节点表（与「节点」重复，且只读） | 改名「中继与分流」，**只**保留中继产物与分流的指路 |
| 建节点 | 表单在中继页里，建完只回一句 `started:false` | 表单搬到「节点」页；建完结果卡直接给「节点已创建，但**没有启动**」+ 一键启动 |

三条判定口径（都在后端，前端只画）：

1. **三态徽标** = `active` + `enabled`：`active` → 运行中；`inactive` 且 `enabled` → 已停止；
   其余（`disabled`/`not-found`）→ 未启用（= 建完从没启动过）。老 kctl 没有 `enabled`
   字段时标成"未启用（未读到）"，不假装确定。
2. **首端口放行** = `kctl server firewall` 的 `first_port_open`。`null` = 没读到（显示"—"），
   **不是**"没放行"；端口跳跃时另标 `hop_range_open`（宿主侧靠 REDIRECT 够用，云安全组要整段）。
   `first_port_open=false` 的那一行直接给「放行端口」按钮（详见下面第 4 条）。
3. **启停三态** = 内核 `node_ctl_core` 的 `code`：`OK`（带 `final_state`）/ `START_FAILED`
   ·`RESTART_FAILED`·`STOP_FAILED`（带 `kernel_error` 原文 + `log_tail`）/ `ROLLED_BACK`
   ·`ROLLBACK_FAILED`（共用状态机的回滚态）。**不自动启动**：默认仍是"先看再动"。
4. **放行端口 / 撤销放行** = `kctl server firewall allow|deny`（*唯一*写路径；PCC 不调
   ufw/nft/iptables）。弹窗里先给**影响预览**（会调哪个后端 / 加什么规则 / **不会**动什么 /
   云安全组改不到），再给三态：`OK`（规则已写并复查到）/ `PARTIAL_APPLY`（部分后端成功，
   `applied` 与 `failed` 并列）/ `APPLY_FAILED`·`NOT_VERIFIED`（带内核原文）。
   规则文本来自后端 `firewall.impact_templates`（与内核真执行的命令同源），前端只填
   `{port}/{proto}` 占位；能力缺失（老 kctl）→ 按钮置灰 + `reason`。
   ⚠️ **云安全组在主机之外**：表格下方与弹窗里都常驻一句警告（`cloud_security_group.text`），
   这一条永远自动化不了。

## 4. 与后端的契约

- 所有请求经 `lib/api.ts`，自动附 `X-CSRF-Token`（与 Cookie 双提交）
- 实时更新走 `GET /api/events`（SSE），断线按游标补发
- 终端走 WebSocket（票据 120s 一次性）
- 资源基址支持子路径部署（`lib/base.ts` + 后端 `PCC_BASE_PATH`）

## 5. 已知限制

| 项 | 说明 |
|---|---|
| 浏览器视觉验收未完成 | 环境浏览器受策略限制（`ERR_BLOCKED_BY_ADMINISTRATOR`），替代验证为 `vite build` + `tsc` + curl 实测 200 |
| 无浏览器单测 | 前端交互仍靠 Python 侧源码/纯函数测试（当前 957 项）+ `tsc` + `vite build` 兜底 |
| 构建产物 | `web/dist` 由后端静态服务（`web.py` 带 CSP + SPA fallback） |
