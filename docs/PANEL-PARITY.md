# 面板一致性：终端面板 ↔ Web 面板 ↔ kctl

> 一句话：**同一个 `kctl`，两个壳**。终端面板是给人敲的壳，Web 是给按钮点的壳。
> 两个壳必须说同一套话；这份文档说明怎么保证它们不漂移。

## 1. 两边是什么关系

```
            ┌──────────────────────────────┐
  终端（人） │  xray-panel.sh / server.sh /  │
            │  sing-box.sh / hy2-panel-b.sh │──┐
            └──────────────────────────────┘  │  交互：菜单 → 问答 → 写配置
                                              ▼
                                   ┌────────────────────┐
                                   │  kctl.sh（机器接口）│  ← 唯一契约：单行 JSON
                                   └────────────────────┘
                                              ▲
            ┌──────────────────────────────┐  │  非交互：manifest 动作 → kctl/script/builtin
   Web（人） │  PCC 前端按钮 + manifest 动作 │──┘
            └──────────────────────────────┘
```

- **内核侧**只有一个机器接口：`kctl.sh <命令> --json`（PCC 只调它，不读内核内部实现）。
- **终端面板**和**Web 面板**是同一批能力的两个入口。终端菜单项数量通常**多于**
  kctl 命令 —— 多出来的部分就是"只能靠 pty"的交互（这是允许的，也是逃生门）。
- Web 侧只允许三种执行形态：`kctl`（argv 直调）/ `script`（非交互脚本）/
  `builtin`（PCC 自己的复合操作，内部也必须落到内核入口）。
- **pty 不是第四种能力**：它是"终端入口"在 Web 上的投影，不新增任何功能。

## 2. 漂移的三种类型

| 类型 | 含义 | 典型症状 | 怎么修 |
|---|---|---|---|
| `missing_in_web` | kctl 有命令，manifest 里找不到对应动作 | 内核能做、Web 没按钮；或 Web 由 PCC 直连代码实现，没走 manifest | 先补 manifest 动作（声明 `requires_capability` 或 kctl argv） |
| `stale_action` | 动作**显式声明**的 kctl 子命令不存在 | 按钮永远灰着/一按就 UNSUPPORTED（改名后忘了跟） | 改动作里的 `requires_capability` / argv，或删动作 |
| `terminal_only` | 终端菜单有、kctl 没有 | 只能在 pty 里做（卸载、换指纹、改地址族、带宽、Argo 选项…） | **保留 pty 入口**；要变成 Web 按钮，先补 kctl 命令 |

注意 `terminal_only` 不是缺陷，是**边界说明**：它告诉你哪些事现在只能交互做，
不要拿 "script + 猜参数" 去假装非交互（那正是历史上两次事故的来源）。

## 3. 怎么跑检查

```bash
# 最常用：默认 PCC 仓库 + ../kernel-projects（或 ../../kernel-projects）
python3 scripts/check_panel_parity.py

# 指定内核仓库父目录（也可用环境变量）
python3 scripts/check_panel_parity.py --kernel-projects /path/to/kernel-projects
KERNEL_PROJECTS=/path/to/kernel-projects python3 scripts/check_panel_parity.py

# 单核覆盖（调试用）
KERNEL_PROJECTS_HYSTERIA2=/path/to/hysteria2-core python3 scripts/check_panel_parity.py

# 只要机器可读摘要 / 不写表
python3 scripts/check_panel_parity.py --json
python3 scripts/check_panel_parity.py --no-write
```

- **输出**：`panel-parity.md`（默认写在 PCC 仓库根；已加进 `.gitignore`，
  它是"这台机器当前内核版本"的快照，不进仓库）。
- **退出码**：`0` 无漂移 / `1` 有漂移（含内核仓库缺失、能力表读不出）。
- **离线**：只读文件 + 本地跑一次 `kctl capabilities --json`；不联网、不启动服务。
  kctl 跑不起来时退回**静态解析** kctl.sh 里的 commands 字典（表里标 `static`）。
- **不打印真实信息**：只输出命令名、动作 id、菜单文案；绝对路径 / IP / 域名打码。

接入总检查（漂移只 warn，不拦提交）：

```bash
bash scripts/check_all.sh            # 阻断项 + 提示项；漂移只 warn
bash scripts/check_all.sh --strict   # 漂移也当失败（发版前用）
```

### 匹配规则（可解释，不猜）

1. kctl 命令 `server.node.create` → 子命令序列 `["server","node","create"]`，
   同时接受去角色前缀的 `["node","create"]`（manifest 的 builtin 名字习惯
   `node.create.machine`）。
2. 动作侧按来源分"词流"：`exec.program/args/path/steps`、`exec.name`（点号拆词）、
   `action.id`（弱证据）；对每个词流做**按序子序列**匹配（中间允许夹参数）。
3. 显式声明优先：`requires_capability` 与 `exec.program` 指向 `kctl.sh` 的 argv
   直接当"声明"用，反向检查就以它们为准（不猜 builtin 内部调了什么）。
4. 终端菜单项：抽 `ui_menu N "文案"` 与编号行（`1. …` / `${GREEN}1.${RESET} …`），
   用中英术语表做粗粒度对照；名词命中或"强动作词"命中才算覆盖。
   宁漏报不乱报 —— 被误报成 `terminal_only` 会误导人去做不该做的 kctl。

## 4. 约定（新增能力时照这个顺序）

1. **先加 kctl 命令**：内核仓库 `kctl.sh` 里实现，并在 `capabilities` 里如实声明
   `supported`（做不到就 `false` + reason，能力表不撒谎）。
2. **再加 manifest 动作**：`manifests/projects/<kernel>.json` 里加动作，
   `exec` 用 kctl argv 最直接；做不到 argv 的，用 `requires_capability` 绑定到
   对应 kctl 命令。动作 id 用"功能"命名（`service.start`），内核之间保持一致。
3. **最后才在 Web 上做按钮**：按钮只是动作的渲染，不再自己拼命令、不再自己写
   默认值（默认值来自 `params`，参数名与 kctl 保持一致）。
4. **终端菜单是入口之一**：新增终端项时问一句"这条 kctl 有没有命令？" ——
   有就复用同一个实现，没有就明确它只在 pty 里提供。
5. 改完跑 `python3 scripts/check_panel_parity.py`；三条都清零再提交（
   `terminal_only` 允许长期存在，但要在报告里能解释）。

## 5. 局限（知道这些，才不会被表骗）

- **看不到 PCC 直连代码**：`server/pcc/api_hy2.py`、`hy2.py` 这类模块会直接
  `kernelcli.call(...)`，manifest 里没有对应动作 → 表里计成 `missing_in_web`。
  这**是**契约漂移（Web 面板绕过了 manifest），但修法不是补按钮，而是把这些
  调用收敛到 manifest 动作 / 或在动作上声明 `requires_capability`。
- **终端菜单对照是粗粒度的**：它按词命中，不认识"同一个功能换了个说法"。
  新增中文术语时往 `scripts/check_panel_parity.py` 的 `TERM_KEYWORDS` 里加。
- **`requires_capability` 指向缺失命令不一定是坏链**：也可能是"旧内核降级"
  （老 kctl 没有这条，动作就该灰掉）。报告里把它列为 `stale_action` 是让你
  **确认一次**：刻意降级就保留，改名后的漏改就修。
- **能力表按本机实况**：同一内核在只装服务端的机器上，`client.*` 会报
  `supported:false`；表里的 `本机 supported` 列说明这一点，不代表接口不存在。
