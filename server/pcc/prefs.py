"""轻量偏好存储：站点标题、品牌、外观主题、用户头像。

复用已有的 ``settings`` 表（key/value），**不新增表、不改 schema**。

外观模型（Task 1）：
  * 主色 = 预设色板（palette）或自定义 hex；色板落成一组 CSS 变量替换，
    ``--accent`` / ``--accent-soft`` / ``--accent-ink``，浅色与深色各一套。
  * 主题模式 = light / dark / system（默认 light，与历史观感一致）。
  * 品牌名 = ``site.title``（沿用既有键，不新造第二套配置体系），
    副标题 = ``site.subtitle``；清空品牌名回退默认。
  * Logo 落盘到数据目录 ``branding/``，``settings`` 里只记文件名/大小/MIME，
    绝不把二进制写进库或仓库。
  * **伪装（Task 4）**：默认品牌/副标题/登录页文案一律中性，未登录可见的地方
    不出现"代理/节点/内核/订阅"这类词；三套预设可一键替换（``MASK_PRESETS``）。
    只影响"未登录可见"的品牌文案，管理页内部的业务术语保持原样。
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.parse

from .config import CONFIG

SITE_TITLE = "site.title"
SITE_SUBTITLE = "site.subtitle"
PUBLIC_URL = "site.public_url"

#: 伪装预设：一套预设 = 品牌名 + 副标题 + 登录页那一句中性文案。
#: 所有取值都中性，不含任何能反推出"这是干什么用的"的词。
#:   neutral —— 默认：像普通内部管理后台
#:   ops     —— 运维平台口径（内部系统里最常见的一种命名）
#:   blank   —— 极简：只留品牌名，副标题与登录页说明都留空
MASK_PRESETS: dict[str, dict] = {
    "neutral": {
        "label": "内部后台",
        "hint": "最像普通内部系统的默认口径",
        "brand": "Console",
        "tagline": "内部管理后台",
        "login_hint": "请使用分配给你的账号登录",
    },
    "ops": {
        "label": "运维平台",
        "hint": "运维/巡检口径，适合本来就有一套内部系统的环境",
        "brand": "Ops Console",
        "tagline": "运维平台",
        "login_hint": "请使用运维账号登录",
    },
    "blank": {
        "label": "极简无文案",
        "hint": "只留品牌名，不写任何说明",
        "brand": "Console",
        "tagline": "",
        "login_hint": "",
    },
}
DEFAULT_MASK = "neutral"

DEFAULT_TITLE = MASK_PRESETS[DEFAULT_MASK]["brand"]
DEFAULT_SUBTITLE = MASK_PRESETS[DEFAULT_MASK]["tagline"]
DEFAULT_LOGIN_HINT = MASK_PRESETS[DEFAULT_MASK]["login_hint"]

#: 旧版默认文案（2.1 及之前的品牌名/副标题）。**它们只出现在这张迁移表里**，
#: 不会被渲染：读取时映射成中性默认值，用户重新保存一次即可改回自己的名字。
_LEGACY_TITLE = "Proxy Control Center"
_LEGACY_SUBTITLE = "统一代理基础设施"

#: 旧默认 → 中性默认。**只在读取时映射**（不写库）：
#: 老装机里存着的老默认值会被当成"没配过"，升级后登录页不会再挂出暴露词。
_LEGACY_NEUTRALIZE = {
    _LEGACY_TITLE: DEFAULT_TITLE,
    _LEGACY_SUBTITLE: DEFAULT_SUBTITLE,
}

#: 未登录可见文案里**不允许**出现的词。回归测试用同一份清单，避免两套标准。
#: 只约束"未登录可见"的品牌文案；管理页内部的术语不受影响。
EXPOSED_TERMS = (
    "proxy", "代理", "节点", "内核", "订阅", "control center", "翻墙",
    "机场", "vpn", "clash", "xray", "sing-box", "mihomo", "hysteria",
)


def exposed_terms_in(*texts: str | None) -> list[str]:
    """返回命中的暴露词（按 ``EXPOSED_TERMS`` 顺序）。测试与自检共用。"""
    blob = " ".join(t for t in texts if t).lower()
    return [t for t in EXPOSED_TERMS if t.lower() in blob]


def _neutralized(value: str) -> str:
    """把历史默认文案换成中性默认值；其它值原样返回。"""
    return _LEGACY_NEUTRALIZE.get((value or "").strip(), value)

#: 允许的头像：预设色块 + emoji/首字母（不落图片文件，避免存储与安全问题）
AVATAR_PRESETS = (
    "accent", "ok", "warn", "info", "danger", "violet", "slate",
)
_AVATAR_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")


# ---------------------------------------------------------------- 外观与品牌
APPEARANCE_PRIMARY = "appearance.primary"
APPEARANCE_HEX = "appearance.primary_hex"
APPEARANCE_MODE = "appearance.mode"
APPEARANCE_AMBIENT = "appearance.login_ambient"
APPEARANCE_LOGO = "appearance.logo"
#: 伪装预设 id / 登录页角色开关 / 登录页文案（留空 = 用预设那一句）
APPEARANCE_MASK = "appearance.mask_preset"
APPEARANCE_MASCOT = "appearance.login_mascot"
APPEARANCE_LOGIN_HINT = "appearance.login_hint"

MODES = ("light", "dark", "system")
DEFAULT_MODE = "light"
DEFAULT_PRIMARY = "indigo"

#: WCAG AA 正文阈值；低于它给出「文字可能看不清」的提示
CONTRAST_MIN = 4.5
#: 低于这个阈值直接拒绝保存（不是审美问题，是根本读不出来）
CONTRAST_HARD_MIN = 2.0
DEFAULT_LOGO_MAX = 200 * 1024

#: 预设色板。取 Tailwind 语义色名，每项 = 浅色/深色两套 CSS 变量替换。
#: （light / dark 都是 accent / accent-soft / accent-ink 三段）
PALETTES: dict[str, dict] = {
    "indigo": {
        "label": "靛蓝",
        "light": ("#4f46e5", "#eef2ff", "#4338ca"),
        "dark": ("#818cf8", "#1e2038", "#a5b4fc"),
    },
    "emerald": {
        "label": "翡翠绿",
        "light": ("#059669", "#ecfdf5", "#047857"),
        "dark": ("#34d399", "#0c2a22", "#6ee7b7"),
    },
    "rose": {
        "label": "玫瑰红",
        "light": ("#e11d48", "#fff1f2", "#be123c"),
        "dark": ("#fb7185", "#2c151c", "#fda4af"),
    },
    "amber": {
        "label": "琥珀",
        "light": ("#d97706", "#fffbeb", "#b45309"),
        "dark": ("#fbbf24", "#2c230f", "#fcd34d"),
    },
    "violet": {
        "label": "紫罗兰",
        "light": ("#7c3aed", "#f5f3ff", "#6d28d9"),
        "dark": ("#a78bfa", "#241d3d", "#c4b5fd"),
    },
    "cyan": {
        "label": "青",
        "light": ("#0891b2", "#ecfeff", "#0e7490"),
        "dark": ("#22d3ee", "#0d2830", "#67e8f9"),
    },
    "slate": {
        "label": "石板灰",
        "light": ("#475569", "#f1f5f9", "#334155"),
        "dark": ("#94a3b8", "#1b2029", "#cbd5e1"),
    },
}

#: 各模式下的画布底色（与 index.css 的 --bg 保持一致），对比度校验用
_BG = {"light": (246, 247, 249), "dark": (12, 14, 18)}

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def get_setting(db, key: str, default: str = "") -> str:
    row = db.q1("SELECT value FROM settings WHERE key=?", (key,))
    if row is None or row["value"] is None:
        return default
    return str(row["value"])


def set_setting(db, key: str, value: str) -> None:
    if db.q1("SELECT 1 FROM settings WHERE key=?", (key,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (value, key))
    else:
        db.insert("settings", {"key": key, "value": value})


def site_info(db) -> dict:
    return {
        "title": (_neutralized(get_setting(db, SITE_TITLE, DEFAULT_TITLE))
                  or DEFAULT_TITLE),
        "subtitle": (_neutralized(get_setting(db, SITE_SUBTITLE, DEFAULT_SUBTITLE))
                     or ""),
        "public_url": get_setting(db, PUBLIC_URL, ""),
        "appearance": appearance_info(db),
    }


def save_site_info(db, *, title: str | None = None,
                   subtitle: str | None = None,
                   public_url: str | None = None) -> dict:
    if title is not None:
        t = title.strip()[:64]
        if not t:
            t = DEFAULT_TITLE
        set_setting(db, SITE_TITLE, t)
    if subtitle is not None:
        set_setting(db, SITE_SUBTITLE, subtitle.strip()[:96])
    if public_url is not None:
        set_setting(db, PUBLIC_URL, public_url.strip().rstrip("/")[:200])
    return site_info(db)


# ------------------------------------------------------------------ 颜色工具
def parse_hex(value: str) -> tuple[int, int, int] | None:
    """``#abc`` / ``abc`` / ``#aabbcc`` → ``(r, g, b)``；非法返回 ``None``。"""
    m = _HEX_RE.match((value or "").strip())
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def to_hex(rgb) -> str:
    r, g, b = (max(0, min(255, int(round(float(v))))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def rgb_triple(rgb) -> str:
    """CSS 变量用的 ``r g b`` 三元组（和 index.css 的写法一致）。"""
    r, g, b = (max(0, min(255, int(round(float(v))))) for v in rgb)
    return f"{r} {g} {b}"


def _lin(c: float) -> float:
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rel_luminance(rgb) -> float:
    r, g, b = (_lin(float(v)) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a, b) -> float:
    la, lb = rel_luminance(a), rel_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _mix(a, b, t: float) -> tuple:
    """``t=0`` 取 a，``t=1`` 取 b。"""
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def _nudge(rgb, mode: str, steps: int) -> tuple:
    """朝可读方向微调：浅色下压暗、深色下提亮。"""
    out = rgb
    for _ in range(max(0, steps)):
        out = (_mix(out, (0, 0, 0), 0.08) if mode == "light"
               else _mix(out, (255, 255, 255), 0.08))
    return tuple(out)


def suggest_primary(hex_value: str, modes: tuple[str, ...]) -> str | None:
    """给出一个同色系、对目标背景可达 4.5:1 的建议主色。"""
    rgb = parse_hex(hex_value)
    if rgb is None:
        return None
    candidates = [rgb]
    for step in range(1, 41):
        candidates.append(_nudge(rgb, "light", step))
        candidates.append(_nudge(rgb, "dark", step))
    for cand in candidates:
        if all(contrast_ratio(cand, _BG[m]) >= CONTRAST_MIN for m in modes):
            return to_hex(cand)
    return None


def contrast_report(hex_value: str, mode: str) -> dict:
    """对比度校验结果。

    ``ratio`` = 主色与当前模式画布底色的对比度（主色当文字/图标用时是否可读）；
    ``on_primary_white`` = 白字压在主色上（``.btn-primary``）的对比度。
    """
    rgb = parse_hex(hex_value)
    if rgb is None:
        return {"ok": False, "ratio": 0.0, "on_primary_white": 0.0,
                "warning": "主色格式不合法（需要 #rgb 或 #rrggbb）", "suggestion": None}
    modes = ("light", "dark") if mode == "system" else (mode,)
    ratio = min(contrast_ratio(rgb, _BG[m]) for m in modes)
    on_white = contrast_ratio(rgb, (255, 255, 255))
    ok = ratio >= CONTRAST_MIN
    warning = None
    if not ok:
        warning = (f"主色与背景的对比度只有 {ratio:.1f}:1（低于 {CONTRAST_MIN}:1），"
                   "文字可能看不清")
    return {
        "ok": ok,
        "ratio": ratio,
        "on_primary_white": on_white,
        "warning": warning,
        "suggestion": None if ok else suggest_primary(hex_value, modes),
    }


def _mode_vars(accent_hex: str, soft_hex: str, ink_hex: str) -> dict:
    return {
        "--accent": rgb_triple(parse_hex(accent_hex) or (0, 0, 0)),
        "--accent-soft": rgb_triple(parse_hex(soft_hex) or (0, 0, 0)),
        "--accent-ink": rgb_triple(parse_hex(ink_hex) or (0, 0, 0)),
        "--pcc-primary": to_hex(parse_hex(accent_hex) or (0, 0, 0)),
    }


def palette_vars(palette: dict) -> dict:
    return {
        "light": _mode_vars(*palette["light"]),
        "dark": _mode_vars(*palette["dark"]),
    }


def custom_vars(rgb) -> dict:
    """自定义主色 → 两套变量（soft/ink 由主色派生，保持和内置色板同样的层级）。"""
    soft_l = _mix(rgb, (255, 255, 255), 0.92)
    ink_l = _nudge(rgb, "light", 3)
    accent_d = _mix(rgb, (255, 255, 255), 0.22)
    soft_d = _mix(rgb, (0, 0, 0), 0.84)
    ink_d = _mix(rgb, (255, 255, 255), 0.42)
    return {
        "light": _mode_vars(to_hex(rgb), to_hex(soft_l), to_hex(ink_l)),
        "dark": _mode_vars(to_hex(accent_d), to_hex(soft_d), to_hex(ink_d)),
    }


# ------------------------------------------------------------------ 外观读写
def _logo_meta(db) -> dict | None:
    raw = get_setting(db, APPEARANCE_LOGO, "")
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict) or not doc.get("file"):
        return None
    return {"file": str(doc.get("file")), "size": int(doc.get("size") or 0),
            "mime": str(doc.get("mime") or "image/png")}


def appearance_info(db, *, with_palettes: bool = False) -> dict:
    primary = get_setting(db, APPEARANCE_PRIMARY, "") or DEFAULT_PRIMARY
    custom_hex = get_setting(db, APPEARANCE_HEX, "")
    if parse_hex(custom_hex) is None:
        custom_hex = ""
    if primary != "custom" and primary not in PALETTES:
        primary = DEFAULT_PRIMARY

    mode = get_setting(db, APPEARANCE_MODE, "") or DEFAULT_MODE
    if mode not in MODES:
        mode = DEFAULT_MODE

    if primary == "custom" and custom_hex:
        rgb = parse_hex(custom_hex) or (0, 0, 0)
        vars_ = custom_vars(rgb)
        hex_value = to_hex(rgb)
    else:
        if primary == "custom":       # 自定义但没值 → 回落到默认色板
            primary = DEFAULT_PRIMARY
        palette = PALETTES.get(primary) or PALETTES[DEFAULT_PRIMARY]
        vars_ = palette_vars(palette)
        hex_value = palette["light"][0]

    ambient = get_setting(db, APPEARANCE_AMBIENT, "") != "0"
    mascot = get_setting(db, APPEARANCE_MASCOT, "") != "0"
    logo = _logo_meta(db)

    mask = (get_setting(db, APPEARANCE_MASK, "") or DEFAULT_MASK).strip().lower()
    if mask not in MASK_PRESETS:
        mask = DEFAULT_MASK
    preset = MASK_PRESETS[mask]
    # 登录页文案：存了就用存的；留空 = 回落到预设那一句（blank 预设本身就是空）
    hint_custom = get_setting(db, APPEARANCE_LOGIN_HINT, "").strip()
    hint = hint_custom or preset["login_hint"]

    info = {
        "primary": primary,
        "primary_hex": hex_value,
        "mode": mode,
        "brand": (_neutralized(get_setting(db, SITE_TITLE, DEFAULT_TITLE))
                  or DEFAULT_TITLE),
        "tagline": (_neutralized(get_setting(db, SITE_SUBTITLE, DEFAULT_SUBTITLE))
                    or ""),
        "login_ambient": ambient,
        # Task 4：伪装预设 / 登录页角色开关 / 登录页中性文案
        "mask_preset": mask,
        "login_mascot": mascot,
        "login_hint": hint.strip()[:96],
        # 后台输入框回显用：用户自己写的那一行（留空 = 用预设，所以这里是空串）
        "login_hint_custom": hint_custom[:96],
        "logo_url": f"/api/site/logo?file={logo['file']}" if logo else None,
        "logo": logo,
        "vars": vars_,
        "contrast": contrast_report(hex_value, mode),
    }
    if with_palettes:
        info["palettes"] = [
            {"id": pid, "label": p["label"], "hex": p["light"][0],
             "dark_hex": p["dark"][0]}
            for pid, p in PALETTES.items()
        ]
        info["mask_presets"] = [
            {"id": mid, "label": p["label"], "hint": p["hint"],
             "brand": p["brand"], "tagline": p["tagline"],
             "login_hint": p["login_hint"]}
            for mid, p in MASK_PRESETS.items()
        ]
    return info


def save_appearance(db, *, primary: str | None = None, primary_hex: str | None = None,
                    mode: str | None = None, brand: str | None = None,
                    tagline: str | None = None,
                    login_ambient: bool | None = None,
                    mask_preset: str | None = None,
                    login_mascot: bool | None = None,
                    login_hint: str | None = None) -> dict:
    """写外观。返回 ``{"appearance": ..., "warning": str|None}``。

    规则：
      * 主色预设必须是 ``PALETTES`` 里的名字；``custom`` 必须带合法 hex。
      * 自定义主色对比度 < ``CONTRAST_HARD_MIN`` → 抛 400（附建议值，可读性问题）；
        ``CONTRAST_MIN`` .. ``CONTRAST_HARD_MIN`` 之间 → 保存 + 返回 warning。
      * 品牌名清空 → 回退 ``DEFAULT_TITLE``。
      * ``mask_preset`` 会**一键替换**品牌名/副标题/登录页文案；同一次请求里
        显式给了 ``brand`` / ``tagline`` / ``login_hint`` 的以显式值为准（仍可手改）。
    """
    from .util import bad_request

    warning = None

    # ---- 第一步：把所有输入校验完（任何一项不合法都不落库） ----------------
    # 注意：校验必须在写库之前。否则对比度被拒时，"primary=custom" 已经写进
    # 去了，前端的"失败回滚"就回不干净（实测踩到）。
    if mode is not None:
        mode = str(mode).strip().lower()
        if mode not in MODES:
            raise bad_request(f"未知主题模式: {mode}（只支持 {' / '.join(MODES)}）")

    if mask_preset is not None:
        mask_preset = str(mask_preset).strip().lower()
        if mask_preset not in MASK_PRESETS:
            raise bad_request(
                f"未知伪装预设: {mask_preset}"
                f"（只支持 {' / '.join(MASK_PRESETS)}）")

    if primary is not None:
        primary = str(primary).strip().lower()
        if primary not in PALETTES and primary != "custom":
            raise bad_request(f"未知主色: {primary}")
    if primary_hex is not None:
        raw = str(primary_hex).strip()
        if not raw:
            primary_hex = ""
        elif parse_hex(raw) is None:
            raise bad_request("自定义主色必须是 #rgb 或 #rrggbb")
        else:
            primary_hex = to_hex(parse_hex(raw) or (0, 0, 0))

    # 只改 hex 时默认切到自定义；只挑预设时保留旧 hex，方便切回
    if primary is None and primary_hex:
        primary = "custom"
    if primary == "custom" and not primary_hex:
        primary_hex = get_setting(db, APPEARANCE_HEX, "")
        if parse_hex(primary_hex) is None:
            raise bad_request("自定义主色必须是 #rgb 或 #rrggbb")

    effective_mode = mode if mode is not None else (
        get_setting(db, APPEARANCE_MODE, "") or DEFAULT_MODE)
    if effective_mode not in MODES:
        effective_mode = DEFAULT_MODE

    if primary == "custom":
        report = contrast_report(primary_hex, effective_mode)
        suggestion = report.get("suggestion")
        hint = f"，建议改用 {suggestion}" if suggestion else ""
        if report["ratio"] < CONTRAST_HARD_MIN:
            raise bad_request(
                f"主色对比度仅 {report['ratio']:.1f}:1，几乎无法辨认{hint}")
        if not report["ok"]:
            warning = f"{report['warning']}{hint}"

    # ---- 第二步：全部校验通过后才落库 --------------------------------------
    if mode is not None:
        set_setting(db, APPEARANCE_MODE, mode)
    if login_ambient is not None:
        set_setting(db, APPEARANCE_AMBIENT, "1" if login_ambient else "0")
    if login_mascot is not None:
        set_setting(db, APPEARANCE_MASCOT, "1" if login_mascot else "0")
    # 预设先落：同请求里显式给的 brand/tagline/login_hint 后落，覆盖预设（仍可手改）
    if mask_preset is not None:
        chosen = MASK_PRESETS[mask_preset]
        set_setting(db, APPEARANCE_MASK, mask_preset)
        if brand is None:
            set_setting(db, SITE_TITLE, chosen["brand"])
        if tagline is None:
            set_setting(db, SITE_SUBTITLE, chosen["tagline"])
        if login_hint is None:
            set_setting(db, APPEARANCE_LOGIN_HINT, chosen["login_hint"])
    if primary is not None:
        set_setting(db, APPEARANCE_PRIMARY, primary)
    if primary_hex is not None:
        set_setting(db, APPEARANCE_HEX, primary_hex)
    if brand is not None:
        set_setting(db, SITE_TITLE, _neutralized(str(brand).strip()[:64]) or DEFAULT_TITLE)
    if tagline is not None:
        set_setting(db, SITE_SUBTITLE, _neutralized(str(tagline).strip()[:96]))
    if login_hint is not None:
        set_setting(db, APPEARANCE_LOGIN_HINT, str(login_hint).strip()[:96])

    return {"appearance": appearance_info(db, with_palettes=True), "warning": warning}


# ------------------------------------------------------------------ Logo
def _logo_dir() -> str:
    path = os.path.join(CONFIG.data_dir, "branding")
    os.makedirs(path, exist_ok=True)
    return path


def logo_file_path(db) -> str | None:
    meta = _logo_meta(db)
    if not meta:
        return None
    # 只认白名单文件名，避免库里的值被改成路径穿越
    if not re.match(r"^logo\.(png|svg)$", meta["file"]):
        return None
    path = os.path.join(CONFIG.data_dir, "branding", meta["file"])
    return path if os.path.isfile(path) else None


#: SVG 里一律不接受的东西（脚本/外链/实体展开）——logo 只当静态矢量图用
_SVG_DENY = re.compile(
    r"(<\s*script|<\s*foreignObject|<!ENTITY|<!DOCTYPE|javascript:|"
    r"on[a-z]+\s*=|xlink:href|\bhref\s*=|\bsrc\s*=|url\(\s*['\"]?https?:)",
    re.IGNORECASE)


def valid_image(data: bytes) -> tuple[str, str] | None:
    """校验并返回 ``(扩展名, MIME)``；不合法返回 ``None``。

    只接受 PNG / SVG：PNG 看魔数，SVG 必须是纯文本矢量（拒绝脚本与外链）。
    """
    if not data:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ("png", "image/png")
    if len(data) > DEFAULT_LOGO_MAX:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    stripped = text.lstrip("\ufeff \t\r\n")
    if not (stripped.startswith("<svg") or stripped.startswith("<?xml")):
        return None
    if "<svg" not in stripped.lower():
        return None
    if _SVG_DENY.search(stripped):
        return None
    return ("svg", "image/svg+xml")


def save_logo(db, data: bytes) -> dict:
    from .util import bad_request

    if len(data) > DEFAULT_LOGO_MAX:
        raise bad_request(f"Logo 不能超过 {DEFAULT_LOGO_MAX // 1024}KB")
    kind = valid_image(data)
    if kind is None:
        raise bad_request("只支持 PNG 或 SVG（SVG 内不允许脚本/外链）")
    ext, mime = kind
    name = f"logo.{ext}"
    with open(os.path.join(_logo_dir(), name), "wb") as fh:
        fh.write(data)
    meta = {"file": name, "size": len(data), "mime": mime}
    set_setting(db, APPEARANCE_LOGO, json.dumps(meta))
    return meta


def clear_logo(db) -> None:
    meta = _logo_meta(db)
    if meta:
        try:
            os.remove(os.path.join(CONFIG.data_dir, "branding", meta["file"]))
        except OSError:
            pass
    set_setting(db, APPEARANCE_LOGO, "")


def decode_logo_payload(body: dict) -> bytes:
    """接受 ``{"data": "data:image/png;base64,..."}`` 或裸 base64。"""
    from .util import bad_request

    raw = body.get("data") or body.get("base64") or ""
    if not isinstance(raw, str) or not raw.strip():
        raise bad_request("缺少 logo 数据（data: base64）")
    payload = raw.strip()
    if payload.startswith("data:"):
        _, _, payload = payload.partition(",")
    try:
        return base64.b64decode(payload, validate=True)
    except Exception:
        raise bad_request("logo 数据不是合法的 base64")


# ------------------------------------------------------------------ HTML 注入
def appearance_style(db) -> str:
    """首屏注入用：把当前外观落成 ``:root`` CSS 变量。

    之所以在服务端注入而不是等 JS：CSP 里 ``script-src 'self'`` 不允许内联脚本，
    等 bundle 起来再改变量会有一帧可见闪色；行内 ``<style>`` 是允许的。
    """
    info = appearance_info(db)
    mode = info["mode"]
    root_vars = dict(info["vars"]["dark" if mode == "dark" else "light"])
    body = "".join(f"{k}:{v};" for k, v in root_vars.items())
    return (f'<style id="pcc-appearance">:root{{{body}}}'
            "html.pcc-mode-dark{color-scheme:dark}</style>")


def inject_appearance_html(db, html: str) -> str:
    """把外观变量、品牌名、favicon、主题类注入 index.html（首屏无闪色）。"""
    info = appearance_info(db)
    style = appearance_style(db)
    brand = _escape_html(info["brand"] or DEFAULT_TITLE)
    out = html
    if "</head>" in out:
        out = out.replace("</head>", style + _head_meta(info, brand) + "</head>", 1)
    else:
        out = style + out
    # 浏览器标签用品牌名（登录页/未登录状态也正确，不用等 JS）
    out = re.sub(r"<title>.*?</title>", f"<title>{brand}</title>", out,
                 count=1, flags=re.S)
    if info["mode"] == "dark":
        out = re.sub(r"<html([^>]*)>", r'<html\1 class="dark pcc-mode-dark">',
                     out, count=1)
    return out


#: 中性几何标记：圆角方块 + 一个同心圆。不画任何业务符号（不改就不误导）。
_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="{hex}"/>'
    '<circle cx="16" cy="16" r="7.4" fill="none" stroke="#ffffff"'
    ' stroke-width="2.4" opacity="0.92"/>'
    '<circle cx="16" cy="16" r="2.1" fill="#ffffff"/></svg>'
)


