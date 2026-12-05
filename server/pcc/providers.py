"""Mihomo 客户端：Provider / 策略组的结构化只读聚合（PCC 2.1 · 队列 3）。

问题：客户端工作区只显示"节点数量"这一个数字。用户看不到内核**真实的**
来源结构——有哪几个 provider、每个 provider 落了多少节点、策略组怎么引用
它们、组里是否引用了已经不存在的 provider / 节点名。导入失败、换了前缀、
手工删过 provider 之后，界面上完全看不出来，只能 SSH 上去读 YAML。

边界（与 D-004 一致，三条硬规则）：
  * **只读**：只读内核已经落盘的产物，不写、不建、不修、不重新生成配置。
    本模块没有任何写接口，也不生成 mihomo 配置。
  * **数据源必须是内核自己的产物**：`conf/config.yaml`（`proxy-providers` /
    `proxy-groups` / 顶层 `proxies`）、`conf/providers/*.yaml`、
    `subscriptions.json`（只用于把 provider 名映射成可读来源名）。
    PCC 不按内核逻辑反推结构。
  * **读不到就说读不到**：目录不存在 / `config.yaml` 缺失 / YAML 坏到读不动
    一律 `available=false` + 明确 `reason`；能读一部分但遇到不支持的语法时
    `partial=true` + `reason` + `partial_fields`（未解析的字段路径），
    绝不用空列表假装"没有来源"。

两个刻意的"不伪造"：
  * `groups[].selected` 恒为 `null`。当前选中项只在内核运行期的 API
    （external-controller 的 `/proxies`）里，PCC 本阶段不调用内核 API，
    所以不猜、不回填名字。
  * provider 的 `url` 只吐主机名（`url_host`）。它带订阅 token，原样返回
    等于把凭据写进前端缓存。

YAML 解析：PCC 是纯标准库项目，不能引入 PyYAML，所以本模块自带一个
**只覆盖 mihomo 产物形态**的最小解析器（`_MiniYaml`）。覆盖面与降级行为
写在 `_MiniYaml` 的 docstring 里。
"""
from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import urlsplit

from . import role

KERNEL = "mihomo"

#: 客户端根候选（只放**客户端**安装位置，服务端根一律不认 —— V-30 的形态）
CLIENT_ROOTS: tuple[str, ...] = (
    "/root/catmi/mihomo-client",
    "/opt/mihomo-client",
    "/etc/mihomo-client",
)

#: 显式覆盖用的环境变量（与 client_sub 的原生 CLI 探测同一个键）
ENV_KEY = "PCC_KERNEL_MIHOMO_DIR"

#: 单个 YAML 文件最多读这么多字节（provider 文件可能很大，读不动就标截断）
MAX_FILE = 4 * 1024 * 1024

#: 未解析字段最多回传多少条（前端只需要"有几处、大概在哪"，不需要全量）
MAX_PARTIAL_FIELDS = 20

#: 内置策略（mihomo 认识、但不是任何 provider 提供的节点）
BUILTIN_PROXIES = frozenset({
    "DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL",
})

#: "这个文件是一行行分享链接"的判据（内核用内置 v2ray 转换器解析）
_URI_LINE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://\S+$")

_SELECTED_NOTE = (
    "当前选中项只在内核运行期 API（external-controller /proxies）里；"
    "PCC 本阶段不调用内核 API，因此不给值（null），不按名称猜。"
)


