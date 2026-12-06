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

展开时（紧凑列表，`error` 默认展开、`ok` 默认折叠）：

```
● 服务在运行       hysteria-server@… is failed（enabled=enabled）…   [重启节点] [详情]
● 首端口已放行     UDP 59860 没有在本机防火墙上放行（后端=ufw）…      [放行端口] [详情]
● ECH 配置        ECH configList 解析成功；public_name=…            [详情]
```

展开一项后才有：`evidence`（格式化键值）、`why`（一句中文：为什么这项重要）、
文档章节（`FEATURES.zh.md §3.28` 等）、修复入口。

* 全部正常 → 只说一句 **"未发现问题"**（不铺一排绿条）；想看细节点「查看明细」。
* `unknown`（无法检查）≠ 正常：原样显示"读不到 + 原因"，并给「先去这里看」的指引。

## 3. 防呆（四道闸）

| 闸 | 位置 | 行为 |
|---|---|---|
| 1 | 内核 | `level=unknown` 的项 `fix.kind` 一律强制 `none` + `look_at`（不给修复建议动作） |
| 2 | PCC 后端 `hy2._doctor_fix` | 再判一次：unknown 强制 `none`；未登记的动作不给 `dispatch`；client 角色不给 `dispatch` |
| 3 | PCC 前端 `Hy2Doctor.tsx` | 修复按钮只对 `action+dispatch` / `command` 出现；点击先弹窗看"会执行什么 / 影响预览" |
| 4 | 既有写端点 | 真正的执行仍走 `node/action`、`firewall/allow`、`relay/apply`（角色闸门 + 内核写命令） |

修复**绝不自动执行**：弹窗里显示端点、body、等价命令行、影响（是否重启、云安全组改不到），
用户点「确认」才发请求；失败把内核原文留在弹窗里。

## 4. 与其它 Tab 的口径一致

* 顶部面板、其它 Tab 顶部的体检徽标（`Hy2DoctorChip`）、节点行的健康灯（`DoctorNodeLamp`）
  消费**同一份 store**（`web/src/lib/hy2Doctor.ts`），level 也来自内核 `nodes[].level`；
* 前端不再自己算"绿/黄/红"，两处口径不会漂；
* level → 文案/颜色只有一份：`DOCTOR_LEVELS`（ok / warn / error / unknown），
  内核与 PCC 用的是同一套词。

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

跑法：`python3 -m unittest discover -s tests`（本轮 1066 项全绿，基线 1041）。
