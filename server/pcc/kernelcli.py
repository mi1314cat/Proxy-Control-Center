"""内核统一 CLI 客户端（PCC Core CLI v1.0 的消费端）。

设计原则：
  * **本文件不认识任何内核的内部结构**——不拼配置、不读内核配置目录、
    不按内核写 if/elif。它只会一件事：把 `kctl.sh <args> --json` 跑起来，
    校验返回的 JSON 与退出码。
  * 内核项目各自提供 `kctl.sh`；PCC 只是调用方。
  * 找不到 `kctl.sh` / 该能力未实现时，返回 None 或抛 CliError，
    由调用方**回退到旧路径**（manifest 动作 / PTY），不假装支持。

契约（与 docs/PCC_CORE_CLI_V1_DESIGN.md 一致）：
  schema 1，stdout 只有一行 JSON：
    {"ok": bool, "code": str, "message": str, "data": any,
     "meta": {"schema": int, "project": str, ...}}
  退出码：0 OK / 2 参数 / 3 不支持 / 4 不存在 / 5 冲突 / 6 权限 / 7 缺依赖 / 8 超时 / 1 内部
"""
from __future__ import annotations

import json
import os
import subprocess
import time

SCHEMA_SUPPORTED = 1
PROJECTS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 退出码 → 语义码（与 kctl.sh 的 code 字段互为兜底）
_EXIT_CODE = {
    0: "OK", 2: "INVALID_ARGUMENT", 3: "UNSUPPORTED", 4: "NOT_FOUND",
    5: "CONFLICT", 6: "PERMISSION_DENIED", 7: "DEPENDENCY_MISSING",
    8: "TIMEOUT", 1: "INTERNAL",
}

#: kctl.sh 的可能位置（只放"通用安装布局"，不放开发机路径）
_CANDIDATES = {
    "xray": ("/root/catmi/xray", "/opt/xray-browser-dialer", "/opt/xray"),
    "mihomo": ("/root/catmi/mihomo", "/root/catmi/mihomo-client", "/opt/mihomo"),
    "sing-box": ("/root/catmi/sing-box", "/opt/sb-client", "/opt/sing-box"),
    "hysteria2": ("/root/catmi/hy2", "/root/catmi/hy2_client", "/opt/hysteria2"),
}

#: capabilities 缓存：{project: (ts, dict|None)}
_caps_cache: dict[str, tuple[float, dict | None]] = {}
_CAPS_TTL = 300.0


class CliError(RuntimeError):
    """kctl.sh 返回失败（结构化）。"""

    def __init__(self, project: str, code: str, message: str, detail=None):
        self.project = project
        self.code = code
        self.message = message
        self.detail = detail
        super().__init__(f"[{project}] {code}: {message}")

    @property
    def unsupported(self) -> bool:
        return self.code == "UNSUPPORTED"


def _env_key(project: str, suffix: str) -> str:
    return "PCC_KERNEL_" + project.upper().replace("-", "_") + "_" + suffix


def find_kctl(project: str) -> str:
    """定位某个内核项目的 kctl.sh，找不到返回空串。"""
    for var in (_env_key(project, "KCTL"), _env_key(project, "DIR")):
        v = (os.environ.get(var) or "").strip()
        if not v:
            continue
        p = v if v.endswith("kctl.sh") else os.path.join(v, "kctl.sh")
        if os.path.isfile(p) and os.access(p, os.R_OK):
            return p
    for d in _CANDIDATES.get(project, ()):
        p = os.path.join(d, "kctl.sh")
        if os.path.isfile(p):
            return p
    # 允许用户把适配层集中放在 ~/.pcc/kernels/<project>/kctl.sh
    p = os.path.expanduser(f"~/.pcc/kernels/{project}/kctl.sh")
    if os.path.isfile(p):
        return p
    return ""


def available(project: str) -> bool:
    return bool(find_kctl(project))


