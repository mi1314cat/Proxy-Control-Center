"""本机身份。

双角色架构下，每个 PCC 实例只管理**它自己所在这台机器**：服务端管本机服务端内核，
客户端管本机客户端内核。因此不再需要多主机纳管，只需要一条稳定的「本机」记录，
用于给 metrics / cores / nodes 一个确定的 host_id。

- 不再创建/接受远端主机注册。
- 旧库里的其它 hosts 行保留（历史数据），但不再参与业务。
"""
from __future__ import annotations

import socket

from . import readers, util
from .context import Ctx

LOCAL_HOST_ID = "local"


def ensure(ctx: Ctx) -> str:
    """幂等地建立/刷新本机记录，返回 host_id。"""
    row = ctx.db.q1("SELECT id FROM hosts WHERE id=?", (LOCAL_HOST_ID,))
    info = readers.system_info()
    now = util.now()
    hostname = info.get("hostname") or socket.gethostname() or "localhost"
    if row is None:
        ctx.db.insert("hosts", {
            "id": LOCAL_HOST_ID,
            "name": hostname,
            "address": "127.0.0.1",
            "ipv4": info.get("ipv4") or "",
            "ipv6": info.get("ipv6") or "",
            "os": info.get("os") or "",
            "arch": info.get("arch") or "",
            "kind": "local",
            "enabled": 1,
            "notes": "this machine (managed by role)",
            "created_at": now,
            "updated_at": now,
            "transport": "local",
            "scripts_base": "",
            "last_scan_at": now,
        })
    else:
        ctx.db.update("hosts", "id", LOCAL_HOST_ID, {
            "name": hostname,
            "ipv4": info.get("ipv4") or "",
            "ipv6": info.get("ipv6") or "",
            "os": info.get("os") or "",
            "arch": info.get("arch") or "",
            "enabled": 1,
            "updated_at": now,
        })
    return LOCAL_HOST_ID


def row(ctx: Ctx):
    return ctx.db.q1("SELECT * FROM hosts WHERE id=?", (LOCAL_HOST_ID,))
