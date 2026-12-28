"""组件分类：**代理内核 / 共享服务 / 隧道**（唯一真源）。

为什么要有这一层（用户 2026-12-11 原话）：

    「这个内核指的是我们的主要的代理内核。那些服务应该叫共享服务。
      Argo 也是单独的功能，我想要用的时候我才会用。」

`/api/cores` 过去把 6 个项目（四内核 + 分享服务 + Argo 隧道）放在同一个
`cores` 列表里，前端只能按 project_id 猜"谁是内核"，于是出现了
"内核 5/6 个"这种把隧道和服务一起算进去的计数，安装/删除/更新动作也混在
一起。分类不许再靠前端猜：由 `manifests/projects/*.json` 的
`project.category` 显式声明，这里只做规范化、标签映射与计数。

三个值（稳定契约，前后端共用）：
  * ``kernel``  —— 四个代理内核：xray / mihomo / sing-box / hysteria2
  * ``service`` —— PCC 的独立共享服务：share-service（将来别的 PCC 组件）
  * ``tunnel``  —— 隧道：argo（按需启用，未安装时只显示一行"未安装"）

注意：`kind` 是既有的粗分类（kernel / service / tunnel），`category` 是
**用户可见的组件分类**，两者当前取值相同但不是同一件事 —— kind 影响探测与
能力契约，category 决定界面上分几块、怎么叫、怎么计数。新增项目必须两个都写；
只写 `kind` 时 `category` 会回退到 kind（见 `normalize()`），不会把项目变成
未分类。
"""
from __future__ import annotations

#: 四个代理内核（**只有这四个**；任何"内核 N 个"的统计都必须按这个分类算）
CATEGORY_KERNEL = "kernel"
#: PCC 自己的独立共享服务（share-service 以及将来别的 PCC 组件）
CATEGORY_SERVICE = "service"
#: 隧道（Argo）：一条公网入口，不是代理内核
CATEGORY_TUNNEL = "tunnel"
#: 读不到分类的行（清单里已删除的项目等）——**不算内核**，也不进任何统计
CATEGORY_UNKNOWN = "unknown"

#: 稳定顺序 = 界面上的三块：内核 → 共享服务 → 隧道
CATEGORIES = (CATEGORY_KERNEL, CATEGORY_SERVICE, CATEGORY_TUNNEL)

#: category → 用户可见标签（API 的 `category_label` 就是这个，前端不许再维护第二份）
LABELS = {
    CATEGORY_KERNEL: "内核",
    CATEGORY_SERVICE: "共享服务",
    CATEGORY_TUNNEL: "隧道",
    CATEGORY_UNKNOWN: "未分类",
}

#: 仅当调用方拿不到 Registry 时的兜底（例如单测直接喂一行 cores）。
#: **真源始终是清单里的 `category` 字段**，这张表只保证"没有注册表也不猜错"。
FALLBACK_BY_PROJECT = {
    "xray": CATEGORY_KERNEL,
    "mihomo": CATEGORY_KERNEL,
    "sing-box": CATEGORY_KERNEL,
    "hysteria2": CATEGORY_KERNEL,
    "share-service": CATEGORY_SERVICE,
    "argo": CATEGORY_TUNNEL,
    "catsafety": CATEGORY_SERVICE,
}

#: 视为"服务在跑"的 systemd 读数（与 readers / 前端同一口径）
RUNNING_STATES = ("active", "running", "enabled")


def normalize(raw: object, kind: object = None) -> str:
    """把清单里的 `category` 规范成三个稳定值之一。

    * 显式写了合法 category → 用它（**首选**）；
    * 没写 / 写错 → 回退到 `kind`（项目清单的既有粗分类）；
    * 两个都不认识 → 内核（历史默认值，保证老清单仍可加载）。
    """
    value = str(raw or "").strip().lower()
    if value in CATEGORIES:
        return value
    fallback = str(kind or "").strip().lower()
    if fallback in CATEGORIES:
        return fallback
    return CATEGORY_KERNEL


