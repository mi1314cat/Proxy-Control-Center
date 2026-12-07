# 23 · 安装日志（install.sh 第一步就有日志，并进操作日志）

本文对应一个问题（用户原话）：

> "我希望这里面都有一个日志，你可以查到什么问题。因为如果我点了之后，我直观上看到的
> 东西可能与真正的问题不太一样，我的描述可能不太好。我知道我们现在有那个操作日志，
> 但我想知道的是：**从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面才会有？**"

## 0. 直接回答

**从 `install.sh` 第一步就开始记录**，不需要等 Web 起来：

| 层 | 何时开始 | 存在哪 | 依赖 Web 吗 |
| --- | --- | --- | --- |
| 文件层 | `install.sh` 运行的第一秒（`--mode server/client/update`） | 先 `/var/log/pcc-install/install-<UTC>.log`，装完搬到 `$PCC_DATA_DIR/logs/` | 不依赖 |
| DB 层 | 安装/更新**收尾时**由 `install.sh` 调 CLI 写一条 `oplog` | `oplog` 表，`kind=install|update` | 不依赖（CLI 直接写库） |
| Web 视图 | PCC 服务跑起来之后 | 运维中心 → 操作日志（来源=安装/更新）、安装日志标签页 | 只是"看"的入口 |

所以：**装完（哪怕装失败）日志就已经存在，进 Web 立刻能查到"这台机器什么时候、以什么
角色、装到哪一步、有没有失败"**；Web 只是查看/下载入口，不是日志的起点。

改造前的事实（先核实过）：

* `oplog` 表由服务端采集 `tasks` + `audit` 生成 → **只有 PCC 服务跑起来之后才有记录**；
* `install.sh` 是 shell，安装阶段（下载源码、写 systemd 单元、初始化 DB、kctl 分发）
  只有 stdout 和 systemd journal，**没有任何结构化日志**，装失败时更是只剩屏幕上的几十行。

---

## 1. 文件层：`install-<UTC>.log`

### 1.1 位置与命名

| 阶段 | 路径 |
| --- | --- |
| 安装/更新过程中 | `/var/log/pcc-install/install-<UTC>.log`（`PCC_INSTALL_LOG_DIR` 可覆盖） |
| 收尾（数据目录可用） | `$PCC_DATA_DIR/logs/install-<UTC>.log`，例如 `/var/lib/proxy-control-center/logs/install-20261207T153627Z.log` |

* 文件名里的时间戳是 **UTC**：`install-YYYYMMDDTHHMMSSZ.log`；日志标识（id）= 去掉 `.log`
  的文件名，例如 `install-20261207T153627Z`。
* 目录 `0700`、文件 `0600`（root only）：里面可能有内网地址、路径、错误原文。
* **安装/更新用同一个前缀** `install-*`：一是"这次运行"的语义相同（都是 install.sh 的一次
  执行），二是保留策略/列表只扫这一个 glob；是"安装"还是"更新"由日志里的 `mode` 字段区分。
* 数据目录写不出来时依次回退 `/tmp/pcc-install` → `/tmp`；**一个都写不出来**时安装继续，
  只是少一份文件（会在屏幕上明确说）。

### 1.2 行格式（**JSON Lines + 原样转录**）

每行两种形态，解析时按行首字符区分：

1. **结构化事件**：行首是 `{`，一行一个 JSON 对象：

   ```json
   {"ts":1796657790,"at":"2026-12-07T15:36:30Z","level":"info","mode":"update","role":"server",
    "event":"phase","step":"start_service","msg":"阶段结束：start_service",
    "detail":{"phase":"end","result":"ok","duration_ms":2140,"rc":0}}
   ```

   固定字段：`ts`（epoch 秒）、`at`（UTC ISO）、`level`（info|warn|error）、`mode`
   （install|update）、`role`（server|client，未定时为空）、`event`、`step`、`msg`、
   `detail`（对象，字段随事件而定）。

2. **其余行 = 原样控制台转录**：命令输出、python traceback、`journalctl` 摘录、`kctl`
   分发的人读输出……一个字符都不改。**装失败时的错误原文就在这里**。

事件类型（`event` 取值，契约）：

