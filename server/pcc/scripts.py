"""目标机器上的原项目脚本解析器（runner 与 PTY 共用）。

为什么需要它：manifest 里的 `exec.path` 只是"声明"。真正可执行的脚本可能躺在
  * 原项目安装目录（`{_install_dir}`，目标机器上用户实际安装的那一份），
  * 控制中心的源码缓存（`{_scripts}` = `<cache base>/<project_id>`），
而 git 克隆/手工安装经常丢掉可执行位、或者文件名与仓库里的不一致。
历史 manifest 把路径写死成缓存路径，缓存没同步时用户看到的是：

    bash: /var/lib/proxy-control-center/projects/hysteria2/hy2-panel-b.sh:
          No such file or directory

硬约束：
  * 存在性 / 可执行位 / 文件头检查**必须在目标机器上完成**；SSH 主机绝不能
    退化成控制中心本机的 `os.path.exists`（那会检查错机器）。
  * 只通过 argv 数组与目标机交互：把探测小程序 base64 成**单行** `python3 -c`
    参数（argv 不允许换行），待查路径的 JSON 走 stdin，一次往返完成批量探测；
    `chmod +x <path>` 补执行位；绝不拼接 shell 字符串。
    （不能用 `python3 -`：它把 stdin 当源码，JSON 会被当代码执行 →
      rc=0/stdout=""，会把"文件存在"误判成"不存在"。）
  * 失败抛 `ScriptNotFound`，附带已尝试路径、目标主机和可直接照做的补救步骤。

解析顺序（固定）：
  (0) 仅向后兼容：manifest 只有 `exec.path` 时，先查这个声明路径本身；
  (a) `{_install_dir}` + 首个候选（canonical candidate）；
  (b) `{_scripts}` 与源码缓存根（`{_scripts_base}`）+ 首个候选；
  (c) 所有 `path_candidates` × 所有根（按候选顺序，再按根顺序）；
  (d) `search_globs` 在根内展开；
  (e) 仍找不到且允许同步：复用 builtins 的 `project.sync` 把原仓库取到缓存，
      然后重试一次；
  (f) 依然没有 → `ScriptNotFound`（含补救动作）。

来源（provenance）规则：
  * manifest 里写死的绝对路径（`exec.path` / `path_candidates` 且**不含任何
    占位符**）是经过代码评审的静态内容，允许落在项目根之外，但仍在目标机上
    校验"存在 / 非空 / 像脚本"；
  * 由占位符插值、根目录拼接、glob 搜索得到的路径必须落在项目根内，
    防止用户参数把执行带到任意文件上。

公开接口（Lead 约定）：
    class ScriptNotFound(RuntimeError)
    @dataclass Resolved: path / argv / env / where / notes（+ 只读审计字段）
    def resolve_script(*, project_id, exec_spec, params, ctx, probe, allow_sync=True)
    def make_probe(executor) -> TargetProbe
"""
from __future__ import annotations

import base64
import fnmatch
import glob as _glob
import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence

from .exec import base as base_mod
from .exec.base import ExecError, Executor, interpolate
from .exec.local import LocalExecutor

# 项目未声明 script_roots 时的默认根顺序：安装目录 → 源码缓存 → 源码缓存根。
DEFAULT_SCRIPT_ROOTS = ["{_install_dir}", "{_scripts}", "{_scripts_base}"]
SCRIPT_SUFFIXES = (".sh", ".bash", ".py")
MAX_HEAD_BYTES = 512
# 判断"下载壳 vs 真菜单"需要多读一点（注释/函数头可能很长），16KB 足够且开销可忽略。
DETECT_HEAD_BYTES = 16384
SCRIPT_EXEC_KINDS = ("script", "pty")

# 运行时从网络取脚本再执行 = 下载壳（版本不固定，不能当审计过的本地脚本）。
FETCH_RE = re.compile(
    r"bash\s*<\(\s*curl"                       # bash <(curl ...)
    r"|(?:curl|wget)[^\n|]{0,300}\|\s*(?:bash|sh)\b",  # curl ... | bash
    re.IGNORECASE)
# 真菜单/交互逻辑：read 或 case/select 分支（脚本自己就地处理输入）。
MENU_RE = re.compile(
    r"(?:^|[;\s])(?:read\s+(?:-[A-Za-z]+\s+)*(?:[A-Za-z_$]|\"|'))"
    r"|(?:^|[;\s])case\s+[\"$]"
    r"|(?:^|[;\s])select\s+[A-Za-z_]",
    re.MULTILINE)

LogFn = Callable[[str, str], None]
SyncFn = Callable[..., bool | None]

# 目标机上执行"读文件头 / glob"的小程序：路径作为 argv 传入，不拼 shell。
_HEAD_PY = r'''
import sys
try:
    with open(sys.argv[1], "rb") as fh:
        data = fh.read(int(sys.argv[2]) if len(sys.argv) > 2 else 512)
except OSError:
    data = b""
sys.stdout.write(data.decode("utf-8", "replace"))
'''

_GLOB_PY = r'''
import fnmatch, glob, json, os, sys
root, pattern = sys.argv[1], sys.argv[2]
hits = [p for p in sorted(glob.glob(os.path.join(root, pattern)))
        if os.path.isfile(p)]
if not hits and "/" not in pattern:
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    hits = [os.path.join(root, n) for n in names
            if fnmatch.fnmatchcase(n.lower(), pattern.lower())
            and os.path.isfile(os.path.join(root, n))]
sys.stdout.write(json.dumps(hits))
'''


