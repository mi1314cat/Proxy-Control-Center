# PCC 2.0 现状汇总（问题 / 未实现功能 / 需在其他项目做的事）

> 生成时间：2026-12-04 · 分支 `pcc/2.0-implementation` · 最新提交 `76d5b27`
> 测试：**389 项通过** · 后端模块 48 个全部可导入（无 NameError 类隐藏错误）
> 部署：RN（Server，18788）/ CC（Client，8788），双角色隔离

---

## 一、当前已验证可用的能力（真实机器上跑过）

| 模块 | 状态 | 证据 |
|---|---|---|
| 四核状态展示 | ✅ | RN 5 个内核 active，首页/列表/工作区均显示真实状态 |
| 一键部署（3 内核） | ✅ | RN 实跑：xray/mihomo/sing-box 全部 exit 0 + 各自校验器通过（110s），测试后完整恢复 |
| 四合一订阅（服务端） | ✅ | 创建/列表/访问次数/停用/撤销/重新生成链接；服务端统计记录字节数 |
| 订阅拉取（客户端） | ✅ 部分 | 经本地代理拉取成功；证书指纹信任（TOFU）生效；**仅 sing-box 能落盘** |
| 客户端多服务器隔离 | ✅ sing-box | 两来源写独立分片、tag 去重、幂等（连续 3 次一致）、`sing-box check` rc=0 |
| 整机出口 | ✅ | 写 `/etc/environment.d`、systemd 环境生效、经代理 curl 200、关闭后零残留 |
| 分享管理（服务端） | ✅ | 直连 Share-Service 实时列表 + 停用/启用/撤销/改次数/改有效期 |
| 局域网分发（客户端） | ✅ | 显示真实 LAN 链接（含 token）+ 分发服务状态 |
| 原生面板直达 | ✅ | CC 三内核面板地址 + 用户名/密码/密钥（xray 读 panel.env） |
| 站点标题 / 账户资料 | ✅ | 标题 PUT 生效并回落验证；头像/用户名/改密 |
| 角色隔离 | ✅ | Server/Client 导航与接口权限分离；客户端也能完成只读/安装 |

---

## 二、已知问题（按严重度）

### A 级：影响正确性或安全

| # | 问题 | 影响 | 现状 |
|---|---|---|---|
| **A1** | **mihomo / xray 客户端订阅导入未接通** | 订阅功能对这两个内核"能预演、不能落地"，用户以为同步成功其实没应用 | 已改为**明确拒绝**（`stage=unsupported`）并解释原因，不会写错地方；但功能仍缺 |
| **A2** | **RN 的 HY2 证书 2026-12-14 到期（约 10 天内）** | HY2 服务之后会不可用 | 你自管。续期链路是断的（无 certbot/acme.sh；cron 指向缺失的 `~/auto_cert_renewal.sh`；80 端口被 Docker nginx 占） |
| **A3** | Xray 部署后"实际使用的证书"核验为空 | 无法确认部署用了哪张证书 | 脚本生成物里没有可读的证书路径；已记录为缺口 |
| **A4** | Sing-box 部署时无法强制指定证书 | 你选的是 node-a.example.com，它实际用了 node-b.example.com | 已在 UI 明确提示"由它自己挑，PCC 事后核验"，**未解决**（需改 sing-box-core） |
| **A5** | 一键部署从未在"全新机器"上完整验证 | 未装内核时能否一键装好，未实测 | 安装动作是**交互式 PTY 菜单**，必须人工点；"一键安装缺失"实际是跳终端 |
| **A6** | 订阅明文 token 只存哈希 | 链接丢了只能重新生成 | 已加「重新生成链接」按钮（一次性展示） |

### B 级：功能缺口（详见第三节）

### C 级：整洁度 / 运维

| # | 问题 | 说明 |
|---|---|---|
| C1 | CC 上有 `/opt/proxy-control-center`（**服务端**目录） | 客户端机器不该有；早期遗留 |
| C2 | CC 上有 `/opt/proxy-control-center-agent`、`/etc/proxy-control-center-agent` | 旧 Agent 架构垃圾 |
| C3 | CC 有 `hy2-realm-lab-client-direct/realm.service` 两个 enabled 单元 | 试验残留 |
| C4 | CC 磁盘只剩 **2.7G** | `/root/go/pkg` 约 3.0GB 可回收 |
| C5 | 备份堆积 | `/root/pcc-update-backup-*`、`/root/pcc-test-backup-*` 多次累积 |
| C6 | 深色模式未与浅色逐项对齐 | 任务要求"浅色优先"，深色仅沿用旧配色 |
| C7 | 少数旧页面仍用 Tailwind 调色板（emerald/red） | 未全量迁到语义 token |

