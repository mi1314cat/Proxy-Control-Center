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
     * **`out/` 产物目录单独一条分支**：递归恢复，并把备份里的 `out/out/*`
       摊平到目标 `out/` 顶层（撞名时保留较新/较全的一份并记日志）——
       否则重装后 sing-box 的 `out/sb_client-*.json` 永远缺席，四合一订阅该通道
       0 字节（RN 2026-12-11 最终验收 P0-1，见 `OUT_DIR_NAME` 的注释）；
  3. 统计恢复了多少个"节点配置片段"（排除 `00-*` / `config.yaml` 这类基线，
     且**不含** `out/` 里的产物文件——那里与 `config/` 是同源重复，算进来会把
     "15 个节点/14 个配置文件"报成"45 个"），把数字 + 备份路径写进安装任务日志。

安全边界：只恢复 `MANIFEST.json items` 里列过的路径（就是当初从安装目录里
打包的那些），解包目标固定在临时目录、文件级拷贝时拒绝 `..`，不执行包里任何
脚本。恢复失败只告警，不影响"安装成功"的结论。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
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


def _member_name(name: str) -> str:
    """归档成员的规范相对路径；绝对路径 / `..` 越界一律拒绝。"""
    text = str(name or "").replace("\\", "/")
    if text.startswith("/"):
        raise ValueError(f"归档里出现绝对路径：{name!r}")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"归档路径越界（含 ..）：{name!r}")
    return "/".join(parts)


def _extract(archive: str, dest: str) -> None:
    """解包到临时目录：**允许绝对符号链接**（证书软链），其它安全边界不放松。

    为什么不用 `filter="data"`（RN 2026-12-15 P0-2）：
    hy2 的 `/etc/hysteria/cert-*.crt` 是指向 `/home/web/certs/*` 的**绝对软链**，
    `data_filter` 对「symlink 目标是绝对路径」直接抛 `AbsoluteLinkError`，整包
    解不开 → 3 个旧 hy2 节点全丢。软链本身不会写文件；真正的风险是「后续成员
    沿着这个软链写到归档外」，所以这里做的是：
      * 成员名只收相对路径，拒绝绝对路径与 `..`；
      * 拒绝设备文件 / FIFO 等特殊类型；
      * 硬链接目标必须是归档内的相对路径；
      * 不允许任何成员的路径穿过另一个 symlink 成员；
      * 清掉 setuid/setgid/sticky 位；保留数字 uid/gid（服务文件的属主要还原）。
    满足这些后，绝对 symlink 目标只是「链接指向哪」，不会造成解包写越界。
    """
    with tarfile.open(archive, "r:gz") as tf:
        members: list[tarfile.TarInfo] = []
        symlinks: set[str] = set()
        for raw in tf.getmembers():
            norm = _member_name(raw.name)
            if not norm:
                continue
            raw.name = norm
            if raw.issym():
                if not raw.linkname:
                    raise ValueError(f"符号链接没有目标：{norm}")
                symlinks.add(norm)
            elif raw.islnk():
                raw.linkname = _member_name(raw.linkname)   # 硬链接只能是归档内相对路径
            elif not (raw.isdir() or raw.isfile()):
                raise ValueError(f"拒绝特殊归档成员类型：{norm}")
            raw.mode &= ~(stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)
            # 保留 uid/gid 数字属主（恢复 root:hysteria 的 TLS 私钥必需）；
            # 清空名字只让 tarfile 按数字落盘，避免宿主机用户表不同串号。
            raw.uname = raw.gname = ""
            members.append(raw)
        # 硬链接/普通文件都不能落到 symlink 成员下面（防「解包写穿软链」）
        for m in members:
            bits = m.name.split("/")
            for i in range(1, len(bits)):
                if "/".join(bits[:i]) in symlinks:
                    raise ValueError(f"归档成员路径穿过符号链接：{m.name}")
        try:
            # 成员已经逐条校验过；这里用 fully_trusted 只是让它接受绝对 symlink。
            tf.extractall(dest, members=members, filter="fully_trusted")
        except TypeError:                         # py<3.12 没有 filter 参数
            tf.extractall(dest, members=members)


def _copy_entry(src: str, dst: str) -> None:
    """拷贝一个归档条目：符号链接原样重建，普通文件才 copy2（不跟随软链）。

    同时**保留属主**（best-effort）：hy2 的 `server-tokyo.key` 在备份里是
    `root:hysteria 0640`，服务以 `User=hysteria` 运行；只 copy2 会变成
    root:root 0640，节点起来就 FATAL permission denied（RN 2026-12-15 现场）。
    """
    st = os.lstat(src)
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
        try:
            os.lchown(dst, st.st_uid, st.st_gid)
        except OSError:
            pass
    else:
        shutil.copy2(src, dst)
        try:
            os.chown(dst, st.st_uid, st.st_gid)
        except OSError:
            pass


