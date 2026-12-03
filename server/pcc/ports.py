"""统一端口规划器（PCC 2.0）。

只输入一个基础端口，自动规划各内核所需的逻辑端口位；TCP/UDP 分别核查，
每个内核占用连续端口块，块之间留间隔。纯标准库。
"""
from __future__ import annotations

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


def listening_ports() -> set[int]:
    """合并 ss 与 /proc 两路监听端口；任一不可用时静默跳过。"""
    ports: set[int] = set()
    # ss
    for flag in ("-lntH", "-lnuH"):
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
    for fn in ("/proc/net/tcp", "/proc/net/tcp6", "/proc/net/udp", "/proc/net/udp6"):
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
    if port in listening_ports():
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
    # no-reuse bind 兜底
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("0.0.0.0", port))
        s.close()
    except OSError:
        return False
    return True


def _udp_free(port: int, host: str = "0.0.0.0") -> bool:
    port = int(port)
    if port in listening_ports():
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


# 兼容导出
__all__ = ["KernelPortNeed", "Allocation", "Plan", "plan", "listening_ports",
           "tcp_udp_free", "verify_allocation"]
