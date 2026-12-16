"""自定义建节点：内核对参数 schema（`server node schema`）+ 带参数创建。

契约：`handoff/design-2026-12-09/NODE-SCHEMA-CONTRACT.md`、`CUSTOM-NODE-DESIGN.md` §四。

三条规矩（都是"不撒谎"的具体写法）：

  1. **字段的真源是内核**。本模块**不编字段、不给默认值、不抄枚举**：
     `get()` 只把 `kctl server node schema --proto <p> --json` 的 `data`
     透传出去；内核没实现 / 返回形状不对 → `supported:false` + `reason`，
     绝不凭空造一张表让前端画出"能填但其实没用"的控件。
  2. **PCC 只做提前拦截**（必填 / 类型 / 未知键 / 枚举越界）。拦下来的是
     "必然被内核 `INVALID_ARGUMENT(2)` 拒绝"的请求，错误文案与内核同一套用词
     （字段名、`只能是 a / b`、`必须在 1-65535 之间`）。**内核仍是权威**：
     PCC 不复制内核的枚举表（枚举来自刚刚拿到的同一份 schema），也绝不把
     自己的默认值塞进请求 —— 没给的值由内核按它自己的默认值补。
  3. **密钥类字段只允许"留空自动生成"**：`secret:true` / `type=secret` 的字段
     不回显、不进审计（`api_install`/`mcp_tools` 用 `mask_params()` 抹掉），
     提交空串等于"交给内核生成"。

`create()` 还负责"同一台主机同一时间只允许 1 个建节点任务"（`exclusive()`）：
并发第二个请求拿到 409 + 正在跑的那一条是谁发起的，而不是让两个内核脚本
同时去抢同一个端口/同一份配置。
"""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time

from . import kernelcli, util

#: 四个内核项目 id（真源在 kernelcli，不另抄一份）
PROJECTS = kernelcli.PROJECTS

#: 契约里 `type` 的封闭集（schema 里出现别的值不算错，按 text 画）
#:
#: `json` 是 R2 契约 §3.3/§4.1 新增的类型（xray `fallbacks` 数组）：
#: 允许 dict / list / 合法 JSON 字符串，**合法后原样提交**（PCC 不改写结构）。
FIELD_TYPES = ("text", "int", "enum", "bool", "port", "domain",
               "path", "secret", "duration", "json")

#: 命令级参数：协议是 `--proto <p>`，不是 `--params` 里的字段。
#: 有的内核（xray）会把 `proto` 也列进 fields（方便表单自描述），但 PCC 的
#: `create(project, proto, params)` 只有一个协议入口 —— 这里不重复提交、
#: 也不因为它 `required:true` 就要求用户再填一遍。
COMMAND_FIELD = "proto"

#: schema 缓存 TTL（秒）。字段表只在内核升级后才会变，60s 足够"升级完刷新一次就准"，
#: 又不至于每次打开表单都跑一遍 kctl。`refresh=True` 可强制重探。
CACHE_TTL = 60.0

#: `--params` 的 JSON 里不允许出现的东西：没有（argv 直传，不过 shell）。
#: 契约里那条"值里不许含单引号"是给 shell 拼接用的；这里用 argv，不设该限制。

_NO_SCHEMA_CMD = ("这台机器的 kctl 没有声明只读命令 `server node schema`"
                  "（capabilities.commands 里没有 supported）；字段表只能由内核导出，"
                  "PCC 不替它编。请先把内核侧 kctl.sh 升级到带该命令的版本后刷新")

_NO_PARAMS_CMD = ("这台机器的 kctl 只声明了 `server node create`，没有声明 "
                  "`server node create --params`：PCC 不会把参数交给一个会静默忽略"
                  "参数的旧版本（否则用户以为 key 生效了，节点却是默认配置）。"
                  "请先升级内核侧 kctl.sh")

#: 域名/SNI 的轻量校验：只挡"明显非法"（空格、中文、`http://` 前缀、下划线），
#: 真正的合法性由内核判（PCC 不假装比内核更懂域名）。
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

