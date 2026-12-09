"""MCP 接入层：给外部 Agent 用的**独立凭据**与工具入口。

设计约束（来自项目负责人的要求 + 安全评审）：

1. **独立 token**：不复用网页登录会话。MCP 是长期凭据，必须能单独签发、吊销、
   限权；拿到它**不等于**拿到浏览器会话的权限。
2. **分档 scope**：`ro`（只读）/ `rw`（节点级写：建/启停）/ `admin`（高危：删节点、
   装内核、改设置）。写工具在 token 没有对应 scope 时**根本不注册**
   （`tools/list` 按授权裁剪），而不是注册后靠客户端自觉。
3. **逐次审计**：每次工具调用写 `audit`，actor 形如 `mcp:<token 名>`。
4. **不提供原始 `call_api`**：3X-UI 的教训是通用转发能把 Token 增删/DB 导入导出
   这类没做工具的路由也翻出来，攻击面无法收敛。这里只做**白名单工具**。
5. 默认**关闭**：没有 token 时端点直接 404（不暴露"这里有个 MCP"）。

本模块先落地 token 台账与 CLI（`proxyctl mcp token ...`）；
协议端点（JSON-RPC / tools）在下一步接上，见 `MCP_ENABLED` 开关。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time

from . import util

#: 速率限制：按 scope 分档（安全设计 §4-D）
RATE_LIMIT = {"ro": (60, 60.0), "rw": (10, 60.0), "admin": (3, 3600.0)}

#: token 明文前缀：便于在日志/配置里一眼认出"这是 MCP 凭据"，也便于泄漏扫描
TOKEN_PREFIX = "pccmcp_"

#: scope 档位（顺序即强弱，`has()` 按包含关系判断）
SCOPE_RO = "ro"
SCOPE_RW = "rw"
SCOPE_ADMIN = "admin"
SCOPES = (SCOPE_RO, SCOPE_RW, SCOPE_ADMIN)

#: 每种 scope 隐含的下级 scope（rw 天然含 ro，admin 含 rw+ro）
_IMPLIED = {SCOPE_RO: {SCOPE_RO}, SCOPE_RW: {SCOPE_RO, SCOPE_RW},
            SCOPE_ADMIN: {SCOPE_RO, SCOPE_RW, SCOPE_ADMIN}}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _parse_scopes(raw) -> list[str]:
    """把入参收敛成合法的 scope 列表（去重、保序、拒绝未知值）。"""
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    for item in items:
        for part in str(item).split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name not in SCOPES:
                raise util.bad_request(
                    f"未知 scope: {name}（可选 {', '.join(SCOPES)}）")
            if name not in out:
                out.append(name)
    if not out:
        raise util.bad_request("至少给一个 scope")
    return out


def has(row: dict, scope: str) -> bool:
    """token 是否具备某档权限（含隐含关系）。"""
    scopes = row.get("scopes") or []
    if isinstance(scopes, str):
        try:
            scopes = json.loads(scopes)
        except Exception:  # noqa: BLE001
            scopes = []
    return any(scope in _IMPLIED.get(s, {s}) for s in scopes)


def create(ctx, name: str, scopes, created_by: str = "cli", note: str = "") -> tuple[dict, str]:
    """签发一个 token。返回 (数据库行, 明文)。**明文只在这里出现一次**。"""
    label = (name or "").strip()
    if not label:
        raise util.bad_request("token 需要一个名字（便于在审计里认人）")
    if len(label) > 64:
        raise util.bad_request("token 名字太长（<=64）")
    scope_list = _parse_scopes(scopes)
    token = TOKEN_PREFIX + secrets.token_hex(24)
    now = time.time()
    row = {
        "id": "mcp_" + secrets.token_hex(8),
        "name": label,
        "token_hash": _hash(token),
        "token_hint": token[:len(TOKEN_PREFIX) + 6],
        "scopes": json.dumps(scope_list),
        "disabled": 0,
        "created_by": created_by,
        "created_at": now,
        "note": (note or "")[:200] or None,
    }
    ctx.db.insert("mcp_tokens", row)
    return row, token


def list_tokens(ctx) -> list[dict]:
    rows = [dict(r) for r in ctx.db.q(
        "SELECT id,name,token_hint,scopes,disabled,created_by,"
        "created_at,last_used_at,last_ip,note FROM mcp_tokens "
        "ORDER BY created_at DESC")]
    for row in rows:
        try:
            row["scopes"] = json.loads(row.get("scopes") or "[]")
        except Exception:  # noqa: BLE001
            row["scopes"] = []
        row.pop("token_hash", None)
    return rows


def revoke(ctx, token_id: str) -> bool:
    row = ctx.db.q1("SELECT id FROM mcp_tokens WHERE id=?", (token_id,))
    if not row:
        return False
    ctx.db.execute("DELETE FROM mcp_tokens WHERE id=?", (token_id,))
    return True


def arm(ctx, token_id: str, minutes: int = 15) -> dict:
    """给某个 token 开一个高危时间窗（默认 15 分钟）。**由人在 CLI 上执行**。

    为什么不做成 MCP 工具：如果 Agent 能自己续期，这个闸门就等于没有。
    """
    row = ctx.db.q1("SELECT id,name FROM mcp_tokens WHERE id=?", (token_id,))
    if not row:
        raise util.bad_request(f"没有这个 token: {token_id}")
    minutes = max(1, min(int(minutes or 15), 60))
    until = time.time() + minutes * 60
    ctx.db.update("mcp_tokens", "id", token_id, {"armed_until": until})
    return {"ok": True, "id": token_id, "name": dict(row).get("name"),
            "armed_until": until, "minutes": minutes}


def is_armed(row: dict) -> bool:
    try:
        return float((row or {}).get("armed_until") or 0) > time.time()
    except Exception:  # noqa: BLE001
        return False


def verify(ctx, token: str, ip: str = "") -> dict | None:
    """校验 Bearer token：存在、未禁用 → 记一次使用时间/IP。"""
    token = (token or "").strip()
    if not token.startswith(TOKEN_PREFIX):
        return None
    found = ctx.db.q1("SELECT * FROM mcp_tokens WHERE token_hash=?", (_hash(token),))
    if not found:
        return None
    row = dict(found)
    if int(row.get("disabled") or 0):
        return None
    try:
        ctx.db.update("mcp_tokens", "id", row["id"],
                      {"last_used_at": time.time(), "last_ip": ip or None})
    except Exception:  # noqa: BLE001 —— 记账失败不能把请求打回去
        pass
    return row


# --------------------------------------------------------------------- CLI
def _cli(argv: list[str]) -> int:  # pragma: no cover - 命令行入口
    import argparse
    ap = argparse.ArgumentParser(prog="pcc-mcp", description="PCC MCP 凭据管理")
    ap.add_argument("--data-dir", default="")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_tok = sub.add_parser("token", help="管理 MCP token")
    tok_sub = p_tok.add_subparsers(dest="tok_cmd", required=True)
    t_new = tok_sub.add_parser("create", help="签发 token（明文只打印一次）")
    t_new.add_argument("--name", required=True)
    t_new.add_argument("--scope", default="ro", help="ro / rw / admin，可逗号分隔")
    t_new.add_argument("--note", default="")
    t_new.add_argument("--by", default="cli")
    tok_sub.add_parser("list", help="列出 token（不显示明文）")
    t_rev = tok_sub.add_parser("revoke", help="吊销 token")
    t_rev.add_argument("--id", required=True)
    t_arm = tok_sub.add_parser("arm", help="给 token 开高危时间窗（默认 15 分钟）")
    t_arm.add_argument("--id", required=True)
    t_arm.add_argument("--minutes", type=int, default=15)

    args = ap.parse_args(argv)

    import os
    import types
    from .config import CONFIG
    from .db import Database

    data_dir = args.data_dir or CONFIG.data_dir
    ctx = types.SimpleNamespace(  # 只需要 db 的轻量上下文
        db=Database(os.path.join(data_dir, "pcc.db")))
    ctx.db.init()                 # 建表（幂等）：CLI 可能先于面板首次运行

    if args.cmd == "token" and args.tok_cmd == "create":
        row, token = create(ctx, args.name, args.scope, created_by=args.by,
                            note=args.note)
        print(json.dumps({"ok": True, "id": row["id"], "name": row["name"],
                          "scopes": json.loads(row["scopes"]),
                          "token": token,
                          "warning": "明文只显示这一次，请立刻存到 Agent 的配置里"},
                         ensure_ascii=False))
        return 0
    if args.cmd == "token" and args.tok_cmd == "list":
        print(json.dumps({"ok": True, "tokens": list_tokens(ctx)},
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "token" and args.tok_cmd == "arm":
        print(json.dumps(arm(ctx, args.id, args.minutes), ensure_ascii=False))
        return 0
    if args.cmd == "token" and args.tok_cmd == "revoke":
        ok = revoke(ctx, args.id)
        print(json.dumps({"ok": ok, "id": args.id}, ensure_ascii=False))
        return 0 if ok else 1
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli(__import__("sys").argv[1:]))
