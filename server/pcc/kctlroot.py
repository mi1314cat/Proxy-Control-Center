"""内核安装根的自动发现（把发现结果作为环境变量交给 `kctl.sh`）。

## 为什么需要这个模块（2026-12-11 全新安装验收的两条真问题）

1. **Hysteria2**：面板/安装器把东西落在 `/etc/hysteria`（配置）与
   `/usr/local/bin/hysteria`（二进制），而 `kctl.sh` 的安装根默认是
   `/root/catmi/hy2` —— 于是 `kctl hysteria2 server relay ...` 永远回
   `NOT_FOUND: 安装目录不存在`（kctl.sh 的 `_kctl_relay_server_file()` 写
   `$INSTALL_DIR/relay-server.conf`，目录不在就拒绝）。
2. **sing-box**：`kctl.sh` 的 `find_root()` 只认带 `sing-box.sh` /
   `src/client/client.sh` / `conf/` 的根，候选还是
   `$_script_dir /root/catmi/sing-box /opt/sb-client /usr/local/sing-box`。
   面板布局 `/opt/sing-box`、`/usr/local/etc/sing-box` 根本不在候选里
   → `DEPENDENCY_MISSING: 找不到安装目录（可用 SINGBOX_ROOT 指定）`。

## 为什么在 PCC 侧发现，而不是改 kctl.sh

`vendor/kctl/*/kctl.sh` 是**内核仓库的发布产物**（见 `vendor/kctl/README.md`：
原样复制、sha256 与 `sources.json` 一一对应，`proxyctl kctl status` 用它显示
"与发布版一致"）。在 PCC 里改它会让"与发布版一致"永远显示不一致，等于把
provenance 弄坏。所以发现放在 PCC 的**调用层**（`kernelcli.call`）：PCC 用
探到的真实根去调用，kctl 拿到的就是对的根；根路径同时回显在
`version --json` 的 `meta.root`、`GET /api/kernels/cli` 与内核工作区 ② 卡上。

优先级（显式 > 内核自身默认 > manifest > 发行版/面板布局）：

    1. 环境变量（`SINGBOX_ROOT` / `HY2_ROOT` / `INSTALL_DIR` / `PCC_KERNEL_<P>_ROOT`）
    2. `/root/catmi/<kernel>`（四个内核自己的生产默认，也等于 manifest 落点）
    3. manifest 里声明的安装目录（唯一真源，`kctldist.dirs_for`）
    4. 发行版/面板布局：`/etc/hysteria`、`/opt/hysteria`、`/opt/sing-box`、
       `/usr/local/etc/sing-box`、`/etc/sing-box`、`/opt/sb-client` …

显式环境变量**只要指向一个存在的目录就尊重它**（`source=env:*`）：用户既然
指了，就不该被悄悄换成别的目录；指错了由 kctl 自己的报错说清。
"""
from __future__ import annotations

import os
import time

HY2 = "hysteria2"
SINGBOX = "sing-box"

#: 这两个内核需要"发现根"；xray / mihomo 的 kctl 没有这个歧义（PCC 的落点
#: 与 manifest 一致，且内核安装器自己会建目录）。
PROJECTS = (HY2, SINGBOX)

#: Hysteria2 的候选根（顺序 = 优先级）。
#:
#: `/root/catmi/hy2` 是面板与 kctl 共同的生产默认（新装应当落这里，见
#: `kernel_install.INSTALL_ROOTS`）；`/etc/hysteria` 是**只装内核**的机器上
#: 真实存在的那一份（配置 yaml + VERSION），`/opt/hysteria` 是部分发行版布局。
HY2_CANDIDATES = (
    "/root/catmi/hy2",
    "/root/catmi/hy2_client",     # 客户端角色的安装根（kctl 的 _kctl_client_dir 默认值）
    "/etc/hysteria",
    "/opt/hysteria",
    "/opt/hysteria2",
)

#: sing-box 的候选根（顺序 = 优先级）。前两条是内核/面板的生产默认，
#: 后四条救的正是验收现场那种"面板装在 /opt/sing-box 或 /usr/local/etc/sing-box"
#: 的布局（kctl 自己的 find_root 不认识它们）。
SINGBOX_CANDIDATES = (
    "/root/catmi/sing-box",
    "/opt/sing-box",
    "/usr/local/etc/sing-box",
    "/etc/sing-box",
    "/opt/sb-client",
    "/root/catmi/sb-client",      # 客户端角色的安装根（readers 的 SB_CLIENT_DIRS 之一）
    "/usr/local/sing-box",
    "/opt/sing-box-core",
)

