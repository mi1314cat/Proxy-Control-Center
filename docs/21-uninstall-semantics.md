# 卸载语义统一（四内核 = 彻底删除 + 自动备份）

> 决策来源：2026-12-07 用户原话
> "删除这个选项，**不要去保留什么客户端的文件**。我看见了一段文字说保留客户端
> 文件——我的服务都没了，客户端也连不上，保留它干什么？我觉得很鸡肋。"
>
> 结论：**卸载不再提供"保留客户端文件 / 保留节点文件"选项**。四个内核统一为
> "彻底删除（内核 + 服务单元 + 配置 + 内核自己的证书 + 生成的客户端产物）"，
> 默认先在 `/root/pcc-uninstall-backup-<ts>/` 自动打一个备份包。

## 1. 四核卸载语义对照表（改前 → 改后）

| 内核/角色 | 内核自己的入口（PCC 调用） | 上游原本"保留"什么 | 改后 PCC 怎么处理 | 判断 |
|---|---|---|---|---|
| Xray 服务端 | `uninstall_xray.sh --yes`（**不再传** `--keep-data`） | `--keep-data`：删内核/面板，留 `conf/`（节点片段）与 `out/`（客户端产物），**不备份** | 全量删安装目录；脚本自己先打包 `conf/out/...` 到安装目录旁；PCC 再把该备份收进 `/root/pcc-uninstall-backup-<ts>/kernel-backup/` | `--keep-data` 鸡肋：服务没了，`conf/out` 只会让"半删"看起来像"还在"。保留模式不是唯一安全路径，全量模式有备份 |
| Xray 客户端 | `uninstall-xray-client.sh --yes`（**不再传** `--keep-nodes`） | `--keep-nodes`：节点另存 `/root/xbd-nodes-backup-*.tar.gz` 后删目录 | 全量删 `/opt/xray-browser-dialer`（含 nodes）；配置/节点进 PCC 备份包 | 鸡肋：多一个散落在 `/root` 的 tar，恢复入口还不统一 |
| Mihomo 服务端 | `src/server.sh uninstall` → 菜单 **3) 彻底删除** + `DELETE`（PCC 代填） | 菜单 1/2 档：保留配置/证书/out/分享记录；**完全不备份** | 走 3 档全删；PCC 代填脚本自己的 `DELETE` 确认；先打 PCC 备份包 | 1/2 档鸡肋；3 档必要。上游不备份 → PCC 备份是唯一退路 |
| Mihomo 客户端 | `src/client.sh uninstall` → **2) 彻底删除** + `DELETE` | 1 档保留配置与节点；不备份 | 走 2 档全删；PCC 先备份 | 同上 |
| Sing-box 服务端 | `conf/uninstall.sh --force` + 代填 `yes/y/y/y` | `--force` 名义跳过确认、`--wipe` 名义删数据；**两者实际都没生效**（`FORCE` 只赋值不读、`--wipe` 未实现）；不备份 | 加 `--force` 才会进 `do_uninstall`；四问由 PCC 按脚本文档代填；先打 PCC 备份包 | 无"保留模式"可用；`--force/--wipe` 是文档谎言，必须靠 stdin。PCC 备份必要 |
| Sing-box 客户端 | `client.sh uninstall` + 代填 `yes/y` | 第二问 `[y/N]` 答 n 会保留 `/opt/sb-client` | 固定答 y；PCC 再按清单验证 | 保留选项鸡肋（半卸状态） |
| Hysteria2 服务端 | `hy2-panel-b.sh` 真实菜单 **4) 系统与内核 → 4) 卸载全部** + `y` | 只删 `/etc/hysteria` + `nodes/out`；**保留**内核二进制 `/usr/local/bin/hysteria`、`hysteria-server(.service)` / `@` / `hysteria-client` 单元文件、面板脚本、`/root/catmi/hy2_client`；备份只打 `/tmp` | 内核脚本跑完后，PCC **逐条**追加清理：安装目录 `/root/catmi/hy2`、`/usr/local/bin/hysteria`、`/root/catmi/hy2_client`、四个单元文件 + 实例 wants 链接；`/tmp` 备份收进 `/root` 备份包 | 保留面板/二进制/单元是"卸载不彻底"（failed/disabled 单元会一直挂着）；客户端目录正是用户说的"服务都没了还留客户端"；全部鸡肋，PCC 清掉 |
| Hysteria2 客户端 | 不登记（D-006） | 上游没有只卸客户端的入口 | 停用走 `service.stop.client`；整机卸载走服务端入口（会连客户端目录一起清） | 保持 absent；但服务端卸载现在会把 `hy2_client` 一起删 |

