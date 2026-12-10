"""在远端主机执行 builtin（取消 Agent 之后的必需能力）。

为什么需要它：`service.*`、`config.validate`、`project.sync`、`share.*`
这些动作原来是 Agent 内部函数，必须在**目标主机上**运行才有意义
（读的是那台机器的 systemd、配置文件和原项目目录）。

实现方式：把服务端的只读实现（readers/proc/spec/builtins）打包成自解压 Python
脚本，通过 SSH 的 stdin 送过去，用目标机自带的 `python3` 执行 ——
**目标机不需要安装任何东西**，落地即删（临时目录）。

输出协议（按行，前缀 \x01 避免和真实日志混淆）：
  \x01L<stream>\x01<line>     日志
  \x01P<pct>\x01<note>        进度
  \x01R\x01<json>             结果
  \x01E\x01<traceback>        失败
"""
from __future__ import annotations

import base64
import io
import json
import os
import tarfile

# 需要送到远端的模块（全部只依赖标准库）
# `nodename.py` 被 builtins 在模块级 import（删除时名字归一化 / 兜底变体），
# 所以必须一起进 payload —— 少一个文件，远端所有 builtin 都会 ImportError。
_MODULES = ("builtins.py", "nodename.py", "uninstall.py", "proc.py", "readers.py",
            "spec.py", "exec/base.py")
_cache: dict[str, str] = {}


def payload_modules(pcc_dir: str, manifests_dir: str | None = None) -> str:
    """把执行所需模块（+ 可选 manifest 元数据）打成 base64 的 tar.gz。"""
    key = f"{pcc_dir}|{manifests_dir or ''}"
    if key in _cache:
        return _cache[key]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        def add(name: str, content: str) -> None:
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))

        add("pcc/__init__.py", "")
        add("pcc/exec/__init__.py", "")
        for rel in _MODULES:
            src = os.path.join(pcc_dir, rel)
            with open(src, "r", encoding="utf-8") as fh:
                add("pcc/" + rel, fh.read())
        # 远端也要能读到 project.repository（project.sync 需要），
        # 所以把 manifest 一起送过去；解包后 PCC_MANIFESTS 指向它。
        if manifests_dir and os.path.isdir(manifests_dir):
            add("manifests/projects/.keep", "")
            for fn in sorted(os.listdir(os.path.join(manifests_dir, "projects"))):
                if not fn.endswith(".json"):
                    continue
                path = os.path.join(manifests_dir, "projects", fn)
                with open(path, "r", encoding="utf-8") as fh:
                    add("manifests/projects/" + fn, fh.read())
    _cache[key] = base64.b64encode(buf.getvalue()).decode("ascii")
    return _cache[key]


BOOTSTRAP = '''\
import base64, io, json, os, sys, tarfile, tempfile, traceback
TAR = """{tar}"""
NAME = {name!r}
PARAMS = json.loads({params!r})
ENV = json.loads({env!r})

root = tempfile.mkdtemp(prefix="pcc-builtin-")
with tarfile.open(fileobj=io.BytesIO(base64.b64decode(TAR)), mode="r:gz") as tf:
    tf.extractall(root)
sys.path.insert(0, root)
if os.path.isdir(os.path.join(root, "manifests")):
    os.environ["PCC_MANIFESTS"] = os.path.join(root, "manifests")


def _emit(prefix, a, b=None):
    line = "\\x01" + prefix + "\\x01" + str(a)
    if b is not None and str(b) != "":
        line += "\\x01" + str(b)
    sys.stdout.write(line + "\\n")
    sys.stdout.flush()

def log_cb(stream, line):
    _emit("L", stream, str(line).replace("\\x01", " ").replace("\\n", " "))

def progress_cb(pct, note=""):
    _emit("P", pct, str(note).replace("\\x01", " "))

try:
    for k, v in ENV.items():
        if v:
            import os
            os.environ[k] = str(v)
    from pcc import builtins as bi
    fn = bi.BUILTINS.get(NAME)
    if fn is None:
        raise RuntimeError("unknown builtin: " + str(NAME))
    result = fn(dict(PARAMS), log_cb, progress_cb) or {{}}
    _emit("R", json.dumps(result, ensure_ascii=False, default=str))
except Exception:
    _emit("E", traceback.format_exc())
    sys.exit(1)
finally:
    # 目标机零残留：payload 解包出来的临时目录用完即删（否则每跑一次留一个
    # /tmp/pcc-builtin-XXXX 目录，长期会把 /tmp 撑满）
    try:
        import shutil
        shutil.rmtree(root, ignore_errors=True)
    except Exception:
        pass
'''


def build_script(name: str, params: dict, env: dict | None = None,
                 pcc_dir: str | None = None, manifests_dir: str | None = None) -> str:
    """生成可以在目标机上用 `python3 -` 直接执行的脚本。"""
    if pcc_dir is None:
        pcc_dir = os.path.dirname(os.path.abspath(__file__))
    return BOOTSTRAP.format(tar=payload_modules(pcc_dir, manifests_dir), name=name,
                            params=json.dumps(params, ensure_ascii=False, default=str),
                            env=json.dumps(env or {}, ensure_ascii=False))


def parse_output(text: str) -> tuple[dict | None, str, list[tuple[str, str]], int | None]:
    """解析远端输出：返回 (结果, 错误, 日志行, 最后进度)。"""
    result = None
    error = ""
    lines: list[tuple[str, str]] = []
    progress = None
    for raw in (text or "").splitlines():
        if not raw.startswith("\x01"):
            if raw.strip():
                lines.append(("stdout", raw))
            continue
        parts = raw.split("\x01")
        kind = parts[1] if len(parts) > 1 else ""
        if kind == "L" and len(parts) >= 3:
            lines.append((parts[2] or "stdout", "\x01".join(parts[3:]).rstrip("\x01")))
        elif kind == "P" and len(parts) >= 3:
            try:
                progress = int(float(parts[2]))
            except ValueError:
                progress = None
        elif kind == "R" and len(parts) >= 3:
            try:
                result = json.loads("\x01".join(parts[2:]).rstrip("\x01"))
            except Exception:
                result = None
        elif kind == "E":
            error = "\x01".join(parts[2:]).rstrip("\x01") or "remote builtin failed"
    return result, error, lines, progress


def run_builtin(ex, name: str, params: dict, timeout: int = 900,
                log_cb=lambda s, l: None, progress_cb=lambda p, n="": None,
                env: dict | None = None, manifests_dir: str | None = None) -> dict:
    """通过执行器在目标主机跑 builtin；返回 builtin 的结果字典。"""
    script = build_script(name, params, env, manifests_dir=manifests_dir)
    res = ex.run(["python3", "-"], stdin_data=script, timeout=timeout)
    out = res.stdout or ""
    result, error, lines, progress = parse_output(out)
    for stream, line in lines:
        log_cb(stream, line)
    if progress is not None:
        progress_cb(progress)
    if error:
        raise RuntimeError(error.strip().splitlines()[-1][:500] + f"\n{error}")
    if res.exit_code != 0 and result is None:
        raise RuntimeError(f"远端 builtin {name} 退出码 {res.exit_code}")
    return result or {}
