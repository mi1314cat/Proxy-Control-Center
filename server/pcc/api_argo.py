"""Argo 工作区接口 —— `/api/argo/*`（只读为主；写操作仍走 `/api/actions`）。

为什么不是又一个 `/api/tunnel/*`：`/api/tunnel/status` 回答的是**一条**隧道的全景
（域名/同步/last_error），而工作区要的是**一次把整页要的东西取齐**：

    install（装没装 · 版本 · cloudflared · 单元与单元状态 · 自愈 timer）
    tunnels[]（`kctl tunnels list --json` 原样）
    links[]（`kctl links list --json` 原样）
    journal[]（`kctl journal --limit 20 --json` 原样）
    capabilities（`kctl capabilities --json` 的 commands 段）

三条铁律（与 argo `docs/PCC-INTEGRATION.md` 同口径）：

1. **只转述，不推导**：所有读数都来自 `kctl.sh <cmd> --json` 的 `data`；PCC 不读
   `/var/lib/argo`、不猜域名、不替 argo 算 state。唯一的例外是单元状态
   （`unit_state`）——它本来就是 systemd 的事实，由 `readers.systemd_state` 读，
   响应里用 `unit_state_source` 明写来源。
2. **不 500、不撒谎**：kctl 缺失 / 跑不起来 / 没声明某能力 → 对应那一块
   `available:false` + 一句人话 `reason`；该块的数据返回**空值**，绝不拿旧值冒充
   （缓存只在 `CACHE_TTL` 秒内复用，且每次返回都带 `cached` 标记）。
3. **缓存 ≤ 5s**：页面刷新要能立刻看到真状态，所以这里只做 3 秒的去抖缓存，
   挡的是"一次刷新打出五六发 kctl"这种自伤，不是"让读数字变旧"。
"""
from __future__ import annotations

import os
import time

from . import argo_attach, node_client, node_schema, readers, util
from .context import Ctx
from .util import ApiError
from .web import Request, json_response

#: 去抖缓存（秒）。契约要求"不许缓存 > 5s"，这里取 3s。
CACHE_TTL = 3.0

#: journal 默认条数（契约：最近 20 条）。
JOURNAL_LIMIT = 20

#: 自愈定时器单元（argo install.sh 落的那个；读不到就如实说读不到）。
HEALTH_TIMER_UNIT = "argo-health.timer"

#: 隧道名上限（argo `limits.tunnel_name_max`）。
NAME_MAX = 32

#: 域名记忆在 PCC `settings` 表里的键（只做预填记忆，不参与内核校验）。
MEMORY_SETTING_KEY = "argo.domain_memory"

#: 登录状态的合法取值（kctl 也只会给这五个）。
LOGIN_STATES = ("none", "waiting", "done", "failed", "expired")

#: 这些 envelope code 是"状态"而不是"接口不可用"（GET login 仍返回 200）。
_LOGIN_STATUS_CODES = ("OK", "NO_LOGIN", "LOGIN_FAILED", "LOGIN_TIMEOUT",
                       "UNSUPPORTED", "INVALID_ARGUMENT", "LOCK_BUSY")

#: `_cache`：单进程、单机（PCC 只管理本机 argo），所以不需要按 host 分桶。
_cache: dict = {"ts": 0.0, "doc": None}


# --------------------------------------------------------------------------- 小工具
def _doc(args: list[str], timeout: float) -> dict:
    """跑一次 kctl 并返回信封（不抛错；失败也带 message/code 回来）。"""
    return readers.argo_json(args, timeout=timeout)


def _reason(doc: dict, fallback: str) -> str:
    """把一次失败的 kctl 调用翻成一句人话。**不编造**成"未知错误"。"""
    msg = str(doc.get("message") or "").strip()
    code = str(doc.get("code") or "").strip()
    rc = doc.get("_rc")
    if doc.get("ok"):
        return ""
    if not os.path.isfile(readers.argo_kctl_path()):
        return (f"这台机器没有 Argo（{readers.argo_kctl_path()} 不存在）；"
                f"先跑 argo 的 install.sh 再回来看")
    if code == "TIMEOUT":
        return f"argo 的 kctl 超时（{msg or '没有响应'}）"
    if msg and code and code not in ("OK",):
        return f"argo 返回 {code}：{msg}"
    if msg:
        return msg
    if rc is not None:
        return f"argo 的 kctl 失败（退出码 {rc}）"
    return fallback


def _empty_block(reason: str, **extra) -> dict:
    out = {"available": False, "reason": reason}
    out.update(extra)
    return out


def _tunnel_name_ok(name: str) -> bool:
    """只做形状检查（拒绝空串/超长/空白）；**合法性最终由 argo 判**。"""
    return bool(name) and len(name) <= NAME_MAX and not any(c.isspace() for c in name)


# --------------------------------------------------------------------------- 三个块
def _collect_install(ver: dict, kctl_path: str) -> dict:
    """① 安装与版本。`installed` 的唯一判据 = kctl.sh 在（与 probe_argo 同源）。"""
    installed = os.path.isfile(kctl_path)
    unit = readers.ARGO_DEFAULT_UNIT
    block: dict = {
        "available": False, "installed": installed, "kctl": kctl_path,
        "version": None, "schema": None, "supervisor": None,
        "cloudflared": {"installed": False, "version": None, "path": None},
        "unit": unit, "unit_state": None, "unit_state_source": "systemd",
        "unit_installed": None,
        "health_timer": {"unit": HEALTH_TIMER_UNIT, "state": None,
                         "enabled": None, "readable": False},
        "reason": "",
    }
    if not installed:
        block["reason"] = (f"这台机器没有 Argo（{kctl_path} 不存在）："
                           f"先安装，装完这一块会显示 cloudflared 与单元状态")
        return block
    if not ver.get("ok"):
        block["reason"] = _reason(ver, "argo version 读取失败")
        return block
    vdata = ver.get("data") if isinstance(ver.get("data"), dict) else {}
    unit_name = str(vdata.get("unit") or "").strip()
    if unit_name:
        unit = unit_name
    cf = vdata.get("cloudflared") if isinstance(vdata.get("cloudflared"), dict) else {}
    block.update({
        "available": True,
        "version": vdata.get("version") or None,
        "schema": vdata.get("schema"),
        "supervisor": vdata.get("supervisor") or None,
        "unit": unit,
        "cloudflared": {
            "installed": bool(cf.get("installed")),
            "version": cf.get("version") or None,
            "path": cf.get("path") or None,
        },
        "reason": "",
    })
    # 单元状态：systemd 的**原始**事实（argo 自己的 status 里也有 unit_state，但那是
    # 隧道作用域；这里要的是"这台机器上这个单元现在怎么样"）。
    #
    # 必须用 `systemd_state_raw`：`systemd_state` 会把 activating 折成 active，
    # 而 `Restart=always` 的单元在崩溃重启循环里报的正是 `activating (auto-restart)`
    # —— 折叠后页面写"运行中"，实际在反复失败（2026-12-12 实测：reconnects 持续上涨）。
    try:
        block["unit_state"] = readers.systemd_state_raw(unit) or None
        block["unit_substate"] = readers.systemd_substate(unit) or None
    except Exception:  # noqa: BLE001 —— 判不了就留 None，不编一个状态
        block["unit_state"] = None
        block["unit_substate"] = None
    # 给 UI 一句人话：单元在重启循环里时，别让用户以为"运行中"
    if block.get("unit_state") == "activating":
        block["unit_state_note"] = ("单元正在启动/自动重启（Restart=always 的失败重试也会显示成这个），"
                                    "配合「重连次数持续上涨」判断是不是在崩溃循环")
    elif block.get("unit_state") == "failed":
        block["unit_state_note"] = "单元已失败（failed）：需要看日志定位，点「日志」"
    elif block.get("unit_state") == "active" and block.get("unit_substate") == "auto-restart":
        block["unit_state_note"] = "单元在自动重启循环里"
    else:
        block["unit_state_note"] = ""
    try:
        tstate = readers.systemd_state_raw(HEALTH_TIMER_UNIT) or None
        block["health_timer"] = {
            "unit": HEALTH_TIMER_UNIT, "state": tstate,
            "enabled": readers.systemd_enabled(HEALTH_TIMER_UNIT),
            "readable": bool(tstate),
        }
    except Exception:  # noqa: BLE001
        pass
    return block


