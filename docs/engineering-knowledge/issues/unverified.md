# 未证实问题清单（禁止据此开工）

```text
核验日期：2026-12-04
规则：本清单里的任何一条都**不能直接变成开发任务**。
      必须先补齐「复现条件」给出证据，再迁到 verified.md 或 resolved.md。
来源：历史会话结论、项目自带文档、真机观察但未复现。
```

---

## 1. 历史会话结论的重新裁定

| # | 历史说法 | 裁定 | 依据 |
|---|---|---|---|
| U-01 | 「mihomo 的 CLI 导入是**假成功**（返回 ok 但不落盘）」 | **不成立，已推翻** | 原因是测试时把项目变量 `CLI_ROOT` 与适配层变量 `CLIENT_ROOT` 搞混，文件落到了别的目录。用真实目录副本重测：两个来源 → 两个 provider 文件，互不影响。见 `resolved.md` R-02 |
| U-02 | 「mihomo `client remove` 只按 prefix 精确匹配导致**静默不删还报成功**」 | **成立，且已修复** | 旧实现走 `subs_get`（`client.sh:179-190` 只按 prefix 精确匹配）；`86e749f` 改为 `prefix/id/name` 三元解析（`kctl.sh:465-495`）。见 `resolved.md` R-03 |
| U-03 | 「沙箱变量 `CLI_ROOT` 与 `CLIENT_ROOT` 混淆导致**误写生产配置**」 | **原表述不成立（当前代码已对齐），但存在相邻真实缺陷** | 所有调用点都显式 `CLI_ROOT="$CLIENT_ROOT"`（`kctl.sh:396/457/549`），只有一个真源。真正风险是 `CLIENT_ROOT` 回落 `ROOT`（V-30）。"历史上真写坏过生产"无提交/日志证据 → 未核实 |
| U-04 | 「xray 客户端缺少按来源删除，已由 `xbd` 组名参数解决」 | **部分成立，表述错误** | 组名参数只做**登记**（`actions.sh:923/944-945/976`）；`xbd` 无任何 sub/group 删除子命令。删除在 `panel.py:468` / `subs.py drop` / `kctl.sh:295`。见 `client-capabilities.md` §2.1 |
| U-05 | 「PCC 仍是多主机纳管（enroll + SSH 执行器）」 | **代码残留，2.0 未使用** | `selfhost.py:1-12` 明确「不再创建/接受远端主机注册」；但 `api_hosts.py:45-54` 仍可建 `kind=remote`，`transport.py`/`exec/ssh.py` 仍在，`inventory.py:215` 仍有 SSH 分支。**是否有意保留未核实** → 需负责人确认（决策 P-04） |
| U-06 | 「xray 根目录判定要求 `conf/` + `bin/` 同时存在导致误判未安装」 | **不成立** | 历史谓词其实是 `[[ -d $SRV_ROOT && -f $SRV_ROOT/config.json ]]`（`git show d60f1c0^:install.sh:77`）；现为 `[[ -x xrayls ]] \|\| [[ -d conf && 非空 ]]`（`install.sh:189-193`）；`kctl.sh:81-88 _is_root` 从首个提交起就不要求 `bin/` |
| U-07 | 「部分安装没有 `conf/lib/nodes.py` 导致 `server nodes` 报错」 | **半真实** | 文件确实通常不存在（V-43），`conf/node.sh:83` 硬依赖它会失败；但 `kctl server nodes` 自首版就有 fallback（`kctl.sh:363-394`），**不会报错** |
| U-08 | 「xray `node.sh delete` 用系统 `xray` 判断，生产机只有 `xrayls` → 删除必失败」 | **旧结论已过时** | 现为 `command -v xray \|\| echo /usr/local/bin/xray`（`conf/node.sh:577`）；注释记录的真正历史 bug 是 `-c config.json` 与单元 `-confdir` 口径不一致 |
| U-09 | 「hysteria2 客户端在 CC 上未安装」 | **部署事实，需上机核实** | 仓库自带完整客户端能力。命令：`systemctl status hysteria-client.service`；`ls -l /usr/local/bin/hysteria`；`ls /root/catmi/hy2_client/{current.yaml,nodes/}` |
| U-10 | 「HY2 有两个面板版本漂移（v2.1.6 vs v1.1.0）」 | **成立** | 见 `verified.md` V-64（已确认为 P2 问题） |

## 2. 需要真机/多机才能验证的能力

