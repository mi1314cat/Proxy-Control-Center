"""一次性拉取密钥：服务端只产出与记账，配置由客户端自己拉走。

模型：
  管理端生成密钥（触发一次 bundle 构建）
    → 密钥就绪后给出一个链接
    → 客户端用该链接拉一次（严格一次性，拉完立即作废）
    → 服务端只记录一条拉取日志

一个链接默认包含四个内核的客户端配置；也可以只包含其中某几个。
"""
from __future__ import annotations

import json
import os
import time

from . import readers
from . import role as role_mod
from . import selfhost
from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, not_found
from .web import Request

# 代理内核只有这四个。分享服务是独立服务，不是内核。
KERNELS = ["xray", "mihomo", "sing-box", "hysteria2"]
#: 显示名只从 readers 取（后端唯一真源，别在这里再抄一份字面量）
KERNEL_LABEL = readers.KERNEL_LABEL


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ 生成
    @router.post("/api/pull-keys", auth="admin")
    def create_key(req: Request):
        # 签发/撤销一次性拉取密钥 = 服务端内核控制面的写操作：它会驱动
        # `bundle.build` 去读服务端内核产物，并在 pull_keys 台账里写记录。
        # 能力口径用 cores.server.control（服务器端内核控制），而不是
        # subscription.issue：后者是四合一订阅 token 的签发（写 subscriptions
        # 表），与这里"打包服务端内核产物"不是同一件事（审核发现 B4）。
        role_mod.require_capability("cores.server.control")
        body = req.json()
        label = str(body.get("label") or "").strip()[:120]
        wanted = body.get("kernels") or KERNELS
        if not isinstance(wanted, list):
            raise bad_request("kernels must be a list")
        kernels = [k for k in wanted if k in KERNELS]
        if not kernels:
            raise bad_request(f"kernels must contain at least one of {KERNELS}")

        host_id = (body.get("host_id") or "").strip()
        if not host_id:
            # 默认用本机（已安装服务端内核、且在线的真实主机）。
            # 历史远程主机行只读保留，绝不作为默认执行目标。
            row = ctx.db.q1(
                "SELECT c.host_id FROM cores c JOIN hosts h ON h.id=c.host_id "
                "WHERE c.installed=1 AND c.role='server' "
                "AND c.project_id IN ('xray','mihomo','sing-box','hysteria2') "
                "AND h.kind='local' AND (h.transport IS NULL OR h.transport='' "
                "OR h.transport='local') "
                "ORDER BY c.last_check DESC LIMIT 1")
            host_id = row["host_id"] if row else ""
        if not host_id:
            raise conflict("no host has any proxy core server installed yet")
        host = ctx.host_or_404(host_id)
        allowed, why = selfhost.execution_supported(host)
        if not allowed:
            raise ApiError(409, "remote_execution_unsupported", why,
                           {"supported": False, "host_id": host_id,
                            "kind": host.get("kind"),
                            "transport": host.get("transport")})
        reachable, why = util.host_reachable(host)
        if not reachable:
            raise ApiError(409, "host_unreachable",
                           f"主机 {host['name']} 当前不可达（执行器无法运行）：{why}")

        key = util.new_token(32)
        kid = util.new_id("pull", 10)
        ctx.db.insert("pull_keys", {
            "id": kid, "key_hash": __import__("hashlib").sha256(key.encode()).hexdigest(),
            "label": label or f"pull-{time.strftime('%m%d-%H%M')}",
            "state": "building", "host_id": host_id,
            "kernels": util.dumps(kernels), "created_by": req.ctx["user"]["username"],
            "created_at": util.now(),
        })
        tid = ctx.hub.create_task(
            "bundle.build", host_id, "share-service", None,
            {"kernels": ",".join(kernels)},
            title="生成客户端配置包", created_by=req.ctx["user"]["username"])
        ctx.db.update("pull_keys", "id", kid, {"error": tid})  # stash task id while building
        ctx.db.audit(req.ctx["user"]["username"], "pullkey.create", target=kid,
                     ip=req.client_ip, detail={"kernels": kernels, "host": host_id})
        return {"id": kid, "key": key, "state": "building", "task_id": tid,
                "kernels": kernels, "host": host["name"],
                "hint": "构建完成后密钥可用；链接只显示一次，请立即复制。"}

    # ------------------------------------------------------------------ 列表
    @router.get("/api/pull-keys")
    def list_keys(req: Request):
        _reconcile(ctx)
        rows = ctx.db.q("SELECT id,label,state,host_id,kernels,error,created_by,"
                        "created_at,ready_at,used_at,used_ip,used_by FROM pull_keys "
                        "ORDER BY created_at DESC LIMIT 200")
        out = []
        for r in rows:
            d = to_dict(r)
            d["kernels"] = util.loads(d.get("kernels"), []) or []
            if d["state"] == "ready":
                d["pull_url"] = f"/api/pull/<密钥>"
            out.append(d)
        return {"keys": out, "kernels": KERNELS}

    @router.delete("/api/pull-keys/{key_id}", auth="admin")
    def revoke_key(req: Request, key_id: str):
        role_mod.require_capability("cores.server.control")
        row = ctx.db.q1("SELECT * FROM pull_keys WHERE id=?", (key_id,))
        if row is None:
            raise not_found("unknown key")
        if row["state"] == "used":
            raise conflict("key already consumed; it cannot be revoked")
        ctx.db.update("pull_keys", "id", key_id, {"state": "revoked", "payload": None})
        ctx.db.audit(req.ctx["user"]["username"], "pullkey.revoke", target=key_id,
                     ip=req.client_ip)
        return {"ok": True}

    # ------------------------------------------------------------------ 拉取日志
    @router.get("/api/pull-log")
    def pull_log(req: Request):
        limit = min(req.q_int("limit", 200), 1000)
        rows = ctx.db.q("SELECT * FROM pull_log ORDER BY ts DESC LIMIT ?", (limit,))
        return {"entries": [to_dict(r) for r in rows]}

    # ------------------------------------------------------------------ 公开拉取
    @router.get("/api/pull/{key}", auth="public")
    def pull(req: Request, key: str):
        """客户端用一次性密钥拉取。严格一次性：先原子作废，再返回内容。"""
        ip = req.client_ip
        ua = req.header("user-agent")[:200]
        kh = __import__("hashlib").sha256(key.encode()).hexdigest()
        row = ctx.db.q1("SELECT * FROM pull_keys WHERE key_hash=?", (kh,))
        now = util.now()

        def _log(result: str, detail: str = "", kid: str = "", label: str = "",
                 kernels: str = "", size: int = 0):
            ctx.db.insert("pull_log", {
                "ts": now, "key_id": kid, "label": label, "ip": ip, "ua": ua,
                "kernels": kernels, "bytes": size, "result": result, "detail": detail,
            })

        if row is None:
            _log("rejected", "unknown key")
            raise ApiError(404, "unknown_key", "unknown or expired key")
        if row["state"] == "revoked":
            _log("rejected", "revoked key", row["id"], row["label"])
            raise ApiError(410, "revoked", "this key was revoked")
        if row["state"] == "used":
            _log("rejected", "key already used", row["id"], row["label"],
                 row["kernels"] or "")
            raise ApiError(410, "already_used",
                           f"this key was already used at "
                           f"{util.now_iso(row['used_at'])} - ask for a new one")
        if row["state"] != "ready":
            _log("rejected", f"key not ready ({row['state']})", row["id"], row["label"])
            raise ApiError(409, "not_ready",
                           f"the bundle is not ready yet (state={row['state']})")

        # 原子消费：只有把 ready→used 抢到的那一次请求能返回内容
        n = ctx.db.execute(
            "UPDATE pull_keys SET state='used', used_at=?, used_ip=?, used_by=? "
            "WHERE id=? AND state='ready'", (now, ip, ua, row["id"]))
        fresh = ctx.db.q1("SELECT * FROM pull_keys WHERE id=?", (row["id"],))
        if n == 0:
            _log("rejected", "lost the race (concurrent pull)", row["id"], row["label"])
            raise ApiError(410, "already_used", "this key was already used")

        payload = util.loads(fresh["payload"], None)
        if not payload:
            _log("failed", "bundle payload missing", row["id"], row["label"])
            raise ApiError(500, "bundle_missing", "the bundle payload is missing")

        want = [k for k in (req.q("kernels") or "").split(",") if k in KERNELS]
        bundle = dict(payload)
        if want:
            bundle["kernels"] = {k: v for k, v in payload["kernels"].items() if k in want}
            if not bundle["kernels"]:
                _log("rejected", f"requested kernels not in bundle: {want}",
                     row["id"], row["label"])
                raise ApiError(404, "no_such_kernel",
                               f"this key does not carry {want}")
        body = util.dumps(bundle)
        _log("ok", "", row["id"], row["label"],
             ",".join(bundle["kernels"].keys()), len(body.encode()))
        ctx.db.audit(f"pull:{ip}", "pullkey.use", target=row["id"],
                     detail={"kernels": list(bundle["kernels"].keys()), "bytes": len(body)})
        # 用完即清空快照，避免数据长期滞留
        ctx.db.update("pull_keys", "id", row["id"], {"payload": None})
        from .web import json_response
        return json_response(bundle, headers=[
            ("Cache-Control", "no-store"),
            ("X-PCC-Bundle", bundle.get("bundle_id", "")),
        ])


