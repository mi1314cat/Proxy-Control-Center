# 事故记录：多来源导入把客户端配置搞坏（2026-12-04）

## 结论先行

**没有造成数据丢失**，CC 已完整恢复到基线（52 个节点文件 / 65 个 outbound / `sing-box check` OK / 四个服务全 active）。
但这次事故**改变了设计**：PCC 不能无条件把导入交给内核 CLI。

## 发生了什么

1. 我在 CC 上把 `kctl.sh` + 项目的 `src/` 放进 `/opt/sb-client`，让 CLI 通道可用。
2. 第一次 sync 时 CLI 还没生效，走了**回退路径** → PCC 写了 `90-pcc-kc1.json`（19 个去重后的 outbound）。
3. 第二次 sync 走了 **CLI 路径** → `client.sh add` 重新生成了 `90-outbounds.json`（含 22 个来自 RN 的 outbound，tag 是 `SB-*`）。
4. 两个文件并存 → `FATAL unmarshal merged config: duplicate outbound tag: SB-snell01-plain`，客户端配置校验失败。
5. 恢复过程中我**第一次删多了**（按 mtime 删，把被 CLI 重写的 16 个原有节点也删了，52→36），随即从备份恢复，再用 `share-state/sub.json`（65 个 tag 的快照）diff 出真正新增的 3 个（`SB-snell01/02/03-plain`），逐个删除 + 用项目自己的 `client.sh list` 重建 outbounds → **52 / 65，check OK**。

## 根因（两层）

### 第一层：两条写入路径并存

PCC 的片段路径和内核 CLI 路径各写各的，同一个来源被写了两遍。已在代码里修：
- 走 CLI 前后都删掉 PCC 的同名片段（`_drop_pcc_fragment`）。

### 第二层（更本质）：sing-box 的 `add` 对"原生 JSON"不加前缀

`client.sh` 里前缀逻辑在 `if [[ "$src" =~ ^https?:// ]]` + 转换器分支内。
当喂进去的内容**本来就是 sing-box JSON**（正是我们通道的格式）时，tag 原样落地：

```
节点 52 → 55，新增的是 SB-snell01/02/03-plain（和本机既有命名同一套）
```

也就是说：**从第二台服务器导入的节点，会和第一台的节点同名互相覆盖**——正是用户最初担心的那个问题。PCC 的片段路径（按 tag 去重 + 加前缀）反而是对的。

## 修复

`client_sub.cli_import_supported()` 改为**双条件**：

1. 内核声明支持 `client.import`；
2. 内核在 capabilities 里**显式声明** `client.import.isolated = true`。

没有第 2 条就回退到片段路径。sing-box 当前不声明 → 继续走片段路径（已验证正确）。

单测覆盖了两种情形：
- 只声明 supported → **不得**走 CLI；
- 同时声明 isolated → 才允许走 CLI。

## 对四核 CLI 的后续要求

要让某个内核真正走 CLI 导入，它必须先做到"按来源隔离"并在 `capabilities` 里声明：

```json
"client.import": {"supported": true, "isolated": true}
```

- **mihomo**：有 `subscriptions.json` + provider 文件，天然按 provider 隔离 → 具备条件，需要加声明并在真实客户端上验证。
- **xray**：`runtime/subs.json` 记录 `nodes[]`，导入走 xbd → 具备条件，同样需要声明 + 验证。
- **sing-box**：需要上游在**原生 JSON 分支**也应用前缀（`to_sb.py` 已支持 `--prefix`，但那条支路没走到）。属于小范围修改，需你批准。

## 恢复凭据

- 删除前的 19 个节点文件：`/root/cc-kc1-cleanup-183218/`
- 恢复基线用的快照：`/opt/sb-client/share-state/sub.json`（65 tag）
- 结论校验：`node-*.json` = 52、`90-outbounds.json` outbounds = 65、`sing-box check` = OK
