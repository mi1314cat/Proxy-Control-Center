# AGENTS.md — Proxy Control Center（PCC）

> 项目级规矩。全局规矩（`~/.dsh/AGENTS.md`）优先，本文件补这个项目的细节。
> 本文件的命令都是真的，照抄能跑；占位符一律用 `example.com` / `198.51.100.10`。

## 这个项目是什么

Web 面板 + MCP + CLI，统一管理四个代理内核（xray / mihomo / sing-box / hysteria2）与 Argo 隧道。

**唯一契约**：PCC 从不直接改内核配置，只调各项目的 `kctl.sh <命令> --json`（信封 schema 1，
退出码 0/1/2/3/4/6/7）。面板与终端菜单是同一份能力的两个壳。

```
用户/Agent → PCC（面板/MCP/CLI）→ kctl.sh（每个内核一份）→ 内核脚本/二进制 → systemd
```

## 技术栈与布局

- 后端：**Python 3.10 stdlib**（无第三方运行时依赖），入口 `server/main.py`，包 `server/pcc/`。
- 前端：React + TypeScript + Vite，源码 `web/src/`，**构建产物 `web/dist/` 是仓库跟踪的**
  （安装器不装 node 也能跑，所以 dist 必须提交）。
- 动作清单：`manifests/projects/*.json`（内核能力 → 面板动作的映射）。
- 内核 kctl 的发布副本：`vendor/kctl/<kernel>/kctl.sh` 与 `vendor/argo/`（由脚本生成，**不要手改**）。

## 怎么跑（开发）

```bash
# 后端（前台，仅供本地手工点页面用；正式验证去测试服务器）
python3 server/main.py serve --bind 127.0.0.1 --port 8788

# 前端（改 UI 时需要）
cd web && npm install && npm run dev      # 或在改完后 npm run build 出 dist
cd web && npx tsc --noEmit                # 类型检查（必须 0 错误）
```

## 怎么测（**关键**）

```bash
# 单测（全量）——**必须在测试服务器上跑**，不要在开发工作站跑
python3 -m unittest discover -s tests

# 提交前门禁（三个都要过）
python3 scripts/check_no_env_leak.py       # 泄漏门禁：不许真实 IP/域名/凭据/本机路径
python3 scripts/check_ui_copy.py           # 文案门禁：硬违规必须 0（"这个内核"这类含糊指代算硬违规）
python3 scripts/check_panel_parity.py      # 面板一致性：missing_in_web / stale_action / terminal_only

# 发布
bash scripts/sync_vendor_kctl.sh           # 内核仓库必须干净，否则拒绝
git tag -a pcc-vX.Y.Z -m "…" && git push origin HEAD:main HEAD:pcc/2.1-optimization pcc-vX.Y.Z
```

**验证纪律**（本项目已经因为违反它出过事）：
- 改了业务逻辑就**真跑单测**，改了界面就**真打开页面**；`tsc` 通过不等于能跑。
- 全量 3000+ 例在本机跑一次要好几分钟且会写大量临时文件 —— **去测试服务器跑**。
- 真机验收固定三条线：①Web 真点 ②端到端（建节点→客户端真连→删→必须连不上）③终端面板 + 内核闸门。

## 架构里不明显的地方（踩过坑的）

1. **字段表只有内核一份**：`kctl server node schema --proto <p>` 是唯一真源，
   默认值/枚举/必填/`show_if` 全从它来。**PCC 里不许出现第二份默认值表**（会漂移）。
2. **`landing` 是 PCC 自己的子进程**（不是内核），默认 `127.0.0.1:18080`，而 **Argo 的回源端口默认就是它**。
   两者错位 → 公网域名 502 而面板一切"正常"。动端口相关代码必须看
   `server/pcc/ports.py::_tcp_free`（探测必须带 `SO_REUSEADDR`，否则 TIME_WAIT 会被误判成占用）。
3. **`node_key` 与 `tag` 不是一回事**：xray 的 `node_key` 是文件名（`x.json`），删节点要经
   `server/pcc/nodename.py` 归一化成 tag，否则内核报"没有这个节点: x.json"。
4. **能力表不许撒谎**：`capabilities.data.commands[X].supported` 必须等于"现在真的能用"；
   派发前用 `preflight` 自检，缺文件就 **409 且 0 任务**。
5. **删除后要清台账**：内核删成功但 DB 留行 = 幽灵行。任务式走 `post_action`，非任务式（hy2 API）
   要在回执里同步 `rescan`。
6. **白屏是 hook 顺序**：`useMemo/useCallback/useState/useEffect` 不许放在早退（`return <X/>`）之后
   （React #310）。升级还要保留 `assets.old/` + `chunkRecovery` + `ErrorBoundary`。

## 五个通用黄金规则

1. **验证后才说完成。** 改业务逻辑跑单测，改界面真打开看。
2. **跟随周围代码。** 模仿已有文件的命名与结构，不夹带个人偏好。
3. **最小改动。** 不做顺手重构，不重排无关代码，不新增未经同意的依赖（本项目运行时零第三方依赖）。
4. **大错之前先问。** 改认证、DB schema、公共 API 签名、批量删数据 —— 先出计划再动手。
5. **每个绿灯就提交。** 完成一个可验证的小步就 commit。

## 提交与发布红线

- `git commit -F 文件`（**不要** `-m "…`x`…"`，反引号会被 shell 执行）。
- 提交前 `check_no_env_leak.py` 必须过；示例一律 `198.51.100.10` / `example.com`。
- `web/dist/` 只能由 `npm run build` 生成，**不许手改**。
- `vendor/` 只能由 `scripts/sync_vendor_kctl.sh` 生成，**不许手改**。
