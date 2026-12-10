"""Argo 隧道（cloudflared）的机器接口 —— PCC 侧**唯一**一处与 argo 对话的实现。

为什么单独一个模块（而不是塞进 `kernelcli`）：
  * argo **不是代理内核**：没有 `server node …` 那套命令面，入口只有 `tunnel.*`；
  * 它的发布产物是**整目录**（`kctl.sh` 依赖 `lib/*.sh`），落点由 `kctldist` 的
    树分发负责，与四内核的"单文件 kctl"不是一回事；
  * PCC 对它的态度必须是**能力驱动**：`capabilities` 说 `supported=false` 就拒绝，
    绝不做"看起来成功"的动作（与 `node.delete` / `core.install` 同一套口径）。

铁律（argo `docs/PCC-INTEGRATION.md` §1，PCC 侧照抄）：
  1. 只通过 `kctl.sh <cmd> --json` 对话；**不读** `/var/lib/argo/*`、不猜能力；
  2. 一次调用只认最后一行 JSON（stdout 单行，诊断在 stderr）；
  3. 域名唯一真源在 argo：PCC 只展示它、并把它同步进订阅链路（`tunnel sync`）；
  4. 退出码按契约分支（0 成功 / 1 内部错 / 2 参数错 / 3 不支持 / 6 超时），
     **不解析 message**。

本模块只做"转述 + 门控"，不复制 argo 的状态机：`installed/running/domain/
last_error/sync` 全部来自 `kctl status` 的 `data`。
"""
from __future__ import annotations

import os
import re

from . import readers

#: 项目 id（= manifests/projects/argo.json 的 project.id = capabilities 的 meta.project）
PROJECT = "argo"

#: op → `capabilities.data.commands` 里的键。**能力表是唯一闸门**：
#: 键不存在或 `supported=false` 就如实拒绝，不做"尽力而为"。
CAPABILITY_KEY = {
    "start": "tunnel.start",
    "stop": "tunnel.stop",
    "restart": "tunnel.restart",
    "domain": "tunnel.domain",
    "sync": "tunnel.sync",
    "rollback": "tunnel.rollback",
    "journal": "tunnel.journal",
    "status": "status",
    "health": "health",
    "attach": "tunnel.attach",
    # ingress 路由（`kctl.sh route add|list|remove`）：能力表 since 2 才有；
    # 老 argo 没声明就只能如实拒绝（PCC 不自己写 ingress 文件）。
    "route": "tunnel.route",
}

#: 命令超时（秒）：`tunnel start` 可能要等 quick 隧道出域名，其余是快速操作。
DEFAULT_TIMEOUT = 120
START_TIMEOUT_MIN = 60
START_TIMEOUT_MAX = 300


class TunnelError(Exception):
    """Argo 调用的失败语义（由 MCP / HTTP 层翻译成 ApiError）。"""

    status = 409
    code = "tunnel_error"

    def __init__(self, message: str, *, code: str = "", detail: dict | None = None):
        super().__init__(message)
        if code:
            self.code = code
        self.detail = detail or {}


class Unsupported(TunnelError):
    """argo 没装 / 没声明这个能力 —— 如实拒绝。"""

    status = 409
    code = "unsupported"


class Refused(TunnelError):
    """argo 自己拒绝了这次调用（参数错 / 超时 / 内部错）—— 原样转述。"""

    status = 409
    code = "argo_refused"


class Invalid(TunnelError):
    """PCC 侧参数就不合法（还没到 argo）。"""

    status = 400
    code = "invalid_argument"


# --------------------------------------------------------------------------- 基础
def kctl_path() -> str:
    """`/opt/argo/kctl.sh`（`ARGO_ROOT` / `ARGO_PREFIX` 可覆盖）。"""
    return readers.argo_kctl_path()


def installed() -> bool:
    """装没装：只看 kctl.sh 在不在（与 `readers.probe_argo` 同一判据）。"""
    return os.path.isfile(kctl_path())


