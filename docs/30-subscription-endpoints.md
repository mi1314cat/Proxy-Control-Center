# 30 · 订阅端点对齐行业标准（UA 自适应单端点 + 五个标准订阅头）

| 项 | 值 |
|---|---|
| 分支 | `pcc/2.1-optimization` |
| 触发 | 用户原话："Hiddify…它的这个外文 UI 和分享链接等一些东西，我们都可以借鉴。" |
| 借鉴边界 | **只借思路，不搬代码与文案**。Hiddify 面板是 CC BY-NC-SA 4.0，其 `add_headers()` / 模板一律不复制；本文所有取值、格式与实现都在 PCC 自己的代码里重新表述 |
| 范围 | `server/pcc/api_sub.py`、`server/pcc/subscriptions.py`（用量与 Content-Type）、新增 `tests/test_sub_ua_dispatch.py` |
| 不在本轮 | 每订阅流量统计（库里没有数据源，见 §5）、UI 改动、`web/dist`、依赖变更 |

本文是**实现契约**，不是建议清单：§3 那张行为矩阵就是验收依据，
每条都由 `tests/test_sub_ua_dispatch.py` 锁定。想改这些行为，就要同时改测试，否则会红。

---

## 1. 为什么要这样改（行业真实行为）

改造前 `GET /sub/{token}` 只返回**清单 manifest JSON**：客户端要先读清单、拿 `sync_ticket`，
再挨个去 `/sub/{token}/<kernel>` 取内容。这是给"浏览器/脚本/MCP"看的形态，
**真实代理客户端不这么用**：把订阅链接贴进去，它只发一个请求，期望直接拿到能导入的配置。

Hiddify 这类面板的做法正是**一个端点、按 UA 分发**：同一个 URL，
Clash 拿到 YAML，sing-box 拿到 JSON，v2rayN 拿到分享链接列表。
PCC 采用同一思路，但保留旧行为作为兜底（见 §1.1）。

### 1.1 向后兼容是硬约束

* **UA 识别不出来**（浏览器、`curl`、空 UA、监控脚本）→ 仍然返回清单 manifest JSON，
  逐字节与改造前一致。`/api/mcp`、既有文档、既有测试读的都是这个形态。
* `/sub/{token}/{kernel}` 通道**没有改语义**：照旧要 ticket，照旧按 `format` 给 Content-Type。
* ticket 鉴权、HEAD 只校验不扣额度、`Cache-Control: no-store`、`req.ctx["mount"]` 子路径前缀
  四件事全部保留（§3 有逐条断言）。

---

## 2. UA → 通道 / 格式 映射表

代码里只有**一张表**：`server/pcc/api_sub.py` 的 `UA_CHANNEL_TABLE`
（`(关键词元组, 通道优先级元组)` 的元组表，全小写子串匹配，**首个命中的行生效**）。
没有散落的 if/else；加客户端 = 改这张表。`tests/test_sub_ua_dispatch.py::test_ua_table_is_the_single_source`
会拦住"表里写了不存在的通道"和"关键词没写小写"。

| UA 里的关键词（子串，小写） | 归属客户端 | 可下发通道（优先级） | 依据 |
|---|---|---|---|
| `hiddify` | Hiddify | `sing-box` → `mihomo-all` → `mihomo` → `xray` | Hiddify 的内核是 sing-box 分支（Hiddify-core），原生吃 sing-box 配置；它同时支持 v2ray 订阅链接，所以 URI 列表兜底 |
| `clash` / `mihomo` / `stash` / `surfboard` / `flclash` | Clash 系（Clash.Meta、mihomo、Stash、Surfboard、FlClash、Clash Verge Rev…） | `mihomo-all` → `mihomo` | 这一系只吃 mihomo 配置。`mihomo-all` 是**完整**配置（proxies + proxy-groups + rules，导入即可用），没有聚合产物时才退 `mihomo`（只有 `proxies:` 段） |
| `sing-box` / `singbox` / `sfa/` / `sfi/` / `sfm/` / `sfv/` / `nekobox` | sing-box 系（sing-box、各平台 App SFA/SFI/SFM/SFV、NekoBox） | `sing-box` | 吃 `{"outbounds": [...]}`；NekoBox 的内核就是 sing-box |
| `v2ray` / `xray` / `nekoray` / `shadowrocket` | v2ray/xray 系（v2rayN、v2rayNG、NekoRay、Shadowrocket、xray） | `xray` | 这几个客户端的"订阅"本质就是分享链接列表（明文或 base64）。NekoRay 是 xray 系（与 NekoBox 不是一回事） |
| （无命中） | 浏览器 / `curl` / 空 UA / 未知客户端 | 无 → **清单 manifest JSON** | 向后兼容；也是"人用浏览器点开链接"时该看到的东西 |

