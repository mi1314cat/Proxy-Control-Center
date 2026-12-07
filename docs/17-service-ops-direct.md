# 简单操作直连：启动 / 停止 / 重启不再进终端（PCC 2.1）

> 用户原话（2026-12-07）：
>
> 「我点击启动，感觉它直接调用了终端，这种简单操作就尽量给个提示就好，不要去终端。
> 可以有个启动动画，但去终端是多此一举。」

这份文档只讲一件事：**四个内核 × 三个动词（启动 / 停止 / 重启）怎么执行、结果怎么回、失败
了去哪儿看日志**。安装 / 更新内核 / 卸载 / 建节点这些**不是**简单操作，仍然走它们原来的入口
（交互式动作用网页终端、结构化动作用表单或任务），本文不动它们。

---

## 1. 选路判定（唯一实现：`server/pcc/serviceops.py`）

| 内核 | 角色 | 路由 | 实际命令 | 判定依据 |
| --- | --- | --- | --- | --- |
| hysteria2 | server（有节点名） | `kctl.node` | `kctl.sh server node start\|stop\|restart --name <节点>` | HY2 一个节点一个 unit；它的 `service.*` 在 kctl 里是**刻意 UNSUPPORTED** |
| hysteria2 | server（没有节点名） | `systemctl` | `systemctl <op> hysteria-server.service` | 快栏没有节点上下文时不瞎猜，按主单元 |
| xray | server/client | `kctl.service` | `kctl.sh service start\|stop\|restart` | `capabilities.commands.service.control.supported == true` |
| mihomo | server/client | `kctl.service` | 同上 | 同上 |
| sing-box | server/client | `kctl.service` | 同上 | 同上 |
| 任意内核 | 任意 | `systemctl`（兜底） | `systemctl <op> <unit>` | kctl 缺失 / 旧版没声明 `service.control` / 显式没有 kctl |
| 任意内核 | 任意 | `none` | — | 连 systemd 单元都判定不出来 → `code=NO_UNIT`，如实报错，不假装 |

要点：

* **兜底的 systemctl 由 PCC 执行器直接调**。这是「启停一个单元」的简单操作，不是内核配置
  操作：PCC 不写任何 yaml/json、不碰安装目录、不改 unit 文件。
* **PCC 不接管内核配置**这条边界没变：本文所有路径都只调 systemctl / 内核自己的 kctl。
* 选路是**纯函数** `decide_route(project, role, op, caps, kctl, unit, node)`，所以测试可以
  把四个内核 × 三个动词**逐条**断言（见 `tests/test_service_ops.py::RouteDecisionTest`）。

## 2. 接口（admin + 审计 + 三态）

`POST /api/kernels/{project_id}/service`，body：`{"op": "start|stop|restart", "role": "server|client", "node": "<可选>"}`。

* 框架层 `auth="admin"`：非管理员 403（审计记 `service.<op>`）。
* 成功 → `200` + `{ok:true, route, unit, state, enabled, exit_code, duration_ms, ...}`。
* 失败 → `500 service_failed`，`detail` 里是完整结果 + **`journal_tail`**（`journalctl -u <unit>`
  最后 40 行原文）+ `log_hint.path = /cores/<id>?tab=logs`。
* 无论成败都会：
  1. 写一条 `audit`（actor / action=`service.<op>` / target=`<project>/<role>` / result=ok|failed /
     detail = route、命令、退出码、单元状态、耗时、journal 行数）；
  2. **立刻刷新 `cores` 快照**（`service_status` + `last_check`）。

### 为什么要刷新快照（RN 上的真实事故）

2026-12-07 01:57:32 用户在面板点了「启动」，sing-box 01:57:33 真的起来了，但 `cores` 行的
`last_check` 还停在**动作之前**的 01:57:23、`service_status` 还是 `inactive` —— 于是界面继续
显示「已停止」。那一份「已停止」是**陈旧快照**，不是服务真的没起来（直到 02:30:25 的一次
页面自动清点才被刷新）。细节见 `/tmp/sb-why/RCA-sing-box-stop-2026-12-06.md`。

## 3. 前端（唯一实现：`web/src/lib/serviceOps.ts`）

* `service.start|stop|restart`（含 `.client`）在 `runAction()` 里**排在 pty 判定之前**：
  即使某天清单把它标成 pty，也不会退回终端。
