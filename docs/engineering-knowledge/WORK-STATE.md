# 工作状态（WORK-STATE）

> **任何新会话：先读这份文件，再核对 `git status`。**
> 项目进度不允许只存在于聊天记录里。

```yaml
最后更新: 2026-12-04
阶段: 阶段二 · PCC 2.1 审计与优化（进行中，已完成前 3 批）
PCC 分支: pcc/2.1-optimization
PCC HEAD: 3e8b5f7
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

测试总数：409 → **449 项全绿**。前端 `tsc` 零错误、`vite build` 通过。
路由 86 → 90；新增模块 `configs.py` / `api_configs.py` / `activity.py`。

## 三、进行中

无（本批已收尾并提交）。下一批按下面队列继续。

## 四、下一项任务（明确，按序执行）

| 顺序 | 优先 | 事项 | 说明 |
|---|---|---|---|
| 1 | P1 | ~~Mihomo/Xray 客户端多来源导入~~ → **改为**：客户端同步的"内核原生 CLI 直调"路径 | `kctl.sh` 生产不存在（V-00），但 `client.sh sub` / `xbd node sub` 是内核已有的非交互入口（C 类）。PCC 可在**严格预检**下直接调用：客户端安装目录必须存在、CLIENT_ROOT 必须指向客户端根（防 V-30 的 `ROOT` 回落）、prefix 必须由 PCC 指定、失败必须回滚 |
| 2 | P1 | Sing-box 订阅来源展示 | 客户端订阅面板按来源分组展示 prefix/节点数/最近同步结果（数据已有，纯前端 + 一个聚合字段） |
| 3 | P2 | Mihomo Provider / 策略组结构化展示 | 读 `providers/*.yaml` + `config.yaml` 的 `proxy-groups`，只读树形展示 |
| 4 | P2 | 常驻日志视图 | 用 `journalctl -u <unit> -n N` 的只读采集 + SSE 追加，不做无限滚动全量 |
| 5 | P2 | 内核维度历史指标 | metrics 表按 project_id 采样（PCC 自己的采样器，不碰内核） |
| 6 | P2 | 三个内核工作区交互统一 | Workspace 的 Tab 顺序/空态/动作分组对齐 |
| 7 | P3 | UI 组件统一 | 按钮/卡片/状态/空态/错误提示收敛到 `components/ui.tsx` |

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

## 八、新会话接手检查清单

1. `git -C <PCC> status --porcelain` 是否干净；HEAD 是否仍是上表最后一个提交
2. 四个内核 `rev-parse --short HEAD` 是否仍为 b20c374 / 86e749f / 38ac5fe / 515dee0
3. `python3 -m unittest discover -s tests` 是否 449 项全绿
4. `cd web && npx tsc --noEmit && npm run build` 是否通过
5. 从「四、下一项任务」第 1 项继续
