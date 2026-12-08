# 界面文案口径（用户可见文案的唯一标准）

写这份文档的直接原因（2026-12-08 用户原话）：

> 「之后的人肯定不知道，他看为什么有终端这个词，感觉很奇怪。」
> 「像我们这个外部面板有很多地方都是这样，比如工作区这边，它上面写了个'这个内核'，
>   你不感觉很奇怪吗？一般都写 Xray、Mihomo。」
> 「很多小字太密，感官不好。能不能在标题旁边放一个小按钮，点开才显示提示？」

**这套界面是给用户看的，不是给改代码的人看的。** 开发期的取舍、历史 bug、
"我们为什么不那样做"——一律留在源码注释与 `docs/` 里，不要出现在界面上。

## 1. 词表（硬规则，脚本可查）

| 不许出现在用户可见文案里 | 改为 |
|---|---|
| 终端 / PTY / 网页终端 | 控制台（页面名：原生菜单 / 控制台） |
| 全程后台 / 不会打开终端 / 不会跳转 / 零导航 | **删除**（用户不关心我们的导航实现） |
| navigate / 跳转 / `（前端不再 navigate）` | **删除** |
| 这个内核 / 该内核 / 此内核 | 具体名字：Xray / Mihomo / Sing-box / Hysteria2 |

内核显示名**唯一真源**是 `web/src/lib/coreCards.ts` 的 `KERNEL_NAMES`
（后端 `readers.KERNEL_LABEL` 与它同一份口径，`tests/test_ui_copy.py` 会比对）。

**2026-12-08 二次口径：显示名就是全名**——`Xray / Mihomo / Sing-box / Hysteria2`，
不再有 `X 内核 / M 内核 / SB 内核 / HY2 内核` 这套缩写（`tests/test_ui_copy.py` 的
`test_retired_abbreviations_gone_everywhere` 会拦）。因为名就是全名，
`kernelFullName()` 现在直接返回显示名（不再拼成 `短名（全名）`），`KERNEL_PRODUCT`
与 `KERNEL_NAMES` 是同一个对象。后端四个模块（readers / api_pull / kernel_install /
lan）都只是 `readers.KERNEL_LABEL` 的别名，不许再各抄一份字面量。
**内部标识一律不变**：`project_id`（`sing-box`）、路由 `/cores/<id>`、安装目录、单元名。

`*/箭头`：`注释不算`。`// …`、`/* … */`、`/** … */` 里随便写，
里面正是保存"为什么"的地方。

## 2. 常驻小字 → 标题旁的「?」

* 默认**不显示**任何解释文字；需要解释的字段/卡片，把说明挂到标题旁的小按钮：
  ```tsx
  <CardHeader title="日志保留" help={{ what: '超过这个天数的操作日志会被清理；0 = 永久保留。' }} />
  <Field label={<>保留天数 <Help what="…" /></>}>…</Field>
  ```
* 一条说明 **≤2 句**，只写"这一项是什么 / 会做什么"；
  `when`（注意）、`risk`（风险）、`source`（内核说明书章节）都是可选项。
* 仍然允许常驻的小字只有两类：
  1. **值**（默认值、单位、`0 = 不限`），例如 HY2 建节点表单的「默认：…」；
  2. **后果**（一次不可逆操作会动什么），且一句话说完。
* 目标：**每页 ≤2 条常驻小字**。改完用 `scripts/check_ui_density.py` 量。

## 3. 两个自检脚本（交付/CI 都能跑）

```bash
python3 scripts/check_ui_copy.py       # 违禁词 + 模糊内核名，违规非 0 退出
python3 scripts/check_ui_density.py    # 常驻小字统计（hint / 小字 分开数）
```

`scripts/check_ui_copy.py` 会先剥掉注释，再只看**可能被渲染出来**的字符串字面量与
JSX 文本/属性，所以不会因为注释里写了"终端"而误报。

## 4. 一个设置项只能有一处

用户原话：「设置参数怎么上面有一个，下面也有一个？上面和下面有一些冲突。」

* 可编辑的只有一处，那一处就是真源；
* 只读展示必须显示**同一个生效值**（例：`/api/system` 的 `public_base_url`
  现在报 `site.public_url`（设置里填的）> 环境变量，并带 `public_url_source`）；
* `tests/test_ui_params_unique.py` 会扫部署页（参数区恰好 1 个）与设置页
  （同一 `<Field label>` 不许出现两次）。