def _copy_regular(src: str, dst: str, *, follow_symlinks: bool = True) -> str:
    """copytree 的 copy_function：copy2 + 保留属主（best-effort）。"""
    st = os.stat(src, follow_symlinks=follow_symlinks)
    out = shutil.copy2(src, dst, follow_symlinks=follow_symlinks)
    try:
        os.chown(out, st.st_uid, st.st_gid, follow_symlinks=follow_symlinks)
    except OSError:
        pass
    return out


def _is_node_file(name: str) -> bool:
    return name.endswith(NODE_EXTS) and name not in BASELINE_NAMES


def _restore_file(src: str, dst: str, restored: list[str],
                  skipped: list[dict], nodes: int) -> tuple[list[str], list[dict], int]:
    """单文件项：目标已存在就不覆盖；不存在才补一份。"""
    if os.path.lexists(dst):
        skipped.append({"path": dst, "why": "已存在（不覆盖新装文件）"})
        return restored, skipped, nodes
    try:
        os.makedirs(os.path.dirname(dst) or ".", mode=0o755, exist_ok=True)
        _copy_entry(src, dst)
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
            shutil.copytree(src, dst, symlinks=True,
                            copy_function=_copy_regular)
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
            if os.path.lexists(d):
                skipped.append({"path": d, "why": "已存在（不覆盖新装文件）"})
                continue
            try:
                _copy_entry(s, d)
            except OSError as e:  # noqa: BLE001
                skipped.append({"path": d, "why": f"拷贝失败：{e}"})
                continue
            restored.append(d)
            if _is_node_file(f):
                nodes += 1
    return restored, skipped, nodes


# --------------------------------------------------------------------------- out/ 产物
#: 内核安装目录下的**产物目录**名（客户端 outbounds / 分享 txt / mihomo client yaml）。
#:
#: 为什么要单独一条分支（RN 2026-12-11 最终验收 P0-1，C10/C11 同源）：
#
#   * 重装前备份里 `out/` 有 51 个条目，客户端产物实际上在 `out/out/sb_client-*.json`；
#   * 老实现只把备份里的 `out/` 整棵搬回来 → 产物仍旧叠在 `out/out/` 下；
#   * 而 `sub_content._collect_singbox()` 读的是 `out/` 顶层 → 四合一订阅
#     `available=false count=0 bytes=0`（现场把产物拷回顶层后立刻 `count=17 bytes=7577`，
#     与该订阅历史 `last_bytes` 完全吻合）。
#
# 所以恢复 `out/` 时**多走一步**：把备份里的 `out/out/*` 摊平到目标 `out/` 顶层，
# 让"产物在顶层"这个内核自己的布局约定成立；同时顶层原有的同名文件不无脑覆盖
# —— 两份都在时保留**较新/较全**的那一份并记日志。
OUT_DIR_NAME = "out"


def _file_rank(path: str) -> tuple[int, float]:
    """(大小, mtime)：摊平撞名时判断"哪一份更全/更新"的口径。"""
    try:
        st = os.stat(path)
        return int(st.st_size), float(st.st_mtime)
    except OSError:
        return -1, 0.0


def _flatten_rel(rel: str) -> str:
    """`out/out/x.json` → `x.json`；`out/out/share/x.txt` → `share/x.txt`。

    只摊平**一层**（备份里那一层 `out/out`），更深的相对结构原样保留：
    例如 `out/out/share/` 里的分享 txt 仍然落在 `out/share/`（收集器也读那里）。
    """
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p and p != "."]
    if parts and parts[0] == OUT_DIR_NAME:
        parts = parts[1:]
    return os.path.join(*parts) if parts else ""