#: 内核退出码 → HTTP（与 api_hy2 的 KCTL_STATUS 同口径）
KCTL_STATUS = {
    "INVALID_ARGUMENT": 400,
    "UNSUPPORTED": 409,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "PERMISSION_DENIED": 403,
    "DEPENDENCY_MISSING": 503,
    "TIMEOUT": 504,
    "INTERNAL": 500,
}

#: (project, proto) -> (ts, doc)
_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_SCHEMA_LOCK = threading.Lock()

#: 同一时间只允许 1 个建节点任务（进程内；主机级"一次一个"就够）
_CREATE_LOCK = threading.Lock()
_ACTIVE: dict = {}


# --------------------------------------------------------------------- 异常
class Unsupported(RuntimeError):
    """内核侧没有这个能力（或 schema 形状不对）——如实拒绝，不假装支持。"""

    def __init__(self, project: str, proto: str, reason: str,
                 code: str = "UNSUPPORTED"):
        self.project = project
        self.proto = proto
        self.reason = reason or "内核没有声明这个能力"
        self.code = code or "UNSUPPORTED"
        super().__init__(f"[{project}/{proto}] {self.code}: {self.reason}")


class ParamsError(ValueError):
    """PCC 的提前拦截（必填 / 类型 / 未知键 / 枚举越界）。内核仍会再校一遍。"""

    def __init__(self, errors: list[dict]):
        self.errors = [dict(e) for e in (errors or [])]
        super().__init__("；".join(str(e.get("message") or "") for e in self.errors)
                         or "参数不合法")


# ---------------------------------------------------------------- 小工具
def _require_project(project: str) -> str:
    p = (project or "").strip()
    if p not in PROJECTS:
        raise util.bad_request("project 只能是 " + " / ".join(PROJECTS))
    return p


def _require_proto(proto: str) -> str:
    p = (proto or "").strip()
    if not p:
        raise util.bad_request("缺少 proto（要读哪个协议的字段表）")
    if len(p) > 64 or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$", p):
        raise util.bad_request(f"proto 不合法：{p!r}（只允许字母/数字/点/短横线）")
    return p


def _spec(project: str, command: str) -> dict | None:
    """读能力表里的某条命令声明；读不到返回 None（不是"不支持"）。"""
    try:
        caps = kernelcli.capabilities(project)
    except Exception:                      # noqa: BLE001 —— 读不到能力表只是少一条依据
        return None
    if not isinstance(caps, dict):
        return None
    cmds = caps.get("commands") if isinstance(caps.get("commands"), dict) else {}
    spec = cmds.get(command)
    if spec is None:                       # 早期也见过平铺的版本
        spec = caps.get(command)
    return spec if isinstance(spec, dict) else None