def _call(args: list[str], *, timeout: float = DEFAULT_TIMEOUT,
          env: dict | None = None) -> dict:
    """跑一次 `kctl.sh <args> --json`（`--json` 由 readers 统一追加）。"""
    return readers.argo_json(args, timeout=timeout, env=env)


def capabilities(*, timeout: float = 15) -> dict:
    """argo 自报的能力表（原样）。没装 / 跑不起来 → `{"commands": {}, "_error": ...}`。"""
    doc = _call(["capabilities"], timeout=timeout)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    commands = data.get("commands") if isinstance(data.get("commands"), dict) else {}
    return {
        "ok": bool(doc.get("ok")),
        "commands": commands,
        "supervisor": data.get("supervisor") or "",
        "unit_installed": data.get("unit_installed"),
        "cloudflared": data.get("cloudflared") if isinstance(
            data.get("cloudflared"), dict) else {},
        "notes": data.get("notes") if isinstance(data.get("notes"), list) else [],
        "_error": "" if doc.get("ok") else str(doc.get("message") or doc.get("code") or ""),
        "_rc": doc.get("_rc"),
    }


def support(op: str, caps: dict | None = None) -> dict:
    """某个 op 能不能做（`{"supported": bool, "reason": str, ...}`，**不抛错**）。"""
    key = CAPABILITY_KEY.get(op) or f"tunnel.{op}"
    caps = caps if caps is not None else capabilities()
    spec = (caps.get("commands") or {}).get(key)
    if not isinstance(spec, dict):
        return {"supported": False, "key": key,
                "reason": f"argo 没有声明 {key}"
                          + (f"（{caps.get('_error')}）" if caps.get("_error") else "")}
    out = dict(spec)
    out["key"] = key
    out["supported"] = bool(spec.get("supported"))
    if not out["supported"] and not out.get("reason"):
        out["reason"] = f"argo 声明 {key} 当前不可用"
    return out


def require(op: str, caps: dict | None = None) -> dict:
    """能力闸门：不可用就抛 `Unsupported`（带 argo 自己给的 reason）。"""
    if not installed():
        raise Unsupported(
            f"Argo 未安装（{kctl_path()} 不存在）：先在这台机器上跑 argo 的 install.sh",
            code="not_installed", detail={"kctl": kctl_path()})
    caps = caps if caps is not None else capabilities()
    if not caps.get("ok"):
        raise Unsupported(
            f"Argo 的 kctl 跑不起来：{caps.get('_error') or '未知原因'}",
            code="kctl_failed", detail={"kctl": kctl_path(), "rc": caps.get("_rc")})
    spec = support(op, caps)
    if not spec["supported"]:
        raise Unsupported(str(spec.get("reason") or f"{spec['key']} 不可用"),
                          code="unsupported", detail={"capability": spec["key"]})
    return spec


