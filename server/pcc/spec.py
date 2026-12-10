"""Manifest 动作规格与参数校验（原 agent/executor.py 的服务端版本）。

取消常驻 Agent 后，这里保留"动作只能是 manifest 里声明过的"这一约束：
  * `ActionSpec` 包装 manifest 里的单条动作
  * `Manifests` 负责加载/热更新 `manifests/projects/*.json`
  * `validate_params` 按 schema 二次校验（服务端一次、执行器一次）
  * `build_argv` 只生成 argv 数组，逐项插值，绝不拼 shell 字符串

被 `runner.py`（非交互任务）、`pty/manager.py`（交互菜单）与 `/api/actions`
（dry-run 预览）共用，保证三处语义一致。
"""
from __future__ import annotations

import json
import os
import re
import time

from . import util
from .exec.base import ExecError, interpolate

FORBIDDEN_PROGRAMS: set[str] = set()


class ActionSpec:
    __slots__ = ("id", "project_id", "role", "title", "risk", "params", "exec",
                 "timeout", "requires_confirm", "requires_capability")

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
        # 可选：动作依赖的内核能力（如 "server.node.remove"）。执行侧也保留
        # 这一位，与 API 层（actions.Action）共用同一份清单语义。
        self.requires_capability = str(raw.get("requires_capability") or "").strip()


class Manifests:
    """只读的 manifest 集合，定期刷新；执行侧拿到的永远是这里的内容。"""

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
        if kind == "name":
            # 显示名（节点名 / listener 名 / 标签）**允许 Unicode**：内核自己就用
            # `🇺🇸 M-VLESS05-TLS-WS` 这种名字，PCC 只挡路径分隔符/控制字符/参数注入
            # 这类真正危险的形状（统一口径在 util.display_name_error）。
            why = util.display_name_error(sval)
            if why:
                raise ExecError(f"parameter '{name}' 不合法：{why}")
        if kind == "path" and (not sval.startswith("/") or ".." in sval.split("/")):
            raise ExecError(f"parameter '{name}' must be an absolute safe path")
        if pspec.get("pattern") and not re.match(pspec["pattern"], sval):
            raise ExecError(f"parameter '{name}' has an invalid format")
        default_maxlen = 4096 if kind == "multiline" else (
            util.DISPLAY_NAME_MAX if kind == "name" else 512)
        maxlen = int(pspec.get("maxlen", default_maxlen))
        if len(sval) > maxlen:
            raise ExecError(f"parameter '{name}' is too long")
        if kind == "multiline" and "\x00" in sval:
            raise ExecError(f"parameter '{name}' contains a NUL byte")
        clean[name] = sval
    return clean


def build_argv(spec: ActionSpec, params: dict) -> tuple[list[str], dict, str | None]:
    """把 argv / script 型动作展开成 argv 数组（插值复用 exec.base）。"""
    ex = spec.exec or {}
    kind = ex.get("kind")
    env_extra = {k: interpolate(str(v), params) for k, v in (ex.get("env") or {}).items()}
    # 让支持环境变量取参的脚本不用经过 shell 也能拿到参数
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
