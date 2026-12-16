"""多节点/全部节点分享的**内容聚合**。

这里不生成任何代理配置：内容全部来自 ``sub_content.content_for()`` 已经读到的
四个内核产物（URI 列表 / client YAML / outbounds JSON）。本模块只做两件事：

  1. 按用户选中的节点集合从一个内核的真实聚合产物里**过滤**出对应条目；
  2. 把过滤后的条目原样交给 ``/api/node-shares`` 发布成一条聚合分享。

约定：
  * ``all=True`` = 当前内核的全部节点，直接用 ``sub_content`` 的该内核聚合内容；
  * ``node_ids`` = 用户勾选的子集，只在 ``sub_content`` 的聚合内容里按 name/tag
    过滤，不重新推导任何协议字段；
  * 找不到产物 / 解析不了 / 过滤后为空 → ``ContentUnavailable``，绝不返回空配置
    或拿别的节点顶替。

xray / sing-box / hysteria2 的 Mihomo 格式来自 ``mihomo-all`` 聚合通道，再按
``node_sources[].kernel`` 只取当前内核的条目 —— 与「Mihomo 总配置（四内核合集）」
同源，不另写一套 YAML 生成逻辑。
"""
from __future__ import annotations

import json
import re

from . import nodename, sub_content

try:                      # 与 sub_content 同一口径：缺 PyYAML 只影响 mihomo YAML
    import yaml as _yaml  # type: ignore
except Exception:         # noqa: BLE001
    _yaml = None          # type: ignore

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")
FORMATS = ("native", "mihomo")

YAML_TYPE = "text/yaml; charset=utf-8"
PLAIN_TYPE = "text/plain; charset=utf-8"
JSON_TYPE = "application/json; charset=utf-8"

_CHANNEL_LABELS = {
    "xray": "Xray URI 列表",
    "mihomo": "Mihomo YAML",
    "sing-box": "Sing-box outbounds JSON",
    "hysteria2": "Hysteria2 客户端配置",
    "mihomo-all": "Mihomo 总配置（四内核合集）",
}
_CHANNEL_TYPES = {
    "xray": PLAIN_TYPE,
    "mihomo": YAML_TYPE,
    "sing-box": JSON_TYPE,
    "hysteria2": JSON_TYPE,
    "mihomo-all": YAML_TYPE,
}


class ContentUnavailable(RuntimeError):
    """读不到/过滤不出可发布的内容；由 API 层翻成 409 + 原文。"""


