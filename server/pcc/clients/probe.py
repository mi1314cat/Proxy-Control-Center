"""只读探测底座：命令留痕、systemd/网络事实、安装目录定位、配置文件读取。

为什么要有这一层（Phase 5 修复的教训）：
  * 之前每个 Adapter 各自写死一个路径、各自 `ss` 里 grep 进程名，结果 CC 上
    **四个分发面 + 多个内核进程**互相串（18190 被认成 8095，hy2 的 realm-lab
    测试进程被认成客户端内核）。
  * 现在统一成三条规则：
      1. 安装目录：显式候选目录 → systemd 单元 ExecStart 推导 → PATH 二进制；
      2. 监听端口：只看「属于该 systemd 单元的进程树」，不按进程名猜；
      3. 每条命令都写进 evidence（argv / 退出码 / 耗时 / 目的），
         这是用户要求的「执行目标证明」——目标机 hostname 也从目标机读。
  * 读不到的事实一律留空并写进 field_errors，**绝不用默认值或别的主机数据顶替**。
"""
from __future__ import annotations

import os
import re
import shlex
import time

# 单条证据命令最多保留多少字符（脚本类命令会很长，截断但保留可读前缀）
MAX_CMD_TEXT = 2000
MAX_EVIDENCE_STEPS = 80

_SECTION_RE = re.compile(r"^@@([A-Z0-9_]+)@@(.*)$")


