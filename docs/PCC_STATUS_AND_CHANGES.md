# PCC 2.0 项目进度与四个内核项目改动说明

> 生成时间：2026-12-04
> 撰写：PCC 项目负责人
> 用途：交付说明 + 缺口清单 + 变更审计

---

# 第一部分：PCC 2.0 当前进度

## 1.1 一句话概括

PCC 2.0 的**服务端与客户端双角色都已跑到可用状态**，四个内核的状态读取、一键部署、四合一订阅、客户端订阅拉取、整机出口、分享管理、原生面板直达都已实现并在真机上验证。

尚未完成的主要是：**配置原文查看、Provider/策略组可视化、内核维度指标、常驻日志**，以及**内核专用代码向 CLI 收敛**（框架已完成，等待内核侧能力补齐）。

## 1.2 代码与仓库状态

| 项 | 值 |
|---|---|
| 分支 | `pcc/2.0-implementation` |
| 当前提交 | `a8e0237` |
| 工作区 | 干净 |
| 后端模块 | 47 个 Python 文件（纯标准库，无第三方依赖） |
| 前端页面 | 15 个 React 页面 |
| 内核清单 | 5 个 manifest（xray / mihomo / sing-box / hysteria2 / share-service） |
| 自动化测试 | **409 项全部通过** |
| 技术栈 | Python 3.10+ stdlib / React 18 + TS + Tailwind + Vite / SQLite WAL |

## 1.3 部署状态（真机）

| 机器 | 角色 | 服务 |
|---|---|---|
| RN | 服务端 | `pcc-server` active、`sing-box` active、`xrayls` active、`mihomo` active |
| CC | 客户端 | `pcc-client` active、`sb-client` active、`xray-client` active、`mihomo-client` active |

## 1.4 已完成的功能

### A. 内核状态与总览
- 四内核状态卡片按**角色隔离**（服务端只显示服务端内核，客户端只显示客户端内核）
- 版本、运行状态、节点数、端口占用均由真实数据驱动，不造假

### B. 一键全协议部署（服务端）
- 三内核实跑通过
- 含端口规划、证书核验、失败隔离（一个内核失败不影响其他）
- 部署后自动回收临时文件

### C. 四合一订阅（服务端）
- 创建 / 列表 / 剩余次数 / 停用 / 撤销 / 重新生成链接
- 请求级 ticket 机制：一次同步只扣一次额度（`GET /sub/{token}` 才扣，HEAD 不扣）
- **修复过真实 bug**：mihomo 通道曾生成非法 YAML（读错文件类型），已修正并加 3 个回归测试

### D. 订阅拉取（客户端）
- 本地代理通道优先（mihomo 7890 / sing-box 2080 / xray 10808），回环直连
- 自签证书的 **TOFU 指纹信任**（首次确认后只认该指纹）
- 多来源台账、按来源删除、冲突检测
- sing-box 走独立片段路径（`90-pcc-<前缀>.json`）+ tag 去重，已验证幂等

### E. 整机出口 / 仅 PCC 出口
- 写入 `/etc/environment.d/` 与 `/etc/profile.d/`，粗体区别：env.d **不能**带 `export`
- 可开可关、零残留、`systemd` 管理器环境同步
- 修复过：`update_role()` 不重建 unit → `ProtectSystem=full` 导致整机出口静默失败

### F. 分享管理（服务端）与局域网分发（客户端）
- 直连 Share-Service 实时列表，支持停用/启用/撤销/改次数/改有效期
- 客户端生成真实 LAN 链接（含 token）

### G. 原生面板直达（本轮新增）
- 8 个内核面板入口（服务端 4 + 客户端 3 + 1 个未装）
- 工作区点「打开内核面板」→ 自动进入该项目自己的交互菜单
- 路径全部按**安装脚本的真实落点**配置，不依赖任何人工复制

