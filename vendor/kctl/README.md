# vendor/kctl —— 四内核 `kctl.sh` 的发布产物

> **这是发布产物，不是源码。改这里没有意义。**
> 任何修改都要回内核仓库（`mi1314cat/{xray,mihomo,sing-box,hysteria2}-core`）的
> 仓库根 `kctl.sh`，然后重新复制到这里并更新 `sources.json` 与本文件的表。

## 1. 为什么要有这个目录

四个内核的 `kctl.sh` 是 **PCC 的 Core CLI 适配层**，它必须**留在安装根**上让别的进程按路径找到
（`kernelcli.find_kctl()`）。实测的真实状况是：

| 内核 | 内核自己的安装器会不会下发 `kctl.sh` | 结论 |
|---|---|---|
| xray | 会（`install.sh` 的 `kctl_land()`，2026-12 补的） | 只在**用该安装器装/更新过**的机器上有 |
| mihomo | 会（`install.sh` 的 `_fetch_kctl()` / `core_mgmt.sh` 的 `_m_kctl_install_from()`） | 同上 |
| sing-box | 会（`install.sh` 的 `kctl_sync()`） | 同上 |
| hysteria2 | **不会**（面板只**读** `$INSTALL_DIR/kctl.sh`，从不放下去） | 只能手工 scp |

所以"界面看起来支持、机器实际在回退路径"的根因不是内核缺文件，而是**分发链断裂**：
内核仓库里有文件、内核安装器不一定落地、PCC 又只管调用。PCC 自己有一份 `kctl.sh`
并随 `install.sh --mode server|client|update` 下发，这条链才闭合。

**分发策略**：内核安装器仍然是第一来源（它们带语法检查与原子落地）；PCC 的 vendor 副本是
**兜底 + 对齐**——机器上没有就用这份补上，机器上有但与发布版 sha256 不同就更新（保留 `.bak`）。

## 2. 四份副本的来历（原样复制，未做任何修改）

| project | 内核仓库 | commit | 日期 | 字节 | sha256 |
|---|---|---|---|---|---|
| `xray` | kernel-projects/xray--core | `5bd281c` | 2026-12-11 | 242948 | `f178569367377da7db8346ac25e98e662e04ce3412c7b6fb7c423150dac83b49` |
| `mihomo` | kernel-projects/mihomo--core | `14dc8e1` | 2026-12-11 | 184647 | `d12f25449f549eb10a4dc828e5176744cf067162560b58a797bbfa69c625115d` |
| `sing-box` | kernel-projects/sing-box-core | `2037d56` | 2026-12-11 | 198445 | `1d4670ab173604837d69ee773f75ff674167389441adcf646c1b32160f308499` |
| `hysteria2` | kernel-projects/hysteria2-core | `80c9837` | 2026-12-11 | 488066 | `17ea42771de741b1459294a1d9cd02fddc9a94047631e2a9b4d076e3ef2909b9` |

### 2.1 附件：`hysteria2/hy2-panel-b.sh`（面板本体，与 kctl.sh 同一 commit）

kctl.sh 的**写命令全部转交给上游面板**（`hy2-panel-b.sh` 的 `__HY2_JSON__` 机器入口）。
面板不由任何内核安装器下发，PCC 以前也不下发 —— 于是"kctl 在安装目录、面板不在"
的机器上，`kctl server config validate` 必然回 `MISSING_DEPENDENCY: 缺少可用的 hy2-panel-b.sh`
（RN 2026-12-08 的一键建节点失败就是这个）。所以面板与 kctl.sh 走**同一条分发链**：

| project | 附件 | 来源 commit | 字节 | sha256 |
|---|---|---|---|---|
| `hysteria2` | `hy2-panel-b.sh` | `700d8ee`（hysteria2-core） | 436170 | `2e786fb194407c2e29c76f4393aeab087a8dba129e35fc2303ca970bda58727a` |

落地判据比 kctl.sh 多一条：文件里必须有 `__HY2_JSON__`（2.1.6+ 面板的机器入口标记），
没有就**拒绝落地**（宁可没有面板，也不放个会让 kctl 静默进交互菜单的老面板）。

机器可读版本见 `sources.json`（`proxyctl kctl status` 读它显示"发布版 revision"；
附件在 `artifacts.<project>[]` 里）。
复制时四个内核仓库工作树都是干净的（`git status --porcelain` 为空），
即这份副本与上表 commit **一一对应**，不是"从脏工作树抓的"。

校验方法：

```bash
sha256sum vendor/kctl/*/kctl.sh vendor/kctl/hysteria2/hy2-panel-b.sh   # 应与上表一致
```

## 3. 更新流程（内核发新版时）

```bash
# 1) 内核仓库提交并确认干净
git -C ../kernel-projects/xray--core status --porcelain     # 必须为空

# 2) 原样复制 + 重新生成清单（脚本只复制与算 sha，不改内容）
bash scripts/sync_vendor_kctl.sh

# 3) 复核 + 提交
git status --short vendor/kctl
```

`scripts/sync_vendor_kctl.sh` 会拒绝在工作树脏的内核仓库上复制（避免把半成品发出去）。

## 4. 运行期落点

`install.sh` 按 **manifest**（`manifests/projects/<id>.json` 的 `roles.<role>.install_dir`）
解析目标目录，**不硬编码路径**，只往**真实存在且非空**的安装目录里放：

| project | server 落点 | client 落点 |
|---|---|---|
| `xray` | `/root/catmi/xray/kctl.sh` | `/opt/xray-browser-dialer/kctl.sh` |
| `mihomo` | `/root/catmi/mihomo/kctl.sh` | `/root/catmi/mihomo-client/kctl.sh` |
| `sing-box` | `/root/catmi/sing-box/kctl.sh` | `/opt/sb-client/kctl.sh` |
| `hysteria2` | `/root/catmi/hy2/kctl.sh` + `hy2-panel-b.sh` | `/root/catmi/hy2_client/kctl.sh` + `hy2-panel-b.sh` |

（上表的路径来自 2026-12-07 的 manifest；改 manifest 就跟着变，本表只是让你一眼看懂形状。）

- 目录不存在 = 该内核在这个角色下**没装** → 跳过并如实打印"跳过（未安装）"，不创建目录。
- 已存在且 sha256 相同 → 不动文件（不刷 mtime），打印"已是最新"。
- 已存在但不同 → 先 `cp` 成 `kctl.sh.bak-<epoch>` 再原子替换，打印"已更新（旧版备份 …）"。
- 任何一步失败 → **只 warn，不让 PCC 安装失败**（kctl 是可选通道）。
- 新文件 `chmod 0755` 并过 `bash -n`；语法不过的副本**拒绝落地**（不覆盖好的旧文件）。

附件的落地规则与 kctl.sh 完全相同（同一个 `kctldist.py`、同一套 `create/update/uptodate`），
只是名字不同：`hy2-panel-b.sh` / `hy2-panel-b.sh.bak-<epoch>`。

回滚：`cp -a /root/catmi/<x>/kctl.sh.bak-<epoch> /root/catmi/<x>/kctl.sh`；
面板同理 `cp -a /root/catmi/hy2/hy2-panel-b.sh.bak-<epoch> /root/catmi/hy2/hy2-panel-b.sh`。
