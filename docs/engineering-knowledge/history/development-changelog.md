# 开发变更记录（PCC + 四内核）

> 只记**有实质影响的变更**与**事故**，不逐条抄 git log。
> 逐条历史可用 `git log --oneline origin/main..HEAD`（51 个提交）查看。

---

## 1. 版本基线

| 项 | 值 |
|---|---|
| PCC 分支 | `pcc/2.0-implementation` |
| PCC HEAD（本档案建立时） | `4f40a2d` |
| PCC 默认分支现状 | `main` = `d1a89a0`，是**祖辈分支**，落后 51 个提交（含已废弃的 `agent/` 架构） |
| 自动化测试 | 409 项 / 26s（2026-12-04 实测） |
| 部署 | RN=`pcc-server`(18788)、CC=`pcc-client`(8788)，代码与 `4f40a2d` 逐字节一致 |

> ⚠️ **不要合并 `main`**。它保留了常驻 Agent 架构与 `agent/` 目录，是 2.0 已被推翻的形态。
> 若要迁默认分支，应把 `pcc/2.0-implementation` 设为默认，而不是把 `main` 合进来。

---

## 2. 阶段概览（12-01 → 12-04，51 个提交）

| 日期 | 提交数 | 阶段 | 关键内容 |
|---|---|---|---|
| 2026-12-01 | 10 | 架构纠偏 | `1c45eee refactor!` 取消常驻 Agent → 本机/SSH 执行器；`9403361` 文档同步；PTY 会话回收、远端 builtin 投递 |
| 2026-12-02 | 3 | 双角色 + 基础能力 | `4425221` 双角色架构 + 真实资源仪表盘 + 账户安全闭环；`5d4cf8e` 部署到 CC 并修实机反馈 |
| 2026-12-03 | 16 | p3/p4/p5 主体 | 四合一订阅（表结构/产物读取/下发/管理界面）；证书扫描器；端口规划器；配置应用引擎；一键全协议部署；Agent Egress（命名沿用）；Hiddify 风格 UI 重做 |
| 2026-12-04 | 22 | 真机联调 + 内核 CLI 接入 | 整机出口修复、原生面板直达、订阅拉取 500 三层根因、多服务器隔离、内核 `kctl.sh` 接入与硬门禁、脱敏、状态文档 |

---

## 3. 关键事故与修复（必须记住的教训）

### R-01 · 2026-12-04 · CC 的 sing-box 客户端配置一度损坏

- **现象**：`duplicate outbound tag`，配置校验失败，服务起不来。
- **根因**：PCC 的片段路径（`90-pcc-<prefix>.json`）与 sing-box 的 CLI 导入路径对**同一来源**重复写入。
- **恢复**：从备份恢复 → 用 `share-state/sub.json` 的 65 tag 快照 diff 出真正新增的 3 个节点精确删除 →
  用项目自己的 `client.sh` 重建 outbounds。终态 52 节点 / 65 outbound / check OK / 服务 active。
- **代码修复**：`client_sub.cli_import_supported()` 增加硬门禁 —— 内核必须显式声明
  `client.import.isolated === true` 才走 CLI；新增 16 项单测锁死。
- **详见**：`docs/PCC_CLI_V1_INCIDENT.md`、`../decisions/architecture-decisions.md` D-009

### R-02 · 2026-12-04 · mihomo 生产配置被测试误写

- **根因**：测试时把项目变量 `CLI_ROOT` 与适配层变量 `CLIENT_ROOT` 混淆，沙箱未生效，
  两个 provider 文件写进了 CC 的生产客户端目录。
- **恢复**：用项目自己的删除路径清理，provider 回到 3 个、订阅回到 3 条、`mihomo -t` 通过。
- **教训**：沙箱必须核对**变量名**，且操作前后比对生产文件 mtime。
- **衍生**：此前"mihomo CLI 导入是假成功"的错误结论由此产生并已被推翻（见 `../issues/resolved.md` R-02）。

### R-03 · mihomo 订阅通道生成非法 YAML

- 提交 `1f17a14`。根因是读错了文件类型（把 provider 文件当订阅内容），已修 + 3 个回归测试。

### R-04 · 订阅拉取 500 的三层根因

- 提交 `cba4846`：服务端握手阻塞、自签证书、链路抖动三层分别修。

### R-05 · 整机出口静默失败

- 根因：`update_role()` 不重建 unit → `ProtectSystem=full` 让写 `/etc/environment.d/` 失败。
- 修复：`ffa8dbb`。另记录：`/etc/environment.d/` **不能**带 `export`（与 `/etc/profile.d/` 不同）。

---

## 4. 四个内核项目的改动（唯一一次）

四个内核各自**只新增 1 个文件** `kctl.sh`，不改既有文件。

| 项目 | 当前提交 | kctl.sh 实测行数 |
|---|---|---|
| sing-box-core | `b20c374` | **506** |
| mihomo--core | `86e749f` | **675** |
| xray--core | `38ac5fe` | **465** |
| hysteria2-core | `515dee0` | **345** |

> ⚠️ **历史文档行数互相矛盾，以本表为准**（2026-12-04 实测 `wc -l`）：
> `docs/KERNEL_PROJECTS_CHANGESET.md` 记 646/453（旧提交 `d08288f`/`ecdd6b7`），
> `docs/PROJECT_STATUS.md` 记 690/465。正确值是 675/465。

详细变更清单见 `docs/KERNEL_PROJECTS_CHANGESET.md`（注意上述行数偏差），
逐曲线证据见 `../capabilities/cli-interface.md`。

---

## 5. 阶段二（2.1）开发记录

| 提交 | 内容 |
|---|---|
| `edf3e56` | 知识库 25 份档案入库（阶段一产物） |
| `80b9683` | 角色能力闸门 + 配置原文只读查看 + 备份归档列表/恢复 |
| `56059c5` | 订阅同步回执不再虚假成功 |
| `3e8b5f7` | 首页最近活动聚合（任务 + 审计） |

测试从 409 → **449 项**全绿；前端 `tsc` 零错误、`vite build` 通过。
新增模块：`configs.py`、`api_configs.py`、`activity.py`；路由 86 → 90。

## 6. 本知识库的建立

| 日期 | 事件 |
|---|---|
| 2026-12-04 | 建立 `docs/engineering-knowledge/`，四内核只读复审 + PCC 架构档案 + 能力矩阵 + 问题台账 + 决策记录 |

变更明细见 `knowledge-changelog.md`。
