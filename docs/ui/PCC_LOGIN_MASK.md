# 登录页「去特征化」与伪装（Task 4）

> 一句话：**没登录的人看到登录页，只能得出"这是一个内部管理后台"，得不出"这是干什么用的"。**
>
> 范围：只改**未登录可见**的品牌/文案/图标，以及登录页左侧插画。
> **管理页内部的业务术语一个字没动**（"内核 / 节点 / 订阅 / 部署"仍照旧，那是给自己人看的）。
> 分支 `pcc/2.1-optimization`，基线 `77da5be`。

---

## 1. 默认文案（可被后台设置覆盖）

| 位置 | 旧（暴露用途） | 新默认 | 来源 |
|---|---|---|---|
| 品牌名（侧栏顶部 / 登录页标题 / `<title>`） | `Proxy Control Center` | **`Console`** | `prefs.DEFAULT_TITLE` → 预设 `neutral.brand` |
| 副标题（登录页 / 侧栏底部） | `统一代理基础设施` | **`内部管理后台`** | `prefs.DEFAULT_SUBTITLE` → `neutral.tagline` |
| 登录页那一句说明 | `登录以管理你的代理基础设施` | **`请使用分配给你的账号登录`** | `prefs.DEFAULT_LOGIN_HINT` → `neutral.login_hint` |
| 登录页页脚 | `所有操作均通过 Adapter 调用原项目，本平台不是第五个代理内核。` | **整句删除** | — |
| 左侧插画文字 | `一台机器一个角色。服务端管四个内核、一键部署与统一订阅；…` + 四个产品名标签 | **整段删除** | — |
| 改密页页脚 | `在服务器上运行 proxyctl admin reset-password` | **改为**"请联系部署这台服务器的管理员" | — |
| favicon | 无（浏览器 404 请求 `/favicon.ico`） | **内联 data: SVG 中性几何标记**（圆角方块 + 同心圆，跟随主色） | `prefs.favicon_data_uri` |
| `<meta name="description">` | 无 | 副标题（如 `内部管理后台`） | `prefs._head_meta` |

默认值同时兜底在前端 `web/src/lib/theme.ts`（`DEFAULT_BRAND` / `DEFAULT_TAGLINE` /
`DEFAULT_LOGIN_HINT`），保证 `/api/site` 还没回来时也不会闪一下旧文案。

---

## 2. 三套伪装预设（设置 → 外观与品牌 → 登录页伪装）

| id | 名称 | 品牌名 | 副标题 | 登录页文案 | 适用 |
|---|---|---|---|---|---|
| `neutral` | **内部后台（默认）** | `Console` | `内部管理后台` | `请使用分配给你的账号登录` | 通用 |
| `ops` | 运维平台 | `Ops Console` | `运维平台` | `请使用运维账号登录` | 已经有一堆内部系统的环境 |
| `blank` | 极简无文案 | `Console` | （空） | （空） | 只留名字，什么都不说 |

- 真源在后端 `prefs.MASK_PRESETS`；前端下拉直接渲染 `/api/system/appearance` 返回的
  `mask_presets`，**不维护第二套文案**。
- 选中预设 = **一键替换**品牌名/副标题/登录页文案；同一次请求里显式给了
  `brand` / `tagline` / `login_hint` 的以显式值为准（预设之后仍可手改，`mask_preset` 记住选择）。
- `blank` 的副标题与文案就是空串：登录页只剩品牌名，不写一个字。

---

## 3. 未登录可见的边界

改了的文件（`web/`）：

```
web/src/pages/Login.tsx         登录 + 首次部署建管理员（同一页）
web/src/pages/ChangePassword.tsx 首次登录强制改密
web/src/components/AuthScene.tsx 登录/改密共用外壳（左侧插画 + 角色）
web/src/lib/theme.ts            默认品牌/副标题/登录页文案兜底
```

**没有**改成"中性"的地方（故意的）：

| 位置 | 为什么 |
|---|---|
| `web/src/components/AppearanceCard.tsx` | 设置页，登录后才可见；里面的"暴露词清单"只用于给管理员提醒 |
| 其它管理页 | 用户自己看的业务术语，改了反而不好用 |
| `web/pages/Setup.tsx` | 登录后的"一键安装"页，不是首次部署页 |
| `docs/`、`server/pcc/*` 里除品牌文案外的注释 | 仓库内部资料，不对未登录的人暴露 |

**首次部署页**在本仓库就是 `Login.tsx` 的 `needs_setup` 分支（"创建管理员账户 / 数据库中还没有账户，
第一个账户即管理员"），已经不含暴露词，因此没有单独改 `Setup.tsx`。

---

## 4. 登录页角色（纯 SVG + CSS）

- **零第三方素材**：没有任何第三方角色形象、表情包、位图或外链；图形只有
  `circle / rect / ellipse / path`，见 `AuthScene.tsx` 的 `AnimeMascot`。
- 造型：圆头 + 胶囊身体剪影 + 面部面板（两只眼睛 + 一条微笑）+ 头顶小光点；
  颜色只吃 `--accent / --accent-ink / --surface / --ink` 四个语义变量，
  换主色、切深浅色都跟着变。
- 动效三条，都很轻，且**只动 `transform` / `opacity`**（不触发重排）：
  - 漂浮 `pcc-mascot-float` 6s，上下 9px；
  - 呼吸 `pcc-mascot-breathe` 5.2s，头/身体缩放 1 → 1.045；
  - 眨眼 `pcc-mascot-blink` 7.6s，96%–98% 把眼睛压扁（"偶尔眨一下"）。
