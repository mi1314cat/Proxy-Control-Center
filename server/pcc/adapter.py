"""统一适配层：PCC 只管理，所有功能调用各仓自己的非交互接口。

各仓 CLI 命名不一（xcore / sbcli / kctl.sh / catSafety.sh），PCC 侧用
一张声明表把统一动作（status / install / share / import ...）映射到各仓
真实命令；执行只走 argv 列表，不拼 shell 字符串，不绕过各仓实现。
"""
from __future__ import annotations

import json
import shlex
import subprocess
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProjectAdapter:
    project: str
    repository: str
    cli: tuple[str, ...]          # 入口命令 argv 前缀
    actions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # 完整 argv 覆盖：安装走各仓 install.sh、SB 导入走 sb-client 等非 cli 前缀命令
    full_actions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    exit_codes: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
    notes: str = ""

    def command(self, action: str, *extra: str) -> list[str]:
        if action in self.full_actions:
            return [*self.full_actions[action], *extra]
        if action not in self.actions:
            raise KeyError(f"{self.project} 不支持动作 {action}")
        return [*self.cli, *self.actions[action], *extra]

    def describe(self) -> dict:
        return {
            "project": self.project,
            "repository": self.repository,
            "cli": " ".join(self.cli),
            "actions": {k: " ".join(self.command(k))
                        for k in sorted(set(self.actions) | set(self.full_actions))},
            "exit_codes": list(self.exit_codes),
            "notes": self.notes,
        }