### H. 内核 CLI 接入框架（本轮新增）
- `server/pcc/kernelcli.py`：**不按内核分支**的通用客户端（定位 kctl.sh → 执行 → 校验 JSON/schema/退出码）
- 能力缓存、错误码透传、`/api/kernels/cli` 状态接口
- **安全门禁**：只有内核显式声明 `isolated: true` 才把导入交给它，否则回退安全路径

### I. 基础能力
- 站点标题 / 头像 / 用户名 / 改密码
- 会话鉴权、审计日志、失败任务记录
- 浅色优先的 UI（Hiddify 风格），移动端可用

## 1.5 还没做的（缺口清单）

| # | 缺口 | 影响 | 阻塞原因 |
|---|---|---|---|
| 1 | **配置原文只读查看** | 看不到内核真实配置 | 缺后端接口 |
| 2 | **Mihomo Provider / 策略组可视化** | 无法在 Web 里选节点 | 缺结构化读接口 |
| 3 | **sing-box 远端订阅面板** | 只能看不能管 | 缺上游结构化输出 |
| 4 | **内核维度历史指标** | 只有本机整体指标 | 缺采样与存储 |
| 5 | **常驻日志视图** | 只能看任务日志 | 缺日志采集 |
| 6 | **首页"最近活动"聚合** | 只有失败任务 | 缺聚合接口 |
| 7 | **出站规则/规则集可视化** | — | 产品决策搁置 |
| 8 | **服务端建节点（Web 表单）** | 只能进终端 | 产品决策：用原生菜单即可 |
| 9 | **PCC 内核专用代码收敛** | 约 1000 行重复逻辑 | 等内核侧能力（见第三部分） |

## 1.6 已知问题与风险

| 风险 | 说明 | 现状 |
|---|---|---|
| sing-box 原生 JSON 导入不加前缀 | 两台服务器会同名覆盖 | PCC 用片段路径规避；上游修复已验证有效但未完整验证 |
| xray 服务端面板路径 | 装在隐藏目录 `.panel/` | 已按真实路径配置 |
| hysteria2 客户端 | CC 上未安装该客户端 | UI 会如实提示 |
| 两个 GitHub Token 权限分离 | 一个推 PCC、一个推 4 个内核仓库 | 已在流程中区分使用 |
| 仓库内容已脱敏 | 服务器地址/主机名/UUID → RFC 保留地址 | 0 处残留 |

---

# 第二部分：四个内核项目做了什么

## 2.0 总原则

四个项目都是**正在生产使用**的，因此所有改动遵守三条铁律：

1. **零侵入**：只新增文件，不修改任何既有脚本/函数/配置
2. **惰性**：不被任何安装流程、SSH 菜单、协议脚本引用；不调用就完全无影响
3. **可撤销**：删除单个文件即可回滚，不需要重启任何服务

## 2.1 总览

| 项目 | 当前提交 | 新增文件 | 行数 | 相对原始状态 |
|---|---|---|---|---|
| sing-box-core | `b20c374` | `kctl.sh` | 506 | +1 文件，0 修改 |
| mihomo--core | `86e749f` | `kctl.sh` | 675 | +1 文件，0 修改 |
| xray--core | `38ac5fe` | `kctl.sh` | 465 | +1 文件，0 修改 |
| hysteria2-core | `515dee0` | `kctl.sh` | 345 | +1 文件，0 修改 |

**合计：新增 4 个文件、1991 行；修改 0 个既有文件。**

## 2.2 `kctl.sh` 是什么

一个**薄适配层**：把项目已有的能力（脚本、函数、systemd 单元）包装成统一的可编程接口，供 PCC 或其他工具调用。

**它不实现任何业务逻辑**：不生成配置、不合并配置、不管理证书、不改动内核。只做三件事：

1. 参数校验
2. 调用项目已有入口
3. 输出 JSON

### 统一契约

```json
{"ok": true, "code": "OK", "message": "...", "data": {...},
 "meta": {"schema": 1, "project": "sing-box"}}
```

