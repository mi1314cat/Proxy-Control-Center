# MCP 接入（外部 Agent 用）

> 这一页讲清楚四件事：MCP 端点是什么、怎么开、令牌怎么管、高危工具为什么要"武装"。
> 设计文档在仓库外的 `handoff/design-2026-12-09/mcp-security.md`（§2 凭据、§3 工具、
> §5 审计）；本页只写**现在的实现**，与文档不一致的地方会直接点出来。

## 1. 这是什么

PCC 除了网页面板和 CLI，还提供一个 **MCP 端点**：让 Claude Desktop、Cursor、
自研巡检脚本这类外部 Agent 通过 JSON-RPC 调用同一批能力（看状态、列节点、建设备…）。

```
外部 Agent ──POST /api/mcp（Bearer 令牌）──▶ PCC ──▶ kctl.sh ──▶ 内核
```

三条硬边界，先记住：

1. **工具是白名单**：只认服务端注册表里的工具（`server/pcc/api_mcp.py` 的 `TOOLS`），
   没有"任意路由转发"这类工具；`tools/list` 会按令牌的 scope 和本机角色裁剪。
2. **凭据独立**：只认 `Authorization: Bearer pccmcp_…`，**不接受**网页会话 Cookie。
   拿到令牌不等于拿到浏览器会话的权限。
3. **默认关闭**：库里一条可用令牌都没有时，端点就是 404 —— `GET` 和 `POST` 一样，
   不会用 405 这种"这里有个 MCP"的信号暴露自己。

## 2. 怎么开

### 2.1 网页（推荐）

侧边栏「系统 → MCP 接入」：

1. 「令牌」区点「新建令牌」，填名称、选档位（只读 / 可写 / 最高档）；
2. 弹窗里会给出**一次性明文**，复制到 Agent 配置里（关掉就再也看不到）；
3. 「连接信息」区有端点地址和可直接粘贴的 `mcpServers` 配置示例。

### 2.2 命令行

```bash
proxyctl mcp token create --name claude-desktop --scope ro
# 输出里有 token（pccmcp_ 开头）与 id；明文只打印这一次

proxyctl mcp token list          # 只列前缀/名称/权限，不显示明文
proxyctl mcp token arm --id mcp_xxxxxxxx --minutes 15
proxyctl mcp token revoke --id mcp_xxxxxxxx
```

命令行与网页改的是同一张 `mcp_tokens` 表，两条路都行。

## 3. 连接与手测

端点就是 `POST <站点地址>/api/mcp`；用了子路径挂载时形如
`https://example.com/pcc/api/mcp`（页面上的地址是按当前挂载前缀算好的）。

Agent 配置（Claude Desktop / Cursor 通用的 `mcpServers` 形态）：

```json
{
  "mcpServers": {
    "pcc": {
      "url": "https://example.com/api/mcp",
      "headers": { "Authorization": "Bearer YOUR_MCP_TOKEN" }
    }
  }
}
```

手测一条 `tools/list`（回环地址、示例令牌，照抄能用）：

```bash
export PCC_MCP="http://127.0.0.1:8788/api/mcp"   # 有挂载前缀时改成 .../pcc/api/mcp
export PCC_TOKEN="YOUR_MCP_TOKEN"                # 用网页上刚签发的那条

curl -sS "$PCC_MCP" \
  -H "Authorization: Bearer $PCC_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

成功时长这样（工具数量取决于令牌档位与本机角色）：

```json
{"jsonrpc": "2.0", "id": 1,
 "result": {"tools": [{"name": "pcc.host.status", "description": "…",
                       "inputSchema": {"type": "object", "properties": {}},
                       "annotations": {"readOnlyHint": true, "destructiveHint": false}}]}}
```

调一个只读工具（工具名与参数以 `tools/list` 返回的 `inputSchema` 为准）：

```bash
curl -sS "$PCC_MCP" \
  -H "Authorization: Bearer $PCC_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call",
       "params":{"name":"pcc.host.status","arguments":{}}}'
