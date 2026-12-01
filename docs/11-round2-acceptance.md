# 第二轮验收记录（P0–P5）

日期：2026-12-01　基准：`ba6efcf` → 本轮提交（见 git log）
部署：PCC 服务端跑在 **LAN 主机 `pcc-host`（192.0.2.20:8790）**，它同时能到达两台被管机器。

| 角色 | 机器 | 连接方式 |
|---|---|---|
| PCC 服务端（本机执行器） | `pcc-host`（pcc-host，x86_64） | local |
| 内核服务端 | `rn`（203.0.113.10，x86_64，4 内核 + 分享服务） | ssh 6541 |
| 客户端机 | `cc`（192.0.2.10，Armbian aarch64，4 客户端） | ssh 22 |

> 为什么不是 rn 的公网面板：rn 无法访问 CC 的局域网地址（`ssh -p22 192.0.2.10` 超时，
> 反向隧道在该链路上不稳定），所以把 PCC 放在能同时到达两侧的 LAN 主机上。
> 详见 `docs/10-round2-p0.md` P0-2。

---

## 一、验收总表

| 验收项 | 结果 | 证据 |
|---|---|---|
| HY2 创建不再报脚本不存在 | **PASS** | `hysteria2/node.create` 在 rn 上打开原面板：`catmi.Hysteria 2 v2.1.6`、`服务端状态: ● 未运行`、选项 1-4/0（修复前是 `bash: /var/lib/.../hy2-panel-b.sh: No such file or directory`） |
| Xray 创建（原菜单） | **PASS** | 菜单 `Trojan 配置管理` → `2) 新增配置` → 走完端口/密码/REALITY/伪装域名/ML-KEM 全流程，**实际生成节点 `TROJAN-02`（端口 10119）**，扫描节点数 10 → 11 |
| Xray 删除（原菜单） | **PASS** | `node.delete` → `3) 删除节点` → 选 `5` → 输入 `yes`；执行 nginx 片段摘除、片段备份、分享吊销；重扫节点数 11 → 10，`TROJAN-02` 消失 |
| Mihomo 创建（原菜单） | **PARTIAL** | 菜单打开并进入 `新增 Trojan 配置`，提示 `请输入监听端口 (默认: 29357)`；未继续走完（避免在服务端内核机上再建一个生产节点） |
| Sing-box 创建（原菜单） | **PARTIAL** | 菜单 `Hysteria2 节点管理`（添加/列出/删除/返回）正常；未继续走完 |
| CC 连接（命令确实在 CC 执行） | **PASS** | 客户端 evidence：`target_host=client-host`（在目标机执行 `hostname`）、`transport=ssh`、`transport_target=root@192.0.2.10:22`；PCC 主机是 pcc-host/x86_64 |
| 四客户端读取 | **PASS**（QA 交叉核对：xray 10==`nodes/*.json` 10、sing-box 48==48） | xray 2.8.17/Xray 26.3.27/10 节点/active；mihomo v1.19.32/14 节点/active；sing-box 1.14.2/48 节点/active；hysteria2 v2.12.3/1 节点/inactive |
| 同时刷新（并发 + 失败隔离） | **PASS** | 一次刷新 4 个客户端全部 ok，总耗时 ~8–9s（单客户端 6–8s）；单客户端失败不影响其他（单测覆盖） |
| PTY（真实菜单输入输出） | **PASS** | 见上：xray 建/删全流程；WS 二进制输入、ANSI、窗口 137×32 生效、退出码回传 |
| 远程 TTY（SSH 交互） | **PASS** | rn/cc 上 `stty size` 从 30×100 变为 43×132（resize 到达远端）；`^C` 在有 trap 时 exit 9/130，无 trap 时 ssh 255（已如实记录语义） |
| 终端 UI 无遮挡 | **PASS** | 三区域布局（topbar/terminal/bottombar），四档分辨率 `document.scrollHeight == clientHeight`、底栏底边 = 视口底边；`layout-proof.txt` 全 PASS；截图为真实浏览器渲染 |
| 服务端页面不再暴露底层参数 | **PASS** | 主视图只留状态/版本/节点数/菜单入口/检查/服务操作/分享/最近错误；路径、单元、原始任务、能力矩阵全部收进「高级诊断」 |
| 安全：远程失败不回退本机 | **PASS（已修正高危机理）** | 伪地址主机 `192.0.2.77`：扫描 `scan_failed`（真实 ssh 错误），派发 `host_unreachable`。**QA 复核发现**：`transport` 为空 + 远程地址会落到 LocalExecutor（静默跑本机）——已修：`transport.effective_transport()` 对「远程地址但未配置 transport」直接拒绝，回环/无地址才按本机；`util.host_reachable` 同步改。回归测试 `NoSilentLocalFallbackTests` |
| 交互动作不会再被排队执行 | **PASS** | `POST /api/actions` 对 `hysteria2/node.create` 返回 `409 interactive_action_requires_pty`（runner 侧再拦一次） |

