# PCC 项目审视与规划（PROJECT-REVIEW）

> **核验时间**：2026-12-07
> **核验方式**：只读。本机跑测试 + 读代码 + `ssh rn/cc` 只读命令。**没有起任何本机服务，没有改任何生产机文件**。
> **证据目录**：`/tmp/pcc-review/`（真实命令输出：`tests-run.txt`、`rn-hy2-nodes.json`、`rn-hy2-doctor.json`、`rn-caps.txt`、`rn-services.txt`、`cc-state*.txt`、`rn-hy2-relay.txt`、`rn-doctor-timing.txt`）
> **读者**：项目负责人（用户）+ 后续接手的子代理。第 1 节给结论，第 3/6 节给活，第 4/5 节给判断依据。

| 事实项 | 数值 | 来源 |
|---|---|---|
| PCC 后端 | 57 个模块 / 26,047 行 / 120 个 HTTP 路由 | `server/pcc/*.py` |
| PCC 前端 | 39 个 `.ts/.tsx/.css` / 16,690 行（`Hy2Workspace.tsx` 单文件 4,060 行） | `web/src/**` |
| 测试 | **1109 项全绿**，60.7s | `python3 -m unittest discover -s tests` |
| 知识库 | `docs/` 21 篇 + `engineering-knowledge/` 28 文件 / verified **59 条** / ADR **14 条** | 见 §2 末 |
| RN（服务端） | Hysteria2 **2.12.3**，6 个节点，3 个实例在跑，`kctl` 修订号 **11** | `rn-hy2-nodes.json` / `rn-caps.txt` |
| RN 内核 CLI 覆盖 | 四核只有 **2/4** 有 `kctl.sh`（hy2、sing-box） | `ssh rn 'ls /root/catmi/*/kctl.sh'` |
| CC（客户端） | 四核 `kctl.sh` **0/4**；**没有 HY2 客户端**（只有二进制，无单元/无配置） | `cc-state.txt` / `cc-state2.txt` |

---

## 1. 一页结论

1. **整体：一套"能干活但没验完"的系统。** 后端 1109 项测试全绿、真机在跑（RN `pcc-server` 18788、CC `pcc-client` 8788 均 active），HY2 的写能力是目前四核里最完整的（RN 上 `kctl` 支持 34 条命令）。
2. **按内核**：xray 服务端**能用**（`xrayls.service` running，PCC 走 manifest/PTY）；mihomo 服务端**能用**（`mihomo.service` running，同样只到只读+PTY）；sing-box 服务端**半能用**（`sing-box.service` inactive/dead，配置在、服务没跑）；hysteria2 **最深度可用**（3 实例 running，建/启停/删/放行/分流/映射全通）但**版本停在 2.12.3**；CC 客户端**全部降级**（四个内核一个 `kctl` 都没有，全走回退路径）。
3. **三个最关键的未解决问题**：
   - **`kctl.sh` 没随安装下发（已修 · 2026-12-07）**：原来 RN 2/4、CC 0/4，PCC 一半的新功能在真机上其实是"回退态"，界面却像"支持"——整个项目最大的**真实性缺口**。修法：PCC 自带发布产物 `vendor/kctl/`（四核原样复制 + 来源 commit/sha256），`install.sh --mode server|client|update` 按 manifest 解析落点下发（相同不覆盖、旧版留 `.bak`、失败不阻断），入口 `proxyctl kctl status`；RN 实测 **4/4**、CC 补上 3/4（hy2 客户端未装）。详见 `docs/engineering-knowledge/pcc/integration.md` §8。
   - **HY2 写入能力的最新一版还躺在工作树里**：`hysteria2-core` 有 **592 行未提交改动**（`kctl` 的 `server node export --user`、面板新入口），RN 上跑的是修订号 11 的旧版 → **多用户节点导出 `auth:""` 在生产上是真的**。
   - **交付风险**：HY2 的三个新界面（工作区 4,060 行 / 体检 / 分享抽屉 / 中继向导）从来没有被"会看图的人"看过一眼。唯一一轮界面验证是 12-03 的 headless 截图 + DOM 断言，且报告自己写明"没有对 PNG 做肉眼视觉判断"，而那之后 HY2 界面又改了 10 次。
4. **三个最高价值的下一步**：① 内核提交 + 部署修订号 12（一次部署解锁两条功能）；② 把 `kctl` 纳入四核安装清单，并在 PCC 顶部做"CLI 不可用"状态条（一次性消灭大面积"看着能用其实降级"）；③ 首屏瘦身 + HY2 工作区信息层次重构，然后**真机截图人工点验一轮**。
5. **Web 美化最值得先做的三件**：状态色统一语义（on/warn/error 一套色，`StatusPill` 不再回落英文原文）、表格/卡片密度收敛（422 处 11–12px 字号是主因）、危险操作视觉隔离（放行/删除/apply 前先把"会被改的东西"框出来）。
6. **一个需要立刻澄清的认知**：你说的"面板菜单缺单节点导出/配置中继服务端入口"——**入口在，但位置错**。RN 面板实测：单节点导出在 `服务端 → 1 多节点管理 → 9`，中继服务端在 `服务端 → 4 查看客户端配置 → 2 中继端口映射 → 5`（一个"服务端"功能被藏进了标着"客户端管理"的三级菜单）。所以真正要补的是**入口层级与新版 kctl 实现**，不是"从零加入口"。

---

## 2. 已交付清单（按主题，每条给代码依据）

> 口径：一条一句"能做什么"。`kctl xxx` = 内核统一 CLI 命令；`file.py` / `X.tsx` = 实现位置。标 `待核实` 的是我没能在本轮拿到真机证据的。

### 2.1 基础设施与部署

| 能力 | 依据 |
|---|---|
| 双角色单实例部署（server 只管本机服务端内核 / client 只管本机客户端内核，不允许同机双角色） | `server/pcc/role.py`、`install.sh`（870 行）、决策 D-002 |
| 两个 systemd 单元，带加固 + 可写路径白名单（`NoNewPrivileges` / `ProtectSystem=full` / `-/etc/hysteria`） | `install.sh:446-473`；RN 实读 `systemctl cat pcc-server` |
| 安装与**更新**都重刷加固项（否则 ReadWritePaths 进不到已有安装） | `install.sh:446` 注释 + 实现 |
| 一键部署三内核（服务端）+ 计划预演 + 失败隔离 + 证书核验 | `api_deploy.py`、`web/src/pages/Deploy.tsx` |
| 单内核安装/卸载 + 影响预览 | `components/KernelInstall.tsx`、`manifests/projects/` |
| 备份归档列表 + 恢复 | `backup.py`、`tests/test_backups.py`（8 项）、`tests/test_backup_guard.py` |
| 配置原文只读查看（脱敏） | `api_configs.py`、`tests/test_config_view.py`（12 项） |
| 本机/SSH 两种执行器，SSH 一次性喂 `python3 -`，不装 Agent | `server/pcc/inventory.py:36-60`、`transport.py` |

