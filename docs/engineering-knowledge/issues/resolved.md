# 已解决问题清单

```text
核验日期：2026-12-04
收录标准：问题已修复**且有验证证据**。修复方式、提交、验证方法必须齐全。
```

---

## R-01 · sing-box 客户端配置被 PCC 双路径写坏（`duplicate outbound tag`）

- **发生**：2026-12-04，CC（客户端机）
- **现象**：`sing-box check` 失败，`duplicate outbound tag`，客户端服务起不来
- **根因**：PCC 的片段路径（`90-pcc-<prefix>.json`）与 sing-box 自己的 CLI 导入路径
  对**同一来源**重复写入同一批节点
- **修复**：`client_sub.cli_import_supported()` 增加硬门禁 ——
  内核必须在 `capabilities.commands["client.import"]` 里**显式** `isolated: true` 才走 CLI；
  否则一律回退到 PCC 的片段路径。新增 16 项单测锁死。
- **提交**：`8f9ada9 feat(cli): PCC 接入内核统一 CLI（kernelcli）+ 一条硬约束`、
  `4fcf2ac docs: 事故记录`
- **验证**：单测 16 项；真机恢复后 52 节点 / 65 outbound / check OK / 服务 active
- **状态**：已解决（决策记录 D-009）

## R-02 · 「mihomo CLI 导入是假成功」的错误结论

- **发生**：2026-12-04
- **错误结论**：`client.sh sub` 返回成功却没有 provider 落盘
- **真实原因**：测试时把项目变量 `CLI_ROOT` 与适配层变量 `CLIENT_ROOT` 混淆，
  文件落到了别的目录，然后在错误的路径上找
- **修复**：无需改代码；重测方法纠正为「用真实客户端目录副本 + `CLIENT_ROOT` 指向副本」
- **验证**：基线 3 provider → 导入 A 得 `a_yaml.yaml`、导入 B 得 `b_yaml.yaml`；
  删其一另一个完好；`mihomo -t` 通过
- **状态**：已解决（结论已推翻，记录在 `unverified.md` U-01）

## R-03 · mihomo `client remove` 静默不删却报成功

- **发生**：2026-12-04 前
- **根因**：`subs_get`（`client.sh:179-190`）只按 `prefix` 精确匹配；调用方通常只知道
  导入时自己传的 source-id，于是匹配不到 → 什么都不删但仍返回成功
- **修复**：`kctl.sh:465-495` 改为按 `prefix / id / name` 三元解析；
  `rm` 同时尝试 `$prefix` 与 `$sid` 两种命名（`:501-503`）；幂等判据接受两种
- **提交**：`86e749f fix(cli): resolve source aliases on removal; declare per-provider isolation`
- **验证**：真实客户端目录副本上，用**非 prefix 的 sx-a** 删除 → provider 5→4，
  A 残留 0，B 完好
- **状态**：已解决

## R-04 · xray 客户端无法按来源隔离

- **发生**：2026-12-04 之前
- **根因**：`xbd node sub <url>` 只导节点不登记来源；第二参数（组名）才是登记开关，之前没传
- **修复**：适配层传组名（不改 xray 上游）；`kctl.sh` 随后声明 `client.import.isolated=true`
- **提交**：`38ac5fe`
- **验证**：副本上导入 ONE → 订阅 1 条 `nodes[]=1`；导入 TWO → 订阅 2 条；删 ONE → 节点 12→11，
  另一来源完好
- **状态**：已解决（但「来源删除」的 CLI 门面仍缺，见 `client-capabilities.md` §2.1）

## R-05 · 订阅拉取 500（三层根因）

- **提交**：`cba4846`
- 服务端握手阻塞 / 自签证书校验 / 链路抖动三层分别处理
- **状态**：已解决

## R-06 · 整机出口静默失败

- **根因**：`update_role()` 不重建 unit → `ProtectSystem=full` 导致写 `/etc/environment.d/` 失败
- **修复**：`ffa8dbb`
- **附注**：`/etc/environment.d/` **不能**带 `export`（与 `/etc/profile.d/` 不同）
- **状态**：已解决

