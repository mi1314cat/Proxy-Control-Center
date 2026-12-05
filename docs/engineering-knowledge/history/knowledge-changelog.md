# 知识库变更记录

> 只记录本知识库（`docs/engineering-knowledge/`）自身的变更。
> 项目代码的变更见 `development-changelog.md`。

---

## 2026-12-04 · 首次建立（v1.0）

### 触发
第一阶段的「四个内核项目全面学习与技术认知建立」任务。

### 方法
- 4 个只读子代理（每内核 1 个），全部静态审阅 + 允许的只读校验（sing-box 用真实 1.14.1 内核跑
  `check -c`）
- 主代理独立做 PCC 侧架构分析，并对子代理结论**逐条抽查**（见各 core 档案 §14）
- 只读核对真机 RN/CC（systemctl status、目录列举、kctl.sh 存在性）

### 新增文件（21 个）

| 目录 | 文件 |
|---|---|
| 根 | `README.md`、`project-map.md` |
| `cores/` | `sing-box.md`、`mihomo.md`、`xray.md`、`hysteria2.md` |
| `capabilities/` | `protocol-matrix.md`、`server-capabilities.md`、`client-capabilities.md`、`cli-interface.md` |
| `architecture/` | `config-management.md`、`subscription-flow.md`、`deployment-flow.md`、`service-management.md` |
| `pcc/` | `architecture.md`、`backend.md`、`frontend.md`、`server-client-roles.md`、`integration.md` |
| `issues/` | `verified.md`、`unverified.md`、`resolved.md` |
| `decisions/` | `architecture-decisions.md` |
| `history/` | `knowledge-changelog.md`、`development-changelog.md` |

### 本版确立的结论（相对历史文档的修正）

| 项 | 历史说法 | 本版结论 |
|---|---|---|
| mihomo kctl 行数 | 646（CHANGESET）/ 690（PROJECT_STATUS） | **675**（实测 `wc -l`） |
| xray kctl 行数 | 453 | **465** |
| PCC 后端文件数 | 47 | 全量 **61**（47 只是 `server/pcc/` 顶层） |
| 「xray 根目录判定要求 conf/+bin/」 | 曾是"问题" | **不成立**，历史谓词是 `config.json` |
| 「xray 缺按来源删除，已由 xbd 组名解决」 | 已解决 | **表述错误**：组名只做登记，`xbd` 无删除命令 |
| 「mihomo 导入假成功」 | 曾记为缺陷 | **已推翻**：变量混淆导致的测量错误 |
| 「缺 `conf/lib/nodes.py` 导致 server nodes 报错」 | 问题 | **半真实**：文件确实常缺，但 kctl 有 fallback |
| `kctl.sh` 可用性 | 假定已就绪，只差声明 `isolated` | **生产机上基本不存在**（未随安装下发） |
| sing-box 原生 JSON 不限前缀的影响 | "多服务器同名覆盖" | 更严重：台账前缀靠猜（`SB`）→ 会**连带删另一台的节点** |

### 本版新增的确认问题（相对历史）
共 51 条，其中 3 条 P0：

- `V-00` kctl.sh 未随安装下发（跨内核/PCC）
- `V-10` sing-box `VERSION` 失效 → 热更新断死
- `V-30` mihomo `CLIENT_ROOT` 回落 `ROOT` → 可能覆盖服务端配置

### 未做（本阶段明确不做）
- 未修改任何内核代码/配置/服务
- 未修复任何已确认问题（只记录）
- 未开始 PCC 2.1 功能开发
- 未执行需要写入才能验证的项目（列为 `unverified.md` + 复现条件）

### 未覆盖 / 认知缺口
| 缺口 | 影响 |
|---|---|
| 无真实连通性验证（四家所有协议的"能否连上"） | 协议矩阵只能标「已实现未验证」 |
| CDN / Argo / 反向代理实链 | xray 的差异化能力只到代码级 |
| Share-Service 内部实现 | 只按 HTTP 契约对接，原子性未验 |
| PCC 前端无浏览器验收 | UI 只做静态结构核验 |
| `agent/` 旧血脉（`main` 分支）未复审 | 不建议使用，未建档 |