#: 显式覆盖用的环境变量（按优先级）。hy2 的 `INSTALL_DIR` 是 kctl.sh 自己
#: `_kctl_install_dir()` 就认的变量，所以它既是输入也是输出。
_ENV_HY2 = ("HY2_ROOT", "INSTALL_DIR", "PCC_KERNEL_HYSTERIA2_ROOT")
_ENV_SINGBOX = ("SINGBOX_ROOT", "PCC_KERNEL_SING_BOX_ROOT")


# --------------------------------------------------------------------------- 判据
def _has(path: str) -> bool:
    return bool(path) and os.path.exists(path)


def _glob_yaml(root: str) -> bool:
    try:
        return any(n.endswith((".yaml", ".yml")) for n in os.listdir(root))
    except OSError:
        return False


def hy2_ok(root: str) -> bool:
    """这个目录像不像一个 Hysteria2 安装根（有任一落盘痕迹即可）。

    判据刻意宽松：验收现场 `/etc/hysteria` 里只有 yaml + VERSION，没有面板、
    没有 kctl —— 那已经足够让 `$INSTALL_DIR` 类命令跑起来（kctl 自己会把
    写命令转交给面板，面板另按它自己的候选链找）。
    """
    if not os.path.isdir(root):
        return False
    for rel in ("VERSION", "kctl.sh", "hy2-panel-b.sh", "hy2-panel.sh",
                "hysteria", "config.yaml"):
        if os.path.exists(os.path.join(root, rel)):
            return True
    if _glob_yaml(root):
        return True
    # 伪根布局（HY2_ROOT）：<root>/root/catmi/hy2 与 <root>/etc/hysteria 都算
    return any(os.path.isdir(os.path.join(root, rel))
               for rel in ("etc/hysteria", "root/catmi/hy2"))


def singbox_ok(root: str) -> bool:
    """这个目录是不是 kctl.sh 的 `_is_root()` 会接受的 sing-box 根。

    必须**与 kctl 的判据一致**：只有 `sing-box.sh` / `src/client/client.sh` /
    `conf/` 三者之一存在，`SINGBOX_ROOT` 才会被接受；否则注入反而把
    kctl 原来的"自己再找找"变成硬失败。
    """
    if not os.path.isdir(root):
        return False
    return any(os.path.exists(os.path.join(root, rel))
               for rel in ("sing-box.sh", "src/client/client.sh", "conf"))


def _ok_fn(project: str):
    return hy2_ok if project == HY2 else singbox_ok


def _candidates(project: str) -> tuple[str, ...]:
    """候选链**每次调用现取**模块常量（不在 import 时冻结）。

    冻结会有两个后果：测试改不了候选链（只能在真机 /etc 下造根），以及将来
    想在运行时调整候选（例如按发行版）会失效。这里读模块全局，patch 即生效。
    """
    return HY2_CANDIDATES if project == HY2 else SINGBOX_CANDIDATES


def _env_vars(project: str) -> tuple[str, ...]:
    return _ENV_HY2 if project == HY2 else _ENV_SINGBOX


# --------------------------------------------------------------------------- 发现
#: manifest 安装目录缓存：{project: (ts, [dirs])}
#:
#: kctl.sh 每次调用都会走一次 discovery（capabilities 缓存外的调用也算），
#: 而 manifest 是每 60s 才可能变的磁盘文件 —— 不缓存等于每次 kctl 调用都读 5 个
#: JSON。TTL 与 `kernelcli._manager_dirs` 同一量级：装完/改完最多 60s 就新。
_MANIFEST_DIRS: dict[str, tuple[float, list[str]]] = {}
_MANIFEST_TTL = 60.0


def _manifest_dirs(project: str) -> list[str]:
    """manifest 里声明的安装目录（读不到就空，绝不让 discovery 抛错）。"""
    now = time.time()
    hit = _MANIFEST_DIRS.get(project)
    if hit and now - hit[0] < _MANIFEST_TTL:
        return hit[1]
    try:
        from . import kctldist           # 延迟导入：避免模块级循环依赖
        dirs = list(kctldist.dirs_for(project))
    except Exception:  # noqa: BLE001 - manifest 缺失只是少一条候选
        dirs = []
    _MANIFEST_DIRS[project] = (now, dirs)
    return dirs


def invalidate() -> None:
    """清掉发现缓存（测试 / 改完 manifest / 换机器布局后调用）。"""
    _MANIFEST_DIRS.clear()


def _env_value(project: str) -> tuple[str, str]:
    """显式环境变量 → (root, 变量名)。没有就返回 ("", "")。"""
    for var in _env_vars(project):
        raw = (os.environ.get(var) or "").strip()
        if raw:
            return raw, var
    return "", ""


