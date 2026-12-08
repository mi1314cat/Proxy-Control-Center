#!/usr/bin/env python3
"""常驻小字体检（PCC 2.1「信息密度」整改的量化口径）。

"常驻小字"的定义（可量化、可复查）：
  * 一段**解释性**文案 —— 至少 12 个汉字，或带句号/分号的多句 —— 且
  * 出现在这些位置之一：`<div className="… text-faint">`、`text-[10.5px]`、
    `text-[11px]`、`text-[11.5px]` 的小字容器，或 `hint=` 属性里；
  * 不算"小字"的：KV 数据读数、表格单元、状态徽标、标题、按钮文案。

目标：每个页面/区块 ≤2 条常驻小字，其余收进标题旁的「?」（`<Help>`）。

用法：
    python3 scripts/check_ui_density.py            # 全部
    python3 scripts/check_ui_density.py --top 10   # 只看最密的 10 个文件
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"node_modules", "dist", ".git", "__pycache__"}
SCAN_EXT = (".tsx",)

#: 小字容器（class 里出现这些之一）
SMALL_CLASS = re.compile(r"text-faint|text-\[10\.5px\]|text-\[11px\]|text-\[11\.5px\]")
#: hint 属性
HINT_ATTR = re.compile(r'\bhint="([^"]{12,})"|hint=\{"([^"]{12,})"\}')
#: 解释性文案：至少 12 个汉字，或含中文句末标点
ZH = re.compile(r"[\u4e00-\u9fff]")
EXPLAIN = re.compile(r"[\u4e00-\u9fff][^<>]{11,}[。；！]?")


def _prose(text: str) -> bool:
    zh = len(ZH.findall(text))
    return zh >= 12 or (zh >= 6 and re.search(r"[。；]", text) is not None)


def scan_file(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return {"hints": 0, "small": 0, "samples": []}
    hints = 0
    small = 0
    samples: list[str] = []
    for i, line in enumerate(lines, 1):
        st = line.strip()
        if st.startswith("//") or st.startswith("*") or st.startswith("/*"):
            continue
        m = HINT_ATTR.search(line)
        if m:
            text = m.group(1) or m.group(2) or ""
            if _prose(text):
                hints += 1
                samples.append(f"{i}: hint · {text[:70]}")
        if SMALL_CLASS.search(line):
            # 同一行的可见中文（class 之后的部分）
            tail = line
            idx = SMALL_CLASS.search(line).end()
            tail = line[idx:]
            text = re.sub(r"[<>{}`]", " ", tail)
            if _prose(text):
                small += 1
                samples.append(f"{i}: small · {text.strip()[:70]}")
    return {"hints": hints, "small": small, "samples": samples}


def walk(roots: list[str]) -> list[str]:
    files: list[str] = []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                if name.endswith(SCAN_EXT):
                    files.append(os.path.join(dirpath, name))
    return sorted(files)


def main(argv: list[str]) -> int:
    top = 0
    if "--top" in argv:
        top = int(argv[argv.index("--top") + 1])
    rows = []
    for path in walk([os.path.join(ROOT, "web", "src")]):
        r = scan_file(path)
        if r["hints"] or r["small"]:
            rows.append((os.path.relpath(path, ROOT), r))
    rows.sort(key=lambda x: -(x[1]["hints"] + x[1]["small"]))
    if top:
        rows = rows[:top]
    total = 0
    for rel, r in rows:
        n = r["hints"] + r["small"]
        total += n
        print(f"{n:>4}  {rel}  （hint {r['hints']} / 小字 {r['small']}）")
        for s in r["samples"][:6]:
            print(f"        {s}")
    print(f"\n合计常驻小字 {total} 条 / {len(rows)} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