**认出了客户端但本次订阅没有它能吃的通道**（例：clash UA 但订阅只勾了 `xray`）
→ 返回清单 JSON，**不把不认识的格式硬塞给客户端**（那比 manifest 更难排查）。
**通道在订阅里、但产物此刻不可用**（503）→ 继续试下一个候选；全都不行也退回清单 JSON。

---

## 3. 行为矩阵（验收依据）

`{t}` = 订阅 token；"标准五头"= §4 的 `Subscription-Userinfo` / `Profile-Title` /
`Profile-Update-Interval` / `Profile-Web-Page-Url` / `Support-Url`（**按有真值才发**的规则）。

| # | UA 类别 | 方法与路径 | 返回内容 | Content-Type | 额外响应头 |
|---|---|---|---|---|---|
| 1 | clash 系（`ClashMetaForAndroid/…`、`mihomo/…`…） | `GET /sub/{t}` | 该订阅里第一个可用 mihomo 通道的配置（`mihomo-all` 优先，其次 `mihomo`） | `text/yaml; charset=utf-8` | `Cache-Control: no-store`、标准五头、`X-PCC-Channel: mihomo-all\|mihomo` |
| 2 | sing-box 系（`SFA/1.11.0 (sing-box 1.11.0)`、`NekoBox/…`…） | `GET /sub/{t}` | sing-box `outbounds` JSON | `application/json; charset=utf-8` | `Cache-Control: no-store`、标准五头、`X-PCC-Channel: sing-box` |
| 3 | v2ray/xray 系（`v2rayNG/…`、`Shadowrocket/…`、`NekoRay/…`） | `GET /sub/{t}` | 分享链接列表（每行一条 URI） | `text/plain; charset=utf-8` | `Cache-Control: no-store`、标准五头、`X-PCC-Channel: xray` |
| 4 | Hiddify | `GET /sub/{t}` | 同 #2（订阅没勾 sing-box 时依次退 #1/#3） | 随所选通道 | 同上（`X-PCC-Channel` 给出实际通道） |
| 5 | 认出了客户端、但订阅没有对应通道 | `GET /sub/{t}` | 清单 manifest JSON | `application/json; charset=utf-8` | `Cache-Control: no-store`、标准五头、`X-PCC-Ticket-Transport` |
| 6 | 认出了客户端、通道产物此刻不可用 | `GET /sub/{t}` | 同 #5（退回清单，不报错） | `application/json; charset=utf-8` | 同 #5 |
| 7 | 浏览器 / `curl` / Python `requests` / **空 UA / 无 UA 头** | `GET /sub/{t}` | 清单 manifest JSON（**与改造前一致**） | `application/json; charset=utf-8` | `Cache-Control: no-store`、标准五头、`X-PCC-Ticket-Transport` |
| 8 | 任意 | `HEAD /sub/{t}` | 空 body，**不扣额度、不签 ticket** | `application/json; charset=utf-8`（沿用框架默认） | `Cache-Control: no-store`、标准五头 |
| 9 | 任意 | `GET /sub/{t}/{kernel}` + `Authorization: Bearer <ticket>`（或 `?ticket=`） | 该通道内容（语义未变） | 按通道 `format`：`xray-uri-list`→`text/plain`、`mihomo-proxies-yaml`→`text/yaml`、`sing-box-outbounds-json`→`application/json`、`hy2-client-json`→`application/json`、`mihomo-config-yaml`→`text/yaml` | `Cache-Control: no-store`、标准五头 |
| 10 | 任意 | `GET /sub/{t}/{kernel}` **无/错 ticket** | 401 `ticket_missing` / `ticket_invalid`、403 `kernel_not_in_ticket` | JSON 错误信封 | — |
| 11 | 任意 | `HEAD /sub/{t}/{kernel}` | 空 body（有 ticket 走完整校验，无 ticket 只校验订阅） | 同 #8 | `Cache-Control: no-store`、标准五头 |