def _origin_check(tunnels: list) -> dict:
    """Argo 的回源端口 vs 本机 landing（伪装页）实际监听的端口。

    为什么要有这一块（2026-12-12 真机事故）：landing 的回源口就是 Argo 的 ORIGIN_PORT
    （默认 127.0.0.1:18080）。两者一旦错位，公网域名会**一直 502**，而 argo 的
    `tunnels`/`status` 全部显示正常 —— 用户只能看到"域名打不开"。这一块把错位**说出来**。
    """
    from . import landing as landing_mod
    origin_port = None
    for t in tunnels or []:
        origin = t.get("origin") or {}
        if origin.get("port"):
            origin_port = int(origin["port"])
            break
    out: dict = {"origin_port": origin_port, "listening": False,
                 "landing_running": False, "landing_port": None,
                 "mismatch": False, "note": ""}
    if origin_port is None:
        out["note"] = "隧道没有报回源端口"
        return out
    try:
        st = landing_mod.status(None)
        out["landing_running"] = bool(st.get("running"))
        out["landing_port"] = st.get("port")
    except Exception:  # noqa: BLE001 - 读不到 landing 就只报"不知道"
        pass
    try:
        import socket
        with socket.socket() as sk:
            sk.settimeout(0.4)
            out["listening"] = sk.connect_ex(("127.0.0.1", origin_port)) == 0
    except OSError:
        out["listening"] = False
    if not out["listening"]:
        if out["landing_running"] and out["landing_port"] not in (None, origin_port):
            out["mismatch"] = True
            out["note"] = (f"伪装页在 {out['landing_port']} 上跑，而 Argo 回源指向 "
                           f"{origin_port} —— 所以公网域名会 502。把伪装页换到 {origin_port}，"
                           f"或把 Argo 的 origin 指到 {out['landing_port']}")
        else:
            out["note"] = (f"Argo 回源端口 {origin_port} 上没有服务在听 → 公网域名会 502；"
                           f"先在「设置 → 伪装页」把它启动起来")
    elif out["mismatch"]:
        out["note"] = "回源端口与伪装页端口不一致"
    return out


def _collect_tunnels(doc: dict) -> tuple[list, dict]:
    """② 隧道列表：`kctl tunnels list --json` 的 `data.tunnels` **原样**返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo tunnels list 读取失败"),
                                count=0, model=None, default_name=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("tunnels") if isinstance(data.get("tunnels"), list) else []
    return items, {
        "available": True, "reason": "", "count": len(items),
        "model": data.get("model"), "default_name": data.get("default_name"),
        "source": "kctl tunnels list --json",
    }


def _collect_links(doc: dict) -> tuple[list, dict]:
    """③ 挂载关系：`kctl links list --json` 的 `data.links` 原样返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo links list 读取失败"),
                                count=0, path=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("links") if isinstance(data.get("links"), list) else []
    return items, {
        "available": True, "reason": "", "count": len(items),
        "path": data.get("path"), "source": "kctl links list --json",
    }


def _collect_journal(doc: dict, limit: int) -> tuple[list, dict]:
    """④ 最近事件：`kctl journal --limit N --json` 的 `data.events` 原样返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo journal 读取失败"),
                                count=0, total=None, tunnel=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    events = data.get("events") if isinstance(data.get("events"), list) else []
    return events[-limit:], {
        "available": True, "reason": "", "count": len(events[-limit:]),
        "total": data.get("total"), "keep": data.get("keep"),
        "tunnel": data.get("tunnel"), "limit": limit,
        "source": f"kctl journal --limit {limit} --json",
    }


def _collect_capabilities(doc: dict) -> dict:
    """⑤ 能力表：原样转述。读不到就 `available:false` + reason（前端据此禁用按钮）。"""
    if not doc.get("ok"):
        return _empty_block(_reason(doc, "argo capabilities 读取失败"),
                            commands={}, supervisor=None, notes=[])
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    return {
        "available": True, "reason": "",
        "commands": data.get("commands") if isinstance(data.get("commands"), dict) else {},
        "supervisor": data.get("supervisor") or None,
        "unit_installed": data.get("unit_installed"),
        "limits": data.get("limits") if isinstance(data.get("limits"), dict) else {},
        "notes": data.get("notes") if isinstance(data.get("notes"), list) else [],
        "source": "kctl capabilities --json",
    }


# --------------------------------------------------------------------------- 小工具（登录/记忆/写操作）
def _str_or_none(value) -> str | None:
    """非空字符串原样（去首尾空白），否则 None。不编造空串当值。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_int(value) -> int | None:
    """宽松转 int（拒绝 bool）；失败返回 None。"""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _positive_or_none(value) -> int | None:
    num = _as_int(value)
    return num if (num is not None and num > 0) else None


def _argo_missing_reason(kctl_path: str) -> str:
    return (f"这台机器没有 Argo（{kctl_path} 不存在）；"
            f"先跑 argo 的 install.sh 再回来看")


def _cap_command(capabilities: dict, name: str) -> dict | None:
    commands = capabilities.get("commands") if isinstance(capabilities, dict) else None
    if not isinstance(commands, dict):
        return None
    cmd = commands.get(name)
    return cmd if isinstance(cmd, dict) else None


def _cap_account_zone(capabilities: dict) -> tuple[str | None, str | None]:
    """从 `capabilities.commands["tunnel.create"]` 取账号/zone（不额外调 kctl）。"""
    cmd = _cap_command(capabilities if isinstance(capabilities, dict) else {},
                       "tunnel.create")
    if not isinstance(cmd, dict):
        return None, None
    return _str_or_none(cmd.get("account")), _str_or_none(cmd.get("zone"))


def _normalize_login_state(raw, *, code: str = "", rc=None) -> str:
    state = str(raw or "").strip().lower()
    if state in LOGIN_STATES:
        return state
    if code == "NO_LOGIN" or rc == 4:
        return "none"
    if code == "LOGIN_TIMEOUT" or rc == 6:
        return "expired"
    if code in ("LOGIN_FAILED", "UNSUPPORTED", "LOCK_BUSY") or rc in (1, 3):
        return "failed"
    return "none"


def _login_payload(*, available: bool, reason: str, state: str, url,
                   expires_in, timeout_s, cert_path, cert_present: bool,
                   validated: bool, account, zone, code: str, message: str) -> dict:
    """GET/POST login 的统一响应形状（也是 overview.login 的形状）。

    `url`/`expires_in` 只在 `state=waiting` 时保留：kctl 状态文件里可能还留着
    上一轮的旧 URL，**不能**在 done/failed/expired 时继续把一次性授权链接给出去。
    """
    return {
        "ok": True,
        "available": bool(available),
        "reason": str(reason or ""),
        "state": state,
        "url": url if state == "waiting" else None,
        "expires_in": expires_in if state == "waiting" else None,
        "timeout_s": timeout_s,
        "cert": {
            "path": cert_path,
            "present": bool(cert_present),
            "validated": bool(validated),
        },
        "account": account,
        "zone": zone,
        "code": str(code or ""),
        "message": str(message or ""),
    }