# 动作名是 PCC 统一语义；argv 是各仓真实接口（以各仓 AGENT.md 为准）。
ADAPTERS: dict[str, ProjectAdapter] = {
    "xray": ProjectAdapter(
        project="xray", repository="mi1314cat/xray-panel", cli=("xcore","--json"),
        actions={
            "status": ("status",),
            "capabilities": ("capabilities",),
            "install_server": ("install", "--role", "server", "--non-interactive"),
            "install_client": ("install", "--role", "client", "--non-interactive"),
            "recommended": ("server", "batch", "add", "--all-public"),
            "share_create": ("server", "share", "create"),
            "share_list": ("server", "share", "list"),
            "set_endpoint": ("server", "node", "set-endpoint"),
            "import": ("client", "subscription", "add"),
        }, notes="X Core 统一入口 xcore，菜单/CLI/Web 同核心；set-endpoint 包 node mod 等价能力"),
    "sing-box": ProjectAdapter(
        project="sing-box", repository="mi1314cat/sb-panel", cli=("python3","/root/catmi/sing-box/conf/sbcli.py","--json"),
        actions={
            "status": ("status",),
            "capabilities": ("capabilities",),
            "recommended": ("batch", "add", "--recommended"),
            "share_create": ("share", "create-all"),
            "share_list": ("share", "list"),
            "set_endpoint": ("node", "set-endpoint"),
        }, full_actions={
            "install_server": ("bash", "/root/catmi/sing-box/install.sh", "server", "--noninteractive"),
            "install_client": ("bash", "/root/catmi/sing-box/install.sh", "client", "--noninteractive"),
            "import": ("sb-client", "add"),
        }, notes="SB 无全局命令按安装目录拼 sbcli.py；share 已在 sbcli 内包 conf/share.sh 并输出 JSON 信封"),
    "mihomo": ProjectAdapter(
        project="mihomo", repository="mi1314cat/mihomo-panel", cli=("python3","/root/catmi/mihomo/src/mihomo_cli.py","--json"),
        actions={
            "status": ("status",),
            "capabilities": ("capabilities",),
            "recommended": ("batch", "--recommended"),
            "share_create": ("share", "create"),
            "share_list": ("share", "list"),
            "set_endpoint": ("node", "set-endpoint"),
            "import": ("client", "import"),
        }, full_actions={
            "install_server": ("bash", "/root/catmi/mihomo/install.sh", "server", "--noninteractive"),
            "install_client": ("bash", "/root/catmi/mihomo/install.sh", "client", "--noninteractive"),
        }, notes="Mihomo 无全局命令按目录拼 mihomo_cli.py，38 档默认 18，status 恒 0 看字段"),
    "hysteria2": ProjectAdapter(
        project="hysteria2", repository="mi1314cat/hysteria2-core", cli=("kctl.sh",),
        actions={
            "status": ("status", "--json"),
            "capabilities": ("capabilities", "--json"),
            "recommended": ("server", "doctor", "--json"),
            "share_create": ("share", "create", "--json"),
            "share_list": ("share", "list", "--json"),
            "set_endpoint": ("server", "node", "set-endpoint", "--json"),
            "import": ("client", "lan", "show", "--json"),
        }, full_actions={
            "install_server": ("bash", "/opt/hy2-panel/install.sh", "server"),
            "install_client": ("bash", "/opt/hy2-panel/install.sh", "client"),
        }, exit_codes=(0, 1, 2, 3, 4, 5, 6, 7, 8),
        notes="HY2 单协议；退出码 0-8；客户端导入无机器接口（lan show 占位如实标注）；分享不走 kctl 信封，ttl 为秒且字段名 ttl；set-endpoint 明确 UNSUPPORTED（UDP 不能进 Argo 隧道）"),
    "share-service": ProjectAdapter(
        project="share-service", repository="mi1314cat/Share-Service",
        cli=("bash","/opt/proxy-share-service/panel.sh"),
        actions={
            "status": ("status", "--json"),
            "capabilities": ("providers", "--json"),
            "install_server": ("install",),
            "share_list": ("list", "--json"),
        }, notes="公共分享服务，provider 隔离，销毁区 24h"),
    "argo": ProjectAdapter(
        project="argo", repository="mi1314cat/argo", cli=("kctl.sh",),
        actions={
            "status": ("tunnel", "status", "--json"),
            "capabilities": ("capabilities", "--json"),
            "install_server": ("install", "--yes"),
            "login_status": ("tunnel", "login", "--status", "--json"),
            "attach": ("tunnel", "attach", "--json"),
        }, exit_codes=(0, 1, 2, 3, 6),
        notes="三方案：quick 临时 / Token 固定 / 证书登录固定"),
    "catsafety": ProjectAdapter(
        project="catsafety", repository="mi1314cat/catSafety", cli=("catSafety",),
        actions={
            "status": ("json", "--v2"),
            "capabilities": ("backend", "status"),
            "install_server": ("install",),
            "port_open": ("port", "open"),
            "port_close": ("port", "close"),
            "ssh_unlock": ("ssh", "unlock"),
        }, notes="双防火墙统一接口，SSH 绝不封/误封自动解封/端口自动识别"),
}

KERNELS = ("xray", "sing-box", "mihomo", "hysteria2")


def get(project: str) -> ProjectAdapter:
    try:
        return ADAPTERS[project]
    except KeyError:
        raise KeyError(f"未知项目 {project}，可选 {sorted(ADAPTERS)}") from None


def describe_all() -> dict:
    return {"ok": True, "projects": [ADAPTERS[k].describe() for k in sorted(ADAPTERS)]}


def run(project: str, action: str, *extra: str, timeout: int = 120,
        dry_run: bool = False) -> dict:
    """执行统一动作；dry_run 只返回将执行的命令（面板预览用）。"""
    argv = get(project).command(action, *extra)
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": argv,
                "command": shlex.join(argv)}
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return {"ok": False, "installed": False, "argv": argv,
                "reason": f"{argv[0]} 不存在，该项目未安装"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "argv": argv, "reason": f"超时 {timeout}s"}
    out = (proc.stdout or "").strip()
    data = None
    if out:
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            data = None
    return {"ok": proc.returncode == 0, "exit_code": proc.returncode,
            "argv": argv, "data": data,
            "stdout": out if data is None else "",
            "stderr": (proc.stderr or "").strip()[:2000]}
