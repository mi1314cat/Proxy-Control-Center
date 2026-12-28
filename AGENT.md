# AGENT.md — Proxy Control Center（PCC）统一管理

PCC 只做管理：所有功能调用各仓自己的非交互接口，不绕过、不直接改内核配置。

## 七个项目与入口

| 项目 | 仓库 | CLI |
|---|---|---|
| Xray | mi1314cat/xray-panel | xcore |
| Sing-box | mi1314cat/sb-panel | sbcli |
| Mihomo | mi1314cat/mihomo-panel | kctl.sh |
| Hysteria2 | mi1314cat/hysteria2-core | kctl.sh |
| Share-Service | mi1314cat/Share-Service | proxy-share-service |
| Argo | mi1314cat/argo | kctl.sh |
| catSafety 防火墙 | mi1314cat/catSafety | catSafety.sh |

适配层：`server/pcc/adapter.py`（统一动作 status/install/recommended/share/import，
argv 执行不拼 shell）；清单：`manifests/projects/*.json`。

## 接口

- HTTP 只读：`GET /api/unified/projects`、`/api/unified/argo-matrix`、
  `/api/unified/four-in-one?flow=install|share|import|full`
- MCP 只读工具（ro scope）：`pcc.unified.projects`、`pcc.unified.argo_matrix`、
  `pcc.unified.four_in_one`、`pcc.integration.status`
- MCP 安全：独立 token 分档 scope（ro/rw/admin）、写工具无 scope 不注册、
  逐次审计、默认关闭无 token 时 404、密钥不进 argv/日志
- 外部服务预留：`server/pcc/integrations.py`（电报 MTProxy-bot，token 不进 PCC）

## ARGO 矩阵

隧道只转发 WS/XHTTP/gRPC/HTTPUpgrade；Reality/HY2/TUIC/裸 TCP 走直连。
见 `server/pcc/argo_matrix.py` 与面板「统一管理」页。

## 四合一

安装/分享/导入/全流程编排见 `server/pcc/four_in_one.py`，默认 dry-run 预览，
真执行走任务体系（确认+审计）。

## 开发与验证

后端 Python stdlib，`python3 server/main.py serve --bind 127.0.0.1 --port 8788`；
前端 `cd web && npm run build`（dist 必须提交）；门禁
`scripts/check_no_env_leak.py`、`check_ui_copy.py`、`check_panel_parity.py`。
