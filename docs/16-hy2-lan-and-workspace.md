# 16 · HY2 局域网「真的能开」+ 客户端工作区对齐 + 日志操作统一（2026-12-07）

> 用户三句话（原文）：
> 1. "CC 的操作日志显示 `client.lan.open` **返回 ok 两次**，但界面显示黄色告警" —— 说明该动作在后端是
>    "只返回了指引、并没有真的改监听地址"。
> 2. "客户端角色的 HY2 工作区与其他三个内核「格格不入，多了一些东西」。"
> 3. "日志有两个入口 —— 运维中心有完整操作，而每个内核工作区里的日志『只能看、无法任何操作』。"

这一轮把三件事都落地了。**核心结论：第 1 条不是 UI bug，是内核能力缺口**（HY2 的 kctl 把
`client *` 全写成 UNSUPPORTED，PCC 只能给命令）；本轮由内核侧补了 `client.lan`，PCC 改成真的调用。

---

## 1. 内核契约（hysteria2-core `pcc/2.1-min-fixes`，commit `5caaed7`）

| 命令 | 性质 | 说明 |
|---|---|---|
| `kctl.sh client lan show [--json]` | 只读（非 root 可跑） | `listen{socks5,http}` / `scope(loopback\|lan\|wildcard)` / `lan_open` / `lan_urls` / `warning` / `close_command` / 单元 active·enabled |
| `kctl.sh client lan --listen <addr:port> [--proto socks5\|http\|both] [--allow-lan] [--no-verify] [--http-listen H:P] [--json]` | 写 | 备份 → 校验 → 写 → `validate_client_cfg` → 重启 `hysteria-client` → 轮询 `is-active` 稳定 1.5s → `ss` 复核 →（socks5）本机 `curl --socks5` → 失败自动回滚 |

- **唯一实现**：`hy2-panel-b.sh:client_lan_apply_core()`（面板菜单 `2 客户端 → 3 代理设置` 走的是同一个
  core，`client_ports_write_core()` 是唯一写文件实现）。kctl 只做参数校验 + 退出码映射。
- **三态**：`data.code` = `OK` / `ROLLED_BACK` / `ROLLBACK_FAILED`；另有 `PREFLIGHT_FAILED` 语义的场景
  （参数/端口冲突/未安装，**一个字节都不写**）与 `BACKUP_FAILED`、`VALIDATION_FAILED`（写成
  `ROLLED_BACK` + `data.failed_step=validate`，此时服务**没重启**）。
- **安全闸**：写 `0.0.0.0` 必须显式 `--allow-lan`，否则 `INVALID_ARGUMENT`/exit 2 且不写；结果必带
  `data.warning`（"会暴露到局域网，勿在不可信网络使用"）。
- **`--proto both` 语义**：socks5 用 `--listen` 给的 `addr:port`；http **只换 host、保留自己的端口**
  （撞上就 `port+1`）。
- **能力键**：`capabilities.commands.client.lan` / `client.lan.show` / `client.lan.set`（`since: 14`）。

### 1.1 两个真机才暴露的坑（都修了，写进契约）

1. **监听是"握手成功之后"才 bind 的**。CC 实测：17:02:05 重启 → 17:02:30 才出现
   `SOCKS5 server listening`（中间 25s 都在连服务端）。只看 `is-active` 会立刻"成功"、`ss` 里却什么都没有
   —— 首轮验证就是这么误判失败并触发回滚的。现在复核用 `client_lan_wait_listen()`
   （`CLIENT_LAN_SS_WAIT_SECS`，默认 30s，单元掉线立刻失败）。
2. **kctl 与面板不在同一个目录**。PCC 把 `kctl.sh` 分发到 manifest 的 client `install_dir`
   （`/root/catmi/hy2_client/`），而面板装 `/root/catmi/hy2/`。旧版 `_hy2_machine_call` 只认"自己旁边"，
   于是**客户端机器上所有写命令**都直接 `MISSING_DEPENDENCY`。现在按
   `$HY2_PANEL_B` → 自己旁边 → `/root/catmi/hy2/` → `$INSTALL_DIR` → `/opt/hysteria2` 找带
   `__HY2_JSON__` 的面板。

---

## 2. PCC 后端（`server/pcc/lan.py`）

- `_client_lan_capability(kernel)`：能力事实**只**来自 `kctl capabilities`（`kernelcli` 有 30s 缓存），
  不再写死"HY2 没有 client.lan"。`entry()` 多返回一个 `client_lan_capability` 块。
- `open_to_lan(kernel, listen=None, proto="both", allow_lan=None)`：
  - 默认目标 = **本机局域网 IPv4 + 现有 socks5 端口**（比 `0.0.0.0` 更窄；`0.0.0.0` 只有显式传才用，
    且自动补 `--allow-lan`）；
  - 成功 → `{ok:true, listen, urls[], primary, message, warning, close_command, data, after}`（**绿色**）；
  - 失败/回滚 → `{ok:false, code, reason(含内核原文), kernel_error, rolled_back, rollback_verified,
    failed_step, backup, manual_commands, after}`（**红色**）；
  - 内核确实没有能力 → `{ok:false, unsupported:true, needs_kernel_support:true, reason, suggested_commands,
    kernel_side_todo}`，文案固定为"这台机器的内核不支持 client.lan …——请先更新 kctl"。
  - 没有局域网 IP → `code=NO_LAN_IP`，**不猜**、不调 kctl。
