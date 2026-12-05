# 已确认问题清单（有代码证据）

```text
核验日期：2026-12-04
收录标准：能给出 文件:行 与可复现路径。无法证实的进 unverified.md。
命名：V-xx 全库唯一编号，后续不得重复使用或重排。
等级：P0 会损坏生产/数据 · P1 功能静默失效 · P2 文档与实现不符 · P3 代码卫生
```

---

## 0. 跨内核 / PCC 层

| # | 等级 | 问题 | 证据 | 影响 |
|---|---|---|---|---|
| V-00 | **P0** | `kctl.sh` **没有随安装下发**：只有 sing-box 因 `git clone` 整仓落地，mihomo/xray/hy2 的安装器按清单取文件，都不含 kctl | `install.sh:138/207`（sb clone）vs `src/manifest.txt`（44 条无 kctl）vs `xray install.sh:133-160`；真机实测 RN/CC 只有一个 kctl | PCC 的 CLI 通道在生产上几乎全不可用；「切到 CLI」是分发问题不是代码问题 |
| V-01 | P1 | PCC manifest 的 `protocols` 是手写常量，会与内核实现漂移 | `scripts/build_manifests.py:151-153/519/704/837` | 能力展示不可作证据；xray 漏列 XHTTP/上下线分离/Argo/tunnel |
| V-02 | P1 | sing-box 原生 JSON 导入**不加前缀**；台账前缀靠"从 tag 首段猜"，多服务器得到同一前缀 | `client.sh:1157-1210`（转换分支才有 prefix）+ `:1316-1336`（猜前缀）+ `kctl.sh:378-390`（`node-<prefix>-*` glob 删除） | 两台服务器同名覆盖；按来源删除会**连带删另一台节点** |
| V-03 | P2 | 历史文档互相矛盾的行数：mihomo 646/690 vs 实测 675；xray 453 vs 实测 465 | `docs/KERNEL_PROJECTS_CHANGESET.md:16-19`、`docs/PROJECT_STATUS.md:27-28` | 交接失真 |

## 0.1 批次 1 子代理新发现（2026-12-04）

| V-70 | P1 | `tools/preset_batch.sh:389` 只在 tls/nginx/reality 分支初始化 `CERT_FILE/KEY_FILE`，`:457` 无条件引用 → `security=none` 的预置（如 `vless:3`）在 `set -u` 下报 `CERT_FILE: unbound variable`，节点建不出来 | xray 子代理 C 实测 | xray 非 TLS 预置批量建节点失败 |
| V-71 | P2 | mihomo `kctl client list` 读 `added_at`，而写入侧 `client.sh:1087` 写的是 `imported_at` → 时间字段恒为空 | 子代理 B 发现 | 列表信息缺失（不影响功能） |
| V-72 | P3 | mihomo `capabilities.server_root` 实际输出 `$ROOT/conf` 而非 `$ROOT` | 子代理 B 发现 | 调用方按声明拼路径会错一层 |
| V-73 | P1 | xray `kctl` 的 `server nodes` fallback 不跳过 `*-front` 前置入站（`nodes.py:264-296` 会跳过），字段也比 `nodes.py` 薄 → 生产上 node_count 偏大 | 子代理 C 发现 | 计数不准（fallback 是生产常态） |
| V-74 | P1 | sing-box AnyTLS+Reality **必须**带 `utls`：实测仅补 `tls.reality` 会 `FATAL "uTLS is required by reality client"`，补 `utls{chrome}` 才 PASS | 子代理 A 实测 | 修复 V-11 时若漏 utls 仍然不可用 |

## 0.2 批次 3 新发现（2026-12-05）

| V-77 | **P0** | sing-box `install.sh` 脚本热更新回滚不含 `VERSION`：`backup_scripts`/`restore_scripts` 只处理 `conf/`+`sing-box.sh`，而 `rsync_files:168` 已写入新 VERSION → 语法自检失败回滚后 = 旧脚本 + 新版本号 → **永久"已是最新"、永不重试** | T-G 分析（`/tmp/kb-g1/IMPACT.md`） | V-10 修好后首次真更新就会踩到 |
| V-78 | **P0** | sing-box `rsync_files` 每个 `cp` 都 `2>/dev/null` 且不查退出码，VERSION **最后写** → conf 复制失败但 VERSION 成功 = 记住新哈希、脚本仍旧 = 永久"最新" | 同上 | 半更新不可见 |
| V-79 | **P1** | `VERSION` 覆盖 37 个文件含 `src/client/*`，但 `rsync_files` 只发 `conf/`+`sing-box.sh`+`VERSION`；`src/client/*` 只在 `do_client()` 落地 → V-02 的客户端修复**热更新送不到**，版本号却说最新 | 同上 | 客户端侧永远旧版 |
## 1. sing-box（`b20c374`）