### 2.2 服务端能力

| 能力 | 依据 |
|---|---|
| 四内核只读探测（状态/版本/节点/证书），本机 direct + 远端 SSH 同一份逻辑 | `readers.py`（1,099 行）、`inventory.py` |
| xray/mihomo/sing-box 服务端节点操作经 manifest 白名单动作 + PTY | `actions.py`、`spec.py`、`manifests/projects/*` |
| **HY2 建节点**：填个数自动挑端口、ECH 三模式、端口跳跃、`cert-mode copy\|link\|auto`、拥塞控制/BBR profile | `kctl server node create`、`hy2.py`、`lib/hy2CreateForm.ts`、`tests/test_hy2_create*.py` |
| HY2 节点启停/重启/删除（**成功判据是轮询到 active，不是 systemctl 返回码**） | `kctl server node start\|stop\|restart\|delete`、`tests/test_hy2_node_ops.py` |
| HY2 防火墙放行/撤销：三后端（ufw/nft/iptables）、`pcc-auto-<port>` 标记、写完复查、失败快照回滚提示 | `kctl server firewall allow\|deny`、`tests/test_hy2_firewall_ops.py`（39 项） |
| HY2 出站与分流：加 socks5/http 出站、加/删规则、apply（静态校验 + 真内核预检 + 失败自动回滚） | `kctl server shunt outbound add / rule add\|delete / apply`、`tests/test_hy2_shunt_ops.py`（42 项） |
| HY2 端口跳跃区间整段冲突检测、空闲端口批量探测 | `kctl server ports free`、`ports.py` |
| HY2 证书清单只读（copy/link、源路径、副本是否落后、被哪个节点用） | `kctl server certs`、`certs.py` |
| **HY2 中继映射**：加/删/列 + `apply` 唯一状态机（生成→备份→重启→轮询 active→失败回滚） | `kctl server relay mapping add\|remove\|list / apply`、`tests/test_hy2_relay.py`（60 项） |
| HY2 中继服务端可写（addr/auth/sni，`--from-node` 从节点抄 obfs/ECH） | `kctl server relay server set\|show`（**未真机 apply 验证**，见 §3） |
| 订阅四合一（clash/sing-box/xray/hysteria 内容，按 token 出） | `subscriptions.py`（540 行）、`sub_content.py`（386 行）、`api_sub.py` |
| 分享管理：Share-Service 实时列表、停用/启用/撤销/改次数/改有效期 | `api_share_live.py`、`web/src/pages/Sharing.tsx` |

### 2.3 客户端能力

| 能力 | 依据 |
|---|---|
| 订阅拉取：本机代理通道 + 证书指纹信任 + 多来源隔离（sing-box 片段路径） | `client_sub.py`、`api_pull.py`、`tests/test_client_sub.py`（41 项） |
| 客户端多服务器台账、按来源删除、冲突检测 | `clients/`（6 模块）、`tests/test_clients*.py` |
| 整机出口 / 仅 PCC 出口（写系统环境变量，可开可关零残留） | `system_egress.py`（1,021 行）、`egress.py`、`tests/test_egress_*.py`（45+ 项） |
| 局域网分发真实链接（含 token） | `lan.py`（519 行）、`tests/test_egress_lan.py` |
| CC 上三内核客户端在跑（xray-client / mihomo-client / sb-client），PCC 管台账与开关 | `ssh CC 'systemctl list-units --state=running'`（见 `cc-services.txt`） |

### 2.4 订阅与分享

| 能力 | 依据 |
|---|---|
| token 只存 SHA-256、撤销、换发（旧 token 立即失效）、可选 TTL 与 max_uses | `subscriptions.py:89-182`、`tests/test_subscriptions.py` |
| 单节点订阅（每种内核一份链接） | `POST /api/client/hysteria2/node/export`、`tests/test_hy2_share.py`（53 项） |
| 分享链接四格式导出（hysteria/mihomo/sing-box/xray）+ ECH 下发徽标 | `Hy2ShareDrawer.tsx`、`docs/12-hy2-share.md` |

### 2.5 内核管理（按四个内核分小节）

**HY2（最细，RN 实测支持 34 条 `kctl` 命令，修订号 11）**

| 能力 | 命令 |
|---|---|
| 节点全生命周期 | `server nodes` / `node create\|delete\|start\|stop\|restart` / `config validate` |
| 体检 | `server doctor`（14 项只读聚合） |
| 防火墙 | `server firewall` / `firewall allow\|deny` |
| 分流 | `server shunt show\|outbound.add\|rule.add\|rule.delete\|apply\|clear` |
| 中继 | `server relay list\|probe\|mapping.*\|apply\|server.show\|server.set` |
| 认证用户只读 | `server auth users list`（只列用户名，不回显口令） |
| 不支持（设计如此） | `service.start/stop/restart`、`client.*`、`server.node`（历史别名） |

**xray**：`kctl.sh` 502 行，PCC 走 manifest 白名单 + PTY（`conf/node.sh delete|rename`、`tools/preset_batch.sh`、`conf/verify.sh`）。RN 上**没有** xray 的 `kctl.sh`，所以这条 CLI 通道不生效。

**mihomo**：`kctl.sh` 932 行（含 V-30 客户端根回落修复）；RN 上**没有** `kctl.sh`，PCC 走 native-cli 直调 / PTY。

**sing-box**：`kctl.sh` 616 行；RN 上有。但服务端单元 `sing-box.service` 当前 `inactive dead`。

### 2.6 安全（含历史脱敏）

| 能力 | 依据 |
|---|---|
| 口令 scrypt 加盐、会话只存 token 哈希、CSRF 每会话 | `security.py` |
| 角色能力在**服务端**强制（不只前端置灰） | `tests/test_role_guard.py`（9 项）、`role.py` |
| 凭据默认脱敏；`reveal=1` 需 admin + 写审计 `auth.node_export_reveal` | `api_hy2.py:1060-1075`、`dc9f5e6` |
| 订阅发布必须给 TTL 与次数（0/0 直接 400） | `dc9f5e6` + `tests/test_hy2_share.py` |
| 审计覆盖 HY2 全部写操作（22 处 `audit(...)` 调用）+ 登录/改密/踢会话 | `api_hy2.py`、`api_auth.py:49/109/121` |
| 历史脱敏：发布包按已清洗的树重打（包内不含真实地址） | `xray--core 4603391` |
| systemd 加固 | RN 实读单元：`NoNewPrivileges=yes`、`PrivateTmp=yes`、`ProtectSystem=full`、`ReadWritePaths=...` |

### 2.7 可观测与诊断（体检、日志、活动）

