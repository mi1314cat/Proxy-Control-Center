# PCC 2.0 UI API 缺口（PCC_UI_API_GAPS.md）

> 本次为**纯前端**改造。凡前端无法真实实现的功能，这里如实登记，**没有做假按钮**。
> 结论：当前 UI 里所有可点按钮都对应真实存在的接口或 manifest 动作；下列是「想做但后端还没有」的能力。

---

## 1. 已确认可用的接口（UI 正在真实使用）

| 用途 | 接口 |
|---|---|
| 首页资源/内核/告警 | `GET /api/dashboard` |
| 内核清单与动作定义 | `GET /api/projects`、`GET /api/projects/{id}` |
| 本机内核行 | `GET /api/hosts/{id}/cores`、`GET /api/cores` |
| 节点列表 | `GET /api/nodes?host_id&project_id&role` |
| 节点批量删除 | `POST /api/nodes/bulk-delete`（需 `confirm`） |
| 动作执行（唯一写入口） | `POST /api/actions`（manifest 白名单 + 参数校验） |
| 任务进度/日志 | `GET /api/tasks/{id}`、`GET /api/tasks/{id}/logs` |
| 扫描本机 | `POST /api/hosts/{id}/scan` |
| 订阅（Server） | `GET/POST /api/subscriptions`、`POST /api/subscriptions/{id}/action`、`GET /api/subscriptions/{id}/logs` |
| 订阅下发（public） | `GET /sub/{token}`、`GET /sub/{token}/{kernel}` |
| 订阅（Client） | `GET/POST/DELETE /api/client/subscription`、`POST /api/client/subscription/sync` |
| 代理出口 | `GET/POST /api/client/egress`、`POST /api/client/egress/test` |
| 一键部署 | `GET /api/deploy/status`、`POST /api/deploy/plan`、`POST /api/deploy/run`、`GET /api/deploy/verify` |
| 审计/任务/分享 | `GET /api/audit`、`GET /api/tasks`、`GET /api/shares` |

---

## 2. 前端需要、后端暂缺（已用替代方案，未造假）

### G0. 分享记录的"生成"仍需原生菜单（已确认是设计选择，不是缺口）
- `share.list` / `share.manage` 可结构化（已做成 `/api/shares/live`），
  但**生成分享要由原项目产出内容**（节点 URI / 客户端配置），所以「生成分享」按钮进入原生菜单，
  PCC 不重新实现内容生成。这与原面板交互一致。

### G1. 配置文件**内容**读取（高优先级）
- 需要：`GET /api/hosts/{id}/cores/{project}/{role}/config`（返回原文、脱敏、只读）
- 现状：只有 `config_path` 字段；内容需通过 PTY 或磁盘操作查看。
- UI 处理：配置 Tab 只展示路径 + 校验/备份动作，并**明确说明不在 Web 直接编辑原始文件**。

### G2. 单节点删除的结构化入口
- 需要：稳定的 `node.delete` 非交互动作（带 node_id 参数）
- 现状：`node.delete` 在 manifest 里是 `experimental`（PTY 菜单），无可传参的单条删除。
- UI 处理：节点表格用**批量删除**接口（真实可用）；单条删除走 manifest 动作（可能弹 PTY）。

### G3. 每内核历史指标
- 需要：`GET /api/metrics?scope=core&project_id=…&range=6h`
- 现状：`metrics` 只记录**本机整体**资源；内核维度无时序。
- UI 处理：首页只显示当前快照 + 采集时间，不做趋势图（避免画一条永远空的线）。

### G4. Mihomo Provider / 策略组结构化管理
- 需要：`GET/POST /api/cores/mihomo/providers`、策略组列表/切换
- 现状：manifest 只有动作与 PTY；无结构化读接口。
- UI 处理：协议 Tab 里提供该项目的动作入口 + 原生菜单；**未做 Provider 面板**。

### G5. Sing-box 订阅来源（remote subscription）结构化
- 需要：`GET /api/cores/sing-box/subscriptions`（来源 URL、上次刷新、节点数）
- 现状：数据在客户端 `subscriptions.json`，无 API 暴露。
- UI 处理：未做来源面板；只提供动作与节点表。

### G6. 日志内容读取（不经过任务）
- 需要：`GET /api/cores/{project}/{role}/logs?lines=200`
- 现状：只有 `logs.view` manifest 动作（会创建 task）。
- UI 处理：日志 Tab 触发动作并展示任务输出；未做常驻日志视图。