| # | 等级 | 问题 | 证据 | 影响 |
|---|---|---|---|---|
| V-10 | **P0** | `VERSION` 与 `src/` 内容不符（`63f7afcfa0e3` vs 实测 `7cb1ed5ef45a`）→ 已装机器永远判「已是最新」 | `VERSION`、`tools/gen_version.sh:5-9`、`install.sh:188-196` | **热更新链断死**，新功能永远拉不到，界面还显示"已是最新" |
| V-11 | P1 | AnyTLS+Reality 分享链接被导成纯 TLS：`pbk/sid` 不被解析 | `anytls.sh:288` vs `to_sb.py:717-720` | 节点必连不上，报告仍显示"成功=1" |
| V-12 | P1 | HTTPUpgrade：服务端能建能发链接，客户端转换器明确拒绝 | `lib.sh:941/958/1008` vs `to_sb.py:189/260/750` | 自家节点链接导入得 0 节点 |
| V-13 | P1 | `naive+https://` 与 `shadowtls://` 不在 `URI_RE` | `to_sb.py:764` | 这两类节点的单节点链接**完全不可导入**（整份判"未知"） |
| V-14 | P1 | `pinSHA256` / 自签钩子全链路缺失；`vless.sh:242` 链接连 `insecure` 都不写，而同函数 JSON（`:237`）写 `insecure:true` | `to_sb.py` grep 0 命中；`vless.sh:237` vs `:242` | 自签节点经链接导入后严格校验 TLS，必失败 |
| V-15 | P1 | `kctl client apply` 调用不存在的 `client.sh` 子命令 | `kctl.sh:490` vs `client.sh:2409-2423` | 恒 INTERNAL 失败 |
| V-16 | P1 | `kctl client remove` 删节点后**不重建**聚合配置 | `kctl.sh:362-393` vs `client.sh:1586-1599` | `90-outbounds.json` 留下幽灵节点 |
| V-17 | P2 | `kctl` capabilities 声明 `client.import.modes=["url","file"]`，但 `--file` 被硬拒 | `kctl.sh:177-179` vs `:237-244` | 调用方按声明调用会失败 |
| V-18 | P2 | `kctl --url` 只给键不给值 → `shift 2` 失败 → **死循环** | `kctl.sh:287-290` | 调用方卡死 |
| V-19 | P1 | `kctl` 服务端节点计数把固定分片当节点 | `kctl.sh:203` `ls config/*.json` | 计数虚高（00-log/01-dns 等被算成节点） |
| V-20 | P1 | `src/sing-box.sh:317` 把 `artifacts` 当子命令透传；未知子命令 **exit 0** | `sing-box.sh:317/319-320` | `artifacts json` 掉进交互菜单；拼错命令被误判成功 |
| V-21 | P1 | `batch.sh` 永远 exit 0 | `batch.sh`（旧审计定位 `:816`，现结构已变但语义未变） | 把退出码当成功判据会误报 |
| V-22 | P1 | `install.sh:317` 使用未定义的 `$ARROW`（`set -u` 下中止）、`:361` 调用未定义的 `close_port` | 本仓全文 grep：`ARROW` 仅 317 一处、`close_port` 仅 361 一处，均无定义 | 全新机器装服务端会**半安装**（单元已写、服务未启用） |
| V-23 | P2 | README 说 35 个预置，实际 37；README 说 `install.sh update`，无此分支；`uninstall.sh` 宣称 `--wipe` 只实现 `--force` | `README.md:7/114`、`install.sh:486-492`、`uninstall.sh:5` vs `:264` | 按文档操作会失败/静默不做 |
| V-24 | P2 | 单元仍带 `ExecReload=/bin/kill -HUP`，而 sing-box 不支持 SIGHUP | `core.sh:125`、`client.sh:440` vs `lib.sh:2988-3005` | 任何人（含 PCC）`systemctl reload` 得 exit 0 但配置不生效 |
| V-25 | P3 | 分享能力依赖仓库外 `proxy-share-service`，且 `ensure` 下载远程安装脚本以 root 执行、无校验和 | `share_client.py:177-190` | 供应链面 + 不可在本仓验证 |
| V-26 | P3 | ShadowTLS 内层 SS 固定 `listen_port+1`，无占用检查 | `shadowtls.sh:36` | 端口冲突只在运行期暴露 |