# --------------------------------------------------------------------------- 只读
def status(*, journal: int = 0, timeout: float = 15) -> dict:
    """隧道全景（只读）：装没装 / 在不在跑 / 域名 / 同步 / 最近事件。

    未安装时**不抛错**，返回 `installed=false` + `reason` —— 页面要能如实说
    "这台机器没有 Argo"，而不是一个 500 或一张空白卡。
    """
    out: dict = {
        "schema": 1, "project": PROJECT, "kctl": kctl_path(),
        "installed": installed(),
        "running": None, "state": "unknown", "domain": None, "url": None,
        "mode": None, "stale": None, "domain_age_s": None,
        "uptime_s": None, "reconnects": None, "pid": None,
        "unit": readers.ARGO_DEFAULT_UNIT, "unit_state": None,
        "supervisor": None, "cloudflared": {},
        "last_error": None, "sync": None, "next_retry_in": None,
        "capabilities": {}, "supported": {}, "journal": [], "events_total": None,
        "reason": None,
    }
    if not out["installed"]:
        out["state"] = "not-installed"
        out["reason"] = (f"这台机器没装 Argo（{kctl_path()} 不存在）；"
                         f"隧道管理不参与四内核探测，未安装时不显示任何假读数")
        return out

    ver = _call(["version"], timeout=timeout)
    caps = capabilities(timeout=timeout)
    st = _call(["status"], timeout=timeout)
    out["capabilities"] = {
        "supervisor": caps.get("supervisor") or "",
        "unit_installed": caps.get("unit_installed"),
        "commands": caps.get("commands") or {},
        "notes": caps.get("notes") or [],
        "error": caps.get("_error") or "",
    }
    out["supported"] = {op: support(op, caps) for op in
                        ("start", "stop", "restart", "domain", "sync", "rollback")}

    vdata = ver.get("data") if isinstance(ver.get("data"), dict) else {}
    if vdata:
        out["supervisor"] = caps.get("supervisor") or vdata.get("supervisor")
        unit = str(vdata.get("unit") or "")
        if unit:
            out["unit"] = unit
        cf = vdata.get("cloudflared") if isinstance(vdata.get("cloudflared"), dict) else {}
        if cf:
            out["cloudflared"] = {"installed": bool(cf.get("installed")),
                                  "version": cf.get("version") or None,
                                  "path": cf.get("path") or None}
        out["version"] = vdata.get("version") or None

    if not st.get("ok"):
        out["reason"] = str(st.get("message") or st.get("code") or "argo status 读取失败")
        out["last_error"] = {"code": str(st.get("code") or ""), "message": out["reason"],
                             "ts": None}
        return out

    data = st.get("data") if isinstance(st.get("data"), dict) else {}
    running = data.get("running")
    out["running"] = bool(running) if running is not None else None
    out["state"] = ("running" if out["running"] else
                    ("stopped" if out["running"] is False else "unknown"))
    out["domain"] = data.get("domain") or None
    out["url"] = data.get("url") or (f"https://{out['domain']}" if out["domain"] else None)
    out["mode"] = data.get("mode") or None
    out["stale"] = data.get("stale") if isinstance(data.get("stale"), bool) else None
    for src, dst in (("domain_age_s", "domain_age_s"), ("uptime_s", "uptime_s"),
                     ("reconnects", "reconnects"), ("pid", "pid"),
                     ("next_retry_in", "next_retry_in")):
        if data.get(src) is not None:
            out[dst] = data.get(src)
    if data.get("unit_state"):
        out["unit_state"] = str(data["unit_state"])
    err = data.get("last_error")
    if isinstance(err, dict) and (err.get("code") or err.get("message")):
        out["last_error"] = {"code": str(err.get("code") or ""),
                             "message": str(err.get("message") or ""),
                             "ts": err.get("ts")}
    sync = data.get("sync")
    if isinstance(sync, dict):
        out["sync"] = {k: sync.get(k) for k in
                       ("synced", "changed", "domain", "target", "path",
                        "previous_domain", "updated_at") if k in sync}

    if journal:
        jn = max(0, min(int(journal), readers.JOURNAL_MAX_LINES))
        jdoc = _call(["journal", "--limit", str(jn)], timeout=timeout)
        jdata = jdoc.get("data") if isinstance(jdoc.get("data"), dict) else {}
        if isinstance(jdata.get("events"), list):
            out["journal"] = jdata["events"][-jn:]
        out["events_total"] = jdata.get("total")
    return out


# --------------------------------------------------------------------------- 写
def _mode(value) -> str:
    mode = str(value or "quick").strip().lower()
    if mode not in ("quick", "named"):
        raise Invalid(f"mode 只能是 quick / named（收到 {mode!r}）")
    return mode


def _port(value) -> str:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return ""
    if not raw.isdigit() or not (1 <= int(raw) <= 65535):
        raise Invalid(f"port 必须是 1-65535 的整数（收到 {raw!r}）")
    return raw