def favicon_data_uri(hex_value: str) -> str:
    """主色 + 中性几何图形 → ``data:`` 内联 SVG favicon（无外链、无第三方素材）。"""
    # hex 只可能来自 ``to_hex``（#rrggbb），整体再 percent-encode 一遍即可安全进 href
    svg = _FAVICON_SVG.format(hex=hex_value or "#4f46e5")
    return "data:image/svg+xml," + urllib.parse.quote(svg, safe="")


def _head_meta(info: dict, brand: str) -> str:
    """``</head>`` 前追加的静态元信息：favicon + 中性 description。

    都是"未登录可见"的东西，所以文案只用品牌名/副标题，不写任何功能说明。
    """
    parts = []
    icon = favicon_data_uri(info.get("primary_hex") or "#4f46e5")
    parts.append(f'<link rel="icon" type="image/svg+xml" href="{icon}">')
    desc = info.get("tagline") or brand
    parts.append(f'<meta name="description" content="{_escape_html(desc)}">')
    return "".join(parts)


def _escape_html(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


# --------------------------------------------------------------------------- 用户头像
def _avatar_key(user_id: int) -> str:
    return f"user.avatar.{user_id}"


def user_avatar(db, user_id: int) -> dict:
    raw = get_setting(db, _avatar_key(user_id), "")
    if not raw:
        return {"preset": "accent", "text": ""}
    try:
        doc = json.loads(raw)
        preset = str(doc.get("preset") or "accent")
        text = str(doc.get("text") or "")[:4]
    except ValueError:
        preset, text = "accent", ""
    if preset not in AVATAR_PRESETS:
        preset = "accent"
    return {"preset": preset, "text": text}


def set_user_avatar(db, user_id: int, preset: str, text: str = "") -> dict:
    preset = preset if preset in AVATAR_PRESETS else "accent"
    text = (text or "").strip()[:4]
    set_setting(db, _avatar_key(user_id),
                json.dumps({"preset": preset, "text": text}, ensure_ascii=False))
    return {"preset": preset, "text": text}


def valid_username(name: str) -> bool:
    return bool(_USERNAME_RE.match(name or ""))