def _empty(value) -> bool:
    """空值语义：None / "" / [] 都算"没给"（= 交给内核）。0 与 False 不算。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return not value
    return False


def _match(value, allowed) -> bool:
    """show_if / required_if 的取值比较（`True` 与 `"on"` 这类写法都认）。"""
    if not allowed:
        return False
    want = {str(a) for a in allowed}
    if isinstance(value, bool):
        return ("true" if value else "false") in want or (
            "on" if value else "off") in want
    return str(value) in want


def invalidate(project: str | None = None) -> None:
    """清 schema 缓存（内核升级/装完 kctl 后由调用方或测试用）。"""
    with _SCHEMA_LOCK:
        if project:
            for key in [k for k in _CACHE if k[0] == project]:
                _CACHE.pop(key, None)
        else:
            _CACHE.clear()


def active() -> dict:
    """当前正在跑的建节点任务（没有就是空 dict）。"""
    return dict(_ACTIVE)


@contextlib.contextmanager
def exclusive(*, project: str = "", proto: str = "", actor: str = ""):
    """同一时间只允许 1 个建节点任务；抢不到就 409 + 正在跑的那一条。"""
    if not _CREATE_LOCK.acquire(blocking=False):
        running = active()
        raise util.conflict(
            "已经有一个建节点任务在跑，等它结束再试",
            {"active": running})
    _ACTIVE.clear()
    _ACTIVE.update({"project": project, "proto": proto, "actor": actor,
                    "started_at": util.now()})
    try:
        yield dict(_ACTIVE)
    finally:
        _ACTIVE.clear()
        _CREATE_LOCK.release()


# ------------------------------------------------------------------- schema
def get(project: str, proto: str, *, refresh: bool = False) -> dict:
    """取内核自报的字段表（只读、无副作用、非 root 可跑）。

    返回形状（前端/API 共用一个）::

        {"supported": bool, "project": str, "proto": str, "kernel": str,
         "protocol_label": str, "fields": [ ...原样透传... ],
         "presets": [...], "meta": {...}, "reason": str, "code": str}

    `supported:false` 时 `fields` 一定是空数组：**PCC 不编字段**。
    """
    project = _require_project(project)
    proto = _require_proto(proto)
    key = (project, proto)
    if not refresh:
        with _SCHEMA_LOCK:
            hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return dict(hit[1])
    doc = _fetch(project, proto)
    with _SCHEMA_LOCK:
        _CACHE[key] = (time.time(), doc)
    return dict(doc)


def _fetch(project: str, proto: str) -> dict:
    out = {"supported": False, "project": project, "proto": proto,
           "kernel": project, "protocol_label": "", "fields": [],
           "presets": [], "meta": {}, "reason": "", "code": "",
           "source": "kctl server node schema --proto <p> --json"}
    declared = _spec(project, "server.node.schema")
    if isinstance(declared, dict) and not declared.get("supported"):
        out["code"] = "UNSUPPORTED"
        out["reason"] = (str(declared.get("reason") or "").strip()
                         or _NO_SCHEMA_CMD)
        return out
    try:
        doc = kernelcli.call(project, "server", "node", "schema",
                             "--proto", proto, timeout=60)
    except kernelcli.CliError as e:
        out["code"] = e.code or "UNSUPPORTED"
        msg = (e.message or "").strip() or f"内核返回 {out['code']}"
        # UNSUPPORTED 就是"这个协议没有问答应层"；其它错误原样带上码，不吞
        out["reason"] = msg if e.code == "UNSUPPORTED" else f"{e.code}：{msg}"
        return out
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    fields = data.get("fields")
    if not isinstance(fields, list) or not fields:
        # 内核说 OK 却没给字段：宁可不支持，也不让前端画一张空表
        out["code"] = "UNSUPPORTED"
        out["reason"] = ("内核返回的字段表为空或形状不对（PCC 不替内核编字段）："
                         + _shape_hint(data))
        return out
    out.update({
        "supported": True, "code": "OK", "reason": "",
        "kernel": str(data.get("kernel") or project),
        "protocols": [str(p) for p in (data.get("protocols") or [])
                      if isinstance(p, str)][:64],
        "protocol_label": str(data.get("protocol_label") or ""),
        "fields": [f for f in fields if isinstance(f, dict)],
        "presets": [p for p in (data.get("presets") or []) if isinstance(p, dict)],
        "meta": data.get("meta") if isinstance(data.get("meta"), dict) else {},
        "duration_ms": doc.get("_duration_ms"),
    })
    # mihomo 的 `--proto` 既认协议名（vless）也认 gen 档位（vless-ws），落盘的是 gen。
    # 名字和落盘形态不一致时，面板必须能说出来（否则用户选 vless、建出来是 vless-ws）。
    # 真源在内核：这里只透传它自己给的 `gen` / `proto_alias`，PCC 不推导、不硬编码映射。
    if str(data.get("gen") or "").strip():
        out["gen"] = str(data["gen"]).strip()
    if isinstance(data.get("proto_alias"), bool):
        out["proto_alias"] = data["proto_alias"]
    return out


def _shape_hint(data) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(data)
    return text[:200]


# ------------------------------------------------------------------ 校验
def field_index(doc: dict) -> dict[str, dict]:
    """name -> field（保持内核给的有序数组顺序）。"""
    out: dict[str, dict] = {}
    for f in (doc.get("fields") or []):
        if isinstance(f, dict) and str(f.get("name") or "").strip():
            out[str(f["name"]).strip()] = f
    return out


def effective_values(doc: dict, params: dict) -> dict:
    """联动判定用的"生效值"：内核默认值 + 本次给的。

    只用于**判断 show_if / required_if**，不会被提交 —— 没给的值仍然由内核补。
    """
    out: dict = {}
    # 协议由命令行 --proto 给，联动判定里也当作"已经确定"
    if doc.get("proto"):
        out[COMMAND_FIELD] = doc["proto"]
    for name, f in field_index(doc).items():
        if f.get("derived"):
            continue
        default = f.get("default")
        if not _empty(default):
            out[name] = default
    for name, value in (params or {}).items():
        f = field_index(doc).get(name) or {}
        if f and f.get("derived"):
            continue
        if not _empty(value):
            out[name] = value
    return out


def is_visible(field: dict, values: dict) -> bool:
    """`show_if` 全部 AND；没有条件 = 可见。"""
    cond = field.get("show_if")
    if not isinstance(cond, dict) or not cond:
        return True
    return all(_match(values.get(k), v) for k, v in cond.items())


def is_required(field: dict, values: dict) -> bool:
    """无条件 `required`，或 `required_if` 全部满足。"""
    if field.get("required"):
        return True
    cond = field.get("required_if")
    if not isinstance(cond, dict) or not cond:
        return False
    return all(_match(values.get(k), v) for k, v in cond.items())


def _label(field: dict) -> str:
    name = str(field.get("name") or "")
    label = str(field.get("label") or "").strip()
    if not label or label == name:
        return name
    # 内核的 label 本来就常常自带字段名（如 `回落 (fallbacks)`、`端口 (port)`）。
    # 再拼一次就成了「回落 (fallbacks)（fallbacks） 必须是合法 JSON」——
    # 用户看到的报错里字段名出现两遍。已含 name 就不再拼（用词边界匹配，
    # 避免 name 恰好是 label 里某个更长单词的子串时误判）。
    if re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(name.lower()),
                 label.lower()):
        return label
    return f"{label}（{name}）"


def _as_int(value):
    """整数或纯数字字符串 → int；其它 → None。bool 不算数字。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value.strip())
    return None


