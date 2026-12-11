"""公共分享服务（proxy-share-service）的幂等自检 / 自修。

## 现场（RN 2026-12-11 删除审计 ❌-4）

装回 sing-box 时它的安装器**顺手重装**了公共分享服务：单元文件写了，但
`/etc/proxy-share-service/` 整目录不存在（unit 的 `EnvironmentFile=` 指向它）→

    systemctl status proxy-share-service
    → activating (auto-restart) (Result: resources)
    journalctl -u proxy-share-service
    → "Failed to load environment files: No such file or directory"
    → "Failed to spawn 'start' task: No such file or directory"

于是 xray / mihomo / sing-box 三方的分享链接全部失效，而且界面上**没有任何提示**
（安装任务报的是 sing-box 成功）。

## PCC 侧修法

安装动作结束后对分享服务做一次**幂等**检查（`ensure`）：

  1. 单元不在 → `installed=False`，什么都不做（这台机器没装分享服务）；
  2. 单元在 → 补齐运行必需的三样（**只在缺失时创建，绝不覆盖已有值**）：
     `/etc/proxy-share-service/` 目录、`env`（SHARE_PORT / SHARE_DATA_DIR /
     SHARE_ADMIN_TOKEN_FILE）、`admin.token`（随机 24 字节 hex，0600）；
  3. `daemon-reload` → 没在跑就 `start` → 轮询 `is-active`（几秒）；
  4. 仍然不 active → `ok=False` + journal 原文尾部，由安装任务如实告警
     （不许"装完了"然后后台崩溃循环）。

**幂等边界**（为什么必须这样）：已有 `admin.token` 是用户所有分享链接的凭据，
重建它等于把全部链接换掉；已有 `env` 里可能有端口/数据目录的自定义值。所以
"存在就一字不改"，只补缺失项 —— 重装一百次也只会补齐，不会改值。
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import time

#: 生产路径（测试用参数覆盖，不碰真实系统）
ETC_DIR = "/etc/proxy-share-service"
UNIT = "proxy-share-service.service"
UNIT_DIR = "/etc/systemd/system"
DATA_DIR = "/var/lib/proxy-share-service"
DEFAULT_PORT = "9443"

#: 最小 env 内容：只写 `readers._env_file` / 服务自己读的三个键。
#: 不猜别的开关 —— 少写一个键最多用服务默认值，写错一个键会把用户的合法配置改坏。
ENV_TEMPLATE = """# proxy-share-service environment（PCC 在安装自检时补齐的最小可用值）
SHARE_PORT={port}
SHARE_DATA_DIR={data_dir}
SHARE_ADMIN_TOKEN_FILE={etc_dir}/admin.token
"""


def _systemctl(*args: str, timeout: float = 15.0) -> tuple[int, str]:
    argv = ["systemctl", *[a for a in args if a]]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace")
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except FileNotFoundError:
        return 127, "systemctl not found"
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _journal(unit: str, lines: int = 8) -> str:
    try:
        p = subprocess.run(["journalctl", "-u", unit, "-n", str(lines),
                            "--no-pager", "--output", "cat"],
                           capture_output=True, text=True, timeout=8,
                           stdin=subprocess.DEVNULL, errors="replace")
        return (p.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def paths(*, etc_dir: str = ETC_DIR, unit_dir: str = UNIT_DIR,
          data_dir: str = DATA_DIR) -> dict:
    return {"etc_dir": etc_dir, "unit_dir": unit_dir, "data_dir": data_dir,
            "env_file": os.path.join(etc_dir, "env"),
            "token_file": os.path.join(etc_dir, "admin.token"),
            "unit_file": os.path.join(unit_dir, UNIT)}


def status(*, etc_dir: str = ETC_DIR, unit_dir: str = UNIT_DIR) -> dict:
    """只读状态（不修任何东西）：单元在不在、三样运行文件在不在、是不是 active。"""
    p = paths(etc_dir=etc_dir, unit_dir=unit_dir)
    out = dict(p)
    out["unit_present"] = os.path.isfile(p["unit_file"])
    out["etc_present"] = os.path.isdir(etc_dir)
    out["env_present"] = os.path.isfile(p["env_file"])
    out["token_present"] = os.path.isfile(p["token_file"])
    out["active"] = None
    out["enabled"] = None
    if out["unit_present"]:
        code, text = _systemctl("is-active", UNIT)
        if code != 127:
            out["active"] = (text.strip() == "active")
        code, text = _systemctl("is-enabled", UNIT)
        if code != 127:
            out["enabled"] = (text.strip() == "enabled")
    out["healthy"] = bool(out["unit_present"] and out["env_present"]
                          and out["token_present"] and out["active"] is not False)
    return out


def ensure(log=None, *, etc_dir: str = ETC_DIR, unit_dir: str = UNIT_DIR,
           data_dir: str = DATA_DIR, port: str = DEFAULT_PORT,
           start: bool = True) -> dict:
    """幂等：单元在就补齐运行文件并把服务拉起来；不在就原样跳过。

    返回 `{ok, installed, actions[], detail, status}`。`ok=False` 表示**分享服务
    仍然不可用**（调用方必须告警，不能报"安装成功"了事）。
    """
    say = log or (lambda _line: None)
    p = paths(etc_dir=etc_dir, unit_dir=unit_dir, data_dir=data_dir)
    out: dict = {"ok": True, "installed": False, "actions": [], "detail": "",
                 "status": {}, "unit": UNIT}
    if not os.path.isfile(p["unit_file"]):
        out["status"] = status(etc_dir=etc_dir, unit_dir=unit_dir)
        say("分享服务：本机没有 " + UNIT + "（未安装，跳过自检）")
        return out
    out["installed"] = True
    # ---- ① 运行目录（unit 的 EnvironmentFile 指向它；不存在时服务起不来）
    if not os.path.isdir(etc_dir):
        try:
            os.makedirs(etc_dir, mode=0o755, exist_ok=True)
            out["actions"].append(f"创建 {etc_dir}")
            say(f"分享服务：补建 {etc_dir}（unit 的 EnvironmentFile 指向它）")
        except OSError as e:  # noqa: BLE001
            out["ok"] = False
            out["detail"] = f"无法创建 {etc_dir}: {e}"
    # ---- ② env（只在缺失时写；已有值一字不改）
    if not os.path.isfile(p["env_file"]):
        try:
            with open(p["env_file"], "w", encoding="utf-8") as fh:
                fh.write(ENV_TEMPLATE.format(port=port, data_dir=data_dir,
                                             etc_dir=etc_dir))
            os.chmod(p["env_file"], 0o600)
            out["actions"].append(f"写入 {p['env_file']}")
            say(f"分享服务：补齐 {p['env_file']}（SHARE_PORT={port}）")
        except OSError as e:  # noqa: BLE001
            out["ok"] = False
            out["detail"] = f"无法写 {p['env_file']}: {e}"
    # ---- ③ admin.token（只在缺失时生成；绝不轮换已有 token）
    if not os.path.isfile(p["token_file"]):
        try:
            with open(p["token_file"], "w", encoding="utf-8") as fh:
                fh.write(secrets.token_hex(24) + "\n")
            os.chmod(p["token_file"], 0o600)
            out["actions"].append(f"生成 {p['token_file']}（权限 0600）")
            say("分享服务：补齐 admin.token（新生成；已有分享链接不受影响，"
                "因为这里只处理缺失）")
        except OSError as e:  # noqa: BLE001
            out["ok"] = False
            out["detail"] = f"无法写 {p['token_file']}: {e}"
    # ---- ④ 数据目录（服务自己会建；先建好可避免首启失败）
    try:
        os.makedirs(data_dir, mode=0o750, exist_ok=True)
    except OSError:
        pass
    # ---- ⑤ 让 systemd 重新读单元 + 拉起
    if out["actions"]:
        code, text = _systemctl("daemon-reload")
        say(f"systemctl daemon-reload → rc={code}")
        if code not in (0, 127):
            out["detail"] = (out["detail"] + "；" if out["detail"] else "") + \
                f"daemon-reload 失败：{text[-200:]}"
    st = status(etc_dir=etc_dir, unit_dir=unit_dir)
    if start and st.get("active") is not True:
        code, text = _systemctl("start", UNIT, timeout=30)
        say(f"systemctl start {UNIT} → rc={code}")
        out["actions"].append(f"start {UNIT}")
        # 轮询 active（服务要读 env/token，给几秒）
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            st = status(etc_dir=etc_dir, unit_dir=unit_dir)
            if st.get("active"):
                break
            time.sleep(0.25)
    st = status(etc_dir=etc_dir, unit_dir=unit_dir)
    out["status"] = st
    if not st.get("env_present") or not st.get("token_present"):
        out["ok"] = False
        out["detail"] = (out["detail"] + "；" if out["detail"] else "") + (
            "运行文件仍缺失："
            + "、".join(x for x, ok in (("env", st.get("env_present")),
                                        ("admin.token", st.get("token_present")))
                        if not ok))
    if st.get("active") is False:
        tail = _journal(UNIT)
        out["ok"] = False
        out["detail"] = (out["detail"] + "；" if out["detail"] else "") + (
            f"{UNIT} 没有进入 active（当前 {st.get('active')}）"
            + (f"；journal：{tail[-600:]}" if tail else ""))
    if out["ok"]:
        say("分享服务：自检通过（" + ("运行中" if st.get("active") else "单元已就绪")
            + (f"；{len(out['actions'])} 处修补" if out["actions"] else "；无需修补")
            + "）")
    else:
        say("分享服务：自检**未通过** —— " + (out["detail"] or "原因未知"))
    return out


def summary_text(res: dict) -> str:
    """一句话结论（写进安装任务消息）。"""
    if not res.get("installed"):
        return "分享服务未安装（跳过）"
    if res.get("ok"):
        n = len(res.get("actions") or [])
        return ("分享服务自检通过" + (f"（补齐 {n} 处）" if n else ""))
    return "分享服务**未就绪**：" + str(res.get("detail") or "原因未知")
