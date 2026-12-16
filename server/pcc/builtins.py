"""Agent builtins: the composite operations that need real logic.

Rule for this module: it may READ project state and may INVOKE the original
projects' own entrypoints, but it must never generate, edit or "fix" a proxy
configuration by itself. Anything configuration-shaped is delegated.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from . import proc, readers

BUILTINS: dict[str, callable] = {}


def builtin(name: str):
    def deco(fn):
        BUILTINS[name] = fn
        return fn
    return deco


def _role(params: dict) -> str:
    r = params.get("role") or params.get("_role") or "server"
    return r if r in ("server", "client") else "server"


def _project(params: dict) -> str:
    return str(params.get("project_id") or params.get("_project") or "")


def _backup_dirs() -> list[str]:
    """备份归档目录候选，按优先级排列。

    历史遗留：早期默认落在 `/var/lib/proxy-control-center-agent/backups`
    （常驻 Agent 时代的路径，已与 PCC 数据目录脱钩）。现在优先用 PCC 自己的
    数据目录，但**保留旧目录**，否则已存在的归档会读不到、恢复不了。
    """
    dirs: list[str] = []
    for env in ("PCC_BACKUP_DIR", "PCC_AGENT_BACKUP_DIR"):
        v = (os.environ.get(env) or "").strip()
        if v:
            dirs.append(v)
    data = (os.environ.get("PCC_DATA_DIR") or "").strip()
    if data:
        dirs.append(os.path.join(data, "backups"))
    dirs.append("/var/lib/proxy-control-center/backups")
    dirs.append("/var/lib/proxy-control-center-agent/backups")   # legacy
    # 去重口径必须是 realpath：两个候选目录可能是软链、相对路径或带 `..` 的
    # 不同写法，实际指向同一个目录（审核发现 D1）。只 normpath 的话，
    # list_backups 会把同一份归档列出两遍。保留**首次出现**的顺序。
    seen, out = set(), []
    for d in dirs:
        d = os.path.normpath(d)
        key = os.path.realpath(d)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def _backup_dir() -> str:
    """新归档写到第一个候选目录。"""
    return _backup_dirs()[0]


BACKUP_DIR = _backup_dir()


def list_backups(project_id: str = "", role: str = "") -> dict:
    """列出本机归档（只读）。路径不跨出候选目录。"""
    prefix = f"{project_id}-{role}-" if project_id and role else ""
    items = []
    for d in _backup_dirs():
        if not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d), reverse=True)
        except OSError:
            continue
        for name in names:
            if not name.endswith((".tar.gz", ".tgz")):
                continue
            if prefix and not name.startswith(prefix):
                continue
            full = os.path.join(d, name)
            if not os.path.isfile(full):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            meta = {}
            for meta_path in (full[:-7] + ".json", full.replace(".tgz", ".json")):
                if os.path.isfile(meta_path):
                    try:
                        with open(meta_path, "r", encoding="utf-8") as fh:
                            meta = json.load(fh) or {}
                    except Exception:
                        meta = {}
                    break
            items.append({
                "path": full,
                "name": name,
                "dir": d,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "created_at": (meta or {}).get("created_at") or (meta or {}).get("ts") or "",
                "paths": (meta or {}).get("paths") or [],
                "restorable": bool(meta),
            })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"backups": items, "dirs": _backup_dirs()}


# --------------------------------------------------------------------------- helpers
def _svc_unit(project_id: str, role: str, extra_name: str = "") -> str:
    """Resolve the systemd unit for a project/role from what actually exists."""
    table = {
        ("xray", "server"): ["xrayls.service", "xray.service"],
        ("xray", "client"): ["xray-client.service"],
        ("mihomo", "server"): ["mihomo.service"],
        ("mihomo", "client"): ["mihomo-client.service"],
        ("sing-box", "server"): ["sing-box.service"],
        ("sing-box", "client"): ["sb-client.service"],
        ("hysteria2", "server"): ["hysteria-server.service"],
        ("hysteria2", "client"): ["hysteria-client.service"],
        ("share-service", "server"): ["proxy-share-service.service"],
        # Argo（cloudflared 隧道）：单元名与 argo 自己的 `ARGO_UNIT` 默认值一致。
        # PCC 的启停走 kctl（tunnel.* 动作），这里只给 `system.diag` 之类的诊断用。
        ("argo", "server"): ["argo-tunnel.service"],
    }
    if project_id == "hysteria2" and extra_name:
        cand = f"hysteria-server@{extra_name}.service"
        if readers.systemd_exists(cand):
            return cand
    for unit in table.get((project_id, role), []):
        if readers.systemd_exists(unit):
            return unit
    return (table.get((project_id, role)) or [""])[0]


def _paths(project_id: str, role: str) -> dict:
    """Best-known install/config paths, derived from the live probes."""
    fn = readers.PROBES.get((project_id, role))
    if not fn:
        return {}
    rep = fn()
    return {"install_dir": rep.install_dir, "config_path": rep.config_path,
            "service": rep.service_name}


@builtin("inventory")
def _inventory(params, log_cb, progress_cb):
    progress_cb(10, "probing projects")
    data = readers.detect_all()
    progress_cb(80, "probing share service")
    try:
        data["shares"] = _read_shares(log_cb)
    except RuntimeError as e:
        # 分享服务挂了不能挡住整机巡检; 但要如实留下原因, 不能伪装成"0 条分享".
        log_cb("meta", f"share service unavailable: {e}")
        data["shares"] = []
        data["shares_error"] = str(e)
    progress_cb(100, "done")
    return data


@builtin("service.control")
def _service_control(params, log_cb, progress_cb):
    op = params.get("op") or ""
    if op not in ("start", "stop", "restart", "status", "enable", "disable"):
        raise RuntimeError(f"unsupported service operation '{op}'")
    unit = params.get("unit") or _svc_unit(_project(params), _role(params),
                                           params.get("name", ""))
    if not unit:
        raise RuntimeError("could not resolve a systemd unit for this project/role")
    if _project(params) == "xray" and _role(params) == "server" \
            and unit == "xray.service":
        # the legacy unit fails on this fleet; prefer the one that is active
        if readers.systemd_state("xrayls.service") == "active":
            unit = "xrayls.service"
    progress_cb(20, f"systemctl {op} {unit}")
    res = proc.run_stream(["systemctl", op, unit], log_cb, timeout=90)
    state = readers.systemd_state(unit)
    enabled = proc.capture(["systemctl", "is-enabled", unit], timeout=8)[1]
    return {"unit": unit, "op": op, "exit_code": res["exit_code"],
            "service_state": state, "enabled": enabled,
            "ok": res["exit_code"] == 0}


@builtin("service.status")
def _service_status(params, log_cb, progress_cb):
    unit = params.get("unit") or _svc_unit(_project(params), _role(params))
    if not unit:
        raise RuntimeError("no systemd unit resolved")
    code, out = proc.capture(["systemctl", "status", unit, "--no-pager", "--lines", "0"],
                             timeout=15)
    return {"unit": unit, "state": readers.systemd_state(unit), "output": out,
            "exit_code": code}


@builtin("logs")
def _logs(params, log_cb, progress_cb):
    unit = params.get("unit") or _svc_unit(_project(params), _role(params))
    lines = str(min(int(params.get("lines") or 200), 4000))
    if not unit:
        raise RuntimeError("no systemd unit resolved for logging")
    res = proc.run_stream(["journalctl", "-u", unit, "-n", lines, "--no-pager",
                           "--output", "short-iso"], log_cb, timeout=60)
    return {"unit": unit, "lines": lines, "exit_code": res["exit_code"]}


@builtin("config.validate")
def _config_validate(params, log_cb, progress_cb):
    pid = _project(params)
    role = _role(params)
    paths = _paths(pid, role)
    install_dir = paths.get("install_dir") or ""
    config_path = paths.get("config_path") or ""
    if not install_dir:
        raise RuntimeError(f"{pid} {role} does not appear to be installed")

    if pid == "sing-box":
        script = os.path.join(install_dir, "sing-box.sh")
        if os.path.isfile(script):
            res = proc.run_stream(["bash", script, "check"], log_cb, timeout=180,
                                  env_extra={"SB_ROOT": install_dir})
            ok = res["exit_code"] == 0
            return {"ok": ok, "exit_code": res["exit_code"], "method": "sing-box.sh check",
                    "detail": res["stdout_tail"][-5:]}
        binary = readers._sb_binary(install_dir)
        if not binary:
            raise RuntimeError("sing-box binary not found")
        cfg = os.path.join(install_dir, "config")
        argv = [binary, "check", "-D", install_dir]
        argv += ["-C", cfg] if os.path.isdir(cfg) else []
        res = proc.run_stream(argv, log_cb, timeout=180)
        return {"ok": res["exit_code"] == 0, "exit_code": res["exit_code"],
                "method": "sing-box check"}

    if pid == "mihomo":
        binary = readers._mihomo_binary(install_dir)
        if not binary:
            raise RuntimeError("mihomo binary not found")
        conf = os.path.join(install_dir, "conf")
        res = proc.run_stream([binary, "-t", "-d", conf], log_cb, timeout=180)
        return {"ok": res["exit_code"] == 0, "exit_code": res["exit_code"],
                "method": "mihomo -t -d"}

    if pid == "xray":
        binary = readers._xray_binary(install_dir)
        if not binary:
            raise RuntimeError("xray binary not found")
        if os.path.isdir(config_path):
            argv = [binary, "run", "-test", "-confdir", config_path]
        else:
            argv = [binary, "run", "-test", "-config", config_path]
        res = proc.run_stream(argv, log_cb, timeout=180)
        text = "\n".join(res["stdout_tail"])
        ok = "Configuration OK" in text or res["exit_code"] == 0
        return {"ok": ok, "exit_code": res["exit_code"],
                "method": "xray run -test -confdir" if os.path.isdir(config_path)
                else "xray run -test -config"}

    if pid == "hysteria2":
        # The original panel uses its own validator; the kernel has no check verb.
        # We do a structural sanity pass and say so honestly.
        nodes_dir = config_path or "/etc/hysteria"
        problems = []
        count = 0
        for fn in sorted(os.listdir(nodes_dir)):
            if not fn.endswith(".yaml"):
                continue
            path = os.path.join(nodes_dir, fn)
            text = readers._read(path)
            if "listen" not in text:
                problems.append(f"{fn}: no listen directive")
            count += 1
        log_cb("meta", f"structural check over {count} yaml file(s)")
        for p in problems:
            log_cb("stderr", p)
        return {"ok": not problems, "method": "structural (hysteria has no check verb)",
                "checked": count, "problems": problems}

    raise RuntimeError(f"no validation strategy for {pid}")


@builtin("config.backup")
def _config_backup(params, log_cb, progress_cb):
    pid = _project(params)
    role = _role(params)
    paths = _paths(pid, role)
    targets = [p for p in (paths.get("install_dir"), paths.get("config_path")) if p]
    # never archive the whole tree twice; drop nested duplicates
    targets = sorted(set(targets))
    keep = []
    for t in targets:
        if not any(t != other and t.startswith(other.rstrip("/") + "/") for other in targets):
            keep.append(t)
    if not keep:
        raise RuntimeError(f"nothing to back up for {pid} {role} (not installed?)")
    # 路径登记了但一个都不存在（典型：卸载到一半）时不能产出一个"空归档"
    # 假装备份成功 —— 那会让 requires_backup 的闸门形同虚设。
    existing = [t for t in keep if os.path.exists(t)]
    if not existing:
        raise RuntimeError(
            f"nothing to back up for {pid} {role} "
            f"(registered paths missing: {', '.join(keep)})")
    keep = existing
    os.makedirs(_backup_dir(), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(_backup_dir(), f"{pid}-{role}-{stamp}.tar.gz")
    log_cb("meta", f"archiving {', '.join(keep)}")
    progress_cb(20, "creating archive")
    size = 0
    try:
        with tarfile.open(out, "w:gz") as tf:
            for t in keep:
                if os.path.isdir(t):
                    tf.add(t, arcname=t.lstrip("/"))
                elif os.path.isfile(t):
                    tf.add(t, arcname=t.lstrip("/"))
        size = os.path.getsize(out)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"backup failed: {e}")
    meta = {"project_id": pid, "role": role, "paths": keep, "created_at": time.time(),
            "size": size, "host": socket.gethostname()}
    meta_path = out.replace(".tar.gz", ".json")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=1)
    progress_cb(100, "done")
    log_cb("meta", f"backup written: {out} ({size} bytes)")
    return {"path": out, "meta_path": meta_path, "size": size, "paths": keep}


@builtin("config.restore")
def _config_restore(params, log_cb, progress_cb):
    raw = params.get("path") or ""
    archive = os.path.realpath(raw) if raw else ""
    if not archive or not os.path.isfile(archive):
        raise RuntimeError("restore needs an existing archive path")
    # ★ 只允许恢复 PCC 自己产出的归档：解包目标是 `/` 且以 root 运行，
    #   放任任意 tar.gz 等于把"恢复"变成任意文件覆盖（审核发现的严重问题）。
    allowed = [os.path.realpath(d) for d in _backup_dirs()]
    if not any(archive == d or archive.startswith(d + os.sep) for d in allowed):
        raise RuntimeError(
            "restore only accepts archives created by PCC (under "
            + " / ".join(allowed) + "); refusing " + archive)
    if not archive.endswith((".tar.gz", ".tgz")):
        raise RuntimeError("only .tar.gz archives can be restored")
    meta_path = archive.replace(".tar.gz", ".json")
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
    except Exception:
        raise RuntimeError("backup metadata (.json) is missing; refusing an unverified restore")

    progress_cb(10, "snapshotting current state")
    safety = _config_backup({"project_id": _project(params),
                             "role": _role(params)}, log_cb, lambda *a: None)
    log_cb("meta", f"safety snapshot: {safety['path']}")

    for member in _tar_members(archive):
        if member.startswith("/") or ".." in member.split("/"):
            raise RuntimeError(f"archive contains an unsafe path: {member}")

    progress_cb(40, "extracting")
    res = proc.run_stream(["tar", "-xzpf", archive, "-C", "/"], log_cb, timeout=600)
    if res["exit_code"] != 0:
        raise RuntimeError(f"tar failed with exit {res['exit_code']}")
    progress_cb(100, "restored")
    return {"restored_from": archive, "safety_snapshot": safety["path"],
            "restored_paths": meta.get("paths", []),
            "note": "restart the project's service to apply the restored configuration"}


def _tar_members(archive: str) -> list[str]:
    with tarfile.open(archive, "r:gz") as tf:
        return [m.name for m in tf.getmembers()]


@builtin("system.diag")
def _system_diag(params, log_cb, progress_cb):
    out: dict = {"hostname": socket.gethostname(), "time": time.time()}
    progress_cb(10, "system")
    out["system"] = readers.system_info()
    progress_cb(40, "units")
    units = {}
    for (pid, role) in readers.PROBES:
        unit = _svc_unit(pid, role)
        if unit and readers.systemd_exists(unit):
            units[f"{pid}:{role}"] = {"unit": unit,
                                      "state": readers.systemd_state(unit)}
    out["services"] = units
    progress_cb(70, "agent environment")
    out["python"] = proc.capture(["python3", "-V"])[1]
    out["backup_dir"] = _backup_dir()
    out["disk_free"] = shutil.disk_usage("/").free
    progress_cb(100, "done")
    return out


# --------------------------------------------------------------------------- shares
def _share_env() -> dict:
    env = readers._env_file("/etc/proxy-share-service/env")
    data_dir = env.get("SHARE_DATA_DIR", "/var/lib/proxy-share-service")
    token_file = env.get("SHARE_ADMIN_TOKEN_FILE",
                         "/etc/proxy-share-service/admin.token")
    token = readers._read(token_file).strip()
    port = env.get("SHARE_PORT", "9443")
    # the runtime port file wins when the service had to avoid a busy port
    rt = readers._read("/run/proxy-share-service/port").strip()
    if rt.isdigit():
        port = rt
    return {"port": port, "token": token, "data_dir": data_dir}


def _share_call(method: str, path: str, body: dict | None = None, timeout: int = 20):
    env = _share_env()
    url = f"http://127.0.0.1:{env['port']}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {env['token']}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"raw": raw.decode("utf-8", "replace")[:400]}
        return e.code, payload
    except urllib.error.URLError as e:
        raise RuntimeError(f"share service unreachable on 127.0.0.1:{env['port']}: {e.reason}")


SHARE_PROVIDERS = ["xray", "mihomo", "sing-box", "hysteria2", "mihomo-all", "catmi"]


def _share_owner(provider: str, meta: dict) -> str:
    """一条分享记录的所有者（隔离键）。

    新记录显式写 ``meta.owner``：PCC 建的 = ``pcc``，内核建的 = 内核 id。
    旧记录的兼容推断必须和内核 share 脚本的判据**完全一致**，否则会出现
    "内核以为不是自己的、PCC 又以为是内核的"这种两边都不管/抢着管：
      * 旧内核记录一定有 tag/tags (mihomo/sing-box ``meta.tag``, xray ``meta.tags``);
      * 旧 PCC 记录 (v0.2.96 及以前) 没有 tag、没有 owner。
    """
    owner = str((meta or {}).get("owner") or "").strip()
    if owner:
        return owner
    tags = (meta or {}).get("tags")
    if (meta or {}).get("tag") or (isinstance(tags, list) and tags) or tags:
        return str(provider or "kernel")
    return "pcc"


def _share_node_id(meta: dict) -> str:
    """记录指向的节点名。旧 xray 的内核记录用 ``tags``，旧 PCC 记录用 ``node``."""
    meta = meta if isinstance(meta, dict) else {}
    node = meta.get("tag") or meta.get("node")
    if not node:
        tags = meta.get("tags")
        if isinstance(tags, list) and tags:
            node = tags[0]
        elif isinstance(tags, str):
            node = tags
    if not node:
        node = meta.get("name")
    return str(node or "")


def _read_shares(log_cb, owner: str | None = None) -> list[dict]:
    """Read every provider's shares. Providers are namespaced by design.

    服务不可用 / 不健康 / 任一 provider 拉取失败都**抛 RuntimeError**，不再
    吞成空列表 —— 否则上层 `/api/shares/live` 会把"服务挂了"显示成
    "0 条分享、service_ok=true"。可选 ``owner`` 用来只保留某个所有者的记录。
    """
    out: list[dict] = []
    env = _share_env()
    if not os.path.isfile("/etc/proxy-share-service/env") or not env.get("token"):
        raise RuntimeError("share service not installed on this host")
    code, health = _share_call("GET", "/api/v1/health", timeout=6)
    if code != 200:
        raise RuntimeError(f"share service health returned HTTP {code}")
    errors: list[str] = []
    for provider in SHARE_PROVIDERS:
        try:
            code, payload = _share_call("GET", f"/api/v1/shares?provider={provider}", timeout=15)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{provider}: {e}")
            log_cb("meta", f"provider {provider}: {e}")
            continue
        if code != 200:
            errors.append(f"{provider}: HTTP {code}")
            log_cb("meta", f"provider {provider}: HTTP {code}")
            continue
        shares = payload.get("shares") if isinstance(payload, dict) else None
        shares = shares if isinstance(shares, list) else []
        for s in shares:
            if not isinstance(s, dict):
                continue
            token = s.get("token") or ""
            meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
            this_owner = _share_owner(provider, meta)
            if owner and this_owner != owner:
                continue
            out.append({
                "share_id": token,
                "provider": provider,
                "project_id": provider,
                "owner": this_owner,
                "role": meta.get("role") or "",
                "node_id": _share_node_id(meta),
                "protocol": meta.get("kernel") or provider,
                "token_id": token,
                "url": f"/share/{token}",
                "sub_url": "",
                "state": "active" if s.get("enabled", True) else "disabled",
                "max_uses": s.get("max_uses"),
                "used_count": s.get("used_count"),
                "expires_at": s.get("expires_at"),
                "meta": meta, "type": s.get("type"),
                "created_at": s.get("created_at"), "last_used_at": s.get("last_used_at"),
            })
    if errors:
        raise RuntimeError("share service read failed: " + "; ".join(errors))
    log_cb("meta", f"share index: {len(out)} record(s) across {len(SHARE_PROVIDERS)} providers")
    return out


@builtin("share.list")
def _share_list(params, log_cb, progress_cb):
    progress_cb(20, "reading providers")
    shares = _read_shares(log_cb, owner=(params or {}).get("owner"))
    progress_cb(100, "done")
    return {"shares": shares, "count": len(shares)}


@builtin("share.manage")
def _share_manage(params, log_cb, progress_cb):
    op = params.get("op")
    token = params.get("share_id") or ""
    provider = params.get("provider") or ""
    owner_want = str(params.get("owner") or "").strip()
    if op not in ("disable", "enable", "revoke", "regenerate", "delete"):
        raise RuntimeError(f"unsupported share operation '{op}'")
    if not token:
        raise RuntimeError("share_id is required")
    if not provider:
        # find the provider that owns this token by scanning the index
        for cand in SHARE_PROVIDERS:
            code, payload = _share_call("GET", f"/api/v1/shares?provider={cand}")
            if code != 200:
                continue
            for s in (payload.get("shares") or []):
                if s.get("token") != token:
                    continue
                meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
                if owner_want and _share_owner(cand, meta) != owner_want:
                    continue
                provider = cand
                break
            if provider:
                break
        if not provider:
            raise RuntimeError("could not determine the provider for this share token")
    if owner_want:
        code, one = _share_call("GET", f"/api/v1/shares/{token}?provider={provider}")
        if code != 200:
            raise RuntimeError(f"cannot read the share record (HTTP {code})")
        meta = one.get("meta") if isinstance(one, dict) and isinstance(one.get("meta"), dict) else {}
        got_owner = _share_owner(provider, meta)
        if got_owner != owner_want:
            raise RuntimeError(
                f"share {token[:8]}.. belongs to {got_owner}, not {owner_want}")

    # 日志只写 token 前缀: task_logs 不是泄露凭据的地方.
    log_cb("meta", f"{op} share {token[:8]}.. (provider={provider})")
    if op in ("disable", "enable"):
        code, payload = _share_call("PUT", f"/api/v1/shares/{token}?provider={provider}",
                                    {"enabled": op == "enable"})
        return {"ok": code == 200, "status": code, "response": payload,
                "state": "disabled" if op == "disable" else "active"}
    if op == "delete":
        code, payload = _share_call("DELETE", f"/api/v1/shares/{token}?provider={provider}")
        return {"ok": code in (200, 204, 404), "status": code, "response": payload}
    if op == "revoke":
        code, payload = _share_call("PUT", f"/api/v1/shares/{token}?provider={provider}",
                                    {"enabled": False, "max_uses": 0})
        return {"ok": code == 200, "status": code, "response": payload, "state": "disabled"}
    # regenerate: 原子换 token (Share-Service rotate)。content 只存在于服务端,
    # 单条 GET 的 public_view 不给 content; 旧的"建新+删旧"不仅取不到内容, 还用
    # ttl=0 造出永久链接. rotate 原样保留 TTL / 次数 / used_count / meta.
    code, created = _share_call(
        "POST", f"/api/v1/shares/{token}/rotate?provider={provider}")
    if code != 200:
        raise RuntimeError(f"re-issue failed (HTTP {code}): {created}")
    new_token = created.get("token") or ""
    if not new_token:
        raise RuntimeError("re-issue failed: share service returned no new token")
    return {"ok": True, "old_token": token, "new_token": new_token,
            "url": f"/share/{new_token}",
            "note": "the old link stops working; update it where you published it"}


@builtin("share.create")
def _share_create(params, log_cb, progress_cb):
    provider = params.get("provider") or ""
    content = params.get("content") or ""
    if not provider or not content:
        raise RuntimeError("provider and content are required")
    try:
        ttl_hours = int(params.get("ttl") or 0)     # UI/CLI 传小时
        max_uses = int(params.get("max_uses") or 0)
    except (TypeError, ValueError):
        raise RuntimeError("ttl and max_uses must be integers") from None
    if ttl_hours <= 0 or max_uses <= 0:
        # 与 PCC 单节点/聚合/通道/HY2 接口同一口径: 分享链接无认证,
        # 永久/不限次 = 永久泄露节点凭据. 这里也拦住旧 CLI/manifest 的 0/0.
        raise RuntimeError(
            "refuse to create a permanent/unlimited share: ttl and max_uses must be > 0")
    meta = params.get("meta") or {}
    if not isinstance(meta, dict):
        raise RuntimeError("meta must be an object")
    meta = dict(meta)
    # PCC 建的分享必须带唯一 owner; 内核只动自己 owner 的记录.
    meta.setdefault("owner", "pcc")
    body = {
        "provider": provider,
        "type": params.get("type") or "node",
        "content": content,
        "content_encoding": "utf-8",
        "meta": meta,
        "ttl": ttl_hours * 3600,   # UI passes hours; API wants seconds
        "max_uses": max_uses,
    }
    # 内容类型是 Share-Service 的既有契约（yaml/json/plain）；没给就让它用默认值，
    # 不替调用方猜。
    content_type = str(params.get("content_type") or "").strip()
    if content_type:
        body["content_type"] = content_type
    log_cb("meta", f"creating share for provider={provider} type={body['type']}")
    code, payload = _share_call("POST", "/api/v1/shares", body)
    if code not in (200, 201):
        raise RuntimeError(f"share creation failed (HTTP {code}): {payload}")
    token = payload.get("token") or ""
    return {"ok": True, "token": token, "url": f"/share/{token}",
            "provider": provider, "response": payload}


@builtin("share.health")
def _share_health(params, log_cb, progress_cb):
    code, payload = _share_call("GET", "/api/v1/health", timeout=8)
    env = _share_env()
    return {"ok": code == 200, "status": code, "health": payload,
            "port": env["port"], "data_dir": env["data_dir"],
            "providers": SHARE_PROVIDERS}


# --------------------------------------------------------------------------- batch
@builtin("batch.generate")
def _batch_generate(params, log_cb, progress_cb):
    """调用各原项目自己的「全协议」脚本。参数由 Web UI 预先填好，这里只做映射。"""
    pid = _project(params)
    role = _role(params)
    p = _paths(pid, role)
    install_dir = p.get("install_dir") or ""
    if not install_dir:
        raise RuntimeError(f"{pid} 未安装（找不到安装目录）")
    _ensure_scripts(pid, log_cb)

    def env_get(key, default=None):
        v = params.get(key, default)
        if v is None:
            return default
        if isinstance(v, bool):
            return "1" if v else "0"
        return str(v)

    # ---------------- sing-box: SB_BATCH_* 环境变量族
    if pid == "sing-box":
        script = os.path.join(install_dir, "sing-box.sh")
        if not os.path.isfile(script):
            raise RuntimeError(f"找不到 {script}")
        env = {
            "SB_NONINTERACTIVE": "1",
            # 注意：这里绝不能设 SB_BATCH=1 —— 它会让菜单 read 只取默认值且不消费
            # 输入，实测导致"无效选项"后空转 32 次被强制退出。
            "SB_NO_RELOAD": "1",
            "SB_ROOT": install_dir,
            "SB_BATCH_PORT_START": env_get("port_start", "31000"),
            "SB_BATCH_PORT_END": env_get("port_end", "31100"),
            "SB_BATCH_TRANSPORT": env_get("transport", "ws"),
            "SB_BATCH_CERT": env_get("cert", "self"),
            "SB_LISTEN_ADDR": env_get("listen_addr", "::"),
        }
        if params.get("server_addr"):
            env["SB_SERVER_ADDR"] = str(params["server_addr"])
        if params.get("cdn_domain"):
            env["SB_BATCH_CDN_DOMAIN"] = str(params["cdn_domain"])
        log_cb("meta", "调用 sing-box 原项目 conf/batch.sh（非交互菜单路径）")
        res = proc.run_stream(["bash", script, "batch"], log_cb, timeout=3600,
                              env_extra=env, stdin_data="2\n0\n")
        progress_cb(85, "validating")
        check = proc.run_stream(["bash", script, "check"], log_cb, timeout=300,
                                env_extra={"SB_ROOT": install_dir})
        return {"ok": check["exit_code"] == 0,
                "generator_exit": res["exit_code"],
                "validate_exit": check["exit_code"],
                "note": "batch.sh 总是 exit 0，成功与否以 check 结果为准"}

    # ---------------- mihomo: all.sh --quick + ALL_* 环境变量族
    if pid == "mihomo":
        script = os.path.join(install_dir, "src", "conf", "all.sh")
        if not os.path.isfile(script):
            script = os.path.join(install_dir, "conf", "all.sh")
        if not os.path.isfile(script):
            raise RuntimeError("找不到 mihomo 的 all.sh（全协议生成脚本）")
        argv = ["bash", script, "--quick"]
        if env_get("cert_mode", "self") == "self":
            argv.append("--self-sign")
        if params.get("only"):
            argv += ["--only", str(params["only"])]
        if params.get("force"):
            argv.append("--force")
        env = {
            "SRV_ROOT": install_dir,
            "INSTALL_DIR": install_dir,
            "ALL_PORT_BASE": env_get("port_base", "29360"),
            "ALL_PORT_RANGE": env_get("port_range", "40"),
            "ALL_CERT_MODE": env_get("cert_mode", "self"),
            "ALL_ECH": env_get("ech", "0"),
            "ALL_VMESS": env_get("vmess", "1"),
            "ALL_MKCP": env_get("mkcp", "0"),
            "ALL_GEN_IDS": env_get("gen_ids", "1"),
            "NO_SHARE": env_get("no_share", "0"),
        }
        if params.get("reality_dest"):
            env["ALL_REALITY_DEST"] = str(params["reality_dest"])
        # all.sh:455 硬性要求 UUID；面板也是从 install_info.env 复用
        info = os.path.join(install_dir, "install_info.env")
        uuid_val = ""
        if os.path.isfile(info):
            m = re.search(r'^UUID=["\']?([^"\'\n]+)', readers._read(info), re.M)
            if m:
                uuid_val = m.group(1)
        if uuid_val:
            env["UUID"] = uuid_val
            log_cb("meta", "已复用 install_info.env 的 UUID")
        else:
            log_cb("meta", "! install_info.env 里没有 UUID，脚本可能报错")
        log_cb("meta", "调用 mihomo 原项目 src/conf/all.sh --quick")
        res = proc.run_stream(argv, log_cb, timeout=3600, env_extra=env)
        return {"ok": res["exit_code"] == 0, "generator_exit": res["exit_code"],
                "argv": argv}

    # ---------------- xray: conf/batch.sh --auto + X_BATCH_* 环境变量族
    if pid == "xray":
        script = os.path.join(install_dir, "conf", "batch.sh")
        if not os.path.isfile(script):
            script = os.path.join(project_cache_dir("xray"), "conf", "batch.sh")
        if not os.path.isfile(script):
            raise RuntimeError("找不到 xray 的 conf/batch.sh（全协议生成脚本）")
        env = {
            "X_BATCH": "1",
            "X_BATCH_NO_RELOAD": "1",
            "XRAY_BASE": install_dir,
            "X_BATCH_PORT_START": env_get("port_start", "30000"),
            "X_BATCH_PORT_END": env_get("port_end", "30100"),
            "X_BATCH_XHTTP": env_get("xhttp", "1"),
            "X_BATCH_RESET_PORTS": env_get("reset_ports", "0"),
        }
        if params.get("domain"):
            env["X_BATCH_DOMAIN"] = str(params["domain"])
        log_cb("meta", "调用 xray 原项目 conf/batch.sh --auto")
        res = proc.run_stream(["bash", script, "--auto"], log_cb, timeout=3600,
                              env_extra=env, cwd=os.path.dirname(script))
        return {"ok": res["exit_code"] == 0, "generator_exit": res["exit_code"]}

    raise RuntimeError(f"{pid} 没有可用的全协议生成策略（Hysteria2 只有一个协议，"
                       f"请用面板导出动作）")


# --------------------------------------------------------------------------- project source cache
def _ensure_scripts(project_id: str, log_cb) -> None:
    """全协议脚本来自原项目源码；缓存里没有就先同步一次（同样走原项目的 git 分发）。"""
    marker = os.path.join(project_cache_dir(project_id))
    if os.path.isdir(os.path.join(marker, ".git")):
        return
    log_cb("meta", f"{project_id}: 本地缺少原项目脚本，先同步一次源码")
    _project_sync({"project_id": project_id}, log_cb, lambda *a: None)


def projects_dir() -> str:
    """原项目源码缓存的**根目录**（下面按 project_id 分子目录）。

    本机执行时是控制中心的缓存目录；SSH / 远端 payload 执行时由环境变量指定。
    每次调用都重新读环境变量，避免模块导入后改 env 不生效。
    """
    return (os.environ.get("PCC_PROJECTS_DIR")
            or os.environ.get("PCC_LOCAL_SCRIPTS_BASE")
            or "/var/lib/proxy-control-center/projects")


def project_cache_dir(project_id: str) -> str:
    return os.path.join(projects_dir(), project_id)


def _manifest_for(project_id: str) -> dict:
    base = os.environ.get("PCC_MANIFESTS", "/opt/proxy-control-center/manifests")
    path = os.path.join(base, "projects", f"{project_id}.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


@builtin("project.sync")
def _project_sync(params, log_cb, progress_cb):
    """把原项目源码取到本机/远端的源码缓存（原项目自己的 git 分发，不复制进本项目）。"""
    pid = _project(params)
    if not pid:
        raise RuntimeError("project_id is required")
    manifest = _manifest_for(pid)
    repo = ((manifest.get("project") or {}).get("repository")
            or (manifest.get("repository") or ""))
    if not repo:
        raise RuntimeError(f"no repository recorded for {pid}")
    dest = project_cache_dir(pid)
    os.makedirs(projects_dir(), exist_ok=True)
    env = {"GIT_TERMINAL_PROMPT": "0"}
    if os.path.isdir(os.path.join(dest, ".git")):
        progress_cb(20, "fetching")
        res = proc.run_stream(["git", "-C", dest, "fetch", "--prune", "--tags", "origin"],
                              log_cb, timeout=300, env_extra=env)
        if res["exit_code"] != 0:
            raise RuntimeError(f"git fetch failed ({res['exit_code']})")
        head = _git(dest, ["rev-parse", "--abbrev-ref", "HEAD"]) or "main"
        remote = f"origin/{head}"
        if not _git(dest, ["rev-parse", "--verify", remote]):
            remote = "origin/main"
        proc.run_stream(["git", "-C", dest, "reset", "--hard", remote],
                        log_cb, timeout=120, env_extra=env)
    else:
        progress_cb(20, "cloning")
        if os.path.isdir(dest):
            shutil.rmtree(dest, ignore_errors=True)
        res = proc.run_stream(["git", "clone", "--depth", "1", repo, dest],
                              log_cb, timeout=600, env_extra=env)
        if res["exit_code"] != 0:
            raise RuntimeError(f"git clone failed ({res['exit_code']}) for {repo}")
    # git 克隆可能丢掉执行位；原项目脚本必须可执行（pty 直接 exec）
    import glob as _g
    fixed = 0
    for f in _g.glob(os.path.join(dest, "**", "*.sh"), recursive=True):
        try:
            if not os.access(f, os.X_OK):
                os.chmod(f, os.stat(f).st_mode | 0o111)
                fixed += 1
        except OSError:
            pass
    if fixed:
        log_cb("meta", f"已为 {fixed} 个脚本补上执行位")
    commit = _git(dest, ["rev-parse", "HEAD"])
    when = _git(dest, ["log", "-1", "--format=%ci"])
    progress_cb(100, "done")
    log_cb("meta", f"{pid} scripts at {commit} ({when})")
    return {"project_id": pid, "repository": repo, "path": dest,
            "commit": commit, "committed_at": when, "ok": True}


def _git(cwd: str, args: list[str]) -> str:
    code, out = proc.capture(["git", "-C", cwd, *args], timeout=30)
    return out.strip() if code == 0 else ""


@builtin("singbox.repair_install")
def _singbox_repair(params, log_cb, progress_cb):
    """补完 install.sh 因 $ARROW 缺陷跳过的步骤（不修改上游脚本）。"""
    paths = _paths("sing-box", "server")
    install_dir = paths.get("install_dir") or "/root/catmi/sing-box"
    if not os.path.isdir(install_dir):
        raise RuntimeError(f"sing-box server root not found: {install_dir}")
    results = {}
    progress_cb(10, "daemon-reload")
    results["daemon_reload"] = proc.run_stream(["systemctl", "daemon-reload"],
                                               log_cb, timeout=60)["exit_code"]
    script = os.path.join(install_dir, "sing-box.sh")
    if os.path.isfile(script):
        progress_cb(40, "base config")
        results["init"] = proc.run_stream(["bash", script, "init"], log_cb, timeout=300,
                                          env_extra={"SB_ROOT": install_dir})["exit_code"]
    progress_cb(60, "enable + start")
    results["enable"] = proc.run_stream(["systemctl", "enable", "sing-box.service"],
                                        log_cb, timeout=60)["exit_code"]
    results["start"] = proc.run_stream(["systemctl", "restart", "sing-box.service"],
                                       log_cb, timeout=120)["exit_code"]
    progress_cb(85, "validate")
    results["check"] = (proc.run_stream(["bash", script, "check"], log_cb, timeout=300,
                                        env_extra={"SB_ROOT": install_dir})["exit_code"]
                        if os.path.isfile(script) else None)
    progress_cb(100, "done")
    state = readers.systemd_state("sing-box.service")
    results["service_state"] = state
    results["ok"] = state == "active" and results.get("check") in (0, None)
    return results


@builtin("system.ping")
def _ping(params, log_cb, progress_cb):
    env = readers.system_info()
    progress_cb(100, "pong")
    return {"ok": True, "hostname": socket.gethostname(), "agent_time": time.time(),
            "os": env.get("os"), "arch": env.get("arch"),
            "uptime": (env.get("metrics") or {}).get("uptime")}


# --------------------------------------------------------------------------- 客户端配置包
# 只打包原项目已经产出的客户端产物；不解析、不重写、不重新生成配置。
BUNDLE_KERNELS = ["xray", "mihomo", "sing-box", "hysteria2"]

APPLY_HINT = {
    "xray": "xbd import-file {file}   # 然后 xbd apply",
    "mihomo": "客户端订阅更新（client.sh 的订阅入口），或把 yaml 片段并入 conf",
    "sing-box": "sb-client → 订阅管理 / 添加节点（分享链接·YAML 片段）",
    "hysteria2": "hy2 客户端面板 → 节点管理 → 导入 URI",
}


def _glob_sorted(pattern: str) -> list[str]:
    import glob as _g
    return sorted(p for p in _g.glob(pattern) if os.path.isfile(p))


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


@builtin("bundle.build")
def _bundle_build(params, log_cb, progress_cb):
    """按内核收集客户端产物，拼成一个可一次性下发的包。"""
    raw = params.get("kernels") or ""
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    want = [k for k in (raw or BUNDLE_KERNELS) if k in BUNDLE_KERNELS]
    if not want:
        want = list(BUNDLE_KERNELS)
    out: dict = {}
    skipped: dict = {}
    progress_cb(5, "collecting client artifacts")

    # ---------------- xray: out/*share*.txt（URI 列表）
    if "xray" in want:
        d = _paths("xray", "server").get("install_dir") or ""
        files = []
        if d:
            files += _glob_sorted(os.path.join(d, "out", "*share*.txt"))
            files += _glob_sorted(os.path.join(d, "out", "share", "*.txt"))
        uris, seen = [], set()
        for f in files:
            for line in _read_text(f).splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "://" not in line or line in seen:
                    continue
                if line.startswith("hysteria2://"):
                    continue      # 属于 Hysteria2 内核的产物，不混进 Xray 桶
                seen.add(line)
                uris.append(line)
        if uris:
            out["xray"] = {"format": "uri-list", "content": "\n".join(uris),
                           "count": len(uris),
                           "sources": [os.path.basename(f) for f in files],
                           "apply_hint": APPLY_HINT["xray"]}
            log_cb("meta", f"xray: {len(uris)} URI(s) from {len(files)} file(s)")
        else:
            skipped["xray"] = f"no share artifacts under {d}/out"

    # ---------------- mihomo: out/*_subscribe.yaml（proxies 片段）
    if "mihomo" in want:
        d = _paths("mihomo", "server").get("install_dir") or ""
        files = _glob_sorted(os.path.join(d, "out", "*_subscribe.yaml")) if d else []
        entries: list[str] = []
        used = []
        for f in files:
            lines = _read_text(f).splitlines()
            first = next((l.strip() for l in lines
                          if l.strip() and not l.strip().startswith("#")), "")
            if not first.startswith("proxies:"):
                continue
            used.append(f)
            started = False
            for l in lines:
                st = l.strip()
                if st.startswith("proxies:"):
                    started = True
                    continue
                if not started or not st or st.startswith("#"):
                    continue
                entries.append(l.rstrip())
        if entries:
            n_entries = sum(1 for e in entries if e.strip().startswith("- "))
            out["mihomo"] = {"format": "mihomo-proxies-yaml",
                             "content": "proxies:\n" + "\n".join(entries) + "\n",
                             "count": n_entries or len(entries),
                             "sources": [os.path.basename(f) for f in used],
                             "apply_hint": APPLY_HINT["mihomo"]}
            log_cb("meta", f"mihomo: {n_entries} entr(ies) from {len(used)} file(s)")
        else:
            skipped["mihomo"] = f"no *_subscribe.yaml proxies fragment under {d}/out"

    # ---------------- sing-box: out/sb_client-all.json
    if "sing-box" in want:
        d = _paths("sing-box", "server").get("install_dir") or ""
        all_json = os.path.join(d, "out", "sb_client-all.json") if d else ""
        content, src, n = "", "", 0
        if all_json and os.path.isfile(all_json):
            content = _read_text(all_json)
            src = "sb_client-all.json"
            try:
                n = len((json.loads(content) or {}).get("outbounds") or [])
            except Exception:
                n = 0
        else:
            files = _glob_sorted(os.path.join(d, "out", "sb_client-*.json")) if d else []
            merged, seen_tags = [], set()
            for f in files:
                if os.path.basename(f) == "sb_client-all.json":
                    continue
                try:
                    data = json.loads(_read_text(f))
                except Exception:
                    continue
                for ob in (data.get("outbounds") or []):
                    tag = str(ob.get("tag") or "")
                    if tag and tag in seen_tags:
                        continue
                    if tag:
                        seen_tags.add(tag)
                    merged.append(ob)
            if merged:
                content = json.dumps({"outbounds": merged}, ensure_ascii=False, indent=2)
                src = f"merged {len(files)} sb_client-*.json"
                n = len(merged)
        if content and n:
            out["sing-box"] = {"format": "sing-box-client-json", "content": content,
                               "count": n, "sources": [src],
                               "apply_hint": APPLY_HINT["sing-box"]}
            log_cb("meta", f"sing-box: {n} outbound(s) from {src}")
        else:
            skipped["sing-box"] = f"no sb_client artifact under {d}/out"

    # ---------------- hysteria2: nodes/<name>/share.txt
    if "hysteria2" in want:
        uris, files, seen = [], [], set()
        for b in ("/root/catmi/hy2", "/root/catmi/hy2_client"):
            for f in _glob_sorted(os.path.join(b, "nodes", "*", "share.txt")):
                files.append(f)
                for line in _read_text(f).splitlines():
                    line = line.strip()
                    if line.startswith("hysteria2://") and line not in seen:
                        seen.add(line)
                        uris.append(line)
        if not uris:
            for f in _glob_sorted("/root/catmi/xray/out/hy2_share-*.txt"):
                files.append(f)
                for line in _read_text(f).splitlines():
                    line = line.strip()
                    if line.startswith("hysteria2://") and line not in seen:
                        seen.add(line)
                        uris.append(line)
        if uris:
            out["hysteria2"] = {"format": "uri-list", "content": "\n".join(uris),
                                "count": len(uris),
                                "sources": [os.path.basename(f) for f in files][:8],
                                "apply_hint": APPLY_HINT["hysteria2"]}
            log_cb("meta", f"hysteria2: {len(uris)} URI(s)")
        else:
            skipped["hysteria2"] = "no hysteria2 share.txt / hy2_share artifact found"

    for k, why in skipped.items():
        log_cb("meta", f"skip {k}: {why}")
    if not out:
        raise RuntimeError("没有找到任何内核的客户端产物；请先在各内核服务端生成客户端配置"
                           f"（跳过原因: {skipped}）")

    progress_cb(90, "sealing bundle")
    bundle = {
        "bundle_id": "b_" + os.urandom(6).hex(),
        "built_at": time.time(),
        "host": socket.gethostname(),
        "kernels": out,
        "skipped": skipped,
        "note": "内容来自各原项目已生成的客户端产物，控制中心只做打包与一次性下发。",
    }
    progress_cb(100, "done")
    return {"ok": True, "bundle": bundle, "kernels": sorted(out.keys()),
            "skipped": skipped}


# --------------------------------------------------------------------------- Xray 预置档位（面板菜单 14）
@builtin("xray.preset_batch")
def _xray_preset_batch(params, log_cb, progress_cb):
    """完整复刻面板「服务端 → 添加节点 → 预置批量生成」的调用链：

    ① 推荐全协议：specs = tools/preset_batch.sh --recommended（core+cdn，自动展开）
    ② 手动 spec：直接传
    ③ 基础档：conf/batch.sh --auto（4 个最高配置协议）
    域名与 REALITY 密钥按面板的做法从 install_info.env 复用。
    """
    p = _paths("xray", "server")
    install_dir = p.get("install_dir") or ""
    if not install_dir:
        raise RuntimeError("xray 服务端未安装")
    _ensure_scripts("xray", log_cb)
    cache = project_cache_dir("xray")
    tools = os.path.join(cache, "tools", "preset_batch.sh")
    if not os.path.isfile(tools):
        raise RuntimeError(f"找不到 {tools}（原项目的预置脚本）")

    env = {
        "X_BATCH": "1",
        "X_BATCH_NO_RELOAD": "1",
        "XRAY_BASE": install_dir,
    }
    # 域名（面板就是 export X_BATCH_DOMAIN）
    if params.get("domain"):
        env["X_BATCH_DOMAIN"] = str(params["domain"])
    if params.get("port_start"):
        env["X_BATCH_PORT_START"] = str(params["port_start"])
    if params.get("port_end"):
        env["X_BATCH_PORT_END"] = str(params["port_end"])
    # REALITY 密钥复用（面板同样从 install_info.env 读）
    info = os.path.join(install_dir, "install_info.env")
    if os.path.isfile(info):
        txt = readers._read(info)
        for key, name in (("PRIVATE_KEY", "X_BATCH_REALITY_PRIVATE_KEY"),
                          ("PUBLIC_KEY", "X_BATCH_REALITY_PUBLIC_KEY"),
                          ("short_id", "X_BATCH_REALITY_SHORT_ID")):
            m = re.search(rf'^{key}=["\']?([^"\'\n]+)', txt, re.M)
            if m:
                env[name] = m.group(1)
        log_cb("meta", "已复用 install_info.env 里的 REALITY 密钥/短 ID")

    tier = params.get("tier") or "recommended"

    # ---- ③ 基础档 = batch.sh
    if tier == "base":
        script = os.path.join(cache, "conf", "batch.sh")
        if not os.path.isfile(script):
            raise RuntimeError("找不到 conf/batch.sh")
        log_cb("meta", "基础档：conf/batch.sh --auto（4 个最高配置协议）")
        res = proc.run_stream(["bash", script, "--auto"], log_cb, timeout=3600,
                              env_extra=env, cwd=os.path.dirname(script))
        return {"ok": res["exit_code"] == 0, "tier": "base",
                "generator_exit": res["exit_code"]}

    # ---- ①② 预置档位
    if tier == "custom":
        specs = str(params.get("specs") or "").strip()
        if not specs:
            raise RuntimeError("自定义档位需要填写 spec，例如 vless:1 trojan:2:nginx")
    else:
        progress_cb(15, "展开推荐档位")
        code, out = proc.capture(["bash", tools, "--recommended"], timeout=60)
        if code != 0 or not out.strip():
            raise RuntimeError(f"推荐档展开失败（exit={code}）")
        specs = out.strip().splitlines()[-1].strip()
        log_cb("meta", f"推荐档展开: {specs}")

    argv = ["bash", tools] + [s for s in specs.split() if s]
    log_cb("meta", f"调用 tools/preset_batch.sh {specs}")
    progress_cb(40, "生成中")
    res = proc.run_stream(argv, log_cb, timeout=3600, env_extra=env)
    progress_cb(100, "done")
    return {"ok": res["exit_code"] == 0, "tier": tier, "specs": specs,
            "generator_exit": res["exit_code"]}


@builtin("core.uninstall")
def _core_uninstall(params, log_cb, progress_cb):
    """内核卸载编排（备份 → 内核自己的卸载入口 → 显式残留清理 → 验证）。

    实现放在 `pcc/uninstall.py`：这里只做惰性导入，避免 builtins 与 uninstall
    在模块加载期互相 import（远端 payload 会把两个文件一起送过去）。
    """
    from .uninstall import run as _run_uninstall
    return _run_uninstall(params, log_cb, progress_cb)


@builtin("core.sync_vendor")
def _core_sync_vendor(params, log_cb, progress_cb):
    """「同步内核发布版」：把内核仓库的 `kctl.sh`（+ argo 整棵树）刷新进 `vendor/`。

    为什么是 builtin 而不是 shell 出去跑 `scripts/sync_vendor_kctl.sh`：面板点的是
    **一个动作**，回执必须是结构化的（每核 旧 commit → 新 commit / 字节数 / 是否变化），
    还要把"内核仓库脏 → 拒绝"逐行说清。脚本只会打印给人看，`--json` 也没有。
    所以同一套逻辑在 `pcc/vendor_sync.py` 里用 Python 重写了一遍（同一组 git 命令、
    同一份 sources.json 字段、同一条"脏仓库整批拒绝"的规矩）。

    `project_id` 只是动作挂在哪个内核上（五个 manifest 各有一条），同步本身是**全量**
    的：四内核 + argo 一起对齐，否则会出现"只同步了一个、其余还在旧版"的半成品。
    """
    from . import vendor_sync
    pid = _project(params)
    dry_run = bool(params.get("dry_run"))
    if pid:
        log_cb("meta", f"触发自内核 {pid}：同步一律按全量对齐（四内核 + argo），"
                       f"避免只刷一半")
    result = vendor_sync.sync(dry_run=dry_run, log_cb=log_cb, progress_cb=progress_cb)
    log_cb("meta", result.get("summary") or "")
    if not result.get("ok"):
        # 拒绝是**结论**不是异常：把原因原样交给任务日志（不伪造成功）
        reasons = "；".join(f"{r.get('kernel')} {r.get('reason')}"
                           for r in (result.get("refusals") or []))
        raise RuntimeError(result.get("summary") or reasons or "同步被拒绝")
    return result


# ---------------------------------------------------------------- 用量读数开关
@builtin("stats.enable")
def _stats_enable(params, log_cb, progress_cb):
    """打开内核自己的用量读数端点（`kctl server stats enable --json`）。

    为什么是一个"动作"而不是 PCC 自己写配置：配置的真源在内核（xray 要写 api/stats 片段、
    hy2 要写 trafficStats、sing-box 要写 experimental.clash_api）。PCC 只发这一条命令，
    写什么、绑哪个回环端口、失败怎么回滚，全由内核自己决定 —— 这也是"能力表不许撒谎"
    的同一条原则：内核做不到就报错，PCC 不伪造成功。
    """
    return _stats_toggle(params, log_cb, progress_cb, "enable")


@builtin("stats.disable")
def _stats_disable(params, log_cb, progress_cb):
    """关掉用量读数端点（幂等；只删内核自己写的那一段/那个文件）。"""
    return _stats_toggle(params, log_cb, progress_cb, "disable")


def _stats_toggle(params, log_cb, progress_cb, verb: str):
    from . import kernelcli
    pid = _project(params)
    if not pid:
        raise RuntimeError("缺少 project_id")
    args = ["server", "stats", verb]
    log_cb("meta", "$ kctl.sh " + " ".join(args) + " --json")
    progress_cb(20)
    try:
        doc = kernelcli.call(pid, *args, timeout=180)
    except kernelcli.CliError as exc:
        # 内核没这个命令 / 缺依赖 → 如实报，不假装成功
        raise RuntimeError(f"内核拒绝（{exc.code}）：{exc.message}") from None
    log_cb("stdout", json.dumps(doc, ensure_ascii=False, default=str))
    progress_cb(100)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    if not doc.get("ok", True):
        raise RuntimeError(doc.get("message") or f"内核拒绝 stats {verb}")
    log_cb("meta", f"stats {verb} 完成：enabled={data.get('enabled')} "
                   f"endpoint={data.get('endpoint')} 粒度={data.get('granularity')}")
    return {"exit_code": 0, "verb": verb,
            "enabled": data.get("enabled"), "endpoint": data.get("endpoint"),
            "granularity": data.get("granularity"), "format": data.get("format")}


# ---------------------------------------------------------------- 无终端建/删节点
@builtin("node.create.machine")
def _node_create_machine(params, log_cb, progress_cb):
    """无终端建节点：直接调内核的 `kctl server node create --json`。

    为什么要有它：内核已经把非交互建节点做出来了（mihomo / xray / sing-box），
    但 manifest 里的 `node.create` 仍是 pty（交互菜单）。用户要的是"在外面就能做完"，
    所以另给一个**机器动作**，交互菜单作为逃生门保留、不删。
    """
    from . import kernelcli
    pid = _project(params)
    proto = str(params.get("proto") or "").strip()
    port = params.get("port")
    domain = str(params.get("domain") or "").strip()
    if not proto:
        raise RuntimeError("参数 proto 必填（例如 mihomo: vless-ws / reality；xray: vless）")
    # 派发前的文件/能力自检**不在这里做**（审计 P0-1 的判定统一收在两处）：
    #   * 任务队列派发：`api_tasks` 用 `preflight.check(probe=True)` 拦（409 不建任务）；
    #   * 建节点计划：`node_run.plan()` 用 `machine_gate_reason()` 拦。
    # 本函数是执行体（任务已经建好），再起一次 kctl 只会重复调用、还会让
    # 只实现 remove 的测试桩 kctl 挂掉。
    args = ["server", "node", "create", "--proto", proto]
    if port not in (None, ""):
        try:
            pnum = int(port)
        except Exception:  # noqa: BLE001
            raise RuntimeError(f"端口必须是数字: {port!r}") from None
        if not (1024 <= pnum <= 65535):
            raise RuntimeError("端口必须在 1024-65535")
        args += ["--port", str(pnum)]
    if domain:
        args += ["--domain", domain]
    log_cb("meta", "$ kctl.sh " + " ".join(args) + " --json")
    progress_cb(20)
    doc = kernelcli.call(pid, *args, timeout=300)
    log_cb("stdout", json.dumps(doc, ensure_ascii=False, default=str))
    progress_cb(100)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    node = data.get("node") or "?"
    if not doc.get("ok"):
        raise RuntimeError(doc.get("message") or "内核拒绝创建节点")
    log_cb("meta", f"已创建节点 {node}（端口 {data.get('port')}）")
    return {"exit_code": 0, "node": node, "port": data.get("port"),
            "config": data.get("config")}


@builtin("node.delete.machine")
def _node_delete_machine(params, log_cb, progress_cb):
    """无终端删节点：`kctl server node remove --name <tag>`（内核没声明就如实拒绝）。

    名字口径（RN 2026-12-10，最终验证 B3，P0）：正常派发由
    `api_system._dispatch_node_delete` 用 `nodename.dispatch_name` 归一化好再入队，
    所以这里的 `name` 通常已经是 tag。但**存量任务**（修好之前入队的）参数里可能
    还是 xray 的片段文件名（`x-….json`），运行时内核会回「没有这个节点」。
    兜底：只在这一种错误上，换一次写法（去扩展名 ⇄ 加扩展名）再试**一次**；
    换完还失败就如实报错，绝不循环重试。
    """
    from . import kernelcli, nodename
    pid = _project(params)
    name = str(params.get("name") or "").strip()
    if not name:
        raise RuntimeError("参数 name 必填（片段名/listener 名）")
    try:
        spec = kernelcli.command_spec(pid, "server.node.remove")
    except Exception:  # noqa: BLE001
        spec = {}
    if not spec.get("supported"):
        raise RuntimeError(
            "这套内核没有提供「非交互删节点」的入口，只能在原生菜单里删"
            + (f"（内核说明：{spec.get('reason')}）" if spec.get("reason") else ""))
    # 派发前自检已在上游完成（审计 P0-1：`api_tasks` 的 409 / `api_system` 的
    # `_dispatch_node_delete` 都在建任务前跑 `preflight.check`）。这里是执行体，
    # 不再重复跑 kctl —— 否则存量任务/其它调用方会多一次子进程与失败面。

    def _remove(attempt_name: str) -> dict:
        log_cb("meta", f"$ kctl.sh server node remove --name {attempt_name} --json")
        doc = kernelcli.call(pid, "server", "node", "remove",
                             "--name", attempt_name, timeout=300)
        log_cb("stdout", json.dumps(doc, ensure_ascii=False, default=str))
        return doc

    progress_cb(20)
    try:
        doc = _remove(name)
    except kernelcli.CliError as exc:
        alt = nodename.retry_variant(name, pid)
        if "没有这个节点" not in str(exc) or not alt or alt == name:
            raise
        # 只换一次：tag ⇄ 片段文件名。日志里写清"为什么换、换成什么"。
        log_cb("meta", f"内核回「没有这个节点: {name}」——换成 {alt!r} 再试一次"
                       f"（只重试这一次）")
        progress_cb(35, "换写法重试")
        doc = _remove(alt)
        name = alt
    progress_cb(100)
    if not doc.get("ok"):
        msg = str(doc.get("message") or "内核拒绝删除")
        raise RuntimeError(msg + _remove_failure_hint(pid, name, msg))
    return {"exit_code": 0, "name": name, "data": doc.get("data")}


#: mihomo 的 kctl 把片段名 `-NN` 里的编号**带前导零**交给面板脚本（`idx="08"`），
#: 而面板里是 `printf "%02d" 08` —— bash 把 `08` 当非法八进制，算出的文件名是
#: `vless-00.yaml`，于是"编号不存在"、删除根本没发生（面板仍退出 0）。
#: RN 2026-12-11 现场实证（清理 +17 测试节点时）：
#:   * `kctl.sh server node remove --name "🇺🇸 M-VLESS08-CDN-WS"` → INTERNAL
#:     「删除未生效: vless-08.yaml 仍在（面板退出码 0）」；
#:   * 同一台机 `printf '3\n8\n\n0\n' | bash src/conf/VLESS.sh`（编号写 8）→ 删成功。
#: vendor/kctl 是原样复制的发布产物（`scripts/sync_vendor_kctl.sh`），不在本仓改；
#: 这里只把失败翻成**可执行**的指引，别让用户对着 INTERNAL 发呆。
#: 片段前缀 → 单协议面板脚本名（与 vendor/kctl/mihomo/kctl.sh `_m_node_del_script` 同源）。
_MIHOMO_PANEL_SCRIPT = {
    "reality": "Reality.sh", "trojan": "Trojan.sh", "vless": "VLESS.sh",
    "hysteria2": "hysteria2.sh", "tuicv5": "TUIC.sh", "anytls": "AnyTLS.sh",
    "snell": "Snell.sh", "mieru": "Mieru.sh", "sudoku": "Sudoku.sh",
}
_NN_RE = re.compile(r"^(.*?)-([0-9]{2})$")


def _remove_failure_hint(pid: str, name: str, msg: str) -> str:
    """删节点失败的补充指引（只在**能确定**原因时追加，不改变失败结论）。

    命中条件（缺一不可）：mihomo + 内核说"删除未生效/编号不存在" + 片段编号带
    前导零且含 8/9（bash 的八进制只认 0-7，所以只有这类编号会炸；`-01`…`-07`、
    `-10`… 都正常）。
    """
    text = str(msg or "")
    if pid != "mihomo":
        return ""
    if "删除未生效" not in text and "编号不存在" not in text:
        return ""
    base = os.path.splitext(os.path.basename(str(name or "")))[0]
    hit = _NN_RE.match(base)
    if not hit:
        return ""
    proto, num = hit.group(1), hit.group(2)
    if not num.startswith("0") or not any(ch in "89" for ch in num):
        return ""
    script = _MIHOMO_PANEL_SCRIPT.get(proto)
    if not script:
        return ""
    plain = str(int(num))
    return (f"；已知原因：该片段编号带前导零（{num}），vendor/kctl 把 idx 原样交给"
            f"面板脚本，bash 的 printf 按八进制解析失败（{num} 含 8/9，非法八进制），"
            f"删除没有执行。临时办法：在原生面板里删同一项——`cd /root/catmi/mihomo && "
            f"printf '3\\n{plain}\\n\\n0\\n' | SRV_ROOT=/root/catmi/mihomo "
            f"bash src/conf/{script}`（编号写 {plain}，不要写 {num}）")


if __name__ == "__main__":  # pragma: no cover
    pass
