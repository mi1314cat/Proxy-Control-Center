# HY2 一键体检（PCC 2.1 · 「体检」按钮）

> 用户原话：**"PCC 面板界面很简单、清晰度足够高，操作自由度也很高，但要有很高的防呆，而且要足够简洁。"**
>
> 落点：HY2 工作区**顶部**一个「体检」按钮。点一下就知道"这台机器现在哪里不对、为什么、怎么修"，
> 不用在「节点 / 中继与分流 / 出站与分流」几个 Tab 之间来回查。

## 1. 一条链路（只有一条）

```
浏览器  ──GET /api/client/hysteria2/doctor[?node=N]──▶  server/pcc/api_hy2.py
                                                            │  透传（不重新实现检查）
                                                            ▼
                                             kctl.sh server doctor [--name N] --json
                                                            │  只读：systemctl / ss / 证书 / 防火墙探测 / 磁盘 / df
                                                            ▼
                                        14 项 checks[]（level + detail + evidence + why + fix）
```

* 检查项、level、修复建议**全部**由内核 `kctl server doctor` 产出（见 hysteria2-core
  `docs/FEATURES.zh.md` §3.28）；PCC 只做展示模型。
* kctl 缺失 / 旧 kctl 没有 `server.doctor` → `200 + available:false + reason`
  （**不是 500、更不是"没问题"**）：PCC 不会自己去读 systemd / ss / `/etc/hysteria` 顶替，
  那会变成第二套真相。
* 一次请求读全 14 项（不是一项一个请求），非 root 可跑，不做网络请求。

## 2. 展示形态（默认一行，点开才看详情）

收起时：

```
[🩺 体检]  ·  3 项正常 · 2 项需要注意 · 1 项异常 · 1 项无法检查        体检只读 · 未知≠正常
```

> **`info`（提示）不算"需要注意"**：`firewall.range_hint` 这类项的原始 level 是 `warn`，
> 但它唯一的"问题源"是**服务器服务商控制台上的策略 / 公网可达性**（主机之外），
> 既不是本机可用性问题、也不是 PCC 能改的。所以 PCC 把它降级成 **`info`**：
> 中性颜色、默认折叠、**不计入「需要注意」、不产生黄标**，也不会让健康机器变成"有问题"
> （`all_ok = ok + info == total`）。结论不重算：每项都保留 `kernel_level` / `kernel_detail`，
> 诊断时 JSON 里照旧能查到内核原话。

展开时（紧凑列表，`error` 默认展开、`ok` 默认折叠）：

```
● 服务在运行       hysteria-server@… is failed（enabled=enabled）…   [重启节点] [详情]
● 首端口已放行     UDP 59860 没有在本机防火墙上放行（后端=ufw）…      [放行端口] [详情]
● 跳跃区间…        宿主侧只需首端口（内核对其它端口做 REDIRECT）…     无修复按钮（info）
● ECH 配置        ECH configList 解析成功；public_name=…            [详情]
```

展开一项后才有：`evidence`（格式化键值）、`why`（一句中文：为什么这项重要）、
文档章节（`FEATURES.zh.md §3.28` 等）、修复入口。

* 全部正常 → 只说一句 **"未发现问题"**（不铺一排绿条）；想看细节点「查看明细」。
* `unknown`（无法检查）≠ 正常：原样显示"读不到 + 原因"，并给「先去这里看」的指引。
* `info`（提示）**不给修复按钮**（后端强制 `kind=none`）：它不影响本机可用性，
  给"修复"按钮只会把人引到主机之外的策略上去。

### 2.1 界面不展示"云厂商侧策略"

节点卡片上**只有一档本机状态**：`首端口 <端口> 已放行` / `未放行`（中性 ok/红 bad），
不再并列"区间未整段"这种黄色提示。原因（用户原话）：

> "云安全组这个作为服务器服务商上的策略，我们这个可以不显示。不然看起来不简洁。
>  而且有一个黄色的，看起来不舒服，让人感觉无法使用。"

所以：

| 位置 | 现在的行为 |
|---|---|
| 节点行「首端口」列 | 只按 `kctl server firewall` 的 `first_port_open` 显示 已放行 / 未放行 / — |
| `hop_range_open` | 后端 JSON 里仍保留（诊断用），**界面不渲染**；`server firewall` 的 notes 里属于主机之外的两条（"云安全组要整段" / "NAT 网关在主机之外"）被过滤进 `firewall.diagnostic_notes`，不进 `firewall.notes` |
| 「放行端口」弹窗 | 只讲"会做什么 / 不会动什么"；不再有"云安全组"红条 |
| `firewall.range_hint` | level 降级为 `info`，标题改成「跳跃区间（宿主侧只看首端口）」，detail/why 用宿主口径，原文进 `kernel_detail` |

