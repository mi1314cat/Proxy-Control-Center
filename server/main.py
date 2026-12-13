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
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pcc import (actions, api_auth, api_clients, api_hosts, api_pty,
                 api_client, api_deploy, api_panels, api_prefs, api_pull, api_share_live,
                 api_sub, api_sub_admin, api_install,
                 api_system, api_tasks, api_hy2, api_kernel_upgrade,
                 api_tunnel, api_argo, landing,
                 auth, hub,
                 inventory, pwrecovery, role, selfhost, sub_content, util, version,
                 api_configs, api_mcp, api_vendor,
)
from pcc.subscriptions import SubscriptionManager
from pcc.pty.manager import PtyManager
from pcc.runner import Runner  # noqa: E402
from pcc.config import CONFIG  # noqa: E402
from pcc.context import Ctx  # noqa: E402
from pcc.db import Database  # noqa: E402
from pcc.web import App, Router  # noqa: E402


def build() -> Ctx:
    # 角色必须在启动时确定且合法：宁可拒绝启动，也不要"悄悄按 server 跑"。
    try:
        current_role = role.current()
    except RuntimeError as e:
        print(f"[pcc] FATAL: {e}", flush=True)
        raise SystemExit(4)
    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    db.init()
    am = auth.AuthManager(db)
    hb = hub.Hub(db)
    reg = actions.init_registry()
    probes = _load_probes()
    ctx = Ctx(db=db, auth=am, hub=hb, reg=reg, cfg=CONFIG,
              pty=PtyManager(db=db,
                             idle_seconds=CONFIG.pty_idle_seconds,
                             max_seconds=CONFIG.pty_max_seconds),
              ws_routes=[], probes=probes,
              content_provider=sub_content.content_for)
    # 订阅内容一律来自原项目产物；PCC 不生成任何代理配置
    ctx.subscriptions = SubscriptionManager(db, content_provider=sub_content.content_for)
    # 破坏性动作收尾（审计 ❌-6）：删节点 / 内核装·卸成功后自动清幽灵行 + 自动清点 +
    # 广播失效。回调内部起后台线程，绝不阻塞 runner 的任务完成回报。
    from pcc import post_action
    ctx.hub.on_finish = lambda task: post_action.spawn(ctx, task)
    selfhost.ensure(ctx)
    # 把历史遗留的 host 行并进本机 'local'，并清掉不属于当前角色的内核行。
    # 否则扫描结果会挂在旧 host_id 上，仪表盘/内核页只查 'local' 而"看不见内核"。
    try:
        merged = selfhost.merge_legacy_hosts(ctx)
        pruned = selfhost.prune_other_role(ctx)
        if merged or pruned:
            print(f"[pcc] host normalize: merged={merged} hosts, pruned={pruned} foreign-role rows",
                  flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[pcc] host normalize failed: {e}", flush=True)
    print(f"[pcc] role={current_role} base_path={CONFIG.mount_path or '/'}", flush=True)
    # 伪装页：单例静态服务，只在服务端存在。默认不拉起；上次是开着的（且已有页面）
    # 才自动恢复 —— 否则 PCC 重启会让已经指向 127.0.0.1:18080 的域名变成 502，
    # 那比"不回落"更显眼。失败只警告，不拖垮服务启动。
    if current_role == "server":
        try:
            booted = landing.boot(db)
            if booted.get("started"):
                print(f"[pcc] landing started on {booted.get('bind')}", flush=True)
            elif booted.get("reason"):
                print(f"[pcc] landing not started: {booted['reason']}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[pcc] landing boot skipped: {e}", flush=True)
    return ctx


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
                api_clients, api_pty, inventory, api_sub, api_sub_admin,
                api_deploy, api_client, api_panels, api_prefs, api_share_live,
                api_configs, api_hy2, api_kernel_upgrade, api_install,
                api_vendor,
                api_tunnel, api_argo, api_mcp, landing):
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
def _maybe_autostart_landing(ctx) -> None:
    """`landing.autostart=1` 时，服务启动后把伪装页拉起来。

    为什么必须做：面板上那个「开机自动拉起」开关如果只是**存了个值**、没人执行，
    就是假成功 —— 而 landing 是 pcc-server 的**子进程**，每次升级/重启 PCC 都会把它带走；
    Argo 的回源端口（默认 127.0.0.1:18080）随即变成没人听，公网域名立刻 502。
    （2026-12-12 真机就是这样：升级到 v0.2.69 后隧道从 200 变 502，直到手点一次"启动"。）

    失败不阻塞启动：只打一行日志（面板的 landing 卡片会显示 last_error）。
    """
    try:
        from pcc import landing
        if landing._read_setting(landing.SETTING_AUTOSTART, "0", db=ctx.db) != "1":
            return None
        # 放到后台线程：首选端口可能要多等几秒（旧进程/TIME_WAIT），
        # 但**绝不许**因此拖慢面板启动。
        def _run() -> None:
            try:
                # 后台线程里可以等久一点：升级时旧进程可能还要十几秒才放开端口
                out = landing.start(ctx.db, wait_s=60)
                print(f"[pcc] landing autostart: {out.get('bind') or out.get('reason') or out}",
                      flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[pcc] landing autostart failed: {type(e).__name__}: {e}", flush=True)

        import threading
        th = threading.Thread(target=_run, name="pcc-landing-autostart", daemon=True)
        th.start()
        return th
    except Exception as e:  # noqa: BLE001 —— 自动拉起失败不许影响控制台启动
        print(f"[pcc] landing autostart failed: {type(e).__name__}: {e}", flush=True)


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
    _maybe_autostart_landing(ctx)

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
                int(ctx.db.scalar("SELECT id FROM users WHERE username=?", (user,), 0)), pw,
                source="install")
            print(f"[pcc] password reset for {user}")
            return 0
        except Exception as e:  # noqa: BLE001
            print(f"[pcc] cannot reset: {e}")
            return 1
    # 安装器创建的初始管理员：首次登录必须改密
    ctx.auth.create_user(user, pw, role="admin",
                         must_change=bool(getattr(args, "must_change", False)))
    # 安装时设置的密码也要进 root-only 恢复副本（终端里能查，Web 永不返回）。
    pwrecovery.record(ctx.db, user, pw, "install")
    print(f"[pcc] created administrator '{user}'"
          f"{' (password change required at first login)' if getattr(args, 'must_change', False) else ''}")
    return 0


