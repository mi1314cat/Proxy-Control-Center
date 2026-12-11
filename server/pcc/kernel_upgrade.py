"""内核升级（备份 → 安装 → 重启 → 验证 → 成功 / 自动回退）。

用户原话：
  "我更新内核之后，它会自己去重启，尝试能否重启成功。成功就成功；**如果重启失败，
   应该有个回退，返回原本的内核版本**。可以做到吗？"

答案在内核侧：`kctl server upgrade` 已经把「备份 → 下载 → 校验 sha256 → 配置预检 →
原子替换 → 逐个重启 active 单元 → 每个都验证 → 失败自动回退并复核」做成一份状态机
（hysteria2-core，rev 13）。**PCC 这一层只做三件事，一行内核逻辑都不重写**：

  1. **能力闸门（如实降级）**：`kctl capabilities` 里声明了 `server.upgrade` 才可用。
     xray / mihomo / sing-box 的 kctl 目前没有这条命令 → 返回 `supported=false` +
     具体缺什么（见 `_MISSING[kernel]`），**绝不假装能升**。
  2. **预览（plan）**：透传 `kctl server upgrade --dry-run`，把「当前版本 / 目标版本 /
     会重启哪些单元 / 断流预估 / 能不能升」摊平给 UI 的二次确认弹窗。
  3. **执行（job）**：后台线程跑 `kctl server upgrade --progress-file <tmp>`，
     PCC 按 300ms 轮询那个进度文件显示"现在到哪一步"，跑完把内核返回的 doc
     **原样**交给前端（五态不重算、错误不吞）。

为什么不在这里自己下载/替换/重启：那是第二份升级实现，会跟内核的分叉（内核侧还知道
节点 yaml、端口跳跃、ECH、单元命名）。PCC 只调用，不实现。

五态（内核 `data.code`，PCC 只做颜色映射）：
  OK               升级成功
  NOOP             目标产物与当前二进制相同（同版本重装）→ 什么都没做、没重启
  PREFLIGHT_FAILED 下载/校验/预检/备份阶段失败 → **生产未动**
  ROLLED_BACK      重启/验证失败 → 已自动回退，单元复核回到升级前
  ROLLBACK_FAILED  回退也失败 → 要人工（内核给 manual_commands）
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any

from . import kernelcli, util

#: 支持内核升级的项目（判定不看项目名，看 kctl 有没有声明 `server.upgrade`；
#: 这张表只用于"不支持时该补什么"的说明，以及 UI 的默认期望）
PROJECTS = ("hysteria2", "xray", "mihomo", "sing-box")

#: kctl 能力名
CAP = "server.upgrade"

#: 五态 → (中文标签, tone, 一句话)。tone 是前端既有语义色：ok / warn / bad。
STATES: dict[str, tuple[str, str, str]] = {
    "OK": ("升级成功", "ok", "新版本已在跑，全部受影响单元 active 且端口在听"),
    "NOOP": ("已是目标版本", "ok", "目标产物与当前二进制 sha256 相同：没有下载、替换或重启"),
    "PREFLIGHT_FAILED": ("已中止（生产未动）", "bad",
                         "下载/校验/配置预检阶段失败，旧内核与所有单元原样未动"),
    "ROLLED_BACK": ("已自动回退", "warn",
                    "重启或验证失败 → 已换回旧二进制，单元复核回到升级前状态"),
    "ROLLBACK_FAILED": ("回滚失败：需要人工", "bad",
                        "自动回退未通过复核，按 manual_commands 手工救"),
}

#: 不支持的三个内核：**具体缺什么**（交付里必须写清楚，不能只说"不支持"）。
MISSING: dict[str, dict[str, Any]] = {
    "xray": {
        "reason": "xray 的 kctl.sh 没有 server.upgrade 能力（capabilities 里查不到这条命令）",
        "needs": [
            "上游 install.sh 只有『7) 安装/更新内核 → 1)』的交互式自更新（下载 latest 到固定路径），"
            "没有版本固定、没有 sha256 校验、没有备份与回滚",
            "要支持：kctl 需要一条等价 `server upgrade --to/--dry-run`，并且能枚举 xray 的单元"
            "（xray.service / xray@<name>.service）与配置路径（/usr/local/etc/xray/*.json）",
            "配置预检要用新二进制跑 `xray -test -config <cfg>`（xray 有这个只读自检动词，"
            "但『-test 通过 ≠ 字段生效』，见 docs 里 udpHop 的教训），失败即中止不换二进制",
            "回退需要备份旧二进制 + 记录单元状态 + 重启后 `is-active` 稳定 1.5s 才判成功",
        ],
    },
    "mihomo": {
        "reason": "mihomo 的 kctl.sh 没有 server.upgrade 能力",
        "needs": [
            "上游是 src/server.sh 的菜单式更新（4) 安装 / 内核管理），没有非交互入口、没有回滚",
            "要支持：kctl 要能解析 GitHub release 的 mihomo-linux-<arch> 产物与 asset digest，"
            "并枚举 mihomo 的单元（mihomo.service / mihomo@<name>.service）",
            "配置预检可用 `mihomo -t -d <dir> -f <cfg>`（mihomo 自带 -t 校验），失败即中止",
            "回退同样要二进制备份 + 单元状态复核",
        ],
    },
    "sing-box": {
        "reason": "sing-box 的 kctl.sh 没有 server.upgrade 能力",
        "needs": [
            "上游 sing-box.sh 是交互菜单；更新会换掉 /usr/bin/sing-box 但既不备份也不校验",
            "要支持：kctl 要能解析 SagerNet/sing-box 的 release 产物（sing-box-<ver>-linux-<arch>.tar.gz）"
            "与 digest，并枚举单元（sing-box.service / sing-box@<name>.service）",
            "配置预检用 `sing-box check -c <cfg>`（sing-box 自带 check 动词），失败即中止",
            "回退要二进制备份 + 单元状态复核；另外 sing-box 版本跨大版本常改配置字段，"
            "预检失败率更高，回退路径必须可靠",
        ],
    },
}

#: 内核 code → PCC HTTP 状态（与 api_hy2 的分档口径一致）
HTTP_STATUS = {
    "INVALID_ARGUMENT": 400,
    "UNSUPPORTED": 409,
    "NOT_FOUND": 404,
    "VERSION_NOT_FOUND": 404,
    "CONFLICT": 409,
    "PERMISSION_DENIED": 403,
    "PERMISSION": 403,
    "MISSING_DEPENDENCY": 503,
    "DEPENDENCY_MISSING": 503,
    "NETWORK_ERROR": 503,
    "TIMEOUT": 504,
    "PREFLIGHT_FAILED": 409,
    "ROLLED_BACK": 409,
    "ROLLBACK_FAILED": 500,
    "INTERNAL": 500,
}

#: job 的保留数量与终态保留时长（内存里，重启即清；历史在审计表里）
_KEEP_JOBS = 20
_KEEP_SECONDS = 3600.0

_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_job_seq = 0


# --------------------------------------------------------------------------- 能力闸门
def support(project: str) -> dict:
    """这个内核能不能在 PCC 里做「更新内核」——如实回答，不猜。

    `supported=true` 的唯一判据：本机找到 kctl.sh，且它的 `capabilities` 里
    `server.upgrade.supported` 为真。找不到 kctl / 命令不存在 → false + 具体缺什么。
    """
    project = (project or "").strip()
    if project not in PROJECTS:
        return {"project": project, "supported": False, "kctl": "",
                "reason": f"未知内核: {project or '(空)'}", "needs": []}
    kctl = kernelcli.find_kctl(project)
    if not kctl:
        return {"project": project, "supported": False, "kctl": "",
                "reason": f"本机没有 {project} 的 kctl.sh（PCC 的安装器会把发布版下发到安装根）；"
                          "没有 CLI 就没有升级这件事可透传",
                "needs": [MISSING.get(project, {}).get("reason", "")] if project in MISSING else []}
    caps = kernelcli.capabilities(project) or {}
    entry = ((caps.get("commands") or {}).get(CAP) or {})
    if entry.get("supported"):
        return {"project": project, "supported": True, "kctl": kctl,
                "reason": "", "needs": [],
                "since": entry.get("since"),
                "rollback": bool(entry.get("rollback", True)),
                "options": entry.get("options") or []}
    info = MISSING.get(project) or {}
    return {
        "project": project,
        "supported": False,
        "kctl": kctl,
        "reason": entry.get("reason") or info.get("reason")
                  or f"kctl.sh 存在（{kctl}）但没有声明 {CAP}：这份 kctl 太旧，"
                     "或者这个内核还没做升级能力",
        "needs": list(info.get("needs") or []),
        "kctl_rev": _kctl_rev(caps),
    }


def _kctl_rev(caps: dict) -> int | None:
    """kctl 的能力修订号 = capabilities 里最大的 since（与 kctldist 同一口径）。"""
    since = [v.get("since") for v in (caps.get("commands") or {}).values()
             if isinstance(v, dict) and isinstance(v.get("since"), int)]
    return max(since) if since else None


def require_supported(project: str) -> dict:
    """写端点用：不支持就抛 409（不是 500，也不是静默回退）。"""
    info = support(project)
    if info["supported"]:
        return info
    raise util.ApiError(409, "upgrade_unsupported", info.get("reason") or "内核升级不可用",
                        {"project": project, "kctl": info.get("kctl") or "",
                         "needs": info.get("needs") or []})


# --------------------------------------------------------------------------- 预览
def plan(project: str, *, to: str = "", allow_downgrade: bool = False,
         timeout: float = 120.0) -> dict:
    """只读预演：透传 `kctl server upgrade --dry-run`，不下载、不替换、不重启。

    失败（kctl 缺失 / 旧 kctl / 上游访问不到）**不抛错**：返回 `available=false` + 原因，
    让 UI 把按钮置灰并说清楚为什么 —— 与「体检」同一个口径。
    """
    info = support(project)
    base = {"project": project, "available": False, "supported": info["supported"],
            "kctl": info.get("kctl") or "", "reason": info.get("reason") or "",
            "needs": info.get("needs") or [], "dry_run": True,
            "from_version": "", "to_version": "", "upgradable": None,
            "units": [], "restart_units": [], "estimate": {}, "verify": {},
            "progress_hint": "", "kernel_code": "", "kernel_message": ""}
    if not info["supported"]:
        base["hint"] = "这个内核没有升级能力；needs 里写了要补什么才能支持"
        return base
    args = ["server", "upgrade", "--dry-run"]
    if to:
        args += ["--to", str(to)]
    if allow_downgrade:
        args.append("--allow-downgrade")
    try:
        doc = kernelcli.call(project, *args, timeout=timeout)
    except kernelcli.CliError as e:
        base.update({"reason": e.message or f"kctl 返回 {e.code}",
                     "kernel_code": str(e.code), "kernel_message": e.message or ""})
        return base
    data = doc.get("data") or {}
    units = data.get("units") or []
    est = data.get("estimate") or {}
    base.update({
        "available": True,
        "dry_run": True,
        "from_version": data.get("from_version") or "",
        "to_version": data.get("to_version") or "",
        "upgradable": data.get("upgradable"),
        "units": [_unit_row(u) for u in units],
        "restart_units": list(est.get("restart_units") or []),
        "estimate": est,
        "verify": data.get("verify") or {},
        "reason": data.get("reason") or "",
        "kernel_code": doc.get("code") or "",
        "kernel_message": doc.get("message") or "",
        "progress_hint": ("逐个单元串行重启，单节点断流 ≈%dms" % int(est.get("per_unit_ms") or 0)
                          if est else ""),
        "kctl_duration_ms": doc.get("_duration_ms"),
    })
    return base


def _unit_row(u: dict) -> dict:
    """单元行的稳定形状（前端直接画，不再猜字段）。"""
    return {
        "name": str(u.get("name") or u.get("unit") or ""),
        "unit": str(u.get("unit") or u.get("name") or ""),
        "node": str(u.get("node") or ""),
        "kind": str(u.get("kind") or ""),
        "state_before": str(u.get("state_before") or ""),
        "state_after": str(u.get("state_after") or ""),
        "left_untouched": bool(u.get("left_untouched")),
        "restarted": bool(u.get("restarted")),
        "restart_ms": u.get("restart_ms"),
        "verify_ok": u.get("verify_ok"),
        "port": u.get("port"),
        "port_listening": u.get("port_listening"),
        "rollback_restarted": bool(u.get("rollback_restarted")),
    }


# --------------------------------------------------------------------------- 执行
def start(project: str, *, to: str = "", allow_downgrade: bool = False,
          reinstall: bool = False, from_file: str = "", sha256: str = "",
          actor: str = "", ip: str = "", db=None, timeout: float = 1800.0) -> dict:
    """开一个升级任务（后台线程跑 kctl），立刻返回 job_id 给前端轮询。"""
    info = require_supported(project)
    if from_file:
        p = os.path.abspath(os.path.expanduser(from_file))
        if not os.path.isfile(p) or os.path.getsize(p) == 0:
            raise util.bad_request(f"--from-file 指向的文件不存在或为空: {from_file}")
        from_file = p
    args = ["server", "upgrade"]
    if to:
        args += ["--to", str(to)]
    if allow_downgrade:
        args.append("--allow-downgrade")
    if reinstall:
        args.append("--reinstall")
    if from_file:
        args += ["--from-file", from_file]
    if sha256:
        args += ["--sha256", sha256]

    job_id = _new_job_id()
    pf = os.path.join(tempfile.mkdtemp(prefix="pcc-upgrade-"), "progress.jsonl")
    job = {
        "id": job_id,
        "project": project,
        "state": "queued",
        "kernel_state": "",
        "label": "排队中",
        "tone": "warn",
        "stage": "queued",
        "pct": 0,
        "stages": [],
        "started_at": util.now(),
        "ended_at": None,
        "request": {"to": to or "latest", "allow_downgrade": bool(allow_downgrade),
                    "reinstall": bool(reinstall), "from_file": from_file, "sha256": sha256},
        "kctl": info.get("kctl") or "",
        "progress_file": pf,
        "result": None,
        "error": "",
        "message": "",
    }
    with _jobs_lock:
        _jobs[job_id] = job
        _prune_locked()
    _audit(db, actor, "kernel.upgrade.start",
           target=f"{project}/{job_id}", ip=ip,
           detail={"request": job["request"], "kctl": job["kctl"]})
    t = threading.Thread(target=_worker, args=(job, args, actor, ip, db, timeout),
                         name=f"kernel-upgrade-{job_id}", daemon=True)
    t.start()
    job["state"] = "running"
    print(f"[pcc] kernel upgrade job {job_id} started: {project} {' '.join(args)}", flush=True)
    return {"ok": True, "job_id": job_id, "project": project, "state": job["state"],
            "request": job["request"]}


def _worker(job: dict, args: list[str], actor: str, ip: str, db, timeout: float) -> None:
    """后台跑 kctl；成功/失败都把**内核原文**留在 job 里（不吞）。"""
    project = job["project"]
    full = list(args) + ["--progress-file", job["progress_file"]]
    # 终态**最后**才对外可见（见 finally 里的注释）：先在本地算出 final_state，
    # 审计落库之后才写回 job["state"]。
    final_state = "error"
    try:
        doc = kernelcli.call(project, *full, timeout=timeout)
        job["result"] = _result(doc)
        job["kernel_state"] = job["result"]["kernel_state"]
        label, tone, _why = STATES.get(job["kernel_state"],
                                       (job["kernel_state"] or "完成", "ok", ""))
        job["label"] = label
        job["tone"] = tone
        job["message"] = doc.get("message") or ""
        final_state = _state_of(job["kernel_state"])
    except kernelcli.CliError as e:
        # 失败**不吞**：code/message/data 全部留下，前端按 kctl_code 分档显示
        job["error"] = e.message or str(e.code)
        job["kernel_state"] = str(e.code)
        job["result"] = {
            "kernel_state": str(e.code),
            "label": _label_of_code(str(e.code)),
            "tone": _tone_of_code(str(e.code)),
            "data": e.detail if isinstance(e.detail, dict) else {},
            "message": e.message or "",
        }
        job["label"] = job["result"]["label"]
        job["tone"] = job["result"]["tone"]
        job["message"] = e.message or ""
        final_state = _state_of(str(e.code))
    except Exception as e:                     # noqa: BLE001 - 兜底也要如实记
        job["error"] = f"{type(e).__name__}: {e}"
        job["kernel_state"] = "INTERNAL"
        job["label"] = "失败"
        job["tone"] = "bad"
        final_state = "error"
    finally:
        job["ended_at"] = util.now()
        job["pct"] = 100
        job["stage"] = job["result"]["kernel_state"] if job["result"] else "error"
        _drain_progress(job)                   # 收尾再读一次，进度条走到 100
        # 审计**先落库**，终态**后**对外可见。理由：轮询方（Web 前端、测试）
        # 一看 job["state"] 是终态就会去查审计，而审计写库在同一个线程的下一步 ——
        # 顺序反了就会出现"终态有了、终态审计行还没有"的偶发失败（机器忙时必现）。
        _audit(db, actor, f"kernel.upgrade.{job['kernel_state'].lower() or 'unknown'}",
               target=f"{project}/{job['id']}",
               result=("ok" if final_state in ("succeeded", "noop") else "failed"),
               ip=ip,
               detail={"label": job["label"], "state": final_state,
                       "from_version": _safe_result(job, "from_version"),
                       "to_version": _safe_result(job, "to_version"),
                       "rolled_back": _safe_result(job, "rolled_back"),
                       "rollback_verified": _safe_result(job, "rollback_verified"),
                       "binary_backup": _safe_result(job, "binary_backup"),
                       "kernel_error": (_safe_result(job, "kernel_error") or "")[:400]})
        job["state"] = final_state             # 审计已落库 → 现在才允许外部看见终态
        print(f"[pcc] kernel upgrade job {job['id']} finished: {job['state']} "
              f"({job['kernel_state']})", flush=True)


def _safe_result(job: dict, key: str):
    data = ((job.get("result") or {}).get("data") or {})
    return data.get(key)


def _result(doc: dict) -> dict:
    """内核 doc → job.result（五态不重算：code 是内核说的）。"""
    data = doc.get("data") or {}
    code = str(doc.get("code") or data.get("code") or "OK")
    label, tone, _why = STATES.get(code, (code, "ok", ""))
    return {
        "kernel_state": code,
        "label": label,
        "tone": tone,
        "message": doc.get("message") or "",
        "data": _trim_data(data),
        "duration_ms": doc.get("_duration_ms"),
    }


def _trim_data(data: dict) -> dict:
    """给前端的 data：字段一个不少（前端要画三态），日志尾巴截断。"""
    out = dict(data or {})
    for key in ("log_tail", "errors", "manual_commands"):
        if isinstance(out.get(key), list):
            out[key] = [str(x)[:800] for x in out[key][:40]]
    if isinstance(out.get("kernel_error"), str):
        out["kernel_error"] = out["kernel_error"][:4000]
    out["units"] = [_unit_row(u) for u in (out.get("units") or []) if isinstance(u, dict)]
    out["per_node"] = [{
        "name": str(n.get("name") or ""),
        "file": str(n.get("file") or ""),
        "unit": str(n.get("unit") or ""),
        "preflight": str(n.get("preflight") or ""),
        "config_ok": n.get("config_ok"),
        "reason": str(n.get("reason") or ""),
        "listen_port": n.get("listen_port"),
        "log_tail": [str(x)[:400] for x in (n.get("log_tail") or [])][-8:],
    } for n in (out.get("per_node") or []) if isinstance(n, dict)]
    return out


def _state_of(kernel_state: str) -> str:
    """内核 code → job.state（前端只有这 8 个值要处理）。"""
    return {
        "OK": "succeeded",
        "NOOP": "noop",
        "PREFLIGHT_FAILED": "aborted",
        "ROLLED_BACK": "rolled_back",
        "ROLLBACK_FAILED": "rollback_failed",
    }.get(kernel_state, "error")


def _label_of_code(code: str) -> str:
    if code in STATES:                       # 五态：标签以 STATES 为准（不要另立一份）
        return STATES[code][0]
    return {
        "VERSION_NOT_FOUND": "目标版本不存在",
        "CONFLICT": "冲突（降级未授权 / 已有升级在跑 / 预检拒绝）",
        "NETWORK_ERROR": "查不到上游 release",
        "PERMISSION": "内核拒绝：需要 root",
        "PERMISSION_DENIED": "内核拒绝：需要 root",
        "MISSING_DEPENDENCY": "缺依赖（kctl / curl / systemctl）",
        "DEPENDENCY_MISSING": "缺依赖（kctl / curl / systemctl）",
        "TIMEOUT": "超时",
        "UNSUPPORTED": "不支持",
    }.get(code, code or "失败")


def _tone_of_code(code: str) -> str:
    if code in STATES:
        return STATES[code][1]
    return "bad"


# --------------------------------------------------------------------------- 查询
def history(project: str, *, limit: int = 20) -> dict:
    """内核的升级流水（`kctl server upgrade --status`）。

    PCC 自己不留升级历史（重启即清），**真源在内核**：每次尝试一行 JSONL。
    这里只读不写；内核没声明 --status 就如实返回 unsupported + 原因。
    """
    project = (project or "").strip()
    info = support(project)
    if not info.get("supported"):
        return {"project": project, "supported": False,
                "reason": info.get("reason") or "", "history": []}
    try:
        doc = kernelcli.call(project, "server", "upgrade", "--status", timeout=60)
    except kernelcli.CliError as e:
        return {"project": project, "supported": False,
                "reason": f"{e.code}: {e.message}", "history": []}
    except Exception as e:  # noqa: BLE001
        return {"project": project, "supported": False,
                "reason": f"{type(e).__name__}: {e}", "history": []}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    hist = data.get("history") or []
    return {"project": project, "supported": True,
            "current": data.get("current"),
            "last": data.get("last"),
            "journal": data.get("journal"),
            "history": hist[:max(1, min(int(limit or 20), 50))]}


def job(project: str, job_id: str) -> dict:
    """读一个 job 的当前状态（前端轮询这个；进度来自 kctl 的进度文件）。"""
    with _jobs_lock:
        j = _jobs.get(job_id)
        if j is None or j["project"] != project:
            raise util.not_found(f"升级任务不存在: {job_id}")
    if j["state"] in ("queued", "running"):
        _drain_progress(j)
    return _public(j)


def jobs(project: str = "") -> dict:
    with _jobs_lock:
        rows = [j for j in _jobs.values() if not project or j["project"] == project]
        rows.sort(key=lambda x: x["started_at"], reverse=True)
    return {"jobs": [_public(j) for j in rows[:_KEEP_JOBS]]}


def _public(j: dict) -> dict:
    """给前端的一份快照（不含临时文件路径）。"""
    data = ((j.get("result") or {}).get("data") or {})
    return {
        "id": j["id"],
        "project": j["project"],
        "state": j["state"],
        "kernel_state": j["kernel_state"],
        "label": j["label"],
        "tone": j["tone"],
        "stage": j["stage"],
        "pct": j["pct"],
        "stages": list(j["stages"]),
        "started_at": j["started_at"],
        "ended_at": j["ended_at"],
        "request": j["request"],
        "message": j["message"],
        "error": j["error"],
        "kctl": j["kctl"],
        "result": j.get("result"),
        # 三态要用的关键字段平铺一份，前端不必层层解包
        "from_version": data.get("from_version") or "",
        "to_version": data.get("to_version") or "",
        "rolled_back": bool(data.get("rolled_back")),
        "rollback_verified": bool(data.get("rollback_verified")),
        "binary_backup": data.get("binary_backup") or "",
        "kernel_error": data.get("kernel_error") or "",
        "manual_commands": data.get("manual_commands") or [],
        "units": data.get("units") or [],
        "per_node": data.get("per_node") or [],
        "dry_run": bool(data.get("dry_run")),
    }


def _drain_progress(j: dict) -> None:
    """读 kctl 写的进度 JSONL（stage/pct/detail），合并进 job。

    进度文件是内核侧 `--progress-file` 的产物：PCC **不解析 kctl 的 stdout**
    （stdout 只有最后一行 JSON），所以"执行中"这件事只能靠这个文件。
    """
    path = j.get("progress_file") or ""
    if not path or not os.path.isfile(path):
        return
    seen = {s.get("seq") for s in j["stages"]}
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for idx, line in enumerate(lines):
        line = line.strip()
        if not line or idx in seen:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        j["stages"].append({"seq": idx, "stage": str(ev.get("stage") or ""),
                            "pct": int(ev.get("pct") or 0),
                            "detail": str(ev.get("detail") or "")[:300],
                            "ts": ev.get("ts")})
        j["stage"] = str(ev.get("stage") or j["stage"])
        j["pct"] = max(int(j.get("pct") or 0), int(ev.get("pct") or 0))
        if j["state"] in ("queued", "running"):
            j["state"] = "running"
    if len(j["stages"]) > 60:
        j["stages"] = j["stages"][-60:]


def _new_job_id() -> str:
    global _job_seq
    with _jobs_lock:
        _job_seq += 1
        return util.new_id("upg", 10)


def _prune_locked() -> None:
    """只留最近 N 个 + 终态 1 小时内的（内存有界；历史看审计表）。"""
    now = time.time()
    done = [(jid, j) for jid, j in _jobs.items()
            if j["ended_at"] and now - float(j["ended_at"]) > _KEEP_SECONDS]
    for jid, _j in done:
        _jobs.pop(jid, None)
    if len(_jobs) > _KEEP_JOBS:
        keep = sorted(_jobs.values(), key=lambda x: x["started_at"], reverse=True)[:_KEEP_JOBS]
        keep_ids = {j["id"] for j in keep}
        for jid in list(_jobs):
            if jid not in keep_ids:
                _jobs.pop(jid, None)


def reset_jobs() -> None:
    """测试用：清空 job 表。"""
    with _jobs_lock:
        _jobs.clear()


def _audit(db, actor: str, action: str, *, target: str = "", result: str = "ok",
           ip: str = "", detail: dict | None = None) -> None:
    if db is None:
        return
    try:
        db.audit(actor or "", action, target=target, result=result, ip=ip,
                 detail=detail or {})
    except Exception:                          # noqa: BLE001 - 审计失败不能影响升级
        pass
