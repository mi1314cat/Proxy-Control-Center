"""Terminal panel: same core and same actions as the Web panel."""
from __future__ import annotations

import json
import sys

from . import core, oplog, proxy_switch, server
import time


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return menu()
    cmd, rest = argv[0], argv[1:]
    if cmd == "serve":
        server.serve()
        return 0
    if cmd == "init":
        pw = server.ensure_admin()
        print(f"初始密码: {pw}" if pw else "管理员已存在（沿用原登录）")
        return 0
    if cmd == "proxy" and rest:
        sub = rest[0]
        try:
            if sub == "env":
                node = rest[1] if len(rest) > 1 else "off"
                print(proxy_switch.shell_snippet(
                    None if node == "off" else proxy_switch.normalize(node)))
                return 0
            if sub == "use" and len(rest) > 1:
                r = proxy_switch.switch(rest[1],
                                        force="--force" in rest)
            elif sub == "speedtest" and len(rest) > 1:
                r = proxy_switch.speedtest(rest[1])
            elif sub == "off":
                r = proxy_switch.off()
            elif sub == "status":
                r = proxy_switch.status()
            elif sub == "doctor":
                r = proxy_switch.doctor()
            else:
                print("用法: pcc proxy use <端口> [--force]|off|status|"
                      "doctor|speedtest <端口>|env <端口|off>")
                return 2
        except ValueError as e:
            print(e)
            return 2
        oplog.record(server.STATE_DIR, "terminal", f"proxy {sub}",
                     r.get("ok"), {"reason": r.get("reason", "")})
        _print(r)
        return 0 if r.get("ok") else 1
    if cmd == "logs":
        n = rest[0] if rest else 50
        _print({"ok": True, "logs": oplog.read(server.STATE_DIR, n)})
        return 0
    if cmd == "projects":
        _print(core.describe(server.ROLE))
        return 0
    if cmd == "matrix":
        _print({"ok": True, "matrix": core.ARGO_MATRIX})
        return 0
    if cmd == "integrations":
        _print(server.integrations_status())
        return 0
    if cmd == "status" and rest:
        r = core.run_action(rest[0], "status")
        oplog.record(server.STATE_DIR, "terminal", f"status {rest[0]}",
                     r.get("ok"), {"reason": r.get("reason", "")})
        _print(r)
        return 0 if r.get("ok") else 1
    if cmd == "action" and len(rest) >= 2:
        params = dict(a.split("=", 1) for a in rest[2:] if "=" in a)
        t0 = time.time()
        r = core.run_action(rest[0], rest[1], params,
                            dry_run="--dry-run" in rest)
        oplog.record(server.STATE_DIR, "terminal",
                     f"action {rest[0]} {rest[1]}", r.get("ok"),
                     {"dry_run": "--dry-run" in rest, "params": params,
                      "reason": r.get("reason", "")},
                     (time.time() - t0) * 1000)
        _print(r)
        return 0 if r.get("ok") else 1
    if cmd == "argo" and rest:
        params = dict(a.split("=", 1) for a in rest[1:] if "=" in a)
        t0 = time.time()
        r = core.argo_flow(rest[0], params, dry_run="--dry-run" in rest)
        oplog.record(server.STATE_DIR, "terminal", f"argo {rest[0]}",
                     r.get("ok"),
                     {"dry_run": "--dry-run" in rest, "params": params,
                      "reason": r.get("reason", "")},
                     (time.time() - t0) * 1000)
        _print(r)
        return 0 if r.get("ok") else 1
    if cmd == "four" and rest:
        url = next((a[4:] for a in rest if a.startswith("url=")), "")
        params = dict(a.split("=", 1) for a in rest[1:] if "=" in a)
        t0 = time.time()
        r = core.four_in_one(rest[0], server.ROLE, url,
                             dry_run="--dry-run" in rest, params=params)
        oplog.record(server.STATE_DIR, "terminal", f"four {rest[0]}",
                     r.get("ok"),
                     {"dry_run": "--dry-run" in rest, "params": params,
                      "reason": r.get("reason", "")},
                     (time.time() - t0) * 1000)
        _print(r)
        return 0 if r.get("ok") else 1
    print("用法: pcc [projects|matrix|integrations|status <项目>|"
          "action <项目> <动作> [k=v] [--dry-run]|four install|share|import|all [--dry-run] [k=v]|"
          "argo deploy|sync|keepalive|share [k=v] [--dry-run]|logs [n]|proxy use|off|status|doctor|speedtest|env|serve|init]  "
          "无参数进终端面板")
    return 2


