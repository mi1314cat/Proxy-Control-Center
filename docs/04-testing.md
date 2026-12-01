# 验收测试记录

所有结果都来自**真实主机**上的实际执行，不是模拟数据。

- 服务端机：rn（Debian 13 / x86_64），生产代理环境，四个内核 + 分享服务均在运行
- 客户端机：CC（Armbian / aarch64），代理客户端环境
- 控制中心版本：`0.1.0 (atlas)`
- 测试日期：2026-12-01

---
## 1. 安装与部署

| # | 用例 | 结果 | 证据 |
|---|---|---|---|
| 1 | 安装管理中心服务端 | ✅ | `pcc-server.service` active；`[pcc] created administrator 'admin'` |
| 2 | 安装管理中心 Agent | ✅ | `pcc-agent.service` active；`enrolled: agent_id=agent_…` |
| 3 | 同机部署服务端 + Agent（模式 C） | ✅ | 本机 host 记录 `kind=local`，`online=True` |
| 4 | 远程主机成功注册 | ✅ | CC 通过 `--pin` 固定证书注册成功，`online=True` |

安装过程中被真实环境暴露并修复的缺陷（都已回归验证）：

1. `password_strength_ok` 里 `set & str` 的 `TypeError`
2. `--pin` 参数未注册到 argparse
3. 安装摘要把 `0.0.0.0` 当对外地址展示
4. **所有 JSON 响应被双重编码**（`json_response` 先 dumps 再在 `send()` 里又 dumps 一次）
5. Agent 的 `SSLContext` 子类不可用（C 类型不可继承）→ 改为手动指纹校验
6. `conn.timeout` 不可写 → 改 `settimeout()`
7. https 返回裸 socket 却被当成 `HTTPConnection` 使用 → 重写为 `http.client` 连接
8. 注册请求被当成「已签名」发送（未注册时报 `agent is not enrolled`）
9. **主密钥创建竞态**：安装器与服务并发创建出两把不同的钥，导致已注册 Agent 全部
   `credentials unusable` → 改为 `O_EXCL` 原子创建
10. 注册令牌被「响应丢失 + 重试」消耗 → 令牌在有效期内可重试，每次重试轮换凭据

---

## 2. 检测能力

| # | 用例 | 结果 | 实测数据 |
|---|---|---|---|
| 5 | 正确识别四个项目是否安装 | ✅ | rn 上 4/4 + 分享服务全部识别 |
| 6 | 正确识别每个项目的服务端与客户端 | ✅ | rn：5 个服务端实例；CC：4 个客户端实例 + 1 个 mihomo 服务端目录 |
| 7 | 正确读取各自版本 | ✅ | Xray 26.3.27 / Mihomo 1.19.32 / Sing-box 1.14.2 / HY2 v2.12.3 |
| 8 | 正确读取节点 | ✅ | 两台主机合计 **70 个节点**（修复解析器后 Mihomo 单机 44 个）；按 (host, project, role) 分桶 |
| 18 | 对接现有分享服务 | ✅ | 读到 **34 条**（30 有效 / 4 停用），跨 5 个 provider |
| 19 | 正确识别不同内核的分享链接 | ✅ | 按 provider 分组：xray / mihomo / sing-box / hysteria2 / catmi |

关键点：读取全部走文件系统 + systemd + 内核 `version`，**不进入任何交互菜单**。

---

## 3. 真实操作（API → Agent → 原项目）

`scripts/e2e-ops.sh` 输出（节选）：

```
=== 1. xray server config validate
  state=succeeded   $ /root/catmi/xray/xrayls run -test -confdir /root/catmi/xray/conf
                    Configuration OK.

=== 2. mihomo server config validate
  state=succeeded   $ /root/catmi/mihomo/mihomo -t -d /root/catmi/mihomo/conf
                    configuration file …/config.yaml test is successful

=== 3. sing-box server config validate
  state=succeeded   $ bash /root/catmi/sing-box/sing-box.sh check
                    [OK] sing-box check 通过 (全部配置合并合法)

=== 4. share service health          state=succeeded
=== 5. share list                    state=succeeded
                    share index: 34 record(s) across 5 providers
=== 6. config backup (xray)          state=succeeded
                    backup written: …/xray-server-20261201-000357.tar.gz (15589729 bytes)
=== 7. service status (sing-box)     state=succeeded
=== 8. logs (mihomo, 40 lines)       state=succeeded
                    $ journalctl -u mihomo.service -n 40 --no-pager
```

| # | 用例 | 结果 |
|---|---|---|
| 11 | 验证生成配置 | ✅ 三个内核都用**它们自己的**校验器通过 |
| 23 | 配置备份 | ✅ 15.5 MB 归档，含 meta.json |
| 13 | 管理内核服务 | ✅ 见下 |

### 服务管理实测

用一次性单元 `pcc-selftest-dummy.service` 验证 `service.control` 的完整链路
（不触碰生产服务）：

```
start    exit=0 state=active   ok=True
status   exit=0 state=active   ok=True
restart  exit=0 state=active   ok=True
stop     exit=0 state=inactive ok=True
```

测试后单元已删除。

### Agent 离线检测

```
=== before
  cc online=True   local online=True
=== stop pcc-agent on CC, wait 100s
  cc online=False  cores=9        ← 保留最后已知状态
  ALERT: Agent on cc is offline; values shown are the last known state.
=== restart
  cc online=True
```

| # | 用例 | 结果 |
|---|---|---|
| 21 | Agent 离线时 UI 正确显示离线 | ✅ 离线 + 明确提示「显示的是最后已知状态」+ 告警条目 |
| 22 | 任务失败显示完整错误 | ✅ 任务抽屉展示 stderr 与完整 traceback |