def _py_cmd(source: str) -> str:
    """把多行小程序包成**单行** argv（`python3 -c` 不允许换行）。"""
    encoded = base64.b64encode(source.encode("utf-8")).decode("ascii")
    return ("import base64;exec(base64.b64decode("
            f"'{encoded}').decode('utf-8'))")


# 预先算好：探测程序作为 -c 参数，待查数据走 stdin / 额外 argv。
_PY_HEAD_CMD = _py_cmd(_HEAD_PY)
_PY_GLOB_CMD = _py_cmd(_GLOB_PY)


# --------------------------------------------------------------------------- 数据结构
@dataclass(frozen=True)
class ProbeStat:
    """目标机器上一个路径的探测结果（全部来自目标机，不是本机）。"""

    exists: bool = False
    executable: bool = False
    size: int = 0
    real: str = ""


@dataclass
class Resolved:
    """解析结果：`argv` 已完全插值，可直接交给执行器 / PTY 启动。

    前 5 个字段是 Lead 约定的公开契约；其余字段只读，供日志与审计使用。
      * `where` ∈ {"install", "cache", "manifest"}：命中的根类别
        （manifest = 目标机上静态声明、落在项目根之外的绝对路径）。
    """

    path: str
    argv: list[str]
    env: dict
    where: str
    notes: list[str]
    project_id: str = ""
    candidate: str = ""
    root_kind: str = ""
    root_path: str = ""
    target: str = ""
    transport: str = ""
    synced: bool = False
    tried_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "path": self.path, "argv": list(self.argv), "env": dict(self.env),
            "where": self.where, "notes": list(self.notes),
            "project_id": self.project_id, "candidate": self.candidate,
            "root_kind": self.root_kind, "root_path": self.root_path,
            "target": self.target, "transport": self.transport,
            "synced": self.synced, "tried_paths": list(self.tried_paths),
        }


class ScriptProbeError(RuntimeError):
    """探测本身失败（python3 缺失、SSH 断了、白名单拒绝……），不是"文件不存在"。"""


class ScriptNotFound(RuntimeError):
    """目标机器上确实找不到可用的项目脚本（带补救步骤）。"""

    def __init__(self, project_id: str, *, action_id: str = "", target: str = "",
                 transport: str = "", tried: Sequence[str] = (), reason: str = "",
                 remediation: str = ""):
        self.project_id = project_id
        self.action_id = action_id
        self.target = target
        self.transport = transport
        self.tried = tuple(dict.fromkeys(str(p) for p in tried))
        self.reason = reason
        self.remediation = remediation
        super().__init__(self._render())

    def _render(self) -> str:
        head = f"找不到项目 {self.project_id} 的脚本"
        if self.action_id:
            head += f"（动作 {self.action_id}）"
        lines = [head]
        if self.target:
            where = f"（{self.transport} 执行器）" if self.transport else ""
            lines.append(f"目标主机: {self.target}{where}")
        if self.tried:
            lines.append(f"已尝试 {len(self.tried)} 个路径:")
            lines.extend(f"  - {p}" for p in self.tried[:40])
            if len(self.tried) > 40:
                lines.append(f"  …（其余 {len(self.tried) - 40} 项略）")
        if self.reason:
            lines.append(f"原因: {self.reason}")
        if self.remediation:
            lines.append(f"补救: {self.remediation}")
        return "\n".join(lines)


class TargetProbe(Protocol):
    """目标机器探测接口。实现必须把每个操作送到**目标机器**上执行。"""

    def label(self) -> str: ...

    def stat_many(self, paths: Sequence[str]) -> dict[str, ProbeStat]: ...

    def head(self, path: str, limit: int = MAX_HEAD_BYTES) -> bytes: ...

    def glob(self, root: str, pattern: str) -> list[str]: ...

    def chmod_exec(self, path: str) -> bool: ...


# --------------------------------------------------------------------------- 本机探测
class LocalProbe:
    """本机执行器的探测：目标机器就是控制中心这台机器，直接用 os/glob。"""

    def __init__(self, label: str = "localhost", *, executor: Executor | None = None,
                 scripts_base: str = "", manifests_dir: str = ""):
        self._label = label
        self._executor = executor
        self._scripts_base = scripts_base
        self._manifests_dir = manifests_dir

    def label(self) -> str:
        return self._label

    def stat_many(self, paths: Sequence[str]) -> dict[str, ProbeStat]:
        out: dict[str, ProbeStat] = {}
        for path in paths:
            real = os.path.realpath(path)
            try:
                st = os.stat(path)
                out[path] = ProbeStat(exists=os.path.isfile(path),
                                      executable=os.access(path, os.X_OK),
                                      size=int(st.st_size), real=real)
            except OSError:
                out[path] = ProbeStat(real=real)
        return out

    def head(self, path: str, limit: int = MAX_HEAD_BYTES) -> bytes:
        try:
            with open(path, "rb") as fh:
                return fh.read(limit)
        except OSError:
            return b""

    def head_many(self, paths: Sequence[str],
                  limit: int = MAX_HEAD_BYTES) -> dict[str, bytes]:
        return {path: self.head(path, limit) for path in paths}

    def glob(self, root: str, pattern: str) -> list[str]:
        hits = [p for p in sorted(_glob.glob(os.path.join(root, pattern)))
                if os.path.isfile(p)]
        if hits or "/" in pattern:
            return hits
        # 文件名大小写与 manifest 不一致时的兜底（Linux 区分大小写）
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return []
        return [os.path.join(root, n) for n in names
                if fnmatch.fnmatchcase(n.lower(), pattern.lower())
                and os.path.isfile(os.path.join(root, n))]

    def chmod_exec(self, path: str) -> bool:
        try:
            os.chmod(path, os.stat(path).st_mode | 0o111)
            return True
        except OSError:
            return False

    def sync_project(self, project_id: str) -> bool | None:
        """复用 builtins 的 project.sync（本机也走同一份 payload，语义一致）。"""
        if self._executor is None:
            return None
        return _sync_via_builtin(self._executor, project_id, self._scripts_base,
                                 self._manifests_dir)


