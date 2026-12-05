# 客户端能力矩阵（四内核）与「五分类」裁定

```text
核验日期：2026-12-04（2026-12-05 增补 HY2 只读解除，见 §2.4 / §4）
分类口径（任务明确要求，不得混用）：
  A 功能不存在
  B 功能已实现但只能通过菜单交互
  C 已有非交互参数入口（可被程序直接调用）
  D 可通过很薄的包装层调用（不改内核）
  E 必须修改底层项目才能支持
判定方法：找到入口 → 判断是否读 stdin/read → 判断能否 argv/env 驱动 → 兜底看数据层是否已具备
```

---

## 1. 总表

| 能力 | sing-box | mihomo | xray（xbd） | hysteria2 |
|---|---|---|---|---|
| 安装客户端 | **C** `client.sh install` | **C** `install.sh client` | **C** `Client/l.sh --vless … --yes` | **B** |
| 节点导入（URL/URI/文件） | **C** `client.sh add <url>` | **C** `client.sh sub <url>` | **C** `xbd node add <uri\|json\|yaml>` | **B**（`client_parse_uri` 是纯函数 → D） |
| 订阅获取 | **C** 同上（需 `SB_SUBS_PREFIX`） | **C**（`CLIENT_SUB_NAME` 可跳过交互） | **C** `xbd node sub <url> [组名]` | **A** 无订阅概念 |
| 订阅更新（全部） | **C** `client.sh update` | **B** `node_update` 遍历台账 | **C** `xbd node sub-refresh` | **A** |
| 多来源管理 | **B**（`subs_menu` 两段式编号；数据层 `subs_*` 可调 → D） | **B/D**（台账 `subscriptions.json`，`kctl client list` 已读同一文件） | **B/D**（`subs.py` 有 add/bind/drop/list，但 **`xbd` 无对应子命令** → 只能走 Web 面板或 kctl） | **A** |
| 节点去重 | **D**（按前缀去重 + `regen_selector` 按 tag 去重已存在） | **A**（无节点级去重，跨 provider 同名会同时入组） | **C**（两条导入路径都过 `nodefilter.py`；`xbd node prune`） | **A** |
| 删除（按节点） | **C** `client.sh del <tag>` | **B/C** `node_delete`；kctl 复用 | **C** `xbd node remove` | **B** |
| 删除（按来源） | **B**（菜单）+ kctl 按前缀 glob | **C** kctl 按 prefix/id/name 三元解析 | **D**（数据层 `nodes[]` 完备，kctl 逐文件删；`xbd` 自己无此命令） | **A** |
| 配置生成 | **C** `regen_selector` 全量重写 `90-outbounds.json` | **D** `apply_change`+`gen_config`（全量重建，可 source 调用） | **C** `xbd apply`（全量重建 `runtime/xray-client.json`） | **B**（`create_client_config` heredoc） |
| 配置检查 | **C** `client.sh check` | **C** `kctl client check` = `mihomo -t -d conf` | **C** `xbd apply --validate-with` + `xbd diagnose` | **B**（`validate_client_cfg`） |
| 启动/重载 | **C** `client.sh start/stop/restart/reload` | **B/C** `svc_menu`；kctl 走 systemctl | **C** `xbd start/stop/restart` | **B** |
| LAN HTTP/SOCKS 分发 | **C**（本机 mixed 入站 `BIND_LAN=0.0.0.0:2080`）+ **D**（`sub_server.py` argv 完整，可单独起进程发订阅） | **B/D**（`lan_dispatch.sh` 菜单；`lan_server.py` 需 `LAN_TOKEN`） | **C**（同一实例 socks+http 双入站，`--listen` 默认 LAN IP） | **B**（写 `mihomo-lan-hy2.yaml` 片段） |
| 状态 JSON | 无（人读） | 无 | **D**（`state.py --json` 支持，但 `cmd_status` 丢弃 `--json`） | 无 |
| 原生 Web 面板 | ✗ | ✗ | **C**（`browser-dialer-panel.service` → `panel.py`，动作白名单） | ✗ |

---

## 2. 关键裁定（容易误判的四处）

### 2.1 「xray 已用 xbd 组名参数解决按来源删除」——**表述错误**

组名参数只做**登记**：

- `actions.sh:923/944-945`：仅当第二参数非空才调 `subs.py add`
- `actions.sh:976`：导入后用 `subs.py bind-latest` 把**新增文件**写进该组 `nodes[]`

但 `xbd` **没有任何 sub/group 删除子命令**（`grep -nE 'sub[- ]?(rm|del|remove|list|ls)' Client/lib/actions.sh` 无命中）。
按来源删除实际发生在：`Client/lib/web/panel.py:468 act_group_delete`、`subs.py:216 drop_sub` 的 CLI、
或 `kctl.sh:295 cmd_client_remove`。

