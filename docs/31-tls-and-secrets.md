# TLS、反代信任边界与 CC 订阅凭据静态保护

本文是 PCC Web（8788）与 Share-Service（9443）的传输/密钥加固说明。
所有示例域名、IP、路径均为占位值；不要把真实服务器信息写进仓库。

## 1. PCC 原生 TLS 与 `PCC_TLS_MODE`

PCC 默认仍是 `auto`：**不强制 HTTPS**，现有 HTTP 部署不会失联。

| 配置 | 取值 | 行为 |
|---|---|---|
| `PCC_TLS_CERT` / `PCC_TLS_KEY` | 文件路径 | 两者必须同时给；启动时校验存在、可读、PEM 可解析、证书/私钥 SPKI 配对、未过期、未生效 |
| `PCC_TLS_MODE` | `auto`（默认） | 配了配对证书就启用原生 TLS；没有证书时允许 HTTP，但公网/非回环绑定会打印启动警告 |
| | `require` | 非回环绑定无原生 TLS → 拒绝启动（退出码 3）；回环绑定要求 `PCC_BEHIND_PROXY=1` |
| | `off` | 显式禁用原生 TLS（即使配了证书也忽略，打印警告），应急 HTTP 回退 |
| `PCC_TLS_DOMAIN` | 可选域名 | 启用时校验证书 SAN/CN 覆盖该域名（例如 `pcc.example.com`） |
| `PCC_HSTS_MAX_AGE` | 秒，默认 `15552000`；`0` 关闭 | 仅对 HTTPS 响应发送 `Strict-Transport-Security` |
| `PCC_HSTS_INCLUDE_SUBDOMAINS` | `0/1` | HSTS 是否带 `includeSubDomains`（默认关） |
| `PCC_COOKIE_SECURE` | `0/1` | 显式要求会话 Cookie 带 `Secure`（反代终止 TLS 时用） |
| `PCC_TRUST_PROXY_HEADER` | `0/1` | 仅当 TCP 对端位于 `PCC_TRUSTED_PROXIES` 时采信 `X-Real-IP`/`X-Forwarded-For` **和 `X-Forwarded-Proto`** |
| `PCC_TRUSTED_PROXIES` | 逗号分隔，默认 `127.0.0.1,::1` | 可信反代地址；默认只信任回环 |

行为要点：

- **证书/私钥有问题就拒绝启动**（退出码 3），不会静默退回明文 HTTP。
  只配一半、缺失、不配对、过期、域名不覆盖都会被拒绝；`install.sh --tls-existing/--self-signed`
  写入前也会先跑同一套 `cert_preflight.py`。
- **Cookie `Secure` 自动跟随请求**：原生 TLS 连接，或可信反代发来
  `X-Forwarded-Proto: https` 时，会话 Cookie 自动带 `Secure`（即使 `PCC_COOKIE_SECURE=0`）。
  普通 HTTP 请求不改变现有行为。
- **HSTS 只在 HTTPS 响应上发**；默认一年，可设 `PCC_HSTS_MAX_AGE=0` 关闭。
  所有响应补 `Permissions-Policy`，原有 `X-Content-Type-Options` /
  `Referrer-Policy` / `X-Frame-Options` 保留。
- **启动警告**：绑定非回环地址且无原生 TLS 时打印明文传输警告；
  `PCC_TLS_MODE=require` 时改为拒绝启动。
- 反代必须把 `X-Forwarded-Proto $scheme`、`X-Real-IP`、`X-Forwarded-For` 传到上游；
  不在 `PCC_TRUSTED_PROXIES` 里的客户端伪造这些头不会被采信。

## 2. RN 现有 Nginx（Docker 容器）接入建议

RN 当前形态是 `nginx:alpine` 容器（host 网络），宿主配置在
`/home/web/conf.d`、证书在 `/home/web/certs`，分别挂载到容器
`/etc/nginx/conf.d`、`/etc/nginx/certs`；宿主 `/etc/nginx` 不存在。
**不要**用“宿主 `/etc/nginx` 是否存在”判断；也不要让脚本自动改用户 Nginx。

推荐顺序：

1. 先只读确认：`docker exec nginx nginx -t` 与现有站点配置。
2. 把证书放到 `/home/web/certs/`（占位文件名 `pcc.example.com.crt` /
   `pcc.example.com.key`，key 权限建议 `0640 root:<nginx组>` 或 `0600`）。