| event | 何时 | detail 关键字段 |
| --- | --- | --- |
| `begin` | 日志开始（第一步） | `mode` `version` `pid` `argv` `script` `distro` `kernel` `arch` `python` `hostname` `cores` `mem_mb` `started_at` |
| `phase` | 每个阶段开始/结束各一条 | `phase=start|end`、`end` 时带 `duration_ms` `result` `rc` |
| `context` | 角色/绑定确定后 | `role` `version` `commit` `bind` `bind_scope` `entry_url` `unit` `data_dir` `etc_dir` `root` `mode` `src` |
| `kctl` | 四核分发逐核一行 | `project` `result` `dest` `role` |
| `hint` | 失败时的排障建议 | `unit` `port` |
| `seed` | 写 oplog 前/后 | `log` `result` `role` |
| `done` | 正常收尾 | `exit_code=0` `entry_url` `role` `unit` `result` |
| `abort` | 失败/被中断收尾 | `exit_code` `failed_step` `last_step` `reason` |

阶段（`step`）取值：`bind`、`source`、`prepare_dirs`、`port`、`backup_config`、`copy_files`、
`build_info`、`tls`、`write_env`、`render_unit`、`start_service`、`bootstrap_admin`、
`kctl_distribute`、`install_info`、`summary`。

### 1.3 失败也一定有日志

`install.sh` 里 `install_log_begin` 会注册 `trap install_log_on_exit EXIT`：

* 任何 `die`（退出码非 0）→ trap 里补一条 `abort` 事件（退出码 + 失败步骤 + 错误原文），
  再写 5 条 `hint`（可复制的排障命令），然后才写 oplog、关日志、搬文件；
* `--mode update` 失败同样走这条路径（`source=update` 的记录 `result=failed`）。
* 代价：只有 `install_log_begin` **之前**的失败（参数解析、`need_root`、`detect_os`）没有
  日志文件 —— 那时候还没开始装东西，屏幕上也会打印原因。

**密码不进日志**：初始密码/重设的新密码走 `say_secret()`，直接写安装开始时保存的原始
终端 fd（`3`），绕过 `tee`；命令行里的 `--admin-pass XXX` 在写 `argv` 前也会被掩码成
`--admin-pass ***`。下载链路另外再脱敏一遍（见 §3）。

---

## 2. DB 层：装完立刻并进 `oplog`

### 2.1 CLI 入口

```bash
# install.sh 收尾时自己会调（cd $ROOT && PYTHONPATH=$ROOT/server）
python3 -m pcc.oplog seed --file /var/lib/proxy-control-center/logs/install-<UTC>.log \
    --role server --mode install|update --result ok|failed --exit-code 0|1 \
    --data-dir /var/lib/proxy-control-center --log-path <收尾后的最终路径>

# 运维侧同一套能力（Web 挂了也能查）：proxyctl oplog <seed|list|show|prune>
proxyctl oplog seed --file <log> --role server --mode install --result ok --exit-code 0
proxyctl oplog list [--limit N] [--json]
proxyctl oplog show <id> [--max-bytes N]
proxyctl oplog prune [--keep N]
```

`seed` 的语义：

* **幂等**：`ref = install:<日志id>`（`oplog.ref` 唯一索引），重复跑不写重复行；
* **DB 不存在就跳过**（退出码 3，不建空库）：首次安装如果 DB 还没初始化，日志文件仍然
  完整，下一次安装/更新会再写；
* 先试已安装根（`$ROOT/server`），失败再试源码目录（`$SRC_DIR/server`）—— 更新自很旧的
  版本时，已安装的那份 pcc 还没有 `seed` 子命令，靠这一步兜底。

### 2.2 写进 `oplog` 的字段

一条记录 = 一次安装或更新。列用既有表结构（**不改 `db.py`**）：

| 列 | 值 |
| --- | --- |
| `kind` | `install` / `update` —— 即页面上的「来源」（`?source=install|update`） |
| `ref` | `install:<日志id>`（幂等键） |
| `ts` | 本次运行的开始时间 |
| `action` | `install.run` / `update.run` |
| `role` | `server` / `client` |
| `result` | `ok` / `failed` |
| `error_head` | 失败原因（abort 的 msg + 日志尾部，已脱敏、截断） |
| `duration_ms` | 总耗时 |
| `params` | 摘要 JSON（见下） |
| `detail` | 一行人读摘要（列表里显示） |

