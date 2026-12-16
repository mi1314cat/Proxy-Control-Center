"""只读状态/验收聚合：``pcc status`` 与 ``pcc verify`` 的共同实现。

只调用现有只读探测（``readers.PROBES`` / ``kernelcli.find_kctl`` /
``api_sub_admin._public`` / ``sub_content.dump_status`` / Share-Service health），
**不**调用 ``inventory.scan_host``、不写 DB、不重启服务、不修任何东西。
证书/CDN 的深度验收由其它实现代理负责；本模块只保留它们的一等读接口占位，
不复制证书/nginx 规则。
"""
from __future__ import annotations

import os

from . import errors
from .errors import ServiceError

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")
SCOPES = ("all", "pcc", "kernels", "share", "subscriptions", "nodes", "argo")


def _role_or_error() -> str:
    from .. import role
    try:
        return role.current()
    except RuntimeError as e:
        raise ServiceError("DEPENDENCY_MISSING",
                           f"PCC 角色未配置/非法：{e}", exit_code=7) from None


def _probe_cores(role: str) -> list[dict]:
    from .. import readers
    out: list[dict] = []
    for (pid, r), fn in readers.PROBES.items():
        if r != role:
            continue
        try:
            rep = fn()
            d = rep.to_dict()
        except Exception as e:  # noqa: BLE001
            d = {"project_id": pid, "role": r, "installed": False,
                 "state_health": "unknown",
                 "last_error": f"probe crashed: {type(e).__name__}: {e}"}
        d["kernel"] = pid
        out.append(d)
    return out


def _counts(ctx) -> dict:
    out = {"cores": 0, "nodes": {}, "subscriptions": 0,
           "active_subscriptions": 0, "tasks": 0}
    try:
        out["cores"] = int(ctx.db.scalar("SELECT COUNT(*) FROM cores", (), 0) or 0)
        for r in ctx.db.q("SELECT project_id, COUNT(*) AS n FROM nodes GROUP BY project_id"):
            out["nodes"][str(r["project_id"])] = int(r["n"] or 0)
        out["subscriptions"] = int(ctx.db.scalar(
            "SELECT COUNT(*) FROM subscriptions", (), 0) or 0)
        out["active_subscriptions"] = int(ctx.db.scalar(
            "SELECT COUNT(*) FROM subscriptions WHERE state='active'", (), 0) or 0)
        out["tasks"] = int(ctx.db.scalar("SELECT COUNT(*) FROM tasks", (), 0) or 0)
    except Exception as e:  # noqa: BLE001 —— 旧库/空库/只读异常要如实显示
        out["error"] = errors.sanitize_text(f"{type(e).__name__}: {e}")
    return out


@errors.trap
def status(ctx) -> dict:
    """只读状态：版本/角色/DB/Web(headless)/节点订阅计数/内核探测摘要。"""
    from .. import version
    from ..config import CONFIG
    role = _role_or_error()
    info = version.build_info()
    db_exists = os.path.isfile(CONFIG.db_path)
    web_dist = CONFIG.web_dist
    cores = _probe_cores(role)
    counts = _counts(ctx)
    return {
        "role": role,
        "version": info.get("version"),
        "release": info.get("release"),
        "pin": info.get("pin"),
        "commit": info.get("commit"),
        "root": CONFIG.install_root,
        "data_dir": CONFIG.data_dir,
        "db": {"path": CONFIG.db_path, "exists": db_exists,
               "read_only": bool(getattr(ctx.db, "read_only", False))},
        "web": {"dist_path": web_dist, "dist_present": os.path.isdir(web_dist),
                "headless": not os.path.isdir(web_dist),
                "note": "Web UI 静态产物可省略；API 与 /sub 订阅端点仍由 pcc-server 提供"
                        if not os.path.isdir(web_dist) else ""},
        "base_path": CONFIG.mount_path,
        "counts": counts,
        "cores": cores,
        "kernels": [c for c in cores if c.get("project_id") in KERNELS],
    }


def _check(checks: list, cid: str, ok: bool, *, severity: str = "info",
           evidence=None, next_step: str = "") -> None:
    checks.append({"id": cid, "ok": bool(ok), "severity": severity,
                   "evidence": evidence if evidence is not None else "",
                   "next": next_step})