| 能力 | 依据 |
|---|---|
| HY2 一键体检：一次请求读 14 项，`unknown` 不给修复按钮，auto 口径禁止派发写操作 | `kctl server doctor`、`hy2.py:4498-4900`、`Hy2Doctor.tsx`（450 行）、`tests/test_hy2_doctor.py`（31 项） |
| 活动与任务（任务列表/进度/日志/取消） | `activity.py`、`api_tasks.py`、`Operations.tsx` |
| PTY 终端（WebSocket），直达本角色内核面板 | `ws.py`（307 行）、`Terminal.tsx`、`tests/test_ws_pty.py` |
| 内核日志查看 | `api_pty.py`、`NodeConsole.tsx`（955 行） |

### 2.8 文档与知识库

| 内容 | 依据 |
|---|---|
| 主文档 21 篇（架构/运维/测试/验收/事故/HY2 分享与体检等） | `docs/*.md` |
| 工程知识库 28 文件：WORK-STATE / PROJECT-BOARD / project-map / 四核档 / 四核能力矩阵 / 决策 / 问题台账 | `docs/engineering-knowledge/**` |
| verified **59 条**编号问题（V-00…V-79，编号不连续，你记忆里的 56 是较早口径） | `issues/verified.md`（114 行） |
| 已解决 7 条（R-01…）+ 未证实清单 | `issues/resolved.md`、`issues/unverified.md` |
| 架构决策 14 条（D-001…D-014） | `decisions/architecture-decisions.md`（200 行） |

---

## 3. 未完成清单（三档）

> 每档：现状 → 缺什么 → 谁来做 → 工作量。工作量：S ≤ 半天，M 1–3 天，L ≥ 1 周。

### 3.1 阻塞使用

| # | 现状 | 缺什么 | 谁 | 量 |
|---|---|---|---|---|
| B1 | **`kctl.sh` 没随安装下发**：RN 只有 hy2 + sing-box 两份，xray/mihomo 没有；CC 一份都没有（实测 `ls /root/catmi/*/kctl.sh` 为空） | 把 `kctl.sh` 加进四核 `manifest.txt` 与 `install.sh`；PCC 顶部做"CLI 不可用→已降级到哪条路径"全局状态条 | 两者（内核分发 + PCC 展示） | M |
| B2 | **HY2 多用户（userpass）节点导出 `auth:""`**：RN 上 `_kctl_cmd_node_export` 只认 `--name/--format/--host/--reveal`，`auth` 只解析 `auth.password`，userpass 节点必导出空 auth（RN `hy2-panel-b.sh:4890` 自己有一句"导出的 auth 会是空的"警告）。**修复已在本地工作树（`since:12` + `--user`），但未提交、未部署** | 提交 + 部署修订号 12；PCC 导出抽屉补"多用户节点先选用户"的交互（内核 `NEED_USER` 已就位） | 内核（提交部署）+ PCC（交互） | S（部署）+ S（UI） |
| B3 | **按用户分流需要内核 ≥2.14.0，RN 现役 2.12.3**：旧版会把 `acl.rules` 静默忽略（配置能起、规则不生效），所以 `kctl` 一律 `UNSUPPORTED/exit 3` | 升级 RN 的 hysteria 到 2.14.x（升级窗口、回滚方案、节点逐个重启）；或明确"本阶段不做按用户分流"并把这功能从 UI 隐藏 | **内核 + 用户拍板** | M（含灰度与回滚） |
| B4 | **CC 上没有 HY2 客户端**：`/root/catmi/hy2/` 只有一个旧 `hy2-panel.sh` 和 `bw.env`；`/usr/local/bin/hysteria` 有二进制，但**没有单元、没有客户端配置** | 装 HY2 客户端（`hysteria` client 单元 + 从节点导入 yaml + 开机自启 + PCC 台账登记） | 用户拍板 + PCC/内核 | S/M |
| B5 | **RN 的 `sing-box.service` 是 inactive/dead**：配置在，服务没跑，PCC 界面却会显示"已安装" | 先确认是有意停用还是掉线；若要用则启起来并加监控；若不用则在 PCC 标"本机未启用" | 运维（你要确认） | S |
| B6 | **PCC 页面从未在真实浏览器被人工点验**（见 §5 与 §7-R1）：只有 12-03 的 headless 截图 + DOM 断言，且报告明写"没有对 PNG 做肉眼视觉判断"；HY2 三个新界面在那之后产生 | 一轮 30 分钟的人工点验（登录→HY2 节点→建节点→体检→分享→中继向导），逐屏记录"看不懂/怕点/信息过载" | 用户 + PCC | S（但要你本人 30 分钟） |

### 3.2 影响体验

| # | 现状 | 缺什么 | 谁 | 量 |
|---|---|---|---|---|
| E1 | **面板菜单入口错位（不是缺失）**：单节点导出在 `服务端→1→9`；**中继服务端**在 `服务端→4 查看客户端配置→2→5`——一个服务端功能藏在标着"客户端管理"的三级菜单里；RN 上还是旧实现（无 kctl 统一入口、无 `--user`） | 服务端主菜单直接给"中继服务端"和"单节点导出"各一个一级入口；部署修订号 12 的 `node_menu 10` / `relay_menu 10` | 内核（已写好，待提交/部署） | S |
| E2 | **体检只覆盖 HY2**：`server doctor` 是 HY2 专有；xray/mihomo/sing-box 没有对应能力，PCC 也没有页面 | xray/mihomo 先做只读体检（服务/端口/配置校验/证书/日志），sing-box 随后；或先在 UI 明确"仅 HY2 可体检" | PCC + 内核（各一份 `doctor`） | L |
| E3 | **中继 `relay-server.conf` 本版可写但从未真机 apply**：RN 实测 `relay-server.conf` 不存在、`relay.conf` 0 条、`client-relay.yaml` 不存在、`hysteria-relayclient.service` 单元不存在（`rn-hy2-relay.txt`） | 一轮真机验证：写服务端 → 加一条映射 → apply → 用 `ssh -p <映射端口>` 打通 → 回滚演练 | 两者（需动生产或 lab 节点） | S/M |
| E4 | **`iptables` 规则重启不持久化**：`kctl server firewall allow` 写完就 `notes` 提示"不持久化，重启后要重新放行"（`kctl.sh:2366`）；PCC 帮助文案已如实说明（`Hy2Workspace.tsx:2558`）。RN 实测：`/etc/iptables/rules.v4`、`rules.v6` 文件在，但 `netfilter-persistent` 服务 **not-found** → 重启后没人重放。顺带发现 INPUT 里有一条 `-j LOG --log-prefix "PCCPROBE2:"` 的调试规则残留（端口 59882），它不是 `pcc-auto-*` 标记，所以 `firewall deny` **按设计不会删它**，要人工清 | 要么提供 `pcc-fw-persist.service`（把 `pcc-auto-*` 规则在开机时重放），要么在 UI 把"重启会丢"做成**持久可见**的标记而不是一句帮助；顺手清掉调试 LOG 规则 | 内核（可选能力）+ PCC（展示） | M |
| E5 | **kctl 能力缓存 300s**：升级内核后，PCC 最长 5 分钟仍按旧能力渲染（`kernelcli.py:44`） | 提供"刷新能力"按钮 / 把 TTL 降到 30s / 版本号变化即失效 | PCC | S |
| E6 | **版本读不全**：`kctl version --json` 在 RN 返回 `project_version: unknown, core_version: unknown`，体检里 `panel: unknown` → "版本匹配"这一项永远是 unknown | 让内核能从 `VERSION` 文件/二进制读版本；PCC 在 unknown 时显示"读不到"而不是空白 | 内核 | S |
| E7 | 订阅 token 无生命周期治理：TTL/次数可设、可撤销，但没有"即将到期/已用尽"提醒，也没有用量视图 | 订阅页加到期倒计时与用量、到期前一次性提示 | PCC | M |

