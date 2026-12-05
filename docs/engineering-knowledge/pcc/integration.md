# PCC ↔ 四内核 对接档案

```text
核验日期：2026-12-04
原则：只基于已证实的项目能力；不提出大规模重构。
本文件回答：PCC 现在怎么调用内核、哪些能安全调用、哪些不该由 PCC 做。
```

---

## 1. PCC 发现内核的方式（三层，全部只读）

| 层 | 机制 | 位置 |
|---|---|---|
| ① 状态探测 | `readers.py`（1054 行）只读扫描，同时兼容 `catmi` 部署布局与上游默认布局；探测不到留 `None` + `last_error`，**不造假** | `server/pcc/readers.py:1-10` |
| ② 脚本定位 | `scripts.py`（1074 行）在**目标机**上解析原项目脚本真实路径（`{_install_dir}` → `{_scripts}` → `{_scripts_base}`）；用 base64 单行 `python3 -c` 发探测程序，argv 传参，绝不拼 shell | `scripts.py:1-20` |
| ③ 能力声明 | `manifests/projects/*.json` 的 `actions[]` + `project.capabilities` | `manifests/` |

⚠️ ②③ 的差别很重要：`scripts.py` 找的是**真实存在的文件**，manifest 记的是**声明的能力**。
两者不一致时以 `scripts.py` 的结果为准（manifest 的 `exec.path` 只是声明）。

## 2. PCC 调用内核的四种形态

| 形态 | 用途 | 代表 |
|---|---|---|
| `argv` | 直接 exec 一个程序 | `systemctl <op> <unit>` |
| `script` | `bash <内核脚本> <args>` | `bash conf/all.sh --quick` |
| `builtin` | PCC 自己的 Python 组合逻辑（只读 + 调原生入口） | `config.validate`、`project.sync` |
| `pty` | 驱动原生交互菜单（脚本化敲键） | `hy2-panel-b.sh` 的 `1→1→2` |

> `pty` 动作用途有限且脆弱：**菜单顺序一变就失败**。全部标 `experimental` 并保留完整转录。

## 3. 能力→调用方式的对接结论（只列已证实的）

| 需求 | 谁做 | 怎么做 | 依据 |
|---|---|---|---|
| 四核状态/版本/节点数 | 内核（只读） | `readers.py` 直接读文件与 systemd，**不走内核 CLI** | `readers.py` |
| 精确节点列表（xray） | 内核 | `python3 conf/lib/nodes.py <conf> json`（原生 JSON） | `../cores/xray.md` §3 |
| 精确节点列表（其他三家） | 内核（人读）或 PCC 解析 | sing-box/mihomo 读分片文件；hy2 读 yaml | 各 core 档案 |
| 配置校验 | 内核 | sing-box `sing-box.sh check`；mihomo `merge→validate→mihomo -t`；xray `verify.sh check`；hy2 `validate_node_cfg` | `../architecture/config-management.md` §5 |
| 重启/重载 | 内核 | 一律调内核自己的"应用"入口（mihomo `apply_change`、xray `xbd apply`、sing-box `reload`） | `../architecture/service-management.md` §2 |
| 批量建节点 | 内核 | sing-box `batch.sh` + `SB_BATCH*`；mihomo `all.sh --quick`；xray `preset_batch.sh` | `../capabilities/server-capabilities.md` |
| 单节点创建 | **人**（原生菜单/网页终端） | PCC 不做 Web 表单（决策 D-005） | — |
| 四合一订阅 | PCC **只读**内核产物 | `sub_content.py`，四通道格式如实标注 | `../architecture/subscription-flow.md` |
| 客户端导入 | 内核优先，PCC 兜底 | `isolated=true` 才走内核；否则 PCC 写独立片段 | D-009 |
| 分享链接 | 内核 + 独立 Share-Service | PCC 直连 Share-Service HTTP API | `../pcc/architecture.md` §4 |
| 证书 | 内核自己的脚本 | PCC 只读扫描（`certs.py`），不签发不写入 | D-008 |

## 4. 数据归属（谁是真源）

| 数据 | 真源 | PCC 里的角色 |
|---|---|---|
| 节点配置 | 内核的 `config/` / `config.d/` / `conf/*.json` | 只读 + 索引（`nodes` 表只存展示字段） |
| 分享记录 | Share-Service | 直连读取，不落镜像表 |
| 订阅额度/ticket | PCC（`subscriptions` / `subscription_tickets`） | **PCC 独占**，内核不参与 |
| 任务/审计/会话 | PCC | PCC 独占 |
| 证书 | 内核的证书目录 / acme.sh | 只读扫描 |

## 5. 当前**不可用**的对接路径（重要，别当成可用）

| 路径 | 为什么不可用 |
|---|---|
| `kctl.sh` CLI 通道（mihomo/xray/hy2） | **生产机上没有 kctl.sh**（V-00）。只有 sing-box 因整仓 clone 而有，而它又未声明 `isolated` |
| sing-box CLI 客户端导入 | 未声明 `isolated`；且原生 JSON 路径前缀机制有缺陷（V-02） |
| PCC 直接写任何内核配置 | 明令禁止（D-004）；历史事故 R-01 |
| hysteria2 写操作 | 产品决策只读（D-006） |

## 6. 若将来要启用 CLI 通道，按这个顺序（不建议现在做）

1. **先解决分发**：把 `kctl.sh` 纳入三家安装清单（或在 PCC 装内核时补一份）——否则一切白谈
2. **先修 mihomo 的 `CLIENT_ROOT` 回落**（V-30，P0）
3. **sing-box 暂不启用**：先把前缀机制修到"两台服务器互不覆盖"（V-02），再谈 `isolated`
4. xray 条件最好（`nodes[]` 精确删除 + `preset_batch.sh` 非交互），但它的"按来源删除"要落到
   `kctl` 或 `subs.py drop`，`xbd` 自己不提供

## 7. PCC 绝对不该做的事（已写在代码注释里，不要推翻）

| 不做 | 出处 |
|---|---|
| 自己生成代理配置 | `builtins.py:1-6`、`sub_content.py:1-12` |
| 重写内核的批量脚本 | `batch.py:1-14` |
| 按内核名写 if/elif 分支 | `kernelcli.py:1-16` |
| 在目标机上安装/常驻任何组件 | `inventory.py:1-10`（零安装） |
| 假装某能力可用（探测失败就回退或报错） | `kernelcli.py:1-16`、`client_sub.py:609-631` |