# =========================================================================== 最小 YAML
class _MiniYaml:
    """只覆盖 mihomo 产物形态的最小 YAML 子集解析器（纯标准库，只读）。

    覆盖面（`client.sh` 的 `gen_config` 用
    ``yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True,
    default_flow_style=False)`` 落盘；导入的订阅由内核自己的解析器接受，
    形态相同）：

      * 顶层 / 嵌套映射（缩进 2 空格）；
      * 块序列，含 PyYAML 的**无缩进序列**形态（``key:`` 后 ``- item``
        与 key 同缩进 —— 这是 PyYAML 默认输出，不能用"必须更深"来判断）；
      * 序列项本身是映射（``- name: x``，同一项后续键缩进 +2）；
      * 序列套序列（``- - 3``，PyYAML 对嵌套列表的输出形态）；
      * 标量：单/双引号、纯量、``null``/``~``、``true/false``、整数/小数；
      * 单行流式 ``[a, b]`` / ``{k: v}``（含一层嵌套）；
      * 行内注释（``#`` 前有空白才算注释，URL 里的 ``#`` 不会被吃掉）、
        整行注释、``---``/``...`` 文档标记。

    **不可解析时不猜**：把字段路径记进 ``unparsed``，值为 ``None``，调用方
    据此返回 ``partial=true``。明确不支持（跳过内容或整行）的形态：
    块标量 ``|``/``>``、锚点/别名 ``&x``/``*x``、跨行流式集合（括号不闭合）、
    跨行引号标量（值里有换行）、标签 ``!tag``、制表符缩进、缩进无法归入任何
    父键的多余行。这些形态在 mihomo 的 client.sh 产物里都不会出现（gen_config
    是 ``safe_dump`` 输出，值里没有换行），出现时按"跳过大方 + 报字段名"降级。
    """

    def __init__(self, text: str):
        self.unparsed: list[str] = []
        self._lines: list[tuple[int, str]] = []
        for raw in (text or "").splitlines():
            line = raw.rstrip()
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
                continue
            indent = len(line) - len(stripped)
            if "\t" in line[:indent]:
                self._bad("<indent>", "制表符缩进")
                continue
            self._lines.append((indent, stripped))

    # ---------------------------------------------------------------- public
    def parse(self) -> dict:
        data, i = self._mapping(0, 0, "")
        while i < len(self._lines):
            ind, text = self._lines[i]
            self._bad(text[:40], f"缩进 {ind} 无法归入任何块")
            i += 1
        return data

    # ---------------------------------------------------------------- 内部
    def _bad(self, path: str, why: str) -> None:
        if len(self.unparsed) < 200:          # 内部上限，回传时再截断
            self.unparsed.append(f"{path}: {why}")

    @staticmethod
    def _join(path: str, key: str) -> str:
        return f"{path}.{key}" if path else str(key)

    def _mapping(self, i: int, indent: int, path: str) -> tuple[dict, int]:
        out: dict = {}
        while i < len(self._lines):     # 行数会变（嵌套序列插行），不能缓存
            ind, text = self._lines[i]
            if ind < indent:
                break
            if ind > indent:
                self._bad(self._join(path, "?"), f"多余的缩进行：{text[:40]}")
                i += 1
                continue
            if text.startswith("- ") or text == "-":
                break                          # 无缩进序列的项 -> 交回调用方
            key, val, ok = _split_kv(text)
            if not ok:
                self._bad(self._join(path, text[:30]), "无法识别的行")
                i += 1
                continue
            i += 1
            node, i = self._value(i, ind, self._join(path, key), val)
            out[key] = node
        return out, i

    def _node(self, i: int, indent: int, path: str):
        if self._lines[i][1].startswith("-") and (
                self._lines[i][1] == "-" or self._lines[i][1][1:2] == " "):
            return self._seq(i, indent, path)
        return self._mapping(i, indent, path)

    def _seq(self, i: int, indent: int, path: str) -> tuple[list, int]:
        out: list = []
        while i < len(self._lines):     # 同上：插入的合成行也算在内
            ind, text = self._lines[i]
            if ind != indent or not (text == "-" or text.startswith("- ")):
                break
            item_path = f"{path}[{len(out)}]"
            body = text[1:]
            if not body.strip():
                i += 1
                if i < len(self._lines) and self._lines[i][0] > indent:
                    node, i = self._node(i, self._lines[i][0], item_path)
                else:
                    node = None
                out.append(node)
                continue
            # 项内首列：'-' 之后跳过多余空格（'-' 本身占一列）
            first_col = indent + 1 + len(body) - len(body.lstrip(" "))
            body = body.strip()
            i += 1
            if body == "-" or body.startswith("- "):
                # 嵌套序列：首项写在当前行（PyYAML 的 `- - 3`），后续项在第一列
                self._lines.insert(i, (first_col, body))
                node, i = self._seq(i, first_col, item_path)
                out.append(node)
                continue
            if body[:1] in "[{":
                if _balanced(body):
                    try:
                        out.append(_parse_flow(body))
                    except ValueError:
                        self._bad(item_path, "流式集合语法不支持")
                        out.append(None)
                else:
                    self._bad(item_path, "跨行流式集合（括号未闭合）")
                    out.append(None)
                    i = self._skip_block(i, indent)
                continue
            key, val, ok = _split_kv(body)
            if not ok:
                out.append(_scalar(body))
                if i < len(self._lines) and self._lines[i][0] > indent:
                    self._bad(item_path, "纯量项后有多余缩进行")
                    i = self._skip_deeper(i, indent)
                continue
            head, i = self._value(i, first_col, f"{item_path}.{key}", val)
            rest, i = self._mapping(i, first_col, item_path)
            item = {key: head}
            item.update(rest)
            out.append(item)
        return out, i

    def _value(self, i: int, indent: int, path: str, raw: str):
        raw = (raw or "").strip()
        if not raw:
            # ① 更深缩进的子块 ② 与 key 同缩进的 `- ` 序列（PyYAML 无缩进序列）
            if i < len(self._lines):
                ind, text = self._lines[i]
                if ind > indent:
                    return self._node(i, ind, path)
                if ind == indent and (text == "-" or text.startswith("- ")):
                    return self._seq(i, ind, path)
            return None, i
        first = raw[0]
        if first in "|>":
            self._bad(path, f"块标量 {raw[:2]!r}（内容未解析）")
            return None, self._skip_block(i, indent)
        if first in "&*":
            self._bad(path, "锚点/别名")
            return None, self._skip_value(i, indent)
        if first == "!":
            self._bad(path, "标签(!tag)")
            return None, self._skip_value(i, indent)
        if first in "\"'":
            end = _quoted_end(raw)
            if end is None:
                self._bad(path, "跨行引号标量（内容未解析）")
                return None, self._skip_block(i, indent)
            return _scalar(raw), i
        if first in "[{":
            if not _balanced(raw):
                self._bad(path, "跨行流式集合（括号未闭合）")
                return None, self._skip_block(i, indent)
            try:
                return _parse_flow(raw), i
            except ValueError:
                self._bad(path, "流式集合语法不支持")
                return None, i
        return _scalar(raw), i

    def _skip_block(self, i: int, indent: int) -> int:
        """跳过块标量 / 跨行流式集合的内容行。"""
        while i < len(self._lines) and self._lines[i][0] > indent:
            i += 1
        return i

    def _skip_value(self, i: int, indent: int) -> int:
        """跳过"这个键的值"：更深缩进的行 + 同缩进的无缩进序列项。

        只在不支持的语法（锚点/别名/标签）后调用 —— 此时那些行确实是
        该键的值，跳过它们才不会把后面每个兄弟键都误报成"多余缩进"。
        """
        while i < len(self._lines):
            ind, text = self._lines[i]
            if ind > indent or (ind == indent and (text == "-"
                                                   or text.startswith("- "))):
                i += 1
                continue
            break
        return i

    def _skip_deeper(self, i: int, indent: int) -> int:
        return self._skip_block(i, indent)


