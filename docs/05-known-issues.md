# 已知问题与兼容策略

原则：**发现原项目的问题就记录 + 在本项目侧兼容，绝不修改原仓库。**

---

## 1. 上游缺陷（本项目不改它们）

### 1.1 Sing-box：`install.sh server` 会半安装

- **现象**：`install.sh:317` 展开未定义的 `$ARROW`，在 `set -u`（`install.sh:9`）下中止；
  `:361` 还调用了未定义的 `close_port`。单元文件已写入，但 `daemon-reload`、`enable`、
  基础配置、`check`、`restart` 都没执行。
- **影响**：全新机器装服务端会得到「服务存在但起不来」的状态。
- **本项目策略**：提供 `core.repair_install` 动作，按原项目本应执行的顺序补完：
  `daemon-reload` → `sing-box.sh init` → `systemctl enable` → `systemctl restart` →
  `sing-box.sh check`。不修改原脚本。同时 `core.install.server` 被标为 `experimental`
  并在描述里直接写明该缺陷。
- **建议**：原项目修 `$ARROW` / `close_port` 后，把 `core.install.server` 升为 `verified`。

### 1.2 Sing-box：`batch.sh` 永远退出码 0

- **现象**：`batch.sh:816` 吞掉失败，无论成败都 exit 0。
- **影响**：把退出码当成功判据会误报。
- **本项目策略**：`node.batch_create` 跑完 batch 后**再跑一次** `sing-box.sh check`，
  以校验结果作为成功判据，并把两者分别返回（`generator_exit` / `validate_exit`）。

### 1.3 Sing-box：README 与实现不一致

- README 说 `install.sh update` 和「非交互 batch.sh」，实际都不存在
  （`update` 走 `*) 无效选项`；`batch.sh` 的 `case` 只有 `wipe|main|*`）。
- **本项目策略**：不按 README 调用，按源码实际入口调用，并在审计文档里记录差异。

### 1.4 Xray：`install.sh --status` 会联网

- 它会顺带执行更新检查，不适合作为「只读状态」。
- **本项目策略**：版本读取走 `VERSION` 文件、`.panel/VERSION`、`xrayls version`，
  不使用 `--status`。

### 1.5 Xray：`node.sh delete` 用系统 `xray` 校验

- `node.sh:578` 用 `command -v xray` 判断，而生产机上只有 `$SRV_ROOT/xrayls`。
- **影响**：在只有 `xrayls` 的主机上，删除可能被误判为「xray 未安装」。
- **本项目策略**：`node.delete` 标为 `experimental`，要求确认，并在失败时把原始输出
  原样呈现，方便判断是「原项目拒绝」还是「入口变化」。

### 1.6 Xray：建节点脚本有远程代码执行与共享状态写入

- `conf/<proto>.sh` 会 `source <(curl … One-click-script …)`（`Reality.sh:158-167`），
  并改写共享的 `/root/catmi/catmi.env`。
- **影响**：这是原项目的行为，管理中心无法消除，只能提示。
- **本项目策略**：动作描述里明确写出该副作用；`dry_run` 让操作者在执行前看到完整命令；
  高风险动作要求显式确认。

### 1.7 Hysteria2：规范面板与分发入口漂移

- 功能完整的是 `hy2-panel-b.sh` v2.1.6，但 README 与 `catmihy2` 快捷方式仍指向
  `hy2-panel.sh` v1.1.0。
- **影响**：现场可能是旧布局（单节点、无客户端管理器）。
- **本项目策略**：reader 同时容忍两种布局；`node.create` / `node.delete` 等 pty 动作
  标为 `experimental` 并保存 pty 转录，供操作者核对到底命中了哪个菜单路径。

### 1.8 Hysteria2：卸载会删掉复制进来的真实证书

- `uninstall_hysteria` 会 `rm -rf /etc/hysteria`，其中包含从 `/root/.acme.sh` 等位置
  复制过来的真实证书。
- **本项目策略**：`core.uninstall.server` 标 `critical` + 强制确认 + 强制备份；
  执行前 UI 会显示影响范围提示。
- 2.1 起每个内核 × 每个角色都有独立的卸载动作（`core.uninstall.server|client`），
  全部指向**内核自己的卸载脚本**（PCC 不做任何 rm），并在清单里带 `impact`
  （`deletes` / `keeps`）—— 网页上的确认弹窗和网页终端的确认区都逐条展示，
  数据来自脚本自己打印的清单，不做推断。
- 只有 Hysteria2 例外：上游没有"只卸客户端"的入口（`core.uninstall.client`
  标 `unverified`，它打开的是主菜单 4→4 卸载全部，会连服务端一起清掉）。

