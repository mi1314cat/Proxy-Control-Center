"""内核侧订阅来源的只读聚合（PCC 2.1 · 队列 2：Sing-box 来源展示）。

问题：客户端订阅面板此前只显示 PCC 自己的台账（`client.subscriptions`），
用户看不到**内核自己**到底登记了几个来源、每个来源实际落了几个节点、
PCC 写的片段在不在。台账与内核不一致时（导入失败、手工删了节点、换过前缀），
界面上完全看不出来。

边界（与 D-004 一致，三条硬规则）：
  * **只读**：只读内核自己已经落盘的文件，不写、不建、不修、不重建。
  * **不复制内核逻辑**：来源定义与节点归属只按 sing-box 自己的
    `subscriptions.json`（`{"subs":[{id,prefix,nodes,added_at,...}]}`）与
    `nodes/node-<prefix>-*.json` 命名约定读取，不重新推导前缀、不重算配置。
  * **读不到就说读不到**：目录不存在 / 台账缺失 / JSON 损坏 / 角色不对，
    都返回 `available=false` + 明确 `reason`，绝不用空列表假装"没有来源"。

服务端角色不展示该视图（`state=role_not_client`）：服务端的
`/root/catmi/sing-box` 也有 `subscriptions.json`，但那是服务端台账，混进来会误导。
"""
from __future__ import annotations

import json
import os
import time
from urllib.parse import urlsplit

from . import client_sub, role

KERNEL = "sing-box"

#: sing-box 客户端根候选（只放**客户端**安装位置，服务端根一律不认）
CLIENT_ROOTS: tuple[str, ...] = (
    "/opt/sb-client",
    "/opt/sing-box-client",
    "/root/catmi/sing-box-client",
    "/etc/sb-client",
)

#: 台账里可能出现的"最近一次同步"字段（sing-box 当前版本写 added_at，
#: 文档里提到 last_ok；将来版可能改名，这里按候选依次取）。
_LAST_KEYS = ("last_ok", "last_result", "last_sync", "updated_at")


# --------------------------------------------------------------------------- 探测
def client_root() -> tuple[str, str]:
    """定位 sing-box **客户端**根，返回 (root, 拒绝原因)。

    显式覆盖（`PCC_KERNEL_SING_BOX_DIR`）是**权威**的：设了但布局不对就如实报错，
    不悄悄回落到别的目录 —— 否则用户以为在看自己指定的那份，其实不是。
    """
    env_root = (os.environ.get(client_sub._native_env_key(KERNEL)) or "").strip()
    if env_root:
        root = os.path.abspath(os.path.expanduser(env_root))
        if not os.path.isdir(root):
            return "", f"PCC_KERNEL_SING_BOX_DIR 指向的目录不存在：{root}"
        if not _is_client_layout(root):
            return "", (f"PCC_KERNEL_SING_BOX_DIR 指向的目录不是 sing-box 客户端布局"
                        f"（需要 conf/，且不能是服务端根）：{root}")
        return root, ""
    cands = list(CLIENT_ROOTS)
    seen: list[str] = []
    for raw in cands:
        root = os.path.abspath(os.path.expanduser(raw or ""))
        if not root or not os.path.isdir(root) or root in seen:
            continue
        seen.append(root)
        if _is_client_layout(root):
            return root, ""
    if seen:
        return "", ("目录存在但不是 sing-box 客户端布局（缺 conf/，或看起来是服务端根）："
                    + "、".join(seen))
    return "", "未找到 sing-box 客户端安装目录（已查：" + "、".join(cands) + "）"


def _is_client_layout(root: str) -> bool:
    """客户端布局判定：必须有 conf/（客户端分片目录），且不能是服务端根。

    服务端根的特征是 `config/`（一节点一分片的服务端目录）—— 两边都可能有
    `nodes/` 与 `subscriptions.json`，所以不能拿它们当判据。
    """
    conf = os.path.join(root, "conf")
    if not os.path.isdir(conf):
        return False
    if os.path.isdir(os.path.join(root, "config")) and not os.path.isfile(
            os.path.join(conf, "00-mixed.json")):
        return False
    return True