# --------------------------------------------------------------------------- 记录器
class Probe:
    """一次客户端探测的上下文：执行 + 留痕 + 事实缓存。"""

    def __init__(self, executor, client_id: str = ""):
        self.ex = executor
        self.client_id = client_id
        self.steps: list[dict] = []
        self.notes: list[str] = []
        self.hostname = ""
        self.backend = ""
        self.target = ""
        self.started_at = time.time()
        self.finished_at: float | None = None
        # 本次探测「实际读过」和「尝试过但不存在」的路径（给证据块用）
        self.read_paths: list[str] = []
        self.tried_paths: list[str] = []
        # Adapter 读完配置后回填：证据块里要能直接看到「真正读的配置路径」
        self.config_path: str = ""
        self._net_cache: dict | None = None
        self._units: dict[str, dict] = {}

    # ------------------------------------------------------------------ 执行
    def run(self, argv: list[str], purpose: str = "", timeout: int = 20):
        """执行一条只读命令并留痕。执行后端自身抛错时先留痕再抛出（整客户端 failed）。"""
        t0 = time.time()
        try:
            res = self.ex.run(argv, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            dur = int((time.time() - t0) * 1000)
            self._record(argv, purpose, dur, -1, False, f"{type(e).__name__}: {e}")
            raise
        dur = int((time.time() - t0) * 1000)
        self._record(argv, purpose, dur, res.exit_code, res.ok, "")
        if res.backend:
            self.backend = res.backend or self.backend
        if res.target:
            self.target = res.target or self.target
        if res.stdout:
            m = re.search(r"@@HOSTNAME@@(.*)", res.stdout)
            if m:
                self.hostname = m.group(1).strip()
        return res

    def bash(self, script: str, purpose: str = "", timeout: int = 20):
        return self.run(["bash", "-c", script], purpose=purpose, timeout=timeout)

    def _record(self, argv, purpose, dur_ms, code, ok, error) -> None:
        if len(self.steps) >= MAX_EVIDENCE_STEPS:
            return
        cmd = shlex.join(argv)
        if len(cmd) > MAX_CMD_TEXT:
            cmd = cmd[:MAX_CMD_TEXT] + " …(截断)"
        self.steps.append({
            "seq": len(self.steps) + 1, "argv": cmd, "purpose": purpose,
            "exit": int(code), "ok": bool(ok), "ms": int(dur_ms),
            "error": error,
        })

    # ------------------------------------------------------------------ 输出解析
    @staticmethod
    def text(res) -> str:
        return (getattr(res, "stdout", "") or "") if getattr(res, "ok", False) else ""

    def facts(self, script: str, purpose: str = "", timeout: int = 25) -> dict[str, str]:
        """跑一段「@@KEY@@值」脚本并解析成字典。"""
        return parse_sections(self.text(self.bash(script, purpose=purpose, timeout=timeout)))

    # ------------------------------------------------------------------ 网络
    def net(self, purpose: str = "读取监听端口与进程树") -> dict:
        """一次拿到 ss 监听表 + 进程父子关系（避免多条命令各自猜归属）。"""
        if self._net_cache is not None:
            return self._net_cache
        script = (
            'ss -lntup 2>/dev/null || ss -lntp 2>/dev/null || echo "@@SSFAIL@@"; '
            'printf "@@PS@@\\n"; '
            'ps -eo pid=,ppid= 2>/dev/null || true'
        )
        r = self.bash(script, purpose=purpose)
        out = self.text(r)
        if "@@PS@@" in out:
            ss_part, _, ps_part = out.partition("@@PS@@")
        else:
            ss_part, ps_part = out, ""
        rows = parse_ss(ss_part)
        ppid: dict[int, int] = {}
        for line in ps_part.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].lstrip("-").isdigit():
                ppid[int(parts[0])] = int(parts[1])
        self._net_cache = {"listeners": rows, "ppid": ppid}
        return self._net_cache

    # ------------------------------------------------------------------ 单元
    def unit(self, name: str) -> dict:
        """systemd 单元事实；不存在也返回 loaded=False（不抛错）。同一次探测内缓存。"""
        if name in self._units:
            return self._units[name]
        r = self.run([
            "systemctl", "show", name, "--no-pager",
            "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
            "-p", "MainPID", "-p", "UnitFileState", "-p", "FragmentPath",
            "-p", "ExecStart",
        ], purpose=f"读取 systemd 单元 {name}")
        info = parse_kv(self.text(r))
        try:
            main_pid = int(info.get("MainPID") or 0)
        except Exception:
            main_pid = 0
        out = {
            "name": name,
            "loaded": info.get("LoadState") == "loaded",
            "load_state": info.get("LoadState", ""),
            "active": info.get("ActiveState", ""),
            "sub": info.get("SubState", ""),
            "main_pid": main_pid,
            "unit_file_state": info.get("UnitFileState", ""),
            "fragment_path": info.get("FragmentPath", ""),
            "exec_start": info.get("ExecStart", ""),
            "exec_paths": unit_exec_paths(info.get("ExecStart", "")),
            "exit": int(getattr(r, "exit_code", -1)),
        }
        self._units[name] = out
        return out

    # ------------------------------------------------------------------ 路径
    def resolve_install(self, dirs: list[str], *, unit: str = "",
                        markers: tuple[str, ...] = (),
                        binaries: tuple[str, ...] = (),
                        purpose: str = "") -> dict:
        """定位安装目录：候选目录 → 单元 ExecStart 推导 → PATH 二进制。

        返回 {"dir","how","tried","binary","unit_used"}；
        三者都失败时 dir="" 且 how=""，由调用方决定 not_installed。
        """
        tried = list(dirs)
        hit = self._first_dir(dirs, purpose=purpose or "候选安装目录检测")
        if hit:
            return {"dir": hit, "how": "candidate", "tried": tried,
                    "binary": "", "unit_used": ""}

        unit_used = ""
        if unit:
            info = self.unit(unit)
            if info["loaded"]:
                unit_used = unit
                bases = path_prefixes(info["exec_paths"])
                candidates = [b for b in bases if b not in tried]
                tried.extend(candidates)
                if candidates:
                    hit = self._first_dir(candidates, markers=markers,
                                          purpose=f"按单元 {unit} 的 ExecStart 推导安装目录")
                    if hit:
                        return {"dir": hit, "how": "unit", "tried": tried,
                                "binary": "", "unit_used": unit_used}

        for b in binaries:
            r = self.bash('command -v %s 2>/dev/null || true' % shlex.quote(b),
                          purpose=f"PATH 中查找二进制 {b}")
            path = (self.text(r) or "").strip().splitlines()
            if path and path[0].startswith("/"):
                return {"dir": "", "how": "path", "tried": tried,
                        "binary": path[0], "unit_used": unit_used}
        return {"dir": "", "how": "", "tried": tried, "binary": "",
                "unit_used": unit_used}

    def _first_dir(self, dirs: list[str], *, markers: tuple[str, ...] = (),
                   purpose: str = "") -> str:
        if not dirs:
            return ""
        # 直接用字面量，别用 shell 变量（历史 bug：$d 未定义输出空行）
        checks = []
        for d in dirs:
            cond = f'[ -d {shlex.quote(d)} ]'
            if markers:
                # 标记文件只要命中一个就够了（不同版本的项目目录结构略有差异）
                ors = " || ".join(f'[ -e {shlex.quote(d + "/" + m)} ]'
                                  for m in markers)
                cond += f" && ( {ors} )"
            checks.append(f"if {cond}; then echo {shlex.quote(d)}; exit 0; fi")
        script = "; ".join(checks) + "; exit 0"
        r = self.bash(script, purpose=purpose or "候选目录检测")
        lines = [x.strip() for x in (self.text(r) or "").splitlines() if x.strip()]
        return lines[0] if lines else ""

    # ------------------------------------------------------------------ 文件
    def read_file(self, path: str, limit: int = 262144, purpose: str = "") -> dict:
        """读一个文件：返回 {exists,size,text,truncated,path}；不存在的路径不报错。"""
        files = self.read_files([path], limit_each=limit, purpose=purpose)
        item = files[0]
        if item["exists"]:
            self.read_paths.append(path)
        else:
            self.tried_paths.append(path)
        return item

    def read_files(self, paths: list[str], *, limit_each: int = 65536,
                   total_limit: int = 524288, purpose: str = "") -> list[dict]:
        """一条命令批量读若干文件（配置预览 / 事实解析共用，避免 N 次 SSH）。"""
        if not paths:
            return []
        script = (
            'for f in "$@"; do '
            'printf "%s\\n" "@@FILE@@$f"; '
            'if [ -f "$f" ]; then '
            'printf "%s\\n" "@@SIZE@@$(wc -c < "$f" 2>/dev/null)"; '
            'printf "%s\\n" "@@BODY@@"; '
            'head -c ' + str(int(limit_each)) + ' -- "$f" 2>/dev/null; '
            'printf "\\n%s\\n" "@@END@@"; '
            'elif [ -e "$f" ]; then printf "%s\\n" "@@NOTFILE@@"; '
            'else printf "%s\\n" "@@MISSING@@"; fi; '
            'done; exit 0'
        )
        argv = ["bash", "-c", script, "_"] + [str(p) for p in paths]
        r = self.run(argv, purpose=purpose or "读取文件")
        items = parse_files(self.text(r), paths, limit_each=limit_each,
                            total_limit=total_limit)
        for item in items:
            if item.get("exists"):
                if item["path"] not in self.read_paths:
                    self.read_paths.append(item["path"])
            elif item["path"] not in self.tried_paths:
                self.tried_paths.append(item["path"])
        return items

    # ------------------------------------------------------------------ 证据
    def evidence(self) -> dict:
        """执行目标证明。hostname 必须来自目标机；读不到就留空并记 note。"""
        if not self.hostname:
            try:
                r = self.bash("hostname", purpose="读取目标主机名 hostname")
                lines = [x.strip() for x in (self.text(r) or "").splitlines() if x.strip()]
                self.hostname = lines[0] if lines else ""
            except Exception as e:  # noqa: BLE001
                self.notes.append(f"读取 hostname 失败：{type(e).__name__}: {e}")
                self.hostname = ""
        self.finished_at = time.time()
        return {
            "client_id": self.client_id,
            "target_host": self.hostname or "",
            "transport": self.backend or getattr(self.ex, "name", "") or "",
            "transport_target": self.target or "",
            "hostname_command": "hostname（在目标机上执行）",
            "config_path": self.config_path or "",
            "executor": type(self.ex).__name__,
            "started_at": round(self.started_at, 3),
            "finished_at": round(self.finished_at, 3),
            "duration_ms": int((self.finished_at - self.started_at) * 1000),
            "command_count": len(self.steps),
            "commands": list(self.steps),
            "read_paths": list(self.read_paths),
            "tried_paths": list(self.tried_paths),
            "notes": list(self.notes),
        }


