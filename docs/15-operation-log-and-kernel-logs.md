# 15 · 操作日志 / 内核日志 / 局域网入口来源（PCC 2.1）

本文对应三件用户诉求（原话见各节）。结论、证据、未做/未验证项都写在这里；
真机输出原文在 `/tmp/oplog/`（RN：`rn_*.txt`，CC：`cc_*.txt`）。

改动范围（只碰这些文件）：

| 文件 | 作用 |
| --- | --- |
| `server/pcc/oplog.py`（新） | 操作日志采集/查询/导出/保留策略 + 内核日志读取编排与**清空**动作 |
| `server/pcc/db.py` | 只加 `oplog` 表 + 索引，`SCHEMA_VERSION` 4 → 5 |
| `server/pcc/readers.py` | 只加只读解析：`ss` 监听、journald、文件尾、日志来源盘点、轮转检测 |
| `server/pcc/lan.py` | 端口来源改成「真实监听优先 + 配置兜底 + 未安装如实说」 |
| `server/pcc/api_system.py` | 新接口：`/api/oplog*`、`/api/kernels/logs*`、`/api/kernels/lan` |
| `web/src/pages/Operations.tsx` | 运维中心四个标签页：任务 / 操作日志 / 内核日志 / 局域网入口 |
| `web/src/pages/Settings.tsx` | 「日志保留」卡片：天数 / 最大行数 / 错误单独保留 / 占用估算 / 立即清理 |
| `tests/test_oplog.py`、`tests/test_kernel_logs.py`、`tests/test_lan_live.py`（新） | 新增回归测试 |

未改动：`KernelWorkspace.tsx`、`KernelInstall.tsx`、`hy2.py`、`api_hy2.py`、`prefs.py`、
`api_prefs.py`、`AuthScene.tsx`、`Login.tsx`（其它代理在改），以及 `main.py` / `role.py`
（新接口全部挂在既有的 `api_system.register` 上，不需要改装配）。

---

## A. 操作日志 + 保留策略

### A.1 先核实：现有 `activity.py` 记了什么

`activity.collect()` 是**首页时间线聚合器**，它不落自己的记录，只把两张表实时合并：

* `tasks`：`action` / `title` / `created_by` / `state` / `error` / `created_at` / `ended_at`
  —— 有"谁、什么动作、结果、错误"，但**没有**"哪个内核的耗时、脱敏参数摘要、错误前 N 行"
  的独立快照；`params` 里可能有密码/token（原样 JSON）。
* `audit`：`actor` / `action` / `target` / `result` / `detail`（写入时过 `util.redact`）
  —— 有登录、配置读取、节点删除等；但 `audit` 是**安全追溯账本**，不能按保留策略删。

缺口正好是用户要的三样：**可筛选的独立记录**、**可控的保留策略**、**脱敏后的参数/错误原文**。

### A.2 新增 `oplog` 表（`db.py`，v5）

一行 = 人 / 时间 / 内核 / 动作 / 阶段 / 参数摘要（脱敏）/ 结果 / 错误原文前 N 行 / 耗时：

```sql
CREATE TABLE oplog (
  id, ts, kind(task|audit), ref, task_id, actor, host_id, project_id, role,
  action, phase(start|finish|point), params, result, error_head, duration_ms, ip, detail
);
CREATE UNIQUE INDEX idx_oplog_ref ON oplog(ref);   -- 幂等键，反复采集不写重
CREATE INDEX idx_oplog_ts / idx_oplog_proj / idx_oplog_result / idx_oplog_actor
```

`ref` 形如 `task:<id>:create` / `task:<id>:finish` / `audit:<id>`。采集器扫 `tasks` 与
`audit`（`audit` 走 id 水位线，避免十万行表每次全扫），因此**不需要改 hub.py 就能拿到
每一次任务的生命周期**。`task.create/task.finish` 这类审计行会被跳过，避免一条动作记两遍。

结果口径：`succeeded→ok`、`failed→failed`、`timeout→timeout`、`cancelled→cancelled`；
任务 `result` 里出现 `rolled_back` → `rollback`。

### A.3 脱敏（复用 `util.redact`，另补自由文本规则）

* 结构体：`util.redact` 按键名遮（`passw/secret/token/private/uuid/psk/auth…`），
  额外的字符串值再走 `sanitize_text()`。
