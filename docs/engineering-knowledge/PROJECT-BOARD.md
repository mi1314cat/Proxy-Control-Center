# 跨仓库任务总表（PROJECT-BOARD）

> 主 Agent 维护。每次子代理交付后更新。**这是任务调度的唯一真源**，
> 详细背景看 `cores/*.md`、`capabilities/*.md`、`issues/*.md`。
>
> **本轮排期的上游输入**：[`docs/PROJECT-REVIEW.md`](../PROJECT-REVIEW.md)（2026-12-07）
> —— §3 未完成清单分级、§6 路线图 3 批（含"需用户拍板"6 项）、§7 风险登记册。

```yaml
更新时间: 2026-12-04
阶段: 2.1 多代理并行治理
主 Agent: deepseek-v4.1-flash
可用子代理模型(实测):
  - copen/beam-contributor      (Beam Contributor · 独立审核用)
  - copen/deepseek-v4.1-flash   (执行用，与主 Agent 同模型)
并行度: 已验证可同时运行 4-5 个；本批次排 5 个
```

## 一、仓库独占规则（硬约束）

| 仓库 | 唯一写负责人 | 其他代理 |
|---|---|---|
| PCC | 子代理 E | 只读 + 审核 |
| sing-box-core | 子代理 A | 只读 |
| mihomo--core | 子代理 B | 只读 |
| xray--core | 子代理 C | 只读 |
| hysteria2-core | 子代理 D | 只读 |

同一仓库同一时间只允许一个代理写；不同仓库可并行。所有写入都在**独立分支**，
禁止 push、禁止部署、禁止改生产机（`/root/catmi/*`、`/opt/*`、systemd）。

## 二、批次与任务

### 批次 1（本批 · 已下发）

| 任务号 | 仓库 | 执行 | 类型 | 内容 | 验收 |
|---|---|---|---|---|---|
| T-A1 | sing-box | A | 修复(kctl 限定) | V-15 `client apply` 调不存在的子命令、V-18 `--url` 无值死循环、V-19 节点计数把固定分片算成节点 | kctl 三处修好 + 自测脚本通过；不动 `src/**` |
| T-A2 | sing-box | A | 核验(只读) | V-10 VERSION 失效、V-11 AnyTLS reality、V-12 HTTPUpgrade、V-13 naive/shadowtls scheme、V-14 pin 丢失 —— 给复现与修复设计，**不改代码** | 每条给"成立/不成立 + 复现命令 + 最小修复方案" |
| T-B1 | mihomo | B | 修复(kctl 限定) | **V-30** `CLIENT_ROOT` 回落 `ROOT`（P0 配置损坏风险）、V-35 `emit()` 死分支 + `client import` 缺 `CLI_CONF` 校验 | 隔离副本证明修前会写进服务端根、修后拒绝；kctl 自测通过 |
| T-B2 | mihomo | B | 核验(只读) | V-32 `_ca_regen_sub` 路径判据、V-33 `server.sh` 无 source 守卫、V-34 `SHARE_SERVICE` 默认值不一致 | 成立性 + 修复设计，不改代码 |
| T-C1 | xray | C | 修复(最小) | V-41 `xbd node remove` 用 `$file` 应为 `$base`（台账残留）、V-40 `cmd_status` 丢弃 `--json` | 两处修好 + 有可复现的前后对比；不动协议脚本 |
| T-C2 | xray | C | 核验(只读) | V-42 `server.node.create` 被误判不支持（`tools/preset_batch.sh` 是非交互入口）、V-43 `install.sh` 不铺 `conf/` | 成立性 + 若支持则给 kctl 能力声明的最小改法 |
| T-D1 | hysteria2 | D | 修复(最小) | V-63 `shunt_show` 的 `import sys` 却用 `re` → 必 NameError | 修好 + 语法/grep 级验证（不执行菜单） |
| T-D2 | hysteria2 | D | 核验(只读) | V-64 快捷方式指向旧面板、V-65 `unlog.sh` 不移除 override、V-62 kctl source 不安全 | 结论 + 最小修复设计 |
| T-E1 | PCC | E | 功能 | 客户端同步的**内核原生 CLI 直调**（kctl 不可用时的 C 类入口），含严格预检与回滚 | 单测覆盖预检/拒绝/回滚；449+ 全绿；tsc/build 通过 |