---

## 4. 原项目入口调用验证

### 4.1 源码同步（不是复制代码，而是取原项目自己的分发）

```
=== project.sync (sing-box)
  $ git -C /var/lib/proxy-control-center-agent/projects/sing-box fetch --prune --tags origin
  $ git -C … reset --hard origin/main
  HEAD is now at 45c7c57 fix(conf): 协议枚举与带宽方向; QUIC 监听地址; …
  sing-box scripts at 45c7c57672fc3716cba900204d75c7033a07f5dd
```

取得的提交与审计提交一致。

### 4.2 参数映射（dry-run，不执行）

```
=== sing-box node.create DRY RUN
  [dry-run] nothing is executed; this is the exact command:
  $ bash …/src/conf/anytls.sh add
    env SB_BATCH=1 SB_NO_RELOAD=1 SB_SERVER_ADDR=203.0.113.9 SB_LISTEN_ADDR=::
    env SB_BATCH_PORT_START=39091 SB_BATCH_PORT_END=39091
    env SB_BATCH_TRANSPORT=tcp SB_BATCH_CERT=self SB_ROOT=/root/catmi/sing-box

=== xray node.create DRY RUN        → bash …/conf/reality.sh add (X_BATCH=1)
=== hysteria2 node.delete DRY RUN   → pty recipe printed step by step
```

### 4.3 真实建节点（沙箱）

用**原项目脚本** + `SB_ROOT` 指向 `/root/pcc-sandbox-sb`，验证契约真的能生成节点：

```
[OK] AnyTLS 节点添加完成: /root/pcc-sandbox-sb/config/anytls-01.json
[OK] 客户端产物校验通过 (1 个, sing-box check)
anytls://s7gl…@203.0.113.9:39091?sni=…&insecure=1&pinSHA256=iQBY…  #🇺🇸 SB anytls01-TLS

=== kernel validation:  sing-box check -D … -C …   exit=0
=== inbound:  anytls-01.json  anytls  ::  39091
```

| # | 用例 | 结果 |
|---|---|---|
| 9 | 调用原项目创建单节点 | ✅ 沙箱内真实生成，内核校验 exit 0 |
| 10 | 调用原项目全协议批量脚本 | ⚠ 入口与参数已验证（`conf/batch.sh` + `SB_NONINTERACTIVE` 管道）；**未在生产上执行全量生成**，因为会给生产配置目录新增大量节点 |

> ⚠ 副作用记录：原脚本建节点时**自己执行了 `ufw allow 39091`**。
> 测试后已删除该规则。

---

## 5. 未在生产执行的项目（如实说明）

以下操作**代码路径已实现、参数已 dry-run 验证**，但按「不破坏现有运行服务」的要求，
没有在生产环境实际执行：

| 用例 | 原因 | 状态 |
|---|---|---|
| 12 删除生产节点 | 会删掉真实节点 | `node.delete` 已实现（含 pty 与 dry-run），未在生产调用 |
| 14 安装/卸载某个独立客户端 | 会改动 CC 上正在使用的客户端 | 入口已登记并 dry-run 验证 |
| 15 安装/卸载某个独立服务端 | 会改动 rn 上的生产服务 | 同上；Sing-box 还带 `core.repair_install` 补偿 |
| 16 更新项目脚本（生产） | 会替换生产脚本 | `project.sync` 已在 Agent 缓存中真实执行 |
| 17 更新内核二进制（生产） | 会替换生产内核 | 入口已登记，未执行 |
| 20 卸载一个内核后确认其他不受影响 | 需要真实卸载 | 设计上隔离（见下），未做实机卸载 |

关于 20 的隔离依据（代码层面）：

- 卸载动作只针对 `(host, project, role)` 的安装目录与该项目的 systemd 单元
- 证书路径、nginx、分享服务都不在任何卸载动作的删除范围内
- Xray 的 `uninstall_xray.sh` 本身就是「永不删证书」的实现（已审计确认）

---

## 6. 可重复运行

```bash
# 服务端操作链路（校验 / 备份 / 日志 / 分享 / 服务状态）
bash scripts/e2e-ops.sh https://127.0.0.1:8788 /tmp/cj.txt local

# dry-run 参数映射
bash scripts/e2e-dryrun.sh

# 单元测试（51 个用例）
python3 -m unittest discover -s tests -v
```

### 从已发布仓库自举验证

```
$ bash <(curl -fsSL https://raw.githubusercontent.com/mi1314cat/Proxy-Control-Center/main/install.sh) --mode diag
▸ 系统诊断
  系统        : Debian GNU/Linux 13 (trixie)
  Python      : Python 3.13.5
  服务端自检
    version         : 0.1.0 (atlas)
    manifests       : /opt/proxy-control-center/manifests
      - hysteria2 / mihomo / share-service / sing-box / xray   （全部加载）
    users           : 1
    hosts           : 2
    web dist        : present
  Agent 自检
    agent version   : 0.1.0
    secret          : present
    pin             : ce1bce09f19e77da…
```

这一步验证了：raw 拉取安装器 → codeload 下载源码包 → 服务端与 Agent 自检全链路可用。

单元测试覆盖：密码哈希与强度、主密钥原子创建（含竞态）、密钥包装/篡改检测、
Agent 签名（body/路径篡改都必须失败）、路径穿越、脱敏、清单契约
（每个动作的 exec 形态/参数类型/高风险必须确认）、参数注入拒绝、dry-run 不执行、
Mihomo 监听器解析器（indent-0 列表项）、Hysteria2 listen 解析、env 文件解析。

测试脚本只做只读操作与 dry-run；真正会变更的动作需要人工在 UI 上确认后才会下发。
