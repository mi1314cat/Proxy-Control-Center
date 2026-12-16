"""主机清点（Phase 2 的最后一环）：不用 Agent 也能拿到四内核状态与节点。

两种后端，同一份探测逻辑（`server/pcc/readers.py`，纯只读、仅标准库）：
  * 本机：直接 import 调用 `detect_all()`
  * SSH ：把 readers 模块源码 + 一段驱动通过 stdin 喂给远端 `python3 -`
          —— 一次性执行，**不需要在目标机安装或常驻任何东西**。

落库规则与客户端一致：显式写 role，服务端角色 = 'server'。
"""
from __future__ import annotations

import json
import os
import sys

from . import categories, selfhost, transport, util
from .context import Ctx
from .db import to_dict
from .util import ApiError
from .web import Request

# 只读探测模块已归服务端（Phase 2）：不再从 agent/ 目录借
_READERS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "agent")


def _load_readers():
    from . import readers  # noqa: PLC0415
    return readers


# --------------------------------------------------------------------------- 远程探测
_DRIVER = """

# ---- PCC one-shot remote probe driver (no resident service) ----
import json as _json, sys as _sys
_out = {"system": system_info(), "cores": [], "nodes": [], "enumerated": [],
        "certs": []}
try:
    _d = detect_all()
    _out.update(_d)
except Exception as _e:
    _out["error"] = f"{type(_e).__name__}: {_e}"
try:
    _out["certs"] = scan_certs()
except Exception:
    pass
_sys.stdout.write("<<<PCC_JSON>>>" + _json.dumps(_out, default=str) + "<<<END>>>")
"""


def _probe_remote(ex, timeout: int = 180) -> dict:
    """通过 SSH 把只读探测模块喂给远端 python3 一次性执行。"""
    readers_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "readers.py")
    with open(readers_path, "r", encoding="utf-8") as fh:
        src = fh.read()
    # readers.py 现在依赖 cert_preflight（证书目录/SPKI 规则的唯一真源）。
    # 远端没有 PCC 包，所以把该模块源码也注入 sys.modules，再执行 readers。
    cp_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "cert_preflight.py")
    prelude = ""
    try:
        with open(cp_path, "r", encoding="utf-8") as fh:
            cp_src = fh.read()
        prelude = (
            "import sys as _pcc_sys, types as _pcc_types\n"
            "_pcc_cp = _pcc_types.ModuleType('cert_preflight')\n"
            f"exec({cp_src!r}, _pcc_cp.__dict__)\n"
            "_pcc_sys.modules['cert_preflight'] = _pcc_cp\n"
        )
    except OSError:
        prelude = ""
    if prelude:
        # `from __future__ import annotations` 必须是文件第一条语句；把注入放到
        # 它后面，否则整个远端脚本 SyntaxError。
        marker = "from __future__ import annotations\n"
        if marker in src:
            src = src.replace(marker, marker + prelude, 1)
            prelude = ""
    payload = prelude + src + _DRIVER
    res = ex.run(["python3", "-"], stdin_data=payload, timeout=timeout)
    if not res.ok:
        raise ApiError(502, "probe_failed",
                       f"远程探测失败（exit {res.exit_code}）: "
                       f"{(res.stderr or '')[-300:]}")
    out = res.stdout or ""
    start = out.find("<<<PCC_JSON>>>")
    end = out.find("<<<END>>>")
    if start < 0 or end < 0:
        raise ApiError(502, "probe_failed",
                       f"远程探测输出无法解析: {out[-300:]!r}")
    return json.loads(out[start + len("<<<PCC_JSON>>>"):end])


def _probe_local() -> dict:
    readers = _load_readers()
    try:
        from . import role as _role
        cur = _role.current()
    except Exception:  # noqa: BLE001
        cur = None
    data = readers.detect_all(only_role=cur)
    try:
        data["certs"] = readers.scan_certs()
    except Exception:
        data["certs"] = []
    return data


