"""配置原文只读查看（PCC 2.1）。

边界（与 D-004 一致）：
  * **只读**：不写、不改、不生成任何内核配置，只把内核自己已经落盘的文件读出来。
  * **白名单**：只允许 manifest 中该角色声明的 `config_path` 之下的路径，
    用 realpath 判定，杜绝 `..` 与符号链接越界。
  * **不经 shell**：列表与读取都通过 `python3 -c <单行 base64 程序>` + argv 完成，
    目标机不需要安装任何东西（与 scripts.py 同一套做法）。
  * **默认脱敏**：API 默认把口令类字段替换成 `***`；要看原值必须显式传
    `redact=0`（由已鉴权的管理员主动选择）。
"""

from __future__ import annotations

import json
import os
import posixpath
from typing import Iterable

from . import role as role_mod
from . import transport, util
from .scripts import _py_cmd

#: 只迁移文本类配置；二进制（二进制内核、证书、tar 包）不在查看范围
CONFIG_EXTS = (".json", ".yaml", ".yml", ".conf", ".env", ".txt", ".toml", ".ini")

#: 单次读取上限（字节）。超过就截断并标记 truncated。
MAX_BYTES = 256 * 1024

#: 单次列表上限
MAX_FILES = 400

#: 默认脱敏的键（JSON/YAML 的 key、URI 的 query 参数都适用）
_SECRET_KEYS = (
    "password", "passwd", "pass", "pwd", "secret", "private-key", "private_key",
    "privatekey", "psk", "token", "auth", "uuid", "api-key", "apikey",
    "api_key", "password_hash", "passwd_hash", "short-id", "shortid", "session",
)


_VIEW_PY = r'''
import json, os, sys

mode = sys.argv[1]
roots = json.loads(sys.argv[2])
arg = sys.argv[3] if len(sys.argv) > 3 else ""
limit = int(sys.argv[4]) if len(sys.argv) > 4 else 262144
EXTS = %(exts)s
MAXN = %(maxn)d


def _norm_root(r):
    """root 归一：realpath 后去掉尾部分隔符；根目录本身仍是 "/"。

    边界退化（审核发现）：root="/" 时 `rr + os.sep` == "//"，根下任何文件
    startswith("//") 都是 False → 配成根路径的 config_path 反而全被拒。
    """
    rr = os.path.realpath(r)
    if rr == os.sep:
        return os.sep
    return rr.rstrip(os.sep) or os.sep


def inside(path):
    rp = os.path.realpath(path)
    for r in roots:
        rr = _norm_root(r)
        if rr == os.sep:
            # 纵深防御："/" **不是**合法配置根。根目录里"一切绝对路径都算在根内"，
            # 放行它等于放行整机（/etc/shadow、/root/.ssh 全部可读）。
            # 控制端 roots_for() 已经拒绝过浅的根，这里是第二道闸：即使那层校验
            # 被绕过（旧 manifest、直接调 reader、参数被篡改），根也不会放行。
            continue
        if rp == rr or rp.startswith(rr + os.sep):
            return True
    return False


if mode == "list":
    out = []
    for r in roots:
        if os.path.isfile(r):
            if inside(r):
                try:
                    st = os.stat(r)
                    out.append({"path": r, "size": st.st_size, "mtime": int(st.st_mtime)})
                except OSError:
                    pass
            continue
        if not os.path.isdir(r):
            continue
        base_depth = r.rstrip(os.sep).count(os.sep)
        for dp, dns, fns in os.walk(r):
            if dp.rstrip(os.sep).count(os.sep) - base_depth >= 2:
                dns[:] = []
                continue
            dns[:] = [d for d in dns if not d.startswith(".") and d != "__pycache__"]
            for fn in sorted(fns):
                if fn.startswith("."):
                    continue
                if not fn.lower().endswith(EXTS):
                    continue
                p = os.path.join(dp, fn)
                # 逐个校验：walk 出来的条目**不代表**它真的在根之内 ——
                # 指向根外的符号链接会以链接名出现在列表里（泄露存在性与大小），
                # 直到用户点击读取才被 read 阶段的 inside() 拒绝（审核发现）。
                # 判定用 realpath，所以"链接到根内"的文件仍然列出（那是合法的）。
                if not inside(p):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out.append({"path": p, "size": st.st_size, "mtime": int(st.st_mtime)})
                if len(out) >= MAXN:
                    break
            if len(out) >= MAXN:
                break
        if len(out) >= MAXN:
            break
    out.sort(key=lambda x: x["path"])
    print(json.dumps({"files": out}, ensure_ascii=False))
    sys.exit(0)

# ---- read
if not inside(arg):
    print(json.dumps({"error": "path_not_allowed"}))
    sys.exit(0)
if not os.path.isfile(arg):
    print(json.dumps({"error": "not_found"}))
    sys.exit(0)
try:
    st = os.stat(arg)
    with open(arg, "rb") as fh:
        data = fh.read(limit + 1)
except OSError as exc:
    print(json.dumps({"error": "unreadable", "message": str(exc)[:200]}))
    sys.exit(0)
print(json.dumps({
    "text": data[:limit].decode("utf-8", "replace"),
    "size": st.st_size,
    "mtime": int(st.st_mtime),
    "truncated": len(data) > limit,
}, ensure_ascii=False))
''' % {"exts": repr(CONFIG_EXTS), "maxn": MAX_FILES}

