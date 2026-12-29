# remote-mcp — HTTPS 远程执行 MCP

SSH 出站通道不可用时的绕行：服务器跑一个带鉴权的 MCP 服务，Muse 经 HTTPS 下命令运维。

## 一键安装（服务器 root 执行）
```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/remote-mcp/install.sh)
```
安装输出结果块：health、监听、只显示一次的 TOKEN、连接地址。把 https 地址 + TOKEN 填入 Muse 安全框（勿发普通聊天）。

## 安全
- Bearer token 本地生成，config.json 0600，无 token 拒绝启动；常量时间比较。
- 命令白名单前缀，fail-closed；审计日志不记 token/文件内容。
- 默认只绑 127.0.0.1，经 Argo 隧道或 nginx TLS 暴露；`--public` 才绑 0.0.0.0 并放行 ufw，裸 HTTP 明文禁止传 token。
- 工具：health / exec / upload / download；body 32MB、exec 超时上限 600s。

## 管理
```bash
bash install.sh --status        # 状态+health
bash install.sh --rotate-token  # 轮换 token（只显示一次）
bash install.sh --uninstall     # 卸载（可选删目录）
bash install.sh --public --port 8799
```
产物目录 `/root/catmi/remote-mcp`，systemd 服务 `remote-mcp`。