- `_hy2_action()` 同步改成"能力驱动"：有 `client.lan` 时 `available:true` 并给真实命令；没有时给
  "更新 kctl" + 面板手工兜底命令（这才是唯一该出现黄色提示的场景）。

---

## 3. PCC 前端：与其它三个内核对齐（差异清单 + 处理方式）

对齐目标 = mihomo / sing-box / xray **客户端**工作区的形状：Tab = `概览 / 节点 / 协议 / 分享 / 日志 / 高级`，
概览卡片顺序 = `安装语义 → 通用概览（常用操作/服务状态）→ 本内核特有卡`。

| # | 差异（客户端角色 HY2 原来多出来的东西） | 处理方式 |
|---|---|---|
| 1 | 多两个 Tab：`中继与分流`、`出站与分流` | **收进「高级」**（两个折叠段，能力不减）；Tab 条只剩与其它内核相同的五个 + 高级 |
| 2 | 顶部多一个「这个内核是干什么的」说明块（`Hy2IntroBar`） | **收进「高级」**（`AdvancedSection`），服务端仍在顶部 |
| 3 | 顶部多一个「一键体检」按钮/摘要（`Hy2Doctor`） | **收进「高级」**（客户端）；服务端仍在顶部 |
| 4 | 概览多一张「功能说明（9 项）」（`Hy2FeaturesCard`） | **收进「高级」**（客户端）；服务端仍在概览 |
| 5 | 概览多一张「局域网接入」卡（`Hy2ClientAccessCard`） | **保留**，但位置从"最上面"挪到「通用概览之后」，与其它内核"特有卡在最后"同序 |
| 6 | 「高级」页比其它内核少 | 不变；HY2 专属的 5 段固定排在**通用三块之后**（骨架相同，专项在后） |

另外前端把 `client.lan.open` 的结果画全了（`Hy2ClientAccessCard`）：

- 成功 → 绿色：`已开放到局域网：<listen.socks5>` + 每条 `socks5://… / http://…` 带**复制**按钮 +
  `改回仅本机：<close_command>`；
- 失败/回滚 → 红色：`内核已自动回滚（配置已恢复，服务仍正常）` 或 `开放失败（<code>）`，正文带
  内核原文，附 `手工恢复：<manual_commands>`；
- 能力缺失 → 唯一允许的黄条：**"这台机器的内核不支持，请先更新 kctl"**；
- 每次成功/失败后自动重读 `/api/client/lan`（真实监听来自 `ss`，不是"我以为改了"）。

---

## 4. 日志操作统一（工作区「日志」Tab）

`KernelWorkspace` 的「日志」Tab 换成 `WorkspaceLogsTab`：**同一批后端接口 + 同一套危险动作语义**。

| 能力 | 运维中心「内核日志」 | 工作区「日志」（本轮之后） |
|---|---|---|
| 刷新（来源盘点 + 尾部） | ✅ | ✅（同一 `GET /api/kernels/logs` + `…/<kernel>?lines=`） |
| 下载 | ✅ | ✅（同一 `…/<kernel>/download`，1 MiB 上限并标注截断） |
| 清空 | ✅ | ✅（同一 `POST …/<kernel>/clear`） |
| 清空的危险语义 | admin + 二次确认（输入来源 id 或 `CLEAR`）+ 审计 + `dry_run` 预览 + 文件先备份再 truncate + journal 只做视图级（`physical:false`） | **完全一致**（同一个后端实现，前端只是把 kernel 锁死成当前内核） |

旧实现只是把清单里的 `logs.*` 动作列成一排「查看」按钮（点开还是终端），所以"只能看、无法操作"。
这些原生入口**没有删**，降级为页面最下面的「内核自己的日志入口」兜底。

> 说明：本轮没有把 `Operations.tsx` 里的 `KernelLogsPanel` 抽成共享组件 —— 任务给定的可改文件
> 清单不含 `Operations.tsx`。两处因此是"同一批接口 + 同一套语义"的两份渲染，而不是同一个组件；
> 若要真合并成一份，只需把 `KernelLogsPanel` 提到 `web/src/components/` 并让两个页面都用它（下一步）。

---

## 5. 真机证据（CC 192.0.2.20，2026-12-07）

命令：`kctl.sh client lan --listen 192.0.2.20:26542 --proto both --allow-lan --json`

```
# 前
LISTEN 0 4096 127.0.0.1:26542 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:26543 0.0.0.0:*
# 后
LISTEN 0 4096 192.0.2.20:26542 0.0.0.0:*  users:(("hysteria",pid=3963867,fd=7))
LISTEN 0 4096 192.0.2.20:26543 0.0.0.0:*  users:(("hysteria",pid=3963867,fd=6))
```

