"""统一的执行后端抽象。

设计目标（Phase 2 架构纠偏）：
  * 被管理机器上**不再安装常驻 Agent**。
  * 同一个动作既能在本机执行，也能通过 SSH 在远端执行，两者接口一致。
  * 所有执行都必须是 argv 数组 + 白名单动作，绝不拼接 shell 字符串。
  * 交互式菜单走 PTY（见 Phase 3），这里只负责"非交互命令"和"PTY 会话的启动"。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PARAM_NAME_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


class ExecError(RuntimeError):
    """执行被拒绝或启动失败（非命令本身的非零退出）。"""


@dataclass
class ExecResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration: float = 0.0
    timed_out: bool = False
    backend: str = "local"          # local | ssh
    target: str = "localhost"       # 主机名或 user@host
    argv: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def to_dict(self) -> dict:
        return {
            "exit_code": self.exit_code, "ok": self.ok,
            "stdout": self.stdout[-20000:], "stderr": self.stderr[-20000:],
            "duration_sec": round(self.duration, 3),
            "timed_out": self.timed_out, "backend": self.backend,
            "target": self.target, "argv": self.argv,
        }


class Executor:
    """所有后端的共同接口。

    实现者只需要保证：给定 argv 与 env，跑起来并返回 ExecResult。
    参数校验、动作白名单、审计由上层（manifest + 调度器）负责，
    但后端仍必须做最后一道防线：拒绝 shell 元字符式调用（因为压根不用 shell）。
    """

    name = "base"

    def run(self, argv: list[str], *, env: dict | None = None,
            cwd: str | None = None, timeout: int = 600,
            stdin_data: str | None = None) -> ExecResult:
        raise NotImplementedError

    def probe(self) -> dict:
        """后端可用性自检，供 UI 显示'这台机器能不能连上'。"""
        raise NotImplementedError


def check_argv(argv: list[str]) -> list[str]:
    """最小化的 argv 合法性检查。

    我们从不经过 shell，所以 NUL / 换行只可能来自被污染的 manifest 或参数，
    这类输入直接拒绝，避免日志伪造和参数截断。
    """
    if not isinstance(argv, list) or not argv:
        raise ExecError("empty argv")
    out = []
    for a in argv:
        if not isinstance(a, str):
            raise ExecError(f"argv item is not a string: {a!r}")
        if "\x00" in a or "\n" in a or "\r" in a:
            raise ExecError("argv item contains a control character")
        if len(a) > 8192:
            raise ExecError("argv item too long")
        out.append(a)
    if not out[0]:
        raise ExecError("empty program name")
    return out


def interpolate(template: str, params: dict) -> str:
    """替换 {name} 占位符；未知占位符必须报错，不能静默留下字面量。

    这是执行层的唯一插值实现（非交互执行与 PTY 执行共用），
    避免"两套语义"导致 pty 把字面量 `{_scripts}` 当路径去 exec。
    """
    def sub(m):
        name = m.group(1)
        if name not in params:
            raise ExecError(f"exec template refers to unknown parameter '{name}'")
        return str(params[name])
    return PARAM_NAME_RE.sub(sub, template)
