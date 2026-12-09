"""四合一订阅的内容源：读取四个原项目**自己生成的**客户端产物。

设计原则（对应产品需求）：
  * PCC 不生成任何代理配置，只读取原生产物。
  * 每个通道如实标注 ``format``，不把 URI 伪装成"完整客户端配置"：
      - xray       : ``xray-uri-list``      —— 原生导入器 ``xbd import-file`` 接受的正是这个
      - mihomo     : ``mihomo-proxies-yaml``—— Clash 订阅的原生形态（proxies 列表）
      - sing-box   : ``sing-box-outbounds-json`` —— 原生节点来源
      - hysteria2  : ``hy2-client-yaml``    —— **完整**客户端 YAML（含 TLS/ECH/obfs/端口跳跃）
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


def _ok(kernel: str, fmt: str, content: str, count: int, sources: list[str]) -> dict:
    return {"kernel": kernel, "available": bool(content), "reason": "",
            "content": content, "format": fmt,
            "bytes": len(content.encode("utf-8")),
            "generated_at": time.time(), "count": count,
            "sources": [os.path.basename(s) for s in sources][:8]}


# --------------------------------------------------------------------------- xray
def _collect_xray() -> dict:
    d = _root_for("xray")
    if not d:
        return _unavailable("xray", "未找到 Xray 安装目录")
    files = (_glob_sorted(os.path.join(d, "out", "*share*.txt"))
             + _glob_sorted(os.path.join(d, "out", "share", "*.txt")))
    uris: list[str] = []
    seen: set[str] = set()
    for f in files:
        for line in _read(f).splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "://" not in line:
                continue
            if line.startswith("hysteria2://"):
                continue      # 归 Hysteria2 通道，不混进 Xray
            if line in seen:
                continue
            seen.add(line)
            uris.append(line)
    if not uris:
        return _unavailable("xray", f"{d}/out 下没有找到 Xray 客户端产物（*share*.txt）")
    return _ok("xray", "xray-uri-list", "\n".join(uris) + "\n", len(uris), files)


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
    out_dir = os.path.join(d, "out")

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

    files = [f for f in _glob_sorted(os.path.join(out_dir, "*_client-*.yaml")) if _is_usable(f)]
    if not files:
        files = [f for f in _glob_sorted(os.path.join(out_dir, "*.yaml")) if _is_usable(f)]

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
        return _unavailable("mihomo", f"{out_dir} 下没有找到可用的 client 配置片段")
    count = sum(1 for e in entries if e.strip().startswith("- name:"))
    return _ok("mihomo", "mihomo-proxies-yaml",
               "proxies:\n" + "\n".join(entries) + "\n", count or len(entries), used)


# --------------------------------------------------------------------------- sing-box
def _collect_singbox() -> dict:
    d = _root_for("sing-box")
    if not d:
        return _unavailable("sing-box", "未找到 Sing-box 安装目录")
    out = os.path.join(d, "out")
    all_json = os.path.join(out, "sb_client-all.json")
    if os.path.isfile(all_json):
        content = _read(all_json)
        try:
            n = len((json.loads(content) or {}).get("outbounds") or [])
        except (ValueError, AttributeError):
            n = 0
        if content and n:
            return _ok("sing-box", "sing-box-outbounds-json", content, n, [all_json])
    files = _glob_sorted(os.path.join(out, "sb_client-*.json"))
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
        return _unavailable("sing-box", f"{out} 下没有找到客户端 outbounds 产物")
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
        "format": "hy2-client-yaml",
        "hysteria": main,
        "mihomo": mihomo_all,
        "nodes": [{"name": d["name"], "hysteria": d["hysteria"], "mihomo": d["mihomo"]}
                  for d in docs],
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return _ok("hysteria2", "hy2-client-yaml", content, len(docs), used)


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
    out = os.path.join(d, "out")
    found: list[str] = []
    for pat in _AGG_PATTERNS:
        found += _glob_sorted(os.path.join(out, pat))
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


def content_for(kernel: str, *, use_cache: bool = True) -> dict:
    """返回某个通道的内容描述；永不抛异常（失败以 available=False 表达）。"""
    if kernel not in _COLLECTORS:
        return _unavailable(kernel, f"未知通道: {kernel}")
    try:
        return _COLLECTORS[kernel]()
    except Exception as e:  # noqa: BLE001
        return _unavailable(kernel, f"读取产物失败: {type(e).__name__}: {e}")


def all_available() -> list[str]:
    return [k for k in CHANNELS if content_for(k).get("available")]


def dump_status() -> dict:
    """诊断用：给出每个通道是否可用及原因。"""
    out = {}
    for k in CHANNELS:
        c = content_for(k)
        out[k] = {"available": c["available"], "format": c.get("format", ""),
                  "bytes": c.get("bytes", 0), "count": c.get("count", 0),
                  "reason": c.get("reason", "")}
    return out