```

排障对照：

| 现象 | 含义 |
|---|---|
| `404 Not Found`（`GET`/`POST` 都是） | 没有任何未禁用的令牌，端点按设计关闭 |
| `401 invalid MCP token` | 令牌写错 / 已吊销 / 已禁用 |
| `405 POST only` | 有可用令牌，但 `GET` 不是 MCP 的用法（没有事件流） |
| `-32000` + `not_armed` | 最高档工具需要先武装时间窗（见 §6） |
| `-32601 unknown method` | 只支持 `initialize` / `tools/list` / `tools/call` 等少数方法 |

## 4. 令牌怎么管

网页上每个令牌可以：**轮换**、**禁用 / 启用**、**吊销**；命令行的 `create / list / arm / revoke`
是同一套语义。对应接口（`auth="admin"`，仅网页会话，MCP 自己调不到）：

| 动作 | 端点 | 说明 |
|---|---|---|
| 创建 | `POST /api/mcp-tokens` | 响应里的 `secret` 只出现这一次 |
| 列表 | `GET /api/mcp-tokens` | 只有 `id/name/prefix/scopes/...`，**永远不回** secret 或哈希 |
| 轮换 | `POST /api/mcp-tokens/{id}/rotate` | 同 id 换 secret，旧 secret 立即失效 |
| 禁用/启用 | `POST /api/mcp-tokens/{id}/disable` | `{"disabled": true|false}`（文档 §2.5 未定义，本轮补） |
| 吊销 | `DELETE /api/mcp-tokens/{id}` | 从表里删除，下一次调用立即 401 |
| 武装 | `POST /api/mcp-tokens/{id}/arm` | `{"minutes":15}`，收敛在 1..60 分钟 |

`GET /api/mcp/status`、`GET /api/mcp/calls` 也是本轮补的只读接口（设计文档未定义），
前者给端点地址/武装状态/工具清单，后者读调用日志。

### 4.1 现状（如实说，别当成缺陷）

现有 `mcp_tokens` 表只有 12 列，设计文档 §2.3 里写的
`expires_at / revoked_at / role / use_count / allowed_cidrs / suspended_at` **都不存在**，
本轮也不做 schema 迁移。因此：

- **没有有效期**：令牌不会自动过期，靠"用完就轮换 / 吊销"来收口；
- **没有 IP 白名单**：不绑定来源地址；
- **没有软吊销**：吊销 = 删行（`mcp_calls` 里冗余存了 `token_name`，审计仍可对账）；
- **没有按角色绑定**：同一台实例上的令牌只受实例角色限制（client 实例不注册服务端工具）。

页面上的令牌列表会如实标出这几点，不做假的"过期时间"输入框。

## 5. scope 与 risk

令牌的 `scopes` 取 `ro / rw / admin`，隐含关系 `ro ⊂ rw ⊂ admin`：

| 档位 | 语义 | 能做的最大事 |
|---|---|---|
| `ro` | 只读观测 | 看状态、节点、日志、延迟、审计 |
| `rw` | 可逆改动 | 建节点、启停内核、同步已有订阅 |
| `admin` | 主机级 / 不可逆 | 删节点、安装或升级内核；**且必须先武装** |

两个容易混的点：

- **`admin` 是 MCP 自己的最高档，与网页登录用户的 `admin` 角色不是一回事**；
- `rw` **不**覆盖删节点 / 装内核 / 升内核 —— 这三件事只挂在 `admin`，且要武装。

每个工具还带 `risk`（`low / medium / high / critical`）。`high` 与 `critical` 的工具
要求回显 `confirm`（例如 `install:server:xray`），`admin` 档工具还额外要求武装时间窗。

## 6. 武装（arm）：高危工具的时间窗

**武装不是永久开关**，它只给 `admin` 档工具开一个到期自动失效的时间窗：

```bash
proxyctl mcp token arm --id mcp_xxxxxxxx --minutes 15
```

- 单次最长 60 分钟（默认 15），到点自动失效；
- 只对 `admin` 档令牌有意义（`ro / rw` 档没有 admin 工具可调，接口会直接拒绝）；
- 每次武装都写一条审计 `mcp.token.arm`；
- MCP 自己**没有**续期工具 —— 如果 Agent 能自己续，这道闸就等于没有。

网页上「MCP 接入 → 令牌」会显示哪条已武装、还剩多久（倒计时），并给出等价命令；
武装按钮固定 15 分钟，弹窗里写清后果。

## 7. 审计与调用日志

- 每次调用（含 `tools/list`、被拒绝的调用、鉴权失败）都写一行 `mcp_calls`
  （工具、结果、错误码、耗时、JSON-RPC id、来源 IP 等）；
- 写工具 / 高危工具同时写 `audit`（`mcp.tool.<tool>`），凭据管理写
  `mcp.token.create / rotate / disable / enable / revoke / arm`；
- 网页「调用日志」读 `GET /api/mcp/calls`，支持 `limit / offset` 与 `tool / result` 过滤，
  来源 IP 在服务端就脱敏成 `a.b.*.*`；
- `mcp_calls` 按 30 天清理、`audit` 按 180 天清理（都在 `db.prune` 里）。

**审计的边界**：`mcp_calls` 与 `audit` 都在本机 SQLite，root 能改能删。它的定位是
"归因与复盘"，不是"防 root 的不可否认证据"。

## 8. 自测清单

```bash
# 1) 没令牌时端点必须 404（不是 405）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8788/api/mcp

# 2) 签发一条只读令牌（网页或 CLI 都行），再手测 tools/list（见 §3）
# 3) 用 admin 档令牌调 pcc.core.upgrade，未武装时应回 not_armed
# 4) 武装后重试，调用应进入执行；等待到期后再次调用应回到 not_armed
# 5) 吊销令牌，下一次请求立即 401
```

单元测试：`tests/test_mcp_token.py`（凭据底座）、`tests/test_mcp_endpoint.py`
（协议端点与审计）、`tests/test_mcp_admin.py`（本轮的管理接口与调用日志）、
`tests/test_mcp_page.py`（页面接线）。