def call(project: str, *args: str, timeout: float = 120.0,
         env_extra: dict | None = None) -> dict:
    """执行 `kctl.sh <args> --json`，返回解析后的完整文档（含 ok/code/data/meta）。

    失败抛 CliError；返回值一定是 dict 且 meta.schema 已被校验。
    """
    kctl = find_kctl(project)
    if not kctl:
        raise CliError(project, "DEPENDENCY_MISSING",
                       f"未找到 {project} 的 kctl.sh（可用 {_env_key(project,'KCTL')} 指定）")
    argv = ["bash", kctl, *args]
    if "--json" not in argv:
        argv.append("--json")
    env = os.environ.copy()
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items()})
    started = time.time()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise CliError(project, "TIMEOUT", f"kctl.sh 超时（{timeout:.0f}s）")
    except OSError as e:
        raise CliError(project, "INTERNAL", f"无法执行 kctl.sh: {e}")

    raw = (proc.stdout or "").strip()
    doc = None
    if raw:
        # 契约要求一行 JSON；容忍前面混入的日志（取最后一个能解析的 JSON 行）
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                doc = json.loads(line)
                break
            except ValueError:
                continue
    if not isinstance(doc, dict):
        tail = ((proc.stderr or "") + raw)[-300:].strip()
        raise CliError(project, _EXIT_CODE.get(proc.returncode, "INTERNAL"),
                       f"kctl.sh 未返回合法 JSON（rc={proc.returncode}）: {tail}")

    meta = doc.get("meta") or {}
    schema = meta.get("schema")
    if schema is not None and int(schema) > SCHEMA_SUPPORTED:
        raise CliError(project, "INTERNAL",
                       f"kctl.sh 接口版本 {schema} 高于 PCC 支持的 {SCHEMA_SUPPORTED}，请升级 PCC")
    if not doc.get("ok"):
        raise CliError(project, str(doc.get("code") or "INTERNAL"),
                       str(doc.get("message") or ""), doc.get("data"))
    if proc.returncode != 0:
        # ok:true 但退出码非 0 —— 视为契约违规，按失败处理（避免上层误判）
        raise CliError(project, "INTERNAL",
                       f"kctl.sh 返回 ok 但退出码为 {proc.returncode}")
    doc["_duration_ms"] = int((time.time() - started) * 1000)
    return doc


def data(project: str, *args: str, **kw) -> dict:
    """只要 data 部分。"""
    return call(project, *args, **kw).get("data") or {}


def capabilities(project: str, *, refresh: bool = False) -> dict | None:
    """取 capabilities（带缓存）。不可用返回 None，不抛错。"""
    now = time.time()
    if not refresh:
        hit = _caps_cache.get(project)
        if hit and now - hit[0] < _CAPS_TTL:
            return hit[1]
    if not available(project):
        _caps_cache[project] = (now, None)
        return None
    try:
        caps = data(project, "capabilities", timeout=30)
    except CliError:
        caps = None
    _caps_cache[project] = (now, caps)
    return caps


def supports(project: str, command: str) -> bool:
    """该内核是否声明支持某命令（如 'client.import'）。"""
    caps = capabilities(project)
    if not caps:
        return False
    return bool(((caps.get("commands") or {}).get(command) or {}).get("supported"))


def status_all(*, refresh: bool = False) -> dict:
    """给 UI / 诊断用：四个内核的 CLI 可用性、能力，以及**PCC 实际会走哪条导入路径**。

    import_path 的取值：
      * cli        —— 内核声明支持且声明了来源隔离，PCC 会把活交给 kctl.sh
      * fragment   —— 回退到 PCC 写独立片段（仅 sing-box 支持）
      * native-cli —— kctl 不可用时直调内核自带非交互入口（mihomo / xray）
      * unsupported—— 三条路都不行，导入会被如实拒绝
    """
    from . import client_sub          # 延迟导入，避免循环依赖
    out = {}
    for p in PROJECTS:
        kctl = find_kctl(p)
        caps = capabilities(p, refresh=refresh) if kctl else None
        cmds = (caps or {}).get("commands") or {}
        imp = (cmds.get("client.import") or {})
        isolated = imp.get("isolated") is True
        native = client_sub.native_cli_status(p)
        if imp.get("supported") and isolated:
            path = "cli"
        elif p in getattr(client_sub, "FRAGMENT_SUPPORT", {}):
            path = "fragment"
        elif native.get("available"):
            path = "native-cli"
        else:
            path = "unsupported"
        out[p] = {
            "kctl": kctl,
            "available": bool(kctl),
            "role": (caps or {}).get("role"),
            "client_import": {
                "supported": bool(imp.get("supported")),
                "isolated": isolated,
                "path": path,
                "native_cli": native,
            },
            "supported": sorted(k for k, v in cmds.items() if (v or {}).get("supported")),
            "unsupported": sorted(k for k, v in cmds.items() if not (v or {}).get("supported")),
        }
    return out


def invalidate(project: str | None = None) -> None:
    if project:
        _caps_cache.pop(project, None)
    else:
        _caps_cache.clear()
