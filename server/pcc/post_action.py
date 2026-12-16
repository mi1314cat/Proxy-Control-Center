"""破坏性动作的收尾：幽灵行清理、自动清点、失效广播、分享吊销兜底。

## 为什么要单独一个模块（RN 2026-12-11 删除审计 ❌-6 / ⚠️-1）

审计现场（B1）的完整链路：

    POST /api/nodes/node_27jfovojj5ih/delete {"confirm":"node.delete"}
    → 200 + task；4s 后 succeeded / exit 0
    → 端口关闭、conf/delpcc1.json 已删、out/*delpcc1* 已删（内核侧干净）
    → 但 GET /api/nodes?q=delpcc1 **仍返回该行**（config_state=ok，
      source_config_ref 指向已不存在的文件），要手动 POST /api/hosts/local/check 才消失

原因：删除动作只改文件，**没人再清点**；`nodes` 表是扫描快照，快照不会自己变。
用户删完看不到变化 → 以为没删掉 → 再点一次删除 → 又派一个必然失败的任务。

`nodes` 表里没有 `deleted` 状态列（也不该为一处补丁加一列），所以收尾做两件事：

  1. **立刻删掉本次删过的行**（本地主机先 stat `source_config_ref`：文件确实没了才删，
     绝不因为"任务说成功"就盲删别的东西）；
  2. **自动清点一次**（`inventory.scan_host`）：端口、node_count、cores 一起更新，
     并广播 `inventory` 事件 —— 前端据此重拉 `/api/cores` 与 `/api/nodes`（P1）。

## 分享吊销（审计 ⚠️-1 / P2）

xray 的 `kctl server node remove` 在缺 `conf/share_client.py` 时自己打印：

    [!] 找不到 share_client.py —— 分享未自动吊销, 请到菜单 10 手动检查

PCC 不能只说"找不到文件"就结束。`revoke_shares()` 的顺序是：

  1. 如果这台机器的 `proxy-share-service` 可用：**PCC 自己按 provider+tag 找到那条分享
     并调用它自己的 admin API 吊销/删除**（真实动作，不是提示）；
  2. 服务不可用 / 找不到对应记录：降级成**可执行的手动指引**（具体到分享页/菜单 10、
     节点名、provider），并把"内核为什么没自动吊销"如实写进任务结果。

## 怎么接上（唯一入口）

`hub.Hub.finish_task()` 在任务落终态后调用 `on_finish(task)`；`server/main.py`
把它指到 `post_action.handle(ctx, task)`，**在后台线程里跑** —— 清点可能几秒，
不能卡住 runner 的完成回报。没有装回调的测试/单进程用法 = 什么也不做（幂等）。
"""
from __future__ import annotations

import json
import os
import threading

from . import util

#: 这些动作成功后要"清行 + 清点"。
NODE_DELETE_ACTIONS = ("node.delete",)
#: 这些动作成功后只需"清点 + 广播"（内核装/卸会改 installed/版本/单元）。
CORE_ACTIONS = ("core.install", "core.uninstall", "core.update", "core.upgrade")

#: 内核自报"分享没自动吊销"的原文（xray / mihomo 的 share_client.py 缺失）。
SHARE_SKIP_MARKERS = ("share_client.py", "分享未自动吊销")

class _ShareSkip(Exception):
    """内部信号：本次安装没动分享服务单元，跳过自检（不算错误）。"""


#: 分享服务单元文件（与 `shareguard`/`kernel_install` 同一个真源路径）。
SHARE_UNIT_FILE = "proxy-share-service.service"


#: 同一任务只处理一次（finish_task 可能被重试/并发调用）。
_DONE: set[str] = set()
_DONE_LOCK = threading.Lock()


def _claim(task_id: str) -> bool:
    with _DONE_LOCK:
        if task_id in _DONE:
            return False
        _DONE.add(task_id)
        if len(_DONE) > 4096:            # 进程内去重集合不该无限长
            for tid in list(_DONE)[:2048]:
                _DONE.discard(tid)
        return True


def should_handle(action: str, state: str) -> bool:
    """这个任务要不要进收尾（纯函数，测试直接断言）。"""
    aid = str(action or "")
    if state != "succeeded":
        return False
    return aid.startswith(NODE_DELETE_ACTIONS) or aid.startswith(CORE_ACTIONS)


