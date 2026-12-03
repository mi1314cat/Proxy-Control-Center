"""轻量偏好存储：站点标题、用户头像等。

复用已有的 ``settings`` 表（key/value），**不新增表、不改 schema**。
"""
from __future__ import annotations

import json
import re

SITE_TITLE = "site.title"
SITE_SUBTITLE = "site.subtitle"
PUBLIC_URL = "site.public_url"
DEFAULT_TITLE = "Proxy Control Center"
DEFAULT_SUBTITLE = "统一代理基础设施"

#: 允许的头像：预设色块 + emoji/首字母（不落图片文件，避免存储与安全问题）
AVATAR_PRESETS = (
    "accent", "ok", "warn", "info", "danger", "violet", "slate",
)
_AVATAR_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")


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
        "title": get_setting(db, SITE_TITLE, DEFAULT_TITLE) or DEFAULT_TITLE,
        "subtitle": get_setting(db, SITE_SUBTITLE, DEFAULT_SUBTITLE) or "",
        "public_url": get_setting(db, PUBLIC_URL, ""),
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
