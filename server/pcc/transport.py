"""把 hosts 表的一行解析成 Executor（本机 / SSH）。

这是「取消常驻 Agent」的接线点：
  * transport='local' → LocalExecutor（PCC 自己所在机器）
  * transport='ssh'   → SSHExecutor（远端零安装，Key 认证，主机白名单）

不在这里做任何命令构造；只负责选后端。
"""
from __future__ import annotations

import os

from . import util
from .exec.base import ExecError
from .exec.local import LocalExecutor
from .exec.ssh import HostRegistry, SSHTarget, SSHExecutor


LOOPBACK = {"127.0.0.1", "::1", "localhost", "localhost.localdomain", "0.0.0.0", "::"}


def effective_transport(host: dict) -> str:
    """决定这台主机到底用哪个执行器。

    未显式配置 transport 时**按地址推断**：回环/空地址 → local，其它 → ssh。
    绝不允许「地址是个远程机、transport 却是空的」就落到本机执行器 ——
    那会把动作静默跑在 PCC 自己身上（QA 复核发现的高危问题）。
    """
    tr = (host.get("transport") or "").strip().lower()
    kind = (host.get("kind") or "").strip().lower()
    if tr == "local" and kind == "remote":
        # 远程机器不可能用 PCC 本机执行器执行；这是历史数据/误配置，必须报错，
        # 否则动作会静默跑在控制中心自己身上（QA 复核 D-2）。
        addr = (host.get("address") or host.get("ipv4") or "").strip()
        if addr.lower() not in LOOPBACK:
            raise ExecError(
                f"host {host.get('name')!r} 被标记为远程主机（kind=remote），"
                f"执行方式却是 local；请把执行方式改为 ssh 后再操作")
    if tr in ("local", "ssh"):
        return tr
    addr = (host.get("address") or host.get("ipv4") or "").strip()
    if not addr:
        # 既没 transport 也没地址 = PCC 自己那一行（历史数据），按本机处理
        return "local"
    if addr.lower() in LOOPBACK:
        return "local"
    # 有远程地址却没写 transport：按 SSH 处理并在错误里提示去显式确认，
    # 绝不静默落到本机。
    raise ExecError(
        f"host {host.get('name')!r} 地址是远程地址 ({addr}) 但未配置 transport；"
        "请在主机详情里把执行方式设为 ssh（并填 SSH 用户/端口/密钥）后再操作")


def host_to_target(host: dict) -> SSHTarget | None:
    """hosts 行 → SSHTarget；本机执行器返回 None。"""
    transport = effective_transport(host)
    if transport != "ssh":
        return None
    addr = (host.get("address") or host.get("ipv4") or "").strip()
    if not addr:
        raise ExecError(f"host {host.get('name')!r} 是 ssh 类型但缺少地址")
    user = (host.get("ssh_user") or "root").strip() or "root"
    # 纵深防御（安全审计）：ssh 的 argv 是 `ssh … <user>@<host> <cmd>`，
    # 以 '-' 开头的 user / host 会被 ssh 当成**选项**（-oProxyCommand=… 可在
    # 本机执行命令），空白或 '@' 会破坏目标串。API 层已拒绝这些值，这里再兜一次，
    # 防止历史数据库行或直接构造 host dict 的调用绕过。
    import re as _re
    if not _re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,31}$", user):
        raise ExecError(f"host {host.get('name')!r} 的 SSH 用户名不合法: {user[:40]!r}")
    if addr.startswith("-") or any(ch in addr for ch in " \t\r\n@"):
        raise ExecError(f"host {host.get('name')!r} 的 SSH 地址不合法: {addr[:60]!r}")
    key = os.path.expanduser((host.get("ssh_key") or "").strip())
    if key and not key.startswith("/"):
        raise ExecError(f"host {host.get('name')!r} 的 SSH 私钥必须是绝对路径")
    return SSHTarget(
        name=host.get("name") or host["id"],
        host=addr,
        user=user,
        port=int(host.get("ssh_port") or 22),
        key=key,
    )


def executor_for_host(host: dict):
    """返回该主机的 Executor（本地/SSH 由 effective_transport 决定，不允许静默回退）。"""
    target = host_to_target(host)
    if target is None:
        return LocalExecutor("localhost")
    return SSHExecutor(target)


def describe(host: dict) -> dict:
    """给 UI 用的执行方式说明（不含任何密钥内容）。"""
    try:
        transport = effective_transport(host)
    except ExecError as e:
        return {"transport": "unconfigured", "reachable_via": "",
                "detail": str(e), "key": ""}
    if transport != "ssh":
        return {"transport": "local", "reachable_via": "local executor",
                "detail": "PCC 本机直接执行"}
    return {
        "transport": "ssh",
        "reachable_via": "ssh executor",
        "detail": f"{host.get('ssh_user') or 'root'}@{host.get('address')}:"
                  f"{host.get('ssh_port') or 22}",
        "key": util.mask_secret(host.get("ssh_key") or ""),
    }


# --------------------------------------------------------------------------- registry
def build_client_registry(executor):
    """按执行后端构建四客户端 registry（每个 Adapter 独立）。"""
    from .clients.others import (Hysteria2ClientAdapter, MihomoClientAdapter,
                                 SingBoxClientAdapter)
    from .clients.xray import XrayClientAdapter
    from .clients.base import ClientRegistry
    reg = ClientRegistry()
    for cls in (XrayClientAdapter, MihomoClientAdapter, SingBoxClientAdapter,
                Hysteria2ClientAdapter):
        reg.register(cls(executor))
    return reg


# --------------------------------------------------------------------------- PTY
def build_pty_launch(host: dict, argv: list[str], env: dict | None = None,
                     cwd: str | None = None) -> tuple[list[str], dict, str | None]:
    """把「在目标主机上跑 argv」翻译成本地 forkpty 可执行的启动命令。

    本机：直接用原 argv。
    远程：本地 forkpty 包住 `ssh -tt …`。
          * 必须用 -tt 强制分配远端 tty，否则 Ctrl-C / 窗口大小传不过去；
          * 不能用 exec/ssh.py 的 -T + PIPE（那是非交互路径）；
          * 远端命令仍用 shlex.join 保证参数边界。

    返回 (argv_for_forkpty, env, cwd_for_forkpty)。
    """
    import shlex
    target = host_to_target(host)
    if target is None:
        return list(argv), dict(env or {}), cwd

    remote: list[str] = []
    if env:
        pairs = [f"{k}={v}" for k, v in env.items() if v is not None]
        if pairs:
            remote += ["env"] + pairs
    if cwd:
        remote += ["bash", "-c", 'cd "$1" && shift && exec "$@"', "_", cwd]
    remote += list(argv)

    ssh_argv = [
        "ssh", "-tt",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ServerAliveInterval=20",
        "-o", "ServerAliveCountMax=3",
        "-p", str(target.port),
    ]
    if target.key:
        ssh_argv += ["-i", target.key, "-o", "IdentitiesOnly=yes"]
    ssh_argv += target.extra_opts
    ssh_argv += [target.destination(), shlex.join(remote)]
    # 远端环境由命令里的 env 前缀提供；本地不要继承 PCC 的 PCC_* 变量
    return ssh_argv, {}, None


def pty_supported(host: dict) -> tuple[bool, str]:
    """PTY 是否可在该主机上启动，以及原因。"""
    try:
        target = host_to_target(host)
    except ExecError as e:
        return False, str(e)
    if target is None:
        return True, "local pty"
    return True, f"ssh pty -> {target.label()}"