def _node_names(row: dict) -> list[str]:
    """一个 DB 节点行 → 内核产物里可能出现的名字（tag / node_key / 去扩展名）。"""
    out: list[str] = []
    name, _source = nodename.dispatch_name(row)
    key = str(row.get("node_key") or "").strip()
    for candidate in (name, row.get("name"), key, nodename.strip_known_extension(key)):
        text = str(candidate or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _name_key(value) -> str:
    return str(sub_content._name_key(str(value or "")))


def _selected_keys(rows: list[dict]) -> set[str]:
    keys: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for name in _node_names(row):
            key = _name_key(name)
            if key:
                keys.add(key)
    return keys


def _matches(value, keys: set[str]) -> bool:
    key = _name_key(value)
    return bool(key) and key in keys


def _artifact(fmt: str, label: str, content: str, content_type: str,
              count: int) -> dict:
    return {"format": fmt, "label": label, "content": content,
            "content_type": content_type, "count": int(count)}


def _yaml_proxies(text: str, what: str) -> list[dict]:
    if _yaml is None:
        raise ContentUnavailable(
            f"服务器上没有 PyYAML，无法解析{what}的 mihomo YAML 产物")
    try:
        doc = _yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 —— 解析不了如实报，不猜
        raise ContentUnavailable(
            f"{what}的 YAML 产物解析失败（{type(e).__name__}: {str(e)[:120]}）") from None
    proxies = doc.get("proxies") if isinstance(doc, dict) else None
    if not isinstance(proxies, list) or not proxies:
        raise ContentUnavailable(f"{what}的 YAML 产物里没有 proxies 列表")
    return [p for p in proxies if isinstance(p, dict)]


def _dump_proxies(proxies: list[dict]) -> str:
    if _yaml is None:
        raise ContentUnavailable("服务器上没有 PyYAML，无法写出 mihomo YAML")
    try:
        body = _yaml.safe_dump(list(proxies), sort_keys=False,
                               allow_unicode=True, default_flow_style=False)
    except Exception as e:  # noqa: BLE001
        raise ContentUnavailable(
            f"无法写出 mihomo YAML（{type(e).__name__}: {str(e)[:120]}）") from None
    return "proxies:\n" + body


# --------------------------------------------------------------------------- xray
def _native_xray(rows: list[dict], all_scope: bool) -> dict:
    c = sub_content.content_for("xray")
    if not c.get("available"):
        raise ContentUnavailable(
            "Xray 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    content = str(c.get("content") or "")
    if all_scope:
        return _artifact("native", "Xray URI 列表", content, PLAIN_TYPE,
                         int(c.get("count") or 0))
    keys = _selected_keys(rows)
    uris = [line.strip() for line in content.splitlines()
            if line.strip() and "://" in line]
    matched = [line for line in uris
               if _matches(sub_content._share_uri_name(line), keys)]
    if not matched:
        raise ContentUnavailable(
            "所选节点在 Xray 的 URI 产物里都没有找到；不会拿别的节点顶替")
    return _artifact("native", "Xray URI 列表", "\n".join(matched) + "\n",
                     PLAIN_TYPE, len(matched))


# --------------------------------------------------------------------------- mihomo
def _native_mihomo(rows: list[dict], all_scope: bool) -> dict:
    c = sub_content.content_for("mihomo")
    if not c.get("available"):
        raise ContentUnavailable(
            "Mihomo 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    content = str(c.get("content") or "")
    if all_scope:
        return _artifact("native", "Mihomo YAML", content, YAML_TYPE,
                         int(c.get("count") or 0))
    proxies = _yaml_proxies(content, "Mihomo")
    keys = _selected_keys(rows)
    matched = [p for p in proxies if _matches(p.get("name"), keys)]
    if not matched:
        raise ContentUnavailable(
            "所选节点在 Mihomo 的客户端产物里都没有找到；不会拿别的节点顶替")
    return _artifact("native", "Mihomo YAML", _dump_proxies(matched),
                     YAML_TYPE, len(matched))


def _mihomo_for_kernel(project: str, rows: list[dict], all_scope: bool) -> dict:
    """xray / sing-box / hysteria2 的 Mihomo 片段：从四核聚合里按来源内核取。"""
    c = sub_content.content_for("mihomo-all")
    if not c.get("available"):
        raise ContentUnavailable(
            "四核 Mihomo 聚合不可用：" + str(c.get("reason") or "没有可用内容"))
    proxies = _yaml_proxies(str(c.get("content") or ""), "四核 Mihomo 聚合")
    sources = c.get("node_sources") if isinstance(c.get("node_sources"), list) else []
    keys = _selected_keys(rows)
    accepted = set(keys)

    # mihomo-all 遇到重名会改名；被选中的节点可能命中的是改名后的名字。
    for item in (c.get("renamed") or []):
        if not isinstance(item, dict) or str(item.get("kernel") or "") != project:
            continue
        if _matches(item.get("node"), keys):
            key = _name_key(item.get("name"))
            if key:
                accepted.add(key)

    matched: list[dict] = []
    for index, proxy in enumerate(proxies):
        src = sources[index] if index < len(sources) and isinstance(
            sources[index], dict) else {}
        src_kernel = str(src.get("kernel") or "")
        if len(sources) == len(proxies) and src_kernel and src_kernel != project:
            continue
        name = src.get("name") or proxy.get("name")
        if not all_scope and not _matches(name, accepted):
            continue
        if all_scope and len(sources) == len(proxies) and src_kernel != project:
            continue
        matched.append(proxy)

    if not matched:
        which = "全部节点" if all_scope else "所选节点"
        raise ContentUnavailable(
            f"{which}在四核 Mihomo 兼容产物里没有 {project} 的可聚合节点；"
            "不会拿别的内核的节点顶替")
    if all_scope and len(sources) != len(proxies):
        # 没有来源映射时只能按名单过滤，至少不要不问内核就把四核全塞进来。
        matched = [p for p in proxies if _matches(p.get("name"), keys)]
        if not matched:
            raise ContentUnavailable(
                f"{project} 在四核 Mihomo 聚合里的来源映射缺失，"
                "无法确认哪些节点属于当前内核")
    return _artifact("mihomo", "Mihomo YAML", _dump_proxies(matched),
                     YAML_TYPE, len(matched))


# --------------------------------------------------------------------------- sing-box
def _native_singbox(rows: list[dict], all_scope: bool) -> dict:
    c = sub_content.content_for("sing-box")
    if not c.get("available"):
        raise ContentUnavailable(
            "Sing-box 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    content = str(c.get("content") or "")
    if all_scope:
        return _artifact("native", "Sing-box outbounds JSON", content,
                         JSON_TYPE, int(c.get("count") or 0))
    try:
        payload = json.loads(content or "{}")
    except ValueError:
        raise ContentUnavailable("Sing-box 的 outbounds 产物不是合法 JSON") from None
    outbounds = payload.get("outbounds") if isinstance(payload, dict) else None
    if not isinstance(outbounds, list):
        raise ContentUnavailable("Sing-box 的 outbounds 产物里没有 outbounds 列表")
    keys = _selected_keys(rows)
    matched = [ob for ob in outbounds
               if isinstance(ob, dict) and _matches(ob.get("tag"), keys)]
    if not matched:
        raise ContentUnavailable(
            "所选节点在 Sing-box 的 outbounds 产物里都没有找到；不会拿别的节点顶替")
    body = json.dumps({"outbounds": matched}, ensure_ascii=False, indent=2) + "\n"
    return _artifact("native", "Sing-box outbounds JSON", body, JSON_TYPE,
                     len(matched))


# --------------------------------------------------------------------------- hysteria2
def _merge_hy2_mihomo(nodes: list[dict]) -> str:
    """把多个 HY2 节点产物里的 mihomo 段合到一个顶层 ``proxies:``。

    只丢重复的 `proxies:` 头行、保留内核写的条目，不重写任何字段。
    """
    entries: list[str] = []
    for node in nodes:
        text = str((node or {}).get("mihomo") or "")
        for line in text.splitlines():
            if re.match(r"^proxies\s*:", line):
                continue
            entries.append(line)
    while entries and not entries[0].strip():
        entries.pop(0)
    if not any(line.strip() for line in entries):
        return ""
    return "proxies:\n" + "\n".join(entries).rstrip() + "\n"


def _native_hy2(rows: list[dict], all_scope: bool) -> dict:
    c = sub_content.content_for("hysteria2")
    if not c.get("available"):
        raise ContentUnavailable(
            "Hysteria2 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    content = str(c.get("content") or "")
    if all_scope:
        return _artifact("native", "Hysteria2 客户端配置（JSON）", content,
                         JSON_TYPE, int(c.get("count") or 0))
    try:
        payload = json.loads(content or "{}")
    except ValueError:
        raise ContentUnavailable("Hysteria2 的客户端产物不是合法 JSON") from None
    nodes = payload.get("nodes") if isinstance(payload, dict) else None
    if not isinstance(nodes, list):
        raise ContentUnavailable("Hysteria2 的客户端产物里没有 nodes 列表")
    keys = _selected_keys(rows)
    matched = [n for n in nodes
               if isinstance(n, dict) and _matches(n.get("name"), keys)]
    if not matched:
        raise ContentUnavailable(
            "所选节点在 Hysteria2 的客户端产物里都没有找到；不会拿别的节点顶替")
    out = dict(payload)
    out["nodes"] = matched
    out["hysteria"] = str(matched[0].get("hysteria") or "")
    out["mihomo"] = _merge_hy2_mihomo(matched)
    return _artifact(
        "native", "Hysteria2 客户端配置（JSON）",
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", JSON_TYPE,
        len(matched))


# --------------------------------------------------------------------------- 入口
_NATIVE = {"xray": _native_xray, "mihomo": _native_mihomo,
           "sing-box": _native_singbox, "hysteria2": _native_hy2}


def build_aggregate(project: str, rows: list[dict], all_scope: bool,
                    formats: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """按节点集合构建一种或两种聚合产物；找不到就抛 ContentUnavailable。"""
    project = str(project or "").strip()
    if project not in KERNELS:
        raise ContentUnavailable(
            f"「{project or '未知内核'}」不支持节点分享聚合；"
            f"可用内核：{' / '.join(KERNELS)}")
    if not rows:
        raise ContentUnavailable("没有选中任何节点")
    wanted: list[str] = []
    for raw in (formats if formats is not None else FORMATS):
        fmt = str(raw or "").strip()
        if fmt in FORMATS and fmt not in wanted:
            wanted.append(fmt)
    if not wanted:
        raise ContentUnavailable("formats 至少选择一个格式（native / mihomo）")

    # mihomo 的「本内核格式」和「Mihomo 格式」是同一份产物：请求两个只发一份，
    # 与单节点接口 `_node_share_artifact` 的去重口径一致。
    if project == "mihomo" and "native" in wanted and "mihomo" in wanted:
        wanted = [w for w in wanted if w != "mihomo"]

    artifacts: list[dict] = []
    errors: list[str] = []
    for fmt in wanted:
        try:
            if fmt == "native":
                artifacts.append(_NATIVE[project](rows, all_scope))
            elif project == "mihomo":
                art = _native_mihomo(rows, all_scope)
                art["format"] = "mihomo"
                artifacts.append(art)
            else:
                artifacts.append(_mihomo_for_kernel(project, rows, all_scope))
        except ContentUnavailable as e:
            errors.append(str(e))
    if not artifacts:
        raise ContentUnavailable("；".join(dict.fromkeys(errors))
                                 or "所选节点没有可发布的格式")
    return artifacts


def build_channel(channel: str) -> dict:
    """把一个订阅通道（目前 UI 用 mihomo-all）的完整内容做成分享产物。"""
    channel = str(channel or "").strip()
    if channel not in sub_content.CHANNELS:
        raise ContentUnavailable(
            f"未知通道 {channel or '（空）'}；可用：{' / '.join(sub_content.CHANNELS)}")
    c = sub_content.content_for(channel)
    if not c.get("available"):
        raise ContentUnavailable(
            f"「{_CHANNEL_LABELS.get(channel, channel)}」当前不可用："
            + str(c.get("reason") or "没有可用内容"))
    return {
        "format": channel,
        "label": _CHANNEL_LABELS.get(channel, channel),
        "content": str(c.get("content") or ""),
        "content_type": _CHANNEL_TYPES.get(channel, PLAIN_TYPE),
        "content_format": str(c.get("format") or ""),
        "count": int(c.get("count") or 0),
        "updated_at": c.get("updated_at"),
        "sources": list(c.get("sources") or []),
    }


__all__ = ["CHANNELS", "ContentUnavailable", "FORMATS", "KERNELS",
           "build_aggregate", "build_channel"]

# 让调用方不用同时 import sub_content 才能拿到通道白名单。
CHANNELS = tuple(sub_content.CHANNELS)
