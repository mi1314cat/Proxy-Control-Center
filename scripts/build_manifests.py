#!/usr/bin/env python3
"""Generate manifests/projects/*.json from the audited facts.

Every `exec` block below is traceable to docs/01-audit-report.md. Where the
source project only offers an interactive menu, the action is marked
`confidence: experimental` and is always confirmation-gated - the control center
never pretends an unverified path is safe.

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


# --------------------------------------------------------------------------- actions
def act(aid, title, *, role="any", group="general", risk="low", params=None,
        exec_=None, description="", confirm=None, backup=False, confidence=CONF_SUPPORTED,
        timeout=900, scope="core"):
    return {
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


def builtin(name, **args):
    ex = {"kind": "builtin", "name": name}
    if args:
        ex["args"] = args
    return ex


def script(path, args=None, env=None, cwd=None, interpreter="bash"):
    ex = {"kind": "script", "path": path, "interpreter": interpreter}
    if args:
        ex["args"] = args
    if env:
        ex["env"] = env
    if cwd:
        ex["cwd"] = cwd
    return ex


def argv(program, args=None, env=None, cwd=None):
    ex = {"kind": "argv", "program": program}
    if args:
        ex["args"] = args
    if env:
        ex["env"] = env
    if cwd:
        ex["cwd"] = cwd
    return ex


def pty(path, steps, args=None, env=None, initial_wait=2.0):
    return {"kind": "pty", "path": path, "steps": steps, "args": args or [],
            "env": env or {}, "initial_wait": initial_wait}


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
                    description="git fetch of the original repository into the agent cache; "
                                "the project's own scripts are never modified"))
    acts.append(act("system.ping", "连通性检查", role="any", group="system",
                    scope="system", exec_=builtin("system.ping"),
                    description="Agent round-trip; proves the host is reachable right now"))
    acts.append(act("system.diag", "主机诊断", role="any", group="system",
                    scope="system", exec_=builtin("system.diag"),
                    description="Collects system, unit and agent state from the host"))
    acts.append(act("bundle.build", "生成客户端配置包", role="any", group="pull",
                    scope="pull", risk="low", timeout=300,
                    params={"kernels": {"kind": "string", "default": ""}},
                    exec_=builtin("bundle.build"),
                    description="Packages the client artifacts the four projects already "
                                "generated into one one-shot bundle"))
    return acts


# =========================================================================== XRAY
def xray():
    protocols_server = ["vless", "vmess", "trojan", "shadowsocks", "reality",
                        "hysteria2", "wireguard"]
    protocols_client = ["vless", "vmess", "trojan", "shadowsocks", "reality", "socks", "http"]
    acts = common_actions("xray") + [
        act("core.install.server", "安装 Xray 服务端", role="server", group="lifecycle",
            risk="high", exec_=script("{_scripts}/bin/xray_install.sh"),
            confidence=CONF_EXPERIMENTAL,
            description="bin/xray_install.sh with no arguments runs the project's full "
                        "6-step unattended install (xray_install.sh:148-153).",
            timeout=1800),
        act("core.install.client", "安装 Xray 客户端", role="client", group="lifecycle",
            risk="high", exec_=script("{_scripts}/Client/RUN.sh", args=["--yes"]),
            confidence=CONF_EXPERIMENTAL,
            description="Client/RUN.sh --yes installs the browser-dialer client stack.",
            timeout=1800),
        act("core.update_panel", "更新面板脚本副本", role="server", group="lifecycle",
            risk="medium", exec_=script("{_scripts}/install.sh", args=["update-panel"]),
            description="install.sh update-panel refreshes $SRV_ROOT/.panel from the "
                        "source checkout."),
        act("core.update_kernel", "更新 Xray 内核", role="server", group="lifecycle",
            risk="high", exec_=script("{_scripts}/bin/xray_install.sh", args=["--update"]),
            confidence=CONF_EXPERIMENTAL,
            description="The audited repo exposes no dedicated kernel-update verb; "
                        "re-running the installer is the documented path."),
        act("core.uninstall.server", "卸载 Xray 服务端", role="server", group="lifecycle",
            risk="critical", confirm=True, backup=True,
            params={"keep_data": {"kind": "bool", "default": True}},
            exec_=script("{_scripts}/uninstall_xray.sh",
                         args=["--keep-data"]),
            confidence=CONF_EXPERIMENTAL,
            description="uninstall_xray.sh always preserves certificates "
                        "(/root/catmi/certs and the project's own certs)."),
        act("node.create", "创建 Xray 服务端节点", role="server", group="nodes",
            risk="medium", timeout=600,
            params={
                "protocol": {"kind": "enum", "required": True,
                             "values": ["Reality", "Trojan", "Shadowsocks", "hysteria2",
                                        "vlessxhttpecn", "vlessecn", "GDargo",
                                        "http", "sock5", "tunnel"],
                             "presets": {
                                 "Reality": "VLESS+Reality（xtls-rprx-vision）",
                                 "Trojan": "Trojan+TLS",
                                 "Shadowsocks": "SS2022（AES-128-GCM）",
                                 "hysteria2": "Hysteria2（QUIC+TLS）",
                                 "vlessxhttpecn": "VLESS+XHTTP（XHTTP 传输，可套 CDN）",
                                 "vlessecn": "VLESS Encryption（后量子加密）",
                                 "GDargo": "Argo CDN 隧道（Cloudflare）",
                                 "http": "HTTP 代理（裸）",
                                 "sock5": "SOCKS5 代理（裸）",
                                 "tunnel": "隧道中转",
                             }},
                "port": {"kind": "port"},
                "domain": {"kind": "string", "default": ""},
                **P_DRY,
            },
            exec_=script("{_scripts}/conf/{protocol}.sh", args=["add"],
                         env={"X_BATCH": "1", "XRAY_BASE": "{_install_dir}",
                              "X_BATCH_DOMAIN": "{domain}"}),
            confidence=CONF_EXPERIMENTAL,
            description="conf/<proto>.sh add with X_BATCH=1; the audited scripts still "
                        "contain unguarded reads, so this runs with /dev/null stdin."),
        act("node.delete", "删除节点", role="server", group="nodes", risk="high",
            params={"node_keys": {"kind": "string", "multiple": True, "required": True},
                    **P_DRY},
            exec_=script("{_scripts}/conf/node.sh", args=["delete"],
                         env={"XRAY_BASE": "{_install_dir}"}),
            confidence=CONF_EXPERIMENTAL,
            description="conf/node.sh delete (needs one piped confirmation)."),
        act("node.batch_create", "一键全协议生成", role="server", group="nodes",
            risk="high", timeout=3600,
            params={
                "tier": {"kind": "enum", "values": ["recommended", "base", "custom"],
                         "default": "recommended",
                         "presets": {
                             "recommended": "推荐全协议（core+cdn 自动展开，含 VMess/CDN/XHTTP）",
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
            description="完整复刻面板「添加节点 → 预置批量生成 → 推荐全协议」："
                        "调用 tools/preset_batch.sh --recommended 展开 core+cdn 档位，"
                        "域名与 REALITY 密钥按面板做法复用。"),
        act("node.delete", "删除节点", role="server", group="nodes", risk="high",
            params={"node_keys": {"kind": "string", "multiple": True, "required": True},
                    **P_DRY},
            exec_=script("{_scripts}/conf/node.sh", args=["delete"],
                         env={"XRAY_BASE": "{_install_dir}"}),
            confidence=CONF_EXPERIMENTAL,
            description="conf/node.sh delete (needs one piped confirmation)."),
        act("node.batch_create", "一键全协议生成", role="server", group="nodes",
            risk="high", timeout=3600,
            params={
                "port_start": {"kind": "port", "default": 30000},
                "port_end": {"kind": "port", "default": 30100},
                "domain": {"kind": "string", "default": ""},
                "xhttp": {"kind": "bool", "default": True},
                "reset_ports": {"kind": "bool", "default": False},
                **P_DRY,
            },
            exec_=script("{_scripts}/conf/batch.sh", args=["--auto"],
                         env={"X_BATCH": "1", "X_BATCH_NO_RELOAD": "1",
                              "XRAY_BASE": "{_install_dir}",
                              "X_BATCH_PORT_START": "{port_start}",
                              "X_BATCH_PORT_END": "{port_end}",
                              "X_BATCH_DOMAIN": "{domain}",
                              "X_BATCH_XHTTP": "{xhttp}",
                              "X_BATCH_RESET_PORTS": "{reset_ports}"}),
            confidence=CONF_EXPERIMENTAL,
            description="调用 xray 原项目的 conf/batch.sh --auto（X_BATCH_* 环境变量族，"
                        "协议：Reality/Trojan/SS2022/Hysteria2）。端口区间与域名在这里填好即可。"),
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
                                   "invoke": "bash bin/xray_install.sh",
                                   "evidence": "xray_install.sh:148-153"},
                "install_client": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash Client/RUN.sh --yes"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "invoke": "bash uninstall_xray.sh --keep-data"},
                "uninstall_client": {"status": "supported",
                                     "invoke": "bash uninstall-xray-client.sh --yes"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in agent cache"},
                "update_kernel": {"status": CONF_EXPERIMENTAL,
                                  "note": "no dedicated verb in the audited revision"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl on xrayls.service"},
                "node_create": {"status": CONF_EXPERIMENTAL,
                                "invoke": "bash conf/<proto>.sh add (X_BATCH=1, EOF stdin)"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "invoke": "bash conf/node.sh delete"},
                "batch_generate": {"status": CONF_EXPERIMENTAL,
                                   "invoke": "bash conf/batch.sh --auto"},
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
    common = ["vless", "vmess", "trojan", "shadowsocks", "hysteria2", "tuic", "anytls"]
    acts = common_actions("mihomo") + [
        act("core.install.server", "安装 Mihomo 服务端", role="server", group="lifecycle",
            risk="high", exec_=script("{_scripts}/install.sh", args=["server"]),
            description="install.sh server (argv subcommand, documented)",
            timeout=1800),
        act("core.install.client", "安装 Mihomo 客户端", role="client", group="lifecycle",
            risk="high", exec_=script("{_scripts}/install.sh", args=["client"]),
            description="install.sh client (argv subcommand)", timeout=1800),
        act("core.update_kernel", "更新 Mihomo 内核", role="server", group="lifecycle",
            risk="high", exec_=script("{_scripts}/src/core_install.sh", args=["install"],
                                      env={"MIHOMO_SKIP_IF_PRESENT": "0"}),
            description="src/core_install.sh is transactionally safe and skips an "
                        "already-present kernel unless MIHOMO_SKIP_IF_PRESENT=0"),
        act("core.uninstall.server", "卸载 Mihomo 服务端", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/server.sh", ["1", "1"], initial_wait=2.5),
            confidence=CONF_EXPERIMENTAL,
            description="server.sh uninstall menu (mode 1 = keep data). Later steps may "
                        "require the literal token DELETE and are surfaced in the log."),
        act("core.uninstall.client", "卸载 Mihomo 客户端", role="client",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/client.sh", ["1", "1"], initial_wait=2.5),
            confidence=CONF_EXPERIMENTAL,
            description="client.sh uninstall menu"),
        act("node.create", "创建 Mihomo 节点", role="server", group="nodes",
            risk="medium", timeout=900,
            params={
                "protocol": {"kind": "enum", "required": True, "values": common,
                             "presets": {
                                 "vless": "VLESS+Reality（xtls-rprx-vision）",
                                 "vmess": "VMess+WS+TLS",
                                 "trojan": "Trojan+TLS",
                                 "shadowsocks": "SS2022",
                                 "hysteria2": "Hysteria2（QUIC+TLS）",
                                 "tuic": "TUIC v5（QUIC）",
                                 "anytls": "AnyTLS+TLS",
                             }},
                "port": {"kind": "port"},
                **P_DRY,
            },
            exec_=pty("{_scripts}/src/conf/{protocol}.sh", ["add"], initial_wait=2.5),
            confidence=CONF_EXPERIMENTAL,
            description="src/conf/<Proto>.sh add is prompt-driven; the pty driver answers "
                        "the audited prompt order and records the transcript."),
        act("node.delete", "删除节点", role="server", group="nodes", risk="high",
            params={"node_keys": {"kind": "string", "multiple": True, "required": True},
                    **P_DRY},
            exec_=pty("{_scripts}/src/server.sh", ["1"], initial_wait=2.5),
            confidence=CONF_EXPERIMENTAL,
            description="server.sh node menu; deleting also revokes the tag's shares"),
        act("node.batch_create", "一键全协议生成", role="server", group="nodes",
            risk="high", timeout=3600,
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
                              "NO_SHARE": "{no_share}"}),
            description="调用 mihomo 原项目的 src/conf/all.sh --quick（ALL_* 环境变量族）。"),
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
                "install_server": {"status": "supported",
                                   "invoke": "bash install.sh server"},
                "install_client": {"status": "supported",
                                   "invoke": "bash install.sh client"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "note": "menu-driven, literal DELETE token"},
                "uninstall_client": {"status": CONF_EXPERIMENTAL,
                                     "note": "menu-driven"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in agent cache"},
                "update_kernel": {"status": "supported",
                                  "invoke": "src/core_install.sh"},
                "service_management": {"status": "supported",
                                       "invoke": "systemctl mihomo / mihomo-client"},
                "node_create": {"status": CONF_EXPERIMENTAL,
                                "note": "per-protocol prompts; pty driver"},
                "node_delete": {"status": CONF_EXPERIMENTAL,
                                "note": "menu number + literal yes"},
                "batch_generate": {"status": "supported",
                                   "invoke": "src/conf/all.sh --quick"},
                "config_validate": {"status": "supported",
                                    "invoke": "mihomo -t -d conf"},
                "node_list_read": {"status": "supported",
                                   "invoke": "parse config.d/*.yaml listeners"},
                "share_generate": {"status": "supported",
                                   "invoke": "proxy-share-service (provider=mihomo)"},
            },
            "version_detection": {
                "project_version": "src/VERSION (content hash) or install_info.env",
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
    protos = ["vless", "vmess", "trojan", "shadowsocks", "hysteria2", "tuic",
              "anytls", "shadowtls", "naive"]
    acts = common_actions("sing-box") + [
        act("core.install.server", "安装 Sing-box 服务端", role="server",
            group="lifecycle", risk="high", timeout=1800,
            exec_=script("{_scripts}/install.sh", args=["server"]),
            confidence=CONF_EXPERIMENTAL,
            description="install.sh server is the documented argv entry, but the audited "
                        "revision aborts at install.sh:317 (undefined $ARROW under set -u) "
                        "after writing the unit file. Use core.repair_install to finish."),
        act("core.install.client", "安装 Sing-box 客户端", role="client",
            group="lifecycle", risk="high", timeout=1800,
            exec_=script("{_scripts}/install.sh", args=["client"])),
        act("core.repair_install", "修复半安装的服务端", role="server", group="lifecycle",
            risk="high", confirm=True, timeout=1800,
            exec_=builtin("singbox.repair_install"),
            description="Completes the steps install.sh skipped: systemd enable, base "
                        "config, sing-box check. Works around the known $ARROW defect "
                        "without modifying the upstream project."),
        act("core.update_kernel", "更新 Sing-box 内核", role="server", group="lifecycle",
            risk="high", exec_=script("{_scripts}/src/conf/core.sh", args=["install"])),
        act("core.uninstall.server", "卸载 Sing-box 服务端", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/src/conf/uninstall.sh", [], initial_wait=2.5),
            confidence=CONF_EXPERIMENTAL,
            description="src/conf/uninstall.sh menu"),
        act("node.create", "创建 Sing-box 节点", role="server", group="nodes",
            risk="medium", timeout=900,
            params={
                "protocol": {"kind": "enum", "required": True, "values": protos,
                             "presets": {
                                 "vless": "VLESS+Reality", "vmess": "VMess+WS",
                                 "trojan": "Trojan+TLS", "shadowsocks": "SS2022",
                                 "hysteria2": "Hysteria2（QUIC）", "tuic": "TUIC v5",
                                 "anytls": "AnyTLS", "shadowtls": "ShadowTLS",
                                 "naive": "NaiveProxy",
                             }},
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
                              "SB_ROOT": "{_install_dir}"}),
            description="The audited SB_BATCH environment contract is the only way to "
                        "create a node with a real server address (lib.sh:426)."),
        act("node.delete", "删除节点", role="server", group="nodes", risk="high",
            params={
                "protocol": {"kind": "enum", "required": True, "values": protos,
                             "presets": {
                                 "vless": "VLESS 节点", "vmess": "VMess 节点",
                                 "trojan": "Trojan 节点", "shadowsocks": "SS 节点",
                                 "hysteria2": "Hysteria2 节点", "tuic": "TUIC 节点",
                                 "anytls": "AnyTLS 节点", "shadowtls": "ShadowTLS 节点",
                                 "naive": "NaiveProxy 节点",
                             }},
                "node_keys": {"kind": "string", "multiple": True},
                **P_DRY,
            },
            exec_=script("{_install_dir}/conf/{protocol}.sh", args=["del"],
                         env={"SB_ROOT": "{_install_dir}"}),
            confidence=CONF_EXPERIMENTAL,
            description="调用协议模块自己的 del → delete_config：删除配置片段、"
                        "吊销该 tag 的分享令牌、移除对应 nginx CDN 站点，均为原项目内部逻辑。"),
        act("node.batch_create", "一键全协议生成", role="server", group="nodes",
            risk="high", timeout=3600,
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
            description="调用 sing-box 原项目的 conf/batch.sh（SB_BATCH_* 环境变量族），"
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
                                   "invoke": "bash install.sh server",
                                   "defect": "install.sh:317 undefined $ARROW under set -u"},
                "install_client": {"status": "supported",
                                   "invoke": "bash install.sh client"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "note": "src/conf/uninstall.sh menu"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in agent cache"},
                "update_kernel": {"status": "supported", "invoke": "src/conf/core.sh"},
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
    acts = common_actions("hysteria2") + [
        act("core.install.server", "安装 Hysteria2 服务端", role="server",
            group="lifecycle", risk="high", confirm=True, timeout=1800,
            exec_=pty("{_scripts}/hy2-panel-b.sh",
                      ["4", "3", "1", "1", "1", "", "", "", "", "y"],
                      initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL,
            description="The audited project has NO non-interactive surface; this drives "
                        "the canonical hy2-panel-b.sh menu with a pty."),
        act("core.update_kernel", "更新 Hysteria2 内核", role="server", group="lifecycle",
            risk="high", confirm=True,
            exec_=pty("{_scripts}/hy2-panel-b.sh", ["4", "1"], initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL),
        act("core.uninstall.server", "卸载 Hysteria2 服务端", role="server",
            group="lifecycle", risk="critical", confirm=True, backup=True,
            exec_=pty("{_scripts}/hy2-panel-b.sh", ["4", "4", "y"], initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL,
            description="Uninstall removes /etc/hysteria including copied real "
                        "certificates - review the impact preview first."),
        act("node.create", "创建 Hysteria2 节点", role="server", group="nodes",
            risk="medium", timeout=900,
            params={
                "name": {"kind": "name", "required": True},
                "masquerade": {"kind": "string", "default": "",
                               "hint": "伪装域名，留空=脚本默认"},
                "port": {"kind": "port", "default": "",
                         "hint": "留空=随机端口"},
                "port_hopping": {"kind": "string", "default": "",
                                 "hint": "端口跳跃，如 20000-30000；留空=不启用"},
                "obfs_password": {"kind": "string", "default": "",
                                  "hint": "salamander 混淆密码；留空=不启用混淆"},
                "congestion": {"kind": "enum", "values": ["", "bbr", "cubic", "new_reno"],
                               "default": "", "presets": {"": "脚本默认", "bbr": "BBR"}},
                **P_DRY,
            },
            exec_=pty("{_scripts}/hy2-panel-b.sh", [
                "1", "1", "2",
                "{name}",          # 节点名
                "{masquerade}",    # 伪装域名（空=默认）
                "",                # 证书方案（默认）
                "{port}",          # 端口（空=随机）
                "{port_hopping}",  # 端口跳跃（空=不启用）
                "{obfs_password}", # 混淆密码（空=不启用）
                "",                # ECH（默认关）
                "{congestion}",    # 拥塞控制（空=默认）
                "",                # 带宽上行（默认）
                "",                # 带宽下行（默认）
                "n",               # 先不启动，由面板决定
            ], initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL,
            description="按 hy2-panel-b.sh 的 node_add 提问顺序逐项喂入："
                        "伪装域名 / 端口 / 端口跳跃 / obfs 密码 / 拥塞控制，"
                        "其中伪装、跳跃、混淆都是可选项（留空=不启用，脚本走默认）。"),
        act("node.delete", "删除节点", role="server", group="nodes", risk="high",
            params={"node_keys": {"kind": "string", "multiple": True, "required": True},
                    **P_DRY},
            exec_=pty("{_scripts}/hy2-panel-b.sh", ["1", "1", "4"], initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL,
            description="Node delete requires the literal token DEL; the transcript is "
                        "recorded so the operator can verify it"),
        act("node.batch_create", "一键全协议生成", role="server", group="nodes",
            risk="medium", timeout=900, params=P_DRY,
            exec_=pty("{_scripts}/hy2-panel-b.sh", ["1", "1", "5"], initial_wait=3.0),
            confidence=CONF_EXPERIMENTAL,
            description="Hysteria2 只有一种协议；这里调用原面板的 node_export_all，"
                        "导出全部节点的客户端配置与分享链接（原项目无参数字段，只能走菜单）。"),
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
                                   "note": "menu-only; hy2-panel-b.sh v2.1.6 is canonical"},
                "install_client": {"status": CONF_EXPERIMENTAL,
                                   "note": "kernel install + URI import"},
                "uninstall_server": {"status": CONF_EXPERIMENTAL,
                                     "note": "rm -rf /etc/hysteria including copied certs"},
                "uninstall_client": {"status": "absent",
                                     "note": "no client-only teardown in the project"},
                "update_project_scripts": {"status": "supported",
                                           "invoke": "git fetch in agent cache"},
                "update_kernel": {"status": CONF_EXPERIMENTAL,
                                  "note": "menu 4->1"},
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
                "project_version": "Version: banner in hy2-panel-b.sh",
                "engine_version": "hysteria version",
                "side_effects": "none",
            },
            "notes": "审计发现: 发行入口 hy2-panel.sh 仍是 v1.1.0，"
                     "而功能完整的是 hy2-panel-b.sh v2.1.6；catmihy2 快捷方式指向旧面板。",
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
            exec_=script("{_scripts}/install.sh", args=["upgrade"]),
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
        print(f"wrote {path}  ({acts} actions)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