## 2. mihomo（`86e749f`）

| # | 等级 | 问题 | 证据 | 影响 |
|---|---|---|---|---|
| V-30 | **P0** | `CLIENT_ROOT` 在客户端不存在时**回落 `ROOT`** | `kctl.sh:102-105` | 在服务端目录/检出里执行 `client import` → 把 provider 写进服务端 `conf/` 并**全量重写服务端 `config.yaml`** |
| V-31 | P1 | `kctl.sh` 不在安装清单 → 有它的地方通常是 git 检出，正好命中 V-30 的回落条件 | `src/manifest.txt`（44 条） | 风险路径即默认路径 |
| V-32 | P1 | `_ca_regen_sub` 路径判据失效（判 `$M_LIB/build_sub.py` 与 `$M_LIB/share/build_sub.py`，实际在 `src/share/build_sub.py`） | `server.sh:1433` | 「订阅已重新生成」永远不会真执行（静默 no-op） |
| V-33 | P1 | `server.sh` 无 `BASH_SOURCE` 守卫，source 会直接进菜单并可能 `exit` | `server.sh:1622` 顶层 `case` + 末尾 `*) main_menu "$@"` | 不可 source（`client.sh:2164` 有守卫） |
| V-34 | P2 | `SHARE_SERVICE` 默认值两处不一致（`mihomo-share` vs `proxy-share-service`），卸载已用硬编码绕开 | `env.sh:47` vs `share.sh:21`；绕开见 `server.sh:769-773` | 按变量删单元会误删公共基础服务 |
| V-35 | P2 | `kctl emit()` 的两个分支完全相同 → `--json` 是空操作；`client import` 缺 `CLI_CONF` 存在性校验（与 capabilities 不一致） | `kctl.sh:69-76`、`:179`、`:355` | 契约与实现不符 |
| V-36 | P2 | 文档漂移：`README.md:13` "九种协议" 漏 VMess/SS；`docs/PROTOCOL_MATRIX.md` 仍是旧档位表；`server.sh:189` 写 26 档而 `all.sh:614` 是 28 | 见左 | 能力被低估/误述 |
| V-37 | P1 | ShadowTLS 自相矛盾：`server.sh:191` 说内核不支持入站，`validate.py:875-893` 却按 listener 键集校验 `shadow-tls` 子块 | 见左 | 至少一处过时，无法判断真实能力 |
| V-38 | P1 | 客户端**无节点级去重**；跨 provider 同名节点会同时进 AUTO 组 | `client.sh:764-899` 仅字段过滤 | 重复节点、选路混乱 |
| V-39 | P3 | 裸单节点 URI 不能直接导入（只认 http(s) 或整份文件） | `node_add:914` | 用户粘贴 `vless://` 会失败 |

## 3. xray（`38ac5fe`）

| # | 等级 | 问题 | 证据 | 影响 |
|---|---|---|---|---|
| V-40 | P1 | `xbd status --json` 不生效：`cmd_status` 只透传 `--quick` | `actions.sh:2005` vs `state.py:424` | 结构化状态必须绕道 `state.py --json` |
| V-41 | P1 | `xbd node remove` 的台账清理是死代码（用未定义 `$file`，应为 `$base`） | `actions.sh:1391` vs `:1382` | `subs.json` 永远残留已删节点 |
| V-42 | P1 | `kctl` 声称 `server.node.create` 不支持（"mknode.sh 纯交互"），但 `tools/preset_batch.sh` 是**完全非交互**入口 | `kctl.sh:165-167/458` vs `tools/preset_batch.sh:155-175` | 白丢一个可自动化能力 |
| V-43 | P1 | `install.sh` **不安装 `conf/`**，`conf/lib` 由面板按需取到 `/tmp` | `install.sh:508/548/590/603`；`xray-panel.sh:178-206` | 生产树上没有 `conf/lib/nodes.py` → kctl 主路径基本不命中（其后有 fallback） |
| V-44 | P2 | `kctl` 绕过 `subs.py` 直接改 `runtime/subs.json`（重复实现 `drop_sub`） | `kctl.sh:307-341` vs `subs.py:216` | 两份台账写逻辑，schema 无校验 |
| V-45 | P2 | `CLIENT_SUB_NAME` 是死环境变量（全仓仅 `kctl.sh:277` 设置，无人读取） | 同上 | 误导 |
| V-46 | P2 | 主菜单文案承诺「改端口」，服务端无此功能（改端口只在客户端 `xbd port`） | `xray-panel.sh:565` vs `conf/node.sh:815-844` | 文案失真 |
| V-47 | P2 | `install.sh:559` 文案说更新包含 `conf/`，实际 `run_server` 只换面板 | `install.sh:559-564` vs `:463/508` | 用户以为脚本已更新 |
| V-48 | P2 | `conf/node.sh:366` 仍保留 h2 显示分支，而生成层已禁 h2 | `node.sh:366` vs `compat.py:44-46` | 残留分支 |
| V-49 | P3 | `xargo.sh` 无任何引用（主面板走 `GDargo.sh`/`lsargo.sh`）；`unused/` 只有 `.gitkeep` | grep 无命中 | 死文件 |
| V-50 | P3 | 仓库提交了 `xbd-client.tar.gz/.tar.xz` 二进制发布包（污染行数统计） | `Client/xbd-client.tar.*` | 仓库体积/统计失真 |

