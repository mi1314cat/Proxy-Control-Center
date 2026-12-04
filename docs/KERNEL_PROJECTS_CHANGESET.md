# 四个生产内核项目的改动记录

> **本文件只存在于 PCC 仓库，不上传到四个内核项目。**
> 建立原因：这四个项目都是**正在生产使用**的，任何改动必须可追溯、可回滚。
>
> 记录时间：2026-12-04
> 记录人：PCC Lead（代理执行）
> 涉及仓库：`mi1314cat/{sing-box-core, mihomo--core, xray--core, hysteria2-core}`

---

## 一、总览

| 项目 | 提交 | 变更文件 | 行数 | 文件 sha256(前16) | 生产影响 |
|---|---|---|---|---|---|
| sing-box-core | `b20c374` | `+ kctl.sh` | 506 | `cfcdd199c070a7d5` | **无**（惰性新文件） |
| mihomo--core | `d08288f` | `+ kctl.sh` | 646 | `af5d91c75f837200` | **无** |
| xray--core | `ecdd6b7` | `+ kctl.sh` | 453 | `afa3f281708477ac` | **无** |
| hysteria2-core | `515dee0` | `+ kctl.sh` | 345 | `caf66924fd6c3432` | **无** |

**四个仓库合计：新增 4 个文件、1950 行，修改 0 个既有文件、删除 0 个文件。**

```
1 file changed, 506 insertions(+)   sing-box-core
1 file changed, 647 insertions(+)   mihomo--core
1 file changed, 453 insertions(+)   xray--core
1 file changed, 345 insertions(+)   hysteria2-core
```

推送性质：全部为**快进（fast-forward）**，未改写历史、未强制推送。

| 项目 | 推送区间 |
|---|---|
| sing-box-core | `6238572..b20c374` |
| mihomo--core | `661118a..d08288f` |
| xray--core | `a1d227d..ecdd6b7` |
| hysteria2-core | `c9fd256..515dee0` |

---

## 二、为什么改

四个项目的协议生成、配置管理、SSH 菜单已经稳定，PCC 需要能**通过参数直接调用它们**，而不是：
- 让用户进交互菜单手点；
- 或者由 PCC 自己写内核配置文件（那是把 PCC 变成第二个配置生成器，且已经在真机上把 sing-box 配置写坏过一次）。

因此给每个项目加一个**薄适配层** `kctl.sh`：只做参数解析 → 调本项目已有脚本/函数 → 输出 JSON。**不重新实现任何协议或配置逻辑。**

---

## 三、每个项目的具体改动

### 3.1 sing-box-core `b20c374`

**新增**：`kctl.sh`（506 行）

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 版本、能力声明、服务状态与节点数 |
| `client list` | 读 `nodes/` + `subscriptions.json` |
| `client import --url` | 走 **`SB_SUBS_PREFIX`** + `client.sh add`（非交互已验证） |
| `client remove --source-id` | 按前缀删 `node-<prefix>-*` + 更新台账 |
| `client apply` / `client check` | 调 `client.sh reload/check` |
| `server nodes` | 读 `config/*.json` 的 inbounds |
| `service start/stop/restart/status` | systemctl |

**已知限制（写进代码注释了）**
- `client import --file` **不提供**：sing-box 的前缀逻辑只在 `http(s)` 分支里，本地文件导入既不前缀也不登记台账 → 会产生"无法按来源删除"的节点，故返回 `UNSUPPORTED`。
- **未声明 `isolated: true`**：原生 sing-box JSON 导入时 tag 原样落地（见第五节）。

### 3.2 mihomo--core `d08288f`

**新增**：`kctl.sh`（646 行）

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 同上；`prefix` 字段指向已存在的 `M_TAG_PREFIX` |
| `client list` | 读 `subscriptions.json` + `providers/*.yaml` |
| `client import --url` | 走 `client.sh sub <url>` + `CLIENT_SUB_NAME` |
| `client remove --source-id` | `source client.sh` 后调 `subs_get/subs_del` + **补删 provider 文件**（`subs_del` 自己不删）+ `apply_change` |
| `client check` / `client apply` | `mihomo -t` / `apply_change` |
| `server nodes` | 读 `conf/config.d/*.yaml` |
| `service *` | systemctl |

**重要说明**
- **没有新增 `M_SERVER_NAME`**：项目里 `M_TAG_PREFIX`（`src/lib/env.sh:592`，默认 `M-`）已经能实现"节点名前缀"，不需要新造变量。
- `apply_change()` 会 `gen_config()` **全量重建 `config.yaml`** 并重启服务 —— 这是项目既有设计，`kctl` 只是调用它；对 `config.yaml` 的手工修改会被覆盖（已在代码注释与文档标注）。

### 3.3 xray--core `ecdd6b7`

