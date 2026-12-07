# 26 · 安全加固（依据 `docs/25-security-intel.md` 的 5 条已存在缺陷）

| 项 | 值 |
|---|---|
| 分支 | `pcc/2.1-optimization` |
| 依据 | `docs/25-security-intel.md` §3.8 缺陷索引里的 D1/D2/D3/D6/D7 |
| 分支 | `pcc/sec-hardening`（基于 `9dcf5f5`；主线另一条安全线 `pcc/sec-audit` 并行） |
| 范围 | 只改代码 + 测试 + 文档；不改 `install.sh` / `proxyctl` / `web/dist` |
| 不在本轮 | 供应链 pin（D4）、`ProtectSystem=strict`（D5）、152 条路由默认 auth 收紧 |

**与并行安全线（`pcc/sec-audit`）的分工**（避免两边各写一套、最后互相拆台）：

| 项 | 谁做 | 本分支 |
|---|---|---|
| 按 IP 的登录失败限速（DB 版 `login_failures`） | 主线 `4376ca4` | **不做**（本分支不再自造令牌桶） |
| 36 个管理/凭据端点提为 `auth="admin"`（含 `/api/panels`） | `pcc/sec-audit` | 本分支也写了同一条装饰器（**语义完全相同，合并无冲突**），见 §1 |
| 未知用户名复用固定假哈希 | 本分支 | **做**（主线/审计线都没有） |

本文是**实现契约**，不是建议清单：每节的"现在保证什么"都有对应的测试文件，
测试名写在每节末尾。想改这些行为，就要同时改测试，否则会红。

---

## 1. F1 / D7 — `/api/panels` 不再把内核凭据回给任意已登录用户

**改前**：`GET /api/panels` 是 `auth="user"`，并且把 mihomo/sing-box 的
`external-controller secret`、xray 面板的 `PANEL_TOKEN` / `PANEL_PASSWORD`
原样放进 JSON 返回，**不写审计**。单管理员模型下危害有限，但它对应
mihomo CVE-2025-56499（低权用户拿 secret 读任意文件）那一类形态。

**改后**（`server/pcc/api_panels.py`）：

* 路由 `auth="admin"`：普通用户直接 403（由 `web.App` 的框架层拒绝）。
* 默认**脱敏**：`secret` / `token` / `password` 一律置空，只回
  `has_secret` / `has_token` / `has_password` 三个布尔位（前端据此显示"已配置/未配置"）。
* 显式 `?reveal=1` 才返回真值，且**每次 reveal 都写审计**
  （`panels.reveal`，target=host_id，detail 里只记内核名，不记凭据本身）。
* 响应里有 `"reveal": false|true` 字段，前端/调用方不用猜。

测试：`tests/test_panels_admin.py`
（`test_regular_user_gets_403_all_the_way_down`、
`test_admin_defaults_to_redacted_panels`、`test_reveal_returns_real_values_and_writes_audit`、
`test_reveal_is_admin_only`）。

---

## 2. F2 / D3 — WebSocket 的 Origin 校验上移到框架层

**改前**：`Origin` 只在 `api_pty.py` 的 PTY 路由里校验；`web.py::_try_ws` 与
`ws.py::handshake` 都只看 cookie。任何**新** WS 路由默认裸奔（CSWSH）。

**改后**：

* 实现只有一份：`server/pcc/ws.py::check_origin()`。
* `web.py::_Handler._try_ws()` 在"ws 路由命中之后、认证与 handler 之前"调用它，
  所以**所有** WS 路由统一受保护；跨站请求在 handler 消费一次性 ticket
  **之前**就被 403 拒绝（恶意 Origin 烧不掉合法 ticket）。
* `ws.py::handshake()` 里再查一次（`OriginDenied` → 403）：直接拿 handler
  握手的代码路径也躲不过去。
* 判定规则：`Host` / `X-Forwarded-Host` / `X-Real-Host`、`PCC_PUBLIC_BASE_URL`
  的主机、以及 `PCC_ALLOWED_ORIGINS`（逗号分隔，可写主机或完整 origin）三者
  构成"同源候选集合"；回环地址（127.0.0.1 / localhost / ::1）放行本机直连。
* **`Origin: null` 一律拒绝**（沙箱 iframe / file:// 的典型取值）。
* 没有 `Origin` 头的非浏览器客户端仍放行：有意的可用性取舍（本机 curl、
  自动化测试），与 25 号文档的 T4 一致。
