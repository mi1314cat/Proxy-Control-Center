"""四合一订阅的内容源：读取四个原项目**自己生成的**客户端产物。

设计原则（对应产品需求）：
  * PCC 不生成任何代理配置，只读取原生产物。
  * 每个通道如实标注 ``format``，不把 URI 伪装成"完整客户端配置"：
      - xray       : ``xray-uri-list``      —— 原生导入器 ``xbd import-file`` 接受的正是这个
      - mihomo     : ``mihomo-proxies-yaml``—— Clash 订阅的原生形态（proxies 列表）
      - sing-box   : ``sing-box-outbounds-json`` —— 原生节点来源
      - hysteria2  : ``hy2-client-json``    —— JSON 信封（hysteria 原生段 + mihomo 段 + nodes）
      - mihomo-all : ``mihomo-config-yaml`` —— **聚合**通道：把四个内核**各自已经写好的**
        mihomo 兼容产物（xray ``*-client-*.yaml``、mihomo ``*_client-*.yaml``、
        sing-box ``sb_client-*.yaml``、hysteria2 ``nodes/*/client.yaml`` 里的 proxies 段）
        解析后合并成**一份可直接用的 mihomo 客户端配置**（proxies + proxy-groups + rules）。
        这一路**只做聚合，不做任何协议转换**：不重新推导 uuid/密码/REALITY，
        内核产物是唯一真源。
  * 找不到产物时返回 ``available=False + reason``，绝不静默返回旧内容。
  * 解析不了的产物/节点进 ``skipped[{kernel,file,node,reason}]``，绝不静默丢弃。

按 mtime 缓存，避免每次同步都重读全量文件（RN 只有 1 核）。
"""
from __future__ import annotations

import copy
import glob
import json
import os
import re
import threading
import time
from typing import Callable

try:                      # PCC 允许不带 PyYAML 运行（聚合通道届时如实报不可用）
    import yaml as _yaml  # type: ignore
except Exception:         # noqa: BLE001
    _yaml = None          # type: ignore

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 聚合通道：与四个内核通道**并列**，但在订阅里是独立的一项。
#: 它不消费任何新产物 —— 只把四个内核已经生成的 mihomo 兼容 YAML 合到一起。
AGG_KERNEL = "mihomo-all"
AGG_FORMAT = "mihomo-config-yaml"
AGG_GROUP = "🚀 节点选择"
AGG_SOURCES = KERNELS

#: 全部可签发/可查询的通道（四内核 + 聚合）。
#: 订阅的**默认**通道集合仍是四内核，聚合要显式勾选（不改变既有订阅的行为）。
CHANNELS = KERNELS + (AGG_KERNEL,)

#: 各内核安装目录的候选列表（按优先级）。真实环境里 /root/catmi 是既有布局，
#: 同时保留 /opt 下的标准安装位置，便于以后迁移。
INSTALL_CANDIDATES: dict[str, list[str]] = {
    "xray": ["/root/catmi/xray", "/opt/xray", "/usr/local/etc/xray"],
    "mihomo": ["/root/catmi/mihomo", "/opt/mihomo", "/etc/mihomo"],
    "sing-box": ["/root/catmi/sing-box", "/opt/sb-client", "/etc/sing-box"],
    "hysteria2": ["/root/catmi/hy2", "/etc/hysteria", "/opt/hysteria"],
}

HY2_NODE_DIRS = [
    "/root/catmi/hy2/nodes",
    "/root/catmi/hy2_client/nodes",
]

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


# --------------------------------------------------------------------------- utils
def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _first_existing(paths: list[str]) -> str:
    for p in paths:
        if os.path.isdir(p):
            return p
    return ""


def _root_for(kernel: str) -> str:
    """安装目录解析。支持用环境变量覆盖，便于测试与将来迁移布局。"""
    override = os.environ.get(f"PCC_CONTENT_{kernel.upper().replace('-', '_')}_DIR", "")
    if override and os.path.isdir(override):
        return override
    return _first_existing(INSTALL_CANDIDATES[kernel])


def _hy2_node_dirs() -> list[str]:
    override = os.environ.get("PCC_CONTENT_HYSTERIA2_NODES", "")
    if override:
        return [d for d in override.split(":") if d]
    return list(HY2_NODE_DIRS)


def _glob_sorted(pattern: str) -> list[str]:
    return sorted(p for p in glob.glob(pattern) if os.path.isfile(p))


def _out_dirs(d: str) -> list[str]:
    """该内核安装目录下**产物目录**的候选，按优先级排列。

    为什么不止一个（RN 2026-12-11 最终验收 P0-1 的根因）：
    内核把客户端产物写在 `<安装目录>/out/`，但卸载备份/恢复链路会把备份里的
    `out/` 整棵搬回来，于是叠出一层 `<安装目录>/out/out/`（实测：51 个条目里
    `out/out/sb_client-*.json` 就是全部 sing-box 客户端 outbounds）。
    只读顶层 `out/` 的收集器会看到 0 字节 → 四合一订阅该通道 `available=false`。

    这里的口径：**两个层级都读**，顶层优先（新装/内核自己写的产物在顶层）。
    不存在的目录不返回，调用方拿到的永远是可以直接 glob 的真实目录。
    """
    base = os.path.join(d, "out")
    dirs = [base] if os.path.isdir(base) else []
    nested = os.path.join(base, "out")
    if os.path.isdir(nested):
        dirs.append(nested)
    return dirs


