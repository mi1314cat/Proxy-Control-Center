# 工作状态（WORK-STATE）

> **交接文档（2026-12-08 现场实测）**：[`docs/HANDOFF.md`](../HANDOFF.md)
> —— 机器/端口/路径/备份、五仓库 HEAD 与远端 sha、逐模块地图、关键机制、可复制命令、已知问题优先级、
> 交接检查表与红线。**接手先读那份**（它含"本文件数字已过期"的纠正），再读本文件看"哪批活干到哪"。

> **任何新会话：先读这份文件，再核对 `git status`。**
> 项目进度不允许只存在于聊天记录里。

> **项目审视与规划（2026-12-07）**：[`docs/PROJECT-REVIEW.md`](../PROJECT-REVIEW.md)
> —— 一页结论 / 已交付清单 / 未完成清单（阻塞·体验·锦上添花）/ 质量优化六维 /
> Web 美化方案（含开源借鉴）/ 3 批路线图（含需用户拍板项）/ 风险登记册。

```yaml
最后更新: 2026-12-05
阶段: 阶段二 · PCC 2.1 审计与优化（进行中，已完成前 6 批）
PCC 分支: pcc/2.1-optimization
PCC HEAD: （见下方「七、提交记录」最后一行）
知识库对应四核 commit:
  sing-box:  b20c374
  mihomo:    86e749f
  xray:      38ac5fe
  hysteria2: 515dee0
工作区: 干净（本文件所在提交之后如有改动见 git status）
允许修改: Proxy-Control-Center（本仓库）
禁止修改: 四个内核仓库 / 生产服务器 RN/CC / 不推送 GitHub / 不自动部署
```

## 一、当前阶段目标

知识库已建立（阶段一完成，25 份档案）。阶段二把知识库变成实际改进：
先审计 PCC，再按 P0→P1→P2→P3 连续优化，中途不逐项请示。

## 二、已完成

| 日期 | 事项 | 提交 | 证据 |
|---|---|---|---|
| 2026-12-04 | 阶段一：四内核只读复审 + 知识库 25 文件 | `edf3e56` | 四核 `git status` 为空，HEAD 未变 |
| 2026-12-04 | P0 角色能力在服务端强制 | `80b9683` | `tests/test_role_guard.py` 9 项 |
| 2026-12-04 | P0 配置原文只读查看（缺口 #1） | `80b9683` | `tests/test_config_view.py` 12 项 |
| 2026-12-04 | P0 备份归档列表 + 恢复界面 | `80b9683` | `tests/test_backups.py` 8 项 |
| 2026-12-04 | P0 消除订阅同步虚假成功 | `56059c5` | `tests/test_client_sub.py` +5 项 |
| 2026-12-04 | P2 首页最近活动聚合（缺口 #6） | `3e8b5f7` | `tests/test_activity.py` 6 项 |
| 2026-12-04 | P1 客户端同步「内核原生 CLI 直调」路径（T-E1） | `fc0a793` | `tests/test_client_sub.py` +12 项（native-cli 预检/成功/失败/假成功/顺序） |
| 2026-12-05 | 批次 2：R-1 剩余项 A1/A2/D1/B4/E + 队列 2 Sing-box 来源展示 | 见提交记录 | 测试 **472 → 524**（+52）；`tsc` / `vite build` 通过 |
| 2026-12-05 | 队列 3：Mihomo Provider / 策略组结构化展示（只读） | 见提交记录 | 测试 **530 → 571**（+41）；`tsc` / `vite build` 通过 |
| 2026-12-05 | 队列 4：**HY2 解除只读 + 只读聚合 + 中文说明 + 三个安全收尾**（用户授权） | 见提交记录 | 测试 **583 → 621**（+38）；`tsc` / `vite build` 通过 |

测试总数：409 → 449 → 461 → 472 → 524 → 571 → 583 → **621 项全绿**。
前端 `tsc` 零错误、`vite build` 通过。
路由 86 → 90（批次 2）→ +1（队列 3，`GET /api/client/mihomo/structure`）
→ +1（队列 4，`GET /api/client/hysteria2/overview`）= **92**；
新增模块 `configs.py` / `api_configs.py` / `activity.py` / `kernel_sources.py` /
`providers.py` / `hy2.py` / `api_hy2.py` / `backup.py`。

## 二之一、批次 1（多代理）结果

