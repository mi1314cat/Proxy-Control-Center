# 终端能看密码，Web 为什么不能

> 用户原话："我发现一个问题：我无法查看账户密码。就算改了密码，我也可以查看。
> 我已经到终端了，这里理论上是不需要保密的。在终端这边就没有这种保密说法。"

## 1. 问题是什么

数据库里只有 `scrypt` 哈希（`users.password`），**没有明文**。旧行为：

* 安装时把初始密码写进 `<etc_dir>/initial-admin`（`0600`），首次登录强制改密；
* 改密成功 → `initial-admin` 被销毁 → 从此**任何地方都拿不回明文**；
* 终端菜单 `[4] → [2]`「查看初始用户名与密码」只剩一句
  「初始密码已不可查（initial-admin 已销毁）」。

对"忘了密码、又还没到必须重置"的人来说这是死胡同：明明是本机 root，却看不到
自己刚设过的密码。

## 2. 现在的行为

| 位置 | 能看到密码吗 |
|---|---|
| SSH / 终端菜单 `[4] → [2]` | **能**（root） |
| `proxyctl admin password show` | **能**（要求 `os.geteuid() == 0`） |
| Web 面板 / `/api/**` / MCP | **永远不能**，也没有这个入口 |
| 数据库 `users.password` | 只有哈希（不变） |

实现：`server/pcc/pwrecovery.py`。

* 文件：`<data_dir>/admin.recovery`（默认 `/var/lib/proxy-control-center/admin.recovery`）
* 权限：`0600`，属主 `root`（写临时文件 → `chmod` → `chown` → `os.replace` 原子替换）
* 内容：`{"username": "...", "password": "...", "source": "install|cli|terminal|web",
  "updated_at": <unix ts>}`，只保留**最近一次**设置的密码
* 写入点（任何"设置新密码"的地方都会覆盖写）：
  1. 安装初始化：`server/main.py init …`（`source=install`）
  2. `proxyctl admin reset-password` / `change-password`（`source=cli`）
  3. 终端菜单 `[4] → [3]` 重置密码（`--source terminal`）
  4. Web 改密 `POST /api/me/password`（`source=web`）
* 记录失败（只读目录、磁盘满）**不影响改密本身**：记录只是便利功能。

## 3. 怎么查看

```bash
sudo proxyctl admin password show     # 用户名 / 密码 / 最近设置时间 / 来源 / 文件权限
sudo proxyctl admin password status   # 只报开关与文件状态，不打印密码
```

菜单：`proxyctl` → `[4] 账户与密码` → `[2] 查看用户名与密码（仅终端可见）`

输出示例（示意，不是真实凭据）：

```
── 最近一次设置的管理员密码（终端专查）──
  用户名     : admin
  密码       : <你最近一次设置的密码>
  最近设置   : 2026-12-10 18:36:12
  来源       : 终端菜单
  文件       : /var/lib/proxy-control-center/admin.recovery（600，属主 root）
  提示       : 仅 root 可见，Web 端永不显示；若你觉得不安全，用 [3] 重置或删掉该文件。
```

非 root 调用 `proxyctl admin password show` 直接拒绝（`[pcc] must run as root`，
退出码 1），且**在读数据库之前**就拒绝。

## 4. 怎么关掉

设置项 `admin.password_recovery`（`settings` 表，**默认开**）。关掉后：

1. 立刻删除已有的 `admin.recovery`；
2. 之后任何改密都不再写这个文件；
3. `password show` 报「已关闭 / 未开启或已删除」。

```bash
sudo proxyctl admin password forget   # 关闭 + 删除（终端菜单 [4] → [5] 同效）
sudo proxyctl admin password enable   # 重新打开（下次改密时再写副本）
```

也可以直接删文件（`rm /var/lib/proxy-control-center/admin.recovery`）：删掉只是
让"当前这份"消失，开关仍开着，下次改密会重新写。

## 5. 威胁模型：这不是新增攻击面

**root 本来就能拿到一切。** 能读 `/etc/shadow`、能 `gdb`/`/proc/<pid>/mem` 读进程
内存、能替换 `python3` 二进制、能直接改数据库里的哈希。因此"root 能在终端看到
密码"没有扩大攻击面，它只是把一个 root 早已具备的能力变成**可用、可预期**的
便利功能——省掉"忘了密码只能重置、重置就要吊销所有会话"的代价。

真正的边界在下面三处，本设计都保留了：

1. **非 root 进程读不到。** `0600` + 属主 root：机器被非 root 账号或非 root 的
   服务（例如某个跑在低权限用户下的被控进程）入侵时，这个文件仍然是一道边界。
   它同时也是"数据目录权限别放松"的提醒：如果 `data_dir` 被改成世界可读，
   这个文件的实际保护就只剩文件权限本身。
2. **网络侧零暴露。** `pwrecovery` 只被 CLI（`server/main.py admin`）与
   `AuthManager`（改密时写入）调用；`api_*` / `mcp*` 不 import 它，HTTP 响应里
   没有任何字段带明文。回归测试逐个遍历 `/api/auth/*`、`/api/settings`、
   `/api/system/*` 的响应体，断言不含测试口令
   （`tests/test_admin_password_recovery.py`）。
3. **用户可关闭。** 不想留这份便利就 `password forget`：文件删除、开关落库为
   `off`，回到旧语义（谁都拿不回明文，忘了就 reset）。

需要额外知道的：

* `data_dir` 的备份（`proxyctl backup` / 手工 tar）会把这个文件一起带走；
  备份归档应按"含敏感信息"管理。
* 这个文件只记**最近一次**设置的密码。用旧密码的会话会在改密时被全部吊销
  （`AuthManager.set_password` 删除该用户全部会话），不存在"文件里是旧密码、
  库里是新密码"的漂移。
* 它记录的是**管理员**的密码；非管理员账号改密不写这份文件（避免覆盖掉真正
  需要被找回的那一个）。