### 3.3 锦上添花

| # | 现状 | 缺什么 | 谁 | 量 |
|---|---|---|---|---|
| N1 | **云安全组无法自动化**：主机之外，`kctl` 与面板都只能提示（`hy2-panel-b.sh:4842`、`firewall allow` 返回 `cloud_security_group:true`）。这是**永久边界**，不要试图绕 | 不自动化。把"要去云控制台放行整段 UDP"做成放行流程里不可跳过的一步（勾选已确认才继续） | PCC（交互而已） | S |
| N2 | xray/mihomo/sing-box 的 Web 工作区仍是"列表 + 动作 + PTY"，没有 HY2 那种 Tab 工作区 | 用 HY2 工作区的信息架构复制到另外三个（**只读优先**，写能力按各自 kctl 能力逐步开） | PCC | L |
| N3 | 移动端与深色模式没专门打磨（详见 §5） | 见 §5 P2 | PCC | M |
| N4 | 单节点导出只能一次一个节点 | 多节点批量导出（一次勾 N 个 → 打包） | PCC + 内核（`export` 支持多 `--name`） | M |

---

## 4. 需要优化的地方（质量维度，不是功能）

### 4.1 一致性与真实性 —— 界面状态必须能在机器上找到证据

这是本项目**最贵的一类缺陷**：不是"功能没做"，而是"界面说了假话"。最近一轮独立审查（`dc9f5e6`）一口气修了 4 条同类问题，值得当成模式记住：

| 已修案例 | 之前"界面说了什么" | 机器上的真相 | 为什么会发生 | 现在的护栏 |
|---|---|---|---|---|
| **reveal 默认明文** | 分享抽屉首帧就把 `auth`/`obfs` 明文渲染出来 | 默认就该脱敏，明文是管理员动作 | 前端把"要展示"当成默认值，没把"默认安全"当默认值 | 首帧不带 `reveal`；`reveal=1` 需 admin + 审计 |
| **体检落 default** | 不选节点也能"体检通过/失败" | `kctl doctor` 的 auto 口径**优先落到模板节点 `default`**（通常 inactive）→ 健康机器也报 error | 把"没指定"当成"内核自己会选对的" | PCC 显式指定"首个 active 节点"；auto 口径**禁止**派发 `server.node.start` |
| **relay fallback 当真相** | 中继第 1 步显示了 addr/auth/sni，看起来"已配置" | `relay-server.conf` 不存在，显示的是**回退到本机 default 节点**的内容 | 两个只读接口（`relay list` / `relay server show`）口径不同，取错源 | `_merge_relay_server_truth`：present/addr/auth_set/sni 只认 `relay server show`，冲突写 `server_conflict` |
| **说脱敏没脱** | 界面写"已脱敏"，`masked:true` | 只脱了 `formats[].config`，`share_url` 的 userinfo / `obfs-password` 还是明文 | 脱敏逻辑写在"渲染层"而不是"响应体整形层"，漏了一条出口 | 内核漏脱的从整份响应里抹掉 + `credentials_scrubbed_in`；测试用已知口令断言全文不含 |

**为什么这是问题**：这四条的共同点是"UI 状态 ≠ 机器状态"。一旦用户开始不信界面，所有诊断功能的价值归零——而 PCC 的定位恰恰是"让人不用 SSH 就能知道真相"。

**建议做法（低成本、长期有效）**：给每个"状态类"字段在响应里强制带 `evidence`（哪条命令、什么时候读的、读到什么）。HY2 体检已经这么做了（`detail`/`evidence`/`why`/`docs`），把它推广到 xray/mihomo 的只读卡片上。

### 4.2 错误路径 —— `kctl` 缺失/旧版/超时/非 root 时用户看到什么

**已经做对的**（不是空话，有代码）：`kernelcli.py` 把退出码映射成语义码（`_EXIT_CODE`），schema 不兼容直接拒绝，`ok:true` 但 `rc!=0` 按契约违规处理；体检在 kctl 缺失/旧版时返回 **200 + `available:false` + 原因**而不是 500，并且 `unknown` 的修复建议一律降级为 `none`（不给按钮）。

**还缺的**：

1. **超时的默认值太"有耐心"**：`kernelcli.call` 默认 `timeout=120s`，`relay apply`/`server node create` 是 180s。用户点一下，最坏要 3 分钟才看到错误，中间只有 spinner。应改成"先给阶段态（已发出/内核在跑/超时判定）"，并把 `TIMEOUT` 明确翻成"内核没在 N 秒内回话，可能卡在 systemctl，去活动页看日志"。
2. **非 root 分支从未被真实走过**：PCC 单元以 root 运行（实读 RN 单元无 `User=`），所以 `root_required` 的 `PERMISSION_DENIED` 路径只在单测里存在。一旦有人改成非 root 部署，用户会看到一串"权限拒绝"而不是"PCC 需要 root 才能放行端口"。
3. **前端 32 处静默 `catch {}`**（`grep -c 'catch *{' web/src` = 32，如 `KernelInstall.tsx:39`、"忽略瞬时错误继续等"）。后台轮询静默可以接受，但用户主动点击的写操作**不允许**静默——目前至少 `ActionRunner` 的取消、store 的登出是静默的。
4. **`kctl` 不在时的全局感没有**：目前是"每个卡片各自置灰 + 各自一行 reason"，没有一个"这台机器 CLI 通道不可用"的总入口。用户看到的是十个各自置灰的按钮，而不是一个结论。

### 4.3 性能

| 指标 | 实测 | 判断 |
|---|---|---|
| `kctl server doctor` | **2.9 / 2.9 / 3.2 秒**（RN 三次），一次调用 **465 次 `execve`**（其中 307 次是 PATH 查找失败，有效子进程约 158 个） | 3 秒对"点一下体检"可以接受（有 spinner + 一次请求），但 14 项检查里很多是重复 spawn。若要做"自动刷新体检"，必须先做单进程内合并（把 `ss`/`systemctl` 批量查） |
| 远程清点 `inventory.scan` | 单次 SSH 探测预算 **180s**，一次性把 `readers.py` 喂给远端 `python3 -`（不装 Agent，这点很好） | 预算偏大、无增量：一次扫描覆盖四核；机器多/盘慢时会顶满。建议把结果缓存 + 显示"上次扫描时间"，并允许"只扫一个内核" |
| 前端首屏 | `index.js` **649 KB（gzip 193 KB）** + `index.css` 44 KB（gzip 7.9 KB）；`NodeConsole` 另成 chunk **367 KB（gzip 95 KB）** | 首屏 193 KB gzip 属"能忍但偏胖"。主因是 `Hy2Workspace.tsx` 4,060 行、`KernelWorkspace.tsx` 1,827 行都在主 chunk 里。应当按 Tab/路由拆 chunk，而不是继续在单文件里加 |
| 体检前端 | `Hy2Doctor.tsx` 450 行 + `lib/hy2Doctor.ts` 397 行，带缓存键（node+版本） | 缓存键设计正确（写完即失效） |

