# 验收测试记录（**历史记录**：Agent 架构时期）

> ⚠️ 本文记录的是「常驻 Agent 时期」的验证（136 单测 / 57 节点 / sing-box 144 / 端口 18090 等），
> 数字已过期。**当前有效验收以 `docs/11-round2-acceptance.md` 为准**，本文仅作历史参考。


所有结果都来自**真实主机**上的实际执行，不是模拟数据，也没有 mock。

- 服务端机：rn（Debian 13 / x86_64，RackNerd），四个内核 + 分享服务在跑
- 客户端机：cc（Armbian / aarch64，192.0.2.10），四个客户端在跑，**没有装任何 PCC 组件**
- 控制中心版本：`0.1.0 (atlas)`，单测 **136 个通过**
- 测试日期：2026-12-01

> 架构已从「每台机器装常驻 Agent」改为「本机执行器 + SSH 执行器 + 网页终端」。
> 本文记录的是**改完之后**重新跑过的结果；旧 Agent 时期的记录已作废。

---

## 1. 安装与纳管

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | 安装服务端（rn） | ✅ | `pcc-server.service` active；`[pcc] task runner started` |
| 2 | 被管机器零安装 | ✅ | cc 上无 `pcc-server`/`pcc-agent`/`/opt/proxy-control-center*`；仅靠 SSH 纳管 |
| 3 | SSH 纳管（cc） | ✅ | `transport=ssh`，`ssh -o BatchMode=yes … true` 返回 0；扫描成功 |
| 4 | SSH 纳管（rn 以远程身份） | ✅ | 从开发机以 `ssh_user=root/端口 22` 纳管，扫描/客户端/动作全部可用 |
| 5 | 常驻 Agent 清理 | ✅ | rn/cc 上 `pcc-agent` 已 stop+disable，单元与 `/opt/proxy-control-center-agent` 已删 |
| 6 | 在线判定 | ✅ | 不再看心跳：本机恒可达；SSH 主机以「最近 5 分钟成功扫描」为准（`util.host_reachable` 返回原因） |
| 7 | 一次性拉取客户端 | ✅ | `client/pcc-pull.py` 单文件；密钥 200 → 再次 410（拉一次即作废） |

## 2. 检测能力（真实环境）

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | 扫描 rn（本机执行器） | ✅ | 9 条内核记录 / 57 节点 / 7 证书 / 5 已安装 |
| 2 | 扫描 cc（SSH 执行器） | ✅ | 9 条内核记录 / 13 节点 / 5 已安装；零安装（远端 `python3 -` 跑只读探测） |
| 3 | 四个客户端适配器并发刷新 | ✅ | cc：`xray ok(10)`、`mihomo ok(0)`、`sing-box ok(144)`、`hysteria2 ok(1, LAN 不支持)` |
| 4 | 局域网分发识别 | ✅ | cc 4 个分发面按**端口+进程**识别：18090 / 19100（裸进程）/ 9293 / 8095（不属于任何内核） |
| 5 | 不泄露敏感值 | ✅ | 客户端 token 掩码、SSH key 显示 `roo****5519`、参数脱敏入库 |

## 3. 任务执行（取消 Agent 之后）

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | 本机执行真实动作 | ✅ | rn：`xray config.validate` → `Configuration OK.`，`exit=0`（无 Agent 在跑） |
| 2 | 远端 builtin（SSH 主机） | ✅ | cc：`service.status` / `config.validate` 在 cc 上执行并把原二进制的输出原样回传 |
| 3 | 远端源码同步 | ✅ | rn：`core.update_project` → 目标机 `git clone` 原仓库、补执行位、报告 commit |
| 4 | dry-run 只预览 | ✅ | rn：`node.create` + `dry_run` → 打印 `$ bash …/Trojan.sh add` 与 env，`exit=0`，节点数不变 |
| 5 | 参数白名单/未知动作 | ✅ | 未登记动作 404；未知参数 400；高危动作缺 `confirm` → 428 |
| 6 | 串行与超时 | ✅ | 高危动作按主机串行；超时 → `timeout` 终态并记 124 |

## 4. PTY / 网页终端

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | WS 升级 + 帧协议 | ✅ | 手写握手 101 → `{"t":"hello"}` → binary 输出 → input → `{"t":"exit"}` |
| 2 | 原始菜单渲染 | ✅ | 通过 PCC 打开 rn 的 xray `conf/node.sh`，界面里出现原面板的「节点管理」表格与菜单项 |
| 3 | SSH PTY | ✅ | 对 cc：交互读入、ANSI、`stty size` 30×100 传到远端、`^C` → 130 |
| 4 | **删除节点端到端** | ✅ | 选 «3) 删除节点» → 编号 → 确认，删除后重扫节点数 **11 → 10**，目标节点从列表消失 |
| 5 | 会话收尾 | ✅ | 关闭浏览器前补回车，避免 `ui_pause` 读不到输入而报 255 |
| 6 | 权限 | ✅ | 非 admin 403；未 `confirm` 的高危动作 428；ticket 120s 一次性 |

## 5. 配置拉取（一次性密钥）

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | 生成密钥 | ✅ | `POST /api/pull-keys` → 触发 `bundle.build`，就绪后可拉 |
| 2 | 拉取 | ✅ | `GET /api/pull/<key>` → 四内核产物（URI 列表 / proxies 片段 / client json / hy2 URI） |
| 3 | 一次性 | ✅ | 第二次请求 410 `already_used`；并发时只有一个请求能成功（原子 ready→used） |
| 4 | TLS 指纹 | ✅ | `pcc-pull --pin <sha256>`：指纹不符直接拒绝 |

## 6. 单测覆盖（1799 个）

`python3 -m unittest discover -s tests` → **OK**

本轮（菜单状态感知 + 角色记忆）新增/重写：

| 文件 | 项数 | 覆盖 |
|---|---|---|
| `tests/test_role_detect.py` | 33 | 角色检测四来源、来源冲突、`--role`/`PCC_CTL_ROLE` 覆盖、`--mode update` 缺省角色、检测不写元数据 |
| `tests/test_menu_state.py` | 32 | 已装/未装两种菜单全文、数字选择校验、状态行（版本/地址/运行态/内核数）、仅回环/局域网/公网三套访问文案、「更新不再问角色」 |
| `tests/test_install_menu.py` | 26 | 菜单编号 `[N]` 连续、0 退出、无 `[server/client]` 手打提示、测试机名不外泄、CLI 兼容保留 |

重点用例：manifest 契约、参数校验（含 `dry_run` 布尔真值回归）、执行器 argv/白名单/超时、
`host_reachable` 的 dict/`sqlite3.Row` 双形态、PTY 会话字节与退出码、客户端适配器失败隔离、
一次性密钥状态机、远端 payload 自解压与日志标记解析、源码缓存根目录的环境变量语义。

## 7. 未验证项（如实说明）

| 项 | 原因 |
|---|---|
| Hysteria2 全协议 | 测试机上 HY2 服务端未安装，只有 pty 菜单路径，未实机跑过 |
| 浏览器像素级验收 | 本机浏览器被策略拦截（`ERR_BLOCKED_BY_ADMINISTRATOR`），只验证到 WS 原始字节与页面 200 |
| TLS `wss` / Nginx Upgrade | 未在反代后面验证 WebSocket 升级 |
| 长时断线重连 | SSE 断线按游标补发有实现，但未做长时压力测试 |
