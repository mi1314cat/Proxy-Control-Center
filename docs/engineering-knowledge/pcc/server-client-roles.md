# PCC 双角色模型（Server / Client）

```text
项目：Proxy-Control-Center
核验 commit：4f40a2d
最后核验：2026-12-04
证据：server/pcc/role.py、selfhost.py、config.py；真机 RN/CC
```

## 1. 规则

同**一份代码**，两种**互斥**运行角色。角色在安装时写入 `PCC_ROLE`
（`/etc/proxy-control-center/server.env` 或 `/etc/proxy-control-center-client/client.env`），
运行期只读。**不允许同一台机器同时安装两种角色**（`role.py:1-11`）。

非法 `PCC_ROLE` 一律**拒绝启动**，不降级（`role.py:current()`）。

## 2. 能力矩阵（`role.py:19-62`，代码原文）

| 能力 | server | client |
|---|:--:|:--:|
| `resources.local` | ✅ | ✅ |
| `cores.server.read/control/edit` | ✅ | — |
| `cores.client.read/control/edit` | — | ✅ |
| `batch.deploy`（四核一键全协议部署） | ✅ | — |
| `certs.scan` | ✅ | — |
| `nginx.integrate` | ✅ | — |
| `nodes.manage`（服务端节点增删） | ✅ | — |
| `share.manage`（Share-Service 分享） | ✅ | — |
| `subscription.issue` / `revoke` / `logs` | ✅ | — |
| `hosts.manage`（本机信息，不再纳管远端） | ✅ | — |
| `subscription.consume` / `sync_one` | — | ✅ |
| `client.import` / `validate` / `apply` / `rollback` | — | ✅ |
| `egress.read` / `set` / `test` | — | ✅ |
| `lan.read`（只读展示原项目 LAN 分发状态） | — | ✅ |

两种角色共享（`role.py:SHARED`）：`auth.self`、`system.info`、`logs.read`、
`tasks.read`、`pty.native`。

> 注意：**Server 没有 `client.*`，Client 没有 `nodes.manage`/`share.manage`**。
> 这是刻意的：服务端不装客户端内核，客户端不建服务端节点。
> 判定入口是 `role.allowed()`，UI 裁剪只是第一层，API 会二次拒绝。

## 3. 真机部署事实（2026-12-04）

| 项 | RN（server） | CC（client） |
|---|---|---|
| 主机 | <server-host> / Debian 13 / x86_64 | <client-os> / <client-os> / aarch64 |
| 单元 | `pcc-server.service` | `pcc-client.service` |
| 安装目录 | `/opt/proxy-control-center` | `/opt/proxy-control-center-client` |
| 数据 | `/var/lib/proxy-control-center` | `/var/lib/pcc-client` |
| env | `/etc/proxy-control-center/server.env` | `/etc/proxy-control-center-client/client.env` |
| 监听 | `0.0.0.0:18788` + TLS | `0.0.0.0:8788` HTTP |
| 对外基址 | `https://<host>:18788` | `http://<host>:8788` |
| 托管内核 | sing-box / xrayls / mihomo / proxy-share-service / **hysteria2（`hysteria-server@rnhy2-1`）** | sb-client / xray-client / mihomo-client |
| 未装/未配置 | — | hysteria2 客户端（二进制存在但服务未启用、无 `hy2_client` 目录） |

## 4. 单机身份（`selfhost.py`）

- 只有一个 host 记录：`id='local'`，`kind='local'`，`transport='local'`
- 幂等建立/刷新主机名、IPv4/IPv6、OS、arch
- metrics / cores / nodes 都以这个 `host_id` 归属
- 旧库中其它 hosts 行保留但不参与业务

## 5. 数据流（角色视角）

```
RN (server)                                CC (client)
四个内核服务端 + Share-Service             四个内核客户端
      │                                          ▲
      │  读内核自己的产物                          │ 拉取
      ▼                                          │
  sub_content.py ──► 四合一订阅 /sub/{token} ─────┘
                     （ticket + 额度）      client_sub.py
                                                │ 校验 → 备份 → 原子替换 → 重启
                                                ▼
                                          本机内核配置
```

## 6. 已知不对称

| 不对称 | 说明 |
|---|---|
| hysteria2 只有 server 侧有完整面板 | client 侧 PCC 不做写操作（产品决策，见 `../decisions/architecture-decisions.md`） |
| 客户端新增 `client.import` 能力 | 但受 `isolated` 硬门禁约束，见 `../capabilities/cli-interface.md` |
| server 侧仍有 `hosts.manage` | 语义已窄化为"本机信息"，见 `../issues/unverified.md` U-05 |
