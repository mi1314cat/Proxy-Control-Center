# 24 · PCC 安全审计（对抗性审计 + 本轮修复）

> **审计对象**：`pcc/proxy-control-center`，分支 `pcc/2.1-optimization`，审计基线提交 `573a2b2`。
> **审计时间**：2026-12-07 ~ 2026-12-08。
> **审计方式**：源码逐行走查 + **进程内真实 HTTP 层复现**（真实 `Router`/`App`/`AuthManager`/SQLite/PTY，
> 不监听端口、不起服务）+ 只读验证。测试脚本与原始输出在 `/tmp/sec-audit/`（`harness.py`、`probe_*.py`、`*.log`）。
> **环境限制**：这台机器上没有已部署的 RN/CC 实例（无 `/opt/proxy-control-center`、无 systemd 单元、
> 无 `/etc/proxy-control-center`），因此「RN/CC 只读验证」无法执行；相关结论全部来自源码 + 进程内复现。
> **TLS/Nginx**：不在范围内（用户已知会自行配置）。**PTY 之外本报告不启动任何服务。**

---

## 1. 执行摘要（≤15 行）

1. **整体风险：中—高（产品定位决定）**。Web 层本身的认证/CSRF/路径穿越/命令构造做得比同类项目扎实；
   真正的风险是**"Web 管理员 = 服务器 root 授权"**这一设计：面板没有普通用户，任何能登录的人都能让 PCC 以 root
   运行内核菜单脚本（详见 §4）。
2. **"有没有路径能跳过登录拿到信息"：没有找到可绕过的认证。** 126 条路由逐条实测：未登录只有 9 条匿名端点
   （探活/引导/登录/首次建号/一次性拉取/订阅 token/登录页品牌），其中唯一的匿名写入口是**首次部署的 `/api/setup`**。
   但有两个**真实的账号级漏洞**：首次部署 `setup` 可被并发绕过（4~5 个 admin 同时建成）、登录限速可被反向利用
   把管理员锁死——两者本轮都已修。
3. **终端：不是任意 shell，但运行身份是 root。** 终端只能启动 manifest 登记的菜单动作（程序白名单 + 非交互动作
   拒绝），WS 握手强制会话、一次性 ticket + Origin 校验（未登录 401、跨用户 403、重放/过期 403，全部实测）。
   但 `install.sh` 的 systemd 单元**没有 `User=`** → PTY 子进程 `uid=0`（实测）。**"面板密码 ≈ root 密码"这个说法
   在效果上成立**，缓解措施见 §4。
4. **本轮已修 6 组 / 9 个问题**：① 首次部署并发 → 账号接管（高）② 登录限速反向锁管理员（高）
   ③ 匿名 bootstrap 指纹泄露（中）④ 非管理员越权（中/高，latent）⑤ client 实例开 server 终端（高，实测）
   ⑥ client 实例下发 server `systemctl`（中，实测）⑦ 登出不杀终端（中）⑧ 未完成动作 IDOR（低）⑨ SSH 字段注入面（低）。
5. **必须由用户决定的事项**（不能安全地自动改）：systemd 是否降权运行、是否引入"只读操作员"角色、
   首次部署的 setup 是否只允许 loopback、终端空闲/最长时长与并发上限、危险动作（删主机/吊销订阅）是否加确认令牌。
6. 复现：`python3 -m unittest discover -s tests` → **1814 tests OK**（新增 15 条安全回归）；
   `npx tsc --noEmit` 通过；`npm run build` 通过。

---

## 2. 威胁模型

| 攻击者 | 能访问什么 | 能做什么（审计结论） | 主要防线 |
|---|---|---|---|
| **未登录（公网/局域网扫描器）** | 9 条匿名端点（§3.1 A-01） | 探活、看版本号/角色、首次部署窗口内**建 admin**（若安装器还没建号）、用 token 拉一次性配置包/订阅 | 除 setup 外全部 401；setup 已原子化；token 为 32 字节随机 |
| **登录用户（任何 role）** | 全部 `auth="user"` 路由 | 读机器状态/内核对账/日志；**本轮修复前**还能签发订阅、写主机、读面板密码、看明文分享 token、导出审计日志、派发 builtin 破坏性动作 | 写端点已统一 `auth="admin"` + 能力表 + CSRF |
| **管理员（role=admin）** | 全部路由 + PTY | **等价于 root**：开终端跑内核菜单脚本（uid=0）、启停服务、安装/卸载内核、改整机代理环境、读任意项目配置（脱敏可控） | 会话 + CSRF + 二次确认 + 审计；无法在不改产品定位的前提下降到"普通用户" |
| **本机其他用户（非 root）** | PCC 数据目录/数据库（0644? 见 §7）/套接字 | 若数据目录可读：可读 SQLite（会话 hash、主机、节点、审计，不含密码明文）、改写 DB 可伪造会话（对端校验的是 DB 行）→ **实际等价 root**（若进程以 root 跑且目录可由非 root 写） | 建议 `chmod 700` 数据目录、`chmod 600` DB（§7-P1） |

> 结论：**权限只有"能登录"和"不能登录"两档**。users 表有 `role` 字段、代码里也做了 `require_admin`，
> 但**没有创建普通用户的入口**（`create_user` 只有安装器/首次建号/测试调用）。所以"普通用户越权"目前是
> **latent（潜伏）问题**：一旦将来加了"只读用户"，若不加本轮闸门就是直接的提权链。本轮按"将来会有普通用户"
> 的标准把写操作全部收紧。

---

## 3. 发现总表

> 严重度：**严重 / 高 / 中 / 低 / 信息**。位置行号以审计基线 `573a2b2` 为准；"状态"列的 commit 见 §6。
> 证据列里的 `实测` 均可复现（`/tmp/sec-audit/*.log`）。

### 3.1 认证与会话（A）