def _short(value, limit: int = 40) -> str:
    """错误文案里回显用户输入用的短串（不整段贴回去，也不吞掉是哪一段错了）。"""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = repr(value)
    return text if len(text) <= limit else text[:limit] + "…"


#: 端口区间写法：`a-b`（允许两端空白，例如 `"30500 - 30510"`）。
#: 只在字段带 `range:true` 时才用；不带 range 的 port 字段**看不到这个正则**。
_PORT_RANGE_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")

#: 端口区间上限（R2 契约 §2.2/§4.1：每个端口一个 socket，跨度不许无限大）。
PORT_RANGE_MAX_SPAN = 200
PORT_RANGE_MIN = 1024
PORT_RANGE_MAX = 65535


def is_range_port(field: dict) -> bool:
    """这个字段是不是"允许 `a-b` 区间"的端口字段（= 内核写了 `range: true`）。"""
    return (str(field.get("type") or "text") == "port"
            and bool(field.get("range")))


def _check_plain_port(label: str, value, *, ranged: bool = False) -> tuple[object, str]:
    """单个端口的老口径（1-65535，数字字符串规范化成 int）——**行为不变**。"""
    num = _as_int(value)
    if num is None:
        if ranged:
            # 带 range 的字段：文案同时说清"也接受区间"，否则用户不知道还有 a-b 这种写法
            return value, (f"{label} 必须是整数端口或端口区间 a-b"
                           f"（例如 30500-30510）：当前 {value!r}")
        return value, f"{label} 必须是整数（1-65535）：当前 {value!r}"
    if not 1 <= num <= 65535:
        return num, f"{label} 必须在 1-65535 之间：{num}"
    return num, ""