**真·必要保留（四核共有，且只列在 impact.keeps 里）**

- 公共分享服务 `proxy-share-service`（M/SB/X 共用，删了会断其它内核的链接）。
- 只被引用、不属于本内核的外部证书（`/etc/letsencrypt`、Cloudflare Origin CA、
  `/root/catmi/certs`）—— 原文件不动，但**全部进备份包**。
- nginx 站点文件本身（只摘本内核带标记的 location 段，段外不动）。
- 其它内核 / 用户自己的文件 / 防火墙默认策略与路由表。
- 本次自动备份目录。

**全部鸡肋、已删除的"保留"**

- `conf/`、`out/`、`nodes/`、`*.yaml` 客户端产物、分享记录。
- `/root/xbd-nodes-backup-*`（散落的节点 tar）。
- `hy2_client/`（客户端连不上服务端后毫无用处）。
- 卸载后仍留在 systemd 的 disabled/failed 单元文件。
- 内核脚本留下的 `*.uninstall-bak` 单元副本（备份包里已有原文）。

## 2. 统一文案

清单 `impact.note`、动作 `description`、任务结果 `note` 三处共用同一句：

> 卸载会删除内核程序、服务单元、配置、证书和生成的客户端配置；会先自动打包备份到 `/root/pcc-uninstall-backup-<ts>/`。

## 3. 实现落点

- `server/pcc/uninstall.py`：唯一编排实现。
  1. 备份：`/root/pcc-uninstall-backup-<ts>/`（`<pid>-<role>.tar.gz` +
     `units/` 单元原文 + `MANIFEST.json` + `RESTORE.md` 恢复命令）；只收
     配置/证书/节点/客户端产物，不收内核二进制与历史 backup 目录。
  2. 调内核自己的卸载入口（见上表），菜单类按脚本文档喂 stdin。
  3. 追加清理：**逐条列出的路径**才删；结果 `pcc_cleanup[]` 写明
     "内核留了什么、PCC 又清了什么"。
  4. 验证：单元文件、登记路径、`systemctl list-units --failed`；失败则
     `reset-failed`，并把 `failed_units_ours` 写进结果。
  - 脚本退出码非 0（用户取消 / 前置校验失败）→ **不做任何追加清理**。
  - 脚本不存在（半删状态）→ 按同一份显式清单收干净。
- `server/pcc/builtins.py`：注册 `core.uninstall`（惰性导入）。
- `server/pcc/backup.py`：`requires_backup` 闸门。半删到"没有配置可备份"时，
  只对 builtin 卸载放行一条"空快照"；真正的备份失败仍拒绝执行。
- `server/pcc/actions.py`：`impact.note` 透出给 UI；`to_public()` 增加
  `exec_kind`（按钮文案据此在"确认卸载"与"去原生终端"之间切换）。
- `manifests/projects/*.json` + `scripts/build_manifests.py`：四核卸载统一为
  `builtin core.uninstall`，删除 `keep_data` 参数与 `--keep-data/--keep-nodes`。
- `web/src/components/ActionRunner.tsx`：影响预览顶部显示统一文案；
  "会保留"改为"不会动（不属于它 / 共用）"。
- `web/src/pages/KernelWorkspace.tsx`：卸载确认按钮对 builtin 显示
  "确认卸载（先自动备份）"，不再承诺"去原生终端"。

## 4. 回滚

- 代码：`git revert <本提交>`。
- 行为：回滚后卸载重新回到"PTY 里人肉点菜单"，且 xray 会再次固定传
  `--keep-data`、客户端固定 `--keep-nodes`（即用户明确否定的语义）。
- 数据：卸载前备份在 `/root/pcc-uninstall-backup-<ts>/`，恢复命令写在该目录
  `RESTORE.md`；内核自己的备份（xray 安装目录旁、hy2 `/tmp`）也会被收进
  备份包的 `kernel-backup/`，回滚代码不会删这些目录。