### 批次 2（已排定，未下发）
- sing-box V-22 `install.sh` 未定义 `$ARROW` / `close_port`（安装器半失败）→ 需产品确认是否动安装器
- sing-box V-21 `batch.sh` 永远 exit 0；V-24 `ExecReload` 残留
- mihomo V-32 修复（订阅重建 no-op）
- xray V-42 能力声明修正 / V-43 分发策略
- hysteria2 V-64 快捷方式指向
- PCC 队列：~~Sing-box 来源展示~~（已完成，见 R-1 处置下的「批次 2 交付」）→ Mihomo Provider 树 → 常驻日志 → 历史指标 → 工作区统一 → UI 收敛


### 批次 2（执行中 · 2026-12-04 夜）

| 任务 | 仓库 | commit | 内容 | 审核 |
|---|---|---|---|---|
| T-A3 | sing-box | 执行中 | to_sb.py：V-11/12/14 + V-74(utls) + V-13 显式跳过 | 待 |
| T-B3 | mihomo | `e002f43` | V-32 **三重**失效（路径/参数/`-o` stdout）+ V-33 守卫 | ✅ 主 Agent 通过 |
| T-C3 | xray | `b47fbad` + `ac74115` | V-70 CERT_FILE unbound + V-73 fallback 跳 `*-front` | ✅ 主 Agent 通过 |
| T-D3 | hysteria2 | `b06f32e` / `798df45` / `603b2fc` | V-64 快捷方式 + V-65 日志裁剪/撤销 + V-62 source 守卫 | ✅ 主 Agent 通过 |
| T-E2 | PCC | `d95c2c3` | A1/A2/D1/B4/E 五项 + 队列 2（sing-box 来源展示） | ✅ 524 测试 |
| R-2 审核（四核 diff） | — | — | **有条件通过** | 见下 |
| T-B4 | mihomo | `425b95a` | R-2 的 P0 绕过（修前 import 真的覆盖服务端 config.yaml，哨兵 sha256 变化；修后 exit 3 且逐位不变）+ `_need_value` + 布局互斥 | ✅ 已验收 |
| T-F1 | xray | 执行中 | V-00：kctl 纳入安装分发（含升级/失败/权限） | 待交付 |

#### R-2 审核结论（Beam Contributor，四核批次 1 diff）

| 编号 | 结论 | 处置 |
|---|---|---|
| M-P0 绕过 | `_client_root_conflicts` 只在 `CLIENT_ROOT == ROOT` 时判冲突；`MIHOMO_ROOT` 指别处时可把服务端根当客户端 | → T-B4 必修 |
| M-死循环残留 | mihomo `client import/remove` 仍是 `shift 2`，`--url` 末位会挂死 | → T-B4 必修 |
| M-布局误判 | `_is_client_layout` 任一文件命中即为客户端（服务端残留 `nodes/` 会误判） | → T-B4 必修 |
| S-计数口径 | sing-box `status.node_count` 数分片、`server nodes` 数 inbounds，shadowtls 单文件 2 inbound → 差 1 | 记录（口径待产品确认） |
| X-台账形式 | `subs.json` 的 `nodes[]` 以 basename 为主；混合形式（目录/无扩展名）清不掉 | → 已知限制，记 V-76 |
| X-退出码 | 台账清理失败只 warn 仍 exit 0 | 记录（PCC 只看退出码会误判） |
| 其余 | hy2 通过；`--json` 语义、`cmd_client_apply` 退出码、文件范围均成立 | ✅ |

### 批次 3（用户已批准仓库级修改，排队中）

