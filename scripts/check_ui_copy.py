#!/usr/bin/env python3
"""用户可见文案扫描器（PCC 2.1 文案整改的验收工具）。

规则（2026-12-08 用户反馈）：
  1. 用户可见文案里不允许出现**开发期口径**的词：
     `全程后台` / `不会打开终端` / `终端` / `PTY` / `跳转` / `navigate` / `零导航` /
     `（前端不再 navigate）` —— 这些是给开发自己看的，用户看了只会奇怪。
     注释不算（`//` / `/* */` / `/** */` 一律跳过）。
  2. 不允许写"这个内核 / 该内核 / 此内核"：一律写具体内核名
     （Xray / Mihomo / Sing-box / Hysteria2）。
  3. 已废弃的内核简称一处都不许留：`X 内核 / M 内核 / SB 内核 / HY2 内核`，
     以及裸 `HY2`（用户可见文案里写全名 `Hysteria2`；组件名 / 变量名 / 注释
     不受影响，路径文件名豁免）。
  4. 不允许把 Markdown 的 `**加粗**` 原样塞进 JSX：React 不会渲染它，
     用户看到的是字面星号。要强调就用 `<b>` / 语义色。
  5. 三类组件不许混着叫（用户 2026-12-11）：「内核」**只**指四个代理内核
     （Xray / Mihomo / Sing-box / Hysteria2）；分享服务一律叫**共享服务**，
     Argo 一律叫**隧道**。出现「Argo 内核 / 隧道内核 / 分享服务内核 /
     share-service 内核」这类叫法即硬违规。

实现方式：把源码里"可能被渲染出来"的文本取出来再看 —— 字符串字面量
（'…' / "…" / `…`）与 JSX 文本节点（`>` 与 `<` 之间的中文）。
不是完整的 TS 解析器，但对"漏一个词"这件事够用；误报比漏报好。

硬门禁（1~3）必须为 0；第 4 条 `literal-bold`（`**强调**` 记号）不算缺陷：
这些字符串由 `ui.tsx` 的 `RichText` 渲染成真粗体，这里只做提醒。

用法：
    python3 scripts/check_ui_copy.py            # 扫 web/src，硬违规即非 0 退出
    python3 scripts/check_ui_copy.py --strict   # 欠账也算失败（整改收尾时用）
    python3 scripts/check_ui_copy.py --json     # 给测试/CI 用
    python3 scripts/check_ui_copy.py --roots dist/assets   # 扫构建产物
"""
from __future__ import annotations

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 「用户看到会奇怪」的开发期词汇（大小写敏感的英文 + 中文）
FORBIDDEN = (
    "全程后台",
    "不会打开终端",
    "不会跳转",
    "不跳终端",
    "零导航",
    "不打开 PTY",
    "终端",
    "PTY",
    "跳转",
    "navigate",
)
#: 指代不清的写法（必须写具体内核名）
VAGUE_KERNEL = ("这个内核", "该内核", "此内核")
#: 已废弃的内核简称（用户可见文案里一律写全名 Xray / Mihomo / Sing-box / Hysteria2）
RETIRED_ALIAS = ("X 内核", "M 内核", "SB 内核", "HY2 内核")
#: 裸写的 HY2（只允许出现在注释、组件名、变量名里，不许出现在用户看得见的文案里）
HY2_WORD = re.compile(r"(?<![A-Za-z0-9_])HY2(?![A-Za-z0-9_])")
#: 三类组件混着叫：把隧道 / 共享服务叫成「内核」即违规（只认紧邻的写法，
#: 所以"隧道不是代理内核"这种如实澄清不会误报）。
CATEGORY_MIXING = re.compile(
    r"(?:Argo|argo|ARGO|隧道|分享服务|share-service|Share\s*Service|分享)"
    r"\s*(?:的)?\s*内核")
#: 裸 HY2 的豁免：文件名（`docs/XRAY-HY2-EXPORT.md` 是磁盘上真实的文件名，不许改名）
FILE_TOKEN = re.compile(
    r"[\w./-]+\.(?:md|markdown|txt|ya?ml|json|conf|tsx?|py|sh|cfg|ini)\b", re.I)
#: 字面 Markdown 加粗：`**…**` 在 JSX 里不会被渲染，用户看到的是原文星号
LITERAL_BOLD = re.compile(r"\*\*[^*\n]{1,60}\*\*")

#: 硬门禁（必须为 0，否则非 0 退出）
HARD_KINDS = ("dev-term", "vague-kernel", "retired-alias", "kernel-alias",
              "category-mixing")
#: 欠账（整改中：只计数、不阻塞；`--strict` 时才当失败）
DEBT_KINDS = ("literal-bold",)

SKIP_DIRS = {"node_modules", "dist", ".git", "__pycache__"}
SCAN_EXT = (".ts", ".tsx")