# --------------------------------------------------------------------------- 执行器探测
# 一次性完成"多个路径是否存在 / 可执行 / 大小 / 真实路径 + 文件头 + glob"，
# 通过 `python3 -` 的 stdin 传 JSON —— 目标机不需要装任何东西，也不经过 shell。
_PROBE_PY = r'''
import fnmatch, glob, json, os, sys

req = json.load(sys.stdin)
limit = int(req.get("limit") or 512)
out = {"stat": {}, "head": {}, "glob": {}}

for path in req.get("paths") or []:
    real = os.path.realpath(path)
    try:
        st = os.stat(path)
        out["stat"][path] = {
            "exists": bool(os.path.isfile(path)),
            "executable": bool(os.access(path, os.X_OK)),
            "size": int(st.st_size),
            "real": real,
        }
    except OSError:
        out["stat"][path] = {"exists": False, "executable": False,
                             "size": 0, "real": real}

for path in req.get("heads") or []:
    try:
        with open(path, "rb") as fh:
            out["head"][path] = fh.read(limit).decode("utf-8", "replace")
    except OSError:
        out["head"][path] = ""

for item in req.get("globs") or []:
    root, pattern = item[0], item[1]
    key = root + "\x00" + pattern
    hits = [p for p in sorted(glob.glob(os.path.join(root, pattern)))
            if os.path.isfile(p)]
    if not hits and "/" not in pattern:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        hits = [os.path.join(root, n) for n in names
                if fnmatch.fnmatchcase(n.lower(), pattern.lower())
                and os.path.isfile(os.path.join(root, n))]
    out["glob"][key] = hits

sys.stdout.write(json.dumps(out))
'''

_PY_PROBE_CMD = _py_cmd(_PROBE_PY)


class ExecutorProbe:
    """SSH（或任意非本机）执行器的探测：每个检查都通过 argv 送到目标机。"""

    def __init__(self, executor: Executor, *, timeout: int = 20,
                 scripts_base: str = "", manifests_dir: str = ""):
        self._ex = executor
        self._timeout = timeout
        self._scripts_base = scripts_base
        self._manifests_dir = manifests_dir

    def label(self) -> str:
        target = getattr(self._ex, "target", "")
        if hasattr(target, "label"):
            return str(target.label())
        return str(target or getattr(self._ex, "name", "target"))

    @property
    def is_local(self) -> bool:
        return isinstance(self._ex, LocalExecutor)

    def _run(self, argv: list[str], stdin_data: str | None = None
             ) -> tuple[int, str]:
        try:
            res = self._ex.run(argv, stdin_data=stdin_data, timeout=self._timeout)
        except ExecError as e:
            raise ScriptProbeError(f"目标机探测失败（{self.label()}）: {e}") from e
        if not res.ok:
            detail = (res.stderr or res.stdout or "").strip()[:300]
            raise ScriptProbeError(
                f"目标机探测失败（{self.label()}，exit={res.exit_code}）: {detail}")
        return res.exit_code, res.stdout or ""

    def _call(self, payload: dict) -> dict:
        # 注意：程序走 `python3 -c`（单行 base64），JSON 走 stdin。
        # 不能用 `python3 -`：它把 stdin 当源码，JSON 会被当代码执行，
        # 结果是 rc=0、stdout=""，进而把"存在"误判成"不存在"。
        _code, stdout = self._run(["python3", "-c", _PY_PROBE_CMD],
                                  json.dumps(payload))
        if not (stdout or "").strip():
            raise ScriptProbeError(
                f"目标机探测没有输出（{self.label()}）：探测程序未被执行或 "
                f"python3 不可用；拒绝把空输出当成\"文件不存在\"")
        try:
            return json.loads(stdout)
        except ValueError as e:
            raise ScriptProbeError(
                f"目标机探测输出不是 JSON（{self.label()}）: {stdout[:200]}") from e

    def stat_many(self, paths: Sequence[str]) -> dict[str, ProbeStat]:
        data = self._call({"paths": list(paths)}).get("stat") or {}
        out: dict[str, ProbeStat] = {}
        for path in paths:
            item = data.get(path) or {}
            out[path] = ProbeStat(
                exists=bool(item.get("exists")),
                executable=bool(item.get("executable")),
                size=int(item.get("size") or 0),
                real=str(item.get("real") or ""))
        return out

    def head(self, path: str, limit: int = MAX_HEAD_BYTES) -> bytes:
        data = self._call({"heads": [path], "limit": limit}).get("head") or {}
        return str(data.get(path) or "").encode("utf-8", "replace")

    def head_many(self, paths: Sequence[str],
                  limit: int = MAX_HEAD_BYTES) -> dict[str, bytes]:
        """一次 ssh 往返读多个候选的文件头（只读已存在的路径）。"""
        data = self._call({"heads": list(paths), "limit": limit}).get("head") or {}
        return {path: str(data.get(path) or "").encode("utf-8", "replace")
                for path in paths}

    def glob(self, root: str, pattern: str) -> list[str]:
        key = root + "\x00" + pattern
        data = self._call({"globs": [[root, pattern]]}).get("glob") or {}
        return [str(p) for p in (data.get(key) or [])]

    def chmod_exec(self, path: str) -> bool:
        try:
            code, _ = self._run(["chmod", "+x", path])
        except ScriptProbeError:
            return False
        return code == 0

    def sync_project(self, project_id: str) -> bool | None:
        """复用 builtins 的 project.sync（远端同样只依赖 python3）。"""
        return _sync_via_builtin(self._ex, project_id, self._scripts_base,
                                 self._manifests_dir)


