"""部署角色：同一个代码仓库，两种互斥的运行角色。

- ``server``：部署在服务端机（RN）。管理四个代理内核的服务端 + Share-Service，
  产出四合一订阅。
- ``client``：部署在客户端机（CC）。管理四个代理内核的客户端 + 本机出口，
  消费四合一订阅。

角色在安装时写入 ``PCC_ROLE``，运行期只读。**不允许同一台机器同时安装两种角色。**
"""
from __future__ import annotations

from .config import CONFIG

SERVER = "server"
CLIENT = "client"
VALID = (SERVER, CLIENT)

#: 角色能力矩阵。UI 用它裁剪菜单，API 用它拒绝越权调用。
CAPABILITIES: dict[str, frozenset[str]] = {
    SERVER: frozenset({
        # 本机资源与内核
        "resources.local",
        "cores.server.read", "cores.server.control", "cores.server.edit",
        # 服务端独有的业务
        "batch.deploy",            # 四核一键全协议部署
        "certs.scan",              # 扫描本机已有证书
        "nginx.integrate",         # 调用原生脚本做 Nginx 挂载
        "nodes.manage",            # 节点创建/删除（服务端）
        "share.manage",            # Share-Service 普通分享
        "subscription.issue",      # 签发四合一订阅
        "subscription.revoke",
        "subscription.logs",
        "hosts.manage",            # 本机信息（不再纳管远端主机）
    }),
    CLIENT: frozenset({
        "resources.local",
        "cores.client.read", "cores.client.control", "cores.client.edit",
        # 客户端独有
        "subscription.consume",    # 保存并同步四合一订阅
        "subscription.sync_one",   # 单内核同步
        "client.import",           # 原生导入
        "client.validate",
        "client.apply",
        "client.rollback",
        "egress.read", "egress.set", "egress.test",
        "lan.read",                # 只读展示原项目局域网分发状态
    }),
}

#: 两种角色都允许的基础能力
SHARED = frozenset({
    "auth.self",        # 改自己的密码
    "system.info",      # 本机信息
    "logs.read",
    "tasks.read",
    "pty.native",       # 真实双向 PTY（服务端菜单 / 客户端菜单）
})


#: 动作族 → 所需能力。用于在 API 层强制角色边界，而不是只靠 UI 裁剪。
#:
#: 设计口径：
#:   * 只读类（日志/面板/系统信息/打包）两种角色都可以 → 返回 None
#:   * 破坏性或角色专属的动作必须落到 CAPABILITIES 里真实存在的能力名上
#:   * role="any" 的动作按**当前角色**推导，避免越界
def capability_for_action(action_id: str, action_role: str | None = None) -> str | None:
    aid = (action_id or "").strip()
    if not aid:
        return None
    family = aid.split(".", 1)[0]
    side = (action_role or "").strip().lower()
    if side not in VALID:
        side = ""

    def effective_side() -> str:
        """动作声明了角色就用它；声明 role="any"（或非法值）时按**当前角色**推导。

        历史 bug：role="any" 的动作一律按 server 推导，导致客户端实例连
        `core.update_project`（任何内核都可能跑）都被判成越权。
        """
        if side:
            return side
        try:
            return current()
        except Exception:                        # noqa: BLE001
            return SERVER

    def core_control() -> str:
        return "cores.client.control" if effective_side() == CLIENT else "cores.server.control"

    if family in ("system", "logs", "panel", "bundle", "pty"):
        return None                      # 共享：两种角色都允许
    if family == "batch":
        return "batch.deploy"
    if family == "node":
        return "cores.client.edit" if effective_side() == CLIENT else "nodes.manage"
    if family == "share":
        return "share.manage"
    if family in ("cert", "certs"):
        return "certs.scan"
    if family == "nginx":
        return "nginx.integrate"
    if family in ("core", "service", "config"):
        return core_control()
    if family == "tunnel":
        # 隧道（Argo）只装在服务端实例上：客户端实例派发 tunnel.* 应当得到
        # 明确的 403 role_denied（而不是跑到 /opt/argo 找不到文件才失败）。
        return "cores.server.control"
    if family == "client":
        tail = aid.split(".", 1)[1] if "." in aid else "import"
        return f"client.{tail}"
    return None


def current() -> str:
    """当前进程的角色。非法值一律拒绝启动，而不是悄悄降级。"""
    role = (CONFIG.role or "").strip().lower()
    if role not in VALID:
        raise RuntimeError(
            f"invalid PCC_ROLE={role!r}; expected one of {VALID}. "
            "Set it in the role env file (server.env / client.env)."
        )
    return role


def is_server() -> bool:
    return current() == SERVER


def is_client() -> bool:
    return current() == CLIENT


def allowed(capability: str) -> bool:
    """当前角色是否具备某个能力。"""
    if capability in SHARED:
        return True
    return capability in CAPABILITIES.get(current(), frozenset())


def capabilities() -> list[str]:
    role = current()
    return sorted(SHARED | CAPABILITIES.get(role, frozenset()))


def require_capability(cap: str) -> None:
    """破坏性/角色专属操作的统一闸门（与 dispatch 用同一张能力表）。

    为什么放在 role.py 而不是某个 api_* 模块里：需要它的端点分布在
    api_system / api_hosts / api_pull / api_share_live 等多个模块，闸门语义
    必须只有一份，否则很容易出现"某个端点忘了加"（审核发现 B4）。
    """
    from .util import ApiError          # 延迟 import：util 不依赖 role，避免环
    if not allowed(cap):
        raise ApiError(403, "role_denied",
                       f"this operation requires capability '{cap}', "
                       f"which role '{current()}' does not have",
                       {"capability": cap, "role": current()})


def describe() -> dict:
    role = current()
    return {
        "role": role,
        "capabilities": capabilities(),
        "is_server": role == SERVER,
        "is_client": role == CLIENT,
    }