def conf_dir(root: str) -> str:
    """PCC 片段所在目录：优先 root/conf，其次写到 FRAGMENT_SUPPORT 的固定路径。"""
    cand = os.path.join(root, "conf")
    if os.path.isdir(cand):
        return cand
    fixed = client_sub.FRAGMENT_SUPPORT.get(KERNEL, "")
    return fixed or cand


# --------------------------------------------------------------------------- 读取
def _load_ledger(path: str) -> tuple[list[dict], str]:
    """读 subscriptions.json，返回 (subs 列表, 错误说明)。只读。"""
    if not os.path.isfile(path):
        return [], "missing"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        return [], f"invalid: {exc}"
    subs = doc.get("subs") if isinstance(doc, dict) else None
    if not isinstance(subs, list):
        return [], "invalid: 台账缺少 subs 数组"
    return [s for s in subs if isinstance(s, dict)], ""


def _count_nodes(nodes_dir: str, prefix: str) -> int:
    """该前缀在**内核 nodes/ 里**实际有几个节点文件（node-<prefix>-*.json）。"""
    if not prefix:
        return 0
    try:
        names = os.listdir(nodes_dir)
    except OSError:
        return 0
    head = f"node-{prefix}-"
    return sum(1 for n in names if n.startswith(head) and n.endswith(".json"))


def _url_host(url: str) -> str:
    """只回主机名：台账里的 URL 带 token，绝不能原样吐给前端。"""
    try:
        return urlsplit(url or "").hostname or ""
    except ValueError:
        return ""


def _last_result(rec: dict) -> dict | None:
    for key in _LAST_KEYS:
        val = rec.get(key)
        if val in (None, ""):
            continue
        if isinstance(val, dict):
            return {"at": val.get("at") or val.get("ts"),
                    "ok": val.get("ok"),
                    "message": str(val.get("message") or "")[:200],
                    "from": f"kernel:{key}"}
        return {"at": val, "ok": None, "message": "", "from": f"kernel:{key}"}
    return None


def _fragment(conf: str, prefix: str) -> dict:
    name = client_sub.fragment_filename(prefix) if prefix else ""
    if not name:
        return {"name": "", "exists": False, "path": "", "size": 0, "mtime": None}
    path = os.path.join(conf, name)
    try:
        st = os.stat(path) if os.path.isfile(path) else None
    except OSError:
        st = None
    if st is None:
        return {"name": name, "exists": False, "path": path, "size": 0, "mtime": None}
    return {"name": name, "exists": True, "path": path, "size": st.st_size,
            "mtime": int(st.st_mtime)}


def _pcc_sources(db) -> list:
    if db is None:
        return []
    try:
        return client_sub.load_sources(db)
    except Exception:                       # noqa: BLE001 - 只读视图不许把接口打挂
        return []


def _pcc_public(src) -> dict:
    ids = getattr(src, "kernel_source_id", None) or {}
    return {"source_id": src.id, "label": src.label or "", "prefix": src.prefix or "",
            "enabled": bool(src.enabled),
            # 内核里**真实登记**的 source id（撞名时内核会加成 `prefix-2/-3`）；
            # 空串 = 还没回读过（老来源）。台账按它优先匹配，比按 prefix 更准。
            "kernel_source_id": str((ids.get(KERNEL) if isinstance(ids, dict) else "") or ""),
            "last_sync": src.last_sync,
            "last_result": (src.last_result or "")[:200]}