# --------------------------------------------------------------------------- 纯函数
def parse_sections(text: str) -> dict[str, str]:
    """解析 ``@@KEY@@value`` 分节输出（value 可跨行）。"""
    out: dict[str, str] = {}
    cur: str | None = None
    for line in (text or "").splitlines():
        m = _SECTION_RE.match(line)
        if m:
            cur = m.group(1)
            out[cur] = m.group(2)
        elif cur is not None:
            out[cur] = out[cur] + "\n" + line
    return {k: v.strip("\n") for k, v in out.items()}


def parse_kv(text: str) -> dict[str, str]:
    """解析 ``k=v`` 行（systemctl show 的输出）。"""
    out = {}
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip():
            out[k.strip()] = v.strip()
    return out


def parse_ss(text: str) -> list[dict]:
    """解析 ``ss -lntup`` / ``ss -lntp``：返回 [{bind,port,proto,pids,processes,state}]。

    注意两种列布局（这是真机踩到的坑）：
      * ``ss -lntp``            → 第 1 列就是 State，本地地址在第 4 列；
      * ``ss -lntup``（带 -u）  → 多出 Netid 列（tcp/udp），State 顺移到第 2 列，
                                 本地地址在第 5 列。按固定列号解析会把 "0" 当成地址。
    只按「pid 归属」判断属于哪个客户端，不做进程名模糊匹配。
    """
    out = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        netid = ""
        if parts[0] in ("tcp", "udp", "raw", "sctp") and \
                parts[1] in ("LISTEN", "UNCONN", "ESTAB", "SYN-SENT"):
            netid, state = parts[0], parts[1]
            addr_idx, tail_idx = 4, 6
        elif parts[0] in ("LISTEN", "UNCONN"):
            state = parts[0]
            addr_idx, tail_idx = 3, 5
        else:
            continue
        if len(parts) < addr_idx + 1:
            continue
        bind, port = split_addr(parts[addr_idx])
        tail = " ".join(parts[tail_idx:]) if len(parts) > tail_idx else ""
        pids = [int(x) for x in re.findall(r"pid=(\d+)", tail)]
        procs = sorted(set(re.findall(r'users:\(\("([^"]+)"', tail)))
        out.append({"bind": bind, "port": port,
                    "proto": netid or "tcp",
                    "pids": pids, "processes": procs, "state": state})
    return out


