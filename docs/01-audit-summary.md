# P0 审计结论：五个原项目

本文件是控制中心的设计依据。逐仓库全文（含 `file:line` 证据）在
[docs/audit/](audit/) 下：

- [xray--core.md](audit/xray--core.md)
- [mihomo--core.md](audit/mihomo--core.md)
- [sing-box-core.md](audit/sing-box-core.md)
- [hysteria2-core.md](audit/hysteria2-core.md)
- [share-service.md](audit/share-service.md)

审计期间**没有修改任何原仓库**（`git status` 干净）。

---

## 0. 审计方法

1. 在干净目录重新 clone 五个仓库（GitHub `mi1314cat/*`，`main` 分支）。
2. 逐文件阅读 `install.sh`、各模块脚本、服务单元、Python 辅助脚本。
3. 用 `grep` 统计交互点（`read -p`）、参数入口（`getopts` / `$1` / env 开关）、
   `BASH_SOURCE` 守卫、`set -u` 泄漏。
4. 只做只读探测（在 `/tmp` 沙箱 root 下 dry-run），不触碰生产。
5. 同时在真实主机上核对**部署态**：`/root/catmi/*`、`/etc/hysteria`、
   `/var/lib/proxy-share-service`、systemd 单元。

**重要发现：仓库 ≠ 部署态。** 生产机上实际生效的入口是 `/root/catmi/...` 下的副本，
且 Xray 的实际服务单元是 `xrayls.service`（`xray.service` 处于 failed 状态）。
因此 Adapter 全部按**探测到的真实路径**工作，而不是按仓库默认假设。

---

## 1. 部署态实测（两台测试机）

### 服务端机（Debian 13 / x86_64）

| 项目 | 安装目录 | 服务单元 | 版本 | 节点 |
|---|---|---|---|---|
| Xray | `/root/catmi/xray`（`conf/*.json` 片段） | `xrayls.service` | 26.3.27（面板 3.0.0） | 11 |
| Mihomo | `/root/catmi/mihomo`（`conf/config.yaml` + `conf/config.d/`） | `mihomo.service` | 1.19.32 | 25 |
| Sing-box | `/root/catmi/sing-box`（`config/*.json`，`-C` 目录） | `sing-box.service` | 1.14.2 | 18 |
| Hysteria2 | `/root/catmi/hy2` + `/etc/hysteria/*.yaml` | `hysteria-server@<name>.service` | v2.12.3 | 3 |
| Share-Service | `/opt/proxy-share-service` | `proxy-share-service.service` | API v1 | 34 条分享 |

### 客户端机（Armbian / aarch64）

| 项目 | 安装目录 | 服务单元 | 版本 |
|---|---|---|---|
| Xray | `/opt/xray-browser-dialer` | `xray-client.service` + `browser-dialer-panel.service` | 26.3.27 |
| Mihomo | `/root/catmi/mihomo-client` | `mihomo-client.service` | 1.19.32 |
| Sing-box | `/opt/sb-client` | `sb-client.service` | 1.14.2 |
| Hysteria2 | `/root/catmi/hy2_client` | `hysteria-client.service` | v2.12.3 |

这印证了第二部分的强制要求：**服务端与客户端必须分别检测**，
同一项目在两台机器上的角色完全不同。

---

## 2. 决定性结论：没有项目提供全局非交互模式

五个仓库里 `ASSUME_YES` / `NONINTERACTIVE` / `getopts` 的命中数为 **0**。
可自动化的表面全部来自：

- **argv 子命令**（`install.sh server|client`、`sing-box.sh check`、`xbd …`）
- **环境变量契约**（`SB_BATCH_*`、`X_BATCH*`、`MIHOMO_SKIP_IF_PRESENT`）
- **文件系统**（配置目录、`VERSION`、`install_info.env`）
- **systemd**（启停、状态）

因此 Adapter 的能力只有三档，且必须如实上报：

| 档位 | 含义 | 在本项目中的标记 |
|---|---|---|
| 结构化入口 | argv / env / 文件，可稳定无人值守 | `verified` |
| 仅交互菜单 | 只能驱动菜单（需要 pty） | `experimental` |
| 不存在 | 原项目没有该能力 | `absent` |

---

## 3. 逐项目要点

