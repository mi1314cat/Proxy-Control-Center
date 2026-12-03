# PCC 2.0 UI 测试报告（PCC_UI_TEST_REPORT.md）

> **验证环境（已按部署边界纠正）**：
> - **RN**（`203.0.113.10`）= Server Web，真实服务端实例，`pcc-server` 18788
> - **CC**（`192.0.2.10`）= Client Web，真实客户端实例，`pcc-client` 8788
> - 截图通过 SSH 隧道在本机浏览器中**查看 RN/CC 的页面**（浏览器只是查看器，本机不运行 PCC）
> - 数据为 **RN/CC 真实运行时数据**（非快照、非 DEMO）
> - 构建：`npm run build` → `✓ built`（tsc + vite，0 error）
> - 截图目录：`/root/deepseek/pcc-ui-shots/`

> **更正记录**：本报告初版曾在一台临时的本机实例（127.0.0.1:18800）上取数验收，
> 这违反了「不得在第三方机器部署 PCC」的边界。该实例、其数据目录与全部临时文件已删除；
> 下述全部结果均为**重新在 RN / CC 上执行**的结论。

---

## 1. 验证方式与工具链（重要限制）

- 验证对象是 **RN（Server）与 CC（Client）的真实实例**；通过 `ssh -L` 建立隧道后由本机浏览器查看，
  本机**不运行任何 PCC 组件**（已核实：无进程、无端口、无 `/opt`、无 `/etc`、无 `/var/lib` 目录）。
- 内置浏览器 MCP 对本地地址返回 `ERR_BLOCKED_BY_ADMINISTRATOR`，故使用本机 Playwright headless shell
  （`chromium_headless_shell-1243`）作为**渲染/截图工具**：
  - 必须 `--single-process`（多进程在该环境会 SIGTRAP 崩溃）
  - 必须 `page.route('**/api/events', abort)`（SSE 长连接会让 `networkidle` 永不完成）
- **执行本文档的模型不具备图像输入能力**，因此**没有对 PNG 做肉眼视觉判断**；
  本文所有结论来自 DOM/计算样式断言。截图供你人工验收。

---

## 2. 结构化验收结果

### 2.1 设计 Token 生效（浅色优先）

| 检查 | 实测 | 判定 |
|---|---|---|
| `document.documentElement.classList.contains('dark')` | `false` | ✅ 默认浅色 |
| `--bg` | `246 247 249` | ✅ |
| `--accent` | `79 70 229` | ✅ |
| 正文字体 | `Inter` | ✅ |
| h1 字号 | `19px` | ✅ 统一 |

### 2.2 布局与导航（RN · Server 角色）

| 检查 | 实测 |
|---|---|
| 侧栏宽度 | `228px` |
| 导航项数 | `8`（含底部「原生菜单 / 终端」辅助项） |
| 导航内容 | 总览 / 内核管理 / 一键部署 / 统一订阅 / 分享管理 / 活动与日志 / 系统设置 / 原生菜单 |
| 横向溢出 | 无（1440×900） |

### 2.3 各页面

| 页面 | h1 | 卡片数 | Tab 数 | 横向溢出 |
|---|---|---|---|---|
| `/` 总览 | 总览 | 11 | 0 | 无 |
| `/cores` 内核列表 | 内核管理 | 4 | 0 | 无 |
| `/cores/sing-box` | Sing-box | 3 | **6** | 无 |
| `/cores/hysteria2` | Hysteria2 | 1 | **0** | 无 |
| `/subscription` | 统一订阅 | 2 | 0 | 无 |

- `/cores` 卡片 4 = 三个完整内核 + HY2 只读卡；`links` 3 = 只有三个完整内核可点进工作区 ✅
- `/cores/sing-box` 6 个 Tab = 概览/节点/协议/配置/服务/日志 ✅

### 2.4 HY2 只读（产品硬要求）

| 检查 | 实测 | 判定 |
|---|---|---|
| 工作区 Tab 数 | `0` | ✅ 不提供管理工作区 |
| 内容区按钮（`main button`） | `[]`（0 个） | ✅ 无任何操作入口 |
| 内容区链接 | 仅「内核管理」返回链接 | ✅ |
| 首页 HY2 卡 | 只读卡，无进入按钮 | ✅ |
| 状态未知时 | 显示「状态未知」，不猜运行状态 | ✅ |

### 2.5 创建节点 = 真实 Web 表单

点击「添加节点」后（数据来自 manifest `node.create.batch`）：

| 检查 | 实测 |
|---|---|
| 弹窗打开 | `open: true` |
| 动作标题 | 「批量创建 Sing-box 节点（非交互）」 |
| 风险/置信度徽标 | 中风险 / 已验证 |
| 字段（中文标签） | 目标主机* / 协议* / 端口* / 服务器地址* / 域名 |
| 下拉框 | 2 个：主机选择、协议（vless / vmess / trojan / shadowsocks / hysteria2 / tuic / anytls / shadowtls / naive） |
| 原始 key 提示 | `protocol` / `port` / `server_addr` 作为 hint 保留 |
| 提交方式 | `POST /api/actions`（manifest 白名单，非 PTY 默认） |