def _unavailable_login(reason: str, *, code: str = "ARGO_UNAVAILABLE",
                       message: str = "") -> dict:
    return _login_payload(
        available=False, reason=reason, state="none", url=None, expires_in=None,
        timeout_s=None, cert_path=None, cert_present=False, validated=False,
        account=None, zone=None, code=code, message=message)


def _login_from_doc(doc: dict, *, available: bool = True) -> dict:
    """把 `kctl tunnel login` 的 data 归一化。**只挑白名单字段**，绝不透传整个
    data（那会把 cert 内容/apiToken/私钥之类一起端出去）。"""
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    code = str(doc.get("code") or "")
    state = _normalize_login_state(data.get("state"), code=code, rc=doc.get("_rc"))
    validated = bool(data.get("validated"))
    cert_path = _str_or_none(data.get("cert"))
    # 证书"存在"只做三件事：kctl 已验过 / 状态是 done / 该路径确实是文件。
    # **不打开、不读内容**；PCC 不持有证书正文。
    cert_present = bool(validated or state == "done")
    if not cert_present and cert_path:
        try:
            cert_present = os.path.isfile(cert_path)
        except OSError:
            cert_present = False
    expires_in = None
    if state == "waiting":
        exp = _as_int(data.get("expires_in"))
        expires_in = exp if exp is not None else 0
    raw_url = data.get("url") if isinstance(data.get("url"), str) else None
    return _login_payload(
        available=available,
        reason=str(data.get("reason") or ""),
        state=state,
        url=raw_url,
        expires_in=expires_in,
        timeout_s=_positive_or_none(data.get("timeout_s")),
        cert_path=cert_path,
        cert_present=cert_present,
        validated=validated,
        account=_str_or_none(data.get("account")),
        zone=_str_or_none(data.get("zone")),
        code=code or ("OK" if doc.get("ok") else "ARGO_FAILED"),
        message=str(data.get("message") or doc.get("message") or ""),
    )


def _login_from_capabilities(capabilities: dict) -> dict:
    """overview.login：零额外 kctl 调用，从能力表归一化。"""
    if not isinstance(capabilities, dict) or not capabilities.get("available"):
        reason = str((capabilities or {}).get("reason") or "argo capabilities 不可用").strip()
        return _unavailable_login(reason, code="ARGO_UNAVAILABLE", message=reason)
    cmd = _cap_command(capabilities, "tunnel.login")
    if not isinstance(cmd, dict):
        return _unavailable_login("当前 argo 没有声明 tunnel.login 能力",
                                  code="UNSUPPORTED",
                                  message="当前 argo 没有声明 tunnel.login 能力")
    supported = bool(cmd.get("supported"))
    reason = str(cmd.get("reason") or "").strip()
    logged_in = bool(cmd.get("logged_in"))
    cert_path = _str_or_none(cmd.get("cert"))
    timeout_s = _positive_or_none(cmd.get("default_timeout"))
    if not supported:
        state = _normalize_login_state(cmd.get("state"), code="UNSUPPORTED")
        return _login_payload(
            available=False, reason=reason or "argo 当前不支持网页授权",
            state=state, url=None, expires_in=None, timeout_s=timeout_s,
            cert_path=cert_path, cert_present=logged_in, validated=logged_in,
            account=None, zone=None, code="UNSUPPORTED",
            message=reason or "argo 当前不支持网页授权",
        )
    state = _normalize_login_state(cmd.get("state"), code="OK")
    return _login_payload(
        available=True, reason="", state=state, url=None, expires_in=None,
        timeout_s=timeout_s, cert_path=cert_path, cert_present=logged_in,
        validated=logged_in, account=None, zone=None, code="OK",
        message="",
    )


def _raise_login_error(doc: dict) -> None:
    """登录启动失败 → 契约里的 HTTP 状态 + 机器可分支的 code。**保留原文 message**。"""
    code = str(doc.get("code") or "")
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    msg = str(doc.get("message") or data.get("message") or "").strip()
    reason = str(data.get("reason") or "").strip()
    if code == "LOCK_BUSY":
        raise ApiError(409, "busy", msg or "另一个 login 操作正在进行",
                       {"reason": reason or "LOCK_BUSY"})
    if code == "UNSUPPORTED":
        raise ApiError(409, "unsupported", msg or reason or "argo 不支持网页授权",
                       {"reason": reason or msg or "unsupported"})
    if code == "INVALID_ARGUMENT":
        raise ApiError(400, "invalid_argument", msg or "参数错误",
                       {"reason": reason or code, "field": data.get("field")})
    if code == "NOT_INSTALLED":
        raise ApiError(409, "unsupported", msg or "Argo 未安装",
                       {"reason": reason or "not_installed"})
    raise ApiError(502, "argo_failed", msg or "argo login 失败",
                   {"code": code or "ARGO_FAILED", "reason": reason})


# --------------------------------------------------------------------------- 登录（网页授权）
def login_status() -> dict:
    """`GET /api/argo/login` 的读数：只跑 `tunnel login --status --json`。

    `NO_LOGIN(rc=4)` 是"还没开始登录"，不是 HTTP 错误 → `state=none`；
    kctl 缺失 → `available:false` + reason（HTTP 200）。
    """
    kctl_path = readers.argo_kctl_path()
    if not os.path.isfile(kctl_path):
        return _unavailable_login(_argo_missing_reason(kctl_path),
                                  code="NOT_INSTALLED")
    doc = _doc(["tunnel", "login", "--status"], 15)
    code = str(doc.get("code") or "")
    if code in ("NOT_INSTALLED", "TIMEOUT", "EXEC_FAILED", "NO_JSON"):
        return _unavailable_login(
            _reason(doc, "argo login --status 读取失败"),
            code=code or "ARGO_FAILED",
            message=str(doc.get("message") or ""))
    if not doc.get("ok") and code not in _LOGIN_STATUS_CODES:
        return _unavailable_login(
            _reason(doc, "argo login --status 读取失败"),
            code=code or "ARGO_FAILED",
            message=str(doc.get("message") or ""))
    return _login_from_doc(doc, available=True)


def login_start(*, force: bool = False, timeout: int | None = None) -> dict:
    """`POST /api/argo/login` 的实现：`kctl tunnel login [--force] --timeout N --json`。

    `timeout` 省略时用能力表里的 `default_timeout`（不在 PCC 写死 300）；
    能力表读不到就不传 `--timeout`，让 kctl 用它自己的默认值。
    """
    kctl_path = readers.argo_kctl_path()
    if not os.path.isfile(kctl_path):
        raise ApiError(409, "unsupported", _argo_missing_reason(kctl_path),
                       {"reason": "not_installed"})

    caps = _collect_capabilities(_doc(["capabilities"], 15))
    default_timeout = None
    if caps.get("available"):
        cmd = _cap_command(caps, "tunnel.login")
        if not isinstance(cmd, dict):
            raise ApiError(409, "unsupported",
                           "当前 argo 没有声明 tunnel.login 能力",
                           {"reason": "missing_capability"})
        if not cmd.get("supported"):
            reason = str(cmd.get("reason") or "").strip()
            raise ApiError(409, "unsupported",
                           reason or "argo 当前不支持网页授权",
                           {"reason": reason or "unsupported"})
        default_timeout = _positive_or_none(cmd.get("default_timeout"))

    args = ["tunnel", "login"]
    if force:
        args.append("--force")
    use_timeout = timeout if timeout is not None else default_timeout
    if use_timeout is not None:
        args += ["--timeout", str(use_timeout)]
    doc = _doc(args, 30)
    if doc.get("ok"):
        return _login_from_doc(doc, available=True)
    _raise_login_error(doc)
    raise AssertionError("unreachable")  # pragma: no cover


# --------------------------------------------------------------------------- 域名记忆
def _memory_key(account=None, zone=None) -> str:
    acct = str(account or "").strip()
    zn = str(zone or "").strip()
    return f"{acct}:{zn}" if (acct and zn) else "default"


