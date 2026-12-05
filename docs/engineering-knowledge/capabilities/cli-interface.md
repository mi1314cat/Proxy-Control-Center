# 内核 CLI 接口（kctl.sh）与分发现状

```text
核验日期：2026-12-04
核验对象：四个内核仓库的 kctl.sh + PCC 的消费端 server/pcc/kernelcli.py + 真机 RN/CC
档案状态：已核验（含真机检查）
```

---

## 1. 契约（四个仓库一致）

```json
{"ok": true, "code": "OK", "message": "...", "data": {...},
 "meta": {"schema": 1, "project": "sing-box"}}
```

| 项 | 约定 |
|---|---|
| stdout | **只有一行 JSON**；日志全部走 stderr |
| 退出码 | `0` OK / `2` 参数错误 / `3` 不支持 / `4` 不存在 / `5` 冲突 / `6` 权限 / `7` 缺依赖 / `8` 超时 / `1` 内部错误 |
| 未实现能力 | 必须存在并返回 `UNSUPPORTED`（**不许伪造**） |
| 写操作 | 幂等（重复删除返回 `ok:true, removed:false`） |
| 密钥 | 不得输出到 stdout |
| 调用方式 | `kctl.sh <命令> [--参数] --json` |

`--json` 在部分实现里是空操作（输出始终是 JSON）：mihomo `kctl.sh:69-76` 的两个分支完全相同。

## 2. 四家实测状态

| 项 | sing-box | mihomo | xray | hysteria2 |
|---|---|---|---|---|
| 提交 | `b20c374` | `86e749f` | `38ac5fe` | `515dee0` |
| 行数（`wc -l` 实测） | **506** | **675** | **465** | **345** |
| role 字段 | — | — | — | `server`（固定） |
| `version`/`capabilities`/`status` | ✅ | ✅ | ✅ | ✅ |
| `client list` | ✅ | ✅ | ✅ | ⛔ UNSUPPORTED |
| `client import --url` | ✅ 但**不加前缀** | ✅ 每来源一个 provider 文件 | ✅（传组名即登记 `subs.json`） | ⛔ |
| `client import --file` | ⛔ UNSUPPORTED | ✅ | ✅ | ⛔ |
| `client remove --source-id` | ✅ 按前缀 glob | ✅ 按 prefix/id/name 三元解析 | ✅ 按 `subs.json` 的 `nodes[]` 精确删 | ⛔ |
| `server nodes` | ✅ | ✅ | ✅ | ⛔ |
| `server node create` | ⛔ 需上游参数化 | ⛔ | ⛔ `mknode.sh` 纯交互 | ⛔ |
| `user`/`service start·stop·restart` | ✅ | ✅ | ✅ | ⛔ 只读 |
| `client.import.isolated` | ❌ **未声明** | ✅ `true`（`kctl.sh:195-221`） | ✅ `true`（`kctl.sh:154-158`） | — |

> 行数说明：历史文档存在 646/453/690 等不同数字，**均以本表为准**（2026-12-04 实测）。

## 3. 🔴 关键缺口：kctl.sh 没有随安装下发

四个仓库里 `kctl.sh` 都只是仓库文件，**安装流程不会把它放到目标机**：

| 项目 | 安装方式 | 是否带 kctl.sh | 证据 |
|---|---|---|---|
| sing-box | `git clone --depth 1` 整个仓库 | ✅ **会** | `install.sh:138/207` |
| mihomo | 按 `src/manifest.txt` 逐文件拉取（44 条，无 kctl） | ❌ **不会** | `kctl.sh` 不在 manifest；`core_mgmt.sh:170-182` 记录过"清单漏文件"事故 |
| xray | 逐文件从 GitHub 拉（多镜像） | ❌ **不会** | `install.sh:133-160`；`grep kctl install.sh xray-panel.sh` 无命中 |
| hysteria2 | 仓库内无安装器，手工 curl | ❌ | — |

**真机实测（2026-12-04）**：