---

## 三、未实现的功能（清单）

### 3.1 订阅与客户端

| # | 功能 | 阻塞点 |
|---|---|---|
| B1 | mihomo 客户端多来源导入 | 缺项目侧非交互导入入口 + 无 config.d 合并器 |
| B2 | xray 客户端多来源导入 | xbd 用单文件 `runtime/xray-client.json`，需其节点导入 argv |
| B3 | HY2 客户端订阅 | 只有单节点 client.yaml，多来源无法合并（产品上 HY2 本来只读） |
| B4 | 客户端"恢复上次备份"界面 | 后端有备份能力，UI 未暴露 |

### 3.2 内核工作区

| # | 功能 | 阻塞点 |
|---|---|---|
| B5 | 配置**原文**查看（只读） | 缺 `GET /api/cores/{p}/{r}/config` |
| B6 | Mihomo Provider / 策略组结构化面板 | 缺结构化读接口（只有动作/PTY） |
| B7 | Sing-box 订阅来源（remote subscription）面板 | 数据在 `subscriptions.json`，未暴露 API |
| B8 | 常驻日志视图 | 只有 `logs.view` 动作（走任务） |
| B9 | 内核维度历史指标 / 趋势图 | `metrics` 只记本机整体 |
| B10 | **出站 / 规则集可视化**（你要求搁置的那个） | 三套 schema + 写回安全，中高难度 |

### 3.3 服务端

| # | 功能 | 阻塞点 |
|---|---|---|
| B11 | 真正"从零一键安装内核" | 安装是交互菜单，需要人工点 |
| B12 | 服务端节点名自定义对 mihomo 生效 | 该项目脚本无外部标识入口 |
| B13 | 分享"生成"的结构化表单 | 内容生成属项目职责（现走原生菜单） |
| B14 | 部署后自动核验"证书是否真的被使用" | 依赖项目把路径写进生成物 |

### 3.4 平台

| # | 功能 | 阻塞点 |
|---|---|---|
| B15 | 反向代理 / HTTPS 运行态展示 | 由你负责反代，PCC 不感知 |
| B16 | 首页"最近活动"聚合 | 只有失败任务 |
| B17 | HY2 专用只读状态接口 | 复用 dashboard 字段，版本常空 |

---

## 四、需要去"其他项目"里做的事（你决定要不要在那边改）

> 这些是 PCC 作为"外壳"不该替项目做的事。按收益排序。

### 4.1 mihomo--core （收益最大）

| # | 事项 | 为什么 | 建议形态 |
|---|---|---|---|
| M1 | **客户端非交互导入入口** | PCC 无法安全写其单文件 `conf/config.yaml`（会覆盖你的 proxy-groups/rules） | 例如 `client.sh import --url <订阅> --name <来源> --provider <文件>`，由项目自己生成 provider 并合并 |
| M2 | **全协议脚本接受外部节点名标识** | 三台服务器同名会撞（xray/sing-box 已有，mihomo 没有） | 增加 `M_SERVER_NAME` 环境变量，与 `X_SERVER_NAME`/`SB_SERVER_NAME` 对齐 |
| M3 | 暴露结构化查询 | Provider/策略组/规则现在只能靠 PTY 看 | `mihomo -t` 之外提供 `client.sh list --json`（节点/组/规则） |

### 4.2 xray--core

| # | 事项 | 为什么 | 建议形态 |
|---|---|---|---|
| X1 | **客户端节点导入 argv** | xbd 目前靠交互菜单 + `nodes/` + genconfig.py；PCC 不能绕过它 | `xbd node import --uri <uri> --name <name>` / `--file <json>`，内部调用 `genconfig.py` 并 reload |
| X2 | 客户端支持 confdir 分片 | 现在单文件 `runtime/xray-client.json`，多来源无法隔离 | 允许 `-confdir` 或多文件合并 |
| X3 | 生成物里写入"实际使用的证书路径" | 便于 PCC 事后核验（现在核验为空） | 在 batch 产物里加 `cert:` 字段或 sidecar |
| X4 | DNS / 证书回收等做成 argv | 现在只有交互菜单 | `conf/cert.sh list --json` 之类 |