def menu() -> int:
    while True:
        print(f"\n=== PCC 统一管理 v{core.VERSION}（{server.ROLE}）===")
        for i, pid in enumerate(core.role_projects(server.ROLE), 1):
            p = core.PROJECTS[pid]
            mark = "已安装" if core.installed(pid) else "未安装"
            print(f" {i}. {p['name']} [{mark}]")
        n = len(core.role_projects(server.ROLE))
        print(f" {n + 1}. ARGO×内核矩阵   {n + 2}. 四合一安装预览")
        print(f" {n + 3}. 四合一全协议预览   {n + 4}. 四合一全协议（一键全协议）   0. 退出")
        try:
            choice = input("选择: ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice == "0":
            return 0
        if choice == str(n + 1):
            _print(core.ARGO_MATRIX)
            continue
        if choice == str(n + 2):
            _print(core.four_in_one("install", server.ROLE, dry_run=True))
            continue
        if choice == str(n + 3):
            _print(core.four_in_one("all", server.ROLE, dry_run=True))
            continue
        if choice == str(n + 4):
            try:
                if input("确认四内核一键全协议（写操作）？[y/N] "
                         ).strip().lower() != "y":
                    continue
                raw = input("可选参数 k=v,k=v（回车默认，如 "
                            "domain=example.com）: ").strip()
            except (EOFError, KeyboardInterrupt):
                return 0
            params = dict(a.split("=", 1) for a in raw.split(",")
                          if "=" in a)
            r = core.four_in_one("all", server.ROLE, params=params)
            oplog.record(server.STATE_DIR, "menu", "four all",
                         r.get("ok"), {"params": params,
                                       "reason": r.get("reason", "")})
            _print(r)
            continue
        ids = list(core.role_projects(server.ROLE))
        if choice.isdigit() and 1 <= int(choice) <= len(ids):
            pid = ids[int(choice) - 1]
            actions = core.role_actions(pid, server.ROLE)
            for i, a in enumerate(actions, 1):
                print(f"  {i}. {a}")
            try:
                sub = input("动作（回车返回）: ").strip()
            except (EOFError, KeyboardInterrupt):
                return 0
            if sub.isdigit() and 1 <= int(sub) <= len(actions):
                action = actions[int(sub) - 1]
                try:
                    if action in core.WRITE_ACTIONS:
                        if input(f"确认执行 {pid} {action}？[y/N] "
                                 ).strip().lower() != "y":
                            continue
                    params = {"role": server.ROLE}
                    # Prompt for every placeholder the action needs,
                    # not just proxy use: import/set_endpoint/attach/
                    # env/speedtest used to fail with 缺少参数.
                    argv = core.PROJECTS[pid]["actions"].get(action, [])
                    joined = " ".join(argv)
                    if "{node}" in joined or action in (
                            "use", "env", "speedtest"):
                        params["node"] = input(
                            "代理端口或 host:port: ").strip()
                    if "{url}" in joined:
                        params["url"] = input("导入链接: ").strip()
                    if "{project}" in joined:
                        params["project"] = input(
                            "目标项目（xray/sing-box/mihomo）: ").strip()
                    if action in ("recommended", "all_protocols"):
                        raw = input("可选参数 k=v,k=v（回车默认）: ").strip()
                        params.update(dict(
                            a.split("=", 1) for a in raw.split(",")
                            if "=" in a))
                except (EOFError, KeyboardInterrupt):
                    return 0
                r = core.run_action(pid, action, params)
                oplog.record(server.STATE_DIR, "menu",
                             f"action {pid} {action}", r.get("ok"),
                             {"params": params,
                              "reason": r.get("reason", "")})
                _print(r)
            continue
        print("无效选择")
