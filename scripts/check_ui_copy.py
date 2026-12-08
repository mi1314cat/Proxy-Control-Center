#!/usr/bin/env python3
"""用户可见文案扫描器（PCC 2.1 文案整改的验收工具）。

规则（2026-12-08 用户反馈）：
  1. 用户可见文案里不允许出现**开发期口径**的词：
     `全程后台` / `不会打开终端` / `终端` / `PTY` / `跳转` / `navigate` / `零导航` /
     `（前端不再 navigate）` —— 这些是给开发自己看的，用户看了只会奇怪。
     注释不算（`//` / `/* */` / `/** */` 一律跳过）。
  2. 不允许写"这个内核 / 该内核 / 此内核"：一律写具体内核名
     （Xray / Mihomo / Sing-box / Hysteria2）。

实现方式：把源码里"可能被渲染出来"的文本取出来再看 —— 字符串字面量
（'…' / "…" / `…`）与 JSX 文本节点（`>` 与 `<` 之间的中文）。
不是完整的 TS 解析器，但对"漏一个词"这件事够用；误报比漏报好。

用法：
    python3 scripts/check_ui_copy.py            # 扫 web/src，违规即非 0 退出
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


def main(argv: list[str]) -> int:
    roots = [os.path.join(ROOT, "web", "src")]
    as_json = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            as_json = True
        elif a == "--roots":
            i += 1
            roots = [os.path.join(ROOT, x) for x in argv[i].split(",")]
        i += 1
    report = scan(roots)
    total = sum(len(v) for v in report.values())
    if as_json:
        print(json.dumps({"total": total, "files": report}, ensure_ascii=False, indent=2))
    else:
        for path, hits in report.items():
            print(f"--- {path}")
            for h in hits:
                print(f"    [{h['kind']}] {h['word']}: {h['text']}")
        print(f"\n合计 {total} 条违规，涉及 {len(report)} 个文件")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
