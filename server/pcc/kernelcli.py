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

from . import kctlroot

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

#: capabilities 缓存 TTL。
#:
#: 从 300s 降到 30s（2026-12-07）：300s 是"内核 CLI 一辈子不变"年代的取值，
#: 但 kctl.sh 现在由 PCC 的 install.sh 分发（`--mode update` 会把新版本落到
#: 安装根），**装完 kctl 界面还显示旧能力**就成了最容易被当成 bug 的现象：
#: 用户在 RN 上跑完 update、Web 上看还是"CLI 不可用"，得等 5 分钟才自愈。
#: 30s 的代价是每核最多每 30s 跑一次 `kctl capabilities`（实测单次 20–60ms，
#: 四核合计 <250ms，且只在有请求真正读能力时触发），收益是"装完立刻接近真实"。
#: 嫌慢还有两个更快的口子：`GET /api/kernels/cli?refresh=1`（强制重探，UI 已有入口）
#: 与 `kernelcli.invalidate()`（进程内清空，由装/更新动作调用）。
_CAPS_TTL = 30.0


def caps_ttl() -> float:
    """能力缓存 TTL（秒）。给诊断与单测读，避免它们硬编码 30。"""
    return _CAPS_TTL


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
    """定位某个内核项目的 kctl.sh，找不到返回空串。

    查找顺序（前三步都是"显式指定"，最优先）：
      1. `PCC_KERNEL_<PROJECT>_KCTL` / `..._DIR` 环境变量；
      2. **manifest 里该内核声明的安装目录**（`project.roles.<role>.install_dir`）——
         PCC 的 install.sh 就是往这些目录下发的，所以这是"官方落点"，
         找它才和分发机制同一套事实来源；
      3. `_CANDIDATES` 历史硬编码兜底（manifest 读不到 / 老机器布局不在 manifest 里时）；
      4. `~/.pcc/kernels/<project>/kctl.sh`（用户自放的适配层）；
      5. **源码缓存** `<PCC_SOURCE_CACHE>/<project>/kctl.sh`（PCC「同步内核源码」
         的落点）。放在最后，只在前四步都落空时才用 —— 它救的正是真机那种布局：
         RN 2026-12-08 实测 kctl.sh 只在 `/var/lib/proxy-control-center/projects/
         hysteria2/kctl.sh`，前四步全都找不到，于是「原生入口探测」说可探测、
         点「启动节点」却回 DEPENDENCY_MISSING，前后自相矛盾。
    """
    for var in (_env_key(project, "KCTL"), _env_key(project, "DIR")):
        v = (os.environ.get(var) or "").strip()
        if not v:
            continue
        p = v if v.endswith("kctl.sh") else os.path.join(v, "kctl.sh")
        if os.path.isfile(p) and os.access(p, os.R_OK):
            return p
    # 1.5) 设置项里的显式根（`rootprefs`，安装动作写入 / 用户可改）。
    #      审计 P0-3：kctl 认不出安装根时，所有非交互命令都会失败；把它做成
    #      持久设置项，运维改一次就不必再动 systemd 的环境变量。
    try:
        from . import rootprefs
        stored = rootprefs.get(project)
    except Exception:  # noqa: BLE001
        stored = ""
    if stored:
        p = os.path.join(stored, "kctl.sh")
        if os.path.isfile(p) and os.access(p, os.R_OK):
            return p
    for d in _manifest_dirs(project):
        p = os.path.join(d, "kctl.sh")
        if os.path.isfile(p):
            return p
    for d in _CANDIDATES.get(project, ()):
        p = os.path.join(d, "kctl.sh")
        if os.path.isfile(p):
            return p
    # 允许用户把适配层集中放在 ~/.pcc/kernels/<project>/kctl.sh
    p = os.path.expanduser(f"~/.pcc/kernels/{project}/kctl.sh")
    if os.path.isfile(p):
        return p
    # 5) 源码缓存（与 batch.detect 的入口回退同一处；用同一个环境变量覆盖）
    try:
        from .batch import source_cache        # 延迟导入：避免模块级循环依赖
        p = os.path.join(source_cache(), project, "kctl.sh")
        if os.path.isfile(p) and os.access(p, os.R_OK):
            return p
    except Exception:  # noqa: BLE001 —— 定位不到只是少一条回退路径
        pass
    return ""


#: manifest 安装目录缓存（进程内只读一次磁盘；manifest 变了要重启/清缓存）
_manifest_dirs_cache: dict[str, tuple[float, list[str]]] = {}
_MANIFEST_DIRS_TTL = 60.0


