"""kctl 根路径的**显式设置项**（安装时写入，用户也可改）。

## 为什么需要（RN 2026-12-11 删除审计 P0-3）

sing-box / hy2 的 `kctl.sh` 各自有一套 `find_root()` 候选链，PCC 的安装落点
只要和它不一致，kctl 就回：

    {"ok": false, "code": "DEPENDENCY_MISSING",
     "message": "找不到 sing-box 安装目录（可用 SINGBOX_ROOT 指定）"}

15 个 sing-box 节点因此**完全删不掉**，hy2 也"管不了"。PCC 侧原来只有两个口子：
进程环境变量（`SINGBOX_ROOT` / `INSTALL_DIR` / `PCC_KERNEL_<P>_ROOT`）和
`kctlroot` 的自动探测。环境变量在 systemd 服务里改一次要重启，不够"设置项"。

本模块把"用户/安装动作显式指定的根"持久化成一个 JSON 文件（PCC 数据目录下），
优先级在**环境变量之后、自动探测之前**：

    环境变量 > 设置项（本文件） > /root/catmi/<kernel> > manifest 落点 > 发行版布局

安装动作结束时会 `set(project, install_dir)` 把**实际落点**写进来（幂等），
这样即使进程环境里没有那三个变量，后续所有 kctl 调用也拿到同一个根。

## 为什么"安装落点保持 /root/catmi/<kernel>"（而不是迁就 kctl 的候选链）

两者本来就该一致：`/root/catmi/<kernel>` 是四个内核自己的生产默认、是 manifest
的 `roles.<role>.install_dir`、也是 PCC 安装器的落点。审计现场的病根是**旧安装
不完整**（sing-box 缺 `conf/` / `sing-box.sh`，hy2 只剩 `certmeta nodes out`），
不是落点选错。所以 PCC 的修法是：

  1. 新装到 `/root/catmi/<kernel>`（kctl 的默认值，`_is_root()` 一定认）；
  2. 装完把落点写进本设置项（显式，不依赖候选链推断）；
  3. 装完真跑一次 `kctl version --json` 验证 kctl 认这个根（见
     `kernel_install.check_kctl_root`），不认可就告警 —— 不静默。
"""
from __future__ import annotations

import json
import os
import threading

from .config import CONFIG

#: 进程内缓存（{project: root}）；写盘后同步更新，避免每次 kctl 调用都读文件。
_CACHE: dict[str, str] | None = None
_LOCK = threading.RLock()


def _path() -> str:
    return os.path.join(CONFIG.data_dir, "kctl-roots.json")


def _load() -> dict[str, str]:
    global _CACHE
    with _LOCK:
        if _CACHE is not None:
            return _CACHE
        doc: dict[str, str] = {}
        try:
            with open(_path(), "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                doc = {str(k): str(v) for k, v in raw.items()
                       if str(v or "").strip()}
        except (OSError, ValueError):
            doc = {}
        _CACHE = doc
        return _CACHE


def all() -> dict[str, str]:
    """当前设置项里的全部根（只读快照）。"""
    return dict(_load())


def get(project: str) -> str:
    """该内核的显式根（没设置返回空串）。"""
    return str(_load().get(str(project or ""), "") or "")


def set(project: str, root: str) -> dict:
    """写入/清除（root 为空 = 清除）。幂等；只写 PCC 自己的数据目录。"""
    pid = str(project or "").strip()
    if not pid:
        return {}
    with _LOCK:
        doc = dict(_load())
        root = str(root or "").strip()
        if root:
            doc[pid] = os.path.abspath(os.path.expanduser(root))
        else:
            doc.pop(pid, None)
        global _CACHE
        _CACHE = doc
        try:
            os.makedirs(CONFIG.data_dir, mode=0o700, exist_ok=True)
            tmp = _path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
            os.replace(tmp, _path())
        except OSError:
            # 写不进去只影响"下次启动还能不能想起来"，当前进程已生效
            pass
        return dict(doc)


def invalidate() -> None:
    """清进程内缓存（测试/换数据目录后调用）。"""
    global _CACHE
    with _LOCK:
        _CACHE = None