3. 在 `/home/web/conf.d/` 新增独立站点文件（示例，全部为占位值）：

```nginx
# /home/web/conf.d/pcc.example.com.conf
server {
    listen 443 ssl http2;
    server_name pcc.example.com;

    ssl_certificate     /etc/nginx/certs/pcc.example.com.crt;
    ssl_certificate_key /etc/nginx/certs/pcc.example.com.key;
    # 仅确认全站 HTTPS 后再加 HSTS（PCC 自己也会发）

    location / {
        proxy_pass http://127.0.0.1:8788;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 300s;
    }
}
```

若坚持子路径 `https://example.com/pcc/`，沿用 `docs/23-reverse-proxy.md` 的
方式 A：PCC 侧设 `PCC_BASE_PATH=/pcc`，Nginx `proxy_pass http://127.0.0.1:8788;`
（不剥前缀）并 `PCC_PUBLIC_BASE_URL=https://example.com/pcc`；
`PCC_COOKIE_SECURE=1` 与 `PCC_TRUST_PROXY_HEADER=1` 一并配置。

4. `docker exec nginx nginx -t && docker exec nginx nginx -s reload`。
5. 验证新地址 200、登录 Cookie 带 `Secure`、旧 HTTP 入口仍可用（回退期）。
6. 确认后再把 PCC 监听收回到 `PCC_BIND=127.0.0.1`（`PCC_BEHIND_PROXY=1`），
   或在保持回环反代的同时使用 `PCC_TLS_MODE=require` 防误开放。
   **不要一步同时切 Nginx + 改监听 + 改 Cookie 前缀**；保留 HTTP 回退直到新入口验收。

Share-Service（9443）同理，推荐用 Nginx 443 终止 TLS 后反代到
`http://127.0.0.1:9443/share/`（模板见 Share-Service `docs/TLS.md`），
确认旧 `http://<server>:9443/share/<token>` 链接迁移完成后，再考虑把
`SHARE_BIND` 收紧到 `127.0.0.1`。改动前备份 `/home/web/conf.d`、
`/home/web/certs` 与 `/etc/proxy-share-service/env`。

## 3. CC 订阅凭据静态加密

CC 的订阅来源与 token 存在 SQLite `settings` 表的 `client.subscriptions`
（多来源 JSON，`sources[].url/token`）和遗留的 `client.subscription`。

实现（`server/pcc/atrest.py` + `client_sub.py`）：

- 使用**本机已有**的每装机主密钥 `/etc/proxy-control-center*/server.secret`
  （由 `security.load_or_create_master_key` 首次创建，`0600` root-only；
  不再新建第二把密钥）；
- 每个值用随机 `nonce` 生成独立上下文，`security.wrap_secret`
  （HMAC-SHA256 keystream + 16 字节 tag，认证加密）封装，存储为
  `{"pcc_atrest":1,"alg":"...","nonce":"...","data":"..."}`；
- 旧明文 JSON **读取时自动识别并迁移为密文**；启动时 `migrate_settings()`
  会对两个键做一次迁移；加密/迁移失败不破坏原值读取；
- 密文 MAC 校验失败时只记录 `settings decode failed key=...`（不含密文/token/密钥），
  不把损坏数据当配置返回；
- `PCC_SETTINGS_ENCRYPTION=auto|off|required`（默认 `auto`）。`off` 为显式
  兼容回退；`required` 在加密不可用时让保存失败而不是落明文。

运维注意：

- **备份/恢复必须同时带上 `server.secret` 与 `pcc.db`**；只恢复 DB 会无法解密订阅来源。
- 主密钥不在仓库里（`.gitignore` 已忽略 `server.secret`），日志不输出密钥明文。
- SQLite 开启 WAL 时，旧明文页可能短暂存在于 `pcc.db-wal`/页缓存；
  迁移完成后在合适窗口做一次 `PRAGMA wal_checkpoint(TRUNCATE)` 并确保
  `pcc.db*` 仍为 `0600`、数据目录 `0700`（`install.sh` 的 `tighten_data_perms` 已做）。
- 回滚：旧版代码读不了加密值。回滚前先把两个 settings 键用
  `PCC_SETTINGS_ENCRYPTION=off` 重新保存（明文）或同时回滚到迁移前备份；
  不要只回滚代码。
