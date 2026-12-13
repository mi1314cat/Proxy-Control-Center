"""统一端口规划器（PCC 2.0）。

只输入一个基础端口，自动规划各内核所需的逻辑端口位；TCP/UDP 分别核查，
每个内核占用连续端口块，块之间留间隔。纯标准库。
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Any


GAP = 8


@dataclass
class KernelPortNeed:
    kernel: str
    slots: list[str] = field(default_factory=list)


@dataclass
class Allocation:
    kernel: str
    slot: str
    port: int
    proto: str


@dataclass
class Plan:
    base: int
    allocations: list[Allocation] = field(default_factory=list)
    reserved: list[int] = field(default_factory=list)
    ok: bool = True
    reason: str = ""


_UDP_HINTS = ("hysteria", "hy2", "tuic", "quic", "udp", "wireguard", "awg")
_BOTH_HINTS = ("both", "mixed", "dual")


def _slot_proto(slot) -> str:
    """推断端口位所需的传输层。

    slot 可以是字符串（按名字推断），也可以是显式的 proto；
    但**协议不应该靠名字猜**——调用方最好传 (name, proto) 或 {"name","proto"}。
    这里保留名字推断仅作为兜底。
    """
    if isinstance(slot, (tuple, list)) and len(slot) >= 2:
        return _norm_proto(slot[1])
    if isinstance(slot, dict):
        if slot.get("proto"):
            return _norm_proto(slot["proto"])
        slot = slot.get("name") or slot.get("slot") or ""
    low = str(slot or "").lower()
    if any(k in low for k in _UDP_HINTS):
        return "udp"
    if any(k in low for k in _BOTH_HINTS):
        return "both"
    return "tcp"


def _norm_proto(value) -> str:
    v = str(value or "").strip().lower()
    if v in ("udp", "u"):
        return "udp"
    if v in ("both", "tcp+udp", "any"):
        return "both"
    return "tcp"


def _slot_name(slot) -> str:
    if isinstance(slot, (tuple, list)):
        return str(slot[0])
    if isinstance(slot, dict):
        return str(slot.get("name") or slot.get("slot") or "")
    return str(slot)


def listening_ports(proto: str = "all") -> set[int]:
    """ss 与 /proc 两路监听端口，**按传输层分开**；任一来源不可用时静默跳过。

    ``proto``：``"tcp"`` 只算 TCP、``"udp"`` 只算 UDP、``"all"``（默认）取并集
    （历史行为，端口规划要"这个号有没有被任何东西占"）。

    为什么必须分开（2026-12-12 R5-T）：TCP 与 UDP 的端口空间互不影响，而
    ``_tcp_free()`` / ``_udp_free()`` 原来都拿**并集**判占用 —— 一个同号 TCP 监听就会让
    ``udp_free(port)`` 判成"被占用"（真实内核宿主上必现；开发机 ``/proc/net/tcp`` 读出来是
    空集所以看不出来）。探测口径必须与被探测的传输层一致。
    """
    want = str(proto or "all").strip().lower()
    ports: set[int] = set()
    # ss
    if want == "tcp":
        flags = ("-lntH",)
    elif want == "udp":
        flags = ("-lnuH",)
    else:
        flags = ("-lntH", "-lnuH")
    for flag in flags:
        try:
            p = subprocess.run(["ss", flag], capture_output=True, text=True,
                               timeout=4, stdin=subprocess.DEVNULL, errors="replace")
            for line in (p.stdout or "").splitlines():
                parts = line.split()
                if len(parts) < 4:
                    continue
                local = parts[3]
                if ":" not in local:
                    continue
                ps = local.rsplit(":", 1)[-1]
                if ps.isdigit():
                    ports.add(int(ps))
        except Exception:  # noqa: BLE001
            pass
    # /proc
    if want == "tcp":
        proc_files = ("/proc/net/tcp", "/proc/net/tcp6")
    elif want == "udp":
        proc_files = ("/proc/net/udp", "/proc/net/udp6")
    else:
        proc_files = ("/proc/net/tcp", "/proc/net/tcp6", "/proc/net/udp", "/proc/net/udp6")
    for fn in proc_files:
        try:
            with open(fn, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for line in lines[1:]:
            cols = line.split()
            if len(cols) < 2:
                continue
            local = cols[1]
            if ":" not in local:
                continue
            ps = local.rsplit(":", 1)[-1]
            try:
                ports.add(int(ps, 16))
            except ValueError:
                continue
    return ports


def _expand_hosts(host: str) -> list[str]:
    host = host or "0.0.0.0"
    if host in ("0.0.0.0", ""):
        return ["0.0.0.0", "127.0.0.1"]
    if host in ("::",):
        return ["::", "::1"]
    return [host]


def _tcp_free(port: int, host: str = "0.0.0.0") -> bool:
    port = int(port)
    # 只查 **TCP** 的监听表：UDP 同号端口在听不影响 TCP（反之亦然）
    if port in listening_ports("tcp"):
        return False
    # bind with SO_REUSEADDR
    for h in _expand_hosts(host):
        fam = socket.AF_INET6 if ":" in h else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((h, port))
        except OSError:
            s.close()
            return False
        s.close()
    # TCP connect probe (防止通配绑定假成功)
    for ph in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((ph, port), timeout=0.2):
                return False
        except OSError:
            pass
    # 通配绑定兜底（防"只绑了某个地址"的假空闲）。
    #
    # ⚠ 这一条也必须带 SO_REUSEADDR：真实服务端（ThreadingHTTPServer）是带它 bind 的，
    # 而重启时端口上常有 TIME_WAIT 残留连接。不带 SO_REUSEADDR 的裸 bind 会被
    # TIME_WAIT 判成"被占用"，于是调用方以为端口不可用 → 回退到别的端口。
    # 2026-12-12 真机事故正是这条：每次升级 pcc-server，landing 都从 18080 掉到 18081，
    # 而 Argo 回源写死 18080 → 公网 502。探测口径必须**与被探测的服务一致**。
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.close()
    except OSError:
        return False
    return True


def _udp_free(port: int, host: str = "0.0.0.0") -> bool:
    port = int(port)
    # 只查 **UDP** 的监听表（2026-12-12 R5-T：原来查并集，同号 TCP 监听会把 UDP 误判成占用）
    if port in listening_ports("udp"):
        return False
    for h in _expand_hosts(host):
        fam = socket.AF_INET6 if ":" in h else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((h, port))
        except OSError:
            s.close()
            return False
        s.close()
    # no-reuse bind 兜底
    for h in ("0.0.0.0", "127.0.0.1"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind((h, port))
        except OSError:
            s.close()
            return False
        s.close()
    return True


def _parse_proto(args, kwargs) -> str:
    proto = None
    if args:
        proto = args[0]
    for key in ("proto", "protocol", "kind", "type", "family", "mode"):
        if key in kwargs and kwargs[key] is not None:
            proto = kwargs[key]
            break
    if proto is None:
        proto = "both"
    s = str(proto).lower().strip()
    if s in ("tcp",):
        return "tcp"
    if s in ("udp",):
        return "udp"
    if s in ("both", "all", "tcp+udp", "tcp/udp", "dual"):
        return "both"
    return "both"


def tcp_udp_free(port, host: str = "0.0.0.0", *args, **kwargs) -> bool:
    # 允许把 proto 作为第二个位置参数传入
    if isinstance(host, str) and host.lower() in ("tcp", "udp", "both", "all",
                                                  "tcp+udp", "tcp/udp", "dual"):
        args = (host,) + args
        host = "0.0.0.0"
    proto = _parse_proto(args, kwargs)
    if proto == "tcp":
        return _tcp_free(port, host)
    if proto == "udp":
        return _udp_free(port, host)
    return _tcp_free(port, host) and _udp_free(port, host)


# 别名，方便不同调用习惯
tcp_free = _tcp_free
udp_free = _udp_free
_tcp_free_alias = _tcp_free
_udp_free_alias = _udp_free


def _check_port(port, host: str = "0.0.0.0", proto: str = "both") -> bool:
    if proto == "tcp":
        return _tcp_free(port, host)
    if proto == "udp":
        return _udp_free(port, host)
    return _tcp_free(port, host) and _udp_free(port, host)


def verify_allocation(alloc: "Allocation", host: str = "0.0.0.0") -> bool:
    proto = getattr(alloc, "proto", "tcp")
    port = getattr(alloc, "port", 0)
    if proto == "tcp":
        return _tcp_free(port, host)
    if proto == "udp":
        return _udp_free(port, host)
    if proto == "both":
        return _tcp_free(port, host) and _udp_free(port, host)
    return _check_port(port, host, proto)


def plan(base_port: int, needs: list[KernelPortNeed],
         occupied: set[int] | None = None,
         span: int = 400) -> Plan:
    base = int(base_port)
    occ: set[int] = set(occupied or [])
    occ |= listening_ports()
    allocations: list[Allocation] = []
    reserved: list[int] = []
    used: set[int] = set()
    cursor = base
    limit = base + int(span)

    for need in (needs or []):
        slots = list(need.slots or [])
        n = len(slots)
        if n == 0:
            continue
        start = cursor
        found = False
        while start + n <= limit:
            ok = True
            for i in range(n):
                p = start + i
                if p in occ or p in used:
                    ok = False
                    break
            if ok:
                found = True
                break
            if start not in reserved:
                reserved.append(start)
            start += 1
        if not found:
            return Plan(base=base, allocations=allocations, reserved=reserved,
                        ok=False,
                        reason=f"在 span={span} 范围内无法为 {need.kernel} 分配 {n} 个连续端口")
        for i, slot in enumerate(slots):
            p = start + i
            allocations.append(Allocation(kernel=need.kernel, slot=_slot_name(slot),
                                         port=p, proto=_slot_proto(slot)))
            used.add(p)
        cursor = start + n + GAP

    return Plan(base=base, allocations=allocations, reserved=reserved,
                ok=True, reason="")


# --------------------------------------------------------------------------- 单端口占用
#
# 上面的 ``plan()`` 是"一个基础端口 → 一块端口位"的规划器；这里补的是
# **单端口**的"先看谁占着、再挑一个能用的"小工具。landing 的端口回避用它，
# 其它硬编码端口的地方暂不改造，但可以直接复用 ``pick_free_port()``。
#
# 边界：只回答"这个 TCP 端口现在能不能 bind"以及"谁在听"。不做 UDP、
# 不杀进程、不改配置 —— 调用方自己决定是回避还是报错。

_PROC_TCP = ("/proc/net/tcp", "/proc/net/tcp6")


def _proc_cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read(8192)
    except OSError:
        return ""
    text = raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    return text[:120]


def _proc_comm(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", "r", encoding="utf-8",
                  errors="replace") as fh:
            return fh.read().strip()[:64]
    except OSError:
        return ""


def _owner_from_pid(pid: int) -> dict[str, Any]:
    return {"pid": int(pid), "comm": _proc_comm(pid),
            "cmdline": _proc_cmdline(pid)}


def _owner_from_ss(port: int) -> dict[str, Any] | None:
    """``ss -lntp``：有权限时能直接拿到 pid/进程名。"""
    try:
        p = subprocess.run(["ss", "-lntp"], capture_output=True, text=True,
                           timeout=4, stdin=subprocess.DEVNULL,
                           errors="replace")
    except Exception:                             # noqa: BLE001
        return None
    for line in (p.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0] != "LISTEN":
            continue
        local = parts[3]
        if ":" not in local:
            continue
        ps = local.rsplit(":", 1)[-1]
        if not ps.isdigit() or int(ps) != int(port):
            continue
        m = re.search(r'\("([^"]+)",pid=(\d+)', line)
        if not m:
            continue
        owner = _owner_from_pid(int(m.group(2)))
        if not owner.get("comm"):
            owner["comm"] = m.group(1)
        return owner
    return None


def _listen_inodes(port: int) -> set[str]:
    """从 /proc/net/tcp{,6} 找 LISTEN 状态且本地端口匹配的 socket inode。"""
    inodes: set[str] = set()
    for fn in _PROC_TCP:
        try:
            with open(fn, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for line in lines[1:]:
            cols = line.split()
            if len(cols) < 10 or cols[3] != "0A":   # 0A = LISTEN
                continue
            local = cols[1]
            if ":" not in local:
                continue
            try:
                p = int(local.rsplit(":", 1)[-1], 16)
            except ValueError:
                continue
            if p == int(port):
                inodes.add(cols[9])
    return inodes


def _owner_from_proc(port: int) -> dict[str, Any] | None:
    """``/proc/<pid>/fd`` × ``/proc/net/tcp``：ss 拿不到 pid 时的兜底。"""
    inodes = _listen_inodes(port)
    if not inodes:
        return None
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return None
    for pid in pids:
        fd_dir = os.path.join("/proc", pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if link.startswith("socket:[") and link[8:-1] in inodes:
                return _owner_from_pid(int(pid))
    return None


def port_owner(port, host: str | None = None) -> dict[str, Any] | None:
    """谁在监听这个 TCP 端口：``{pid, comm, cmdline[:120]}``；取不到就 None。

    ``host`` 只为签名一致性保留（占用者与绑定地址无关）；失败/无权限一律
    None，绝不因为"查不到"就假装端口是空的。
    """
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    if not (1 <= port <= 65535):
        return None
    return _owner_from_ss(port) or _owner_from_proc(port)


def is_port_free(port, host: str = "127.0.0.1") -> bool:
    """真的 bind 一次再关掉：比"查 ss 里有没有"更接近调用方的实际结果。

    ★ 这里**故意不设** ``SO_REUSEADDR``：本机内核在双方都设 reuse 时可能
    允许第二个 bind 成功（把"已被监听"误判成空闲），而 landing 的
    ``ThreadingHTTPServer`` 本身是 allow_reuse_address 的。严格 bind 宁可
    把 TIME_WAIT 判成占用（保守回避），也不把真占用判成空闲。
    """
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    if not (0 <= port <= 65535):
        return False
    fam = socket.AF_INET6 if ":" in (host or "") else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        s.bind((host or "127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_free_port(preferred, span: int = 10,
                   host: str = "127.0.0.1") -> tuple[int, dict[str, Any] | None]:
    """在 ``[preferred, preferred+span-1]`` 里挑第一个能 bind 的 TCP 端口。

    返回 ``(port, occupied_by)``：

      * 首选端口空闲 → ``(preferred, None)``；
      * 首选被占、后面有空 → ``(可用端口, 首选端口的占用者)``；
      * 整段都被占 → ``(0, 首选端口的占用者)``。调用方应把 0 交给系统
        临时端口（``bind((host, 0))``），**不是**"0 号端口能监听"。

    只做 TCP bind 探测；不杀进程、不改任何配置。其它需要"端口回避"的
    地方可以直接复用这个函数。
    """
    try:
        preferred = int(preferred)
        span = max(1, int(span or 1))
    except (TypeError, ValueError):
        return 0, None
    if preferred <= 0:
        return 0, None
    occupied = port_owner(preferred)
    last = min(65535, preferred + span - 1)
    for port in range(preferred, last + 1):
        if is_port_free(port, host=host):
            return port, occupied
    return 0, occupied


# 兼容导出
__all__ = ["KernelPortNeed", "Allocation", "Plan", "plan", "listening_ports",
           "tcp_udp_free", "verify_allocation", "port_owner", "is_port_free",
           "pick_free_port"]
