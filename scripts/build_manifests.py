#!/usr/bin/env python3
"""Generate manifests/projects/*.json from the audited facts.

Every `exec` block below is traceable to a source line in the original project
(or to docs/01-audit-report.md). Two rules drive the shape:

  1. **交互性分类**：入口脚本会进面板 / 有 `read` 菜单的，`kind` 必须是 `pty`；
     runner 没有 TTY，喂不了输入。原项目若同时提供文档化的非交互 argv 形式，
     就再登记一个明确的 `.batch` 动作（UI 可分组"交互式 / 批量"）。
  2. **脚本位置**：`exec.path` 只是声明，真正的路径由 server/pcc/scripts.py
     在目标机上按 `{_install_dir}` → `{_scripts}` → `{_scripts_base}` 解析；
     `path_candidates` 列真实文件名（首个为 canonical），`search_globs` 兜底。

Run:  python3 scripts/build_manifests.py
"""
from __future__ import annotations

import json
import os

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "manifests", "projects")

CONF_SUPPORTED = "verified"
CONF_EXPERIMENTAL = "experimental"
CONF_UNVERIFIED = "unverified"

# 与 server/pcc/scripts.py 的默认顺序一致：安装目录优先，其次源码缓存。
SCRIPT_ROOTS = ["{_install_dir}", "{_scripts}", "{_scripts_base}"]


# --------------------------------------------------------------------------- actions
def act(aid, title, *, role="any", group="general", risk="low", params=None,
        exec_=None, description="", confirm=None, backup=False, confidence=CONF_SUPPORTED,
        timeout=900, scope="core", impact=None):
    out = {
        "id": aid, "title": title, "role": role, "group": group, "risk": risk,
        "description": description,
        "params": params or {},
        "exec": exec_ or {},
        "requires_confirm": (confirm if confirm is not None
                             else risk in ("high", "critical")),
        "requires_backup": backup,
        "confidence": confidence,
        "timeout": timeout,
        "scope": scope,
        "supports_progress": True,
    }
    if impact:
        # 影响预览：UI 在确认弹窗里原样展示两份清单（会删什么 / 保留什么）。
        # 数据全部来自原项目脚本自己打印的清单，PCC 不解释、不推断。
        out["impact"] = {"deletes": list(impact.get("deletes") or []),
                         "keeps": list(impact.get("keeps") or [])}
    return out


def builtin(name, **args):
    ex = {"kind": "builtin", "name": name}
    if args:
        ex["args"] = args
    return ex


def script(path, args=None, env=None, cwd=None, interpreter="bash",
           candidates=None, globs=None):
    """非交互脚本。`path` 是历史声明，真正的路径靠 candidates 在目标机上解析。"""
    ex = {"kind": "script", "path": path, "interpreter": interpreter}
    if args:
        ex["args"] = args
    if env:
        ex["env"] = env
    if cwd:
        ex["cwd"] = cwd
    if candidates:
        ex["path_candidates"] = list(candidates)
    if globs:
        ex["search_globs"] = list(globs)
    return ex


def pty(path, *, steps=None, args=None, env=None, initial_wait=2.0,
        candidates=None, globs=None, interpreter=None):
    """交互式菜单。steps 只记录**脚本自己文档化**的按键路径，不做猜测。

    ``interpreter`` 只在一种情况下用：上游发布的入口**无 `.sh` 后缀**
    （目前只有 Xray 客户端的 `bin/xbd`）。它本身是 `#!/usr/bin/env bash`，
    显式用 bash 起等价，而且保住了 PTY 的程序白名单边界（只放行解释器与
    *.sh/*.bash，见 pcc/pty/session.py:_default_guard）。
    """
    ex = {"kind": "pty", "path": path, "steps": list(steps or []),
          "args": list(args or []), "env": dict(env or {}),
          "initial_wait": initial_wait}
    if interpreter:
        ex["interpreter"] = interpreter
    if candidates:
        ex["path_candidates"] = list(candidates)
    if globs:
        ex["search_globs"] = list(globs)
    return ex


P_ROLE = {"role": {"kind": "enum", "values": ["server", "client"], "required": True}}
P_LINES = {"lines": {"kind": "int", "min": 10, "max": 4000, "default": 200}}
P_PATH = {"path": {"kind": "path", "required": True}}
P_DRY = {"dry_run": {"kind": "bool", "default": False}}


# --------------------------------------------------------------------------- common
def common_actions(pid, service_verified=True):
    acts = []
    for op, title, risk in (
        ("start", "启动服务", "medium"),
        ("stop", "停止服务", "medium"),
        ("restart", "重启服务", "medium"),
    ):
        acts.append(act(f"service.{op}", title, role="server", group="service", risk=risk,
                        exec_=builtin("service.control", op=op),
                        description=f"systemctl {op} on the project's own unit",
                        confidence=CONF_SUPPORTED if service_verified else CONF_EXPERIMENTAL))
        acts.append(act(f"service.{op}.client", title.replace("服务", "客户端服务"),
                        role="client", group="service", risk=risk,
                        exec_=builtin("service.control", op=op),
                        description=f"systemctl {op} on the client unit",
                        confidence=CONF_SUPPORTED if service_verified else CONF_EXPERIMENTAL))
    acts.append(act("service.status", "查看服务状态", role="server", group="service",
                    exec_=builtin("service.status")))
    acts.append(act("service.status.client", "查看客户端状态", role="client", group="service",
                    exec_=builtin("service.status")))
    acts.append(act("logs.view", "查看日志", role="server", group="service",
                    params=P_LINES, exec_=builtin("logs")))
    acts.append(act("logs.view.client", "查看客户端日志", role="client", group="service",
                    params=P_LINES, exec_=builtin("logs")))
    for role, suffix, title in (("server", "", "服务端"), ("client", ".client", "客户端")):
        acts.append(act(f"config.validate{suffix}", f"校验{title}配置", role=role,
                        group="config", exec_=builtin("config.validate"),
                        description="Runs the project's own validator, not a reimplementation"))
        acts.append(act(f"config.backup{suffix}", f"备份{title}配置", role=role,
                        group="config", exec_=builtin("config.backup")))
        acts.append(act(f"config.restore{suffix}", f"恢复{title}配置", role=role,
                        group="config", risk="critical", params=P_PATH,
                        exec_=builtin("config.restore"), backup=True,
                        description="Snapshots the current state first, then extracts the "
                                    "archive over the recorded paths"))
    acts.append(act("core.update_project", "更新项目脚本", role="any", group="lifecycle",
                    risk="medium", exec_=builtin("project.sync"),
                    description="git fetch of the original repository into the source cache; "
                                "the project's own scripts are never modified"))
    acts.append(act("system.ping", "连通性检查", role="any", group="system",
                    scope="system", exec_=builtin("system.ping"),
                    description="Executor round-trip; proves the host is reachable right now"))
    acts.append(act("system.diag", "主机诊断", role="any", group="system",
                    scope="system", exec_=builtin("system.diag"),
                    description="Collects system, unit and executor state from the host"))
    acts.append(act("bundle.build", "生成客户端配置包", role="any", group="pull",
                    scope="pull", risk="low", timeout=300,
                    params={"kernels": {"kind": "string", "default": ""}},
                    exec_=builtin("bundle.build"),
                    description="Packages the client artifacts the four projects already "
                                "generated into one one-shot bundle"))
    return acts


