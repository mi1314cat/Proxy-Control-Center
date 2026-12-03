# PCC 2.0 UI 测试报告（PCC_UI_TEST_REPORT.md）

> 环境：本机 `pcc-host`（预览实例，**不是** RN/CC 部署）
> 预览实例：`http://127.0.0.1:18800`，`PCC_ROLE=server`
> 数据来源：**RN 真实扫描快照**的 PCC 数据库（`/var/lib/proxy-control-center/pcc.db` 只读复制）
> ⚠️ 该实例为 **DEMO 预览**：数据是 RN 在某一时刻的真实快照，不是实时生产。
> 构建：`npm run build` → `✓ built`（tsc + vite，0 error）
> 截图目录：`/root/deepseek/pcc-ui-shots/`

---

## 1. 浏览器与工具链说明（重要限制）

- 内置浏览器 MCP 对本机/局域网地址返回 `ERR_BLOCKED_BY_ADMINISTRATOR`，无法使用。
- 改用本机 Playwright headless shell（`chromium_headless_shell-1243`）直接驱动：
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

### 2.2 布局与导航（Server 角色）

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
# 1) 构建前端
cd web && npm run build

# 2) 启动预览（数据用任意 PCC 库；示例为 RN 快照）
cd ../server
PCC_ROLE=server PCC_BIND=127.0.0.1 PCC_PORT=18800 \
PCC_ETC_DIR=/tmp/pcc-demo/etc PCC_DATA_DIR=/tmp/pcc-demo/data \
PCC_ENV_FILE=/tmp/pcc-demo/etc/server.env \
PCC_WEB_DIST=../web/dist \
PCC_MANIFESTS=../manifests \
python3 -B main.py serve

# 3) 浏览器打开 http://127.0.0.1:18800
```

> 预览实例仍在运行（本机 18800），可直接查看，无需重新部署到 RN/CC。
