# PCC Core CLI v1.0 · 推进报告（P0 已验证）

> 时间：2026-12-04 · 测试机：RN（专用测试服务器）
> 本次已完成：**5 个未核实问题的准确答复** + **发现并修复 1 个真实产品 bug** + **sing-box kctl.sh 全流程真机验证**

---

## 一、五个待核实问题：准确答复

| # | 问题 | 结论 | 证据 |
|---|---|---|---|
| 1 | mihomo `client.sh sub <url>` 在完全非交互下能否成功 | **能** ✅ | RN 沙箱实测：`CLI_ROOT=/tmp/mh bash src/client.sh sub <url> </dev/null` → 生成 `conf/config.yaml`（1947B）、登记订阅（prefix=`sub_yaml`、name 来自 `CLIENT_SUB_NAME`）、`mihomo -t` 校验通过；连续 2 次结果一致（幂等） |
| 2 | mihomo `subs_del` 是否连带删 provider 文件 | **不删**（只删 `subscriptions.json` 里的记录） | `src/client.sh:359-372` 的 python 片段只过滤 `.subscriptions`，无删文件动作 → **kctl 必须自己补删 provider 与节点记录** |
| 3 | sing-box `SB_SUBS_PREFIX` + `add` 是否端到端零交互 | **是** ✅ | RN 实测：`SB_SUBS_PREFIX=t1 client.sh add <url> </dev/null` → 20 个节点 `node-t1-*`、台账登记、二次导入不重复。另外 `sb_pick_proxy()` 有 `[[ -t 0 ]] \|\| return 0`，非交互自动直连 |
| 4 | `xbd node remove` 收编号还是名字 | **两者都收**（`<编号\|文件名>`），且**拒绝删除当前节点** | `Client/lib/actions.sh:1373-1388`；同时会清理 `runtime/subs.json` 引用 |
| 5 | 各家 restart 的断流窗口 | **未测**（需要业务流量才能有意义）；已知：mihomo `apply_change` = 全量重建 + 严格校验 + 回滚 + restart；sing-box/xray 都是 `systemctl restart` | 代码证据；实测留待有真实流量时 |

### 额外纠正：xray 的来源隔离是**原生**的

审计原稿曾计划让 kctl 自建 `.kctl-sources.json` 映射。实际 `Client/lib/subs.py` 已有完整订阅注册表：

- `subs_path()` → `<prefix>/runtime/subs.json`
- `add_sub()` 字段：`id / name / prefix / url / kind / **nodes[]** / added_at / last_ok / last_error`
- `set_nodes()` 更新该订阅带来的**节点文件列表**
- `unique_prefix()` 保证前缀不冲突

→ **`client list` 直接读 `subs.json`；`client remove` 按 `nodes[]` 精确删文件**，既准确又零改动。已通知正在写 xray 适配层的子代理按此修正。

---

## 二、发现并修复的真实产品 bug（PCC）

### 症状

mihomo 的四合一订阅通道生成的是**非法 YAML**，真机表现为 mihomo 客户端导入直接 `ScannerError`：

```
yaml.scanner.ScannerError: while scanning a simple key
  in ".../sub.yaml", line 16, column 3:
      anytls://0647a947-...@203.0.113.10:25684?...
could not find expected ':'
```

### 根因（实测证据）

`server/pcc/sub_content.py` 的 `_collect_mihomo()` 优先读取 `out/*_subscribe.yaml`。
但这类文件是**分享服务用的模板**：

```yaml
proxies:

# AnyTLS-01
  - name:            ← 名字是空的（分享时才填）
    type: anytls
  anytls://uuid@ip:port#AnyTLS-01   ← 还混着 URI 行
```

真正的客户端配置是 `out/*_client-<编号>.yaml`（`name/type/server/port` 齐全）：

```yaml
proxies:
  - name: 🇺🇸 M-AnyTLS01-TLS
    type: anytls
    ...
```

### 修复

`_collect_mihomo()` 重写：

1. 优先 `out/*_client-*.yaml`；
2. 一律跳过 `*_subscribe.yaml` 与任何含 `xxx://` URI 行的文件；
3. 跳过 `- name:` 为空的条目；
4. 按 name 去重。

### 修复前后对比（RN 真机）

| | 修复前 | 修复后 |
|---|---|---|
| 字节数 | 7022 | 5904 |
| YAML 合法性 | ❌ 非法（第 16 行 ScannerError） | ✅ 合法 |
| proxies 数 | 空名 + 混 URI | **18 个，全部有名** |
| 空 name | 有 | 无 |
| URI 行混入 | 有 | 无 |

测试同步更新为 15 项（新增"跳过模板""优先 client 片段""去重"三个回归用例）。

---

## 三、sing-box `kctl.sh`：P0 完成并真机验证