def split_addr(value: str) -> tuple[str, int | None]:
    """``127.0.0.1:10808`` / ``[::]:22`` / ``*:19100`` → (bind, port)。"""
    value = (value or "").strip()
    if ":" not in value:
        return value, None
    host, _, port_s = value.rpartition(":")
    host = host.strip("[]")
    try:
        port = int(port_s)
    except Exception:
        port = None
    return host, port


def parse_files(text: str, paths: list[str], *, limit_each: int,
                total_limit: int) -> list[dict]:
    """把 read_files 的分节输出还原成每个文件的读取结果。"""
    result: dict[str, dict] = {}
    order: list[str] = []
    cur_path: str | None = None
    cur_size: int | None = None
    cur_body: list[str] = []
    mode = ""
    status = "file"
    total = 0

    def _flush():
        if cur_path is None:
            return
        if status == "file":
            result[cur_path] = _file_item(cur_path, cur_size, cur_body, limit_each)
        else:
            result[cur_path] = {"path": cur_path, "exists": False, "size": None,
                                "text": "", "truncated": False, "kind": status}

    for line in (text or "").splitlines():
        if line.startswith("@@FILE@@"):
            _flush()
            cur_path = line[len("@@FILE@@"):]
            order.append(cur_path)
            cur_size, cur_body, mode, status = None, [], "", "file"
            continue
        if cur_path is None:
            continue
        if line.startswith("@@SIZE@@"):
            raw = line[len("@@SIZE@@"):].strip()
            try:
                cur_size = int(raw)
            except Exception:
                cur_size = None
            continue
        if line.startswith("@@BODY@@"):
            mode = "body"
            continue
        if line.startswith("@@END@@"):
            mode = ""
            continue
        if line.startswith("@@MISSING@@"):
            status, mode = "missing", "missing"
            continue
        if line.startswith("@@NOTFILE@@"):
            status, mode = "notfile", "notfile"
            continue
        if mode == "body":
            if total < total_limit:
                cur_body.append(line)
                total += len(line) + 1
            continue
        if mode == "":
            # BODY 之前的杂项（命令回显）忽略
            continue
    _flush()
    out = []
    for p in paths:
        item = result.get(p)
        if item is None:
            out.append({"path": p, "exists": False, "size": None, "text": "",
                        "truncated": False, "kind": "missing"})
        else:
            out.append(item)
    return out


def _file_item(path: str, size: int | None, body: list[str], limit_each: int) -> dict:
    text = "\n".join(body)
    return {
        "path": path,
        "exists": True,
        "size": size if size is not None else len(text),
        "text": text,
        "truncated": bool(size is not None and size > limit_each),
        "kind": "file",
    }


def unit_exec_paths(exec_start: str) -> list[str]:
    """从 ``systemctl show -p ExecStart`` 的结构化值里取出绝对路径（按出现顺序）。"""
    if not exec_start:
        return []
    seen, out = set(), []
    for m in re.finditer(r"(/[^\s;\"]+)", exec_start):
        p = m.group(1)
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def path_prefixes(paths: list[str], depth: int = 4) -> list[str]:
    """把 ``/opt/x/scripts/run.sh`` 展开成 [父目录, 祖父目录, …] 候选安装目录。"""
    out: list[str] = []
    for p in paths:
        base = p
        for _ in range(depth):
            base = os.path.dirname(base)
            if not base or base == "/":
                break
            if base not in out:
                out.append(base)
    return out