* 自由文本（内核报错原文、命令行）：私钥整段 → `***PRIVATE-KEY***`；
  `scheme://user:pass@host` → `scheme://***:***@host`；`password=… / --password … /
  token abc123` → `***`；`Bearer xxx` → `***`；ANSI 颜色码剥掉。
* 错误原文**只留前 10 行**（上限 1500 字），参数摘要上限 400 字。

**真实数据验证**（RN，生产库副本，`/tmp/oplog/rn_verify3.txt`）：从生产库取出真实的
`users.password`、`subscriptions.token_hash/hint`、`shares.url`、`pull_keys.key_hash`，
逐条在"采集后的页面 JSON + CSV + JSON 导出"里搜索 —— **命中 0 条**。
构造的真实形状参数（password / token / uuid / 私钥 / 代理由 userinfo）入库后原值全部搜不到：

```
{"password":"********","token":"tk_l************5d4e","uuid":"550e****…0000",
 "private_key":"***PRIVATE-KEY***","proxy":"socks5://***:***@192.0.2.10:1080",
 "cmd":"hy2-panel-b.sh client --password ***", "port":31145}
```

### A.4 接口（全部在 `api_system.py`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/oplog?kernel=&action=&result=&actor=&q=&range=1h|6h|24h|7d|30d&since=&limit=&offset=` | 筛选 + 用户名搜索 + 分页，返回 `items/total/facets`；读之前先增量采集 |
| GET | `/api/oplog/export?format=csv|json&limit=2000&…同样筛选…` | 下载（`Content-Disposition: attachment`），内容同样脱敏，CSV 有注入防护 |
| GET | `/api/oplog/stats` | 行数/错误数/估算字节/数据库大小/上限估算，按内核与结果分布 |
| GET | `/api/oplog/settings` | 保留策略 + 当前占用（读：任何登录用户） |
| PUT | `/api/oplog/settings` | 保存保留策略（**仅管理员** + CSRF + 审计） |
| POST | `/api/oplog/prune` | `{dry_run:true|false}` 预览/执行清理（仅管理员 + 审计） |

### A.5 保留策略

默认 **7 天 / 5 万行 / 错误行 30 天 / 自动清理开**。设置页可选：

* 保留天数：`1 / 3 / 7 / 14 / 30 / 永久(0)`；
* 错误日志单独保留更久：`3 / 7 / 14 / 30 / 90 / 永久`，**不允许比普通日志短**（400 拒绝，不落库）；
* 最大行数：`0(不限)` 或 `1000~1000000`，超出就删最旧的；
* 自动清理开关：关掉后只有「立即清理」会删。

清理触发两条路：**写入时顺带清理**（`sync` 后按 `maybe_prune`，间隔 ≥1h，避免每次请求扫全表）
+ **懒启动的后台线程**（首次打开操作日志页时启动，`PCC_OPLOG_WORKER=0` 可关）。
清理只删 `oplog`，**绝不动 `tasks` / `audit`**（有测试钉住）。

### A.6 页面

「运维中心」→「操作日志」：内核/动作/结果/时间范围下拉（取值来自真实 `facets`）、
用户名搜索、关键字搜索、展开看参数摘要与错误原文、CSV/JSON 导出、当前占用与保留策略提示；
保留策略在「系统设置 → 日志」。

---

## B. 各内核的日志：来源盘点 / 读取 / 清空

用户原话：*"我这几个内核它们都有日志吗？就是我连接的日志。我们对这个日志有操作，比如清空等等。"*

### B.1 日志来源盘点表（RN 服务端 · 2026-12-07 实查）

| 内核 | 日志来源 | 大小 | 轮转 | 能否清空 |
| --- | --- | --- | --- | --- |
| mihomo | `mihomo.service` 的 `StandardOutput=append:/root/catmi/mihomo/mihomo.log` + `StandardError=append:.../error-mihomo.log` | 4 628 013 B + 498 816 B | **无**（`/etc/logrotate.d` 里没有任何 catmi 规则） | 能（先备份再 truncate） |
| sing-box | `journalctl -u sing-box.service`（单元没有 StandardOutput，走 journal） | 计入 journald 总量 | journald 管理 | 只能视图级清空 |
| xray | `journalctl -u xray.service` + `journalctl -u xrayls.service`；另 `00-base.json` 里 `log.access/error` → `/root/catmi/xray/log/*.log` | journal + access.log **39 996 043 B**、error.log 1 408 B | **无**（两个文件只涨不缩） | journal 视图级；文件可 truncate |
| hysteria2 | `journalctl -u hysteria-server.service` 及实例 `@hnode1401 / @hnode2113 / @rnhy2-1 / @rnhy2no`（yaml 里没有 `log.output`；协议是 UDP，`ss -lntp` 看不到） | 5 个单元，计入 journald 总量 | journald 管理 | 只能视图级清空 |
| journald 全局 | `journalctl --disk-usage` = **1.3 G**，`journald.conf` 只有 `[Journal]`（**没写 SystemMaxUse**） | 1.3 G | 无上限（只受磁盘比例约束） | `--vacuum-*` 是**全局**的，面板只给命令不执行 |