def _timeout_s(value) -> int:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return 0
    if not raw.isdigit() or int(raw) < 1:
        raise Invalid(f"timeout 必须是正整数秒（收到 {raw!r}）")
    return int(raw)


#: ingress 的 hostname 形态（与 argo `domain_valid` 同口径的保守子集：
#: 小写字母/数字/点/连字符，不允许通配符、端口与协议前缀）。
_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")


def _hostname(value) -> str:
    host = str(value or "").strip().lower().rstrip(".")
    if not host:
        raise Invalid("route add 需要 host（域名，例如 landing.example.com）")
    if not _HOSTNAME_RE.match(host) or ".." in host:
        raise Invalid(f"host 必须是合法域名（收到 {value!r}）")
    return host


def _route_path(value) -> str:
    path = str(value or "/").strip() or "/"
    if not path.startswith("/"):
        raise Invalid(f"path 必须以 / 开头（收到 {path!r}）")
    return path


def _route_origin(route: dict) -> str:
    """把 argo `route list` 的一行收敛成 `host:port`（给"重复绑定"的 replaced 用）。"""
    origin = route.get("origin") if isinstance(route.get("origin"), dict) else {}
    host = str(origin.get("host") or route.get("origin_host") or "127.0.0.1")
    port = origin.get("port", route.get("origin_port"))
    return f"{host}:{port}" if port not in (None, "") else host


def _start_argv(*, mode: str, port, timeout, proto, domain, creds) -> list[str]:
    port_s, to_s = _port(port), _timeout_s(timeout)
    argv = ["tunnel", "start", "--tunnel", mode]
    if port_s:
        argv += ["--port", port_s]
    if to_s:
        argv += ["--timeout", str(to_s)]
    # 空值一律**不传**：argo 的 CLI 对空 flag 会退回默认值，但少传一个参数
    # 就少一处"看起来设置了、其实没设置"的歧义。
    if str(proto or "").strip():
        argv += ["--proto", str(proto).strip()]
    if str(domain or "").strip():
        argv += ["--domain", str(domain).strip()]
    if str(creds or "").strip():
        argv += ["--creds", str(creds).strip()]
    return argv


