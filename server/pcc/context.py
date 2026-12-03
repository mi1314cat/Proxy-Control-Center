"""Shared application context handed to every API module."""
from __future__ import annotations

from dataclasses import dataclass

from . import actions, auth, hub
from .config import CONFIG, Config
from .db import Database


@dataclass
class Ctx:
    db: Database
    auth: auth.AuthManager
    hub: hub.Hub
    reg: actions.Registry
    cfg: Config
    pty: object = None                 # PtyManager
    ws_routes: list = None             # [(regex, handler(ws_handler, req, **params))]
    probes: dict = None                # (project_id, role) -> probe fn
    subscriptions: object = None       # SubscriptionManager（Server 角色）
    content_provider: object = None    # kernel -> 内容 dict（读取原项目产物）

    def __post_init__(self):
        if self.ws_routes is None:
            self.ws_routes = []
        if self.probes is None:
            self.probes = {}

    def project_or_404(self, project_id: str):
        proj = self.reg.project(project_id)
        if proj is None:
            from .util import not_found
            raise not_found(f"unknown project '{project_id}'")
        return proj

    def host_or_404(self, host_id: str) -> dict:
        from .db import to_dict
        from .util import not_found
        row = self.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise not_found(f"unknown host '{host_id}'")
        return to_dict(row)