**未通过/未验证**：Mihomo、Sing-box 的"完整建节点"只到菜单层（PARTIAL）；HY2 全协议批量未执行
（测试机 HY2 服务端未运行）；浏览器 MCP 被策略拦截，截图改用本机 Playwright+Chromium 完成。

---

## 二、P0 证据（复现）

见 `docs/10-round2-p0.md`，摘要：

1. HY2 路径：manifest 写死 `{_scripts}/hy2-panel-b.sh`，缓存目录不存在，rn 上真实脚本是
   `/root/catmi/hy2/hy2-panel.sh`（且是 `curl|bash` 的 3 行 wrapper，真面板要来自缓存）。
2. CC 从未接入：rn 的库只有 `local` 一台主机；rn 无法访问 CC 局域网地址；CC 上还残留旧
   `pcc-server` + `pcc-agent`（已 stop/disable/删除单元）。
3. 假成功：`xray node.create` 走任务队列时打印菜单后 `exit=0`，节点数不变（11→11）。

---

## 三、P1 脚本解析（统一解析器）

`server/pcc/scripts.py`（新增 ~1050 行）：

- `resolve_script(project_id, exec_spec, params, ctx, probe, ...)` →
  `Resolved{path, argv, env, where, notes}`；顺序：安装目录 → 源码缓存 → 候选相对路径 →
  glob → 按需同步仓库后重试一次 → 类型化 `ScriptNotFound`（列出尝试过的路径 + 目标机 + 补救动作）。
- **存在性/可执行位/文件头检查全部在目标机执行**（`ExecutorProbe` 用 `python3 -c` + stdin JSON，
  单次 SSH 往返）；本机用 `LocalProbe`。本机与远端同一套抽象。
- **wrapper 识别**：文件头 16KB 里只有 `bash <(curl …)`/`curl … | bash` 而没有 `read`/`case`/`select`
  的判为 wrapper，排在真实候选之后；只有 wrapper 时仍解析但加 note（建议先 `core.update_project` 固定源码）。
- manifest 只声明候选：`path_candidates` + `search_globs` + 项目级 `script_roots`
  （`{_install_dir}` / `{_scripts}` / `{_scripts_base}`）。

实测（rn/cc，只读）：

| 动作 | 解析结果 |
|---|---|
| rn hysteria2/node.create | `where=cache` `/var/lib/.../projects/hysteria2/hy2-panel-b.sh`（150924B 真菜单）；仅有安装目录时 `where=install` 选中 wrapper 并给出提示 |
| rn xray/node.create.batch | `…/projects/xray/conf/Reality.sh`（`X_BATCH=1`，argv `[bash, path, add]`） |
| rn mihomo/node.create | `/root/catmi/mihomo/src/conf/VLESS.sh`（`where=install`） |
| rn sing-box/node.create.batch | `/root/catmi/sing-box/conf/vless.sh` |
| cc xray/core.install.client | `/opt/xray-browser-dialer/l.sh`（`where=install`，存在且可执行） |

---

## 四、P2 CC 客户端（真实读取）

修复前的读取路径全错，现已按机器实际布局纠正：

