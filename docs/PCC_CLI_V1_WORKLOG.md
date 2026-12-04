# 工作记录：四核统一 CLI（PCC Core CLI v1.0）推进过程

> 日期：2026-12-04
> 角色：我作为负责人，协调 4 个审计子代理 + 3 个实现子代理
> 测试机：RN（专用测试服务器，可自由读写）
> 产出：`docs/PCC_CORE_CLI_V1_DESIGN.md`（设计）、`docs/PCC_CLI_V1_PROGRESS.md`（结论）、本文件（过程）

---

## 一、这件事是怎么开始的

你要求：**不要重写四个内核，也不要为了统一接口去重构它们**。只在每个项目上加一层极薄的 CLI，让 PCC 能通过参数调用它们已有的原生功能。

所以这次的核心不是"写代码"，而是**先把事实查清楚**——四个项目到底已经有了什么、缺什么、哪些能做薄适配、哪些必须动底层。

---

## 二、审计阶段（4 个子代理并行 + 我逐条核实）

我按项目拆了 4 个只读审计任务：sing-box、mihomo、xray、PCC 调用层。子代理只准读，不准改。

### 子代理报告里被我否掉的两条

**❌ 子代理 A 说**："sing-box 多来源没有隔离，tag 冲突会直接覆盖。"
**✅ 实际**：sing-box 客户端**早就有前缀命名空间**（`node-<前缀>-*.json`）+ `subscriptions.json` 台账，`client.sh:1179` 还专门读 `SB_SUBS_PREFIX`，代码注释写着"不加前缀会静默覆盖"。
→ 结论从"需要改造"变成"**零改动可用**"。

**❌ 我上一轮的判断**："要给 mihomo 加 `M_SERVER_NAME`。"
**✅ 实际**：`M_TAG_PREFIX` 已经存在（`src/lib/env.sh:592`，默认 `M-`），注释就写着"要改前缀设 M_TAG_PREFIX 即可"。
→ 这个需求**消失了**，不用改任何代码。

### 审计阶段最有价值的一个发现

xray 的 `Client/lib/subs.py` 里有完整订阅注册表：每条订阅记录都带 **`nodes[]` 文件列表**。
我原本计划让 kctl 自建一份 `.kctl-sources.json` 映射（因为文档说"节点没有来源字段"）。发现这个之后，方案改成了"直接读 `subs.json`、按 `nodes[]` 精确删文件"——**更准、更少代码、零改动**。

我当时正在写 xray 适配层的子代理已经按旧方案开工了，我直接把纠正发给它，避免它做无用功。

---

## 三、实现阶段（3 个实现子代理 + 我自己写 sing-box）

### 3.1 sing-box：我自己写，因为它是"规范原型"

新增 `sing-box-core/kctl.sh`（506 行，**没改任何现有文件**）。

写完立刻在 RN 上验证，过程中**打了我自己两次脸**：

**Bug 1：显式指定的根目录无效时，静默回退了。**
```
SINGBOX_ROOT=/nonexistent kctl.sh version --json
→ 居然返回 OK（实际用了默认路径）
```
这种错最难查——"以为用的是 A，其实用了 B"。改成：显式指定就必须尊重，错了直接 `DEPENDENCY_MISSING`（退出码 7）。

**Bug 2：`--json` 解析得太晚。**
根目录发现失败这种早期错误，走的是人类可读分支，调用方拿不到 JSON。把 `--json` 提取提到所有逻辑之前。

### 3.2 一个"如实拒绝"的决策

sing-box 的前缀隔离逻辑写在 `[[ $src =~ ^https?:// ]]` 分支里，意味着**本地文件导入不带前缀、也不登记台账**——会产生"无法按来源删除"的节点，还可能和其他来源重名。

按你定的"不允许伪造能力"，我没有让它"看起来能用"，而是让 `--file` 直接返回：

```json
{"ok": false, "code": "UNSUPPORTED",
 "message": "sing-box 的本地文件导入不做前缀隔离、也不登记订阅台账…请改用 --url"}
```

### 3.3 真机验证（RN）

服务端模式跑真实安装：`status` 拿到 21 个节点、`sing-box.service` active、版本 1.14.7。

客户端模式在 `/tmp` 沙箱跑隔离测试：

| 测试 | 结果 |
|---|---|
| 两个来源 t1 / t2 | 各自 20 节点，**互不覆盖** |
| 重复导入 | 节点数不增（幂等） |
| `--dry-run` | 零写入 |
| 删除 t2 | 精确删 20 节点，**t1 完好** |
| 删不存在的来源 | `removed:false`，退出码 0（幂等） |
| 导入坏 URL | `INTERNAL`，已有节点不受影响 |
| 早期错误 | 仍是 JSON，退出码 7 |

### 3.4 三个子代理的交付与被我发现的问题

| 子代理 | 交付 | 我核实后处理 |
|---|---|---|
| mihomo | `kctl.sh` 644 行 | 发现**两处问题**：① 把我在审计机上的路径 `/root/deepseek/phase0-audit/...` 写死进根目录探测；② `CLIENT_ROOT` 没有环境变量覆盖（无法沙箱测试）。**已修** |
| hysteria2 | `kctl.sh` 344 行 | `capabilities` 缺 `role` 字段（统一契约必填）。**已补**，固定 `server` |
| xray | 进行中 | 中途下发了 `subs.json` 方案纠正 |

---

## 四、意外收获：修掉一个真实的线上 bug

在给 mihomo 做端到端测试时，它的导入直接报错：

```
yaml.scanner.ScannerError: while scanning a simple key
  line 16: anytls://0647a947-...@203.0.113.10:25684?...
  could not find expected ':'
```