### G7. Hysteria2 专用只读状态接口
- 需要：`GET /api/cores/hysteria2/status`（只读）
- 现状：复用 `/api/dashboard` 的 cores 行；版本字段常为空。
- UI 处理：状态未知时显示「状态未知」，**不猜运行状态**。

### G8. 首页「最近操作结果」聚合
- 需要：`GET /api/activity?limit=10`（成功+失败+进行中，含简要结果）
- 现状：只有 `recent_errors`（失败任务）。
- UI 处理：首页显示「最近异常」；成功记录在「活动与日志」页看。

### G9. 服务端反向代理/HTTPS 状态
- 需要：`GET /api/system/proxy`（当前是否在反代后、TLS 来源）
- 现状：仅 `server.env` 配置项，无运行态接口。
- UI 处理：设置页只展示配置值；不显示「已启用 HTTPS」这类无法自证的状态。

---

## 2.1 本轮新增并已实现的接口

| 用途 | 接口 |
|---|---|
| 站点标题（公开读取） | `GET /api/site` |
| 站点设置（管理员） | `GET/PUT /api/system/settings` |
| 个人资料 | `GET/PATCH /api/me/profile`、`POST /api/me/avatar` |
| 内核安装状态 | `GET /api/deploy/status` 的 `state` 字段（`ready/no_entry/not_installed`） |

> 内核安装本身仍走 `POST /api/actions` 调用各项目的 `core.install.server|client`，
> 未新增"安装"专属接口（避免与 manifest 白名单重复）。

## 2.2 订阅拉取链路说明（重要）

客户端拉订阅的实际路径：

```
PCC(client) → 本地 HTTP 入站(mihomo:7890 / sing-box:2080 / xray:10808)
            → 内核既有隧道 → 服务端 :18788 → /sub/<token>
```

- 配置项 `client.subscription.via_proxy`：`auto`（默认，优先本地代理）/ `off`（直连）/ `require`
- 目标是 `127.0.0.1/localhost` 时**强制直连**，不绕代理
- 证书信任：系统 CA 失败时返回 `untrusted_cert` + SHA-256 指纹；
  用户确认后只按该指纹校验（TOFU），证书更换会被拒绝
- 依赖的本地端口来自 `egress.discover()`，与「代理出口」页展示的一致

## 3. 前端已做但依赖人工确认的点

| 场景 | 说明 |
|---|---|
| 一键部署 | 必须先 `POST /api/deploy/plan`（dry-run）再 `POST /api/deploy/run`，且 `confirm="DEPLOY"`；UI 有二次确认弹窗 |
| 服务启停/重启 | manifest `requires_confirm` 的动作会显示确认勾选 |
| 批量删除节点 | 需 `confirm="DELETE"`，UI 弹窗写明「不可撤销」 |
| 订阅创建 | 明文 token 只显示一次，UI 提示「无法再次还原」 |

---

## 4. HY2 在订阅后端的现状（只审计，未删除）

按任务要求，**只报告不删除**。实测（`8fca791` 之后）：

| 位置 | 现状 |
|---|---|
| `server/pcc/sub_content.py` | `KERNELS = ("xray","mihomo","sing-box","hysteria2")`，含独立 HY2 采集器（读 `nodes/*/client.yaml`） |
| `server/pcc/subscriptions.py` | `KERNELS = [...]` 含 hysteria2 |
| `server/pcc/api_sub.py` | 通道路由接受 hysteria2 |
| `server/pcc/client_sub.py` | 客户端同步支持 hysteria2 |
| `web/src/lib/api.ts` | `KERNELS` 含 hysteria2（订阅页展示四通道） |
| 生产数据 | `subscriptions` 表 **0 行**（当前无存量订阅受影响） |

**结论**：订阅后端的 HY2 通道**保持原样**。UI 侧只做了两件事：
1. 首页/内核列表/HY2 工作区改为**只读展示**；
2. 订阅页仍按后端能力展示四通道（未删减，未改协议）。

如需把 HY2 从订阅中去掉，属于**改后端行为**，需单独授权，本次不做。

---

## 5. 建议的后续集成顺序

1. **G1 配置内容只读**（收益最大，用户最想看「当前配置长什么样」）
2. **G3 内核维度指标**（首页可以画真实趋势）
3. **G4/G5 Provider 与订阅来源**（Mihomo/Sing-box 的原生特色）
4. **G8 活动聚合**（首页「最近发生了什么」）
5. G2/G6/G7/G9 按需