# =========================================================================== XRAY
def xray():
    # 协议清单以线上 manifest 的审计结论为准（socks5/http 是裸代理入站，
    # wireguard 只有部分版本带；改这里等于改交付面，务必对着 conf/ 再核一遍）。
    protocols_server = ["vless", "vmess", "trojan", "shadowsocks", "hysteria2",
                        "reality", "socks5", "http"]
    protocols_client = ["vless", "vmess", "trojan", "shadowsocks", "reality",
                        "socks5", "http"]
    # conf/<proto>.sh 的真实文件名（linux 区分大小写，见 xray--core/conf/）
    node_protos = ["Reality", "Trojan", "Shadowsocks", "hysteria2",
                   "vlessxhttpecn", "vlessecn", "GDargo", "http", "sock5", "tunnel"]
    acts = common_actions("xray") + [
        # ---- 面板直达：点内核就进"本角色"的菜单，不再问服务端还是客户端
        act("panel.open.client", "进入 Xray 客户端面板（本角色菜单）", role="client",
            group="system",
            # xbd 是原项目的客户端入口（Client/bin/xbd → lib/actions.sh:xbd_main）。
            # ★ 上游发的是无扩展名的 `bin/xbd`，PTY 动作的 kind 仍是 pty：
            #   `xbd menu` → cmd_menu → _mmenu，网页终端有 TTY，所以进的就是面板。
            #   （xbd 不带参数时才做 TTY 判定：有 TTY 进面板，管道里打印用法。）
            # candidates 必须是相对路径（test_scripts 的不变量），
            # `{_install_dir}` 在 xray 客户端角色上解析成 /opt/xray-browser-dialer
            # （readers.XRAY_CLIENT_DIRS 的首项），所以 bin/xbd 就是
            # /opt/xray-browser-dialer/bin/xbd。
            exec_=pty("{_install_dir}/bin/xbd", args=["menu"], steps=[],
                      interpreter="bash",
                      candidates=["bin/xbd"], globs=["bin/xbd"]),
            description="直接进入本项目自己的客户端面板（xbd menu）：节点 / 分组 / "
                        "浏览器拨号 / 服务 / 端口 / 多出站 / 分发 / Web 面板 / 诊断。"
                        "安装器是另一个入口（core.install.client），这里不会再问你"
                        "服务端还是客户端 —— 本机角色是什么就进哪个菜单。",
            confidence=CONF_SUPPORTED),
        act("panel.open", "进入 Xray 服务端面板（本角色菜单）", role="server",
            group="system",
            exec_=pty("{_scripts}/xray-panel.sh", steps=[],
                      candidates=[".panel/xray-panel.sh", "xray-panel.sh"]),
            description="直接进入本项目自己的服务端面板，全部原生功能在终端里操作。",
            confidence=CONF_SUPPORTED),
        # ---- 交互式（进面板 / 菜单），runner 没有 TTY 不能跑
        act("core.install.server", "安装 Xray 服务端（交互面板）", role="server",
            group="lifecycle", risk="high", exec_=pty(
                "{_scripts}/install.sh", args=["server"], steps=[],
                candidates=["install.sh", ".panel/install.sh"],
                globs=["install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="install.sh server → run_server（install.sh:463-526）最终 exec 面板；"
                        "进面板后按提示选 7) 安装 / 更新内核 → 1) 安装 / 更新。"
                        "全自动安装请用 core.install.server.batch。",
            timeout=1800),
        act("core.install.client", "安装 Xray 客户端（交互安装器）", role="client",
            group="lifecycle", risk="high", exec_=pty(
                "{_scripts}/Client/l.sh", steps=[],
                candidates=["Client/l.sh", "l.sh", "Client/RUN.sh", "RUN.sh"],
                globs=["l*.sh", "RUN*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="Client/l.sh 是原项目的一键客户端安装器（下载 xbd-client 包后调用 "
                        "RUN.sh）；不带 --yes 时逐项提问，所以在网页终端里跑。"
                        "已安装的客户端目录里同样保留了这个脚本（/opt/xray-browser-dialer/"
                        "l.sh），因此不依赖源码缓存。全自动安装请用 "
                        "core.install.client.batch。"
                        "args 故意留空：l.sh 只认 --yes / -h 等少数旗标"
                        "（l.sh:100-136，未知参数直接 die），这里要的就是它的交互提问；"
                        "--yes 的非交互形态已由 core.install.client.batch 覆盖。",
            timeout=1800),
        act("core.update_kernel", "更新 Xray 内核（面板菜单）", role="server",
            group="lifecycle", risk="high", exec_=pty(
                "{_scripts}/install.sh", args=["server"], steps=[],
                env={"XRAY_NO_UPDATE": "1"},
                candidates=["install.sh", ".panel/install.sh"],
                globs=["install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="打开原项目面板；脚本自己提示「7) 安装 / 更新内核 → 1) 安装 / 更新」"
                        "（install.sh:469-473）。XRAY_NO_UPDATE=1 跳过进面板前的联网检查。"
                        "无交互更新用 core.update_kernel.batch。"),
        act("core.uninstall.server", "卸载 Xray 服务端（原生卸载器，保留配置）", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            params={"keep_data": {"kind": "bool", "default": True}},
            exec_=pty("{_scripts}/uninstall_xray.sh", args=["--keep-data"], steps=[],
                      candidates=["uninstall_xray.sh"], globs=["uninstall*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="原项目自己的卸载器（uninstall_xray.sh，脚本头 5-9 行文档化 "
                        "--dry-run / --yes / --keep-data / --purge-backups），本动作固定传 "
                        "--keep-data：只卸内核与面板，conf/（节点片段）和 out/（客户端产物）"
                        "留着。脚本仍会先列清单并要求输入 yes（不带 --yes 就不跳过确认，"
                        "uninstall_xray.sh:132-139），终端里按提示输入即可。"
                        "要连数据一起删，请在终端里改用不带 --keep-data 的形式（会先自动打包备份）。",
            impact={
                "deletes": [
                    "/root/catmi/xray 整个安装目录 —— 但 --keep-data 只删内核与面板，"
                    "保留 conf/（节点片段）与 out/（客户端产物）",
                    "/etc/systemd/system/xrayls.service（systemd 单元文件，另留一份 .uninstall-bak）",
                    "nginx 里由本项目插入并带标记的 location 片段（段外一个字符都不动）",
                    "旧版遗留路径 /etc/xrayls、/usr/local/bin/xrayls（存在才删）",
                ],
                "keeps": [
                    "证书目录（通常在 $(dirname $SRV_ROOT)/certs）",
                    "nginx 站点文件本身（只摘我们标记的那几段）",
                    "$SRV_ROOT 同目录下的其它东西（别的内核 / 备份 / 你自己的文件）",
                    "公共分享服务 proxy-share-service 及其记录（独立服务，不在这里卸）",
                ],
            }),
        act("core.uninstall.client", "卸载 Xray 客户端（原生卸载器，保留节点）", role="client",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_install_dir}/uninstall-xray-client.sh", args=["--keep-nodes"],
                      steps=[],
                      candidates=["uninstall-xray-client.sh",
                                  "Client/uninstall-xray-client.sh"],
                      globs=["uninstall-xray-client.sh", "uninstall*.sh"]),
            confidence=CONF_SUPPORTED,
            description="原项目自己的客户端卸载器（Client/uninstall-xray-client.sh，脚本头 "
                        "5-10 行文档化 --dry-run / --yes / --keep-nodes / --prefix；"
                        "未知参数直接 die）。本动作固定传 --keep-nodes：节点先打包到 "
                        "/root/xbd-nodes-backup-<时间戳>.tar.gz 再删目录。"
                        "脚本仍会先逐项列出要删的东西并要求输入 yes（不传 --yes 就不跳过，"
                        "uninstall-xray-client.sh:224-232），终端里按提示输入即可。"
                        "每一项都做归属校验：别人的 Xray / mihomo / 配置一律不动。",
            impact={
                "deletes": [
                    "/opt/xray-browser-dialer（xbd、lib/、内核、日志、配置目录；"
                    "节点目录会先备份到 /root/xbd-nodes-backup-*.tar.gz）",
                    "本项目单元：xray-client / xbd-share / chromium-browser-dialer / "
                    "browser-dialer-panel / browser-dialer-health(.timer)（存在才删）",
                    "/usr/local/bin/xbd（内容指向本安装目录才删）",
                    "/etc/profile.d/proxy.sh 与 docker 代理配置（内容指向本项目端口才删）",
                    "旧版遗留的 nftables table ip xbd_takeover（存在才删）",
                ],
                "keeps": [
                    "/etc/xray、/usr/local/etc/xray、/usr/local/share/xray",
                    "/usr/local/bin/xray（系统 Xray 二进制）",
                    "xray.service、xrayls.service（系统自带 / 服务端那套）",
                    "mihomo 及其配置、其它用户服务",
                    "防火墙默认策略与路由表",
                ],
            }),
        act("node.create", "创建 Xray 服务端节点（交互菜单）", role="server",
            group="nodes", risk="medium", timeout=1800,
            params={"protocol": {"kind": "enum", "default": "Reality",
                                 "values": node_protos,
                                 "hint": "只用于选择要打开哪个协议的菜单；"
                                         "具体参数以终端里面板的提问为准",
                                 "presets": {
                                     "Reality": "VLESS+Reality（xtls-rprx-vision）",
                                     "Trojan": "Trojan+TLS",
                                     "Shadowsocks": "SS2022（AES-128-GCM）",
                                     "hysteria2": "Hysteria2（QUIC+TLS）",
                                     "vlessxhttpecn": "VLESS+XHTTP（可套 CDN）",
                                     "vlessecn": "VLESS Encryption（后量子）",
                                     "GDargo": "Argo CDN 隧道（Cloudflare）",
                                     "http": "HTTP 代理（裸）",
                                     "sock5": "SOCKS5 代理（裸）",
                                     "tunnel": "隧道中转",
                                 }}},
            exec_=pty("{_scripts}/conf/{protocol}.sh", steps=[],
                      candidates=["conf/{protocol}.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="直接打开该协议的交互菜单（conf/Reality.sh:586：不带参数 → "
                        "config_menu），在终端里选 2) 新增配置，脚本自己询问端口/伪装域名/"
                        "加密方式。非交互批量建节点用 node.create.batch。"),
        act("node.delete", "删除节点（交互菜单）", role="server", group="nodes",
            risk="high", params={},
            exec_=pty("{_scripts}/conf/node.sh", args=["menu"], steps=[],
                      candidates=["conf/node.sh"], globs=["conf/node*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="打开节点管理菜单（conf/node.sh:846-875），选 3) 删除节点；"
                        "原项目会先校验配置、成功后才吊销分享令牌。"),
        act("node.batch_create", "一键全协议生成（交互菜单）", role="server",
            group="nodes", risk="high", timeout=3600,
            exec_=pty("{_scripts}/conf/batch.sh", steps=[],
                      candidates=["conf/batch.sh"], globs=["conf/batch*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="打开 conf/batch.sh 的批量菜单（0-4，回车=快速生成），"
                        "在终端里选档位与端口区间。非交互预置批量用 "
                        "node.batch_create.batch。"),
        # ---- 非交互（文档化 argv / 环境变量契约）
        act("node.create.batch", "批量创建 Xray 节点（非交互）", role="server",
            group="nodes", risk="medium", timeout=600,
            params={
                "protocol": {"kind": "enum", "required": True, "values": node_protos},
                "port": {"kind": "port"},
                "domain": {"kind": "string", "default": ""},
                **P_DRY,
            },
            exec_=script("{_scripts}/conf/{protocol}.sh", args=["add"],
                         env={"X_BATCH": "1", "XRAY_BASE": "{_install_dir}",
                              "X_BATCH_DOMAIN": "{domain}"},
                         candidates=["conf/{protocol}.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="conf/<proto>.sh add + X_BATCH=1（conf/lib/proto_ui.sh:51-53 的批处理"
                        "守卫：非 TTY 直接取默认值）；一条命令建一个节点，不弹菜单。"),
        act("node.batch_create.batch", "一键全协议生成（非交互）", role="server",
            group="nodes", risk="high", timeout=3600,
            params={
                "tier": {"kind": "enum", "values": ["recommended", "base", "custom"],
                         "default": "recommended",
                         "presets": {
                             "recommended": "推荐全协议（core+cdn 自动展开）",
                             "base": "基础档（batch.sh 的 4 个最高配置协议）",
                             "custom": "自定义预置 spec",
                         }},
                "specs": {"kind": "string", "default": "",
                          "hint": "仅自定义档需要，例如 vless:1 trojan:2:nginx"},
                "domain": {"kind": "string", "default": ""},
                "port_start": {"kind": "port", "default": 30000},
                "port_end": {"kind": "port", "default": 30100},
                **P_DRY,
            },
            exec_=builtin("xray.preset_batch"),
            description="调用 tools/preset_batch.sh --recommended 展开 core+cdn 档位；"
                        "完全非交互，复用面板「预置批量生成」的同一套脚本。"),
        act("core.install.server.batch", "安装 Xray 服务端（非交互）", role="server",
            group="lifecycle", risk="high", timeout=1800,
            exec_=script("{_scripts}/bin/xray_install.sh", candidates=["bin/xray_install.sh"],
                         globs=["xray_install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="bin/xray_install.sh 不带参数 = 完整 6 步无人值守安装"
                        "（bin/xray_install.sh:13-19,143-148；只有 rollback 子命令会 read）。"),
        act("core.install.client.batch", "安装 Xray 客户端（非交互）", role="client",
            group="lifecycle", risk="high", timeout=1800,
            exec_=script("{_scripts}/Client/RUN.sh", args=["--yes"],
                         candidates=["Client/RUN.sh", "RUN.sh", "l.sh"],
                         globs=["RUN*.sh", "l*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="Client/RUN.sh --yes 是全自动安装入口（RUN.sh:15-17 文档化参数）；"
                        "已安装机器上 Client/l.sh 同样接受 --yes。"),
        act("core.update_kernel.batch", "更新 Xray 内核（非交互）", role="server",
            group="lifecycle", risk="high", timeout=1800,
            exec_=script("{_scripts}/bin/xray_install.sh",
                         candidates=["bin/xray_install.sh"], globs=["xray_install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="不带参数重跑 bin/xray_install.sh 即幂等更新内核"
                        "（头注释：内核已是最新则跳过下载，可直接当更新脚本）。"
                        "注意旧动作传的 --update 会被该脚本当成未知参数 exit 2"
                        "（bin/xray_install.sh:143-148）。"),
        act("core.update_panel", "更新面板脚本副本（非交互）", role="server",
            group="lifecycle", risk="medium",
            exec_=script("{_scripts}/install.sh", args=["update-panel"],
                         candidates=[".panel/install.sh", "install.sh"],
                         globs=["install*.sh"]),
            description="install.sh update-panel 是文档化子命令（install.sh:707-711），"
                        "落地/备份/语法检查/回滚只有一份实现。"),
        act("share.manage", "管理分享", role="any", group="sharing", risk="medium",
            scope="share", params={"share_id": {"kind": "string", "required": True},
                                   "provider": {"kind": "string"},
                                   "op": {"kind": "enum", "required": True,
                                          "values": ["disable", "enable", "revoke",
                                                     "regenerate", "delete"]}},
            exec_=builtin("share.manage")),
        act("share.list", "读取分享", role="any", group="sharing", scope="share",
            exec_=builtin("share.list")),
    ]
    return {
        "manifest_version": 1,
        "project": {
            "id": "xray", "kind": "kernel", "name": "Xray", "accent": "#8b5cf6",
            "repository": "https://github.com/mi1314cat/xray--core",
            "summary": "Xray 服务端/客户端管理（XHTTP、Reality、Browser Dialer）",
            "script_roots": SCRIPT_ROOTS,
            "roles": {
                "server": {
                    "supported": True, "install_dir": "/root/catmi/xray",
                    "config_path": "/root/catmi/xray/conf",
                    "service_name": "xrayls.service",
                    "protocols": protocols_server,
                    "notes": "配置是 JSON 片段目录，由 -confdir 合并；服务单元是 xrayls.service",
                },
                "client": {
                    "supported": True, "install_dir": "/opt/xray-browser-dialer",
                    "config_path": "/opt/xray-browser-dialer/nodes",
                    "service_name": "xray-client.service",
                    "protocols": protocols_client,
                    "notes": "xbd 提供 27 个 argv 子命令，是四个项目里最适合自动化的客户端",
                },
            },
            "protocols": {"server": protocols_server, "client": protocols_client},
            "capabilities": {
                "install_server": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash install.sh server → 面板 7→1；"
                                             "自动安装: bash bin/xray_install.sh"},
                "install_client": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash Client/RUN.sh --yes"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "invoke": "bash uninstall_xray.sh --keep-data（需输入 yes）"},
                "uninstall_client": {"status": "supported",
                                     "invoke": "bash uninstall-xray-client.sh --keep-nodes"
                                               "（交互，需输入 yes；非交互用 --yes）"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in source cache"},
                "update_kernel": {"status": CONF_EXPERIMENTAL,
                                  "invoke": "面板 7→1；非交互: bash bin/xray_install.sh"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl on xrayls.service"},
                "node_create": {"status": CONF_EXPERIMENTAL,
                                "invoke": "bash conf/<proto>.sh（菜单 2）；"
                                          "非交互: X_BATCH=1 bash conf/<proto>.sh add"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "invoke": "bash conf/node.sh → 3"},
                "batch_generate": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash conf/batch.sh（菜单）；"
                                             "非交互: tools/preset_batch.sh --recommended"},
                "config_validate": {"status": "supported",
                                    "invoke": "xrayls run -test -confdir conf"},
                "node_list_read": {"status": "supported",
                                   "invoke": "read conf/*.json"},
                "share_generate": {"status": "supported",
                                   "invoke": "proxy-share-service API (provider=xray)"},
            },
            "version_detection": {
                "project_version": "VERSION file / $SRV_ROOT/.panel/VERSION",
                "engine_version": "xrayls version | head -1",
                "side_effects": "none (panel-status and xrayls version are read-only)",
            },
            "notes": "审计发现: install.sh --status 会顺带联网检查更新，"
                     "版本读取应走 panel-status；node.sh 用系统 xray 校验删除，"
                     "在只有 xrayls 的主机上会误判。",
        },
        "actions": acts,
    }


# =========================================================================== MIHOMO
def mihomo():
    # 真实协议脚本只有 6 个（mihomo--core/src/conf/）；vmess/ss/snell 没有独立
    # 脚本，原项目自己在 src/server.sh:173-192 写明了这一点，只能走 all.sh。
    node_protos = ["Reality", "VLESS", "Trojan", "hysteria2", "TUIC", "AnyTLS"]
    # 协议面以线上 manifest 的审计结论为准：snell / mieru / sudoku 由 all.sh 生成，
    # 没有独立的单协议脚本，所以 node.create 的枚举里不出现它们。
    common = ["vless", "vmess", "trojan", "shadowsocks", "anytls", "snell",
              "hysteria2", "tuic", "mieru", "sudoku", "reality"]
    acts = common_actions("mihomo") + [
        act("panel.open.client", "进入 Mihomo 客户端面板（本角色菜单）", role="client",
            group="system",
            exec_=pty("{_scripts}/src/client.sh", steps=[],
                      candidates=["src/client.sh", "client.sh"]),
            description="直接进入本项目自己的客户端面板：不带子命令时 client.sh 打开"
                        "交互菜单（节点 / 分组 / 订阅 / 服务）。"),
        act("panel.open", "进入 Mihomo 服务端面板（本角色菜单）", role="server",
            group="system",
            exec_=pty("{_scripts}/src/server.sh", steps=[],
                      candidates=["src/server.sh", "server.sh"]),
            description="直接进入本项目自己的服务端面板：不带子命令时 server.sh 打开"
                        "主菜单（节点 / 协议 / 内核 / 分享）。"),
        act("core.install.server", "安装 Mihomo 服务端（交互）", role="server",
            group="lifecycle", risk="high", timeout=1800,
            exec_=pty("{_scripts}/install.sh", args=["server"], steps=[],
                      candidates=["install.sh"], globs=["install*.sh"]),
            description="install.sh server → install_server + enter_panel（install.sh:700-701），"
                        "安装完直接进 src/server.sh 面板；内核下载阶段还会问代理选择"
                        "（src/core_install.sh:250-280 read）。"),
        act("core.install.client", "安装 Mihomo 客户端（交互）", role="client",
            group="lifecycle", risk="high", timeout=1800,
            exec_=pty("{_scripts}/install.sh", args=["client"], steps=[],
                      candidates=["install.sh"], globs=["install*.sh"]),
            description="install.sh client → install_client + enter_panel（install.sh:700-701）"
                        "进入 src/client.sh 面板。"),
        act("core.update_kernel", "更新 Mihomo 内核（面板菜单）", role="server",
            group="lifecycle", risk="high",
            exec_=pty("{_scripts}/src/server.sh", steps=[],
                      candidates=["src/server.sh", "server.sh"], globs=["server*.sh"]),
            description="打开 src/server.sh 主菜单（server.sh:936 起），选 4) 安装 / 内核管理。"
                        "非交互更新用 core.update_kernel.batch。"),
        act("core.update_kernel.batch", "更新 Mihomo 内核（非交互）", role="server",
            group="lifecycle", risk="high",
            exec_=script("{_scripts}/src/core_install.sh",
                         env={"MIHOMO_SKIP_IF_PRESENT": "0"},
                         candidates=["src/core_install.sh", "core_install.sh"],
                         globs=["core_install*.sh"]),
            description="src/core_install.sh 事务化安装内核；env MIHOMO_SKIP_IF_PRESENT=0 "
                        "强制覆盖已有内核（install.sh 内部也是无参数调用它）。"),
        act("core.uninstall.server", "卸载 Mihomo 服务端（原生卸载菜单）", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/server.sh", args=["uninstall"], steps=[],
                      candidates=["src/server.sh", "server.sh"], globs=["server*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="server.sh 文档化子命令 `uninstall`（src/server.sh:1686 → "
                        "uninstall_service）。原生菜单三档，必须自己选：1) 仅卸载服务"
                        "（删单元，保留配置/证书/out/分享记录）· 2) 卸载服务+节点"
                        "（再删 config.d/*.yaml 与客户端产物）· 3) 彻底删除（下面这份清单）。"
                        "删单元前会校验 unit 文件里的 ExecStart 指向本安装目录，指向别处就不碰。",
            impact={
                "deletes": [
                    "选 1/2/3 都会：停止并删除 mihomo.service 与 mihomo-share 单元"
                    "（仅当 unit 归属本安装目录）",
                    "选 2 再加：config.d/*.yaml 节点配置、out/*_client-*.yaml 客户端产物",
                    "选 3 再加：$SRV_ROOT 整目录（内核 / src 面板脚本 / conf / share / "
                    "settings.env / .secret）",
                    "选 3 还会回收 .fw-ports 里登记过的防火墙端口（不动其它规则）",
                    "选 3 需输入字面量 DELETE 才执行",
                ],
                "keeps": [
                    "证书 / out / 分享记录（1、2 档保留；3 档才删目录）",
                    "公共基础服务 proxy-share-service（被 M/SB/X 共用，卸载任何一个都不带走）",
                    "本机其它 mihomo 实例（unit 归属校验不通过就不碰）",
                    "防火墙默认策略、路由表、ssh/系统端口（fw_close_port 三道闸门）",
                ],
            }),
        act("core.uninstall.client", "卸载 Mihomo 客户端（原生卸载菜单）", role="client",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/client.sh", args=["uninstall"], steps=[],
                      candidates=["src/client.sh", "client.sh"], globs=["client*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="client.sh 文档化子命令 `uninstall`（src/client.sh:2172-2173 → "
                        "cli_uninstall:1681）。原生菜单两档，必须自己选：1) 仅卸载服务"
                        "（停服务+删单元，保留配置/节点）· 2) 彻底删除（需输入字面量 DELETE）。",
            impact={
                "deletes": [
                    "选 1/2 都会：mihomo-client 与 mihomo-client-share 单元"
                    "（停止 + 删 unit，仅当归属本安装目录）",
                    "选 2 再加：$CLI_ROOT 整目录（内核 / src / conf / share / settings.env / "
                    ".secret）",
                    "选 2 还会回收 .fw-ports 登记过的防火墙端口",
                ],
                "keeps": [
                    "选 1 保留配置与节点（$CLI_ROOT 原样留着）",
                    "本机其它 mihomo 实例、公共分享服务、防火墙默认策略与路由表",
                ],
            }),
        act("node.create", "创建 Mihomo 节点（交互向导）", role="server",
            group="nodes", risk="medium", timeout=900,
            params={"protocol": {"kind": "enum", "default": "Reality",
                                 "values": node_protos,
                                 "hint": "只用于选菜单脚本；具体参数以终端里面板的提问为准",
                                 "presets": {
                                     "Reality": "VLESS+Reality（tcp/grpc/xhttp）",
                                     "VLESS": "VLESS（ws/xhttp/grpc/h2/tcp，仅 TLS）",
                                     "Trojan": "Trojan+TLS/Reality",
                                     "hysteria2": "Hysteria2（QUIC+TLS）",
                                     "TUIC": "TUIC v5（QUIC）",
                                     "AnyTLS": "AnyTLS+TLS",
                                 }}},
            exec_=pty("{_scripts}/src/conf/{protocol}.sh", args=["add"], steps=[],
                      candidates=["src/conf/{protocol}.sh", "conf/{protocol}.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="src/conf/<Proto>.sh add = 直接进新增向导（VLESS.sh 末尾注释："
                        "带 add 参数 = 直接进新增向导），后续问题由脚本自己在终端里问。"
                        "vmess/ss/snell 在 mihomo 没有独立脚本，只能用 node.batch_create.batch。"),
        act("node.delete", "删除节点（交互菜单）", role="server", group="nodes",
            risk="high", params={},
            exec_=pty("{_scripts}/src/server.sh", steps=[],
                      candidates=["src/server.sh", "server.sh"], globs=["server*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="打开 src/server.sh 主菜单，选 3) 管理节点（查看/删除/改端口）。"),
        act("node.batch_create", "一键全协议生成（交互）", role="server", group="nodes",
            risk="high", timeout=3600,
            exec_=pty("{_scripts}/src/conf/all.sh", steps=[],
                      candidates=["src/conf/all.sh", "conf/all.sh"],
                      globs=["all*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="直接跑 src/conf/all.sh（不带 --quick，按问题逐项回答）；"
                        "非交互批量用 node.batch_create.batch。"),
        act("node.batch_create.batch", "一键全协议生成（非交互）", role="server",
            group="nodes", risk="high", timeout=3600,
            params={
                "port_base": {"kind": "port", "default": 29360},
                "port_range": {"kind": "int", "min": 10, "max": 200, "default": 40},
                "cert_mode": {"kind": "enum", "values": ["self", "real"],
                              "default": "self"},
                "reality_dest": {"kind": "string", "default": ""},
                "ech": {"kind": "bool", "default": False},
                "vmess": {"kind": "bool", "default": True},
                "mkcp": {"kind": "bool", "default": False},
                "gen_ids": {"kind": "bool", "default": True},
                "no_share": {"kind": "bool", "default": False},
                "only": {"kind": "string", "default": ""},
                "force": {"kind": "bool", "default": False},
                **P_DRY,
            },
            exec_=script("{_scripts}/src/conf/all.sh", args=["--quick"],
                         env={"SRV_ROOT": "{_install_dir}",
                              "INSTALL_DIR": "{_install_dir}",
                              "ALL_PORT_BASE": "{port_base}",
                              "ALL_PORT_RANGE": "{port_range}",
                              "ALL_CERT_MODE": "{cert_mode}",
                              "ALL_REALITY_DEST": "{reality_dest}",
                              "ALL_ECH": "{ech}",
                              "ALL_VMESS": "{vmess}",
                              "ALL_MKCP": "{mkcp}",
                              "ALL_GEN_IDS": "{gen_ids}",
                              "NO_SHARE": "{no_share}"},
                         candidates=["src/conf/all.sh", "conf/all.sh"],
                         globs=["all*.sh"]),
            description="src/conf/all.sh --quick + ALL_* 环境变量族（all.sh:16,82 文档化了"
                        "--quick=不提问）。"),
        act("share.manage", "管理分享", role="any", group="sharing", risk="medium",
            scope="share", params={"share_id": {"kind": "string", "required": True},
                                   "provider": {"kind": "string", "default": "mihomo"},
                                   "op": {"kind": "enum", "required": True,
                                          "values": ["disable", "enable", "revoke",
                                                     "regenerate", "delete"]}},
            exec_=builtin("share.manage")),
        act("share.list", "读取分享", role="any", group="sharing", scope="share",
            exec_=builtin("share.list")),
    ]
    return {
        "manifest_version": 1,
        "project": {
            "id": "mihomo", "kind": "kernel", "name": "Mihomo", "accent": "#06b6d4",
            "repository": "https://github.com/mi1314cat/mihomo--core",
            "summary": "Mihomo 服务端/客户端（YAML、节点分文件、合并与回滚）",
            "script_roots": SCRIPT_ROOTS,
            "roles": {
                "server": {
                    "supported": True, "install_dir": "/root/catmi/mihomo",
                    "config_path": "/root/catmi/mihomo/conf",
                    "service_name": "mihomo.service",
                    "protocols": common,
                    "notes": "config.yaml + config.d/*.yaml 片段，合并由项目自己的 merge.py 完成",
                },
                "client": {
                    "supported": True, "install_dir": "/root/catmi/mihomo-client",
                    "config_path": "/root/catmi/mihomo-client/conf",
                    "service_name": "mihomo-client.service",
                    "protocols": common,
                    "notes": "client.sh 有 BASH_SOURCE 守卫，可直接 source 调用",
                },
            },
            "protocols": {"server": common, "client": common},
            "capabilities": {
                "install_server": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash install.sh server（装完进面板）"},
                "install_client": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash install.sh client（装完进面板）"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "invoke": "bash src/server.sh uninstall"},
                "uninstall_client": {"status": CONF_EXPERIMENTAL,
                                     "invoke": "bash src/client.sh uninstall"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in source cache"},
                "update_kernel": {"status": "supported",
                                  "invoke": "面板 4；非交互: bash src/core_install.sh"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl mihomo / mihomo-client"},
                "node_create": {"status": CONF_EXPERIMENTAL,
                                "invoke": "bash src/conf/<Proto>.sh add"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "invoke": "面板 3) 管理节点"},
                "batch_generate": {"status": "supported",
                                   "invoke": "bash src/conf/all.sh --quick"},
                "config_validate": {"status": "supported",
                                    "invoke": "mihomo -t -d conf"},
                "node_list_read": {"status": "supported",
                                   "invoke": "parse config.d/*.yaml listeners"},
                "share_generate": {"status": "supported",
                                   "invoke": "proxy-share-service (provider=mihomo)"},
            },
            "version_detection": {
                "project_version": "src/VERSION（内容哈希）或 install_info.env",
                "engine_version": "mihomo -v",
                "side_effects": "none",
            },
            "notes": "审计发现: _ca_regen_sub 路径错误导致订阅重建静默失败；"
                     "share.sh 在解析 auto 之前先跑菜单。证书是每个节点的副本，"
                     "wipe 一个节点可能孤立多个节点共用的证书。",
        },
        "actions": acts,
    }


# =========================================================================== SING-BOX
def singbox():
    # 协议面以线上 manifest 的审计结论为准（snell 是本地补丁、reality 走 vless 的
    # reality 变体、shadowtls 为独立模块）。/usr/local/bin 进 script_roots 是因为
    # 客户端入口脚本 client.sh 常被装到那里。
    protos = ["vless", "vmess", "trojan", "shadowsocks", "hysteria2", "tuic",
              "anytls", "shadowtls", "naive", "snell", "reality"]
    roots = ["{_install_dir}", "/usr/local/bin", "{_scripts}", "{_scripts_base}"]
    acts = common_actions("sing-box") + [
        act("panel.open.client", "进入 Sing-box 客户端面板（本角色菜单）", role="client",
            group="system",
            exec_=pty("{_install_dir}/client.sh", steps=[],
                      candidates=["sb-client", "client.sh", "src/client/client.sh"]),
            description="直接进入本项目自己的客户端面板：不带子命令时 client.sh 打开"
                        "交互菜单（节点 / 服务 / 设置 / Web UI），装完 install.sh client "
                        "进的也是同一个菜单。"),
        act("panel.open", "进入 Sing-box 服务端面板（本角色菜单）", role="server",
            group="system",
            exec_=pty("{_scripts}/sing-box.sh", args=["menu"], steps=[],
                      candidates=["sing-box.sh"]),
            description="直接进入本项目自己的服务端面板（menu 子命令 = show_menu），"
                        "节点 / 协议 / 内核 / 分享全在终端里操作。"),
        act("core.install.server", "安装 Sing-box 服务端（交互）", role="server",
            group="lifecycle", risk="high", timeout=1800,
            exec_=pty("{_scripts}/install.sh", args=["server"], steps=[],
                      candidates=["install.sh"], globs=["install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="install.sh server → do_server（install.sh:281+），结尾直接 "
                        "`bash sing-box.sh` 进面板（install.sh 末尾）。已知 install.sh:317 "
                        "的 $ARROW 缺陷仍可能中断安装，之后用 core.repair_install 补齐。"),
        act("core.install.client", "安装 Sing-box 客户端（交互）", role="client",
            group="lifecycle", risk="high", timeout=1800,
            exec_=pty("{_scripts}/install.sh", args=["client"], steps=[],
                      candidates=["install.sh"], globs=["install*.sh"]),
            description="install.sh client → do_client（install.sh:383+），装完进客户端面板。"),
        act("core.repair_install", "修复半安装的服务端", role="server", group="lifecycle",
            risk="high", confirm=True, timeout=1800,
            exec_=builtin("singbox.repair_install"),
            description="Completes the steps install.sh skipped: systemd enable, base "
                        "config, sing-box check. Works around the known $ARROW defect "
                        "without modifying the upstream project."),
        act("core.update_kernel", "更新 Sing-box 内核（面板菜单）", role="server",
            group="lifecycle", risk="high",
            exec_=pty("{_install_dir}/sing-box.sh", args=["menu"], steps=[],
                      candidates=["sing-box.sh"], globs=["sing-box*.sh"]),
            description="打开 sing-box.sh 主菜单（show_menu：1) 安装 / 内核），"
                        "在终端里选内核管理。非交互更新用 core.update_kernel.batch。"),
        act("core.update_kernel.batch", "更新 Sing-box 内核（非交互）", role="server",
            group="lifecycle", risk="high",
            exec_=script("{_scripts}/src/conf/core.sh", args=["install"],
                         candidates=["src/conf/core.sh", "conf/core.sh"],
                         globs=["core.sh"]),
            description="conf/core.sh install（conf/core.sh 末尾 CLI 分派）；该脚本唯一的 "
                        "read 在卸载流程（conf/core.sh:207），安装/更新是非交互的。"),
        act("core.uninstall.server", "卸载 Sing-box 服务端（原生卸载器）", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/conf/uninstall.sh", steps=[],
                      candidates=["src/conf/uninstall.sh", "conf/uninstall.sh"],
                      globs=["uninstall.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="src/conf/uninstall.sh 先列「将被影响」清单、再列「绝不触碰」清单，"
                        "要人输入 yes 才动（脚本头 4 行文档化 --force / --wipe；"
                        "这两个旗标会跳过原生确认，所以这里**不传**，让确认留在终端里）。"
                        "它会停单元、删 /etc/systemd/system/sing-box.service 与 "
                        "sing-box-share.service、删 $SB_ROOT，公共基础服务 "
                        "proxy-share-service 不会被带走。",
            impact={
                "deletes": [
                    "sing-box.service、sing-box-share.service（停止并删除单元文件）",
                    "$SB_ROOT 整目录：面板脚本 / config（全部节点配置）/ out（分享链接）/ 备份",
                    "分享链接会一起失效（要另行在面板里吊销）",
                ],
                "keeps": [
                    "公共基础服务 proxy-share-service 及其数据（M/SB/X 共用）",
                    "证书文件（/etc/letsencrypt、/root/catmi/cloudflare/cert 等）",
                    "systemd 上的其它服务（xray / caddy / nginx / docker 等）",
                    "/usr/local/bin/sb-client 若与本机无关则不动",
                ],
            }),
        act("core.uninstall.client", "卸载 Sing-box 客户端（原生卸载器）", role="client",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_install_dir}/client.sh", args=["uninstall"], steps=[],
                      candidates=["client.sh", "src/client/client.sh", "src/client.sh"],
                      globs=["client*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="client.sh 的 uninstall 子命令（src/client/client.sh:544 do_uninstall，"
                        "菜单 18 与 CLI 分派都指向它）：它是原项目自己的卸载入口。"
                        "两级原生确认——先输入 yes 停服务删单元，再问一次 [y/N] 是否删"
                        "$CLIENT_ROOT；全部交互都留在终端里，PCC 不代替你回答。",
            impact={
                "deletes": [
                    "sb-client.service / sb-client-adhoc（停止、禁用、删单元文件）",
                    "第二问答 y 时：/opt/sb-client 整目录（内核 / 节点 / 配置 / Web UI）",
                    "第二问答 y 时：/usr/local/bin/sb-client 与 /etc/sb-client.env",
                ],
                "keeps": [
                    "本机其它服务（xray / mihomo / docker 等）与其它代理目录",
                    "第二问答 n 时保留 /opt/sb-client（可手动恢复）",
                ],
            }),
        act("node.create", "创建 Sing-box 节点（交互菜单）", role="server",
            group="nodes", risk="medium", timeout=900,
            params={"protocol": {"kind": "enum", "default": "vless", "values": protos,
                                 "hint": "只用于选菜单脚本；具体参数以终端里面板的提问为准",
                                 "presets": {
                                     "vless": "VLESS+Reality", "vmess": "VMess+WS",
                                     "trojan": "Trojan+TLS", "shadowsocks": "SS2022",
                                     "hysteria2": "Hysteria2（QUIC）", "tuic": "TUIC v5",
                                     "anytls": "AnyTLS", "shadowtls": "ShadowTLS",
                                     "naive": "NaiveProxy",
                                 }}},
            exec_=pty("{_install_dir}/conf/{protocol}.sh", steps=[],
                      candidates=["conf/{protocol}.sh", "src/conf/{protocol}.sh"]),
            description="直接打开该协议的交互菜单（conf/vless.sh 末尾：不带参数 → 菜单 "
                        "1) 添加节点），在终端里按提示填写。非交互批量用 node.create.batch。"),
        act("node.delete", "删除节点（交互菜单）", role="server", group="nodes",
            risk="high", params={},
            exec_=pty("{_install_dir}/sing-box.sh", args=["node"], steps=[],
                      candidates=["sing-box.sh"], globs=["sing-box*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="sing-box.sh node → add_node_menu（sing-box.sh 末尾 CLI 分派），"
                        "在终端里选协议与节点；删除会吊销分享令牌并移除 nginx 站点。"),
        act("node.batch_create", "一键全协议生成（交互菜单）", role="server",
            group="nodes", risk="high", timeout=3600,
            exec_=pty("{_install_dir}/conf/batch.sh", steps=[],
                      candidates=["conf/batch.sh", "src/conf/batch.sh"],
                      globs=["batch.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="打开 conf/batch.sh 的菜单（末尾 case：无参数 → main，0-4 选项）；"
                        "非交互批量用 node.batch_create.batch。"),
        act("node.create.batch", "批量创建 Sing-box 节点（非交互）", role="server",
            group="nodes", risk="medium", timeout=900,
            params={
                "protocol": {"kind": "enum", "required": True, "values": protos},
                "port": {"kind": "port", "required": True},
                "server_addr": {"kind": "string", "required": True,
                                "hint": "默认填本机公网 IP，可改"},
                "domain": {"kind": "string", "default": ""},
                **P_DRY,
            },
            exec_=script("{_install_dir}/conf/{protocol}.sh", args=["add"],
                         env={"SB_BATCH": "1", "SB_NO_RELOAD": "1",
                              "SB_SERVER_ADDR": "{server_addr}",
                              "SB_BATCH_PORT_START": "{port}",
                              "SB_BATCH_PORT_END": "{port}",
                              "SB_BATCH_CERT_DOMAIN": "{domain}",
                              "SB_ROOT": "{_install_dir}"},
                         candidates=["conf/{protocol}.sh", "src/conf/{protocol}.sh"]),
            description="SB_BATCH=1 + conf/<proto>.sh add（lib.sh:426 的 SB_BATCH 环境契约），"
                        "一条命令建一个节点。"),
        act("node.batch_create.batch", "一键全协议生成（非交互）", role="server",
            group="nodes", risk="high", timeout=3600,
            params={
                "port_start": {"kind": "port", "default": 31000},
                "port_end": {"kind": "port", "default": 31100},
                "transport": {"kind": "enum", "values": ["tcp", "ws", "grpc", "xhttp"],
                              "default": "ws"},
                "cert": {"kind": "enum", "values": ["self", "real"], "default": "self"},
                "server_addr": {"kind": "string", "default": ""},
                "listen_addr": {"kind": "string", "default": "::"},
                "cdn_domain": {"kind": "string", "default": ""},
                "domain": {"kind": "string", "default": ""},
                **P_DRY,
            },
            exec_=builtin("batch.generate"),
            description="调用 sing-box 原项目 conf/batch.sh（SB_BATCH_* 环境变量族），"
                        "生成后用 sing-box.sh check 判定成功（batch.sh 自己总是 exit 0）。"),
        act("share.manage", "管理分享", role="any", group="sharing", risk="medium",
            scope="share", params={"share_id": {"kind": "string", "required": True},
                                   "provider": {"kind": "string", "default": "sing-box"},
                                   "op": {"kind": "enum", "required": True,
                                          "values": ["disable", "enable", "revoke",
                                                     "regenerate", "delete"]}},
            exec_=builtin("share.manage")),
        act("share.list", "读取分享", role="any", group="sharing", scope="share",
            exec_=builtin("share.list")),
    ]
    return {
        "manifest_version": 1,
        "project": {
            "id": "sing-box", "kind": "kernel", "name": "Sing-box", "accent": "#10b981",
            "repository": "https://github.com/mi1314cat/sing-box-core",
            "summary": "Sing-box 服务端/客户端（JSON、-C 配置目录、批量生成）",
            "script_roots": roots,
            "roles": {
                "server": {
                    "supported": True, "install_dir": "/root/catmi/sing-box",
                    "config_path": "/root/catmi/sing-box/config",
                    "service_name": "sing-box.service", "protocols": protos,
                    "notes": "配置目录由 -C 合并；协议模块提供 add|list|del|check",
                },
                "client": {
                    "supported": True, "install_dir": "/opt/sb-client",
                    "config_path": "/opt/sb-client/conf",
                    "service_name": "sb-client.service", "protocols": protos,
                    "notes": "client.sh 有 17 个 argv 子命令",
                },
            },
            "protocols": {"server": protos, "client": protos},
            "capabilities": {
                "install_server": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash install.sh server（装完进面板）",
                                   "defect": "install.sh:317 undefined $ARROW under set -u"},
                "install_client": {"status": "supported",
                                   "invoke": "bash install.sh client"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "note": "src/conf/uninstall.sh menu"},
                "uninstall_client": {"status": CONF_EXPERIMENTAL,
                                     "invoke": "bash client.sh uninstall（两级原生确认）"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in source cache"},
                "update_kernel": {"status": "supported",
                                  "invoke": "面板 1；非交互: bash conf/core.sh install"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl sing-box"},
                "node_create": {"status": "supported",
                                "invoke": "SB_BATCH=1 conf/<proto>.sh add"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "note": "del verb prompts per protocol"},
                "batch_generate": {"status": "supported",
                                   "invoke": "printf '2\\n' | SB_NONINTERACTIVE=1 conf/batch.sh"},
                "config_validate": {"status": "supported",
                                    "invoke": "sing-box.sh check"},
                "node_list_read": {"status": "supported",
                                   "invoke": "parse config/*.json inbounds"},
                "share_generate": {"status": "supported",
                                   "invoke": "share.sh / proxy-share-service"},
            },
            "version_detection": {
                "project_version": "VERSION file",
                "engine_version": "sing-box version",
                "side_effects": "none",
            },
            "notes": "审计发现: install.sh update 子命令不存在；batch.sh 永远 exit 0，"
                     "成功与否必须看 sing-box.sh check；share.sh create 会撤销同 tag 的旧 token。",
        },
        "actions": acts,
    }


# =========================================================================== HYSTERIA2
def hysteria2():
    # hy2 的入口是**菜单**：所有动作都以 pty 驱动，argv 只是"按角色直达"的提示。
    # candidates：缓存里 canonical 是 hy2-panel-b.sh（v2.1.6，多节点，审计对象），
    # 安装目录里真正被安装的入口通常是 hy2-panel.sh（rn/CC 实测 —— 那是 v1.1.0
    # 旧版，面板直达必须优先 b 版，所以 b 是 canonical）。
    # 解析器会把"curl|bash 下载壳"排到最后并加 note（wrapper 规则）。
    #
    # ★ argv 现况（对着 hysteria2-core@485977b 的 hy2-panel-b.sh main() 逐行核对）：
    #   上游已经支持按角色直达 —— `bash hy2-panel-b.sh server` → server_menu，
    #   `client` → client_dashboard，空参数/未知参数 → 主菜单 show_menu（不报错）。
    #   所以 panel.open / panel.open.client / core.install.client 直接传子命令。
    #
    #   但有两类动作**故意不传**子命令，因为原生入口只在主菜单里：
    #     * core.install.server / core.uninstall.server / core.update_kernel /
    #       core.uninstall.client —— 内核安装与"卸载全部"都在主菜单
    #       4) 系统与内核 下；
    #     * 而 server_menu 的 `0) 返回` 是 `return`，回到 main() 的 case 后脚本
    #       就结束了（**不回主菜单**）。传了 server 反而把用户困在一个没有
    #       卸载项的菜单里。宁可多按一次 4，也不能给一个走不到的卸载入口。
    hy2 = dict(
        candidates=["hy2-panel-b.sh", "hy2-panel.sh"],
        globs=["hy2-panel*.sh"],
    )
    hy2_panel = "{_scripts}/hy2-panel-b.sh"
    acts = common_actions("hysteria2") + [
        # ---- 面板直达：按角色传子命令（HY2 尚未解析时退化为主菜单，不报错）
        act("panel.open.client", "进入 Hysteria2 客户端面板（本角色菜单）", role="client",
            group="system",
            exec_=pty(hy2_panel, args=["client"], steps=[], **hy2),
            description="直接进本角色菜单：upstream 已支持 argv，"
                        "`hy2-panel-b.sh client` → 客户端面板（节点 / 当前节点 / 代理设置 / "
                        "客户端服务 / 诊断 / 日志 / 内核管理 / 中继），不会再问服务端还是客户端。",
            confidence=CONF_EXPERIMENTAL),
        act("panel.open", "进入 Hysteria2 服务端面板（本角色菜单）", role="server",
            group="system",
            exec_=pty(hy2_panel, args=["server"], steps=[], **hy2),
            description="直接进本角色菜单：upstream 已支持 argv，"
                        "`hy2-panel-b.sh server` → 服务端菜单（多节点 / 日志 / 服务 / 客户端配置 / "
                        "分流），不会再问服务端还是客户端。"
                        "内核安装与「卸载全部」在主菜单 4) 系统与内核 下（本菜单没有），"
                        "要用那里请从「更新内核 / 卸载」动作进，它们刻意不传子命令。",
            confidence=CONF_EXPERIMENTAL),
        act("core.install.server", "安装 Hysteria2 服务端（交互菜单）", role="server",
            group="lifecycle", risk="high", confirm=True, timeout=1800,
            # 不传 server：内核安装只在主菜单 4) 系统与内核 里（server_menu 没有，
            # 且它的 0) 返回是退出面板）。
            exec_=pty(hy2_panel, steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="原项目没有非交互入口，只能驱动面板菜单：主菜单 4) 系统与内核 → "
                        "3) 整机初始化 / 重装（装内核 + 默认节点，**覆盖式**）或 "
                        "1) 内核安装 / 升级。若是下载壳（curl|bash），先执行 "
                        "core.update_project 固定源码。"),
        act("core.install.client", "安装 Hysteria2 客户端（交互菜单）", role="client",
            group="lifecycle", risk="high", confirm=True, timeout=1800,
            exec_=pty(hy2_panel, args=["client"], steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="客户端路径全部在面板里（没有独立的客户端安装脚本）：直接进客户端面板后 "
                        "7) 内核管理 → 1) 安装 / 更新内核，再 1) 节点管理 导入订阅 URI / "
                        "节点 yaml（写 /root/catmi/hy2_client/current.yaml）。"
                        "本动作只负责把面板打开到本角色菜单，装什么、导哪个节点由你在终端里选。"),
        act("core.update_kernel", "更新 Hysteria2 内核（交互菜单）", role="server",
            group="lifecycle", risk="high", confirm=True,
            exec_=pty(hy2_panel, steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="主菜单 4) 系统与内核 → 1) 内核安装 / 升级（sys_kernel_menu 的 1 → update_hysteria，会重启全部节点）。客户端内核在 2) 客户端 → 7) 内核管理。"),
        act("core.uninstall.server", "卸载 Hysteria2 服务端（原生卸载，含整机）", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            # 不传 server：卸载只在主菜单 4) 系统与内核 → 4)，server_menu 里没有，
            # 而且 server_menu 的 0) 返回是退出面板（不回主菜单）。
            exec_=pty(hy2_panel, steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="面板 4) 系统与内核 → 4) 卸载全部（hy2-panel-b.sh:3243 sys_kernel_menu "
                        "的 4 号）→ uninstall_hysteria：上游唯一的卸载入口，按 y/yes 确认。"
                        "先列影响预览再动手；想保留节点配置请先自行导出。",
            impact={
                "deletes": [
                    "/etc/hysteria（所有节点 yaml 与已复制的真实证书）",
                    "/root/catmi/hy2/nodes 与 /root/catmi/hy2/out（导出的客户端产物）",
                    "hysteria-server@* / hysteria-server / hysteria-client / relay 单元"
                    "（停止并禁用，relay 单元文件删除）",
                    "Hysteria2 内核二进制本身（面板不会删，卸载流程也不删它）",
                ],
                "keeps": [
                    "面板脚本自身（hy2-panel*.sh 留在原处，避免卸载时把 SSH 会话带断）",
                    "/tmp/hysteria-uninstall-bak/hysteria-<时间戳>.tar.gz（卸载前自动打包）",
                    "/root/catmi/hy2_client（客户端当前配置与节点，本流程不碰）",
                    "外部 nginx / Cloudflare Origin CA 证书（只被引用过路径）",
                ],
            }),
        act("core.uninstall.client", "卸载 Hysteria2 客户端（原生面板，无专属入口）",
            role="client", group="lifecycle", risk="critical", confirm=True, backup=True,
            # 不传 argv：上游没有"只卸客户端"的入口，唯一能删的是主菜单 4→4 整机卸载。
            # 传 client 会落到客户端面板（那里没有卸载项），所以这里刻意留空。
            exec_=pty(hy2_panel, steps=[], **hy2),
            confidence=CONF_UNVERIFIED,
            description="⚠ 上游（hysteria2-core@485977b，hy2-panel-b.sh）没有客户端专属的"
                        "卸载/删除入口：client_dashboard 的 4) 客户端服务 只有启动/停止/重启/状态，"
                        "机器入口也只提供 __node_create / __node_delete / __config_validate。"
                        "本动作刻意不传 client（客户端面板里没有卸载项），打开主菜单后能用的是 "
                        "4) 系统与内核 → 4) 卸载全部 —— 它会**连服务端一起**清掉。"
                        "只想停用客户端请改用 service.stop.client；整机卸载不会删 "
                        "/root/catmi/hy2_client（客户端配置会保留，但内核二进制会没）。",
            impact={
                "deletes": [
                    "hysteria-client.service（停止并禁用）—— 这是本角色会被影响的单元",
                    "⚠ 若在面板里选 4→4 卸载全部：/etc/hysteria 与所有 hysteria-server@* 单元"
                    "会一起消失（服务端也一起没）",
                    "Hysteria2 内核二进制（/usr/local/bin/hysteria）",
                ],
                "keeps": [
                    "/root/catmi/hy2_client（客户端 current.yaml 与节点目录）",
                    "/tmp/hysteria-uninstall-bak/hysteria-<时间戳>.tar.gz（自动备份）",
                    "面板脚本自身、外部证书、nginx 站点",
                ],
            }),
        act("node.create", "创建 Hysteria2 节点（交互菜单）", role="server",
            group="nodes", risk="medium", timeout=900,
            params={
                "name": {"kind": "name", "default": "",
                         "hint": "仅作提示；实际以终端里面板的提问为准"},
                "masquerade": {"kind": "string", "default": "",
                               "hint": "伪装域名，留空=脚本默认"},
                "port": {"kind": "port", "default": "",
                         "hint": "留空=随机端口"},
                "port_hopping": {"kind": "string", "default": "",
                                 "hint": "端口跳跃，如 20000-30000；留空=不启用"},
                "obfs_password": {"kind": "string", "default": "",
                                  "hint": "salamander 混淆密码；留空=不启用混淆"},
                "congestion": {"kind": "enum", "values": ["", "bbr", "cubic", "new_reno"],
                               "default": ""},
            },
            exec_=pty("{_scripts}/hy2-panel-b.sh", steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="主菜单 1) 服务端 → 1) 多节点管理 → 2) 新增节点"
                        "（node_menu 的 2），后续问题在终端里逐项回答；"
                        "伪装域名 / 端口跳跃 / obfs 都可留空走默认。"),
        act("node.delete", "删除节点（交互菜单）", role="server", group="nodes",
            risk="high", params={},
            exec_=pty("{_scripts}/hy2-panel-b.sh", steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="打开面板的多节点管理菜单（1) 服务端 → 1) 多节点管理），选 4) 删除节点；"
                        "原项目要求输入大小写字面量 DEL 二次确认，删前会先备份到 "
                        "/tmp/hy2-node-del-bak。"),
        act("node.batch_create", "导出全部节点（交互菜单）", role="server", group="nodes",
            risk="medium", timeout=900, params=P_DRY,
            exec_=pty("{_scripts}/hy2-panel-b.sh", steps=[], **hy2),
            confidence=CONF_EXPERIMENTAL,
            description="Hysteria2 只有一种协议；这里调用原面板的 node_export_all，"
                        "导出全部节点的客户端配置与分享链接（菜单项在终端里可见）。"),
        act("share.manage", "管理分享", role="any", group="sharing", risk="medium",
            scope="share", params={"share_id": {"kind": "string", "required": True},
                                   "provider": {"kind": "string", "default": "hysteria2"},
                                   "op": {"kind": "enum", "required": True,
                                          "values": ["disable", "enable", "revoke",
                                                     "regenerate", "delete"]}},
            exec_=builtin("share.manage")),
        act("share.list", "读取分享", role="any", group="sharing", scope="share",
            exec_=builtin("share.list")),
    ]
    return {
        "manifest_version": 1,
        "project": {
            "id": "hysteria2", "kind": "kernel", "name": "Hysteria2", "accent": "#f59e0b",
            "repository": "https://github.com/mi1314cat/hysteria2-core",
            "summary": "Hysteria2 服务端/客户端（多节点 hysteria-server@<name>）",
            "script_roots": SCRIPT_ROOTS,
            "roles": {
                "server": {
                    "supported": True, "install_dir": "/root/catmi/hy2",
                    "config_path": "/etc/hysteria",
                    "service_name": "hysteria-server.service",
                    "protocols": ["hysteria2"],
                    "notes": "每个节点一个 <name>.yaml 与一个 hysteria-server@<name> 单元",
                },
                "client": {
                    "supported": True, "install_dir": "/root/catmi/hy2_client",
                    "config_path": "/root/catmi/hy2_client/current.yaml",
                    "service_name": "hysteria-client.service",
                    "protocols": ["hysteria2"], "notes": "由 hy2-panel 的客户端面板管理",
                },
            },
            "protocols": {"server": ["hysteria2"], "client": ["hysteria2"]},
            "capabilities": {
                "install_server": {"status": CONF_EXPERIMENTAL,
                                   "note": "menu-only；上游同时有 hy2-panel.sh 与 "
                                           "hy2-panel-b.sh（后者 v2.1.6 多节点）"},
                "install_client": {"status": CONF_EXPERIMENTAL,
                                   "note": "kernel install + URI import（面板 2 客户端 → "
                                           "7 内核管理 → 1 安装/更新内核，再 1 节点管理 导入）"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "note": "rm -rf /etc/hysteria including copied certs"},
                "uninstall_client": {"status": "partial",
                                     "note": "上游没有只卸客户端的入口；能删的只有主菜单 "
                                             "4→4 卸载全部（会连服务端一起清掉），"
                                             "/root/catmi/hy2_client 会保留"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in source cache"},
                "update_kernel": {"status": CONF_EXPERIMENTAL,
                                  "note": "menu 4→1"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl hysteria-server@<name>"},
                "node_create": {"status": CONF_EXPERIMENTAL, "note": "pty prompt chain"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "note": "literal DEL required"},
                "batch_generate": {"status": CONF_EXPERIMENTAL,
                                   "note": "node_export_all"},
                "config_validate": {"status": "partial",
                                    "note": "project has a homegrown validator; the kernel "
                                            "has no check verb - control center does a "
                                            "structural pass and says so"},
                "node_list_read": {"status": "supported",
                                   "invoke": "enumerate /etc/hysteria/*.yaml + unit state"},
                "share_generate": {"status": "partial",
                                   "note": "links are side effects of export; read from "
                                           "nodes/<n>/share.txt"},
            },
            "version_detection": {
                "project_version": "Version: banner in hy2-panel*.sh",
                "engine_version": "hysteria version",
                "side_effects": "none",
            },
            "notes": "上游 hy2-panel.sh 是发行入口，功能完整的是 hy2-panel-b.sh v2.1.6；"
                     "部分机器上安装的 hy2-panel.sh 只是 curl|bash 下载壳，"
                     "解析器会把它排到最后并提示先 core.update_project。",
        },
        "actions": acts,
    }


# =========================================================================== SHARE SERVICE
def share_service():
    acts = [
        act("service.start", "启动分享服务", role="server", group="service", risk="medium",
            scope="share", exec_=builtin("service.control", op="start")),
        act("service.stop", "停止分享服务", role="server", group="service", risk="high",
            scope="share", exec_=builtin("service.control", op="stop")),
        act("service.restart", "重启分享服务", role="server", group="service", risk="medium",
            scope="share", exec_=builtin("service.control", op="restart")),
        act("service.status", "分享服务状态", role="server", group="service", scope="share",
            exec_=builtin("share.health")),
        act("logs.view", "分享服务日志", role="server", group="service", scope="share",
            params=P_LINES, exec_=builtin("logs")),
        act("share.list", "读取全部分享", role="server", group="sharing", scope="share",
            exec_=builtin("share.list")),
        act("share.manage", "管理分享", role="server", group="sharing", risk="medium",
            scope="share",
            params={"share_id": {"kind": "string", "required": True},
                    "provider": {"kind": "string"},
                    "op": {"kind": "enum", "required": True,
                           "values": ["disable", "enable", "revoke", "regenerate",
                                      "delete"]}},
            exec_=builtin("share.manage")),
        act("share.create", "生成分享", role="server", group="sharing", risk="medium",
            scope="share",
            params={"provider": {"kind": "enum", "required": True,
                                 "values": ["xray", "mihomo", "sing-box", "hysteria2"]},
                    "content": {"kind": "multiline", "required": True},
                    "type": {"kind": "enum", "values": ["node", "config", "file"],
                             "default": "node"},
                    "ttl": {"kind": "int", "min": 0, "default": 0},
                    "max_uses": {"kind": "int", "min": 0, "default": 0}},
            exec_=builtin("share.create"),
            description="Creates through the existing service API; provider keeps the "
                        "kernel namespaces separate"),
        act("core.update_project", "更新分享服务代码", role="server", group="lifecycle",
            risk="medium", scope="share",
            exec_=script("{_scripts}/install.sh", args=["upgrade"],
                         candidates=["install.sh"], globs=["install*.sh"]),
            confidence=CONF_EXPERIMENTAL,
            description="install.sh upgrade replaces code only; records and tokens survive"),
        act("system.ping", "连通性检查", role="any", group="system", scope="system",
            exec_=builtin("system.ping")),
        act("system.diag", "主机诊断", role="any", group="system", scope="system",
            exec_=builtin("system.diag")),
        act("bundle.build", "生成客户端配置包", role="any", group="pull",
            scope="pull", risk="low", timeout=300,
            params={"kernels": {"kind": "string", "default": ""}},
            exec_=builtin("bundle.build"),
            description="Packages the client artifacts the four projects already generated"),
    ]
    return {
        "manifest_version": 1,
        "project": {
            "id": "share-service", "kind": "service", "name": "Share Service", "accent": "#ef4444",
            "repository": "https://github.com/mi1314cat/Share-Service",
            "summary": "独立分享服务（token / TTL / max_uses，按 provider 命名空间隔离）",
            "script_roots": SCRIPT_ROOTS,
            "roles": {
                "server": {
                    "supported": True, "install_dir": "/opt/proxy-share-service",
                    "config_path": "/etc/proxy-share-service/env",
                    "service_name": "proxy-share-service.service",
                    "protocols": [],
                    "notes": "数据在 /var/lib/proxy-share-service/shares/<provider>/*.json；"
                             "管理 API 仅回环 + Bearer token",
                },
                "client": {"supported": False, "protocols": [],
                           "notes": "分享服务没有客户端角色"},
            },
            "protocols": {"server": [], "client": []},
            "capabilities": {
                "install_server": {"status": "supported", "invoke": "bash install.sh"},
                "install_client": {"status": "absent"},
                "uninstall_server": {"status": "supported",
                                     "note": "refuses while records exist unless --force"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "install.sh upgrade"},
                "update_kernel": {"status": "absent"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl proxy-share-service"},
                "node_create": {"status": "absent"},
                "node_delete": {"status": "absent"},
                "batch_generate": {"status": "absent"},
                "config_validate": {"status": "absent"},
                "node_list_read": {"status": "supported",
                                   "invoke": "GET /api/v1/shares?provider=<p>"},
                "share_generate": {"status": "supported",
                                   "invoke": "POST /api/v1/shares"},
            },
            "version_detection": {
                "project_version": "VERSION constant in share_service.py",
                "engine_version": "n/a (Python service)",
                "side_effects": "none",
            },
            "notes": "绝不能改动既有 token / 订阅地址 / 数据结构。"
                     "provider 参数是强制的，这是内核之间分享隔离的基础。",
        },
        "actions": acts,
    }


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    built = [xray(), mihomo(), singbox(), hysteria2(), share_service()]
    for manifest in built:
        pid = manifest["project"]["id"]
        path = os.path.join(OUT, f"{pid}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        acts = len(manifest["actions"])
        # 统计交互/非交互，方便 CI 与人工核对
        pty_n = sum(1 for a in manifest["actions"] if a["exec"].get("kind") == "pty")
        print(f"wrote {path}  ({acts} actions, {pty_n} pty)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
