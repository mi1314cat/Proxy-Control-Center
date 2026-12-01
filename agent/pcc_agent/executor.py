"""Manifest-driven command executor.

The agent can ONLY execute actions that exist in its local manifests. Every
command is built as an argv array (never a shell string), every parameter is
validated against the manifest schema, and everything is logged line by line.
"""
from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import subprocess
import time

PARAM_NAME_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
FORBIDDEN_PROGRAMS = set()


class ExecError(Exception):
    pass


def _default_resolver(project_id: str, role: str) -> dict:
    """Resolve the agent-side paths when the caller did not supply a resolver."""
    try:
        from . import readers
        fn = readers.PROBES.get((project_id, role or "server"))
        rep = fn() if fn else None
        base = os.environ.get("PCC_AGENT_PROJECTS",
                              "/var/lib/proxy-control-center-agent/projects")
        return {
            "_scripts": os.path.join(base, project_id),
            "_install_dir": getattr(rep, "install_dir", "") or "",
            "_config_path": getattr(rep, "config_path", "") or "",
            "_service": getattr(rep, "service_name", "") or "",
        }
    except Exception:
        return {}


class ActionSpec:
    __slots__ = ("id", "project_id", "role", "title", "risk", "params", "exec",
                 "timeout", "requires_confirm")

    def __init__(self, project_id: str, raw: dict):
        self.project_id = project_id
        self.id = raw.get("id", "")
        self.role = raw.get("role", "any")
        self.title = raw.get("title", self.id)
        self.risk = raw.get("risk", "medium")
        self.params = raw.get("params") or {}
        self.exec = raw.get("exec") or {}
        self.timeout = int(raw.get("timeout") or 900)
        self.requires_confirm = bool(raw.get("requires_confirm", False))


class Manifests:
    """Local copy of the manifests; the agent trusts nothing else."""

    def __init__(self, directory: str):
        self.dir = directory
        self.projects: dict[str, dict] = {}
        self.actions: dict[tuple[str, str], ActionSpec] = {}
        self.errors: list[str] = []
        self.loaded_at = 0.0
        self.reload()

    def reload(self) -> None:
        projects: dict[str, dict] = {}
        actions: dict[tuple[str, str], ActionSpec] = {}
        errors: list[str] = []
        base = os.path.join(self.dir, "projects")
        if not os.path.isdir(base):
            self.errors = [f"manifest directory missing: {base}"]
            return
        for fn in sorted(os.listdir(base)):
            if not fn.endswith(".json"):
                continue
            path = os.path.join(base, fn)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                pid = (raw.get("project") or raw).get("id")
                if not pid:
                    raise ValueError("missing project.id")
                projects[pid] = raw
                for a in (raw.get("actions") or []):
                    spec = ActionSpec(pid, a)
                    if not spec.id:
                        raise ValueError(f"action without id in {fn}")
                    actions[(pid, spec.id)] = spec
            except Exception as e:  # noqa: BLE001
                errors.append(f"{fn}: {e}")
        self.projects = projects
        self.actions = actions
        self.errors = errors
        self.loaded_at = time.time()

    def ensure_fresh(self, max_age: float = 30.0) -> None:
        if time.time() - self.loaded_at > max_age:
            self.reload()

    def get(self, project_id: str, action_id: str) -> ActionSpec | None:
        self.ensure_fresh()
        return self.actions.get((project_id, action_id))

    def project(self, pid: str) -> dict | None:
        self.ensure_fresh()
        return self.projects.get(pid)


# --------------------------------------------------------------------------- params
def _coerce(spec: dict, value):
    kind = spec.get("kind", "string")
    # 空默认值不能被当成数字/端口；否则 int("") 直接崩掉整个动作
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if kind == "int":
        return str(int(value))
    if kind == "port":
        v = int(value)
        if not (1 <= v <= 65535):
            raise ExecError("port out of range")
        return str(v)
    if kind == "bool":
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on")
        return "1" if value else "0"
    return str(value)