def _check_port(field: dict, value) -> tuple[object, str]:
    """`port` 类型：默认只收整数；**只有** `range: true` 时才额外收字符串 `"a-b"`。

    区间口径（与内核 R2 契约一致）：`1024 <= a <= b <= 65535` 且 `b-a <= 200`；
    合法后**原样（字符串）提交** —— PCC 不把它改写成列表/两个整数，内核才是权威
    （只去掉两端空白，写成 `a-b` 的规范形式，避免把 `1024 - 1224` 这种带空格的串
    交给内核自己再猜）。错误文案必须含"区间"与两端数值，前端据此标回控件。
    """
    label = _label(field)
    ranged = is_range_port(field)
    if ranged and isinstance(value, str) and "-" in value:
        text = value.strip()
        m = _PORT_RANGE_RE.match(text)
        if not m:
            return value, (f"{label} 的端口区间必须是 a-b 两段数字"
                           f"（例如 30500-30510）：当前 {value!r}")
        a, b = int(m.group(1)), int(m.group(2))
        if a > b:
            return text, (f"{label} 的端口区间 {a}-{b} 倒置："
                          f"起始端口不能大于结束端口（当前 {a}-{b}）")
        if a < PORT_RANGE_MIN or b > PORT_RANGE_MAX:
            return text, (f"{label} 的端口区间 {a}-{b} 越界："
                          f"两端必须在 {PORT_RANGE_MIN}-{PORT_RANGE_MAX} 之间"
                          f"（当前 {a}-{b}）")
        if b - a > PORT_RANGE_MAX_SPAN:
            return text, (f"{label} 的端口区间 {a}-{b} 跨度超限："
                          f"跨度 {b - a} 不能超过 {PORT_RANGE_MAX_SPAN}"
                          f"（当前 {a}-{b}）")
        # 合法：原样按 `a-b` 字符串提交（只把两端数字规范化，不换成列表/两个整数）
        return f"{a}-{b}", ""
    return _check_plain_port(label, value, ranged=ranged)


def _check_json(field: dict, value) -> tuple[object, str]:
    """`json` 类型（R2 契约 §3.3/§4.1）：dict / list / 合法 JSON 字符串。

    **合法后原样提交**：字符串仍是字符串、数组仍是数组、键顺序不变 —— PCC 不替
    内核理解结构（`fallbacks` 的顺序就是优先级，改写即出错）。对象/数组本身合法，
    只有"看起来像 JSON 但 `json.loads` 失败"的字符串才拒，文案固定含"必须是合法 JSON"。
    """
    label = _label(field)
    if isinstance(value, (dict, list)):
        return value, ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return value, ""            # 空串 = 交给内核（上层已按"没填"处理）
        try:
            json.loads(text)
        except (TypeError, ValueError) as e:
            return value, (f"{label} 必须是合法 JSON：{_short(text)}"
                           f"（{str(e).splitlines()[0] if str(e) else '解析失败'}）")
        return value, ""               # 原样提交，不换成解析后的对象
    return value, (f"{label} 必须是合法 JSON（对象 / 数组 / JSON 字符串）："
                   f"当前 {type(value).__name__}")


def _check_type(field: dict, value) -> tuple[object, str]:
    """按 `type` 做类型/范围检查；返回 (可能被规范化的值, 错误文案)。"""
    name = str(field.get("name") or "")
    label = _label(field)
    ftype = str(field.get("type") or "text")
    if ftype == "bool":
        if not isinstance(value, bool):
            return value, f"{label} 只能是 true / false（当前 {value!r}）"
        return value, ""
    if ftype == "port":
        return _check_port(field, value)
    if ftype == "json":
        return _check_json(field, value)
    if ftype == "int":
        num = _as_int(value)
        if num is None:
            return value, f"{label} 必须是整数：当前 {value!r}"
        return num, ""
    if ftype == "enum":
        values = [str(v) for v in (field.get("values") or [])]
        # 枚举值以内核刚刚给出的那一份为准（PCC 不抄表）
        if values and str(value) not in values:
            return value, (f"{label} 只能是 {' / '.join(values)}"
                           f"（当前 {value!r}）")
        return value, ""
    if ftype in ("domain",):
        if not isinstance(value, str):
            return value, f"{label} 必须是字符串：当前 {value!r}"
        text = value.strip()
        if len(text) > 253 or not _DOMAIN_RE.match(text):
            return value, (f"{label} 不合法：{text!r}"
                           "（只允许字母/数字/点/短横线，首尾不能是点或短横线）")
        return text, ""
    if ftype == "path":
        if not isinstance(value, str):
            return value, f"{label} 必须是字符串：当前 {value!r}"
        text = value.strip()
        if not text.startswith("/"):
            return value, f"{label} 必须以 / 开头：{text!r}"
        return text, ""
    if ftype == "secret":
        if not isinstance(value, str):
            return value, f"{label} 必须是字符串（留空 = 由内核自动生成）"
        return value, ""
    # text / duration / 未知 type：允许字符串与数字，其余拒绝（列表/对象一定是填错了）
    if isinstance(value, bool) or isinstance(value, (list, tuple, dict)):
        return value, f"{label} 必须是字符串：当前 {type(value).__name__}"
    if isinstance(value, (int, float)):
        return str(value), ""
    if not isinstance(value, str):
        return value, f"{label} 必须是字符串：当前 {type(value).__name__}"
    return value, ""