```
RN  /root/catmi/sing-box/kctl.sh    存在
RN  /root/catmi/xray/kctl.sh        不存在
RN  /root/catmi/mihomo/kctl.sh      不存在
RN  /root/catmi/hy2/kctl.sh         不存在
CC  (/opt/sb-client、/root/catmi/mihomo-client、/root/catmi/xray)  全部不存在
```

**后果**：PCC 的 `kernelcli.available()` 在生产机上**只有 sing-box/server 一个组合为真**；
而 sing-box 又**未声明 `isolated`** → `client_sub.cli_import_supported()` 恒为 false
→ 客户端导入**永远走 PCC 的片段回退路径**。

因此，"把 PCC 切到 CLI 通道"目前**不是代码问题，而是分发问题**：
必须先把 `kctl.sh` 纳入三家的安装清单（或在 PCC 安装时显式部署），才有可谈论的前提。

## 4. PCC 消费端（`server/pcc/kernelcli.py`，221 行）

| 行为 | 说明 |
|---|---|
| 定位 | `find_kctl()` 按 `/root/catmi/<p>`、`/opt/<p>` 等通用布局探测，支持 `PCC_KCTL_<PROJECT>` 环境变量覆盖 |
| 调用 | `call()` → subprocess 跑 `kctl.sh`，校验单行 JSON、`schema`、`ok`、退出码映射 |
| 缓存 | `capabilities()` 300s TTL，`invalidate()` 手动失效 |
| 不认识内核 | 全文件无 `if project ==` 分支 —— 这是明确的设计约束 |
| 失败语义 | `CliError`（结构化）/ `None`（不可用）→ 调用方**回退**，绝不假装支持 |

**硬门禁**（`client_sub.py:609-631`）：

```python
cmd = caps["commands"]["client.import"]
if not cmd.get("supported"): return False
return cmd.get("isolated") is True
```

## 5. 各家的真实风险（不是"能跑就行"）

| 项目 | 风险 | 证据 |
|---|---|---|
| mihomo | **`CLIENT_ROOT` 在无客户端时回落 `ROOT`** → 在服务端机器上执行 `client import` 会把 provider 写进服务端 `conf/` 并**全量重写服务端 `config.yaml`** | `kctl.sh:102-105` + `src/client.sh:749-756` |
| mihomo | kctl 不在安装清单 → 有 kctl 的地方通常是 git 检出，正好满足上面的回落条件 | `src/manifest.txt` |
| sing-box | 原生 JSON 导入不加前缀；台账前缀靠"从 tag 首段猜"（如 `SB`），两台服务器会得到**同一个前缀** → 后导入的覆盖前者登记，且 `node-<prefix>-*` 通配删除会**连带删掉另一台的节点** | `src/client/client.sh:1157-1210`（转换分支）+ `:1316-1336`（猜前缀）+ `kctl.sh:378-390`（glob 删除） |
| xray | `server nodes` 双路径解析；`xbd node sub <url> <组名>` 的第二参数是登记开关，漏传则只能导节点不能按来源删 | 见 `../cores/xray.md` |
| hysteria2 | 只读；`kctl.sh` 被 source 时无参分支 `exit 2` 会杀掉调用方 shell | `kctl.sh:327-345` |

## 6. 使用建议（供 PCC 后续开发参考，不是本阶段实施项）

1. **先解决分发**：把 `kctl.sh` 纳入三家安装清单（或 PCC 装内核时补一份），否则 CLI 通道永远不可用。
2. **sing-box 的 `isolated` 不要急着声明**：它当前的前缀/台账机制在多服务器下会互相删节点（见上表），
   声明 `isolated` 等于让 PCC 主动走进这个坑。
3. **mihomo 的 `CLIENT_ROOT` 回落必须先修**，否则任何一次 `client import` 在服务端机器上都可能毁掉服务端配置。
4. **调用方（PCC）已经做对了**：门禁 + 回退 + 超时 + 结构化错误，不需要改。
