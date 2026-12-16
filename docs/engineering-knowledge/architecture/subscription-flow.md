# 订阅流（四合一订阅的完整链路）

```text
核验日期：2026-12-04
涉及：PCC 的 subscriptions.py / sub_content.py / client_sub.py / client_apply.py
      + 四个内核的产物格式与导入入口
```

---

## 1. 全链路

```
内核服务端（RN）
  │  各自生成客户端产物（PCC 只读，不生成）
  ├── sing-box : out/sb_client-<tag>.json / sb_client-all.json   → format: sing-box-outbounds-json
  ├── mihomo   : out/*_client-*.yaml（proxies 列表）              → format: mihomo-proxies-yaml
  ├── xray     : out/*_share-*.txt（URI 列表）                    → format: xray-uri-list
  └── hy2      : nodes/<n>/client.yaml（原生段 + mihomo 段）      → format: hy2-client-json
        │
        ▼  sub_content.py（只读、按 mtime 缓存、找不到就 available=false + reason）
   GET /sub/{token}            ← 唯一扣额度的地方（一次同步 = 一次额度）
        │  签发 ticket（60s，绑定本次允许的通道集合）
        ▼
   GET /sub/{token}/{kernel}?ticket=…   ← 不扣额度，只校验 ticket
        │
        ▼  client_sub.py（客户端侧）
   拉取 → 格式校验 → 调用原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚
        │
        ├── 若内核声明 isolated=true → 交给内核原生导入（kctl.sh）
        ├── 否则若可写分片 → PCC 写独立片段（仅 sing-box）+ tag 去重
        └── 否则若客户端布局齐全 → native-cli 直调内核非交互入口（mihomo / xray）
            再不行 → 明确拒绝
```

## 2. 额度与 ticket（`subscriptions.py`）

| 规则 | 说明 | 证据 |
|---|---|---|
| 额度单位 | **一次「同步」**，不是一次 HTTP 请求 | `subscriptions.py:1-10` |
| 扣额度点 | `GET /sub/{token}`（manifest） | 同上 |
| 通道请求 | `GET /sub/{token}/{kernel}` 不扣额度 | 同上 |
| ticket | 60s 有效、绑定通道集合、同步内可复用 | `_TICKET_TTL = 60.0` |
| HEAD / 失败 | **不扣额度** | `subscriptions.py:250` 注释 |
| 原子性 | 单条 `UPDATE … WHERE` + `rowcount=0` 即拒绝 | 同上 |

## 3. 四种产物格式（不许伪装）

`sub_content.py:1-12` 明确规定每个通道**如实标注**格式：

| 通道 | format | 为什么是这个 |
|---|---|---|
| xray | `xray-uri-list` | `xbd import-file` 接受的正是 URI 列表，不是"完整配置" |
| mihomo | `mihomo-proxies-yaml` | Clash 订阅的原生形态（`proxies:` 列表） |
| sing-box | `sing-box-outbounds-json` | 原生节点来源（outbounds 数组） |
| hysteria2 | `hy2-client-json` | JSON 信封（hysteria 原生段 + mihomo 段 + nodes；TLS/ECH/obfs/端口跳跃在原生段里） |

> hysteria2 是唯一给出"完整客户端配置"的通道，其余三个都是"节点列表"。
> 把 URI 列表当"完整配置"展示是错的，PCC 明确避免。

## 4. 客户端应用链（`client_sub.py` → `client_apply.py`）

强制顺序（`client_sub.py:1-6`）：**拉取 → 格式校验 → 调原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚**

### 4.1 线程隔离的硬门禁

```python
# client_sub.py:609-631
def cli_import_supported(kernel):
    cmd = caps["commands"]["client.import"]
    if not cmd.get("supported"): return False
    return cmd.get("isolated") is True
```

背景：2026-12-04 在 CC 上，PCC 片段路径与 sing-box CLI 路径对**同一来源**重复写入
→ `duplicate outbound tag` → 客户端配置损坏（见 `../issues/resolved.md` R-01）。

### 4.2 回退路径与第三优先路径

因为四家里只有 mihomo / xray 声明了 `isolated`，而这两家的 `kctl.sh` **生产机上根本不存在**
（见 `../capabilities/cli-interface.md` §3），所以实际生效的路径是：

- sing-box：PCC 写 `90-pcc-<prefix>.json` 独立片段 + tag 去重
- mihomo / xray：优先走 **native-cli**（T-E1，`client_sub._apply_via_native_cli`）——
  直调内核自带的非交互入口 `client.sh sub <url>` / `xbd node sub <url> <组名>`；
  只有「explicit 客户端根 + 客户端布局 + client 角色」三者齐全才执行，
  服务端布局（V-30）或布局缺失一律拒绝
- 其余情况：明确拒绝，绝不手工拼配置或写单文件覆盖

native-cli 的成功必须能在内核自己的落盘物里复核：mihomo 检查
`conf/providers/<name>.yaml` 真的新增/更新，xray 检查 `runtime/subs.json` 的对应组
有 `nodes[]` 且台账被更新；内核返回 0 但落盘物没变 → 判失败（防假成功）。

## 5. 各内核的客户端导入差异（决定失败模式）

| 内核 | 导入入口 | 失败模式 | 备份粒度 |
|---|---|---|---|
| sing-box | `client.sh add <url>`（需 `SB_SUBS_PREFIX`） | 前缀逻辑只在转换分支内 → 原生 JSON 不加前缀 | 整个 `conf/` + `nodes/` |
| mihomo | `client.sh sub <url>` | provider 文件隔离天然成立；`gen_config` 全量重建 | `config.yaml.bak` |
| xray | `xbd node sub <url> <组名>` | 不传组名 → 只导节点不登记（无法按来源删） | `runtime/` 快照 |
| hysteria2 | 不做（只读） | — | — |

## 6. 已知薄弱点

| 点 | 说明 |
|---|---|
| ticket 只在同步内有效 | 客户端若在 60s 后重试通道，需要重新走 manifest（会再扣一次额度） |
| `sub_content` 的 mtime 缓存 | 内核产物"内容变了但 mtime 没变"（极少数情况）会读到旧内容 |
| sing-box 前缀猜法 | 前缀由 tag 首段推出（如 `SB`）→ 多服务器会撞车（见 `../cores/sing-box.md` §14） |
| 通道不可用时不重试 | 设计如此：返回 `available=false + reason`，绝不静默返回旧内容 |