# --------------------------------------------------------------------------- 内部
def _reconcile(ctx: Ctx) -> None:
    """把构建任务的终态同步到密钥上。"""
    rows = ctx.db.q("SELECT id, error FROM pull_keys WHERE state='building'")
    for r in rows:
        tid = r["error"]
        if not tid:
            continue
        task = ctx.db.q1("SELECT state, result, error FROM tasks WHERE id=?", (tid,))
        if task is None:
            ctx.db.update("pull_keys", "id", r["id"],
                          {"state": "failed", "error": "build task vanished"})
            continue
        if task["state"] == "succeeded":
            res = util.loads(task["result"], {}) or {}
            bundle = res.get("bundle")
            if not bundle:
                ctx.db.update("pull_keys", "id", r["id"],
                              {"state": "failed", "error": "构建任务没有返回 bundle"})
                continue
            ctx.db.update("pull_keys", "id", r["id"], {
                "state": "ready", "payload": util.dumps(bundle),
                "kernels": util.dumps(sorted(bundle.get("kernels", {}).keys())),
                "ready_at": util.now(), "error": None,
            })
        elif task["state"] in ("failed", "cancelled", "timeout"):
            ctx.db.update("pull_keys", "id", r["id"],
                          {"state": "failed",
                           "error": (task["error"] or "build failed")[:2000]})