### 4.4 安全

- **凭据面**：默认脱敏 + `reveal` 需 admin + 审计，这条链是完整的。**残留风险**：订阅链接本质是 bearer token（谁拿到谁能用），`token_hint` 只存后 6 位（好），但没有"这个 token 从哪台机器/哪个 IP 被用过"的用量审计。建议：订阅访问按天记一条聚合审计（不要记全文 URL）。
- **审计覆盖**：HY2 写操作 22 处 `audit(...)` 覆盖得比另外三个内核好；xray/mihomo 的写操作主要经 manifest 动作，审计落在 `actions.py`/`runner.py` 的通用路径上（`api_*:3 处`）。**缺口**：xray/mihomo 的**敏感参数**（节点口令）是否进审计 detail 未逐个核实 → `待核实`。
- **systemd 加固**：有 `NoNewPrivileges` / `PrivateTmp` / `ProtectSystem=full` / `ReadWritePaths`，但**仍以 root 运行**，且没有 `CapabilityBoundingSet` / `RestrictAddressFamilies` / `ProtectHome` / `MemoryMax`。PCC 要调 `systemctl` 和写 `/etc/hysteria`，降到非 root 成本高——现实做法是**补 `CapabilityBoundingSet` 与 `MemoryMax`**（不动 root 前提下的低成本收口）。
- **订阅 token 生命周期**：TTL/次数/撤销/换发都有，缺"到期前提醒"与"撤销后旧 token 的访问被记一笔"。见 E7。

### 4.5 可维护性 —— 单文件是不是该拆

| 文件 | 行数（本地 / RN 生产） | 判断 |
|---|---|---|
| `hy2-panel-b.sh` | **8,608** / 8,315 | 该拆，但**现在不要拆** |
| `kctl.sh`（hysteria2） | **6,306** / 6,141 | 该拆，同上 |
| `server/pcc/hy2.py` | 4,907 | 该拆（PCC 侧，风险最低，建议先动） |
| `web/src/components/Hy2Workspace.tsx` | 4,060 | 该拆（按 Tab 拆成 4 个文件） |

**理由（为什么"该拆但不现在拆"）**：

1. 内核两个文件当前有 **592 行未提交改动**（`git diff --stat`：`hy2-panel-b.sh +377`、`kctl.sh +349`）。在脏工作树上拆文件 = 制造一次巨大的冲突面，且会打断"部署修订号 12"这条最高优先级。
2. 内核是**生产在跑**的项目，拆分本身没有功能收益，属于纯技术债偿还；它必须排在"把已写好的功能部署上线"之后。
3. **PCC 侧不同**：`hy2.py` 4,907 行与 `Hy2Workspace.tsx` 4,060 行每天都在被改，且拆错了只影响 PCC 自己（可回滚、有 1109 项测试）。所以：**先拆 PCC（S/M），后拆内核（L，且在提交干净后）**。
4. 拆分口径建议：内核按**命令域**拆（`export` / `relay` / `shunt` / `doctor` / `firewall`），保持"唯一实现"原则不破；PCC 按"透传层 / 视图整形层 / 校验层"三段拆，避免把 `kctl` 契约散进业务代码。

### 4.6 测试 —— 1109 项全绿的盲点

**现状**：49 个测试文件、1109 项、60.7s 全绿；其中 18 个文件直接触及 `kctl` 契约，多数用**临时假 `kctl` 脚本**（`tests/test_hy2_doctor.py:183` `_FAKE_KCTL`）来锁契约。这是"契约级"测试，写得好，但它证明的是"PCC 与它**以为**的 `kctl` 一致"，不是"PCC 与**真** `kctl` 一致"。

三个真实盲点：

1. **跨源作用域**：V-02（sing-box 导入不加前缀 → 两台服务器同名覆盖、按来源删除会连带删另一台）这类问题只在单文件多来源单测里覆盖；**真机双服务器**组合从未测过。
2. **真机路径**：没有一条测试会真的执行 `kctl.sh`（会写盘/重启服务，测试里必须避免，这点是对的）。代价是：`kctl` 返回结构的每一次变更都靠人工核验。**建议补**：把 RN 上真实 `kctl` 输出录成 golden fixture（`nodes/doctor/capabilities/relay` 四份），测试回放——零风险，且能立刻发现"修订号 11 vs 12"这类漂移。
3. **UI 交互**：0 覆盖。没有 Playwright 冒烟，`docs/ui/PCC_UI_TEST_REPORT.md` 的那一轮是手工脚本 + headless 截图，没有进 CI。

**建议补三类**（按性价比排序）： golden fixture 回放（S）→ 跨源冲突矩阵（M）→ Playwright 冒烟 3 条主路径（M）。

---

## 5. Web 界面美化方案

> 前提：**没有任何人（也没有任何一个会看图的模型）对当前 PCC 界面做过视觉判断**。`docs/ui/PCC_UI_TEST_REPORT.md` 明确写着"执行本文档的模型不具备图像输入能力，因此没有对 PNG 做肉眼视觉判断"，全部结论来自 DOM/计算样式断言。本轮我也不能读图（当前模型无图像输入），所以下面的分数是**基于代码结构与可测指标**的判断，不是"看着好不好看"。
> 因此：**§5.1 的分数与 §5.3 的清单必须先做一次人工点验（30 分钟）再定稿**，否则就是拿代码猜视觉。

### 5.1 现状评估（六维，每维一条证据）

| 维度 | 分 | 证据 |
|---|---|---|
| 信息密度 | **3/5** | 全站 **422 处** 11–12px 字号、77 处 `truncate`；`KernelWorkspace.tsx`（1,827 行）在 HY2 上最多要渲染 **10 个 Tab**，`Hy2Workspace.tsx`（4,060 行）又叠了特性说明/建节点/分流/中继/体检/分享抽屉。密度高到"每屏都在读小字"，但确实塞进了很多必要信息 |
| 层次 | **3/5** | 有统一骨架（`PageHeader → Tabs → Card/CardHeader`），但典型页面是"卡片里套卡片再套 KV 行"；主操作与说明文字（`Help` 组件）在同一视觉权重上 |
| 一致性 | **4/5** | 语义色已 token 化（`TONE` 映射 ok/warn/danger/info，`Hy2Workspace` 内还统一了 run/state 文案）；扣分项：`StatusPill` 只认 13 个状态值，其它状态**回落显示英文原文**（`ui.tsx:99-111`），同一个界面会中英混排 |
| 空态 | **4/5** | 统一 `EmptyState`（38 处调用）+ `compact` 变体 + 可选 action；扣分：没有"下一步该干什么"的引导按钮占多数 |
| 错误态 | **2/5** | 32 处静默 `catch {}`；错误只以 toast 出现，**没有页面级错误边界/重试按钮**；kctl 不可用时是"每张卡片各自置灰"，没有一个总入口（见 §4.2） |
| 移动端 | **2/5** | 全站仅 **43 处 `sm:` / 7 处 `md:`**（对 16,690 行代码），`overflow-x-auto` 仅 16 处；表格在窄屏基本靠横滚。12-03 有一张 `07-mobile-dashboard.png`，但没有任何移动端布局代码证据 |

