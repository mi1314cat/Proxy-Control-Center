# AGENT.md — PCC 统一管理 v2 接入指南

全新重做：只做管理，所有功能调用七仓自己的非交互接口，不绕过、不改内核
配置、不模拟点菜单（无 PTY）、不带 vendor 副本。终端面板与 Web 面板同核心、
功能对等。

## 安装

一条命令进去选服务端/客户端：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
```

非交互：`install.sh server|client`。服务端 Web 8788，客户端 8789；
旧版管理员登录自动迁移，首次全新安装打印初始密码并要求改密。

## 接口

- 终端：`pcc` 进面板；`pcc projects|matrix|integrations`、
  `pcc status <项目>`、`pcc action <项目> <动作> [k=v] [--dry-run]`、
  `pcc four install|share|import [--dry-run]`。退出码 0 成功、1 失败、2 用法。
- Web API：`GET /api/health|me|projects|matrix|integrations`，
  `POST /api/login|logout|password|action|four|mcp-toggle`；
  写操作需 `confirm=true` + CSRF 头，未登录 401。
- MCP：`POST /mcp` JSON-RPC，只读工具 `pcc.projects|pcc.status|pcc.matrix|
  pcc.integration.status`，Bearer token，默认关闭，面板内启用。
- 电报：预留对接 MTProxy-bot，token 只走环境变量 `PCC_TELEGRAM_TOKEN`。

## 项目指向（最新仓）

xray→mi1314cat/xray-panel（xcore）、sing-box→mi1314cat/sb-panel（kctl/sbcli）、
mihomo→mi1314cat/mihomo-panel（kctl/mihomo_cli）、
hysteria2→mi1314cat/hysteria2-core（kctl）、
share-service→mi1314cat/Share-Service（panel.sh）、argo→mi1314cat/argo（kctl）、
catsafety→mi1314cat/catSafety（catSafety CLI，仅服务端）、
proxy-panel→本机客户端工具（proxy-panel list/test/doctor/scan/use/off，
无独立仓库，PCC 不代装；切换写操作需确认）。

四合一安装/分享/导入逐个调四内核接口汇总，失败如实报；HY2 无机器导入
接口、UDP 不进 Argo 隧道，均如实标注。ARGO 矩阵：只承载 WS/XHTTP 类
HTTP 入站，Reality/UDP 直连不进隧道。

## 安全边界

响应脱敏（token/url/account 等不回显）；密码 scrypt 存储、会话哈希；
仓库不含真实 IP/域名/凭据（示例 example.com）。改网络前保 SSH。