def _share_check(checks: list, cores_by_id: dict, role: str) -> None:
    if role != "server":
        _check(checks, "share.service", True, severity="info",
               evidence="client 角色不签发分享（由服务端负责）")
        return
    rep = cores_by_id.get("share-service") or {}
    installed = bool(rep.get("installed"))
    if not installed:
        _check(checks, "share.service", False, severity="fail",
               evidence=rep.get("last_error") or "Share-Service 未安装",
               next_step="安装并启用共享服务（分享/订阅的 /share 依赖它）")
        return
    _check(checks, "share.service", True, severity="info",
           evidence={"installed": True, "service_status": rep.get("service_status"),
                     "version": rep.get("project_version")})
    try:
        from .. import builtins as bi
        logs: list[str] = []
        h = bi.BUILTINS["share.health"]({}, lambda *a, **k: None, lambda *a, **k: None)
        ok = bool((h or {}).get("ok"))
        _check(checks, "share.health", ok, severity="fail" if not ok else "info",
               evidence={"status": (h or {}).get("status"),
                         "port": (h or {}).get("port")},
               next_step="" if ok else "检查共享服务是否在运行、管理 token 是否可读")
    except Exception as e:  # noqa: BLE001
        _check(checks, "share.health", False, severity="fail",
               evidence=errors.sanitize_text(f"{type(e).__name__}: {e}"),
               next_step="查看共享服务日志/管理 token")
    try:
        from .. import builtins as bi
        data = bi._read_shares(lambda *a, **k: None, owner="pcc")
        _check(checks, "share.list", True, severity="info",
               evidence={"pcc_shares": len(data)})
    except Exception as e:  # noqa: BLE001
        _check(checks, "share.list", False, severity="fail",
               evidence=errors.sanitize_text(f"{type(e).__name__}: {e}"),
               next_step="检查共享服务健康与 provider 权限")


def _subscription_check(checks: list, ctx, role: str) -> None:
    if role != "server":
        _check(checks, "subscriptions", True, severity="info",
               evidence="client 角色消费订阅，不在本机签发")
        return
    try:
        rows = ctx.db.q("SELECT * FROM subscriptions ORDER BY created_at DESC")
        active = [r for r in rows if r["state"] == "active"]
        _check(checks, "subscriptions", True, severity="info",
               evidence={"count": len(rows), "active": len(active),
                         "channels": [(r["kernels"] or "") for r in active[:5]]})
    except Exception as e:  # noqa: BLE001
        _check(checks, "subscriptions", False, severity="fail",
               evidence=errors.sanitize_text(f"{type(e).__name__}: {e}"))
    try:
        from .. import sub_content
        st = sub_content.dump_status()
        _check(checks, "subscriptions.channels", True, severity="info",
               evidence=st if isinstance(st, dict) else {})
    except Exception as e:  # noqa: BLE001
        _check(checks, "subscriptions.channels", False, severity="warn",
               evidence=errors.sanitize_text(f"{type(e).__name__}: {e}"))


