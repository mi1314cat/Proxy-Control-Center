# 外观与品牌（PCC_THEME_BRANDING.md）

> 范围：主题（主色 / 主题模式）、品牌（名称 / 副标题 / Logo）、登录页氛围效果、
> 首屏拆包与路由级 loading、语义色收敛。
> 约束：**默认观感不变**——不改任何设置时，页面与 2.1 版本逐像素等价（同一套 CSS 变量值）。

---

## 1. 主色

### 1.1 预设色板（7 个）

色板名沿用 Tailwind 语义色名，值是真源：`server/pcc/prefs.py::PALETTES`。
每个色板不是"一个颜色"，而是**一条 CSS 变量替换**（浅色 / 深色各一套）：

| 色板 | 浅色 `--accent` | 浅色 `--accent-soft` | 浅色 `--accent-ink` | 深色 `--accent` |
|---|---|---|---|---|
| `indigo`（默认） | `#4f46e5` | `#eef2ff` | `#4338ca` | `#818cf8` |
| `emerald` | `#059669` | `#ecfdf5` | `#047857` | `#34d399` |
| `rose` | `#e11d48` | `#fff1f2` | `#be123c` | `#fb7185` |
| `amber` | `#d97706` | `#fffbeb` | `#b45309` | `#fbbf24` |
| `violet` | `#7c3aed` | `#f5f3ff` | `#6d28d9` | `#a78bfa` |
| `cyan` | `#0891b2` | `#ecfeff` | `#0e7490` | `#22d3ee` |
| `slate` | `#475569` | `#f1f5f9` | `#334155` | `#94a3b8` |

`indigo` 的三段值与 `web/src/index.css` 里原有的默认值**逐字节一致**，所以"不改就是原样"。

### 1.2 自定义主色（hex）

- 接受 `#rgb` / `#rrggbb`（大小写、带不带 `#` 都行），落库前统一规范化成小写 `#rrggbb`。
- `--accent-soft` / `--accent-ink` 由主色派生（朝白/黑混合，规则见
  `prefs.custom_vars`），保证层级关系与内置色板一致。

### 1.3 对比度校验

判据是 **WCAG 相对亮度对比度**，与主色比较的"背景"是当前主题模式的画布底色
（浅色 `#f6f7f9`、深色 `#0c0e12`；`system` 模式取两者中更差的那个）：

| 区间 | 行为 |
|---|---|
| ≥ 4.5:1 | 直接保存，`contrast.ok = true` |
| 2.0 – 4.5:1 | **保存**，但返回 `warning`："对比度只有 x.x:1（低于 4.5:1），文字可能看不清，建议改用 #xxxxxx"；前端原样提示（不吞掉） |
| < 2.0:1 | **400 拒绝**（`主色对比度仅 x.x:1，几乎无法辨认，建议改用 #xxxxxx`），旧值不变 |

- 建议值的算法与前端 `web/src/lib/theme.ts::suggestPrimary` **同一规则**：把主色朝可读方向
  每次混 8%，最多 40 步，取第一个对目标背景 ≥ 4.5:1 的颜色；后端是唯一权威。
- 同时返回 `on_primary_white`：白字压在主色按钮上的对比度（`.btn-primary`），只做展示。

### 1.4 即时生效与回滚

- 前端把后端返回的 `appearance.vars[light|dark]` 直接 `documentElement.style.setProperty`，
  **不需要刷新页面**；侧栏/登录页/按钮在同一帧内换色。
- 品牌名 / 副标题 / 模式 / 氛围开关是本地可算的，保存时**乐观应用**；
  请求失败 → `commitSite(上一个快照)` 把变量、标题、暗色类全部还原，并 toast 报错。
- 主色（含自定义 hex）要等后端算好派生色，因此在响应回来后才应用；失败不改任何东西。
- 后端侧还有一条硬保证：`save_appearance` **先校验、后写库**，被拒绝的请求不会留下
  半截状态（否则前端回滚也回不干净）。

---

## 2. 主题模式

| 值 | 含义 |
|---|---|
| `light`（默认） | 浅色。与历史观感一致 |
| `dark` | 深色。使用 `index.css` 里既有的 `.dark` token 块 |
| `system` | 跟随 `prefers-color-scheme`，系统切换时实时跟随（`matchMedia` 监听） |

