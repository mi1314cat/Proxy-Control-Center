# 跨仓库任务总表（PROJECT-BOARD）

> 主 Agent 维护。每次子代理交付后更新。**这是任务调度的唯一真源**，
> 详细背景看 `cores/*.md`、`capabilities/*.md`、`issues/*.md`。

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

### 批次 2（待批次 1 审核后）
- sing-box V-22 `install.sh` 未定义 `$ARROW` / `close_port`（安装器半失败）→ 需产品确认是否动安装器
- sing-box V-21 `batch.sh` 永远 exit 0；V-24 `ExecReload` 残留
- mihomo V-32 修复（订阅重建 no-op）
- xray V-42 能力声明修正 / V-43 分发策略
- hysteria2 V-64 快捷方式指向
- PCC 队列：Sing-box 来源展示 → Mihomo Provider 树 → 常驻日志 → 历史指标 → 工作区统一 → UI 收敛

### 批次 3（需用户决策，暂停）
- V-02 sing-box 原生 JSON 加前缀（改 `src/client/client.sh`）
- V-10 VERSION 机制（影响所有已装机器的更新链）
- V-00 kctl.sh 分发（改三家安装器）

## 三、状态

| 任务 | 状态 | 分支 | commit | 备注 |
|---|---|---|---|---|
| T-D1 | ✅ 已交付并通过审核 | `pcc/2.1-min-fixes` | `3e3a6c4` | 1 行修复 `import re`；主 Agent 已复核 diff |
| T-D2 | ✅ 已交付（核验） | — | — | V-64/V-65/V-62 全部成立；**修正了 V-65 的表述**（find 对单文件会求值，真实缺陷是 append 使 mtime 恒新 + 无法裁剪行） |
| T-A1/A2 | 执行中 | `pcc/2.1-min-fixes` | — | — |
| T-B1/B2 | 执行中 | `pcc/2.1-min-fixes` | — | — |
| T-C1/C2 | 执行中 | `pcc/2.1-min-fixes` | — | — |
| T-E1 | 已下发，执行中 | `pcc/2.1-optimization` | — | — |
| R-1 独立审核 | 待批次 1 交付后启动 | — | — | Beam Contributor |

## 四、审核要求（主 Agent 逐条检查）

1. 修改范围是否越界（尤其内核仓库只许改指定文件）
2. 是否有可复现的前后对比证据
3. 测试是否真的能失败（不是形式测试）
4. 是否引入配置覆盖风险
5. 是否与其它仓库的改动冲突
6. 未通过的不得标记完成
