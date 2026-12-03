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


def describe() -> dict:
    role = current()
    return {
        "role": role,
        "capabilities": capabilities(),
        "is_server": role == SERVER,
        "is_client": role == CLIENT,
    }