CC（客户端）实查差异：`journald` 是 `Storage=volatile` + `SystemMaxUse=20M`（16.4 M，重启即丢）；
`xray-client` 走 journal（`SyslogIdentifier=xray-client`）但真实访问日志在
`/opt/xray-browser-dialer/logs/access-normal.log`（**111 496 136 B，无轮转**）；
`mihomo-client` 走 append 文件（606 790 B / 0 B），**无轮转**；`sb-client` 走 journal；HY2 未安装。

### B.2 清空的语义（重要：不要骗人）

journald **没有"只清某个单元"的能力**：日志按时间分二进制文件，单元只是索引字段，
`--rotate` / `--vacuum-time` / `--vacuum-size` 一律对**整个 journal** 生效
（会连带删掉 sshd、fail2ban 的历史）。所以面板分两种做法：

* **文件日志**（单元 `append:` 或内核配置里的 `log.output`）：先在同目录备份
  `*.pcc-bak-<时间戳>`，再 `truncate(0)`。真正只影响这个文件。
* **journal 日志**：只做**视图级清空** —— 记 `cleared_at` 标记，此后读取命令带
  `--since @<ts>`，页面只显示标记之后的行；磁盘数据不动，响应里明确写
  `physical:false`、`reclaimed_bytes:0` 并给出正确做法（`SystemMaxUse` / 手动全局 vacuum）。
* 全局 vacuum 只做**只读预览**（`GET /api/kernels/logs/vacuum-preview`）：给命令、给影响面，
  **PCC 不执行**。

护栏：`POST /api/kernels/logs/{kernel}/clear` 需要 **admin + CSRF + 二次确认**
（`confirm` 必须等于来源 id 或 `CLEAR`/`清空`，否则 428）+ 每条都写 `audit`
（`kernellog.clear.file` / `kernellog.clear.journal` / `kernellog.clear.dry_run`）。
`dry_run:true` 只报告会做什么，不动文件（真机验证过生产 `access.log` 大小前后一致）。
来源路径不允许由请求参数指定：只能清 `readers.kernel_log_sources()` 盘点出来的那些来源。

### B.3 轮转建议（不擅自改生产配置）

* RN `mihomo.log`、`/root/catmi/xray/log/access.log`（38 MB）、CC
  `/opt/xray-browser-dialer/logs/access-normal.log`（111 MB）都没被 logrotate 管 →
  建议加一条 `logrotate`（`weekly / rotate 7 / copytruncate`，因为 mihomo 用 `O_APPEND`
  持续写，`copytruncate` 不需要重启内核），或把单元改成 `StandardOutput=journal` 交给
  journald 限额。
* RN 的 journald **建议显式设上限**：`/etc/systemd/journald.conf` 加
  `SystemMaxUse=500M` + `systemctl restart systemd-journald`。CC 已经设了 20M/volatile。
* 具体命令写在页面「journald 总占用」卡片里，PCC 不代改。

---

## C. 客户端局域网端口：为什么 HY2 和 X 看不到？

用户原话：*"SB 和 M 做得不错，我能看见局域网设备连接的端口，但 HY2 和 X 看不见；X 我到它
的专有面板上可以看见。**你是通过读它的客户端配置文件获取端口吗？**"*

### C.1 直接回答

**是的，以前只读配置文件，从不看真实监听。** 代码依据：`lan._COLLECT` 里的四个解析器
（`_hysteria_inbounds` / `_mihomo_inbounds` / `_json_inbounds`）都只走
`_conf_files()` → `egress.read_text()`；整个 `lan.py` 里没有 `ss`、没有 `/proc`。
所以"配置里没有 ⇒ 页面空白"，哪怕进程正在监听。