`params` 里固定的字段（**每个安装/更新记录都必须有**）：

| key | 含义 |
| --- | --- |
| `role` `version` `commit` | 角色 / 版本 / 提交（`--src` 不是 git 仓库时保留旧 BUILD_INFO 里的 commit） |
| `bind` `bind_scope` `entry_url` | 监听地址 / 暴露面（loopback|lan|public）/ 给用户敲的入口 |
| `kctl` | 四核分发结果，**一核一行**：`{project, result, dest, message}` |
| `failed_step` | 失败步骤（成功时为空字符串） |
| `log_path` | 完整日志的**最终**路径（`$DATA/logs/...`） |
| `log_file` | 本条摘要实际解析的那份文件（首次安装时读取发生在搬移之前，两者可能不同） |
| `steps` | 每个阶段的 `{step, result, duration_ms}` |
| `system` | 发行版/内核/架构/python/CPU/内存/hostname |
| `exit_code` `result` `started_at` `finished_at` `duration_ms` | 最终状态 |

`kctl` 的 `result` 取值来自 `kctldist.status()`：`uptodate`（已是最新）、`missing`
（该装但没装）、`not-installed`（目录不存在=内核没装）、`stale`（落后于发布版）等 ——
即"到底下发到哪几个内核了"，不再靠猜。

---

## 3. 接口与页面（只读）

| 接口 | 作用 |
| --- | --- |
| `GET /api/oplog?source=op|install|update` | 操作日志列表增加「来源」筛选。`op` = 面板操作（任务+审计）；`install`/`update` = 安装日志记录。**未知来源返回空集**，不会"看起来筛住了其实是全部" |
| `GET /api/oplog/install-logs?limit=N` | 历史安装/更新日志**文件**列表（新→旧，默认 50、上限 200）：id / 时间 / 结果 / 模式 / 角色 / 版本 / 失败步骤 / 大小 / 下载地址 |
| `GET /api/oplog/install-logs/<id>` | 返回原文（**上限 1 MiB**，超出 `truncated=true` 并用 `note` 标注）；返回前整体过 `sanitize_text`（密码/token/私钥），读取动作写一条审计 |

页面（运维中心）：

* **操作日志** 标签页：新增「来源：全部 / 操作 / 安装 / 更新」下拉；安装/更新行带徽标，
  展开后显示角色、版本、commit、监听、失败步骤、退出码、`kctl` 四核、阶段耗时、
  完整日志路径和「下载完整安装日志」按钮。
* **安装日志** 标签页（新）：列历史日志文件 + 摘要，点一行看原文（1 MiB 截断会有提示），
  右下角可直接下载。

---

## 4. 保留策略

* 安装日志文件：**单独保留最近 20 份**（`INSTALL_LOG_KEEP=20`），超出按 mtime 从旧到新删；
* 同时跟随既有 oplog 保留设置的天数（`oplog.retention_days`，0=永久）——清理时只删**文件**，
  绝不删 `oplog` 行（行由操作日志自己的保留策略管）；
* **最新一份永不删**（可能就是正在写的那份）；
* 只匹配 `install-*.log`，不碰数据目录里的其它文件。

触发点：`seed` 之后立刻执行一次；`GET /api/oplog/install-logs` 读列表时顺带执行（懒清理）。

---

## 5. RN 实测（2026-12-07，服务端 / `pcc-server`）

证据在 `/tmp/install-log/rn/`（本地），源包在机器上 `/tmp/pcc-src`。

```bash
# 0) 先备份（RFC：/opt + /etc + 数据目录）
tar czf /root/pcc-backup/pre-installlog-20261207T153552Z.tar.gz \
    -C / opt/proxy-control-center etc/proxy-control-center var/lib/proxy-control-center

# 1) 真实更新（--src 指向本仓库工作区快照）
bash install.sh --mode update --src /tmp/pcc-src --yes --no-interactive   # EXIT=0
```

结果：

* 生成 `/var/log/pcc-install/install-20261207T153627Z.log`，收尾搬到
  `/var/lib/proxy-control-center/logs/install-20261207T153627Z.log`（6574 字节，0600）；
* 结构化事件计数：`begin 1 / context 1 / phase 14 / kctl 4 / done 1 / seed 2`，
  另有原样转录（`kctl xray 跳过: 安装目录不存在…` 等四行）；