- 站点默认值存 `settings['appearance.mode']`，**只有 admin 能改**。
- 侧栏的月亮/太阳按钮是**设备级覆盖**（`localStorage['pcc-theme']`），不影响别人；
  管理员保存站点模式时会清掉本机覆盖，让新默认立刻可见。
- 首屏无闪色：服务端把变量与 `class="dark"` 直接注入 `index.html`（CSP `script-src 'self'`
  不允许内联脚本，所以走行内 `<style>`），JS 只负责后续增量更新。
- 深色可用性的前提是语义色收敛（第 5 节）：`web/src` 里已经**没有**任何 Tailwind 调色板类
  或写死颜色参与主题。

---

## 3. 品牌

| 项 | 存在哪 | 显示在哪 |
|---|---|---|
| 品牌名 | `settings['site.title']`（沿用既有键，默认 `Proxy Control Center`） | 侧栏顶部、登录页标题、浏览器 `<title>`（服务端注入，无闪白）、`/api/prefs` |
| 副标题 / 一句话说明 | `settings['site.subtitle']`（默认 `统一代理基础设施`） | 登录页副标题、侧栏底部 |
| Logo | 数据目录 `branding/logo.png|svg`，`settings['appearance.logo']` 只存 `{file,size,mime}` | 侧栏顶部、登录页（`<img>`） |

- **清空品牌名 → 回退 `Proxy Control Center`**（`prefs.save_appearance` 里 `or DEFAULT_TITLE`）；
  副标题允许留空。
- Logo 限制：PNG / SVG，≤200KB；PNG 校验魔数；SVG 必须是纯文本矢量，
  含 `<script>` / `<foreignObject>` / `on*=` / `href` / `xlink:href` / `<!ENTITY>` /
  `javascript:` / 外链 `url(http…)` 一律拒绝。服务端读文件时只认白名单文件名
  `logo.png|svg`，不拼接请求参数（无路径穿越）。SVG 响应额外带
  `Content-Security-Policy: default-src 'none'`。
- **仓库里不放任何图片文件**：logo 落在 `PCC_DATA_DIR/branding/`。
- 订阅 / 分享的页脚：**不适用**——订阅内容是 YAML/链接（不是 HTML 页脚），
  客户端也没有分享页脚组件；品牌名不会渗进订阅产物。

---

## 4. 登录页（Task 2）

构图（借鉴常见的"氛围插画 + 居中卡片"登录页思路，**不引入任何代码/依赖/图片**）：

- 背景是一张**纯 CSS/SVG 生成的抽象插画**：两层大范围径向渐变打底
  （色相全部取自 `--accent` / `--info` / `--warn`，换主色时插画一起变）、
  3 个 `filter: blur(64px)` 的光斑、一层 46px 细网格（径向遮罩淡出）、
  20 个固定坐标的 SVG 微粒（不用随机数，避免每次渲染跳动）。
- 左侧（lg 以上）是品牌 + 一句话说明 + 四个内核名的弱化文字位；小屏只保留背景氛围与卡片，
  卡片 max 380/392px，`px-4`，375px 不横向溢出。
- 卡片：品牌 logo/首字母块、品牌名、副标题、用户名、密码（带显示/隐藏）、
  "记住用户名"（只存本机 `localStorage`，不是服务端会话）、错误提示（`tone-danger` 面板）、
  提交按钮；首次部署态额外显示"确认密码"与初始管理员提示。
- 动效极轻：卡片 0.42s 淡入+上移，光斑 28–42s 慢漂移，微粒 5–9s 透明度呼吸；
  `@media (prefers-reduced-motion: reduce)` 下**全部静止**。
- 可关闭：后台「登录页氛围效果」开关（站点级，默认开）；登录页右下角"关掉背景"是
  **设备级**（`localStorage['pcc-ambient-off']`），喜欢极简的人可以只用一次。
- 逻辑不动：`/api/bootstrap` 判定、首次建管理员、CSRF、`must_change_password` 强制改密
  全部沿用原流程；改密页复用同一个 `AuthScene` 外壳（相同的背景与卡片）。

---

## 5. 语义色收敛（Task 3.3）

以前散落 145 处 Tailwind 调色板类（`text-red-300`、`bg-amber-500/10`、`border-emerald-500/30`…），
浅色模式下"红 300 白底"几乎看不清。现在收敛成**四个语义类 + 一个面板修饰**：