def dirs_from_env(env_name: str, defaults: list[str]) -> list[str]:
    """候选安装目录：环境变量（冒号分隔）在最前，默认列表兜底且去重。

    这样换机器/换安装位置时不用改代码（每个 Adapter 一个独立环境变量）。
    """
    extra = [p.strip() for p in (os.environ.get(env_name) or "").split(":") if p.strip()]
    out: list[str] = []
    for d in extra + list(defaults):
        if d and d not in out:
            out.append(d)
    return out


def merge_listeners(declared: list[dict], live: list[dict]) -> list[dict]:
    """把「配置里声明的监听」与「ss 里真实在听的端口」对齐。

    只按端口配对，不按进程名模糊匹配 —— 否则同机多个内核/多个分发面会互相串。
    同一端口可能同时有 tcp 和 udp 两条（socks/dns），优先取协议与配置一致的那条。
    配对上的标 state=listening，没配上的标 state=declared（配置里有但没在听）。
    """
    live_by_port: dict = {}
    for row in live:
        live_by_port.setdefault(row.get("port"), []).append(row)

    def _pick(port, want_proto):
        rows = live_by_port.get(port) or []
        for r in rows:
            if want_proto and r.get("proto") == want_proto:
                return r
        return rows[0] if rows else {}

    out: list[dict] = []
    seen: set = set()
    for item in declared:
        port = item.get("port")
        merged = dict(item)
        row = _pick(port, item.get("proto"))
        if row:
            merged.update({
                "state": "listening",
                "bind": row.get("bind") or item.get("bind") or "",
                "pid": (row.get("pids") or [None])[0],
                "process": ",".join(row.get("processes") or []),
                "proto": row.get("proto") or item.get("proto") or "tcp",
            })
            seen.add(port)
        else:
            merged["state"] = "declared"
        out.append(merged)
    for row in live:
        port = row.get("port")
        if port in seen:
            continue
        out.append({"role": "listener", "type": "", "tag": "",
                    "bind": row.get("bind") or "", "port": port,
                    "proto": row.get("proto") or "tcp", "state": "listening",
                    "pid": (row.get("pids") or [None])[0],
                    "process": ",".join(row.get("processes") or [])})
        seen.add(port)
    return out


def unit_pids(main_pid: int, ppid: dict[int, int]) -> set[int]:
    """单元主进程 + 全部后代进程（xray-client 的 MainPID 是 bash 包装脚本）。"""
    if not main_pid:
        return set()
    pids = {main_pid}
    changed = True
    while changed:
        changed = False
        for pid, parent in ppid.items():
            if parent in pids and pid not in pids:
                pids.add(pid)
                changed = True
    return pids


def listeners_of(listeners: list[dict], pids: set[int]) -> list[dict]:
    """按 pid 归属认领监听端口。"""
    if not pids:
        return []
    return [row for row in listeners if set(row.get("pids") or []) & pids]


def listener_by_pid(listeners: list[dict], pid: int) -> dict:
    if not pid:
        return {}
    for row in listeners:
        if pid in (row.get("pids") or []):
            return row
    return {}


def join_texts(reads: list[dict], max_bytes: int) -> str:
    """把多个文件的读取结果拼成一份带分隔符的预文本（总量受 max_bytes 约束）。"""
    chunks: list[str] = []
    total = 0
    for item in reads:
        text = item.get("text") or ""
        if not text:
            continue
        head = "### %s (%s bytes)\n" % (item.get("path"), item.get("size"))
        if total + len(head) + len(text) > max_bytes:
            room = max(0, max_bytes - total - len(head))
            chunks.append(head + text[:room] + "\n…(截断)")
            break
        chunks.append(head + text)
        total += len(head) + len(text)
    return "\n".join(chunks)


def mask_token(value: str) -> str:
    """令牌只留指纹：长度 ≤8 全星；否则首4 + 星号 + 尾4。"""
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return "*" * len(v)
    return v[:4] + "*" * (len(v) - 8) + v[-4:]


def mask_url(url: str) -> str:
    """订阅 URL：把长路径段（token）抹掉。"""
    if not url:
        return ""
    return re.sub(r"(/[A-Za-z0-9_\-]{16,})", "/****", url)[:200]