| 仓库 | 分支 | commit | 内容 | 状态 |
|---|---|---|---|---|
| sing-box-core | `pcc/2.1-min-fixes` | `f9267e0` | kctl：V-15 apply / V-18 缺值死循环 / V-19 计数口径 | 已审核通过，未推送 |
| mihomo--core | `pcc/2.1-min-fixes` | `c5e6283` | kctl：**V-30 P0** 客户端根禁回落 + V-35 `--json` 生效 | 已审核通过，未推送 |
| xray--core | `pcc/2.1-min-fixes` | `87a14fc` | `xbd` V-41 台账清理 / V-40 status --json | 已审核通过，未推送 |
| hysteria2-core | `pcc/2.1-min-fixes` | `3e3a6c4` | V-63 `import re`（1 行） | 已审核通过，未推送 |
| PCC | `pcc/2.1-optimization` | `fc0a793` + `4a36932` | native-cli 通道 + 审核修复 | 测试 472 全绿，未推送 |

独立审核（Beam Contributor）结论：**不通过** → 2 严重 + 6 中等已修（见 `PROJECT-BOARD.md` R-1 表）。
剩余中等项（更多脱敏形态、`root="/"` 边界、更多端点闸门、测试加强）进批次 2。


## 二之二、批次 2 与批次 3（进行中 / 已交付）

| 任务 | 仓库 | commit | 内容 | 状态 |
|---|---|---|---|---|
| T-B3 | mihomo | `e002f43` | V-32 三重失效（路径/参数/`-o` stdout）+ V-33 source 守卫 | ✅ 已验收 |
| T-C3 | xray | `b47fbad`+`ac74115` | V-70 CERT_FILE unbound + V-73 fallback 跳 `*-front` | ✅ 已验收 |
| T-D3 | hysteria2 | `b06f32e`/`798df45`/`603b2fc` | V-64 快捷方式 + V-65 日志撤销/裁剪 + V-62 source 守卫 | ✅ 已验收 |
| T-A3 | sing-box | `236e03b` | to_sb：httpupgrade / anytls reality+utls / pin / 跳过语义 | ✅ 已验收 |
| T-E2 | PCC | `d95c2c3` | 审核遗留 5 项 + 队列 2（sing-box 来源展示） | ✅ 524 测试 |
| T-B4 | mihomo | 执行中 | R-2 审核发现的 P0 绕过 + 死循环残留 + 布局判据 | 待审 |
| T-F1 | xray | 执行中 | V-00 kctl 纳入安装分发 | 待审 |
| T-H | sing-box | 执行中 | V-02 原生 JSON 加前缀（含 kctl `isolated` 声明） | 待审 |
| T-G | sing-box | 排队 | V-10 重生成 VERSION | 依赖 T-H |
| T-F2 | mihomo | 排队 | V-00 `manifest.txt` 纳入 kctl | 依赖 T-B4 |

诊断总数：524（PCC）＋四核各自 `bash -n`/脚本级验证。

## 二之四、队列 4（HY2 解除只读 + 看得懂 + 安全收尾）

| 需求 | 改了什么 | 证据 |
|---|---|---|
| A 解除 HY2 只读，但保留"单协议"的诚实表达 | `KernelWorkspace` 的 `READONLY` 集合清空（通路保留给未来真正只读的内核）；HY2 顶部 `Hy2IntroBar`（4 行：只有一种协议 / 服务端与客户端各干什么 / 适合什么 / 与另外三家最大区别）+ 状态卡 Badge「单协议内核」；`Cores`/`Dashboard` 的"只读"字样改成"单协议 · 无客户端订阅" | `web/src/components/Hy2Workspace.tsx`、`tests/test_manifests.py` |
| B HY2 管理页（后端 + 前端） | `server/pcc/hy2.py`（只调 `kctl server nodes / relay list / shunt show`，不解析 `/etc/hysteria`）+ `api_hy2.py` 的 `GET /api/client/hysteria2/overview?node=` + 工作区新 Tab「节点与中继」（节点表 / 中继卡 / 分流卡） | `tests/test_hy2.py` 21 项 |
| C "看得懂" | `components/ui.tsx` 新增无依赖的 `<Help>`（点击开弹窗：解决什么问题 / 什么时候别用 / 风险 / 来源章节）；9 项文案全部转写自 `hysteria2-core/docs/FEATURES.zh.md`（§3.2 端口跳跃、§3.3 obfs、§3.4 ECH、§3.7 带宽/Brutal、§3.8 congestion、§3.13 masquerade、§3.14 中转、§3.15 relay、§3.16 分流 ACL） | `web/src/components/Hy2Workspace.tsx::HY2_FEATURES` |
| D1「客户端卸载」改为明确不适用 | 删除 `core.uninstall.client`；`capabilities.uninstall_client = {status:"absent", note, invoke, defect}`；一致性测试接受 `absent` 并额外断言"不许再登记会连带删服务端的入口" | `tests/test_manifests.py`（+2 项，1 项收紧） |
| D2 `requires_backup` 变成真的 | `server/pcc/backup.py`：派发前（`/api/actions` 与 `/api/pty/sessions` 两处）复用 `config.backup` builtin 真打快照；失败 → 409 `backup_failed` 且不派发；成功 → 路径进任务日志/审计/响应 | `tests/test_backup_guard.py` 15 项 |
| D3 ActionRunner 文案 | "PCC 不会自动快照" → "PCC 会在派发前自动打一次配置快照，快照失败就拒绝执行"，成功后 toast 带归档路径 | `web/src/components/ActionRunner.tsx` |