| # | 说法 | 为何未证实 | 复现条件 |
|---|---|---|---|
| U-20 | sing-box AnyTLS / Hysteria2 / TUIC 真机连通（README 称 8/8、3/3 实测） | 只做了离线 `check -c`，**未建立真实连接** | 两台机器 + 防火墙放行 + 真实证书，用客户端拨测 |
| U-21 | mihomo Snell/Mieru/Sudoku 三协议真机贯通（含 UDP/IPv6） | 证据只在仓库外文档 | 一服务端 + 一客户端，按 `tests/test_protocols.py` 逐项跑 |
| U-22 | mihomo E2E「30 节点中 22 个连通」 | 该结论属旧 HEAD `b51e12c`，未附原始日志 | 在当前 HEAD 重跑该报告第四步 |
| U-23 | mihomo CDN 4 节点连不上的根因是 CF Origin Rule / WAF | 文档自身后来否定（ECH 修好即通） | 出现时先排除 DNS/ECH |
| U-24 | xray CDN 实链（CF → nginx → xray 双层 TLS） | 需真实域名 + 橙云 + nginx 站点 | 按 `cdn.sh:100-140` 插 location 后实测 |
| U-25 | sing-box CDN 系列（需真证书 + nginx） | 同上 | 同上 |
| U-26 | naive 客户端在「带 cronet 的自编译内核」上可用 | 本机官方版 `FATAL cronet: library not found` | 自编译 `with_naive_outbound + cronet` |
| U-27 | 内核 ECH（hy2/tuic/anytls）在 1.14.2 的具体行为 | 需真实 ECH PEM 与真实 TLS 连接 | `sing-box generate ech-keypair` → 内联 → 实连 |
| U-28 | tcp-brutal 模块可用性 | 需 out-of-tree 内核模块 | `modprobe tcp_brutal` + 开 `multiplex.brutal` |
| U-29 | hysteria2 端口跳跃的 nft/iptables 规则由内核自动下发 | 代码只**检测**冲突，实际下发未验证 | `iptables -t nat -S PREROUTING`；`nft list ruleset` |
| U-30 | hysteria2 ECH 的 configList 提取在 2.12.3 可行 | 有失败容错，未实测 | `hysteria version`；`ls /etc/hysteria/ech*.pem` |

## 3. 机制类待证实

| # | 说法 | 为何未证实 | 复现条件 |
|---|---|---|---|
| U-40 | mihomo 客户端支持「URI 列表型 provider」（把 `*_share-NN.txt` 直接喂内核） | 只有 `client.sh:775-800` 注释称"实测"，无测试覆盖 | 放一个只含 `anytls://` 的 `.txt` 进 `conf/providers/`，看 `_provider_load_count` |
| U-41 | ShadowTLS 内核侧确有入站实现 | 代码自相矛盾（V-37） | 用目标内核 `mihomo -t` 试一份含 `shadow-tls:` 子块的 listener |
| U-42 | Share-Service 的 max_uses/TTL「先扣后发 + 双层互斥」原子语义 | 服务实现在另一个仓库，PCC 只是 HTTP 客户端 | 部署后并发拉同一 token 看计数 |
| U-43 | kctl.sh 与 PCC 的实际集成状态（是否被真实采用） | 仓库内无调用方运行日志 | 需 PCC 运行日志或负责人确认 |
| U-44 | 面板与 kctl 并发写 `subscriptions.json` 的实际后果 | 需并发复现；kctl 无锁 | 双进程同时 `subs_put` / `cmd_client_remove`，看丢记录概率 |
| U-45 | sing-box `to_sb.py` 对各家 mihomo YAML 的 `httpupgrade` 写法覆盖度 | 只静态读了 `transport_from_clash:254-298` | 收集 3 家真实订阅逐个跑 |
| U-46 | xray vmess 分享链接对 `security=reality` 仍写 `tls:"tls"` 的潜在 bug | 当前预置里 VMess 无 reality 档，路径不可达 | 手工构造 vmess+reality 分享链接再导入 |
| U-47 | `xargo.sh` 的来源与用途 | 无任何引用，无提交说明 | 问负责人或查更早历史 |
| U-48 | xray 菜单 4)/11) 分享服务「合并」的历史变更是否真的发生过 | 注释与提交历史无独立 commit | 需负责人回忆或早期备份对比 |

## 4. 与 PCC 相关、但本次不允许验证的

| # | 待确认 | 说明 |
|---|---|---|
| U-50 | PCC 侧约 1000 行内核专用代码是否真的可以收敛到 CLI | 前提是 V-00（分发）先解决；属 P1 计划（决策 P-03） |
| U-51 | PCC 是否应正式移除 SSH 远端纳管代码 | 与 D-002 一致性；需负责人决定（决策 P-04） |
| U-52 | 「两服务器同时导入会互相删节点」在真实环境的影响面 | 已由代码证明（V-02），但未在真机复现删除事故 |