* 常用操作条（吸顶那条）点下去：**按钮自己转圈**（`正在启动…` / `正在停止…` / `正在重启…`），
  其它服务动词在此期间置灰防连点；**不导航、不开终端、不进任务抽屉**。
* 成功 toast：`启动成功 · Sing-box：sing-box.service active（kctl.service）`。
* 失败 toast：`启动失败 · Sing-box：<内核/systemd 原文首行>（systemctl）` + **「查看日志」**，
  链接到 `/cores/<id>?tab=logs`（工作区日志 Tab，`?tab=` 深链已经支持）。
* 「原生菜单」仍然是**独立入口**（`consoleUrl(menuTarget(...))`，带 `intent=menu` 直达），
  它和启停是两件事，不揉在一起。
* toast 组件新增可选的 `action`（`{label, to?, onClick?}`），失败提示因此不再是死路。

## 4. RN 真机证据（2026-12-07 02:35，走的就是本文那条路径）

对 `sing-box` 做了一次 `stop → 观察 8s → start`（脚本：`/tmp/sb-why/rn_service_probe.py`，
证据：`/tmp/sb-why/rn-live-probe.json`）：

| 项 | 结果 |
| --- | --- |
| stop 路由 | `kctl.service`（`bash /root/catmi/sing-box/kctl.sh service stop`），0.23s，`state=inactive` |
| 观察窗口 | 8 秒内一直是 `inactive`，`ss` 里 sing-box 的 24 个监听端点全部消失 |
| start 路由 | `kctl.service`（`... service start`），0.43s，`state=active` |
| 端口前后一致 | **是**（24 个端点逐条相同） |
| inbound 恢复 | journal 里 28 条 `... server started`（vless/vmess/trojan/anytls/hysteria2/tuic/naive/shadowsocks/shadowtls/snell） |
| 审计 | 两条 `service.stop` / `service.start`，`result=ok`，detail 里带 route/命令/退出码/耗时 |
| 快照 | `cores` 行刷成 `service_status=active`，`last_check` = 动作之后 |
| 终端 | **没有**：全程没有 PTY / 任务队列 / `/console`，journal 里是 `systemd` 的 `Stopping/Stopped/Started` |

## 5. 测试

| 文件 | 覆盖 |
| --- | --- |
| `tests/test_service_ops.py`（25 项） | 四个内核 × 三个动词选路、兜底、`NO_UNIT`；成功/失败/`STATE_MISMATCH` 三态；审计 + 快照刷新；HTTP 端点（admin-only、500 带 journal、400 参数、403 非管理员、HY2 从 unit 反推节点） |
| `tests/test_service_ops_ui.py`（14 项） | `serviceOps.ts` 纯函数真值（动作判定 / 日志落点 / 成功与失败 toast 文案 / 截断）；页面源码断言（服务动词先于 pty、启停不 `navigate`、按钮内联 spinner、失败 toast 用 `to: t.logUrl`、`?tab=logs` 深链、原生菜单独立、toast 支持 action） |

## 6. 未验证 / 保留

* HY2 的真实启停在 RN 上**没有**跑（HY2 服务端当时有正在使用的节点，不在本次真机窗口内）。
  路由判定与假 kctl 已覆盖；真机验证等下一次 HY2 维护窗口。
* 四个内核的**客户端**角色（`*.client`）只验证了选路与单测，没有在真机上点过（本机没有客户端单元）。
* 「更新内核 / 安装 / 卸载 / 建节点」维持原状（交互式 → 网页终端；结构化 → 表单/任务），
  这是**刻意**的：它们不是简单操作。

## 7. 回滚

只涉及三处，回滚是删除/回退这三块，不影响任何内核配置与 systemd 单元：

1. `server/pcc/serviceops.py`（新文件，删掉即回到旧行为）；
2. `api_system.py` 里新增的 `POST /api/kernels/{project_id}/service` 路由；
3. 前端：`web/src/lib/serviceOps.ts`（新）、`components/ui.tsx` 的 toast action、
   `pages/KernelWorkspace.tsx` 的 `runService`/`busy`/`?tab=` 深链、`pages/Cores.tsx` 的状态读数
   hover 文案。

`git revert <commit>` 即可；不会留下需要清理的 systemd 单元或配置。
