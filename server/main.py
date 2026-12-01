"""Proxy Control Center server entrypoint.

Run:  python3 server/main.py serve [--bind 127.0.0.1] [--port 8788]
      python3 server/main.py init --admin-user admin --admin-pass '...'
      python3 server/main.py diag
"""
from __future__ import annotations

import argparse
import getpass
import os
import signal
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pcc import (actions, api_auth, api_clients, api_hosts, api_pty,
                 api_pull, api_system, api_tasks, auth, hub, inventory, util, version)
from pcc.pty.manager import PtyManager
from pcc.runner import Runner  # noqa: E402
from pcc.config import CONFIG  # noqa: E402
from pcc.context import Ctx  # noqa: E402
from pcc.db import Database  # noqa: E402
from pcc.web import App, Router  # noqa: E402


def build() -> Ctx:
    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    db.init()
    am = auth.AuthManager(db)
    hb = hub.Hub(db)
    reg = actions.init_registry()
    probes = _load_probes()
    return Ctx(db=db, auth=am, hub=hb, reg=reg, cfg=CONFIG,
               pty=PtyManager(db=db,
                              idle_seconds=CONFIG.pty_idle_seconds,
                              max_seconds=CONFIG.pty_max_seconds),
               ws_routes=[], probes=probes)


def _load_probes() -> dict:
    """服务端本机探测函数表（只读模块已归属服务端）。"""
    try:
        from pcc import readers
        return dict(readers.PROBES)
    except Exception as e:  # noqa: BLE001
        print(f"[pcc] probes unavailable: {e}", flush=True)
        return {}


def build_app(ctx: Ctx) -> App:
    router = Router()
    for mod in (api_auth, api_hosts, api_tasks, api_system, api_pull,
                api_clients, api_pty, inventory):
        mod.register(router, ctx)

    @router.get("/api/diag/ping", auth="public")
    def _ping(req):
        return {"pong": True, "ts": util.now()}

    router.static_dir = CONFIG.web_dist if os.path.isdir(CONFIG.web_dist) else None
    return App(router, ctx.auth, ws_routes=ctx.ws_routes)


# --------------------------------------------------------------------------- reaper
def start_runner(ctx: Ctx) -> Runner:
    """消费任务队列：没有常驻 Agent 后，由服务端自己按 transport 执行。"""
    r = Runner(ctx)
    ctx.runner = r
    r.start()
    print("[pcc] task runner started", flush=True)
    return r


def start_reaper(ctx: Ctx) -> threading.Thread:
    def loop():
        last_prune = 0.0
        while True:
            try:
                ctx.hub.reap_timeouts()
                # PTY 会话必须一起清扫：否则 max_seconds/idle_seconds 不生效，
                # 结束的会话会永久留在 manager._sessions 里
                if ctx.pty is not None:
                    killed = ctx.pty.sweep()
                    if killed:
                        print(f"[pcc] pty sweep closed {len(killed)} session(s)", flush=True)
                if time.time() - last_prune > 3600:
                    last_prune = time.time()
                    ctx.db.prune(CONFIG.metrics_retention_days)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[pcc] reaper: {e}\n")
            time.sleep(15)

    t = threading.Thread(target=loop, name="reaper", daemon=True)
    t.start()
    return t