### 3.1 Xray（`xray--core`，面板 3.0.0 / 客户端 2.8.17）

- 服务端安装：`bash bin/xray_install.sh`（**无参数即完整 6 步无人值守安装**，
  `xray_install.sh:148-153`）。`install.sh server` 反而会 `exec` 进交互面板（`install.sh:513`）。
- 配置模型：`conf/` 下的 **JSON 片段目录**，由 `-confdir` 合并。
- 校验：`$SRV_ROOT/xrayls run -test -confdir $SRV_ROOT/conf` → `Configuration OK.`
- 建节点：`X_BATCH=1 bash conf/<proto>.sh add`，仅 Reality/Trojan/SS2022/Hysteria2
  四类脚本可用；脚本内仍有裸 `read`，**必须** `</dev/null`。
- 删除节点：`bash conf/node.sh delete`（需要一次 `yes` 管道）。
- 全协议：`X_BATCH=1 bash conf/batch.sh --auto`。
- 客户端：`xbd` 有 **27 个 argv 子命令**（`actions.sh:2998-3044`），是四个项目里最适合
  自动化的客户端；没有单一 batch 动词，需组合 `node sub` → `multi on` → `apply`。
- 版本：`VERSION`、`install.sh panel-status`、`xrayls version`（均无副作用）。
  ⚠ `install.sh --status` **会联网检查更新**，不要在只读路径使用。
- 危险点：`XRAY_BASE` 设错会写生产 conf（仓库自己记录过事故）；
  建节点脚本会 `source <(curl …)` 并改写共享的 `/root/catmi/catmi.env`；
  `uninstall_xray.sh` 不加 `--keep-data` 会 `rm -rf` 整棵树（但**从不删证书**）。

### 3.2 Mihomo（`mihomo--core`）

- 安装：`SRV_ROOT=… bash install.sh server|client`（argv 子命令，成熟）。
- 内核：`INSTALL_DIR=… SERVICE_NAME=… bash src/core_install.sh`，
  已存在则跳过（`core_install.sh:472-482`）；`MIHOMO_SKIP_IF_PRESENT=0` 强制更新。
- 全协议：`bash src/conf/all.sh --quick [--only ids] [--force]`（flag + env，非交互）。
- 校验：`mihomo -t -d <conf>`（另有项目自己的 `merge.py` / `validate.py`）。
- 建/删节点：**仅交互**（端口/预设/证书/域名提示；删除需要输入数字 + `yes`）。
- 启停：脚本无动词，用 `systemctl mihomo|mihomo-client`。
- 版本：`src/VERSION`（内容哈希）或 `mihomo -v`。
- 缺陷：`server.sh` **没有** `BASH_SOURCE` 守卫（`client.sh` 有），source 会直接跑菜单
  并 `exit`；`_ca_regen_sub` 路径错误导致订阅重建静默失败；`share.sh` 在解析 `auto`
  之前先跑菜单。证书是按节点复制的副本，wipe 一个节点可能孤立多节点共用的证书。

### 3.3 Sing-box（`sing-box-core`，审计提交 `45c7c57`）

- 安装：只有 `bash install.sh server|client`（README 宣传的 `install.sh update` **不存在**）。
- ⚠ **已知阻断缺陷**：`install.sh:317` 展开未定义的 `$ARROW`，在 `set -u`（`install.sh:9`）
  下会中止 —— 但单元文件已经写好，结果是**半安装**。`:361` 还调用了未定义的 `close_port`。
  → 本项目提供 `core.repair_install` 补完它跳过的步骤（`daemon-reload` → `sing-box.sh init`
  → `enable` → `restart` → `check`），**不修改原仓库**。
- 节点：`SB_BATCH=1 SB_NO_RELOAD=1 SB_SERVER_ADDR=… SB_LISTEN_ADDR=… SB_BATCH_PORT_START/END
  SB_BATCH_TRANSPORT=… SB_BATCH_CERT=… bash src/conf/<proto>.sh add`（`lib.sh:426`）。
  没有 `SB_BATCH` 时 `ask_server_addr` 走 EOF 分支，生成的产物服务器地址为空。
