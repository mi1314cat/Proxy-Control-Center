# 配置拉取模型（客户端主动拉）

## 1. 一句话

**服务端产出并托管配置；客户端用一个一次性密钥、一条命令，把四个内核的客户端配置一次拉走。**

服务端不出现客户端的东西，只留一条"谁在什么时候拉了什么"的日志。

---

## 2. 只有四个代理内核

| 类别 | 成员 |
|---|---|
| **代理内核** | Xray、Mihomo、Sing-box、Hysteria2 |
| **独立服务** | 分享服务（Share-Service） |

分享服务**不是**第五个内核。它在 UI 里属于「服务」分组，有自己的页面和状态，
不进内核矩阵、不计入内核数量。

---

## 3. 流程

```
① 管理端                            ② 服务端                       ③ 客户端
   点「生成拉取密钥」  ──────────▶   建任务 bundle.build
                                      Agent 收集四个项目
                                      已生成的客户端产物
                                             │
                                     打包成 bundle 存入密钥
                                            │
                        链接/密钥（只显示一次）│
   把密钥交给客户端  ─────────────────────────▶ proxyctl pull <key>
                                                   │
                                            GET /api/pull/<key>
                                            （严格一次性，立即作废）
                                                   │
                                            各内核落盘 + 打印
                                            原项目导入命令
                                                   │
   面板只看到一条拉取日志  ◀──────────────────────┘
```

---

## 4. 一个链接，四个内核（也可只拉一个）

- 默认：一条密钥包含 **Xray / Mihomo / Sing-box / Hysteria2 全部四个**
- 只拉某一个：生成密钥时取消其余勾选，或拉取时加 `--kernels`

```bash
proxyctl pull <key>                    # 四个内核
proxyctl pull <key> --kernels xray     # 只要 Xray
proxyctl pull <key> --apply            # 落盘后顺带调用原项目的导入命令
```

> `--apply` 目前只对 **Xray** 自动执行（`xbd import-file` → `xbd apply`），
> 因为它是唯一有稳定 argv 导入入口的客户端。其余三个的导入是交互式菜单，
> 工具会把原文命令打印出来，交由你在原项目面板里确认。

---

## 5. 内容从哪来（不重新生成配置）

| 内核 | 来源（原项目自己写出的产物） | 打包格式 |
|---|---|---|
| Xray | `<root>/out/*share*.txt`、`out/share/*.txt` | `uri-list`（vless/vmess/trojan/ss） |
| Mihomo | `<root>/out/*_subscribe.yaml` 的 `proxies:` 片段 | `mihomo-proxies-yaml` |
| Sing-box | `<root>/out/sb_client-all.json`（缺失则合并 `sb_client-*.json`） | `sing-box-client-json` |
| Hysteria2 | `nodes/<name>/share.txt`（回退 `xray/out/hy2_share-*.txt`） | `uri-list`（hysteria2://） |

控制中心**只做三件事**：读这些文件、拼成一个包、一次性下发。
它不解析协议、不生成配置、不改任何原项目产物。

不符合上面形态的产物会被跳过并在日志里写明原因，不会"猜"着拼。

---

## 6. 一次性语义（严格）

| 行为 | 结果 |
|---|---|
| 首次 `GET /api/pull/<key>` | `200` + 完整 bundle |
| 第二次同一个 key | `410 already_used`（带首次使用时间） |
| 已撤销的 key | `410 revoked` |
| 正在构建 | `409 not_ready` |
| 未知 key | `404 unknown_key` |
| 并发两个请求同时拉 | 只有一个成功（`UPDATE … WHERE state='ready'` 原子抢占） |

**每次成功或拒绝都会写一条 `pull_log`**：时间、来源 IP、UA、拉走的内核、字节数、结果。

用过之后 bundle 快照会被清空，避免配置长期滞留在密钥表里。

---

## 7. 局域网分发不受影响（重要）

CC 这类内网客户端机上，原项目自带的分发服务必须继续工作：

| 单元 | 作用 |
|---|---|
| `xbd-share.service` | Xray 客户端配置分发（供局域网设备按 URL 拉） |
| `sb-client-sub.service` | Sing-box 局域网订阅（`/sub/<token>`） |
| `config-share.service` | 配置文件 HTTP 分发 |

本工具**不接管、不重写、不重建**这些产物。它们由原项目在应用新配置之后自己刷新。
`proxyctl pull` 结束时会明确提示这一点。

---

## 8. 为什么不在客户端做"拉取后自动改配置"

因为那等于在本项目里重写一套配置生成逻辑，会和原项目的格式/校验/回滚冲突。
正确做法是调用各项目**自己的**导入入口，让它们各自维护自己的配置文件和分发产物。

---

## 9. API

| 端点 | 说明 |
|---|---|
| `POST /api/pull-keys` | 生成密钥（触发 bundle 构建），body：`{label, kernels?, host_id?}` |
| `GET /api/pull-keys` | 密钥列表（含状态、使用情况） |
| `DELETE /api/pull-keys/{id}` | 撤销（已使用的不允许撤销） |
| `GET /api/pull-log` | 拉取日志 |
| `GET /api/pull/{key}` | **公开**一次性拉取；可选 `?kernels=xray,sing-box` |

密钥在库中只存 SHA-256，明文只在生成时返回一次。