class _SimpleProbeAdapter:
    """把"简单 probe 契约"适配成本模块的批量接口。

    简单契约（Lead 早先约定，可能由调用方自备）：
        isfile(path) / is_exec(path) / chmod_x(path) /
        run(argv, timeout=..)->(code,out,err) / sync_project(project_id)->bool|None
    所有调用仍然发生在目标机上（run/is_file 由 probe 自己保证）。
    """

    def __init__(self, probe):
        self._probe = probe
        self._label = getattr(probe, "label", "target")
        if callable(self._label):
            self._label = self._label()

    def label(self) -> str:
        return str(self._label or "target")

    def stat_many(self, paths: Sequence[str]) -> dict[str, ProbeStat]:
        out: dict[str, ProbeStat] = {}
        for path in paths:
            exists = bool(self._probe.isfile(path))
            out[path] = ProbeStat(
                exists=exists,
                executable=bool(self._probe.is_exec(path)) if exists else False,
                size=1 if exists else 0)   # 大小未知；空文件由 head() 判空
        return out

    def head(self, path: str, limit: int = MAX_HEAD_BYTES) -> bytes:
        res = self._probe.run(["python3", "-c", _PY_HEAD_CMD, path, str(limit)],
                              timeout=15)
        code, out = (res[0], res[1]) if isinstance(res, tuple) else (1, "")
        return str(out or "").encode("utf-8", "replace") if code == 0 else b""

    def head_many(self, paths: Sequence[str],
                  limit: int = MAX_HEAD_BYTES) -> dict[str, bytes]:
        return {path: self.head(path, limit) for path in paths}

    def glob(self, root: str, pattern: str) -> list[str]:
        res = self._probe.run(["python3", "-c", _PY_GLOB_CMD, root, pattern],
                              timeout=15)
        code, out = (res[0], res[1]) if isinstance(res, tuple) else (1, "")
        if code != 0:
            return []
        try:
            return [str(p) for p in (json.loads(out or "[]") or [])]
        except ValueError:
            return []

    def chmod_exec(self, path: str) -> bool:
        return bool(self._probe.chmod_x(path))

    def sync_project(self, project_id: str) -> bool | None:
        fn = getattr(self._probe, "sync_project", None)
        return fn(project_id) if callable(fn) else None


def make_probe(executor: Executor, *, scripts_base: str = "",
               manifests_dir: str = "", timeout: int = 20) -> TargetProbe:
    """按执行器类型选探测实现。SSH 永远走目标机探测，绝不回落到本机 os.path。"""
    if isinstance(executor, LocalExecutor):
        return LocalProbe(getattr(executor, "target", "localhost"),
                          executor=executor, scripts_base=scripts_base,
                          manifests_dir=manifests_dir)
    return ExecutorProbe(executor, timeout=timeout, scripts_base=scripts_base,
                         manifests_dir=manifests_dir)


def _as_target_probe(probe) -> TargetProbe:
    if hasattr(probe, "stat_many") and hasattr(probe, "head") \
            and hasattr(probe, "glob") and hasattr(probe, "chmod_exec"):
        return probe
    if hasattr(probe, "isfile") and hasattr(probe, "run"):
        return _SimpleProbeAdapter(probe)
    raise TypeError(
        "probe 需要实现 stat_many/head/glob/chmod_exec（本模块协议），"
        "或 isfile/is_exec/chmod_x/run（简单契约）")


# --------------------------------------------------------------------------- 内部辅助
@dataclass(frozen=True)
class _Root:
    kind: str          # _install_dir / _scripts / _scripts_base
    path: str


@dataclass
class _Search:
    project_id: str
    action_id: str = ""
    target: str = ""
    transport: str = ""
    cache_root: str = ""
    tried: list[str] = field(default_factory=list)

    def not_found(self, reason: str) -> ScriptNotFound:
        cache = self.cache_root or "<cache base>/<project_id>"
        remediation = (
            f"在目标主机先执行动作 core.update_project（把原项目源码 git 同步到 "
            f"{cache}），或先执行该项目的安装动作（如 core.install.server）后再重试。")
        return ScriptNotFound(
            self.project_id, action_id=self.action_id, target=self.target,
            transport=self.transport, tried=self.tried, reason=reason,
            remediation=remediation)

    def log(self, log: LogFn | None, stream: str, line: str) -> None:
        if log is not None:
            log(stream, line)