- stdout **只有一行 JSON**，日志全部走 stderr
- 退出码：`0` 成功 / `2` 参数错误 / `3` 不支持 / `4` 不存在 / `5` 冲突 / `6` 权限 / `7` 缺依赖 / `8` 超时 / `1` 内部错误
- **未实现的能力必须存在并返回 `UNSUPPORTED`**，绝不伪造
- **写操作幂等**：重复删除返回 `ok:true, removed:false`
- **不输出任何密钥**到 stdout

## 2.3 sing-box-core（`b20c374`，506 行）

### 提供的命令

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 版本、能力声明、服务状态与节点数 |
| `client list` | 读 `nodes/` + `subscriptions.json` |
| `client import --url` | 走 `SB_SUBS_PREFIX` + `client.sh add` |
| `client remove --source-id` | 按前缀删节点 + 更新台账 |
| `client apply` / `client check` | 调 `client.sh reload/check` |
| `server nodes` | 读 `config/*.json` 的 inbounds |
| `service status/start/stop/restart` | systemctl |

### 本次做过的修改

| 轮次 | 内容 | 结果 |
|---|---|---|
| 1 | 新建 `kctl.sh` | 已推送 |
| 2 | 尝试让原生 JSON 也加前缀 | **验证未通过，已回退**（仓库仍停在 `b20c374`） |

### 验证证据

- RN 服务端：21 节点、`sing-box.service` active、内核版本 1.14.7
- RN 沙箱客户端：两来源 40 节点互不覆盖、幂等、按来源精确删除
- 契约回归：`version`/`capabilities` 合法 JSON，未知命令退出码 3，参数错误退出码 2

### 已知限制

- `client import --file` **不提供**（返回 `UNSUPPORTED`）：本地文件导入既不加前缀也不登记台账，会产生"无法按来源删除"的节点
- **未声明 `isolated`**：原生 JSON 导入时 tag 原样落盘，多服务器会同名覆盖（PCC 已用片段路径规避）

## 2.4 mihomo--core（`86e749f`，675 行）

### 提供的命令

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 版本、能力、状态；`prefix` 字段指向已存在的 `M_TAG_PREFIX` |
| `client list` | `subscriptions.json` + `providers/*.yaml` |
| `client import --url` | 走 `client.sh sub` + `CLIENT_SUB_NAME` |
| `client remove --source-id` | `subs_get/subs_del` + **补删 provider 文件** + `apply_change` |
| `client check` / `client apply` | `mihomo -t` / `apply_change` |
| `server nodes` | 读 `conf/config.d/*.yaml` |
| `service *` | systemctl |

### 本次做过的修改

| 轮次 | 内容 | 原因 | 结果 |
|---|---|---|---|
| 1 | 新建 `kctl.sh` | — | 已推送 |
| 2 | 移除写死的开发机路径；`CLIENT_ROOT` 支持环境变量覆盖 | 子代理把审计机路径写进了探测逻辑 | 已推送 |
| 3 | 能力判定必须要求**真实客户端配置目录**存在 | 原来"仓库里有 client.sh"就报 `supported=true`，未安装机器会谎报 | 已推送 |
| 4 | **修复 `client remove` 漏删**：`--source-id` 现在按 `prefix / id / name` 三者解析 | 原来只按 prefix 精确匹配，调用方传导入时的 source-id 会**静默什么都不删还报成功** | 已推送 |
| 5 | **声明 `client.import.isolated = true`** | 只在验证通过后才声明 | 已推送 |

### 验证证据

在**真实客户端目录的副本**上（`CLIENT_ROOT` 指向副本，生产未受影响）：

```
基线 provider        3 个
导入来源 A           → 新增 a_yaml.yaml
导入来源 B           → 新增 b_yaml.yaml     两来源各自独立
用 sx-a（非 prefix）删除 → provider 5→4，A 残留 0，B 完好
mihomo -t 沙箱配置    OK
```

### 重要说明

- **没有新增 `M_SERVER_NAME`**：项目里 `M_TAG_PREFIX`（`src/lib/env.sh:592`，默认 `M-`）已经能实现节点名前缀
- `apply_change()` 会 `gen_config()` **全量重建 `config.yaml`** 并重启服务 —— 这是项目既有设计，`kctl` 只是调用它；对 `config.yaml` 的手工修改会被覆盖