### 2.6 节点页

| 检查 | 实测 |
|---|---|
| 行数（SB） | `18` |
| 搜索框 | 有（`input[placeholder*="搜索"]`） |
| 添加按钮 | 有 |
| 批量删除 | 有，带 `confirm="DELETE"` 二次确认 |

### 2.7 运行期错误

| 检查 | 结果 |
|---|---|
| `pageerror` | **none** |
| 控制台 error | 仅 `401`（预览脚本主动 abort 了 `/api/events`，属预期） |

### 2.8 移动端（390×844）

| 检查 | 实测 |
|---|---|
| `innerWidth` | 390 |
| `scrollWidth` | 390 → **无横向滚动** ✅ |
| 侧栏 | 抽屉隐藏（不可见） |
| 顶栏菜单按钮 | 存在 ✅ |

---

## 3. 截图清单

| 文件 | 内容 |
|---|---|
| `01-dashboard.png` | 首页（资源 + 四核状态 + 快捷操作，浅色） |
| `02-cores.png` | 内核列表（3 完整 + HY2 只读） |
| `03-singbox-overview.png` | Sing-box 概览（6 Tab） |
| `04-singbox-nodes.png` | Sing-box 节点页（18 行 + 搜索 + 批量删除） |
| `05-create-node.png` | 创建节点表单（中文标签 + 协议下拉） |
| `06-subscription.png` | 统一订阅页 |
| `07-mobile-dashboard.png` | 手机端首页（390×844） |
| `08-hy2-readonly.png` | HY2 只读页（0 Tab / 0 操作按钮） |
| `09-client-dashboard.png` | **CC 客户端首页**（Client 导航，证明角色分离） |
| `10-client-subscription.png` | **CC 订阅管理**（客户端侧） |

---

## 4. 与验收标准逐条对照（§10）

| # | 标准 | 结果 | 依据 |
|---|---|---|---|
| 1 | 首页一眼能看到四个内核状态 | ✅ | 首页 4 张内核卡（3 可进 + HY2 只读） |
| 2 | 首页简洁不拥挤 | ⚠️ 待你目检 | 结构：5 资源块 + 4 内核卡 + 快捷 + 告警；无趋势大图 |
| 3 | Hiddify 式现代感 | ⚠️ 待你目检 | Token/间距/边框已统一，需人工视觉确认 |
| 4 | 导航比旧版清楚 | ✅ | 18 项 → 8 项，删除 4 个重复入口 |
| 5 | 进入 SB 后能直接 Web 操作 | ✅ | 6 Tab；节点表可搜索/批量删除；创建走表单 |
| 6 | 创建节点优先 Web 表单 | ✅ | 非交互 `.batch` 动作 + 中文标签 |
| 7 | 高级配置按需展开 | ✅ | 危险动作二次确认；参数按 manifest 渲染 |
| 8 | 三个完整内核页面统一 | ✅ | 同一 `KernelWorkspace`，仅动作集不同 |
| 9 | HY2 仅只读 | ✅ | 0 Tab / 0 内容按钮 |
| 10 | Server / Client 明确区别 | ✅ | 导航不同（Server 有一键部署/分享；Client 有代理出口） |
| 11 | 桌面端美观 | ⚠️ 待你目检 | 1440×900 无溢出、无报错 |
| 12 | 手机端可用 | ✅ | 390 无横向滚动、抽屉导航 |
| 13 | 加载/异常/空状态 | ✅ | Spinner+文案 / danger 条 / EmptyState |
| 14 | 无假按钮无效交互 | ✅ | 所有按钮对应真实接口或 manifest 动作；缺口见 API_GAPS |

> ⚠️ 标记「待你目检」的两项：我无法读取图片，只能保证结构与样式变量正确。请打开截图或本地预览确认视觉观感。

---

## 5. 复现方式

```bash
# 1) 本地只构建（不运行服务）
cd web && npm run build

# 2) 打包并部署到指定服务器（Server→RN，Client→CC）
tar czf /tmp/pcc.tar.gz --exclude=.git --exclude=node_modules \
   --exclude=__pycache__ server manifests web/dist install.sh proxyctl BUILD_INFO
scp /tmp/pcc.tar.gz server-host:/root/  && ssh server-host '...install.sh --mode update --role server...'
scp /tmp/pcc.tar.gz client-host:/root/ && ssh client-host '...install.sh --mode update --role client...'

# 3) 验收：SSH 隧道 + 浏览器查看（本机不跑 PCC）
ssh -N -L 18801:127.0.0.1:18788 rn
# 浏览器打开 https://127.0.0.1:18801（自签证书需忽略告警）
```

> 用于截图的管理员是**临时账号**（`pcc-ui-review`），截图完成后已在 RN/CC 上删除，
> 两端 `users` 计数均恢复为 1。