def _glob_out(d: str, *patterns: str) -> list[str]:
    """在 `out/` 与 `out/out/` 两级里按同一组 pattern glob，去重保序。

    去重按**真实路径**（`realpath`）：同一份产物不会因为布局层级被算两次，
    也不会把两级的同名文件当成两个节点（节点本身仍由各自的 name/tag 去重）。
    """
    found: list[str] = []
    seen: set[str] = set()
    for base in _out_dirs(d):
        for pat in patterns:
            for path in _glob_sorted(os.path.join(base, pat)):
                key = os.path.realpath(path)
                if key in seen:
                    continue
                seen.add(key)
                found.append(path)
    return found


def _fingerprint(paths: list[str]) -> float:
    """用 (路径, mtime, size) 组合出一个廉价指纹，用于判断产物是否变化。"""
    acc = 0.0
    for p in paths:
        try:
            st = os.stat(p)
            acc += st.st_mtime + st.st_size * 1e-9
        except OSError:
            continue
    return acc


def _unavailable(kernel: str, reason: str) -> dict:
    return {"kernel": kernel, "available": False, "reason": reason,
            "content": "", "format": "", "bytes": 0,
            "generated_at": time.time(), "count": 0}


def _ok(kernel: str, fmt: str, content: str, count: int, sources: list[str],
        *, skipped: list[dict] | None = None, total: int | None = None) -> dict:
    out = {"kernel": kernel, "available": bool(content), "reason": "",
           "content": content, "format": fmt,
           "bytes": len(content.encode("utf-8")),
           "generated_at": time.time(), "count": count,
           "sources": [os.path.basename(s) for s in sources][:8]}
    if skipped:
        out["skipped"] = skipped[:50]
        out["skipped_count"] = len(skipped)
    if total is not None:
        out["total"] = total
    return out


# --------------------------------------------------------------------------- xray
#: 从「mihomo 兼容 YAML 产物」推导 URI 时，这些 mihomo 字段名 → URI 查询参数。
#: 依据是原项目 `conf/lib/to_mihomo.py` 的字段口径（不是我们另发明一套）。
def _b64(s: str) -> str:
    import base64
    return base64.urlsafe_b64encode(s.encode("utf-8")).decode("ascii").rstrip("=")


def _qs(pairs: list[tuple[str, str]]) -> str:
    from urllib.parse import quote
    return "&".join(f"{k}={quote(str(v), safe='')}" for k, v in pairs if str(v))


