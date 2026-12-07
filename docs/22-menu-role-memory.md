# 22. 菜单状态感知 + 角色记忆 + 真实访问方式

> 用户反馈（本轮唯一目标）：
> 1. 「我更新的时候居然还要选择角色？我已经安装了服务端，那它应该知道。」
> 2. 「这种选择我更喜欢用 1 和 2 来选择，而不是让我打一大堆。」
> 3. 「希望进来的一瞬间，它就有一个很好的分流。」
> 参考风格：用户自己的 sing-box 项目（sb 项目）终端面板 —— 简洁、状态先行、数字选择。

## 1. 角色记忆：不新增元数据，从安装事实推断

已安装角色**只从安装本身已经留下的三类事实**推断（不写新的 `role` 标记文件，
避免出现"元数据说是 A、实际装的是 B"的第二真源）：

| # | 来源 | 具体路径 | 读取内容 |
|---|---|---|---|
| 1 | systemd 单元 | `/etc/systemd/system/pcc-server.service`、`pcc-client.service` | 文件是否存在 |
| 2 | 安装根 | `/opt/proxy-control-center{,-client}/BUILD_INFO` | `role=` |
| 3 | 环境文件 | `/etc/proxy-control-center{,-client}/{server,client}.env` | `PCC_ROLE=` |

判定（`pcc_detect_role`）：

| 结果 | 条件 | 菜单 |
|---|---|---|
| `installed` | 来源唯一且该角色单元存在 | 已安装菜单（第一项「进入我的面板」） |
| `stale` | 来源唯一但单元不在（卸载保留了数据） | 未安装菜单 + 「检测到残留配置」提示 |
| `conflict` | 来源之间给出**不同角色**（或 `role=` 值不可识别） | 冲突菜单：列出证据，用 1/2 选一次 |
| `absent` | 三类事实都没有 | 未安装菜单（安装分流） |

**冲突时绝不按优先级猜**（猜错的代价是"更新/卸载到错角色"）：把每个来源和路径
原样列出来，让用户用数字选。选完只在**本次会话**内生效（`ROLE_OVERRIDE`）。

显式覆盖（仍然是显式那句，而不是每次都要说）：

```bash
bash install.sh --mode update --role server     # 兼容脚本/文档，仍然可用
proxyctl --role client admin status             # proxyctl 侧
PCC_CTL_ROLE=client proxyctl web                # 环境变量
```

菜单里的「角色设置」= 同一件事的交互版：手动指定服务端/客户端，或恢复自动检测。

## 2. 两种菜单（按本机状态动态生成、全数字）

未安装（第一次进来 —— 直接进入安装分流）：

```
 本机状态：未安装 PCC
   [1] 安装服务端（Server）—— 管理端
   [2] 安装客户端（Client）—— 被管理端
   [3] 系统诊断
   [4] 系统状态

   [0] 退出
```

已安装（进来就是运维，第一项直接是面板）：

```
 本机状态：服务端（Server）· v0.2.0 · http://127.0.0.1:8788 · 运行中 · 内核 4 个
   [1] 进入我的面板
   [2] 更新 PCC
   [3] 管理内核（4 个已装）
   [4] 账户与密码
   [5] Web 端口管理
   [6] 运行日志
   [7] 系统诊断
   [8] 卸载
   [9] 角色设置（自动检测 → 服务端（Server））

   [0] 退出
```

- **状态行是真实数据**：版本来自 `BUILD_INFO`/`install-info`，地址来自
  `server.env`/`client.env`，运行态来自 `systemctl is-active`，内核数来自
  manifest 登记的 `install_dir` 是否真实存在（没装就显示
  `管理内核（0 个已装 —— 去 Web 部署）`）。
- **数字选择**：所有菜单/子菜单用 `[N]`，`0` 退出或返回；`read_choice` 会校验范围
  （非数字或超范围最多重问 3 次）。只有端口、密码、路径这类**必须填具体值**的
  场景才手输。确认框也从 `[y/N]` 改成 `[1] 是 / [2] 否（默认）`。
- **子流程不再问角色**：更新/卸载/端口/账户/诊断/日志的标题行显示
  `正在操作：服务端（Server）（更新；角色来自本机检测，不再询问）`。
- `proxyctl` 是另一份菜单实现，口径完全一致（检测函数同名、同样的冲突处理、
  同样的事件状态行），只是多出重启/备份两项。

## 3. 「进入我的面板」给真能用的地址

数据源：`server.env` / `client.env` 的 `PCC_BIND`、`PCC_PORT`、`PCC_BIND_SCOPE`
（`PCC_TLS_CERT` 决定 scheme），运行态来自 `systemctl is-active`。

| 绑定 | 输出 |
|---|---|
| 仅回环 | `本机地址 : http://127.0.0.1:8788`<br>`ssh -N -L 8788:127.0.0.1:8788 root@<服务器IP或域名>` |
| 局域网 | `局域网地址 : http://192.168.x.x:8788`（同网直连；跨网提示隧道/反代） |
| 公网 | `公网地址 : http://<公网IP或域名>:8788` + TLS/反代提醒 |

- 隧道命令里的 `<服务器IP或域名>` 可用 `PCC_ACCESS_HOST=...` 覆盖（例如域名）。
- `PCC_BIND_SCOPE` 优先于从地址反推（安装时已经算好并写进 env）。
- 初始密码未改时，报告尾部附 `proxyctl admin show-initial` 提示。

## 4. 验证

- `bash -n install.sh` / `bash -n proxyctl`。
- 全量单测：`python3 -m unittest discover -s tests` → **1799 项全绿**（基线 1728，
  +71）。新增 `tests/test_role_detect.py`（33 项：四来源、冲突、覆盖、分发）与
  `tests/test_menu_state.py`（32 项：两种菜单全文、数字校验、状态行、三种绑定文案、
  「更新不再问角色」），重写 `tests/test_install_menu.py` 的菜单结构断言（26 项）。
- RN 实测（真实主机只读 + mount namespace 沙箱，不覆盖在用面板）：
  - 真实已装服务端 → 菜单状态行 `服务端（Server）· v0.2.0 · http://127.0.0.1:8788 · 运行中 · 内核 0 个`；
  - 沙箱里旧 `install.sh` 选 4 更新 → 仍出现 `更新哪个角色？[server/client]:`；
  - 沙箱里新 `install.sh` 选 2 更新 → 直接 `正在操作：服务端（Server）` 并完成，无角色提问；
  - 空沙箱（模拟未安装）→ 另一套 4 项菜单。
  - 测试后真实面板：`active`、`/api/health` 200、`BUILD_INFO` commit 仍是安装时版本
    （未被覆盖）。

## 5. 回滚

本轮只改了两个 shell 入口 + 文档 + 测试，没有数据库/Web 代码变更：

```bash
git revert <本轮 commit>          # 或
git checkout <本轮 commit>~1 -- install.sh proxyctl
```

回滚后旧菜单/旧 `--mode update --role` 交互原样恢复；已安装实例的
`BUILD_INFO`/`server.env` 不含本轮新增的元数据（本来就没有新增），无需数据迁移。