def _params(task: dict) -> dict:
    raw = task.get("params")
    if isinstance(raw, dict):
        return raw
    try:
        doc = json.loads(raw or "{}")
        return doc if isinstance(doc, dict) else {}
    except (TypeError, ValueError):
        return {}


def _host(ctx, host_id: str) -> dict | None:
    row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
    if row is None:
        return None
    from .db import to_dict
    return to_dict(row)


def _log(ctx, task_id: str, line: str, stream: str = "meta") -> None:
    try:
        ctx.hub.append_logs(task_id, [{"stream": stream, "line": line}])
    except Exception:  # noqa: BLE001 —— 收尾日志失败不影响主流程
        pass


def _append_result(ctx, task_id: str, patch: dict) -> None:
    """把收尾结论并进任务结果（前端任务抽屉里看得到）。"""
    row = ctx.db.q1("SELECT result FROM tasks WHERE id=?", (task_id,))
    if row is None:
        return
    try:
        base = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        base = {}
    if not isinstance(base, dict):
        base = {}
    base["post_action"] = patch
    try:
        ctx.db.execute("UPDATE tasks SET result=? WHERE id=?", (util.dumps(base), task_id))
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- 幽灵行
def _candidate_rows(ctx, host_id: str, project_id: str | None, role: str | None,
                    name: str) -> list[dict]:
    """本次删掉的那个节点可能对应的 DB 行（按名字/片段名双向匹配）。"""
    from .db import to_dict
    where = ["host_id=?"]
    args: list = [host_id]
    if project_id:
        where.append("project_id=?")
        args.append(project_id)
    if role:
        where.append("role=?")
        args.append(role)
    rows = [to_dict(r) for r in ctx.db.q(
        "SELECT * FROM nodes WHERE " + " AND ".join(where), args)]
    keys = {name}
    for ext in (".json", ".yaml", ".yml"):
        keys.add(name + ext)
    out = []
    for r in rows:
        nk = str(r.get("node_key") or "")
        if (r.get("name") == name or nk in keys
                or os.path.splitext(nk)[0] == os.path.splitext(name)[0]):
            out.append(r)
    return out


def clean_deleted_nodes(ctx, task: dict) -> dict:
    """删节点成功后清掉它在 `nodes` 表里的行（幽灵行）。

    安全边界：**本地主机**先 stat `source_config_ref`，文件还在就不删这一行
    （说明内核没删干净，让扫描如实保留它）；远端主机交给随后的扫描对齐
    （扫描按本次真正枚举到的 key 删旧行，自己会收敛）。
    """
    host_id = str(task.get("host_id") or "")
    project_id = str(task.get("project_id") or "")
    role = str(task.get("role") or "")
    name = str(_params(task).get("name") or "").strip()
    host = _host(ctx, host_id) if host_id else None
    out = {"removed": [], "kept": [], "scanned": None, "reason": ""}
    if host is None or not name:
        out["reason"] = "任务没有主机或节点名，无法清理"
        return out
    rows = _candidate_rows(ctx, host_id, project_id, role, name)
    out["matched"] = [r.get("id") for r in rows]
    local = str(host.get("transport") or "local").strip().lower() == "local"
    for r in rows:
        ref = str(r.get("source_config_ref") or "")
        if local and ref and os.path.exists(ref):
            out["kept"].append({"id": r.get("id"), "why": f"配置片段仍在：{ref}"})
            continue
        ctx.db.execute("DELETE FROM nodes WHERE id=?", (r.get("id"),))
        out["removed"].append({"id": r.get("id"), "node_key": r.get("node_key")})
    if out["removed"]:
        _log(ctx, task["id"],
             f"已清理节点行 {len(out['removed'])} 条（内核删成功后不再等手动清点）："
             + "、".join(str(x.get("node_key") or x.get("id")) for x in out["removed"]))
    if out["kept"]:
        _log(ctx, task["id"],
             "以下节点行**保留**（配置片段还在，说明内核没删干净）："
             + "；".join(f"{x['id']} {x['why']}" for x in out["kept"]), stream="stderr")
    return out


# --------------------------------------------------------------------------- 分享
def _task_text(ctx, task_id: str) -> str:
    try:
        rows = ctx.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                        (task_id,))
        return "\n".join(str(r["line"] or "") for r in rows)
    except Exception:  # noqa: BLE001
        return ""