| 编号 | 严重度 | 位置 | 结论 | 证据（实测/代码） | 修法 | 状态 |
|---|---|---|---|---|---|---|
| A-01 | 信息 | `api_auth.py:18,24,39,53`、`api_prefs.py:18,24`、`api_pull.py:124`、`api_sub.py:59,73`、`main.py:91` | 126 条路由里 9 条匿名可达（另有 `main.build_app` 注册的 `/api/diag/ping`，只回 pong），**逐条判断后都属于设计所需**：探活/引导/登录/首次建号/一次性拉取/订阅 token/登录页品牌/`diag/ping`。无"匿名读内核/节点/配置"的接口 | 逐路由匿名探测（`probe_routes_server.log`），除这 9 条外全部 401；`/api/setup` 在有 admin 后 403 `already_setup` | 保留；把 `/api/bootstrap` 的字段收紧（A-02） | 已修（A-02） |
| A-02 | 中 | `api_auth.py:24-37` | 匿名 `/api/bootstrap` 返回 **role、capabilities、projects（内核清单）、manifest_errors** —— 等于给未认证扫描器一份"这台机器是服务端还是客户端、跑哪几个内核"的指纹 | 实测匿名 GET 返回上述字段 | 只保留 `needs_setup/version/codename/server_time/base_path`；登录后由 `/api/me` 提供 | **已修** |
| A-03 | **高** | `api_auth.py:39-51`、`auth.py:30` | `/api/setup` 是"先 `user_count()` 再 `create_user()`"两步。并发（或首装脚本与浏览器同时）可建出**多个永久 admin**：首次部署窗口 = 账号接管 | 实测 4 个并发 setup **全部 200**，建出 4 个 admin；修复后 5 线程只有 1 个 200，其余 403 | `AuthManager.create_first_admin()`：`BEGIN IMMEDIATE` 事务内"查空 + 插入"；`/api/setup` 改用它 | **已修**（82e974b） |
| A-04 | 中 | `api_auth.py:39` | 首次部署窗口内，**任何能连到端口的人**都能抢先建 admin（安装器 `install.sh` 在建号前有一段服务已启动的窗口；用 `PCC_NONINTERACTIVE=1` 启动且未建号时窗口更长） | 代码路径：setup 无来源限制；实测匿名 200 | 产品决策：限定 loopback、或要求首次建号时必须提供 `initial-admin` 里的 token（见 §7-P2） | 未修（待决策） |
| A-05 | 信息 | `auth.py:126-135`、`security.py:20-23` | 会话 token = 32 字节 `secrets.token_urlsafe`（43 字符），DB 只存 `sha256(token)`；密码 scrypt(N=2^14,r=8,p=1)+16B 随机盐 | 实测 `sha256(cookie) == sessions.id`、明文不在库里 | — | 良好 |
| A-06 | 中 | `api_auth.py:140-145`、`config.py:86` | Cookie：`HttpOnly; SameSite=Lax; Path=/`（挂载时 Path 跟随），**`Secure` 默认关闭**（`PCC_COOKIE_SECURE=0`）。若用户直接以 HTTP 暴露（尤其 `PCC_BIND=0.0.0.0`），会话可被嗅探 | 实测 `Set-Cookie: pcc_session=…; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200`，无 Secure | 文档/安装器提示；用户负责 TLS 后设 `PCC_COOKIE_SECURE=1`；可考虑"非 loopback 监听 + 无 TLS 时拒绝启动"（破坏兼容，待决策） | 未修（文档） |
| A-07 | 低 | `auth.py:143-160`、`auth.py:126` | 会话**不绑定 IP/UA**（只记录），同一 cookie 换个 IP/UA 仍然有效；**无并发会话上限**（同一账号可同时存在任意多条） | 实测：不同 IP+UA 复用 cookie → 200；6 次登录 → 7 条会话全部有效 | 设计取舍（移动端切换网络会掉线）；若要收紧：绑定 UA 指纹或限制并发数（§7-P3） | 未修（待决策） |
| A-08 | 信息 | `security.py:78-91` | 密码策略：≥10 字符、≥2 类字符、常见弱口令黑名单；`create_user`/`set_password` 都强制 | 实测 `short`/`alllowercase`/`12345678`/`password` 全部 400 | — | 良好 |
| A-09 | 信息 | `web.py:546-558,615-617`、`api_auth.py:96-115` | `must_change_password` 是真强制：除白名单（`/api/me`、改密、登出、登录、health、bootstrap、setup）外**所有 API 403**；改密必须提供当前密码；改密后旧密码立即失效、全部会话（含当前）被删 | 实测：`/api/me` 200，`/api/hosts` 403 `must_change_password`，错误当前密码 401，改密后旧密码 401 | — | 良好 |
| A-10 | 中 | `auth.py:137-140`、`api_auth.py:66-71` | **登出只删会话行，不结束 PTY**。终端进程不依赖 Cookie：登出后 root 终端继续运行（最长 8 小时），直到进程自己退出或被 sweep | 实测：登出 200 后仍有 4 个 PTY 会话 `running=True`，`/proc/<pid>` uid=0 | 新增 `PtyManager.close_all_for()`；登出/`kick-all`/改密三条路径连带关闭并写 `pty.revoked` 审计 | **已修**（82e974b） |
| A-11 | 信息 | `auth.py:137-140` | 登出**真吊销**服务端会话（按 `sha256(cookie)` 删除行），不是只清 Cookie；且只吊销当前会话，其它设备不受影响 | 实测：登出后原 cookie 401，另一条会话仍 200 | — | 良好 |
| A-12 | 信息 | `auth.py:143-160`、`config.py:82-83` | 会话 12h 绝对过期 + 2h 空闲过期（`last_seen` 最多每分钟刷一次），过期/被禁用自动删行 | 实测：改 `expires_at`/`last_seen` 后均 401 | — | 良好 |
| A-13 | 低 | `api_auth.py:100`、`auth.py:105` | 未知用户路径为了"常数时间"先用 `hash_password("dummy")` 再 `verify_password` → 实际做了**两次 scrypt**，而存在用户只做一次，反而造成可测量的用户枚举差异（~30ms vs ~60ms），也让匿名登录更耗 CPU | 代码走查 + 计时粗测 | 预先算好一个固定 dummy hash 常量，只做一次 verify；限速已缓解枚举价值 | 未修（低） |

### 3.2 越权（B）