def run(op: str, *, mode=None, port=None, timeout=None, proto=None,
        domain=None, token=None, creds=None, limit=None,
        subprocess_timeout: float | None = None) -> dict:
    """执行一个 tunnel 动作（**先过能力表**），返回规范化结果。

    token **不进 argv**：argo 支持 `ARGO_TUNNEL_TOKEN` 环境变量兜底，PCC 用它 ——
    否则凭据会出现在进程列表 / 任务日志的 `$ …` 行里。
    """
    op = str(op or "").strip().lower()
    if op not in CAPABILITY_KEY:
        raise Invalid(f"未知隧道操作：{op!r}")
    caps = None
    try:
        caps = capabilities(timeout=15 if op != "start" else 30)
    except Exception:  # noqa: BLE001 —— capabilities 失败由 require() 如实拒绝
        caps = None
    require(op, caps)

    env: dict = {}
    argv: list[str] = []
    tmo = subprocess_timeout
    if op == "start":
        m = _mode(mode)
        argv = _start_argv(mode=m, port=port, timeout=timeout, proto=proto,
                           domain=domain, creds=creds)
        if str(token or "").strip():
            env["ARGO_TUNNEL_TOKEN"] = str(token).strip()
        if tmo is None:
            want = _timeout_s(timeout) or 45
            tmo = max(START_TIMEOUT_MIN, min(START_TIMEOUT_MAX, want + 45))
    elif op in ("stop", "restart", "domain", "sync", "rollback"):
        argv = ["tunnel", op]
        if tmo is None:
            tmo = DEFAULT_TIMEOUT
    elif op == "journal":
        argv = ["journal"]
        if str(limit or "").strip():
            n = str(limit).strip()
            if not n.isdigit() or not (1 <= int(n) <= readers.JOURNAL_MAX_LINES):
                raise Invalid(f"limit 必须是 1-{readers.JOURNAL_MAX_LINES} 的整数（收到 {n!r}）")
            argv += ["--limit", n]
        if tmo is None:
            tmo = DEFAULT_TIMEOUT
    else:  # health / status：只读，但仍然走同一套能力闸门
        argv = [op]
        if tmo is None:
            tmo = DEFAULT_TIMEOUT

    doc = _call(argv, timeout=float(tmo or DEFAULT_TIMEOUT), env=env or None)
    rc = doc.get("_rc")
    ok = bool(doc.get("ok"))
    code = str(doc.get("code") or ("OK" if ok else "INTERNAL"))
    message = str(doc.get("message") or "")
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    result = {
        "ok": ok, "project": PROJECT, "op": op, "code": code,
        "message": message, "data": data, "rc": rc,
        "argv": [a for a in (doc.get("_argv") or [])],
    }
    if ok:
        return result
    # ---- 失败按 argo 契约的退出码分支（不解析 message 下判断） -----------------
    if rc == 3 or code == "UNSUPPORTED":
        raise Unsupported(message or "argo 报告该能力当前不可用",
                          code="unsupported", detail=result)
    if rc == 2 or code == "INVALID_ARGUMENT":
        raise Refused(message or "argo 认为参数不合法",
                      code="invalid_argument", detail=result)
    if rc == 6 or code == "DOMAIN_TIMEOUT":
        raise Refused(message or "隧道已拉起，但超时没拿到域名",
                      code="domain_timeout", detail=result)
    raise Refused(message or f"argo 执行 {op} 失败（rc={rc}）",
                  code=str(code or "internal").lower(), detail=result)


# --------------------------------------------------------------------------- attach
def attach(*, node: str, project: str, tunnel_name: str = "",
           host: str = "", timeout: float | None = None) -> dict:
    """把**内核节点**挂到一条隧道：`kctl.sh tunnel attach --node … --project …`。

    与 `run()` 分开放，是因为 attach 的参数形状不同（node/project/name），
    但门控、信封解析、失败分支与 `run()` 完全同一套口径：

      * 能力表没有 `tunnel.attach` 或 `supported=false` → `Unsupported`（如实拒绝）；
      * argo 契约退出码 2 / 3 / 6 分别翻成参数错 / 不支持 / 内核超时；
      * 成功时节点地址由**内核**自己改（`server node set-endpoint`），PCC 不碰内核配置。

    `host` 只用于**核对**：argo 的 kernel-node attach 用的是它自己的当前域名
    （`domain_current_get`），**不接受**调用方指定 hostname —— 所以这里不把
    `--host` 塞进 argv（那会变成一个"看起来设置了、其实没设置"的假参数），
    实际域名以 argo 回执为准，由调用方比对。

    token 类凭据不经过这里；`--json` 由 `readers.argo_json` 统一追加。
    """
    node = str(node or "").strip()
    project = str(project or "").strip()
    if not node:
        raise Invalid("attach 需要节点名（--node <n>）")
    if not project:
        raise Invalid("attach 需要内核 id（--project xray|mihomo|sing-box）")
    name = str(tunnel_name or "").strip() or "default"
    caps = None
    try:
        caps = capabilities(timeout=15)
    except Exception:  # noqa: BLE001 —— 由 require() 如实拒绝
        caps = None
    require("attach", caps)

    argv = ["tunnel", "attach", "--node", node, "--project", project]
    # `default` 就是 argo 的默认作用域：不传 --name 与传 --name default 等价，
    # 少一个参数就少一处"看起来设置了、其实没设置"的歧义。
    if name != "default":
        argv += ["--name", name]
    tmo = float(timeout or DEFAULT_TIMEOUT)
    doc = _call(argv, timeout=tmo)
    rc = doc.get("_rc")
    ok = bool(doc.get("ok"))
    code = str(doc.get("code") or ("OK" if ok else "INTERNAL"))
    message = str(doc.get("message") or "")
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    # argo 的 attach 回执里 `attached` 才是真判据（`ok:true` 只代表信封合法）
    if data.get("attached") is False:
        ok = False
    reason = str(data.get("reason") or "").strip()
    result = {
        "ok": ok, "project": PROJECT, "op": "attach", "code": code,
        "message": message or reason, "node": node,
        "tunnel": str(data.get("tunnel") or name),
        "host": str(data.get("host") or data.get("server") or ""),
        "port": data.get("port"), "data": data, "rc": rc,
        "argv": [a for a in (doc.get("_argv") or [])],
    }
    if ok:
        return result
    reason = reason or message
    # ---- 与 run() 同一套退出码分支（不解析 message 下判断） -------------------
    if rc == 3 or code == "UNSUPPORTED":
        raise Unsupported(reason or "argo 报告 attach 当前不可用",
                          code="unsupported", detail=result)
    if rc == 2 or code == "INVALID_ARGUMENT":
        raise Refused(reason or "argo 认为 attach 的参数不合法",
                      code="invalid_argument", detail=result)
    if rc == 6 or code == "KERNEL_TIMEOUT":
        raise Refused(reason or "内核 set-endpoint 超时",
                      code="kernel_timeout", detail=result)
    raise Refused(reason or f"argo attach 失败（rc={rc}）",
                  code=str(code or "internal").lower(), detail=result)