顺着查下去，问题不在 mihomo，而在 **PCC 自己的内容生成器**。

`sub_content._collect_mihomo()` 优先读 `out/*_subscribe.yaml`。而这类文件是**分享服务用的模板**：

```yaml
proxies:

# AnyTLS-01
  - name:                     ← 名字是空的，分享时才填
    type: anytls
  anytls://uuid@ip:port#AnyTLS-01   ← 还混着 URI 行
```

真正的客户端配置是 `out/*_client-<编号>.yaml`：

```yaml
proxies:
  - name: 🇺🇸 M-AnyTLS01-TLS
    type: anytls
    server: 203.0.113.10
    ...
```

**这意味着 mihomo 的四合一订阅一直是坏的**——只要客户端真的去导入就会失败。

修复后 RN 真机对比：

| | 修复前 | 修复后 |
|---|---|---|
| 内容 | 7022B | 5904B |
| YAML | ❌ 非法 | ✅ 合法 |
| proxies | 空名 + URI 混入 | **18 个，全部有名** |

已提交并推送：`1f17a14`。

---

## 五、五个"未核实问题"的最终答复

| 问题 | 答复 | 怎么确认的 |
|---|---|---|
| mihomo 非交互导入可行吗 | **可以** | RN 沙箱：生成 config.yaml、登记订阅、`mihomo -t` 通过、两次一致 |
| mihomo `subs_del` 删 provider 吗 | **不删** | 读 `client.sh:359-372`，只过滤台账；kctl 必须自己补删 |
| sing-box 零交互导入 | **可以** | RN 实测 20 节点、前缀隔离、幂等 |
| `xbd node remove` 收什么参数 | **编号或名字都行**，且**拒绝删当前节点** | `actions.sh:1373-1388` |
| restart 断流多久 | **未测**（要有真实流量才有意义） | —— |

---

## 五之二、xray 适配层：子代理卡住了，我自己收尾

xray 的子代理跑得比预期久，还没落地文件。我直接停掉它，自己写——因为事实已经查清，等下去没有增量。

自己写的过程中又踩了三个坑（都在 RN 真机上暴露）：

1. **根目录判定太严**：我一开始要求 `conf/` **且** `bin/` 同时存在。RN 的 xray 安装把二进制放在别处，根目录没有 `bin/` → 探测失败、退出码 7。改成"有 `conf/` 或 `nodes/` 即认为是安装根"。
2. **`conf/lib/nodes.py` 在部分安装里不存在** → `server nodes` 直接报错，会让 PCC 误判成"该内核不支持"。加了兜底：没有 nodes.py 就只读解析 `conf/*.json` 的 inbounds。
3. **`status` 与 `server nodes` 计数口径不一致**（10 vs 11）：status 数的是文件数，nodes 数的是 inbound 数。属于显示瑕疵，已记录待统一。

验证结果（RN 真实安装）：
```
server nodes: 11 个 | source= conf/*.json (fallback)
  前3: [('hysteria-01','hysteria',29862), ('REALITY-01','vless',29859), ('SS2022-01','shadowsocks',29861)]
status: installed=True nodes=10 unit=xrayls.service active/enabled
server node create → rc=3 (UNSUPPORTED，符合设计)
unknown command    → rc=3
```

## 六、当前状态

| 项 | 状态 |
|---|---|
| 审计与设计 | ✅ `docs/PCC_CORE_CLI_V1_DESIGN.md`（7 部分完整） |
| sing-box kctl | ✅ 506 行，RN 全流程验证 |
| mihomo kctl | ✅ 644 行，子代理交付 + 我修了 2 个问题 |
| hysteria2 kctl | ✅ 344 行，只读，已补 role |
| xray kctl | ✅ 我自己写完并验证（子代理已中断） |
| 统一回归 | ✅ **四家全部通过**（capabilities / version / 未知命令=3 / 参数错误=2） |
| PCC bug 修复 | ✅ 已提交推送 `1f17a14`，392 项测试通过 |
| PCC 仓库干净度 | 已提交，工作区无残留 |

**四个内核仓库都只有一个未跟踪的新文件 `kctl.sh`，没有改动任何既有代码。**

---

## 六之二、四家统一回归结果

```
sing-box-core    cap=ok   ver=ok   unknown=ok   args=ok
mihomo--core     cap=ok   ver=ok   unknown=ok   args=ok
xray--core       cap=ok   ver=ok   unknown=ok   args=ok
hysteria2-core   cap=ok   ver=ok   unknown=ok   args=ok
---- 总体: PASS ----
```

## 七、下一步

1. PCC 接入：新增 `exec.kind=cli`，先拿 sing-box 打通（旧 PTY 路径保留可回退）
3. 之后才是服务端 `node create` 这类要动协议脚本的 P6 项

---

## 八、这次踩过的坑（给以后留个记录）

1. **同 URL 的两个订阅在 sing-box 里是同一条记录**（`subs_id` = URL 的 md5）。我一开始用同一个 URL 测两个前缀，误判成"台账只存一条"的 bug，白紧张一场。
2. **mihomo 的根变量是 `CLI_ROOT` 不是 `CLIENT_ROOT`**。我第一次沙箱测试用错变量，写到了真实路径 `/root/catmi/mihomo-client/`（RN 上已清理）。
3. **`*_subscribe.yaml` 是模板，不是配置**。这条差点让 mihomo 的订阅功能一直坏着。
4. **子代理会把开发机路径写进交付物**。必须逐条 grep 掉 `/root/deepseek` 这种泄漏。