| 客户端 | 旧实现（错） | 现实现（读到的真实值） |
|---|---|---|
| xray | 订阅读 `generated/subscriptions.json` | 配置 `/opt/xray-browser-dialer/runtime/xray-client.json`，订阅 `runtime/subs.json`；10 节点 |
| mihomo | 节点数读 `conf/config.d`（空） | 节点来自 `conf/providers/*.yaml` = 14；`mihomo-client.service` active |
| sing-box | 节点数按 `nodes/*` 文件数（144） | `nodes/*.json` = 48；`subs` 键名修正；inbounds 2080/19090 |
| hysteria2 | 版本/单元猜测 | `/root/catmi/hy2_client/current.yaml`，1 节点，`hysteria-client.service` inactive（如实） |

- 监听端口只认 **单元 MainPID 的进程树**（`ss -lntup` 按 pid 匹配），不再按进程名猜。
- 每个客户端带 `evidence`：目标机 `hostname`、transport、config_path 实读、命令列表、耗时、
  `tried_paths`；读不到就是空 + `field_errors`，不补默认值。
- 新增接口：`POST …/clients/{id}/refresh`（单客户端）、`GET …/clients/{id}/config`
  （只读预览，默认脱敏；`reveal=1` 仅管理员且审计）。
- 脱敏实测（QA 复核数字）：4 份真实配置里 **83** 个敏感值（xray 4 / mihomo 16 / sing-box 61 / hysteria2 2）→ 0 泄漏；列表接口无 uuid/token 明文。
- 局域网分发：cc 识别到 3 个真实分发面 `xray:18190`（注意不是面板常说的 18090）、
  `mihomo:19100`（裸进程）、`sing-box:9293`；HY2 如实 `supported=false`。

### CC 上发现的真实缺陷（报告，不代修）

1. `xbd-share.service` 的 cwd 已被删除（`/opt/xray-browser-dialer (deleted)`），
   `runtime/share` 与 `share.env` 丢失 → 18190 仍监听但所有 `/share/<token>` 会 404，重启不能自愈。
2. 同时存在两个 mihomo 单元（`mihomo.service` 服务端 / `mihomo-client.service` 客户端），
   按路径或进程名猜测必然混。
3. sing-box / hysteria2 客户端没有 `VERSION` 文件（如实返回空，不编造）。

---

## 五、P3 统一 PTY（两套执行方式的边界）

- 交互式动作（28 个 pty）与批处理动作（`.batch`，script/builtin）在 manifest 层就分开：
  - xray 30→35（pty 1→7）、mihomo 30→32（pty 4→8）、sing-box 30→33（pty 2→7）、hysteria2 28（pty 6）。
  - 每个 pty 动作 `path_candidates` 齐全；`protocol` 之类的**选择**参数只决定打开哪个菜单脚本，其余留空。
- **双端强制**：`POST /api/actions` 对 pty 动作直接 `409 interactive_action_requires_pty`；
  runner 执行前再拦一次（防止绕过 API 直接写 tasks 表）。
- PTY 层加固（Agent C）：SIGWINCH 重置、resize 合并（200 次 resize ≤8 次 ioctl）、
  EIO/挤占处理、退出码+信号+`reason`、fd 幂等关闭且无僵尸、程序白名单、并发上限竞态修复、
  ticket 一次性（签发时刻 TTL、任何尝试都作废）、`reconnect_hint`、WS 帧协议负例全套。
- 前端：WS 原始字节用 **binary 帧**（`{"t":"input"}` 亦可）；裸文本帧会被丢弃（
  `scripts/pty_drive.py` 已按此修正，早期驱动脚本正是因此"看起来输入无效"）。

---

## 六、P4 UI 重构

- 旧：`NodeConsole` 整页 `calc(100vh-6.5rem)` + 左栏独立滚动 + 终端 `min-h-[60vh]`；
  1366×768 时文档高 **1067px**、800×900 时 **2024px**，底部操作跑到视口外。