| 编号 | 严重度 | 位置 | 结论 | 证据（实测/代码） | 修法 | 状态 |
|---|---|---|---|---|---|---|
| B-01 | **高**（latent） | `api_sub_admin.py:25,142,181`、`api_pull.py:34,103`、`api_share_live.py:17,50,65`、`api_panels.py:259`、`api_system.py:318,343,490`、`api_tasks.py:19,205`、`api_hosts.py:46,94,140,192`、`inventory.py:248`、`api_client.py:14`、`api_clients.py` | 授权只按**部署角色**（server/client）或能力表，**不看登录用户 role**。`role="viewer"` 实测可以：签发订阅（拿到可用 token）、建主机/触发扫描、读内核原生面板**账号密码/token**、读**明文 share token**、导出全量审计日志（含 IP/UA）、派发 builtin 破坏性动作（带 confirm 可卸内核） | `probe_viewer_writes.log`：POST `/api/subscriptions` 200 且返回 token；POST `/api/hosts` 200；GET `/api/panels` 200；GET `/api/shares/live` 200；GET `/api/oplog/export` 200 | 把上述写/凭据端点统一改成 `auth="admin"`（框架在 handler 前 `require_admin`）；只读自身信息保持 user 级 | **已修**（358a890） |
| B-02 | **高** | `api_pty.py:57-132` | 网页终端创建只校验"用户是 admin"，**不看动作声明的部署角色**。client 实例实测能打开 `hysteria2/panel.open`（role=server）的**服务端**菜单，PTY 子进程 uid=0 | `probe_pty.log`：client 角色 POST `/api/pty/sessions` → 200，`argv=[.../hy2-panel-b.sh, server]`，pid uid=0 | 两道闸：动作 role ≠ 当前部署角色 → 403 `role_mismatch`；动作族能力（`cores.server.control` 等）→ 403；拒绝写 `pty.denied` 审计 | **已修**（358a890） |
| B-03 | 中 | `api_system.py:369-441` | `POST /api/kernels/{p}/service` 同样只看用户 admin。client 实例带 `role="server"` 会**真的下发** `systemctl start xrayls.service` | `probe_behaviour.log`：client 角色 → 500 `service_failed: Failed to connect to bus`（说明命令已执行） | 按本实例角色 `require_capability(cores.client.control / cores.server.control)`，且闸门在查库之前 | **已修**（358a890） |
| B-04 | 中 | `api_tasks.py:19-157` | 正例：`/api/actions` 已按能力表拦 server 专属动作（client 实例派 `core.install.server` → 403 role_denied）；交互式动作在派发阶段就被 409 拦住 | 实测 client → `core.install.server` 403；`panel.open` 409 | — | 良好 |
| B-05 | 信息 | `api_pty.py:238-262`、`pty/manager.py:364-371,403-421` | PTY 会话有归属校验：他人 GET 403、DELETE 404、拿别人 ticket 连 WS 403；ticket 一次性、120s、绑定 actor | `probe_ws.log` 全部实测 | — | 良好 |
| B-06 | 低 | `api_pty.py:221-232` | `DELETE /api/actions/unfinished/{run_id}` 只按 id 更新，**没有归属条件**：任何登录用户可把别人的"未完成动作"标记成已处理（污染审计/提示） | `probe_pty.log`：other 用户 DELETE admin 的 run → 200，DB `state=done` | UPDATE 的 WHERE 补 `actor=?`；本人仍可清理 | **已修**（358a890） |
| B-07 | 低 | `api_tasks.py:159-203,245-260`、`api_system.py:343` | 任务/任务日志/审计/备份列表对所有登录用户可见（单管理员产品里人人是 admin，属设计）；备份接口返回**绝对路径** | 代码 + 实测 viewer 200 | `/api/backups` 已收 admin；其余保留（若引入只读角色需再收） | 部分已修 |
| B-08 | 信息 | `configs.py:41-76,156-184,196-207` | 配置查看路径穿越防线完整：`realpath` 归属判断、根深度 ≥2（拒绝 `/`、`/etc`）、列表也验证 realpath。实测 `/etc/passwd`、`../../etc/passwd`、`/proc/self/root/etc/passwd`、根内符号链接 → 全部 400 `path_not_allowed` | `probe_traversal.log` | — | 良好 |
| B-09 | 信息 | `builtins.py:340-365` | `config.restore` 只接受**备份目录内**、PCC 自己产出的 `.tar.gz`，且解包前拒绝 `../`/绝对路径、先做安全快照。实测任意归档被拒 | `probe_traversal.log` | — | 良好 |
| B-10 | 信息 | `prefs.py:529-612` | Logo 上传：文件名白名单 `logo.png|svg`、PNG 魔数、SVG 拒绝 script/foreignObject/ENTITY/外链；读取按白名单文件名拼路径，无请求参数 | 代码 + 实测 SVG 含 script 被 400 | — | 良好 |
| B-11 | 信息 | 全仓库 grep | 命令执行面干净：**无 `shell=True` / `os.system` / `os.popen`**；所有执行走 argv 数组；SSH 远端命令 `shlex.join`；manifest 参数经 schema（enum/name/port/pattern/maxlen）二次校验；`vendor/kctl` 内 `eval` 0 处 | `grep` 清单 + `test_security_audit.py` 的 argv/控制字符用例 | — | 良好 |
| B-12 | 低 | `api_hosts.py:72,117-118`、`transport.py:54-68`、`exec/ssh.py:46-48` | `ssh_user`/`address` 是自由文本，被拼成 ssh 的 `<user>@<host>` argv：实测可存成 `-oProxyCommand=…`（选项注入）。**未证实 RCE**（无目标主机时 ssh 不执行 ProxyCommand，标记文件未生成） | `probe_traversal.log`：`destination()` 为 `-oProxyCommand=…@10.9.9.9`，marker 未出现 | API 白名单（`[A-Za-z0-9_][A-Za-z0-9._-]{0,31}`、地址仅域名/IP）+ `transport` 兜底拒绝（历史数据行也拦） | **已修**（358a890） |
| B-13 | 低 | `api_kernel_upgrade.py:81-110`、`kernel_upgrade.py` | `from_file` 接受任意绝对路径作为升级产物（admin + `confirm=kernel.upgrade`）。若攻击者已是 admin，可直接装一个恶意二进制——但 admin 本来就能开 root 终端，不构成额外提权 | 代码走查 | 可加"产物必须在指定目录 + sha256 必须匹配"；属产品决策 | 未修（记录） |
| B-14 | 低 | `egress.py`、`system_egress.py:617-651` | 整机代理 URL 会写 `git config --global http.proxy` / `npm config`；全部 argv 传参不经过 shell，但 URL 以 `-` 开头时可能被 git/npm 当选项（`config` 的 value 是位置参数，实际风险很低） | 代码走查 + git 文档 | 写入前校验 URL scheme/host，拒绝以 `-` 开头的值 | 未修（低） |
| B-15 | 低 | `serviceops.py:104-141`、`kctldist.py`、`kernelcli.py` | 节点名/端口进入 `kctl … --name <n>` 与 `systemctl <unit>` 的 argv；无 shell，kctl 内无 eval，`--name` 后是值位置，实测 `-` 开头不会变成选项（unit 名被模板包住） | 代码走查 | — | 良好 |

### 3.3 终端（C）—— 详见 §4