## R-07 · 内核能力判定谎报「支持」

- **现象**：未安装客户端的机器上，`capabilities` 仍报 `client.import supported=true`
- **修复**：
  - mihomo：要求 `client.sh` **且**客户端配置目录存在；并从客户端根推导
    `CLI_CONF/CLI_PROVIDERS/CLI_NODES/CLI_SUBS/CLI_BIN`，保证"探测"与"执行"用同一套路径
  - xray：要求 `xbd` **且**客户端前缀目录含 `nodes/`
- **提交**：`e622980`（mihomo）、`c61cadf`（xray）
- **验证**：无客户端安装 → `supported=false`；真实布局 → `supported=true`；四家契约回归全 PASS
- **状态**：已解决（但 mihomo 的 `client import` 仍缺 `CLI_CONF` 校验，见 `verified.md` V-35）

## R-08 · mihomo 订阅通道生成非法 YAML

- **提交**：`1f17a14 fix(sub): mihomo 订阅通道生成非法 YAML（真机踩坑）`
- **根因**：读错文件类型（把 provider 文件当订阅内容）
- **验证**：3 个回归测试
- **状态**：已解决

## R-09 · 错误结论：mihomo `_ca_regen_sub` 曾被认为可用

- **演变**：早期审计记录"`server.sh:1424-1429` 宣称的订阅重建实际不生效"。
  本次复核确认：该判断**成立**（路径判据失效，`server.sh:1433`），
  已从"疑似"升级为确证（`verified.md` V-32）。
- **状态**：判断成立，**问题未修复**（不属于 resolved，仅记录结论演变）

---

## 未修复但已降级为「不必修」的判断

| 历史结论 | 现裁定 |
|---|---|
| 「xray `node.sh` 用 `command -v xray` 判断，生产机只有 `xrayls` 会失败」 | 现代码有 `/usr/local/bin/xray` 兜底；真正的历史 bug 是 `-c` 与 `-confdir` 口径不一致，已修（`unverified.md` U-08） |
| 「sing-box 根目录判定同时要求 `conf/`+`bin/`」 | 从未如此；历史是 `config.json`，现已放宽（`unverified.md` U-06） |

---

## 阶段二（PCC 2.1）本批解决

## R-10 · 角色能力只在 UI 生效，服务端不拦

- **问题**：`role.py` 的能力矩阵只被 UI 裁剪与少数 API 使用；`POST /api/actions`、
  `node.delete`、`share.manage` 等破坏性端点没有服务端校验，client 实例可派发 server 专属动作。
- **修复**：`role.capability_for_action()`（动作→能力，`role=any` 按当前角色推导）+
  `POST /api/actions` 派发前校验 + 三个破坏性端点 `_require_capability()`；越权返回 `403 role_denied`。
- **提交**：`80b9683`
- **验证**：`tests/test_role_guard.py` 9 项（含"闸门必须先于查库"的断言，用 `ctx.db=None` 证明）

## R-11 · 「配置原文只读查看」缺口关闭

- **问题**：`05-known-issues`/状态文档里长期挂着的缺口 #1，Web 看不到内核真实配置。
- **修复**：`configs.py` + `api_configs.py` + ConfigTab 查看器。**只读**、只允许 manifest
  `config_path` 之下、realpath 防越界、256KB 截断、默认脱敏（`redact=0` 才给原值）、
  仅允许查看本实例角色、读取记审计。
- **提交**：`80b9683`
- **验证**：`tests/test_config_view.py` 12 项（含 `../` 与 `/etc/passwd` 越界必须 400）

## R-12 · 订阅同步的虚假成功回执

- **问题**：`client_sub.sync()` 对一个来源处理完就无条件写 `last_result="已同步"`，
  即使 mihomo/xray 通道全部因"不支持安全写入"被拒绝，来源列表仍显示成功。
- **修复**：`summarize_results()` —— 全部成功才「已同步」；部分成功/全部失败如实写；
  dry-run 写「预览」；空通道写「无可用通道」。CLI 导入增加"节点数未增长"警告。
- **提交**：`56059c5`
- **验证**：`tests/test_client_sub.py` 新增 5 项

