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
| HY2 节点 / 中继 / 分流结构 | 内核的 `kctl.sh`（只读命令） | `hy2.py` 只做聚合与字段收敛，**不解析** `/etc/hysteria` | D-006 修订块 |

### 3.1 HY2 只读聚合的接口契约（2026-12-05）

```text
GET /api/client/hysteria2/overview[?node=<节点名>]
  → 200 {
      kernel: "hysteria2", role: "server"|"client",
      available: bool,          # 有任一 kctl 只读命令成功才是 true
      state: "ok"|"partial"|"kctl_missing"|"kctl_error",
      reason: string|null,      # 不可用/部分失败时的**人话**原因（绝不空列表假装没有）
      kctl: string,             # 实际用的 kctl.sh 路径（排障用）
      nodes: [{name,file,listen,sni,state,active,unit,protocol}],
      counts: {nodes,nodes_active,relay_mappings},
      relay: {available,reason,ready,count,mappings:[{index,line,proto,listen,remote,malformed}],
              server:{addr,sni,auth_set,source},
              files:{relay_conf,server_conf,client_config,unit → {path,present,...}}},
      shunt: {available,reason,node,mode,acl_count,acl_syntax,rules[],
              default_outbound,outbounds:[{name,type,addr,has_username,has_password}],note},
      partial: bool, partial_fields: [string],
      notes: [string], collected_at: int, requested_node: string
    }
```

- 数据来源**只有** `kctl server nodes` / `kctl server relay list` /
  `kctl server shunt show --name N`，参数经 `kernelcli.py`（argv，无 shell）。
- 凭据永不回显：`auth_set` / `has_username` / `has_password` 是布尔；
  `http` 出站的 `url` 由 kctl 侧脱敏成 `***@`。
- `role=client` 时 `shunt.available=false` + reason（分流只存在于服务端节点配置）。
- 路径挂在 `/api/client/...` 是**命名习惯**（与 `/api/client/mihomo/structure` 对齐），
  该端点**两种角色都可读**：它只是本机只读聚合，不含订阅/出口/导入能力。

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

> **2026-12-07 更新**：V-00「`kctl.sh` 没随安装下发」已修 —— PCC 现在自带发布产物
> `vendor/kctl/` 并随 `install.sh --mode server|client|update` 按 manifest 下发到内核安装根，
> 见 **§8 kctl 分发**。上表其余各行的"能力是否可用"仍以各自缺陷为准（分发到位 ≠ 能力达标）。
| sing-box CLI 客户端导入 | 未声明 `isolated`；且原生 JSON 路径前缀机制有缺陷（V-02） |
| PCC 直接写任何内核配置 | 明令禁止（D-004）；历史事故 R-01 |
| hysteria2 写操作 | ~~产品决策只读（D-006）~~ → 2026-12-05 已修订：写操作**可以**做，但只能走内核自己的 PTY 菜单（PCC 不生成配置）；kctl 仍无写命令 |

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

## 8. kctl 分发（2026-12-07，已修 V-00 的"没随安装下发"）

### 8.1 为什么需要 PCC 自己分发

`kctl.sh` 是 PCC 的 Core CLI 适配层，必须**留在内核安装根**让 `kernelcli.find_kctl()`
按路径找到。但它会不会落地取决于**内核自己的安装器**：

| 内核 | 内核安装器是否下发 `kctl.sh` | 实测（2026-12-07） |
|---|---|---|
| xray | 会（`install.sh` → `kctl_land()`） | RN `/root/catmi/xray` 无、CC `/opt/xray-browser-dialer` 无 |
| mihomo | 会（`install.sh` → `_fetch_kctl()`、`core_mgmt.sh` → `_m_kctl_install_from()`） | RN `/root/catmi/mihomo` 无、CC `/root/catmi/mihomo-client` 无 |
| sing-box | 会（`install.sh` → `kctl_sync()`） | RN 有但**比发布版旧**（20095B vs 27364B）、CC `/opt/sb-client` 无 |
| hysteria2 | **不会**（面板只读 `$INSTALL_DIR/kctl.sh`） | RN 有（手工放、恰好等于 HEAD）、CC `/root/catmi/hy2_client` 目录都没有 |

结论：这是**分发链断裂**，不是内核缺文件。PCC 因此自带一份发布产物并随安装下发。

### 8.2 发布产物：`vendor/kctl/`

```
vendor/kctl/
  README.md            # 四份副本的来历（内核仓库 / commit / sha256 / 字节），以及更新流程
  sources.json         # 机器可读版（`proxyctl kctl status` 显示"发布版"用它）
  xray/kctl.sh         # 原样复制，未做任何修改
  mihomo/kctl.sh
  sing-box/kctl.sh
  hysteria2/kctl.sh
```

