"""重装内核后**自动恢复节点配置**（从 PCC 卸载前的备份包）。

## 现场（RN 2026-12-11 删除审计 B3，P0-4）

卸载 sing-box 时 PCC 自己打了 `/root/pcc-uninstall-backup-<ts>/sing-box-server.tar.gz`
（配置 / 证书 / 节点片段都在里面）。装回后：

    新装 = 空配置（只有 00-direct.json / 00-log.json）→ 15 个节点不回来
    → 用户得自己 `tar -xzf` 再手动重启

PCC 明明有备份、也知道落点，却没做这一步。

## 现在的行为

安装动作成功后，`restore_missing()` 找**该内核该角色最近一份**卸载备份：

  1. 没有备份 → 什么都不做（不制造"是否恢复"的弹窗噪音）；
  2. 有备份 → 解到临时目录，**只补缺失的文件**：
     * 目标不存在 → 整棵搬过去；
     * 目标已存在 → 只补目标里没有的文件（新装的基线配置一个字都不覆盖）；
  3. 统计恢复了多少个"节点配置片段"（排除 `00-*` / `config.yaml` 这类基线），
     把数字 + 备份路径写进安装任务日志（要求里"自动恢复并记日志"的那条）。

安全边界：只恢复 `MANIFEST.json items` 里列过的路径（就是当初从安装目录里
打包的那些），解包目标固定在临时目录、文件级拷贝时拒绝 `..`，不执行包里任何
脚本。恢复失败只告警，不影响"安装成功"的结论。
"""
from __future__ import annotations

import json
import os
import shutil
import tarfile
import tempfile

#: 卸载备份根目录（与 `uninstall.BACKUP_ROOT` 同一处，这里只读）
BACKUP_ROOT = "/root"
BACKUP_PREFIX = "pcc-uninstall-backup-"

#: 基线配置文件（不算"节点"）：各内核首次安装自己生成的空配置。
BASELINE_NAMES = {"00-base.json", "00-direct.json", "00-log.json",
                  "config.yaml", "config.yml", "config.json"}
NODE_EXTS = (".json", ".yaml", ".yml")

#: 只自动恢复"最近"的备份：uninstall→reinstall 这种真实流程里备份就在几分钟前；
#: 几个月前的旧备份不该在用户主动重装时被悄悄搬回来（可在备份页手动恢复）。
#: 可用 `PCC_RESTORE_MAX_AGE`（秒）覆盖，设 0 = 不限制。
MAX_AGE_SECONDS = 7 * 24 * 3600


def _read_manifest(path: str) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def find(project: str, role: str, *, root: str = BACKUP_ROOT) -> dict | None:
    """该内核该角色**最近一份**卸载备份（没有返回 None）。"""
    pid = str(project or "").strip()
    side = str(role or "").strip() or "server"
    if not pid:
        return None
    try:
        names = sorted(os.listdir(root), reverse=True)
    except OSError:
        return None
    for name in names:
        if not name.startswith(BACKUP_PREFIX):
            continue
        base = os.path.join(root, name)
        doc = _read_manifest(os.path.join(base, "MANIFEST.json"))
        if not doc:
            continue
        if str(doc.get("project_id") or "") != pid:
            continue
        if str(doc.get("role") or "") != side:
            continue
        archive = str(doc.get("archive") or "")
        if not archive or not os.path.isfile(archive):
            continue
        return {"dir": base, "archive": archive, "manifest": doc}
    return None


def _safe_join(base: str, rel: str) -> str:
    """`rel` 落到 `base` 下的真实路径；越界（`..`/绝对跳转）抛 ValueError。"""
    target = os.path.abspath(os.path.join(base, rel))
    base_abs = os.path.abspath(base)
    if target != base_abs and not target.startswith(base_abs + os.sep):
        raise ValueError(f"拒绝越界路径：{rel}")
    return target


def _extract(archive: str, dest: str) -> None:
    with tarfile.open(archive, "r:gz") as tf:
        try:
            tf.extractall(dest, filter="data")   # py>=3.12 的默认安全过滤
        except TypeError:                         # py<3.12 没有 filter 参数
            tf.extractall(dest)


def _is_node_file(name: str) -> bool:
    return name.endswith(NODE_EXTS) and name not in BASELINE_NAMES


def _restore_file(src: str, dst: str, restored: list[str],
                  skipped: list[dict], nodes: int) -> tuple[list[str], list[dict], int]:
    """单文件项：目标已存在就不覆盖；不存在才补一份。"""
    if os.path.exists(dst):
        skipped.append({"path": dst, "why": "已存在（不覆盖新装文件）"})
        return restored, skipped, nodes
    try:
        os.makedirs(os.path.dirname(dst) or ".", mode=0o755, exist_ok=True)
        shutil.copy2(src, dst)
    except OSError as e:  # noqa: BLE001
        skipped.append({"path": dst, "why": f"拷贝失败：{e}"})
        return restored, skipped, nodes
    restored.append(dst)
    if _is_node_file(os.path.basename(dst)):
        nodes += 1
    return restored, skipped, nodes