def _interp(template: object, context: dict, s: _Search) -> str:
    """插值；未知占位符是接线错误，转成带补救信息的 ScriptNotFound。"""
    try:
        return interpolate(str(template), context)
    except ExecError as e:
        raise s.not_found(f"exec 模板无法展开: {e}") from e


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _norm(path: str) -> str:
    path = str(path or "").strip()
    if not path:
        return ""
    if path.startswith("/"):
        return posixpath.normpath(path)
    return posixpath.normpath("/" + path)


def _is_under(path: str, root: str) -> bool:
    path, root = _norm(path), _norm(root)
    if not path or not root:
        return False
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root.rstrip("/") + "/")


def _rel_under(path: str, root: str) -> str:
    """path 在 root 下的相对路径；不在 root 下返回空串。"""
    path, root = _norm(path), _norm(root)
    if not _is_under(path, root) or path == root:
        return ""
    rel = path[len(root.rstrip("/")) + 1:]
    return "" if ".." in rel.split("/") else rel


def _join(root: str, rel: str) -> str:
    """把相对候选拼到根上；任何越界（..）都拒绝。"""
    if not root or not rel:
        return ""
    full = posixpath.normpath(posixpath.join(_norm(root), rel.lstrip("/")))
    if full == _norm(root) or not _is_under(full, root):
        return ""
    if ".." in full.split("/"):
        return ""
    return full


def _is_static(template: object) -> bool:
    """manifest 里字面写死、不含任何占位符的内容 = 静态可信路径。"""
    return isinstance(template, str) and "{" not in template


def _roots(project: dict | None, context: dict, s: _Search) -> list[_Root]:
    templates = (project or {}).get("script_roots") or list(DEFAULT_SCRIPT_ROOTS)
    ctx = dict(context)
    if not ctx.get("_scripts_base") and ctx.get("_scripts"):
        ctx["_scripts_base"] = posixpath.dirname(_norm(str(ctx["_scripts"])))
    roots: list[_Root] = []
    seen: set[str] = set()
    for template in templates:
        try:
            path = _norm(_interp(template, ctx, s))
        except ScriptNotFound:
            # 例如 {_install_dir} 在"未安装"的主机上为空 / 上下文没给
            continue
        if not path or path in ("/", "") or path in seen:
            continue
        seen.add(path)
        roots.append(_Root(kind=str(template).strip("{}"), path=path))
    if not roots:
        raise s.not_found("exec 上下文里没有可用的脚本根目录"
                          "（需要 _install_dir / _scripts / _scripts_base）")
    return roots


def _candidates(exec_spec: dict, context: dict, s: _Search
                ) -> tuple[list[str], list[str], set[str]]:
    """返回 (相对候选, 绝对候选, 静态绝对路径集合)。"""
    rel: list[str] = []
    absolute: list[str] = []
    static: set[str] = set()
    for item in (exec_spec.get("path_candidates") or []):
        value = str(_interp(item, context, s)).strip()
        if not value:
            continue
        if value.startswith("/"):
            absolute.append(_norm(value))
            if _is_static(item):
                static.add(_norm(value))
            continue
        value = posixpath.normpath(value)
        if value in ("", ".") or ".." in value.split("/"):
            continue
        rel.append(value)
    return _dedupe(rel), _dedupe(absolute), static


def _legacy(exec_spec: dict, context: dict, roots: list[_Root], s: _Search
            ) -> tuple[list[str], list[str], set[str]]:
    """向后兼容：只有 exec.path 时，用它本身 + 各根下的相对路径当候选。"""
    declared = exec_spec.get("path")
    if not declared:
        return [], [], set()
    path = _norm(_interp(declared, context, s))
    if not path:
        return [], [], set()
    if not path.startswith("/"):
        return _dedupe([path]), [], set()
    absolute = [path]
    static = {path} if _is_static(declared) else set()
    rel: list[str] = []
    for root in roots:
        inner = _rel_under(path, root.path)
        if not inner:
            continue
        rel.append(inner)
        base = posixpath.basename(inner)
        if base and base != inner:
            rel.append(base)
    return _dedupe(rel), absolute, static


def _absolute_from_path(exec_spec: dict, context: dict, s: _Search
                        ) -> tuple[str, bool]:
    """旧 manifest 里 path 为绝对路径时，返回 (绝对路径, 是否静态)。"""
    declared = exec_spec.get("path")
    if not declared:
        return "", False
    path = _norm(_interp(declared, context, s))
    if not path or not path.startswith("/"):
        return "", False
    return path, _is_static(declared)


def _stage_paths(roots: list[_Root], candidates: list[str],
                 absolute: list[str]) -> list[str]:
    """按需求顺序拼出"按序检查"的路径列表。

    顺序：显式绝对（仅旧 manifest）→ 安装目录下的 canonical →
    缓存根下的 canonical → 所有候选 × 所有根。
    """
    paths: list[str] = list(absolute)
    canonical = candidates[0] if candidates else ""
    if canonical:
        install = [r for r in roots if r.kind == "_install_dir"]
        cache = [r for r in roots if r.kind != "_install_dir"]
        paths.extend(_join(r.path, canonical) for r in install)
        paths.extend(_join(r.path, canonical) for r in cache)
    for rel in candidates:
        paths.extend(_join(r.path, rel) for r in roots)
    return _dedupe(paths)