def _memory_map(db) -> dict:
    if db is None:
        return {}
    try:
        raw = db.get_setting(MEMORY_SETTING_KEY, {})
    except Exception:  # noqa: BLE001 —— 记忆读不到就当没有，不冒充
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _memory_view(db, account=None, zone=None) -> dict:
    acct = _str_or_none(account)
    zn = _str_or_none(zone)
    key = _memory_key(acct, zn)
    bucket = _memory_map(db).get(key)
    bucket = bucket if isinstance(bucket, dict) else {}
    return {
        "key": key,
        "account": acct,
        "zone": zn,
        "root_domain": _str_or_none(bucket.get("root_domain")),
        "last_hostname": _str_or_none(bucket.get("last_hostname")),
        "updated_at": _str_or_none(bucket.get("updated_at")),
        "source": "pcc.settings",
    }


def memory_get(db, account=None, zone=None) -> dict:
    """`GET /api/argo/domain-memory`：当前 key 的预填记忆（只读）。"""
    return {"ok": True, **_memory_view(db, account, zone)}


def memory_set(db, key: str, *, root_domain=None, last_hostname=None) -> dict:
    """写一个 key 的记忆桶：`root_domain` 只在非空时更新，`last_hostname` 总是写。

    只动 `settings` 表里的 `argo.domain_memory`，不碰内核/argo 的真值。
    """
    if db is None:
        return {}
    mapping = _memory_map(db)
    bucket = mapping.get(key)
    bucket = dict(bucket) if isinstance(bucket, dict) else {}
    rd = str(root_domain or "").strip()
    if rd:
        bucket["root_domain"] = rd
    elif "root_domain" not in bucket:
        # 新桶也保留字段形状；空 root_domain 绝不覆盖已有值。
        bucket["root_domain"] = None
    host = str(last_hostname or "").strip()
    if host:
        bucket["last_hostname"] = host
    bucket["updated_at"] = util.now_iso()
    mapping[key] = bucket
    db.set_setting(MEMORY_SETTING_KEY, mapping)
    return bucket


def domain_memory(db, account=None, zone=None) -> dict:
    """域名记忆：给定 account/zone 用给定值；否则从能力表找当前账号/zone。"""
    if account is None or zone is None:
        kctl_path = readers.argo_kctl_path()
        if os.path.isfile(kctl_path):
            caps = _collect_capabilities(_doc(["capabilities"], 15))
            if caps.get("available"):
                cmd = _cap_command(caps, "tunnel.create")
                if isinstance(cmd, dict):
                    if account is None:
                        account = cmd.get("account")
                    if zone is None:
                        zone = cmd.get("zone")
    return memory_get(db, account, zone)


# --------------------------------------------------------------------------- 命名隧道（create + start）
def _hostname_ok(hostname: str) -> bool:
    """只做形状检查（至少两级、合法标签）；**最终由 argo/Cloudflare 判**。"""
    if not isinstance(hostname, str):
        return False
    host = hostname.strip().lower()
    if not host or len(host) > 253 or any(c.isspace() for c in host):
        return False
    if "://" in host or "/" in host:
        return False
    labels = host.rstrip(".").split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not label or len(label) > 63:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
        if not all(ch.isalnum() or ch == "-" for ch in label):
            return False
    return True


def _parse_positive_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise ApiError(400, "invalid_argument", f"{field} 必须是正整数",
                       {"field": field})
    if isinstance(value, int):
        num = value
    elif isinstance(value, str) and value.strip().isdigit():
        num = int(value.strip())
    else:
        raise ApiError(400, "invalid_argument", f"{field} 必须是正整数",
                       {"field": field})
    if num < 1:
        raise ApiError(400, "invalid_argument", f"{field} 必须是正整数",
                       {"field": field})
    return num


def _parse_named_body(body) -> dict:
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_argument", "body 必须是对象")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "invalid_argument", "name 必填", {"field": "name"})
    name = name.strip()
    if not _tunnel_name_ok(name):
        raise ApiError(400, "invalid_argument",
                       f"name 不合法（1-{NAME_MAX} 个非空白字符）",
                       {"field": "name"})
    hostname = body.get("hostname")
    if not isinstance(hostname, str) or not hostname.strip():
        raise ApiError(400, "invalid_argument", "hostname 必填",
                       {"field": "hostname"})
    hostname = hostname.strip()
    if not _hostname_ok(hostname):
        raise ApiError(400, "invalid_argument",
                       "hostname 必须是合法域名（例如 app.example.com）",
                       {"field": "hostname"})
    raw_port = body.get("origin_port")
    if raw_port is None or raw_port == "":
        raise ApiError(400, "invalid_argument",
                       "origin_port 必填（由页面从实时回源端口读取）",
                       {"field": "origin_port"})
    origin_port = _parse_positive_int(raw_port, "origin_port")
    if origin_port > 65535:
        raise ApiError(400, "invalid_argument",
                       "origin_port 必须在 1-65535 之间",
                       {"field": "origin_port"})
    root_domain = body.get("root_domain")
    if root_domain is not None and not isinstance(root_domain, str):
        raise ApiError(400, "invalid_argument", "root_domain 必须是字符串",
                       {"field": "root_domain"})
    overwrite_dns = body.get("overwrite_dns", False)
    if overwrite_dns is None:
        overwrite_dns = False
    if not isinstance(overwrite_dns, bool):
        raise ApiError(400, "invalid_argument", "overwrite_dns 必须是布尔值",
                       {"field": "overwrite_dns"})
    start = body.get("start", True)
    if start is None:
        start = True
    if not isinstance(start, bool):
        raise ApiError(400, "invalid_argument", "start 必须是布尔值",
                       {"field": "start"})
    return {
        "name": name,
        "hostname": hostname,
        "origin_port": origin_port,
        "root_domain": (root_domain or "").strip(),
        "overwrite_dns": overwrite_dns,
        "start": start,
    }


def _is_not_logged_in_reason(reason: str) -> bool:
    text = str(reason or "").lower()
    if not text:
        return False
    return any(part in text for part in
               ("not_logged_in", "cert.pem", "没有 cert", "尚未网页授权",
                "未登录", "网页授权", "tunnel login", "cert 不存在",
                "证书"))


def _raise_named_error(doc: dict) -> None:
    """create 失败 → 409/400/502；**create 成功后的 start 失败不走这里**。"""
    code = str(doc.get("code") or "")
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    why = str(data.get("reason") or "").strip()
    msg = str(doc.get("message") or data.get("message") or "").strip()
    if why in ("NOT_LOGGED_IN", "CERT_INVALID") or code in ("NOT_LOGGED_IN",
                                                             "CERT_INVALID"):
        raise ApiError(409, "not_logged_in",
                       msg or "还没有 Cloudflare 授权（cert.pem），先完成网页授权",
                       {"reason": why or code})
    if why == "DNS_ROUTE_FAILED" or code == "DNS_ROUTE_FAILED":
        raise ApiError(409, "dns_route_failed",
                       msg or "DNS 路由失败（域名可能已被其它记录占用）",
                       {"reason": why or code,
                        "overwrite_dns_hint": "确认要覆盖时带 overwrite_dns=true 重试",
                        "created": data.get("created"),
                        "reused": data.get("reused"),
                        "tunnel_id": data.get("tunnel_id")})
    if data.get("lock") or code == "LOCK_BUSY" or "锁" in msg:
        raise ApiError(409, "busy", msg or "另一个操作正在进行（锁占用）",
                       {"reason": "LOCK_BUSY"})
    if code == "UNSUPPORTED" or why == "UNSUPPORTED":
        raise ApiError(409, "unsupported", msg or "argo 当前不支持创建命名隧道",
                       {"reason": why or code})
    if code == "INVALID_ARGUMENT" or why == "INVALID_ARGUMENT":
        raise ApiError(400, "invalid_argument", msg or "参数错误",
                       {"reason": why or code, "field": data.get("field")})
    if code == "NOT_INSTALLED":
        raise ApiError(409, "unsupported", msg or "Argo 未安装",
                       {"reason": "not_installed"})
    raise ApiError(502, "argo_failed", msg or "argo tunnel create 失败",
                   {"code": code or why or "ARGO_FAILED", "reason": why})


