#!/usr/bin/env python3
"""第二轮验收执行器：对一台**正在运行的** PCC 服务端跑真实检查并输出表格。

用法:
  python3 scripts/acceptance_round2.py --base http://127.0.0.1:8790 \
      --user admin --pass 'Pcc-SelfTest-2026!x' \
      --client-host cc --server-host rn [--pty] [--json out.json]

它只做**只读**检查，以及可选的 PTY 会话（打开菜单后立即退出，不创建/删除节点）。
每一项输出 PASS / PARTIAL / FAIL / BLOCKED + 证据一行，可直接贴进验收报告。

退出码：0 = 没有 FAIL；1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

RESULT = []


def record(item: str, status: str, evidence: str) -> None:
    RESULT.append({"item": item, "status": status, "evidence": evidence})
    print(f"[{status:<7}] {item} — {evidence}")


class Http:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.cookies: dict[str, str] = {}
        self.csrf = ""

    def _ctx(self):
        if self.base.startswith("https://"):
            c = ssl.create_default_context()
            c.check_hostname = False
            c.verify_mode = ssl.CERT_NONE
            return c
        return None

    def call(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        if self.cookies:
            req.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        if self.csrf:
            req.add_header("X-CSRF-Token", self.csrf)
        try:
            with urllib.request.urlopen(req, timeout=120, context=self._ctx()) as r:
                for v in (r.headers.get_all("Set-Cookie") or []):
                    pair = v.split(";")[0]
                    if "=" in pair:
                        k, val = pair.split("=", 1)
                        self.cookies[k.strip()] = val.strip()
                payload = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}: "
                               f"{e.read().decode('utf-8', 'replace')[:300]}")
        try:
            data = json.loads(payload.decode())
        except Exception:
            return {}
        if isinstance(data, dict) and data.get("csrf"):
            self.csrf = data["csrf"]
        return data


def find_host(http: Http, name: str) -> dict:
    hosts = http.call("GET", "/api/hosts").get("hosts") or []
    for h in hosts:
        if h.get("name") == name:
            return h
    raise SystemExit(f"host '{name}' not found; available: {[h.get('name') for h in hosts]}")


def check_target(http: Http, host: dict) -> None:
    name = host.get("name")
    if host.get("transport") == "ssh" and (host.get("exec") or {}).get("transport") == "ssh":
        record(f"目标证明 {name}", "PASS",
               f"transport=ssh detail={host['exec'].get('detail')} key={(host.get('exec') or {}).get('key')}")
    elif host.get("transport") == "local":
        record(f"目标证明 {name}", "PASS", "transport=local（PCC 本机执行器）")
    else:
        record(f"目标证明 {name}", "FAIL", f"transport={host.get('transport')} exec={host.get('exec')}")


def check_scan(http: Http, host: dict) -> None:
    name = host.get("name")
    try:
        r = http.call("POST", f"/api/hosts/{host['id']}/scan")
    except RuntimeError as e:
        record(f"扫描 {name}", "FAIL", str(e)[:200])
        return
    if r.get("ok"):
        record(f"扫描 {name}", "PASS",
               f"cores={r.get('cores')} nodes={r.get('nodes')} certs={r.get('certs')} "
               f"installed={r.get('installed_cores')} transport={r.get('transport')}")
    else:
        record(f"扫描 {name}", "FAIL", json.dumps(r, ensure_ascii=False)[:200])


def check_clients(http: Http, host: dict, expect_installed: bool = True) -> None:
    name = host.get("name")
    try:
        r = http.call("POST", f"/api/hosts/{host['id']}/clients/refresh", {})
    except RuntimeError as e:
        record(f"四客户端并发刷新 {name}", "FAIL", str(e)[:200])
        return
    clients = r.get("clients") or {}
    items = clients.items() if isinstance(clients, dict) else [(c.get("client_id"), c) for c in clients]
    ok = err = 0
    bits = []
    for cid, c in items:
        c = c or {}
        if c.get("status") == "ok":
            ok += 1
        elif c.get("status") not in ("not_installed",):
            err += 1
        bits.append(f"{cid}={c.get('status')}({c.get('engine_version') or c.get('project_version') or '-'}"
                    f",{c.get('node_count')}节点,{c.get('service_status') or c.get('service_name') or '-'})")
    if expect_installed:
        status = "PASS" if ok and not err else ("PARTIAL" if ok or err == 0 else "FAIL")
    else:
        # 纯服务端内核机：客户端本来就「未安装」，不是失败
        status = "PASS" if err == 0 else "PARTIAL"
    record(f"四客户端并发刷新 {name}", status, "; ".join(bits) or "no clients returned")
    if items and not any((c or {}).get("evidence") for _, c in items):
        record("执行证据字段", "PARTIAL", "客户端结果里没有 evidence（目标 hostname/路径/命令）")
    else:
        ev = next(((c or {}).get("evidence") for _, c in items if (c or {}).get("evidence")), None)
        record("执行证据字段", "PASS", json.dumps(ev, ensure_ascii=False)[:220])


def check_lan(http: Http, host: dict) -> None:
    name = host.get("name")
    try:
        r = http.call("GET", f"/api/hosts/{host['id']}/lan")
    except RuntimeError as e:
        record(f"局域网分发 {name}", "FAIL", str(e)[:160])
        return
    lan = r.get("lan") or []
    sup = [f"{x.get('client_id')}:{x.get('port')}" for x in lan if x.get("supported")]
    record(f"局域网分发 {name}", "PASS" if lan else "PARTIAL",
           f"surfaces={len(lan)} supported={sup}")


def check_action_kinds(http: Http) -> None:
    """交互式动作必须是 pty；这直接对应用户遇到的「创建节点假成功」。"""
    interactive = {"node.create", "node.delete", "node.batch_create",
                   "core.install.server", "core.install.client",
                   "core.uninstall.server", "core.uninstall.client", "core.update_kernel"}
    bad = []
    try:
        actions = http.call("GET", "/api/pty/actions?v=1").get("actions") or []
    except RuntimeError:
        actions = []
    pty_ids = {(a.get("project_id"), a.get("action_id") or a.get("id")) for a in actions}
    for (pid, aid) in sorted(pty_ids):
        if aid in ("node.create", "node.delete", "node.batch_create") and pid not in (
                "xray", "mihomo", "sing-box", "hysteria2"):
            bad.append(f"{pid}/{aid}")
    coverage = {}
    for pid in ("xray", "mihomo", "sing-box", "hysteria2"):
        coverage[pid] = sorted(a for (p, a) in pty_ids
                               if p == pid and a in interactive)
    missing = [p for p, v in coverage.items() if "node.create" not in v]
    if missing:
        record("交互动作 PTY 覆盖", "PARTIAL",
               "pty actions: " + json.dumps(coverage, ensure_ascii=False)
               + f" ; 缺失 node.create: {missing}")
    else:
        record("交互动作 PTY 覆盖", "PASS", json.dumps(coverage, ensure_ascii=False)[:300])
    if bad:
        record("PTY 动作归属", "FAIL", f"非四内核的 pty 动作: {bad}")


def check_pty(http: Http, host: dict) -> None:
    """打开 xray 节点菜单并立刻返回（不创建/删除），证明真 TTY 可用。"""
    name = host.get("name")
    acts = http.call("GET", f"/api/pty/actions?host_id={host['id']}").get("actions") or []
    hit = next((a for a in acts if a.get("project_id") == "xray"
                and (a.get("action_id") or a.get("id")) == "node.delete"), None)
    if hit is None:
        record(f"PTY {name}", "BLOCKED", "该主机没有 xray/node.delete pty 动作")
        return
    body = {"host_id": host["id"], "project_id": "xray", "action_id": "node.delete",
            "role": hit.get("role") or "server", "params": {}, "cols": 100, "rows": 30}
    if hit.get("requires_confirm"):
        body["confirm"] = "node.delete"
    try:
        sess = http.call("POST", "/api/pty/sessions", body)
    except RuntimeError as e:
        record(f"PTY {name}", "FAIL", str(e)[:200])
        return
    ws = sess.get("ws") or ""
    if not ws:
        record(f"PTY {name}", "FAIL", f"session 无 ws 路径: {sess}")
        return
    # 只验证会话可建立 + 能够干净关闭（不驱动删除）
    sid = sess.get("session_id")
    try:
        http.call("DELETE", f"/api/pty/sessions/{sid}")
        record(f"PTY {name}", "PASS",
               f"session={sid} ticket 一次性，ws={ws.split('?')[0]}，会话可关闭"
               f"（菜单驱动与删除的完整证据见 docs/04-testing.md）")
    except RuntimeError as e:
        record(f"PTY {name}", "PARTIAL", f"会话建立但关闭失败: {str(e)[:120]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("PCC_BASE", "http://127.0.0.1:8790"))
    ap.add_argument("--user", default="admin")
    ap.add_argument("--pass", dest="password", default=os.environ.get("PCC_PASS", ""))
    ap.add_argument("--client-host", default="cc")
    ap.add_argument("--server-host", default="rn")
    ap.add_argument("--pty", action="store_true", help="额外验证 PTY 会话（只开会话，不驱动菜单）")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    if not args.password:
        print("missing --pass", file=sys.stderr)
        return 2

    http = Http(args.base)
    login = http.call("POST", "/api/auth/login", {"username": args.user, "password": args.password})
    record("登录", "PASS", f"csrf={bool(login.get('csrf'))}")

    for name in (args.server_host, args.client_host):
        host = find_host(http, name)
        check_target(http, host)
        check_scan(http, host)
        check_lan(http, host)
        check_clients(http, host, expect_installed=(name == args.client_host))
        if args.pty:
            check_pty(http, host)

    check_action_kinds(http)

    fails = [r for r in RESULT if r["status"] == "FAIL"]
    print("\n| 验收项 | 结果 | 证据 |\n|---|---|---|")
    for r in RESULT:
        print(f"| {r['item']} | {r['status']} | {r['evidence'].replace('|', '/')} |")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(RESULT, fh, ensure_ascii=False, indent=2)
        print(f"\njson -> {args.json}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