def cmd_diag(args) -> int:
    ctx = build()
    print(f"version         : {version.VERSION} ({version.CODENAME})")
    print(f"role            : {role.current()}")
    print(f"base path       : {CONFIG.mount_path or '/'}")
    print(f"data dir        : {CONFIG.data_dir}")
    print(f"db              : {CONFIG.db_path} "
          f"({os.path.getsize(CONFIG.db_path) if os.path.exists(CONFIG.db_path) else 0} bytes)")
    schema = ctx.db.scalar("SELECT value FROM meta WHERE key='schema_version'", (), "?")
    print(f"schema version  : {schema}")
    print(f"manifests       : {CONFIG.manifests_dir}")
    for p in ctx.reg.projects():
        roles = ", ".join(r for r in ("server", "client") if p.role_supported(r)) or "none"
        print(f"  - {p.id:<14} roles={roles:<14} actions={len(p.actions())}")
    for e in ctx.reg.errors:
        print(f"  ! manifest error: {e}")
    print(f"users           : {ctx.auth.user_count()}")
    print(f"sessions        : {ctx.auth.session_count()}")
    print(f"metrics rows    : {ctx.db.scalar('SELECT COUNT(*) FROM metrics', (), 0)}")
    print(f"web dist        : {CONFIG.web_dist} "
          f"({'present' if os.path.isdir(CONFIG.web_dist) else 'MISSING'})")
    print(f"initial cred    : {'present' if os.path.isfile(CONFIG.initial_admin_path) else 'none'}")
    return 0