def _read_heads(probe: TargetProbe, paths: Sequence[str],
                limit: int = DETECT_HEAD_BYTES) -> dict[str, bytes]:
    """批量读文件头；probe 支持 head_many 时一次往返完成。"""
    if not paths:
        return {}
    fn = getattr(probe, "head_many", None)
    if callable(fn):
        return fn(paths, limit)
    return {path: probe.head(path, limit) for path in paths}


def _classify(head: bytes, path: str) -> str:
    """把候选文件分成 wrapper（运行时下载壳）/ menu（就地菜单）/ plain。"""
    text = head.decode("utf-8", "replace")
    if not text.strip():
        return "empty"
    is_wrapper = bool(FETCH_RE.search(text))
    has_menu = bool(MENU_RE.search(text))
    if is_wrapper and not has_menu:
        return "wrapper"
    if has_menu:
        return "menu"
    return "plain"


def _select_existing(probe: TargetProbe, paths: Sequence[str], tried: list[str],
                     s: _Search) -> tuple[str, str, list[str]]:
    """按顺序挑一个**真实可执行**的候选，下载壳排到最后。

    返回 (path, kind, notes)。规则：
      1. 运行时 `curl|bash` 的下载壳绝不优先给 PTY —— 只要还有真实本地副本，
         就跳过它（版本不固定，菜单结构也不受控）；
      2. 所有候选都是壳时仍然返回它，但带 note 提示先 core.update_project；
      3. 空文件 / 二进制 / 无 shebang 的候选直接跳过（不执行来源可疑的文件）。
    """
    paths = _dedupe(paths)
    if not paths:
        return "", "", []
    tried.extend(paths)
    stats = probe.stat_many(paths)
    existing = [p for p in paths if stats.get(p) and stats[p].exists]
    if not existing:
        return "", "", []
    heads = _read_heads(probe, existing)
    wrapper = ""
    wrappers: list[str] = []
    for path in existing:
        head = heads.get(path) or b""
        kind = _classify(head, path)
        if kind == "wrapper":
            wrapper = wrapper or path
            wrappers.append(path)
            continue
        if _looks_like_script(head, path):
            notes = [f"跳过下载壳 {w}（运行时 curl|bash 下载、未固定版本），"
                     f"改用本地真实脚本" for w in wrappers]
            return path, kind, notes
    if wrapper:
        return wrapper, "wrapper", [
            f"wrapper: {wrapper} 只是运行时从网络取上游脚本的壳（curl|bash），"
            f"会随上游漂移、未固定版本；建议先执行 core.update_project 固定源码"
            f"后再打开终端"]
    return "", "", []


def _glob_paths(probe: TargetProbe, roots: list[_Root], patterns: list[str],
                tried: list[str]) -> list[str]:
    hits: list[str] = []
    for root in roots:
        for pattern in patterns:
            if not pattern:
                continue
            tried.append(f"{posixpath.join(root.path, pattern)}（glob）")
            for hit in probe.glob(root.path, pattern):
                hit = _norm(hit)
                if hit and _is_under(hit, root.path) and hit not in hits:
                    hits.append(hit)
    return hits


def _looks_like_script(head: bytes, path: str) -> bool:
    """文件头合理性检查：有 shebang，或是文本型脚本后缀且不含 NUL。"""
    if not head:
        return False
    text = head.lstrip()
    first = text.split(b"\n", 1)[0].strip()
    if first.startswith(b"#!"):
        return True
    if path.endswith(SCRIPT_SUFFIXES) and b"\x00" not in head:
        return True
    return first.startswith(b"#") and b"\x00" not in head


def _verify(probe: TargetProbe, s: _Search, roots: list[_Root],
            path: str, static_paths: set[str]) -> ProbeStat:
    """确认命中的文件确实属于这个项目，且可当脚本执行。

    来源判定（provenance）：
      * manifest 里写死的绝对路径（不含任何占位符）是经过代码评审的静态内容，
        允许它落在项目根之外（例如 demo manifest 的 /tmp/demo_menu.sh）；
      * 由占位符插值、根目录拼接、glob 搜索得到的路径必须落在项目根内，
        防止用户参数把执行带到任意文件上。
    """
    stat = probe.stat_many([path]).get(path) or ProbeStat()
    if not stat.exists:
        raise s.not_found(f"路径在解析过程中消失: {path}")
    if stat.size == 0:
        raise s.not_found(f"{path} 是空文件，拒绝执行")
    if path not in static_paths and \
            not any(_is_under(path, root.path) for root in roots):
        allowed = ", ".join(r.path for r in roots)
        raise s.not_found(f"{path} 不在项目根目录内（{allowed}），"
                          f"拒绝执行来源不明的脚本（manifest 静态绝对路径除外）")
    if not _looks_like_script(probe.head(path, MAX_HEAD_BYTES), path):
        raise s.not_found(f"{path} 的内容不像脚本（无 shebang / 非文本），"
                          f"拒绝执行")
    return stat


def _ensure_exec_bit(probe: TargetProbe, s: _Search, path: str,
                     stat: ProbeStat, notes: list[str],
                     log: LogFn | None) -> bool:
    """缺执行位就用目标机上的 chmod 补上，并记录成 note。返回最终是否可执行。"""
    if stat.executable:
        return True
    try:
        fixed = probe.chmod_exec(path)
    except ScriptProbeError as e:
        notes.append(f"补执行位失败，将回退到解释器执行: {e}")
        s.log(log, "stderr", notes[-1])
        return False
    if fixed:
        stat = probe.stat_many([path]).get(path) or stat
        if stat.executable:
            notes.append(f"已为目标机上的脚本补执行位: {path}")
            s.log(log, "meta", notes[-1])
            return True
    notes.append(f"补执行位失败（文件系统只读？），将回退到解释器执行: {path}")
    s.log(log, "stderr", notes[-1])
    return False