# --------------------------------------------------------------------------- 聚合
def collect(db=None, root: str | None = None) -> dict:
    """返回按来源分组的 kernel 侧实况。**只读**：不改任何文件。"""
    now = int(time.time())
    base = {"kernel": KERNEL, "available": False, "installed": False,
            "state": "", "reason": "", "root": "", "conf_dir": "",
            "ledger": {"path": "", "present": False, "error": ""},
            "sources": [], "pcc_only": [],
            "totals": {"sources": 0, "nodes": 0, "nodes_declared": 0, "fragments": 0},
            "collected_at": now}

    # ① 角色：只有 client 实例才有意义（服务端的 subscriptions.json 是另一回事）
    try:
        current = role.current()
    except Exception as exc:                # noqa: BLE001 - PCC_ROLE 非法时如实说
        current = f"invalid({exc})"
    if current != role.CLIENT:
        base.update({"state": "role_not_client",
                     "reason": f"当前角色是 {current}；内核来源实况只在 client 实例展示"})
        return base

    # ② 客户端根
    found = (root or "").strip()
    if found:
        if not os.path.isdir(found):
            base.update({"state": "not_installed",
                         "reason": f"指定的目录不存在：{found}"})
            return base
        probe_root = os.path.abspath(os.path.expanduser(found))
    else:
        probe_root, why = client_root()
        if not probe_root:
            base.update({"state": "not_installed", "reason": why})
            return base

    base["root"] = probe_root
    base["installed"] = True
    conf = conf_dir(probe_root)
    base["conf_dir"] = conf
    ledger_path = os.path.join(probe_root, "subscriptions.json")
    nodes_dir = os.path.join(probe_root, "nodes")
    base["ledger"] = {"path": ledger_path, "present": os.path.isfile(ledger_path),
                      "error": ""}

    # ③ 内核台账
    subs, err = _load_ledger(ledger_path)
    if err:
        base.update({"state": "ledger_missing" if err == "missing" else "ledger_invalid",
                     "reason": ("已找到 sing-box 客户端目录，但还没有 subscriptions.json"
                                "（还没导入过订阅）" if err == "missing"
                                else f"subscriptions.json 读不了：{err}")})
        base["ledger"]["error"] = err
        return base

    # ④ 逐个来源
    pcc_items = _pcc_sources(db)
    by_prefix: dict[str, object] = {}
    by_kernel_id: dict[str, object] = {}
    for src in pcc_items:
        if (src.prefix or "").strip():
            by_prefix.setdefault(src.prefix.strip(), src)
        ids = getattr(src, "kernel_source_id", None) or {}
        kid = str((ids.get(KERNEL) if isinstance(ids, dict) else "") or "").strip()
        if kid:
            by_kernel_id.setdefault(kid, src)
    used_pcc: set[str] = set()
    out: list[dict] = []
    nodes_total = declared_total = frag_total = 0
    for rec in subs:
        prefix = str(rec.get("prefix") or "").strip()
        declared = rec.get("nodes")
        try:
            declared = int(declared) if declared is not None else None
        except (TypeError, ValueError):
            declared = None
        actual = _count_nodes(nodes_dir, prefix)
        frag = _fragment(conf, prefix)
        # 先按"内核真实登记的 source id"配（撞名后内核会起 prefix-2，按 prefix 配不上），
        # 再退回按 prefix 配（老来源还没回读过 id）。
        pcc = (by_kernel_id.get(prefix)
               or by_kernel_id.get(str(rec.get("id") or "").strip())
               or by_prefix.get(prefix))
        if pcc is not None:
            used_pcc.add(pcc.id)
        item = {
            "prefix": prefix,
            "name": str(rec.get("name") or prefix)[:80],
            "source_id": str(rec.get("id") or "")[:64],
            "kind": str(rec.get("kind") or "")[:32],
            "url_host": _url_host(str(rec.get("url") or "")),
            "added_at": rec.get("added_at"),
            "nodes_declared": declared,
            "nodes": actual,
            "fragment": frag,
            "last_result": _last_result(rec),
            "pcc": _pcc_public(pcc) if pcc is not None else None,
        }
        if declared is not None:
            declared_total += declared
        nodes_total += actual
        if frag["exists"]:
            frag_total += 1
        out.append(item)

    base["sources"] = out
    base["pcc_only"] = [_pcc_public(s) for s in pcc_items if s.id not in used_pcc]
    base["totals"] = {"sources": len(out), "nodes": nodes_total,
                      "nodes_declared": declared_total, "fragments": frag_total}
    base["available"] = True
    base["state"] = "ok" if out else "empty"
    if not out:
        base["reason"] = "内核台账里还没有登记任何订阅（subscriptions.json 为空）"
    return base


def summarize(view: dict) -> str:
    """一句话人话摘要（服务端日志 / 审计用）。"""
    if not view.get("available"):
        return f"内核来源实况不可用：{view.get('reason') or view.get('state')}"
    t = view.get("totals") or {}
    return (f"{t.get('sources', 0)} 个来源 / {t.get('nodes', 0)} 个节点 / "
            f"{t.get('fragments', 0)} 个 PCC 片段")


__all__ = ["KERNEL", "CLIENT_ROOTS", "client_root", "conf_dir", "collect", "summarize"]