| 编号 | 严重度 | 位置 | 结论 | 证据 | 修法 | 状态 |
|---|---|---|---|---|---|---|
| C-01 | 信息 | `web.py:426-462` | WS 升级**必须先通过会话认证**：无 Cookie 直接 401，handler 根本不会被调用 | `probe_ws.log`：无 cookie → 401，spy handler 调用次数 0 | — | 良好 |
| C-02 | 信息 | `api_pty.py:265-318`、`pty/manager.py:403-421` | ticket 一次性 + 120s + 绑定 actor；跨用户 ticket 403、重放 403、过期 403、未知 sid 403、`Origin: null`/外站 403，且**坏 Origin 不消耗 ticket** | `probe_ws.log` 六种情形全部实测 | — | 良好 |
| C-03 | **高（设计）** | `install.sh:1119-1136` | systemd 单元**无 `User=`** → 服务以 root 运行；PTY 子进程 `uid=0`（实测 `/proc/<pid>.st_uid=0`）。**"Web 登录 = root 授权"在效果上成立** | `probe_pty.log`：4 个 PTY 子进程 uid=0；单元文件无 User= | 无法在不改产品定位的情况下修；缓解建议见 §4/§7 | 未修（设计） |
| C-04 | 信息 | `api_pty.py:57-107`、`pty/manager.py:236-290`、`pty/session.py:43-102` | 终端**不是任意 shell**：动作必须在 manifest 登记且 `kind=pty`（argv/script/builtin 一律拒绝），fork 前还有程序白名单（bash/sh/ssh/python/env）+ `*.sh`，argv 拒绝 `\n\r\0` | `micro_poc.log`：`rm`/`systemctl`/`curl` 被拒；`bash -c`/`python3`/`*.sh` 放行（后面解释） | — | 良好（边界见 C-05） |
| C-05 | 中（残余） | `pty/session.py:43-46,77-106` | 白名单里 `bash/python3/*.sh` 等价于"运行这个脚本/解释器"。PCC 只用 manifest 里**静态声明或根内解析**的路径（`scripts.py:_verify`：插值路径必须在项目根内 + 像脚本），所以 Web 用户无法指定任意脚本；但**脚本内部怎么用输入不受 PCC 控制**（菜单里 `read` 到的名字/域名/证书路径会进 `cp/mv/rm/cat >`） | 走查 `scripts.py` + 本机缓存的 `hy2-panel-b.sh`（`read -p` → 变量 → 命令） | 这是设计意图（原项目菜单就是交互式）；缓解：危险动作二次确认、会话审计、容器化/降权（§4） | 设计如此 |
| C-06 | 信息 | `pty/manager.py:199-207`、`config.py:99-100` | 并发上限 6（全局，非按用户）；空闲 1h / 最长 8h | 代码 | 建议：并发上限按用户、空闲降到 15~30min、最长 2h（§7-P4） | 未修（待决策） |
| C-07 | 信息 | `pty/manager.py:217-232,358-361`、`pty/session.py:180-188` | 审计完整：`pty.create/deny/ticket/close/exit`，含 argv、pid、cwd、行列、退出码/信号、deny 原因 | 代码 + 实测 audit 行 | — | 良好 |
| C-08 | 中 | `api_pty.py:221`、`api_auth.py:66` | 生命周期缺口：登出不杀终端（A-10）、别人不能接管（B-05 良好） | 同 A-10 | 已随 A-10 修复 | **已修** |

### 3.4 CSRF / 跨站（D）

| 编号 | 严重度 | 位置 | 结论 | 证据 | 修法 | 状态 |
|---|---|---|---|---|---|---|
| D-01 | 信息 | `auth.py:188-200`、`web.py:602-607` | **所有** `POST/PUT/PATCH/DELETE`（`auth=user/admin`）都强制 `X-CSRF-Token`（或 form `_csrf`），逐路由实测无遗漏；只有 public 的 login/setup 例外（此时还没有会话，正确） | `probe_routes_server.log`：不带 token 全部 403 `csrf`；带 token 才进入业务 | — | 良好 |
| D-02 | 信息 | `api_pty.py:270-278` | WS 握手校验 `Origin`，拒绝外站与 `Origin: null`；无 Origin 的非浏览器客户端放行（curl/测试） | `probe_ws.log` | — | 良好 |
| D-03 | 信息 | 全路由 | **GET 没有破坏性写**：`/api/pull/{key}` 的一次性消费是 token 设计本身；`/api/dashboard` 落 metrics、`/api/oplog` 增量同步属"读时维护"，不接受用户指定的破坏性参数 | 逐 handler 走查 | — | 良好 |
| D-04 | 信息 | `web.py:578-620` | 普通 HTTP 请求没有 `Origin/Referer` 兜底校验，但 CSRF token 绑定会话且在响应体里（第三方站点读不到），SameSite=Lax 再加一层 | 代码 | 可选：对状态改变请求加 Origin 白名单（注意 curl/CLI 兼容） | 未修（可接受） |

### 3.5 信息泄露（E）

| 编号 | 严重度 | 位置 | 结论 | 证据 | 修法 | 状态 |
|---|---|---|---|---|---|---|
| E-01 | 信息 | `web.py:497-502` | 500 只回 `{"exception": 类名}`，不回堆栈/路径；traceback 仅进 stderr | 实测触发异常（`config path=/`）→ 400；未观察到堆栈 | — | 良好 |
| E-02 | 低 | `api_system.py:419-436` | `/api/system` 返回 `data_dir`、`db_size`、`bind/port`（登录后）；`/api/backups` 返回绝对路径。属运维信息，登录用户可见 | 实测 viewer 200 | `/api/backups` 收 admin；`/api/system` 保留（运维需要） | 部分已修 |
| E-03 | 中 | `api_panels.py:181-231,259-269` | `/api/panels` 返回内核原生面板的 **url + secret + user + password**（如 xray `panel.env`），此前任何登录用户可读 | 实测 viewer 200，返回 `credential_source` 等字段 | 收 `auth="admin"` | **已修**（358a890） |
| E-04 | 中 | `api_share_live.py:30-45,50-63` | `/api/shares/live` 的 `_public()` 同时返回 `token_masked` 与**明文 `token`**（可直接用的分享链接凭据），此前任何登录用户可读 | 实测 viewer 200 | 收 `auth="admin"` | **已修**（358a890） |
| E-05 | 信息 | `util.py:105-120`、`configs.py:210-238`、`api_clients.py:74-101` | 脱敏覆盖：审计 detail 统一过 `util.redact`（password/secret/token/uuid/auth/psk…）；配置查看默认脱敏（JSON/YAML key、URI query、URI userinfo），`redact=0` 才看原文且**写审计**（实测审计里 `redacted:false`） | `probe_traversal.log`：`password: "***"`；审计两行 redacted true/false | — | 良好 |
| E-06 | 信息 | `oplog.py:451-503` | CSV 导出防公式注入：`= + - @ \t \r` 开头加 `'`；实测 `=cmd|…` 被转义成 `'=cmd…` | `probe_traversal.log` | — | 良好 |
| E-07 | 信息 | `exec/base.py:66-85`、`pty/session.py:86-90` | 用户可控字符串进 argv 时拒绝 `\n\r\0`（日志/参数截断注入）；文件日志下载是 `text/plain`，不会被当 HTML 渲染 | `micro_poc.log` | — | 良好 |
| E-08 | 低 | `api_tasks.py:245-260`、`oplog.py` | 审计/操作日志对**所有登录用户**可读（含 IP/UA）；若引入只读角色，应把审计读取收 admin | 实测 viewer 200 | 写端点已收；读取建议随角色体系一起定 | 未修（待决策） |