额度语义（与改造前一致，**UA 直连也算一次同步**）：
`GET /sub/{t}` 扣 1 次 `sync_count` 并签发 ticket；UA 直连是用**同一次**签发的 ticket
去兑现内容，不会额外扣额度；`HEAD` 与失败请求不扣。所以订阅只给 1 次额度时，
第二次 `GET /sub/{t}`（无论哪个 UA）都是 `429 quota_exhausted`。

> 说明：`text/yaml` 不是注册媒体类型，但 Clash/mihomo 生态与现有 PCC 一直用它，
> 客户端按扩展而非媒体类型解析，所以保持原样（改造前 `mihomo-all` 通道就是 `text/yaml`）。

---

## 4. 五个标准订阅头

一次性由 `api_sub._std_headers()` 生成，**清单、UA 直连、通道三条下发路径都带**。

| 头 | 取值 | 数据来源（真值） | 取不到时 |
|---|---|---|---|
| `Subscription-Userinfo` | `upload=<n>; download=<n>; total=<n>; expire=<unix>` | `SubscriptionManager.usage(sub)`：`expire` ← `subscriptions.ttl_expires_at`；流量 ← 注入的 `usage_provider(sub)`（若有）或 `subscriptions` 行的 `upload_bytes/download_bytes/total_bytes` 列（现在没有这些列） | **整条不发**（不会出现 `upload=0` 这种假值） |
| `Profile-Title` | 纯可见 ASCII → 原文；否则 `base64:<std base64(UTF-8)>` | `subscriptions.label` | 订阅没有 label → 不发 |
| `Profile-Update-Interval` | `12` | 常量 `api_sub.UPDATE_INTERVAL_HOURS`（PCC 目前**没有**"订阅刷新间隔"这个可配置项，按规范默认半天） | 不会缺（常量） |
| `Profile-Web-Page-Url` | 面板对外地址（绝对 URL，含子路径前缀） | `api_sub_admin.resolve_public_base(ctx, mount)`：站点设置 → `PCC_PUBLIC_BASE_URL` → 自动探测（公网 IP + 端口），并自动补挂载前缀 | 解析不出绝对 `http(s)://` 地址（例如只得到 `/pcc`）→ 不发 |
| `Support-Url` | `https://github.com/mi1314cat/Proxy-Control-Center` | 常量 `api_sub.SUPPORT_URL`，与 `install.sh` 的 `REPO_SLUG`/`REPO_URL` 同源（Python 侧没有第二份，故照抄同一值） | 不会缺（常量） |

**为什么"缺数据就不发"**：客户端会把 `total=0` 读成"流量用完了"、把 `upload=0`
读成"从没上传过"。假值比缺值更有害，所以 `usage()` 只在**真有数**时返回键，
`_std_headers()` 只把返回的键拼进去；四个键一个都没有时整条头都不出现。

`Profile-Title` 的控制字符（`\r`/`\n`/`\t`）也必须走 base64：它们是 ASCII，
但直接塞进响应头就是响应拆分/显示错乱。

新增诊断头 `X-PCC-Channel`（仅 UA 直连路径）如实说明"这一份是用哪个通道下发的"，
出问题时不用猜。

---

## 5. 没做 / 已知限制