| 任务 | 仓库 | 内容 | 依赖 |
|---|---|---|---|
| T-H | sing-box | V-02 原生 JSON 加前缀（`src/client/client.sh`） | 等 T-A3 完成（同仓库独占） |
| T-G | sing-box | V-10 重生成 `VERSION` | 依赖 T-H（src 变更后哈希才稳定） |
| T-F2 | mihomo | V-00：`src/manifest.txt` 纳入 kctl | 等 T-B4 完成 |

### 旧批次 3 记录（已获授权）
- V-02 sing-box 原生 JSON 加前缀（改 `src/client/client.sh`）
- V-10 VERSION 机制（影响所有已装机器的更新链）
- V-00 kctl.sh 分发（改三家安装器）

## 三、状态（批次 1 已全部交付并审核）

| 任务 | 状态 | 分支 | commit | 主 Agent 审核结论 |
|---|---|---|---|---|
| T-A1 sing-box kctl 修复 | ✅ 通过 | `pcc/2.1-min-fixes` | `f9267e0` | 仅动 `kctl.sh`(+106/−16)；只读 `_need_value`/`server_node_files` 后接受；新增 `cmd_client_apply` 只编排既有 check+restart，未自造逻辑 |
| T-A2 sing-box 核验 | ✅ 通过 | — | — | V-10/11/12/13/14 全部成立，且**修正了我们此前的表述**（V-19 的 01-dns 不在 server nodes 里，真正样本是 portforward） |
| T-B1 mihomo V-30/V-35 | ✅ 通过 | `pcc/2.1-min-fixes` | `c5e6283` | 比任务书更彻底：额外拆掉 `$ROOT/src/client.sh` 借道（第二条写入通路）；修前哨兵被改写、修后逐位不变 |
| T-B2 mihomo 核验 | ✅ 通过 | — | — | V-32 **双重缺陷**（路径恒假 + `--out-dir` 必填）；V-33 成立；V-34 事实成立但**无消费者** |
| T-C1 xray V-41/V-40 | ✅ 通过 | `pcc/2.1-min-fixes` | `87a14fc` | 仅动 `Client/lib/actions.sh`(+56/−5)；`bash -n` OK；含降权写失败时不再静默 |
| T-C2 xray 核验 | ✅ 通过 | — | — | V-42 理由不成立（`preset_batch.sh` 实测可非交互建节点）；V-43 成立；**附带发现上游缺陷** V-70 |
| T-D1 hy2 V-63 | ✅ 通过 | `pcc/2.1-min-fixes` | `3e3a6c4` | 1 行 `import re`；主 Agent 复核 diff；反向对照复现 NameError |
| T-D2 hy2 核验 | ✅ 通过 | — | — | V-64/65/62 成立；**修正 V-65 表述**（find 对单文件会求值） |
| T-E1 PCC native-cli | ✅ 通过（有条件） | `pcc/2.1-optimization` | `fc0a793` | 预检四条件齐全、假成功有复核、测试 +12；**未在真实内核上验证**（本机无客户端布局）→ 需 CC 真机验收 |
| R-1 独立审核（Beam） | ❌ **不通过 → 严重项与 6 中等已修** | — | — | 2 严重 + 8 中等，见下 |
| R-1 剩余 4 项（A1/A2/D1/B4/E）+ 队列 2 | ✅ 通过（自测） | `pcc/2.1-optimization` | 见 `git log` | 测试 472 → 524；tsc/build 通过；未推送 |

### R-1 审核结果与本轮处置

| 编号 | 审核结论 | 处置 |
|---|---|---|
| A2a 严重 | `redact_text` 遇转义引号截断，产出非法内容 | ✅ 已修（支持 `\"` 转义 + 补 pwd/api_key/password_hash + URL userinfo） |
| D3 严重 | `config.restore` 未校验归档来源，任意 tar.gz 解到 `/` | ✅ 已修（realpath 必须落在 `_backup_dirs()`） |
| B1 中 | `role=any` 全按 server 推导，客户端被误拒 | ✅ 已修（按 `current()` 推导） |
| C3 中 | `after<=before` 把正常同名更新报成异常 | ✅ 已修（`after<before`） |
| C2 中 | dry_run 空列表返回「预览 0/0」 | ✅ 已修 |
| F 中 | 切换「显示敏感值」后不重读文件 | ✅ 已修（`openWith(path, raw)`） |
| A2/A1/A4/D1/B4/E 中/轻 | 更多脱敏形态、`root="/"` 边界、更多端点无闸门、测试偏弱 | ⏳ A1/D1/B4/E 已修（见下表「批次 2 交付」）；**A4（更多脱敏形态）未下发**，仍留在队列 |