## R-13 · 备份归档目录仍指向已废弃的 Agent 路径

- **问题**：`builtins.BACKUP_DIR` 默认 `/var/lib/proxy-control-center-agent/backups`（常驻 Agent 时代）。
- **修复**：`_backup_dirs()` 候选链（`PCC_BACKUP_DIR` → 旧 `PCC_AGENT_BACKUP_DIR` →
  `PCC_DATA_DIR/backups` → 新默认 → **旧目录只读兼容**），新归档写第一个候选；
  新增 `list_backups()` 与 `GET /api/hosts/{id}/backups` + 「备份归档」表格与恢复按钮。
- **提交**：`80b9683`
- **验证**：`tests/test_backups.py` 8 项（含"旧目录归档仍可列出"）

## R-14 · 首页「最近活动」缺失 + 聚合时踩到 `to_dict` 的 JSON 解析

- **问题**：首页只有失败任务，看不到刚发生的操作。
- **修复**：`activity.collect()` 合并 tasks + audit；`GET /api/activity`；Dashboard 时间线卡片。
- **过程中发现的真 bug**：`db.to_dict()` 已把 `detail` 解析成 dict，`_audit_item` 按字符串处理
  `detail.startswith("{")` 会抛 `AttributeError`，被上层 `except` 吞掉后**整块活动静默变空**。
  已改 `_detail_text()` 兼容 dict/str，并由测试锁定。
- **提交**：`3e8b5f7`
- **验证**：`tests/test_activity.py` 6 项

## R-15 · 新测试用"重载 pcc.* 模块"污染了其它测试

- **现象**：新增测试在 `setUpClass` 里 `del sys.modules['pcc.*']`，导致后续测试模块持有
  另一份 `pcc` 对象，`test_kernelcli` / `test_manifests` 由绿转红。
- **修复**：改为直接改 `CONFIG.role` 再恢复，不再重载模块。
- **教训**：**不要为了让本测试隔离而重载共享模块**；隔离测试状态用配置注入，不动模块表。

## R-16 · Hysteria2「只读」解除 + `requires_backup` 从"愿望"变成真行为

- **发生**：2026-12-05（用户授权）
- **背景（两件事，同一次收尾）**
  1. D-006 让 HY2 在 UI 上只读，于是用户"点得动"的只有另外三家；用户明确说
     "只要最后可以用就行……让我能知道自己在干什么"。
  2. 清单里 16 条 `requires_backup: true` 的动作（4 内核 × `config.restore` +
     `core.uninstall.*`）**实际没有任何备份**：前端只有一句"请先自己备份"的提示。
     标记是愿望，不是行为。
- **修法**
  1. 解除只读：`KernelWorkspace` 的 `READONLY` 集合清空；HY2 保留一句诚实说明
     （`Hy2IntroBar` + Badge「单协议内核」）——**仍不做客户端订阅/导入**。
  2. 新增只读聚合 `server/pcc/hy2.py` + `GET /api/client/hysteria2/overview`，
     数据只来自 kctl 三条只读命令，kctl 不可用/版本旧/字段缺失一律
     `available=false` 或 `partial=true` + reason。
  3. `core.uninstall.client` 删除，改 `uninstall_client: absent`
     （它唯一能触达的「4→4 卸载全部」会连服务端一起清）。
  4. `requires_backup` 真正落地：`server/pcc/backup.py` 在**派发前**复用既有
     `config.backup` builtin 打快照；失败 → `409 backup_failed` 且**不创建任务 /
     不开终端**；成功 → 路径写进任务日志与审计（`/api/actions` 响应也带 `backup`）。
- **提交**：见 `WORK-STATE.md`「七、提交记录」本次提交
- **验证**：`tests/test_hy2.py` 21 项（kctl 可用 / 不可用 / 部分字段缺失 三态）、
  `tests/test_backup_guard.py` 15 项（快照成功 / 失败不派发 / PTY 同款闸门）、
  `tests/test_manifests.py` +2 项（absent 不渲染卸载入口）；总数 583 → 621 全绿
- **状态**：已完成（决策记录 D-006 修订块）
