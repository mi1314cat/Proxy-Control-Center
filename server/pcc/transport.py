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


def host_to_target(host: dict) -> SSHTarget | None:
    """hosts 行 → SSHTarget；transport 不是 ssh 时返回 None（表示本机）。"""
    transport = (host.get("transport") or "local").strip().lower()
    if transport != "ssh":
        return None
    addr = (host.get("address") or host.get("ipv4") or "").strip()
    if not addr:
        raise ExecError(f"host {host.get('name')!r} 是 ssh 类型但缺少地址")
    return SSHTarget(
        name=host.get("name") or host["id"],
        host=addr,
        user=(host.get("ssh_user") or "root").strip(),
        port=int(host.get("ssh_port") or 22),
        key=os.path.expanduser((host.get("ssh_key") or "").strip()),
    )


def executor_for_host(host: dict):
    """返回该主机的 Executor。未配置 transport 时按地址推断（本机回环→local）。"""
    target = host_to_target(host)
    if target is None:
        return LocalExecutor("localhost")
    return SSHExecutor(target)


def describe(host: dict) -> dict:
    """给 UI 用的执行方式说明（不含任何密钥内容）。"""
    transport = (host.get("transport") or "local").strip().lower()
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