def _split_kv(text: str) -> tuple[str, str, bool]:
    """拆 ``key: value``。冒号必须是"键后的冒号"（后面是空白或行尾），
    这样 ``server: 1.2.3.4:443``、``url: https://x/y`` 都不会拆错。"""
    in_s = in_d = False
    for idx, ch in enumerate(text):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == ":" and not in_s and not in_d:
            if idx + 1 >= len(text) or text[idx + 1] in " \t":
                return text[:idx].strip(), text[idx + 1:].strip(), True
    return "", "", False


def _strip_comment(value: str) -> str:
    """去掉行内注释；引号内的 ``#`` 保留。"""
    if not value:
        return ""
    if value[0] in "\"'":
        return value                    # 引号值整段保留（结尾注释交给调用方忽略）
    prev = " "
    for idx, ch in enumerate(value):
        if ch == "#" and prev in " \t":
            return value[:idx].rstrip()
        prev = ch
    return value.rstrip()


def _quoted_end(text: str) -> int | None:
    """引号标量的闭合位置（``None`` = 本行没闭合，属跨行标量）。"""
    if not text or text[0] not in "\"'":
        return None
    q = text[0]
    i = 1
    while i < len(text):
        ch = text[i]
        if q == "'":
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                return i
        else:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i
        i += 1
    return None


def _scalar(raw: str):
    v = (raw or "").strip()
    if not v:
        return None
    if v[0] in "\"'":
        end = _quoted_end(v)
        if end is not None:
            inner = v[1:end]
            if v[0] == '"':
                inner = inner.replace('\\"', '"').replace("\\\\", "\\")
            else:
                inner = inner.replace("''", "'")
            return inner
    v = _strip_comment(v)
    low = v.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _balanced(text: str) -> bool:
    depth = 0
    in_s = in_d = False
    for ch in text:
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif in_s or in_d:
            continue
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and not (in_s or in_d)