# --------------------------------------------------------------------------- 落库
def persist_snapshot(ctx: Ctx, host: dict, snap: dict) -> dict:
    """把一次探测结果写入 cores / nodes / certs（显式 role）。"""
    hid = host["id"]
    now = util.now()
    cores = snap.get("cores") or []
    nodes = snap.get("nodes") or []
    enumerated = snap.get("enumerated") or []

    for c in cores:
        pid = str(c.get("project_id") or "")
        role = str(c.get("role") or "")
        if not pid or role not in ("server", "client"):
            continue
        # 版本号"擦除保护"：探测偶尔会读不到内核版本（1 核小机器上 `xray version`
        # 超时、二进制正在被替换等），旧实现会把已经知道的版本覆盖成 NULL，
        # 页面于是从"26.11.9"变成"—"（RN 现场：进页面时刚好在清点，三张卡都没版本）。
        # 规则：本次探测为空、但内核仍然装着、库里已有值时，保留旧值。
        prev_row = ctx.db.q1("SELECT engine_version, project_version, installed FROM cores "
                             "WHERE host_id=? AND project_id=? AND role=?",
                             (hid, pid, role))
        prev = dict(prev_row) if prev_row is not None else None
        new_engine = (c.get("engine_version") or "")[:120] or None
        new_project = (c.get("project_version") or "")[:80] or None
        if prev is not None and c.get("installed"):
            if not new_engine and prev.get("engine_version"):
                new_engine = prev.get("engine_version")
            if not new_project and prev.get("project_version"):
                new_project = prev.get("project_version")
        row = {
            "host_id": hid, "project_id": pid, "role": role,
            "installed": 1 if c.get("installed") else 0,
            "project_version": new_project,
            "engine_version": new_engine,
            "service_name": (c.get("service_name") or "")[:120] or None,
            "service_status": (c.get("service_status") or "")[:40] or None,
            "install_dir": (c.get("install_dir") or "")[:500] or None,
            "config_path": (c.get("config_path") or "")[:500] or None,
            "node_count": int(c.get("node_count") or 0),
            "config_valid": (None if c.get("config_valid") is None
                             else (1 if c.get("config_valid") else 0)),
            "protocols": util.dumps(c.get("protocols") or []),
            "last_check": now,
            "last_error": (c.get("last_error") or "")[:2000] or None,
            # 中性说明（不是错误）：与 last_error 分开落库，前端按「说明」渲染
            "status_note": (c.get("status_note") or "")[:600] or None,
            # 「局域网接入」端口：只有 HY2 客户端角色会填（`socks5=…;http=…`）。
            # 存在这里而不是让前端现查，是因为它来自探测时的真实配置快照。
            "listen": (c.get("listen") or "")[:300] or None,
            # 开机自启：1/0；None = 这台机器判不了（没有 systemd），不伪造
            "enabled": (None if c.get("enabled") is None
                        else (1 if c.get("enabled") else 0)),
            # 健康度四态：ok / failed / half_installed / unknown（判定见 readers.health_state）。
            # 落库而不是只让前端现算：扫描是唯一知道"单元/二进制/目录"三件套的地方。
            "state_health": (c.get("state_health") or "unknown")[:24],
            "health_reason": (c.get("health_reason") or "")[:600] or None,
            # 隧道项目（argo）的当前域名：唯一真源是 argo 的 `kctl status`，这里只落
            # 一次探测读数（四内核恒为 None）。落库而不是每次现查，是因为 `/api/cores`
            # 与 `pcc.core.status` 读的都是库里的快照，且探测一次要起一个 bash。
            "domain": (c.get("domain") or "")[:253] or None,
        }
        existing = ctx.db.q1(
            "SELECT id FROM cores WHERE host_id=? AND project_id=? AND role=?",
            (hid, pid, role))
        if existing:
            ctx.db.update("cores", "id", existing["id"], row)
        else:
            ctx.db.insert("cores", row)

    # 只对本次真正枚举过的 (项目, 角色) 做节点对齐，避免探测失败时误删
    touched = {(str(s.get("project_id") or ""), str(s.get("role") or ""))
               for s in enumerated}
    touched = {(p, r) for (p, r) in touched if p and r in ("server", "client")}
    written = 0
    for pid, role in sorted(touched):
        keys = []
        for n in nodes:
            if str(n.get("project_id")) != pid or str(n.get("role")) != role:
                continue
            key = str(n.get("node_key") or n.get("name") or "")
            if not key:
                continue
            keys.append(key)
            _upsert_node(ctx, hid, pid, role, key, n, now)
            written += 1
        if keys:
            ph = ",".join("?" for _ in keys)
            ctx.db.execute(
                f"DELETE FROM nodes WHERE host_id=? AND project_id=? AND role=? "
                f"AND node_key NOT IN ({ph})", [hid, pid, role, *keys])
        else:
            ctx.db.execute(
                "DELETE FROM nodes WHERE host_id=? AND project_id=? AND role=?",
                (hid, pid, role))
        cnt = ctx.db.scalar(
            "SELECT COUNT(*) FROM nodes WHERE host_id=? AND project_id=? AND role=?",
            (hid, pid, role), 0)
        ctx.db.execute(
            "UPDATE cores SET node_count=? WHERE host_id=? AND project_id=? AND role=?",
            (cnt, hid, pid, role))

    # 证书索引（只读扫描结果）
    certs = snap.get("certs") or []
    if certs or snap.get("enumerated"):
        ctx.db.execute("DELETE FROM certs WHERE host_id=?", (hid,))
        for c in certs[:500]:
            dom = str(c.get("domain") or "")[:200]
            if not dom:
                continue
            ctx.db.insert("certs", {
                "host_id": hid, "domain": dom,
                "cert_path": str(c.get("cert_path") or "")[:500] or None,
                "key_path": str(c.get("key_path") or "")[:500] or None,
                "expires_at": str(c.get("expires_at") or "")[:60] or None,
                "source_dir": str(c.get("dir") or "")[:300] or None,
                "seen_at": now,
            })
    # 返回**落库后的真实数量**，不要返回循环计数器（会因重叠 scope 重复计数）
    final_nodes = int(ctx.db.scalar(
        "SELECT COUNT(*) FROM nodes WHERE host_id=?", (hid,), 0) or 0)
    # 内核数**只算 category=kernel**：探测本身包含 share-service 与 argo，
    # 旧实现把 6 行都叫"内核"，于是界面上出现"内核 5/6 个"。
    reg = getattr(ctx, "reg", None)   # 单测可能只给一个最小 ctx（没有注册表）
    kernel_ids = tuple(
        p.id for p in (reg.projects() if reg is not None else [])
        if categories.normalize(getattr(p, "category", None),
                                getattr(p, "kind", None)) == categories.CATEGORY_KERNEL
    )
    if not kernel_ids:
        # 注册表不可用：用 categories 的兜底表（真源仍是清单）保证"内核计 4"
        kernel_ids = tuple(pid for pid, cat in categories.FALLBACK_BY_PROJECT.items()
                           if cat == categories.CATEGORY_KERNEL)
    kernel_ids = kernel_ids or ("",)
    ph = ",".join("?" for _ in kernel_ids)
    final_kernels = int(ctx.db.scalar(
        "SELECT COUNT(*) FROM cores WHERE host_id=? AND installed=1 "
        f"AND project_id IN ({ph})", (hid, *kernel_ids), 0) or 0)
    # 旧键口径（所有组件行）：保留给既有调用方，**不是**"内核数"
    final_installed = int(ctx.db.scalar(
        "SELECT COUNT(*) FROM cores WHERE host_id=? AND installed=1", (hid,), 0) or 0)
    by_category = {cat: 0 for cat in categories.CATEGORIES}
    for c in cores:
        cat = categories.of_project(reg, c.get("project_id"))
        if cat in by_category:
            by_category[cat] += 1
    return {
            # `cores` 保留旧口径 = 这次探测到的**组件行数**（四内核 + 服务 + 隧道），
            # 与 argo/share-service 同构；"内核数"必须读 `kernels`（只算 category=kernel）。
            "cores": len(cores),
            # 明确的分组计数：内核 / 共享服务 / 隧道（前端 toast 与统计卡用）
            "kernels": by_category[categories.CATEGORY_KERNEL],
            "services": by_category[categories.CATEGORY_SERVICE],
            "tunnels": by_category[categories.CATEGORY_TUNNEL],
            "counts": by_category,
            "components": len(cores),
            # 已安装：`installed_kernels` 只算内核；`installed_cores` 是旧口径（全部组件）
            "installed_kernels": final_kernels,
            "installed_cores": final_installed,
            "nodes": final_nodes, "written": written, "certs": len(certs)}