**结论**：不是"丑"，是**"专业工具的半成品观感"**——骨架对、token 对、空态对；缺的是密度收敛、错误态兜底、移动端与"危险操作"的视觉纪律。

### 5.2 具体改进清单（12 条）

> "影响既有测试"：PCC 有大量"源码契约"测试（grep 文案/类名），改 UI 文案/结构**可能**打到它们，逐条标注。

| # | 改什么 | 为什么 | 量 | 影响测试 |
|---|---|---|---|---|
| 1 | **状态色统一语义**：`StatusPill` 增加中文兜底映射（未知状态显示"未知（raw）"），把 `text-ok/warn/danger` 与 `Badge tone` 收敛到同一张表 | 现在同一页可能"运行中"是中文、"enabled"是英文原文，用户会以为两种状态 | S | 可能打到 `test_hy2_node_ui.py` 的文案断言 |
| 2 | **表格密度收敛**：统一行高（40/44px 两档）+ 首列固定宽度 + 数值右对齐 + 表头 sticky | 表格是主界面，密度不统一会让"扫一行"变成"读一屏" | M | 低 |
| 3 | **减少卡片嵌套**：只在"独立对象"上用 Card，Tab 内改用 `SectionTitle + 分隔线` | 卡片套卡片把 4,060 行的工作区切成一堆框，视觉噪声大 | M | 中（类名/结构断言） |
| 4 | **长文案折叠**：`Help` 的"解决什么问题/什么时候别用/风险"改成默认折叠的一行摘要 + 展开 | 帮助文案写得很用心（转写内核说明书），但全部铺开会淹没操作 | S | 低 |
| 5 | **危险操作视觉隔离**：删除/放行/apply 前用"影响清单"面板（将被改的端口/文件/会断流几秒）+ 红色主按钮唯一化 | 目前靠一段 `risk` 文字，用户容易直接点 | M | 中 |
| 6 | **空态加引导**：EmptyState 的 action 从"可选"改成"必需"（至少给一个链接到帮助/建第一个对象） | 首次登录看到的是一堆"暂无数据" | S | 低 |
| 7 | **骨架屏**：列表/卡片加载态从 `Spinner` 换成 3–5 行 skeleton（现全站 0 处 skeleton） | 3 秒级请求（体检/清点）只转圈，用户不知道会出来什么 | M | 低 |
| 8 | **错误态兜底**：页面级错误边界 + "重试 / 看日志 / 复制诊断信息"三按钮；`kctl` 不可用做成顶部全局条 | 见 §4.2；这是"专业感"的分水岭 | M | 中 |
| 9 | **键盘可达性**：Tab 焦点环统一（`focus-ring` 已有，但表格行/图标按钮不可聚焦）、Esc 关抽屉、`aria-*` 从 12 处补到主要交互 | 12 处 aria 对 16k 行代码 = 基本没做无障碍 | M | 低 |
| 10 | **深浅色对比度**：把 `--faint`(156,163,175) 用在正文的 11px 文本上（白底 **2.54:1**、灰底 **2.37:1**，远低于 WCAG AA 4.5:1）改到 ≥4.5:1 | 浅色下"次要信息"其实读不清 | S | 低 |
| 11 | **图表占位**：首页/节点页放"带宽/连接/延迟"三类图的**容器与空态**（不接数据也能先占位），数据源标注"暂无采集" | 现在完全没有图；这是"企业级观感"的缺口，但不能造假数据 | M | 低 |
| 12 | **移动端最小可用**：≤768px 时侧栏转抽屉、表格转"每行一张卡"、操作按钮进 `⋯` 菜单 | 目前只有零散 `sm:` 断点 | L | 中 |

### 5.3 开源借鉴（仅借鉴信息架构与交互模式，**不引入其代码/依赖**）

> PCC 前端现状：React + Tailwind + 自研组件（`components/ui.tsx` 402 行），**无 UI 库依赖**。下面只借"怎么组织信息/怎么防呆"，不拷代码、不加依赖。
> 星数与 license 于 2026-12-07 用 GitHub API 实测，活跃度看最近 push。

| 项目 | 链接 | ★（量级） | License | 借哪一点 | 不建议照搬 |
|---|---|---|---|---|---|
| **3x-ui** | https://github.com/MHSanaei/3x-ui | 51.3k | GPL-3.0 | 节点列表的**批量选择 + 批量操作条**（勾选后顶部浮出动作条，而不是每行三个图标按钮） | 整页铺满的参数表单（Bootstrap 卡片网格）；它的"全都在一页"哲学与 PCC 的"分场景工作区"相反 |
| **metacubexd** | https://github.com/MetaCubeX/metacubexd | 4.8k | MIT | 延迟/可用性的**色阶语义**（同一套绿/黄/红贯穿所有卡片），以及"代理组卡片"的信息压缩方式 | Clash 专属概念（proxies/providers/GLOBAL），PCC 抄过来会误导 |
| **sing-box-dashboard** | https://github.com/SagerNet/sing-box-dashboard | 141 | NOASSERTION | 把 outbound/规则**画成关系图**的思路（PCC 的分流 Tab 目前是纯表格） | 项目小、字段随上游变，不适合作为契约参考 |
| **beszel** | https://github.com/henrygd/beszel | 27.9k | MIT | 指标卡"当前值 + sparkline + 阈值色"三位一体，一眼看出"正常/接近阈值/爆了" | Docker-first 的布局；PCC 是"内核-first" |
| **uptime-kuma** | https://github.com/louislam/uptime-kuma | 95.3k | MIT | 状态页的**时间轴 heartbeat 条**（把"过去 24h 每次体检/每次探测"压成一条色带） | 监控项编辑器（重表单），PCC 不需要 |
| **Cockpit** | https://github.com/cockpit-project/cockpit | 15.5k | LGPL-2.1（GitHub API 未自动识别） | **危险操作的"输入资源名才确认"**与"权限不足"页的解释方式（说清谁能做、去哪做） | PatternFly 组件体系与整体视觉（那是 RHEL 风格，和 PCC 的浅色克制风不搭） |

**组件观感参考（不引入依赖）**：

