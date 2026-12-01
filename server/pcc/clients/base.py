"""四内核客户端 Adapter 的统一契约。

设计约束（来自 Phase 1 需求）：
  * 四个客户端**各自独立**读取，不合并成一份配置。
  * 一键刷新 = 并发读取，任一客户端未安装/失败不得影响其余三个。
  * 每个客户端独立返回状态：ok / not_installed / failed / unsupported / unverified。
  * 只读取真实数据；读不到就返回 not_installed 或 failed 并给出原因，不造数据。

实现者（xray/mihomo/singbox/hysteria2）只需实现 `probe()`：
返回一个 ClientSnapshot。执行方式（本机 / SSH）由上层注入的 Executor 决定，
Adapter 不关心目标机器是本机还是远程 —— 这样 UI 只需要一套页面。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Protocol

# 客户端状态（不要用 bool，UI 需要区分"未安装"和"读取失败"）
STATUS_OK = "ok"
STATUS_NOT_INSTALLED = "not_installed"
STATUS_FAILED = "failed"
STATUS_UNSUPPORTED = "unsupported"     # 原项目确实没有该功能
STATUS_UNVERIFIED = "unverified"       # 有入口但尚未验证

CLIENT_IDS = ("xray", "mihomo", "sing-box", "hysteria2")


@dataclass
class LanDistribution:
    """局域网分发的一个实例（与服务端公共分享服务完全无关）。"""

    supported: bool = False
    service: str = ""                 # systemd 单元名，例如 xbd-share.service
    status: str = ""                  # active / inactive / failed / n/a
    bind: str = ""                    # 0.0.0.0 / 192.0.2.10
    port: int | None = None
    url: str = ""                     # 局域网实际访问地址
    token_masked: str = ""            # 脱敏后的 token
    token_path: str = ""              # token 文件位置（不返回内容）
    config_path: str = ""
    refreshed_at: float | None = None
    last_request: str = ""
    log_hint: str = ""
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "supported": self.supported, "service": self.service,
            "status": self.status, "bind": self.bind, "port": self.port,
            "url": self.url, "token_masked": self.token_masked,
            "token_path": self.token_path, "config_path": self.config_path,
            "refreshed_at": self.refreshed_at, "last_request": self.last_request,
            "log_hint": self.log_hint, "notes": self.notes,
        }


@dataclass
class ClientSnapshot:
    """一个客户端在某一时刻的真实快照。"""

    client_id: str
    status: str = STATUS_UNVERIFIED
    error: str = ""

    installed: bool = False
    project_version: str = ""
    engine_version: str = ""
    service_name: str = ""
    service_status: str = ""

    node_count: int = 0
    nodes: list[dict] = field(default_factory=list)

    subscription_count: int = 0
    subscription_refreshed_at: float | None = None
    subscription_result: str = ""
    subscriptions: list[dict] = field(default_factory=list)

    config_path: str = ""
    install_dir: str = ""

    # 本地入站（SOCKS/HTTP/Mixed）
    inbounds: list[dict] = field(default_factory=list)

    # 局域网分发
    lan: LanDistribution = field(default_factory=LanDistribution)

    log_hint: str = ""
    last_error: str = ""
    checked_at: float = field(default_factory=time.time)
    duration_ms: int = 0

    def to_dict(self) -> dict:
        d = {
            "client_id": self.client_id, "status": self.status, "error": self.error,
            "installed": self.installed,
            "project_version": self.project_version,
            "engine_version": self.engine_version,
            "service_name": self.service_name,
            "service_status": self.service_status,
            "node_count": self.node_count, "nodes": self.nodes,
            "subscription_count": self.subscription_count,
            "subscription_refreshed_at": self.subscription_refreshed_at,
            "subscription_result": self.subscription_result,
            "subscriptions": self.subscriptions,
            "config_path": self.config_path, "install_dir": self.install_dir,
            "inbounds": self.inbounds,
            "lan": self.lan.to_dict(),
            "log_hint": self.log_hint, "last_error": self.last_error,
            "checked_at": self.checked_at, "duration_ms": self.duration_ms,
        }
        return d


class ClientAdapter(Protocol):
    client_id: str

    def probe(self) -> ClientSnapshot:
        """读取该客户端的真实状态。实现内部通过注入的 Executor 执行命令。"""
        ...


class ClientRegistry:
    """按 client_id 管理四个 Adapter，并提供并发刷新。"""

    def __init__(self) -> None:
        self._adapters: dict[str, ClientAdapter] = {}

    def register(self, adapter: ClientAdapter) -> None:
        self._adapters[adapter.client_id] = adapter

    def get(self, client_id: str) -> ClientAdapter | None:
        return self._adapters.get(client_id)

    def ids(self) -> list[str]:
        return [c for c in CLIENT_IDS if c in self._adapters]

    # ------------------------------------------------------------------ 刷新
    def refresh_one(self, client_id: str) -> ClientSnapshot:
        adapter = self.get(client_id)
        if adapter is None:
            return ClientSnapshot(client_id=client_id, status=STATUS_UNSUPPORTED,
                                  error="adapter not registered")
        t0 = time.time()
        try:
            snap = adapter.probe()
        except Exception as e:  # noqa: BLE001
            return ClientSnapshot(client_id=client_id, status=STATUS_FAILED,
                                  error=f"{type(e).__name__}: {e}",
                                  duration_ms=int((time.time() - t0) * 1000))
        snap.duration_ms = snap.duration_ms or int((time.time() - t0) * 1000)
        snap.checked_at = snap.checked_at or time.time()
        return snap

    def refresh_all(self, client_ids: list[str] | None = None,
                    max_workers: int = 4) -> dict:
        """并发刷新；单个客户端失败/未安装不影响其他三个。"""
        ids = client_ids or self.ids()
        results: dict[str, ClientSnapshot] = {}
        if not ids:
            return {"clients": {}, "summary": {"total": 0}}
        with ThreadPoolExecutor(max_workers=min(max_workers, len(ids)),
                                thread_name_prefix="clientprobe") as pool:
            futures = {pool.submit(self.refresh_one, cid): cid for cid in ids}
            for fut in as_completed(futures):
                cid = futures[fut]
                try:
                    results[cid] = fut.result()
                except Exception as e:  # noqa: BLE001
                    results[cid] = ClientSnapshot(client_id=cid, status=STATUS_FAILED,
                                                  error=str(e))
        # 保持稳定顺序（前端展示顺序固定）
        ordered = {cid: results[cid] for cid in CLIENT_IDS if cid in results}
        summary = {
            "total": len(ordered),
            "ok": sum(1 for s in ordered.values() if s.status == STATUS_OK),
            "not_installed": sum(1 for s in ordered.values()
                                 if s.status == STATUS_NOT_INSTALLED),
            "failed": sum(1 for s in ordered.values() if s.status == STATUS_FAILED),
            "unsupported": sum(1 for s in ordered.values()
                               if s.status == STATUS_UNSUPPORTED),
        }
        return {"clients": {k: v.to_dict() for k, v in ordered.items()},
                "summary": summary}