### 3.6 加固现状与缺口（F）

| 编号 | 严重度 | 位置 | 结论 | 证据 | 修法 | 状态 |
|---|---|---|---|---|---|---|
| F-01 | **高（设计）** | `install.sh:1119-1136` | systemd：`NoNewPrivileges=yes`、`PrivateTmp=yes`、`ProtectSystem=full`、`ReadWritePaths=$DATA $ETC -/etc/hysteria -/etc/environment.d -/etc/profile.d`。**缺口**：无 `User=`（root）、无 `ProtectHome`、无 `CapabilityBoundingSet`、无 `SystemCallFilter`、无 `RestrictSUIDSGID`、无 `ProtectKernelTunables/Modules`、无 `MemoryMax/CPUQuota`、无 `RestrictAddressFamilies` | 单元文件逐行 | 见 §7-P1 的取舍（`/root/catmi` 是内核安装目录，`ProtectHome=yes` 会直接打断 xray/mihomo） | 未修（待决策） |
| F-02 | **高** | `auth.py:100-135` | 登录限速**只有按用户**（8 次/15min）。攻击者对着 admin 连错 8 次即可把真管理员锁在门外（账号级 DoS） | `probe_behaviour.log`：9 次失败后**正确密码**返回 429 locked | 增加按来源 IP 限速（6 次/15min 窗口/锁 15min，阈值 < 账号锁 → 单 IP 走不到账号锁）；锁定写审计；锁定期不跑 scrypt、不写审计 | **已修**（82e974b） |
| F-03 | 信息 | `api_tasks.py:87-92`、`api_pty.py:97-102`、`api_deploy.py:85-87`、`api_kernel_upgrade.py:85-89`、`oplog.py:913-919`、`api_system.py:356-360` | 危险动作的二次确认由**服务端**强制（不是只有前端弹窗）：`/api/actions` 缺 confirm → 428；PTY 高风险动作 → 428；`/api/deploy/run` 缺 `DEPLOY` → 400；内核升级缺 `kernel.upgrade` → 428；清日志缺 `CLEAR/source_id` → 428；节点删除缺 `node.delete` → 428 | 实测 428/400（`probe_behaviour.log`、脚本输出） | — | 良好 |
| F-04 | 低 | `web.py:479-489` | `ThreadingHTTPServer` 不限制并发连接/线程数（`request_queue_size=128`，每连接一个线程）；匿名可开大量连接造成线程/内存压力（超时 30s 会回收） | 代码 | Nginx 层限连接；或加信号量（§7-P5） | 未修（低） |
| F-05 | 信息 | `oplog.py:506-...` | 操作日志/审计有保留策略（按天/按行/错误日志单独更久），默认不会无限增长；导出/清空都有审计 | 代码 + 实测 `oplog.stats` | — | 良好 |

---

## 4. 终端风险专章（用户最关心）

### 4.1 一句话结论

**"网页终端"不是把 SSH 搬进浏览器，而是把 manifest 登记的"原项目交互菜单"以 root 身份跑起来。**
所以：**能登录面板的人 ≈ 能在这台机器上以 root 做事的人**。这不是实现 bug，而是这个产品的定位
（面板要替用户装内核、改 `/etc/hysteria`、启停 systemd 单元，这些本来就必须 root）。

### 4.2 逐条回答

* **谁有权开终端**：`POST /api/pty/sessions` 是 `auth="admin"`（登录用户且 `users.role='admin'`），
  且本轮新增了**部署角色边界**（client 实例不能开 server 菜单，反之亦然）。
  目前系统没有"普通用户"入口，所以实际就是"所有能登录的人"。
* **未登录能不能连 WS**：不能。WS 升级在 `web.py:426-462` 先走 `authenticate_user`，实测无 Cookie 直接 401，
  连 handler 都不会进；过期会话同样 401。**唯一要注意的是 ticket 在 URL 里**（`?ticket=`），
  它会进 Nginx access log / 浏览器历史——但 ticket 一次性、120s、绑定 actor，泄漏窗口很小。
* **能执行什么**：只能执行 manifest 里的 `kind=pty` 动作，argv 由 manifest 静态声明 + 服务端解析出的
  "目标机上真实存在的脚本路径"组成；fork 前还有程序白名单。**不能从 Web 直接指定命令**。
  但被启动的脚本（原项目的 `install.sh` / `hy2-panel-b.sh` / `server.sh` …）是**以 root 运行的交互式脚本**：
  用户在终端里输入的内容会进入脚本内部（脚本里常见 `cp/mv/rm/cat >` 用 `read` 到的变量）。
  脚本自身的引用是否都加了引号，PCC 无法保证（脚本来自上游项目）。
  → **等价能力：root 级"受菜单约束的交互操作"，而不是"任意 shell"；但菜单里通常存在删除/覆盖/证书路径等
  自由度，实践中拿 root 读写任意文件并不难。**
* **进程身份**：root。systemd 单元没有 `User=`；PTY 子进程 `uid=0`（实测）。
* **断开/登出后进程还在吗**：浏览器断开时 WS 泵会关会话（`_pump_ws` → `mgr.reap`）；
  但**登出/撤销会话/改密不会杀终端**（本轮已修）；会话还有 6 路并发上限、1h 空闲 / 8h 最长寿命，
  超时由 reaper 清理。
* **别人能不能接管我的终端**：不能。会话绑定 actor，GET/DELETE/WS ticket 都校验归属（实测 403/404）。
* **有没有审计**：有。`pty.create`（含 argv/host/project/action）、`pty.ticket.issue/consume`、
  `pty.denied`（含原因）、`pty.close`（退出码/信号/原因）、`pty.revoked`（本轮新增：登出时连带关闭）。
  终端**输入内容不逐键记录**（避免记录密码），这是取舍。