def _upsert_node(ctx: Ctx, host_id: str, project_id: str, role: str, key: str,
                 n: dict, now: float) -> None:
    row = ctx.db.q1(
        "SELECT id FROM nodes WHERE host_id=? AND project_id=? AND role=? "
        "AND node_key=?", (host_id, project_id, role, key))
    data = {
        "name": str(n.get("name") or key)[:200],
        "protocol": str(n.get("protocol") or "")[:60] or None,
        "transport": str(n.get("transport") or "")[:60] or None,
        "security": str(n.get("security") or "")[:60] or None,
        "address": str(n.get("address") or "")[:200] or None,
        "port": int(n["port"]) if str(n.get("port") or "").isdigit() else None,
        "status": str(n.get("status") or "")[:40] or None,
        "config_state": str(n.get("config_state") or "")[:40] or None,
        "source_config_ref": str(n.get("source_config_ref") or "")[:500] or None,
        "extra": util.dumps(n.get("extra") or {}),
        "updated_at": now,
    }
    if row:
        ctx.db.update("nodes", "id", row["id"], data)
    else:
        data.update({"id": util.new_id("node", 12), "host_id": host_id,
                     "project_id": project_id, "role": role, "node_key": key,
                     "created_at": now})
        ctx.db.insert("nodes", data)