def _fmt_ts(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "-"


def cmd_admin_password(args) -> int:
    """``proxyctl admin password show|forget|enable|status``（仅 root）。

    为什么单独一个子命令：终端是**本机 root 的信任边界内**，这里看密码是
    便利性设计（root 本来就能读 shadow / 内存 / 改二进制）。Web 侧永远没有
    这个入口，也不会有任何接口返回明文 —— 见 tests/test_admin_password_recovery.py
    的 HTTP 泄漏断言与 docs/28-terminal-password-recovery.md。

    权限检查必须在 ``build()`` **之前**：非 root 时连库都不该碰（库不可读时也要
    给出"需要 root"，而不是一个看不懂的 sqlite 错误）。
    """
    if os.geteuid() != 0:
        print("[pcc] must run as root", file=sys.stderr)
        return 1
    sub = (getattr(args, "sub", None) or "show").strip().lower()
    ctx = build()
    if sub == "forget":
        had = pwrecovery.forget()
        pwrecovery.set_enabled(ctx.db, False)
        ctx.db.audit("cli:root", "auth.password_recovery.off",
                     detail={"removed": bool(had)})
        print("[pcc] 已关闭管理员密码恢复（admin.password_recovery=off）")
        print(f"[pcc] {'已删除' if had else '没有需要删除的'}密码副本：{pwrecovery.path()}")
        print("[pcc] 以后设置新密码也不会再写这份副本。要重开："
              "sudo proxyctl admin password enable")
        return 0
    if sub == "enable":
        pwrecovery.set_enabled(ctx.db, True)
        ctx.db.audit("cli:root", "auth.password_recovery.on")
        print("[pcc] 已开启管理员密码恢复（admin.password_recovery=on）")
        print("[pcc] 下次设置密码（Web / CLI / 终端菜单）时会写入 root-only 副本："
              f"{pwrecovery.path()}")
        return 0
    if sub == "status":
        on = pwrecovery.enabled(ctx.db)
        info = pwrecovery.describe()
        print(f"recovery setting: {'on' if on else 'off'} (admin.password_recovery)")
        print(f"recovery file   : {'present' if info['exists'] else 'absent'} "
              f"({info['path']})")
        if info["exists"]:
            data = info["data"] or {}
            print(f"  username      : {data.get('username', '?')}")
            print(f"  source        : {pwrecovery.SOURCE_LABELS.get(data.get('source'), data.get('source', '?'))}")
            print(f"  updated_at    : {_fmt_ts(data.get('updated_at'))}")
            print(f"  mode          : {format(info['mode'], 'o') if info['mode'] is not None else '?'}")
        return 0
    if sub != "show":
        print(f"[pcc] 未知 password 子命令: {sub}（show|forget|enable|status）",
              file=sys.stderr)
        return 2

    info = pwrecovery.describe()
    data = info["data"]
    if not pwrecovery.enabled(ctx.db):
        # 开关关着就不该还能看到密码：顺手清掉可能残留的旧文件。
        pwrecovery.forget()
        print("[pcc] 管理员密码恢复已关闭（admin.password_recovery=off）—— "
              "没有可查看的密码。")
        print("[pcc] 要重开：sudo proxyctl admin password enable")
        return 1
    if not data:
        if info["exists"]:
            print(f"[pcc] {info['path']} 已损坏或无法解析（删掉它再改一次密码即可重建）。")
        else:
            print("[pcc] 未开启或已删除：没有保存的密码副本。")
            print("[pcc] 它只记录「最近一次设置的管理员密码」；安装、改密之后才会有。")
            print("[pcc] 现在可以：sudo proxyctl admin reset-password"
                  "（写入新密码并立刻可查）")
        return 1
    mode = format(info["mode"], "o") if info["mode"] is not None else "?"
    owner = "root" if info["uid"] == 0 else str(info["uid"])
    print("── 最近一次设置的管理员密码（终端专查）──")
    print(f"  用户名     : {data.get('username', '')}")
    print(f"  密码       : {data.get('password', '')}")
    print(f"  最近设置   : {_fmt_ts(data.get('updated_at'))}")
    print(f"  来源       : {pwrecovery.SOURCE_LABELS.get(data.get('source'), data.get('source', ''))}")
    print(f"  文件       : {info['path']}（{mode}，属主 {owner}）")
    print("  提示       : 仅 root 可见，Web 端永不显示；若你觉得不安全，用 [3] 重置或删掉该文件。")
    return 0


def cmd_admin(args) -> int:
    """SSH 侧账户管理。Web 挂了也必须能用。"""
    action = args.action or "status"

    # 「终端能看密码」：单独一条，权限检查在 build() 之前，非 root 直接拒绝。
    if action == "password":
        return cmd_admin_password(args)

    ctx = build()

    if action == "count":
        print(int(ctx.auth.user_count()))
        return 0

    if action == "status":
        print(f"role            : {role.current()}")
        print(f"env             : {os.environ.get('PCC_ENV_FILE', CONFIG.etc_dir)}")
        rows = ctx.db.q("SELECT id, username, role, disabled, last_login, "
                        "must_change_password FROM users ORDER BY id")
        if not rows:
            print("users           : (none)")
        for r in rows:
            first_login = "never" if not r["last_login"] else "yes"
            print(f"user            : {r['username']} "
                  f"(role={r['role']}, disabled={bool(r['disabled'])}, "
                  f"must_change={bool(r['must_change_password'])}, logged_in={first_login})")
        print(f"sessions        : {ctx.auth.session_count()}")
        path = CONFIG.initial_admin_path
        # 「终端能不能看到密码」也要在这里回答：老版本只报 initial-admin，
        # 用户改密后菜单就只剩一句"不可查"。恢复副本是 root-only 的，终端可查。
        rec = pwrecovery.describe()
        rec_data = rec["data"] or {}
        if rec["exists"] and rec_data:
            print(f"recovery file   : present at {rec['path']} "
                  f"(source={rec_data.get('source', '?')}, "
                  f"updated={_fmt_ts(rec_data.get('updated_at'))}) — 终端可查")
            print("                  sudo proxyctl admin password show   # 查看")
        elif not pwrecovery.enabled(ctx.db):
            print("recovery file   : disabled (admin.password_recovery=off)")
        else:
            print("recovery file   : none yet (设置过密码后才会生成)")
        # 「我现在到底该用哪个密码」—— 用户反馈：重装后没人告诉他密码是哪个，
        # 只能自己翻文件。这里必须直接回答，而不是只报文件在不在。
        if os.path.isfile(path):
            print(f"initial cred    : present at {path} (0600) — password not yet changed")
            print("password to use : 初始密码就是下面的那条（还没改过）")
            print("                  sudo proxyctl admin show-initial   # 查看")
        else:
            print("initial cred    : destroyed (initial password already replaced)")
            if rec["exists"] and rec_data:
                print("password to use : 你最后一次设置的密码（终端可查："
                      "sudo proxyctl admin password show）")
            else:
                print("password to use : 你最后一次设置的密码（初始密码已被修改，PCC 无法找回）")
            print("  if forgotten  : sudo proxyctl admin reset-password  # 立即吊销所有会话")
        return 0

    if action == "show-initial":
        if os.geteuid() != 0:
            print("[pcc] must run as root", file=sys.stderr)
            return 1
        path = CONFIG.initial_admin_path
        if not os.path.isfile(path):
            print("[pcc] 初始密码已不可查（initial-admin 已销毁：初始密码已被修改，"
                  "或安装时密码由你指定）。")
            print("[pcc] 现在该用的是：你最后一次设置的密码。")
            print("[pcc] 如需重置：sudo proxyctl admin reset-password（会立即吊销所有会话）")
            return 1
        with open(path, "r", encoding="utf-8") as fh:
            data = dict(line.split("=", 1) for line in fh.read().splitlines() if "=" in line)
        print("── 初始管理员凭据（首次登录强制修改）──")
        print(f"  用户名 : {data.get('username', '')}")
        print(f"  初始密码: {data.get('password', '')}")
        print(f"  Web 地址: {data.get('url', '')}")
        print(f"  创建时间: {data.get('created_at', '')}")
        print("  说明   : 这个文件只对「尚未改密的初始管理员」有效；改密后自动销毁。")
        print("  重置   : sudo proxyctl admin reset-password")
        return 0

    if action in ("reset-password", "change-password"):
        if os.geteuid() != 0:
            print("[pcc] must run as root", file=sys.stderr)
            return 1
        user = args.admin_user or "admin"
        row = ctx.db.q1("SELECT id FROM users WHERE username=?", (user,))
        if row is None:
            print(f"[pcc] no such user: {user}", file=sys.stderr)
            return 1
        pw = args.admin_pass
        if not pw:
            if not sys.stdin.isatty():
                print("[pcc] --admin-pass required in non-interactive mode", file=sys.stderr)
                return 2
            pw = getpass.getpass(f"new password for {user}: ")
            pw2 = getpass.getpass("repeat: ")
            if pw != pw2:
                print("[pcc] passwords do not match", file=sys.stderr)
                return 2
        try:
            ctx.auth.set_password(int(row["id"]), pw,
                                  source=(getattr(args, "source", "") or "cli"))
        except Exception as e:  # noqa: BLE001
            print(f"[pcc] cannot set password: {e}", file=sys.stderr)
            return 1
        ctx.db.audit(f"cli:root", "auth.password_reset", target=f"user:{user}",
                     detail={"via": "proxyctl"})
        print(f"[pcc] password updated for {user}; all sessions revoked")
        if not os.path.isfile(CONFIG.initial_admin_path):
            print("[pcc] initial credential file: already absent")
        if pwrecovery.enabled(ctx.db) and pwrecovery.load():
            print(f"[pcc] 已保存到 root-only 副本（终端可查）：{pwrecovery.path()}")
        return 0

    if action == "kick-all":
        if os.geteuid() != 0:
            print("[pcc] must run as root", file=sys.stderr)
            return 1
        n = int(ctx.db.scalar("SELECT COUNT(*) FROM sessions", (), 0) or 0)
        ctx.db.execute("DELETE FROM sessions")
        ctx.db.audit("cli:root", "auth.kick_all", detail={"sessions": n})
        print(f"[pcc] revoked {n} session(s)")
        return 0

    print(f"[pcc] unknown admin action: {action}", file=sys.stderr)
    return 2


def cmd_egress(args) -> int:
    """SSH 侧出口管理：Web 不可用时的兜底恢复（proxyctl egress off）。

    ``off`` / ``direct`` 是**救命通道**：先做系统文件层（不依赖数据库、不依赖 Web），
    再尽力把状态写回库。即使 environment.d 被写坏、systemd 环境里残留代理变量，
    这条命令也必须把机器拉回直连。
    """
    from pcc import egress as eg
    action = (args.action or "status").strip().lower()

    if action in ("off", "direct"):
        info = eg.restore_direct(online=True, rescue_git=True)
        removed = info.get("removed") or []
        print(f"[pcc] 已删除系统代理文件 {len(removed)} 个")
        for path in removed:
            print(f"  - {path}")
        for err in info.get("errors") or []:
            print(f"  ! {err}", file=sys.stderr)
        print(f"[pcc] systemd manager 环境已清理（new services 不会再继承代理变量）")
        clients = info.get("clients") or {}
        git = clients.get("git") or {}
        if git.get("present"):
            if git.get("cleared"):
                print(f"[pcc] git 里配的代理已失效（{git.get('url')}），已清除")
            else:
                print(f"[pcc] git 里配的代理仍然可用，保留：{git.get('url')}"
                      "（要清：git config --global --unset-all http.proxy）")
        direct = info.get("direct") or {}
        print(f"[pcc] 直连 github.com：{'通' if direct.get('ok') else '不通'}"
              f"（{direct.get('detail', '')}，{direct.get('latency_ms', 0)}ms）")
        try:
            ctx = build()
            eg.set_choice(ctx.db, "direct")
            print("[pcc] 出口状态已置为 direct")
        except Exception as e:  # noqa: BLE001  库挂了也不能影响救命
            print(f"[pcc] 注意：数据库状态未更新（{e}）；文件层面已经是直连", file=sys.stderr)
        return 0

    if action == "doctor":
        res = eg.doctor(online=True)
        for c in res["checks"]:
            print(f"  [{c['level']:<4}] {c['title']}：{c['detail']}")
        return 0 if res["ok"] else 1

    ctx = build()
    if action == "status":
        st = eg.load_state(ctx.db)
        info = eg.status()
        print(f"choice      : {st.choice}")
        if st.candidate:
            print(f"candidate   : {st.candidate.get('host')}:{st.candidate.get('port')} "
                  f"({st.candidate.get('scheme')})")
        print(f"verified    : {st.verified_ok} ({st.detail})")
        sysinfo = eg.system_status()
        print(f"scope       : {st.scope}")
        print(f"system proxy: {'ON ' + sysinfo['url'] if sysinfo['enabled'] else 'off'}")
        print(f"files       : {sysinfo['env_file']} exists={sysinfo['env_file_exists']}")
        print(f"              {sysinfo['profile_file']} exists={sysinfo['profile_file_exists']}")
        if sysinfo.get("problems"):
            print("problems    :")
            for prob in sysinfo["problems"]:
                print(f"  ! {prob}")
        last = st.last_apply or {}
        if last:
            print(f"last apply  : {last.get('action')} applied={last.get('applied')} "
                  f"rolled_back={last.get('rolled_back')} {last.get('detail') or ''}")
        print("candidates  :")
        for c in info["candidates"]:
            print(f"  - {c['kernel']:<9} {c['url']:<28} {c['source']}")
        if info["excluded"]:
            print("excluded    :")
            for c in info["excluded"]:
                print(f"  - {c['kernel']:<9} {c['host']}:{c['port']}  {c['note'] or c['source']}")
        return 0
    if action == "system":
        # proxyctl egress system [on|off]
        sub = (getattr(args, "value", "") or "").strip().lower()
        if sub in ("off", "disable", "0"):
            info = eg.clear_system()
            st = eg.load_state(ctx.db)
            st.scope = "pcc"
            st.detail = re.sub(r"；已写入整机代理.*$", "", st.detail or "")
            st.last_apply = {"ts": time.time(), "action": "system-off",
                             "applied": True, "rolled_back": False,
                             "detail": "proxyctl 关闭整机代理"}
            eg.save_state(ctx.db, st)
            print(f"整机代理已关闭（已删除 {len(info.get('removed') or [])} 个文件）")
            for path in info.get("removed") or []:
                print(f"  - {path}")
            return 0
        if sub in ("on", "enable", "1"):
            st = eg.load_state(ctx.db)
            cand = st.candidate or {}
            if st.choice == "direct" or not cand.get("host"):
                print("当前是直连，没有可写入的代理；请先 proxyctl egress set <kernel>", file=sys.stderr)
                return 2
            url = f"{cand.get('scheme') or 'http'}://{cand.get('host')}:{cand.get('port')}"
            try:
                info = eg.apply_system(url)
            except Exception as e:  # noqa: BLE001  被护栏拒绝（含卡在哪一步）
                print(f"整机代理未启用：{e}", file=sys.stderr)
                return 1
            if info.get("rolled_back"):
                print(f"整机代理写入后自检失败，已自动回滚：{info.get('detail')}", file=sys.stderr)
                return 1
            st.scope = "system"
            st.last_apply = {"ts": time.time(), "action": "system-on", "url": url,
                             "applied": bool(info.get("applied")), "rolled_back": False,
                             "detail": info.get("detail")}
            eg.save_state(ctx.db, st)
            print(f"整机代理已启用：{info.get('proxy') or url}")
            print(f"  写入 {info.get('env_file')} 与 {info.get('profile_file')}")
            print("  只对**新启动**且读取环境变量的程序生效；已运行进程需重启")
            print("  关闭：proxyctl egress off")
            return 0
        info = eg.system_status()
        print(f"整机代理：{'ON ' + info['url'] if info['enabled'] else 'off'}")
        print(f"  文件 {info['env_file']} 存在={info['env_file_exists']}")
        return 0
    if action == "set":
        choice = (args.value or "").strip().lower()
        cur = eg.load_state(ctx.db)
        if (cur.scope or "pcc") == "system":
            print("当前是整机作用域：先 proxyctl egress system off（或 proxyctl egress off），"
                  "再切 PCC 自身出口", file=sys.stderr)
            return 2
        try:
            st = eg.set_choice(ctx.db, choice)
        except Exception as e:  # noqa: BLE001
            print(f"[pcc] {e}", file=sys.stderr)
            return 1
        print(f"[pcc] egress -> {st.choice} verified={st.verified_ok} ({st.detail})")
        return 0 if st.verified_ok else 1
    print(f"[pcc] unknown egress action: {action}", file=sys.stderr)
    return 2


def cmd_port(args) -> int:
    """端口查询与可用性校验（真正的改端口由 proxyctl 做，带回滚）。"""
    action = args.action or "show"
    env_file = os.environ.get("PCC_ENV_FILE") or os.path.join(
        CONFIG.etc_dir, "server.env")
    if action == "show":
        print(f"bind : {CONFIG.bind}")
        print(f"port : {CONFIG.port}")
        print(f"base : {CONFIG.mount_path or '/'}")
        print(f"env  : {env_file}")
        return 0
    if action == "check":
        if not args.value:
            print("[pcc] port check requires a value", file=sys.stderr)
            return 2
        port = int(args.value)
        ok = _port_available(CONFIG.bind, port)
        print("free" if ok else "busy")
        return 0 if ok else 1
    if action == "pick":
        start = int(args.value or CONFIG.port)
        for p in range(start, min(start + 200, 65536)):
            if _port_available(CONFIG.bind, p):
                print(p)
                return 0
        print("[pcc] no free port found in range", file=sys.stderr)
        return 1
    print(f"[pcc] unknown port action: {action}", file=sys.stderr)
    return 2


def _listening_ports() -> set[int]:
    """当前被监听的端口集合（TCP LISTEN + UDP 绑定）。

    多个来源合并，任一可用即可；都不可用时返回空集，由 bind 探测兜底：
      1. ``ss``（最准，但依赖 iproute2 与权限）
      2. ``/proc/net/tcp{,6}/udp{,6}``（内核视图；在受限容器里可能是空文件）
    """
    import subprocess
    ports: set[int] = set()

    for args in (["ss", "-lntH"], ["ss", "-lnuH"]):
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            break
        if out.returncode != 0:
            continue
        for line in out.stdout.splitlines():
            f = line.split()
            if len(f) >= 4:
                try:
                    ports.add(int(f[3].rsplit(":", 1)[1]))
                except (ValueError, IndexError):
                    continue

    for path, need_listen in (("/proc/net/tcp", True), ("/proc/net/tcp6", True),
                              ("/proc/net/udp", False), ("/proc/net/udp6", False)):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                next(fh, None)
                for line in fh:
                    f = line.split()
                    if len(f) < 4:
                        continue
                    if need_listen and f[3] != "0A":
                        continue
                    try:
                        ports.add(int(f[1].rsplit(":", 1)[1], 16))
                    except (ValueError, IndexError):
                        continue
        except OSError:
            continue
    return ports


def _port_available(host: str, port: int) -> bool:
    """端口是否可用。

    双重判定，缺一不可：
      1. /proc 里没有任何监听占用该端口（覆盖"别的地址已监听"的情形）；
      2. 目标地址能真正 bind 成功。
    只做 bind 会漏判：Linux 上已有 127.0.0.1:P 在监听时，
    再 bind 0.0.0.0:P 仍可能成功（SO_REUSEADDR 语义）。
    """
    import socket as _s
    if port in _listening_ports():
        return False
    # 独立信号：若真有进程在该端口监听，TCP 连接会成功。
    # 这是对"通配 bind 假成功"的补充判定（限制容器里 ss/proc 可能不可见）。
    for probe_host, fam in (("127.0.0.1", _s.AF_INET), ("::1", _s.AF_INET6)):
        try:
            c = _s.socket(fam, _s.SOCK_STREAM)
            c.settimeout(0.35)
            try:
                if c.connect_ex((probe_host, port)) == 0:
                    return False
            finally:
                c.close()
        except OSError:
            continue
    fams = []
    if host in ("0.0.0.0", "::", ""):
        fams = [(_s.AF_INET, "0.0.0.0"), (_s.AF_INET6, "::")]
    elif ":" in host:
        fams = [(_s.AF_INET6, host)]
    else:
        fams = [(_s.AF_INET, host)]
    # 探测 socket 必须与真实服务端的绑定方式一致（都设 SO_REUSEADDR），
    # 否则处于 TIME_WAIT 的端口会被误判为"被占用"——而服务端其实能绑上。
    # "确实有人在监听"由上面的 ss//proc 与 connect 探测负责。
    for fam, h in fams:
        s = _s.socket(fam, _s.SOCK_STREAM)
        try:
            s.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
            s.bind((h, port))
        except OSError:
            return False
        finally:
            s.close()
    return True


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
    ip.add_argument("--must-change", action="store_true",
                    help="require a password change at first login (installer default)")
    ip.set_defaults(func=cmd_init)

    dp = sub.add_parser("diag", help="print diagnostics")
    dp.set_defaults(func=cmd_diag)

    ad = sub.add_parser("admin", help="account management over SSH")
    ad.add_argument("action", nargs="?",
                    choices=["status", "count", "show-initial", "reset-password",
                             "change-password", "kick-all", "password"])
    # `admin password show|forget|enable|status` 的第二段
    ad.add_argument("sub", nargs="?",
                    choices=["show", "forget", "enable", "status"])
    ad.add_argument("--admin-user")
    ad.add_argument("--admin-pass")
    # 只影响 root-only 恢复副本里的"谁改的"标注（install|cli|terminal|web）
    ad.add_argument("--source", default="cli")
    ad.set_defaults(func=cmd_admin)

    eg = sub.add_parser("egress", help="client egress (outbound proxy) control")
    eg.add_argument("action", nargs="?",
                    choices=["status", "off", "set", "system", "doctor", "direct"])
    eg.add_argument("value", nargs="?")
    eg.set_defaults(func=cmd_egress)

    pp = sub.add_parser("port", help="port info / availability check")
    pp.add_argument("action", nargs="?", choices=["show", "check", "pick"])
    pp.add_argument("value", nargs="?")
    pp.set_defaults(func=cmd_port)

    args = ap.parse_args(argv)
    if not getattr(args, "cmd", None):
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