def _build_argv(exec_spec: dict, path: str, data: dict, *, executable: bool,
                s: _Search, params: dict | None = None) -> tuple[list[str], dict]:
    """构造完全插值的 argv/env（复用执行层唯一的插值实现）。

    只有**动作参数**会额外导出成 PCC_PARAM_*（与 spec.build_argv 一致）；
    执行上下文（_scripts / _install_dir …）不进 env，避免把内部路径泄漏给脚本。
    """
    interpreter = str(_interp(exec_spec.get("interpreter") or "", data, s))
    argv = ([interpreter] if interpreter else []) + [path]
    # 条件参数（{"arg": ..., "when": "purge=1"}）走同一条展开逻辑：
    # 这里手动插值（要复用 _interp 的 root 校验），所以条件判断单独复用 arg_enabled。
    for arg in (exec_spec.get("args") or []):
        if isinstance(arg, dict):
            if not base_mod.arg_enabled(arg, data):
                continue
            arg = arg.get("arg", "")
        argv.append(_interp(arg, data, s))
    if not interpreter and not executable:
        # 解释器兜底：git 缓存丢执行位且 chmod 失败时仍然能跑
        argv.insert(0, "bash")
    env: dict = {}
    for key, value in (exec_spec.get("env") or {}).items():
        env[str(key)] = _interp(value, data, s)
    for key, value in (params or {}).items():
        if isinstance(value, (list, tuple)):
            continue
        env.setdefault(f"PCC_PARAM_{key.upper()}", str(value))
    return argv, env


def _where(path: str, roots: list[_Root], static_paths: set[str]) -> str:
    if path in static_paths:
        return "manifest"
    for root in roots:
        if root.kind == "_install_dir" and _is_under(path, root.path):
            return "install"
    return "cache"


# --------------------------------------------------------------------------- 同步
def _sync_via_builtin(executor: Executor, project_id: str, scripts_base: str,
                      manifests_dir: str, log: LogFn | None = None,
                      timeout: int = 900) -> bool:
    """复用 builtins 的 `project.sync`（git clone/fetch），不重写协议。"""
    from . import remote
    env = {"PCC_PROJECTS_DIR": _norm(scripts_base)} if scripts_base else {}
    result = remote.run_builtin(
        executor, "project.sync", {"_project": project_id},
        timeout=timeout, env=env,
        manifests_dir=manifests_dir or default_manifests_dir(),
        log_cb=lambda stream, line: log(stream, line) if log else None) or {}
    return bool(result.get("ok", True))


def make_sync(executor: Executor, *, scripts_base: str = "",
              manifests_dir: str = "", timeout: int = 900) -> SyncFn:
    """同步回调工厂（与 probe.sync_project 等价，供调用方显式注入）。"""

    def _sync(project_id: str) -> bool:
        return _sync_via_builtin(executor, project_id, scripts_base,
                                 manifests_dir, timeout=timeout)

    return _sync


def default_manifests_dir() -> str:
    from .config import CONFIG
    return os.environ.get("PCC_MANIFESTS") or CONFIG.manifests_dir


def apply_resolved(exec_spec: dict, resolved: Resolved) -> dict:
    """返回一份 exec 副本，`path` 换成目标机上真实存在的绝对路径。

    runner / api_pty 的接线方式：先 resolve_script，再用本函数替换 exec，
    然后照旧走既有的 build_argv（argv 的语义不变）。
    """
    out = dict(exec_spec or {})
    out["path"] = resolved.path
    return out