# --------------------------------------------------------------------------- 入口
def scan_host(ctx: Ctx, host: dict, timeout: int = 180) -> dict:
    """对一台主机做一次完整清点并落库。"""
    tr = (host.get("transport") or "local").strip().lower()
    ex = transport.executor_for_host(host)
    if tr == "ssh":
        snap = _probe_remote(ex, timeout=timeout)
    else:
        snap = _probe_local()
    counts = persist_snapshot(ctx, host, snap)
    ctx.db.execute("UPDATE hosts SET last_scan_at=?, updated_at=? WHERE id=?",
                   (util.now(), util.now(), host["id"]))
    # 双角色：扫描后清掉不属于当前角色的残留行（历史版本可能两套都写过）
    try:
        from . import selfhost as _sh
        _sh.prune_other_role(ctx)
        _sh.merge_legacy_hosts(ctx)
    except Exception:  # noqa: BLE001
        pass
    counts["transport"] = tr
    counts["enumerated"] = len(snap.get("enumerated") or [])
    return counts


def register(router, ctx: Ctx) -> None:

    @router.post("/api/hosts/{host_id}/scan", auth="admin")
    def scan(req: Request, host_id: str):
        host = to_dict(ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,)))
        if not host:
            raise ApiError(404, "not_found", f"unknown host {host_id}")
        if not host.get("enabled", 1):
            raise ApiError(403, "host_disabled", "host is disabled")
        allowed, why = selfhost.execution_supported(host)
        if not allowed:
            raise ApiError(409, "remote_execution_unsupported", why,
                           {"supported": False, "host_id": host_id,
                            "kind": host.get("kind"),
                            "transport": host.get("transport")})
        try:
            out = scan_host(ctx, host)
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ApiError(502, "scan_failed", f"{type(e).__name__}: {e}")
        ctx.db.audit(req.ctx["user"]["username"], "host.scan", target=host_id,
                     ip=req.client_ip, detail=out)
        return {"ok": True, **out}