def _split_flow(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_s = in_d = False
    cur: list[str] = []
    for ch in body:
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        if not in_s and not in_d:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_flow(text: str):
    text = (text or "").strip()
    if text.startswith("[") and text.endswith("]"):
        return [_parse_flow(p) for p in _split_flow(text[1:-1])]
    if text.startswith("{") and text.endswith("}"):
        out: dict = {}
        for part in _split_flow(text[1:-1]):
            key, val, ok = _split_kv(part)
            if not ok:
                raise ValueError(f"流式映射项无法拆分：{part[:40]}")
            out[key] = _parse_flow(val) if val[:1] in "[{" else _scalar(val)
        return out
    if text[:1] in "[{":
        raise ValueError("流式集合未闭合")
    return _scalar(text)


# =========================================================================== 探测
def client_root() -> tuple[str, str]:
    """定位 mihomo **客户端**根，返回 (root, 拒绝原因)。

    显式覆盖（``PCC_KERNEL_MIHOMO_DIR``）是权威的：设了但布局不对就如实报错，
    不悄悄回落到别的目录。服务端根（`/root/catmi/mihomo`）永远不进候选：
    mihomo 的 kctl 曾因客户端根回落服务端根把服务端 `config.yaml` 全量重写
    （V-30），PCC 这里宁可拒绝也不猜路径。
    """
    env_root = (os.environ.get(ENV_KEY) or "").strip()
    if env_root:
        root = os.path.abspath(os.path.expanduser(env_root))
        if not os.path.isdir(root):
            return "", f"{ENV_KEY} 指向的目录不存在：{root}"
        if not _is_client_layout(root):
            return "", (f"{ENV_KEY} 指向的目录不是 mihomo 客户端布局"
                        f"（需要 conf/，且不能是服务端根）：{root}")
        return root, ""
    seen: list[str] = []
    for raw in CLIENT_ROOTS:
        root = os.path.abspath(os.path.expanduser(raw or ""))
        if not root or not os.path.isdir(root) or root in seen:
            continue
        seen.append(root)
        if _is_client_layout(root):
            return root, ""
    if seen:
        return "", ("目录存在但不是 mihomo 客户端布局（缺 conf/，或看起来是服务端根）："
                    + "、".join(seen))
    return "", "未找到 mihomo 客户端安装目录（已查：" + "、".join(CLIENT_ROOTS) + "）"


def _is_client_layout(root: str) -> bool:
    """客户端布局：必须有 conf/，且不能是服务端根。

    服务端根的特征是 `conf/config.d/`（一节点一分片）或 `src/server.sh`；
    客户端两者都没有（客户端 provider 在 `conf/providers/`）。
    """
    if not os.path.isdir(os.path.join(root, "conf")):
        return False
    if os.path.isdir(os.path.join(root, "conf", "config.d")):
        return False
    if os.path.isfile(os.path.join(root, "src", "server.sh")):
        return False
    return True


def conf_dir(root: str) -> str:
    cand = os.path.join(root, "conf")
    return cand if os.path.isdir(cand) else root


def _config_candidates(root: str) -> list[tuple[str, str]]:
    """(绝对路径, 展示用相对路径)。内核以 ``-d <conf>`` 启动，主配置在 conf/。"""
    out = [os.path.join(conf_dir(root), "config.yaml")]
    alt = os.path.join(root, "config.yaml")
    if os.path.abspath(alt) not in {os.path.abspath(p) for p in out}:
        out.append(alt)
    return [(p, os.path.relpath(p, root)) for p in out]


# =========================================================================== 读取
def _read_text(path: str, cap: int = MAX_FILE) -> tuple[str, bool, str]:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(cap + 1)
    except OSError as exc:
        return "", False, str(exc)
    truncated = len(raw) > cap
    if truncated:
        raw = raw[:cap]
    return raw.decode("utf-8", "replace"), truncated, ""


def _inside(root: str, path: str) -> bool:
    try:
        base = os.path.realpath(root)
        real = os.path.realpath(path)
    except OSError:
        return False
    return real == base or real.startswith(base + os.sep)


def _url_host(url: str) -> str:
    """只回主机名 —— provider/subscription 的 URL 带 token，原样吐出去等于泄露。"""
    try:
        return urlsplit(url or "").hostname or ""
    except ValueError:
        return ""


def _as_list(value) -> list[str]:
    """``use:``/``proxies:`` 归一成字符串列表（兼容单个字符串与逗号串）。"""
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v or "").strip()]
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    return []