@errors.trap
def verify(ctx, *, scope: str = "all", deep: bool = False) -> dict:
    """只读验收集合；返回 ``checks[]`` 与 ``ok``（不写库、不修复）。"""
    from .. import readers
    from .. import role as role_mod
    from .. import kernelcli
    from .. import version
    from ..config import CONFIG

    scopes = [s.strip().lower() for s in str(scope or "all").split(",") if s.strip()]
    if not scopes:
        scopes = ["all"]
    for s in scopes:
        if s not in SCOPES:
            raise ServiceError("INVALID_ARGUMENT",
                               f"未知 scope：{s}（可用：{' / '.join(SCOPES)}）",
                               exit_code=2)
    want_all = "all" in scopes
    role = _role_or_error()
    checks: list[dict] = []

    if want_all or "pcc" in scopes:
        _check(checks, "role", True, severity="info",
               evidence={"role": role, "version": version.build_info()})
        db_exists = os.path.isfile(CONFIG.db_path)
        _check(checks, "pcc.db", db_exists, severity="fail" if not db_exists else "info",
               evidence={"path": CONFIG.db_path, "exists": db_exists},
               next_step="" if db_exists else "先运行安装/初始化（install.sh / pcc install）")
        try:
            ctx.db.q1("SELECT value FROM meta WHERE key='schema_version'")
            _check(checks, "pcc.db.read", True, severity="info",
                   evidence={"read_only": bool(getattr(ctx.db, "read_only", False))})
        except Exception as e:  # noqa: BLE001
            _check(checks, "pcc.db.read", False, severity="fail",
                   evidence=errors.sanitize_text(f"{type(e).__name__}: {e}"))
        dist_ok = os.path.isdir(CONFIG.web_dist)
        _check(checks, "pcc.web_dist", True,
               severity="info",
               evidence={"present": dist_ok,
                         "headless": not dist_ok,
                         "note": "" if dist_ok else
                         "Web UI 未安装（headless）：API 与 /sub 订阅端点仍由 pcc-server 提供"},
               next_step="" if dist_ok else "如需浏览器面板：重装/更新时不要加 --no-web")
        unit = "pcc-server.service" if role == "server" else "pcc-client.service"
        try:
            st = readers.systemd_state(unit)
        except Exception:  # noqa: BLE001
            st = "unknown"
        _check(checks, "pcc.service", st == "active",
               severity="info" if st == "active" else "warn",
               evidence={"unit": unit, "state": st},
               next_step="" if st == "active" else
               "确认 pcc-server/pcc-client 服务存在并在运行（订阅下发依赖它）")

    cores = _probe_cores(role) if (want_all or "kernels" in scopes
                                   or "share" in scopes or "argo" in scopes) else []
    by_id = {str(c.get("project_id")): c for c in cores}

    if want_all or "kernels" in scopes:
        for k in KERNELS:
            rep = by_id.get(k) or {}
            installed = bool(rep.get("installed"))
            health = str(rep.get("state_health") or "unknown")
            _check(checks, f"kernel.{k}.installed", installed,
                   severity="fail" if not installed else "info",
                   evidence={"installed": installed,
                             "version": rep.get("engine_version")
                             or rep.get("project_version"),
                             "service_status": rep.get("service_status"),
                             "state_health": health,
                             "last_error": rep.get("last_error"),
                             "health_reason": rep.get("health_reason")},
                   next_step="" if installed else
                   f"pcc kernel install --kernel {k} --yes")
            if installed:
                _check(checks, f"kernel.{k}.health", health == "ok",
                       severity="info" if health == "ok" else "fail",
                       evidence={"state_health": health,
                                 "health_reason": rep.get("health_reason"),
                                 "service_status": rep.get("service_status")},
                       next_step="" if health == "ok" else
                       "查看服务状态/日志后收敛服务（pcc kernel status）")
            try:
                kctl = kernelcli.find_kctl(k)
            except Exception:  # noqa: BLE001
                kctl = ""
            _check(checks, f"kernel.{k}.kctl", bool(kctl),
                   severity="info" if kctl else "warn",
                   evidence={"path": kctl or ""},
                   next_step="" if kctl else
                   "重装/更新 PCC 会分发 vendor/kctl；或确认内核安装根正确")

    if want_all or "share" in scopes:
        _share_check(checks, by_id, role)

    if want_all or "subscriptions" in scopes:
        _subscription_check(checks, ctx, role)

    if want_all or "nodes" in scopes:
        counts = _counts(ctx)
        total_nodes = sum(int(v) for v in (counts.get("nodes") or {}).values())
        _check(checks, "nodes", not bool(counts.get("error")), severity="info",
               evidence={"total": total_nodes,
                         "by_kernel": counts.get("nodes") or {},
                         "error": counts.get("error") or ""})
        if role == "server":
            try:
                from .. import kernelcli as _kc
                _check(checks, "nodes.ledger", True, severity="info",
                       evidence={"note": "节点以内核产物为准；DB 仅索引",
                                 "kctl": {k: bool(_kc.find_kctl(k)) for k in KERNELS}})
            except Exception:  # noqa: BLE001
                pass

    if want_all or "argo" in scopes:
        rep = by_id.get("argo") or {}
        installed = bool(rep.get("installed"))
        _check(checks, "argo", True, severity="info" if installed else "warn",
               evidence={"installed": installed,
                         "service_status": rep.get("service_status"),
                         "domain": rep.get("domain"),
                         "last_error": rep.get("last_error")},
               next_step="" if installed else "可选组件；需要公网隧道时再安装/启用")

    if deep:
        try:
            summary = {}
            for k, item in (kernelcli.status_all(refresh=True) or {}).items():
                summary[k] = {"available": bool((item or {}).get("available")),
                              "root": (item or {}).get("root") or "",
                              "supported": len((item or {}).get("supported") or []),
                              "unsupported": len((item or {}).get("unsupported") or [])}
            checks.append({"id": "deep.kctl", "ok": True, "severity": "info",
                           "evidence": summary, "next": ""})
        except Exception as e:  # noqa: BLE001
            checks.append({"id": "deep.kctl", "ok": False, "severity": "warn",
                           "evidence": errors.sanitize_text(f"{type(e).__name__}: {e}"),
                           "next": ""})

    failed = [c for c in checks if not c["ok"] and c["severity"] == "fail"]
    warnings = [c for c in checks if not c["ok"] and c["severity"] == "warn"]
    return {"ok": not failed, "scope": scopes, "deep": bool(deep),
            "role": role, "checks": checks, "failures": [c["id"] for c in failed],
            "warnings": [c["id"] for c in warnings]}
