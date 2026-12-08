#!/usr/bin/env python3
"""常驻小字体检（PCC 2.1「信息密度」整改的量化口径）。

"常驻小字"的定义（可量化、可复查）：
  * 一段**解释性**文案 —— 至少 12 个汉字，或带句号/分号的多句 —— 且
  * 出现在这些位置之一：`<div className="… text-faint">`、`text-[10.5px]`、
    `text-[11px]`、`text-[11.5px]` 的小字容器，或 `hint=` 属性里；
  * 不算"小字"的：KV 数据读数、表格单元、状态徽标、标题、按钮文案。

计数口径（2026-12 修正，见 `tests/test_ui_density.py`）：
  JSX 里说明性文字几乎从不与 `className` 同处一行，典型写法是

      <div className="mt-1 text-[11px] leading-relaxed text-faint">
        这里是一段十几二十个汉字的解释，用户一进页面就常驻看得见。
      </div>

  上一版只统计"class 与中文在同一行"的小字，于是这类写法**系统性漏数**
  （实测漏掉 3~6 倍）。现在把"紧跟 class 所在行之后、直到下一个元素开始前"
  的续行也计入，跨行最多看 `LOOKAHEAD` 行；同一段文字只计一次（被续行
  吞掉的行不会再自己计一遍），同一文件内重复文本也不重复计。

目标：每个页面/区块 ≤2 条常驻小字，其余收进标题旁的「?」（`<Help>`）。

用法：
    python3 scripts/check_ui_density.py            # 全部
    python3 scripts/check_ui_density.py --top 10   # 只看最密的 10 个文件
    python3 scripts/check_ui_density.py --json     # 给测试/CI 用
"""
from __future__ import annotations

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"node_modules", "dist", ".git", "__pycache__"}
SCAN_EXT = (".tsx",)

#: 小字容器（class 里出现这些之一）
SMALL_CLASS = re.compile(r"text-faint|text-\[10\.5px\]|text-\[11px\]|text-\[11\.5px\]")
#: hint 属性
#: 允许常驻的"关键告知"标记：装机时写一句"会断开当前连接"这种必须当场看见的提示，
#: 用一个属性标出来，就不算"解释性小字堆砌"（用户偏好 #5：关键信息必须主动告知）。
KEEP_ATTR = re.compile(r"data-keep\b")

HINT_ATTR = re.compile(r'\bhint="([^"]{12,})"|hint=\{"([^"]{12,})"\}')
#: 解释性文案：至少 12 个汉字，或含中文句末标点
ZH = re.compile(r"[\u4e00-\u9fff]")
#: 下一个元素开始（行首是开/闭标签）—— 续行看到这个就停
ELEM_START = re.compile(r"^\s*</?[A-Za-z]")
#: 跨行最多看几行（不许多看，免得把整段区块吞进来）
LOOKAHEAD = 3
#: JSX 注释 `{/* … */}` / `{// …}` —— 注释不是可见文案，同行长保持一致
JSX_COMMENT = re.compile(r"\{/\*.*?\*/\}|\{//[^\n]*\}", re.S)


def _prose(text: str) -> bool:
    zh = len(ZH.findall(text))
    return zh >= 12 or (zh >= 6 and re.search(r"[。；]", text) is not None)


def _drop_jsx_comments(text: str) -> str:
    """把 JSX 注释替换成等长空白（保留换行，行号不变）。"""
    return JSX_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _help_span(lines: list[str]) -> tuple[int, int]:
    """`Help` 组件自身实现的行区间（1 基，左闭右开）。

    弹窗里的文字点开才看得到，不属于"常驻小字"；否则把说明收进「?」反而
    会让密度数字变差，口径就自相矛盾了。
    """
    for i, line in enumerate(lines):
        if line.startswith("export function Help("):
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("export ") or lines[j].startswith("/* ---"):
                    return i + 1, j + 1
            return i + 1, len(lines) + 1
    return 0, 0


def _scrub(text: str) -> str:
    """把 JSX 语法噪音换成空格，只留下看得见的字。"""
    return re.sub(r"[<>{}`]", " ", text)


def _continuation(lines: list[str], start: int) -> tuple[str, list[int]]:
    """取 `start` 行（0 基）之后、下一个元素开始之前的续行文字。

    返回（拼好的文字, 被吞掉的行号列表[1 基]）。空行跳过但不中断
    （多行说明里常见空行），跨行总数也不超过 `LOOKAHEAD`。
    """
    buf: list[str] = []
    used: list[int] = []
    for j in range(start + 1, min(start + 1 + LOOKAHEAD, len(lines))):
        raw = lines[j]
        if not raw.strip():
            continue
        if ELEM_START.match(raw):
            break
        buf.append(_scrub(raw))
        used.append(j + 1)
    return " ".join(buf), used