def validate(doc: dict, params: dict) -> tuple[dict, list[dict]]:
    """PCC 的提前拦截。返回 (要提交的 params, 错误列表)。

    * 未知键 → 直接拒（**不许静默丢参数**：静默丢掉会让用户以为设置生效了）；
    * `derived:true` 的字段由预置/安全档派生 → 不进提交（契约规定提交时忽略）；
    * 空值（None / "" / []）= "交给内核"，不提交、也不算"填了"；
    * 必填判定走 `required` / `required_if` + `show_if`：隐藏的字段不要求填。
    """
    if not isinstance(params, dict):
        raise util.bad_request("params 必须是 JSON 对象（{字段: 值}）")
    idx = field_index(doc)
    eff = effective_values(doc, params)
    proto = str(doc.get("proto") or "")
    errors: list[dict] = []
    clean: dict = {}
    for raw_name, value in params.items():
        name = str(raw_name)
        field = idx.get(name)
        if name == COMMAND_FIELD:
            # 协议走 --proto：params 里的同名键只可能是客户端重复填的，丢掉
            continue
        if field is None:
            errors.append({
                "field": name,
                "message": (f"未知参数：{name}（{proto or '该协议'} 的字段表里没有这一项；"
                            f"可用字段：{'、'.join(idx) or '（空）'}）"),
            })
            continue
        if field.get("derived"):
            # 派生字段可读不可写：契约要求提交时忽略，不当成未知键
            continue
        if not is_visible(field, eff):
            # 当前条件下内核根本不看这一项（例如 transport=raw 时的 path）：
            # 提交它只会让内核去校验一个无关参数，按 show_if 丢掉
            continue
        if _empty(value):
            continue                       # 留空 = 用内核默认值
        coerced, err = _check_type(field, value)
        if err:
            errors.append({"field": name, "message": err})
            continue
        clean[name] = coerced
    for name, field in idx.items():
        if name == COMMAND_FIELD:
            continue                       # 协议已由 --proto 给，不再要求填
        if field.get("derived") or not is_visible(field, eff):
            continue
        if not is_required(field, eff):
            continue
        if name in clean and not _empty(clean[name]):
            continue
        if _empty(params.get(name)):
            help_text = str(field.get("help") or "").strip()
            errors.append({
                "field": name,
                "message": (f"缺少必填项：{_label(field)}"
                            + (f" —— {help_text}" if help_text else "")),
            })
    return clean, errors


def mask_params(doc: dict | None, params: dict | None) -> dict:
    """审计/日志用的参数副本：密钥类字段**只记名字，不记值**。"""
    idx = field_index(doc or {})
    out: dict = {}
    for name, value in (params or {}).items():
        field = idx.get(name) or {}
        if field.get("secret") or str(field.get("type") or "") == "secret":
            out[str(name)] = "***" if not _empty(value) else ""
        else:
            out[str(name)] = value
    return util.redact(out)


