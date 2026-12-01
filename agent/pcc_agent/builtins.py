"""Agent builtins: the composite operations that need real logic.

Rule for this module: it may READ project state and may INVOKE the original
projects' own entrypoints, but it must never generate, edit or "fix" a proxy
configuration by itself. Anything configuration-shaped is delegated.
"""
from __future__ import annotations

import base64
import json
import os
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


BACKUP_DIR = os.environ.get("PCC_AGENT_BACKUP_DIR", "/var/lib/proxy-control-center-agent/backups")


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
    data["shares"] = _read_shares(log_cb)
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
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(BACKUP_DIR, f"{pid}-{role}-{stamp}.tar.gz")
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
    archive = params.get("path") or ""
    if not archive or not os.path.isfile(archive):
        raise RuntimeError("restore needs an existing archive path")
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
    out["agent_backup_dir"] = BACKUP_DIR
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


SHARE_PROVIDERS = ["xray", "mihomo", "sing-box", "hysteria2", "catmi"]


def _read_shares(log_cb) -> list[dict]:
    """Read every provider's shares. Providers are namespaced by design."""
    out: list[dict] = []
    try:
        env = _share_env()
    except Exception:
        return out
    if not os.path.isfile("/etc/proxy-share-service/env") or not env.get("token"):
        log_cb("meta", "share service not installed on this host")
        return out
    try:
        code, health = _share_call("GET", "/api/v1/health", timeout=6)
        if code != 200:
            log_cb("meta", f"share service health returned {code}")
    except Exception as e:  # noqa: BLE001
        log_cb("meta", f"share service unavailable: {e}")
        return out
    for provider in SHARE_PROVIDERS:
        try:
            code, payload = _share_call("GET", f"/api/v1/shares?provider={provider}", timeout=15)
        except Exception as e:  # noqa: BLE001
            log_cb("meta", f"provider {provider}: {e}")
            continue
        if code != 200:
            continue
        shares = payload.get("shares") or []
        for s in shares:
            token = s.get("token") or ""
            meta = s.get("meta") or {}
            out.append({
                "share_id": token,
                "project_id": provider,
                "role": meta.get("role") or "",
                "node_id": meta.get("tag") or "",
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
    log_cb("meta", f"share index: {len(out)} record(s) across {len(SHARE_PROVIDERS)} providers")
    return out


@builtin("share.list")
def _share_list(params, log_cb, progress_cb):
    progress_cb(20, "reading providers")
    shares = _read_shares(log_cb)
    progress_cb(100, "done")
    return {"shares": shares, "count": len(shares)}


@builtin("share.manage")
def _share_manage(params, log_cb, progress_cb):
    op = params.get("op")
    token = params.get("share_id") or ""
    provider = params.get("provider") or ""
    if op not in ("disable", "enable", "revoke", "regenerate", "delete"):
        raise RuntimeError(f"unsupported share operation '{op}'")
    if not token:
        raise RuntimeError("share_id is required")
    if not provider:
        # find the provider that owns this token by scanning the index
        for cand in SHARE_PROVIDERS:
            code, payload = _share_call("GET", f"/api/v1/shares?provider={cand}")
            if code == 200 and any((s.get("token") == token)
                                   for s in (payload.get("shares") or [])):
                provider = cand
                break
        if not provider:
            raise RuntimeError("could not determine the provider for this share token")

    log_cb("meta", f"{op} share {token} (provider={provider})")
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
    # regenerate: the service has no atomic primitive; documented 3-call recipe
    code, one = _share_call("GET", f"/api/v1/shares/{token}?provider={provider}")
    if code != 200:
        raise RuntimeError(f"cannot read the original share (HTTP {code})")
    src = one if isinstance(one, dict) and one.get("content") else one.get("share", {})
    content = src.get("content")
    if not content:
        raise RuntimeError("original share has no content to re-issue")
    body = {"provider": provider, "type": src.get("type") or "node",
            "content": content,
            "content_encoding": src.get("content_encoding") or "utf-8",
            "meta": src.get("meta") or {},
            "max_uses": src.get("max_uses") or 0,
            "ttl": 0}
    code, created = _share_call("POST", "/api/v1/shares", body)
    if code != 201 and code != 200:
        raise RuntimeError(f"re-issue failed (HTTP {code}): {created}")
    new_token = created.get("token") or ""
    _share_call("DELETE", f"/api/v1/shares/{token}?provider={provider}")
    return {"ok": True, "old_token": token, "new_token": new_token,
            "url": f"/share/{new_token}",
            "note": "the old link stops working; update it where you published it"}


@builtin("share.create")
def _share_create(params, log_cb, progress_cb):
    provider = params.get("provider") or ""
    content = params.get("content") or ""
    if not provider or not content:
        raise RuntimeError("provider and content are required")
    body = {
        "provider": provider,
        "type": params.get("type") or "node",
        "content": content,
        "content_encoding": "utf-8",
        "meta": params.get("meta") or {},
        "ttl": int(params.get("ttl") or 0) * 3600,   # UI passes hours; API wants seconds
        "max_uses": int(params.get("max_uses") or 0),
    }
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
    """Call each project's OWN full-protocol generator. Never reimplement."""
    pid = _project(params)
    role = _role(params)
    paths = _paths(pid, role)
    install_dir = paths.get("install_dir") or ""

    if pid == "sing-box":
        script = os.path.join(install_dir, "sing-box.sh")
        if not os.path.isfile(script):
            raise RuntimeError("sing-box.sh not found")
        # batch.sh has no generator verb; the documented unattended path is menu 2
        log_cb("meta", "running sing-box conf/batch.sh via its non-interactive menu path")
        res = proc.run_stream(["bash", script, "batch"], log_cb, timeout=3600,
                              env_extra={"SB_NONINTERACTIVE": "1", "SB_ROOT": install_dir},
                              stdin_data="2\n")
        check = proc.run_stream(["bash", script, "check"], log_cb, timeout=300,
                                env_extra={"SB_ROOT": install_dir})
        return {"ok": check["exit_code"] == 0, "generator_exit": res["exit_code"],
                "validate_exit": check["exit_code"],
                "note": "batch.sh always exits 0; success is judged by the check step"}

    if pid == "mihomo":
        script = os.path.join(install_dir, "src", "conf", "all.sh")
        if not os.path.isfile(script):
            script = os.path.join(install_dir, "conf", "all.sh")
        if not os.path.isfile(script):
            raise RuntimeError("mihomo all.sh (full-protocol generator) not found")
        argv = ["bash", script, "--quick"]
        only = params.get("only")
        if only:
            argv += ["--only", str(only)]
        if params.get("force"):
            argv.append("--force")
        res = proc.run_stream(argv, log_cb, timeout=3600,
                              env_extra={"SRV_ROOT": install_dir, "INSTALL_DIR": install_dir})
        return {"ok": res["exit_code"] == 0, "generator_exit": res["exit_code"]}

    if pid == "xray":
        for cand in ("all.sh", "batch.sh", "xargo.sh"):
            script = os.path.join(install_dir, cand)
            if os.path.isfile(script):
                res = proc.run_stream(["bash", script], log_cb, timeout=3600,
                                      cwd=install_dir)
                return {"ok": res["exit_code"] == 0, "generator": script,
                        "generator_exit": res["exit_code"]}
        raise RuntimeError("no batch/all generator found in the xray install dir")

    if pid == "hysteria2":
        # node_export_all is the closest thing to a full export; it is menu-only,
        # so this is handled by the pty action in the manifest rather than here.
        raise RuntimeError("hysteria2 full export is menu-only; use the pty action")

    raise RuntimeError(f"no batch generator strategy for {pid}")


# --------------------------------------------------------------------------- project source cache
PROJECTS_DIR = os.environ.get("PCC_AGENT_PROJECTS",
                              "/var/lib/proxy-control-center-agent/projects")


def _manifest_for(project_id: str) -> dict:
    """Read the project's own manifest (shipped with the agent) for its repository."""
    base = os.environ.get("PCC_MANIFESTS", "/opt/proxy-control-center-agent/manifests")
    path = os.path.join(base, "projects", f"{project_id}.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def project_cache_dir(project_id: str) -> str:
    return os.path.join(PROJECTS_DIR, project_id)


@builtin("project.sync")
def _project_sync(params, log_cb, progress_cb):
    """Fetch the ORIGINAL project source into the agent cache.

    This is how the source projects distribute themselves (their installers curl
    from these same repositories). We never vendor or edit their code; we keep a
    read-only checkout whose entrypoints the adapter calls.
    """
    pid = _project(params)
    if not pid:
        raise RuntimeError("project_id is required")
    manifest = _manifest_for(pid)
    repo = ((manifest.get("project") or {}).get("repository")
            or (manifest.get("repository") or ""))
    if not repo:
        raise RuntimeError(f"no repository recorded for {pid}")
    dest = project_cache_dir(pid)
    os.makedirs(PROJECTS_DIR, exist_ok=True)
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
        res = proc.run_stream(["git", "-C", dest, "reset", "--hard", remote],
                              log_cb, timeout=120, env_extra=env)
    else:
        progress_cb(20, "cloning")
        if os.path.isdir(dest):
            shutil.rmtree(dest, ignore_errors=True)
        res = proc.run_stream(["git", "clone", "--depth", "1", repo, dest],
                              log_cb, timeout=600, env_extra=env)
        if res["exit_code"] != 0:
            raise RuntimeError(f"git clone failed ({res['exit_code']}) for {repo}")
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
    """Finish a server install that abort-ed on the audited $ARROW defect.

    We do not patch the upstream script. We reproduce exactly the steps it skips,
    in the same order, using the project's own tooling where it exists.
    """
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
    if os.path.isfile(script):
        check = proc.run_stream(["bash", script, "check"], log_cb, timeout=300,
                                env_extra={"SB_ROOT": install_dir})
        results["check"] = check["exit_code"]
    else:
        results["check"] = None
    progress_cb(100, "done")
    state = readers.systemd_state("sing-box.service")
    results["service_state"] = state
    results["ok"] = state == "active" and results.get("check") in (0, None)
    return results


@builtin("system.ping")
def _ping(params, log_cb, progress_cb):
    """Cheap round-trip used by the 'check connection' button."""
    env = readers.system_info()
    progress_cb(100, "pong")
    return {"ok": True, "hostname": socket.gethostname(), "agent_time": time.time(),
            "os": env.get("os"), "arch": env.get("arch"),
            "uptime": (env.get("metrics") or {}).get("uptime")}
