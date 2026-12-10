"""节点名字：把 DB 里的节点行翻译成内核 CLI 认的那个名字（tag）。

为什么需要这一层（RN 2026-12-10，最终验证 B3，P0）：

  * xray 的 `nodes.node_key` 是 `conf/` 下的**片段文件名**
    （`x-vless01-REALITY-CDN.json`）；
  * mihomo / sing-box / hysteria2 的 `node_key` 恰好就是 tag
    （`🇺🇸 M-VLESS05-TLS-WS` / `anytls01-TLS` / `cc-hy2`）；
  * 而 `kctl.sh server node remove --name <n>` → `conf/node.sh delete <n>`
    只认 **tag**（按 tag 精确匹配），不认片段文件名。

于是同一个"把 node_key 当 name 传下去"的写法，只在 xray 上炸：
`没有这个节点: x-vless01-REALITY-CDN.json`，任务 failed、端口不关、片段不改。

这里的口径（**派发前**归一化，内核契约一个字不改）：

  1. `node_key` 是**片段文件名**（带上面那几种扩展名）时，`name` / `tag` 字段优先
     —— xray 的 tag 只能从这里拿；tag 还可能和文件名的大小写/连字符不一致
     （RN 实测：`reality-01.json` ↔ tag `REALITY-01`），所以不能只去扩展名；
  2. 文件名形状的 `node_key` 且没有 `name`，才从 `node_key` 去掉一个已知扩展名；
  3. `node_key` **不是**文件名时（mihomo / sing-box / hysteria2：`node_key == tag`），
     它自己就是内核认的名字，**优先用它** —— 因为 `name` 允许被
     `PATCH /api/nodes/{id}` 改成"展示用别名"，那不是内核的 tag；
     （sing-box 重名时 `node_key` 会变成 `tag@file.json`，带扩展名 → 回到第 1 条，取 tag。）
  4. 什么都没有才用 `node_key` 原值（宁可让内核如实报错，也不在这里编名字）。

兜底的重试变体（`retry_variant`）方向相反：失败信息是"没有这个节点"时，
在"带扩展名"和"去扩展名"两种写法之间换一次 —— 只换一次，不循环。
"""
from __future__ import annotations

#: 片段文件名用得到的扩展名。只认这几个，不猜别的（`.bak`/`.old` 之类不动）。
KNOWN_EXTENSIONS = (".json", ".yaml", ".yml", ".conf")

#: 「加扩展名」兜底时按内核给一个最可能的：xray/sing-box 的节点片段是 JSON，
#: mihomo/hysteria2 的是 YAML。这个表只用于**失败后**的重试变体，
#: 不影响正常派发（正常派发永远优先 tag）。
_EXT_HINT = {
    "xray": ".json",
    "sing-box": ".json",
    "mihomo": ".yaml",
    "hysteria2": ".yaml",
}


def _text(value) -> str:
    return str(value or "").strip()


def strip_known_extension(name: str) -> str:
    """去掉一个已知扩展名（大小写不敏感）；去完为空则原样返回。"""
    text = _text(name)
    low = text.lower()
    for ext in KNOWN_EXTENSIONS:
        if low.endswith(ext):
            stripped = text[: -len(ext)].strip()
            return stripped or text
    return text


def dispatch_name(node: dict) -> tuple[str, str]:
    """派发删除时该用的名字 + 来源说明（来源用于日志/回执，方便一眼定位）。

    返回 `("", "")` 表示这个节点没有任何可用的名字（调用方按"删不了"处理）。

    判定顺序见模块文档：`node_key` 是片段文件名 → `name`/`tag` 优先；
    `node_key` 本身就是 tag（mihomo/sing-box/hysteria2）→ 直接用 `node_key`，
    避免把可被改写的展示用 `name` 当成内核的 tag。
    """
    row = node or {}
    key = _text(row.get("node_key"))
    looks_like_fragment = strip_known_extension(key) != key
    if not looks_like_fragment and key:
        return key, "node_key(=tag)"
    for field in ("name", "tag"):
        text = _text(row.get(field))
        if text:
            return text, field
    if not key:
        return "", ""
    return strip_known_extension(key), "node_key(去扩展名)"


def retry_variant(name: str, project_id: str = "") -> str:
    """失败信息是"没有这个节点"时换一次写法：有扩展名就去掉，没有就加上。

    返回空串 = 没有可换的写法（调用方不要再重试）。
    """
    text = _text(name)
    if not text:
        return ""
    stripped = strip_known_extension(text)
    if stripped != text:
        return stripped
    ext = _EXT_HINT.get(_text(project_id), ".json")
    return text + ext