def label(category: object) -> str:
    """category → 中文标签（内核 / 共享服务 / 隧道；认不出就是「未分类」）。"""
    key = str(category or "").strip().lower()
    return LABELS.get(key, LABELS[CATEGORY_UNKNOWN])


def of_project(reg, project_id: object) -> str:
    """项目 → category。

    优先问注册表（清单里的 `project.category`）；注册表不可用或项目已删除时
    退回 `FALLBACK_BY_PROJECT`；再认不出就是 ``unknown``（**绝不默认成内核**，
    否则一条残留行就能把"内核 N 个"算多）。
    """
    pid = str(project_id or "").strip()
    if not pid:
        return CATEGORY_UNKNOWN
    if reg is not None:
        try:
            proj = reg.project(pid)
        except Exception:  # noqa: BLE001 —— 清单坏了也不能让状态接口 500
            proj = None
        if proj is not None:
            return normalize(getattr(proj, "category", None),
                             getattr(proj, "kind", None))
    return FALLBACK_BY_PROJECT.get(pid, CATEGORY_UNKNOWN)


def is_kernel(reg, project_id: object) -> bool:
    """这个项目是不是**代理内核**（内核计数 / 节点 / 一键安装只认它）。"""
    return of_project(reg, project_id) == CATEGORY_KERNEL


def row_category(reg, row) -> str:
    """一行 cores 记录（Row / dict）的 category。"""
    try:
        pid = row["project_id"]
    except Exception:  # noqa: BLE001
        pid = dict(row).get("project_id") if row else ""
    return of_project(reg, pid)


def is_running(status: object) -> bool:
    return str(status or "").strip().lower() in RUNNING_STATES


def summarize(reg, rows, role: str | None = None) -> dict:
    """按分类汇总：``{category: {label, total, installed, running}}``。

    * ``total``     —— 该分类**声明了**几个组件（来自清单，而不是"扫到几行"）。
      所以没扫描时也是「内核 4 / 共享服务 1 / 隧道 1」，不会变成全 0；
      角色不支持的不算（客户端实例上共享服务 / 隧道是 0，它们本来就只有服务端）。
    * ``installed`` —— 本批 rows 里装了几个（同一项目多行只算一次，优先算已装）。
    * ``running``   —— 本批 rows 里服务状态在跑的个数。

    rows 只应传**本机**的行（/api/dashboard 的查询已经按 host_id 过滤）。
    """
    out = {cat: {"label": LABELS[cat], "total": 0, "installed": 0, "running": 0}
           for cat in CATEGORIES}
    if reg is not None:
        try:
            projects = list(reg.projects())
        except Exception:  # noqa: BLE001
            projects = []
        for p in projects:
            cat = normalize(getattr(p, "category", None), getattr(p, "kind", None))
            if cat not in out:
                continue
            if role and not _supports_role(p, role):
                continue
            out[cat]["total"] += 1
    # 同一项目可能有多行（多主机 / 多角色）；只数"最像已装"的那一行
    best: dict[str, dict] = {}
    for r in rows or []:
        pid = str((r.get("project_id") if isinstance(r, dict) else None) or "").strip()
        if not pid:
            continue
        d = r if isinstance(r, dict) else dict(r)
        cat = of_project(reg, pid)
        if cat not in out:
            continue
        cur = best.get(pid)
        if cur is None or (int(bool(d.get("installed"))) > int(bool(cur.get("installed")))):
            best[pid] = d
    for pid, d in best.items():
        cat = of_project(reg, pid)
        # 与 total 同一道角色过滤：客户端实例上的服务端残留行不参与统计
        if role and reg is not None:
            try:
                proj = reg.project(pid)
            except Exception:  # noqa: BLE001
                proj = None
            if proj is not None and not _supports_role(proj, role):
                continue
        out[cat]["installed"] += int(bool(d.get("installed")))
        out[cat]["running"] += int(bool(d.get("installed")) and is_running(d.get("service_status")))
    return out


def _supports_role(project, role: str) -> bool:
    """清单里这个角色支不支持（内核两个角色都支持；服务/隧道只有 server）。"""
    try:
        return bool(project.role_supported(role))
    except Exception:  # noqa: BLE001
        return True