- 新：`Layout` 改成 `h-screen overflow-hidden`，终端页只有一个滚动容器；
  `NodeConsole` 三区域（`terminal-topbar` / `terminal-area` / `terminal-bottombar`），
  终端 `min-h-0 flex-1 overflow-hidden`，`ResizeObserver` + `fit()` 在容器变化时重算
  （94×32 → 137×32 已实测），断线横幅 + 重新连接，无 absolute/fixed 浮层。
- 创建流：`Create` 只做 主机 → 项目 → 角色 → 进终端；参数表单只出现在 `.batch`/非交互动作。
- 服务端页：主视图只留日常项，技术细节收进「高级诊断」。
- 证据：`/root/deepseek/pcc/shots/` 下 before/after 各四档分辨率 + `layout-proof.txt`。
  **注意证据链边界（QA 复核指出）**：`layout-proof.txt` 第 1、2 节是真跑（ResizeObserver/fit、
  testid/min-h-0/无浮层断言），**第 3 节的"56+topbar+terminal+47=视口"是脚本常量相加、不是实测**；
  实测依据是截图渲染出的 `document.scrollHeight == clientHeight` 与 `barBottom == 视口高`。
  终端会话截图里跑的是本地测试菜单脚本，仅用于验证**布局**；真实菜单证据见第一节。

---

## 七、P5 回归

- 单测：`python3 -m unittest discover -s tests` → **294 OK**（本轮新增 `test_scripts.py` 36、
  `test_pty_abandon.py` 2、
  `test_pty_arch.py` 55、`test_clients_cc.py` 71；QA 后补 3 个回归测试）。
- 验收脚本：`scripts/acceptance_round2.py --pty` → 除 rn 客户端（本就未安装，PARTIAL）外全 PASS；
  结果落盘 `/root/deepseek/pcc/shots/acceptance.json`。
- 可复现的 PTY 驱动：`scripts/pty_drive.py`（登录 → 建会话 → WS → 按序发键 → 打印原始输出）。

---

## 八、独立 QA（Agent E）复核与整改

QA 报告：`/root/deepseek/pcc/qa-report.md`（只读复核，未改仓库）。结论：10 项里 8 PASS / 2 PARTIAL，
裁决「`acceptance.json` 13 行基本如实，但 `docs/11` 总表不能原样对外」。已整改：

| QA 发现 | 处理 |
|---|---|
| **D-1 PTY 泄漏（高）**：会话建了但 WS 从未连上不会被回收，真机上 hy2 面板锁被占 9 分钟 | 已修：`consume_ticket` 记录 `ticket_consumed`；`sweep()` 对「票据过期且从未连过 WS」的会话判 `abandoned` 回收；回归 `tests/test_pty_abandon.py`（2 例，真 forkpty） |
| **D-2 静默跑本机（高）**：`transport` 默认 `'local'`，远程地址的主机会用 LocalExecutor | 已修两处：①`POST /api/hosts` 远程地址默认 `ssh`（回环才 local）；②`effective_transport()` 对 `kind=remote + transport=local + 非回环` 直接拒绝；`host_reachable` 同步；实测新建远程主机得到 `root@192.0.2.10:22`，脏数据扫描返回明确 ExecError；回归 `NoSilentLocalFallbackTests`/`HostCreateTransportTests` |
| **D-6 泵崩溃**：TEXT 帧是合法 JSON 标量（`"0"`）时 `data.get` 抛 AttributeError，客户端收不到 exit 帧 | 已修：`if not isinstance(data, dict): continue` + 回归测试 |
| 文档数字：脱敏 63→**83**；`layout-proof` 第 3 节是常量自加；docs/10 与 docs/11 的 11→10/10→11 顺序矛盾；docs/04 过期 | 已改 docs/11（数字、证据链边界）；docs/04 标注为历史记录、以 docs/11 为准；节点变化统一表述为「创建 10→11，删除 11→10」 |
| 会话创建注入耗时 12–16s（文档未提） | 已记录：SSH 目标上脚本解析 + 菜单启动合计 12–16s，属正常（一次 ssh 往返 + 原脚本自检） |