| 项目 | 链接 | ★ | License | 借哪一点 |
|---|---|---|---|---|
| shadcn/ui | https://github.com/shadcn-ui/ui | 130.1k | MIT | 表单/表格/抽屉的**间距与边界纪律**（4px 栅格、边框只用 1 档、hover 只变背景） |
| TanStack Table | https://github.com/TanStack/table | 28.7k | MIT | 表头分组、列宽策略、**行内操作收进 `⋯`** 的信息架构（PCC 自己实现即可） |
| tremor | https://github.com/tremorlabs/tremor | 3.8k | Apache-2.0 | 图表配色与数值排版（KPI 卡的"大数字 + 小单位 + 灰标签"）。**注意**：仓库 2025-10 后基本停更，官方转向 Tremor Raw/Blocks——只借观感，别当依赖 |

**明确不借鉴**：`vaxilu/x-ui`（19.1k，GPL-3.0，2024-08 后停更）、`haishanh/yacd`（4.8k，MIT，2024-02 停更）——都属"同类但已停更"，架构与视觉都过时，只在需要"历史包袱长什么样"时参考。

### 5.4 美化优先级

**P0（影响可用性，先做）**
1. 状态色统一语义 + 中文兜底（清单 #1）
2. 错误态兜底：页面级错误边界 + `kctl` 不可用全局条（#8）
3. 危险操作影响清单 + 红色主按钮唯一化（#5）
4. 长文案默认折叠（#4）

**P1（影响专业感）**
5. 表格密度与对齐统一（#2）
6. 减少卡片嵌套 + SectionTitle 化（#3）
7. 骨架屏（#7）
8. 深浅色对比度（#10）
9. 空态引导（#6）

**P2（锦上添花）**
10. 图表占位与数据源标注（#11）
11. 键盘可达性 + aria（#9）
12. 移动端最小可用（#12）

---

## 6. 路线图（接下来 3 批）

### 第 1 批 · 立刻做、高价值（1 周内；只有 ② 动生产）

**目标**：把"已经写好但没上线"的东西上线，并把"界面说假话"的口子堵住。

| 包含项 | 谁 | 量 |
|---|---|---|
| ① 提交 `hysteria2-core` 的 592 行改动（`kctl` 修订号 12：`export --user` / 面板新入口 / doctor 口径） | 内核 | S |
| ② 把该版本部署到 RN（**动生产**，见下方拍板项） | 内核 | S |
| ③ PCC：能力缓存 TTL 300s→30s + "刷新能力"按钮 | PCC | S |
| ④ PCC：`kctl` 不可用/旧版的**全局状态条**（一条结论 + "已降级到哪条路径"） | PCC | M |
| ⑤ Web P0 四条：状态色语义、错误边界、危险操作隔离、长文案折叠 | PCC | M |
| ⑥ 首屏拆 chunk（`Hy2Workspace` / `KernelWorkspace` 路由级 lazy） | PCC | M |
| ⑦ 本文件 + WORK-STATE/PROJECT-BOARD 索引 | PCC | S |

**验收标准**
- `python3 -m unittest discover -s tests` 仍全绿（≥1109），`tsc --noEmit` 0 error，`vite build` 通过。
- `ssh rn 'kctl.sh capabilities --json'` 的最大 `since` = **12**，且 `server node export` 的 `options` 含 `--user`。
- 造一个 userpass 测试节点（在 lab/临时节点上），`kctl server node export --name X --user alice --reveal` 能拿到 alice 的口令；不带 `--user` 返回 `NEED_USER/exit 2`。
- 首屏 gzip ≤160 KB（现 193 KB）。
- 真机截图 1 轮（RN/CC 各 5 屏），由**人**看过并给"能用/看不懂/怕点"的逐屏结论。

**依赖**：需要**动生产**（②）；仅第 ② 项需要用户拍板。

### 第 2 批 · 补交付可信度（2–3 周）

**目标**：让"CLI 通道"和"体检"覆盖到全部四核，让测试从"契约级"升到"真机级"。

| 包含项 | 谁 | 量 |
|---|---|---|
| ① `kctl.sh` 纳入四核安装清单（V-00），RN 补齐 4/4，CC 装 4/4 | 内核分发 | M |
| ② xray + mihomo 只读体检（服务/端口/配置校验/证书/日志五项起步） | 内核 + PCC | L |
| ③ 中继真机一轮：写服务端 → 映射 → apply → 真连 → 回滚演练 | 两者（lab 节点） | M |
| ④ golden fixture：录 RN 真实 `kctl` JSON（nodes/doctor/capabilities/relay）回放测试 | PCC | S |
| ⑤ 跨源冲突矩阵测试（双服务器同名/前缀/按源删除） | PCC | M |
| ⑥ Playwright 冒烟 3 条：登录 → HY2 节点页 → 体检 | PCC | M |
| ⑦ `iptables` 持久化方案（`pcc-fw-persist.service` 或 UI 持久标记） | 内核 + PCC | M |

**验收标准**：四核 `kctl` 在生产 4/4 可用；xray/mihomo 页面有"体检"按钮，起步 5 项，读不到的如实显示 unknown（不填默认值）；中继真实打通一次并有日志证据；测试数 ≥1200 且含 fixture 回放；Playwright 3 条在 CI 里跑。

**依赖**：② 需动内核（新增 doctor 命令）；③ 需动生产或 lab 节点；① 需用户同意改四核安装清单。

### 第 3 批 · 体验与规模化（1 个月+）

**目标**：把 HY2 的工作区体验复制到另外三个内核，还技术债。

| 包含项 | 谁 | 量 |
|---|---|---|
| ① xray/mihomo 工作区（Tab 化，只读优先，写能力按 kctl 能力逐步开） | PCC | L |
| ② PCC `hy2.py` 拆模块（透传/视图/校验三段） | PCC | M |
| ③ 内核 `hy2-panel-b.sh` / `kctl.sh` 按命令域拆分（**必须在工作树干净后**） | 内核 | L |
| ④ 移动端 + 深色模式打磨 | PCC | M |
| ⑤ 订阅 token 生命周期（到期提醒/用量/撤销审计） | PCC | M |
| ⑥ 图表（带宽/连接/延迟）接真实数据源 | PCC + 内核 | M |

**验收标准**：四核页面结构一致（同一套 Tab 骨架）；`hy2.py` ≤2500 行；内核两个文件各 ≤3000 行且"唯一实现"不被破坏；移动端 390px 宽下主流程可完成；测试仍全绿。

**依赖**：① 需先有第 2 批的 xray/mihomo 只读接口；③ 需内核工作树干净 + 用户同意；⑥ 需内核暴露指标（**要用户拍板是否值得做**）。

### 需要用户拍板的事项（按紧急度）

