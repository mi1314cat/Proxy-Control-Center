# AGENT.md — PCC 统一管理 v2 接入指南

全新重做：只做管理，所有功能调用八项目自己的非交互接口，不绕过、不改内核
配置、不模拟点菜单（无 PTY）、不带 vendor 副本。终端面板与 Web 面板同核心、
功能对等（Web 每张卡片渲染全部动作按钮）。

## 安装

一条命令进去选服务端/客户端（失效代理变量时第二段直连兜底）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh || curl -fsSL --noproxy '*' https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh)
```

非交互：`install.sh server|client`。服务端 Web 8788，客户端 8789；
旧版管理员登录自动迁移，首次全新安装打印初始密码，未改密禁止写操作。
更新=再跑一键：永远拉远端最新（旧缓存不装回，下载失败才回落本地并警告；
开发本地源码用 `PCC_USE_LOCAL_SRC=1`），健康校验内容、失败自动回滚，
重启后 PID 变化。入口地址为直连探测的公网 IP，非 127.0.0.1。

## 接口

- 终端：`pcc` 进面板；`pcc projects|matrix|integrations`、
  `pcc status <项目>`、`pcc action <项目> <动作> [k=v] [--dry-run]`、
  `pcc four install|share|import|all [--dry-run] [url=...] [k=v]`（all=一键全协议，k=v 公共参数透传）、
  `pcc argo deploy|sync|keepalive|share|tunnels [k=v] [--dry-run]`、`pcc logs [n]`（操作日志）。
  退出码 0 成功、1 失败、2 用法。
- 出网代理：`pcc proxy use <端口> [--force]|off|status|doctor|
  speedtest <端口>|env <端口|off>`。切换模块 `pcc2.proxy_switch`
  可被其他项目 import：`switch()/off()/status()/doctor()/speedtest()`，
  全覆盖大小写变量/profile.d/environment/bash.bashrc/systemd/apt/git；
  死端口默认拒绝不改配置，force 才预置；已开终端用
  `eval "$(pcc proxy env <端口>)"` 修复。status 一致性只看持久来源，
  当前进程环境单独报告。
- Web API：`GET /api/health|me|projects|matrix|integrations|logs?n=`，
  `POST /api/login|logout|password|action|four|argo|mcp-toggle`；
  写操作需 `confirm=true` + CSRF 头，未登录 401，未改初始密码 403；
  登出服务端失效会话。
- MCP：`POST /mcp` JSON-RPC，只读工具 `pcc.projects|pcc.status|pcc.matrix|
  pcc.integration.status`，Bearer 令牌，默认关闭，面板内启用。
- 电报：预留对接 MTProxy-bot，token 只走环境变量 `PCC_TELEGRAM_TOKEN`。

## 项目指向（最新仓）

xray→mi1314cat/xray-panel（xcore）、sing-box→mi1314cat/sb-panel（kctl/sbcli）、
mihomo→mi1314cat/mihomo-panel（kctl/mihomo_cli）、
hysteria2→mi1314cat/hysteria2-core（kctl）、
share-service→mi1314cat/Share-Service（panel.sh）、argo→mi1314cat/argo（kctl）、
catsafety→mi1314cat/catSafety（catSafety CLI，仅服务端）、
proxy-panel→本机客户端工具（发现/全量测速/扫描走 proxy-panel list/test/
doctor/scan，无独立仓库 PCC 不代装；切换/单端口测速走 PCC 独立模块
proxy_switch，动作 use/off/env/switch_status/switch_doctor/speedtest）。

四合一安装/分享/导入/一键全协议（kind=all）逐个调四内核接口汇总，失败
如实报；每内核 all_protocols 动作：xray exposure public,cdn 全档展开为
等价 --presets 清单（vless/trojan 回落两档同占 8443 互斥，只保留 vless
回落档并标注剔除 trojan 回落档；domain/cert_file/key_file/reality_target/
server_names 等 k=v 透传）、SB sbcli batch add --all --yes、mihomo
batch --all --yes、HY2 单协议 node create 推荐参数（salamander 随机
密码/BBR standard/masquerade proxy+自签，默认名 pcc-all/pcc-recommended、
端口自动挑空闲 UDP 口，建后启动；recommended 同为真建节点，不再是
doctor）。all_protocols/recommended 均为 WRITE：Web/终端菜单需确认，
Web /api/four 与 /api/action 需 confirm=true。HY2 无机器导入
接口、UDP 不进 Argo 隧道，均如实标注。ARGO 矩阵：只承载 WS/XHTTP 类
HTTP 入站，Reality/UDP 直连不进隧道。

## 安全边界

响应脱敏（token/url/密码不回显，argv 中链接亦脱敏）；密码 scrypt 存储、
会话哈希；仓库不含真实 IP/域名/凭据（示例 example.com）。改网络前保 SSH。

## 安装布局（统一 /root/catmi）

默认根 `CATMI_ROOT=/root/catmi`：服务端 `/root/catmi/pcc/server`（8788）、
客户端 `/root/catmi/pcc/client`（8789），各含 `{pcc2,server,etc,state,bin/pcc}`，
角色状态互不串；systemd 单元仍在 `/etc/systemd/system/pcc-{server,client}.service`，
命令软链 `/usr/local/bin/pcc`（指向最后安装角色）与 `pcc-{server,client}`。
旧路径 `/opt/proxy-control-center(-client)`、`/etc/proxy-control-center`、
`/var/lib/proxy-control-center` 更新时自动迁移（管理员登录原样保留）并留软链兼容；
权限：catmi/pcc/角色根 0750，etc/state 0700，env/状态文件 0600。
Argo 接口路径 `/root/catmi/argo/kctl.sh`（未迁移机器自动回退旧 `/opt/argo`）；
HY2 接口路径 `/root/catmi/hy2/kctl.sh`（未迁移自动回退旧 `/opt/hy2-panel/kctl.sh`）。

- 操作日志：终端/菜单/Web 动作记入 `<state>/oplog.jsonl`（0600、512KB 轮转），
  含时间/来源/动作/成败/耗时/脱敏参数与失败原因；密码/token/URL 不记录。
  查看：`pcc logs [n]` 或 Web「操作日志」卡 / `GET /api/logs?n=`。
  逐功能验证记录见 `docs/verification-log.md`。