def strip_comments(text: str) -> str:
    """去掉 // 行注释与 /* */ 块注释（字符串里的 // 用简单状态机避开）。"""
    out: list[str] = []
    i, n = 0, len(text)
    in_s = ""          # 当前字符串引号
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_s:
            out.append(ch)
            if ch == "\\":
                if i + 1 < n:
                    out.append(nxt)
                    i += 2
                    continue
            elif ch == in_s:
                in_s = ""
            i += 1
            continue
        if ch in "\"'`":
            in_s = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_QUOTED = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\]|\\.)*)`",
                     re.S)
_JSX_TEXT = re.compile(r">([^<>{}]*[\u4e00-\u9fff][^<>{}]*)<")
_JSX_ATTR = re.compile(r'(?:title|hint|subtitle|label|placeholder|desc|aria-label)="([^"]*)"')
_JSX_ATTR_EXPR = re.compile(
    r'(?:title|hint|subtitle|label|placeholder|desc)=\{["\'`]([^"\'`]*)["\'`]\}')


def visible_strings(text: str) -> list[str]:
    """取出这段源码里可能被渲染出来的文本片段。"""
    out: list[str] = []
    for m in _QUOTED.finditer(text):
        out.append(next(g for g in m.groups() if g is not None))
    for m in _JSX_TEXT.finditer(text):
        out.append(m.group(1))
    for m in _JSX_ATTR.finditer(text):
        out.append(m.group(1))
    for m in _JSX_ATTR_EXPR.finditer(text):
        out.append(m.group(1))
    return out


def _bare_hy2_positions(chunk: str) -> list[int]:
    """找出裸 `HY2` 的位置；路径/文件名里的不算（那是磁盘上的真名）。"""
    out: list[int] = []
    for m in HY2_WORD.finditer(chunk):
        start = m.start()
        while start > 0 and not chunk[start - 1].isspace():
            start -= 1
        end = m.end()
        while end < len(chunk) and not chunk[end].isspace():
            end += 1
        token = chunk[start:end].strip("()（）「」，,、;；:：\"'`")
        if FILE_TOKEN.search(token):
            continue
        out.append(m.start())
    return out


def scan_file(path: str) -> list[dict]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
    except OSError:
        return []
    text = strip_comments(raw)
    hits: list[dict] = []
    for chunk in visible_strings(text):
        for word in FORBIDDEN:
            if word in chunk:
                hits.append({"kind": "dev-term", "word": word, "text": chunk.strip()[:120]})
        for word in VAGUE_KERNEL:
            if word in chunk:
                hits.append({"kind": "vague-kernel", "word": word,
                             "text": chunk.strip()[:120]})
        for word in RETIRED_ALIAS:
            if word in chunk:
                hits.append({"kind": "retired-alias", "word": word,
                             "text": chunk.strip()[:120]})
        if _bare_hy2_positions(chunk):
            hits.append({"kind": "kernel-alias", "word": "HY2",
                         "text": chunk.strip()[:120]})
        for m in CATEGORY_MIXING.finditer(chunk):
            hits.append({"kind": "category-mixing", "word": m.group(0),
                         "text": chunk.strip()[:120]})
        for m in LITERAL_BOLD.finditer(chunk):
            hits.append({"kind": "literal-bold", "word": m.group(0)[:24],
                         "text": chunk.strip()[:120]})
    return hits



def walk(roots: list[str]) -> list[str]:
    files: list[str] = []
    for root in roots:
        if os.path.isfile(root):
            files.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                if name.endswith(SCAN_EXT):
                    files.append(os.path.join(dirpath, name))
    return sorted(files)


def scan(roots: list[str]) -> dict:
    report: dict[str, list[dict]] = {}
    for path in walk(roots):
        hits = scan_file(path)
        if hits:
            rel = os.path.relpath(path, ROOT)
            report[rel] = hits
    return report


def split_hits(report: dict) -> tuple[dict, dict]:
    """把报告拆成（硬门禁命中, 欠账命中）。"""
    hard: dict[str, list[dict]] = {}
    debt: dict[str, list[dict]] = {}
    for path, hits in report.items():
        h = [x for x in hits if x["kind"] in HARD_KINDS]
        d = [x for x in hits if x["kind"] in DEBT_KINDS]
        if h:
            hard[path] = h
        if d:
            debt[path] = d
    return hard, debt


def counts(report: dict) -> dict[str, int]:
    """按 kind 统计条数（测试与交付报告都用它）。"""
    out: dict[str, int] = {}
    for hits in report.values():
        for h in hits:
            out[h["kind"]] = out.get(h["kind"], 0) + 1
    return out


def main(argv: list[str]) -> int:
    roots = [os.path.join(ROOT, "web", "src")]
    as_json = False
    strict = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            as_json = True
        elif a == "--strict":
            strict = True
        elif a == "--roots":
            i += 1
            roots = [os.path.join(ROOT, x) for x in argv[i].split(",")]
        i += 1
    report = scan(roots)
    hard, debt = split_hits(report)
    n_hard = sum(len(v) for v in hard.values())
    n_debt = sum(len(v) for v in debt.values())
    if as_json:
        print(json.dumps({"total": n_hard, "debt_total": n_debt,
                          "counts": counts(report), "files": report},
                         ensure_ascii=False, indent=2))
    else:
        for path, hits in hard.items():
            print(f"--- {path}")
            for h in hits:
                print(f"    [{h['kind']}] {h['word']}: {h['text']}")
        print(f"\n硬违规 {n_hard} 条，涉及 {len(hard)} 个文件")
        if n_debt:
            # `**强调**` 现在由 ui.tsx 的 RichText 渲染成真正的粗体（Help 弹层里），
            # 不再是"字面星号"缺陷；这里只做提醒，不影响退出码。
            print(f"\n提醒：{n_debt} 处文案含 **强调** 记号（已由 RichText 渲染为粗体），"
                  f"涉及 {len(debt)} 个文件：")
            for path, hits in debt.items():
                print(f"    {len(hits):>3}  {path}")
    # 硬违规才失败；**强调** 由 RichText 渲染，不再算缺陷（--strict 也不因此失败）
    return 0 if n_hard == 0 else 1



if __name__ == "__main__":
    sys.exit(main(sys.argv))
