# 架构纠偏验收报告

对需求第九部分「强制验收条件」逐条对照。每条只写**实测到的**结果，并给出证据来源。

- 服务端机：`rn`（Debian 13 / x86_64，生产代理环境）
- 客户端机：`cc`（Armbian / aarch64，内网客户端）
- 控制中心版本 `0.1.0 (atlas)`
- 验收期间 `cc` 上未安装任何 PCC 组件；`rn` 上 `pcc-agent` 已 **stop + disable**

---

## 一、取消独立常驻 Agent

| 项 | 状态 | 证据 |
|---|---|---|
| 被管机器不需要安装 PCC Agent | ✅ 已验证 | `cc` 上零安装，通过 SSH 一次性执行读取全部客户端信息 |
| 本机执行器 | ✅ 已验证 | `server/pcc/exec/local.py`；20 个单测含 argv/超时/env/stdin |
| SSH 执行器（Key 认证） | ✅ 已验证 | 对 `rn`/`cc` 实机执行 `systemctl`/文件枚举/多命令；`BatchMode=yes` 绝不弹密码 |
| 主机白名单 | ✅ 已验证 | 未登记主机直接 `host not in allowlist` |
| 命令白名单 | ✅ 已验证 | 远端只能跑 `DEFAULT_PROGRAM_ALLOW` 内程序；`curl` 被拒 |
| 审计 | ✅ 已验证 | `audit` 表记录 scan / clients.refresh / pty.* / task.* |
| install.sh 不再提供常驻 Agent | ✅ 已验证 | `--mode agent` 明确报错并指引；新增 `--mode ssh-host` |
| 无 Agent 下功能完整 | ✅ 已验证 | 停 Agent 后：`scan → cores 9 / nodes 57 / certs 7`；dashboard 内核=4 实例=4 节点=57；页面全 200 |

### 过程中发现并修复的真问题

1. **`online` 语义错误**：原先按 Agent 心跳判断，Agent 一停 90s 后远程主机全被误判离线 → 改为「执行器可达」（local 恒真 / ssh 看最近扫描时间）。
2. **服务端起不来探测**：probes 仍从 `agent/` import，而 installer 只装 `server/` → `readers.py` 归属服务端。
3. **无 Agent 时 `cores`/`nodes` 无人写入** → 新增 `server/pcc/inventory.py`：本机直跑 / SSH 用 `python3 -` 一次性喂只读探测模块（**零常驻**）。
4. **ssh 丢失 argv 边界**：sshd 把远端命令按空格重组成一条 → 改为 `shlex.join` 整体转义（实测 `xray conf` 计数 118→12 修正）。

---

## 二、客户端管理

| 项 | 状态 | 证据 |
|---|---|---|
| 读取 Xray 客户端 | ✅ 已验证 | `cc`：`/opt/xray-browser-dialer`，项目 2.8.17，引擎 Xray 26.3.27，10 节点，入站 10808/18085/10890 |
| 读取 Mihomo 客户端 | ✅ 已验证 | `v1.19.32`，`mihomo-client.service` active，Clash API 9090 |
| 读取 Sing-box 客户端 | ✅ 已验证 | `1.14.2`，`sb-client.service` active，入站 2080/19090 |
| 读取 Hysteria2 客户端 | ✅ 已验证 | `v2.12.3`，`hysteria-client.service` inactive（如实反映） |
| 单独刷新 | ✅ 已验证 | `POST /api/hosts/{id}/clients/refresh {clients:["xray"]}` |
| 一键刷新全部 | ✅ 已验证 | `refresh_all()` 并发；单测断言「四路各 0.4s，总耗时 < 1.2s」 |
| 一个失败不影响其他三个 | ✅ 已验证 | 单测：mihomo 抛异常 → failed，其余三个仍 ok |
| 显示真实版本/节点数/运行状态 | ✅ 已验证 | 均为原项目产物解析，无 mock |
| 不泄露密码/私钥/完整 Token | ✅ 已验证 | `token_masked`、`mask_secret`、`redact()`；SSH key 显示 `roo****5519` |
| 客户端与服务端角色不混 | ✅ 已验证 | 落库**显式** `role='client'`（单测守着）；`cc` 全为 client、`rn` 全为 server |

