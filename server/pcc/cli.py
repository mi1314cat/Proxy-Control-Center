#!/usr/bin/env python3
"""PCC 独立终端入口（不依赖 Web UI）。

与 Web 共用同一套底层实现：

* 内核：``kernel_install`` / ``kernel_upgrade`` / ``uninstall``
* 节点：``node_schema`` / ``node_run`` / ``services.nodes``（Web 创建共用）
* 分享：``builtins`` Share-Service 适配 + ``node_shares`` / ``node_client``
* 订阅：``SubscriptionManager`` + ``api_sub_admin`` 的公开地址解析
* 验收：``readers`` / ``kernelcli`` 只读探测

输出契约：

* ``--json``：stdout **只有一行** JSON 信封；日志/警告全部到 stderr；
* 退出码：0 OK / 1 INTERNAL / 2 INVALID_ARGUMENT / 3 UNSUPPORTED /
  4 NOT_FOUND / 5 CONFLICT / 6 PERMISSION_DENIED / 7 DEPENDENCY_MISSING /
  8 TIMEOUT / 9 NEED_MANUAL；
* CLI 默认禁用 PTY，只有显式 ``--allow-pty`` 才允许安装脚本回退交互菜单；
* 破坏性操作必须 ``--yes`` 或 ``--confirm <token>``；永久分享/订阅默认禁止，
  订阅永久/不限次必须 ``--permanent --yes``；
* 默认不打印 token/密码/私钥；创建分享/订阅要展示链接必须显式 ``--show-link``，
  节点创建回执里的客户端凭据默认省略（``--show-client`` 才输出）。

注意：``pcc status/verify/list/logs`` 使用只读上下文（SQLite mode=ro，不建目录、
不写库）。写命令需要 root（文件系统/服务操作），非 root 返回 6。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time

# 让 `python3 server/pcc/cli.py` 与安装后的 `/opt/.../server/pcc/cli.py` 都能
# `import pcc`：父目录 server/ 才是包根。
_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # noqa: D401
        raise _UsageError(message)


def _read_env_value(path: str, key: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    v = v.strip()
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                        v = v[1:-1]
                    return v
    except OSError:
        pass
    return ""


_GLOBAL_BOOL = {"--json", "--yes", "--dry-run", "--allow-pty", "--quiet",
                "--no-color"}
_GLOBAL_VALUE = {"--role", "--env-file", "--confirm", "--timeout"}


def _scan_globals(argv: list[str]):
    """在 argparse/import config 之前提取全局参数：--role/--env-file 必须先于 import。"""
    g = {"json": False, "yes": False, "dry_run": False, "allow_pty": False,
         "quiet": False, "no_color": False, "role": "", "env_file": "",
         "confirm": "", "timeout": 1800.0}
    rest: list[str] = []
    err = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            rest.extend(argv[i:])
            break
        if a in _GLOBAL_BOOL:
            g[{"--json": "json", "--yes": "yes", "--dry-run": "dry_run",
               "--allow-pty": "allow_pty", "--quiet": "quiet",
               "--no-color": "no_color"}[a]] = True
            i += 1
            continue
        key = None
        val = None
        for flag in _GLOBAL_VALUE:
            if a == flag:
                if i + 1 >= len(argv):
                    err = f"{flag} 需要一个参数"
                else:
                    key, val = flag, argv[i + 1]
                    i += 2
                break
            if a.startswith(flag + "="):
                key, val = flag, a.split("=", 1)[1]
                i += 1
                break
        if key is None:
            rest.append(a)
            i += 1
            continue
        if key == "--role":
            if val not in ("server", "client"):
                err = "--role 只接受 server 或 client"
            else:
                g["role"] = val
        elif key == "--env-file":
            g["env_file"] = val
        elif key == "--confirm":
            g["confirm"] = val
        elif key == "--timeout":
            try:
                g["timeout"] = float(val)
                if g["timeout"] <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                err = "--timeout 必须是正数（秒）"
    return g, rest, err


def _bootstrap_env(g: dict) -> None:
    """在 import pcc.config 之前固定角色/环境文件。"""
    env_file = g.get("env_file") or ""
    if env_file:
        os.environ["PCC_ENV_FILE"] = env_file
    role = g.get("role") or ""
    if role:
        os.environ["PCC_ROLE"] = role
    elif not os.environ.get("PCC_ROLE") and env_file:
        val = _read_env_value(env_file, "PCC_ROLE")
        if val:
            os.environ["PCC_ROLE"] = val
    elif not os.environ.get("PCC_ROLE"):
        # 让 pcc 直接运行（不经 wrapper）时也能从默认 server.env/client.env 推断：
        # 仅当用户显式传了 env-file 才读；默认路径由 wrapper 负责。
        pass


def _role_env() -> str:
    return (os.environ.get("PCC_ROLE") or "").strip().lower()


def _installer_path() -> str:
    env = (os.environ.get("PCC_INSTALL_SH") or "").strip()
    if env and os.path.isfile(env):
        return env
    candidates = []
    try:
        from pcc.config import CONFIG
        candidates.append(os.path.join(CONFIG.install_root, "install.sh"))
    except Exception:  # noqa: BLE001
        pass
    candidates += [
        "/opt/proxy-control-center/install.sh",
        "/opt/proxy-control-center-client/install.sh",
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "install.sh"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return ""


def _require_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() != 0 and os.environ.get(
            "PCC_CLI_ALLOW_NONROOT") != "1":
        from pcc.services.errors import ServiceError
        raise ServiceError(
            "PERMISSION_DENIED",
            "该写操作需要 root（内核/节点/分享/订阅会改本机服务与配置）；"
            "只读命令（status/verify/list）不需要 root", exit_code=6)


def _cmd_timeout(ns) -> float:
    return float(getattr(ns, "timeout", 1800.0) or 1800.0)


def _sanitize_log_text(text: str, lines: int | None = None) -> str:
    from pcc.services.errors import sanitize_text
    out = sanitize_text(str(text or ""))
    if lines and int(lines) > 0:
        parts = out.splitlines()
        out = "\n".join(parts[-int(lines):])
    return out


# --------------------------------------------------------------------------- human output
def _human(data, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(data, dict):
        lines = []
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                if not v:
                    lines.append(f"{pad}{k}: {'{}' if isinstance(v, dict) else '[]'}")
                else:
                    lines.append(f"{pad}{k}:")
                    lines.append(_human(v, indent + 2))
            else:
                lines.append(f"{pad}{k}: {v}")
        return "\n".join(lines)
    if isinstance(data, list):
        lines = []
        for item in data:
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}-")
                lines.append(_human(item, indent + 2))
            else:
                lines.append(f"{pad}- {item}")
        return "\n".join(lines)
    return f"{pad}{data}"


def _emit_success(ns, g, data, code: int = 0, message: str = "") -> int:
    meta = {
        "schema": 1,
        "command": "pcc " + str(getattr(ns, "_cmd", "") or "").strip(),
        "role": _role_env(),
        "duration_ms": int((time.time() - getattr(ns, "_started", time.time())) * 1000),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        from pcc import version
        info = version.build_info()
        meta.update({"version": info.get("version"), "commit": info.get("commit"),
                     "release": info.get("release"), "pin": info.get("pin")})
    except Exception:  # noqa: BLE001
        pass
    if g.get("json"):
        code_name = "OK"
        if code != 0:
            if getattr(ns, "_cmd", "") == "verify" and code == 1:
                code_name = "VERIFY_FAILED"
            else:
                code_name = "ERROR"
        env = {"ok": code == 0, "code": code_name,
               "message": message or "", "data": data, "meta": meta}
        sys.stdout.write(json.dumps(env, ensure_ascii=False, separators=(",", ":")) + "\n")
    else:
        if data is not None and data != {}:
            sys.stdout.write(_human(data) + "\n")
        if message:
            sys.stdout.write(message + "\n")
    return code


def _emit_error(g, err, ns=None) -> int:
    from pcc.services.errors import sanitize_text
    meta = {
        "schema": 1,
        "command": "pcc " + str(getattr(ns, "_cmd", "") or "").strip()
        if ns is not None else "pcc",
        "role": _role_env(),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        from pcc import version
        info = version.build_info()
        meta.update({"version": info.get("version"), "commit": info.get("commit"),
                     "release": info.get("release"), "pin": info.get("pin")})
    except Exception:  # noqa: BLE001
        pass
    msg = sanitize_text(getattr(err, "message", "") or str(err))
    data = getattr(err, "data", None)
    if not isinstance(data, dict):
        data = {}
    if g.get("json"):
        env = {"ok": False, "code": getattr(err, "code", "INTERNAL"),
               "message": msg, "data": data, "meta": meta}
        sys.stdout.write(json.dumps(env, ensure_ascii=False, separators=(",", ":")) + "\n")
    else:
        sys.stderr.write(f"[pcc] {getattr(err, 'code', 'ERROR')}: {msg}\n")
    return int(getattr(err, "exit_code", 1) or 1)


# --------------------------------------------------------------------------- parser
def _build_parser() -> _Parser:
    parser = _Parser(
        prog="pcc",
        description="PCC 终端入口（无需 Web UI；与 Web 共用同一套服务层）",
        epilog="全局参数（可放在命令前/后）：--json 单行 JSON 到 stdout；"
               "--role server|client；--env-file PATH；--yes / --confirm TOKEN；"
               "--dry-run；--allow-pty（默认禁用）；--timeout SEC；--quiet。\n"
               "退出码：0 OK / 1 INTERNAL / 2 参数或确认 / 3 不支持 / 4 不存在 / "
               "5 冲突 / 6 权限 / 7 缺依赖 / 8 超时 / 9 需人工。"
               " --json 时 stdout 只有一行 JSON，日志全部走 stderr。",
        add_help=True,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("version", help="显示 pcc 版本/发布 pin/commit")
    p.set_defaults(_cmd="version", _handler=_cmd_version)

    up = sub.add_parser("unified", help="统一管理（与 Web「统一管理」页同一核心）：projects/matrix/four/integration")
    usub = up.add_subparsers(dest="unified_command", required=True)
    p = usub.add_parser("projects", help="七个项目适配层清单")
    p.set_defaults(_cmd="unified projects", _handler=_cmd_unified)
    p = usub.add_parser("matrix", help="ARGO x 内核协议矩阵")
    p.set_defaults(_cmd="unified matrix", _handler=_cmd_unified)
    p = usub.add_parser("four", help="四合一编排预览（dry-run）")
    p.add_argument("--flow", default="full", choices=("install", "share", "import", "full"))
    p.add_argument("--kernels", default="", help="逗号分隔，默认四内核")
    p.set_defaults(_cmd="unified four", _handler=_cmd_unified)
    p = usub.add_parser("integration", help="外部服务接入状态（电报等预留）")
    p.add_argument("--service", default="telegram")
    p.set_defaults(_cmd="unified integration", _handler=_cmd_unified)

    p = sub.add_parser("status", help="只读状态（角色/内核/节点/订阅/headless）")
    p.set_defaults(_cmd="status", _handler=_cmd_status)

    p = sub.add_parser("verify", help="只读验收（不写库、不修复）")
    p.add_argument("--scope", default="all",
                   help="all / pcc / kernels / share / subscriptions / nodes / argo（逗号可多选）")
    p.add_argument("--deep", action="store_true", help="附加 kctl 能力/安装根深探")
    p.set_defaults(_cmd="verify", _handler=_cmd_verify)

    p = sub.add_parser("logs", help="查看日志（任务日志或 pcc 服务 journal）")
    p.add_argument("--source", choices=("pcc", "task", "kernel"), default="")
    p.add_argument("--task", default="", help="任务/运行 id（读 task_logs）")
    p.add_argument("--run", default="", help="安装/建节点 run id（同 --task）")
    p.add_argument("--kernel", default="", help="按内核过滤内核任务日志")
    p.add_argument("-n", "--lines", type=int, default=200, help="最多行数")
    p.set_defaults(_cmd="logs", _handler=_cmd_logs)

    p = sub.add_parser("install", help="安装/修复 PCC 本体（可选 --no-web headless）")
    p.add_argument("--no-web", action="store_true",
                   help="跳过 Web UI 静态产物（API 与 /sub 仍由 pcc-server 提供）")
    p.add_argument("--bind", default="")
    p.add_argument("--allow-public", action="store_true")
    p.add_argument("--port", default="")
    p.add_argument("--base-path", default="")
    p.add_argument("--public-url", default="")
    p.add_argument("--admin-user", default="")
    p.add_argument("--admin-pass-stdin", action="store_true")
    p.add_argument("--tag", default="")
    p.add_argument("--src", default="")
    p.add_argument("--force-role-switch", action="store_true")
    p.add_argument("--self-signed", action="store_true")
    p.add_argument("--tls-existing", action="store_true")
    p.add_argument("--cert", default="")
    p.add_argument("--key", default="")
    p.set_defaults(_cmd="install", _handler=_cmd_install)

    p = sub.add_parser("update", help="更新 PCC 本体（install.sh --mode update）")
    p.add_argument("--no-web", action="store_true")
    p.set_defaults(_cmd="update", _handler=_cmd_update)

    # ---- kernel
    kp = sub.add_parser("kernel", help="内核：list/status/install/update/uninstall")
    ksub = kp.add_subparsers(dest="kernel_command", required=True)
    p = ksub.add_parser("list", help="四内核已安装/健康/kctl 清单")
    p.set_defaults(_cmd="kernel list", _handler=_cmd_kernel_list)
    p = ksub.add_parser("status", help="内核安装计划/能力/探测状态")
    p.add_argument("--kernel", default="", help="xray / mihomo / sing-box / hysteria2")
    p.set_defaults(_cmd="kernel status", _handler=_cmd_kernel_status)
    p = ksub.add_parser("install", help="非交互安装内核（默认禁 PTY）")
    p.add_argument("--kernel", required=True,
                   help="xray / mihomo / sing-box / hysteria2 / all（四内核顺序安装）")
    p.set_defaults(_cmd="kernel install", _handler=_cmd_kernel_install)
    p = ksub.add_parser("update", help="更新内核（kctl server upgrade）")
    p.add_argument("--kernel", required=True, help="内核名或 all")
    p.add_argument("--to", default="", help="目标版本（默认 latest）")
    p.add_argument("--allow-downgrade", action="store_true")
    p.add_argument("--reinstall", action="store_true")
    p.add_argument("--from-file", default="")
    p.add_argument("--sha256", default="")
    p.add_argument("--check", action="store_true", help="只读预览，不升级")
    p.set_defaults(_cmd="kernel update", _handler=_cmd_kernel_update)
    p = ksub.add_parser("uninstall", help="卸载单个内核（需 --yes）")
    p.add_argument("--kernel", required=True)
    p.set_defaults(_cmd="kernel uninstall", _handler=_cmd_kernel_uninstall)

    # ---- node
    np = sub.add_parser("node", help="节点：list/schema/create/delete")
    nsub = np.add_subparsers(dest="node_command", required=True)
    p = nsub.add_parser("list", help="节点台账（只读）")
    p.add_argument("--kernel", default="")
    p.set_defaults(_cmd="node list", _handler=_cmd_node_list)
    p = nsub.add_parser("schema", help="内核自报的建节点字段表（只读）")
    p.add_argument("--kernel", required=True)
    p.add_argument("--proto", default="")
    p.add_argument("--refresh", action="store_true")
    p.set_defaults(_cmd="node schema", _handler=_cmd_node_schema)
    p = nsub.add_parser("create", help="按内核字段表建节点（与 Web 同一实现）")
    p.add_argument("--kernel", required=True)
    p.add_argument("--proto", required=True)
    p.add_argument("--param", action="append", default=[],
                   help="k=v（可重复）；值按 JSON 解析，解析不了按字符串")
    p.add_argument("--params-json", default="", help="JSON 对象或 @文件")
    p.add_argument("--preset", default="", help="字段表里的单节点预置 id")
    p.add_argument("--attach-argo", action="store_true", help="建完顺带挂隧道")
    p.add_argument("--argo-host", "--host", dest="argo_host", default="",
                   help="挂隧道/选已有 Argo 隧道用的域名（host）")
    p.add_argument("--argo-tunnel", "--tunnel", dest="argo_tunnel",
                   default="", help="已有隧道名（默认 default）")
    p.add_argument("--cdn", default="",
                   choices=["none", "auto", "nginx", "argo"],
                   help="节点入口 CDN 模式：none 直连 / argo 挂已有 Argo 隧道（需 --host）/ "
                        "auto 只读探测（优先已有运行中 Argo）/ nginx 明确不支持")
    p.add_argument("--cdn-fallback", default="",
                   choices=["fail", "skip"],
                   help="CDN 未就绪时：fail 拒绝（默认）/ skip 节点照建但标记 degraded=true")
    p.add_argument("--create-tunnel", action="store_true",
                   help="显式允许自动建 Argo 隧道（本版本未实现，会明确拒绝；请先在面板/Argo 侧建好隧道）")
    p.add_argument("--show-client", action="store_true",
                   help="输出节点客户端配置（含凭据；默认省略）")
    p.set_defaults(_cmd="node create", _handler=_cmd_node_create)
    p = nsub.add_parser("delete", help="删除节点（需 --yes 或 --confirm node.delete）")
    p.add_argument("--kernel", default="")
    p.add_argument("--id", default="")
    p.add_argument("--name", default="")
    p.add_argument("--if-exists", action="store_true")
    p.set_defaults(_cmd="node delete", _handler=_cmd_node_delete)

    # ---- share
    sp = sub.add_parser("share", help="分享：list/create/delete")
    ssub = sp.add_subparsers(dest="share_command", required=True)
    p = ssub.add_parser("list", help="列出分享（默认仅 PCC 所有者、token 脱敏）")
    p.add_argument("--provider", default="")
    p.add_argument("--all-owners", action="store_true", help="同时列出内核创建的分享")
    p.add_argument("--show-tokens", action="store_true",
                   help="显示完整 token/URL（敏感；默认脱敏）")
    p.set_defaults(_cmd="share list", _handler=_cmd_share_list)
    p = ssub.add_parser("create", help="创建分享（默认 TTL 24h / 1 次；不可永久）")
    p.add_argument("--kernel", default="")
    p.add_argument("--node", default="", help="单节点名")
    p.add_argument("--node-id", default="")
    p.add_argument("--all", action="store_true", help="该内核全部节点聚合")
    p.add_argument("--channel", default="", help="订阅通道（如 mihomo-all）")
    p.add_argument("--formats", default="", help="native,mihomo（默认两者）")
    p.add_argument("--ttl-hours", default=None)
    p.add_argument("--max-uses", default=None)
    p.add_argument("--show-link", action="store_true",
                   help="创建回执里一次性显示完整分享链接（含 token；默认脱敏）。"
                        "现存分享可用 share list --show-tokens 查看完整 token")
    p.set_defaults(_cmd="share create", _handler=_cmd_share_create)
    p = ssub.add_parser("delete", help="删除分享（需 --yes）")
    p.add_argument("--token", required=True)
    p.add_argument("--provider", default="")
    p.set_defaults(_cmd="share delete", _handler=_cmd_share_delete)

    # ---- subscribe
    bp = sub.add_parser("subscribe", help="订阅：list/create（Server 角色）")
    bsub = bp.add_subparsers(dest="subscribe_command", required=True)
    p = bsub.add_parser("list", help="列出订阅（默认只显示 token_hint）")
    p.set_defaults(_cmd="subscribe list", _handler=_cmd_subscribe_list)
    p = bsub.add_parser("create", help="创建四合一订阅（默认 30 天 / 20 次）")
    p.add_argument("--label", default="")
    p.add_argument("--channels", default="", help="逗号分隔通道；默认四内核")
    p.add_argument("--ttl-days", default=None, help="正数天数；默认 30；0/负数会被拒绝")
    p.add_argument("--max-syncs", default=None, help="正整数次数；默认 20；0/负数会被拒绝")
    p.add_argument("--permanent", action="store_true",
                   help="永久/不限次（必须同时 --yes，显式风险确认）")
    p.add_argument("--base-url", default="", help="对外基础地址覆盖")
    p.add_argument("--show-link", action="store_true",
                   help="创建回执里一次性显示完整订阅链接（含 token；默认脱敏）。"
                        "token 不落库明文、列表只给 hint，创建时请自行保存或复制")
    p.set_defaults(_cmd="subscribe create", _handler=_cmd_subscribe_create)

    return parser


# --------------------------------------------------------------------------- handlers
def _ctx(g, *, read_only: bool):
    from pcc.services.context import open_ctx
    return open_ctx(read_only=read_only, quiet=True, announce=False)


def _redirect(g):
    if g.get("json") or g.get("quiet"):
        return contextlib.redirect_stdout(sys.stderr)
    return contextlib.nullcontext()


def _cmd_version(ns, g):
    from pcc import version
    info = version.build_info()
    data = dict(info)
    data["name"] = "pcc"
    try:
        from pcc import role
        data["role"] = role.current()
    except Exception:  # noqa: BLE001
        data["role"] = _role_env() or "unset"
    return data, 0


def _cmd_unified(ns, g):
    """终端面板与 Web「统一管理」页同一核心：adapter/argo_matrix/four_in_one。"""
    from pcc import adapter, argo_matrix, four_in_one, integrations
    cmd = getattr(ns, "unified_command", "")
    if cmd == "projects":
        return adapter.describe_all(), 0
    if cmd == "matrix":
        return argo_matrix.matrix(), 0
    if cmd == "four":
        kernels = [k for k in (ns.kernels or "").split(",") if k] or None
        data = four_in_one.plan(ns.flow, kernels)
        return data, 0 if data.get("ok") else 2
    if cmd == "integration":
        data = integrations.status(ns.service)
        return data, 0 if data.get("ok") else 2
    return {"ok": False, "reason": f"未知 unified 子命令 {cmd}"}, 2


def _cmd_status(ns, g):
    from pcc.services import verify as vf
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        data = vf.status(ctx)
    return data, 0


def _cmd_verify(ns, g):
    from pcc.services import verify as vf
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        data = vf.verify(ctx, scope=ns.scope, deep=bool(ns.deep))
    return data, 0 if data.get("ok") else 1


def _cmd_logs(ns, g):
    src = ns.source or ""
    task_id = ns.task or ns.run
    if not src:
        src = "task" if task_id else "pcc"
    if src in ("task", "kernel"):
        if not task_id:
            from pcc.services.errors import ServiceError
            raise ServiceError("INVALID_ARGUMENT",
                               "logs --source task/kernel 需要 --task <任务id>",
                               exit_code=2)
        from pcc.services import kernels as kn
        ctx = _ctx(g, read_only=True)
        with _redirect(g):
            data = kn.logs(ctx, task_id, ns.kernel or "")
        data["log"] = _sanitize_log_text(data.get("log") or "", ns.lines)
        return data, 0
    # pcc 服务日志：journalctl 只读，不做 SSE follow。
    role = _role_env()
    if role not in ("server", "client"):
        from pcc.services.errors import ServiceError
        raise ServiceError("DEPENDENCY_MISSING",
                           "无法确定角色（需要 --role 或环境文件 PCC_ROLE）", exit_code=7)
    unit = "pcc-server.service" if role == "server" else "pcc-client.service"
    try:
        proc = subprocess.run(
            ["journalctl", "-u", unit, "-n", str(max(1, int(ns.lines))),
             "--no-pager"], capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        from pcc.services.errors import ServiceError
        raise ServiceError("DEPENDENCY_MISSING",
                           "本机没有 journalctl；可改用 pcc logs --task <id>",
                           exit_code=7) from None
    except subprocess.TimeoutExpired:
        from pcc.services.errors import ServiceError
        raise ServiceError("TIMEOUT", "读取 journal 超时", exit_code=8) from None
    text = (proc.stdout or "") + (proc.stderr or "")
    return {"source": "pcc", "unit": unit, "exit_code": proc.returncode,
            "log": _sanitize_log_text(text, ns.lines)}, 0


def _cmd_install(ns, g):
    _require_root()
    role = (g.get("role") or _role_env() or "").strip().lower()
    if role not in ("server", "client"):
        from pcc.services.errors import ServiceError
        raise ServiceError("INVALID_ARGUMENT",
                           "pcc install 需要 --role server|client（未检测到已安装角色）",
                           exit_code=2)
    installer = _installer_path()
    if not installer:
        from pcc.services.errors import ServiceError
        raise ServiceError("DEPENDENCY_MISSING", "找不到 install.sh（可设 PCC_INSTALL_SH）",
                           exit_code=7)
    argv = ["bash", installer, "--mode", role, "--yes", "--no-interactive"]
    if ns.no_web:
        argv.append("--no-web")
    for flag, attr in (("--bind", "bind"), ("--port", "port"),
                       ("--base-path", "base_path"), ("--public-url", "public_url"),
                       ("--admin-user", "admin_user"), ("--tag", "tag"),
                       ("--src", "src"), ("--cert", "cert"), ("--key", "key")):
        val = getattr(ns, attr, "")
        if val:
            argv += [flag, str(val)]
    for attr, flag in (("allow_public", "--allow-public"),
                       ("admin_pass_stdin", "--admin-pass-stdin"),
                       ("force_role_switch", "--force-role-switch"),
                       ("self_signed", "--self-signed"),
                       ("tls_existing", "--tls-existing")):
        if getattr(ns, attr, False):
            argv.append(flag)
    return _run_installer(argv, ns, g, role, no_web=bool(ns.no_web),
                          mode=role)


def _cmd_update(ns, g):
    _require_root()
    role = (g.get("role") or _role_env() or "").strip().lower()
    if role not in ("server", "client"):
        from pcc.services.errors import ServiceError
        raise ServiceError("INVALID_ARGUMENT",
                           "pcc update 需要已安装角色或 --role server|client",
                           exit_code=2)
    installer = _installer_path()
    if not installer:
        from pcc.services.errors import ServiceError
        raise ServiceError("DEPENDENCY_MISSING", "找不到 install.sh（可设 PCC_INSTALL_SH）",
                           exit_code=7)
    argv = ["bash", installer, "--mode", "update", "--role", role,
            "--yes", "--no-interactive"]
    if ns.no_web:
        argv.append("--no-web")
    return _run_installer(argv, ns, g, role, no_web=bool(ns.no_web),
                          mode="update")


def _run_installer(argv: list[str], ns, g, role: str, *, no_web: bool, mode: str):
    from pcc.services import errors
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
    except FileNotFoundError:
        raise errors.ServiceError("DEPENDENCY_MISSING",
                                  f"无法执行安装器：{argv[0]}", exit_code=7) from None
    except subprocess.TimeoutExpired:
        raise errors.ServiceError("TIMEOUT", "安装器运行超时", exit_code=8) from None
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        tail = _sanitize_log_text(out, 40)
        raise errors.ServiceError(
            "INVALID_ARGUMENT" if proc.returncode == 2 else "INTERNAL",
            f"安装器退出码 {proc.returncode}" + (f"：{tail}" if tail else ""),
            data={"installer": argv[1], "role": role, "mode": mode,
                  "no_web": no_web, "installer_exit": proc.returncode},
            exit_code=2 if proc.returncode == 2 else 1)
    # 安装器输出可能含初始管理员凭据：默认不把 stdout/stderr 回显到 pcc 输出。
    return ({"ok": True, "role": role, "mode": mode, "no_web": no_web,
             "installer": argv[1], "headless": no_web,
             "note": ("已跳过 Web UI 静态产物；API 与 /sub 订阅仍由 pcc-server 提供"
                      if no_web else "已安装/修复 PCC 本体"),
             "credential_hint": "初始凭据不回显；终端查看：proxyctl admin show-initial"},
            0)


def _cmd_kernel_list(ns, g):
    from pcc.services import kernels as kn
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        return kn.list_kernels(ctx), 0


def _cmd_kernel_status(ns, g):
    from pcc.services import kernels as kn
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        return kn.status(ctx, ns.kernel or None), 0


def _cmd_kernel_install(ns, g):
    _require_root()
    from pcc.services import kernels as kn
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = kn.install(ctx, ns.kernel, role=g.get("role") or None,
                          actor="cli", allow_pty=bool(g.get("allow_pty")),
                          dry_run=bool(g.get("dry_run")),
                          timeout=_cmd_timeout(ns))
    return data, 0


def _cmd_kernel_update(ns, g):
    _require_root()
    from pcc.services import kernels as kn
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = kn.update(ctx, ns.kernel, role=g.get("role") or None,
                         to=ns.to, allow_downgrade=bool(ns.allow_downgrade),
                         reinstall=bool(ns.reinstall), from_file=ns.from_file,
                         sha256=ns.sha256, check=bool(ns.check),
                         dry_run=bool(g.get("dry_run")), actor="cli",
                         timeout=_cmd_timeout(ns))
    return data, 0


def _cmd_kernel_uninstall(ns, g):
    _require_root()
    from pcc.services import kernels as kn
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = kn.uninstall(ctx, ns.kernel, role=g.get("role") or None,
                            actor="cli", yes=bool(g.get("yes")),
                            confirm=g.get("confirm") or "",
                            dry_run=bool(g.get("dry_run")))
    return data, 0


def _parse_param_value(raw: str):
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return raw


def _node_create_params(ns) -> dict:
    params: dict = {}
    if ns.params_json:
        text = ns.params_json
        if text.startswith("@"):
            try:
                with open(text[1:], "r", encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as e:
                from pcc.services.errors import ServiceError
                raise ServiceError("INVALID_ARGUMENT",
                                   f"读不到 --params-json 文件：{e}", exit_code=2) from None
        try:
            obj = json.loads(text)
        except ValueError as e:
            from pcc.services.errors import ServiceError
            raise ServiceError("INVALID_ARGUMENT",
                               f"--params-json 不是合法 JSON：{e}", exit_code=2) from None
        if not isinstance(obj, dict):
            from pcc.services.errors import ServiceError
            raise ServiceError("INVALID_ARGUMENT",
                               "--params-json 必须是 JSON 对象", exit_code=2)
        params.update(obj)
    for item in ns.param or []:
        if "=" not in item:
            from pcc.services.errors import ServiceError
            raise ServiceError("INVALID_ARGUMENT",
                               f"--param 需要 k=v 形式：{item!r}", exit_code=2)
        k, v = item.split("=", 1)
        params[k.strip()] = _parse_param_value(v)
    if ns.preset:
        params["preset"] = ns.preset
    return params


def _cmd_node_list(ns, g):
    from pcc.services import nodes as nd
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        return nd.list_nodes(ctx, project=ns.kernel or None), 0


def _cmd_node_schema(ns, g):
    from pcc.services import nodes as nd
    from pcc.services.errors import ServiceError
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        data = nd.schema(ctx, ns.kernel, ns.proto or None,
                         refresh=bool(ns.refresh))
    if data.get("supported") is False and data.get("code") != "PROTO_REQUIRED":
        raise ServiceError("UNSUPPORTED",
                           str(data.get("reason") or "内核没有提供该协议的字段表"),
                           data={"schema": data}, exit_code=3)
    return data, 0


def _cmd_node_create(ns, g):
    _require_root()
    from pcc.services import nodes as nd
    from pcc.services.errors import ServiceError
    params = _node_create_params(ns)
    attach = None
    if ns.attach_argo:
        if not ns.argo_host:
            raise ServiceError("INVALID_ARGUMENT",
                               "--attach-argo 需要 --argo-host 域名", exit_code=2)
        attach = {"host": ns.argo_host}
        if ns.argo_tunnel:
            attach["tunnel"] = ns.argo_tunnel
    cdn = None
    if ns.cdn:
        if ns.attach_argo:
            raise ServiceError("INVALID_ARGUMENT",
                               "--cdn 与 --attach-argo 只能二选一（--cdn 已包含挂 Argo 编排）",
                               exit_code=2)
        if ns.cdn == "none" and (ns.argo_host or ns.argo_tunnel
                                 or ns.create_tunnel):
            raise ServiceError("INVALID_ARGUMENT",
                               "--cdn none 是直连，不接受 --host/--tunnel/--create-tunnel",
                               exit_code=2)
        cdn = {"mode": ns.cdn}
        if ns.cdn_fallback:
            cdn["fallback"] = ns.cdn_fallback
        if ns.argo_tunnel:
            cdn["tunnel"] = ns.argo_tunnel
        if ns.argo_host:
            cdn["host"] = ns.argo_host
        if ns.create_tunnel:
            cdn["create_tunnel"] = True
    elif ns.cdn_fallback or ns.create_tunnel or (
            not ns.attach_argo and (ns.argo_host or ns.argo_tunnel)):
        raise ServiceError("INVALID_ARGUMENT",
                           "--cdn-fallback/--tunnel/--host/--create-tunnel "
                           "需要配合 --cdn <none|auto|nginx|argo>（挂 Argo 请用 --cdn argo）",
                           exit_code=2)
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = nd.create(ctx, ns.kernel, ns.proto, params, actor="cli", ip="",
                         attach_argo=attach, cdn=cdn,
                         dry_run=bool(g.get("dry_run")))
    if not ns.show_client and isinstance(data, dict):
        if data.get("client"):
            data["client"] = {"omitted": True,
                              "reason": "客户端配置含节点凭据，默认不打印；需要请加 --show-client"}
    return data, 0


def _cmd_node_delete(ns, g):
    _require_root()
    from pcc.services import nodes as nd
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = nd.delete(ctx, node_id=ns.id or None, project=ns.kernel or None,
                         name=ns.name or None, actor="cli", ip="",
                         confirm=g.get("confirm") or "", yes=bool(g.get("yes")),
                         if_exists=bool(ns.if_exists), dry_run=bool(g.get("dry_run")))
    return data, 0


def _cmd_share_list(ns, g):
    from pcc.services import shares as sh
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        return sh.list_shares(ctx, provider=ns.provider or None,
                              owner=None if ns.all_owners else sh.OWNER,
                              include_secrets=bool(ns.show_tokens)), 0


def _cmd_share_create(ns, g):
    _require_root()
    from pcc.services import shares as sh
    from pcc.services.errors import ServiceError
    ctx = _ctx(g, read_only=False)
    ttl = ns.ttl_hours
    uses = ns.max_uses
    formats = ns.formats or None
    modes = sum(1 for flag in (bool(ns.channel), bool(ns.all),
                               bool(ns.node or ns.node_id)) if flag)
    if modes != 1:
        raise ServiceError("INVALID_ARGUMENT",
                           "share create 需要且只能选一种：--channel / --all / --node(--node-id)",
                           exit_code=2)
    with _redirect(g):
        if ns.channel:
            data = sh.create_channel(ctx, channel=ns.channel, ttl_hours=ttl,
                                     max_uses=uses, actor="cli", ip="")
        elif ns.all:
            if not ns.kernel:
                raise ServiceError("INVALID_ARGUMENT",
                                   "--all 需要 --kernel", exit_code=2)
            data = sh.create_aggregate(ctx, project=ns.kernel, all_scope=True,
                                       ttl_hours=ttl, max_uses=uses,
                                       formats=formats, actor="cli", ip="")
        else:
            if not (ns.node or ns.node_id):
                raise ServiceError("INVALID_ARGUMENT",
                                   "需要 --node / --node-id / --all / --channel",
                                   exit_code=2)
            data = sh.create_node(ctx, node_id=ns.node_id or None,
                                  name=ns.node or None,
                                  project=ns.kernel or None,
                                  ttl_hours=ttl, max_uses=uses,
                                  formats=formats, actor="cli", ip="")
    if not ns.show_link and isinstance(data, dict) and isinstance(data.get("shares"), list):
        data["shares"] = sh.mask_created_shares(data["shares"])
    return data, 0


def _cmd_share_delete(ns, g):
    _require_root()
    from pcc.services import shares as sh
    from pcc.services.errors import ServiceError
    if not (g.get("yes") or (g.get("confirm") or "") == "share.delete"):
        raise ServiceError("CONFIRMATION_REQUIRED",
                           "删除分享不可逆：请加 --yes 或 --confirm share.delete",
                           data={"confirm": "share.delete"}, exit_code=2)
    ctx = _ctx(g, read_only=False)
    with _redirect(g):
        data = sh.delete(ctx, token=ns.token, provider=ns.provider or "",
                         actor="cli", ip="")
    return data, 0


def _cmd_subscribe_list(ns, g):
    from pcc.services import subscriptions as sb
    ctx = _ctx(g, read_only=True)
    with _redirect(g):
        return sb.list_subscriptions(ctx), 0


def _cmd_subscribe_create(ns, g):
    _require_root()
    from pcc.services import subscriptions as sb
    ctx = _ctx(g, read_only=False)
    confirmed = bool(g.get("yes") or (g.get("confirm") or "") == "subscribe.permanent")
    with _redirect(g):
        data = sb.create(ctx, label=ns.label, channels=ns.channels or None,
                         ttl_days=ns.ttl_days, max_syncs=ns.max_syncs,
                         permanent=bool(ns.permanent), confirmed=confirmed,
                         base_url=ns.base_url, actor="cli", ip="")
    if not ns.show_link:
        data = sb.mask_token_result(data)
    return data, 0


# --------------------------------------------------------------------------- main
_HANDLERS = {}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    started = time.time()
    g, rest, scan_err = _scan_globals(argv)
    _bootstrap_env(g)

    try:
        from pcc.services import errors
    except Exception as e:  # noqa: BLE001 —— 包本身坏了也要给出非 0/可读错误
        sys.stderr.write(f"[pcc] 无法加载 PCC 模块：{e}\n")
        return 1

    parser = _build_parser()
    ns = None
    try:
        if scan_err:
            raise _UsageError(scan_err)
        ns = parser.parse_args(rest)
        ns._started = started
        for k, v in g.items():
            if k == "env_file":
                continue
            setattr(ns, k, v)
        handler = getattr(ns, "_handler", None)
        if handler is None:
            raise _UsageError("缺少子命令")
        with _redirect(g):
            data, code = handler(ns, g)
        return _emit_success(ns, g, data, code=int(code or 0))
    except _UsageError as e:
        se = errors.ServiceError("INVALID_ARGUMENT", str(e), exit_code=2)
        return _emit_error(g, se, ns)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        se = errors.from_exception(e)
        return _emit_error(g, se, ns)


if __name__ == "__main__":
    sys.exit(main())