**新增**：`kctl.sh`（453 行）

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 客户端优先用 `xbd status --json`（原生支持） |
| `client list` | 读 `runtime/subs.json`（每条含 **`nodes[]`** 文件列表） |
| `client import --url` | `xbd node sub <url>` |
| `client remove --source-id` | **按 `subs.json` 的 `nodes[]` 精确删文件**（不做前缀 glob，避免误删） |
| `client check` / `client apply` | `genconfig.py --validate-with` / `xbd apply` |
| `server nodes` | 优先 `conf/lib/nodes.py ... json`，缺失时**只读**解析 `conf/*.json` |
| `server node remove --id` | `conf/node.sh delete <tag>` |
| `server node create` | 返回 `UNSUPPORTED`（`conf/mknode.sh` 为纯交互） |

**适配时修掉的两个问题**
- 根目录判定原先要求 `conf/` + `bin/` 同时存在 → 部分安装没有 `bin/`，会误判"未安装"。已放宽为"有 `conf/` 或 `nodes/`"。
- 部分安装没有 `conf/lib/nodes.py` → 直接报错会让调用方误判能力缺失。已加只读兜底解析。

### 3.4 hysteria2-core `515dee0`

**新增**：`kctl.sh`（345 行，**只读**）

| 命令 | 说明 |
|---|---|
| `version` / `status` / `capabilities` | 服务状态 + `/etc/hysteria/*.yaml` 的 `listen`/`tls.sni` |
| `service status` | 只读查询 |
| 其余全部 | 返回 `UNSUPPORTED` + 原因 |

**没有改任何 HY2 脚本**：`hy2-panel-b.sh` 末尾是 `main "$@"` 且 `main()` 不读参数、无 `BASH_SOURCE` 守卫，**source 它会直接启动交互菜单**。所以适配层完全不 source 它，只用 systemctl + 读配置文件。

### 3.5 追加变更（2026-12-04 第二批次）

| 项目 | 提交 | 变更 | 性质 |
|---|---|---|---|
| mihomo--core | `e622980` | `kctl.sh` 能力判定收紧 + 目录默认值推导 | 修正误判 |
| xray--core | `c61cadf` | `kctl.sh` 能力判定收紧 | 修正误判 |

**问题**：原先只要"仓库里存在客户端脚本"就判定"客户端能力可用"。在**未安装客户端**的机器上，`capabilities` 仍会报 `client.import supported=true`，调用方据此走 CLI 会运行时失败。

**修复**
- mihomo：要求 `client.sh` **且** 客户端配置目录存在；并从客户端根推导 `CLI_CONF/CLI_PROVIDERS/CLI_NODES/CLI_SUBS/CLI_BIN` 默认值，保证"探测"与"执行"用的是同一套路径。
- xray：要求 `xbd` 二进制 **且** 客户端前缀目录含 `nodes/`。

**验证（双向）**
| 场景 | 结果 |
|---|---|
| 无客户端安装 | `supported=false`（两个项目） |
| 真实客户端布局 | `supported=true`（mihomo 用配置目录副本、xray 用既有客户端前缀） |
| 四家契约回归 | 全部 PASS（JSON 合法、未知命令=3、参数错误=2） |

**未声明 `isolated`（有意为之）**

多来源隔离虽然设计上成立（mihomo 按 provider 文件、xray 按 `subs.json` 的 `nodes[]`），但**真实客户端上的验证未通过**：

- mihomo：`client.sh sub` 在沙箱副本里返回成功，却**没有落盘任何 provider 文件**（假成功）。在该问题查清前声明 `isolated` 会误导调用方。
- xray：尚未做真实客户端的多来源导入/删除验证。

因此两个项目的 `capabilities` 里**不声明** `isolated`，PCC 继续走安全回退路径（片段 + 去重，或如实拒绝）。

---

## 四、生产安全性分析

| 风险点 | 结论 |
|---|---|
| 是否改动既有脚本/函数 | **否**。四个仓库各只有 1 个新增文件 |
| 是否被原有安装/运行流程引用 | **否**。`install.sh`、SSH 菜单、协议脚本都不引用 `kctl.sh` |
| 不调用它会不会有任何影响 | **不会**。它是惰性文件，不执行就零影响 |
| 是否改配置文件/服务单元 | **否**。只有被显式调用时才读配置；写操作仅在你主动调用对应命令时发生 |
| 是否改了证书/证书流程 | **否** |
| 权限要求 | 写操作需要 root（与项目原脚本一致），只读命令普通用户可跑 |

**一句话：不主动调用 `kctl.sh`，四个项目的行为与改动前完全一致。**

---

## 五、已知缺口（尚未做，需要决策）

### 5.1 sing-box 原生 JSON 导入不加前缀（**最重要**）

真机实测（CC，2026-12-04）：把我们的 sing-box 通道内容（原生 outbounds JSON）喂给 `client.sh add`，**tag 原样落地、不加前缀**。后果：

- 从第二台服务器导入的节点会与第一台同名 → 静默覆盖；
- 与 PCC 自己写的片段并存 → `duplicate outbound tag`，配置校验失败。