---

## 三、局域网分发（与公共分享服务完全分离）

| 项 | 状态 | 证据 |
|---|---|---|
| Xray LAN 分发识别 | ✅ 已验证 | `xbd-share.service` active，端口 18090，URL `http://192.0.2.10:18090/` |
| Mihomo LAN 分发识别 | ✅ 已验证 | `lan_server.py` **裸进程**（无 systemd，pid 188768、ppid=1），`0.0.0.0:19100`；已如实标注「主机重启需重新拉起」 |
| Sing-box LAN 分发识别 | ✅ 已验证 | `sb-client-sub.service` active，9293，`/sub/<token>` 与 `/sub/<token>/tun` |
| Sing-box 两个入口（代理口 + TUN） | ✅ 已验证（2026-12 只读） | `/api/kernels/lan` 的 sing-box 条目同时有 `lan_urls`（`http://192.0.2.178:2080`/`socks5://…:2080`）与 `tun.present=true`（`TUN 模式（透明代理，作用于本机路由）`；分发 TUN 变体 `tun-in`、`auto_route=true`、`mtu=9000`、`copyable=false`） |
| inbound 三分类 | ✅ 已验证 | `lan.classify_inbound()`：mixed/socks/http→proxy（有 URL）、tun→虚拟网卡（无 URL）、redirect/tproxy/dns→control（只说明）；`tests/test_lan_tun.py`（20） |
| 四核卡片同一套模板 | ✅ 已验证 | `CORE_CARD_FIELDS` 单一来源；HY2 只多「单协议 / 无客户端订阅」语义徽标（由 `KERNEL_TRAITS`+`coreBadges()` 算）；版本列统一 `2.12.3`（不再一半带 v）；`tests/test_core_card_uniform.py`（14） |
| HY2 按实际能力报告 | ✅ 已验证 | 审计确认**没有**分发 → 返回 `supported=false` 并注明「原项目不提供」，不虚构 |
| 真实服务状态/端口 | ✅ 已验证 | 全部来自 `systemctl is-active` + `ss -lntp` |
| 复制局域网地址 | ✅ 已实现（前端 `LanDistribution.tsx`，clipboard + toast） |
| 调用原项目刷新逻辑 | ✅ 已验证（审计：三者内容按请求实时生成，无需刷新动作） |
| 打开原项目日志 | ✅ 已实现（`log_hint`） |
| 与公共分享服务分离 | ✅ 已验证 | 4 个分发面按**端口 + 进程归属**识别；`Sharing` 与 `LanDistribution` 互不引用；单测覆盖 9293/8095 不属于 mihomo |

---

## 四、节点创建 / 删除 / 全协议（PTY + WebSocket + xterm.js）

| 项 | 状态 | 证据 |
|---|---|---|
| 真 PTY（forkpty） | ✅ 已验证 | `^C` → SIGINT 130、ANSI 保留、resize 生效、退出码透传 |
| WebSocket 双向 | ✅ 已验证 | 101 升级 → hello 帧 → binary 输出 → input → exit |
| 浏览器终端组件 | ✅ 已实现（xterm.js 6.0，懒加载 344KB 独立分块） |
| 数字选择/回车/方向键/Ctrl-C/ANSI | ✅ 已验证 | 详见 `reports/03-pty-design.md` 实测字节 |
| 网页里操作原项目菜单 | ✅ 已验证 | `hy2-panel-b.sh` 彩色菜单、进子菜单、干净退出 |
| SSH 远程 PTY | ✅ 已验证 | 对 `cc`：交互读入、退出码 9、ANSI、**窗口大小 30×100 传到远端**、Ctrl-C → 130 |
| 原始退出码 | ✅ 已验证 | `{t:"exit",code,signal}` 双字段 |
| 创建完毕后刷新节点列表 | ✅ 已实现（`/api/hosts/{id}/scan`） |
| 只允许登记动作 | ✅ 已验证 | 非 pty / 未知动作 → 403；危急动作必须 `confirm=action_id` → 428 |
| 四个内核删除改交互终端 | ✅ 已实现（13 个 pty 动作登记） |
| 全协议调用原入口 | 🟡 **部分**：Xray 推荐档 12 spec 实测 12/12 成功、Mihomo 27 片段校验通过、Sing-box 空沙箱生成 11 节点并通过 check；**HY2 未验证** |