### C.2 X 为什么读不到（CC 实测根因）

CC 上（`/tmp/oplog/cc_lan_verify.txt` 第 0 节）：

```
xrayls.service ExecStart  : /root/catmi/xray/xrayls -confdir /root/catmi/xray/conf
xray-client.service       : /opt/xray-browser-dialer/scripts/run-xray.sh   ← 包装脚本，ExecStart 里没有 -config
xray-client MainPID cmdline: bash /opt/xray-browser-dialer/scripts/run-xray.sh
/root/catmi/xray/conf 内容: (空)
```

老逻辑按单元顺序探测 `xray-client → xrayls → xray → xray@`：`xray-client` 的 ExecStart 是
包装脚本，拿不到 `-config`（真配置在 `/opt/xray-browser-dialer/runtime/xray-client.json`，
由 `run-xray.sh` 里的 `exec xray run -config "$OUT"` 决定），于是轮到 **`xrayls.service`
的 `-confdir /root/catmi/xray/conf`** —— 那是个**空目录**；`_conf_files()` 返回空列表后，
更后面的"xbd runtime 目录"兜底根本没机会执行，页面就显示「没有找到 xray 配置」。
实际 `ss` 上 xray 正在 `192.0.2.178:1080/10809` 上监听。

顺带发现两个口径问题（都已修）：只凭目录存在就把内核判成"已安装"（HY2 在 CC 上
`/root/catmi/hy2_client` 不存在，却因为机器有 hysteria 二进制被判"已安装"）；
配置写 `0.0.0.0` 但进程其实只听回环时会显示"已开放"。

### C.3 现在的端口来源优先级

```
1) 真实监听  ss -lntp  →  只认"归属于本内核主单元"的进程（cgroup 精确匹配）
2) 配置文件  →  兜底，并明确标注"配置里有、但当前没有实测监听"
3) 都没有    →  installed=false + port_source="none" + 安装入口（只给入口，不执行安装）
```

归属判定（`readers.proc_owner`，必须能判定，否则宁可说"按配置显示"）：

1. 进程 cgroup 里**恰好**是该内核的单元（`sb-client.service` ≠ `sb-client-sub.service`）；
2. 进程 `exe` 落在内核安装目录/已知落点（**只看 exe，不看 cmdline** —— CC 上
   `python3 .../xbd-share.py` 的 cmdline 带安装目录，那是配置分发面板的 HTTP 口）；
3. 进程名匹配 + 该内核单元存在（测试/容器里没有单元时**不认领**任何监听）。

再加两条"别把控制口当代理口"的规则：

* 同一内核的**主单元优先**：CC 上还有 `/tmp` 里手工起的 xray/mihomo 实验实例，
  页面只显示主单元的端口，其余在 `listener_check.ignored` 里如实注明；
* 配置声明的**非代理端口**一律排除：xray `dokodemo-door`（18085，API）、
  sing-box `clash_api.external_controller`（19090）与 `dns/direct` 入站、
  mihomo `external-controller`（9090）与 `dns.listen`（1053）。

### C.4 真机输出（改造后）

CC（客户端，`/tmp/oplog/cc_lan_final.txt`）：

| 内核 | 主单元 | 排除的非代理口 | 页面显示 | 局域网 URL |
| --- | --- | --- | --- | --- |
| mihomo | mihomo-client.service | dns 1053；忽略 9090/27231/27232 | `*:7890 mixed` | `http/socks5://192.0.2.178:7890` |
| sing-box | sb-client.service | clash_api 19090 | `0.0.0.0:2080 mixed` | `http/socks5://192.0.2.178:2080` |
| xray | xray-client.service | api 18085；忽略 10889/10890/10998/10999 | `192.0.2.178:1080 socks5`、`192.0.2.178:10809 http`、`127.0.0.1:10808 http` | `socks5://192.0.2.178:1080`、`http://192.0.2.178:10809` |
| hysteria2 | （无单元/无目录/无监听） | — | 空 | 空（`installed=false`） |

RN（服务端，`/tmp/oplog/rn_lan_api.txt`）：`GET /api/kernels/lan` 返回
`applicable=false, entries=[]` + 一句说明。理由：服务端这些监听是**对外协议端口**
（RN 实测 mihomo `0.0.0.0:26039…`、xrayls `0.0.0.0:29859…`），把它们列成"给局域网设备
填的代理地址"会误导人；所以这一屏在服务端角色下**不列端口**，而不是列一堆看不懂的端口。

