"""PCC 日志子系统：**操作日志**（我点了什么、它报了什么）+ **内核日志**运维。

为什么要单独做（用户原话）：

    "在我们 PCC 面板做一个操作日志：我点了什么、它报了什么。有时候我跟你讲
     不明白，你可以通过这个日志知道我做了什么。"
    "日志在面板上最好有个控制，以防存储爆满，比如 7 天一循环，我可以设置。"

现成的 ``activity.py`` 只是**首页时间线**：它把 ``tasks`` + ``audit`` 两张表实时
合并成一条流，不落独立记录、不记"哪个内核/耗时/错误原文"、也没有保留策略。
本模块补的是这三件事：

  1. **落库**：``oplog`` 表，行里有 人 / 时间 / 内核 / 动作 / 参数摘要（脱敏）/
     结果 / 错误原文前 N 行 / 耗时。采集器扫 ``tasks`` 与 ``audit`` 增量同步，
     用 ``ref`` 幂等键防重复（可以反复扫，不会写重）。**不改 tasks/audit 的语义**，
     也不删它们 —— audit 是安全追溯账本。
  2. **可查/可导出**：按内核 / 动作 / 结果 / 时间筛选，按用户名搜索，CSV/JSON 导出。
  3. **保留策略**：保留天数（1/3/7/14/30/永久）+ 最大行数 + 错误日志单独保留更久，
     到期限在写入时顺带清理（另有一个懒启动的后台线程兜底）。

另外还有一节"内核日志"：四个内核的日志来源盘点（journald / 自己的文件）、
最近 N 行读取、下载、以及**危险动作**（清空）的实现与护栏。读取/解析全在
``readers.py``（只读），这里只做编排 + 那个无法回避的写动作。

脱敏：所有进日志的文本都过 ``sanitize_text()``（密码/token/私钥/URL 里 userinfo），
结构体再过一遍 ``util.redact()``（按键名）。宁可多抹，不可漏记。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sys
import threading
import time

from . import readers, util
from .db import to_dict

#: 参数摘要上限（字符）。够看懂"点了什么"，又塞不满数据库。
PARAM_CHARS = 400
#: 错误原文只留前 N 行 / 最多多少字
ERROR_HEAD_LINES = 10
ERROR_HEAD_CHARS = 1500
#: 下载单次上限：1 MiB（页面上的"下载"是排障用，不是备份）
DOWNLOAD_MAX_BYTES = 1024 * 1024

KERNELS = ("mihomo", "sing-box", "xray", "hysteria2")

#: 视为"错误行"的结果（保留策略里单独保留更久）
ERROR_RESULTS = ("failed", "timeout", "rollback")

#: 任务状态 → 操作日志结果
_TASK_RESULT = {
    "succeeded": "ok", "failed": "failed", "timeout": "timeout",
    "cancelled": "cancelled", "running": "running", "dispatched": "running",
    "queued": "queued",
}

RESULT_LABEL = {
    "ok": "成功", "failed": "失败", "timeout": "超时", "cancelled": "取消",
    "rollback": "回滚", "running": "进行中", "queued": "排队", "denied": "拒绝",
}

# ---------------------------------------------------------------- 保留策略默认值
SETTINGS_PREFIX = "oplog."
DEFAULTS = {
    "retention_days": 7,        # 0 = 永久
    "max_rows": 50000,          # 0 = 不限
    "error_retention_days": 30,  # 错误行单独保留更久；0 = 永久
    "auto_prune": True,
}
#: 设置页给的选择项（天数）。0 表示"永久"。
RETENTION_CHOICES = (1, 3, 7, 14, 30, 0)
ERROR_RETENTION_CHOICES = (3, 7, 14, 30, 90, 0)
#: 自动清理的最小间隔（后台线程 + 写入时顺带清理都会看它）
PRUNE_INTERVAL = 3600

MARKER_PREFIX = "kernellog.cleared."

# ================================================================ 脱敏
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL)
_URL_USERINFO_RE = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@")
#: key=value / key: value 形态的敏感键。uuid/psk/vless id 也是凭据，一起抹。
_SECRET_KV_RE = re.compile(
    r"(?i)\b(passw(?:or)?d|passphrase|secret|token|api[_-]?key|apikey|"
    r"private[_-]?key|priv[_-]?key|preshared[_-]?key|psk|uuid|auth(?:orization)?|"
    r"cookie|session[_-]?id|bearer)\b\s*[:=]\s*"
    r"(\"[^\"]{0,200}\"|'[^']{0,200}'|[^\s,;&}\]]{1,200})")
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}")
#: 形如 `-a user:pass@host` 的代理参数
_PROXY_ARG_RE = re.compile(r"(?i)\b(https?|socks5h?|socks4a?)://[^\s\"']*:[^\s\"']*@")
#: 环境变量形态的凭据：``PCC_ADMIN_PASS=xxx`` / ``MYSQL_ROOT_PASSWORD=xxx`` /
#: ``*_SECRET=`` / ``*_TOKEN=`` / ``*_PSK=``。安装日志的转录里很容易出现这种行
#: （脚本回显、``env`` 输出、容器启动日志），普通 KV 正则只认 password/token 这些
#: 完整单词，抓不到 ``_PASS`` 这种后缀写法。``_KEY`` 故意不在此列：它常是**路径**
#: （``PCC_TLS_KEY=/etc/…``），抹掉它只会让排障更难。
_ENV_SECRET_RE = re.compile(
    r"(?i)\b([A-Z][A-Z0-9_]*(?:_PASS|_PASSWD|_PASSWORD|_SECRET|_TOKEN|_PSK))\s*[:=]\s*"
    r"(\"[^\"]{0,200}\"|'[^']{0,200}'|\S{1,200})")
#: 裸词形态：``token abc123`` / ``password hunter2``（日志里很常见，KV 正则抓不到）。
#: 只抹长度 >=6 的值，避免把 "token bucket" 这种正常词抹掉。
_BARE_SECRET_RE = re.compile(
    r"(?i)\b(passw(?:or)?d|passphrase|token|secret|api[_-]?key|psk)\s+([^\s,;\"']{7,})")
#: 命令行形态：``--password xxx`` / ``-token xxx`` / ``--admin-pass xxx``。
#: 允许 flag 带前缀，否则 ``--admin-pass``（install.sh 自己的参数）会漏掉。
_CLI_SECRET_RE = re.compile(
    r"(?i)(--?[a-z0-9-]*(?:pass(?:w(?:or)?d)?|passphrase|secret|token|api[_-]?key|key|auth|psk))"
    r"(\s+|=)(\"[^\"]{0,200}\"|'[^']{0,200}'|\S{1,200})")


def sanitize_text(text, max_chars: int = 0) -> str:
    """把一段**自由文本**里的凭据抹掉。

    与 ``util.redact()`` 互补：那个按 dict 的键名脱敏，这个处理"凭证被塞进
    字符串里"的场景（内核报错原文、命令行、URL）。两类都要做，否则
    ``--password=xxx`` 这种会原样进日志。
    """
    s = "" if text is None else str(text)
    s = _ANSI_RE.sub("", s)
    s = _PEM_RE.sub("***PRIVATE-KEY***", s)
    s = _URL_USERINFO_RE.sub(r"\1***:***@", s)
    s = _PROXY_ARG_RE.sub(lambda m: f"{m.group(1)}://***:***@", s)
    s = _ENV_SECRET_RE.sub(r"\1=***", s)
    s = _SECRET_KV_RE.sub(r"\1=***", s)
    s = _CLI_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", s)
    s = _BARE_SECRET_RE.sub(lambda m: f"{m.group(1)} ***", s)
    s = _BEARER_RE.sub(lambda m: f"{m.group(1)} ***", s)
    if max_chars and len(s) > max_chars:
        s = s[:max_chars] + "…"
    return s


def _deep_sanitize(obj, depth: int = 0):
    """结构体：先按键名脱敏（util.redact），再把字符串值里的凭据抹掉。"""
    if depth > 8:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, str) and util._SECRET_KEY_RE.search(str(k)):
                # 私钥整段抹掉（留首尾 4 字符只会得到一堆 "----"，没有排障价值）
                out[k] = ("***PRIVATE-KEY***" if "PRIVATE KEY" in v
                          else util.mask_secret(v))
            else:
                out[k] = _deep_sanitize(v, depth + 1)
        return out
    red = util.redact(obj, depth)
    if isinstance(red, dict):
        return {k: _deep_sanitize(v, depth + 1) for k, v in red.items()}
    if isinstance(red, list):
        return [_deep_sanitize(v, depth + 1) for v in red[:200]]
    if isinstance(red, str):
        return sanitize_text(red)
    return red


def param_summary(params, max_chars: int = PARAM_CHARS) -> str:
    """参数摘要：脱敏 + 压成一行 + 截断。"""
    if params in (None, "", b""):
        return ""
    obj = params
    if isinstance(obj, str):
        text = obj.strip()
        if text[:1] in "{[":
            try:
                obj = json.loads(text)
            except ValueError:
                return sanitize_text(text, max_chars)
        else:
            return sanitize_text(text, max_chars)
    clean = _deep_sanitize(obj)
    try:
        text = util.dumps(clean)
    except (TypeError, ValueError):
        text = str(clean)
    return sanitize_text(text, max_chars)


def error_head(text, lines: int = ERROR_HEAD_LINES,
               max_chars: int = ERROR_HEAD_CHARS) -> str:
    """错误原文**前 N 行**（不是整段堆栈）：用户要的是"它报了什么"，不是日志全文。"""
    s = "" if text is None else str(text).strip()
    if not s:
        return ""
    s = sanitize_text(s)
    head = "\n".join(s.splitlines()[:max(1, lines)])
    if len(head) > max_chars:
        head = head[:max_chars] + "…"
    return head


# ================================================================ 采集
def _kernel_of(*texts: str) -> str:
    for text in texts:
        low = str(text or "").lower()
        for kernel in KERNELS:
            if kernel in low:
                return kernel
    return ""


def _finish_result(state: str, result_raw) -> str:
    state = (state or "").lower()
    mapped = _TASK_RESULT.get(state, state or "unknown")
    blob = result_raw if isinstance(result_raw, str) else util.dumps(result_raw or "")
    if "rolled_back" in (blob or "") or "rollback" in (blob or "").lower():
        return "rollback"
    return mapped


def _duration_ms(row: dict):
    end = row.get("ended_at")
    start = row.get("started_at") or row.get("dispatched_at") or row.get("created_at")
    try:
        if end and start and float(end) >= float(start):
            return int((float(end) - float(start)) * 1000)
    except (TypeError, ValueError):
        return None
    return None


def _insert(db, row: dict) -> bool:
    """幂等插入（ref 唯一索引）。返回是否真的插进去了。"""
    cols = ", ".join(row.keys())
    ph = ", ".join("?" for _ in row)
    n = db.execute(f"INSERT OR IGNORE INTO oplog ({cols}) VALUES ({ph})",
                   list(row.values()))
    return bool(n)


def sync(db, task_limit: int = 500, audit_limit: int = 500) -> dict:
    """把 tasks / audit 的新增记录增量搬进 oplog（幂等，可反复调用）。"""
    out = {"tasks_start": 0, "tasks_finish": 0, "audit": 0}
    terminal = ("succeeded", "failed", "cancelled", "timeout")

    # ---- 1) 任务开始 -------------------------------------------------------
    try:
        rows = db.q(
            "SELECT t.* FROM tasks t WHERE NOT EXISTS "
            "(SELECT 1 FROM oplog o WHERE o.ref = 'task:' || t.id || ':create') "
            "ORDER BY t.created_at ASC LIMIT ?", (int(task_limit),))
    except Exception:                       # noqa: BLE001  （还没建表/旧库）
        rows = []
    for row in rows:
        d = to_dict(row)
        tid = d.get("id") or ""
        if not tid:
            continue
        state = (d.get("state") or "").lower()
        ok = _insert(db, {
            "ts": d.get("created_at") or util.now(),
            "kind": "task", "ref": f"task:{tid}:create", "task_id": tid,
            "actor": d.get("created_by") or "",
            "host_id": d.get("host_id") or "",
            "project_id": d.get("project_id") or _kernel_of(d.get("action")),
            "role": d.get("role") or "",
            "action": d.get("action") or "",
            "phase": "start",
            "params": param_summary(d.get("params")),
            "result": "running" if state not in terminal else _TASK_RESULT.get(state, state),
            "error_head": "", "duration_ms": None, "ip": "",
            "detail": d.get("title") or "",
        })
        out["tasks_start"] += 1 if ok else 0

    # ---- 2) 任务结束（结果/错误原文/耗时）--------------------------------
    try:
        rows = db.q(
            "SELECT t.* FROM tasks t WHERE t.state IN ('succeeded','failed',"
            "'cancelled','timeout') AND NOT EXISTS "
            "(SELECT 1 FROM oplog o WHERE o.ref = 'task:' || t.id || ':finish') "
            "ORDER BY COALESCE(t.ended_at, t.created_at) ASC LIMIT ?",
            (int(task_limit),))
    except Exception:                       # noqa: BLE001
        rows = []
    for row in rows:
        d = to_dict(row)
        tid = d.get("id") or ""
        if not tid:
            continue
        ok = _insert(db, {
            "ts": d.get("ended_at") or d.get("created_at") or util.now(),
            "kind": "task", "ref": f"task:{tid}:finish", "task_id": tid,
            "actor": d.get("created_by") or "",
            "host_id": d.get("host_id") or "",
            "project_id": d.get("project_id") or _kernel_of(d.get("action")),
            "role": d.get("role") or "",
            "action": d.get("action") or "",
            "phase": "finish",
            "params": "",
            "result": _finish_result(d.get("state"), d.get("result")),
            "error_head": error_head(d.get("error")),
            "duration_ms": _duration_ms(d),
            "ip": "",
            "detail": (d.get("title") or "")[:200],
        })
        out["tasks_finish"] += 1 if ok else 0

    # ---- 3) 审计记录（含登录、配置读取、清空日志等非任务动作）------------
    # task.create / task.finish 这两类由上面的任务行覆盖，这里跳过免得一条动作两行。
    # 用 id 水位线增量读：audit 表在 RN 上可能有十万行，靠 NOT EXISTS 全表扫会让
    # "每次打开页面都慢一下"，水位线让每次只看新追加的那几行。
    try:
        watermark = int(db.get_setting(SETTINGS_PREFIX + "last_audit_id", 0) or 0)
    except Exception:                       # noqa: BLE001  （最小桩/旧库）
        watermark = 0
    try:
        rows = db.q(
            "SELECT a.* FROM audit a WHERE a.id > ? "
            "AND a.action NOT LIKE 'task.create:%' "
            "AND a.action NOT LIKE 'task.finish:%' "
            "ORDER BY a.id ASC LIMIT ?", (watermark, int(audit_limit)))
    except Exception:                       # noqa: BLE001
        rows = []
    scanned = watermark
    for row in rows:
        d = to_dict(row)
        scanned = max(scanned, int(d.get("id") or 0))
        action = d.get("action") or ""
        detail = d.get("detail")
        masked = param_summary(detail)
        # 已经写过就跳过（并发/重放都安全），但水位线照推
        if db.scalar("SELECT COUNT(*) FROM oplog WHERE ref=?", 
                     (f"audit:{d.get('id')}",), 0):
            continue
        result = (d.get("result") or "ok").lower()
        if result in ("failed", "error"):
            result = "failed"
        elif result == "denied":
            result = "cancelled"
        ok = _insert(db, {
            "ts": d.get("ts") or util.now(),
            "kind": "audit", "ref": f"audit:{d.get('id')}", "task_id": None,
            "actor": d.get("actor") or "",
            "host_id": "", "project_id": _kernel_of(action, d.get("target")),
            "role": "",
            "action": action, "phase": "point",
            "params": masked,
            "result": result, "error_head": "", "duration_ms": None,
            "ip": d.get("ip") or "",
            "detail": sanitize_text(d.get("target") or "")[:200],
        })
        out["audit"] += 1 if ok else 0
    if scanned > watermark:
        try:
            db.set_setting(SETTINGS_PREFIX + "last_audit_id", scanned)
        except Exception:                   # noqa: BLE001
            pass
    return out


# ================================================================ 查询 / 导出
#: 页面上的「来源」筛选 → 实际的 ``oplog.kind`` 取值。
#:
#: 为什么不加一列 ``source``：``oplog`` 表的 DDL 在 ``db.py``（既有表结构，
#: 本轮不改它）。``kind`` 本来就是"这条记录从哪来"（task / audit），把安装、
#: 更新两类安装器记录也放进 ``kind`` 语义一致；对外接口仍然叫 ``source``，
#: 映射集中在这里，前端/文档只认 ``?source=op|install|update``。
SOURCE_KINDS = {
    "op": ("task", "audit"),      # 面板上的操作（任务 + 审计）
    "install": ("install",),      # install.sh --mode server|client
    "update": ("update",),        # install.sh --mode update
}
SOURCE_LABEL = {"op": "操作", "install": "安装", "update": "更新"}


def _filters(kernel: str = "", action: str = "", result: str = "", actor: str = "",
             q: str = "", since=None, until=None,
             source: str = "") -> tuple[str, list]:
    where, args = [], []
    source = (source or "").strip().lower()
    if source:
        kinds = SOURCE_KINDS.get(source)
        if kinds:
            where.append("kind IN (" + ",".join("?" for _ in kinds) + ")")
            args.extend(kinds)
        else:
            # 未知来源：**不返回全部**（否则用户以为筛住了，其实看到的是全部）
            where.append("kind = ?")
            args.append(source)
    if kernel:
        where.append("project_id = ?")
        args.append(kernel)
    if action:
        where.append("action LIKE ?")
        args.append(f"{action}%")
    if result:
        if result == "error":
            where.append("result IN (" + ",".join("?" for _ in ERROR_RESULTS) + ")")
            args.extend(ERROR_RESULTS)
        elif result == "ok":
            where.append("result = ?")
            args.append("ok")
        else:
            where.append("result = ?")
            args.append(result)
    if actor:
        where.append("actor LIKE ?")
        args.append(f"%{actor}%")
    if q:
        where.append("(action LIKE ? OR params LIKE ? OR error_head LIKE ? "
                     "OR actor LIKE ? OR detail LIKE ?)")
        like = f"%{q}%"
        args.extend([like] * 5)
    if since:
        where.append("ts >= ?")
        args.append(float(since))
    if until:
        where.append("ts <= ?")
        args.append(float(until))
    sql = (" WHERE " + " AND ".join(where)) if where else ""
    return sql, args


def _public(row) -> dict:
    d = to_dict(row)
    for key in ("params", "detail"):
        raw = d.get(key)
        if isinstance(raw, str) and raw.strip()[:1] in "{[":
            try:
                d[key] = json.loads(raw)
            except ValueError:
                pass
    d["result_label"] = RESULT_LABEL.get(d.get("result") or "", d.get("result") or "")
    return d


def query(db, *, kernel: str = "", action: str = "", result: str = "", actor: str = "",
          q: str = "", since=None, until=None, source: str = "", limit: int = 100,
          offset: int = 0) -> dict:
    """按内核/动作/结果/时间/用户名/来源筛选。返回 items + total + facets。"""
    try:
        limit = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        limit = 100
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    where, args = _filters(kernel, action, result, actor, q, since, until, source)
    try:
        total = int(db.scalar(f"SELECT COUNT(*) FROM oplog{where}", args, 0) or 0)
        rows = db.q(f"SELECT * FROM oplog{where} ORDER BY ts DESC, id DESC "
                    f"LIMIT ? OFFSET ?", args + [limit, offset])
    except Exception:                       # noqa: BLE001
        return {"items": [], "total": 0, "limit": limit, "offset": offset,
                "facets": {"kernels": [], "actions": [], "results": [], "actors": []}}
    return {"items": [_public(r) for r in rows], "total": total, "limit": limit,
            "offset": offset, "facets": facets(db)}


def facets(db) -> dict:
    """筛选下拉的真实取值（不写死，库里有什么就给什么）。"""
    def col(sql: str) -> list[str]:
        try:
            return [str(r[0]) for r in db.q(sql) if r and r[0] not in (None, "")]
        except Exception:                   # noqa: BLE001
            return []
    return {
        "kernels": col("SELECT DISTINCT project_id FROM oplog "
                       "WHERE project_id <> '' ORDER BY project_id"),
        "actions": col("SELECT action FROM oplog WHERE action <> '' "
                       "GROUP BY action ORDER BY COUNT(*) DESC LIMIT 50"),
        "results": col("SELECT DISTINCT result FROM oplog "
                       "WHERE result <> '' ORDER BY result"),
        "actors": col("SELECT actor FROM oplog WHERE actor <> '' "
                      "GROUP BY actor ORDER BY COUNT(*) DESC LIMIT 50"),
        # 来源（oplog.kind）：task/audit → op，install/update 原样
        "sources": col("SELECT DISTINCT kind FROM oplog "
                       "WHERE kind <> '' ORDER BY kind"),
        "source_labels": dict(SOURCE_LABEL),
    }


_CSV_COLUMNS = (
    ("ts", "时间戳"), ("time", "时间"), ("actor", "操作人"), ("project_id", "内核"),
    ("role", "角色"), ("action", "动作"), ("phase", "阶段"), ("result", "结果"),
    ("duration_ms", "耗时(ms)"), ("params", "参数摘要"), ("error_head", "错误原文"),
    ("detail", "说明"), ("task_id", "任务ID"), ("kind", "来源"), ("ip", "IP"),
)


def _csv_safe(value: str) -> str:
    """CSV 注入防护：=、+、-、@ 开头的单元格前面加个单引号。"""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def export_text(db, fmt: str = "csv", *, limit: int = 2000, **filters) -> dict:
    """导出近 N 条为 CSV / JSON 文本（内容同样已脱敏）。"""
    fmt = (fmt or "csv").strip().lower()
    if fmt not in ("csv", "json"):
        raise util.bad_request("format 只支持 csv 或 json")
    try:
        n = max(1, min(int(limit), 50000))
    except (TypeError, ValueError):
        n = 2000
    data = query(db, limit=n, offset=0, **filters)
    items = data["items"]
    if fmt == "json":
        payload = {
            "exported_at": util.now(),
            "count": len(items),
            "total_matched": data["total"],
            "columns": [label for _, label in _CSV_COLUMNS],
            "items": items,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        return {"format": "json", "text": text,
                "filename": f"pcc-oplog-{time.strftime('%Y%m%d-%H%M%S')}.json",
                "content_type": "application/json; charset=utf-8",
                "count": len(items), "bytes": len(text.encode("utf-8"))}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([label for _, label in _CSV_COLUMNS])
    for item in items:
        row = []
        for key, _label in _CSV_COLUMNS:
            if key == "time":
                row.append(time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(item.get("ts") or 0)))
            elif key == "params":
                params = item.get("params")
                row.append(_csv_safe(params if isinstance(params, str)
                                     else util.dumps(params or "")))
            else:
                val = item.get(key)
                row.append(_csv_safe(val if isinstance(val, (str, int, float)) or val is None
                                     else util.dumps(val)))
        writer.writerow(row)
    text = buf.getvalue()
    return {"format": "csv", "text": text,
            "filename": f"pcc-oplog-{time.strftime('%Y%m%d-%H%M%S')}.csv",
            "content_type": "text/csv; charset=utf-8",
            "count": len(items), "bytes": len(text.encode("utf-8"))}


# ================================================================ 保留策略
def settings(db) -> dict:
    """当前保留策略（缺省用 DEFAULTS，不猜历史值）。"""
    cfg = dict(DEFAULTS)
    try:
        raw = db.get_setting(SETTINGS_PREFIX + "config", None)
    except Exception:                       # noqa: BLE001
        raw = None
    if isinstance(raw, dict):
        for key in DEFAULTS:
            if key in raw:
                cfg[key] = raw[key]
    try:
        cfg["retention_days"] = int(cfg["retention_days"])
        cfg["max_rows"] = int(cfg["max_rows"])
        cfg["error_retention_days"] = int(cfg["error_retention_days"])
        cfg["auto_prune"] = bool(cfg["auto_prune"])
    except (TypeError, ValueError):
        cfg = dict(DEFAULTS)
    cfg["retention_choices"] = list(RETENTION_CHOICES)
    cfg["error_retention_choices"] = list(ERROR_RETENTION_CHOICES)
    cfg["labels"] = {0: "永久"}
    cfg["last_prune_at"] = db.get_setting(SETTINGS_PREFIX + "last_prune_at", None)
    cfg["last_prune"] = db.get_setting(SETTINGS_PREFIX + "last_prune", None)
    return cfg


def save_settings(db, patch: dict) -> dict:
    """校验并保存保留策略。非法值一律 400，且**不写入**（不留半套配置）。"""
    if not isinstance(patch, dict):
        raise util.bad_request("设置必须是对象")
    cur = settings(db)
    notes: list[str] = []
    if "retention_days" in patch:
        try:
            days = int(patch["retention_days"])
        except (TypeError, ValueError):
            raise util.bad_request("retention_days 必须是整数")
        if days not in RETENTION_CHOICES:
            raise util.bad_request(
                f"保留天数只能是 {list(RETENTION_CHOICES)} 之一（0=永久）")
        cur["retention_days"] = days
    if "error_retention_days" in patch:
        try:
            edays = int(patch["error_retention_days"])
        except (TypeError, ValueError):
            raise util.bad_request("error_retention_days 必须是整数")
        if edays not in ERROR_RETENTION_CHOICES:
            raise util.bad_request(
                f"错误保留天数只能是 {list(ERROR_RETENTION_CHOICES)} 之一（0=永久）")
        cur["error_retention_days"] = edays
    if "max_rows" in patch:
        try:
            rows = int(patch["max_rows"])
        except (TypeError, ValueError):
            raise util.bad_request("max_rows 必须是整数")
        if rows != 0 and not (1000 <= rows <= 1_000_000):
            raise util.bad_request("最大行数只能是 0（不限）或 1000~1000000")
        cur["max_rows"] = rows
    if "auto_prune" in patch:
        cur["auto_prune"] = bool(patch["auto_prune"])
    if (cur["retention_days"] and cur["error_retention_days"]
            and cur["error_retention_days"] < cur["retention_days"]):
        raise util.bad_request(
            "错误日志的保留天数不能短于普通日志：要么调大错误保留天数，"
            "要么把它设成 0（永久）")
    if cur["error_retention_days"] and not cur["retention_days"]:
        notes.append("普通日志设为永久，但错误日志仍按天数清理 —— 请确认这是你要的")
    saved = {key: cur[key] for key in DEFAULTS}
    db.set_setting(SETTINGS_PREFIX + "config", saved)
    return {**settings(db), "notes": notes, "saved": saved}


def stats(db) -> dict:
    """当前占用 / 估算（设置页显示用）。全部来自真实 COUNT/SUM，不编数。"""
    def scalar(sql: str, args=(), default=0):
        try:
            return db.scalar(sql, args, default)
        except Exception:                   # noqa: BLE001
            return default

    total = int(scalar("SELECT COUNT(*) FROM oplog") or 0)
    err_ph = ",".join("?" for _ in ERROR_RESULTS)
    errors = int(scalar(f"SELECT COUNT(*) FROM oplog WHERE result IN ({err_ph})",
                        ERROR_RESULTS) or 0)
    bytes_est = int(scalar(
        "SELECT COALESCE(SUM(LENGTH(COALESCE(params,'')) + "
        "LENGTH(COALESCE(error_head,'')) + LENGTH(COALESCE(action,'')) + "
        "LENGTH(COALESCE(detail,'')) + 96), 0) FROM oplog") or 0)
    oldest = scalar("SELECT MIN(ts) FROM oplog", (), None)
    newest = scalar("SELECT MAX(ts) FROM oplog", (), None)
    cfg = settings(db)
    per_kernel = []
    try:
        per_kernel = [{"kernel": r[0] or "-", "count": int(r[1] or 0)}
                      for r in db.q("SELECT project_id, COUNT(*) FROM oplog "
                                    "GROUP BY project_id ORDER BY COUNT(*) DESC")]
    except Exception:                       # noqa: BLE001
        pass
    per_result = []
    try:
        per_result = [{"result": r[0] or "-", "count": int(r[1] or 0)}
                      for r in db.q("SELECT result, COUNT(*) FROM oplog "
                                    "GROUP BY result ORDER BY COUNT(*) DESC")]
    except Exception:                       # noqa: BLE001
        pass
    avg = int(bytes_est / total) if total else 0
    cap = int(cfg.get("max_rows") or 0)
    try:
        db_size = os.path.getsize(db.path) if os.path.exists(db.path) else 0
    except OSError:
        db_size = 0
    return {
        "rows": total, "errors": errors,
        "bytes": bytes_est, "avg_row_bytes": avg,
        "db_size": db_size,
        "oldest": oldest, "newest": newest,
        "per_kernel": per_kernel, "per_result": per_result,
        "max_rows": cap,
        "estimate_at_cap": avg * cap if cap else None,
        "settings": cfg,
        "note": ("估算=按当前行均值 × 最大行数；真实占用以数据库文件为准"
                 if cap else "最大行数不限：占用只受保留天数约束"),
    }


def prune(db, *, dry_run: bool = False, now: float | None = None,
          cfg: dict | None = None, force: bool = False) -> dict:
    """按保留策略清理：到期、错误行单独到期、超行数。

    ``dry_run=True`` 只统计不删（设置页的"预览"按钮）。``auto_prune=false``
    时除非 ``force=True`` 否则不动 —— 用户关掉自动清理就必须真的不自动删。
    """
    cfg = cfg or settings(db)
    now = float(now if now is not None else util.now())
    out = {"dry_run": bool(dry_run), "by_age": 0, "by_error_age": 0, "by_cap": 0,
           "freed_bytes_est": 0, "remaining": None, "settings": cfg}
    if not cfg.get("auto_prune", True) and not force:
        out["skipped"] = "auto_prune=false（自动清理已关闭）"
        out["remaining"] = int(db.scalar("SELECT COUNT(*) FROM oplog", (), 0) or 0)
        return out

    err_ph = ",".join("?" for _ in ERROR_RESULTS)
    err_args = list(ERROR_RESULTS)
    jobs: list[tuple[str, str, list]] = []
    days = int(cfg.get("retention_days") or 0)
    if days > 0:
        cutoff = now - days * 86400
        jobs.append((
            "by_age",
            f"ts < ? AND result NOT IN ({err_ph})", [cutoff, *err_args]))
    edays = int(cfg.get("error_retention_days") or 0)
    if edays > 0:
        ecutoff = now - edays * 86400
        jobs.append(("by_error_age",
                     f"ts < ? AND result IN ({err_ph})", [ecutoff, *err_args]))

    for key, cond, args in jobs:
        try:
            count = int(db.scalar(f"SELECT COUNT(*) FROM oplog WHERE {cond}", args, 0) or 0)
            freed = int(db.scalar(
                "SELECT COALESCE(SUM(LENGTH(COALESCE(params,'')) + "
                "LENGTH(COALESCE(error_head,'')) + LENGTH(COALESCE(action,'')) + 96), 0) "
                f"FROM oplog WHERE {cond}", args, 0) or 0)
        except Exception:                   # noqa: BLE001
            continue
        out[key] = count
        out["freed_bytes_est"] += freed
        if count and not dry_run:
            db.execute(f"DELETE FROM oplog WHERE {cond}", args)

    cap = int(cfg.get("max_rows") or 0)
    if cap:
        total = int(db.scalar("SELECT COUNT(*) FROM oplog", (), 0) or 0)
        excess = total - cap
        if excess > 0:
            out["by_cap"] = excess
            ids = [r[0] for r in db.q(
                "SELECT id FROM oplog ORDER BY ts ASC, id ASC LIMIT ?", (excess,))]
            if ids and not dry_run:
                chunk = ",".join("?" for _ in ids)
                db.execute(f"DELETE FROM oplog WHERE id IN ({chunk})", ids)

    out["remaining"] = int(db.scalar("SELECT COUNT(*) FROM oplog", (), 0) or 0)
    if not dry_run:
        db.set_setting(SETTINGS_PREFIX + "last_prune_at", now)
        db.set_setting(SETTINGS_PREFIX + "last_prune", {
            "ts": now, "by_age": out["by_age"],
            "by_error_age": out["by_error_age"], "by_cap": out["by_cap"],
            "remaining": out["remaining"],
        })
    return out


def maybe_prune(db, now: float | None = None,
                interval: int = PRUNE_INTERVAL) -> dict | None:
    """写入时顺带清理：距上次清理超过 interval 才真干（避免每条日志都扫全表）。"""
    now = float(now if now is not None else util.now())
    try:
        cfg = settings(db)
        if not cfg.get("auto_prune", True):
            return None
        last = db.get_setting(SETTINGS_PREFIX + "last_prune_at", None)
        if last and now - float(last) < interval:
            return None
        return prune(db, now=now, cfg=cfg)
    except Exception:                       # noqa: BLE001  清理失败不能拖垮请求
        return None


def sync_and_prune(db) -> dict:
    """一次"采集 + 按需清理"（API 读日志时调用，保证页面数据是新的）。"""
    result = sync(db)
    result["prune"] = maybe_prune(db)
    return result


# ================================================================ 后台线程
_WORKER = {"started": False, "thread": None}
_WORKER_LOCK = threading.Lock()


def start_worker(db, interval: float = 120.0) -> bool:
    """懒启动一个守护线程：定期采集 + 按保留策略清理。

    ``PCC_OPLOG_WORKER=0`` 可关掉（测试/单次命令模式）。返回是否真的启动了。
    """
    if (os.environ.get("PCC_OPLOG_WORKER") or "1").strip().lower() in (
            "0", "off", "false", "no"):
        return False
    with _WORKER_LOCK:
        if _WORKER["started"]:
            return False

        def loop():
            while True:
                try:
                    sync(db)
                    maybe_prune(db)
                except Exception:           # noqa: BLE001
                    pass
                time.sleep(max(15.0, float(interval)))

        thread = threading.Thread(target=loop, name="pcc-oplog", daemon=True)
        thread.start()
        _WORKER["started"] = True
        _WORKER["thread"] = thread
        return True


# ================================================================ 内核日志
def _marker_key(unit: str) -> str:
    return MARKER_PREFIX + unit


def cleared_at(db, unit: str):
    """该单元"上次在面板上清空"的时间（view 级标记；返回 None 表示没清过）。"""
    try:
        return db.get_setting(_marker_key(unit), None)
    except Exception:                       # noqa: BLE001
        return None


def kernel_log_view(db) -> dict:
    """四内核日志来源盘点（来源/大小/轮转/能否清空）+ journald 总占用。"""
    inv = readers.kernel_log_inventory()
    for kernel, item in (inv.get("kernels") or {}).items():
        for source in item.get("sources") or []:
            if source.get("kind") == "journal" and source.get("unit"):
                source["cleared_at"] = cleared_at(db, source["unit"])
    inv["journal"]["per_unit_vacuum_supported"] = False
    inv["journal"]["why"] = (
        "journald 没有\"只清某个单元\"的原生能力：日志是按时间分文件存的二进制，"
        "单元只是索引字段。--rotate/--vacuum-* 一律对整个 journal 生效，"
        "会连带删掉 sshd/fail2ban 等其它服务的历史。")
    inv["journal"]["safe_option"] = (
        "面板的\"清空\"只对这一条单元做视图级清空（记录 cleared_at，此后只显示更早之前的行），"
        "不删磁盘数据；真要回收空间请给 journald 配 SystemMaxUse/SystemMaxFileSize，"
        "或者你明确知道影响后手动跑全局 vacuum（面板会给出命令，不替你执行）。")
    return inv


def _pick_sources(kernel: str) -> list[dict]:
    return readers.kernel_log_sources(kernel)


def kernel_log_tail(db, kernel: str, source_id: str = "", lines: int = 200) -> dict:
    """读某内核某来源的最近 N 行（journal 走 journalctl，文件走 tail）。"""
    kernel = (kernel or "").strip().lower()
    if kernel not in KERNELS:
        raise util.not_found(f"未知内核：{kernel}")
    sources = _pick_sources(kernel)
    if not sources:
        return {"kernel": kernel, "sources": [], "source": None, "lines": [],
                "ok": False,
                "note": ("这个内核在本机没有找到任何日志来源：可能没安装，"
                         "或者它不写日志")}
    chosen = None
    if source_id:
        chosen = next((s for s in sources if s["id"] == source_id), None)
        if chosen is None:
            raise util.not_found(f"未知日志来源：{source_id}")
    else:
        chosen = sources[0]
    payload = {"kernel": kernel, "sources": sources, "source": chosen,
               "asked_lines": int(lines)}
    if chosen["kind"] == "journal":
        since = cleared_at(db, chosen.get("unit") or "")
        got = readers.journal_lines(chosen["unit"], lines=lines, since_ts=since)
        payload.update({"ok": got["ok"], "lines": got["lines"],
                        "command": got["command"], "error": got.get("error") or "",
                        "cleared_at": since})
        if since:
            payload["note"] = (f"你上次在面板上清空过这个单元（{time.strftime('%Y-%m-%d %H:%M', time.localtime(float(since)))}），"
                               "这里只显示那之后的行。磁盘上的旧日志仍在，"
                               "需要回收空间请配 SystemMaxUse 或手动 vacuum。")
    else:
        got = readers.tail_file(chosen["path"], lines=lines)
        payload.update({"ok": got["ok"], "lines": [
                            {"ts": "", "host": "", "ident": os.path.basename(chosen["path"]),
                             "pid": 0, "message": line} for line in got["lines"]],
                        "size": got["size"], "mtime": got["mtime"],
                        "truncated": got["truncated"], "error": got.get("error") or ""})
    return payload


def kernel_log_download(db, kernel: str, source_id: str = "", lines: int = 2000) -> dict:
    """下载一段日志文本（有硬上限，超了明确标注被截断）。"""
    payload = kernel_log_tail(db, kernel, source_id=source_id, lines=lines)
    source = payload.get("source") or {}
    if source.get("kind") == "journal":
        head = f"# {payload.get('command', '')}\n"
        if payload.get("cleared_at"):
            head += f"# 面板清空标记 since={payload['cleared_at']}\n"
        body = "\n".join(str(row.get("message") or "") for row in payload.get("lines") or [])
    else:
        head = f"# {source.get('path')}\n"
        body = "\n".join(str(row.get("message") or "") for row in payload.get("lines") or [])
    text = head + body + ("\n" if body else "")
    raw = text.encode("utf-8")
    truncated = False
    if len(raw) > DOWNLOAD_MAX_BYTES:
        raw = raw[:DOWNLOAD_MAX_BYTES]
        text = raw.decode("utf-8", "ignore") + "\n# ...已截断（单次下载上限 1 MiB）\n"
        truncated = True
    name_bits = [kernel, source.get("unit") or os.path.basename(source.get("path") or "log")]
    filename = (f"pcc-{'-'.join(b for b in name_bits if b)}-"
                f"{time.strftime('%Y%m%d-%H%M%S')}.log")
    return {"kernel": kernel, "source": source, "filename": filename, "text": text,
            "bytes": len(raw), "truncated": truncated,
            "content_type": "text/plain; charset=utf-8",
            "count": len(payload.get("lines") or [])}


def vacuum_preview() -> dict:
    """全局 vacuum 的**只读预览**：给出真实命令、影响面和当前占用。

    PCC 不替用户执行它：一条命令会删掉所有单元的历史，不是"清空某个内核日志"。
    """
    usage = readers.journal_disk_usage()
    conf = readers._journald_conf()
    return {
        "journal": usage,
        "commands": [
            "journalctl --disk-usage                       # 当前占用",
            "journalctl --vacuum-time=7d                  # 只保留最近 7 天（全局）",
            "journalctl --vacuum-size=500M                # 限制总量（全局）",
        ],
        "recommended": (
            "把上限写进配置更安全（只影响将来，不删历史）："
            "在 /etc/systemd/journald.conf 里设 SystemMaxUse=500M，"
            "然后 systemctl restart systemd-journald"),
        "impact": [
            "vacuum 是**全局**的：所有单元（sshd、fail2ban、systemd 自身）的历史一起没",
            "被删的日志无法恢复；要留证据请先下载",
            "面板只展示命令，不执行 —— 这一步需要你自己在 SSH 里做",
        ],
        "config": {"files": conf.get("__files", []),
                   "SystemMaxUse": conf.get("SystemMaxUse", ""),
                   "Storage": conf.get("Storage", "")},
        "per_unit_vacuum_supported": False,
    }


def clear_log_source(db, kernel: str, source_id: str, *, actor: str = "",
                     confirm: str = "", dry_run: bool = False,
                     backup: bool = True, ip: str = "") -> dict:
    """**危险动作**：清空某内核的一条日志来源。

    两类来源两种做法（都不碰别的单元）：

      * ``file``（单元 append: 或内核配置里的 output）→ 先备份成 ``*.pcc-bak-<ts>``
        再 truncate。真正只影响这个文件。
      * ``journal`` → **物理清空做不到**（见 ``kernel_log_view`` 的解释），
        这里记录 ``cleared_at`` 标记：面板此后只显示更早之前没有的行。
        空间回收要靠 journald 的 SystemMaxUse 或全局 vacuum。

    ``confirm`` 必须是 ``source_id`` 或 ``CLEAR``/``清空``（二次确认由后端强制，
    不能只靠前端弹窗）。``dry_run`` 只报告会做什么，不动文件。
    """
    kernel = (kernel or "").strip().lower()
    if kernel not in KERNELS:
        raise util.not_found(f"未知内核：{kernel}")
    sources = _pick_sources(kernel)
    source = next((s for s in sources if s["id"] == source_id), None)
    if source is None:
        raise util.not_found(f"未知日志来源：{source_id}")
    token = (confirm or "").strip()
    if token not in (source_id, "CLEAR", "清空"):
        raise util.ApiError(
            428, "confirmation_required",
            "清空日志会丢失历史排障信息。请先下载，再把 confirm 设成来源 id "
            f"（{source_id}）或 CLEAR 重新提交。",
            {"source_id": source_id, "expected": [source_id, "CLEAR"]})

    out = {"kernel": kernel, "source": source, "dry_run": bool(dry_run),
           "physical": source["kind"] == "file"}
    if source["kind"] == "file":
        path = source["path"]
        before = None
        try:
            before = os.path.getsize(path)
        except OSError as e:
            out.update({"ok": False, "error": f"{type(e).__name__}: {e}"})
            return out
        out.update({"path": path, "before_bytes": before})
        if dry_run:
            out.update({"ok": True, "after_bytes": before, "backup_path": None,
                        "note": f"预览：将备份并清空 {path}（当前 {before} 字节）"})
            db.audit(actor or "system", "kernellog.clear.dry_run",
                     target=f"{kernel}:{path}", ip=ip,
                     detail={"bytes": before})
            return out
        backup_path = ""
        if backup and before > 0:
            backup_path = f"{path}.pcc-bak-{int(util.now())}"
            try:
                shutil.copy2(path, backup_path)
            except OSError as e:
                raise util.ApiError(
                    409, "backup_failed",
                    f"备份失败，已放弃清空（不会删你的日志）：{type(e).__name__}: {e}",
                    {"path": path, "backup_path": backup_path})
        try:
            with open(path, "r+b") as fh:
                fh.truncate(0)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            raise util.ApiError(409, "truncate_failed",
                                f"清空失败：{type(e).__name__}: {e}", {"path": path})
        after = os.path.getsize(path)
        out.update({"ok": True, "after_bytes": after, "backup_path": backup_path,
                    "note": ("已清空（备份留在原目录）；内核进程会继续往这个文件追加"
                             if backup_path else "已清空")})
        db.audit(actor or "system", "kernellog.clear.file",
                 target=f"{kernel}:{path}", ip=ip,
                 detail={"before_bytes": before, "after_bytes": after,
                         "backup": backup_path})
        return out

    # journal：视图级清空
    unit = source.get("unit") or ""
    if dry_run:
        out.update({"ok": True, "physical": False, "unit": unit,
                    "note": ("预览：将把该单元的视图清空标记设为现在；"
                             "journal 文件不动（journald 无法按单元 vacuum）")})
        return out
    ts = util.now()
    db.set_setting(_marker_key(unit), ts)
    out.update({"ok": True, "physical": False, "unit": unit, "cleared_at": ts,
                "reclaimed_bytes": 0,
                "note": ("已做视图级清空：面板此后只显示这个时间点之后的行。"
                         "磁盘上的 journal 没被删（journald 不支持按单元 vacuum），"
                         "要回收空间请配 SystemMaxUse 或手动全局 vacuum。"),
                "commands": vacuum_preview()["commands"]})
    db.audit(actor or "system", "kernellog.clear.journal",
             target=f"{kernel}:{unit}", ip=ip,
             detail={"cleared_at": ts, "physical": False})
    return out


# ================================================================ 安装日志（install / update）
# 用户问题（原话）：
#
#     "我希望这里面都有一个日志，你可以查到什么问题……我知道我们现在有那个操作日志，
#      但我想知道的是：从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面才会有？"
#
# 先核实过的事实：``oplog`` 表由**服务端**采集 ``tasks`` + ``audit`` 产生 → 只有 PCC
# 服务跑起来之后才有记录。而安装阶段（下载源码、写 systemd 单元、初始化 DB、kctl
# 分发）全都发生在那之前，原来只有 stdout 和 systemd journal，**没有结构化记录**。
#
# 这里补的是两层，都不依赖 Web 进程：
#
#   1. **文件层**：``install.sh`` 全程写 ``$DATA/logs/install-<UTC>.log``（数据目录还
#      没建时先写 ``/var/log/pcc-install/``，装完再搬过去；装失败也一定有文件）。
#      行格式（详见 ``docs/23-install-log.md``）：
#        * 结构化事件 = **JSON Lines**（行首字符是 ``{``）；
#        * 其余行 = 原样保留的控制台转录（命令输出、错误原文）。
#   2. **DB 层**：装完由 ``install.sh`` 调 CLI（``proxyctl oplog seed`` /
#      ``python3 -m pcc.oplog seed``）把摘要写进 ``oplog``，``kind=install|update``。
#      于是用户**一进 Web 就能看到**"这台机器什么时候、以什么角色、装到哪一步、
#      有没有失败"，不用等 Web 起来，也不需要服务先跑过一轮。
#
# 安装/更新记录不新增表、不新增列（``db.py`` 是既有结构，本轮不改）：
# ``oplog.kind`` 本来就是"这条记录从哪来"（task / audit），安装/更新沿用同一语义；
# 对外接口统一叫 ``source=op|install|update``，映射见 ``SOURCE_KINDS``。
INSTALL_LOG_SUBDIR = "logs"
INSTALL_LOG_PREFIX = "install-"
INSTALL_LOG_GLOB = INSTALL_LOG_PREFIX + "*.log"
#: 安装日志单独保留**最近 20 份**（超出按时间从旧到新删文件，不动 oplog 行）
INSTALL_LOG_KEEP = 20
INSTALL_LOG_LIST_DEFAULT = 50
INSTALL_LOG_LIST_MAX = 200
#: 单次读取/下载上限 1 MiB（与内核日志下载同口径；超了明确标注截断）
INSTALL_LOG_READ_MAX = DOWNLOAD_MAX_BYTES
#: 解析时最多读多少字节（防御病态大文件；正常安装日志 < 1 MiB）
INSTALL_LOG_PARSE_MAX = 8 * 1024 * 1024
#: 摘要里最多保留多少个阶段
INSTALL_LOG_MAX_STEPS = 60

INSTALL_RESULT_LABEL = {
    "ok": "成功", "failed": "失败", "incomplete": "未收尾（可能被中断）",
    "unknown": "未知",
}

_NAME_SAFE_RE = re.compile(r"^install-[A-Za-z0-9:._-]+$")


def install_log_dir(data_dir: str | None = None) -> str:
    """安装日志目录：``$PCC_DATA_DIR/logs``（默认 ``/var/lib/proxy-control-center/logs``）。"""
    base = data_dir or os.environ.get("PCC_DATA_DIR", "")
    if not base:
        try:
            from .config import CONFIG
            base = CONFIG.data_dir
        except Exception:                   # noqa: BLE001  （最小桩/单测）
            base = "/var/lib/proxy-control-center"
    return os.path.join(base, INSTALL_LOG_SUBDIR)


def is_install_log_name(name: str) -> bool:
    """文件名是否是一份安装/更新日志（白名单，顺带挡住路径穿越）。"""
    return bool(name) and name.endswith(".log") and bool(_NAME_SAFE_RE.match(name))


def _normalize_log_name(log_id: str) -> str:
    """``install-20261207T150716Z`` / ``install-….log`` → 规范文件名。"""
    raw = str(log_id or "").strip().strip("/")
    if not raw:
        raise util.bad_request("日志 id 不能为空")
    if os.sep in raw or ".." in raw:
        raise util.bad_request(f"非法日志 id：{log_id}")
    name = raw if raw.endswith(".log") else raw + ".log"
    if not is_install_log_name(name):
        raise util.not_found(f"未知安装日志：{log_id}")
    return name


def _log_id_of(name: str) -> str:
    return name[:-4] if name.endswith(".log") else name


# ------------------------------------------------------------------ 解析
def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_install_log(path: str, *,
                      max_bytes: int = INSTALL_LOG_PARSE_MAX) -> dict:
    """解析一份安装/更新日志 → 摘要。

    容错优先：**任何一行坏掉都不影响其它行**（安装失败的日志往往就是半截+乱码）。
    JSON 行当事件解析；非 JSON 行只统计条数并留最近 60 行做"错误原文"取证。
    """
    name = os.path.basename(path)
    out: dict = {
        "id": _log_id_of(name), "name": name, "path": path, "exists": False,
        "bytes": 0, "mtime": None,
        "mode": "", "role": "", "version": "", "commit": "", "bind": "",
        "bind_scope": "", "entry_url": "", "unit": "", "data_dir": "",
        "started_at": None, "finished_at": None, "duration_ms": None,
        "result": "", "exit_code": None, "failed_step": "", "error": "",
        "steps": [], "kctl": [], "system": {}, "hints": [], "seed": {},
        "events": 0, "raw_lines": 0, "tail": [],
    }
    try:
        st = os.stat(path)
    except OSError:
        return {**out, "result": "unknown"}
    out.update({"exists": True, "bytes": st.st_size, "mtime": st.st_mtime})
    open_steps: dict[str, dict] = {}
    tail: list[str] = []
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError as e:
        out.update({"result": "unknown", "error": f"{type(e).__name__}: {e}"})
        return out
    with fh:
        consumed = 0
        for line in fh:
            consumed += len(line)
            if consumed > max_bytes:
                out["hints"].append("日志超过解析上限，摘要只覆盖前一部分")
                break
            text = line.rstrip("\n")
            if not text.strip():
                continue
            ev = None
            if text.lstrip().startswith("{"):
                try:
                    ev = json.loads(text)
                except ValueError:
                    ev = None
            if not isinstance(ev, dict):
                out["raw_lines"] += 1
                tail.append(text)
                if len(tail) > 60:
                    del tail[0]
                continue
            out["events"] += 1
            _absorb_event(out, ev, open_steps)
    out["tail"] = tail[-60:]
    # 收尾：没等到 phase=end 的阶段不算"成功"
    for step, item in open_steps.items():
        out["steps"].append({"step": step, "result": "incomplete",
                             "duration_ms": item.get("duration_ms"),
                             "msg": item.get("msg") or ""})
    out["steps"] = out["steps"][:INSTALL_LOG_MAX_STEPS]
    if out["started_at"] and not out["finished_at"]:
        out["finished_at"] = out["mtime"]
    if out["started_at"] and out["finished_at"]:
        delta = float(out["finished_at"]) - float(out["started_at"])
        out["duration_ms"] = max(0, int(delta * 1000))
    if not out["result"]:
        # 没有 done/abort 事件：有退出码就是失败，否则就是没收尾（中断/老日志）
        out["result"] = "failed" if out["exit_code"] else "incomplete"
    if not out["error"] and out["result"] in ("failed", "incomplete"):
        last = [row for row in out["tail"] if row.strip()]
        out["error"] = "\n".join(last[-8:])[:ERROR_HEAD_CHARS]
    out["result_label"] = INSTALL_RESULT_LABEL.get(out["result"], out["result"])
    out["log_path"] = path
    for key in ("error", "failed_step"):
        out[key] = sanitize_text(out.get(key) or "")
    out["hints"] = [sanitize_text(h)[:400] for h in out["hints"][:12]]
    return out


def _absorb_event(out: dict, ev: dict, open_steps: dict) -> None:
    """把一条结构化事件并进摘要（事件契约见 docs/23-install-log.md）。"""
    detail = ev.get("detail") if isinstance(ev.get("detail"), dict) else {}
    ts = _as_float(ev.get("ts"))
    kind = str(ev.get("event") or "").strip().lower()
    level = str(ev.get("level") or "info").lower()
    msg = str(ev.get("msg") or "")
    if ts is not None:
        if out["started_at"] is None or ts < float(out["started_at"]):
            out["started_at"] = ts
        if ts > float(out["finished_at"] or 0):
            out["finished_at"] = ts
    # 公共字段：事件里带什么就吸收什么（不认识的键忽略）
    for key in ("mode", "role", "version", "commit", "bind", "bind_scope",
                "entry_url", "unit", "data_dir"):
        if not out.get(key) and detail.get(key):
            out[key] = str(detail[key])
    if kind == "begin":
        system = {k: str(detail[k]) for k in
                  ("distro", "kernel", "arch", "python", "hostname",
                   "cores", "mem_mb", "pid", "argv", "script")
                  if detail.get(k) not in (None, "")}
        out["system"].update(system)
        if not out["mode"] and detail.get("mode"):
            out["mode"] = str(detail["mode"])
        if not out["version"] and detail.get("version"):
            out["version"] = str(detail["version"])
    elif kind == "phase":
        step = str(ev.get("step") or detail.get("step") or "step")
        phase = str(detail.get("phase") or "")
        if phase == "start":
            open_steps[step] = {"msg": msg, "ts": ts,
                                "duration_ms": None}
        else:
            started = open_steps.pop(step, None)
            dur = detail.get("duration_ms")
            if dur is None and started and started.get("ts") and ts:
                dur = int(max(0.0, ts - float(started["ts"])) * 1000)
            row = {"step": step, "result": str(detail.get("result") or "ok"),
                   "duration_ms": _as_int(dur), "msg": msg}
            out["steps"].append(row)
            if row["result"] not in ("ok", "skipped", ""):
                out["failed_step"] = out["failed_step"] or step
    elif kind == "context":
        pass                                # 公共字段已在上面吸收
    elif kind == "kctl":
        out["kctl"].append({
            "project": str(detail.get("project") or ""),
            "result": str(detail.get("result") or ""),
            "dest": str(detail.get("dest") or ""),
            "message": sanitize_text(str(detail.get("message") or ""))[:200],
        })
    elif kind == "hint":
        if msg:
            out["hints"].append(sanitize_text(msg)[:400])
    elif kind == "seed":
        out["seed"].update({k: detail[k] for k in ("ref", "action", "skipped")
                            if detail.get(k)})
    elif kind == "abort":
        out["result"] = "failed"
        out["error"] = msg or out["error"]
        if detail.get("exit_code") not in (None, ""):
            out["exit_code"] = _as_int(detail["exit_code"])
        if detail.get("failed_step"):
            out["failed_step"] = str(detail["failed_step"])
        if detail.get("last_step") and not out["failed_step"]:
            out["failed_step"] = str(detail["last_step"])
    elif kind == "done":
        out["result"] = "failed" if level == "error" else "ok"


def _as_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 摄入（写 oplog）
def ingest_install_log(db, path: str, *, role: str = "", mode: str = "",
                       result: str = "", exit_code=None, actor: str = "install.sh",
                       keep: int = INSTALL_LOG_KEEP, log_path: str = "") -> dict:
    """把一份安装/更新日志的**摘要**写进 ``oplog``（幂等：``ref=install:<id>``）。

    写进去的字段（用户排障要看的东西，一条都不能少）：

      * ``role`` / ``version`` / ``commit`` / ``bind_scope``
      * ``kctl``：四核各一行（project / result / dest / message）
      * ``failed_step``：失败步骤（成功时为空）
      * ``log_path``：完整日志路径（Web 上可以直接下载原文）
      * ``steps``：每个阶段的开始/结束/耗时
      * ``exit_code`` / ``result``：最终状态
    """
    summary = parse_install_log(path)
    mode = (mode or summary.get("mode") or "install").strip().lower()
    kind = "update" if mode == "update" else "install"
    final = (result or summary.get("result") or "").strip().lower()
    if final not in ("ok", "failed", "timeout"):
        final = "ok" if summary.get("result") == "ok" else "failed"
    if exit_code is None:
        exit_code = summary.get("exit_code")
    role = (role or summary.get("role") or "").strip()
    log_id = summary.get("id") or _log_id_of(os.path.basename(path))
    ref = f"{kind}:{log_id}"
    label = "更新" if kind == "update" else "安装"

    params = {
        "source": kind,
        "mode": mode,
        "role": role,
        "version": summary.get("version") or "",
        "commit": summary.get("commit") or "",
        "bind": summary.get("bind") or "",
        "bind_scope": summary.get("bind_scope") or "",
        "entry_url": summary.get("entry_url") or "",
        "unit": summary.get("unit") or "",
        "data_dir": summary.get("data_dir") or "",
        "log_id": log_id,
        # log_path = 装完后日志的**最终**位置（安装器收尾时会把文件搬进
        # $DATA/logs）；log_file = 本条摘要实际解析的那份文件。两者一般相同，
        # 首次安装时读取发生在搬迁之前，所以两个都记，排障时不会"路径不存在"。
        "log_path": os.path.abspath(log_path or path),
        "log_file": os.path.abspath(path),
        "log_bytes": summary.get("bytes") or 0,
        "result": final,
        "exit_code": exit_code,
        "failed_step": summary.get("failed_step") or "",
        "started_at": summary.get("started_at"),
        "finished_at": summary.get("finished_at"),
        "duration_ms": summary.get("duration_ms"),
        "kctl": summary.get("kctl") or [],
        "steps": summary.get("steps") or [],
        "system": summary.get("system") or {},
        "hints": summary.get("hints") or [],
    }
    clean = _deep_sanitize(params)
    blob = util.dumps(clean)
    detail_text = (f"{label}{INSTALL_RESULT_LABEL.get(final, final)}"
                   f"：{role or '角色未知'}"
                   f" v{summary.get('version') or '?'}"
                   f"（commit {(summary.get('commit') or '?')[:12]}）")
    if summary.get("failed_step"):
        detail_text += f"；失败步骤 {summary['failed_step']}"
    if summary.get("bind_scope"):
        detail_text += f"；监听 {summary['bind'] or '?'}（{summary['bind_scope']}）"
    row = {
        "ts": summary.get("started_at") or util.now(),
        "kind": kind,
        "ref": ref,
        "task_id": None,
        "actor": actor,
        "host_id": "",
        "project_id": "",
        "role": role,
        "action": f"{kind}.run",
        "phase": "point",
        "params": sanitize_text(blob, 20000),
        "result": final,
        "error_head": error_head(summary.get("error")),
        "duration_ms": summary.get("duration_ms"),
        "ip": "",
        "detail": sanitize_text(detail_text)[:200],
    }
    try:
        inserted = _insert(db, row)
    except Exception as e:                  # noqa: BLE001  摄入失败不能拖倒安装
        return {"ok": False, "reason": f"{type(e).__name__}: {e}", "ref": ref,
                "summary": summary}
    pruned = {}
    try:
        pruned = prune_install_logs(os.path.dirname(os.path.abspath(path)),
                                    keep=keep, db=db)
    except Exception:                       # noqa: BLE001
        pruned = {"error": "prune skipped"}
    return {"ok": True, "inserted": inserted, "ref": ref, "id": log_id,
            "action": row["action"], "result": final, "summary": summary,
            "pruned": pruned}


# ------------------------------------------------------------------ 文件列表 / 读取
def _install_log_files(data_dir: str | None = None) -> list[dict]:
    """目录里所有安装日志（按 mtime 新→旧；只 stat，不解析）。"""
    d = install_log_dir(data_dir)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for name in names:
        if not is_install_log_name(name):
            continue
        path = os.path.join(d, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path):
            continue
        out.append({"name": name, "id": _log_id_of(name), "path": path,
                    "bytes": st.st_size, "mtime": st.st_mtime})
    out.sort(key=lambda r: (r["mtime"], r["name"]), reverse=True)
    return out


def list_install_logs(data_dir: str | None = None, *,
                      limit: int = INSTALL_LOG_LIST_DEFAULT,
                      db=None, prune: bool = True) -> dict:
    """历史安装/更新日志（列文件 + 摘要 + 原文下载入口）。

    只解析**要返回的那几条**（默认 50，上限 200）：安装日志可能有几 MB，
    全解析会让页面每次打开都慢一下。
    """
    try:
        limit = max(1, min(int(limit), INSTALL_LOG_LIST_MAX))
    except (TypeError, ValueError):
        limit = INSTALL_LOG_LIST_DEFAULT
    files = _install_log_files(data_dir)
    pruned = {}
    if prune:
        try:
            pruned = prune_install_logs(data_dir, db=db)
            if pruned.get("deleted"):
                files = _install_log_files(data_dir)
        except Exception:                   # noqa: BLE001
            pruned = {"error": "prune skipped"}
    items = []
    for meta in files[:limit]:
        summary = parse_install_log(meta["path"])
        items.append({
            "id": meta["id"], "name": meta["name"], "path": meta["path"],
            "bytes": meta["bytes"], "mtime": meta["mtime"],
            "mode": summary.get("mode") or "",
            "role": summary.get("role") or "",
            "version": summary.get("version") or "",
            "commit": summary.get("commit") or "",
            "result": summary.get("result") or "unknown",
            "result_label": summary.get("result_label") or "",
            "failed_step": summary.get("failed_step") or "",
            "started_at": summary.get("started_at"),
            "finished_at": summary.get("finished_at"),
            "duration_ms": summary.get("duration_ms"),
            "steps": len(summary.get("steps") or []),
            "kctl": summary.get("kctl") or [],
            "download_url": f"/api/oplog/install-logs/{meta['id']}",
        })
    return {
        "dir": install_log_dir(data_dir),
        "items": items,
        "count": len(items),
        "total_files": len(files),
        "limit": limit,
        "keep": INSTALL_LOG_KEEP,
        "pruned": pruned,
        "role": None,
        "note": (f"安装/更新日志单独保留最近 {INSTALL_LOG_KEEP} 份；"
                 "超出部分只删文件、不动 oplog 行"),
    }


def read_install_log(log_id: str, data_dir: str | None = None, *,
                     max_bytes: int = INSTALL_LOG_READ_MAX) -> dict:
    """读一份安装日志的**全文**（单次上限 1 MiB，超了明确标注截断）。

    返回的是**脱敏后**文本：日志里不该出现密码，但下载链路不能赌这件事。
    """
    name = _normalize_log_name(log_id)
    path = os.path.join(install_log_dir(data_dir), name)
    if not os.path.isfile(path):
        raise util.not_found(f"安装日志不存在：{name}")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError as e:
        raise util.ApiError(409, "log_unreadable",
                            f"读取安装日志失败：{type(e).__name__}: {e}",
                            {"path": path})
    truncated = len(raw) > max_bytes or size > max_bytes
    raw = raw[:max_bytes]
    text = raw.decode("utf-8", "replace")
    text = sanitize_text(text)
    note = ("内容已按上限截断（单次 1 MiB）：完整原文在服务器 "
            f"{path}，可用 proxyctl oplog show {_log_id_of(name)} 或在服务器上直接查看")
    if not truncated:
        note = "完整原文（已脱敏：密码/token/私钥不会出现在下载内容里）"
    summary = parse_install_log(path)
    return {
        "id": _log_id_of(name), "name": name, "path": path, "bytes": size,
        "returned_bytes": len(raw), "truncated": truncated,
        "text": text, "note": note,
        "content_type": "text/plain; charset=utf-8",
        "filename": name,
        "summary": {k: summary.get(k) for k in
                    ("mode", "role", "version", "commit", "result",
                     "result_label", "failed_step", "started_at",
                     "finished_at", "duration_ms", "bind", "bind_scope",
                     "entry_url", "kctl", "steps", "hints")},
    }


# ------------------------------------------------------------------ 保留策略（只删文件）
def prune_install_logs(data_dir: str | None = None, *,
                       keep: int = INSTALL_LOG_KEEP,
                       retention_days: int | None = None,
                       now: float | None = None, db=None) -> dict:
    """安装日志保留：**最近 keep 份** + 可选跟随 oplog 的保留天数。

    * 只删 ``install-*.log`` **文件**，绝不动 ``oplog`` 行（行由操作日志的保留策略管）；
    * 永远不删**最新的一份**（正在写/刚写的那份就是最新的）；
    * ``retention_days`` 缺省时从既有 oplog 保留设置读（``0`` = 永久，只按份数）。
    """
    try:
        keep = max(1, int(keep))
    except (TypeError, ValueError):
        keep = INSTALL_LOG_KEEP
    if retention_days is None:
        retention_days = 0
        if db is not None:
            try:
                retention_days = int(settings(db).get("retention_days") or 0)
            except Exception:               # noqa: BLE001
                retention_days = 0
    now = float(now if now is not None else util.now())
    cutoff = now - retention_days * 86400 if retention_days else None
    files = _install_log_files(data_dir)
    deleted: list[str] = []
    kept: list[str] = []
    for idx, meta in enumerate(files):
        too_many = idx >= keep
        too_old = cutoff is not None and meta["mtime"] < cutoff
        if idx == 0:                        # 最新一份永不删
            kept.append(meta["name"])
            continue
        if too_many or too_old:
            try:
                os.remove(meta["path"])
                deleted.append(meta["name"])
            except OSError:
                kept.append(meta["name"])
        else:
            kept.append(meta["name"])
    return {"keep": keep, "retention_days": retention_days,
            "deleted": deleted, "kept": len(kept),
            "deleted_count": len(deleted), "files": len(files)}


# ------------------------------------------------------------------ CLI
def _open_db(data_dir: str | None = None):
    """打开（但不初始化）安装所在的数据目录里的 ``pcc.db``。"""
    from .config import CONFIG
    from .db import Database
    base = data_dir or CONFIG.data_dir
    path = os.path.join(base, "pcc.db")
    return Database(path), path


def cli_main(argv: list[str] | None = None) -> int:
    """``python3 -m pcc.oplog``：安装器与 proxyctl 共用的 CLI 入口。

    安装器**装完立刻**跑它（不依赖 Web 进程），所以"一进 Web 就能看到安装过程"。

        seed  --file <log> [--role R] [--mode install|update]
              [--result ok|failed] [--exit-code N] [--data-dir DIR]
        list  [--data-dir DIR] [--limit N] [--json]
        show  <id> [--data-dir DIR] [--max-bytes N]
        prune [--data-dir DIR] [--keep N]
    """
    import argparse
    ap = argparse.ArgumentParser(prog="pcc-oplog",
                                 description="PCC 安装/更新日志与操作日志工具")
    sub = ap.add_subparsers(dest="cmd")

    sp = sub.add_parser("seed", help="把一份安装/更新日志的摘要写进 oplog")
    sp.add_argument("--file", required=True)
    sp.add_argument("--role", default="")
    sp.add_argument("--mode", default="")
    sp.add_argument("--result", default="")
    sp.add_argument("--exit-code", dest="exit_code", default=None)
    sp.add_argument("--actor", default="install.sh")
    sp.add_argument("--log-path", dest="log_path", default="")
    sp.add_argument("--data-dir", dest="data_dir", default=None)

    lp = sub.add_parser("list", help="列出历史安装/更新日志")
    lp.add_argument("--data-dir", dest="data_dir", default=None)
    lp.add_argument("--limit", type=int, default=INSTALL_LOG_LIST_DEFAULT)
    lp.add_argument("--json", action="store_true")

    shp = sub.add_parser("show", help="打印一份安装日志的原文")
    shp.add_argument("id")
    shp.add_argument("--data-dir", dest="data_dir", default=None)
    shp.add_argument("--max-bytes", dest="max_bytes", type=int,
                     default=INSTALL_LOG_READ_MAX)

    pp = sub.add_parser("prune", help="按保留策略清理安装日志文件")
    pp.add_argument("--data-dir", dest="data_dir", default=None)
    pp.add_argument("--keep", type=int, default=INSTALL_LOG_KEEP)

    args = ap.parse_args(argv)
    cmd = getattr(args, "cmd", None)
    if not cmd:
        ap.print_help()
        return 1

    if cmd == "list":
        payload = list_install_logs(args.data_dir, limit=args.limit)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        print(f"安装日志目录：{payload['dir']}")
        if not payload["items"]:
            print("  （没有安装/更新日志）")
        for item in payload["items"]:
            when = time.strftime("%Y-%m-%d %H:%M:%S",
                                 time.localtime(item.get("mtime") or 0))
            print(f"  {when}  {item['result_label'] or item['result']:<8}"
                  f"  {item['mode'] or '?':<7} {item['role'] or '?':<7}"
                  f"  {fmt_bytes(item['bytes']):>9}  {item['id']}")
            if item.get("failed_step"):
                print(f"      失败步骤：{item['failed_step']}")
        print(f"共 {payload['total_files']} 份（保留最近 {payload['keep']} 份）")
        return 0

    if cmd == "show":
        payload = read_install_log(args.id, args.data_dir, max_bytes=args.max_bytes)
        print(payload["text"])
        if payload.get("truncated"):
            print(f"\n# {payload['note']}")
        return 0

    if cmd == "prune":
        result = prune_install_logs(args.data_dir, keep=args.keep)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    # seed：DB 不存在（首次安装还没初始化）就如实跳过，绝不让安装失败
    try:
        db, db_path = _open_db(args.data_dir)
    except Exception as e:                  # noqa: BLE001
        print(f"[oplog] 打开数据库失败，跳过摄入：{type(e).__name__}: {e}",
              file=sys.stderr)
        return 3
    if not os.path.exists(db_path):
        print(f"[oplog] 数据库还不存在（{db_path}），跳过摄入；"
              "安装日志文件本身已经写好", file=sys.stderr)
        return 3
    try:
        db.init()
    except Exception as e:                  # noqa: BLE001
        print(f"[oplog] 初始化数据库失败，跳过摄入：{type(e).__name__}: {e}",
              file=sys.stderr)
        return 3
    out = ingest_install_log(
        db, args.file, role=args.role, mode=args.mode, result=args.result,
        exit_code=_as_int(args.exit_code) if args.exit_code not in (None, "")
        else None, actor=args.actor, log_path=args.log_path or "")
    if not out.get("ok"):
        print(f"[oplog] 摄入失败：{out.get('reason')}", file=sys.stderr)
        return 4
    print(f"[oplog] {out['action']} -> {out['ref']} result={out['result']}")
    return 0


def fmt_bytes(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GiB"


if __name__ == "__main__":                  # pragma: no cover - CLI 入口
    import sys as _sys
    raise SystemExit(cli_main(_sys.argv[1:]))