文档里可以写的那一句（**只在文档、不在界面**）：如果本机已放行但公网仍不可达，
再检查服务器服务商控制台上的入站规则（云安全组 / NAT 网关）—— 那是主机之外的策略。

## 3. 防呆（四道闸）

| 闸 | 位置 | 行为 |
|---|---|---|
| 1 | 内核 | `level=unknown` 的项 `fix.kind` 一律强制 `none` + `look_at`（不给修复建议动作） |
| 2 | PCC 后端 `hy2._doctor_fix` | 再判一次：unknown 强制 `none`；未登记的动作不给 `dispatch`；client 角色不给 `dispatch` |
| 3 | PCC 前端 `Hy2Doctor.tsx` | 修复按钮只对 `action+dispatch` / `command` 出现；点击先弹窗看"会执行什么 / 影响预览" |
| 4 | 既有写端点 | 真正的执行仍走 `node/action`、`firewall/allow`、`relay/apply`（角色闸门 + 内核写命令） |

修复**绝不自动执行**：弹窗里显示端点、body、等价命令行、影响（是否重启、云安全组改不到），
用户点「确认」才发请求；失败把内核原文留在弹窗里。

## 4. 与其它 Tab 的口径一致（含**作用域**）

* 顶部面板、其它 Tab 顶部的体检徽标（`Hy2DoctorChip`）、节点行的健康灯（`DoctorNodeLamp`）
  消费**同一份 store**（`web/src/lib/hy2Doctor.ts`），level 也来自内核 `nodes[].level`；
* 前端不再自己算"绿/黄/红"，两处口径不会漂；
* level → 文案/颜色只有一份：`DOCTOR_LEVELS`（ok / warn / error / unknown），
  内核与 PCC 用的是同一套词。

**但"同一份数据"不等于"同一个作用域"**：顶部是「针对某一个节点」的 14 项，节点灯是
「每个节点聚合后的 level」。所以：

* 体检必须带**当前选中的节点**（「节点」Tab 里点节点名 = 设为体检对象；行内健康灯也可点）；
* 没有选中节点时，PCC 显式取「首个运行中的节点」`--name`（**不把 auto 交给内核**：内核 auto
  会优先落到模板节点 `default`，inactive 的模板会让健康机器报 `error=1`）；
* 极端情况下仍是整机口径（auto / 模板 default）→ 后端**禁止派发 `node.start`**
  （`_doctor_scope_guard`，改成"先选择节点"的提示），UI 顶部固定显示「当前体检范围：…」。

## 4.1 缓存与失效

* store 的缓存键 = **node + 后端版本**（`core` / `kctl` rev），换节点或内核升级都不复用旧结论；
* 任何写操作成功（启停 / 删除 / 放行 / 分流 apply / 建节点 / 一键启动 / 中继写）后调用
  `reloadDoctorAfterWrite()`：先 `invalidateDoctor()`（view 置空，行内体检灯同时消失，
  不会出现「运行中」+「服务没在跑」并存），再立刻重拉。

## 5. 测试

`tests/test_hy2_doctor.py`（25 项，全部用假 kctl.sh，不动本机任何服务）：

* 14 个 id 原样透传、level 不重算、一次调用（除 `capabilities` 能力闸门）；
* `unknown` 项（含内核误给 action）→ 强制 `none` + 无 `dispatch` + 有"先去这里看"；
* action → 既有写端点（`node/action`、`firewall/allow`、`relay/apply`），未登记动作只留命令 + 说明；
* client 角色：能读，但修复入口降级成"可复制命令"（`can_fix=false` + 原因）；
* 全绿 → `all_ok=true`；`checks` 缺失 → `partial=true`（不明说正常）；
* kctl 缺失 / 旧 kctl → `available=false` + 原因；summary 与 checks 不一致 → 按 checks 重算 + 记 note；
* 前端接线：14 项标题对照表、四个 level 文案、error 默认展开、unknown 无修复按钮、
  顶部挂载、节点行/其它 Tab 共用 store。

跑法：`python3 -m unittest discover -s tests`（基线 1191 → 本轮 **1275 项全绿**；本次新增
`tests/test_hy2_firewall_layers.py`（14）· `tests/test_hy2_relay_scenario.py`（21）·
`tests/test_hy2_share_two_step.py`（18），其余是既有文件里按新契约更新的断言）。