def _manifest_dirs(project: str) -> list[str]:
    """该内核在 manifest 里声明过的全部安装目录（读盘失败返回空 -> 走兜底）。

    这里**不 import kctldist 的顶层状态**，只借它的解析函数；
    任何异常都吞掉：定位不到 kctl 是"回退路径"，不能让 UI 500。
    """
    now = time.time()
    hit = _manifest_dirs_cache.get(project)
    if hit and now - hit[0] < _MANIFEST_DIRS_TTL:
        return hit[1]
    try:
        from . import kctldist            # 延迟导入，避免循环依赖
        dirs = kctldist.dirs_for(project)
    except Exception:
        dirs = []
    _manifest_dirs_cache[project] = (now, dirs)
    return dirs


def available(project: str) -> bool:
    return bool(find_kctl(project))


def call(project: str, *args: str, timeout: float = 120.0,
         env_extra: dict | None = None, kctl_path: str | None = None) -> dict:
    """执行 `kctl.sh <args> --json`，返回解析后的完整文档（含 ok/code/data/meta）。

    失败抛 CliError；返回值一定是 dict 且 meta.schema 已被校验。

    `kctl_path` 允许调用方**显式指定** kctl.sh 的落点（默认 None = 按安装布局/
    环境变量现找）。给「简单操作」用：它在选路时已经拿到那条路径，不该再找一遍
    （否则测试要改宿主环境、生产上也可能两边找的不是同一个文件）。
    """
    kctl = find_kctl(project) if kctl_path is None else (kctl_path or "")
    if not kctl:
        raise CliError(project, "DEPENDENCY_MISSING",
                       f"未找到 {project} 的 kctl.sh（可用 {_env_key(project,'KCTL')} 指定）")
    argv = ["bash", kctl, *args]
    if "--json" not in argv:
        argv.append("--json")
    env = os.environ.copy()
    # 安装根发现（hy2 / sing-box）：把**实际**根交给 kctl.sh，避免它按自己的
    # 默认值去 /root/catmi/hy2 找东西而回「安装目录不存在」（2026-12-11 验收）。
    # 放在 env_extra 之前：调用方显式给的 env 永远最后落地、优先级最高。
    try:
        env.update({k: str(v) for k, v in kctlroot.env_for(project).items()})
    except Exception:  # noqa: BLE001 - 发现失败只回退到 kctl 自己的默认
        pass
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
    # `version` 的回显里带**实际安装根**：用户不再需要猜 kctl 到底在看哪个目录
    # （PCC 侧发现，见 kctlroot；vendor/kctl 是发布产物，不在 PCC 里改）。
    if args and args[0] == "version" and project in kctlroot.PROJECTS:
        try:
            info = kctlroot.root_of(project)
            meta = doc.setdefault("meta", {})
            if info.get("root"):
                meta.setdefault("root", info["root"])
                meta["root_source"] = info.get("source") or ""
                meta["root_valid"] = bool(info.get("valid"))
        except Exception:  # noqa: BLE001 - 回显失败不影响 version 本身
            pass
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


def command_spec(project: str, command: str, *, refresh: bool = False) -> dict:
    """该内核能力表里 `commands.<command>` 的原始声明（读不到返回空 dict）。

    只做形状归一（`commands.*` 为主，兼容早期平铺版本），不判断业务语义。
    `refresh=True` 时**不吃** 30s 缓存：派发前的自检必须看到此刻的真实能力表
    （审计 ❌-1：缓存里那张表说 supported，实际要用的文件已经没了）。
    """
    # 只在真要刷新时才多传 refresh：调用方（含单测）常有 `capabilities = lambda k:…`
    # 的单参数桩，无条件多传一个 kwarg 会把桩打崩、能力表变成"空"。
    caps = capabilities(project, refresh=True) if refresh else capabilities(project)
    if not isinstance(caps, dict) or not command:
        return {}
    cmds = caps.get("commands") or {}
    spec = cmds.get(command)
    if spec is None:
        spec = caps.get(command)
    return spec if isinstance(spec, dict) else {}


def supports(project: str, command: str) -> bool:
    """该内核是否声明支持某命令（如 'client.import'）。"""
    return bool(command_spec(project, command).get("supported"))