- `data.code=OK`，`changed=true`，`restarted=true`，单元 `active/enabled` 不变；
- 本机 `curl --socks5 192.0.2.20:26542 https://api.ipify.org` = `198.51.100.10`；
- **同局域网另一台机器（192.0.2.33）**：`curl --socks5-hostname 192.0.2.20:26542` 与
  `curl -x http://192.0.2.20:26543` 都 = `198.51.100.10`；该机**直连**出口是 `198.51.100.54`
  → 证明流量真的走了 CC 的隧道，而不是本地直连；
- 失败路径真机触发两次（链路握手超时）：`code=ROLLED_BACK`、`rollback_verified=true`、配置回到
  `127.0.0.1`、单元复核 active，`failed_config_backup` 留证据；
- 幂等复跑同参数 → `changed=false / restarted=false`（不重启）；
- `0.0.0.0` 不带 `--allow-lan` → `INVALID_ARGUMENT`/exit 2，配置未改；
- 端口冲突（`…:22`）→ `CONFLICT`/exit 5，配置未改；
- **服务单元**：CC 上 236 个 service 单元的 `active/enabled` 与操作前**逐条 diff 无差异**
  （唯一变化的只有 `hysteria-client` 的 PID/启动时间，属于本次授权重启）。

### 5.1 RN 侧为什么没法直接 curl（如实记录）

RN 是公网 VPS（`198.51.100.10`），**没有到 CC 所在内网网段 `192.0.2.0/24` 的路由**（这是文档占位网段）：

```
$ ip route get 192.0.2.20
192.0.2.20 via 198.51.100.1 dev eth0 src 198.51.100.10   # 走默认网关 → 必然超时
$ timeout 5 bash -c 'echo > /dev/tcp/192.0.2.20/26542'; echo $?   # 124 = 超时
```

所以"从 RN `curl --socks5 192.0.2.20:26542`"在物理上不可能（私有地址 + 无路由）。
**等效验证**用的是同一局域网的另一台真机 `192.0.2.33`（上表），它证明的正是用户要的那件事：
局域网设备能用、且出口是 RN 的 `198.51.100.10`。
如果以后一定要 RN 侧数字，得让 HY2 也监听 awg 地址（如 `10.66.66.2:26542`）或在 RN 上加到该网段的路由
—— 这两件都超出本轮契约，未做。

> 另一个现场细节：这台开发机 DNS 是 fake-ip（`198.18.0.0/16`），`curl --socks5`（本地解析）会把
> fake IP 递给代理导致 `SOCKS5 code 4`；测局域网代理请用 `--socks5-hostname`（远端解析）。CC 本身没有
> fake-ip，所以内核侧"本机 curl 验证"用 `--socks5` 是正常的。

---

## 6. 回滚 / 关闭局域网（用户要的"怎么关"）

```bash
# 1) 一键改回仅本机（推荐；等价于把两个 listen 都写回 127.0.0.1 并重启）
bash /root/catmi/hy2_client/kctl.sh client lan --listen 127.0.0.1:26542 --proto both --json

# 2) 现场状态
bash /root/catmi/hy2_client/kctl.sh client lan show --json      # scope 应为 loopback
ss -lntp | grep -E '2654[0-9]'                                   # 应显示 127.0.0.1

# 3) 万一内核侧改坏了（写前备份在 /tmp/hy2-client-lan-bak/）
cp /tmp/hy2-client-lan-bak/current.yaml-<时间戳>.yaml /root/catmi/hy2_client/current.yaml
systemctl restart hysteria-client.service

# 4) 连内核 CLI 也回滚（部署前留的 .bak）
cp /root/catmi/hy2/hy2-panel-b.sh.bak-20261207-170141 /root/catmi/hy2/hy2-panel-b.sh
cp /root/catmi/hy2_client/kctl.sh.bak-20261207-170141 /root/catmi/hy2_client/kctl.sh
```

PCC 侧回滚：`git revert <本轮 commit>`；PCC 只是调用方，回滚它不会改内核配置。

---

## 7. 未验证 / 已知边界

1. 本轮**没有**把新 PCC 部署到 CC、也没有重启 `pcc-client`（用户正在用这个 Web）。因此
   `client.lan.open` 的**端到端**（浏览器点按钮 → 内核真的改）只有内核侧真机 + 单测/mock 证据，
   没有"部署后从界面点一次"的截图。部署后自检：
   `curl -X POST -H 'Content-Type: application/json' -d '{"kernel":"hysteria2"}' http://127.0.0.1:<pcc>/api/client/lan/open`
   （先 `client lan --listen 127.0.0.1:26542` 把状态收回"仅本机"，否则会走 `already_open` 短路）。
2. `Operations.tsx` / `Egress.tsx` **没有改**（不在任务给定的可改清单里）。它们读的是同一份
   `lan.view()` / `lan.open_to_lan()`，所以按钮会真的生效、黄条会消失；但"绿色 + 可复制 URL"的详细
   呈现落在 `Hy2Workspace.tsx` 的「局域网接入」卡上。
3. RN 侧 `curl` 无法验证（见 §5.1，无路由）。
4. `--proto both` 的 http 端口沿用旧值（撞上 socks5 新端口才 `+1`）；要精确指定用 `--http-listen`。