def _named_create_impl(db, *, name: str, hostname: str, origin_port: int,
                       root_domain: str = "", overwrite_dns: bool = False,
                       start: bool = True) -> tuple[dict, dict]:
    kctl_path = readers.argo_kctl_path()
    if not os.path.isfile(kctl_path):
        raise ApiError(409, "unsupported", _argo_missing_reason(kctl_path),
                       {"reason": "not_installed"})

    caps = _collect_capabilities(_doc(["capabilities"], 15))
    cap_cmd = _cap_command(caps, "tunnel.create") if caps.get("available") else None
    if caps.get("available"):
        if not isinstance(cap_cmd, dict):
            raise ApiError(409, "unsupported",
                           "当前 argo 没有声明 tunnel.create 能力",
                           {"reason": "missing_capability"})
        if not cap_cmd.get("supported"):
            reason = str(cap_cmd.get("reason") or "").strip()
            if _is_not_logged_in_reason(reason):
                raise ApiError(409, "not_logged_in",
                               reason or "还没有 Cloudflare 授权（cert.pem），先完成网页授权",
                               {"reason": reason or "NOT_LOGGED_IN"})
            raise ApiError(409, "unsupported",
                           reason or "argo 当前不支持创建命名隧道",
                           {"reason": reason or "unsupported"})

    args = ["tunnel", "create", "--name", name, "--hostname", hostname,
            "--origin-port", str(origin_port)]
    if overwrite_dns:
        args.append("--overwrite-dns")
    doc = _doc(args, 90)
    if not doc.get("ok"):
        _raise_named_error(doc)

    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    created = bool(data.get("created"))
    reused = bool(data.get("reused"))
    tunnel_id = data.get("tunnel_id") if isinstance(data.get("tunnel_id"), str) else None
    hostname_out = str(data.get("hostname") or hostname)
    raw_origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
    origin_out = {
        "port": _as_int(raw_origin.get("port")) or origin_port,
        "proto": _str_or_none(raw_origin.get("proto")),
        "host": _str_or_none(raw_origin.get("host")),
    }
    account = _str_or_none(data.get("account"))
    zone = _str_or_none(data.get("zone"))
    if isinstance(cap_cmd, dict):
        account = account or _str_or_none(cap_cmd.get("account"))
        zone = zone or _str_or_none(cap_cmd.get("zone"))

    warnings: list[dict] = []
    # create 成功就写记忆（start 失败也保留"已创建"的 hostname 记忆）。
    if db is not None:
        try:
            memory_set(db, _memory_key(account, zone),
                       root_domain=root_domain, last_hostname=hostname_out)
        except Exception as e:  # noqa: BLE001 —— 记忆写失败不能把已创建的隧道报成失败
            warnings.append({"code": "memory_write_failed",
                             "message": f"域名记忆写入失败（{type(e).__name__}）"})
    reset_cache()

    started = False
    partial = False
    message = ""
    if start:
        sdoc = _doc(["tunnel", "start", "--tunnel", "named", "--name", name,
                     "--origin-port", str(origin_port)], 90)
        if sdoc.get("ok"):
            started = True
        else:
            # create 成功、start 失败：200 + partial=true，不能报成 create 失败。
            partial = True
            scode = str(sdoc.get("code") or "START_FAILED")
            smsg = str(sdoc.get("message") or "").strip() or "启动失败"
            warnings.append({"code": scode, "message": smsg})
            message = f"隧道已创建，但启动失败：{smsg}"
        reset_cache()

    result = {
        "ok": True,
        "created": created,
        "reused": reused,
        "started": started,
        "partial": partial,
        "tunnel": {
            "name": name,
            "hostname": hostname_out,
            "tunnel_id": tunnel_id,
            "origin": origin_out,
        },
        "message": message,
        "warnings": warnings,
    }
    return result, {"zone": zone, "account": account}


def named_create(db, *, name: str, hostname: str, origin_port: int,
                 root_domain: str = "", overwrite_dns: bool = False,
                 start: bool = True) -> dict:
    """`POST /api/argo/named`：先 create，成功且 start!=false 再 start。"""
    result, _meta = _named_create_impl(
        db, name=name, hostname=hostname, origin_port=origin_port,
        root_domain=root_domain, overwrite_dns=overwrite_dns, start=start)
    return result


# --------------------------------------------------------------------------- 小工具（鉴权/审计）
def _require_admin(ctx, req: Request) -> None:
    if ctx is None:
        return
    auth = getattr(ctx, "auth", None)
    if auth is not None:
        auth.require_admin(req)


def _guard_write(ctx, req: Request) -> None:
    """写路由的纵深防御：即使路由已标 auth=admin，处理函数里再校验一次。"""
    if ctx is None:
        return
    auth = getattr(ctx, "auth", None)
    if auth is not None:
        auth.require_admin(req)
        auth.check_csrf(req)


def _audit(ctx, req: Request, action: str, *, result: str = "ok",
           detail: dict | None = None) -> None:
    if ctx is None:
        return
    db = getattr(ctx, "db", None)
    if db is None:
        return
    user = (getattr(req, "ctx", {}) or {}).get("user") or {}
    actor = user.get("username", "") if isinstance(user, dict) else ""
    try:
        db.audit(str(actor or ""), action, ip=getattr(req, "client_ip", "") or "",
                 result=result, detail=detail or {})
    except Exception:  # noqa: BLE001 —— 审计失败不能影响主流程
        pass


def _login_response(payload: dict):
    """登录状态/URL 是一次性凭据：响应绝不进任何缓存。"""
    return json_response(payload, headers=[("Cache-Control", "no-store")])