- 全协议：`conf/batch.sh` **没有**生成器动词，README 的「非交互」说法不成立；
  实际可用的是 `printf '2\n' | SB_NONINTERACTIVE=1 bash conf/batch.sh`。
  ⚠ `batch.sh` **永远 exit 0**（`batch.sh:816` 吞掉失败），成功必须看 `sing-box.sh check`。
- 校验：`bash sing-box.sh check`（`lib.sh:2311`，同时校验 `out/sb_client-*.json`）。
- 分享：`share.sh create|list|revoke-tag|…` 全部非交互；⚠ 同 `meta.tag` 的旧 token 会被撤销。
- 已实测：SB_BATCH 契约在沙箱里真的生成了 `config/anytls-01.json`，内核 `check` 退出码 0。
  ⚠ 副作用：原脚本会**自己放开 ufw 端口**。

### 3.4 Hysteria2（`hysteria2-core`）

- **规范管理器是 `hy2-panel-b.sh` v2.1.6**（3541 行，多节点 + 客户端 + 校验器 + ECH/obfs/跳跃），
  **不是** `hy2-panel.sh` v1.1.0（689 行）。但 README 与 `catmihy2` 快捷方式仍指向旧面板
  → 现场可能是旧布局，Adapter 必须两者都容忍。
- **完全没有非交互入口**：`main "$@"` 忽略 argv，119 处提示，EOF 直接 `exit 130`，
  `flock /tmp/hy2-panel.lock` 单实例，无 `BASH_SOURCE` 守卫（不可 source）。
- 布局：`/root/catmi/hy2`（面板状态、`nodes/<n>/{client.yaml,share.txt}`）、
  `/etc/hysteria`（`config.yaml` 默认节点 + `<name>.yaml` + 每节点证书）、
  `/root/catmi/hy2_client`（客户端）。
- 服务：`hysteria-server@<name>.service`（模板由上游 `get.hy2.sh` 提供，不在本仓库）。
- 删除节点必须输入字面量 `DEL`。
- 校验是自研 YAML 检查（`validate_node_cfg`），内核本身没有 check 动词。
  → 本项目的 `config.validate` 对 Hysteria2 **明确标注为结构性检查**，不谎称等价。
- 卸载会 `rm -rf /etc/hysteria`，**包括复制进来的真实证书**。

### 3.5 Share-Service（API v1）

- 单文件标准库 Python，监听 `::` / 9443（带端口回避），实际端口在
  `/run/proxy-share-service/port`。
- **存储是 JSON 文件，不是 SQLite**：`/var/lib/proxy-share-service/shares/<provider>/<token>.json`，
  记录 14 个字段（`token/provider/type/content/encoding/type/filename/meta/created_at/
  expires_at/max_uses/used_count/enabled/last_used_at`）。
- 管理 API：仅回环 + `Authorization: Bearer <admin.token>`。
  - `GET /api/v1/health`
  - `POST /api/v1/shares`
  - `GET /api/v1/shares?provider=<p>`（**provider 必填**，这是内核隔离的基础）
  - `GET|PUT|DELETE /api/v1/shares/<token>?provider=<p>`
  - `GET /share/<token>`（公开取内容）
- `ttl` 单位是**秒**（0 = 永久），`max_uses` 0 = 不限；过期/用尽会被定时清理。
- **没有原子「重新生成」**：本项目用文档化的三步配方（读内容 → 新建 → 删旧）实现，
  并在 UI 上说明旧链接会失效。
- 绝不可破坏：`shares/**`、`.share.lock`、`admin.token`、`env` 里的 `SHARE_PORT`、
  provider 目录名、以及已经发出的所有 `/share/<32hex>` URL。

---

## 4. 对设计的直接约束

1. 观察（读文件 / 读 systemd / 读版本）必须**完全非交互**，不依赖菜单。
2. 变更操作只有在**结构化入口存在**时才算 `verified`；否则走 pty 并标 `experimental`。
3. 每个动作执行前必须能把命令**打印出来**（dry-run），便于核对。
4. 必须在真实主机上探测路径与服务名，不能硬编码仓库默认值。
5. 必须容忍同一个项目在仓库与部署态之间的漂移（Xray 的 `xrayls`、
   Hysteria2 的两个面板版本、Sing-box 的半安装）。
6. 原项目的缺陷只记录 + 在 Adapter 层兼容，**不修改原仓库**。