# --------------------------------------------------------------------------- route
def route_list(*, tunnel_name: str = "default", timeout: float | None = None) -> dict:
    """`kctl.sh route list --name <t>`（只读；用来判断"这条 host 之前有没有"）。"""
    name = str(tunnel_name or "").strip() or "default"
    caps = None
    try:
        caps = capabilities(timeout=15)
    except Exception:  # noqa: BLE001 —— 由 require() 如实拒绝
        caps = None
    require("route", caps)
    doc = _call(["route", "list", "--name", name],
                timeout=float(timeout or DEFAULT_TIMEOUT))
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    routes = data.get("routes") if isinstance(data.get("routes"), list) else []
    return {
        "ok": bool(doc.get("ok")), "project": PROJECT, "op": "route.list",
        "tunnel": str(data.get("tunnel") or name),
        "count": int(data.get("count") or len(routes)), "routes": routes,
        "config": data.get("config"), "ingress_managed": data.get("ingress_managed"),
        "code": str(doc.get("code") or ""), "message": str(doc.get("message") or ""),
        "argv": [a for a in (doc.get("_argv") or [])],
    }


def route_add(*, host: str, port=18080, tunnel_name: str = "default",
              path: str = "/", proto: str = "http",
              origin_host: str = "127.0.0.1",
              timeout: float | None = None) -> dict:
    """把一条 **ingress**（host+path → 本机端口）写进 argo：`kctl.sh route add`。

    这是 landing → Argo 入口的唯一实现：PCC 不写 ingress 文件、不猜 cloudflared
    的配置，只把 argo 自己声明的 `tunnel.route` 能力透传一次。

    能力/失败口径与 `run()` / `attach()` 完全一致：

      * 没装 argo / 没声明 `tunnel.route` → `Unsupported`（409，带 argo 的原因）；
      * argo 退出码 2 / 3 / 6 → `Refused`；PCC 不解析 message 下判断；
      * quick 隧道不能有多条 ingress 时，argo 会回 rc=3 并给
        `QUICK_TUNNEL_HAS_NO_INGRESS`，这里原样转述（不假装成功）。

    `replaced`：argo 的 `route add` 对同 host+path 是**覆盖**（幂等），但回执里
    不区分"新增/替换"。所以先 `route list` 一次，把旧 origin 记进 `replaced`；
    拿不到列表（老 argo / 列表失败）就回空串，绝不编造。
    """
    target = _hostname(host)
    route_path = _route_path(path)
    port_s = _port(port)
    if not port_s:
        raise Invalid("route add 需要 origin 端口（--origin-port <1-65535>）")
    proto_s = str(proto or "http").strip().lower()
    if proto_s not in ("http", "https"):
        raise Invalid(f"--origin-proto 只支持 http|https（收到 {proto!r}）")
    oh = str(origin_host or "127.0.0.1").strip() or "127.0.0.1"
    if any(ch.isspace() for ch in oh):
        raise Invalid(f"--origin-host 不能含空白（收到 {origin_host!r}）")
    name = str(tunnel_name or "").strip() or "default"

    caps = None
    try:
        caps = capabilities(timeout=15)
    except Exception:  # noqa: BLE001 —— 由 require() 如实拒绝
        caps = None
    require("route", caps)

    # "重复绑定"要能说出来：先看一眼这条 host+path 现在指向哪。
    replaced = ""
    try:
        prev = _call(["route", "list", "--name", name], timeout=15)
        pdata = prev.get("data") if isinstance(prev.get("data"), dict) else {}
        for row in (pdata.get("routes") or []):
            if not isinstance(row, dict):
                continue
            if (str(row.get("host") or "").strip().lower() == target
                    and str(row.get("path") or "/") == route_path):
                replaced = _route_origin(row)
                break
    except Exception:  # noqa: BLE001 —— 列表只是"锦上添花"，失败不影响 add 本身
        replaced = ""

    argv = ["route", "add", "--name", name, "--host", target,
            "--path", route_path, "--origin-port", port_s,
            "--origin-host", oh, "--origin-proto", proto_s]
    doc = _call(argv, timeout=float(timeout or DEFAULT_TIMEOUT))
    rc = doc.get("_rc")
    ok = bool(doc.get("ok"))
    code = str(doc.get("code") or ("OK" if ok else "INTERNAL"))
    message = str(doc.get("message") or "")
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    result = {
        "ok": ok, "project": PROJECT, "op": "route.add", "code": code,
        "message": message, "tunnel": str(data.get("tunnel") or name),
        "host": str(data.get("host") or target),
        "path": str(data.get("path") or route_path),
        "port": int(port_s),
        "origin": f"{oh}:{port_s}",
        "replaced": replaced,
        "data": data, "rc": rc,
        "argv": [a for a in (doc.get("_argv") or [])],
    }
    if ok:
        return result
    if rc == 3 or code == "UNSUPPORTED":
        raise Unsupported(message or "argo 报告 ingress 路由能力当前不可用",
                          code="unsupported", detail=result)
    if rc == 2 or code == "INVALID_ARGUMENT":
        raise Refused(message or "argo 认为 ingress 参数不合法",
                      code="invalid_argument", detail=result)
    if rc == 6 or code == "DOMAIN_TIMEOUT":
        raise Refused(message or "隧道已拉起，但超时没拿到域名",
                      code="domain_timeout", detail=result)
    raise Refused(message or f"argo 执行 route add 失败（rc={rc}）",
                  code=str(code or "internal").lower(), detail=result)


# --------------------------------------------------------------------------- 订阅
def subscription_domain() -> dict:
    """`tunnel sync` 回写的目标（只读说明，不做任何写操作）。

    契约：默认写 `/var/lib/argo/subscription/argo-domain.json`（可用
    `ARGO_STATE_DIR` 覆盖）。PCC **不读**这个文件（铁律 1），这里只把"约定路径"
    告诉界面，避免用户去猜。
    """
    state = (os.environ.get("ARGO_STATE_DIR") or "").strip() or "/var/lib/argo"
    return {
        "target": "pcc-subscription",
        "path": os.path.join(state.rstrip("/"), "subscription", "argo-domain.json"),
        "note": "域名由 argo 原子写入；PCC 只展示与触发，不复制 argo 的状态机",
    }