def _uri_from_proxy(p: dict) -> tuple[str, str]:
    """一条 mihomo proxies 条目 → 分享 URI。返回 (uri, 不能导出的原因)。

    ★ 这不是"PCC 生成代理配置"：字段全部来自内核自己写的产物（xray 的
      `out/<tag>.yaml` 由原项目 lib/to_mihomo.py 生成），这里只做**编码**。
      推导不出来的（例如 mihomo 侧没有 REALITY-over-SS 的在 `to_mihomo`
      就被拒发、根本没这个文件）如实返回原因，绝不猜。
    """
    if not isinstance(p, dict):
        return "", "产物条目不是 YAML 映射"
    typ = str(p.get("type") or "").strip().lower()
    name = str(p.get("name") or p.get("tag") or "").strip()
    server = str(p.get("server") or "").strip()
    try:
        port = int(p.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not server or not port:
        return "", "产物缺少 server/port"
    net = str(p.get("network") or "").strip().lower()
    tls = bool(p.get("tls"))
    sni = str(p.get("servername") or p.get("sni") or "").strip()
    fp = str(p.get("client-fingerprint") or "").strip()
    alpn = p.get("alpn")
    alpn_s = ",".join(alpn) if isinstance(alpn, list) else str(alpn or "")
    ws = p.get("ws-opts") if isinstance(p.get("ws-opts"), dict) else {}
    xh = p.get("xhttp-opts") if isinstance(p.get("xhttp-opts"), dict) else {}
    ro = p.get("reality-opts") if isinstance(p.get("reality-opts"), dict) else {}
    host = str((ws.get("headers") or {}).get("Host") if isinstance(ws.get("headers"), dict)
               else "") or str(xh.get("host") or "").strip()
    if not host:
        host = sni

    if typ == "vless":
        uid = str(p.get("uuid") or "").strip()
        if not uid:
            return "", "VLESS 产物缺少 uuid"
        q: list[tuple[str, str]] = [
            ("encryption", str(p.get("encryption") or "none")),
            ("security", "reality" if ro else ("tls" if tls else "none")),
        ]
        if sni:
            q.append(("sni", sni))
        if fp:
            q.append(("fp", fp))
        if net:
            q.append(("type", "ws" if net in ("ws", "websocket") else net))
        if net in ("xhttp",):
            q += [("path", str(xh.get("path") or "/")),
                  ("mode", str(xh.get("mode") or "auto"))]
            if host:
                q.append(("host", host))
            q.append(("alpn", alpn_s or "h2"))
        elif net in ("ws", "websocket"):
            q += [("path", str(ws.get("path") or "/"))]
            if host:
                q.append(("host", host))
            if alpn_s:
                q.append(("alpn", alpn_s))
        if ro.get("public-key"):
            q.append(("pbk", str(ro["public-key"])))
            if ro.get("short-id"):
                q.append(("sid", str(ro["short-id"])))
        if p.get("flow"):
            q.append(("flow", str(p["flow"])))
        ech = str((p.get("ech-opts") or {}).get("config") or "").strip() \
            if isinstance(p.get("ech-opts"), dict) else ""
        if ech:
            q.append(("ech", ech))
        if p.get("skip-cert-verify"):
            q.append(("allowInsecure", "1"))
        return f"vless://{uid}@{server}:{port}?{_qs(q)}#{name}", ""

    if typ == "trojan":
        pw = str(p.get("password") or "").strip()
        if not pw:
            return "", "Trojan 产物缺少 password"
        q = [("security", "tls")]
        if sni:
            q.append(("sni", sni))
        if fp:
            q.append(("fp", fp))
        if alpn_s:
            q.append(("alpn", alpn_s))
        if net in ("ws", "websocket"):
            q += [("type", "ws"), ("path", str(ws.get("path") or "/"))]
            if host:
                q.append(("host", host))
        if p.get("skip-cert-verify"):
            q.append(("allowInsecure", "1"))
        return f"trojan://{pw}@{server}:{port}?{_qs(q)}#{name}", ""

    if typ == "ss":
        method = str(p.get("cipher") or "").strip()
        pw = str(p.get("password") or "").strip()
        if not method or not pw:
            return "", "Shadowsocks 产物缺少 cipher/password"
        if tls or ro:
            # mihomo 侧没有 REALITY/TLS-over-SS；xray 的分享链接里也没有这层，
            # 说明该节点形态没有可编码的 URI（不猜、不伪造）。
            return "", "Shadowsocks 产物带 TLS/REALITY 层，URI 无法表达"
        userinfo = _b64(f"{method}:{pw}")
        return f"ss://{userinfo}@{server}:{port}#{name}", ""

    if typ in ("hysteria2", "hysteria"):
        pw = str(p.get("password") or "").strip()
        if not pw:
            return "", "Hysteria2 产物缺少 password"
        q = []
        if sni:
            q.append(("sni", sni))
        if p.get("obfs"):
            q += [("obfs", str(p["obfs"])),
                  ("obfs-password", str(p.get("obfs-password") or ""))]
        if p.get("skip-cert-verify"):
            q.append(("insecure", "1"))
        return f"hysteria2://{pw}@{server}:{port}?{_qs(q)}#{name}", ""

    if typ == "vmess":
        uid = str(p.get("uuid") or "").strip()
        if not uid:
            return "", "VMess 产物缺少 uuid"
        doc = {"v": "2", "ps": name, "add": server, "port": str(port), "id": uid,
               "aid": str(p.get("alterId") or 0), "scy": str(p.get("cipher") or "auto"),
               "net": net or "tcp", "type": "none",
               "host": host, "path": str(ws.get("path") or ""),
               "tls": "tls" if tls else "", "sni": sni}
        if ro:
            doc["tls"] = "reality"
            doc["pbk"] = str(ro.get("public-key") or "")
            doc["sid"] = str(ro.get("short-id") or "")
            doc["fp"] = fp
        return "vmess://" + _b64(json.dumps(doc, ensure_ascii=False)), ""

    return "", f"{typ or '未知协议'} 没有可编码成 URI 的分享格式"


def _xray_yaml_proxies(d: str) -> tuple[list[tuple[str, dict]], list[str]]:
    """读 xray 的 mihomo 兼容产物 → [(文件, 单条 proxy)] 与所用文件列表。

    只看 `out/*.yaml`（`out/<tag>.yaml` 由原项目 products/to_mihomo 写出）；
    跳过分享模板 `*_subscribe.yaml`（`- name:` 是空值、还混着 URI 行）。

    ★ `out/` 与 `out/out/` 两级都读（见 `_out_dirs`）：重装恢复可能把产物叠进
      嵌套一层，只读顶层会让 xray 通道凭空少节点。
    """
    if _yaml is None:
        return [], []
    items: list[tuple[str, dict]] = []
    used: list[str] = []
    for f in _glob_out(d, "*.yaml", "*_client-*.yaml"):
        base = os.path.basename(f).lower()
        if "subscribe" in base:
            continue
        try:
            doc = _yaml.safe_load(_read(f))
        except Exception:  # noqa: BLE001 —— 解析不了的产物由调用方记 skipped
            continue
        proxies = (doc or {}).get("proxies") if isinstance(doc, dict) else None
        if not isinstance(proxies, list) or not proxies:
            continue
        used.append(f)
        for pr in proxies:
            items.append((f, pr))
    return items, used


def _share_uri_name(uri: str) -> str:
    frag = uri.split("#", 1)[1] if "#" in uri else ""
    from urllib.parse import unquote
    return unquote(frag).strip()


def _name_key(name: str) -> str:
    """节点名的**归一化**键：只留字母数字并小写。

    为什么不能直接比字符串：同一个节点，分享 txt 的 `#REALITY-01` 与
    products.py 写的 `reality-01.yaml` 大小写/连字符常常不同。直接比会认为
    "没有分享产物"，于是把同一个节点导出两次（两条 URI 争同一个端口）。
    """
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def _collect_xray() -> dict:
    d = _root_for("xray")
    if not d:
        return _unavailable("xray", "未找到 Xray 安装目录")
    files = (_glob_out(d, "*share*.txt", os.path.join("share", "*.txt")))
    uris: list[str] = []
    seen: set[str] = set()
    seen_names: set[str] = set()
    skipped: list[dict] = []
    for f in files:
        for line in _read(f).splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "://" not in line:
                continue
            if line.startswith("hysteria2://"):
                # 归 Hysteria2 通道，不混进 Xray —— 但**要留痕**，不能静默少一个
                skipped.append({"file": os.path.basename(f),
                                "node": _share_uri_name(line),
                                "reason": "hysteria2 链接归「Hysteria2」通道"})
                continue
            if line in seen:
                continue
            seen.add(line)
            nm = _share_uri_name(line)
            if nm:
                seen_names.add(_name_key(nm))
            uris.append(line)

    # 回退：没有分享产物的节点（xhttp 变体走原项目 products.py，只写 *.yaml），
    # 从内核自己写的 mihomo 兼容 YAML 里**编码**出 URI。
    # 2026-12-11 验收现场：11 个节点里只有 3 个有 share txt，订阅只导出 3 条。
    yaml_items, yaml_files = _xray_yaml_proxies(d)
    exported_names = {n for n in seen_names if n}
    for f, pr in yaml_items:
        nm = str((pr or {}).get("name") or "").strip()
        nkey = _name_key(nm)
        if nkey and nkey in exported_names:
            continue          # 分享 txt 是**真源**，同名的不再重复编码
        uri, why = _uri_from_proxy(pr if isinstance(pr, dict) else {})
        if not uri:
            skipped.append({"file": os.path.basename(f), "node": nm or "?",
                            "reason": why or "编码不出 URI"})
            continue
        if uri in seen:
            continue
        seen.add(uri)
        if nkey:
            exported_names.add(nkey)
        uris.append(uri)
    used = list(files) + [f for f in yaml_files if f not in files]

    if not uris:
        return _unavailable("xray", f"{d}/out 下没有找到 Xray 客户端产物（*share*.txt）")
    total = len(uris) + len(skipped)
    if not (files or yaml_files):     # 只有不可导出产物时也要说清
        return _unavailable("xray", f"{d}/out 下没有可用于订阅的 Xray 产物")
    return _ok("xray", "xray-uri-list", "\n".join(uris) + "\n", len(uris), used,
               skipped=skipped, total=total)


# --------------------------------------------------------------------------- mihomo
def _collect_mihomo() -> dict:
    """收集 mihomo 的 client 配置片段。

    ★ 实测踩坑：`out/*_subscribe.yaml` 是**分享服务用的模板**——
      `- name:` 是空值（名字在分享时才填），而且文件里还混着 `anytls://...` 这类
      URI 行。把它当客户端配置拼进订阅，得到的是**非法 YAML**，mihomo 客户端
      导入会直接 ScannerError。
      真正的客户端配置是 `out/*_client-<编号>.yaml`（name/type/server/port 齐全）。

    所以这里的规则：
      1. 优先 `*_client-*.yaml`；
      2. 一律跳过 `*_subscribe.yaml` / 含 URI 行的文件；
      3. 跳过 `- name:` 为空的条目；
      4. 按 name 去重。
    """
    d = _root_for("mihomo")
    if not d:
        return _unavailable("mihomo", "未找到 Mihomo 安装目录")

    def _is_usable(path: str) -> bool:
        base = os.path.basename(path)
        if base.endswith("_subscribe.yaml") or "subscribe" in base:
            return False
        try:
            text = _read(path)
        except OSError:
            return False
        lines = text.splitlines()
        first = next((l.strip() for l in lines if l.strip() and not l.strip().startswith("#")), "")
        if not first.startswith("proxies:"):
            return False
        # 含 URI 行 → 是分享产物，不是客户端配置
        if any(l.strip().startswith(tuple(f"{s}://" for s in (
                "vless", "vmess", "trojan", "ss", "anytls", "hysteria2", "tuic",
                "snell", "mieru", "sudoku", "reality", "socks5", "http")))
               for l in lines):
            return False
        return True

    files = [f for f in _glob_out(d, "*_client-*.yaml") if _is_usable(f)]
    if not files:
        files = [f for f in _glob_out(d, "*.yaml") if _is_usable(f)]

    entries: list[str] = []
    used: list[str] = []
    seen_names: set[str] = set()
    for f in files:
        lines = _read(f).splitlines()
        started = False
        used_this = False
        for line in lines:
            st = line.strip()
            if st.startswith("proxies:"):
                started = True
                continue
            if not started or not st or st.startswith("#"):
                continue
            if st.startswith("- name:"):
                nm = st.split(":", 1)[1].strip().strip('"').strip("'")
                if not nm:           # 空名字的条目一律丢弃（模板残留）
                    started = False
                    continue
                if nm in seen_names:
                    started = False
                    continue
                seen_names.add(nm)
                started = True
                used_this = True
            if started:
                entries.append(line.rstrip())
        if used_this:
            used.append(f)

    if not entries:
        return _unavailable("mihomo", f"{d}/out（含 out/out）下没有找到可用的 client 配置片段")
    count = sum(1 for e in entries if e.strip().startswith("- name:"))
    return _ok("mihomo", "mihomo-proxies-yaml",
               "proxies:\n" + "\n".join(entries) + "\n", count or len(entries), used)


# --------------------------------------------------------------------------- sing-box
def _collect_singbox() -> dict:
    d = _root_for("sing-box")
    if not d:
        return _unavailable("sing-box", "未找到 Sing-box 安装目录")
    # ★ `out/` 与 `out/out/` 两级都读（见 `_out_dirs`）：RN 2026-12-11 最终验收
    #   现场就是"备份里 out/ 有 51 个条目，产物其实在 out/out/sb_client-*.json"，
    #   只读顶层 → 该通道 0 字节。两级都读之后同类布局不再造成空白通道。
    for all_json in _glob_out(d, "sb_client-all.json"):
        content = _read(all_json)
        try:
            n = len((json.loads(content) or {}).get("outbounds") or [])
        except (ValueError, AttributeError):
            n = 0
        if content and n:
            return _ok("sing-box", "sing-box-outbounds-json", content, n, [all_json])
    files = _glob_out(d, "sb_client-*.json")
    merged: list[dict] = []
    seen: set[str] = set()
    used: list[str] = []
    for f in files:
        if os.path.basename(f) == "sb_client-all.json":
            continue
        try:
            data = json.loads(_read(f) or "{}")
        except ValueError:
            continue
        obs = data.get("outbounds") or []
        if not obs:
            continue
        used.append(f)
        for ob in obs:
            tag = str(ob.get("tag") or "")
            if tag and tag in seen:
                continue
            if tag:
                seen.add(tag)
            merged.append(ob)
    if not merged:
        return _unavailable("sing-box", f"{d}/out（含 out/out）下没有找到客户端 outbounds 产物")
    content = json.dumps({"outbounds": merged}, ensure_ascii=False, indent=2) + "\n"
    return _ok("sing-box", "sing-box-outbounds-json", content, len(merged), used)


# --------------------------------------------------------------------------- hysteria2
def _split_hy2_client(doc: str) -> tuple[str, str]:
    """把官方导出的 client.yaml 拆成「mihomo 段」与「hysteria 段」。

    关键：原生 hysteria 配置的键是**顶格**的（server:/auth:/tls:...），
    而 mihomo 的 proxies 条目是**缩进**的。早期实现用 strip() 后匹配键名，
    会把缩进的 ``    server:`` 误判成原生段起点，导致 hysteria 段里混入
    Clash 字段（type/ports/hop-interval）。这里必须看缩进。
    """
    proxies: list[str] = []
    hysteria: list[str] = []
    mode = ""
    native_key = re.compile(
        r"^(server|auth|tls|obfs|transport|socks5|http|bandwidth|congestion|quic|"
        r"fastOpen|disablePathMTUDiscovery|ignoreClientBandwidth)\s*:")
    for line in doc.splitlines():
        indented = bool(line[:1]) and line[:1] in (" ", "\t")
        if not indented and re.match(r"^proxies\s*:", line):
            mode = "mihomo"
            proxies.append(line)
            continue
        if not indented and native_key.match(line):
            mode = "hysteria"
            hysteria.append(line)
            continue
        if mode == "mihomo":
            proxies.append(line)
        elif mode == "hysteria":
            hysteria.append(line)
    mihomo_doc = "\n".join(proxies).rstrip() + "\n" if proxies else ""
    hy_doc = "\n".join(hysteria).rstrip() + "\n" if hysteria else ""
    return mihomo_doc, hy_doc


def _has_native_hy2(doc: str) -> bool:
    """原生段是否同时具备顶格 server/auth（缺一不可）。"""
    has_server = has_auth = False
    for line in doc.splitlines():
        if line[:1] in (" ", "\t"):
            continue
        if re.match(r"^server\s*:\s*\S", line):
            has_server = True
        elif re.match(r"^auth\s*:\s*\S", line):
            has_auth = True
    return has_server and has_auth


def _collect_hy2() -> dict:
    files: list[str] = []
    for base in _hy2_node_dirs():
        files += _glob_sorted(os.path.join(base, "*", "client.yaml"))
    if not files:
        # 兜底：单文件导出
        for cand in ("/root/catmi/hy2/out/hy2_client.yaml",
                     "/root/catmi/hy2_client/current.yaml"):
            if os.path.isfile(cand):
                files = [cand]
                break
    if not files:
        return _unavailable("hysteria2", "没有找到 HY2 完整客户端配置（nodes/*/client.yaml）")

    docs, used = [], []
    for f in files:
        text = _read(f)
        if not text.strip():
            continue
        mihomo_doc, hy_doc = _split_hy2_client(text)
        if not hy_doc or not _has_native_hy2(hy_doc):
            continue          # 不是完整客户端配置，跳过（绝不把 URI 当配置）
        used.append(f)
        docs.append({"name": os.path.basename(os.path.dirname(f)) or "hy2", "raw": text,
                     "mihomo": mihomo_doc, "hysteria": hy_doc})
    if not docs:
        return _unavailable("hysteria2",
                            "找到 HY2 产物但不含完整客户端配置（缺 server/auth）")
    # 多节点合并：**只能有一个顶层 proxies:**。逐个拼 `proxies:` 会产生
    # 重复顶层键（非法 YAML），这里改为保留一个头 + 合并所有条目。
    merged_entries: list[str] = []
    for d in docs:
        for line in d["mihomo"].splitlines():
            if re.match(r"^proxies\s*:", line):
                continue
            merged_entries.append(line)
    while merged_entries and not merged_entries[0].strip():
        merged_entries.pop(0)
    mihomo_all = "proxies:\n" + "\n".join(merged_entries).rstrip() + "\n" \
        if merged_entries else ""
    # 主通道内容：优先返回 hysteria 原生段（current.yaml 用它）
    main = docs[0]["hysteria"]
    payload = {
        "format": "hy2-client-json",
        "hysteria": main,
        "mihomo": mihomo_all,
        "nodes": [{"name": d["name"], "hysteria": d["hysteria"], "mihomo": d["mihomo"]}
                  for d in docs],
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return _ok("hysteria2", "hy2-client-json", content, len(docs), used)


# --------------------------------------------------------------- mihomo-all 聚合
# ★ 这一路**不做协议转换**。四个内核在生成节点时就已经各写了一份 mihomo 兼容的
#   客户端 YAML（这是唯一真源），聚合通道只负责：读文件 → 取 proxies 列表 → 合并。
#   所以这里没有 uuid/密码/REALITY 的任何推导逻辑，也不会"修好"内核写坏的节点。
_AGG_PATTERNS = ("*_client-*.yaml", "*-client-*.yaml",
                 "*_client-*.yml", "*-client-*.yml")


def _agg_files_for(kernel: str) -> list[str]:
    """该内核**已经写好的** mihomo 兼容 YAML 产物（只找，不生成）。"""
    if kernel == "hysteria2":
        files: list[str] = []
        for base in _hy2_node_dirs():
            files += _glob_sorted(os.path.join(base, "*", "client.yaml"))
            files += _glob_sorted(os.path.join(base, "*", "client.yml"))
        if not files:
            for cand in ("/root/catmi/hy2/out/hy2_client.yaml",
                         "/root/catmi/hy2_client/current.yaml"):
                if os.path.isfile(cand):
                    files = [cand]
                    break
        return files
    d = _root_for(kernel)
    if not d:
        return []
    patterns = _AGG_PATTERNS
    if kernel == "xray":
        # Xray 的 xhttp/变体产物是 out/<proto>-<tag>.yaml，文件名里没有
        # `_client-`/`-client-`，旧聚合规则会把它们整批漏掉（RN 实测漏 10 个）。
        # 这些 YAML 本来就是 Xray 内核自己写的 mihomo 兼容产物；Xray URI 通道
        # 的 *_xray_yaml_proxies 也读同一批文件。这里只多收文件，聚合仍不解协议。
        patterns = _AGG_PATTERNS + ("*.yaml", "*.yml")
    found: list[str] = _glob_out(d, *patterns)
    if kernel == "sing-box":
        # SB 的聚合产物 sb_client-all.{json,yaml} 与逐节点 sb_client-<tag>.yaml
        # 内容重叠：两者都收会把同一批节点读两遍（重名后缀 / 数量翻倍）。
        # 逐节点文件排在前面 (更细粒度)，聚合文件放后面补逐节点缺失的节点；
        # _build_mihomo_all 对同一内核的重复节点名跳过，不会重复计数。
        per_node: list[str] = []
        agg_all: list[str] = []
        for f in found:
            base = os.path.basename(f)
            if re.search(r"client-all\.ya?ml$", base, re.I):
                agg_all.append(f)
            else:
                per_node.append(f)
        found = per_node + agg_all
    res: list[str] = []
    seen: set[str] = set()
    for f in found:
        if "subscribe" in os.path.basename(f).lower():
            # 分享模板：`- name:` 是空值、还混着 URI 行 —— 不是客户端产物。
            continue
        if f in seen:
            continue
        seen.add(f)
        res.append(f)
    return res


def _agg_proxies_from_text(text: str) -> tuple[list, str]:
    """YAML 文本 → (proxies 列表, 不可用原因)。**只解析，不改写。**"""
    if _yaml is None:
        return [], "服务器上没有 PyYAML，无法解析内核的 YAML 产物"
    if not (text or "").strip():
        return [], "文件为空"
    try:
        doc = _yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001
        return [], f"YAML 解析失败: {type(e).__name__}: {str(e)[:160]}"
    if not isinstance(doc, dict):
        return [], "顶层不是 YAML 映射（没有 proxies 段）"
    proxies = doc.get("proxies")
    if proxies is None:
        return [], "没有 proxies 段（不是 mihomo 兼容产物）"
    if not isinstance(proxies, list):
        return [], "proxies 不是列表"
    if not proxies:
        return [], "proxies 为空（文件里没有节点）"
    return list(proxies), ""


def _agg_entries_for(kernel: str, path: str) -> tuple[list, str]:
    text = _read(path)
    if kernel == "hysteria2":
        # HY2 的 client.yaml 是「mihomo 段 + hysteria 原生段」混合，先复用
        # _split_hy2_client 拆出 mihomo 段，避免原生顶格键干扰解析。
        mihomo_doc, _native = _split_hy2_client(text)
        if not mihomo_doc.strip():
            return [], "只有 hysteria 原生配置，没有 proxies 段（mihomo 用不了）"
        return _agg_proxies_from_text(mihomo_doc)
    return _agg_proxies_from_text(text)


def _agg_label(kernel: str, path: str) -> str:
    """产物在 skipped/renamed/files 里的可读标识。

    HY2 是每个节点一份 ``nodes/<node>/client.yaml`` —— 只写 basename 会得到
    一堆同名 ``client.yaml``，用户没法判断是哪一份，所以带上节点目录。
    """
    base = os.path.basename(path)
    if kernel == "hysteria2":
        node = os.path.basename(os.path.dirname(path))
        return f"{node}/{base}" if node else base
    return base


def _build_mihomo_all(files_by_kernel: dict[str, list[str]]) -> dict:
    merged: list[dict] = []
    seen: set[str] = set()
    node_sources: list[dict] = []
    skipped: list[dict] = []
    renamed: list[dict] = []
    used_kernels: list[str] = []
    used_files: list[str] = []

    for kernel in AGG_SOURCES:
        files = files_by_kernel.get(kernel) or []
        kernel_used = False
        kernel_seen: set[str] = set()
        for f in files:
            fname = _agg_label(kernel, f)
            entries, why = _agg_entries_for(kernel, f)
            if why:
                skipped.append({"kernel": kernel, "file": fname, "node": "", "reason": why})
                continue
            added = 0
            for item in entries:
                if not isinstance(item, dict):
                    skipped.append({"kernel": kernel, "file": fname, "node": "",
                                    "reason": "proxies 条目不是映射（应形如 - name: …）"})
                    continue
                raw_name = str(item.get("name") or "").strip()
                if not raw_name:
                    skipped.append({"kernel": kernel, "file": fname, "node": "",
                                    "reason": "节点缺少 name（mihomo 会拒收整份配置）"})
                    continue
                if raw_name in kernel_seen:
                    # 同一内核的逐节点产物与聚合产物 (如 SB sb_client-all.yaml)
                    # 含同一节点时只保留先读到的那一条，不把它改名成第二个节点。
                    skipped.append({"kernel": kernel, "file": fname, "node": raw_name,
                                    "reason": "同一内核已在其它产物中出现（重复节点，已跳过）"})
                    continue
                kernel_seen.add(raw_name)
                node = copy.deepcopy(item)
                name = raw_name
                if name in seen:
                    # 保留原 name；只在**重名**时加来源后缀，保证合并后唯一。
                    name = f"{raw_name} ({kernel})"
                    n = 2
                    while name in seen:
                        name = f"{raw_name} ({kernel} {n})"
                        n += 1
                    renamed.append({"kernel": kernel, "file": fname, "node": raw_name,
                                    "name": name,
                                    "reason": f"与已合并的节点重名，已改名：{name}"})
                node["name"] = name
                seen.add(name)
                merged.append(node)
                node_sources.append({"name": name, "kernel": kernel, "file": fname})
                added += 1
            if added:
                used_files.append(fname)
                kernel_used = True
        if kernel_used:
            used_kernels.append(kernel)

    if not merged:
        reasons: list[str] = []
        for kernel in AGG_SOURCES:
            files = files_by_kernel.get(kernel) or []
            if not files:
                reasons.append(f"{kernel}: 没有找到 mihomo 兼容产物")
                continue
            first = next((s["reason"] for s in skipped if s["kernel"] == kernel),
                         "产物里没有可用节点")
            reasons.append(f"{kernel}: {first}")
        res = _unavailable(AGG_KERNEL,
                           "四个内核都没有可聚合的 mihomo 产物（" + "；".join(reasons) + "）")
        res["skipped"] = skipped
        res["sources"] = []
        return res

    doc = {
        "proxies": merged,
        "proxy-groups": [{"name": AGG_GROUP, "type": "select",
                          "proxies": [p["name"] for p in merged]}],
        "rules": [f"MATCH,{AGG_GROUP}"],
    }
    body = _yaml.safe_dump(doc, allow_unicode=True, sort_keys=False,
                           default_flow_style=False, width=4096)
    header = ("# PCC mihomo 聚合订阅（通道 mihomo-all）\n"
              "# 只聚合内核产物，不重新生成节点；来源：" + "、".join(used_kernels) + "\n")
    res = _ok(AGG_KERNEL, AGG_FORMAT, header + body, len(merged), list(used_kernels))
    res.update({"skipped": skipped, "renamed": renamed,
                "files": used_files, "node_sources": node_sources})
    return res


def _collect_mihomo_all() -> dict:
    """把四个内核的 mihomo 产物聚合成一份完整客户端配置（按文件指纹缓存）。"""
    if _yaml is None:
        return _unavailable(AGG_KERNEL, "服务器上没有 PyYAML，无法解析内核的 YAML 产物")
    files_by_kernel = {k: _agg_files_for(k) for k in AGG_SOURCES}
    all_files = [f for k in AGG_SOURCES for f in files_by_kernel[k]]
    key = "agg:" + "\x00".join(all_files)
    fp = _fingerprint(all_files)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == fp:
            return copy.deepcopy(hit[1])
    res = _build_mihomo_all(files_by_kernel)
    # 最近一次真正用到的产物文件时间：给 Web 显示「来源内核 / 最近更新」。
    # 不用 time.time()（那是本次读取时间，看不出产物是否真的更新过）。
    if res.get("available"):
        used_labels = set(res.get("files") or [])
        mtimes: list[float] = []
        for kernel in AGG_SOURCES:
            for path in files_by_kernel.get(kernel) or []:
                if _agg_label(kernel, path) not in used_labels:
                    continue
                try:
                    mtimes.append(os.stat(path).st_mtime)
                except OSError:
                    continue
        res["updated_at"] = max(mtimes) if mtimes else 0
    else:
        res["updated_at"] = 0
    with _cache_lock:
        _cache[key] = (fp, copy.deepcopy(res))
    return res


# --------------------------------------------------------------------------- api
_COLLECTORS: dict[str, Callable[[], dict]] = {
    "xray": _collect_xray,
    "mihomo": _collect_mihomo,
    "sing-box": _collect_singbox,
    "hysteria2": _collect_hy2,
    AGG_KERNEL: _collect_mihomo_all,
}


#: 每个通道**在客户端**能不能被直接导入，以及靠什么导入。
#:
#: 这不是"坏了"的清单，而是把"服务端有产物 / 客户端能消费"两件事分开说清：
#: 2026-12-11 验收里 CC 侧报 hysteria2「没有可用的导入通道」，用户看到的是
#: "订阅坏了"，实际是 Hysteria2 内核**根本没有**订阅/导入概念（见下面的 reason）。
CLIENT_IMPORT: dict[str, dict] = {
    "xray": {
        "supported": True,
        "via": "kctl.sh client import（客户端没有 kctl 时用 xbd node sub）",
    },
    "mihomo": {
        "supported": True,
        "via": "kctl.sh client import（客户端没有 kctl 时用 src/client.sh sub）",
    },
    "sing-box": {
        "supported": True,
        "via": "PCC 写 conf.d 片段（90-pcc-<prefix>.json，按来源隔离）",
    },
    "hysteria2": {
        "supported": False,
        "server_only": True,
        "reason": ("hysteria2-core 的 kctl.sh 明确声明 client.import 不支持"
                   "（原文：HY2 由 SSH 手工管理，PCC 仅只读；HY2 没有来源/订阅概念），"
                   "客户端面板的「节点导入」是纯交互菜单、没有机器入口"),
        "hint": ("该通道仅服务端可用：产物是**完整客户端 YAML**（不是订阅源），"
                 "请在 hy2 客户端面板 2)客户端 → 1)节点导入 里手工导入"),
    },
    AGG_KERNEL: {
        "supported": True,
        "via": "mihomo 客户端订阅（一条完整 mihomo 配置）",
    },
}


def client_import_info(kernel: str) -> dict:
    """该通道在客户端的导入能力（未知通道按"没有验证过"处理）。"""
    info = CLIENT_IMPORT.get(kernel)
    if info is None:
        return {"supported": False, "reason": f"未登记 {kernel} 的客户端导入能力"}
    return dict(info)


def content_for(kernel: str, *, use_cache: bool = True) -> dict:
    """返回某个通道的内容描述；永不抛异常（失败以 available=False 表达）。"""
    if kernel not in _COLLECTORS:
        return _unavailable(kernel, f"未知通道: {kernel}")
    try:
        out = _COLLECTORS[kernel]()
    except Exception as e:  # noqa: BLE001
        return _unavailable(kernel, f"读取产物失败: {type(e).__name__}: {e}")
    if isinstance(out, dict):
        # 无论可用与否都带上：订阅页要能直接说"这个通道仅服务端可用"，
        # 而不是让客户端点了才收到一句 unsupported。
        out["client_import"] = client_import_info(kernel)
    return out


def all_available() -> list[str]:
    return [k for k in CHANNELS if content_for(k).get("available")]


def dump_status() -> dict:
    """诊断用：给出每个通道是否可用及原因（含客户端导入能力与 skipped 原因）。"""
    out = {}
    for k in CHANNELS:
        c = content_for(k)
        out[k] = {"available": c["available"], "format": c.get("format", ""),
                  "bytes": c.get("bytes", 0), "count": c.get("count", 0),
                  "reason": c.get("reason", ""),
                  "skipped_count": int(c.get("skipped_count", 0) or 0),
                  "skipped": c.get("skipped") or [],
                  "total": c.get("total"),
                  "sources": list(c.get("sources") or []),
                  "generated_at": c.get("generated_at"),
                  "updated_at": c.get("updated_at"),
                  "client_import": c.get("client_import") or client_import_info(k)}
        if k == AGG_KERNEL:
            used = [str(x) for x in (c.get("sources") or [])]
            out[k]["missing_kernels"] = [x for x in AGG_SOURCES if x not in used]
    return out
