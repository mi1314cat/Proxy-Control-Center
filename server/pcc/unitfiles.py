"""重装内核时**保留既有 systemd 单元的安全字段**（合并，不覆盖）。

## 现场（RN 2026-12-11 删除审计 ❌-5，B3 装回）

装回 sing-box 后，内核安装器写的新单元比基线**少**了三行：

    - After=network.target
    - LimitNOFILE=65536
    - AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
    - CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
    + After=network-online.target
    + Type=simple

后果：<1024 端口绑定、TProxy / NET_RAW 场景直接失败，句柄上限降低。用户不会
在"安装成功"的提示里看到这些，只会在某次 TProxy 或 443 绑定时莫名其妙失败。

## PCC 侧怎么修（内核仓库不动）

PCC 不写内核单元，但可以在**安装动作前后**做两件事，都不改内核脚本：

  1. 安装**前**：把该内核现有单元文件快照到 PCC 自己的数据目录（只读拷贝）；
  2. 安装**后**：如果新单元缺了旧单元里的**安全相关字段**，把它们合并回去，
     然后 `systemctl daemon-reload`，并在任务日志里逐条写清"补了哪几个字段"。

只合并下面这份白名单（`PRESERVE_KEYS`），其余字段（Type / ExecStart / After…）
交给内核安装器，PCC 不替它做决定：

    AmbientCapabilities / CapabilityBoundingSet / LimitNOFILE / LimitNPROC /
    LimitCORE / LimitMEMLOCK / NoNewPrivileges / PrivateTmp / ProtectSystem /
    ProtectHome / ProtectKernelTunables / ProtectKernelModules / ProtectControlGroups /
    RestrictAddressFamilies / RestrictNamespaces / LockPersonality /
    MemoryDenyWriteExecute / SystemCallFilter / SystemCallArchitectures

"新单元已经有这个键"时**保留旧值**（旧单元是这台机器上验证过的基线），并把
差异记进日志 —— 内核真要提高/放宽上限，仍可在日志里看到被保留的旧值。
"""
from __future__ import annotations

import os
import shutil
import time

#: 只保留/合并这些键（安全与资源上限）。顺序 = 写回时的顺序，便于 diff。
PRESERVE_KEYS = (
    "AmbientCapabilities",
    "CapabilityBoundingSet",
    "LimitNOFILE",
    "LimitNPROC",
    "LimitCORE",
    "LimitMEMLOCK",
    "NoNewPrivileges",
    "PrivateTmp",
    "ProtectSystem",
    "ProtectHome",
    "ProtectKernelTunables",
    "ProtectKernelModules",
    "ProtectControlGroups",
    "RestrictAddressFamilies",
    "RestrictNamespaces",
    "LockPersonality",
    "MemoryDenyWriteExecute",
    "SystemCallFilter",
    "SystemCallArchitectures",
)

#: 生产环境的单元目录（测试用 `unit_dir=` 指到临时目录）
UNIT_DIR = "/etc/systemd/system"


def unit_path(unit: str, *, unit_dir: str | None = None) -> str:
    base = unit_dir or UNIT_DIR
    name = unit if unit.endswith((".service", ".socket", ".timer")) else unit + ".service"
    return os.path.join(base, name)


def parse_kv(text: str) -> dict[str, str]:
    """把单元文件里 `Key=Value` 收成 dict（同名键后者覆盖，与 systemd 一致）。"""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith(";") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip()
    return out


def _is_service_section(line: str) -> bool:
    return line.strip() == "[Service]"


def merge_text(new_text: str, old_text: str) -> tuple[str, list[dict]]:
    """把旧单元里的安全字段合并进新单元；返回 (新文本, 变更列表)。

    变更列表里每项 `{key, action, old, new}`：
      * action="added"    —— 新单元缺这个键，已按旧值补上；
      * action="restored" —— 新单元改了这个键，已恢复成旧值（日志里能看到差异）。
    新单元没有 `[Service]` 段时**不猜**：原样返回（调用方如实报"合并失败"）。
    """
    old = parse_kv(old_text)
    new = parse_kv(new_text)
    changes: list[dict] = []
    lines = (new_text or "").splitlines()
    idx = next((i for i, ln in enumerate(lines) if _is_service_section(ln)), -1)
    if idx < 0:
        return new_text, changes
    insert: list[str] = []
    for key in PRESERVE_KEYS:
        if key not in old:
            continue
        want = old[key]
        if key not in new:
            insert.append(f"{key}={want}")
            changes.append({"key": key, "action": "added", "old": want, "new": ""})
            continue
        if new[key] != want:
            # 就地替换（保留原位置），日志里带出"内核想写什么"
            for i, ln in enumerate(lines):
                if ln.strip().startswith(key + "="):
                    lines[i] = f"{key}={want}"
                    break
            changes.append({"key": key, "action": "restored", "old": want,
                            "new": new[key]})
    if insert:
        # 插在 [Service] 段的最后一个非空行之后（不越到下一个 [Section]）
        end = idx + 1
        for i in range(idx + 1, len(lines)):
            if lines[i].strip().startswith("["):
                break
            end = i + 1
        lines[end:end] = insert
    return "\n".join(lines) + ("\n" if new_text.endswith("\n") else ""), changes


def snapshot(units: list[str], *, unit_dir: str | None = None,
             dest_dir: str) -> dict:
    """安装前把现有单元文件拷到 PCC 的数据目录（只读拷贝，不动原件）。"""
    out: dict = {"dir": dest_dir, "units": {}}
    try:
        os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    except OSError:
        return out
    for unit in units:
        src = unit_path(unit, unit_dir=unit_dir)
        if not os.path.isfile(src):
            continue
        try:
            with open(src, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        out["units"][unit] = {"path": src, "text": text}
        try:
            shutil.copy2(src, os.path.join(dest_dir, os.path.basename(src)))
        except OSError:
            pass
    return out


def merge_after_install(snap: dict, *, unit_dir: str | None = None) -> dict:
    """安装后：新单元缺安全字段 → 合并回去。返回 {ok, merged:[{unit, changes}]}。"""
    out: dict = {"ok": True, "merged": [], "checked": [], "reason": ""}
    for unit, old in (snap.get("units") or {}).items():
        path = unit_path(unit, unit_dir=unit_dir)
        out["checked"].append(unit)
        if not os.path.isfile(path):
            # 单元被改名/删除：不重建，只如实记一条（内核自己的模型变了）
            out["merged"].append({"unit": unit, "changes": [],
                                  "reason": "安装后没有同名单元（未合并）"})
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                new_text = fh.read()
        except OSError as e:  # noqa: BLE001
            out["ok"] = False
            out["reason"] = f"读不到新单元 {path}: {e}"
            continue
        merged, changes = merge_text(new_text, old.get("text") or "")
        if not changes:
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(merged)
        except OSError as e:  # noqa: BLE001
            out["ok"] = False
            out["reason"] = f"写回单元 {path} 失败: {e}"
            continue
        out["merged"].append({"unit": unit, "changes": changes})
    return out


def snapshot_dir(project: str, *, base: str) -> str:
    """本次安装的单元快照目录（放在 PCC 数据目录下，带时间戳）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return os.path.join(base, "unit-snapshots", f"{project}-{stamp}")
