"""真 PTY 执行子系统（Phase 3）。

session.py  : PtySession —— forkpty 真终端（winsize / SIGINT / 作业控制 / 退出码）
manager.py  : 会话管理 + 动作白名单 + 并发上限 + 审计

来源：由 PTY 子代理在 /tmp/pty-proto 完成原型并用真实菜单实测通过，
经 Lead 审查后收编入项目（仍是纯标准库实现）。
"""