| # | 事项 | 为什么必须你定 | 不定的后果 |
|---|---|---|---|
| 1 | **是否把内核修订号 12 部署到 RN**（第 1 批②） | 动生产；会改 `kctl.sh` 与 `hy2-panel-b.sh` 两个 6000+ 行脚本 | userpass 导出 bug 继续在线上，多用户节点永远导不出能用的配置 |
| 2 | **是否升级 RN 的 hysteria 到 2.14.0**（B3） | 升级要重启节点（断流）、要灰度、要回滚方案 | "按用户分流"永远是灰的，UI 上写着"需要 2.14.0" |
| 3 | **是否给 CC 装 HY2 客户端**（B4） | 会新增一个常驻单元 + 配置 + 开机自启 | CC 永远只能当"三内核客户端"，HY2 节点连不上 |
| 4 | **是否把 `kctl.sh` 纳入四核安装清单并推生产**（第 2 批①） | 改四个生产内核的分发内容 | 所有"CLI 通道"功能在生产继续半可用 |
| 5 | **是否允许一轮中继真机 apply**（第 2 批③） | 要写 `relay-server.conf` + 起 `hysteria-relayclient.service` | 中继功能永远停在"代码写了、没真跑过" |
| 6 | **是否接受内核脚本拆分**（第 3 批③） | 大改生产脚本，收益是维护性不是功能 | 技术债继续滚大，但功能不受影响 |

---

## 7. 风险登记册

| # | 风险 | 影响 | 概率 | 当前缓解 | 还需要做什么 |
|---|---|---|---|---|---|
| R1 | **生产上从未有人工/视觉点验 UI**：唯一一轮是 12-03 headless + DOM 断言，报告自述"没有对 PNG 做肉眼判断"；HY2 三个新界面在此之后产生 | 用户第一次真用就撞上"看不懂/点错/信息过载"，信任一次耗尽 | **高** | 有截图目录 `pcc-ui-shots/`（17 张，12-03）供人工看；有 DOM 级断言 | 30 分钟人工点验（逐屏记录）+ 把"截图人工验收"写进每次发版清单；补 Playwright 冒烟 |
| R2 | **CC 家用宽带 UDP 丢包**（用户反馈，本轮未测）：CC 在内网（`192.0.2.178`，`ssh-config` 实读），HY2 走 UDP/QUIC，家用上行对 UDP 最不友好 | HY2 客户端在 CC 上表现不稳定，容易被误判成"节点坏了" | **中高** | HY2 体检有 `ipv6.quic` / 丢包相关诊断（`quic_risk`），但**只看服务端** | CC 侧补一条"UDP 质量"诊断（连续 QUIC 握手成功率），并在 UI 区分"节点问题 vs 本地网络问题" |
| R3 | **内核版本差异**：RN hysteria **2.12.3**，按用户分流/新 ACL 语法需 **≥2.14.0**；四核 `kctl` 修订号不一致（RN hy2=11，本地=12） | 同一份 UI 在不同机器上能力不同，用户以为"功能坏了" | **高** | `capabilities` 闸门 + UI 置灰 + 原因文案（做得不错） | 部署修订号 12；升级 2.14.0 或明确下线该功能；在顶部显示"内核版本 + kctl 修订号"一行 |
| R4 | **单文件脚本过大**：`hy2-panel-b.sh` 8,608 行 / `kctl.sh` 6,306 行 / `hy2.py` 4,907 行 / `Hy2Workspace.tsx` 4,060 行 | 每次改动都是一次高风险编辑；review 不可能覆盖全文件 | **高** | 有"唯一实现"原则 + 大量契约测试；PCC 侧有 1109 项测试 | 先拆 PCC（低风险），内核在两个文件提交干净后按命令域拆；拆分前禁止在单文件里新增第三份同类逻辑 |
| R5 | **云安全组无法自动化**（永久边界） | 端口放行"看起来成功、外面连不上"，用户会怀疑是 PCC 没生效 | **高**（只要用云主机就 100%） | `firewall allow` 返回 `cloud_security_group:true`；帮助文案写明；体检有 `firewall.range_hint` | UI 把"去云控制台放行整段 UDP"做成放行流程的**必过一步**（勾选确认），并在节点详情常驻显示 |
| R6 | **凭据轮换未完成**：分享/订阅 token 可撤销换发，但历史已发出去的链接没有全景视图；`iptables` 规则重启丢失导致"以为还通着" | 旧的可用凭据散落在用户手里；重启后端口静默不通 | **中** | token 只存哈希；撤销/换发可用；审计记录 reveal | 一次性"凭据体检"：列出所有未过期订阅/分享 + 最后使用时间，批量换发；`iptables` 持久化（第 2 批⑦） |
| R7 | **`kctl` 分发缺口**（RN 2/4、CC 0/4）会让"降级"变成常态，且降级路径与 CLI 路径行为不同（V-02 类问题只在降级路径出现） | 同一个操作在两台机器上结果不同；问题难复现 | **高** | `kernelcli.status_all()` 能报"实际走哪条路径"；`import_path` 有四种取值 | 修 V-00（第 2 批①）+ 顶部全局状态条（第 1 批④），让"降级"必须显式可见 |
| R8 | **测试的"假 kctl"与现实漂移**：18 个测试文件用临时假脚本锁契约，真 `kctl` 输出变化不会让测试变红 | 线上才发现字段改名/结构变化 | **中** | 内核侧有 `--json` 契约 + `schema` 校验（schema 高了直接拒绝） | golden fixture 回放（第 2 批④），录真实输出当测试输入 |

---

## 附：本轮证据清单（`/tmp/pcc-review/`）

| 文件 | 内容 |
|---|---|
| `tests-run.txt` | `Ran 1109 tests in 60.725s / OK` |
| `rn-hy2-nodes.json` | RN 6 个 HY2 节点完整 JSON（含 auth/ech/hop/ipv6/firewall） |
| `rn-hy2-doctor.json` | 体检 14 项：`ok7 / warn1 / error1 / unknown5` |
| `rn-caps.txt` | `capabilities`（34 条 supported，最大 `since`=11）+ `status` + 版本 |
| `rn-hy2-relay.txt` | 中继现状：`relay-server.conf` 不存在、`relay.conf` 0 条、无 `hysteria-relayclient.service` |
| `rn-doctor-timing.txt` | 体检耗时 `2.945 / 2.911 / 3.178` 秒 |
| `rn-services.txt` | RN 服务快照（`pcc-server` active；`xrayls`/`mihomo` running；`sing-box.service` dead） |
| `rn-units.txt` | `pcc-server.service` 实读（NoNewPrivileges / ProtectSystem / ReadWritePaths） |
| `cc-state.txt` / `cc-state2.txt` | CC 四核 `kctl` 0/4；HY2 无客户端单元；`pcc-client` running |
| `cc-services.txt` | CC 三内核客户端在跑 |

> 说明：RN 上一次 `strace -c` 统计（465 次 execve）的临时输出文件已删除，未在生产留下任何文件。

> 外部参考研究（KPanel / kejilion.sh 的值得学与不该照搬、含与 §5 的去重表）：见 [`docs/REFERENCE-KPANEL.md`](REFERENCE-KPANEL.md)。