def _health_check(raw) -> dict | None:
    if not isinstance(raw, dict):
        if raw in (None, ""):
            return None
        return {"enable": bool(raw), "url": "", "interval": None, "timeout": None}
    return {
        "enable": bool(raw.get("enable")),
        "url": str(raw.get("url") or "")[:200],
        "interval": _int(raw.get("interval")),
        "timeout": _int(raw.get("timeout")),
    }


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _provider_file_info(path: str) -> dict:
    """读一个 provider 文件，返回节点数与节点名（只读）。

    node_count 的口径按内核真实行为分两种形态：
      * 顶层有 ``proxies:`` 列表 → 列表长度（内核就是按列表项加载的）；
      * 文件是一行行分享链接（``vless://…``）→ 非注释非空行的条数
        （内核用内置 v2ray 转换器逐行解析）。
    其他情况一律 ``known=False``：不按"看起来像"去猜节点数。
    """
    info = {"node_count": 0, "known": False, "format": "", "names": [],
            "unparsed": [], "error": "", "truncated": False, "size": 0}
    try:
        info["size"] = os.path.getsize(path)
    except OSError as exc:
        info["error"] = str(exc)
        info["format"] = "unreadable"
        return info
    text, truncated, err = _read_text(path, MAX_FILE)
    info["truncated"] = truncated
    if err:
        info["error"] = err
        info["format"] = "unreadable"
        return info
    if truncated:
        # 截断的文本里数出来的条数一定偏少 —— 宁可说"不知道"，也不给错数字。
        info["format"] = "too-large"
        info["unparsed"] = [
            f"文件超过读取上限 {MAX_FILE // 1024}KiB，未读取（节点数未知）"]
        return info
    if not text.strip():
        info.update({"known": True, "format": "empty"})
        return info

    parser = _MiniYaml(text)
    doc = parser.parse()
    unparsed = list(parser.unparsed)

    if isinstance(doc, dict) and "proxies" in doc:
        proxies = doc["proxies"]
        if isinstance(proxies, list):
            names = [str(p.get("name") or "") for p in proxies
                     if isinstance(p, dict) and p.get("name")]
            info.update({"node_count": len(proxies), "known": True,
                         "format": "proxies", "names": names[:5000]})
            info["unparsed"] = unparsed
            return info
        unparsed.append("proxies: 不是列表")
    elif isinstance(doc, dict) and doc:
        unparsed.append("文件没有顶层 proxies: 列表")

    # 一行行分享链接（内核自己能解析）—— 不算解析失败
    uri_count = sum(1 for raw in text.splitlines()
                    if _URI_LINE_RE.match(raw.strip()))
    if uri_count:
        info.update({"node_count": uri_count, "known": True, "format": "uri-list",
                     "unparsed": []})
        return info
    info["format"] = "unparsed"
    info["unparsed"] = unparsed or ["文件既不是 proxies 列表，也不是 URI 列表"]
    return info


def _load_ledger(path: str) -> tuple[dict, str]:
    """读 subscriptions.json，返回 ({prefix: rec}, 错误说明)。只读。"""
    if not os.path.isfile(path):
        return {}, "missing"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        return {}, f"invalid: {exc}"
    if not isinstance(doc, dict):
        return {}, "invalid: 顶层不是对象"
    subs = doc.get("subscriptions")
    if not isinstance(subs, list):
        return {}, "invalid: 缺少 subscriptions 数组"
    out: dict[str, dict] = {}
    for rec in subs:
        if not isinstance(rec, dict):
            continue
        prefix = str(rec.get("prefix") or "").strip()
        if prefix:
            out.setdefault(prefix, rec)
    return out, ""


# =========================================================================== 聚合
def _empty_view(now: int) -> dict:
    return {
        "kernel": KERNEL,
        "available": False,
        "installed": False,
        "state": "",
        "reason": None,
        "source": "",
        "root": "",
        "conf_dir": "",
        "providers": [],
        "groups": [],
        "orphans": {"providers_not_used": [],
                    "groups_with_missing_provider": [],
                    "provider_files_not_declared": []},
        "counts": {"node_total": 0, "providers": 0, "groups": 0,
                   "provider_files": 0},
        "ledger": {"path": "", "present": False, "error": "", "entries": 0},
        "partial": False,
        "partial_fields": [],
        "extra": {"selected_available": False, "selected_note": _SELECTED_NOTE,
                  "providers_declared": 0, "notes": []},
        "collected_at": now,
    }