### 4.3 缓解措施清单（从"马上能做"到"要改架构"）

1. **强密码 + 唯一账号 + 不共享**：面板密码就是 root 授权，必须 ≥16 位随机、密码管理器保存、不与其他站复用。
2. **不要把 8788 直接暴露公网**：优先 `PCC_BIND=127.0.0.1` + SSH 隧道，或 Nginx + TLS + IP 白名单 +
   `PCC_COOKIE_SECURE=1` + `PCC_TRUST_PROXY_HEADER=1`（用户已计划加 TLS）。
3. **失败锁定与审计**：本轮已加按 IP 限速；建议把登录失败接入 fail2ban 看 `auth.login` 审计。
4. **终端时长收紧**：`PCC_PTY_IDLE=900`、`PCC_PTY_MAX=7200`（默认 1h/8h 对 root 终端偏长）。
5. **危险菜单动作必须带影响预览 + 二次确认**：manifest 的 `requires_confirm` 已服务端强制；
   建议把"删除节点/卸载内核"的确认令牌改成"输入节点名"（防误点）。
6. **降权运行（可选，改架构）**：给 PCC 建专用用户 + 只给 `CAP_NET_ADMIN`/`CAP_SYS_ADMIN` 中的必要项 +
   polkit/sudo 白名单（内核脚本仍要 root 时用 `sudo` 精确到脚本路径）。这会**改变安装/运维模型**，
   需要产品决策（§7-P1）。
7. **终端审计增强（可选）**：记录每次会话的 argv/时长/退出码已有；若要更强，可在 PTY 侧记录"输入的命令行"
   （会记录密码，需脱敏），或把会话录屏（asciinema 格式）落到 `/var/lib/pcc/recordings`。
8. **容器/沙箱（可选，改架构）**：把"内核管理"放进受限命名空间（需要改脚本假设，成本高）。

---

## 5. 路由全量枚举（A-01 的"逐个枚举"）

> 来源：进程内 `Router.routes` 实际注册结果（126 条 + 1 条 WS），与 `api_*.py`/`inventory.py` 的装饰器一一对应。
> `auth=public` = 不要求会话；`auth=user` = 要求会话（任意 role）；`auth=admin` = 要求会话且 role=admin。
> **本轮修复把其中 36 条从 `user` 提升为 `admin`**（就是 B-01 列表），表里仍是审计时的注册状态。

| 路径 | 方法 | 认证（代码） | 角色要求 | 是否可能匿名访问 |
|---|---|---|---|---|
| `/api/health` | GET | public | 无 | 是（设计如此） |
| `/api/bootstrap` | GET | public | 无 | 是（设计如此） |
| `/api/setup` | POST | public | 无 | 是（设计如此） |
| `/api/auth/login` | POST | public | 无 | 是（设计如此） |
| `/api/auth/logout` | POST | user | 登录用户（任意角色） | 否 |
| `/api/me` | GET | user | 登录用户（任意角色） | 否 |
| `/api/me/password` | POST | user | 登录用户（任意角色） | 否 |
| `/api/me/kick-all` | POST | user | 登录用户（任意角色） | 否 |
| `/api/hosts` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts` | POST | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}` | PATCH | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/certs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/metrics` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/check` | POST | user | 登录用户（任意角色） | 否 |
| `/api/actions` | POST | user | 登录用户（任意角色） | 否 |
| `/api/tasks` | GET | user | 登录用户（任意角色） | 否 |
| `/api/tasks/{task_id}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/tasks/{task_id}/logs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/tasks/{task_id}/cancel` | POST | user | 登录用户（任意角色） | 否 |
| `/api/events` | GET | user | 登录用户（任意角色） | 否 |
| `/api/audit` | GET | user | 登录用户（任意角色） | 否 |
| `/api/projects` | GET | user | 登录用户（任意角色） | 否 |
| `/api/projects/{project_id}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/dashboard` | GET | user | 登录用户（任意角色） | 否 |
| `/api/activity` | GET | user | 登录用户（任意角色） | 否 |
| `/api/cores` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/cores` | GET | user | 登录用户（任意角色） | 否 |
| `/api/nodes` | GET | user | 登录用户（任意角色） | 否 |
| `/api/nodes/{node_id}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/nodes/{node_id}` | PATCH | user | 登录用户（任意角色） | 否 |
| `/api/nodes/{node_id}/delete` | POST | user | 登录用户（任意角色） | 否 |
| `/api/nodes/bulk-delete` | POST | user | 登录用户（任意角色） | 否 |
| `/api/shares` | GET | user | 登录用户（任意角色） | 否 |
| `/api/shares/{share_id}/action` | POST | user | 登录用户（任意角色） | 否 |
| `/api/backups` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/cli` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/{project_id}/service` | POST | admin | 登录用户 + role=admin | 否 |
| `/api/system` | GET | user | 登录用户（任意角色） | 否 |
| `/api/oplog` | GET | user | 登录用户（任意角色） | 否 |
| `/api/oplog/export` | GET | user | 登录用户（任意角色） | 否 |
| `/api/oplog/stats` | GET | user | 登录用户（任意角色） | 否 |
| `/api/oplog/settings` | GET | user | 登录用户（任意角色） | 否 |
| `/api/oplog/settings` | PUT | user | 登录用户（任意角色） | 否 |
| `/api/oplog/prune` | POST | user | 登录用户（任意角色） | 否 |
| `/api/kernels/logs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/logs/vacuum-preview` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/logs/{kernel}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/logs/{kernel}/download` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/logs/{kernel}/clear` | POST | user | 登录用户（任意角色） | 否 |
| `/api/kernels/lan` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pull-keys` | POST | user | 登录用户（任意角色） | 否 |
| `/api/pull-keys` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pull-keys/{key_id}` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/pull-log` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pull/{key}` | GET | public | 无 | 是（设计如此） |
| `/api/hosts/{host_id}/clients` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/clients/refresh` | POST | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/clients/{client_id}/refresh` | POST | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/clients/{client_id}/config` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/lan` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pty/actions` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pty/sessions` | POST | admin | 登录用户 + role=admin | 否 |
| `/api/actions/unfinished` | GET | user | 登录用户（任意角色） | 否 |
| `/api/actions/unfinished/{run_id}` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/pty/sessions` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pty/sessions/{sid}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/pty/sessions/{sid}` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/scan` | POST | user | 登录用户（任意角色） | 否 |
| `/sub/{token}` | GET | public | 无 | 是（设计如此） |
| `/sub/{token}/{kernel}` | GET | public | 无 | 是（设计如此） |
| `/api/subscriptions` | GET | user | 登录用户（任意角色） | 否 |
| `/api/subscriptions` | POST | user | 登录用户（任意角色） | 否 |
| `/api/subscriptions/{sub_id}/action` | POST | user | 登录用户（任意角色） | 否 |
| `/api/subscriptions/{sub_id}/logs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/deploy/status` | GET | user | 登录用户（任意角色） | 否 |
| `/api/deploy/plan` | POST | user | 登录用户（任意角色） | 否 |
| `/api/deploy/run` | POST | user | 登录用户（任意角色） | 否 |
| `/api/deploy/verify` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription/probe-cert` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription/accept-cert` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/client/subscriptions` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/subscriptions` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/subscriptions/{source_id}` | PATCH | user | 登录用户（任意角色） | 否 |
| `/api/client/subscriptions/{source_id}` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/client/subscriptions/{source_id}/accept-cert` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/subscription/sync` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/mihomo/structure` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/egress` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/egress` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/egress/off` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/egress/test` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/egress/test-all` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/egress/doctor` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/lan` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/lan/open` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/mihomo/structure` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/egress` | GET | user | 登录用户（任意角色） | 否 |
| `/api/client/egress` | POST | user | 登录用户（任意角色） | 否 |
| `/api/client/egress/test` | POST | user | 登录用户（任意角色） | 否 |
| `/api/panels` | GET | user | 登录用户（任意角色） | 否 |
| `/api/site` | GET | public | 无 | 是（设计如此） |
| `/api/site/logo` | GET | public | 无 | 是（设计如此） |
| `/api/system/settings` | GET | user | 登录用户（任意角色） | 否 |
| `/api/system/settings` | PUT | user | 登录用户（任意角色） | 否 |
| `/api/system/appearance` | GET | user | 登录用户（任意角色） | 否 |
| `/api/prefs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/system/appearance` | PUT | user | 登录用户（任意角色） | 否 |
| `/api/system/appearance/logo` | POST | user | 登录用户（任意角色） | 否 |
| `/api/system/appearance/logo` | DELETE | user | 登录用户（任意角色） | 否 |
| `/api/me/profile` | GET | user | 登录用户（任意角色） | 否 |
| `/api/me/profile` | PATCH | user | 登录用户（任意角色） | 否 |
| `/api/me/avatar` | POST | user | 登录用户（任意角色） | 否 |
| `/api/shares/live` | GET | user | 登录用户（任意角色） | 否 |
| `/api/shares/live/action` | POST | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/configs` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/config` | GET | user | 登录用户（任意角色） | 否 |
| `/api/hosts/{host_id}/backups` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/{project}/upgrade` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/{project}/upgrade` | POST | admin | 登录用户 + role=admin | 否 |
| `/api/kernels/{project}/upgrade/jobs/{job_id}` | GET | user | 登录用户（任意角色） | 否 |
| `/api/kernels/{project}/upgrade/jobs` | GET | user | 登录用户（任意角色） | 否 |
| `['^/api/pty/sessions/(?P<sid>[^/]+)/ws$']` | WS | 会话 | 无（admin 才能拿到 ticket） | 否 |


