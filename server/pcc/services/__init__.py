"""PCC 共享服务层（CLI 与 Web API 共用的薄 facade）。

设计边界（见 ``handoff/_tasks/20261216-pcc-governance/runs/automation-audit``）：

* 本包只做**编排/门控/锁/契约映射**，不重写任何领域逻辑；
* 领域实现全部复用现有模块：``kernel_install``、``node_run``、``node_schema``、
  ``node_shares``、``subscriptions``、``builtins``、``readers``、``landing``、
  ``argo_attach``、``certs``、``uninstall``、``kernel_upgrade``；
* 不接收 ``web.Request``；需要身份/来源时由调用方显式传 ``actor`` / ``ip``；
* 只读命令用 ``context.open_ctx(read_only=True, quiet=True)``，不写 DB。

子模块按需导入（``pcc.services.kernels`` 等），``__init__`` 不主动 import
子模块，避免 ``kernel_install -> services.locks`` 时产生循环依赖。
"""
from __future__ import annotations

__all__ = ["errors", "locks", "context", "kernels", "nodes", "cdn", "shares",
           "subscriptions", "verify"]