def collect(root: str | None = None) -> dict:
    """返回 mihomo 客户端的 provider / 策略组结构。**只读**：不改任何文件。"""
    now = int(time.time())
    view = _empty_view(now)

    # ① 角色：只有 client 实例才有意义（服务端的 config.yaml 是另一套结构）
    try:
        current = role.current()
    except Exception as exc:                # noqa: BLE001 - PCC_ROLE 非法时如实说
        current = f"invalid({exc})"
    if current != role.CLIENT:
        view.update({"state": "role_not_client",
                     "reason": f"当前角色是 {current}；mihomo 来源结构只在 client 实例展示"})
        return view

    # ② 客户端根
    found = (root or "").strip()
    if found:
        probe_root = os.path.abspath(os.path.expanduser(found))
        if not os.path.isdir(probe_root):
            view.update({"state": "not_installed",
                         "reason": f"指定的目录不存在：{probe_root}"})
            return view
        if not _is_client_layout(probe_root):
            view.update({"state": "not_installed",
                         "reason": (f"指定的目录不是 mihomo 客户端布局"
                                    f"（需要 conf/，且不能是服务端根）：{probe_root}")})
            return view
    else:
        probe_root, why = client_root()
        if not probe_root:
            view.update({"state": "not_installed", "reason": why})
            return view

    view["root"] = probe_root
    view["installed"] = True
    conf = conf_dir(probe_root)
    view["conf_dir"] = conf
    notes: list[str] = view["extra"]["notes"]

    # ③ 主配置：没有就没有结构可说，绝不凭 providers/ 目录反推
    cfg_path = ""
    cfg_rel = ""
    for cand, rel in _config_candidates(probe_root):
        if os.path.isfile(cand):
            cfg_path, cfg_rel = cand, rel
            break
    if not cfg_path:
        view.update({"state": "config_missing",
                     "reason": ("已找到 mihomo 客户端目录，但 conf/config.yaml 不存在"
                                "（还没在原生面板里应用过一次配置？）")})
        return view
    view["source"] = cfg_rel

    cfg_text, cfg_trunc, cfg_err = _read_text(cfg_path)
    if cfg_err:
        view.update({"state": "config_missing",
                     "reason": f"{cfg_rel} 读不了：{cfg_err}"})
        return view
    if cfg_trunc:
        notes.append(f"{cfg_rel} 超过 {MAX_FILE // (1024 * 1024)}MiB，只读了前一部分")

    parser = _MiniYaml(cfg_text)
    doc = parser.parse()
    partial_fields: list[str] = list(parser.unparsed)
    if not isinstance(doc, dict) or not doc:
        view.update({
            "state": "config_unparsed",
            "partial": bool(partial_fields),
            "partial_fields": partial_fields[:MAX_PARTIAL_FIELDS],
            "reason": (f"{cfg_rel} 里没有任何可识别的顶层键"
                       + (f"（{len(partial_fields)} 处无法解析）" if partial_fields else "")
                       + "；不会用空列表假装没有来源"),
        })
        return view

    declared_raw = doc.get("proxy-providers")
    groups_raw = doc.get("proxy-groups")
    if declared_raw is None and groups_raw is None:
        view.update({
            "state": "config_unparsed",
            "partial": bool(partial_fields),
            "partial_fields": partial_fields[:MAX_PARTIAL_FIELDS],
            "reason": (f"{cfg_rel} 里既没有 proxy-providers 也没有 proxy-groups，"
                       "不是本视图能展示的 mihomo 客户端结构"),
        })
        return view

    # ④ subscriptions.json：只用于把 provider 名映射成可读来源名
    ledger_path = os.path.join(probe_root, "subscriptions.json")
    ledger, ledger_err = _load_ledger(ledger_path)
    view["ledger"] = {"path": ledger_path, "present": os.path.isfile(ledger_path),
                      "error": ledger_err, "entries": len(ledger)}
    if ledger_err == "missing":
        notes.append("subscriptions.json 不存在：provider 可读名/来源类型缺省（不影响结构）")
    elif ledger_err:
        notes.append(f"subscriptions.json 读不了：{ledger_err}")

    # ⑤ provider 声明
    declared: dict[str, dict] = {}
    if declared_raw is not None and not isinstance(declared_raw, dict):
        partial_fields.append("proxy-providers: 不是映射")
        declared_raw = None
    for name, entry in (declared_raw or {}).items():
        pname = str(name).strip()
        if not pname:
            continue
        if not isinstance(entry, dict):
            partial_fields.append(f"proxy-providers.{pname}: 不是映射")
            entry = {}
        declared[pname] = entry

    providers_dir = os.path.join(conf, "providers")
    files: dict[str, str] = {}
    try:
        names = sorted(os.listdir(providers_dir))
    except OSError:
        names = []
    for fn in names:
        if not fn.endswith((".yaml", ".yml")):
            continue
        stem = fn.rsplit(".", 1)[0]
        files[stem] = os.path.join(providers_dir, fn)

    providers: list[dict] = []
    node_names: set[str] = set()
    node_total = 0
    provider_nodes: dict[str, int] = {}
    for pname, entry in declared.items():
        declared_path = str(entry.get("path") or "").strip()
        abs_path = ""
        if declared_path:
            rel = declared_path[2:] if declared_path.startswith("./") else declared_path
            abs_path = (rel if os.path.isabs(rel)
                        else os.path.normpath(os.path.join(conf, rel)))
        file_present = bool(abs_path) and os.path.isfile(abs_path)
        readable = bool(abs_path) and _inside(probe_root, abs_path)
        info = {"node_count": 0, "known": False, "format": "", "names": [],
                "unparsed": [], "error": "", "truncated": False, "size": 0}
        if not abs_path:
            info["format"] = "no-path"
        elif not readable:
            info["format"] = "outside-root"
        elif file_present:
            info = _provider_file_info(abs_path)
        else:
            info["format"] = "missing"
        if info["unparsed"]:
            partial_fields.extend(f"providers/{pname}.yaml {u}"
                                  for u in info["unparsed"])
        known = bool(info["known"])
        provider_nodes[pname] = int(info["node_count"]) if known else 0
        if known:
            node_total += provider_nodes[pname]
        for nm in info["names"]:
            node_names.add(nm)
        kind = str(entry.get("type") or "").strip() or (
            "file" if file_present else "")
        has_url = bool(str(entry.get("url") or "").strip())
        # `type: http` 的本地 path 只是缓存：内核自己会去拉，文件暂时不在属正常。
        file_expected = not (kind == "http" and has_url)
        rec = ledger.get(pname) or {}
        providers.append({
            "name": pname,
            "type": kind,
            "path": declared_path,
            "path_abs": abs_path,
            "file_present": file_present,
            "file_expected": file_expected,
            "path_readable": readable,
            "node_count": provider_nodes[pname],
            "node_count_known": known,
            "node_format": info["format"] or "unknown",
            "node_names_sample": info["names"][:20],
            "health_check": _health_check(entry.get("health-check")),
            "interval": _int(entry.get("interval")),
            "url_host": _url_host(str(entry.get("url") or "")),
            "source_name": str(rec.get("name") or "")[:80],
            "source_kind": str(rec.get("kind") or "")[:32],
            "imported_at": rec.get("imported_at"),
            "matched_by_group": [],
            "declared": True,
        })

    # ⑥ 策略组
    groups: list[dict] = []
    if groups_raw is not None and not isinstance(groups_raw, list):
        partial_fields.append("proxy-groups: 不是列表")
        groups_raw = None
    config_proxies = doc.get("proxies")
    proxy_names: set[str] = set()
    for item in (config_proxies if isinstance(config_proxies, list) else []):
        if isinstance(item, dict) and item.get("name"):
            proxy_names.add(str(item["name"]))
        elif isinstance(item, str) and item.strip():
            proxy_names.add(item.strip())
    group_names: set[str] = set()
    raw_groups: list[dict] = []
    for idx, rec in enumerate(groups_raw or []):
        if not isinstance(rec, dict):
            partial_fields.append(f"proxy-groups[{idx}]: 不是映射")
            continue
        gname = str(rec.get("name") or "").strip()
        if not gname:
            partial_fields.append(f"proxy-groups[{idx}]: 缺少 name")
            continue
        group_names.add(gname)
        raw_groups.append(rec)

    used_providers: dict[str, list[str]] = {p["name"]: [] for p in providers}
    # 声明了但本地文件该在却不在的 provider（内核会加载 0 个节点）
    broken_provider = {p["name"]: bool(p["file_expected"] and not p["file_present"])
                       for p in providers}
    missing_groups: list[dict] = []
    for rec in raw_groups:
        gname = str(rec.get("name") or "").strip()
        use = _as_list(rec.get("use"))
        proxies = _as_list(rec.get("proxies"))
        resolved_nodes: list[str] = []
        resolved_groups: list[str] = []
        resolved_builtins: list[str] = []
        missing_proxies: list[str] = []
        missing_providers: list[str] = []
        missing_provider_files: list[str] = []
        for p in use:
            if p in declared:
                used_providers[p].append(gname)
                if broken_provider.get(p):
                    missing_provider_files.append(p)
            else:
                missing_providers.append(p)
        seen: set[str] = set()
        for item in proxies:
            key = item.lower()
            if key in {b.lower() for b in BUILTIN_PROXIES}:
                if item not in resolved_builtins:
                    resolved_builtins.append(item)
                continue
            if item in group_names:
                if item not in resolved_groups:
                    resolved_groups.append(item)
                continue
            if item in proxy_names or item in node_names:
                if item not in resolved_nodes:
                    resolved_nodes.append(item)
                continue
            if item in seen:
                continue
            seen.add(item)
            missing_proxies.append(item)
        nodes_from_use = sum(provider_nodes.get(p, 0) for p in use if p in declared)
        member_count = (nodes_from_use + len(resolved_nodes) + len(resolved_groups)
                        + len(resolved_builtins))
        if missing_providers or missing_proxies or missing_provider_files:
            missing_groups.append({"group": gname,
                                   "missing_providers": missing_providers,
                                   "missing_proxies": missing_proxies,
                                   "missing_provider_files": missing_provider_files})
        groups.append({
            "name": gname,
            "type": str(rec.get("type") or "").strip(),
            "use": use,
            "proxies": proxies,
            "selected": None,       # 需要内核 API 才能读到，不伪造
            "selected_known": False,
            "node_count": nodes_from_use + len(resolved_nodes),
            "member_count": member_count,
            "use_count": len(use),
            "proxies_count": len(proxies),
            "resolved": {"nodes": resolved_nodes, "groups": resolved_groups,
                         "builtins": resolved_builtins},
            "missing": {"providers": missing_providers,
                        "proxies": missing_proxies,
                        "provider_files": missing_provider_files},
            "health_url": str(rec.get("url") or "")[:200],
            "interval": _int(rec.get("interval")),
        })

    for p in providers:
        p["matched_by_group"] = used_providers.get(p["name"], [])

    # ⑦ 孤儿：文件在但没声明 / 声明了但没被任何组用
    undeclared_files = []
    for stem, path in files.items():
        if stem in declared:
            continue
        info = _provider_file_info(path)
        undeclared_files.append({"name": stem, "path": path,
                                 "node_count": info["node_count"] if info["known"] else 0,
                                 "node_count_known": bool(info["known"]),
                                 "node_format": info["format"]})
        if info["unparsed"]:
            partial_fields.extend(f"providers/{stem}.yaml {u}" for u in info["unparsed"])

    view["providers"] = providers
    view["groups"] = groups
    view["orphans"] = {
        "providers_not_used": [p["name"] for p in providers
                               if not p["matched_by_group"]],
        "groups_with_missing_provider": missing_groups,
        "provider_files_not_declared": undeclared_files,
    }
    view["counts"] = {"node_total": node_total,
                      "providers": len(providers),
                      "groups": len(groups),
                      "provider_files": len(files)}
    view["extra"]["providers_declared"] = len(declared)
    view["available"] = True
    view["state"] = "ok" if (providers or groups) else "empty"

    if partial_fields:
        view["partial"] = True
        view["partial_fields"] = partial_fields[:MAX_PARTIAL_FIELDS]
        view["extra"]["partial_total"] = len(partial_fields)
        head = "、".join(partial_fields[:3])
        view["reason"] = (f"{cfg_rel} / providers 里有 {len(partial_fields)} 处无法解析"
                          f"（已跳过，字段：{head}"
                          + ("…" if len(partial_fields) > 3 else "") + "）")
    elif not (providers or groups):
        view["reason"] = f"{cfg_rel} 里没有声明任何 provider 或策略组"
    return view


def summarize(view: dict) -> str:
    """一句话人话摘要（日志 / 审计用）。"""
    if not view.get("available"):
        return f"mihomo 结构不可用：{view.get('reason') or view.get('state')}"
    c = view.get("counts") or {}
    return (f"{c.get('providers', 0)} 个 provider / {c.get('groups', 0)} 个策略组 / "
            f"{c.get('node_total', 0)} 个节点"
            + ("（部分解析）" if view.get("partial") else ""))


__all__ = ["KERNEL", "CLIENT_ROOTS", "ENV_KEY", "client_root", "conf_dir",
           "collect", "summarize"]
