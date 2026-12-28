"""ARGO × 内核协议矩阵：哪些协议能进 Cloudflare 隧道、哪些不能。

Cloudflare Tunnel 只转发 HTTP/WebSocket（及 gRPC over h2）流量：
- 能进隧道：VLESS/VMess/Trojan + WS/XHTTP/gRPC/HTTPUpgrade 传输
- 不能进隧道：Reality（直连 TLS 握手）、Hysteria2/TUIC（UDP/QUIC）、
  Shadowsocks/AnyTLS/Snell/Mieru/Sudoku 裸 TCP/UDP、Vision flow
面板据此给用户明确选择，不让用户把不能隧道的协议挂到域名上才发现不通。
"""
from __future__ import annotations

# transport -> 隧道可用性
TRANSPORTS = {
    "ws": {"tunnel": True, "note": "WebSocket，隧道首选"},
    "xhttp": {"tunnel": True, "note": "XHTTP packet-up/stream，隧道可用"},
    "grpc": {"tunnel": True, "note": "gRPC over h2，隧道可用"},
    "httpupgrade": {"tunnel": True, "note": "HTTPUpgrade，隧道可用"},
    "raw": {"tunnel": False, "note": "裸 TCP，隧道不转发"},
    "reality": {"tunnel": False, "note": "Reality 需直连握手，不能过隧道"},
    "udp": {"tunnel": False, "note": "UDP/QUIC，隧道不转发"},
}

MATRIX: dict[str, list[dict]] = {
    "xray": [
        {"protocol": "vless", "transport": "ws", "ech": True, "recommended": True},
        {"protocol": "vless", "transport": "xhttp", "ech": True, "recommended": True},
        {"protocol": "vless", "transport": "grpc", "ech": False, "recommended": False},
        {"protocol": "vmess", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "trojan", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "vless", "transport": "reality", "ech": False, "recommended": False},
        {"protocol": "hysteria2", "transport": "udp", "ech": False, "recommended": False},
    ],
    "sing-box": [
        {"protocol": "vless", "transport": "ws", "ech": True, "recommended": True},
        {"protocol": "vmess", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "trojan", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "vless", "transport": "grpc", "ech": False, "recommended": False},
        {"protocol": "hysteria2", "transport": "udp", "ech": False, "recommended": False},
        {"protocol": "tuic", "transport": "udp", "ech": False, "recommended": False},
        {"protocol": "anytls", "transport": "raw", "ech": False, "recommended": False},
    ],
    "mihomo": [
        {"protocol": "vless", "transport": "ws", "ech": True, "recommended": True},
        {"protocol": "vmess", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "trojan", "transport": "ws", "ech": False, "recommended": False},
        {"protocol": "vless", "transport": "xhttp", "ech": True, "recommended": True},
        {"protocol": "snell", "transport": "raw", "ech": False, "recommended": False},
        {"protocol": "mieru", "transport": "raw", "ech": False, "recommended": False},
        {"protocol": "sudoku", "transport": "raw", "ech": False, "recommended": False},
        {"protocol": "hysteria2", "transport": "udp", "ech": False, "recommended": False},
    ],
    "hysteria2": [
        {"protocol": "hysteria2", "transport": "udp", "ech": True, "recommended": False},
    ],
}


def matrix() -> dict:
    rows = []
    for kernel, entries in MATRIX.items():
        for e in entries:
            t = TRANSPORTS[e["transport"]]
            rows.append({**e, "kernel": kernel, "tunnel": t["tunnel"],
                         "note": t["note"]})
    return {"ok": True, "rows": rows,
            "summary": "隧道只转发 WS/XHTTP/gRPC/HTTPUpgrade；"
                       "Reality/HY2/TUIC/裸 TCP 不能进隧道，走直连"}


def tunnelable(kernel: str) -> list[dict]:
    return [r for r in matrix()["rows"] if r["kernel"] == kernel and r["tunnel"]]


def check(kernel: str, protocol: str, transport: str) -> dict:
    t = TRANSPORTS.get(transport)
    if t is None:
        return {"ok": False, "tunnel": False, "reason": f"未知传输 {transport}"}
    if not t["tunnel"]:
        return {"ok": False, "tunnel": False,
                "reason": f"{protocol}+{transport} 不能进 ARGO 隧道：{t['note']}，请走直连"}
    known = any(e["protocol"] == protocol and e["transport"] == transport
                for e in MATRIX.get(kernel, []))
    return {"ok": True, "tunnel": True, "known_combo": known,
            "reason": t["note"]}
