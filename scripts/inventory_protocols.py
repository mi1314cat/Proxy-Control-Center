#!/usr/bin/env python3
"""四内核协议 / CDN 只读盘点（`docs/27-protocol-inventory.md` 的数据来源）。

用法（在内核安装机上跑）：
    python3 scripts/inventory_protocols.py            # 一行 JSON 到 stdout
    python3 scripts/inventory_protocols.py --pretty   # 缩进 JSON，便于人读/贴进交付

**只读**：只 open() 读配置、只跑 `ss -H -ltn/-lun` 与文件系统 stat；
不写任何内核配置、不改权限、不 reload/restart 任何服务、不碰防火墙。

路径可用环境变量覆盖（默认是与 manifest 一致的 catmi 布局）：
    PCC_INV_XRAY_DIR / PCC_INV_SB_DIR / PCC_INV_MIHOMO_DIR / PCC_INV_HY2_ETC /
    PCC_INV_NGINX_CONF

输出：一行 JSON（stdout），字段：
  host / generated_at
  xray    []  每个 inbound 一条：file/protocol/tag/listen/port/network/security/reality/ws/grpc/xhttp
  singbox []  每个 inbound 一条：file/type/tag/listen/port/transport/tls
  mihomo  []  每个 listener 一条：file/name/type/listen/port/tls/ws_path + 去重统计
  hy2     []  每个 /etc/hysteria/*.yaml 一条：file/name/listen/sni/cert/obfs/ech/auth
  nginx   {}  站点/回调路径：server_name → [ {path, upstream, kind} ]
  cdn     []  判定结果（每个候选节点一条）
  listen  {}  端口 → {"tcp": bool, "udp": bool, "addr": [...]}（来自 ss）
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

XRAY_DIR = os.environ.get("PCC_INV_XRAY_DIR") or "/root/catmi/xray/conf"
SB_DIR = os.environ.get("PCC_INV_SB_DIR") or "/root/catmi/sing-box/config"
MIHOMO_DIR = os.environ.get("PCC_INV_MIHOMO_DIR") or "/root/catmi/mihomo/conf"
HY2_ETC = os.environ.get("PCC_INV_HY2_ETC") or "/etc/hysteria"
NGINX_CONF = os.environ.get("PCC_INV_NGINX_CONF") or "/home/web/conf.d"


def run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return p.stdout
    except Exception:
        return ""


def ss_listen():
    """来自 ss 的真实监听表：端口 → {tcp, udp, addr[]}。"""
    out = {}
    for proto, args in (("tcp", ["ss", "-H", "-ltn"]), ("udp", ["ss", "-H", "-lun"])):
        for line in run(args).splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            addr = parts[3]
            m = re.search(r":(\d+)$", addr)
            if not m:
                continue
            port = int(m.group(1))
            slot = out.setdefault(port, {"tcp": False, "udp": False, "addr": []})
            slot[proto] = True
            if addr not in slot["addr"]:
                slot["addr"].append(addr)
    return out


def jload(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def yload(path):
    try:
        import yaml
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except Exception:
        return {}


def is_loopback(listen):
    listen = str(listen or "")
    return listen in ("127.0.0.1", "::1", "localhost") or listen.startswith("127.")


# ------------------------------------------------------------------ xray
def scan_xray():
    rows = []
    for path in sorted(glob.glob(os.path.join(XRAY_DIR, "*.json"))):
        doc = jload(path)
        for ib in doc.get("inbounds") or []:
            st = ib.get("streamSettings") or {}
            net = str(st.get("network") or "")
            sec = str(st.get("security") or "")
            reality = (st.get("realitySettings") or {}) if isinstance(
                st.get("realitySettings"), dict) else {}
            ws = st.get("wsSettings") or {}
            xhttp = st.get("xhttpSettings") or st.get("splithttpSettings") or {}
            grpc = st.get("grpcSettings") or {}
            rows.append({
                "file": os.path.basename(path),
                "protocol": ib.get("protocol"),
                "tag": ib.get("tag"),
                "listen": ib.get("listen", ""),
                "port": ib.get("port"),
                "network": net,
                "security": sec,
                "reality": bool(reality),
                "ws_path": ws.get("path") or "",
                "xhttp_path": xhttp.get("path") or "",
                "grpc_service": grpc.get("serviceName") or "",
                "loopback": is_loopback(ib.get("listen")),
                "users": len((ib.get("settings") or {}).get("clients") or [])
                or (1 if (ib.get("settings") or {}).get("password") else 0),
            })
    return rows


# ------------------------------------------------------------------ sing-box
def scan_singbox():
    rows = []
    for path in sorted(glob.glob(os.path.join(SB_DIR, "*.json"))):
        doc = jload(path)
        inbounds = doc.get("inbounds")
        if not inbounds and doc.get("type") == "inbound":
            inbounds = [doc]
        for ib in inbounds or []:
            if not isinstance(ib, dict):
                continue
            tr = ib.get("transport") or {}
            tls = ib.get("tls") or {}
            typ = ib.get("type")
            network = tr.get("type") or ""
            if typ in ("hysteria2", "tuic") and not network:
                network = "quic"
            rows.append({
                "file": os.path.basename(path),
                "type": typ,
                "tag": ib.get("tag"),
                "listen": ib.get("listen", ""),
                "port": ib.get("listen_port"),
                "network": network,
                "tls": bool(tls.get("enabled")),
                "server_name": tls.get("server_name") or "",
                "reality": bool((tls.get("reality") or {}).get("enabled")),
                "ws_path": ((tr.get("path") or "") if tr.get("type") in ("ws",) else ""),
                "loopback": is_loopback(ib.get("listen")),
            })
    return rows


# ------------------------------------------------------------------ mihomo
def scan_mihomo():
    """listeners 只认 config.yaml（真配置）；config.d/*.yaml 是同一批节点的分片，
    两者名字集合相同 → 去重后才是真实条数（上次 52 = 两边相加 + 幻影）。"""
    rows = []
    seen = set()

    def add(entry, src):
        name = str(entry.get("name") or "")
        key = (name, entry.get("type"), entry.get("port"), str(entry.get("listen")))
        if key in seen:
            return
        seen.add(key)
        transport = "tcp"
        if entry.get("ws-path"):
            transport = "ws"
        elif entry.get("xhttp-config"):
            transport = "xhttp"
        elif entry.get("grpc-service-name"):
            transport = "grpc"
        rows.append({
            "file": src,
            "name": name,
            "type": entry.get("type"),
            "listen": str(entry.get("listen") or ""),
            "port": entry.get("port"),
            "transport": transport,
            "tls": bool(entry.get("certificate")),
            "ws_path": entry.get("ws-path") or "",
            "grpc_service": entry.get("grpc-service-name") or "",
            "reality": bool(entry.get("reality-config") or entry.get("reality-opts")),
            "loopback": is_loopback(entry.get("listen")),
        })

    cfg = yload(os.path.join(MIHOMO_DIR, "config.yaml"))
    live = cfg.get("listeners") or []
    for e in live:
        add(e, "config.yaml")
    frag_files = sorted(glob.glob(os.path.join(MIHOMO_DIR, "config.d", "*.yaml")))
    frag_total = 0
    frag_names = set()
    for path in frag_files:
        d = yload(path)
        for e in d.get("listeners") or []:
            frag_total += 1
            frag_names.add(str(e.get("name") or ""))
    return {
        "live": rows,
        "live_count": len(live),
        "fragment_files": len(frag_files),
        "fragment_entries": frag_total,
        "fragment_names": sorted(frag_names),
    }


# ------------------------------------------------------------------ hysteria2
def scan_hy2():
    rows = []
    for path in sorted(glob.glob(os.path.join(HY2_ETC, "*.yaml"))):
        doc = yload(path)
        tls = doc.get("tls") or {}
        auth = doc.get("auth") or {}
        obfs = doc.get("obfs") or {}
        listen = str(doc.get("listen") or "")
        mport = re.search(r":(\d+)", listen)
        rows.append({
            "file": os.path.basename(path),
            "name": os.path.basename(path)[:-5],
            "listen": listen,
            "port": int(mport.group(1)) if mport else None,
            "cert": tls.get("cert"),
            "sni": (doc.get("sni") or ""),
            "obfs_type": obfs.get("type") or "",
            "obfs_password": bool(obfs.get("password")),
            "ech": bool((tls.get("ech") or {}).get("enabled")) if isinstance(
                tls.get("ech"), dict) else False,
            "auth_type": auth.get("type"),
            "masquerade": (doc.get("masquerade") or {}).get("type") or "",
            "cert_link": bool(tls.get("cert") and os.path.islink(tls.get("cert"))),
        })
    return rows


# ------------------------------------------------------------------ nginx
def scan_nginx():
    sites = {}
    for path in sorted(glob.glob(os.path.join(NGINX_CONF, "*.conf"))):
        name = os.path.basename(path)
        if ".bak" in name:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        for m in re.finditer(r"server\s*\{(.*?)^\}", text, re.S | re.M):
            block = m.group(1)
            sn = re.search(r"server_name\s+([^;]+);", block)
            server_names = (sn.group(1).split() if sn else [])
            listens = re.findall(r"listen\s+([^;]+);", block)
            locs = []
            for lm in re.finditer(r"location\s+(?:[=~^*]+\s+)?(\S+)\s*\{(.*?)\n\s*\}", block, re.S):
                loc_path = lm.group(1)
                body = lm.group(2)
                grpc = re.search(r"grpc_pass\s+(\S+);", body)
                proxy = re.search(r"proxy_pass\s+(\S+);", body)
                up = (grpc or proxy)
                if not up:
                    continue
                kind = "grpc" if grpc else "http"
                mport = re.search(r":(\d+)", up.group(1))
                locs.append({"path": loc_path, "upstream": up.group(1), "kind": kind,
                             "port": int(mport.group(1)) if mport else None})
            if locs or server_names:
                sites[name] = sites.get(name, [])
                sites[name].append({"server_name": server_names, "listen": listens,
                                    "locations": locs})
    return sites


# ------------------------------------------------------------------ CDN 判定
def judge(xray, sb, mihomo, hy2, nginx, listening):
    # nginx 里所有"回源到本机 127.0.0.1:<port>"的 location：port → [paths]
    proxy_by_port = {}
    for name, blocks in nginx.items():
        for blk in blocks:
            for loc in blk["locations"]:
                if loc["port"] and "127.0.0.1" in loc["upstream"]:
                    proxy_by_port.setdefault(loc["port"], []).append(
                        {"site": name, "server_name": " ".join(blk["server_name"]),
                         "path": loc["path"], "kind": loc["kind"], "port": loc["port"],
                         "alive": bool((listening.get(loc["port"]) or {}).get("tcp"))})

    out = []

    def add(kernel, name, proto, transport, security, port, listen, is_cdn, why=""):
        slot = {"kernel": kernel, "name": name, "protocol": proto,
                "transport": transport, "security": security,
                "port": port, "listen": listen or "(全部)",
                "listening": bool((listening.get(port) or {}).get("tcp")
                                  or (listening.get(port) or {}).get("udp")),
                "listen_addr": (listening.get(port) or {}).get("addr") or [],
                "cdn_front": is_cdn, "cdn_why": why,
                "cdn_backends": proxy_by_port.get(port) or []}
        out.append(slot)

    for r in xray:
        has_proxy = bool(proxy_by_port.get(r["port"]))
        cdny = r["loopback"] and (has_proxy or (
            r["network"] in ("ws", "grpc", "xhttp", "splithttp")
            and r["security"] in ("tls", "reality")))
        why = ""
        if cdny:
            why = ("监听回环 + nginx 有回源 location（TLS 在 nginx 侧终止）" if has_proxy
                   and r["security"] == "none" else "监听回环 + ws/grpc/xhttp + TLS/REALITY")
        add("xray", r["tag"] or r["file"], r["protocol"],
            r["network"] or "tcp", r["security"] or "none", r["port"], r["listen"],
            cdny, why)
    for r in sb:
        has_proxy = bool(proxy_by_port.get(r["port"]))
        cdny = r["loopback"] and (has_proxy or (r["network"] in ("ws", "grpc", "httpupgrade")
                                               and r["tls"]))
        why = ""
        if cdny:
            why = ("监听回环 + nginx 有回源 location" if has_proxy
                   else "监听回环 + ws/grpc + TLS")
        sec = "REALITY" if r["reality"] else ("tls" if r["tls"] else "none")
        add("sing-box", r["tag"] or r["file"], r["type"],
            r["network"] or "tcp", sec, r["port"], r["listen"], cdny, why)
    for r in mihomo["live"]:
        sec = "REALITY" if r["reality"] else ("tls" if r["tls"] else "none")
        add("mihomo", r["name"], r["type"], r["transport"] or "tcp", sec,
            r["port"], r["listen"], False,
            "回环监听 + nginx 回源" if (is_loopback(r["listen"])
                                    and proxy_by_port.get(r["port"])) else "")
    for r in hy2:
        add("hysteria2", r["name"], "hysteria2", "quic", "tls", r["port"],
            "", False)
    return out, proxy_by_port


def main(pretty: bool = False):
    listening = ss_listen()
    xray = scan_xray()
    sb = scan_singbox()
    mihomo = scan_mihomo()
    hy2 = scan_hy2()
    nginx = scan_nginx()
    cdn, proxy_by_port = judge(xray, sb, mihomo, hy2, nginx, listening)
    doc = {
        "host": os.uname().nodename,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "xray": xray,
        "singbox": sb,
        "mihomo": mihomo,
        "hy2": hy2,
        "nginx": nginx,
        "cdn": cdn,
        "nginx_proxy_by_port": {str(k): v for k, v in proxy_by_port.items()},
        "listening": {str(k): v for k, v in sorted(listening.items())},
    }
    print(json.dumps(doc, ensure_ascii=False, indent=2 if pretty else None))


def main_cli(argv: list[str]) -> int:
    pretty = "--pretty" in argv
    if pretty:
        return main(pretty=True)
    return main()


if __name__ == "__main__":
    sys.exit(main_cli(sys.argv[1:]))