## 4. hysteria2（`515dee0`）

| # | 等级 | 问题 | 证据 | 影响 |
|---|---|---|---|---|
| V-60 | P1 | `main()` 不读 argv（三个面板脚本都一样）；`fast-hy2.sh` 连 `main` 都没有 | `hy2-panel-b.sh:3526-3541`、`hy2-panel.sh:681-689` | 零非交互能力 |
| V-61 | P1 | 三个面板脚本**无 `BASH_SOURCE` 守卫** → `source` 即启动菜单；panel-b 还会 `exec 9>` 取 flock 并写 `/usr/local/bin/catmihy2` | `:3529`、`:3535` | 绝不能 source，会改系统 |
| V-62 | P1 | `kctl.sh` 也非 source 安全：无参分支无条件 `exit 2` | `kctl.sh:340-343` | source 会杀掉调用方 shell |
| V-63 | P1 | `shunt_show` 的 python 块 `import sys` 却用 `re.search` → 必 `NameError` | `hy2-panel-b.sh:2878-2891` | 菜单「服务端→5→1」必崩 |
| V-64 | P2 | `create_shortcut` 把 `catmihy2` 指向**旧版** `hy2-panel.sh`（v1.1.0），不是 3541 行的 panel-b（v2.1.6） | `:796-800`；旧版 `:104-108` | 用户按 README 装到的永远是旧版 |
| V-65 | P2 | `unlog.sh` 不移除 `override.conf`（无 rm / 无 daemon-reload / 无 restart）→ 日志重定向无法撤销；清理脚本 `find <file> -mtime +7 -delete` **对单具名文件会求值**，但日志持续 append 使 mtime 恒新 → 谓词恒假、永不触发；且它只能删整个文件，无法兑现注释承诺的「删 7 天前的行」；`unlog.sh:39` 只加不删 cron、`log.sh:72` 已装含该路径的行 → unlog 的周期实际未生效 | `log.sh:6/25/31-32/58/72`、`unlog.sh:25/39` 全文 | 取消日志不完整、清理不生效、空间不释放（hysteria 持 append fd） |
| V-66 | P2 | `/root/catmi/hy2/config.yaml` 不是合法 YAML（无 `proxies:` 头、含 `*****` 分隔行） | `:1029-1049` | 任何解析器都会失败（只能人读） |
| V-67 | P3 | 使用未定义的 `${CYAN}`；文案写 10808 而默认端口是 26542/26543；`server_port()` 正则取不到端口跳跃区间 | `:2061`、`:1851-1853`、`:2457` | 输出/文案错误 |
| V-68 | P3 | 卸载不对称：panel-b 保留 `catmihy2` 与内核，旧版会删；默认证书算法 RSA+SAN vs EC 无 SAN | `:2395-2436` vs 旧版 `:252`；`:786` vs `:94` | 行为不一致 |

---

## 5. 统计

| 项目 | P0 | P1 | P2 | P3 | 小计 |
|---|--:|--:|--:|--:|--:|
| 跨内核/PCC | 1 | 2 | 1 | 0 | 4 |
| sing-box | 1 | 10 | 4 | 2 | 17 |
| mihomo | 1 | 5 | 3 | 1 | 10 |
| xray | 0 | 4 | 5 | 2 | 11 |
| hysteria2 | 0 | 4 | 3 | 2 | 9 |
| **合计** | **3** | **25** | **16** | **7** | **51** |

> 本阶段**只记录不修改**（任务约束）。任何修复都必须在 `decisions/` 记录后再做。
