# 25 · 安全情报：同类面板漏洞 → PCC 攻击面映射

| 项 | 值 |
|---|---|
| 检索日期 | 2026-12-07（UTC） |
| 检索对象 | 3x-ui / x-ui / s-ui / v2board-Xboard / marzban / hiddify / sing-box / mihomo / ttyd / wetty / gotty / cockpit |
| 数据来源 | NVD REST API 2.0（`services.nvd.nist.gov`，keywordSearch + cveId 精确查询）、GitHub Security Advisory 原文、厂商/项目官方文档 |
| 代码基线 | `proxy-control-center` 工作区快照（HEAD `573a2b2` + 生成当日的未提交改动；`install.sh`/`web.py`/`auth.py`/`api_pty.py` 均有未提交改动，因此同一行号在纯 `573a2b2` 上可能下移数行——定位时请以同行的**函数名/常量名**为准） |
| 方法 | 先用 NVD 关键词枚举 → 取命中 CVE 的完整记录（描述/版本/引用/CVSS）→ 回仓库只读 `grep`/`read` 比对形态 |
| 约束 | 只读：未改代码、未起服务、未碰 RN/CC |

> 阅读方式：每条结论后面括注 **`T*` = 同类产品踩过的坑（可预防/只需提示）**，**`D*` = 我们当前已存在的缺陷（要修）**。
> 只有 `D*` 需要排修复；`T*` 只用来校准认知与文案。缺陷索引见 §3.8。

---

## 1. 检索摘要（最值得警惕的 5 类攻击）

1. **后台的"合法功能"变成 root 写文件**：3x-ui 的数据库导入（CVE-2026-55477，CVSS 7.2）和 x-ui 的配置模板（CVE-2026-79316，7.6）都证明——管理面板里"能改配置/能导入"的入口，等价于任意文件写 → RCE。这类洞不需要绕过认证，**一个管理员账号就够**。
2. **更新/安装链不校验**：3x-ui < 2.5.3 让 `wget --no-check-certificate` 下载更新（CVE-2025-29331，9.8 / RCE），再加 tj-actions 标签被改写（CVE-2025-30066）——**从可变引用拿代码并以 root 执行**是同类产品最常见的满分洞。
3. **认证边界本身**：x-ui 把用户对象塞进客户端签名 cookie，改密后旧会话仍有效（CVE-2026-79317）；横向越权改他人入站（CVE-2026-79314）；以及海量"某个 API 忘了鉴权"。面板的胜负手不在加密算法，在**每条路由的默认值**。
4. **Web 终端 = 无鉴权 root shell 的经典现场**：ttyd 1.6.3 默认配置即可远程执行命令（CVE-2021-34182，9.8）；wetty 的终端转义序列可以注入按键（CVE-2026-49864）。业界共识：终端**不是**一个普通 API，必须独立鉴权 + 独立生命周期。
5. **订阅/分享链接反噬口令**：CFNext 用 `MD5(密码+固定盐)` 当订阅 UUID（CVE-2026-121450），订阅持有人可离线爆破出面板管理员口令；v2board 的登录链接把 token 直接回给未认证者（CVE-2026-39912，9.1）。

补充（无 CVE 但同样常见）：自研 HTTP 服务的**线程耗尽 / Slowloris**（CVE-2007-6750 家族）、**tar 解包穿越**（CVE-2007-4559 家族）、**systemd 加固误配**（`ProtectSystem=full` 只读 /usr /boot /etc，`/var`、`/root` 仍可写）。

---

## 2. 同类面板漏洞案例表

> "形态"列：**相同** = 我们有一模一样的结构；**相邻** = 结构类似但被别的机制挡住；**无** = 我们的实现根本不同。