# ------------------------------------------------------------------ create
def create_supported(project: str) -> dict:
    """这台机器的 kctl 认不认 `create --params`（不认就别把参数丢给它）。

    老版本可能只声明 `server.node.create`（没有 `--params`）：那种情况下把
    JSON 交给它，参数会被**静默忽略**。PCC 一律拒绝并说清要升级什么。
    """
    project = _require_project(project)
    spec = _spec(project, "server.node.create.params")
    if isinstance(spec, dict):
        ok = bool(spec.get("supported"))
        return {"supported": ok,
                "reason": "" if ok else (str(spec.get("reason") or "").strip()
                                         or _NO_PARAMS_CMD)}
    legacy = _spec(project, "server.node.create")
    if isinstance(legacy, dict) and legacy.get("supported"):
        return {"supported": False, "reason": _NO_PARAMS_CMD}
    return {"supported": True, "reason": ""}


def create(project: str, proto: str, params: dict, *,
           schema: dict | None = None) -> dict:
    """按内核字段表建一个节点（内核仍是唯一权威）。

    `schema` 可传入刚取到的字段表（API 层先 `get()` 一次，用于同源校验 + 审计脱敏）；
    不传就现取（有 60s 缓存）。

    失败语义：
      * `Unsupported` —— 内核没声明 schema / create --params（如实拒绝）；
      * `ParamsError` —— PCC 提前拦截（必填/类型/未知键），**没有调用内核**；
      * `kernelcli.CliError` —— 内核拒绝，原样抛给调用方映射状态码。
    """
    project = _require_project(project)
    proto = _require_proto(proto)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise util.bad_request("params 必须是 JSON 对象（{字段: 值}）")

    doc = schema if isinstance(schema, dict) and schema.get("fields") is not None \
        else get(project, proto)
    if not doc.get("supported"):
        raise Unsupported(project, proto, str(doc.get("reason") or ""),
                          code=str(doc.get("code") or "UNSUPPORTED"))

    clean, errors = validate(doc, params)
    if errors:
        raise ParamsError(errors)

    gate = create_supported(project)
    if not gate["supported"]:
        raise Unsupported(project, proto, str(gate.get("reason") or ""))

    payload = json.dumps(clean, ensure_ascii=False)
    # 跨进程互斥：与 `node_run.start` 的整组一键建节点共用 `nodes.create` 锁，
    # 防止 CLI 与 Web 同时改同一台机器上的节点配置。
    from .services import locks
    lock_handle = locks.acquire("nodes.create",
                                what=f"node create ({project}/{proto})")
    try:
        doc_out = kernelcli.call(project, "server", "node", "create",
                                 "--proto", proto, "--params", payload, timeout=180)
    finally:
        lock_handle.release()
    data = doc_out.get("data") if isinstance(doc_out.get("data"), dict) else {}

    idx = field_index(doc)
    derived = [str(k) for k in params
               if str(k) in idx and idx[str(k)].get("derived")]
    eff = data.get("effective") if isinstance(data.get("effective"), dict) else {}
    return {
        "ok": True,
        "supported": True,
        "project": project,
        "proto": proto,
        "kernel": str(data.get("kernel") or project),
        # 只回"人要知道的"：不回配置路径、不回分享链接（后者含凭据）
        "node": data.get("node") or data.get("name"),
        "protocol": str(data.get("protocol") or proto),
        "port": data.get("port"),
        # 派生值（transport/security/flow）各内核放的位置不同（xray 在 effective 里），
        # 这里取"回执里真实生效的那一份"，没有就是 None（UI 显示 —）
        "transport": data.get("transport") or eff.get("transport"),
        "security": data.get("security") or eff.get("security"),
        "flow": data.get("flow") or eff.get("flow"),
        "service": data.get("service"),
        "used_defaults": [str(x) for x in (data.get("used_defaults") or [])][:64],
        "effective": util.redact(eff),
        "submitted": sorted(str(k) for k in clean),
        "ignored_derived": derived[:32],
        "message": str(doc_out.get("message") or "created"),
        "duration_ms": doc_out.get("_duration_ms"),
    }
