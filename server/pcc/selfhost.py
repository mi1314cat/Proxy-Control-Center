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


def merge_legacy_hosts(ctx: Ctx) -> int:
    """把历史遗留的其它 host 行合并进本机 ``local``。

    背景：早期版本会为同一台机器建出多条 host 记录（例如 ``host_xxxx``），
    扫描结果挂在旧 id 上，而仪表盘/内核页只查 ``local`` —— 于是「看不见内核」。
    这里把 cores/nodes/certs/metrics/shares/tasks/backups 全部改挂到 ``local``，
    再删掉多余的 host 行。幂等，可反复执行。
    """
    others = ctx.db.q("SELECT id FROM hosts WHERE id<>?", (LOCAL_HOST_ID,))
    if not others:
        return 0
    merged = 0
    for r in others:
        hid = r["id"]
        merged += 1
        # cores: 与 local 已存在的 (project,role) 冲突的先删
        ctx.db.execute(
            "DELETE FROM cores WHERE host_id=? AND (project_id, role) IN "
            "(SELECT project_id, role FROM cores WHERE host_id=?)",
            (hid, LOCAL_HOST_ID))
        ctx.db.execute("UPDATE cores SET host_id=? WHERE host_id=?", (LOCAL_HOST_ID, hid))
        # nodes: 按 (project,role,node_key) 去重
        ctx.db.execute(
            "DELETE FROM nodes WHERE host_id=? AND (project_id, role, node_key) IN "
            "(SELECT project_id, role, node_key FROM nodes WHERE host_id=?)",
            (hid, LOCAL_HOST_ID))
        ctx.db.execute("UPDATE nodes SET host_id=? WHERE host_id=?", (LOCAL_HOST_ID, hid))
        # certs: 按 (domain, cert_path) 去重
        ctx.db.execute(
            "DELETE FROM certs WHERE host_id=? AND (domain, cert_path) IN "
            "(SELECT domain, cert_path FROM certs WHERE host_id=?)",
            (hid, LOCAL_HOST_ID))
        ctx.db.execute("UPDATE certs SET host_id=? WHERE host_id=?", (LOCAL_HOST_ID, hid))
        # 纯统计类，直接改挂
        for table in ("metrics", "shares", "tasks", "backups"):
            try:
                ctx.db.execute(f"UPDATE {table} SET host_id=? WHERE host_id=?",
                               (LOCAL_HOST_ID, hid))
            except Exception:  # noqa: BLE001  表结构差异不应阻断启动
                pass
        ctx.db.execute("DELETE FROM hosts WHERE id=?", (hid,))
    return merged


def prune_other_role(ctx: Ctx) -> int:
    """删除不属于当前角色的 cores / nodes 行。

    双角色架构下，一台机器只应该看到本角色的内核：Server 只看 server，
    Client 只看 client。历史扫描可能两套都写了，这里清掉多余的。
    """
    try:
        from . import role as _role
        cur = _role.current()
    except Exception:  # noqa: BLE001
        return 0
    other = "client" if cur == "server" else "server"
    n1 = ctx.db.execute("DELETE FROM cores WHERE host_id=? AND role=?",
                        (LOCAL_HOST_ID, other))
    n2 = ctx.db.execute("DELETE FROM nodes WHERE host_id=? AND role=?",
                        (LOCAL_HOST_ID, other))
    return int(n1 or 0) + int(n2 or 0)