## 2.5 xray--core（`38ac5fe`，465 行）

### 提供的命令

| 命令 | 说明 |
|---|---|
| `version` / `capabilities` / `status` | 客户端优先用 `xbd status --json`（原生支持） |
| `client list` | 读 `runtime/subs.json`（每条含 `nodes[]`） |
| `client import --url` | `xbd node sub <url> <组名>` |
| `client remove --source-id` | **按 `subs.json` 的 `nodes[]` 精确删文件** |
| `client check` / `client apply` | `genconfig.py --validate-with` / `xbd apply` |
| `server nodes` | 优先 `conf/lib/nodes.py ... json`，缺失时只读解析 `conf/*.json` |
| `server node remove --id` | `conf/node.sh delete <tag>` |
| `server node create` | 返回 `UNSUPPORTED`（`conf/mknode.sh` 为纯交互） |

### 本次做过的修改

| 轮次 | 内容 | 原因 | 结果 |
|---|---|---|---|
| 1 | 新建 `kctl.sh` | — | 已推送 |
| 2 | 根目录判定放宽（有 `conf/` 或 `nodes/` 即可） | 原要求 `conf/`+`bin/` 同时存在，部分安装没有 `bin/` → 误判"未安装" | 已推送 |
| 3 | `server nodes` 增加兜底解析 | 部分安装没有 `conf/lib/nodes.py`，直接报错会让调用方误判能力缺失 | 已推送 |
| 4 | 能力判定必须要求 `xbd` + 含 `nodes/` 的前缀目录 | 同 mihomo：避免未安装时谎报 | 已推送 |
| 5 | **传入组名以启用来源登记** | `xbd node sub` 的第二个参数才是登记开关，不传则只导节点、不登记 → 无法按来源删除 | 已推送 |
| 6 | **声明 `client.import.isolated = true`** | 同上，验证通过后才声明 | 已推送 |

### 验证证据

在**真实客户端目录副本**上：

```
基线        节点 10   订阅 0
导入 ONE    → 订阅 1 条 (xs-one)，nodes[] = 1
导入 TWO    → 订阅 2 条 (xs-two)，nodes[] = 1     节点 10→12
删除 xs-one → 节点 12→11，订阅 2→1
              剩余只有 xs-two，其节点完好
```

### 重要说明

**没有修改任何 xray 脚本**——来源登记本来就是 `xbd` 既有能力，只是适配层之前没传第二个参数。

## 2.6 hysteria2-core（`515dee0`，345 行）

### 提供的命令（**只读**）

| 命令 | 说明 |
|---|---|
| `version` / `status` / `capabilities` | 服务状态 + `/etc/hysteria/*.yaml` 的 `listen` / `tls.sni` |
| `service status` | 只读查询 |
| 其余全部 | 返回 `UNSUPPORTED` + 原因 |

### 本次做过的修改

| 轮次 | 内容 | 结果 |
|---|---|---|
| 1 | 新建 `kctl.sh`（只读） | 已推送 |
| 2 | `capabilities` 补 `role` 字段 | 已推送 |

### 为什么不接管写操作

`hy2-panel-b.sh` 末尾是 `main "$@"`，`main()` **不读参数**，且**没有 `BASH_SOURCE` 守卫**——`source` 它会直接启动交互菜单。因此适配层完全不 source 它，只用 systemctl + 读配置文件。

## 2.7 四个项目的一致修改

| 项 | 四个项目 |
|---|---|
| 新增文件 | 各 1 个 `kctl.sh` |
| 修改既有文件 | **0** |
| 删除文件 | **0** |
| 依赖 | bash + python3 + systemctl（项目本来就在用） |
| 是否需要重启服务 | **不需要** |
| 回滚方式 | `git revert <提交>` 或 `rm kctl.sh`，均无需重启 |

---

# 第三部分：四个项目还需要什么（上游缺口）