- `prefers-reduced-motion: reduce` → 三条动效全部 `animation: none`。
- **只在 `lg` 以上的左侧插画位渲染**（`hidden … lg:flex`）：375px 下角色根本不进 DOM，
  因此不可能遮挡表单或造成横向溢出。
- 站点级开关「登录页角色」（默认 on）+ 后台可关；关掉后回到原来的纯氛围背景。

样式注入方式：`AuthScene.tsx` 里一个 `<style>{MASCOT_CSS}</style>`（这些类只属于登录场景，
所以不往 `index.css` 里塞）。CSP 是 `style-src 'self' 'unsafe-inline'`，行内 `<style>` 合法。

---

## 5. 设置项与审计

`PUT /api/system/appearance` 新增三个字段（都只 admin，全部写审计）：

| 字段 | 类型 | 语义 |
|---|---|---|
| `mask_preset` | `neutral` / `ops` / `blank` | 伪装预设；未知值 → 400 |
| `login_mascot` | bool（默认 true） | 登录页角色开关；非布尔 → 400 |
| `login_hint` | string ≤96（可空） | 登录页文案；**留空 = 回落到预设那一句** |

返回的 `appearance` 里多了 `mask_preset` / `login_mascot` / `login_hint`（实际显示的那一句）
/ `login_hint_custom`（管理员自己填的那一行，设置页输入框回显用）。

审计：`prefs.appearance.update`，detail 里只记**选择项**
（`mask_preset` / `login_mascot` / `login_hint` / brand / tagline / mode / 色值 / logo 文件名+大小），
不记 logo 二进制。

---

## 6. 老装机的迁移

`prefs._LEGACY_NEUTRALIZE`：读取时把**旧默认值**映射成新默认值（**不写库**）：

```
"Proxy Control Center" → "Console"
"统一代理基础设施"      → "内部管理后台"
```

这样老机器升级后登录页不会再挂出旧文案；用户自己起过的名字**不动**。
（保存时也过一遍这张表，所以就算有人手动把品牌名改回旧默认，落库的还是中性值。）

---

## 7. 验收命令

```bash
# 测试（基线 1191 → 现在 1221，只增不减）
python3 -m unittest discover -s tests

# 前端
cd web && npx tsc --noEmit && npm run build

# 未登录可见文案：0 命中（源码 + 首屏 HTML 两条线，见 tests/test_appearance.py）
grep -rniE "proxy|代理|节点|内核|订阅|control center|翻墙|机场|vpn|clash|xray|sing-box|mihomo|hysteria" \
  web/src/pages/Login.tsx web/src/pages/ChangePassword.tsx web/src/components/AuthScene.tsx

# 真机：首页 HTML 0 命中 + 中性 favicon + title = 品牌名
curl -sk https://<rn>:18788/ | grep -ciE "proxy|代理|节点|内核|订阅|翻墙|机场"
curl -sk https://<rn>:18788/ | grep -o "<title>[^<]*</title>"
```

---

## 8. 已知残留（本次**未能**清掉，需要仓库负责人拍板）

| 位置 | 内容 | 影响 | 建议 |
|---|---|---|---|
| `web/src/lib/store.tsx:63` | `FALLBACK_SITE.subtitle = '统一代理基础设施'` | 只在 `/api/site` 回来之前的内存兜底里，**从不渲染**（登录页读的是 `theme.ts` 的兜底），但会进首屏 chunk 文本 | 该文件不在本次可改范围；一行改成 `DEFAULT_TAGLINE` 即可 |
| `web/src/components/ui.tsx:257` | `来源：内核自己的中文功能说明书` | 只在登录后内核页的"说明"弹窗里出现 | 同上，不在本次可改范围 |
| `web/index.html:12` | `<title>Proxy Control Center</title>` | 静态兜底标题；服务端注入后浏览器实际拿到的是 `<title>Console</title>`；**构建产物 `web/dist/index.html` 里仍留着这行** | 一行改成 `<title>Console</title>` 即彻底干净 |

`web/dist/` 已用 `HEAD + 本次改动` 的干净树重建（**不是**在带其它人未提交改动的
工作区里构建的），所以不会把别人的在途改动打进产物。

---

## 9. 回滚

```bash
# 只回滚本次提交（不动别人的改动）
git revert --no-edit <本次 commit>

# 只回滚"文案"（保留角色/预设/主题）：把 brand/tagline/login_hint 改成你自己要的
# 注意：旧默认值 *写不回去* —— 写入也会过 _LEGACY_NEUTRALIZE，要恢复旧默认只能回滚代码。
curl -sk -X PUT https://<rn>:18788/api/system/appearance \
  -H 'Content-Type: application/json' -b cookie.txt \
  -d '{"brand":"My Console","tagline":"内部系统","login_hint":"请使用工号登录"}'

# 真机回滚：install.sh 每次 update 都会备份到 /root/pcc-update-backup-<ts>/
ssh rn 'ls -1d /root/pcc-update-backup-* | tail -3'
```

---

## 10. 忘记管理员密码怎么办（登录页不再写命令名）

改密页那句 `proxyctl admin reset-password` 已经从**页面**上去掉了（命令名本身就是特征）。
需要时在服务器上执行：

```bash
sudo proxyctl admin reset-password          # 交互式重置管理员密码
sudo cat /etc/proxy-control-center/initial-admin   # 首次安装生成的初始凭据（仅 root 可读）
```
