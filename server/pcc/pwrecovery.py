"""终端可查的「最近一次设置的管理员密码」副本（root-only）。

背景（用户反馈）
----------------
用户到 SSH 终端要密码，菜单却只回一句「初始密码已不可查（initial-admin 已销毁）」。
但库里只存 scrypt 哈希，**改过密码之后谁都拿不回明文** —— 对忘了密码、又还没
到「重置」这一步的人来说，这是死胡同。终端里本机 root 本来就能读 shadow、
读进程内存、改二进制，因此"终端能看密码"不新增攻击面，只是便利性。

设计
----
* 文件：``<data_dir>/admin.recovery``，JSON 一行，权限 ``0600``，属主 root；
* 写入点：安装初始化、``proxyctl admin reset-password``、终端菜单改密、Web 改密
  —— 凡是"设置了新密码"的地方都覆盖写这一份（只记**最近一次**）；
* 内容：``{"username", "password", "source", "updated_at"}``；
* **绝不下发 Web/API/MCP**：本模块只被 CLI 与 AuthManager 调用，HTTP 层不引用；
* 可关闭：``settings`` 里的 ``admin.password_recovery``（默认开）。关掉即删除文件，
  之后不再写 —— 想恢复"谁都拿不回密码"的老行为就把这个开关关掉。

威胁模型见 ``docs/28-terminal-password-recovery.md``。
"""
from __future__ import annotations

import json
import os
import time

from .config import CONFIG

#: 数据目录下的文件名（不是 etc：数据库/状态都在 data_dir，卸载时一起走）
FILENAME = "admin.recovery"
#: ``settings`` 表的键：管理员密码恢复副本开关（默认开）
SETTING = "admin.password_recovery"
#: 记录来源。只允许这四个值，避免写入方随手塞自由文本。
SOURCES = ("install", "cli", "terminal", "web")
SOURCE_LABELS = {
    "install": "安装初始化",
    "cli": "命令行（proxyctl）",
    "terminal": "终端菜单",
    "web": "Web 面板",
}


def path() -> str:
    """恢复副本的绝对路径（跟着 ``data_dir`` 走，测试可整体重定向）。"""
    return os.path.join(CONFIG.data_dir, FILENAME)


def enabled(db) -> bool:
    """开关是否开着（默认开）。值缺失 / 空 / 无法解析都按"开"处理。

    默认开是有意为之：功能的本意就是"终端一定能看到密码"。只有显式写了
    ``0/false/off/no`` 才算关。
    """
    from . import prefs
    raw = (prefs.get_setting(db, SETTING, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in ("0", "false", "off", "no")


def set_enabled(db, on: bool) -> bool:
    """打开/关闭恢复副本。关闭时**立刻删除**已有文件。返回"本次是否删掉了文件"。"""
    from . import prefs
    prefs.set_setting(db, SETTING, "1" if on else "0")
    if on:
        return False
    return forget()


def forget() -> bool:
    """删除恢复副本。返回 True = 之前确实有一份，现在没了。"""
    p = path()
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def record(db, username: str, password: str, source: str = "cli") -> bool:
    """把「最近一次设置的密码」写到 root-only 副本。返回是否落盘。

    失败（只读目录、磁盘满…）**不抛异常**：改密本身必须成功，记录只是便利。
    """
    if not username or not password:
        return False
    if not enabled(db):
        # 开关关着：顺手把历史残留清掉（有人直接改库关开关时也能兜住）。
        forget()
        return False
    if source not in SOURCES:
        source = "cli"
    data = {
        "username": str(username),
        "password": str(password),
        "source": source,
        "updated_at": time.time(),
    }
    p = path()
    tmp = p + ".tmp"
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        # O_CREAT 的 mode 会被 umask 削，但 0600 没有组/其他位，削不着；仍显式 chmod
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        try:
            if os.geteuid() == 0:
                os.chown(tmp, 0, 0)
        except (AttributeError, OSError):
            pass
        os.replace(tmp, p)
        os.chmod(p, 0o600)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def load() -> dict | None:
    """读恢复副本。文件不存在 / 内容坏了 → None（调用方按"没有"处理）。"""
    p = path()
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("password"):
        return None
    return data


def describe() -> dict:
    """给 CLI 用的只读视图：文件在不在 + 解析结果（不读也能描述）。"""
    p = path()
    info = {"exists": os.path.isfile(p), "path": p, "data": load()}
    try:
        st = os.stat(p)
        info["mode"] = st.st_mode & 0o777
        info["uid"] = st.st_uid
    except OSError:
        info["mode"] = None
        info["uid"] = None
    return info
