"""本机身份。

双角色架构下，每个 PCC 实例只管理**它自己所在这台机器**：服务端管本机服务端内核，
客户端管本机客户端内核。因此不再需要多主机纳管，只需要一条稳定的「本机」记录，
用于给 metrics / cores / nodes 一个确定的 host_id。

- 不再创建/接受远端主机注册，也不在本机执行远程主机上的动作。
- 旧库里的其它 hosts 行保留（历史数据），只读展示；只有在**明确是本机**
  且不是远程/SSH 的重复行，才会被合并进 ``local``。
"""
from __future__ import annotations

import socket

from . import readers, util
from .context import Ctx

LOCAL_HOST_ID = "local"

#: 与 transport.LOOPBACK 保持同一口径：这些地址只可能是本机。
_LOOPBACK = {"", "127.0.0.1", "::1", "localhost", "localhost.localdomain",
             "0.0.0.0", "::"}


def _hget(host, key: str, default=None):
    """兼容 dict 与 sqlite3.Row 的取值（Runner 传进来的是 Row）。"""
    if host is None:
        return default
    try:
        value = host[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def is_loopback(address) -> bool:
    return str(address or "").strip().lower() in _LOOPBACK


def execution_supported(host) -> tuple[bool, str]:
    """当前版本只允许在本机（kind=local 且 transport=local）执行动作。

    其他主机（历史 remote 行、SSH 行，或执行方式不明确的本机行）一律拒绝。
    返回值是 ``(是否允许, 拒绝原因)``；调用方应把原因原样给用户。
    """
    kind = str(_hget(host, "kind", "") or "").strip().lower()
    transport = str(_hget(host, "transport", "local") or "local").strip().lower()
    if kind == "local" and transport == "local":
        return True, ""
    name = str(_hget(host, "name", "") or _hget(host, "id", "") or "未命名主机")
    if kind == "remote" or transport == "ssh":
        return False, (
            f"「{name}」是历史远程/SSH 主机记录：当前版本只在 PCC 所在主机执行节点、"
            "安装和动作，不会把这台远程主机上的操作排入本机执行队列，也不会通过 SSH 执行。"
            "远程记录仅保留只读查看（资源与客户端状态）；要管理那台机器，"
            "请在它上面安装独立的 PCC 实例。")
    return False, (
        f"「{name}」的执行方式不是本机（kind={kind or '-'}，transport={transport or '-'}）；"
        "当前版本只允许在本机执行，已拒绝，未排入执行队列。")


def ensure(ctx: Ctx) -> str:
    """幂等地建立/刷新本机记录，返回 host_id。"""
    row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (LOCAL_HOST_ID,))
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
        upd = {
            "name": hostname,
            "ipv4": info.get("ipv4") or "",
            "ipv6": info.get("ipv6") or "",
            "os": info.get("os") or "",
            "arch": info.get("arch") or "",
            "enabled": 1,
            # 本机记录永远只能是本机：历史版本若把它写成 remote/ssh，
            # 启动时归一化，避免动作被带到别的执行器或远程主机。
            "kind": "local",
            "transport": "local",
            "updated_at": now,
        }
        if not is_loopback(_hget(row, "address", "")):
            upd["address"] = "127.0.0.1"
        ctx.db.update("hosts", "id", LOCAL_HOST_ID, upd)
    return LOCAL_HOST_ID


def row(ctx: Ctx):
    return ctx.db.q1("SELECT * FROM hosts WHERE id=?", (LOCAL_HOST_ID,))


def merge_legacy_hosts(ctx: Ctx) -> int:
    """把历史遗留的其它 host 行合并进本机 ``local``。

    背景：早期版本会为同一台机器建出多条 host 记录（例如 ``host_xxxx``），
    扫描结果挂在旧 id 上，而仪表盘/内核页只查 ``local`` —— 于是「看不见内核」。
    这里把 cores/nodes/certs/metrics/shares/tasks/backups 全部改挂到 ``local``，
    再删掉多余的 host 行。幂等，可反复执行。

    **只合并明确是本机的重复行**（kind=local、执行方式 local、地址回环/为空）。
    历史 remote/SSH 行必须保留原样：既不能把它们的 cores/nodes/tasks 改挂到
    local，也不能删除 host 行，否则「远程主机上的任务」会变成「在本机执行」。
    """
    others = ctx.db.q("SELECT * FROM hosts WHERE id<>?", (LOCAL_HOST_ID,))
    if not others:
        return 0
    merged = 0
    for r in others:
        kind = str(_hget(r, "kind", "") or "").strip().lower()
        transport = str(_hget(r, "transport", "local") or "local").strip().lower()
        address = str(_hget(r, "address", "") or "").strip().lower()
        if kind != "local" or transport != "local" or address not in _LOOPBACK:
            # 远程/SSH/身份不明的历史记录：保留行与所有子数据，绝不静默改挂。
            continue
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