_PY_VIEW_CMD = _py_cmd(_VIEW_PY)


# --------------------------------------------------------------------------- 工具
#: 配置根允许的最小深度（归一化后相对 "/" 的层数）。
#: 深度 < 2 的根 —— "/"、"/etc"、"/usr"、"/root"、"/home"、"/var"、"/opt"、"/tmp"
#: —— 等于把整机或整个系统目录交给只读接口。当前 manifest 没有这种值，
#: 但 manifest 是外部数据，写错或被改坏时不能靠"没人会这么写"兜底，
#: 所以这里必须自己有防线（纵深防御第一层；第二层在 `_VIEW_PY.inside()`）。
MIN_ROOT_DEPTH = 2

#: 根被拒绝时的固定原因文案（复核要求锁定，测试依赖它）
ROOT_TOO_SHALLOW_REASON = "根路径不合规（过浅），已拒绝"


def path_depth(path: str) -> int:
    """归一化后相对 "/" 的路径层数："/" → 0、"/etc" → 1、"/etc/hysteria" → 2。

    `config_path` 永远是**目标机**的 POSIX 路径，所以用 posixpath 归一化
    （不依赖控制端的 os.sep），`/etc/../etc/./hysteria` 也能收敛到 `/etc/hysteria`。
    非绝对路径返回 -1：根必须是绝对路径，否则 realpath 会按目标机当前工作目录
    解析，"根"就由运行时环境决定了，不可复核。
    """
    if not path or not path.startswith("/"):
        return -1
    norm = posixpath.normpath(path)
    if norm == "/":
        return 0
    return len([seg for seg in norm.split("/") if seg])


def root_allowed(path: str) -> bool:
    """根的合理性校验：绝对路径 + 深度 >= `MIN_ROOT_DEPTH`。

    单文件形态的 `config_path`（如 `/root/catmi/hy2_client/current.yaml`）
    按同一口径算深度（= 4），天然通过。
    """
    return path_depth(path) >= MIN_ROOT_DEPTH


def declared_config_path(reg, project_id: str, want_role: str) -> str:
    """manifest 里该角色声明的 `config_path`（原样返回，**未做**合规校验）。"""
    proj = reg.project(project_id) if reg is not None else None
    if proj is None:
        return ""
    node = (proj.roles or {}).get(want_role) or {}
    return (node.get("config_path") or "").strip()


def roots_for(reg, project_id: str, want_role: str) -> list[str]:
    """manifest 里该角色的配置根（目录或单文件）。找不到就是空列表，由调用方报错。

    只接受**绝对路径**且归一化后**深度 >= 2** 的根：`/`、`/etc`、`/tmp` 这类
    过浅/系统级目录一律拒绝（放行它们等于放行整机，见 `_VIEW_PY.inside()`）。
    正常 manifest 的 `/etc/hysteria`、`/root/catmi/mihomo/conf`、
    `/opt/sb-client/conf` 都是深度 >= 2，行为不变。
    """
    path = declared_config_path(reg, project_id, want_role)
    if not path or not root_allowed(path):
        return []
    return [path]