def _match_shares(shares: list[dict], project: str, name: str) -> list[dict]:
    """从分享服务索引里挑出属于这个节点的分享（provider + meta.tag/内容）。"""
    want = str(name or "")
    stem = os.path.splitext(want)[0]
    out = []
    for s in shares:
        if str(s.get("project_id") or "") != str(project or ""):
            continue
        tag = str(s.get("node_id") or "")
        if tag and tag in (want, stem):
            out.append(s)
    return out


def revoke_shares(ctx, task: dict, host: dict, project: str, name: str) -> dict:
    """内核没自动吊销分享时的兜底：能吊销就吊销，不能就写**可执行的手动指引**。"""
    out: dict = {"tried": True, "revoked": [], "manual": [], "reason": ""}
    provider = str(project or "")
    try:
        from . import builtins as _bi
        log = lambda stream, line: _log(ctx, task["id"], line, stream)  # noqa: E731
        index = _bi.BUILTINS.get("share.list")
        if index is None:
            raise RuntimeError("share.list 未注册")
        payload = index({"project_id": "share-service"}, log, lambda *a, **k: None) or {}
    except Exception as e:  # noqa: BLE001 —— 分享服务不可用也要给指引，不能只说找不到
        out["reason"] = f"分享服务不可用：{type(e).__name__}: {e}"
        payload = {}
    shares = payload.get("shares") or []
    if not shares:
        out["reason"] = out["reason"] or (
            "这台机器上没有可读的分享记录（分享服务未安装/未运行，"
            "或该 provider 没有任何分享）")
    targets = _match_shares(shares, provider, name)
    manage = None
    try:
        from . import builtins as _bi
        manage = _bi.BUILTINS.get("share.manage")
    except Exception:  # noqa: BLE001
        manage = None
    for s in targets:
        token = str(s.get("share_id") or s.get("token_id") or "")
        if not token:
            continue
        token_hint = token[:8] + ".."      # task_logs/结果不保留完整 token
        if manage is None:
            out["manual"].append({"token": token_hint, "why": "share.manage 不可用"})
            continue
        try:
            res = manage({"op": "revoke", "share_id": token, "provider": provider},
                         lambda st, ln: _log(ctx, task["id"], ln, st),
                         lambda *a, **k: None) or {}
            if res.get("ok"):
                out["revoked"].append({"token": token_hint, "state": res.get("state")})
                _log(ctx, task["id"],
                     f"内核没吊销的分享已由 PCC 吊销：{token_hint}（provider={provider}）")
            else:
                out["manual"].append({"token": token_hint,
                                      "why": f"HTTP {res.get('status')}"})
        except Exception as e:  # noqa: BLE001
            out["manual"].append({"token": token_hint, "why": f"{type(e).__name__}: {e}"})
    if not targets and not out["manual"]:
        out["manual"].append({"token": "", "why": "没有找到属于该节点的分享记录"})
    if out["manual"] or not out["revoked"]:
        # 手动指引必须能直接照做：给页面路径、provider、节点名、菜单 10。
        guide = (f"分享未自动吊销（内核缺 conf/share_client.py 时它会跳过吊销）。"
                 f"请到 Web「分享」页按 provider={provider} 手动吊销节点「{name}」的分享；"
                 f"或进内核原生菜单 10 手动检查。")
        detail = "；".join(f"{x.get('token') or '(未知 token)'}：{x['why']}"
                          for x in out["manual"]) or out.get("reason") or ""
        out["guide"] = guide + (f"（现状：{detail}）" if detail else "")
        _log(ctx, task["id"], out["guide"], stream="meta")
    out.pop("tried", None)
    return out