# --------------------------------------------------------------------------- 解析入口
def resolve_script(*args, project_id: str = "", exec_spec: dict | None = None,
                   params: dict | None = None, ctx: dict | None = None,
                   probe=None, allow_sync: bool = True,
                   project: dict | None = None, action_id: str = "",
                   executor: Executor | None = None,
                   manifests_dir: str | None = None,
                   sync: SyncFn | None = None,
                   log: LogFn | None = None) -> Resolved:
    """解析出目标机器上真正可执行的脚本，并构造好 argv/env。

    推荐的关键字调用（Lead 公开契约）::

        resolve_script(project_id=pid, exec_spec=act.exec, params=clean,
                       ctx=exec_desc, probe=make_probe(executor), allow_sync=True)

    同时兼容旧的位置参数调用 `resolve_script(pid, exec_spec, ctx, probe, ...)`，
    方便接线迁移。`params` 会覆盖 `ctx` 中的同名键（动作参数优先）。
    SSH 主机务必用 `make_probe(SSHExecutor(...))` 或自备的远端 probe；
    本模块不会对远端路径做任何本机文件系统检查。
    """
    if args:
        legacy = list(args)
        if len(legacy) < 4:
            raise TypeError(
                "resolve_script: 位置参数形式需要 (project_id, exec_spec, ctx, probe)")
        project_id = project_id or str(legacy[0])
        exec_spec = exec_spec if exec_spec is not None else legacy[1]
        ctx = ctx if ctx is not None else legacy[2]
        probe = probe if probe is not None else legacy[3]
    if not project_id:
        raise TypeError("resolve_script: project_id is required")
    if probe is None:
        raise TypeError("resolve_script: probe is required")
    if exec_spec is None:
        exec_spec = {}

    target_probe = _as_target_probe(probe)
    data = dict(ctx or {})
    data.update(params or {})

    kind = str(exec_spec.get("kind") or "")
    if isinstance(target_probe, LocalProbe) or \
            (isinstance(target_probe, ExecutorProbe) and target_probe.is_local):
        transport = "local"
    else:
        transport = "ssh"
    s = _Search(project_id=project_id, action_id=action_id,
                target=target_probe.label(), transport=transport,
                cache_root=_norm(str(data.get("_scripts") or "")))
    if kind and kind not in SCRIPT_EXEC_KINDS:
        raise s.not_found(f"exec.kind='{kind}' 不是脚本类动作（script/pty）")

    roots = _roots(project, data, s)
    candidates, absolute, static = _candidates(exec_spec, data, s)
    if not candidates:
        # 兼容旧 manifest：没有 path_candidates，就从 exec.path 推导。
        candidates, absolute, static = _legacy(exec_spec, data, roots, s)
        legacy_abs, legacy_static = _absolute_from_path(exec_spec, data, s)
        if legacy_abs:
            absolute = _dedupe(absolute + [legacy_abs])
            if legacy_static:
                static.add(legacy_abs)
    if not candidates and not absolute:
        raise s.not_found("exec 里既没有 path_candidates 也没有 path")

    sync_fn: SyncFn | None = sync
    if sync_fn is None and allow_sync:
        # 优先用调用方给的 executor + manifests_dir（能读到正确的 manifest 仓库）；
        # 只有拿不到 executor 时才退回 probe 自带的 sync_project。
        if executor is not None:
            sync_fn = make_sync(
                executor,
                scripts_base=_norm(str(data.get("_scripts_base")
                                       or posixpath.dirname(s.cache_root))),
                manifests_dir=manifests_dir or "")
        else:
            hook = getattr(target_probe, "sync_project", None)
            if callable(hook):
                sync_fn = hook

    tried = s.tried
    globs = _dedupe([str(_interp(g, data, s))
                     for g in (exec_spec.get("search_globs") or [])])
    hit, hit_kind, notes = _select_existing(
        target_probe, _stage_paths(roots, candidates, absolute), tried, s)
    if not hit and globs:
        hit, hit_kind, notes = _select_existing(
            target_probe, _glob_paths(target_probe, roots, globs, tried),
            tried, s)

    synced = False
    sync_note = ""
    if not hit and allow_sync and sync_fn is not None:
        s.log(log, "meta", f"{project_id}: 目标机上没有找到脚本，"
                           f"先「同步内核源码」到缓存后重试")
        try:
            outcome = sync_fn(project_id)
        except Exception as e:  # noqa: BLE001 - 同步失败要变成可读的 ScriptNotFound
            s.log(log, "stderr", f"{project_id}: 源码同步失败: {e}")
            outcome = False
        if outcome:
            synced = True
            sync_note = f"已同步 {project_id} 源码到 {s.cache_root or '缓存目录'}"
            s.log(log, "meta", sync_note)
        else:
            s.log(log, "meta", f"{project_id}: 源码同步未执行或未成功")
        # 只重试一次；同步写的是缓存根，所以顺序从缓存开始。
        hit, hit_kind, notes = _select_existing(
            target_probe, _stage_paths(roots, candidates, absolute), tried, s)
        if not hit and globs:
            hit, hit_kind, notes = _select_existing(
                target_probe, _glob_paths(target_probe, roots, globs, tried),
                tried, s)

    if not hit:
        reason = "源码缓存里也没有该脚本"
        if allow_sync and sync_fn is None:
            reason += "（未提供同步回调，已跳过源码同步）"
        raise s.not_found(reason)

    stat = _verify(target_probe, s, roots, hit, static)
    if sync_note:
        notes.insert(0, sync_note)
    if hit_kind == "wrapper":
        for note in list(notes):
            s.log(log, "stderr", note)
    executable = _ensure_exec_bit(target_probe, s, hit, stat, notes, log)
    argv, env = _build_argv(exec_spec, hit, data, executable=executable, s=s,
                            params=params)
    root = next((r for r in roots if _is_under(hit, r.path)), None)
    where = _where(hit, roots, static)
    candidate = _candidate_for(hit, candidates, root) if root else \
        posixpath.basename(hit)
    note = (f"{project_id}/{action_id or '-'}: 脚本解析 -> {hit}"
            f"（{where}/{root.kind if root else 'manifest'}，"
            f"{len(dict.fromkeys(tried))} 个路径）")
    notes.append(note)
    s.log(log, "meta", note)
    return Resolved(
        path=hit, argv=argv, env=env, where=where, notes=notes,
        project_id=project_id, candidate=candidate,
        root_kind=root.kind if root else "", root_path=root.path if root else "",
        target=target_probe.label(), transport=transport, synced=synced,
        tried_paths=tuple(dict.fromkeys(tried)))


def _candidate_for(path: str, candidates: Sequence[str],
                   root: _Root | None) -> str:
    """命中路径对应的相对候选（用于日志与审计）。"""
    if root is not None:
        for rel in candidates:
            if _join(root.path, rel) == path:
                return rel
    return posixpath.basename(path)
