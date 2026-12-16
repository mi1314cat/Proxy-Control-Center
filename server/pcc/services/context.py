"""应用上下文构建：只读/静默/告警策略集中在这里。

`server/main.py:build()` 与 CLI 都调用 ``open_ctx``，保证：

* 角色校验只有一份（非法角色 → ``SystemExit(4)`` 给 Web 进程，CLI 映射 7）；
* 写路径（注册表、自愈合并、prune）只在 ``read_only=False`` 时发生；
* ``read_only=True`` 时数据库用 SQLite ``mode=ro`` 连接，不建目录、不写库；
  DB 文件不存在时只给一份内存空表（``status/verify`` 可以照常回答"尚未初始化"）；
* ``quiet=True`` 不向 stdout 打印任何内容（``--json`` 的 stdout 只留一行 JSON）。
"""
from __future__ import annotations

import os
import sys
import contextlib

from .errors import ServiceError


def _load_probes(quiet: bool) -> dict:
    try:
        from .. import readers
        return dict(readers.PROBES)
    except Exception as e:  # noqa: BLE001
        if not quiet:
            print(f"[pcc] probes unavailable: {e}", flush=True)
        return {}


def open_ctx(*, read_only: bool = False, quiet: bool = True,
             announce: bool = False, fatal_role: bool = False,
             with_pty: bool = True):
    """打开一个共享应用上下文。

    ``quiet``    关闭本函数/加载器的所有提示输出；写命令与 ``--json`` 应传 True。
    ``announce`` 兼容 ``main.build()``：打印 host 归并/角色行（服务启动日志）。
    """
    from .. import actions, auth, hub, post_action, role, selfhost, sub_content
    from ..config import CONFIG
    from ..context import Ctx
    from ..db import Database
    from ..subscriptions import SubscriptionManager

    # 角色必须先确定且合法：宁可拒绝，也不要悄悄按 server 跑。
    try:
        current_role = role.current()
    except RuntimeError as e:
        if fatal_role:
            print(f"[pcc] FATAL: {e}", flush=True)
            raise SystemExit(4)
        raise ServiceError(
            "DEPENDENCY_MISSING",
            f"PCC 角色未配置/非法（{e}）。请用 --role server|client 或在环境文件里设置 PCC_ROLE",
            data={"reason": str(e)}) from None

    if not read_only:
        CONFIG.ensure_dirs()

    db_path = CONFIG.db_path
    if read_only:
        if os.path.isfile(db_path):
            db = Database(db_path, read_only=True)
        else:
            # 空只读视图：不触碰磁盘上的未初始化实例。
            db = Database(":memory:")
            db.init()
            db.read_only = True   # 空视图也禁止写：只读上下文语义一致
    else:
        db = Database(db_path)
        db.init()

    am = auth.AuthManager(db)
    hb = hub.Hub(db)
    if quiet:
        # Registry 加载错误默认 print 到 stdout；--json 模式下不能污染 stdout。
        with contextlib.redirect_stdout(sys.stderr):
            reg = actions.init_registry()
    else:
        reg = actions.init_registry()
    pty = None
    if with_pty and not read_only:
        from ..pty.manager import PtyManager
        pty = PtyManager(db=db, idle_seconds=CONFIG.pty_idle_seconds,
                         max_seconds=CONFIG.pty_max_seconds)
    ctx = Ctx(db=db, auth=am, hub=hb, reg=reg, cfg=CONFIG, pty=pty,
              ws_routes=[], probes=_load_probes(quiet),
              content_provider=sub_content.content_for)
    ctx.subscriptions = SubscriptionManager(db, content_provider=sub_content.content_for)

    if not read_only:
        # 与旧 main.build() 完全同一份副作用；只读上下文明确跳过。
        ctx.hub.on_finish = lambda task: post_action.spawn(ctx, task)
        selfhost.ensure(ctx)
        try:
            merged = selfhost.merge_legacy_hosts(ctx)
            pruned = selfhost.prune_other_role(ctx)
            if announce and (merged or pruned):
                print(f"[pcc] host normalize: merged={merged} hosts, "
                      f"pruned={pruned} foreign-role rows", flush=True)
        except Exception as e:  # noqa: BLE001
            if not quiet:
                print(f"[pcc] host normalize failed: {e}", flush=True)
        if announce:
            print(f"[pcc] role={current_role} base_path={CONFIG.mount_path or '/'}",
                  flush=True)
    return ctx