### 批次 2 交付（PCC · 2026-12-05）

| 编号 | 处置 | 测试 |
|---|---|---|
| A1 `_VIEW_PY` 列表阶段不校验 | `list` 逐个 `realpath` 校验（跳出不合法项，"链接到根内"仍列出） | `tests/test_config_view.py::ListEscapeTest` ×3 |
| A2 `inside()` root="/" 退化 | 新增 `_norm_root()`：根单独处理，其余按 `realpath + os.sep` 前缀 | `tests/test_config_view.py::RootPathBoundaryTest` ×2 |
| D1 `_backup_dirs()` 只 normpath | 去重键改 `os.path.realpath`（保留首次出现顺序与写法） | `tests/test_backups.py::BackupDirDedupTests` ×3 |
| B4 更多端点无闸门 | 新增 `role.require_capability()` 唯一实现；`api_system._require_capability` 改为委派；补 `hosts.manage`×3 / `cores.server.control`×2 / `share.manage`×1 | `tests/test_capability_gates.py` ×14 |
| E dispatch 集成测试缺失 | dispatch 增加**查库前**的动作族闸门（`batch.deploy` 不再退化成 404），保留按 manifest 角色推导的精确闸门 | `tests/test_dispatch_guard.py` ×12 |
| 队列 2 Sing-box 来源展示 | 新增 `server/pcc/kernel_sources.py`（只读聚合）+ `GET /api/client/subscriptions` 的 `kernel_sources` 字段 + 客户端面板分组视图 | `tests/test_kernel_sources.py` ×18 |

> 未验证：本机缺少"真 CC + 已导入订阅"的客户端布局（`/opt/sb-client` 存在但
> `nodes/` 为空、无 `subscriptions.json`）→ 正常两组/0 节点等场景用测试桩覆盖，
> 真机形态只验证到 `ledger_missing`。


## 四、审核要求（主 Agent 逐条检查）

1. 修改范围是否越界（尤其内核仓库只许改指定文件）
2. 是否有可复现的前后对比证据
3. 测试是否真的能失败（不是形式测试）
4. 是否引入配置覆盖风险
5. 是否与其它仓库的改动冲突
6. 未通过的不得标记完成


## 五、主 Agent 对争议点的裁定（记录在案，供复核方引用）

| 争议 | 裁定 | 理由 |
|---|---|---|
| mihomo `kctl capabilities` 在"根冲突"时该不该 exit 3 | **保持 exit 0，用 `commands.*.supported=false` + reason 表达** | `capabilities` 是能力探测接口：调用方要的是"能做什么"，不是"失败了"。PCC 的 `kernelcli.capabilities()` 也按 `supported` 判断并缓存 300s；改成非 0 会让探测与缓存语义都变味。执行类命令（`client list/import/remove`）必须 exit 3，这一条已满足。 |
| sing-box `status.node_count` 与 `server.nodes` 计数口径不一致（分片数 vs inbound 数） | **记录为待产品确认，暂不统一** | 两个字段语义不同（"有多少个配置分片"vs"有多少个入站"）；shadowtls 一片两入站是设计事实。统一前需先确定 PCC 侧展示口径，属产品决定。 |
| xray `subs.json` `nodes[]` 的混合形式（basename / 目录 / 无扩展名） | **记为已知限制 V-76，本批不修** | 内核自己写入的是 basename，混合形式只可能来自手工编辑；按 basename 归一化会掩盖真正的脏数据。PCC 侧不做猜测。 |
