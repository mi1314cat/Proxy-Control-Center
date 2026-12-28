"""MCP 端点（阶段 0：审计底座 + 默认关闭 + 凭据校验；工具随后分批注册）。

安全设计见 `handoff/design-2026-12-09/mcp-security.md`。阶段 0 的硬要求：

1. **默认关闭**：库里没有可用 token 时，端点直接 404（不暴露"这里有个 MCP"）。
2. **凭据独立**：只认 `Authorization: Bearer pccmcp_…`，**不接受**网页会话 cookie。
3. **fail-closed 审计**：每次调用先写 `mcp_calls`；写工具（scope 含 rw/admin）若审计
   落库失败，**拒绝执行**（宁可这次失败，也不留无法追溯的写操作）。
4. **不做通用派发**：没有 `call_api` 这种"任意路由"工具；工具只能来自显式注册表。
5. 请求体上限 32 KiB，拒绝 JSON-RPC batch（数组）。

阶段 0 注册表是空的（`tools/list` 返回 []）；ro/rw/admin 工具按设计分批加，
每个工具在注册时就必须声明 scope / 风险级 / 是否需要 confirm。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time

from . import mcp, util

#: 单次请求体上限（MCP 的调用都很小；防止拿端点当上传通道）
MAX_BODY = 32 * 1024

#: JSON-RPC 错误码
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

#: 已注册工具：name -> spec。spec 见 register_tool()。
TOOLS: dict[str, dict] = {}

#: 速率桶：(token_id, tier) -> deque[时间戳]。进程内即可，重启清零无妨。
_BUCKETS: dict[tuple, "deque"] = {}



def _rate_limit(token_row: dict, tier: str) -> None:
    """按 scope 档位限流（ro/rw/admin 三档）。超限抛 429，不执行。"""
    import collections
    limit, window = mcp.RATE_LIMIT.get(tier) or mcp.RATE_LIMIT["ro"]
    now = time.time()
    key = ((token_row or {}).get("id"), tier)
    bucket = _BUCKETS.setdefault(key, collections.deque())
    while bucket and now - bucket[0] > window:
        bucket.popleft()
    if len(bucket) >= limit:
        raise util.ApiError(429, "rate_limited",
                            f"超过速率限制：{tier} {limit} 次/{int(window)}s")
    bucket.append(now)


def register_tool(name: str, *, fn, scope: str, risk: str = "low",
                  roles=("server", "client"), confirm: bool = False,
                  schema: dict | None = None, desc: str = "") -> None:
    """注册一个 MCP 工具（阶段 2 起逐步填充）。

    `scope` 决定"谁能在 tools/list 里看到它"——没有权限的工具**不注册**，
    而不是注册后靠客户端自觉（3X-UI 的教训）。
    """
    if scope not in mcp.SCOPES:
        raise ValueError(f"unknown scope: {scope}")
    TOOLS[name] = {"name": name, "fn": fn, "scope": scope, "risk": risk,
                   "roles": tuple(roles), "confirm": confirm,
                   "schema": schema or {"type": "object", "properties": {}},
                   "desc": desc}


def _audit_call(ctx, *, token_row, tool, scope_used: str = "", result, target: str = "",
                error_code="", duration_ms=0, args=None, jrpc_id="", req=None,
                req_bytes=0, resp_bytes=0) -> bool:
    """写一行 mcp_calls；返回是否成功（写工具据此 fail-closed）。"""
    try:
        args_dump = json.dumps(util.redact(args or {}), ensure_ascii=False)[:1024]
        ctx.db.insert("mcp_calls", {
            "ts": util.now(),
            "call_id": "call_" + hashlib.sha256(
                f"{time.time()}{tool}".encode()).hexdigest()[:12],
            "token_id": (token_row or {}).get("id"),
            "token_name": (token_row or {}).get("name"),
            "tool": tool,
            "scope_used": scope_used,
            "target": (target or "")[:200],
            "result": result,
            "error_code": error_code,
            "duration_ms": int(duration_ms),
            "args_hash": hashlib.sha256(args_dump.encode()).hexdigest()[:32],
            "args_json": args_dump,
            "jsonrpc_id": str(jrpc_id or "")[:64],
            "ua": ((req.headers.get("user-agent") if req else "") or "")[:200],
            "ip": ((req.client_ip if req else "") or "")[:64],
            "req_bytes": int(req_bytes),
            "resp_bytes": int(resp_bytes),
        })
        return True
    except Exception:  # noqa: BLE001
        return False


def _bearer(req) -> str:
    raw = (req.headers.get("authorization") or "").strip()
    if not raw.lower().startswith("bearer "):
        return ""
    return raw[7:].strip()


def _rpc_result(jrpc_id, payload):
    return {"jsonrpc": "2.0", "id": jrpc_id, "result": payload}


def _rpc_error(jrpc_id, code: int, message: str, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": jrpc_id, "error": err}


def _tools_for(token_row) -> list[dict]:
    """按 token scope + 本机角色裁剪工具清单（无权限的工具不出现）。

    角色裁剪也是"不注册"语义：client 实例的 tools/list 里**不该出现**
    pcc.node.create 这种只属于服务端的能力（而不是让它出现在列表里、点了才 403）。
    """
    from . import role as role_mod
    try:
        current = role_mod.current()
    except Exception:  # noqa: BLE001 —— 角色未知时不裁剪，交给运行时闸门兜底
        current = ""
    out = []
    for spec in TOOLS.values():
        if not mcp.has(token_row, spec["scope"]):
            continue
        if current and spec.get("roles") and current not in spec["roles"]:
            continue
        out.append({"name": spec["name"], "description": spec["desc"],
                    "inputSchema": spec["schema"],
                    "annotations": {"readOnlyHint": spec["scope"] == mcp.SCOPE_RO,
                                    "destructiveHint": spec["risk"] in
                                    ("high", "critical")}})
    return out


def _handle_rpc(ctx, body: dict, token_row, req) -> dict:
    jrpc_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}
    t0 = time.time()

    if method == "initialize":
        return _rpc_result(jrpc_id, {
            "protocolVersion": params.get("protocolVersion") or "2026-07-28",
            "serverInfo": {"name": "pcc", "version": "1"},
            "capabilities": {"tools": {"listChanged": False}},
        })
    if method in ("notifications/initialized", "ping"):
        return _rpc_result(jrpc_id, {})
    if method == "tools/list":
        try:
            _rate_limit(token_row, mcp.SCOPE_RO)
        except util.ApiError as e:
            _audit_call(ctx, token_row=token_row, tool="tools/list", scope_used="",
                        result="denied", error_code="rate_limited",
                        jrpc_id=jrpc_id, req=req)
            return _rpc_error(jrpc_id, -32000, str(e))
        _audit_call(ctx, token_row=token_row, tool="tools/list", scope_used="",
                    result="ok", duration_ms=(time.time() - t0) * 1000,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_result(jrpc_id, {"tools": _tools_for(token_row)})
    if method != "tools/call":
        return _rpc_error(jrpc_id, METHOD_NOT_FOUND, f"unknown method: {method}")

    name = str(params.get("name") or "")
    args = params.get("arguments") or {}
    spec = TOOLS.get(name)
    if spec is None or not mcp.has(token_row, spec["scope"]):
        # 没有权限 / 不存在：一律当作"不存在"回，避免探测工具清单
        _audit_call(ctx, token_row=token_row, tool=name, scope_used="",
                    result="denied", error_code="tool_not_available",
                    duration_ms=(time.time() - t0) * 1000, args=args,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_error(jrpc_id, INVALID_PARAMS, f"unknown tool: {name}")

    # 速率限制按工具档位：只读 60/min、可写 10/min、高危 3/h
    try:
        _rate_limit(token_row, spec["scope"])
    except util.ApiError as e:
        _audit_call(ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
                    result="denied", error_code="rate_limited",
                    duration_ms=(time.time() - t0) * 1000, args=args,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_error(jrpc_id, -32000, str(e))

    # 高危（admin）：必须由人先 arm 一个时间窗，否则拒绝（防"签发即长期全权"）
    if spec["scope"] == mcp.SCOPE_ADMIN and not mcp.is_armed(token_row):
        _audit_call(ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
                    result="denied", error_code="not_armed",
                    duration_ms=(time.time() - t0) * 1000, args=args,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_error(jrpc_id, -32000,
                          "高危操作需要先由人在命令行执行 proxyctl mcp token arm --id <id>")

    is_write = spec["scope"] != mcp.SCOPE_RO
    # 写工具：审计先落库，落不进去就不执行（fail-closed）
    if is_write and not _audit_call(
            ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
            result="ok", duration_ms=0, args=args, jrpc_id=jrpc_id, req=req):
        return _rpc_error(jrpc_id, INTERNAL_ERROR,
                          "审计写入失败，写操作已拒绝（fail-closed）")
    try:
        out = spec["fn"](ctx, args, token_row)
    except util.ApiError as e:
        _audit_call(ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
                    result="error", error_code=str(getattr(e, "code", "error")),
                    duration_ms=(time.time() - t0) * 1000, args=args,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_error(jrpc_id, INTERNAL_ERROR, str(e))
    except Exception as e:  # noqa: BLE001
        _audit_call(ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
                    result="error", error_code=type(e).__name__,
                    duration_ms=(time.time() - t0) * 1000, args=args,
                    jrpc_id=jrpc_id, req=req)
        return _rpc_error(jrpc_id, INTERNAL_ERROR, f"{type(e).__name__}: {e}")
    if not is_write:
        _audit_call(ctx, token_row=token_row, tool=name, scope_used=spec["scope"],
                    result="ok", duration_ms=(time.time() - t0) * 1000,
                    args=args, jrpc_id=jrpc_id, req=req)
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return _rpc_result(jrpc_id, {"content": [{"type": "text", "text": text}],
                                 "isError": False})


def _register_read_only_tools() -> None:
    """注册阶段 1 的只读工具（重复调用幂等）。"""
    from . import mcp_tools as T

    def add(name, fn, desc, schema=None, risk="low"):
        if name not in TOOLS:
            register_tool(name, fn=fn, scope=mcp.SCOPE_RO, risk=risk,
                          desc=desc, schema=schema)

    add("pcc.unified.projects", T.unified_projects,
        "七个项目统一适配层清单（仓库/CLI 入口/统一动作），只读")
    add("pcc.unified.argo_matrix", T.unified_argo_matrix,
        "ARGO x 内核协议矩阵：哪些协议能进隧道、哪些走直连，只读")
    add("pcc.unified.four_in_one", T.unified_four_in_one,
        "四合一安装/分享/导入编排预览（dry-run 命令清单，不执行）",
        schema={"type": "object", "properties": {
            "flow": {"type": "string"}, "kernels": {"type": "array",
            "items": {"type": "string"}}}})
    add("pcc.integration.status", T.integration_status,
        "外部服务接入状态（电报等预留接口，未配置如实返回），只读",
        schema={"type": "object", "properties": {"service": {"type": "string"}}})
    add("pcc.host.status", T.host_status,
        "本机与已纳管主机的概况（负载/内存/磁盘/角色/在线）；不含路径与环境变量")
    add("pcc.core.status", T.core_status,
        "四个内核 + 隧道项目（argo）的安装/运行/开机自启/版本/健康度/域名；"
        "refresh=true 会先清点一次再回；返回带 scanned_at/stale_seconds 表明数据新鲜度",
        schema={"type": "object", "properties": {
            "project_id": {"type": "string"}, "role": {"type": "string"},
            "refresh": {"type": "boolean"}}})
    add("pcc.node.list", T.node_list,
        "节点列表（名称/协议/传输/安全/地址/端口/状态），limit<=200",
        schema={"type": "object", "properties": {
            "project_id": {"type": "string"}, "role": {"type": "string"},
            "protocol": {"type": "string"}, "host_id": {"type": "string"},
            "q": {"type": "string"}, "limit": {"type": "integer"}}})
    add("pcc.node.get", T.node_get, "按 node_id 取单个节点（白名单字段）",
        schema={"type": "object", "properties": {"node_id": {"type": "string"}},
                "required": ["node_id"]})
    if "pcc.node.plan" not in TOOLS:
        register_tool("pcc.node.plan", fn=T.node_plan, scope=mcp.SCOPE_RO,
                      risk="medium", roles=("server",),
                      desc="只算不做的建节点计划（端口/节点名/每核入口），供先看清再决定")
    add("pcc.task.get", T.task_get, "按 task_id 查任务状态与结果（截断 2KB）",
        schema={"type": "object", "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"]})
    add("pcc.audit.query", T.audit_query,
        "查审计：默认只回本 token 的记录；all=true 需要 admin scope",
        risk="medium", schema={"type": "object", "properties": {
            "limit": {"type": "integer"}, "all": {"type": "boolean"}}})
    # ---- 可逆写（rw）：能改但能改回来 ----
    if "pcc.node.create" not in TOOLS:
        register_tool("pcc.node.create", fn=T.node_create, scope=mcp.SCOPE_RW,
                      risk="high", roles=("server",), confirm=True,
                      desc="按 pcc.node.plan 签发的 plan_id 真正建节点；必须回显 confirm")
    if "pcc.node.schema" not in TOOLS:
        register_tool("pcc.node.schema", fn=T.node_schema_get, scope=mcp.SCOPE_RO,
                      risk="low", roles=("server",),
                      desc="内核自报的建节点字段表（字段/枚举/默认值/联动条件）；"
                           "内核没实现就如实 supported=false，PCC 不编字段",
                      schema={"type": "object", "properties": {
                          "project": {"type": "string"}, "proto": {"type": "string"},
                          "refresh": {"type": "boolean"}},
                          "required": ["project", "proto"]})
    if "pcc.node.create.params" not in TOOLS:
        register_tool("pcc.node.create.params", fn=T.node_create_params,
                      scope=mcp.SCOPE_RW, risk="high", roles=("server",),
                      confirm=True,
                      desc="按内核对字段表带参数建一个节点（rw；必须回显 "
                           "create:<project>:<proto>；同一时间只允许 1 个建节点任务）",
                      schema={"type": "object", "properties": {
                          "project": {"type": "string"}, "proto": {"type": "string"},
                          "params": {"type": "object"}, "confirm": {"type": "string"}},
                          "required": ["project", "proto", "confirm"]})
    if "pcc.subscription.add" not in TOOLS:
        register_tool("pcc.subscription.add", fn=T.subscription_add,
                      scope=mcp.SCOPE_ADMIN, risk="high", roles=("client",), confirm=True,
                      desc="新增客户端订阅源（admin+回显 add:<host>；只允许 https 且拒绝内网地址）",
                      schema={"type": "object", "properties": {
                          "url": {"type": "string"}, "label": {"type": "string"},
                          "prefix": {"type": "string"}, "confirm": {"type": "string"}},
                          "required": ["url", "confirm"]})
    if "pcc.subscription.sync" not in TOOLS:
        register_tool("pcc.subscription.sync", fn=T.subscription_sync,
                      scope=mcp.SCOPE_RW, risk="medium", roles=("client",),
                      desc="同步已存在的客户端订阅源（不能新增 URL；dry_run 只预览）",
                      schema={"type": "object", "properties": {
                          "kernels": {"type": "array", "items": {"type": "string"}},
                          "source_id": {"type": "string"},
                          "dry_run": {"type": "boolean"}}})
    if "pcc.node.delete" not in TOOLS:
        register_tool("pcc.node.delete", fn=T.node_delete, scope=mcp.SCOPE_ADMIN,
                      risk="critical", roles=("server",), confirm=True,
                      desc="删节点（高危：需先 arm；必须回显 project:name；"
                           "目前仅 HY2 有非交互入口，其余会如实拒绝）",
                      schema={"type": "object", "properties": {
                          "project": {"type": "string"}, "name": {"type": "string"},
                          "confirm": {"type": "string"}},
                          "required": ["project", "name", "confirm"]})
    if "pcc.core.install" not in TOOLS:
        register_tool("pcc.core.install", fn=T.core_install, scope=mcp.SCOPE_ADMIN,
                      risk="critical", roles=("server", "client"), confirm=True,
                      desc="安装/更新内核本体（高危：需先 arm；回显 install:<role>:<kernels>）",
                      schema={"type": "object", "properties": {
                          "kernels": {"type": "array", "items": {"type": "string"}},
                          "role": {"type": "string"}, "confirm": {"type": "string"}},
                          "required": ["confirm"]})
    if "pcc.core.service" not in TOOLS:
        register_tool("pcc.core.service", fn=T.core_service, scope=mcp.SCOPE_RW,
                      risk="medium", confirm=False,
                      desc="启停/重启内核（start/stop/restart；HY2 可指定 node）")

    # ---- 隧道（Argo）：能力驱动 ----
    # 隧道只装在服务端实例上（roles=("server",)）：client 实例的 tools/list 里不该出现
    # 一组永远 409 的工具。四个工具都**不写死能力**：argo 的 capabilities 说 supported
    # 就做、说 false 就如实拒绝（例如没装 cloudflared 时 tunnel.start=false）。
    if "pcc.tunnel.status" not in TOOLS:
        register_tool("pcc.tunnel.status", fn=T.tunnel_status, scope=mcp.SCOPE_RO,
                      risk="low", roles=("server",),
                      desc="Argo 隧道全景（只读）：装没装/在不在跑/当前域名/模式/重连次数/"
                           "订阅同步/最近事件；argo 未安装就如实 installed=false + reason",
                      schema={"type": "object", "properties": {
                          "journal": {"type": "integer", "minimum": 0, "maximum": 50}}})
    if "pcc.tunnel.sync" not in TOOLS:
        register_tool("pcc.tunnel.sync", fn=T.tunnel_sync, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server",), confirm=True,
                      desc="把当前域名回写进订阅链路（幂等；必须回显 sync:argo；"
                           "argo 没装/没声明 tunnel.sync 就如实拒绝）",
                      schema={"type": "object", "properties": {
                          "confirm": {"type": "string"}},
                          "required": ["confirm"]})
    if "pcc.tunnel.start" not in TOOLS:
        register_tool("pcc.tunnel.start", fn=T.tunnel_start, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server",), confirm=True,
                      desc="启动隧道 quick|named（必须回显 start:argo:<mode>；"
                           "token 只经环境变量传给 kctl，不进 argv/进程列表）",
                      schema={"type": "object", "properties": {
                          "mode": {"type": "string", "enum": ["quick", "named"]},
                          "token": {"type": "string"},
                          "creds": {"type": "string"},
                          "domain": {"type": "string"},
                          "port": {"type": "integer"},
                          "proto": {"type": "string", "enum": ["http2", "quic"]},
                          "timeout": {"type": "integer"},
                          "confirm": {"type": "string"}},
                          "required": ["confirm"]})
    if "pcc.tunnel.stop" not in TOOLS:
        register_tool("pcc.tunnel.stop", fn=T.tunnel_stop, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server",),
                      desc="停止隧道（幂等：没在跑也算成功；停止后公网域名立刻失效，"
                           "可再用 pcc.tunnel.start 恢复）",
                      schema={"type": "object", "properties": {}})

    # ---- 伪装页（内置静态服务）：服务端单例，client 实例不该出现 ----
    if "pcc.landing.status" not in TOOLS:
        register_tool("pcc.landing.status", fn=T.landing_status, scope=mcp.SCOPE_RO,
                      risk="low", roles=("server",),
                      desc="内置静态伪装页服务状态（只读）：是否在跑 / 127.0.0.1 端口 / "
                           "页面数 / 域名规则；未跑时如实 running=false")
    if "pcc.landing.pages" not in TOOLS:
        register_tool("pcc.landing.pages", fn=T.landing_pages, scope=mcp.SCOPE_RO,
                      risk="low", roles=("server",),
                      desc="伪装页清单（只读）：页面名/大小/绑定域名/内置模板；"
                           "不含数据目录绝对路径")
    if "pcc.landing.start" not in TOOLS:
        register_tool("pcc.landing.start", fn=T.landing_start, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server",), confirm=True,
                      desc="启动（或确认已在跑）伪装页静态服务：单例、只监听 "
                           "127.0.0.1、端口来自 landing.port（默认 18080）；"
                           "被占会自动 +1..+9、再退临时端口并回 requested/bound/"
                           "occupied_by；必须回显 landing:start:<port>",
                      schema={"type": "object", "properties": {
                          "port": {"type": "integer"},
                          "confirm": {"type": "string"}},
                          "required": ["confirm"]})
    if "pcc.landing.port" not in TOOLS:
        register_tool("pcc.landing.port", fn=T.landing_port, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server",), confirm=True,
                      desc="改伪装页服务的首选端口（1024-65535；先探测占用，"
                           "被占就拒绝；运行中会直接切过去并照常回避）；"
                           "必须回显 landing:port:<port>",
                      schema={"type": "object", "properties": {
                          "port": {"type": "integer"},
                          "confirm": {"type": "string"}},
                          "required": ["port", "confirm"]})

    add("pcc.traffic.snapshot", T.traffic_snapshot,
        "用量总览：mihomo 实时总量/内存/按入口聚合/活跃连接；其余内核如实说明读不到的原因",
        risk="medium", schema={"type": "object", "properties": {
            "kernel": {"type": "string"}}})
    add("pcc.latency.probe", T.latency_probe,
        "对 mihomo 的某个 proxy 测一次延迟（目标固定白名单 gstatic/github）",
        risk="medium", schema={"type": "object", "properties": {
            "proxy": {"type": "string"}, "target": {"type": "string"}}})
    add("pcc.proxy.list", T.proxy_list, "mihomo 的 proxy 清单（名字/类型/可用）")

    add("pcc.config.validate", T.config_validate,
        "校验某个内核的配置（走内核自己的 validate；不支持就如实拒绝）",
        risk="medium", schema={"type": "object", "properties": {
            "project": {"type": "string"}}, "required": ["project"]})
    if "pcc.node.export" not in TOOLS:
        register_tool("pcc.node.export", fn=T.node_export, scope=mcp.SCOPE_RW,
                      risk="medium", roles=("server", "client"),
                      desc="导出节点清单（不含密钥；需要 rw scope；内核不支持就拒绝）",
                      schema={"type": "object", "properties": {
                          "project": {"type": "string"}, "name": {"type": "string"}},
                          "required": ["project"]})

    add("pcc.upgrade.status", T.upgrade_status,
        "内核升级流水（上次升级怎么了；真源在内核的 upgrade-history.jsonl）",
        risk="medium", schema={"type": "object", "properties": {
            "project": {"type": "string"}}, "required": ["project"]})
    add("pcc.upgrade.job", T.upgrade_job, "轮询升级任务状态",
        schema={"type": "object", "properties": {
            "project": {"type": "string"}, "job_id": {"type": "string"}},
            "required": ["project", "job_id"]})
    if "pcc.core.upgrade" not in TOOLS:
        register_tool("pcc.core.upgrade", fn=T.upgrade_start, scope=mcp.SCOPE_ADMIN,
                      risk="critical", roles=("server", "client"), confirm=True,
                      desc="升级内核（高危：需先 arm；失败自动回退到旧版本并归因为升级）",
                      schema={"type": "object", "properties": {
                          "project": {"type": "string"}, "to": {"type": "string"},
                          "confirm": {"type": "string"}},
                          "required": ["project", "confirm"]})

    add("pcc.logs.tail", T.logs_tail,
        "读某个内核的日志尾部（<=200 行；输出带不可信数据围栏）",
        risk="medium", schema={"type": "object", "properties": {
            "kernel": {"type": "string"}, "lines": {"type": "integer"}}})


# ================================================== 凭据管理接口（网页会话）
# 端点路径与动作来自 `handoff/design-2026-12-09/mcp-security.md` §2.5：
#   POST   /api/mcp-tokens               创建（明文只出现一次）
#   GET    /api/mcp-tokens               列表（永远不回 secret）
#   POST   /api/mcp-tokens/{id}/rotate   同 id 换 secret（旧 secret 立即失效）
#   DELETE /api/mcp-tokens/{id}          吊销
#   POST   /api/mcp-tokens/{id}/arm      武装高危时间窗 {"minutes":15}（上限 60）
# 这些路由**没有** `mcp=` 标记：MCP 自己不能签发/轮换/吊销凭据（设计 §7 I3），
# 只有网页会话的 admin + CSRF 能调（`auth="admin"` 由 web.App 框架层把关）。
#
# 下面两个读接口**设计文档未定义**，是给面板显示"端点长什么样、谁在调"补的：
#   GET /api/mcp/status   端点地址 / 武装状态 / 工具清单（从 TOOLS 注册表取，不复制第三份）
#   GET /api/mcp/calls    调用日志（读 mcp_calls，支持 limit/offset 与 tool/result 过滤）

#: 调用日志单页上限：再大就等于拿它当导出接口用了
CALLS_MAX_LIMIT = 200


def _mask_ip(ip: str) -> str:
    """来源 IP 脱敏：IPv4 只留前两段，IPv6 只留前三组。

    为什么在服务端脱：`mcp_calls.ip` 是"谁在调这个面板"的线索，面板只需要判断
    "是不是同一来源"；把完整地址发给浏览器，等于让一个日志页变成 IP 台账。
    """
    raw = (ip or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.startswith("::ffff:") and "." in raw:
        raw = raw.rsplit(":", 1)[-1]   # IPv4-mapped：按 IPv4 口径脱
    if ":" in raw:  # IPv6
        if raw.startswith("::"):
            # 压缩写法没有稳定的前三组；只保留"是 IPv6"这一层
            return "::*"
        groups = [g for g in raw.split(":") if g]
        if not groups:
            return "*"
        keep = ":".join(groups[:3])
        return keep + ":*" if keep else ":*"
    parts = raw.split(".")
    if len(parts) == 4:
        return ".".join(parts[:2]) + ".*.*"
    return raw


def _remaining_s(until) -> int:
    """武装窗口还剩多少秒（<=0 表示未武装 / 已过期）。"""
    try:
        return max(0, int(float(until or 0) - time.time()))
    except (TypeError, ValueError):
        return 0


def _scopes_of(row: dict) -> list[str]:
    raw = row.get("scopes") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001 —— 坏数据按"没有权限"处理
            return []
    return [s for s in raw if s in mcp.SCOPES]


def _token_public(row: dict, armed_until=None) -> dict:
    """列表里的一行：**绝不含** token_hash / 明文。

    设计 §2.5 要求列表只回 `prefix` / `name` / `scopes` / `last_used_*` /
    `expires_at`。现有表没有 `expires_at` / `role` / `allowed_cidrs` / `use_count` /
    `revoked_at` 列，本轮不做 schema 迁移（见 docs/29-mcp.md），所以这三个能力
    如实回 `false`，而不是编一个 90 天过期时间骗人。
    """
    until = row.get("armed_until") if armed_until is None else armed_until
    left = _remaining_s(until)
    scopes = _scopes_of(row)
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "prefix": row.get("token_hint") or "",
        "scopes": scopes,
        # admin 与网页登录用户的 admin 不是一回事（设计 §2.4.1 建议 3）
        "admin_scope": mcp.SCOPE_ADMIN in scopes,
        "disabled": bool(int(row.get("disabled") or 0)),
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "last_used_at": row.get("last_used_at"),
        "last_used_ip": _mask_ip(row.get("last_ip") or ""),
        "note": row.get("note") or "",
        "armed_until": until if left > 0 else None,
        "armed_remaining_s": left,
        "expiry_supported": False,
        "role_bound": False,
        "cidr_restricted": False,
    }


def _actor(req) -> str:
    user = (getattr(req, "ctx", None) or {}).get("user") or {}
    return "user:" + str(user.get("username") or "?")


def _mount_of(req) -> str:
    mount = (getattr(req, "ctx", None) or {}).get("mount")
    if mount is None:
        from .config import CONFIG
        mount = CONFIG.mount_path
    return (mount or "").rstrip("/")


def _endpoint_enabled(ctx) -> bool:
    """端点是否"存在"：库里至少有一个未禁用的 token（设计 §2.2 默认关闭）。

    GET 与 POST 必须走同一道门：否则没 token 时 `GET /api/mcp` 回 405、
    `POST` 回 404，扫描者凭一条 GET 就能问出"这里有个 MCP"。
    """
    try:
        row = ctx.db.q1("SELECT COUNT(*) AS n FROM mcp_tokens WHERE disabled=0")
        return bool(row and int(row["n"]) > 0)
    except Exception:  # noqa: BLE001 —— 旧库没有该表时同样当作不存在
        return False


def _endpoint_urls(ctx, req) -> tuple[str, str, str]:
    """端点地址：按当前 base_path 拼（相对路径恒可用，绝对地址尽力而为）。

    绝对地址优先用站点设置里的对外地址（与订阅链接同一份解析），没有就用本次
    请求的 Host —— 反代场景下前者才是对的，所以后者只作兜底。
    """
    mount = _mount_of(req)
    path = f"{mount}/api/mcp" if mount else "/api/mcp"
    base = ""
    try:
        from .api_sub_admin import resolve_public_base
        base = (resolve_public_base(ctx, mount) or "").rstrip("/")
    except Exception:  # noqa: BLE001 —— 解析不到就用请求头兜底，不影响可用性
        base = ""
    if base.startswith("http"):
        # resolve_public_base 已经把挂载前缀补进去了，别再拼一遍（双重前缀 = 全站 404）
        url = base + "/api/mcp" if mount and base.endswith(mount) else base + path
    else:
        host = (req.headers.get("host") or "").strip()
        proto = ""
        try:
            from .web import request_is_https
            if request_is_https(req):
                proto = "https"
        except Exception:  # noqa: BLE001
            proto = ""
        if host and not proto:
            try:
                from .config import CONFIG
                proto = "https" if CONFIG.is_https else "http"
            except Exception:  # noqa: BLE001
                proto = "http"
        url = f"{proto or 'http'}://{host}{path}" if host else path
    return mount, path, url


def register(router, ctx) -> None:
    _register_read_only_tools()

    @router.post("/api/mcp", auth="public")
    def mcp_endpoint(req):
        # 1) 默认关闭：没有可用 token 就当这个端点不存在
        if not _endpoint_enabled(ctx):
            raise util.ApiError(404, "not_found", "Not Found")

        # 2) 独立凭据（只认 Bearer，不认 cookie）
        token = _bearer(req)
        token_row = mcp.verify(ctx, token, ip=req.client_ip) if token else None
        if token_row is None:
            _audit_call(ctx, token_row=None, tool="", result="denied",
                        error_code="unauthorized", req=req)
            raise util.ApiError(401, "unauthorized", "invalid MCP token")

        # 3) 请求体约束 + JSON-RPC 解析
        raw = req.body or b""
        if len(raw) > MAX_BODY:
            _audit_call(ctx, token_row=token_row, tool="", result="denied",
                        error_code="body_too_large", req=req, req_bytes=len(raw))
            raise util.bad_request("请求体过大（<=32KiB）")
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            return _rpc_error(None, PARSE_ERROR, "parse error")
        if isinstance(body, list):
            # 批量请求会让"一次调用=一条审计"失真，直接拒绝
            _audit_call(ctx, token_row=token_row, tool="", result="denied",
                        error_code="batch_not_supported", req=req)
            return _rpc_error(None, INVALID_REQUEST, "batch requests not supported")
        if not isinstance(body, dict):
            return _rpc_error(None, INVALID_REQUEST, "invalid request")

        return _handle_rpc(ctx, body, token_row, req)

    @router.get("/api/mcp", auth="public")
    def mcp_probe(req):
        # 与 POST 同一道门：没有可用 token 时连"405"都不给（否则 GET 探活就能
        # 看出这里有个 MCP 端点）。有 token 时才按规范回 405。
        if not _endpoint_enabled(ctx):
            raise util.ApiError(404, "not_found", "Not Found")
        # 无事件流：按规范返回 405（也让"探活"看不出这是 MCP）
        raise util.ApiError(405, "method_not_allowed", "POST only")

    # ------------------------------------------------------------ 令牌台账
    @router.get("/api/mcp-tokens", auth="admin")
    def list_tokens(req):
        rows = mcp.list_tokens(ctx)   # 这一层已经剔掉了 token_hash
        armed = {r["id"]: r["armed_until"] for r in
                 ctx.db.q("SELECT id, armed_until FROM mcp_tokens")}
        enabled = int(ctx.db.scalar(
            "SELECT COUNT(*) FROM mcp_tokens WHERE disabled=0", (), 0) or 0)
        return {"tokens": [_token_public(r, armed.get(r["id"])) for r in rows],
                "total": len(rows), "enabled": enabled}

    @router.post("/api/mcp-tokens", auth="admin")
    def create_token(req):
        body = req.json()
        name = (body.get("name") or "").strip()
        # 设计文档用 `scopes`，CLI 用 `--scope`；两个都收，收敛交给 mcp.create
        raw_scope = body.get("scopes", body.get("scope")) or mcp.SCOPE_RO
        note = (body.get("note") or "").strip()[:200]
        row, secret = mcp.create(ctx, name, raw_scope,
                                 created_by=_actor(req).split(":", 1)[-1] or "web",
                                 note=note)
        scopes = _scopes_of(row)
        ctx.db.audit(_actor(req), "mcp.token.create", target=row["id"],
                     ip=req.client_ip,
                     detail={"name": row["name"], "scopes": scopes})
        return {"ok": True, "id": row["id"], "name": row["name"],
                "prefix": row.get("token_hint") or "", "scopes": scopes,
                "secret": secret,
                "warning": "明文只显示这一次：服务端只存哈希，关掉弹窗就找不回来了",
                "created_at": row["created_at"]}

    @router.post("/api/mcp-tokens/{token_id}/rotate", auth="admin")
    def rotate_token(req, token_id: str):
        row = ctx.db.q1("SELECT * FROM mcp_tokens WHERE id=?", (token_id,))
        if row is None:
            raise util.not_found(f"没有这个 token: {token_id}")
        secret = mcp.TOKEN_PREFIX + secrets.token_hex(24)
        # 旧 secret 立刻失效（校验是每请求查一行，没有缓存）
        ctx.db.update("mcp_tokens", "id", token_id, {
            "token_hash": mcp._hash(secret),
            "token_hint": secret[:len(mcp.TOKEN_PREFIX) + 6],
            "last_used_at": None,
            "last_ip": None,
            # 轮换出来的新凭据不该继承旧的高危时间窗
            "armed_until": None,
        })
        ctx.db.audit(_actor(req), "mcp.token.rotate", target=token_id,
                     ip=req.client_ip)
        return {"ok": True, "id": token_id, "name": row["name"],
                "prefix": secret[:len(mcp.TOKEN_PREFIX) + 6],
                "scopes": _scopes_of(dict(row)), "secret": secret,
                "warning": "旧 secret 已立即失效；新明文只显示这一次"}

    @router.post("/api/mcp-tokens/{token_id}/disable", auth="admin")
    def set_token_disabled(req, token_id: str):
        """禁用 / 启用（`{"disabled": true|false}`）。

        **设计文档未定义**（文档里有 `suspended_at` 列，现有表没有）：用既有
        `disabled` 列表达"停用但保留台账"，与端点"没有可用 token 就 404"的
        fail-closed 语义一致。
        """
        row = ctx.db.q1("SELECT id,name FROM mcp_tokens WHERE id=?", (token_id,))
        if row is None:
            raise util.not_found(f"没有这个 token: {token_id}")
        raw = req.json().get("disabled", True)
        disabled = 1 if raw in (True, 1, "1", "true", "yes", "on") else 0
        ctx.db.update("mcp_tokens", "id", token_id, {"disabled": disabled})
        action = "mcp.token.disable" if disabled else "mcp.token.enable"
        ctx.db.audit(_actor(req), action, target=token_id, ip=req.client_ip)
        enabled = int(ctx.db.scalar(
            "SELECT COUNT(*) FROM mcp_tokens WHERE disabled=0", (), 0) or 0)
        return {"ok": True, "id": token_id, "disabled": bool(disabled),
                "enabled": enabled}

    @router.delete("/api/mcp-tokens/{token_id}", auth="admin")
    def revoke_token(req, token_id: str):
        """吊销。

        设计 §2.5 写的是 `revoked_at` 软删；现有表没有该列，本轮也不做迁移，
        所以按既有 `mcp.revoke()` 的语义**删行**（与 `proxyctl mcp token revoke`
        完全同一条路）。`mcp_calls` 里冗余存了 `token_name`，删行后审计仍可对账。
        """
        row = ctx.db.q1("SELECT id,name FROM mcp_tokens WHERE id=?", (token_id,))
        if row is None:
            raise util.not_found(f"没有这个 token: {token_id}")
        ok = mcp.revoke(ctx, token_id)
        ctx.db.audit(_actor(req), "mcp.token.revoke", target=token_id,
                     ip=req.client_ip, detail={"name": dict(row).get("name")})
        return {"ok": bool(ok), "id": token_id, "name": dict(row).get("name"),
                "revoked": bool(ok),
                "note": "已从令牌表删除，下一次调用即 401；调用日志里的令牌名保留"}

    @router.post("/api/mcp-tokens/{token_id}/arm", auth="admin")
    def arm_token(req, token_id: str):
        """武装高危时间窗（设计 §2.5）：`{"minutes":15}`，上限 60。

        语义是"**给 admin 档工具开一个时间窗**"，不是永久开关：`armed_until`
        一到，admin 档工具立刻回到 `not_armed`。等价命令：
        `proxyctl mcp token arm --id <id> --minutes 15`。
        """
        row = ctx.db.q1("SELECT * FROM mcp_tokens WHERE id=?", (token_id,))
        if row is None:
            raise util.not_found(f"没有这个 token: {token_id}")
        row = dict(row)
        if int(row.get("disabled") or 0):
            raise util.ApiError(409, "token_disabled", "已禁用的令牌不能武装")
        if not mcp.has(row, mcp.SCOPE_ADMIN):
            # ro/rw 档本来就没有 admin 工具可调，武装它只会让人误以为"已经放开"
            raise util.ApiError(403, "scope_denied",
                                "只有 admin 档令牌才需要武装（ro/rw 档没有 admin 档工具可调）")
        body = req.json()
        try:
            minutes = int(body.get("minutes") or 15)
        except (TypeError, ValueError):
            raise util.bad_request("minutes 必须是整数（1-60）") from None
        res = mcp.arm(ctx, token_id, minutes)   # 内部已收敛到 1..60
        ctx.db.audit(_actor(req), "mcp.token.arm", target=token_id,
                     ip=req.client_ip,
                     detail={"minutes": res["minutes"],
                             "armed_until": res["armed_until"]})
        return {"ok": True, "id": token_id, "name": res.get("name"),
                "armed_until": res["armed_until"],
                "armed_remaining_s": _remaining_s(res["armed_until"]),
                "minutes": res["minutes"]}

    # ------------------------------------------------------------ 只读视图
    @router.get("/api/mcp/status", auth="admin")
    def mcp_status(req):
        """端点地址 + 武装状态 + 工具清单。

        `tools` **直接从 `TOOLS` 注册表取**（name/scope/risk/confirm/description），
        不在前端或别处再抄一份 —— 注册表是唯一真源，抄第二份必然漂移。
        """
        mount, path, url = _endpoint_urls(ctx, req)
        rows = [dict(r) for r in ctx.db.q(
            "SELECT id, name, scopes, disabled, armed_until FROM mcp_tokens")]
        enabled = [r for r in rows if not int(r.get("disabled") or 0)]
        armed = []
        for r in rows:
            left = _remaining_s(r.get("armed_until"))
            if left > 0:
                armed.append({"id": r["id"], "name": r["name"],
                              "armed_until": r["armed_until"],
                              "armed_remaining_s": left,
                              "disabled": bool(int(r.get("disabled") or 0))})
        try:
            from . import role as role_mod
            current = role_mod.current()
        except Exception:  # noqa: BLE001 —— 角色未知就不裁剪，交给运行时闸门
            current = ""
        tools = []
        for spec in sorted(TOOLS.values(), key=lambda s: s["name"]):
            roles = list(spec.get("roles") or ())
            tools.append({
                "name": spec["name"], "scope": spec["scope"],
                "risk": spec["risk"], "confirm": bool(spec["confirm"]),
                "roles": roles,
                # 本角色实例的 tools/list 里会不会出现它（client 实例没有服务端工具）
                "available_here": (not current) or (not roles) or current in roles,
                "description": spec["desc"],
            })
        return {
            "ok": True,
            "endpoint": {"path": path, "url": url, "method": "POST",
                         "transport": "streamable-http",
                         "auth_header": "Authorization: Bearer <token>"},
            "base_path": mount,
            # 没有可用 token 时端点按设计**直接 404**；这一行让页面能如实说清
            "enabled": bool(enabled),
            "tokens": {"total": len(rows), "enabled": len(enabled),
                       "armed": len(armed)},
            "armed": armed,
            "arm": {
                "default_minutes": 15,
                "max_minutes": 60,
                "scope": mcp.SCOPE_ADMIN,
                "command": "proxyctl mcp token arm --id <id> --minutes 15",
                "note": "武装只开一个最长时间窗（上限 60 分钟），到点自动解除；"
                        "它不是永久开关，MCP 自己也没有续期工具",
            },
            "rate_limit": {tier: {"limit": lim, "window_s": int(win)}
                           for tier, (lim, win) in mcp.RATE_LIMIT.items()},
            "scope_note": "admin = MCP 最高档（与网页登录角色无关）；admin 档工具"
                          "还必须处于武装时间窗内才执行",
            "tools": tools,
        }

    @router.get("/api/mcp/calls", auth="admin")
    def list_calls(req):
        """调用日志（**设计文档未定义**，本轮补的只读接口）。

        读 `mcp_calls`：时间倒序，支持 `tool` / `result` 精确过滤与 limit/offset。
        IP 在这里就脱敏（只给前两段），页面不需要也不应该拿到完整地址。
        """
        try:
            limit = int(req.q("limit") or 50)
        except (TypeError, ValueError):
            raise util.bad_request("limit 必须是整数") from None
        try:
            offset = int(req.q("offset") or 0)
        except (TypeError, ValueError):
            raise util.bad_request("offset 必须是整数") from None
        limit = max(1, min(limit, CALLS_MAX_LIMIT))
        offset = max(0, offset)
        where, params = [], []
        tool = (req.q("tool") or "").strip()
        if tool:
            where.append("tool=?")
            params.append(tool)
        result = (req.q("result") or "").strip()
        if result:
            where.append("result=?")
            params.append(result)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(ctx.db.scalar("SELECT COUNT(*) FROM mcp_calls" + clause,
                                  params, 0) or 0)
        rows = ctx.db.q(
            "SELECT id, ts, call_id, token_id, token_name, tool, scope_used, target,"
            " result, error_code, duration_ms, ip FROM mcp_calls" + clause +
            " ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?", params + [limit, offset])
        calls = []
        for r in rows:
            d = dict(r)
            calls.append({
                "id": d.get("id"), "ts": d.get("ts"), "call_id": d.get("call_id"),
                "token_id": d.get("token_id"), "token_name": d.get("token_name"),
                "tool": d.get("tool"), "scope_used": d.get("scope_used"),
                "target": d.get("target"), "result": d.get("result"),
                "error_code": d.get("error_code"),
                "duration_ms": d.get("duration_ms"),
                "ip_masked": _mask_ip(d.get("ip") or ""),
            })
        return {"calls": calls, "total": total, "limit": limit, "offset": offset}