def _restore_out(src: str, dst: str) -> tuple[list[str], list[dict], list[dict], int]:
    """恢复 `out/` 产物目录，并把 `out/out/*` 摊平到 `out/` 顶层。

    返回 `(restored, skipped, flattened, out_files)`：
      * `restored` —— 本次真的落盘的目标路径（绝对路径）；
      * `skipped`  —— 没动的项 + 原因（目标已有新装文件 / 拷贝失败）；
      * `flattened`—— 撞名取舍的记录（`{path, action, kept, dropped, why}`）；
      * `out_files`—— 本次恢复的产物文件数（**不计入"节点配置片段"**，
        修掉验收报告里"N=45 与实际 15 节点/14 配置文件不符"那个文案缺陷）。
    """
    restored: list[str] = []
    skipped: list[dict] = []
    flattened: list[dict] = []
    out_files = 0
    if not os.path.isdir(src):
        return restored, skipped, flattened, out_files
    written: set[str] = set()      # 本次已经写过的目标（区分"新装文件"与"备份内部撞名"）
    for dirpath, _dirs, files in os.walk(src):
        rel_dir = os.path.relpath(dirpath, src)
        for name in files:
            s = os.path.join(dirpath, name)
            rel = _flatten_rel(os.path.join("" if rel_dir == "." else rel_dir, name))
            if not rel:
                continue
            d = os.path.join(dst, rel)
            try:
                os.makedirs(os.path.dirname(d) or dst, mode=0o755, exist_ok=True)
            except OSError as e:  # noqa: BLE001
                skipped.append({"path": d, "why": f"建目录失败：{e}"})
                continue
            if os.path.lexists(d):
                if d not in written:
                    # 目标里原本就有（新装自己写的产物/上一次恢复）→ 不覆盖
                    skipped.append({"path": d, "why": "已存在（不覆盖新装文件）"})
                    continue
                # 备份内部两份撞名（`out/x` 与 `out/out/x`）：保留较新/较全的那份
                cur_size, cur_mtime = _file_rank(d)
                new_size, new_mtime = _file_rank(s)
                keep_new = (new_size, new_mtime) > (cur_size, cur_mtime)
                flattened.append({
                    "path": d, "action": "replaced" if keep_new else "kept",
                    "kept": s if keep_new else d,
                    "dropped": d if keep_new else s,
                    "why": (f"摊平撞名，保留较新/较全的一份（"
                            f"{new_size}B {new_mtime:.0f} vs {cur_size}B {cur_mtime:.0f}）")})
                if not keep_new:
                    continue
            try:
                _copy_entry(s, d)
            except OSError as e:  # noqa: BLE001
                skipped.append({"path": d, "why": f"拷贝失败：{e}"})
                continue
            written.add(d)
            restored.append(d)
            out_files += 1
    return restored, skipped, flattened, out_files


def _is_out_item(item: str) -> bool:
    """这个备份项是不是"产物目录"（`<安装目录>/out`，不含 `out/xxx` 这种子路径）。"""
    text = str(item or "").rstrip("/")
    return os.path.basename(text) == OUT_DIR_NAME


def restore_missing(project: str, role: str, *, root: str = BACKUP_ROOT,
                    log=None, max_age: float | None = None) -> dict:
    """恢复最近一份卸载备份里**缺失**的配置（幂等、不覆盖、不执行脚本）。

    返回 `{found, dir, archive, restored[], skipped[], nodes, out_files,
          flattened[], reason}`：
      * `nodes`     —— 恢复的**节点配置片段**数（只数 `config/` 那类，不含 out/ 产物，
        否则 `config/` 与 `out/` 的同源片段会被重复累加，出现"45 个节点"这种虚数）；
      * `out_files` —— 恢复的客户端产物文件数（`out/` 分支，含从 `out/out/` 摊平上来的）；
      * `flattened` —— 摊平撞名时的取舍记录（保留较新/较全的一份）。
    """
    say = log or (lambda _line: None)
    out: dict = {"found": False, "dir": "", "archive": "", "restored": [],
                 "skipped": [], "nodes": 0, "out_files": 0, "flattened": [],
                 "reason": "", "temp": ""}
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
            if _is_out_item(item) and os.path.isdir(src):
                # out/ 产物：递归恢复 + 把备份里的 `out/out/*` 摊平到顶层
                restored, skipped, flattened, out_files = _restore_out(src, item)
                out["out_files"] += out_files
                out["flattened"].extend(flattened)
                nodes = 0        # 产物不是"节点配置片段"，不并进 nodes 计数
            else:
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
            f"{len(out['restored'])} 项（其中客户端产物 {out['out_files']} 个）；"
            f"新装已有文件不覆盖（跳过 {len(out['skipped'])} 项）")
        if out["flattened"]:
            say(f"out/ 产物摊平：{len(out['flattened'])} 处顶层与 out/out 撞名，"
                "已按「较新/较全」保留一份（明细见 flattened 字段）")
    else:
        say(f"检测到卸载备份（{hit['dir']}），但没有需要补的文件"
            f"（新装已包含全部配置；跳过 {len(out['skipped'])} 项）")
    return out