def _kept(lines: list[str], lineno: int) -> bool:
    """这一处小字是不是"关键告知"。

    只认「同一个元素的起始行」：本行，或上一行且该行是尚未闭合的起始标签
    （``<div`` / ``className=...`` 这种），避免把上一个元素的标记算到下一个元素上。
    """
    idx = lineno - 1
    if 0 <= idx < len(lines) and KEEP_ATTR.search(lines[idx]):
        return True
    if idx - 1 >= 0 and KEEP_ATTR.search(lines[idx - 1]):
        prev = lines[idx - 1]
        if "</" not in prev:
            return True
    return False


def scan_file(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
    except OSError:
        return {"hints": 0, "small": 0, "samples": []}
    lines = _drop_jsx_comments(raw).splitlines()
    help_from, help_to = _help_span(lines)
    hints = 0
    small = 0
    kept = 0
    samples: list[str] = []
    seen: set[str] = set()      # 同一文件内同一段文字只计一次（不重复计数）
    consumed: set[int] = set()  # 已被上一段小字容器计入的续行（1 基）
    for i, line in enumerate(lines, 1):
        st = line.strip()
        if st.startswith("//") or st.startswith("*") or st.startswith("/*"):
            continue
        if help_from <= i < help_to:
            continue            # 「?」弹窗里的字点开才见，不算常驻小字
        m = HINT_ATTR.search(line)
        if m:
            text = m.group(1) or m.group(2) or ""
            if _prose(text) and text not in seen:
                seen.add(text)
                hints += 1
                samples.append(f"{i}: hint · {text[:70]}")
        mc = SMALL_CLASS.search(line)
        if mc is None or i in consumed:
            continue
        tail = _scrub(line[mc.end():])
        if _prose(tail):
            key = " ".join(tail.split())
            if key not in seen:
                seen.add(key)
                if _kept(lines, i):
                    kept += 1
                    samples.append(f"{i}: keep · {key[:70]}")
                else:
                    small += 1
                    samples.append(f"{i}: small · {key[:70]}")
            continue
        # 说明写在下一行（JSX 的常态）：跟着看最多 3 行
        extra, used = _continuation(lines, i - 1)
        combined = f"{tail} {extra}"
        if used and _prose(combined):
            key = " ".join(combined.split())
            if key not in seen:
                seen.add(key)
                consumed.update(used)
                if _kept(lines, i):
                    kept += 1
                    samples.append(f"{i}: keep · {key[:70]}")
                else:
                    small += 1
                    samples.append(f"{i}: small · {key[:70]}")
    return {"hints": hints, "small": small, "kept": kept, "samples": samples}


def walk(roots: list[str]) -> list[str]:
    files: list[str] = []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                if name.endswith(SCAN_EXT):
                    files.append(os.path.join(dirpath, name))
    return sorted(files)


def build_report(top: int = 0) -> dict:
    rows = []
    for path in walk([os.path.join(ROOT, "web", "src")]):
        r = scan_file(path)
        if r["hints"] or r["small"]:
            rows.append((os.path.relpath(path, ROOT), r))
    rows.sort(key=lambda x: -(x[1]["hints"] + x[1]["small"]))
    if top:
        rows = rows[:top]
    return {
        # hint= 已改为渲染成标题旁的「?」（点开才看），不再驻留占版面：
        # 它不计入"常驻小字"，单独报出来，避免把已经收好的也算成欠账。
        "total": sum(r["small"] for _, r in rows),
        "kept": sum(r.get("kept", 0) for _, r in rows),
        "hints_hidden": sum(r["hints"] for _, r in rows),
        "files": [
            {"path": rel, "hints": r["hints"], "small": r["small"],
             "kept": r.get("kept", 0), "samples": r["samples"][:6]}
            for rel, r in rows
        ],
    }


def main(argv: list[str]) -> int:
    top = 0
    if "--top" in argv:
        top = int(argv[argv.index("--top") + 1])
    # 每个文件最多列几条样例（整改时用 --samples 999 可以看全）
    n_samples = 6
    if "--samples" in argv:
        n_samples = int(argv[argv.index("--samples") + 1])
    report = build_report(top)
    for row in report["files"]:
        row["samples"] = row["samples"][:n_samples]
    if "--json" in argv:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    for row in report["files"]:
        n = row["small"]
        print(f"{n:>4}  {row['path']}  （小字 {row['small']} / 另有 hint {row['hints']} 已收进问号）")
        for s in row["samples"]:
            print(f"        {s}")
    print(f"\n解释性常驻小字 {report['total']} 条 / {len(report['files'])} 个文件"
          f"（欠账口径）；关键告知 {report['kept']} 条（data-keep，允许常驻）；"
          f"另有 {report['hints_hidden']} 条 hint 已收进问号。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