**当前处置**：PCC 侧只在内核**显式声明 `client.import.isolated = true`** 时才走 CLI；sing-box 未声明 → 继续走 PCC 的片段路径（已验证正确）。

**要彻底解决**需要改 sing-box 上游：让原生 JSON 分支也应用 `--prefix`（`to_sb.py` 已支持该参数，只是那条支路没走到）。**属于修改生产项目，未做，等你批准。**

### 5.2 mihomo / xray 尚未声明 `isolated: true`

这两个项目的隔离机制是**原生**的（mihomo 按 provider 文件、xray 按 `subs.json` 的 `nodes[]`），但还没有：
1. 在 `capabilities` 里声明 `isolated: true`；
2. 在真实客户端上做一次完整的多来源导入/删除验证。

做完这两步，PCC 才能把它们从"片段回退路径"切到 CLI 通道。

### 5.3 HY2 只提供只读

按产品决策，HY2 退出 PCC 的完整管理，只展示运行状态。不打算扩展。

---

## 六、回滚方式

每个项目都是单文件新增，回滚是最小操作：

```bash
# 方式一：revert 提交（推荐，保留历史）
cd /root/deepseek/kernel-projects
git -C sing-box-core revert b20c374 --no-edit
git -C mihomo--core  revert d08288f --no-edit
git -C xray--core    revert ecdd6b7 --no-edit
git -C hysteria2-core revert 515dee0 --no-edit

# 方式二：直接删文件后提交
git -C <项目> rm kctl.sh && git -C <项目> commit -m "chore: 移除 kctl.sh"

# 方式三：整仓库回到改动前（本地已有备份）
#   备份在 /root/deepseek/kernel-projects/_backup-20261204-182206/
#   bash _backup-.../RESTORE.sh
```

**回滚不需要重启任何服务**——`kctl.sh` 不被生产流程引用。

---

## 七、验证证据

| 项目 | 验证内容 | 结果 |
|---|---|---|
| 四家 | 统一契约回归（`capabilities`/`version` 合法 JSON；未知命令=3；参数错误=2） | **全部 PASS** |
| sing-box | RN 服务端真机：21 节点、`sing-box.service` active、版本 1.14.7 | 通过 |
| sing-box | RN 沙箱客户端：两来源 40 节点互不覆盖、幂等、按来源精确删除 | 通过 |
| mihomo | RN 沙箱：非交互导入生成 config.yaml + 注册订阅 + `mihomo -t` 通过 + 幂等 | 通过 |
| xray | RN 真机服务端：11 个节点（fallback 解析）、`xrayls.service` active | 通过 |
| hysteria2 | 未安装环境下 `status` 返回 `installed:false` 且为合法 JSON | 通过 |
| PCC 侧 | 全量单测 409 项通过（含 16 项 CLI 契约测试） | 通过 |

---

## 八、变更时间线

| 时间 | 事件 |
|---|---|
| 12-04 上午 | 四核只读审计（4 个子代理 + 主 Agent 逐条核实） |
| 12-04 下午 | 写 `kctl.sh`：sing-box（自写）、mihomo/hysteria2（子代理）、xray（子代理超时后自写） |
| 12-04 17:54 | 四个仓库各自提交（单文件新增） |
| 12-04 18:20 | 建立完整备份（含补全 git 历史，bundle 可 clone） |
| 12-04 18:2x | 推送四个仓库（快进，验证远端 HTTP 200） |
| 12-04 18:3x | PCC 接入 CLI + 真机联调（发生一次配置损坏，已完整恢复，见下） |

---

## 九、关联事件（不属于四个项目的改动，但必须记录）

**2026-12-04 18:30 · CC 的 sing-box 客户端配置一度损坏**

- 原因：PCC 的片段路径与 sing-box CLI 路径对同一来源重复写入 → `duplicate outbound tag`。
- 恢复：先误删了 16 个原有节点（按 mtime），随即从备份恢复，再用 `share-state/sub.json`（65 tag 快照）diff 出真正新增的 3 个节点（`SB-snell01/02/03-plain`）精确删除，并用项目自己的 `client.sh list` 重建 outbounds。
- 现状：**52 个节点文件 / 65 个 outbound / `sing-box check` OK / 四个服务全 active**，与基线一致。
- 代码修复：`client_sub` 增加"内核必须显式声明 `isolated:true` 才走 CLI"的硬门禁，并新增 16 项单测锁死该行为。
- 详细过程见 `docs/PCC_CLI_V1_INCIDENT.md`。

---

## 十、本次改动不涉及的内容（明确边界）

- 未修改任何协议生成脚本、配置合并逻辑、证书流程、systemd 单元、SSH 菜单
- 未改任何配置文件、未重启任何生产服务（测试期在 RN 与 /tmp 沙箱进行）
- 未改动 Share-Service
- 未申请/续期任何证书
- 未引入任何第三方依赖（`kctl.sh` 只用 bash + python3 + systemctl，三者项目本来就在用）