* 比较的是**主机名**，不含端口：反代后面浏览器看到的是 443、上游是 8788，
  比端口会把合法同源判成跨站。

测试：`tests/test_ws_origin.py`（ws 层规则）、
`tests/test_ws_origin_framework.py`（框架层 403 且不消费 ticket）。

---

## 3. F3 / D1 — 未认证 DoS：HTTP 并发上限 + 固定假哈希

**改前**：`ThreadingHTTPServer` 无并发上限（Slowloris 一族），登录端点每个
请求都跑一次 scrypt，未知用户名路径还**每次现算一个新假哈希**（CPU 放大器）。

**改后**：

1. **并发上限**（`web.py::ConcurrencyLimiter`）：全局 `BoundedSemaphore`
   默认 64（`PCC_MAX_CONCURRENCY`）+ 每 IP 连接上限默认 16
   （`PCC_MAX_CONN_PER_IP`）。超限在 `_Server.process_request_thread` 里
   **立即** 503 + `Retry-After` 并关连接：不读请求、不做 TLS 握手、不过认证，
   这条路径上没有任何 scrypt。每 IP 计数用 **TCP 对端地址**（不采信
   `X-Forwarded-For`：限流不能被伪造头绕过）。
2. **未知用户名复用固定假哈希**：`AuthManager.__init__` 算一次
   `_dummy_hash`，之后每次未知用户登录都复用它 —— 抗用户枚举的时间侧信道
   保留，但每次请求不再多算一次 scrypt。
3. **登录"多久能试一次"仍由主线的 DB 版按 IP 失败锁定负责**
   （`login_failures` / `auth.login.ip_locked`）。本分支**不**再加内存令牌桶：
   两套限速器并存会出现"到底谁锁的、为什么 429、重启后为什么又不锁了"的
   解释困难，收益也只是把"每分钟次数"再压一档。

测试：`tests/test_login_dummy_hash.py`（调用计数证明假哈希复用）、
`tests/test_http_limits.py`（并发/每 IP 超限 503 + Retry-After）。

---

## 4. F4 / D2 — PTY 白名单不许"解释器透传"，并如实写清 root

### 4.1 设计意图（先说清楚）

PTY 的唯一用途是**跑内核自带的菜单脚本**，例如
`bash /var/lib/proxy-control-center/projects/hysteria2/hy2-panel-b.sh server`。
它**不是**给登录用户开的受限 shell，也**不是**能拦住内核脚本行为的沙箱：
如果内核菜单脚本自己 `exec bash`、`source <(curl …)`、或者调用上游安装器，
那是**内核脚本的能力**，不是白名单失效。白名单只保证一件事：
**不能从上层 API 直接塞一个 `rm -rf /` 进终端。**

### 4.2 现在的规则（`server/pcc/pty/session.py::check_program`）

| argv 形态 | 结果 |
|---|---|
| `["env", "rm", "-rf", "/"]` | **拒绝**（`WRAPPER_DENY` 无例外，即使调用方显式放行） |
| `["python3", "-c", "…"]` / `xargs` / `timeout` / `sudo` / `busybox` … | **拒绝** |
| `["rm", "-rf", "/"]`、`["systemctl", …]` | **拒绝**（不在白名单，也不是脚本） |
| `["bash", "-c", "任意命令"]` | **拒绝**（`-c`/`-s`/选项都不是脚本路径） |
| `["bash", "/白名单根/hy2/hy2-panel-b.sh"]` | **通过**（绝对路径 + 存在 + 在白名单目录内） |
| `["bash", "/tmp/别人的.sh"]` | **拒绝**（存在但不在白名单目录内） |
| `["/opt/.../install.sh", "server"]` | **通过**（直接执行 `*.sh`/`*.bash`，内核脚本就是这么起的） |
| `["ssh", "-tt", "root@h", "bash /x.sh"]` | **默认拒绝**；只有 manager 以 `PTY_TRANSPORT_ALLOW` 显式放行（远端 PTY 的传输包装，由 `transport.build_pty_launch()` 生成且必须带 `-tt`） |

白名单目录 = `PCC_PTY_SCRIPT_ROOTS`（默认 `/root/catmi`、
`/opt/proxy-control-center`、`/var/lib/proxy-control-center/projects`）
+ 自动追加 `PCC_LOCAL_SCRIPTS_BASE` 与 `PCC_ROOT`（否则运维用非默认目录
装内核时，合法菜单会被自己的白名单挡住）。路径按 `realpath` 的**路径分量**
比较，不做字符串前缀比较。