# --------------------------------------------------------------------------- commands
def cmd_serve(args) -> int:
    ctx = build()
    if ctx.auth.user_count() == 0 and not args.allow_no_admin:
        print("[pcc] no administrator account yet.")
        print("[pcc] run:  proxyctl  ->  'Web 管理员账号'  or")
        print("[pcc]        python3 server/main.py init --admin-user admin --admin-pass '...'")
        if os.environ.get("PCC_NONINTERACTIVE") == "1" or not sys.stdin.isatty():
            print("[pcc] continuing without an account; the UI will offer first-run setup.")
        else:
            return 2
    if args.bind:
        CONFIG.bind = args.bind
    if args.port:
        CONFIG.port = args.port
    if args.tls_cert and args.tls_key:
        CONFIG.tls_cert, CONFIG.tls_key = args.tls_cert, args.tls_key

    app = build_app(ctx)
    start_reaper(ctx)
    start_runner(ctx)

    tls = None
    if CONFIG.tls_cert and CONFIG.tls_key:
        if not (os.path.isfile(CONFIG.tls_cert) and os.path.isfile(CONFIG.tls_key)):
            print(f"[pcc] TLS cert/key missing ({CONFIG.tls_cert}, {CONFIG.tls_key})")
            return 3
        tls = (CONFIG.tls_cert, CONFIG.tls_key)

    def _stop(signum, frame):
        print("[pcc] signal received, exiting", flush=True)
        os._exit(0)

    signal.signal(signal.SIGTERM, _stop)

    print(f"[pcc] data={CONFIG.data_dir} db={CONFIG.db_path}", flush=True)
    print(f"[pcc] manifest projects: {[p.id for p in ctx.reg.projects()]}", flush=True)
    if ctx.reg.errors:
        for e in ctx.reg.errors:
            print(f"[pcc] MANIFEST ERROR: {e}", flush=True)
    from pcc.web import serve as serve_web
    serve_web(app, CONFIG.bind, CONFIG.port, tls=tls)
    return 0


def cmd_init(args) -> int:
    ctx = build()
    user = args.admin_user or "admin"
    pw = args.admin_pass
    if not pw:
        if sys.stdin.isatty():
            pw = getpass.getpass("password for %s: " % user)
            pw2 = getpass.getpass("repeat: ")
            if pw != pw2:
                print("[pcc] passwords do not match")
                return 2
        else:
            print("[pcc] --admin-pass is required in non-interactive mode")
            return 2
    if ctx.auth.user_count() > 0:
        try:
            ctx.auth.set_password(
                int(ctx.db.scalar("SELECT id FROM users WHERE username=?", (user,), 0)), pw)
            print(f"[pcc] password reset for {user}")
            return 0
        except Exception as e:  # noqa: BLE001
            print(f"[pcc] cannot reset: {e}")
            return 1
    ctx.auth.create_user(user, pw, role="admin")
    print(f"[pcc] created administrator '{user}'")
    return 0


def cmd_diag(args) -> int:
    ctx = build()
    print(f"version         : {version.VERSION} ({version.CODENAME})")
    print(f"data dir        : {CONFIG.data_dir}")
    print(f"db              : {CONFIG.db_path} "
          f"({os.path.getsize(CONFIG.db_path) if os.path.exists(CONFIG.db_path) else 0} bytes)")
    print(f"manifests       : {CONFIG.manifests_dir}")
    for p in ctx.reg.projects():
        roles = ", ".join(r for r in ("server", "client") if p.role_supported(r)) or "none"
        print(f"  - {p.id:<14} roles={roles:<14} actions={len(p.actions())}")
    for e in ctx.reg.errors:
        print(f"  ! manifest error: {e}")
    print(f"users           : {ctx.auth.user_count()}")
    print(f"hosts           : {ctx.db.scalar('SELECT COUNT(*) FROM hosts', (), 0)}")
    print(f"web dist        : {CONFIG.web_dist} "
          f"({'present' if os.path.isdir(CONFIG.web_dist) else 'MISSING'})")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="pcc-server", description="Proxy Control Center server")
    ap.add_argument("--version", action="version", version=f"pcc {version.VERSION}")
    sub = ap.add_subparsers(dest="cmd")

    sp = sub.add_parser("serve", help="run the control center")
    sp.add_argument("--bind")
    sp.add_argument("--port", type=int)
    sp.add_argument("--tls-cert")
    sp.add_argument("--tls-key")
    sp.add_argument("--allow-no-admin", action="store_true")
    sp.set_defaults(func=cmd_serve)

    ip = sub.add_parser("init", help="create or reset an administrator")
    ip.add_argument("--admin-user")
    ip.add_argument("--admin-pass")
    ip.set_defaults(func=cmd_init)

    dp = sub.add_parser("diag", help="print diagnostics")
    dp.set_defaults(func=cmd_diag)

    args = ap.parse_args(argv)
    if not getattr(args, "cmd", None):
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