未验证项见「九、队列 4 未验证项」。

## 三、进行中

无（批次 2 / 队列 3 / 队列 4 已收尾并提交）。下一批按下面队列继续。

队列 3 未验证项：真实 CC 上 mihomo 客户端 `conf/config.yaml` + `providers/*.yaml`
的**实际**落盘形态（本机没有 CC 产物）。测试覆盖了 `client.sh` 用
`yaml.safe_dump(default_flow_style=False)` 生成的那套形态（含无缩进序列、
嵌套序列、序列内映射），并用本机 PyYAML 做了逐字段 round-trip 对照；
`groups[].selected` 恒为 `null`（需要内核 API，本阶段不调用）。

批次 2 明细（编号 → 修法 → 测试名）见 `PROJECT-BOARD.md`「批次 2 交付」表。
未验证项：Sing-box 来源展示的真实 CC 布局（本机 `/opt/sb-client` 存在但
`nodes/` 空、无 `subscriptions.json`）→ 正常两组/0 节点用测试桩，真机只验到
`ledger_missing`。


## 二之三、批次 3（V-00/V-10/V-02 授权事项）

| 任务 | 仓库 | commit | 内容 | 状态 |
|---|---|---|---|---|
| T-H | sing-box | `a2afccf` | V-02 原生 JSON 同前缀+台账同源+引用改名；kctl 声明 `isolated:true`；82 断言 0 FAIL | ✅ 已验收 |
| T-G | sing-box | `d7d18e3` | V-10 用项目脚本重生成 VERSION（`f6753684bc9a`），独立复算一致、幂等 | ✅ 已验收 |
| T-F1 | xray | `9ae8e8f` | V-00 kctl 纳入安装分发（首装/升级/失败/权限 63 断言） | ✅ 已验收 |
| T-F2 | mihomo | 执行中 | V-00 manifest 分发 | 待交付 |
| T-D4 | hysteria2 | `594b834` | R-3 审核 7 条中等项（选项泄漏/`_json_fail`/cron 误删/卸载守卫等） | ✅ 已验收 |
| T-I | sing-box | `75fa6a5`+`3c0b7fb` | V-77 回滚带 VERSION、V-78 逐 cp 校验+VERSION 最后写、V-79 `src/client/*` 纳入落地（方案 a） | ✅ 已验收（10 场景修前 7 失败→修后全过） |

### 待办（下一批，按优先级）
1. ~~T-I 交付后复核~~ ✅ 已完成（`install.sh` 692 行、`bash -n` OK、VERSION 未动、两提交可独立 revert）
2. **R-4 四核第二轮独立复核**（下一步立即执行）：
   - sing-box：`236e03b` `a2afccf` `d7d18e3` `75fa6a5` `3c0b7fb`
   - mihomo：`425b95a` `b17a14c`（注意 `src/VERSION` 已变 1a4e2600e06b）
   - xray：`9ae8e8f`
   - hysteria2：`594b834`
   用 `copen/beam-contributor`，要求**只读真实 git diff**、逐条给成立/不成立、重点验 V-77/78/79 是否真解决（尤其"回滚是否真恢复 VERSION""cp 失败是否真的不写 VERSION"）与 V-02 前缀改名的引用面是否漏（`endpoints[]`、`route.rules[].outbound` 之外的引用形态）
3. V-75 `hy2-panel-b.sh` 的 `create_shortcut`/卸载路径复核
4. A4 更多脱敏形态；`PATCH /api/nodes`、`clients/refresh` 闸门
5. node_count 口径（产品裁定，需你决定）
6. **V-10 上 main 的时机**（未 push；上 main 才会真正触发全网更新，建议 T-I 交付后再决定）

## 四、下一项任务（明确，按序执行）

| 顺序 | 优先 | 事项 | 说明 |
|---|---|---|---|
| ~~1~~ | ~~P1~~ | ~~Sing-box 订阅来源展示~~ | ✅ 已完成（批次 2，`kernel_sources.py` + `kernel_sources` API 字段 + 分组视图） |
| ~~2~~ | ~~P2~~ | ~~Mihomo Provider / 策略组结构化展示~~ | ✅ 已完成（`providers.py` + `GET /api/client/mihomo/structure` + 工作区「来源与分组」Tab） |
| 3 | P2 | 常驻日志视图 | 用 `journalctl -u <unit> -n N` 的只读采集 + SSE 追加，不做无限滚动全量 |
| 4 | P2 | 内核维度历史指标 | metrics 表按 project_id 采样（PCC 自己的采样器，不碰内核） |
| 5 | P2 | 三个内核工作区交互统一 | Workspace 的 Tab 顺序/空态/动作分组对齐 |
| 6 | P3 | UI 组件统一 | 按钮/卡片/状态/空态/错误提示收敛到 `components/ui.tsx` |