| 产品 | CVE / 公告 | 类型 | 影响 | 攻击方式 | 我们有同样形态吗 | 依据（file:line） |
|---|---|---|---|---|---|---|
| 3x-ui < 2.5.3 | [CVE-2025-29331](https://www.cve.org/CVERecord?id=CVE-2025-29331)（9.8，2025-06-26） | 更新链不校验证书 | 远程代码执行 | 管理脚本下载更新时带 `--no-check-certificate`，中间人换包即 RCE | **相邻**：我们没有"关证书校验"，但安装/更新从不固定 commit（见 D4） | `install.sh:4`、`install.sh:875` |
| 3X-UI < 3.3.1 | [CVE-2026-55477](https://www.cve.org/CVERecord?id=CVE-2026-55477) / [GHSA-jm48-m3rr-9hgg](https://github.com/MHSanaei/3x-ui/security/advisories/GHSA-jm48-m3rr-9hgg)（7.2） | 备份导入 → 任意文件写 | 管理员 → root RCE + 持久化 | 通过"数据库导入"改配置值 → 落到任意路径 | **无**：`config.restore` 只接受 PCC 自产归档（目录白名单）+ 强制 `.json` 元数据 + 成员名 `..`/绝对路径校验 | `server/pcc/builtins.py:352-385` |
| x-ui 0.3.2 | [CVE-2026-79316](https://www.cve.org/CVERecord?id=CVE-2026-79316)（7.6） | 访问控制不当 | 任意**已认证**用户 → 把 xray gRPC 管理面绑到非回环 | 改配置模板 → 重启 → 管理端口对外 | **相邻**：152 条路由里只有 20 条显式 `auth="admin"`，其余默认 `auth="user"`；当前只有 admin 账号，一旦引入只读用户即等价 | `server/pcc/web.py:610-625`、`server/pcc/api_auth.py:39` |
| x-ui 0.3.2 | [CVE-2026-79317](https://www.cve.org/CVERecord?id=CVE-2026-79317)（4.8） | 会话失效缺陷 | 改密/改用户名后旧 cookie 仍可用 | 客户端签名 cookie 存整个用户对象，不回查库 | **无**：会话是服务端 opaque token，DB 只存 `sha256(sid)`；改密 `DELETE FROM sessions` | `server/pcc/auth.py:57-61`、`server/pcc/auth.py:206` |
| x-ui 0.3.2 | [CVE-2026-79314](https://www.cve.org/CVERecord?id=CVE-2026-79314)（8.8） | 横向越权（IDOR） | 改他人入站（端口/协议/配额） | 请求里直接引用别人的资源 id | **无（结构不同）**：单管理员模型，资源无 owner；PTY 会话按 actor 绑定是正面参照 | `server/pcc/pty/manager.py:364-372` |
| sing-box ≤ 1.4.3 | [GHSA-r5hm-mp3j-285g](https://github.com/SagerNet/sing-box/security/advisories/GHSA-r5hm-mp3j-285g) / CVE-2023-43644（9.1） | SOCKS5 认证绕过 | 认证形同虚设 | 特制握手请求 | **上游风险**（`T`）：我们会生成 SOCKS 入站（本机出口），版本由内核仓库固定 | 见 `docs/audit/sing-box-core.md`、`docs/05-known-issues.md` |
| mihomo 1.19.11 | [CVE-2025-56499](https://www.cve.org/CVERecord?id=CVE-2025-56499)（6.5） | 访问控制不当 | 低权用户借 external-controller secret 读任意文件 | 从配置文件取 `secret`，调 clash API | **相邻**：`/api/panels` 会把 mihomo/sing-box 的 `secret` 原样回给**任意已登录用户**且不审计（D7） | `server/pcc/api_panels.py:97-119`、`:157-158`、`:259` |
| ttyd 1.6.3 | [CVE-2021-34182](https://www.cve.org/CVERecord?id=CVE-2021-34182)（9.8） | 默认配置即 RCE | 面板 → shell | 默认无认证 + 可写 | **相邻**：我们 PTY 开的是 root 菜单脚本，但入口有：admin + 动作白名单 + 一次性 ticket + Origin + 并发上限 | `server/pcc/api_pty.py:58`、`:262`、`server/pcc/pty/manager.py:403` |
| wetty < 3.0.4 | [CVE-2026-49864](https://www.cve.org/CVERecord?id=CVE-2026-49864) / [GHSA-p26j-h7wj-r568](https://github.com/butlerx/wetty/security/advisories/GHSA-p26j-h7wj-r568)（8.6） | 终端转义序列 → XSS → 注入按键 | 攻击者控制受害者 shell 输入 | `cat` 出的文件里带 OSC 序列，客户端拼进 HTML | **无**：xterm.js 纯文本渲染，无 HTML 插值、无 link handler、未开 proposed API | `web/src/components/Terminal.tsx:136-152` |
| Cockpit ≥ 270 | [CVE-2024-2947](https://www.cve.org/CVERecord?id=CVE-2024-2947)（7.3） | 文件名命令注入 | 提权 | 构造 sosreport 名拼进 shell 命令 | **无**：全仓无 `shell=True` / `os.system`；argv 数组 + manifest 白名单 | `tests/test_exec.py:51-52`、`server/pcc/exec/*` |
| v2board 1.6.1-1.7.4 / Xboard ≤ 0.1.9 | [CVE-2026-39912](https://www.cve.org/CVERecord?id=CVE-2026-39912)（9.1） | 未认证 token 泄露 | 账号接管（含管理员） | 已知邮箱 POST login-link，响应里直接给完整登录 URL | **无**：一次性拉取密钥只存 `sha256`、原子消费、全程记 `pull_log` | `server/pcc/api_pull.py:124-170` |
| CFNext < 3.1.0 | [CVE-2026-121450](https://www.cve.org/CVERecord?id=CVE-2026-121450)（7.5） | 弱密钥派生 | 订阅持有人离线爆破管理员口令 | 订阅 UUID = MD5(password+salt) | **无**：订阅 token 与口令无派生关系（独立随机）；口令 scrypt+盐 | `server/pcc/security.py:51-59`、`server/pcc/subscriptions.py:127` |
| V2Board ≤ 1.7.4 | [CVE-2026-37505](https://www.cve.org/CVERecord?id=CVE-2026-37505)（4.9） | ORDER BY 注入 | 排序侧信道泄露敏感列 | `sort` 参数直入 `orderBy()` | **无**：SQL 全参数化，`ORDER BY` 只有静态串 | `grep -rn 'ORDER BY' server/pcc/`（无变量拼接） |
| Apache httpd 1.x/2.x（家族参照） | [CVE-2007-6750](https://www.cve.org/CVERecord?id=CVE-2007-6750) | Slowloris | 拒绝服务 | 大量半开连接 | **有**：`ThreadingHTTPServer` 无并发上限，30s 超时只是缓解（D1） | `server/pcc/web.py:495-501`、`:303` |
| CPython tarfile | [CVE-2007-4559](https://www.cve.org/CVERecord?id=CVE-2007-4559) | 解包路径穿越 | 任意文件覆盖 | 恶意 tar.gz | **相邻**：`extractall` 只用于本进程自造的 tar；restore 走外部 `tar` 且校验成员名，但不校验 symlink/hardlink 目标 | `server/pcc/remote.py:73-74`、`server/pcc/builtins.py:379-385` |
| tj-actions/changed-files | [CVE-2025-30066](https://www.cve.org/CVERecord?id=CVE-2025-30066) | 供应链：可变引用 | 窃取 CI 机密 | 攻击者把 tag 改指向恶意提交 | **相同（思想）**：`git clone --depth 1` 装默认分支 HEAD（D4） | `install.sh:875-881` |
| x-ui / s-ui / marzban / hiddify | 未检索到 NVD 公开 CVE（s-ui、marzban、hiddify 关键词命中 0） | — | — | — | **不能当作"安全"证据**，仅说明没人报过 CVE | 检索式见 §6 |

---

## 3. 按攻击面分组的风险清单

### 3.1 认证与会话

**业界怎么打**：默认口令 / 未授权接口 / 会话不失效 / 横向越权 / 登录链接泄 token（v2board 9.1）/ 订阅 UUID 反推口令（CFNext 7.5）。

**我们的现状**

- 会话：服务端 opaque token（`util.new_token(32)`），DB 只存 `sha256`；登录时**新建**会话（无 session fixation 面）；改密删除该用户全部会话。→ 结构上比 x-ui 0.3.2 强一档。`auth.py:201-215`、`auth.py:57-61`
- CSRF：每会话 token，写方法强制校验，常量时间比较；cookie `HttpOnly; SameSite=Lax`（`Secure` 由 `PCC_COOKIE_SECURE` 控制，安装器按协议自动写）。`auth.py:263-274`、`api_auth.py:140-143`、`install.sh:937`
- 登录限速：按用户 + 按 IP 双计数，未知用户也跑一次假 scrypt 抗时序。`auth.py:163-199`
- 首登强制改密 + 白名单放行端点；初始凭据文件 `0600`，改密即销毁。`web.py:548-575`、`install.sh:1652-1660`
- **缺口（D3 相关）**：框架层 WebSocket 只校验 cookie，不校验 Origin/CSRF；Origin 校验目前**只**写在 PTY 路由里，将来任何新 WS 路由会默认失去保护。`web.py:426-468`、`ws.py:169-204`、`api_pty.py:262-268`
- **缺口（D7）**：`/api/panels` 把 mihomo/sing-box 的 `external-controller secret` 原样返回给任意已登录用户，无审计。`api_panels.py:97-119`、`:259`
- **风险面（未来多人）**：152 条路由中 20 条 `auth="admin"`，其余默认 `auth="user"`；默认值是"允许"，不是"拒绝"。`web.py:610-625`
- **信息泄露（低）**：`/api/health`、`/api/bootstrap` 未认证即返回版本/角色/项目清单/`manifest_errors`，等于给扫描器做版本识别。`api_auth.py:18-36`

**建议**：① WS 握手统一在 `handshake()` 校验 Origin（与 PTY 共用 `_origin_allowed`）；② `/api/panels` 改 `auth="admin"` + 审计 + 按需 reveal；③ 把 `auth` 默认值改为 `"admin"`，只读端点显式声明 `"user"`（一次性改造，防未来）；④ `/api/bootstrap` 收窄到 `needs_setup` + 版本，`manifest_errors` 仅登录后可见。

### 3.2 网页终端（PTY / WebSocket）—— 最高风险面

**业界怎么打**：WS 路径不鉴权（ttyd 默认）、token 放 URL 被日志/历史记录捞走、会话被他人接管、断开后进程残留、终端转义序列注入（wetty）。

**我们的现状（这部分做得比同类多）**

- 一次性 ticket + `compare_digest` + 120s TTL + 消费即失效；ticket 绑 `sid` 与 `actor`。`pty/manager.py:31`、`:391-421`
- Origin 校验在**消费 ticket 之前**执行（避免跨站白白烧掉合法 ticket）。`api_pty.py:262-268`
- 会话数与时长上限：6 个并发、30 min 硬上限、10 min 空闲回收、清扫线程周期性 `sweep`。`pty/manager.py:199-206`、`pty/session.py:394-401`
- 退出码/信号/原因全量审计；浏览器断开时补回车 + 兜底 `reap`，避免进程残留。`api_pty.py:428-524`
- 建终端前强制`confirm=action_id`（高风险动作）+ 前置备份（`requires_backup`）+ 影响预览。`api_pty.py:100-104`、`:137-152`

**缺口**

- **D2：程序白名单只检查 `argv[0]` 的 basename，且白名单里含 `env`/`python`/`bash`/`ssh`。** 注释声称"即使上层 API 出 bug，也不能把 `rm`/`systemctl` 直接塞进 PTY"（`pty/session.py:8-11`），但 `["env","rm","-rf","/"]` 与 `["bash","-c","..."]` 都能通过 `base in allow` 判定（`pty/session.py:43-45`、`:93-101`）。这是**声明与实现的偏差**，不是可利用洞（argv 来自 manifest），但会误导后续维护者。
- **D2b：PTY 子进程不降权**，`forkpty` 后直接 `execvpe`，继承服务进程的 root（`pty/session.py:148-163`）；中途没有 `setuid/setgid`、没有 `NoNewPrivileges` 之外的额外约束。这与 `docs/02-architecture.md` §7 的"执行器必须 root"一致，但意味着**任何 PTY 层的越权 = root**。
- **相邻（T）**：ticket 走 URL query（`?ticket=`），会被 Nginx access log / 浏览器历史记录留痕（`api_pty.py:206-210`）。因为一次性 + 120s，风险低；但反代日志里出现 ticket 仍是可避免的。
- **相邻（T）**：非浏览器客户端不带 `Origin` 时放行（`api_pty.py:379-425`），本机 curl 可复用 cookie+ticket 接管会话——这是有意的可用性取舍，需要文档写明。

**建议**：① 白名单改为"只允许 `*.sh`/`*.bash` 与显式登记的 interpreter+固定参数模板"，移除 `env`/`python`/`ssh`；② 对 `-c` 这类"任意命令开关"做参数级拒绝；③ ticket 支持 `Sec-WebSocket-Protocol` 或子协议头传递（保留 query 兼容）；④ 若未来要跑非内核脚本，考虑 `systemd-run --uid=` 或专用低权用户 + sudoers 精确白名单。

### 3.3 文件与备份

**业界怎么打**：备份导入 → 任意文件写（3x-ui 7.2）、tar 解包穿越（CVE-2007-4559 家族）、`extractall` 不校验成员、日志/备份下载路径穿越。

**我们的现状**

- `config.restore` 三重闸门：归档必须落在 PCC 自己的 backup 目录、必须存在同名 `.json` 元数据、解包前逐成员拒绝绝对路径与 `..`；并且解包前先做一次安全快照。`builtins.py:352-392`
- 静态文件：`safe_join` 拒绝越界，路径经 `abspath` 归一后再比较前缀。`util.py:81-87`、`web.py:228-249`
- 配置读取：只允许 manifest 声明的 `config_path` 根下的文件，远端路径由目标机执行器复核。`configs.py:271-292`
- Logo：只从 `settings` 登记的文件名读，不拼请求参数；SVG 带 `default-src 'none'` CSP。`api_prefs.py:24-51`
- 日志下载：`kernel` 走白名单，`source` 必须是枚举值。`oplog.py:822-838`

**缺口 / 待加固**

- restore 用外部 `tar -xzpf`，成员名校验**不覆盖 symlink/hardlink 的 linkname**；虽然归档限定为本机自产（攻击面很小），但按最小信任原则应改为 `tarfile` + `filter="data"`，或在 `_tar_members` 里同时拒绝非普通文件成员。`builtins.py:379-385`
- **D6：响应头值不做 CRLF 校验**，`Response.send` 直接 `send_header(k, v)`；`Content-Disposition` 由数据拼装（当前来源是白名单，暂时安全，但是典型的"以后会爆"点）。`web.py:117-118`、`api_system.py:507`、`:614`

### 3.4 命令执行

**业界怎么打**：shell 拼接文件名（Cockpit CVE-2024-2947）、`rm -rf $VAR` 变量为空、manifest/参数注入、上游脚本 `source <(curl ...)`。

**我们的现状**

- 全仓 **零** `shell=True` / `os.system`；一律 argv 数组 + `shlex.quote`/`shlex.join`（远端 shell 片段处）。`grep -rn 'shell=True\|os.system' server/` → 无命中
- 有针对性测试：`$HOME; rm -rf /` 作为参数必须原样保留；manifest 参数校验拒绝 `; rm -rf /`。`tests/test_exec.py:51-52`、`tests/test_manifests.py:165`
- 安装/卸载脚本里 `rm -rf` 的参数全部带引号（`install.sh:884/961/1036/1337/1390`）；卸载逻辑明确"绝不 `rm -rf` 没列出来的路径"。`uninstall.py:22`
- 高风险动作有 `impact`（会删什么/保留什么）与二次确认。`api_pty.py:44-52`、`:100-104`

**缺口 / 上游风险（T，无法在本仓消除）**

- 上游 xray 的 `conf/<proto>.sh` 会 `source <(curl …)` 并改写 `/root/catmi/catmi.env`——**这是上游行为，每次建节点都在跑远端代码**，我们只能在描述里提示 + dry-run 展示。已在 `docs/05-known-issues.md:47-54` 记录。
- 上游 sing-box `batch.sh` 永远 exit 0（`docs/05-known-issues.md:15-21`），会让"成功判据"失真。
- **建议**：把"上游脚本有远端下载"作为 manifest 的 `impact.warnings` 结构化字段，终端打开前在确认区强制展示（现在只是描述文本，容易被跳过）。

### 3.5 依赖与供应链

**业界怎么打**：从可变引用（tag/分支）安装（CVE-2025-30066）、更新不校验哈希、`bash <(curl ...)`、npm 投毒。

**我们的现状**

- 后端**零第三方依赖**（纯标准库），没有 pip 供应链面。
- 前端有 `pnpm-lock.yaml` 锁定；`web/dist` 是构建产物，仓库内不含 sourcemap（`find web/dist -name '*.map'` → 空）。→ 前端供应链面被锁文件 + 产物化压到最低。
- 内核分发有**内容寻址**：`vendor/kctl/sources.json` 记录每个 `kctl.sh` 的 repo/commit/bytes/sha256，落地前后各校验一次，不一致就报错。`kctldist.py:225`、`:306-309`
- 内核升级：只有 hysteria2 的 `kctl` 实现了 `server upgrade`，且"上游没有 digest 也没有 hashes.txt → **拒绝安装**"（不假装校验过）；xray/mihomo/sing-box 的升级入口直接 409。`vendor/kctl/hysteria2/kctl.sh:114-128`、`kernel_upgrade.py:170-177`

**缺口**

- **D4：PCC 本体安装/更新从 GitHub 默认分支 HEAD 拉取，无 tag/commit 固定、无签名、无 checksum**，并以 root 执行；文档第 4 行还直接建议 `bash <(curl ...)`。这条与 3x-ui CVE-2025-29331 / tj-actions 是同一类问题。`install.sh:4`、`install.sh:875-881`、`install.sh:1330`
- 内核二进制升级只在 HY2 有 sha256 比对：**"比对 release digest"解决的是传输完整性，不解决发布者身份**（GitHub 账号被盗即可同时改包和 digest）。`kernel_upgrade.py:66-80`
- 建议：① 仓库内放 `PIN` 文件（tag + commit），`resolve_src` 后 `git fetch --depth 1 origin <sha> && git checkout <sha>`，不匹配就拒绝；② 发布 release 时用 sigstore/cosign 或 GPG 对 `install.sh` + tarball 签名，文档改为"下载 + 验签 + 执行"；③ `kctl` 侧补 `--expected-publisher`（签名校验）而不是只有 digest。

### 3.6 部署与 root 脚本（systemd / shell）

**业界怎么打**：加固项误配（`ReadWritePaths` 把自己要保护的东西又打开）、`ProtectSystem=full` 被当成 `strict`、sudoers 通配符提权、`rm -rf $VAR` 空变量。

**我们的现状**

- 单元：`NoNewPrivileges=yes`、`PrivateTmp=yes`、`ProtectSystem=full`、`ReadWritePaths=$DATA $ETC -/etc/hysteria -/etc/environment.d -/etc/profile.d`、`LimitNOFILE`、`Restart=on-failure`。`install.sh:1297-1319`
- **没有** `User=`（root 运行，见 `docs/05-known-issues.md:116-123` 的如实说明）；**没有** sudoers 条目（不存在通配符误配面，`grep sudoers` → 无命中）。
- 安装器权限处理正确：`/opt/...` 755、`$DATA`/`$ETC` 700、`*.env` 600、`initial-admin` 600、TLS 目录 700。`install.sh:1431`、`:1333`、`:1652-1660`、`:1481`
- 端口绑定默认 `127.0.0.1`，公网绑定必须显式 `--allow-public` 并打印风险提示。`config.py:67`、`install.sh:1270-1286`

**缺口**

- **D5（部署侧）**：`ProtectSystem=full` 只把 `/usr`、`/boot`、`/etc` 变只读（[systemd.exec](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html)：*"If set to full, the /etc/ directory is mounted read-only... If set to strict the entire file system hierarchy is mounted read-only"*）。也就是说 `/root`、`/var`、`/home` **仍可写**——拿到 RCE 后可写 root crontab（`/var/spool/cron`）、写 `~/.ssh/authorized_keys` 做持久化。
- `ReadWritePaths` 里的 `/etc/profile.d`、`/etc/environment.d` 是为"整机出口"功能开的口子，但这两个目录是**登录即执行**的持久化面：谁能让服务的子进程往那里写文件，谁就拿到 root 持久化。
- 没有任何 `CapabilityBoundingSet` / `SystemCallFilter` / `ProtectHome` / `RestrictSUIDSGID` / `UMask`。
- 结论：**root 是这个产品的必备条件**（要调 systemd 与安装器），所以不能靠降权解决；只能 (a) 缩小"能被写"的目录，(b) 让出口功能改为写 `/etc/environment` 之外的专用位置，(c) 用 auditd/文件完整性监控盯 `/etc/profile.d`。

### 3.7 HTTP 协议解析

- **D8：请求体解析过宽**：chunked 用"读到空行就结束"代替 `0\r\n\r\n`；`Content-Length` 与 `Transfer-Encoding` 同时出现时静默取 TE（不拒绝）；chunk-size 行非法或被 64 KB 截断时 `break` 并返回**部分 body**；`MAX_BODY = 8 MiB` 是死常量（实际全走 `MAX_AGENT_BODY = 4 MiB`）。反代在后时被 nginx 归一化，风险低；直连暴露时是与前置代理的解析差异面（请求走私）。`web.py:27-28`、`web.py:345-375`
- 连接层同理：`timeout = 30` 只解决"单个连接不无限挂"，不解决"连接数无限"——所以真正的问题归到 D1。`web.py:303`、`:501`

### 3.8 缺陷索引：`T`（同类坑，只需认知/提示） vs `D`（我们的，要修）

| ID | 缺陷 | 位置 | 严重度 | 可被谁触发 | 处理 |
|---|---|---|---|---|---|
| D1 | HTTP 线程无并发上限 + 未认证 scrypt 放大 | `web.py:495-501`、`security.py:21`、`auth.py:176` | 中（可用性） | 未认证，需公网/局域网暴露 | 修（§4-3） |
| D2 | PTY 白名单只看 `argv[0]` 且含 `env`/`python`/`bash`/`ssh`；子进程不降权 | `pty/session.py:43-45`、`:93-101`、`:148-163` | 中（纵深失效） | 需要 admin 会话或上层 API bug | 修（§4-5） |
| D3 | WS 握手框架层无 Origin 校验（仅 PTY 路由自己查） | `web.py:426-468`、`ws.py:169-204`、`api_pty.py:262-268` | 低-中（当前被 SameSite=Lax 挡住） | 未来新增 WS 路由 / 改 SameSite 时 | 修（§4-4） |
| D4 | 安装/更新取默认分支 HEAD，无 pin / 无签名 / 无 checksum | `install.sh:4`、`:875-881`、`:1330` | 中-高（供应链） | 上游仓库/账号被控、DNS/TLS 之外的链路 | 修（§4-1，最高优先） |
| D5 | systemd 加固只到 `ProtectSystem=full`；`ReadWritePaths` 开出 `/etc/profile.d` 等持久化面；无 `User=`/能力收敛 | `install.sh:1297-1319` | 中（放大 RCE 后果） | 任何代码执行之后 | 修（§4-6，M 成本） |
| D6 | 响应头值无 CRLF 校验（`Content-Disposition` 由数据拼装） | `web.py:117-118`、`api_system.py:507`、`:614` | 低（潜伏） | 未来引入用户可控头值 | 修（§4-9） |
| D7 | `/api/panels` 向任意已登录用户回显 mihomo/sing-box `secret`，无审计 | `api_panels.py:97-119`、`:259` | 低（单管理员） | 已登录用户 | 修（§4-2） |
| D8 | chunked / CL+TE / 短读的宽松解析 | `web.py:345-375` | 低 | 直连暴露 + 前置代理解析差异 | 修（§4-8） |
| T1 | 上游 xray `conf/<proto>.sh` `source <(curl …)` | 上游，仓库只记录 | 高（不可消除） | 上游下载源被控 | 提示（§4-12） |
| T2 | 上游脚本 exit code 不可信（sing-box `batch.sh`） | 上游 | 低 | — | 已用二次校验兜住 |
| T3 | ticket 走 URL query，会进反代日志 | `api_pty.py:206-210` | 低 | 有日志读取权的人 | 提示 / 可选改（§4-11） |
| T4 | 非浏览器客户端无 Origin 时放行 | `api_pty.py:379-425` | 低（有意取舍） | 本机进程 | 文档写明 |
| T5 | 无 CVE ≠ 安全（s-ui/marzban/hiddify 无公开记录） | — | 认知 | — | 持续观察 |

---

## 4. 缓解措施（按性价比排序）

| # | 措施 | 挡住什么 | 代价 | 备注 |
|---|---|---|---|---|
| 1 | 安装/更新固定 commit + 签名校验（`PIN` 文件 + `git checkout <sha>`；release 加 cosign/GPG） | 供应链 RCE（CVE-2025-29331 / CVE-2025-30066 类） | **S**（半天：脚本 + 文档） | 收益/成本最高；不改 Python 代码 |
| 2 | `/api/panels` 改 admin + 审计 + secret 按需 reveal | 凭据回显（CVE-2025-56499 类） | **S**（1 小时） | 同时给 `secret` 字段加 `redact` |
| 3 | HTTP 并发上限（信号量/每 IP 连接数）+ 登录端点限流（scrypt 前加令牌桶） | Slowloris / 线程耗尽 / 未认证 CPU 放大（D1） | **S-M**（半天，需压测） | `ThreadingHTTPServer` 加 `BoundedSemaphore(64)`，满了直接 503 |
| 4 | WS 握手统一 Origin 校验（移到 `ws.py:handshake`） | 未来 WS 路由的 CSWSH（D3） | **S**（2 小时） | 把 `_origin_allowed` 从 `api_pty` 提到 `auth`/`ws` |
| 5 | PTY 白名单收紧（去 `env`/`python`/`ssh`，拒绝 `-c`）+ 文案与实现对齐 | 防御纵深声明失真（D2） | **S**（2 小时） | 先改注释/文档也可，但建议直接改代码 |
| 6 | systemd 加固加档：`ProtectSystem=strict` + 精确 `ReadWritePaths`；`RestrictSUIDSGID=yes`、`LockPersonality=yes`、`UMask=0077` | RCE → 持久化（D5） | **M**（需要逐项验证内核写路径，`/etc/hysteria`、`/etc/profile.d` 都要显式列出） | 有回归风险，必须真机验证一遍建节点/卸载 |
| 7 | `tarfile` + `filter="data"` 替换外部 `tar -xzpf`，或在成员校验里拒 symlink/hardlink | 解包穿越（CVE-2007-4559 类） | **S** | 顺手把 `remote.py:73` 的 `extractall` 也加 filter |
| 8 | 请求体解析严格化：CL 与 TE 并存直接 400；chunked 必须 `0\r\n\r\n` 收尾；短读报错 | 请求走私/静默截断（D8） | **S-M** | 反代在后时风险低，但这是"协议正确性"问题 |
| 9 | 响应头值 CRLF 校验（`Response.send`） | 响应拆分（D6） | **S** | 一行断言 |
| 10 | 默认 `auth` 改 `"admin"`，只读端点显式 `"user"` | 未来多用户横向越权（CVE-2026-79316/79314 类） | **M-L**（152 条路由要逐条判定） | 现在只有 admin，属于"防未来" |
| 11 | PTY ticket 改走子协议/头，不进 URL；反代日志脱敏 `ticket=` | token 落日志 | **S** | 与 3.2 的可用性取舍一起评估 |
| 12 | 上游"远端下载"结构化告警（`impact.warnings`）+ 终端确认区强展示 | 上游 `source <(curl)` 风险（T） | **M** | 只能提示，不能消除 |

---

## 5. 我们做对了什么（对照同类产品的优势，别只列风险）

1. **会话与凭据模型是"服务端真相"**：opaque token + DB 存哈希 + 改密全量吊销 + `SameSite=Lax` + `HttpOnly`，直接对掉 x-ui 0.3.2 的会话不失效（CVE-2026-79317）；横向越权（CVE-2026-79314）在我们单管理员模型下没有资源归属面。（`auth.py:201-215`、`api_auth.py:140-143`）
2. **"会写文件的功能"都设了闸门**：备份恢复只认自产归档 + 元数据 + 成员校验（正面对掉 3x-ui CVE-2026-55477 任意文件写），高风险动作强制 `confirm=action_id` + 前置备份 + `impact` 影响预览；卸载明确不 `rm -rf` 未登记路径。（`builtins.py:352-392`、`api_pty.py:100-152`、`uninstall.py:22`）
3. **内核产物内容寻址 + "没有 digest 就拒绝安装"**：`sources.json` 的 commit/bytes/sha256 三方对齐，升级在缺 digest 时拒绝而不是"装作校验过"——比 3x-ui 的 `--no-check-certificate` 高一个档；且我们对 xray/mihomo/sing-box 的升级直接 409 而不是硬装。（`kctldist.py:225`、`:306-309`、`vendor/kctl/hysteria2/kctl.sh:114-128`）
4. **命令执行面干净**：零 `shell=True`/`os.system`，argv 数组 + 参数 schema + 显式注入测试，直接免疫 Cockpit CVE-2024-2947 那一类"文件名拼接"提权。（`tests/test_exec.py:51-52`）
5. **审计/脱敏/暴露面默认值是收紧的**：动作、终端、认证、拉取密钥全量落 `oplog`；`redact()` 对 `passw/secret/token/private/psk/auth` 等键脱敏；默认只监听 `127.0.0.1`，公网绑定必须显式 `--allow-public`；安装器把 `$DATA`/`$ETC` 设 700、`*.env` 与 `initial-admin` 设 600。（`util.py:99-105`、`config.py:67`、`install.sh:1333/1431/1652-1660`）

> 附：第 4 条里的 `tests/test_exec.py` 把 `$HOME; rm -rf /` 当**数据**断言，这个测试比大多数同类项目都硬。

---

## 6. 参考链接（抓取日期 2026-12-07，均为实际可访问）

**NVD / CVE 记录**

- https://www.cve.org/CVERecord?id=CVE-2025-29331 — 3x-ui < 2.5.3，更新链 `--no-check-certificate` → RCE（9.8）
- https://www.cve.org/CVERecord?id=CVE-2026-55477 — 3X-UI < 3.3.1，数据库导入任意文件写（7.2）
- https://www.cve.org/CVERecord?id=CVE-2026-79316 — x-ui 0.3.2，配置模板越权（7.6）
- https://www.cve.org/CVERecord?id=CVE-2026-79317 — x-ui 0.3.2，客户端 cookie 会话不失效（4.8）
- https://www.cve.org/CVERecord?id=CVE-2026-79314 — x-ui 0.3.2，横向越权（8.8）
- https://www.cve.org/CVERecord?id=CVE-2026-121450 — CFNext < 3.1.0，订阅 UUID=MD5(密码)（7.5）
- https://www.cve.org/CVERecord?id=CVE-2026-39912 — v2board/Xboard 登录链接泄露 token（9.1）
- https://www.cve.org/CVERecord?id=CVE-2026-37505 — v2board ORDER BY 注入（4.9）
- https://www.cve.org/CVERecord?id=CVE-2025-56499 — mihomo 1.19.11 external-controller 越权（6.5）
- https://www.cve.org/CVERecord?id=CVE-2021-34182 — ttyd 1.6.3 默认配置 RCE（9.8）
- https://www.cve.org/CVERecord?id=CVE-2026-49864 — wetty < 3.0.4 终端转义序列 → 注入按键（8.6）
- https://www.cve.org/CVERecord?id=CVE-2024-2947 — Cockpit 文件名命令注入（7.3）
- https://www.cve.org/CVERecord?id=CVE-2007-4559 — Python tarfile 解包穿越
- https://www.cve.org/CVERecord?id=CVE-2007-6750 — Slowloris（Apache，家族参照）
- https://www.cve.org/CVERecord?id=CVE-2025-30066 — tj-actions 可变 tag 被改写（供应链）
- NVD API 检索式（可复现）：
  `https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=3x-ui`
  `https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=v2board`
  `https://services.nvd.nist.gov/rest/json/cves/2.0?cveId=CVE-2026-55477`
  （s-ui / marzban / hiddify 关键词命中 0 条，见正文表格末行）

**上游公告（一手）**

- https://github.com/MHSanaei/3x-ui/security/advisories/GHSA-jm48-m3rr-9hgg
- https://github.com/MHSanaei/3x-ui/pull/2661
- https://github.com/SagerNet/sing-box/security/advisories/GHSA-r5hm-mp3j-285g
- https://github.com/butlerx/wetty/security/advisories/GHSA-p26j-h7wj-r568
- https://blog.gitguardian.com/compromised-tj-actions/

**官方文档 / 最佳实践**

- https://docs.python.org/3/library/http.server.html — 标准库 HTTP 服务器的安全边界（官方自述"仅实现基本安全检查，不建议直接对外"）
- https://docs.python.org/3/library/tarfile.html — 解包过滤器（`filter="data"`）
- https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html — `ProtectSystem=full|strict`、`ReadWritePaths` 语义
- https://www.sudo.ws/docs/man/sudoers.man/ — sudoers 通配符注意事项（本项目未使用 sudoers）
- https://github.com/tsl0922/ttyd — `-c/--credential`、`-H/--auth-header`、`-o/--once` 的终端鉴权设计
- https://cockpit-project.org/guide/latest/authentication — Cockpit 的 PAM 会话 + 反代鉴权边界
- https://owasp.org/www-project-web-security-testing-guide/latest/4-Web_Application_Security_Testing/11-Client-side_Testing/10-Testing_WebSockets — CSWSH / WS Origin 校验

**未确认事项（如实标注）**

- **NVD 记录状态**：`CVE-2025-29331` 为 `Analyzed`；`CVE-2026-55477`、`CVE-2026-79314/79316/79317` 在 NVD 为 `Deferred`（由 MITRE 发布、NVD 尚未分析）。版本边界与攻击描述来自 CVE 原始记录，引用时应按"公开报告"而非"厂商确认"对待。
- s-ui、marzban、hiddify 在 NVD / GHSA 中**未检索到公开 CVE**（2026-12-07）。这不等于安全，只说明没有编号记录；它们的 GitHub Issues 里偶有未编号的鉴权问题报告，本次未逐条核实。
- "Clash dashboard 认证绕过"未找到对应 CVE 编号：相关公开问题表现为 `external-controller` 未设 `secret` 直接监听 `0.0.0.0`（配置问题，非软件漏洞），本文按"部署误配"归类。
- mihomo CVE-2025-56499 的具体利用链描述来自 NVD 摘要，未独立复现。
- 所有"我们有同样形态吗"的结论都基于**只读静态阅读**，未做动态利用验证；`D*` 给的是触发前提，不是 PoC 结论。