# --------------------------------------------------------------------------- 扫描
def rescan(ctx, host: dict, task: dict | None = None) -> dict:
    """自动清点一次；成功/失败都只写日志，不改变任务结论。"""
    out: dict = {"ok": False, "counts": {}, "reason": ""}
    try:
        from . import inventory
        out["counts"] = inventory.scan_host(ctx, host) or {}
        out["ok"] = True
    except Exception as e:  # noqa: BLE001 —— 清点失败不能把删除结论改坏
        out["reason"] = f"{type(e).__name__}: {e}"
        if task is not None:
            _log(ctx, task["id"],
                 f"自动清点失败（节点/端口数字可能暂时是旧快照）：{out['reason']}",
                 stream="stderr")
    if task is not None and out["ok"]:
        _log(ctx, task["id"],
             "收尾清点完成："
             f"内核 {out['counts'].get('kernels', '?')} 个 / 节点 "
             f"{out['counts'].get('nodes', '?')} 个（已写回 DB）")
    # 失效广播（P1）：前端用它统一重拉 /api/cores 与 /api/nodes
    try:
        ctx.hub.bus.publish("inventory", {
            "host_id": host.get("id"), "ok": out["ok"],
            "task_id": (task or {}).get("id", ""),
            "action": (task or {}).get("action", ""),
            "counts": out["counts"], "reason": out["reason"]})
    except Exception:  # noqa: BLE001
        pass
    return out


# --------------------------------------------------------------------------- 入口
def handle(ctx, task: dict) -> dict:
    """任务终态后的统一收尾（幂等；只处理 succeeded 的删节点/装卸载内核）。"""
    if ctx is None or not isinstance(task, dict):
        return {"skipped": "no ctx"}
    task_id = str(task.get("id") or "")
    action = str(task.get("action") or "")
    state = str(task.get("state") or "")
    if not task_id or not should_handle(action, state):
        return {"skipped": "not handled"}
    if not _claim(task_id):
        return {"skipped": "already handled"}
    host_id = str(task.get("host_id") or "")
    host = _host(ctx, host_id) if host_id else None
    if host is None:
        return {"skipped": "unknown host"}
    project = str(task.get("project_id") or "")
    role = str(task.get("role") or "")
    patch: dict = {"action": action, "at": util.now()}

    if action.startswith(NODE_DELETE_ACTIONS):
        patch["ghost_rows"] = clean_deleted_nodes(ctx, task)
        name = str(_params(task).get("name") or "").strip()
        text = _task_text(ctx, task_id)
        if name and any(m in text for m in SHARE_SKIP_MARKERS):
            patch["shares"] = revoke_shares(ctx, task, host, project, name)
    # 安装动作（含"装回内核时被内核脚本顺手重装"）之后，对公共分享服务做一次
    # **幂等自检**（审计 P0-4 ③）：/etc/proxy-share-service 与 admin.token 缺失
    # 会让服务进 auto-restart 崩溃循环，而任务却报"安装成功"。
    from .config import CONFIG
    if (CONFIG.role or "server") == "server" and (
            action.startswith("core.install") or action.startswith("core.update")
            or project == "share-service"):
        try:
            from . import shareguard
            # 只有"本次安装重写过分享服务单元"才自检（单元 mtime 晚于任务开始）：
            # 分享服务是宿主机既有的、这次没动 → 它的历史状态与本次安装无关。
            started = float(task.get("started_at") or task.get("created_at") or 0)
            try:
                unit_file = os.path.join(shareguard.UNIT_DIR, shareguard.UNIT)
                touched = (os.path.getmtime(unit_file) >= started - 5)
            except OSError:
                touched = False
            if not touched:
                patch["share_service"] = {"ok": True, "installed": None,
                                          "skipped": "本次安装没有改动分享服务单元"}
                raise _ShareSkip()
            res = shareguard.ensure(log=lambda line: _log(ctx, task_id, line))
            patch["share_service"] = res
            if res.get("installed") and not res.get("ok"):
                _log(ctx, task_id,
                     "**告警**：公共分享服务未就绪 —— " + str(res.get("detail") or ""),
                     stream="stderr")
        except _ShareSkip:
            pass
        except Exception as e:  # noqa: BLE001
            patch["share_service"] = {"ok": False, "installed": None,
                                      "detail": f"{type(e).__name__}: {e}"}
    patch["scan"] = rescan(ctx, host, task)
    _append_result(ctx, task_id, patch)
    return patch


def spawn(ctx, task: dict) -> None:
    """在后台线程里跑收尾（runner 完成回报不能被清点拖住）。"""
    def _run() -> None:
        try:
            handle(ctx, task)
        except Exception:  # noqa: BLE001 —— 收尾异常绝不冒泡到任务线程
            pass
    threading.Thread(target=_run, name=f"pcc-post-{task.get('id')}",
                     daemon=True).start()