def redact_text(text: str) -> str:
    """把口令类字段的值替换成 ***。只做文本替换，不解析配置结构。

    三个必须同时成立的约束：
      1. **不能破坏内容**：JSON 里带转义引号的值（`"a\"b"`）必须整体替换，
         否则会把后面的字符留在原地，产生非法 JSON/半截内容（审核发现过）。
      2. **覆盖主要形态**：JSON/YAML 的 key、URI 的 query、URI 的 userinfo。
      3. 宁可多遮：配置文件是给人看的，遮错了只是少看一眼，漏了就是泄漏。
    """
    import re

    keys = "|".join(re.escape(k) for k in _SECRET_KEYS)

    # ① JSON / YAML:  "password": "x"  /  password: x  /  - pwd: 'x'
    #    值的引号形式要支持转义："(?:\.|[^"\])*"
    quoted = r'"(?:\\.|[^"\\])*"'
    simple = r"'[^']*'"
    bare = r"[^\s,#}\]&]+"
    text = re.sub(
        r'(?i)(["\']?(?:%s)["\']?\s*[:=]\s*)(%s|%s|%s)' % (keys, quoted, simple, bare),
        lambda m: m.group(1) + '"***"', text)

    # ② URI query / env:  password=x&   PASSWORD=y
    text = re.sub(r"(?i)\b(%s)=([^&\s\"']+)" % keys, lambda m: m.group(1) + "=***", text)

    # ③ URI userinfo:  scheme://user:Secret@host  （user 保留，密码遮掉）
    text = re.sub(r"(?i)(\b[a-z][a-z0-9+.\-]*://[^/\s:@]+:)([^@\s/]+)(@)",
                  lambda m: m.group(1) + "***" + m.group(3), text)
    return text


def _run(cfg, host: dict, mode: str, roots: Iterable[str], arg: str, limit: int):
    ex = transport.executor_for_host(host)
    argv = ["python3", "-c", _PY_VIEW_CMD, mode, json.dumps(list(roots)), arg, str(limit)]
    res = ex.run(argv, timeout=30)
    out = (res.stdout or "").strip()
    if not out:
        raise RuntimeError((res.stderr or "empty output").strip()[:400])
    try:
        return json.loads(out.splitlines()[-1])
    except ValueError:
        raise RuntimeError("unexpected reader output")


def list_configs(ctx, host: dict, project_id: str, want_role: str) -> dict:
    declared = declared_config_path(ctx.reg, project_id, want_role)
    roots = roots_for(ctx.reg, project_id, want_role)
    if not roots:
        if declared:
            # 声明了、但根不合规：**不能**降级成"未声明"，否则看起来像 manifest
            # 没配，把一次真实的过浅根（或被改坏的 manifest）掩盖掉。
            return {"files": [], "roots": [], "reason": ROOT_TOO_SHALLOW_REASON}
        return {"files": [], "roots": [], "reason": "manifest 未声明该角色的 config_path"}
    data = _run(ctx.cfg, host, "list", roots, "", MAX_BYTES)
    files = data.get("files") or []
    for f in files:
        f["name"] = os.path.basename(f.get("path") or "")
        f["size_h"] = util.human_bytes(f.get("size") or 0)
    return {"files": files, "roots": roots}


def read_config(ctx, host: dict, project_id: str, want_role: str,
                path: str, redact: bool = True) -> dict:
    declared = declared_config_path(ctx.reg, project_id, want_role)
    roots = roots_for(ctx.reg, project_id, want_role)
    if not roots:
        if declared:
            raise util.ApiError(400, "root_not_allowed",
                                "config_path 根不合规（过浅或非绝对路径），已拒绝")
        raise util.bad_request("manifest 未声明该角色的 config_path")
    path = (path or "").strip()
    if not path:
        raise util.bad_request("path is required")
    data = _run(ctx.cfg, host, "read", roots, path, MAX_BYTES)
    err = data.get("error")
    if err == "path_not_allowed":
        raise util.ApiError(400, "path_not_allowed",
                            "only files under this project's config_path can be read")
    if err == "not_found":
        raise util.not_found("config file not found")
    if err:
        raise util.ApiError(400, "unreadable", data.get("message") or err)
    text = data.get("text") or ""
    if redact:
        text = redact_text(text)
    return {
        "path": path,
        "name": os.path.basename(path),
        "text": text,
        "size": data.get("size") or 0,
        "size_h": util.human_bytes(data.get("size") or 0),
        "mtime": data.get("mtime"),
        "truncated": bool(data.get("truncated")),
        "redacted": bool(redact),
    }


def ensure_role_matches(want_role: str | None) -> str:
    """单机双角色：只允许查看**本实例**角色的配置（严格分离）。"""
    side = (want_role or "").strip().lower() or role_mod.current()
    if side not in role_mod.VALID:
        raise util.bad_request(f"invalid role '{side}'")
    if side != role_mod.current():
        raise util.ApiError(403, "role_mismatch",
                            f"this instance runs as '{role_mod.current()}', "
                            f"it cannot read '{side}' configs",
                            {"current": role_mod.current(), "requested": side})
    return side
