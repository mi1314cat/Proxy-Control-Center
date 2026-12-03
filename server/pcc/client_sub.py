"""Client 侧：保存四合一订阅、按通道拉取、调用原生导入并原子应用。

顺序（强制）：拉取 → 格式校验 → 调用原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚。
具体的内核差异与回滚由 ``client_apply.ClientApplier`` 负责；本模块只管
「订阅地址 / 网络拉取 / 结果落库 / 出口选择」。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import egress
from .config import CONFIG

SETTINGS_KEY = "client.subscription"
KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 客户端各内核的安装/配置位置（用于 ClientApplier）
CLIENT_PATHS: dict[str, dict] = {
    "xray": {"install_dir": "/root/catmi/xray", "config": "/root/catmi/xray/conf",
             "unit": "xrayls.service"},
    "mihomo": {"install_dir": "/root/catmi/mihomo-client",
               "config": "/root/catmi/mihomo-client/config.yaml",
               "unit": "mihomo-client.service"},
    "sing-box": {"install_dir": "/opt/sb-client", "config": "/opt/sb-client/conf",
                 "unit": "sb-client.service"},
    "hysteria2": {"install_dir": "/root/catmi/hy2_client",
                  "config": "/root/catmi/hy2_client/current.yaml",
                  "nodes_dir": "/root/catmi/hy2_client/nodes",
                  "unit": "hysteria-client.service"},
}


# --------------------------------------------------------------------------- 数据模型
@dataclass
class SubConfig:
    url: str = ""
    token: str = ""
    label: str = ""
    saved_at: float | None = None
    last_sync: float | None = None
    last_result: str = ""
    last_kernels: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        masked = ""
        if self.url:
            head = self.url.rsplit("/", 1)[0]
            masked = head + "/" + (self.token[:6] + "…" if self.token else "")
        return {"configured": bool(self.url), "url_masked": masked,
                "label": self.label, "saved_at": self.saved_at,
                "last_sync": self.last_sync, "last_result": self.last_result,
                "last_kernels": self.last_kernels}


# --------------------------------------------------------------------------- 持久化
def load(db) -> SubConfig:
    row = db.q1("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,))
    cfg = SubConfig()
    if row and row["value"]:
        try:
            d = json.loads(row["value"])
            cfg.url = d.get("url", "")
            cfg.token = d.get("token", "")
            cfg.label = d.get("label", "")
            cfg.saved_at = d.get("saved_at")
            cfg.last_sync = d.get("last_sync")
            cfg.last_result = d.get("last_result", "")
            cfg.last_kernels = d.get("last_kernels") or []
        except ValueError:
            pass
    return cfg


def save(db, cfg: SubConfig) -> None:
    payload = json.dumps(cfg.__dict__, ensure_ascii=False)
    if db.q1("SELECT 1 FROM settings WHERE key=?", (SETTINGS_KEY,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (payload, SETTINGS_KEY))
    else:
        db.insert("settings", {"key": SETTINGS_KEY, "value": payload})


def parse_url(url: str) -> tuple[str, str]:
    """把主链接拆成 (base, token)。base 是 ``.../sub``，token 是最后一段。"""
    u = (url or "").strip()
    if not u:
        raise ValueError("订阅地址不能为空")
    if not u.startswith(("http://", "https://")):
        raise ValueError("订阅地址必须以 http:// 或 https:// 开头")
    parsed = urllib.parse.urlsplit(u)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[-2] != "sub":
        raise ValueError("订阅地址格式应为 .../sub/<token>")
    token = parts[-1]
    base = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, "/" + "/".join(parts[:-2] + ["sub"]), "", ""))
    return base.rstrip("/"), token


# --------------------------------------------------------------------------- 网络
def _ssl_ctx():
    import ssl
    return ssl.create_default_context()


def _http_get(db, url: str, *, timeout: float = 20.0,
              headers: dict | None = None) -> tuple[int, bytes, dict]:
    opener, _st = egress.opener_for(db)      # 代理不可用会抛错，绝不静默直连
    req = urllib.request.Request(url, method="GET",
                                 headers={"User-Agent": "pcc-client/0.2", **(headers or {})})
    try:
        # 注意：OpenerDirector.open() 不接受 context 参数，
        # HTTPS context 必须在构造 opener 时通过 HTTPSHandler 挂上（见 egress.opener_for）。
        with opener.open(req, timeout=timeout) as r:
            return int(getattr(r, "status", 200)), r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return int(e.code), e.read() or b"", dict(e.headers or {})


def fetch_manifest(db, cfg: SubConfig) -> dict:
    if not cfg.url:
        raise ValueError("尚未保存订阅地址")
    code, body, _h = _http_get(db, cfg.url)
    if code == 404:
        raise ValueError("订阅不存在或已失效（404）")
    if code in (403, 410):
        raise ValueError(f"订阅不可用（HTTP {code}）：可能已禁用、撤销或过期")
    if code == 429:
        raise ValueError("订阅额度已用尽（429）")
    if code != 200:
        raise ValueError(f"拉取 manifest 失败：HTTP {code}")
    try:
        doc = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("manifest 不是合法 JSON")
    if "sync_ticket" not in doc:
        raise ValueError("manifest 缺少 sync_ticket")
    return doc


def fetch_channel(db, base: str, token: str, ticket: str, kernel: str) -> tuple[str, str]:
    url = f"{base}/{token}/{kernel}"
    # ticket 放 Authorization 头（用户要求，避免进查询参数被日志记录）
    code, body, headers = _http_get(db, url, headers={"Authorization": f"Bearer {ticket}"})
    if code == 401:
        raise ValueError("ticket 无效或已过期，请重新同步")
    if code == 403:
        raise ValueError("该通道不在本次订阅授权范围内")
    if code != 200:
        raise ValueError(f"拉取 {kernel} 失败：HTTP {code}")
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip()
    try:
        return body.decode("utf-8"), ctype
    except UnicodeDecodeError:
        raise ValueError(f"{kernel} 内容不是 UTF-8 文本")


# --------------------------------------------------------------------------- 应用
class _Runner:
    """ClientApplier 需要的 CommandRunner（argv 数组，绝不拼 shell）。"""

    def run(self, argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout or "", p.stderr or ""
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as e:
            return 127, "", str(e)


def normalize_content(kernel: str, content: str) -> tuple[str, list[dict]]:
    """把服务端下发的通道内容规范成"可直接应用的原生文本"。

    实测问题：HY2 通道下发的是 JSON 信封
    ``{"format":"hy2-client-yaml","hysteria":"...","mihomo":"...","nodes":[{...}]}``，
    而应用层期望的是原生 YAML；直接丢进去会被静态校验判成"缺少 server"。
    这里解包成 hysteria 段（多节点时附带每个节点的段落）。
    """
    if kernel != "hysteria2":
        return content, []
    text = content.lstrip()
    if not text.startswith("{"):
        return content, []            # 已经是原生 YAML
    try:
        doc = json.loads(content)
    except ValueError:
        return content, []
    if not isinstance(doc, dict):
        return content, []
    nodes = doc.get("nodes") or []
    hy = doc.get("hysteria") or ""
    if not hy and nodes:
        hy = nodes[0].get("hysteria", "")
    return (hy or content), [n for n in nodes if isinstance(n, dict)]


def _applier(dry_run: bool = False):
    from .client_apply import ClientApplier
    return ClientApplier(_Runner(), CLIENT_PATHS,
                         backup_root="/var/lib/pcc-client/backups",
                         dry_run=dry_run, wait_seconds=2.0)


def sync(db, kernels: list[str], *, dry_run: bool = False) -> dict:
    """一次同步：manifest(扣 1 次额度) + 选中通道的内容拉取与应用。"""
    cfg = load(db)
    if not cfg.url:
        raise ValueError("尚未保存订阅地址")
    base, token = parse_url(cfg.url)
    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise ValueError("至少选择一个内核")

    started = time.time()
    manifest = fetch_manifest(db, cfg)          # 唯一扣额度的一次请求
    ticket = manifest.get("sync_ticket") or ""
    available = {k.get("id"): k for k in (manifest.get("kernels") or [])}

    results = []
    applier = None if dry_run else _applier(dry_run=False)
    for k in wanted:
        item = available.get(k) or {}
        if item and item.get("available") is False:
            results.append({"kernel": k, "ok": False, "stage": "unavailable",
                            "message": item.get("reason") or "服务端没有该通道内容"})
            continue
        try:
            content, ctype = fetch_channel(db, base, token, ticket, k)
        except ValueError as e:
            results.append({"kernel": k, "ok": False, "stage": "fetch", "message": str(e)})
            continue
        if dry_run:
            results.append({"kernel": k, "ok": True, "stage": "dry-run",
                            "message": f"将应用 {len(content)} 字节（{ctype or 'unknown'}）"})
            continue
        fmt = "yaml" if (ctype or "").endswith("yaml") or k in ("mihomo", "hysteria2") else "json"
        apply_text, nodes = normalize_content(k, content)
        if k == "hysteria2":
            results_extra = {"nodes": len(nodes)} if nodes else {}
        else:
            results_extra = {}
        r = applier.apply(k, apply_text, fmt=fmt)
        results.append({"kernel": k, "ok": r.ok, "stage": r.stage,
                        "message": r.message, "rolled_back": getattr(r, "rolled_back", False),
                        "validation": getattr(r, "validation", {})})

    cfg.last_sync = started
    cfg.last_kernels = wanted
    ok_n = sum(1 for r in results if r["ok"])
    cfg.last_result = f"{ok_n}/{len(results)} 成功"
    save(db, cfg)
    return {"ok": ok_n == len(results), "manifest": {
        "syncs_used": manifest.get("syncs_used"), "syncs_max": manifest.get("syncs_max"),
        "expires_at": manifest.get("expires_at"),
    }, "results": results, "duration": round(time.time() - started, 1)}