> 注 1：`main.build_app` 还额外注册了一条 `GET /api/diag/ping`（public，只回 `{"pong":true,"ts":…}`），
> 它不在模块注册表里，所以下面的表里没有它。
>
> 注 2：`api_client.py` 里 `GET /api/client/mihomo/structure`、`GET/POST /api/client/egress`、
> `POST /api/client/egress/test` 各注册了两次（同一个模式覆盖），实际生效的是**先注册的那个**；
> 这是历史重复，不影响安全判定，但建议清理（否则将来改了一处、以为两处都改了）。

---

## 6. 本轮修复清单（commit + 验证）

> 本轮提交在独立分支 `pcc/sec-audit`（worktree `/tmp/pcc-sec`），基于 `573a2b2`。
> **不在 `pcc/2.1-optimization` 上直接提交的原因**：审计期间该工作区有另一个并发任务在改同一批文件
> （未提交的 install.sh/oplog/auth 等改动），直接提交会把两批改动混在一起。合并方式见本节末尾。

| # | commit | 修了什么 | 验证方式 |
|---|---|---|---|
| 1 | `82e974b` fix(auth) | ① `/api/setup` 原子化（`create_first_admin`，BEGIN IMMEDIATE）② 按 IP 登录限速（6/15min，锁 15min，审计 `auth.login.ip_locked`，锁定期不跑 scrypt）③ `PtyManager.close_all_for()`，登出/`kick-all`/改密连带关终端 | `tests/test_security_audit.py::SetupRaceTest`（5 线程只有 1 个 200）、`LoginThrottleTest`（6 次后 429，换 IP 仍可登录）、`TerminalLifecycleTest`（登出后会话消失、已结束记录仍在） |
| 2 | `358a890` fix(rbac) | ① 36 个管理/破坏性/凭据端点提为 `auth="admin"`（B-01）② PTY 创建加部署角色两道闸（B-02）③ 内核启停按部署角色 `require_capability`（B-03）④ 未完成动作按 actor 校验（B-06）⑤ ssh_user/address 白名单 + transport 兜底（B-12） | `ViewerRbacTest`（11 个端点对 viewer 全 4xx）、`PtyRoleBoundaryTest`（client→server 终端 403 role_mismatch）、`PtyRoleBoundaryServerTest`、`SshFieldInjectionTest`；原 `test_capability_gates`/`test_role_guard`/`test_dispatch_guard` 全部保持通过 |
| 3 | `5dbaf87` test(security) | 新增 `tests/test_security_audit.py`（15 条）；给 6 个最小 auth 桩补 `require_admin`；`test_service_ops` 端到端用例声明部署角色；`test_kernel_upgrade` 审计断言 `ORDER BY ts, id`（修一个偶发不稳定） | `python3 -m unittest discover -s tests` → **1814 tests OK**（原 1799 + 15；另有 4 个用例在本机环境被条件跳过（与本次改动无关）） |
| 4 | 本文档 | `docs/24-security-audit.md` | 本报告 |

**回归结果**