### 4.3 sing-box-core

| # | 事项 | 为什么 | 建议形态 |
|---|---|---|---|
| S1 | `batch.sh` 不要无条件重置 `SB_BATCH_CERT_*` | PCC 无法强制指定证书（实测选了 node-a.example.com 它用 node-b.example.com） | 保留外部传入的证书变量，只有未设时才自行扫描 |
| S2 | （可选）`client.sh` 增加 `--json` 输出 | 便于结构化展示 | `client.sh list --json` |

> sing-box 的其他能力已经够用：分片合并 ✔、`SB_SERVER_NAME` ✔、`client.sh` 17 个 argv ✔。

### 4.4 hysteria2-core

| # | 事项 | 为什么 | 建议形态 |
|---|---|---|---|
| H1 | 把 `hy2-panel-b.sh` 落地为本地脚本 | 本机只有 curl 包装器 → PCC 无法安装/编排，只能只读 | 直接提供脚本文件（不要 `curl \| bash`） |
| H2 | 提供只读状态入口 | 现在版本字段常空 | `hy2 status --json`（服务状态/端口/版本） |

### 4.5 share-service

| # | 事项 | 为什么 | 建议形态 |
|---|---|---|---|
| P1 | 提供"按节点生成分享"的 HTTP API | 现在 `share.list` / `share.manage` 可用，但**生成**要内容，只能进 PTY | `POST /api/v1/shares`，请求带 `provider` + `node` 或 `content`，服务端自己取产物 |
| P2 | 分享列表增加 `node` 字段 | UI 想按节点聚合 | 列表项里带 node/协议/备注 |

---

## 五、建议的下一步（供你选）

| 优先级 | 事项 | 依赖 | 工时估计 |
|---|---|---|---|
| **P0** | 清理 C1–C5（CC 残留、磁盘、备份） | 无需外部配合 | 0.5h |
| **P0** | 明确 HY2 证书续期方案（A2） | **你决定**（PCC 不做证书） | — |
| **P1** | 接 mihomo 客户端原生导入（B1，需 M1） | 需 mihomo--core 配合 | 1d（项目侧）+ 0.5d（PCC） |
| **P1** | 接 xray 客户端原生导入（B2，需 X1） | 需 xray--core 配合 | 1d + 0.5d |
| **P2** | 配置原文只读查看（B5） | PCC 自己做 | 0.5d |
| **P2** | Mihomo Provider/策略组面板（B6，需 M3） | 需项目暴露 JSON | 1d |
| **P3** | 出站/规则集可视化（B10） | PCC 自己做（安全闸门要扎实） | 1.5–2d |
| **P3** | 内核维度历史指标（B9） | PCC 自己做（加采样） | 0.5d |

---

## 六、边界声明（我没有做、也不打算擅自做的）

- 不改四个内核项目的脚本/配置结构（需要改的已列在第四节，等你决定）
- 不申请/生成/续期任何证书，不做反向代理配置
- 不碰 iptables / TUN / Docker 网络
- 不在任何第三方机器部署 PCC（曾经犯过一次，已纠正并清理）
- 不写用户的原始内核配置（写入前有 preflight 校验，路径不符直接拒绝）

---

## 七、卸载能力增强（2026-12-04 追加）

原来只有 `--mode uninstall [--purge]`，只删 PCC 自己。现在支持**按需连内核一起删**：

```bash
# 只卸 PCC（保留数据）
bash install.sh --mode uninstall --role server

# 卸 PCC 并删数据
bash install.sh --mode uninstall --role server --purge

# 卸 PCC 并**同时删除内核服务与目录**（会逐条列出并要求输入 DELETE-KERNELS）
bash install.sh --mode uninstall --role server --with-kernels
```

安全设计：
- 内核清单**只来自本项目 manifests**（`project.roles.<role>.service_name/install_dir/config_path`），
  不做通配匹配，避免误删你其它服务；
- 先打印将被删除的单元（含状态/大小）与目录，必须手动输入 `DELETE-KERNELS` 才执行；
- 删除前自动打包备份到 `/root/pcc-kernel-backup-<时间>.tar.gz`；
- 支持模板单元（如 `hysteria-server@.service`）及其全部实例；
- `PCC_KERNEL_RM_DRYRUN=1` 可只列出不删除（实测 CC：4 个单元 + 4 个目录 ≈ 573M）。
