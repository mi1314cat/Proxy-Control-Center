# 第二轮架构纠偏 — P0 问题清单（证据先行）

日期：2026-12-01　基准提交：`ba6efcf`（`main`）
环境：PCC 主机 = LAN 机器 `pcc-host`（192.0.2.20，x86_64）；rn = 公网 VPS（203.0.113.10:6541，
四个内核 + 分享服务）；cc = 客户端机（192.0.2.10，Armbian aarch64，四个客户端）。

> 本文件只记录**已经复现并抓到证据**的问题。每条都给出复现命令与原始输出，
> 后续阶段按此清单修复并在 `docs/04-testing.md` 回填 PASS / PARTIAL / FAIL / BLOCKED。

---

## P0-1　HY2 脚本路径错误（用户报错，已复现）

**现象**：`bash: /var/lib/proxy-control-center/projects/hysteria2/hy2-panel-b.sh: No such file or directory`

**根因（三层叠加）**：

1. manifest 把整条路径写死在 `{_scripts}` 下：
   `manifests/projects/hysteria2.json` 的 6 个 pty 动作全部是 `{_scripts}/hy2-panel-b.sh`。
2. 该缓存目录在目标机上根本不存在：rn 上 `ls /var/lib/proxy-control-center/projects/` 只有 `mihomo xray`。
3. 即使同步了源码，文件名也不对：rn 上**实际安装**的脚本是 `/root/catmi/hy2/hy2-panel.sh`
   （`hy2-panel.sh`，不是 `hy2-panel-b.sh`）。

**证据**：

```
$ python3 -c "...hysteria2.json..."      # 见下
core.install.server server -> {_scripts}/hy2-panel-b.sh
node.create        server -> {_scripts}/hy2-panel-b.sh
...
$ ssh server-host 'ls -la /root/catmi/hy2/'
-rwxr-xr-x 1 root root 108 ... hy2-panel.sh
$ ssh server-host 'ls /var/lib/proxy-control-center/projects/'
mihomo
xray
$ ssh server-host 'find / -maxdepth 6 -name "hy2-panel*.sh"'
/root/catmi/hy2/hy2-panel.sh
```

**修复方向**：统一脚本解析器（install dir → 代码缓存 → 候选相对路径 → glob → 按 pin 的 ref 同步 → 目标机存在性/可执行位校验），
路径检查必须在**目标机**上执行；manifest 只声明「相对路径 + 候选 + 仓库/版本」，不再拼绝对路径。

---

## P0-2　CC 从来没有接入过用户实际使用的面板（已确认）

**现象**：用户「在 CC 上没有看到客户端管理」「服务端页面却出现部分客户端功能」「无法确认 PCC 是否读取了 CC」。

**根因**：拓扑问题，而不是 UI 问题。

```
$ ssh server-host 'SELECT id,name,address,transport FROM hosts'        # rn 的 PCC 数据库
{'id': 'host_nz8z98wvgp', 'name': 'local', 'address': '127.0.0.1', 'transport': 'local'}
cores: xray/mihomo/sing-box/hysteria2/share-service（全部 host_id = local）
```

也就是说：用户打开的公网面板（rn:18788）里**只有 rn 自己**一台主机，CC 从未被登记。
而 rn 这台公网 VPS **无法访问 CC 的局域网地址**：

```
$ ssh server-host 'ssh -o BatchMode=yes -p 22 root@192.0.2.10 true'
ssh: connect to host 192.0.2.10 port 22: Connection timed out
$ ssh server-host 'ss -ltn | grep 2222'   # 反向隧道测试：未建立
```

同时 CC 上还残留着旧部署：`pcc-server.service`（8788）+ `pcc-agent.service` 都在跑，
这正是「客户端机器上出现服务端功能 / 状态看起来对不上」的来源。

**处理（本轮已执行）**：

- CC 上 `pcc-agent` 已 stop+disable+删单元（旧架构残留，0 个单元）。
- CC 上旧的 `pcc-server` 已 stop+disable（客户端机不再承担面板角色；数据保留）。
- 把 PCC 服务端放到**能同时到达 rn 与 cc 的 LAN 机器**（本机 192.0.2.20:8790），
  三台主机登记为：`pcc-host`（local）、`rn`（ssh 6541）、`cc`（ssh 22）。

**验收证据**（在此拓扑下重新跑）：

