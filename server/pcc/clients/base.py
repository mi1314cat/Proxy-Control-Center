"""四内核客户端 Adapter 的统一契约。

设计约束（来自 Phase 1 需求 + Phase 5 修复）：
  * 四个客户端**各自独立**读取，不合并成一份配置。
  * 一键刷新 = 并发读取，任一客户端未安装/失败不得影响其余三个。
  * 每个客户端独立返回状态：ok / not_installed / failed / unsupported / unverified。
  * 只读取真实数据；读不到就返回 not_installed 或 failed 并给出原因，不造数据。
  * 每个快照必须带 evidence（执行目标证明：目标机 hostname、执行方式、
    真正读过的路径、执行过的命令、时间戳、耗时），以及 field_errors
    （哪个事实没读到、为什么），不允许用默认值悄悄兜底。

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
    service: str = ""                 # systemd 单元名，例如 xbd-share.service / (无 systemd，裸进程)
    status: str = ""                  # active / inactive / failed / n/a
    bind: str = ""                    # 0.0.0.0 / 192.0.2.10
    port: int | None = None
    url: str = ""                     # 局域网实际访问地址（含真实 token，仅管理员可见）
    url_masked: str = ""              # 用于展示的脱敏地址
    path: str = ""                    # 分发路径模板，如 /sub/{token}
    token: str = ""                   # 原始 token（只在 LAN 接口返回，列表接口不返回）
    token_masked: str = ""            # 脱敏后的 token
    token_path: str = ""              # token 文件位置（不返回内容）
    config_path: str = ""
    refreshed_at: float | None = None
    last_request: str = ""
    log_hint: str = ""
    notes: str = ""
    pid: int | None = None            # 分发进程（裸进程场景必须给出）
    paths_tried: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "supported": self.supported, "service": self.service,
            "status": self.status, "bind": self.bind, "port": self.port,
            "url": self.url, "url_masked": self.url_masked, "path": self.path,
            "token": self.token,            # 仅 LAN 接口使用；列表接口会剔除
            "token_masked": self.token_masked,
            "token_path": self.token_path, "config_path": self.config_path,
            "refreshed_at": self.refreshed_at, "last_request": self.last_request,
            "log_hint": self.log_hint, "notes": self.notes,
            "pid": self.pid, "paths_tried": list(self.paths_tried),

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
    service_sub_state: str = ""
    service_pid: int | None = None

    node_count: int = 0
    nodes: list[dict] = field(default_factory=list)
    node_source: str = ""             # 节点数是从哪个文件/目录数出来的

    subscription_count: int = 0
    subscription_refreshed_at: float | None = None
    subscription_result: str = ""
    subscriptions: list[dict] = field(default_factory=list)

    config_path: str = ""
    install_dir: str = ""
    config_mtime: float | None = None  # 最后一次配置刷新（配置文件 mtime）

    # 本地入站（SOCKS/HTTP/Mixed）
    inbounds: list[dict] = field(default_factory=list)

    # 局域网分发
    lan: LanDistribution = field(default_factory=LanDistribution)

    log_hint: str = ""
    log_lines: list[str] = field(default_factory=list)
    last_error: str = ""

    # 读不到的事实：字段名 → 原因。空字典表示全部读到了。
    field_errors: dict = field(default_factory=dict)
    # 需要提示但不构成失败的观察（例如分发服务 cwd 已被删除）
    notes: list[str] = field(default_factory=list)
    # 执行目标证明
    evidence: dict = field(default_factory=dict)

    checked_at: float = field(default_factory=time.time)
    duration_ms: int = 0

    def fail_field(self, name: str, reason: str) -> None:
        """记录一个没读到的事实（并同时写 last_error，便于 UI 直接显示）。"""
        self.field_errors[name] = reason
        if not self.last_error:
            self.last_error = f"{name}: {reason}"

    def to_dict(self) -> dict:
        return {
            "client_id": self.client_id, "status": self.status, "error": self.error,
            "installed": self.installed,
            "project_version": self.project_version,
            "engine_version": self.engine_version,
            "service_name": self.service_name,
            "service_status": self.service_status,
            "service_sub_state": self.service_sub_state,
            "service_pid": self.service_pid,
            "node_count": self.node_count, "nodes": self.nodes,
            "node_source": self.node_source,
            "subscription_count": self.subscription_count,
            "subscription_refreshed_at": self.subscription_refreshed_at,
            "subscription_result": self.subscription_result,
            "subscriptions": self.subscriptions,
            "config_path": self.config_path, "install_dir": self.install_dir,
            "config_mtime": self.config_mtime,
            "inbounds": self.inbounds,
            "lan": self.lan.to_dict(),
            "log_hint": self.log_hint, "log_lines": self.log_lines,
            "last_error": self.last_error,
            "field_errors": dict(self.field_errors),
            "notes": list(self.notes),
            "evidence": dict(self.evidence),
            "checked_at": self.checked_at, "duration_ms": self.duration_ms,
        }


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
            failed = ClientSnapshot(client_id=client_id, status=STATUS_FAILED,
                                    error=f"{type(e).__name__}: {e}",
                                    duration_ms=int((time.time() - t0) * 1000))
            # 失败也要留下「执行到哪一步、命令是什么」的证据（尽力而为，不再抛错）
            probe = getattr(adapter, "last_probe", None)
            if probe is not None:
                try:
                    failed.evidence = probe.evidence()
                except Exception:  # noqa: BLE001
                    pass
            return failed
        snap.duration_ms = snap.duration_ms or int((time.time() - t0) * 1000)
        snap.checked_at = snap.checked_at or time.time()
        return snap

    def refresh_all(self, client_ids: list[str] | None = None,
                    max_workers: int = 4) -> dict:
        """并发刷新；单个客户端失败/未安装不影响其他三个。"""
        ids = client_ids or self.ids()
        results: dict[str, ClientSnapshot] = {}
        if not ids:
            return {"clients": {}, "summary": summarize_clients({})}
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
        return {"clients": {k: v.to_dict() for k, v in ordered.items()},
                "summary": summarize_clients(ordered)}


def summarize_clients(clients: dict[str, ClientSnapshot]) -> dict:
    """状态计数（未安装/失败必须分开，UI 才能区分）。"""
    return {
        "total": len(clients),
        "ok": sum(1 for s in clients.values() if s.status == STATUS_OK),
        "not_installed": sum(1 for s in clients.values()
                             if s.status == STATUS_NOT_INSTALLED),
        "failed": sum(1 for s in clients.values() if s.status == STATUS_FAILED),
        "unsupported": sum(1 for s in clients.values()
                           if s.status == STATUS_UNSUPPORTED),
        "unverified": sum(1 for s in clients.values()
                          if s.status == STATUS_UNVERIFIED),
    }