def install_root(project: str) -> str:
    """该内核在本机的安装根（只读；找不到返回空串）。

    顺序：
      1. 需要"发现根"的两个内核（hy2 / sing-box）走 `kctlroot`（它才知道
         `/etc/hysteria`、`/opt/sing-box` 这类真实布局）；
      2. 有 kctl.sh 时取它所在目录（PCC 分发 kctl 的落点就是安装根）；
      3. manifest 里声明的安装目录中**真实存在**的第一个。

    只用于"这个路径下该有的文件在不在"这类本地判据，绝不用它改内核文件。
    """
    pid = str(project or "").strip()
    if not pid:
        return ""
    if pid in kctlroot.PROJECTS:
        try:
            root = str(kctlroot.root_of(pid).get("root") or "")
            if root:
                return root
        except Exception:  # noqa: BLE001
            pass
    kctl = find_kctl(pid)
    if kctl:
        return os.path.dirname(os.path.abspath(kctl))
    for d in _manifest_dirs(pid):
        if d and os.path.isdir(d):
            return d
    return ""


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
    dist = _dist_states()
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
        root_info = {}
        if p in kctlroot.PROJECTS:
            try:
                root_info = kctlroot.root_of(p)
            except Exception:  # noqa: BLE001
                root_info = {}
        out[p] = {
            "kctl": kctl,
            "available": bool(kctl),
            # 实际安装根 + 来源（"这个内核在这台机器上到底在哪"的唯一可核实答案）
            "root": root_info.get("root") or "",
            "root_source": root_info.get("source") or "",
            "root_valid": bool(root_info.get("valid")) if root_info else None,
            "root_probed": [i.get("path") for i in (root_info.get("probed") or [])],
            # 与发布版（vendor/kctl）对不对得上：missing/stale 是"该有/该更新"的信号，
            # not-installed 是"这个内核在这台机器上本来就没装"，不该报警。
            "vendor": dist.get(p) or {},
            "role": (caps or {}).get("role"),
            "client_import": {
                "supported": bool(imp.get("supported")),
                "isolated": isolated,
                "path": path,
                "native_cli": native,
            },
            "supported": sorted(k for k, v in cmds.items() if (v or {}).get("supported")),
            "unsupported": sorted(k for k, v in cmds.items() if not (v or {}).get("supported")),
            # 能力表可能撒谎（审计 P0-1）：`node_ops` 是**按真实文件判据**收紧后的
            # 结论，UI/诊断应读它而不是直接信 capabilities。只做本地 stat（不跑
            # kctl），所以这个接口可以随便轮询。
            "node_ops": _node_ops(p),
        }
    return out


def _node_ops(project: str) -> dict:
    """建/删节点的"真能用吗"（能力表 + 关键文件；不跑 kctl）。"""
    try:
        from . import preflight
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for label, cmd in (("create", "server.node.create"),
                       ("remove", "server.node.remove")):
        try:
            v = preflight.check(project, cmd, probe=False)
        except Exception as e:  # noqa: BLE001
            out[label] = {"usable": False, "reason": f"{type(e).__name__}: {e}"}
            continue
        out[label] = {"usable": bool(v.get("usable")),
                      "reason": str(v.get("reason") or ""),
                      "declared": v.get("declared"),
                      "checked": v.get("checked") or []}
    return out


def _dist_states() -> dict[str, dict]:
    """四核 kctl 与 vendor/kctl 发布版的比对（给 UI/诊断用，失败返回空 dict）。

    只读 manifest + 文件 sha256（四核合计 <10ms），所以不缓存：装完 kctl 下一次
    轮询就是真实状态，不会再出现"改了文件界面还显示旧的"。
    """
    try:
        from . import kctldist
        doc = kctldist.status()
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for pid, item in (doc.get("projects") or {}).items():
        rows = item.get("installs") or []
        # 选哪一行代表"这个内核在本机的 kctl 状态"：
        #   1) 有真实 kctl 文件的那一行（uptodate/stale/present）最可信；
        #   2) 都没有文件，但某个角色的安装目录确实存在 → missing（该装但没装）；
        #   3) 两个角色的目录都不在 → not-installed。
        pick = next((r for r in rows if r.get("exists")), None)
        if pick is None:
            pick = next((r for r in rows if r.get("state") == "missing"), None)
        if pick is None:
            pick = {"state": "not-installed", "path": "", "role": ""}
        out[pid] = {
            "distributable": bool(item.get("distributable")),
            "installed": bool(pick.get("state") in ("uptodate", "stale", "present")),
            "state": pick.get("state") or "not-installed",
            "role": pick.get("role") or "",
            "installed_path": pick.get("path") or "",
            "vendor_sha256": (item.get("vendor") or {}).get("sha256") or "",
            "vendor_commit": (item.get("vendor") or {}).get("commit_short") or "",
        }
    return out


def invalidate(project: str | None = None) -> None:
    if project:
        _caps_cache.pop(project, None)
        _manifest_dirs_cache.pop(project, None)
    else:
        _caps_cache.clear()
        _manifest_dirs_cache.clear()
