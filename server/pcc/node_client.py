"""按**单个节点**提取客户端配置：从内核自己写出的产物里挑出这一条。

用户的原话是「我在哪里建的，就应该在哪里直接拿到客户端配置」。所以这个模块
只做一件事：把 `sub_content.content_for(<内核>)` 已经读到的**内核产物**，按
`name` / `tag` 过滤成**这一个节点**的客户端配置。它不生成配置、不推导字段、
不补默认值，也不把整份订阅或隔壁节点的内容混进来。

返回形状（前端 `NodeClientConfig` 共用）::

    {
      "ok": true,
      "project": "xray",
      "node": "REALITY-01",
      "formats": [
        {"id": "uri", "label": "分享 URI", "language": "text",
         "content": "...", "source": "xray_share.txt",
         "truncated": false, "bytes": 123}
      ],
      "reason": "",
      "truncated": false,
    }

找不到节点/产物时返回 ``ok:false + reason``，**永不抛异常**；单格式内容超过
``MAX_FORMAT_BYTES`` 时保留前 256KB 并置 ``truncated:true``（前端必须显示这个
标记，不能把截断过的内容当成可直接导入的配置）。
"""
from __future__ import annotations

import glob
import json
import os

from . import sub_content

try:                      # 与 sub_content 同一口径：没有 PyYAML 时只影响 mihomo 解析
    import yaml as _yaml  # type: ignore
except Exception:         # noqa: BLE001
    _yaml = None          # type: ignore

#: 单格式上限：防止某个内核产物异常膨胀时把响应/浏览器拖死。
#: 正常单节点配置远小于它（URI 一行、YAML 几 KB、JSON 十几 KB）。
MAX_FORMAT_BYTES = 256 * 1024

#: 能提供「这个节点自己的客户端配置」的项目。聚合通道 `mihomo-all` 不是节点来源。
PROJECTS = ("xray", "mihomo", "sing-box", "hysteria2")