### 1.9 Mihomo：`server.sh` 没有 `BASH_SOURCE` 守卫

- `client.sh` 有守卫可以直接 source，`server.sh` 没有：source 会立刻进入菜单并可能 `exit`。
- **本项目策略**：所有调用都是**子进程**，从不 source 原项目脚本；这条规则写进
  `docs/audit/mihomo--core.md` 与 Adapter 约束。

### 1.10 Mihomo：`_ca_regen_sub` 路径错误导致静默无效

- `server.sh:1424-1429`，宣称的订阅重建实际不生效。
- **本项目策略**：不依赖该函数；分享以 Share-Service 为准。

### 1.11 Share-Service：没有原子「重新生成」

- 只能「新建 + 删旧」。
- **本项目策略**：按文档化三步配方实现，并在操作前用 `window.confirm` 说明旧链接会失效；
  删除时把 404 视为「已经不存在」而不是失败。

### 1.12 Share-Service：`panel.sh --ttl` 是小时，HTTP `ttl` 是秒

- **本项目策略**：只走 HTTP API，参数语义在 `manifest` + builtin 里统一为
  「界面按小时输入，API 传秒」（`ttl * 3600`）。

---

## 2. 本项目自身的已知限制

### 2.1 pty 动作是「脚本化敲键盘」，天然脆弱

- 原项目菜单顺序/提示变化会让 pty 动作失败。
- 现状：全部标 `experimental`，保留完整 pty 转录，执行前 dry-run 会打印步骤序列。
- 改进方向：如果原项目以后提供 argv/env 入口，把对应动作改成 `script` 并升为 `verified`。

### 2.2 浏览器内视觉验收未完成

- 运行环境中的浏览器受管理员策略限制（`ERR_BLOCKED_BY_ADMINISTRATOR` /
  `ERR_CONNECTION_RESET`），无法对生产实例做截图验收。
- 已完成的替代验证：`vite build` 通过、`tsc` 零错误、`index.html` 与
  `/assets/*.js|css` 由服务端 200 返回且带 CSP、SPA fallback 正常、
  所有页面调用的 API 均已用 curl 实测返回 200。

### 2.3 执行器需要 root（原「Agent 需要 root」）

- 本机执行器与控制中心的 SSH 目标账号都必须是 root：动作要调用原项目的安装器与 systemd。
- 后果：控制中心被攻破 ≈ 获得被管机 root。缓解措施见 `docs/02-architecture.md`（安全模型）：
  只用 Key 认证 + BatchMode、主机与程序白名单、manifest 有限命令面、全量审计。
- 早期设计的「每个主机一份 Agent 凭据、可轮换」已随 Agent 架构一起删除，因此
  现在靠「专用密钥 + 最小可达范围」控制风险，而不是靠服务端密钥管理。

### 2.4 SSH 主机的「在线」依赖最近一次扫描

- 我们不做常驻心跳（已经取消 Agent）。SSH 主机在最近 5 分钟内成功扫描过才算「可达」，
  否则下发动作会被拒绝并提示先扫描。这是有意的取舍：宁可让用户点一次扫描，
  也不假装一台连不上的机器「在线」。

### 2.5 指标采样没有历史回填

- Agent 每隔一段时间上报一次，控制中心只保留实际采到的点。
  新装的主机在头几分钟趋势图是空的，这是真实状态，没有造假数据。

### 2.6 分享链接的 host 前缀

- Share-Service 返回的是 `/share/<token>` 相对路径，公开基址由它自己的
  `SHARE_PUBLIC_BASE` 决定。本项目不擅自拼接公网域名——如果 Share-Service 设置了
  `SHARE_PUBLIC_BASE`，UI 展示的仍是服务返回的形式，需要在该服务侧配置对外地址。

---

## 3. 建议给原项目（不自行实施）

1. Sing-box：修 `install.sh` 的 `$ARROW` / `close_port`；给 `batch.sh` 一个真实退出码。
2. Xray：`node.sh` 删除校验改用 `$SRV_ROOT/xrayls`；`install.sh --status` 与 `--check-update` 分离。
3. Mihomo：给 `server.sh` 加 `BASH_SOURCE` 守卫；修 `_ca_regen_sub` 路径。
4. Hysteria2：把 `hy2-panel-b.sh` 作为唯一分发入口；为建节点/删除提供 argv 入口；
   卸载时保留复制进来的真实证书（或加 `--keep-certs`）。
5. 全部项目：给关键操作加一个「结构化入口」层（argv 或 env），这样任何控制面都能
   稳定调用，而不必驱动菜单。