---

## 五、UI

| 项 | 状态 | 证据 |
|---|---|---|
| 客户端与服务端区别清晰 | ✅ 已实现 | 独立导航：内核 / 客户端 / 局域网分发 |
| 服务端日常页面易理解 | ✅ 已验证 | `CoreDetail` 主区域（1–344 行）grep 技术字段 **0 命中** |
| 技术信息不挤占主页面 | ✅ 已验证 | 路径/单元/能力矩阵/版本长串全部进「高级诊断」折叠面板 |
| 保留高级诊断 | ✅ 已实现 | 折叠面板含安装目录、配置路径、单元名、能力矩阵、审计备注、仓库地址 |
| 无模拟数据 | ✅ 已验证 | 全部字段来自 Adapter / 探测 / 数据库 |

---

## 六、明确未完成 / 未验证

| 项 | 状态 | 说明 |
|---|---|---|
| 无 Agent 的任务队列执行 | ✅ 已验证 | `server/pcc/runner.py` 后台线程消费队列：rn 上 `config.validate` → `Configuration OK.`，`exit=0`；pty 动作被明确拒绝并提示用网页终端 |
| 远端 builtin（SSH 主机） | ✅ 已验证 | 把 readers/proc/spec/builtins 打成自解压 payload 经 ssh stdin 投递到目标机 `python3 -`：`cc` 上 `service.status` / `config.validate` 均真实执行；`rn` 上 `core.update_project` 克隆原仓库到目标机缓存 |
| dry-run 只预览不执行 | ✅ 已验证 | rn 上 `node.create` + `dry_run` → 日志打印 argv/env，`exit=0`，节点数不变 |
| Agent 专有代码删除 | ✅ 已完成 | 删 `agent/` 整包、`api_agent.py`、签名接口、enroll/rotate 接口、`agents`/`enroll_tokens` 表（升级自动 DROP）；见 `git log 1c45eee` |
| 本机 `pcc-agent` 停用 | ✅ 已验证 | rn 上 `pcc-agent` 已 stop+disable 并删除单元与目录；全部功能不依赖它 |
| `cc` 的纳管方式 | ✅ 已验证 | `cc` 上零安装；在控制中心以 `transport=ssh` 纳管，扫描/客户端刷新/真实动作全部通过 |
| 删除节点端到端 | ✅ 已验证 | 网页终端 → SSH PTY 驱动 xray 原面板 `conf/node.sh`：原始节点列表渲染 → 选 «3) 删除节点» → 选编号 → 确认；删除后重新扫描，节点数 **11 → 10**，被删节点 `vless-xhttp-tls-31148-cdn-reality` 从列表消失（原脚本负责吊销分享、清 nginx 片段、失败回滚） |
| Hysteria2 全协议 | ⚠ 未验证 | 只有 pty 菜单路径；测试机上 HY2 服务端未安装，未实机跑过 |
| 浏览器像素级验收 | ⚠ 未验证 | 本机浏览器被策略拦截（`ERR_BLOCKED_BY_ADMINISTRATOR`），只验证了 WS 原始字节与 SSR 渲染 |
| TLS `wss` / Nginx Upgrade | ⚠ 未验证 | 生产若走反代 443 需确认 Upgrade 透传 |

---

## 七、结论

需求的核心架构目标（**不装常驻 Agent、复用原项目脚本、客户端独立管理、局域网分发分离、PTY 网页终端**）已达成并在两台真机上验证。

常驻 Agent 已从代码、数据库、接口与界面上整体移除；被管机器的执行途径只剩三条：
本机 argv 执行器、SSH 执行器（含远端 builtin 投递）、网页终端 PTY。
剩余只有 HY2 全协议与浏览器像素级/TLS 反代这两类**环境受限**的验证项。