# --------------------------------------------------------------------------- 基础
def _names(node: str, aliases: list[str] | None) -> list[str]:
    """请求的节点名 + 兜底别名（DB 的 name / node_key），去重保序。"""
    out: list[str] = []
    for raw in [node, *(aliases or [])]:
        text = str(raw or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _name_key(value) -> str:
    return str(sub_content._name_key(str(value or "")))


def _matches(value, names: list[str]) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if text in names:
        return True
    key = _name_key(text)
    return bool(key) and key in {_name_key(n) for n in names}


def _pick(items: list, getter, names: list[str]):
    """在候选条目里找这一个节点：先精确，再按归一化键且**唯一**命中。

    精确优先是硬要求：不能因为 `n1` / `N-1` 归一化后相同，就把隔壁节点当成
    用户要的那一个。归一化只作为内核产物命名风格不一致时的兜底，而且必须在
    只有一个候选时才算数。
    """
    for want in names:
        for item in items:
            if str(getter(item) or "").strip() == want:
                return item
    keys = {_name_key(n) for n in names if _name_key(n)}
    if not keys:
        return None
    hits = [item for item in items if _name_key(getter(item)) in keys]
    return hits[0] if len(hits) == 1 else None


def _read(path: str) -> str:
    return sub_content._read(path)


def _out_files(project: str, *patterns: str) -> list[str]:
    root = sub_content._root_for(project)
    if not root:
        return []
    return sub_content._glob_out(root, *patterns)


def _source_from_line(project: str, line: str, *patterns: str) -> str:
    """URI 列表来自哪个文件（只用于展示来源，不参与内容判断）。"""
    for path in _out_files(project, *patterns):
        if line and line in _read(path):
            return os.path.basename(path)
    return ""


def _format(fmt: str, label: str, language: str, content: str, source: str) -> dict:
    text = str(content or "")
    raw = text.encode("utf-8")
    truncated = len(raw) > MAX_FORMAT_BYTES
    if truncated:
        # 截断的是**展示/复制的副本**，不写回任何产物；metadata 上明确标记。
        text = raw[:MAX_FORMAT_BYTES].decode("utf-8", "ignore")
    return {
        "id": fmt,
        "label": label,
        "language": language,
        "content": text,
        "source": str(source or ""),
        "truncated": truncated,
        "bytes": len(text.encode("utf-8")),
    }


def _fail(project: str, node: str, reason: str) -> dict:
    return {"ok": False, "project": str(project or ""), "node": str(node or ""),
            "formats": [], "reason": str(reason or "").strip(),
            "truncated": False}


#: 每种内核产物在"本内核格式 / Mihomo 格式"里的角色。
#: 前端与分享接口都按这个稳定字段挑格式，不靠 label 猜。
FORMAT_ROLES = ("native", "mihomo", "extra")


def format_role(project: str, fmt: dict) -> str:
    """这条客户端产物是**本内核格式**、**Mihomo 格式**，还是只作展示的额外格式。

    只按内核/格式 id/内核自己的标签判断，不解析内容：
      * xray: uri=native, yaml(mihomo)=mihomo；
      * sing-box: json=native, yaml=mihomo, uri=额外；
      * mihomo: 它的 YAML 就是本内核格式（Mihomo YAML）；
      * hysteria2: 两份都是 YAML，靠内核给的标签区分原生 / Mihomo。
    """
    project = str(project or "").strip()
    fid = str(fmt.get("id") or "")
    label = str(fmt.get("label") or "")
    if project == "xray":
        return "native" if fid == "uri" else ("mihomo" if fid == "yaml" else "extra")
    if project == "sing-box":
        return "native" if fid == "json" else ("mihomo" if fid == "yaml" else "extra")
    if project == "mihomo":
        return "native" if fid == "yaml" else "extra"
    if project == "hysteria2":
        return "mihomo" if "mihomo" in label.lower() else "native"
    return "extra"


def with_roles(project: str, formats: list[dict]) -> list[dict]:
    """给每个格式补上 `role`（不丢原字段；只新增稳定标识）。"""
    out: list[dict] = []
    for f in formats or []:
        item = dict(f)
        item["role"] = format_role(project, item)
        out.append(item)
    return out


def _ok(project: str, node: str, formats: list[dict]) -> dict:
    decorated = with_roles(project, formats)
    return {"ok": True, "project": str(project or ""), "node": str(node or ""),
            "formats": decorated, "reason": "",
            "truncated": any(bool(f.get("truncated")) for f in decorated)}


def _dump_proxies(proxies: list[dict]) -> str:
    """把内核产物里的 proxy 条目**原样**序列化成 mihomo 的 `proxies:` 片段。

    只重排 YAML 文本，不新增/改写任何字段 —— 内容全部来自内核写的产物。
    """
    if _yaml is None:
        raise RuntimeError("缺少 PyYAML，无法序列化 mihomo YAML")
    body = _yaml.safe_dump(list(proxies), sort_keys=False, allow_unicode=True,
                           default_flow_style=False)
    return "proxies:\n" + body


# --------------------------------------------------------------------------- xray
def _xray_formats(d: str, names: list[str]) -> list[dict]:
    out: list[dict] = []
    c = sub_content.content_for("xray")
    if c.get("available"):
        uris = [ln.strip() for ln in str(c.get("content") or "").splitlines()
                if ln.strip() and "://" in ln]
        matched = _pick(uris, sub_content._share_uri_name, names)
        if matched:
            source = _source_from_line("xray", matched, "*share*.txt",
                                       os.path.join("share", "*.txt"))
            out.append(_format("uri", "分享 URI", "text", matched + "\n",
                               source or ", ".join(c.get("sources") or [])))

    # `out/<tag>.yaml` 是 xray 原项目 `to_mihomo.py` 写出的 mihomo 兼容产物。
    # 只返回**匹配到的单条 proxy**，而不是整个文件（文件里将来若有多条也不会泄漏）。
    if _yaml is not None:
        seen: set[str] = set()
        for cand in names:
            pattern = f"{glob.escape(cand)}.yaml"
            for path in sub_content._glob_out(d, pattern):
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                if "subscribe" in os.path.basename(path).lower():
                    continue
                try:
                    doc = _yaml.safe_load(_read(path))
                except Exception:     # noqa: BLE001 —— 解析不了就跳过该文件
                    continue
                proxies = doc.get("proxies") if isinstance(doc, dict) else None
                if not isinstance(proxies, list):
                    continue
                proxy = _pick(proxies, lambda p: (p or {}).get("name")
                              if isinstance(p, dict) else "", names)
                if not isinstance(proxy, dict):
                    continue
                try:
                    # 单节点文件原样返回（内核产物是唯一真源）；文件里若有多条，
                    # 只序列化匹配到的那一条，防止把隔壁节点一起带出去。
                    content = (_read(path) if len(proxies) == 1
                               else _dump_proxies([proxy]))
                except Exception:     # noqa: BLE001
                    continue
                out.append(_format("yaml", "Mihomo 兼容 YAML", "yaml", content,
                                   os.path.basename(path)))
                break
            if any(f["id"] == "yaml" for f in out):
                break
    return out


def _build_xray(node: str, names: list[str]) -> dict:
    d = sub_content._root_for("xray")
    if not d:
        return _fail("xray", node, "这台机器上没有找到 Xray 的安装目录，读不到客户端产物")
    formats = _xray_formats(d, names)
    if not formats:
        return _fail("xray", node,
                     f"Xray 的客户端产物里没有找到「{node}」这个节点的配置"
                     "（可能还没生成或已被删除）；这里不会拿别的节点顶替")
    return _ok("xray", node, formats)


# --------------------------------------------------------------------------- sing-box
def _singbox_direct_json(d: str, names: list[str]) -> list[dict]:
    """`out/sb_client-<tag>.json` 是内核写好的单节点文件，优先原样使用。"""
    out: list[dict] = []
    seen: set[str] = set()
    for cand in names:
        for path in sub_content._glob_out(d, f"sb_client-{glob.escape(cand)}.json"):
            if os.path.basename(path) == "sb_client-all.json":
                continue
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            raw = _read(path)
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                continue
            obs = data.get("outbounds") if isinstance(data, dict) else None
            if not isinstance(obs, list) or not obs:
                continue
            matched = _pick(obs, lambda o: (o or {}).get("tag")
                            if isinstance(o, dict) else "", names)
            if not isinstance(matched, dict):
                continue
            # 只有文件里**没有别的节点**时才原样返回；否则过滤成单条，绝不外泄。
            others = [o for o in obs if isinstance(o, dict)
                      and str(o.get("tag") or "").strip()
                      and not _matches(o.get("tag"), names)]
            content = raw if not others else (
                json.dumps({"outbounds": [matched]}, ensure_ascii=False, indent=2) + "\n")
            out.append(_format("json", "Sing-box 客户端 outbound", "json", content,
                               os.path.basename(path)))
            return out
    return out


def _singbox_extra(d: str, names: list[str]) -> list[dict]:
    """单节点 `.yaml`（mihomo 兼容）与 `sb_share-<tag>.txt`（分享 URI）。"""
    out: list[dict] = []
    if _yaml is not None:
        seen: set[str] = set()
        for cand in names:
            strings = (f"sb_client-{glob.escape(cand)}.yaml",
                       f"sb_client-{glob.escape(cand)}.yml")
            for path in sub_content._glob_out(d, *strings):
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                try:
                    doc = _yaml.safe_load(_read(path))
                except Exception:     # noqa: BLE001
                    continue
                proxies = doc.get("proxies") if isinstance(doc, dict) else None
                if not isinstance(proxies, list):
                    continue
                proxy = _pick(proxies, lambda p: (p or {}).get("name")
                              if isinstance(p, dict) else "", names)
                if not isinstance(proxy, dict):
                    continue
                try:
                    content = (_read(path) if len(proxies) == 1
                               else _dump_proxies([proxy]))
                    out.append(_format("yaml", "Mihomo 兼容 YAML", "yaml",
                                       content, os.path.basename(path)))
                except Exception:     # noqa: BLE001
                    continue
                break
            if out:
                break

    seen_txt: set[str] = set()
    for cand in names:
        for path in sub_content._glob_out(d, f"sb_share-{glob.escape(cand)}.txt"):
            real = os.path.realpath(path)
            if real in seen_txt:
                continue
            seen_txt.add(real)
            lines = [ln.strip() for ln in _read(path).splitlines()
                     if ln.strip() and "://" in ln]
            if not lines:
                continue
            matched = [ln for ln in lines if _matches(
                sub_content._share_uri_name(ln), names)]
            # 文件按单节点命名：只有一条**无 tag** 的 URI 时也认它；
            # 多条时只保留 tag 对得上的，绝不让整份分享列表漏出去。
            picked = matched or ([lines[0]] if len(lines) == 1
                                 and not sub_content._share_uri_name(lines[0]) else [])
            if not picked:
                continue
            out.append(_format("uri", "分享 URI", "text",
                               "\n".join(picked) + "\n", os.path.basename(path)))
            break
        if any(f["id"] == "uri" for f in out):
            break
    return out


def _build_singbox(node: str, names: list[str]) -> dict:
    d = sub_content._root_for("sing-box")
    if not d:
        return _fail("sing-box", node,
                     "这台机器上没有找到 Sing-box 的安装目录，读不到客户端产物")
    formats = _singbox_direct_json(d, names)

    c = sub_content.content_for("sing-box")
    if not any(f["id"] == "json" for f in formats) and c.get("available"):
        try:
            data = json.loads(str(c.get("content") or "{}"))
        except ValueError:
            data = {}
        obs = data.get("outbounds") if isinstance(data, dict) else None
        obs = obs if isinstance(obs, list) else []
        matched = _pick(obs, lambda o: (o or {}).get("tag")
                        if isinstance(o, dict) else "", names)
        if isinstance(matched, dict):
            content = json.dumps({"outbounds": [matched]}, ensure_ascii=False,
                                 indent=2) + "\n"
            formats.append(_format(
                "json", "Sing-box 客户端 outbound", "json", content,
                ", ".join(c.get("sources") or []) or "content_for('sing-box')"))

    formats.extend(_singbox_extra(d, names))
    if not formats:
        reason = str(c.get("reason") or "").strip()
        return _fail("sing-box", node,
                     f"Sing-box 的客户端产物里没有找到「{node}」这个节点"
                     + (f"（{reason}）" if reason else "")
                     + "；这里不会拿别的节点顶替")
    return _ok("sing-box", node, formats)


# --------------------------------------------------------------------------- mihomo
def _build_mihomo(node: str, names: list[str]) -> dict:
    if _yaml is None:
        return _fail("mihomo", node,
                     "这台机器缺少 PyYAML，无法从 Mihomo 产物里解析单个节点")
    c = sub_content.content_for("mihomo")
    if not c.get("available"):
        return _fail("mihomo", node,
                     "Mihomo 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    try:
        doc = _yaml.safe_load(str(c.get("content") or ""))
    except Exception as e:        # noqa: BLE001 —— 解析不了如实报，不猜
        return _fail("mihomo", node,
                     f"Mihomo 的客户端产物解析失败（{type(e).__name__}），"
                     "无法确认哪一条是这个节点")
    proxies = doc.get("proxies") if isinstance(doc, dict) else None
    if not isinstance(proxies, list) or not proxies:
        return _fail("mihomo", node, "Mihomo 的客户端产物里没有 proxies 列表")
    proxy = _pick(proxies, lambda p: (p or {}).get("name")
                  if isinstance(p, dict) else "", names)
    if not isinstance(proxy, dict):
        return _fail("mihomo", node,
                     f"Mihomo 的客户端产物里没有找到「{node}」这个节点；"
                     "这里不会拿别的节点顶替")
    try:
        content = _dump_proxies([proxy])
    except Exception as e:        # noqa: BLE001
        return _fail("mihomo", node,
                     f"无法写出这个节点的 YAML（{type(e).__name__}）")
    return _ok("mihomo", node, [_format(
        "yaml", "Mihomo 客户端 YAML", "yaml", content,
        ", ".join(c.get("sources") or []) or "content_for('mihomo')")])


# --------------------------------------------------------------------------- hysteria2
def _build_hy2(node: str, names: list[str]) -> dict:
    """HY2 的完整客户端配置本来就在 content_for 里（原生段 + mihomo 段）。

    HY2 没有单节点文件名的约定，但 `nodes` 里的目录名就是节点名；只返回匹配的
    那一个，绝不把别的节点的 auth/pin 带出去。
    """
    c = sub_content.content_for("hysteria2")
    if not c.get("available"):
        return _fail("hysteria2", node,
                     "Hysteria2 的客户端产物不可用：" + str(c.get("reason") or "没有可用内容"))
    try:
        payload = json.loads(str(c.get("content") or "{}"))
    except ValueError:
        payload = {}
    nodes = payload.get("nodes") if isinstance(payload, dict) else None
    nodes = nodes if isinstance(nodes, list) else []
    matched = _pick(nodes, lambda n: (n or {}).get("name")
                    if isinstance(n, dict) else "", names)
    if not isinstance(matched, dict):
        return _fail("hysteria2", node,
                     f"Hysteria2 的客户端产物里没有找到「{node}」这个节点；"
                     "这里不会拿别的节点顶替")
    source = ", ".join(c.get("sources") or [])
    formats: list[dict] = []
    if str(matched.get("hysteria") or "").strip():
        formats.append(_format("yaml", "Hysteria2 客户端配置", "yaml",
                               str(matched["hysteria"]), source))
    if str(matched.get("mihomo") or "").strip():
        formats.append(_format("yaml", "Mihomo 兼容 YAML", "yaml",
                               str(matched["mihomo"]), source))
    if not formats:
        return _fail("hysteria2", node, "这个 HY2 节点的客户端产物是空的")
    return _ok("hysteria2", node, formats)


# --------------------------------------------------------------------------- 入口
_BUILDERS = {
    "xray": _build_xray,
    "mihomo": _build_mihomo,
    "sing-box": _build_singbox,
    "hysteria2": _build_hy2,
}


def build(project: str, node: str, *, aliases: list[str] | None = None) -> dict:
    """返回**这一个节点**的客户端配置；永不抛异常。

    `aliases` 给 DB 里的 `name` / `node_key` 兜底（xray 的 node_key 是片段文件名，
    而内核产物认的是 tag）。只按这些名字精确匹配，匹配不到就如实 `ok:false`。
    """
    project = str(project or "").strip()
    node = str(node or "").strip()
    names = _names(node, aliases)
    if not node:
        return _fail(project, node, "没有节点名，无法在客户端产物里定位这个节点")
    builder = _BUILDERS.get(project)
    if builder is None:
        return _fail(project, node,
                     f"「{project or '未知项目'}」没有按节点提取客户端配置的产物")
    try:
        return builder(node, names)
    except Exception as e:        # noqa: BLE001 —— 读取失败以 ok:false 表达，绝不 500
        return _fail(project, node,
                     f"读取这个节点的客户端产物时出错（{type(e).__name__}）；"
                     "没有生成任何配置")