def validate_params(spec: ActionSpec, params: dict) -> dict:
    if not isinstance(params, dict):
        raise ExecError("params must be an object")
    unknown = set(params) - set(spec.params)
    if unknown:
        raise ExecError(f"unknown parameters: {sorted(unknown)}")
    clean = {}
    for name, pspec in spec.params.items():
        required = bool(pspec.get("required"))
        if name not in params or params[name] in (None, ""):
            if required:
                raise ExecError(f"missing required parameter '{name}'")
            if "default" in pspec:
                clean[name] = _coerce(pspec, pspec["default"])
            continue
        val = params[name]
        kind = pspec.get("kind", "string")
        if kind == "enum":
            allowed = pspec.get("values") or []
            if val not in allowed:
                raise ExecError(f"parameter '{name}' must be one of {allowed}")
        if kind == "bool":
            clean[name] = _coerce(pspec, val)
            continue
        if isinstance(val, (list, tuple)):
            if not pspec.get("multiple"):
                raise ExecError(f"parameter '{name}' does not accept a list")
            items = []
            for item in val[:200]:
                s = str(item)
                if pspec.get("pattern") and not re.match(pspec["pattern"], s):
                    raise ExecError(f"list item of '{name}' has invalid format")
                items.append(s)
            clean[name] = items
            continue
        sval = _coerce(pspec, val)
        if kind in ("name",) and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,62}$", sval):
            raise ExecError(f"parameter '{name}' has an invalid name format")
        if kind == "path" and (not sval.startswith("/") or ".." in sval.split("/")):
            raise ExecError(f"parameter '{name}' must be an absolute safe path")
        if pspec.get("pattern") and not re.match(pspec["pattern"], sval):
            raise ExecError(f"parameter '{name}' has an invalid format")
        maxlen = int(pspec.get("maxlen", 4096 if kind == "multiline" else 512))
        if len(sval) > maxlen:
            raise ExecError(f"parameter '{name}' is too long")
        if kind == "multiline" and "\x00" in sval:
            raise ExecError(f"parameter '{name}' contains a NUL byte")
        clean[name] = sval
    return clean


def interpolate(template: str, params: dict) -> str:
    """Replace {param} placeholders; refuse unknown ones loudly."""
    def sub(m):
        name = m.group(1)
        if name not in params:
            raise ExecError(f"exec template refers to unknown parameter '{name}'")
        val = params[name]
        return str(val)
    return PARAM_NAME_RE.sub(sub, template)


def build_argv(spec: ActionSpec, params: dict) -> tuple[list[str], dict, str | None]:
    ex = spec.exec or {}
    kind = ex.get("kind")
    env_extra = {k: interpolate(str(v), params) for k, v in (ex.get("env") or {}).items()}
    # let scripts that support env-based parameters receive them without any shell
    for k, v in params.items():
        if isinstance(v, list):
            continue
        env_extra.setdefault(f"PCC_PARAM_{k.upper()}", str(v))
    cwd = interpolate(ex["cwd"], params) if ex.get("cwd") else None

    if kind == "argv":
        program = interpolate(ex.get("program", ""), params)
        if not program:
            raise ExecError("argv action without program")
        argv = [program] + [interpolate(str(a), params) for a in (ex.get("args") or [])]
        return argv, env_extra, cwd

    if kind == "script":
        path = interpolate(ex.get("path", ""), params)
        interp = ex.get("interpreter") or ""
        argv = []
        if interp:
            argv.append(interp)
        argv.append(path)
        argv.extend(interpolate(str(a), params) for a in (ex.get("args") or []))
        return argv, env_extra, cwd

    raise ExecError(f"unsupported exec kind '{kind}' (pty/argv/script/builtin handled elsewhere)")