`program_allow=False` 是**测试/特权限定场景**的显式旁路，生产路径永远不传。

### 4.3 **PTY 以 root 运行**（事实 + 收窄手段）

`forkpty` 之后直接 `execvpe`，**没有 setuid/setgid、没有降权**：
子进程就是服务进程的身份，生产上 = **root**。

* 为什么必须这样：内核操作要写 `/etc`（`/etc/hysteria`、`/etc/profile.d`）、
  调 systemd、跑上游安装器 —— 降权会让产品的核心功能失效
  （另见 `docs/05-known-issues.md` §2.3「执行器需要 root」）。
* 代价必须说清：**PTY 层的任何一处越权 = root**。所以收窄点在别处：
  ① 只能启动 manifest 登记过的 `kind: pty` 动作（`manager.resolve_action`）；
  ② 高风险动作强制 `confirm=<action_id>` + 前置备份；
  ③ 上面 4.2 的两道白名单；
  ④ 一次性 ticket（120s，绑 sid + actor）+ 并发/时长上限；
  ⑤ 每次 `forkpty` 都写 `pty.spawn` 审计，审计行**显式包含
    `uid` / `euid` / `is_root`**（出事时审计是唯一能复盘的东西）。
* 未来如果要跑非内核脚本，方向是 `systemd-run --uid=` 或专用低权用户 +
  精确 sudoers，而不是把这里的白名单放宽。

测试：`tests/test_pty_whitelist.py`（含 `test_spawn_audit_records_root_identity`）。

---

## 5. F5 / D6 — 响应头 CRLF 校验

**改前**：`web.py::Response.send` 直接 `handler.send_header(k, v)`，头值由数据
拼装时（例如 `Content-Disposition`）可被注入 `\r\n` 造成响应拆分。

**改后**：`Response.send` 对所有自定义响应头过 `sanitize_header()`：

* **键**必须是合法 field-name token（RFC 9110），否则整条头**丢弃**；
* **值**里的 `\r` / `\n` 一律**剥离**（含裸 LF 与折叠续行），所以
  `"a\r\nSet-Cookie: evil=1"` 只会变成一个头，而不是两个。

`api_system.py` 里拼 `Content-Disposition` 的地方不需要各自修：它们都经过
`Response.send` 这一道。

测试：`tests/test_header_crlf.py`。

---

## 6. 已知未修（本轮明确不做）

| 项 | 原因 |
|---|---|
| 供应链 pin（`docs/25-security-intel.md` D4；`install.sh:4/875-881/1330`） | 文件被其它改动占用，**归下一批** |
| `ProtectSystem=strict` + 能力收敛（D5） | 需要逐项验证内核写路径，M 成本 |
| 152 条路由的默认 `auth` 收紧（改默认拒绝） | 逐条判定，M-L 成本 |
| 请求体严格解析（D8，chunked / CL+TE） | 本轮不做；反代在后时风险低 |
| 登录令牌桶（内存版） | 主线已有 DB 版按 IP 失败锁定（`4376ca4`），重复实现只增加解释成本 |
| PTY ticket 走 URL query（T3） | 一次性 + 120s，风险低；改子协议头属兼容性改动 |

---

## 7. 回滚

每一条都是**独立、可单独回滚**的：

```bash
git revert <commit>            # 整批（F1+F2+F3+F4+F5 的代码/测试/文档）
```

只回滚某一条时按文件来（全部集中在这些文件里）：

| 缺陷 | 文件 |
|---|---|
| F1 | `server/pcc/api_panels.py`、`tests/test_panels_admin.py` |
| F2 | `server/pcc/ws.py`、`server/pcc/web.py`（`_try_ws`）、`server/pcc/api_pty.py`、`tests/test_ws_origin*.py` |
| F3 | `server/pcc/web.py`（`ConcurrencyLimiter`/`_Server`）、`server/pcc/auth.py`（仅假哈希）、`server/pcc/config.py`（并发上限字段）、`tests/test_login_dummy_hash.py`、`tests/test_http_limits.py` |
| F4 | `server/pcc/pty/session.py`、`server/pcc/pty/manager.py`、`tests/test_pty*.py` |
| F5 | `server/pcc/web.py`（`sanitize_header`）、`tests/test_header_crlf.py` |

`config.py` 只新增字段（带默认值），回滚代码不删字段也不会失败；
`web/dist` **没有被改过**（本轮无前端改动）。