```
POST /api/hosts/<cc>/scan            -> {"cores":9,"nodes":13,"installed_cores":5,"transport":"ssh"}
POST /api/hosts/<cc>/clients/refresh -> xray ok(2.8.17, 10 节点, active) / mihomo ok(v1.19.32, active)
                                        sing-box ok(1.14.2, 144) / hysteria2 ok(v2.12.3, inactive)
POST /api/actions system.ping @ cc   -> {"ok":true,"hostname":"client-host","os":"Armbian 24.5",
                                        "arch":"aarch64"}      # PCC 主机是 pcc-host/x86_64
```

`hostname=client-host` 是**目标机自己报的**，这就是「命令确实在 CC 上执行」的直接证据。

---

## P0-3　远程失败绝不回退本机（已加负向测试）

```
POST /api/hosts/<bogus>/scan   -> {"error":{"code":"scan_failed","message":"ExecError: ssh to
                                  root@192.0.2.77:22 failed (exit 255): kex_exchange_identification…"}}
POST /api/actions (同上主机)   -> {"error":{"code":"host_unreachable","message":"该 SSH 主机还没有最近的成功扫描…"}}
```

失败即失败：不会静默改用 PCC 本机执行。

---

## P0-4　交互式动作被错误地登记成「非交互」（节点创建不稳定的根因）

**现象**：点「创建节点」后既没有生成节点，也没有报错，只在日志里出现原项目的菜单文字。

**证据**：通过 `/api/actions` 派发 `xray node.create`（manifest 声明 `kind=script`）：

```
[stderr] 1) 查看所有配置
[stderr] 2) 新增配置
[stderr] 3) 删除配置
[stderr] 0) 返回主菜单
[stderr] 请选择:
[meta] 任务结束: succeeded (exit=0)
```

节点数：派发前 **11**，派发后 **11**（未变化 —— 假成功；对照 docs/11 的真实菜单创建结果是 10→11）。即：脚本在**没有 TTY**的情况下读不到输入，
打印菜单后正常退出，任务被标记为成功 —— 假成功。

**同类问题（manifest 现状扫描）**：

| 项目 | 动作 | 当前 kind | 问题 |
|---|---|---|---|
| xray | node.create / core.install.* / core.update_kernel / core.uninstall.server | script | 原入口是菜单驱动 |
| mihomo | node.batch_create、core.install.*、core.update_kernel | script | 同上 |
| sing-box | node.create、core.install.*、core.update_kernel | script | 同上 |
| hysteria2 | 6 个动作 | pty ✅ | 但路径错（P0-1） |

**修复方向**：交互式动作一律 pty-only（真 TTY）；确有非交互 argv 形式的（`X_BATCH=1` /
`SB_BATCH=1` / `all.sh --quick` / `preset_batch.sh --recommended`）另立「批量/非交互」动作，
两者在 UI 上分开呈现，绝不共用同一条执行路径。

---

## P0-5　PTY 与普通任务的边界没有强制

`server/pcc/pty/manager.py` 只允许登记过的 pty 动作，但 `server/pcc/runner.py` 从不检查
「这个动作是不是交互式」，因此 P0-4 的假成功可以发生。需要一条统一规则
（动作 kind + 脚本行为特征），并在两处执行器里同时强制。

## P0-6　网页终端布局重叠（代码层证据）

`web/src/pages/NodeConsole.tsx` 现状：整页 `lg:h-[calc(100vh-6.5rem)]` + 左右两栏，
左栏 `overflow-y-auto`，终端在右栏卡片内；`web/src/components/Terminal.tsx` 的高度只在首次挂载时
用 `fit()` 计算，容器尺寸变化（窗口缩放 / 全屏 / 侧栏展开）不会重算 → 终端高度过大或为 0，
把底部按钮挤出可视区或压住内容。缺少 `ResizeObserver`，页面与终端形成**嵌套滚动容器**。

## P0-7　服务端页面信息过载

`web/src/pages/CoreDetail.tsx` / `Dashboard.tsx` 主视图直接展示缓存路径、systemd 单元、
适配器 env（如 `SB_BATCH_PORT_START`、`SB_NO_RELOAD`）与原始命令；这些应在「高级诊断」折叠区内。

## P0-8　环境限制（如实记录）

- Playwright 被策略拦截：`net::ERR_BLOCKED_BY_ADMINISTRATOR` → 浏览器截图验收 **BLOCKED**，
  改用静态布局证明（结构 + 高度计算 + resize 逻辑走查）。
- CC → rn 的 SSH 在默认参数下会出现 `banner exchange` 超时（该链路 MTU/DSCP 问题），
  加 `-o IPQoS=0 -c aes128-gcm@openssh.com` 可稳定；反向隧道方案（cc 主动 `-R 2222` 到 rn）
  因此不稳定，本轮不采用，改用「PCC 放在能同时到达两侧的 LAN 主机」。