新增文件：`/root/deepseek/phase0-audit/src/sing-box-core/kctl.sh`（506 行，**未修改任何现有文件**）

### 服务端模式（RN 真实安装）

```
version      → project 53ce47a9f804 / core sing-box 1.14.7
capabilities → role=server，client.* 均 unsupported + 原因
status       → node_count=21，sing-box.service active/enabled
server nodes → 21 个节点（id/protocol/port/file）
service status → active/enabled
```

### 客户端模式（RN 沙箱，CLIENT_ROOT 隔离）

| 测试 | 结果 |
|---|---|
| `client list` | 20 节点 + 订阅台账（prefix/nodes_found 正确） |
| `client import --prefix t2` | 20→40，`node-t2-*` 与 `node-t1-*` **互不覆盖** |
| `--dry-run` | 不写任何文件（t3 节点数=0） |
| `client remove --source-id t2` | 精确删 20 个节点 + 60 个文件，**t1 完好无损** |
| 删除不存在来源 | `ok:true, removed:false`，退出码 0（幂等） |
| 导入不存在的 URL | `INTERNAL`，已有节点不受影响 |
| 早期错误（错误的 SINGBOX_ROOT） | `DEPENDENCY_MISSING` + 退出码 7，且**仍是 JSON** |
| 参数错误 / 未知命令 | 退出码 2 / 3 |

### 过程中修掉的两个自身 bug

1. **显式 `SINGBOX_ROOT` 指向无效目录时静默回退**到默认路径 → 改为直接 `DEPENDENCY_MISSING`（否则"以为用的是 A，实际用了 B"）；
2. **`--json` 解析发生在根目录发现之后** → 早期错误走了人类可读分支，调用方拿不到 JSON → 改为在任何逻辑之前解析。

### 一个"如实拒绝"

sing-box 的前缀隔离与订阅登记**只对 http(s) 来源生效**（`client.sh:1177` 的前缀逻辑在 `[[ $src =~ ^https?:// ]]` 分支内）。本地文件导入既不前缀也不登记 → 会产生"无法按来源删除"的节点。
因此 `client import --file` 返回 **`UNSUPPORTED`（退出码 3）+ 明确原因**，不伪造能力。

---

## 四、其余三个项目的适配层现状

| 项目 | 文件 | 行数 | `bash -n` | JSON 自检 | 我的复核 |
|---|---|---|---|---|---|
| sing-box | `kctl.sh` | 506 | ✅ | ✅ | **已真机全流程验证** |
| mihomo | `kctl.sh` | 644 | ✅ | ✅ | 待我逐条复核（子代理已交付） |
| hysteria2 | `kctl.sh` | 344 | ✅ | ✅ | 待复核；只读存根，`role` 字段缺失需补 |
| xray | — | — | — | — | 子代理仍在写（已下发 subs.json 纠正） |

三个新文件在各项目里都是**未跟踪的新文件**（`?? kctl.sh`），没有任何既存文件被改动：

```
sing-box-core    ?? kctl.sh
mihomo--core     ?? kctl.sh
hysteria2-core   ?? kctl.sh
xray--core       （尚未生成）
```

---

## 五、对设计报告需要修订的地方

| 原结论 | 修订 |
|---|---|
| mihomo 需要 `M_SERVER_NAME` | **不需要**，`M_TAG_PREFIX` 已存在（`src/lib/env.sh:592`） |
| xray 需自建 `.kctl-sources.json` | **不需要**，`runtime/subs.json` 原生记录 `nodes[]` |
| sing-box 文件导入可用 | **不可用**（无前缀、无登记）→ 如实拒绝 |
| mihomo `subs_del` 可能连带删 provider（待确认） | **确认：不删**，kctl 必须补删 |
| PCC 只需接 CLI 即可 | 另发现 **PCC 自身 mihomo 内容生成 bug**（已修，见第二节） |

---

## 六、下一步（我建议的顺序）

1. **复核 mihomo / hysteria2 两个 kctl.sh**（我逐条读 + 沙箱实测，约 0.5h）
2. **完成 xray kctl.sh**（子代理在写，按 `subs.json` 方案）
3. **四个 kctl 统一回归**：同一套用例跑一遍（version/capabilities/status/list/import-dryrun/remove-idempotent/错误码）
4. **PCC 接入**：新增 `exec.kind=cli`，先用 sing-box 打通；旧 PTY 路径保留可回退
5. 之后才是服务端 `node create` 等 P6 项

> 本轮所有写入都发生在 **RN 测试机**与 **/tmp 沙箱**；RN 上的测试残留（临时目录、本地 HTTP 服务、测试订阅、误建的 `mihomo-client` 目录）已全部清理，测试订阅已从台账删除。