# --------------------------------------------------------------------------- runner
class Executor:
    def __init__(self, manifests: Manifests, allow_pty: bool = True, resolver=None):
        self.manifests = manifests
        self.allow_pty = allow_pty
        # resolver(project_id, role) -> {"_scripts": str, "_install_dir": str}
        self.resolver = resolver

    def _context(self, spec: ActionSpec, clean: dict) -> dict:
        ctx = dict(clean)
        ctx.setdefault("_action", spec.id)
        ctx.setdefault("_project", spec.project_id)
        ctx.setdefault("_role", spec.role)
        try:
            resolver = self.resolver or _default_resolver
            ctx.update(resolver(spec.project_id, clean.get("role") or spec.role) or {})
        except Exception:
            pass
        for key in ("_scripts", "_install_dir", "_config_path", "_service"):
            ctx.setdefault(key, "")
        return ctx

    def run(self, project_id: str, action_id: str, params: dict,
            log_cb=lambda stream, line: None,
            progress_cb=lambda pct, note="": None,
            dry_run: bool = False) -> dict:
        spec = self.manifests.get(project_id, action_id)
        if spec is None and not project_id:
            # host-level actions (system.ping / system.diag) are not project
            # specific: resolve them against whichever manifest declares them
            self.manifests.ensure_fresh(0)
            for (pid, _aid), cand in self.manifests.actions.items():
                if _aid == action_id:
                    spec, project_id = cand, pid
                    break
        if spec is None:
            raise ExecError(f"action '{action_id}' is not in the agent manifest "
                            f"for '{project_id or 'host'}' - refusing to run it")
        clean = validate_params(spec, params)
        # 注意：bool 参数经 _coerce 后是字符串 "0"/"1"，
        # 直接用真值判断会把 "0" 当成 True —— 实测导致所有动作静默变成 dry-run。
        _dry = clean.pop("dry_run", False)
        if isinstance(_dry, str):
            _dry = _dry.strip().lower() in ("1", "true", "yes", "on")
        if _dry:
            dry_run = True
        ctx = self._context(spec, clean)
        kind = (spec.exec or {}).get("kind")

        if kind == "builtin":
            from . import builtins as bi
            fn = bi.BUILTINS.get((spec.exec or {}).get("name", ""))
            if fn is None:
                raise ExecError(f"unknown builtin '{(spec.exec or {}).get('name')}'")
            if dry_run:
                return {"dry_run": True, "action": spec.id, "builtin": spec.exec.get("name"),
                        "params": clean}
            t0 = time.time()
            call_params = dict(ctx)
            call_params.update((spec.exec or {}).get("args") or {})
            result = fn(call_params, log_cb, progress_cb) or {}
            result.setdefault("duration_sec", round(time.time() - t0, 2))
            return result

        if kind == "pty":
            if not self.allow_pty:
                raise ExecError("pty execution is disabled on this agent (PCC_ALLOW_PTY=0)")
            if dry_run:
                log_cb("meta", "[dry-run] pty recipe that would be driven:")
                log_cb("meta", f"  script={spec.exec.get('path')} "
                               f"args={spec.exec.get('args')}")
                for i, st in enumerate((spec.exec or {}).get("steps") or []):
                    shown = st
                    try:
                        if isinstance(st, str):
                            shown = interpolate(st, ctx)
                        elif isinstance(st, dict) and isinstance(st.get("send"), str):
                            shown = interpolate(st["send"], ctx)
                    except Exception:
                        shown = st
                    log_cb("meta", f"  step {i + 1}: {shown!r}")
                return {"dry_run": True, "action": spec.id, "kind": "pty",
                        "params": clean, "ok": True}
            return self._run_pty(spec, ctx, log_cb, progress_cb)

        argv, env_extra, cwd = build_argv(spec, ctx)
        if dry_run:
            log_cb("meta", "[dry-run] nothing is executed; this is the exact command:")
            log_cb("meta", "$ " + " ".join(argv))
            for k in sorted(env_extra):
                if k.startswith("PCC_"):
                    continue
                log_cb("meta", f"  env {k}={env_extra[k]}")
            if cwd:
                log_cb("meta", f"  cwd {cwd}")
            return {"dry_run": True, "action": spec.id, "argv": argv,
                    "env": {k: v for k, v in env_extra.items() if not k.startswith("PCC_PARAM_")},
                    "cwd": cwd, "ok": True}
        return self._run_proc(spec, argv, env_extra, cwd, log_cb, progress_cb)

    # ------------------------------------------------------------------ plain proc
    def _run_proc(self, spec: ActionSpec, argv: list[str], env_extra: dict,
                  cwd: str | None, log_cb, progress_cb) -> dict:
        if not argv or not argv[0]:
            raise ExecError("empty command")
        if not os.path.isabs(argv[0]) and shutil.which(argv[0]) is None:
            raise ExecError(f"program not found: {argv[0]}")
        env = dict(os.environ)
        env.update({"PCC_ACTION": spec.id, "PCC_PROJECT": spec.project_id,
                    "PCC_NONINTERACTIVE": "1", "PCC_ASSUME_YES": "1"})
        env.update(env_extra)
        log_cb("meta", f"$ {' '.join(argv)}")
        t0 = time.time()
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=1, text=True, errors="replace", start_new_session=True)
        except FileNotFoundError:
            raise ExecError(f"program not found: {argv[0]}")
        except PermissionError:
            raise ExecError(f"permission denied: {argv[0]}")
        truncated = False
        deadline = t0 + spec.timeout
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                log_cb("stdout", line.rstrip("\n"))
                if time.time() > deadline:
                    _kill(proc)
                    truncated = True
                    break
            code = proc.wait(timeout=max(1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            _kill(proc)
            code = 124
            truncated = True
        dur = round(time.time() - t0, 2)
        if truncated:
            log_cb("meta", f"! command exceeded {spec.timeout}s and was stopped")
        log_cb("meta", f"exit={code} duration={dur}s")
        return {"exit_code": code, "duration_sec": dur, "action": spec.id,
                "timed_out": truncated, "argv": argv}

    # ------------------------------------------------------------------ pty proc
    def _run_pty(self, spec: ActionSpec, params: dict, log_cb, progress_cb) -> dict:
        import pty
        ex = spec.exec or {}
        path = interpolate(ex.get("path", ""), params)
        interpreter = ex.get("interpreter") or ""
        # 脚本没有执行位时用 bash 兜底，避免 pty 直接 exec 失败
        if not interpreter and os.path.isfile(path) and not os.access(path, os.X_OK):
            interpreter = "bash"
        argv = ([interpreter] if interpreter else []) + [path]
        argv += [interpolate(str(a), params) for a in (ex.get("args") or [])]
        steps = ex.get("steps") or []
        env = dict(os.environ)
        env.update({"PCC_ACTION": spec.id, "PCC_PROJECT": spec.project_id,
                    "PCC_NONINTERACTIVE": "1", "PCC_ASSUME_YES": "1", "TERM": "dumb"})
        env.update({k: interpolate(str(v), params) for k, v in (ex.get("env") or {}).items()})
        for k, v in params.items():
            if not isinstance(v, list):
                env.setdefault(f"PCC_PARAM_{k.upper()}", str(v))

        log_cb("meta", f"[pty] $ {' '.join(argv)}")
        master, slave = pty.openpty()
        t0 = time.time()
        try:
            proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                    env=env, close_fds=True, start_new_session=True)
        except Exception as e:  # noqa: BLE001
            os.close(master)
            os.close(slave)
            raise ExecError(f"cannot start pty process: {e}")
        os.close(slave)
        buf = ""
        transcript = []

        def pump(seconds: float) -> None:
            nonlocal buf
            end = time.time() + seconds
            while time.time() < end:
                r, _, _ = select.select([master], [], [], 0.2)
                if not r:
                    continue
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    return
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")
                buf += text
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.replace("\r", "")
                    transcript.append(line)
                    log_cb("stdout", line)

        try:
            pump(float(ex.get("initial_wait", 1.5)))
            for i, step in enumerate(steps):
                if isinstance(step, str):
                    step = {"send": step}
                expect = step.get("expect")
                if expect:
                    deadline = time.time() + float(step.get("timeout", 30))
                    rx = re.compile(expect)
                    while time.time() < deadline:
                        if rx.search(buf) or rx.search("\n".join(transcript[-40:])):
                            break
                        pump(0.4)
                    else:
                        log_cb("meta", f"! prompt not matched for step {i}: {expect!r}")
                send = step.get("send")
                if send is None and "send_param" in step:
                    pname = step["send_param"]
                    send = str(params.get(pname, ""))
                if send is not None:
                    os.write(master, (interpolate(str(send), params) + "\n").encode())
                    log_cb("meta", f"[pty] > {str(send)[:80]}")
                pump(float(step.get("wait", 1.0)))
            # drain
            while proc.poll() is None and time.time() - t0 < spec.timeout:
                pump(0.5)
            if proc.poll() is None:
                _kill(proc)
                code = 124
            else:
                code = proc.returncode
            pump(0.5)
        finally:
            try:
                os.close(master)
            except OSError:
                pass
            if buf.strip():
                log_cb("stdout", buf.replace("\r", "").strip())
        dur = round(time.time() - t0, 2)
        log_cb("meta", f"[pty] exit={code} duration={dur}s")
        return {"exit_code": code, "duration_sec": dur, "action": spec.id,
                "pty": True, "transcript_tail": transcript[-40:]}


def _kill(proc) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