- **发布产物，不是源码**：改动一律回内核仓库，然后 `bash scripts/sync_vendor_kctl.sh`
  重新复制并重写 `sources.json`。该脚本在**内核仓库工作树脏时拒绝复制**
  （历史教训：hy2 的 rev 12 曾在脏工作树里躺了很久）。
- `sources.json` 里的 sha256 与文件实际 sha256 不一致 → `proxyctl kctl status`
  报"不可分发（vendor 文件与 sources.json 不一致）"（防止有人手改 vendor 却忘了更新清单）。

### 8.3 落点解析：只用 manifest，不硬编码

`install.sh --mode server|client|update` → `server/pcc/kctldist.py dist --role <role>`：

1. 读 `manifests/projects/*.json`，只取 `project.kind == "kernel"`；
2. 落点 = `project.roles.<role>.install_dir`（**唯一事实来源**，代码里没有 `/root/catmi/*`）；
3. 只看该角色：server 模式动 server 目录，client 模式动 client 目录。

| project | server 落点 | client 落点 |
|---|---|---|
| xray | `/root/catmi/xray/kctl.sh` | `/opt/xray-browser-dialer/kctl.sh` |
| mihomo | `/root/catmi/mihomo/kctl.sh` | `/root/catmi/mihomo-client/kctl.sh` |
| sing-box | `/root/catmi/sing-box/kctl.sh` | `/opt/sb-client/kctl.sh` |
| hysteria2 | `/root/catmi/hy2/kctl.sh` | `/root/catmi/hy2_client/kctl.sh` |

### 8.4 落地语义（与内核安装器的 `kctl_land` 同款约束）

| 情况 | 动作 | 输出 |
|---|---|---|
| 安装目录不存在 / 为空 | 跳过，**不创建目录** | `kctl <p> 跳过: 安装目录不存在（该内核未安装）` |
| 目录在、没有 kctl | 原子落地（同目录临时文件 + `os.replace`）、`chmod 755` | `kctl <p> 已下发` |
| 在、sha256 相同 | **不动文件**（不刷 mtime、不产 `.bak`） | `kctl <p> 已是最新` |
| 在、sha256 不同 | 先 `cp` 成 `kctl.sh.bak-<epoch>` 再原子替换 | `kctl <p> 已更新（旧版备份 …）` |
| 发布版过不了 `bash -n` | **拒绝落地**，旧文件原样保留 | `kctl <p> 跳过: 发布版过不了 bash -n` |
| 目标不是普通文件 / 写不进去 | 记 failed，继续下一个；**安装器不失败** | `kctl <p> 失败: …` |

- 任何失败都只 `warn`：kctl 是可选通道，**绝不能让 PCC 安装失败**（`install.sh` 的
  `kctl_distribute()` 只有 warn + `return 0`，没有 `die`）。
- 回滚：`cp -a /root/catmi/<x>/kctl.sh.bak-<epoch> /root/catmi/<x>/kctl.sh`。
- 升级 PCC 时 `$ROOT/vendor/kctl` 也会被一起换掉（`install_vendor()`），所以
  `proxyctl kctl status` 比对的是"当前发布版"，不是旧副本。

### 8.5 状态与能力缓存

| 入口 | 作用 |
|---|---|
| `proxyctl kctl status` | 四核 × 两角色：该在哪 / 在不在 / 与发布版 sha256 是否一致；`--json` 机器可读，`--probe` 额外跑一次 `kctl version/capabilities`（只读） |
| `GET /api/kernels/cli` | UI 用；每核多一个 `vendor:{distributable,installed,state,installed_path,vendor_sha256,vendor_commit}` 字段（`state` = `uptodate`/`stale`/`missing`/`not-installed`） |
| `GET /api/kernels/cli?refresh=1` | **手动刷新**（复用既有接口，不新增）：清 capabilities 缓存后重探 |
| UI「各内核导入路径 → 重探能力」 | 上面那个接口的按钮；`state=stale/missing` 时该内核行会显示"跑一次 `install.sh --mode update`" |

**能力缓存 TTL 从 300s 降到 30s**（`kernelcli._CAPS_TTL`）：300s 是"内核 CLI 一辈子不变"
年代的取值。现在 kctl 由 PCC 分发，`--mode update` 会换掉它，300s 的后果是
**装完 kctl 界面还显示"CLI 不可用"，得等 5 分钟才自愈**——最容易被当成 bug 的那种。
代价：每核最多每 30s 跑一次 `kctl capabilities`（实测 20–60ms/次，且只有真正读能力时才触发）。

### 8.6 怎么验证

```bash
python3 -m unittest tests.test_kctldist -v          # 47 项：路径解析/幂等/失败不阻断/TTL
proxyctl kctl status                               # 四核状态
proxyctl kctl status --probe                       # 再带内核自报版本 + 能力修订号
bash install.sh --mode update --role server        # 真机下发（RN）
```

（2026-12-07 真机结果见 `docs/PROJECT-REVIEW.md` 与该日的交付说明。）