```css
.tone-ok      /* 成功 */    .tone-warn  /* 警告 */
.tone-danger  /* 错误 */    .tone-neutral /* 中性 */
.tone-panel   /* 同时上边框与柔和底色 */
.tone-dot     /* 状态圆点 */
```

- 每个类只声明一条变量（`--tone` / `--tone-soft`），值来自既有语义 token
  （`--ok` / `--warn` / `--danger` / `--muted`），所以**颜色观感不变**、深浅色自动正确。
- 代码块 / 终端类深色面板用另一组 `--code-*` token（`.code-block`、`text-code-err`、
  `text-code-meta`…）：它们**故意不跟随主题**（终端始终深色）。
- 头像预设 / 未收录内核的首字母色块是**身份色**（`--tag-*`），和状态语义分开。
- 统计：`web/src/**/*.tsx` 里调色板类 **145 → 0**；写死 hex **30 → 21**
  （剩下的 21 个全在 `Terminal.tsx` 的 xterm 主题对象里——xterm 的 `theme` 只接受具体颜色值，
  且终端面板固定深色）。

---

## 6. 首屏拆包 + 路由级 loading（Task 3.1 / 3.2）

- `web/vite.config.ts::build.rollupOptions.output.manualChunks`（函数形式）按包名拆：
  `react-vendor`（react/react-dom/scheduler/react-router*）、`icons`（lucide-react）、
  `xterm`（@xterm/*）、`qrcode`、其余 `vendor` 兜底。
- `web/src/App.tsx`：除 `Login` / `ChangePassword`（未登录第一屏）外，**所有页面与 Layout
  都是 `React.lazy`**——登录页不再把仪表盘/内核工作区/终端带进首屏。
- 路由级 loading：`components/Loading.tsx`
  - `RouteProgress`：顶部 2px 细进度条，按路径 key 重放一次 CSS 动画（无定时器）；
  - `PageSkeleton`：内容区骨架屏（Layout 内 `<Suspense>` 的 fallback）；
  - `BootSkeleton`：外壳还没到时的整页骨架（App 顶层 Suspense）。
- 体积（gzip）：入口 `index.js` **195,086 B → 18,626 B**；登录首屏
  （index + react-vendor + icons + css）**202,921 B → 88,679 B**（目标 ≤160KB）。
  终端（`xterm` 84.7KB）与二维码（`qrcode` 9.5KB）只在对应页面加载。

---

## 7. 接口与权限

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/site` | public | 登录页要用的品牌 + 外观（含 `vars`、`contrast`），**不含**色板清单 |
| GET | `/api/site/logo` | public | 登录页也要显示的 logo，只读白名单文件 |
| GET | `/api/system/settings` | admin | 站点 + 外观 + 色板 + 模式清单 |
| PUT | `/api/system/settings` | admin | 只写 `title/subtitle/public_url`（保留旧行为） |
| GET | `/api/system/appearance` | admin | 外观 + 色板 |
| PUT | `/api/system/appearance` | admin | 主色 / hex / 模式 / 品牌 / 副标题 / 氛围开关 |
| GET | `/api/prefs` | admin | 上面两个的稳定读取别名（运维/验收脚本用） |
| POST | `/api/system/appearance/logo` | admin | `{data: "data:image/png;base64,…"}`，≤200KB |
| DELETE | `/api/system/appearance/logo` | admin | 移除 logo（同时删文件） |

- 全部写操作要求 CSRF 头（沿用 `AuthManager.check_csrf`）。
- 审计：`prefs.appearance.update`，detail 只有
  `{primary, primary_hex, mode, brand, tagline, login_ambient, logo:{file,size}}`，
  **不记录 logo 二进制**；logo 上传/删除也写同一条 action。

---

## 8. 回滚

- 代码：`git revert <this-commit>`；前端产物在 `web/dist`，随 commit 一起回滚。
- 配置：设置页「恢复默认外观」= `PUT /api/system/appearance {primary:"indigo", mode:"light", login_ambient:true}`；
  品牌名清空即回退默认。
- 数据：外观只写 `settings` 表（键名见第 3 节），删掉这些行就回到出厂默认；
  logo 文件在 `PCC_DATA_DIR/branding/`，可直接删除。
