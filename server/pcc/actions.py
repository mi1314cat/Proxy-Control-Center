"""Manifest loading and the action catalogue.

Manifests are the single place that describes *how* the original projects are
invoked. The server validates and authorises a request, and the execution layer
(pcc/spec.py) validates the parameters a second time before anything runs.
Nothing outside a manifest can be dispatched, which is what makes the command
surface finite.

Manifest format: JSON (deliberate deviation from the suggested YAML - see
docs/02-architecture.md, "Why JSON manifests"). Field names mirror the
suggested YAML schema 1:1.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any

from . import categories, util
from .config import CONFIG

RISK_LEVELS = {"low": 0, "medium": 1, "high": 2, "critical": 3}
ROLES = ("server", "client")

# Parameter kinds accepted inside an action's params schema.
PARAM_KINDS = {"string", "int", "bool", "enum", "port", "path", "name", "multiline"}


class ManifestError(Exception):
    pass


class Action:
    __slots__ = ("id", "project_id", "role", "title", "description", "risk", "params",
                 "exec", "requires_backup", "requires_confirm", "supports_progress",
                 "scope", "group", "raw", "confidence", "timeout", "group_order",
                 "impact", "requires_capability")

    def __init__(self, project_id: str, raw: dict):
        self.raw = raw
        self.project_id = project_id
        self.id = raw.get("id") or ""
        self.role = raw.get("role", "any")
        self.title = raw.get("title") or self.id
        self.description = raw.get("description", "")
        self.risk = raw.get("risk", "medium")
        self.params = raw.get("params") or {}
        self.exec = raw.get("exec") or {}
        self.requires_backup = bool(raw.get("requires_backup", False))
        # 内核能力门控（可选）：动作依赖 `kctl capabilities` 里的某条命令才算
        # "能在这里做"。最典型的是一条动作在四个内核共用 id，但只有部分内核
        # 真的实现了非交互入口（例如 server.node.remove：xray 缺 conf/node.sh）。
        # 这里只读清单声明；到底满不满足由**内核自己的能力表**回答（见下方
        # `capability_gate`），PCC 不按内核名写死。
        self.requires_capability = str(raw.get("requires_capability") or "").strip()
        self.requires_confirm = bool(raw.get("requires_confirm",
                                            RISK_LEVELS.get(self.risk, 1) >= 2))
        self.supports_progress = bool(raw.get("supports_progress", True))
        self.scope = raw.get("scope", "core")   # core | share | system
        self.group = raw.get("group", "general")
        self.confidence = raw.get("confidence", "verified")  # verified|experimental|unverified
        self.timeout = int(raw.get("timeout") or 900)
        # 影响预览（可选）：{"deletes": [...], "keeps": [...]}。
        # 内容全部来自原项目脚本自己打印的清单，PCC 不做推断；UI 在确认弹窗里
        # 逐条展示，好在按"执行"之前就能看清会删什么、保留什么。
        imp = raw.get("impact") or {}
        self.impact = {
            "deletes": [str(x) for x in (imp.get("deletes") or [])],
            "keeps": [str(x) for x in (imp.get("keeps") or [])],
        } if isinstance(imp, dict) and imp else {}
        if self.impact and str(imp.get("note") or "").strip():
            # 统一说明（四个内核同一句话）：UI 在影响预览顶部原样展示。
            self.impact["note"] = str(imp["note"]).strip()

    def to_public(self) -> dict:
        """What the web UI is allowed to see (exec details stripped)."""
        # 能力门控状态是**API 返回值**的一部分：前端据此禁用按钮并显示原因，
        # 不在前端按内核名写死"xray 不能删"。没有 requires_capability 的动作
        # 保持 supported=True（兼容所有既有动作）。
        supported, capability_reason = capability_gate(
            self.project_id, self.requires_capability)
        return {
            "id": self.id, "project_id": self.project_id, "role": self.role,
            "title": self.title, "description": self.description, "risk": self.risk,
            "group": self.group, "scope": self.scope,
            "params": {k: {kk: vv for kk, vv in v.items()} for k, v in self.params.items()},
            "requires_backup": self.requires_backup,
            "requires_confirm": self.requires_confirm,
            "supports_progress": self.supports_progress,
            "confidence": self.confidence,
            "timeout": self.timeout,
            # exec 细节不下发，只给"是不是交互式"这一位：卸载按钮的文案要据此
            # 决定是"去原生终端"还是"确认卸载"（builtin 已经是 PCC 编排）。
            "exec_kind": str((self.exec or {}).get("kind") or ""),
            "impact": {k: (list(v) if isinstance(v, list) else v)
                       for k, v in self.impact.items()} if self.impact else {},
            # 可选的能力门控：字段始终存在，前端不用做 undefined 分支。
            "requires_capability": self.requires_capability,
            "supported": supported,
            "unsupported_reason": ("" if supported
                                   else capability_reason_text(
                                       self.project_id, self.requires_capability,
                                       capability_reason)),
        }

    def validate_params(self, params: dict) -> dict:
        clean: dict[str, Any] = {}
        if not isinstance(params, dict):
            raise util.bad_request("params must be an object")
        unknown = set(params) - set(self.params)
        if unknown:
            raise util.bad_request(f"unknown parameters: {', '.join(sorted(unknown))}")
        for name, spec in self.params.items():
            kind = spec.get("kind", "string")
            required = bool(spec.get("required", False))
            if name not in params or params[name] in (None, ""):
                if required:
                    raise util.bad_request(f"parameter '{name}' is required")
                if "default" in spec:
                    clean[name] = spec["default"]
                continue
            val = params[name]
            if kind == "int":
                try:
                    val = int(val)
                except Exception:
                    raise util.bad_request(f"parameter '{name}' must be an integer")
                if "min" in spec and val < spec["min"]:
                    raise util.bad_request(f"parameter '{name}' must be >= {spec['min']}")
                if "max" in spec and val > spec["max"]:
                    raise util.bad_request(f"parameter '{name}' must be <= {spec['max']}")
            elif kind == "port":
                try:
                    val = int(val)
                except Exception:
                    raise util.bad_request(f"parameter '{name}' must be a port number")
                if not (1 <= val <= 65535):
                    raise util.bad_request(f"parameter '{name}' must be within 1-65535")
            elif kind == "bool":
                if isinstance(val, str):
                    val = val.strip().lower() in ("1", "true", "yes", "on")
                val = bool(val)
            elif kind == "enum":
                allowed = spec.get("values") or []
                if val not in allowed:
                    raise util.bad_request(
                        f"parameter '{name}' must be one of: {', '.join(map(str, allowed))}")
            elif kind == "name":
                # 显示名（节点名/listener 名/标签）允许 Unicode，只挡路径分隔符/
                # 控制字符/参数注入 —— 与 `spec.validate_params` 同一口径
                # （两处必须一致：这里是 `/api/actions` 预览与 PTY 管理器入口）。
                why = util.display_name_error(val)
                if why:
                    raise util.bad_request(f"parameter '{name}' 不合法：{why}")
                val = str(val)
            elif kind == "path":
                sval = str(val)
                if not sval.startswith("/") or ".." in sval.split("/"):
                    raise util.bad_request(f"parameter '{name}' must be an absolute safe path")
                val = sval
            elif kind == "multiline":
                val = str(val)[:65536]
            else:
                val = str(val)
                maxlen = spec.get("maxlen", 512)
                if len(val) > maxlen:
                    raise util.bad_request(f"parameter '{name}' too long")
                if spec.get("pattern"):
                    import re
                    if not re.match(spec["pattern"], val):
                        raise util.bad_request(f"parameter '{name}' has an invalid format")
            clean[name] = val
        return clean


# --------------------------------------------------------------- capability gate
def capability_gate(project_id: str, capability: str) -> tuple[bool, str]:
    """动作声明的内核能力满不满足。

    两层判据（审计 ❌-1：只信能力表会被 mihomo 骗）：

      1. 内核自己维护的 `kctl capabilities`（`commands.<capability>`）—— 真源；
      2. **能 stat 的关键文件**（`preflight`，只登记真机取证过的条目）。
         mihomo 的 capabilities 无条件写 supported=true，而 create/remove 实际
         依赖 `src/conf/…`；文件不在 → 这里就判不支持，不按内核名写死。

    本函数只做**纯本地**判断（能力表有 30s 缓存、文件判断是几次 stat），
    所以动作列表/能力卡可以每行调；派发前那次"真命令自检"（`kctl version`）
    由 `api_tasks`/`api_system`/`builtins` 再跑一次（见 `preflight.check`）。

    返回 `(satisfied, kernel_reason)`；读不到能力表按"不满足"处理。
    """
    cap = str(capability or "").strip()
    if not cap:
        return True, ""
    try:
        from . import kernelcli
        spec = kernelcli.command_spec(project_id, cap)
    except Exception:  # noqa: BLE001 —— 读不到能力表时宁可拒绝，也不假执行
        spec = {}
    if spec.get("supported") is not True:
        return False, str(spec.get("reason") or "").strip()
    # 文件判据（没登记的 (project, command) 直接放行 → 不改变既有行为）。
    # 只在**真有 kctl** 时做：没有 kctl 时能力表本来就为空（上面已判不支持），
    # 拿文件系统再判一次只会让"能力表桩 + 宿主文件系统"的测试互相打架。
    try:
        from . import preflight
        if not preflight.has_kctl(project_id):
            return True, ""
        verdict = preflight.check(project_id, cap, probe=False)
    except Exception:  # noqa: BLE001 - 自检本身出错不该把能力门搞崩
        return True, ""
    if not verdict.get("usable"):
        return False, str(verdict.get("reason") or "").strip()
    return True, ""


#: 能力 → 用户能看懂的一句话（说的是"能做什么/为什么不能"，不是说的字段名）
_CAP_HUMAN = {
    "server.node.remove": "这套内核没有提供「非交互删节点」的入口，只能在原生菜单里删",
    "server.node.create": "这套内核没有提供「非交互建节点」的入口，只能在原生菜单里建",
    "server.node.set-endpoint": "这套内核不支持把节点地址改成隧道域名",
    "server.upgrade": "这套内核不支持在面板里升级",
    "server.config.validate": "这套内核不支持在面板里校验配置",
    "server.node.export": "这套内核不支持在面板里导出节点",
}


def capability_reason_text(project_id: str, capability: str, reason: str = "") -> str:
    """给 Web 的一句中文化原因。

    **面向用户**：先说"这套内核不能做什么"，再（如果有）补一句内核给的技术原因；
    不要出现 `supported != true` 这种字段口径——用户看不懂，也帮不上忙。
    """
    human = _CAP_HUMAN.get(capability or "")
    if human:
        text = human
    else:
        text = f"这套内核（{project_id}）没有提供「{capability}」这个能力"
    if reason:
        text += f"（内核说明：{reason}）"
    return text


def capability_denied_message(project_id: str, action, capability: str,
                              reason: str = "") -> str:
    """派发阶段的 409 文案：说清缺什么、为什么、替代路径在哪。"""
    interactive = str((getattr(action, "exec", {}) or {}).get("kind") or "") == "pty"
    title = str(getattr(action, "title", "") or getattr(action, "id", "") or "该动作")
    if "delete" in str(getattr(action, "id", "")) and not interactive:
        head = "该内核没有非交互删除入口（缺 conf/node.sh）"
    else:
        head = f"「{title}」需要内核能力 {capability}，但当前内核没有声明它"
    detail = capability_reason_text(project_id, capability, "")
    if reason and "node.sh" not in reason:
        detail += f"（内核原因：{reason}）"
    if "delete" in str(getattr(action, "id", "")) and not interactive:
        detail += "。请改用「删除节点（原生菜单·应急）」在控制台里执行。"
    else:
        detail += "。请改用原生菜单/控制台入口，或先升级内核。"
    return f"{head}：{detail}"


class Project:
    def __init__(self, raw: dict, path: str):
        self.raw = raw
        self.path = path
        p = raw.get("project", raw)
        self.id = p.get("id") or ""
        # kernel = 代理内核（有节点/协议）；service = 独立服务（如分享服务）；
        # tunnel = 隧道管理（argo：一条公网隧道，无节点/协议，但同样有 kctl 动作面）
        self.kind = p.get("kind") or "kernel"      # kernel | service | tunnel
        # 用户可见的组件分类（内核 / 共享服务 / 隧道）。**显式声明**在清单里，
        # 不许前端按 project_id 猜：`/api/cores` 的每条行、仪表盘计数都读它。
        # 没写时回退到 kind（老清单仍能加载）；两个都不认识才是内核（历史默认）。
        self.category = categories.normalize(p.get("category"), self.kind)
        self.category_label = categories.label(self.category)
        self.name = p.get("name") or self.id
        self.repository = p.get("repository", "")
        self.accent = p.get("accent", "#64748b")
        self.summary = p.get("summary", "")
        self.roles = p.get("roles", {}) or {}
        self.capabilities = p.get("capabilities", {}) or {}
        self.version_detection = p.get("version_detection", {}) or {}
        self.protocols = p.get("protocols", {}) or {}
        self.notes = p.get("notes", "")
        self._actions: dict[str, Action] = {}
        for a in (raw.get("actions") or []):
            act = Action(self.id, a)
            if not act.id:
                raise ManifestError(f"action without id in {path}")
            self._actions[act.id] = act

    # ------------------------------------------------------------------ roles
    def role_supported(self, role: str) -> bool:
        r = self.roles.get(role) or {}
        return bool(r.get("supported"))

    def role_info(self, role: str) -> dict:
        return self.roles.get(role) or {}

    def protocols_for(self, role: str) -> list[str]:
        r = self.roles.get(role) or {}
        protos = r.get("protocols")
        if protos is None:
            protos = (self.protocols.get(role) or [])
        return list(protos)

    def actions(self, role: str | None = None) -> list[Action]:
        acts = list(self._actions.values())
        if role:
            acts = [a for a in acts if a.role in (role, "any")]
        return acts

    def action(self, action_id: str) -> Action | None:
        return self._actions.get(action_id)

    # ------------------------------------------------------------------ public
    def to_public(self) -> dict:
        return {
            "id": self.id, "name": self.name, "kind": self.kind,
            # 组件分类（显式）：内核 / 共享服务 / 隧道。前端据此分块，不靠猜。
            "category": self.category, "category_label": self.category_label,
            "repository": self.repository,
            "accent": self.accent, "summary": self.summary, "notes": self.notes,
            "roles": {
                role: {
                    "supported": self.role_supported(role),
                    "service_name": (self.roles.get(role) or {}).get("service_name"),
                    "config_path": (self.roles.get(role) or {}).get("config_path"),
                    "install_dir": (self.roles.get(role) or {}).get("install_dir"),
                    "protocols": self.protocols_for(role),
                    "notes": (self.roles.get(role) or {}).get("notes", ""),
                } for role in ROLES
            },
            "capabilities": self.capabilities,
            "version_detection": self.version_detection,
            "protocols": self.protocols,
            "actions": [a.to_public() for a in self._actions.values()],
        }


class Registry:
    def __init__(self, manifests_dir: str):
        self.dir = manifests_dir
        self._lock = threading.RLock()
        self._projects: dict[str, Project] = {}
        self._loaded_at = 0.0
        self._errors: list[str] = []
        self.reload()

    # ------------------------------------------------------------------ loading
    def _paths(self) -> list[str]:
        base = os.path.join(self.dir, "projects")
        if not os.path.isdir(base):
            return []
        return sorted(os.path.join(base, f) for f in os.listdir(base)
                      if f.endswith(".json"))

    def reload(self) -> None:
        projects: dict[str, Project] = {}
        errors: list[str] = []
        for path in self._paths():
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                proj = Project(raw, path)
                if not proj.id:
                    raise ManifestError("missing project.id")
                if proj.id in projects:
                    raise ManifestError(f"duplicate project id {proj.id}")
                projects[proj.id] = proj
            except Exception as e:  # noqa: BLE001
                errors.append(f"{os.path.basename(path)}: {e}")
        with self._lock:
            self._projects = projects
            self._errors = errors
            self._loaded_at = util.now()
        if errors:
            for e in errors:
                print(f"[pcc] manifest error: {e}", flush=True)

    def ensure_fresh(self, max_age: float = 5.0) -> None:
        if util.now() - self._loaded_at > max_age:
            try:
                self.reload()
            except Exception:
                pass

    # ------------------------------------------------------------------ access
    @property
    def errors(self) -> list[str]:
        return list(self._errors)

    def projects(self) -> list[Project]:
        self.ensure_fresh()
        with self._lock:
            return [self._projects[k] for k in sorted(self._projects)]

    def project(self, pid: str) -> Project | None:
        self.ensure_fresh()
        with self._lock:
            return self._projects.get(pid)

    def action(self, project_id: str, action_id: str) -> Action | None:
        proj = self.project(project_id)
        return proj.action(action_id) if proj else None

    def all_actions(self) -> list[Action]:
        out = []
        for p in self.projects():
            out.extend(p.actions())
        return out


REGISTRY: Registry | None = None


def init_registry() -> Registry:
    global REGISTRY
    REGISTRY = Registry(CONFIG.manifests_dir)
    return REGISTRY


def registry() -> Registry:
    if REGISTRY is None:
        return init_registry()
    return REGISTRY
