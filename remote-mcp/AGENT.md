# AGENT.md — remote-mcp

- 定位：PCC 仓内独立子项目，HTTPS MCP 远程执行（health/exec/upload/download），SSH 绕行。
- 接入：POST /mcp，JSON-RPC，Header `Authorization: Bearer <token>`；GET /health 无鉴权。
- 安装：`bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/remote-mcp/install.sh)`
- 非交互：`--public --port N` / `--status` / `--rotate-token` / `--uninstall`；未知参数退出 2。
- 安全边界：token 只在服务器本地生成、只显示一次进 Secure Vault；白名单 fail-closed；默认回环监听，经 Argo/TLS 暴露；禁止裸公网明文。
- 产物：/root/catmi/remote-mcp，systemd remote-mcp。