* `python3 -m unittest discover -s tests`：**OK，1814 tests**（多次运行；新增用例全绿）。
* `npx tsc --noEmit`：通过（退出码 0）。
* `npm run build`：通过（dist 产物哈希与基线一致，说明前端源码未变）。
* 进程内复现脚本：`/tmp/sec-audit/harness.py`、`probe_routes.py`、`probe_behaviour.py`、`probe_pty.py`、
  `probe_ws.py`、`probe_traversal.py`；原始输出 `*.log`。

**如何合并到主分支**（审计结束时 `pcc/2.1-optimization` 已前进到 `4376ca4`，且仍有并发改动未提交）：

* **只取报告（零冲突，推荐先做）**：
  ```bash
  cd /path/to/proxy-control-center
  git checkout pcc/sec-audit -- docs/24-security-audit.md   # 只复制这一个新文件
  ```
* **取代码修复**（等并发任务提交完、工作区干净后）：
  ```bash
  git cherry-pick 82e974b 358a890 5dbaf87
  python3 -m unittest discover -s tests     # 必须仍为 OK
  ```
  已知冲突点：`server/pcc/auth.py`（并发提交 `4376ca4` 已实现"按 IP 登录限速"，用的是 DB 表
  `login_failures`；本审计在 `api_auth.py` 里另有一套进程内实现）。**两套同时生效只是更严格**；
  建议保留 DB 版、删掉 `api_auth.py` 的进程内版（DB 版跨重启不清零），并把
  `tests/test_security_audit.py::LoginThrottleTest` 的阈值对齐 DB 版默认值（10 次）。
  `api_pty.py` 的 Origin 校验已被并发提交重构到 `pcc.ws.check_origin()`，本审计的部署角色闸门
  在 `create_session` 里、两者不冲突。其余文件（api_hosts/inventory/api_sub_admin/api_pull/
  api_share_live/api_panels/api_tasks/api_system/api_clients/api_client/transport/pty.manager）
  预期可干净 pick。

---

## 7. 未加固项与建议（按优先级）

### P1（建议尽快，涉及产品/运维决策）

1. **降权运行**（不改行为的前提下不可能自动修）：`User=root` 是当前设计。可选方案：
   * 方案 A（推荐，改动小）：保留 root，但把 systemd 加固补满 —— `ProtectHome=read-only` 不可行
     （xray/mihomo 装在 `/root/catmi`），可加 `ProtectKernelTunables=yes`、`ProtectKernelModules=yes`、
     `ProtectControlGroups=yes`、`RestrictSUIDSGID=yes`、`LockPersonality=yes`、`MemoryMax=2G`、
     `TasksMax=256`、`CapabilityBoundingSet=~CAP_SYS_TIME CAP_SYS_BOOT`（保留内核管理必需的 capability）。
   * 方案 B（彻底，改运维模型）：专用用户 + `sudo` 白名单（精确到脚本路径）+ polkit；需要重写所有脚本的
     root 假设，成本高。
2. **首次部署窗口**：`/api/setup` 目前任何网络可达者都能抢先建号。建议安装器在建号前只监听 loopback，
   或 setup 必须带 `initial-admin` 文件里的随机 token（安装器已生成该文件，可直接复用）。
3. **数据目录权限**：`/var/lib/proxy-control-center` 与 `pcc.db` 建议 `0700`/`0600` + `chown root:root`。
   本机非 root 用户若可读 DB，就能拿到会话 hash（虽然不能直接当 cookie）与全部拓扑；若可写 DB，
   可直接插入 session 行 = 接管。安装器可用一行 `chmod` 落实。

### P2（建议本迭代内）

4. **只读角色**：如果要支持"只看不动"的账号，必须把读接口也按 role 收紧（任务/审计/日志/面板/分享/备份），
   否则"只读用户"能读到面板密码与分享 token。本轮已把写端点与凭据端点收 admin，读接口待角色体系确定后再收。
5. **终端时长/并发**：`PCC_PTY_IDLE` 默认 3600 → 建议 900；`PCC_PTY_MAX` 默认 8h → 建议 2h；
   并发上限 6 是全局的，建议按用户 1~2 + 全局 6。
6. **危险动作确认粒度**：`DELETE /api/hosts/{id}`、订阅 `delete/rotate` 目前没有确认令牌（有"任务在跑"保护），
   删主机会连带删 cores/nodes/shares 行；建议加 `confirm=<资源名>`。
7. **登录枚举/时序**：把未知用户路径的 dummy hash 改成常量，只做一次 verify（A-13）。

### P3（可选/长期）

8. **Cookie Secure 默认值**：非 loopback 监听且无 TLS 时拒绝启动，或在安装器里强制 `PCC_COOKIE_SECURE=1`。
9. **连接数/线程上限**：给 `_Server` 加信号量（如 64 并发），匿名洪水时返回 503。
10. **WS ticket 泄漏面**：把 ticket 从 query string 改为 `Sec-WebSocket-Protocol` 或首帧消息（避免进 access log）。
11. **会话绑定**：可选 UA 绑定或并发会话上限（注意移动端换网会掉线）。
12. **清理重复注册**：`api_client.py` 的 4 条重复路由（见 §5 注）。
13. **`from_file` 升级产物**：限定目录 + 强制 sha256（B-13）。
14. **egress URL**：写入 git/npm 配置前校验 scheme/host，拒绝 `-` 开头（B-14）。

---

## 8. 证据与复现

| 文件 | 内容 |
|---|---|
| `/tmp/sec-audit/harness.py` | 进程内 App/Router/DB/Auth 装配（无监听端口） |
| `/tmp/sec-audit/probe_routes.py` + `probe_routes_server.log` | 126 条路由的匿名可达性与 CSRF 覆盖实测 |
| `/tmp/sec-audit/probe_behaviour.py` + `probe_behaviour.log` | 会话存储/Cookie/并发会话/登出/过期/must_change/setup 竞争/账号锁死/部署角色边界 |
| `/tmp/sec-audit/probe_pty.py`、`probe_ws.py` + 日志 | PTY 创建、uid、WS 认证/ticket/Origin/重放 |
| `/tmp/sec-audit/probe_traversal.py` + 日志 | 配置路径穿越、符号链接、`/proc`、脱敏、审计、SSH 字段注入、CSV 注入、restore 白名单 |
| `/tmp/sec-audit/micro_poc.log` | PTY 程序白名单、argv 控制字符、静态文件穿越 |
| `/tmp/sec-audit/route_table.md` | 路由表原始生成结果 |

> 说明：以上脚本都**没有**启动监听端口；`probe_pty`/`probe_ws` 用真实 `forkpty` 起了演示脚本（不是你的内核菜单），
> 并在用例结束时关闭；`probe_traversal` 读的是临时目录里的假配置，不碰生产配置。