def _restore_tree(src: str, dst: str) -> tuple[list[str], list[dict], int]:
    """把 src 树补到 dst：dst 不存在则整体搬，存在则只补 dst 没有的文件。"""
    restored: list[str] = []
    skipped: list[dict] = []
    nodes = 0
    if not os.path.exists(src):
        return restored, skipped, nodes
    # 单文件项（xray 的 install_info.env 之类）不能走 copytree
    if os.path.isfile(src):
        return _restore_file(src, dst, restored, skipped, nodes)
    if not os.path.exists(dst):
        try:
            shutil.copytree(src, dst)
        except OSError as e:  # noqa: BLE001
            skipped.append({"path": dst, "why": f"拷贝失败：{e}"})
            return restored, skipped, nodes
        restored.append(dst)
        if os.path.isdir(dst):
            for dirpath, _dirs, files in os.walk(dst):
                for f in files:
                    if _is_node_file(f):
                        nodes += 1
        return restored, skipped, nodes
    if os.path.isfile(src) and os.path.isfile(dst):
        skipped.append({"path": dst, "why": "已存在（不覆盖新装文件）"})
        return restored, skipped, nodes
    for dirpath, _dirs, files in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        try:
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
        except OSError as e:  # noqa: BLE001
            skipped.append({"path": target_dir, "why": f"建目录失败：{e}"})
            continue
        for f in files:
            s = os.path.join(dirpath, f)
            d = os.path.join(target_dir, f)
            if os.path.exists(d):
                skipped.append({"path": d, "why": "已存在（不覆盖新装文件）"})
                continue
            try:
                shutil.copy2(s, d)
            except OSError as e:  # noqa: BLE001
                skipped.append({"path": d, "why": f"拷贝失败：{e}"})
                continue
            restored.append(d)
            if _is_node_file(f):
                nodes += 1
    return restored, skipped, nodes


def restore_missing(project: str, role: str, *, root: str = BACKUP_ROOT,
                    log=None, max_age: float | None = None) -> dict:
    """恢复最近一份卸载备份里**缺失**的配置（幂等、不覆盖、不执行脚本）。

    返回 `{found, dir, archive, restored[], skipped[], nodes, reason}`。
    """
    say = log or (lambda _line: None)
    out: dict = {"found": False, "dir": "", "archive": "", "restored": [],
                 "skipped": [], "nodes": 0, "reason": "", "temp": ""}
    hit = find(project, role, root=root)
    if hit is None:
        out["reason"] = "没有找到该内核的卸载备份"
        return out
    out.update({"found": True, "dir": hit["dir"], "archive": hit["archive"]})
    limit = MAX_AGE_SECONDS if max_age is None else float(max_age)
    if limit > 0:
        import time as _time
        created = float(hit["manifest"].get("created_at")
                        or os.path.getmtime(hit["archive"]) or 0)
        age = _time.time() - created
        if created and age > limit:
            out["reason"] = (f"最近一份卸载备份是 {age / 86400:.0f} 天前的（超过 "
                             f"{limit / 86400:.0f} 天），不自动恢复；"
                             f"需要的话到备份页手动恢复：{hit['dir']}")
            say("节点配置未自动恢复：" + out["reason"])
            return out
    items = [str(x) for x in (hit["manifest"].get("items") or []) if str(x)]
    if not items:
        out["reason"] = "备份清单里没有可恢复的路径"
        return out
    tmp = tempfile.mkdtemp(prefix="pcc-restore-")
    out["temp"] = tmp
    try:
        _extract(hit["archive"], tmp)
    except Exception as e:  # noqa: BLE001 —— 解包失败只告警
        out["reason"] = f"解包失败：{type(e).__name__}: {e}"
        shutil.rmtree(tmp, ignore_errors=True)
        return out
    for item in items:
        rel = item.lstrip("/")
        src = os.path.join(tmp, rel)
        try:
            _safe_join(tmp, rel)
            restored, skipped, nodes = _restore_tree(src, item)
        except Exception as e:  # noqa: BLE001
            out["skipped"].append({"path": item, "why": f"{type(e).__name__}: {e}"})
            continue
        out["restored"].extend(restored)
        out["skipped"].extend(skipped)
        out["nodes"] += nodes
    shutil.rmtree(tmp, ignore_errors=True)
    out["temp"] = ""
    if out["restored"]:
        say(f"检测到 {out['nodes']} 个节点配置备份（{hit['dir']}），已自动恢复 "
            f"{len(out['restored'])} 项；新装已有文件不覆盖（跳过 {len(out['skipped'])} 项）")
    else:
        say(f"检测到卸载备份（{hit['dir']}），但没有需要补的文件"
            f"（新装已包含全部配置；跳过 {len(out['skipped'])} 项）")
    return out
