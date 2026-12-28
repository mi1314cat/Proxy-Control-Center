# AGENTS.md — Proxy Control Center（PCC）

> 项目级规矩。v2 全新重做后以本文件 + 根目录 `AGENT.md` 为准；
> 旧 v1 架构（React 前端、vendor kctl、manifests、PTY 菜单驱动）已退役，
> 仓库中残留旧目录不再运行，入口/install 只用 `pcc2/`。

## 这个项目是什么

统一管理八项目：四内核（xray/sing-box/mihomo/hysteria2）+ Share-Service +
Argo + catSafety + proxy-panel 出网代理切换。PCC 只做管理，调用各项目
自己的非交互接口；不改内核配置、不模拟点菜单、不带 vendor 副本。
终端面板与 Web 面板同核心、功能对等。

## 布局

- `pcc2/core.py` 项目表/动作映射/四合一；`pcc2/server.py` Web+MCP；
  `pcc2/cli.py` 终端面板；`pcc2/proxy_switch.py` 出网代理切换独立模块
  （可被其他项目 import）；`pcc2/web.html` 单文件面板；`install.sh` 一键。
- Python 3 stdlib only，零第三方运行时依赖。

## 怎么测

```bash
python3 -m unittest tests.test_pcc2 -v
python3 scripts/check_no_env_leak.py   # 泄漏门禁：真实 IP/域名/凭据不进仓
```

真机验收（RN 服务端 / CC 客户端隔离，armbian 不碰）：一键原文选角色、
Web 登录/卡片动作逐项、终端菜单逐项、proxy 状态/测速/切换全覆盖
（大小写变量、出口变化、死端口拒绝）、更新 PID 变化、产物非 127、
干净安装无旧缓存；测后清理隔离、现网无损。

## 规矩

- 版本三处一致：`VERSION` 文件 = `pcc2/core.py` VERSION = 健康接口。
- 能力表不撒谎：未安装/部分缺失如实标注，失败如实报，不假成功。
- 写操作需确认；首次登录未改密禁止写操作；响应脱敏。
- 提交前隐私扫描；示例一律 example.com；一仓一推（连接器 snapshot）。
- 改网络前保 SSH；代理切换死端口默认拒绝。