1. **每订阅流量统计仍然没有**。`subscriptions` 表只有 `sync_count`；
   `subscription_kernel_stats` 只有 `fetch_count` / `last_fetch_at` / `last_bytes`
   ——`last_bytes` 是**配置下载字节数，不是流量**，拿它冒充 `upload/download` 是造假。
   因此现在只会发 `expire`（订阅设了有效期时），流量三个键要等流量统计接线。
   接线点已经留好：`SubscriptionManager(db, provider, usage_provider=fn)`
   （`fn(sub) -> {upload, download, total, expire}`），`api_sub._manager()` 会从
   `ctx.subscription_usage` / `ctx.usage_provider` / `ctx.sub_usage_provider` 取。
2. **`Profile-Web-Page-Url` 的成本**：站点没配对外地址时，`resolve_public_base()`
   会走一次自动探测（读网卡），与"订阅管理页显示订阅链接"是同一段逻辑。
   客户端按 `Profile-Update-Interval` 12 小时拉一次，频率可忽略；
   如果哪天要接高并发轮询，先给 `resolve_public_base` 加缓存。
3. **`Content-Type` 修正顺带影响了旧通道**：`xray-uri-list` / `mihomo-proxies-yaml` /
   `sing-box-outbounds-json` / `hy2-client-json` 以前全部落到兜底的 `text/plain`，
   现在按真实格式给（`text/plain` / `text/yaml` / `application/json`）。 HY2 正文一直是
   JSON（hysteria 原生段 + mihomo 段 + nodes），旧 format 名 `hy2-client-yaml` 已改名并保留别名。
   这是同一个 `_content_type()` 的补全，UA 直连与通道两条路径因此一致；
   既有测试没有锁定过这四种格式的旧类型（`test_sub_mihomo_all` 锁的是聚合通道 `text/yaml`，未变）。
4. **不做客户端专属 URL 别名**（如 `/sub/{t}?target=clash`、`/clash/{t}`）。
   本轮只做"同 URL 按 UA 分发 + 兼容清单"；要显式强制某格式请用
   `/sub/{t}/{kernel}` 通道。
5. **UA 匹配是子串匹配**，理论上存在误判（例如某个脚本 UA 里恰好含 `clash`）。
   代价可控：误判只会把配置发给一个本来就要配置的客户端；真出问题就把它写进表里排前面。

---

## 6. 怎么验（本次实跑）

```bash
# 本机改完 → 同步到测试服务器 → 容器内跑（不要在本机跑全量）
ssh rn 'bash /root/r6/gate.sh tests.test_sub_ua_dispatch'
ssh rn 'bash /root/r6/gate.sh tests.test_subscriptions tests.test_sub_mihomo_all \
  tests.test_sub_content tests.test_base_path tests.test_security_audit \
  tests.test_client_sub tests.test_sub_ua_dispatch'
```

实测结果：新用例 26 例全绿；连带回归 166 例全绿（`Ran 166 tests … OK`）。

`tests/test_sub_ua_dispatch.py` 覆盖：

* UA 分发：clash→YAML、mihomo→YAML、聚合优先、sing-box 三种 UA→JSON、
  五种 v2ray/xray UA→URI 列表、浏览器/`curl`/空 UA→manifest、无 UA 头→manifest；
* 认出了但没通道 / 通道不可用 → 退回 manifest；
* 五个头：有数据时逐字段正确、**无数据时整条不发**、只有 `expire` 时不补 0、
  非 ASCII `Profile-Title` 是 `base64:` 且能解回原文、子路径挂载下清单 URL 与面板地址都带前缀；
* 兼容：HEAD 不扣额度、`Cache-Control: no-store` 在三条路径上都在、
  通道无 ticket 401、额度 1 次时第二次 429、无效 token 404、撤销订阅 410；
* UA 表本身：通道名合法、关键词小写、优先级与过滤行为符合预期。

测试里的地址一律 `example.com` / `198.51.100.10`，泄漏门禁（`scripts/check_no_env_leak.py`）必须过。