→ 正确表述：**数据模型与非交互删除能力齐备（D），但 xbd 这个门面没暴露它。**

### 2.2 「sing-box 客户端不支持多来源」——**部分正确**

- 台账存在：`subscriptions.json`，`subs_put` 按 prefix 去重
- 删除存在：菜单 5（`subs_menu` 两段式编号）
- 但**原生 JSON 导入不加前缀**，前缀靠"从 tag 首段猜"（`client.sh:1316-1336`），
  两台服务器都得到 `SB` → 后登记覆盖前登记，且 `node-SB-*` 通配删除会连带删另一台的节点

→ 正确表述：**有台账、有菜单、有 CLI 删除，但多来源隔离在原生 JSON 路径上不成立。**

### 2.3 「mihomo 客户端导入是假成功」——**已被推翻（见 `../issues/resolved.md` R-02）**

真实原因是测试时把 `CLI_ROOT` 与 `CLIENT_ROOT` 搞混，文件落到了别的目录。
用真实客户端目录副本重测：两个来源 → 两个 provider 文件，互不影响。

### 2.4 「hysteria2 没有客户端管理」——**错误**

`hy2-panel-b.sh` 有完整的客户端侧：内核安装、节点导入（URI/文件）、切换、删除、
端口设置、带宽调优、Chrome Parrot、健康检查、中继、LAN 片段。**全部是菜单交互（B）**，
且**没有订阅/多来源/JSON**（A）。

> **2026-12-05 增补（D-006 修订）**：上表是**内核具备什么**的结论，一直成立。
> 变化的是 PCC 侧的产品决定：HY2 从"UI 只读"改为**完整工作区**（用户授权）。
> 但**客户端订阅、多来源、订阅链接、客户端 ACL 依旧是 A（不存在）**，
> PCC 也没有为此新增任何入口 —— 客户端仍然只能一条条粘贴链接或 yaml。
> 配套：`capabilities.uninstall_client = absent`（HY2 没有客户端专属卸载，
> 原来那条 `core.uninstall.client` 会连带清掉服务端，已删除）。

---

## 3. 同一能力的跨内核语义差异（PCC 必须知道）

| 概念 | sing-box | mihomo | xray | hysteria2 |
|---|---|---|---|---|
| 「一个来源」是什么 | `subscriptions.json` 一条 + `node-<tag>-*` 文件组 | `providers/<name>.yaml` 一个文件 | `runtime/subs.json` 一条 + `nodes[]` 文件清单 | 不存在 |
| 来源隔离机制 | 前缀（**有缺陷**） | provider 文件（天然隔离） | 台账 `nodes[]`（精确） | — |
| 单节点链接能否导入 | 部分（httpupgrade/naive/shadowtls 不行） | 不能（只认 http(s) 或整份文件） | 能 | 能（交互） |
| 配置是"合并"还是"重建" | 片段 + `regen_selector` 全量重写聚合文件 | 客户端**全量重建** `config.yaml` | 客户端**全量重建** `xray-client.json` | 全量 heredoc |
| 客户端能否 source | 能（有 CLI 分支） | 能（`client.sh:2164` 有守卫） | 能（`xbd` 是独立 CLI） | **不能**（无守卫，`main` 无参也进菜单） |

## 4. 结论（给 PCC 的一句话）

四家的**客户端读取与非交互导入**已经足够（xray 最强、sing-box 次之、mihomo 依赖 kctl、
hysteria2 走 PTY 菜单）。真正缺的不是"功能"，而是**分发**（kctl.sh 没装到目标机，见
`cli-interface.md` §3）与**几家自身的转换器缺口**（见 `protocol-matrix.md` §1 的 ⚠️ 列）。

**HY2 的定位（2026-12-05 修订后）**：

| 维度 | 结论 |
|---|---|
| 服务端管理 | ✅ 可管理：安装/卸载/节点/分流都走内核自己的 PTY 菜单（PCC 不生成配置） |
| 客户端管理 | ✅ 可管理（同上），但**没有订阅**：只能一条条导入 URI 或 yaml |
| 只读聚合 | ✅ `GET /api/client/hysteria2/overview`（kctl 的 `server nodes` / `relay list` / `shunt show`） |
| 客户端专属卸载 | ❌ **明确不适用**（`uninstall_client: absent`）：停用用 `service.stop.client`，整机卸载用服务端入口 |
| 多协议 | ❌ 只有 `hysteria2` 一种 —— 这是它与另外三家最大的区别，UI 上必须说明 |