> 出站与规则集可视化继续搁置（产品决策 D-010）。

## 五、尚未解决的问题（外部依赖，本阶段不修改内核）

| 编号 | 问题 | 为什么不能在本阶段解决 |
|---|---|---|
| V-00 | `kctl.sh` 未随安装下发 | 需改三个内核安装器 → 禁止 |
| V-02 | sing-box 原生 JSON 不加前缀、前缀靠猜 | 需改 `src/client/client.sh` → 禁止 |
| V-10 | sing-box `VERSION` 失效导致热更新断死 | 需改内核仓库 → 禁止 |
| V-30 | mihomo kctl `CLIENT_ROOT` 回落 `ROOT` | 需改内核仓库 → 禁止；PCC 侧已在预检里规避 |
| — | 四核真实连通性验证 | 需生产操作 → 禁止 |

## 六、当前允许 / 禁止的操作

**允许**：改 PCC 代码与文档；建分支与本地提交；本机跑测试与构建；只读查看 RN/CC。

**禁止**：改四个内核；改生产配置；推送 GitHub；部署 RN/CC；删除既有功能；
未经沙箱的生产写操作；用"改测试预期"掩盖失败。

## 七、提交记录

| 提交 | 说明 |
|---|---|
| `edf3e56` | 知识库入库（25 份档案 + 本文件） |
| `80b9683` | 角色能力闸门 + 配置原文只读查看 + 备份归档列表 |
| `56059c5` | 订阅同步回执不再虚假成功 |
| `3e8b5f7` | 首页最近活动聚合（任务 + 审计） |
| `fc0a793` | 客户端同步「内核原生 CLI 直调」路径（T-E1） |
| 见 `git log` | 批次 2：符号链接逃逸/根路径边界/备份去重/端点闸门/dispatch 集成测试 + Sing-box 来源展示 |
| 见 `git log` | 队列 3：mihomo Provider / 策略组只读结构（`providers.py`，自带最小 YAML 解析器，无第三方依赖） |
| 见 `git log` | 队列 4：HY2 解除只读 + `hy2.py` 只读聚合 + `<Help>` 中文说明 + `uninstall_client: absent` + `backup.py` 真快照 |

## 八、新会话接手检查清单

1. `git -C <PCC> status --porcelain` 是否干净；HEAD 是否仍是上表最后一个提交
2. 四个内核 `rev-parse --short HEAD` 是否仍为 b20c374 / 86e749f / 38ac5fe / 515dee0
3. `python3 -m unittest discover -s tests` 是否 **621** 项全绿
4. `cd web && npx tsc --noEmit && npm run build` 是否通过
5. 从「四、下一项任务」第 1 项继续

## 九、队列 4 未验证项（本机没有真实 CC/RN 产物）

| 项 | 为什么没验 | 怎么验（只读） |
|---|---|---|
| `kctl server relay list` / `shunt show` 的真实输出形态 | 本机没有装 hysteria2 的 `kctl.sh`；测试用的是假 kctl（按 `kctl.sh:483-860` 的输出结构写死） | 目标机 `bash /root/catmi/hy2/kctl.sh server relay list --json`、`... shunt show --name default --json` |
| 前端「节点与中继」Tab 在真实数据下的排版 | 同上（没有真机数据），只做了 `tsc` + `vite build` + 假数据下的字段级对照 | 真机打开 `/cores/hysteria2` → 「节点与中继」 |
| 派发前快照在**远端（SSH）主机**上的耗时 | 只在单测里验证"拿不到执行通道 → 拒绝"；真实 SSH 主机的 tar 时间未知 | 真机触发一次 `config.restore`，看任务日志里的「派发前自动快照」行 |
| `<Help>` 弹窗的可读性（"非专家看得懂"） | 只能由用户本人判断 | 需要用户点一遍 9 项说明并反馈 |

**回滚**：本次不涉及内核仓库、不涉及生产机，全部改动在 PCC 一个提交里。
`git revert <本次提交>` 即可整体回退（清单、后端、前端、文档同进同出）；
只想退 UI 的话，把 `hysteria2` 加回 `KernelWorkspace.READONLY` 集合即可恢复旧行为
（后端 `hy2.py` / `backup.py` 独立存在，不依赖 UI）。