* `oplog` 出现 `update:install-20261207T153627Z`，`result=ok`，`params` 里
  `role=server` `version=0.2.0` `bind_scope=public` `entry_url=http://…:8788`
  `kctl` 四核（本机四个内核都没装，故全 `not-installed`）`log_path=$DATA/logs/…`；
* `GET /api/oplog?source=update` → `200`，1 条；
* `GET /api/oplog/install-logs` → `200`，`count=2`（含下面那条失败记录），`keep=20`；
* `GET /api/oplog/install-logs/install-20261207T153627Z` → `200`，`bytes=6574`，
  `truncated=false`，`note=完整原文（已脱敏…）`。

**失败场景**（故意让 `resolve_bind` 拒绝，不触碰已有安装）：

```bash
PCC_BIND=0.0.0.0 bash install.sh --mode server --no-interactive --src /tmp/pcc-src   # EXIT=1
```

* 仍然生成日志并搬到 `$DATA/logs/install-20261207T153741Z.log`（7205 字节）；
* 日志里有 `phase bind result=failed duration_ms=60`、`abort exit_code=1 failed_step=bind
  reason=…`，以及 5 条 `hint`（`--mode diag` / `systemctl status` / `journalctl` /
  `ss -lntp | grep :8788` / `proxyctl admin show-initial`）；
* `oplog` 出现 `install:install-20261207T153741Z`，`result=failed`，`failed_step=bind`，
  `error_head` 就是拒绝安装的原因原文；
* `GET /api/oplog?source=install` → `200`，1 条，`failed_step=bind`。

**恢复现场**：验收用的临时 admin（`zz-installlog-check`，验证 `must_change_password`
闸门下的只读接口）已连同会话删除；故意制造的失败记录（`oplog` 行 + 该日志文件）已删除；
`pcc-server` 仍 `active`；文件级备份仍在 `/root/pcc-backup/pre-installlog-20261207T153552Z.tar.gz`。

> 说明：RN 这次 `--src` 是打包目录（没有 `.git`），所以该条记录的 `commit` 为空
> （旧 BUILD_INFO 也没有 commit）。正常 `git clone` 流程下 commit 会写进 `begin/context`
> 与 `oplog`（本地脚本测试与 harness 已覆盖 `commit=573a2b2` 的情况）。

---

## 6. 未验证 / 已知限制

1. **Web 页面未在浏览器里点过**：`Operations.tsx` 的「来源」筛选与「安装日志」标签页已通过
   `tsc -b` 类型检查，但本轮的 `web/dist` 由另一个代理在改，**没有重建**；需要谁发版谁
   重新 `pnpm build` 后才能在浏览器看到（接口已实测）。
2. **没有做真正的首次安装**（RN 上已有安装，第一次装会把数据目录重建）：首次安装时日志
   从 `/var/log/pcc-install` 搬到 `$DATA/logs` 的路径由本地脚本测试覆盖，RN 上验证的是
   更新路径与"失败也搬过去"。
3. `commit` 依赖 `BUILD_INFO`/`.git`：`--src` 指向非 git 目录且旧 BUILD_INFO 无 commit 时
   为空（如实为空，不编）。
4. 中断（Ctrl-C / SIGHUP）只保证 `EXIT` trap 覆盖到的场景；`SIGKILL` 下文件里只有已刷盘的
   部分（仍是完整行，不会半行）。

## 7. 回滚

```bash
# 1) 恢复安装现场（RN 实测前打的包）
tar xzf /root/pcc-backup/pre-installlog-20261207T153552Z.tar.gz -C /
systemctl restart pcc-server.service

# 2) 代码回滚（本轮提交）
git revert <本轮 commit>

# 3) 只清掉安装日志相关数据（可选）
rm -rf /var/lib/proxy-control-center/logs/install-*.log      # 只删文件
sqlite3 /var/lib/proxy-control-center/pcc.db \
  "DELETE FROM oplog WHERE kind IN ('install','update')"     # 只删安装/更新记录
```

数据库无需结构回滚：本轮**没有改表结构**（复用 `oplog.kind` 承载来源），旧代码只会忽略
`kind=install|update` 的行（`sync` 只写 task/audit，`prune` 按保留策略照常清理）。