def root_of(project: str) -> dict:
    """发现某个内核的实际安装根。

    返回 {project, root, source, valid, probed, env}：
      * `root`   —— 找到的根（找不到为空串）；
      * `source` —— 来源（`env:SINGBOX_ROOT` / `candidate` / `manifest` / `default`）；
      * `valid`  —— 该根是否满足该内核的判据；
      * `probed` —— 探测过的每个路径及 exists/valid（UI/日志用来解释"我找过哪"）；
      * `env`    —— 需要注入给 kctl.sh 的环境变量（可能为空）。
    """
    cands: list[tuple[str, str]] = []

    # 1) 显式环境变量（用户指了就必须尊重，不静默换成别的）
    env_root, env_var = _env_value(project)
    if env_root:
        root = os.path.abspath(os.path.expanduser(env_root))
        ok = _ok_fn(project)(root)
        return {"project": project, "root": root, "source": f"env:{env_var}",
                "valid": ok,
                "probed": [{"path": root, "exists": os.path.isdir(root), "valid": ok}],
                # 显式指定时不需要再注入（kctl 自己就认这个变量 / 已经是默认值）
                "env": {}}

    # 1.5) 设置项（`rootprefs`）：安装动作写入的**实际落点**，用户也可在
    #      「内核 → kctl」里显式指定。优先级低于进程环境变量、高于自动探测：
    #      它比候选链更可信（是本机真实装过的地方），又让运维不改 systemd。
    try:
        from . import rootprefs
        stored = rootprefs.get(project)
    except Exception:  # noqa: BLE001 —— 读不到设置项只是少一层
        stored = ""
    if stored:
        root = os.path.abspath(os.path.expanduser(stored))
        ok = _ok_fn(project)(root)
        return {"project": project, "root": root, "source": "settings",
                "valid": ok,
                "probed": [{"path": root, "exists": os.path.isdir(root),
                            "valid": ok}],
                # 设置项是**显式**的：一定要注入给 kctl，否则它还会按候选链
                # 去别处找（审计 P0-3：kctl 认不出安装根时命令全废）。
                "env": _inject(project, root)}

    # 2) 内核自身默认 + 3) manifest 落点 + 4) 发行版/面板布局
    seen: set[str] = set()
    for path, source in ([(p, "default") for p in _candidates(project)]
                         + [(p, "manifest") for p in _manifest_dirs(project)]):
        if not path or path in seen:
            continue
        seen.add(path)
        cands.append((path, source))

    probed = []
    for path, source in cands:
        exists = os.path.isdir(path)
        ok = _ok_fn(project)(path) if exists else False
        probed.append({"path": path, "exists": exists, "valid": ok})
        if ok:
            return {"project": project, "root": path, "source": source,
                    "valid": True, "probed": probed,
                    "env": _inject(project, path)}
    return {"project": project, "root": "", "source": "", "valid": False,
            "probed": probed, "env": {}}


def _inject(project: str, root: str) -> dict:
    """把"探到的根"翻译成 kctl.sh 认识的环境变量。"""
    if not root:
        return {}
    if project == HY2:
        # kctl.sh 的 `_kctl_install_dir()`：`${INSTALL_DIR:-/root/catmi/hy2}`
        # （HY2_ROOT 是伪根，由 kctl 自己处理，见 `_env_value`）。
        if root == "/root/catmi/hy2":
            return {}          # 已经是 kctl 的默认值，注入只是噪音
        return {"INSTALL_DIR": root}
    if project == SINGBOX:
        # kctl.sh 的 `find_root()` 只认 SINGBOX_ROOT；且它要求 `_is_root()` 为真
        # （`root_of` 已经用同一份判据验过，见 `singbox_ok`）。
        if root == "/root/catmi/sing-box" and singbox_ok(root):
            # 这个路径本来就在 kctl 的候选里，但显式给上能避免"$_script_dir 先命中"
            return {"SINGBOX_ROOT": root}
        return {"SINGBOX_ROOT": root}
    return {}


def env_for(project: str) -> dict:
    """PCC 调用 kctl.sh 时要注入的环境变量（发现失败 → 空 dict，保持原行为）。"""
    if project not in PROJECTS:
        return {}
    try:
        return dict(root_of(project).get("env") or {})
    except Exception:  # noqa: BLE001 - 发现失败绝不能把 kctl 调用搞崩
        return {}


def describe(project: str) -> str:
    """一句话说明"用了哪个根、从哪来的"（写日志 / UI 提示用）。"""
    info = root_of(project)
    if not info.get("root"):
        return f"{project}: 没有找到安装根（探测过 {len(info.get('probed') or [])} 个路径）"
    return (f"{project}: 安装根 {info['root']}（来源 {info['source']}"
            f"{'' if info.get('valid') else '，布局不符'}）")