| # | 项目 | 缺口 | 影响 | 建议 |
|---|---|---|---|---|
| 1 | sing-box | 原生 JSON 导入**不加前缀**（前缀逻辑在"需要格式转换"分支内） | 两台服务器同 tag → 静默覆盖 | 改 `src/client/client.sh`，对原生载荷也走 `to_sb.py --prefix`。**已写好并验证隔离有效，但完整配置校验未过（沙箱缺 DNS 片段），未上传** |
| 2 | sing-box 客户端 | 面板入口是 `/usr/local/bin/sb-client`（无 `.sh` 后缀） | 已在 PCC 侧用 `script_roots` 解决 | 无需改 |
| 3 | xray 服务端 | 面板在隐藏目录 `.panel/xray-panel.sh` | 已在 PCC 侧按真实路径配置 | 无需改 |
| 4 | 三家 | `server node create` 是交互菜单 | PCC 里建节点要开终端 | **产品决策：不做**，用原生菜单 |
| 5 | 三家 | 未提供结构化"配置原文"读取 | PCC 无法展示配置 | 可加只读子命令（低风险） |

---

# 第四部分：下一步计划

## 4.1 优先级

| 优先 | 事项 | 风险 | 依赖 |
|---|---|---|---|
| P0 | sing-box 前缀修复收尾（补全沙箱 DNS 片段后验证） | 中 | 需一台装了客户端的机器做沙箱 |
| P1 | PCC 收敛内核专用代码（约 1000 行 → 调 CLI） | 中 | mihomo/xray 已具备条件，sing-box 待 P0 |
| P2 | 配置原文只读查看 | 低 | 需内核提供只读子命令 |
| P3 | Mihomo Provider / 策略组可视化 | 中 | 需结构化读接口 |
| P4 | 内核维度历史指标 + 常驻日志 | 中 | 需采样与存储设计 |
| P5 | 首页最近活动聚合 | 低 | 需聚合接口 |

## 4.2 明确不做

- 服务端建节点的 Web 表单（用原生菜单）
- 出站规则/规则集可视化（产品决策搁置）
- hysteria2 的写操作管理（只读定位）

---

# 附录 A：验证方法说明

所有验证遵循"**先沙箱、后生产**"：

1. **沙箱原则**：涉及客户端配置的测试，一律用真实目录的**副本**（`cp -a` 到 `/tmp`），通过环境变量把根目录指向副本
2. **前后对比**：测试前后比对生产文件的 mtime、数量、服务状态
3. **失败回退**：任何未通过验证的改动一律 `git checkout` 回退，不上传
4. **清理**：测试结束删除沙箱目录、停止临时 HTTP 服务

## 附录 B：一次事故记录

**2026-12-04，客户端 sing-box 配置一度损坏**

- 原因：PCC 的片段路径与内核 CLI 路径对同一来源重复写入 → `duplicate outbound tag`
- 恢复：从备份恢复被误删的节点，用快照 diff 出真正新增的 3 个节点精确删除，再用项目自己的脚本重建配置
- 结果：节点文件 52 / outbound 65 / 校验 OK / 服务 active，与基线一致
- 代码修复：增加"内核必须显式声明 `isolated` 才走 CLI"的硬门禁 + 16 项单测锁死

**同日，mihomo 生产配置被测试误写**

- 原因：测试时把项目变量 `CLI_ROOT` 与适配层变量 `CLIENT_ROOT` 混淆，沙箱没生效
- 恢复：用项目自己的删除路径清理，provider 回到 3 个、订阅回到 3 条、校验通过
- 教训：沙箱必须核对变量名，且操作前后对比生产文件状态

---

# 附录 C：安全与合规

- 仓库内容已全量脱敏：服务器地址、主机名、UUID → RFC 5737/1918 保留地址占位符，**0 处残留**
- 所有凭据（GitHub Token）用完即 `shred` 销毁，未写入任何文件或提交信息
- 四个内核项目**未上传任何记录文档**（记录只留在 PCC 仓库）
- 生产服务器上未留下测试残留（沙箱目录、临时服务均已清理）