### C.5 HY2 未安装态

CC 实况：`/root/catmi/hy2_client` 不存在、`hysteria-client.service` 不存在、
有 `/usr/local/bin/hysteria`（二进制在 ≠ 客户端装好）。页面现在显示
「未安装」+ 安装提示 + 命令 `bash /root/catmi/hy2/hy2-panel-b.sh client` +
「去安装页」链接（`/cores/hysteria2`）——**PCC 只给入口，不执行安装**。

---

## D. 验证

* 后端：`python3 -m unittest discover -s tests` → 全部通过（新增 3 个测试文件，
  见下；总用例数只增不减）。
* 前端：`npx tsc --noEmit` 通过、`npm run build` 通过。
* 新增测试覆盖：
  * `tests/test_oplog.py`：表结构/唯一 ref、采集全字段、幂等、水位线、结果映射（含回滚）、
    脱敏（键名+自由文本+私钥+URL userinfo+CLI 参数）、错误原文前 N 行、筛选（内核/动作/
    结果/用户名/关键字/时间/分页/facets）、CSV/JSON 导出与注入防护、保留策略（到期/错误行
    单独保留/超行数/dry_run/关自动清理/永久）、设置校验不落库、清理不动 audit、统计；
  * `tests/test_kernel_logs.py`：`ss`/`journalctl`/`--disk-usage` 解析、文件尾读取与截断、
    来源盘点（append、journal 兜底、配置 log.output、轮转有/无）、真实 journal 读取、
    下载上限截断、清空（二次确认 428、未知来源 404、文件先备份再 truncate、dry_run 不变、
    journal 视图级 + 审计）、HTTP 层 admin 门控 403；
  * `tests/test_lan_live.py`：`ss` 解析、归属判定（cgroup 精确/安装路径/进程名+单元/
    python3 面板不认领/子串不算）、真实监听优先于配置、配置兜底标注、主单元优先、
    非代理口排除（xray api / sing-box clash_api / mihomo dns）、未安装态、角色边界。
* RN 真机（写入仅限 `/tmp`）：日志盘点/读取/下载、**dry_run 生产文件大小不变**、
  `/tmp` 副本的文件清空+备份、journal 视图级标记（`--since` 出现、占用不变）、
  脱敏"生产库真实凭据 0 命中"、生产库副本的操作日志采集（87 行）与 CSV 导出。
* CC 真机（**只读**，脚本经 stdin 执行、不落文件）：根因证据、`ss` 归属判定、
  四个内核最终显示结果、HY2 未安装态。

## E. 未验证 / 已知限制

* 没有在真实浏览器里点过页面（本机禁止起服务，RN/CC 的面板是生产实例不便重启）；
  页面只做了 `tsc` + `vite build` 与后端接口的真机调用。**UI 视觉未人工验收**。
* 没有真的清空过生产日志：文件清空只在 `/tmp` 副本上做；journal 只打了视图标记
  （`--vacuum` 一律未执行）。
* `journalctl --since @<epoch>` 的行为依赖 systemd 版本（RN/CC 实测可用）。
* 非 root 运行时 `ss -lntp` 拿不到进程归属 → 页面自动退回"配置文件兜底"（不会报错）。
* `oplog` 的后台线程默认 120s 一轮；进程不在时"到期清理"只能靠下次打开页面时触发。
* CC 上 `journalctl -u xray-client.service` 目前是空（`Storage=volatile` + 20M 上限，
  历史被挤掉了）；真正有用的访问日志在 xbd 的 111 MB 文件里（建议加轮转）。

## F. 回滚

```bash
cd /root/deepseek/pcc/proxy-control-center
git revert --no-edit <本提交>
# 数据库无需回滚：oplog 是新表，旧代码不读它；SCHEMA_VERSION 5 → 4 的旧代码
# 只会在 meta 里看到更大的数字（db.py 的迁移是"只增不减"语义，不会删列/删表）
```

若要回收 `oplog` 占的空间（回滚后仍留在库里）：
`sqlite3 /var/lib/.../pcc.db 'DROP TABLE oplog;'`（或保留不动，几 MB 级）。