# --------------------------------------------------------------------------- overview
def overview(*, force: bool = False, db=None) -> dict:
    """整页数据（一次取齐；每块自带 `available`/`reason`）。

    单块失败**不影响**其它块：kctl 只在某条子命令上坏掉时（例如老版本没有
    `tunnels` 子命令），安装块与能力表仍然如实返回。

    `login` 从已有 capabilities 归一化（零额外 kctl）；`domain_memory` 读
    `settings` 的当前 key（有 db 才读，缓存命中时也现读，避免记忆落后 3 秒）。
    """
    now = time.monotonic()
    if (not force) and _cache["doc"] is not None and (now - _cache["ts"]) < CACHE_TTL:
        cached = dict(_cache["doc"])
        cached["cached"] = True
        cached["cache_age"] = round(now - _cache["ts"], 3)
        if db is not None:
            acct, zn = _cap_account_zone(cached.get("capabilities") or {})
            cached["domain_memory"] = _memory_view(db, acct, zn)
        return cached

    kctl_path = readers.argo_kctl_path()
    installed = os.path.isfile(kctl_path)
    ver = _doc(["version"], 8) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                 "message": f"{kctl_path} 不存在", "_rc": 127}
    tunnels_doc = _doc(["tunnels", "list"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                                  "message": f"{kctl_path} 不存在"}
    links_doc = _doc(["links", "list"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                              "message": f"{kctl_path} 不存在"}
    journal_doc = _doc(["journal", "--limit", str(JOURNAL_LIMIT)], 15) if installed else {
        "ok": False, "code": "NOT_INSTALLED", "message": f"{kctl_path} 不存在"}
    caps_doc = _doc(["capabilities"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                             "message": f"{kctl_path} 不存在"}

    install = _collect_install(ver, kctl_path)
    tunnels, tunnels_meta = _collect_tunnels(tunnels_doc)
    links, links_meta = _collect_links(links_doc)
    journal, journal_meta = _collect_journal(journal_doc, JOURNAL_LIMIT)
    capabilities = _collect_capabilities(caps_doc)
    acct, zn = _cap_account_zone(capabilities)

    doc = {
        "ok": True,
        "project": "argo",
        "kctl": kctl_path,
        "installed": installed,
        "install": install,
        "tunnels": tunnels,
        "tunnels_meta": tunnels_meta,
        "origin_check": _origin_check(tunnels),
        "links": links,
        "links_meta": links_meta,
        "journal": journal,
        "journal_meta": journal_meta,
        "capabilities": capabilities,
        "login": _login_from_capabilities(capabilities),
        "domain_memory": _memory_view(db, acct, zn),
        "ts": time.time(),
        "cached": False,
        "cache_ttl": CACHE_TTL,
        # 「写操作走哪里」：页面上的按钮全部调 /api/actions（manifest 动作），
        # 这里只是把入口写清楚，不是让用户去控制台点菜单。
        "dispatch": {
            "manifest": "manifests/projects/argo.json",
            "endpoint": "POST /api/actions",
            "note": "页面上的按钮都在网页里执行；panel.open（原生面板）只是高级里的逃生门",
        },
    }
    _cache["ts"] = time.monotonic()
    _cache["doc"] = doc
    return doc


def reset_cache() -> None:
    """清掉去抖缓存（测试与"刚执行完动作"后的强制刷新用）。"""
    _cache["ts"] = 0.0
    _cache["doc"] = None
    _opts_cache["ts"] = 0.0
    _opts_cache["doc"] = None


# --------------------------------------------------------------------------- 公网入口
# 「新建公网入口」要的是一张"**现在**能挂什么"的清单，前端**不硬编码**任何协议/传输表：
#   * 资格（哪个内核/协议/传输能挂）→ `argo_attach.WHITELIST` + `argo_attach.judge()`，
#     两者都是唯一真源，这里只把它们"讲给前端听"；
#   * 档位（选中传输之后到底提交什么参数）→ 内核自报的字段表 `server node schema`：
#     xray 的 transport / security / enh 是**派生字段**（只读，由预置决定），所以
#     "xhttp + ENC" 落到提交参数上就是"选第几个预置" —— 这种映射只有内核知道。
#
# 结果是前端**不可能**列出 reality / hysteria2 / 裸 TCP：它们本来就被 judge() 判掉，
# 一个都不进 options。
OPTIONS_TTL = 60.0

#: 只有这些内核的 ENC（ML-KEM 会话加密）做过"能过 CDN"的真机验证（R6 D 线：
#: xray VLESS 预置 ⑤ 建得出来、`decryption` 真落地、整树 `config validate` 通过）。
#: 别处的 ENC 字段不在这里变成开关 —— 没验过的组合不假装能挂。
ENC_KERNELS = ("xray", "mihomo")

#: 页面上的内核名字（**只用于显示**；"能挂什么"的真源永远是 WHITELIST）
KERNEL_LABELS = {"xray": "Xray", "mihomo": "Mihomo", "sing-box": "Sing-box"}

#: 人能看懂的约束（每条都对应一个真判据，不是宣传语）
OPTIONS_NOTES = (
    "Reality 挂不上：经 Cloudflare 时 TLS 在边缘就终结了，Reality 那套"
    "「跟目标站握手伪装」用不上。",
    "Hysteria2 挂不上：它走 UDP/QUIC，而 Cloudflare 的 CDN 不转发 UDP，"
    "所以它根本不出现在上面的清单里。",
    "裸 TCP、gRPC、h2 也挂不上：CDN 只承载 HTTP 语义的流量（ws / httpupgrade / xhttp）。",
    "ENC（ML-KEM 会话加密）能挂：它是 VLESS 的**内层**加密，与外层 TLS 由谁终结无关。"
    "但它与回落（fallbacks）在内核里硬互斥 —— 开了 ENC 就不能再配回落。",
    "回源提醒：Argo 把公网流量导到隧道的回源端口（默认 127.0.0.1:18080），"
    "那个端口上没人监听时，域名会一直 502。",
    "证书提醒：Argo 在 Cloudflare 边缘终结公网 TLS，回源默认走 http://127.0.0.1，"
    "**不需要**本地源站证书（/etc/argo/cert.pem 是 Argo 账号授权证书，不是站点 TLS 证书）。"
    "只有显式把回源改成 https 时才需要 cloudflared 信任的源站证书，且不能关闭校验。",
)

#: 「档位清单」缓存（秒）：字段表来自内核，只有升级才会变；隧道/伪装页的**实时**
#: 状态不走这份缓存（overview 自带 3s 去抖，landing 直接读进程状态）。
_opts_cache: dict = {"ts": 0.0, "doc": None, "notes": []}


def _same_transport(value, want: str) -> bool:
    """内核枚举里的传输名是不是 `want` 这同一个语义（`WebSocket` vs `ws` 都认）。"""
    raw = str(value or "").strip().lower()
    return raw == want or argo_attach.TRANSPORT_ALIASES.get(raw) == want


def _plain_params(idx: dict, transport: str) -> dict | None:
    """没有预置的内核（mihomo / sing-box）：把"选中的传输"翻成提交参数。

    返回 None = 这个内核压根没有这个传输（那就不该列给用户）。
    """
    params: dict = {}
    field = idx.get("transport") or {}
    values = [str(v) for v in (field.get("values") or [])]
    if field and not field.get("derived") and values:
        picked = next((v for v in values if _same_transport(v, transport)), "")
        if not picked:
            return None
        params["transport"] = picked
    # sing-box 用 `cert: reality|self|real` 表达安全层：默认若是 reality，不显式改掉
    # 就会建出一个"挂不上 CDN"的节点（judge 也会判掉，只是别让用户白点一次）。
    cert = idx.get("cert") or {}
    cvalues = [str(v) for v in (cert.get("values") or [])]
    if (cert and not cert.get("derived") and str(cert.get("type") or "") == "enum"
            and any(v.strip().lower() == "reality" for v in cvalues)
            and str(cert.get("default") or "").strip().lower() == "reality"):
        picked = next((v for v in cvalues if v.strip().lower() in ("real", "tls")), "")
        if not picked:
            return None
        params["cert"] = picked
    return params


def _option(project: str, params: dict, label: str, verdict: dict) -> dict:
    """一个**可提交**的档位（已经过 judge()，所以进来的一定能挂）。"""
    enc = bool(verdict.get("enc")) and project in ENC_KERNELS
    return {
        "label": label,
        "transport": verdict["transport"],
        "security": verdict["security"],
        "enc": enc,
        "fallback": not enc,          # ENC 与回落内核级互斥 → 带 ENC 的档位不能配回落
        "params": params,             # 直接进 POST /api/nodes/create 的 params
    }


def _protocol_entry(project: str, proto: str, doc: dict) -> dict:
    """某个 内核+协议 的传输清单与档位（只留 judge() 判合格的）。"""
    idx = node_schema.field_index(doc)
    transports = list(argo_attach.WHITELIST[project]["transports"])
    presets = [p for p in (doc.get("presets") or []) if isinstance(p, dict)]
    options: list[dict] = []
    if presets:
        for p in presets:
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            exp = argo_attach.expected(doc, {"preset": pid})
            if exp.get("transport") not in transports:
                continue
            verdict = argo_attach.judge(project, proto, **exp)
            if not verdict["eligible"]:
                continue
            options.append(_option(project, {"preset": pid},
                                   str(p.get("label") or pid), verdict))
    else:
        for transport in transports:
            params = _plain_params(idx, transport)
            if params is None:
                continue
            exp = dict(argo_attach.expected(doc, params))
            # 内核没有传输层开关 = 传输由它自己的档位固定，能挂与否由 WHITELIST 断言
            exp["transport"] = exp.get("transport") or transport
            verdict = argo_attach.judge(project, proto, **exp)
            if not verdict["eligible"]:
                continue
            options.append(_option(project, params, f"{transport.upper()} 档", verdict))

    # 没有预置、但字段表有布尔 `enc` 的内核（mihomo）：同一传输再生成一条
    # 带 ENC 的档位，页面才会出现"开 ENC"开关；字段表仍是唯一真源。
    enc_field = idx.get("enc") or {}
    if (project in ENC_KERNELS
            and str(enc_field.get("type") or "") == "bool"):
        if presets:
            # 有预置的内核（mihomo）：同一预置再给一条带 ENC 的档位；不能因为
            # 现在有 presets 就把 ENC 选项丢掉（v0.2.95 真机回归）。
            for o in list(options):
                base = dict(o.get("params") or {})
                if not base.get("preset"):
                    continue
                enc_params = dict(base)
                enc_params["enc"] = True
                exp = argo_attach.expected(doc, enc_params)
                exp["transport"] = exp.get("transport") or o.get("transport") or ""
                verdict = argo_attach.judge(project, proto, **exp)
                if verdict["eligible"]:
                    options.append(_option(
                        project, enc_params,
                        f"{o.get('label') or base['preset']} + 后量子 ENC", verdict))
        else:
            for transport in transports:
                base = _plain_params(idx, transport)
                if base is None:
                    continue
                enc_params = dict(base)
                enc_params["enc"] = True
                exp = argo_attach.expected(doc, enc_params)
                exp["transport"] = exp.get("transport") or transport
                verdict = argo_attach.judge(project, proto, **exp)
                if verdict["eligible"]:
                    options.append(_option(
                        project, enc_params,
                        f"{transport.upper()} + 后量子 ENC", verdict))

    # 同一个 (传输, 是否 ENC) 只留第一条：档位名不同、效果一样的不占两行
    seen: set[tuple[str, bool]] = set()
    uniq: list[dict] = []
    for o in options:
        key = (str(o["transport"]), bool(o["enc"]))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(o)

    labels = {str(o["transport"]) for o in uniq}
    return {
        "id": proto,
        "label": str(doc.get("protocol_label") or "").strip() or proto.upper(),
        # 只列"真有合格档位"的传输（顺序 = 内核预置/白名单的顺序）
        "transports": [t for t in transports if t in labels],
        "enc": any(bool(o["enc"]) for o in uniq),
        "fallback": any(bool(o["fallback"]) for o in uniq),
        "options": uniq,
        # 这三格是"前端可以把哪些值补进 params"的提示（字段表里真有这一项才为真）
        "port": bool(idx.get("port")) and not (idx.get("port") or {}).get("derived"),
        "domain": bool(idx.get("domain")) and not (idx.get("domain") or {}).get("derived"),
        # 先沿用 cdn：旧内核的 mknode 还不认 loopback（新 kctl + 旧脚本会拒），
        # 等内核脚本随安装器一起升级后再把默认切到 loopback。
        "tier": "cdn" if "cdn" in [str(v) for v in
                                   ((idx.get("tier") or {}).get("values") or [])] else "",
    }


def _kernel_entry(project: str) -> tuple[dict | None, list[str]]:
    """一个内核的清单；`protocols` 全空就当它不存在（hysteria2 就是这样消失的）。"""
    name = KERNEL_LABELS.get(project, project)
    spec = argo_attach.WHITELIST.get(project) or {}
    protocols: list[dict] = []
    notes: list[str] = []
    for proto in (spec.get("protocols") or ()):
        doc = node_schema.get(project, proto)
        if not doc.get("supported"):
            if str(doc.get("code") or "") == "UNSUPPORTED":
                notes.append(f"{name} 没有 {proto} 的字段表（内核不支持按字段表建这个协议），"
                             f"所以不列它")
            else:
                notes.append(f"{name} 的 {proto} 读不到字段表，先不列："
                             f"{doc.get('reason') or doc.get('code') or '内核没有给出原因'}")
            continue
        entry = _protocol_entry(project, proto, doc)
        if entry["options"]:
            protocols.append(entry)
        else:
            notes.append(f"{name} 的 {proto} 现在没有能过 CDN 的档位"
                         f"（内核字段表里没有符合条件的预置）")
    if not protocols:
        return None, notes
    return {"id": project, "label": name, "protocols": protocols}, notes


def _landing_block() -> dict:
    """本机伪装页（回源默认打的就是它）：只报真实进程状态，读不到就说不知道。"""
    out: dict = {"running": False, "port": None, "reason": ""}
    try:
        from . import landing as landing_mod
        st = landing_mod.status(None) or {}
        out["running"] = bool(st.get("running"))
        out["port"] = st.get("port")
    except Exception as e:  # noqa: BLE001 —— 读不到就只说读不到
        out["reason"] = f"读不到伪装页状态（{type(e).__name__}: {e}）"
    return out


def entry_options(*, force: bool = False) -> dict:
    """「新建公网入口」的整块数据：能挂什么 + 挂到哪（只读，零副作用）。

    形状见 `docs/29-argo-entry.md`；`data.kernel[].protocols[].options[].params`
    是可以**原样**塞进 `POST /api/nodes/create` 的 `params`。
    """
    now = time.monotonic()
    cached = False
    age = 0.0
    notes: list[str] = []
    kernels: list = []
    if (not force) and _opts_cache["doc"] is not None \
            and (now - _opts_cache["ts"]) < OPTIONS_TTL:
        cached = True
        age = round(now - _opts_cache["ts"], 3)
        kernels = [dict(k) for k in _opts_cache["doc"]]
        notes = list(_opts_cache.get("notes") or [])
    else:
        for project in argo_attach.WHITELIST:
            entry, knotes = _kernel_entry(project)
            notes.extend(knotes)
            if entry:
                kernels.append(entry)
        _opts_cache["ts"] = time.monotonic()
        _opts_cache["doc"] = kernels
        _opts_cache["notes"] = notes

    ov = overview()
    tunnels = []
    for t in (ov.get("tunnels") or []):
        if not isinstance(t, dict):
            continue
        tunnels.append({
            "name": str(t.get("name") or "default"),
            "mode": t.get("mode"),
            "domain": t.get("domain") or None,
            "running": bool(t.get("running")) or str(t.get("state") or "") == "running",
            "routes": int(t.get("routes") or 0),
        })
    return {
        "ok": True,
        "data": {
            "kernel": kernels,
            "tunnels": tunnels,
            "landing": _landing_block(),
            "notes": [*OPTIONS_NOTES, *notes],
        },
        "installed": bool(ov.get("installed")),
        "ts": time.time(),
        "cached": cached,
        "cache_age": age,
        "cache_ttl": OPTIONS_TTL,
    }



# --------------------------------------------------------------------------- routes
def routes(name: str) -> dict:
    """`kctl route list --name <t>`：原样透传 `routes[]`。"""
    tunnel_name = str(name or "").strip() or "default"
    if not _tunnel_name_ok(tunnel_name):
        return {
            "available": False, "tunnel": tunnel_name, "count": 0, "routes": [],
            "reason": f"隧道名不合法（1-{NAME_MAX} 个非空白字符）",
            "source": "kctl route list",
        }
    doc = _doc(["route", "list", "--name", tunnel_name], 15)
    if not doc.get("ok"):
        return {
            "available": False, "tunnel": tunnel_name, "count": 0, "routes": [],
            "reason": _reason(doc, "argo route list 读取失败"),
            "source": "kctl route list",
        }
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    rows = data.get("routes") if isinstance(data.get("routes"), list) else []
    return {
        "available": True, "reason": "", "tunnel": str(data.get("tunnel") or tunnel_name),
        "count": int(data.get("count") or len(rows)), "routes": rows,
        "config": data.get("config"), "ingress_managed": data.get("ingress_managed"),
        "source": f"kctl route list --name {tunnel_name}",
    }


# --------------------------------------------------------------------------- health
def health(name: str = "") -> dict:
    """逐条调用 `kctl health --name <t>` 并聚合。

    为什么不用 `kctl health --all`：随包的 kctl 在 `--all` 里用环境变量
    `ARGO_TUNNEL_NAME` 切子进程作用域，但子进程里的 `cmd_health` 又无条件
    `scope_for_name default`，于是每个隧道都被按 default 探测（3 条隧道全报
    `running:false`，tunnel-01/02 的域名还成了 default 的域名）。PCC 侧改为
    逐条 `--name`，结果仍是每条隧道自己的状态；同时不再依赖那条有缺陷的聚合路径。
    """
    tunnel_name = str(name or "").strip()
    if tunnel_name and not _tunnel_name_ok(tunnel_name):
        return {"available": False, "count": 0, "tunnels": [],
                "reason": f"隧道名不合法（1-{NAME_MAX} 个非空白字符）"}
    if tunnel_name:
        args = ["health", "--name", tunnel_name]
        doc = _doc(args, 90)
        if not doc.get("ok"):
            return {"available": False, "count": 0, "tunnels": [],
                    "reason": _reason(doc, "argo health 读取失败"),
                    "source": " ".join(["kctl", *args])}
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        row = dict(data)
        row.setdefault("name", str(data.get("tunnel") or tunnel_name))
        return {"available": True, "reason": "", "all": False,
                "count": 1, "tunnels": [row],
                "source": " ".join(["kctl", *args])}

    listing = _doc(["tunnels", "list"], 15)
    if not listing.get("ok"):
        return {"available": False, "count": 0, "tunnels": [],
                "reason": _reason(listing, "argo tunnels list 读取失败"),
                "source": "kctl health --name <每条隧道>"}
    data = listing.get("data") if isinstance(listing.get("data"), dict) else {}
    items = data.get("tunnels") if isinstance(data.get("tunnels"), list) else []
    rows: list[dict] = []
    for item in items:
        n = str((item or {}).get("name") or "").strip()
        if not n or not _tunnel_name_ok(n):
            continue
        doc = _doc(["health", "--name", n], 60)
        if not doc.get("ok"):
            rows.append({"name": n, "running": None,
                         "actions": _reason(doc, "argo health 读取失败")})
            continue
        payload = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        row = dict(payload)
        row.setdefault("name", str(payload.get("tunnel") or n))
        rows.append(row)
    return {"available": True, "reason": "", "all": True,
            "count": len(rows), "tunnels": rows,
            "source": "kctl health --name <每条隧道>"}


# --------------------------------------------------------------------------- 路由注册
def register(router, ctx: Ctx) -> None:

    @router.get("/api/argo/overview")
    def argo_overview(req: Request):
        """Argo 工作区整页数据（只读）。未安装/单块失败都**不 500**。"""
        db = getattr(ctx, "db", None) if ctx is not None else None
        return overview(force=req.q_bool("fresh", False), db=db)

    # ------------------------------------------------------------ Cloudflare 网页授权
    @router.get("/api/argo/login", auth="admin")
    def argo_login_status(req: Request):
        """当前网页授权状态（只读；`NO_LOGIN` 是 none，不是错误）。"""
        _require_admin(ctx, req)
        return _login_response(login_status())

    @router.post("/api/argo/login", auth="admin")
    def argo_login_start(req: Request):
        """开始/重开网页授权。登录 URL 只进响应，**不进审计**。"""
        _guard_write(ctx, req)
        force = False
        timeout = None
        try:
            body = req.json()
            if not isinstance(body, dict):
                raise ApiError(400, "invalid_argument", "body 必须是对象")
            raw_force = body.get("force")
            if raw_force is not None:
                if not isinstance(raw_force, bool):
                    raise ApiError(400, "invalid_argument", "force 必须是布尔值",
                                   {"field": "force"})
                force = raw_force
            raw_timeout = body.get("timeout")
            if raw_timeout is not None:
                timeout = _parse_positive_int(raw_timeout, "timeout")
            payload = login_start(force=force, timeout=timeout)
        except ApiError as e:
            _audit(ctx, req, "argo.login.start", result="failed",
                   detail={"code": e.code, "force": force, "timeout": timeout})
            raise
        _audit(ctx, req, "argo.login.start", result="ok",
               detail={"state": payload.get("state"), "code": payload.get("code"),
                       "force": force, "timeout": timeout})
        reset_cache()
        return _login_response(payload)

    # ------------------------------------------------------------ 命名隧道（cert 方式）
    @router.post("/api/argo/named", auth="admin")
    def argo_named_create(req: Request):
        """创建 named 隧道并启动（create 成功 start 失败 → 200 partial）。"""
        _guard_write(ctx, req)
        parsed = None
        try:
            parsed = _parse_named_body(req.json())
            db = getattr(ctx, "db", None) if ctx is not None else None
            result, meta = _named_create_impl(db, **parsed)
        except ApiError as e:
            _audit(ctx, req, "argo.named.create", result="failed",
                   detail={"code": e.code,
                           "field": (e.detail.get("field")
                                     if isinstance(e.detail, dict) else None)})
            raise
        _audit(ctx, req, "argo.named.create",
               result=("partial" if result.get("partial") else "ok"),
               detail={"zone": meta.get("zone"),
                       "created": result.get("created"),
                       "reused": result.get("reused"),
                       "started": result.get("started"),
                       "partial": result.get("partial")})
        return result

    # ------------------------------------------------------------ 域名记忆（只读；写随 named）
    @router.get("/api/argo/domain-memory", auth="admin")
    def argo_domain_memory(req: Request):
        """当前账号/zone 的预填记忆（不是内核默认值，不覆盖 argo 真值）。"""
        _require_admin(ctx, req)
        db = getattr(ctx, "db", None) if ctx is not None else None
        return domain_memory(db, account=req.q("account"), zone=req.q("zone"))

    @router.get("/api/argo/link-config", auth="admin")
    def argo_link_config(req: Request):
        """挂载关系里某个内核节点的客户端配置（links 页面原位分享）。"""
        project = str(req.q("project") or "").strip().lower()
        node = str(req.q("node") or "").strip()
        if not project or not node:
            raise ApiError(400, "invalid_argument",
                           "project 和 node 都必须给（links 的 ref：project:node）")
        return node_client.build(project, node)

    @router.get("/api/argo/routes")
    def argo_routes(req: Request):
        """某条隧道的 ingress 路由（`--name` 缺省 = default）。"""
        return routes(str(req.q("name") or "default"))

    @router.get("/api/argo/health")
    def argo_health(req: Request):
        """自愈检查（`health --all`，或 `?name=<t>` 只查一条）。"""
        return health(str(req.q("name") or ""))

    @router.get("/api/argo/entry-options", auth="admin")
    def argo_entry_options(req: Request):
        """「新建公网入口」的清单：能挂什么内核/协议/传输/档位 + 隧道与伪装页现状。

        只读、零副作用（读内核字段表 + argo 的只读读数）；`?fresh=1` 绕过去抖缓存。
        管理员限定：这一块的下一个动作就是「建一个节点并挂上去」（那是 admin 写操作）。
        """
        return entry_options(force=req.q_bool("fresh", False))
