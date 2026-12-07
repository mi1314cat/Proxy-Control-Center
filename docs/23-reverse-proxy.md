# 23 · 反向代理与子路径部署（Nginx / TLS / WebSocket / 自检清单）

> 适用：把 PCC 放在**已有网站的子路径**后面（`https://host/pcc/`），或放在独立域名后面。
> 本文只讲"怎么配才对"，以及"配错了会看到什么"。所有结论都在 RN 上用真实实例
> （第二端口 + 独立数据目录）+ 本机反代模拟器实测过，证据见文末第 10 节。

---

## 0. 三个最常被问的问题（先给答案）

**① PCC 对路径有什么要求？**

只有一条：**`PCC_BASE_PATH` 必须等于"浏览器地址栏里看到的那段前缀"**，而不是
"Nginx 转发给 PCC 的那段路径"。它只影响**生成出去的 URL**（`<base href>`、
Cookie 的 `Path`、WebSocket 地址、订阅链接）；**入站路由本身是宽容的** ——
带不带前缀都能匹配（`strip_mount()` 对没有前缀的路径是空操作）。

因此：

| 场景 | 正确做法 |
|---|---|
| 反代**保留**前缀（`proxy_pass .../pcc/`） | 设 `PCC_BASE_PATH=/pcc` |
| 反代**剥掉**前缀（`proxy_pass .../`） | 要么设 `PCC_BASE_PATH=/pcc`（值仍是外部前缀），要么让反代传 `X-Forwarded-Prefix: /pcc` |
| 独立域名根路径（`https://cc.example.com/`） | 什么都不用设 |

**② secret path（秘密路径）方案会不会出问题？**

能用，但**它不是安全边界**：路径会被扫描器、访问日志、浏览器历史/密码管理器、
截图、工单、代理/CDN 日志看到。把它当"少挨点扫描"的手段可以，当"认证"不行。
真正的安全要靠：TLS + 强密码 + 登录失败限速（PCC 已内置按 IP 限速，见 §8）+ 可选
的 IP 白名单。**换前缀会让已发出去的订阅链接、书签和老 Cookie 失效**（见 §8.4）。

**③ 和 PCC 的"自带安全路径"会冲突吗？**

**不会 —— 因为 PCC 没有这个东西。** 全仓库检索 `secret / hidden / admin_path / 安全路径`
只有：`server.secret`（主密钥文件，与 URL 无关）、日志脱敏用的键名、以及文档里的
"安全路径"措辞；**没有**"隐藏管理入口 / 秘密后台路径"功能。PCC 唯一的路径类配置
就是 `PCC_BASE_PATH`（挂载前缀，不是秘密）。所以不存在"自定义路径撞上内置路径"，
唯一会"撞"的是**你把 `PCC_BASE_PATH` 和反代实际前缀配成了两个不同的值**（见 §7 第 5 条）。

---

## 1. 先弄清楚：PCC 里"前缀"是怎么用的

| 位置 | 用到的前缀 | 代码 |
|---|---|---|
| 入站路由剥离 | 本请求的有效前缀（宽容：无前缀也放行） | `server/pcc/web.py` `request_mount()` / `strip_mount()` |
| index.html 的 `<base href>` | 同上 | `server/pcc/web.py` `_file_response()` |
| Cookie `Path` | 同上 | `server/pcc/api_auth.py` `_cookie_path()` |
| PTY WebSocket 地址 | 同上 | `server/pcc/api_pty.py`（创建会话返回的 `ws` 字段） |
| 订阅链接 | `site.public_url` → `PCC_PUBLIC_BASE_URL` → 自动探测 + 前缀 | `server/pcc/api_sub_admin.py` `resolve_public_base()` |
| 前端 fetch / 路由 basename | 读 `<base href>` | `web/src/lib/base.ts`、`web/src/lib/api.ts`、`web/src/main.tsx` |
| 终端 WebSocket | 读 `<base href>` + 服务端已带前缀的 `ws` | `web/src/components/Terminal.tsx` |

**有效前缀的优先级**（`server/pcc/web.py` `request_mount()`）：

1. `PCC_BASE_PATH`（显式配置，永远最可信）；
2. `X-Forwarded-Prefix`（仅当 TCP 对端在 `PCC_TRUSTED_PROXIES` 里，默认 `127.0.0.1,::1`）；
3. 都没有 ⇒ 空前缀（站点挂在域名根下）。

> 为什么需要第 2 条：反代剥掉前缀后，上游看到的路径里已经没有那一段，应用**永远
> 猜不出**浏览器地址栏长什么样。实测（§10 的 B0）：只剥前缀、不传这个头，页面能
> 打开但 `<base href="/">` 会把静态资源和 API 全指到宿主根 → **全 404**。

---

## 2. 方式 A（推荐）：反代**不剥**前缀 + `PCC_BASE_PATH=/pcc`

Nginx 把 `/pcc/...` 原样转给上游（`proxy_pass` 末尾也带 `/pcc/`，前缀不变），
PCC 自己剥掉 `/pcc` 后匹配路由。

```nginx
# /etc/nginx/conf.d/pcc.conf
upstream pcc_upstream {
    server 127.0.0.1:8788;
    keepalive 16;
}

server {
    listen 443 ssl http2;
    server_name example.com;                 # 你的宿主域名

    ssl_certificate     /etc/letsencrypt/live/example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/example.com/privkey.pem;

    # 宿主站点自己的东西
    root /var/www/html;

    client_max_body_size 16m;                # PCC 自身请求体上限 4 MiB（见 §7 第 9 条）

    # ---- 子路径入口：/pcc（无尾斜杠）→ /pcc/
    location = /pcc {
        return 301 /pcc/;
    }

    # ---- 网页终端专用：WebSocket 升级必须显式放行
    location /pcc/api/pty/ {
        proxy_pass http://pcc_upstream/pcc/api/pty/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_buffering off;                 # 终端是流式的
        proxy_read_timeout 3600s;            # 空闲终端不要 60s 就断
        proxy_send_timeout 3600s;
    }

    # ---- SSE（任务实时日志）：必须关缓冲
    location /pcc/api/events {
        proxy_pass http://pcc_upstream/pcc/api/events;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        gzip off;                            # 不要压缩 event-stream
    }

    # ---- 其余全部（页面 / 静态资源 / API / 订阅 /sub/…）
    location /pcc/ {
        proxy_pass http://pcc_upstream/pcc/;     # 关键：末尾 /pcc/ = 前缀原样保留
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    # 静态资源长缓存（PCC 的 assets 带内容哈希，可 immutable）
    location ~ ^/pcc/assets/ {
        proxy_pass http://pcc_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        gzip on;
        gzip_types text/css application/javascript application/json image/svg+xml;
        expires 30d;
        add_header Cache-Control "public, max-age=31536000, immutable";
    }
}

# 放在 http {} 里（不在 server 里）
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
```

`/etc/proxy-control-center/server.env`：

```ini
PCC_BIND=127.0.0.1
PCC_PORT=8788
PCC_BASE_PATH=/pcc
PCC_PUBLIC_BASE_URL=https://example.com/pcc     # 订阅/分享链接用；不设也能自动探测+补前缀
PCC_COOKIE_SECURE=1                             # 走 HTTPS 时必须开
PCC_TRUST_PROXY_HEADER=1                        # 需要审计里记真实客户端 IP 时开（默认只信回环）
```

重启：`systemctl restart pcc-server && nginx -t && systemctl reload nginx`。

**为什么推荐 A**：前缀只有一个来源（配置），不依赖反代传头；`<base href>`、Cookie、
WebSocket、订阅链接全部自洽；日志里也能看出"这条请求是从 /pcc/ 进来的"。

---

## 3. 方式 B：反代**剥掉**前缀 + `X-Forwarded-Prefix`

适用于"宿主站点只允许我一个 location，且希望上游完全看不到前缀"的部署。
**必须**告诉 PCC 外面的是什么，否则静态资源/API 会 404（§10 B0 实测）。

```nginx
location /secret-xyz/ {
    proxy_pass http://127.0.0.1:8788/;          # 末尾单个 / = 剥掉 /secret-xyz/
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Prefix /secret-xyz;   # ← 方式 B 的关键一行
    proxy_read_timeout 300s;
}

# WebSocket 同样要单独放行 Upgrade（可以放在同一个 location 里，见 §4）
location /secret-xyz/api/pty/ {
    proxy_pass http://127.0.0.1:8788/api/pty/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Prefix /secret-xyz;
    proxy_buffering off;
    proxy_read_timeout 3600s;
}
```

`server.env`：**不设** `PCC_BASE_PATH`（留空），其余同方式 A。

> **等价写法 B′**：不想加 `X-Forwarded-Prefix` 的话，可以直接 `PCC_BASE_PATH=/secret-xyz`
> 而反代仍然剥前缀 —— PCC 的入站剥离是宽容的（路径里没有该前缀就原样匹配），
> 生成出去的 URL 仍然正确。两种写法二选一，**不要**又剥前缀、又把 `PCC_BASE_PATH`
> 写成另一个值（§7 第 5 条）。

---

## 4. WebSocket（网页终端）必须配 Upgrade —— 这是终端打不开的头号原因

PCC 的终端是**真 PTY + RFC6455 WebSocket**（`/api/pty/sessions/<sid>/ws?ticket=…`，
一次性 ticket）。Nginx 默认按 HTTP/1.0 转发、且会吃掉 `Upgrade`/`Connection` 头，
于是升级请求退化成普通 GET。

**必须同时有三样**：

```nginx
proxy_http_version 1.1;                    # ① 没有它，Upgrade 不可能成功
proxy_set_header Upgrade $http_upgrade;    # ②
proxy_set_header Connection $connection_upgrade;   # ③ 配合 §2 的 map
```

### 失败现象

| 现象 | 说明 |
|---|---|
| 页面右上角显示"终端已断开 / 无法建立 WebSocket"，浏览器控制台 `WebSocket connection to 'wss://…/ws' failed: Error during WebSocket handshake: Unexpected response code: 404` | 反代没转发 Upgrade：请求落到普通路由，PCC 返回 `404 {"error":{"code":"not_found","message":"no route for /api/pty/sessions/…/ws"}}`（实测见 §10 A「漏配 Upgrade」） |
| 101 之后立刻断、终端白屏 | 少 `proxy_read_timeout`/`proxy_buffering off`，或反代在 60s 空闲后主动断开 |
| `403 bad origin` | 反代把 `Host` 改成了上游地址（`proxy_set_header Host $proxy_host`），又没传 `X-Forwarded-Host`，PCC 的同源校验不认。修：`Host $host`（推荐）或补 `X-Forwarded-Host $host` |
| 登录正常、只有终端连不上 | 大概率只给 `/pcc/` 配了普通 location，WS 走的是同一个 location 但缺 ①②③ |

### 排查命令

```bash
# 1) 反代配置里有没有这三行（以及 map）
grep -nE "proxy_http_version|Upgrade|Connection|map \\\$http_upgrade" /etc/nginx/conf.d/pcc.conf

# 2) 绕过反代直连上游，确认 PCC 自己是好的（应看到 101 或 403，绝不是 404）
curl -sv -o /dev/null \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $(head -c16 /dev/urandom|base64)" \
  "http://127.0.0.1:8788/pcc/api/pty/sessions/x/ws" 2>&1 | grep -E "< HTTP|bad origin|not_found"

# 3) 经过反代再试一次：把 8788 换成 https://example.com/pcc
curl -sk -o /dev/null -w "%{http_code}\n" \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $(head -c16 /dev/urandom|base64)" \
  "https://example.com/pcc/api/pty/sessions/x/ws"
# 期望：403（票据无效/Origin 校验，说明升级链路通了）；404 = Upgrade 没配；502 = upstream 不通

# 4) 看 PCC 日志有没有打到这个路径
journalctl -u pcc-server -n 50 | grep -E "pty|ws"

# 5) 浏览器侧：F12 → Network → WS → 看握手响应头里有没有
#    Upgrade: websocket / Connection: Upgrade / Sec-WebSocket-Accept
```

---

## 5. 子路径下的登录 / 分享 / 订阅链接

| 东西 | 行为 |
|---|---|
| **登录** | 登录页就是 `<base>/`（未登录时任何深链都渲染登录页，**没有独立 `/login` 路由**）。登录是 `POST <base>/api/auth/login`，成功后 Cookie `pcc_session`，`Path=<base>/`、`HttpOnly`、`SameSite=Lax`，HTTPS 下再加 `Secure`。**没有服务端 302 跳转**，所以不存在"登录后被跳到宿主根"这类问题。 |
| **登出** | `POST <base>/api/auth/logout`，`Set-Cookie` 用同一个 `Path=<base>/` + `Max-Age=0` 清除（Path 不一致会导致"登出后还在登录状态"）。 |
| **深链刷新** | `GET <base>/cores`、`<base>/cores/hysteria2` 等由服务端 SPA 回退返回 `index.html`（200）。带扩展名的路径（`/assets/x.js`）**不**回退，避免把 HTML 当 JS 返回。 |
| **分享链接** | `/share/<token>` 由**独立的 Share-Service 进程**提供（默认 `127.0.0.1:18789` 一类，端口见 `/etc/proxy-share-service/env`），**不经过 PCC**，所以 PCC 的前缀对它**不生效**。UI 里的分享链接按"当前主机 + 分享服务端口"拼绝对地址。要把它们也放到同一个域名下，需要单独给 Share-Service 配 `location /share/`（或它自己的域名）。 |
| **订阅链接** | `GET <base>/sub/<token>` 由 PCC 提供，链接由 `site.public_url` → `PCC_PUBLIC_BASE_URL` → 自动探测（公网 IP+端口）生成，并**自动补上有效前缀**（`resolve_public_base()`）。清单（manifest）里"每一路内核"的通道地址（`/sub/<token>/<kernel>`）同样带前缀，客户端不会去宿主根取。改前缀 = 旧链接失效，见 §8.4。 |
| **下载** | 内核日志/操作日志导出走 `<base>/api/.../download`（前端已用 `withBase()` 拼），浏览器直接下载，不受子路径影响。 |
| **SSE** | `<base>/api/events`，反代必须 `proxy_buffering off`（否则日志"不刷新"）。 |

---

## 6. TLS 终止（Let's Encrypt）与"上游是明文 HTTP"

推荐拓扑：**Nginx 终止 TLS，上游 PCC 只监听回环的明文 HTTP**。

```bash
# 首次签发（webroot 方式，不占 80 端口）
apt install certbot
certbot certonly --webroot -w /var/www/html -d example.com
# 自动续期由 certbot.timer 负责：systemctl list-timers | grep certbot
```

要点：

1. **上游必须只监听回环**：`PCC_BIND=127.0.0.1`。这样即使反代挂了，面板也不会裸奔在公网明文端口上。
2. **`PCC_COOKIE_SECURE=1`**：反代终止 TLS 时 PCC 自己看不到 HTTPS，必须显式让 Cookie 带 `Secure`
   （`CONFIG.is_https` 也据此判断）。
3. **`X-Forwarded-Proto: $scheme`** 一定要传，否则将来做"仅 HTTPS"重定向或生成绝对链接时会算错协议。
4. **证书不匹配**（`NET::ERR_CERT_COMMON_NAME_INVALID`）：`server_name` 与证书域名不一致，或浏览器访问的是 IP。
   `curl -vI https://example.com/pcc/ 2>&1 | grep -E "subject:|issuer:"` 自查。
5. 明文 HTTP 直连上游 = 密码、会话 Cookie、PTY 内容在**链路上**明文。仅限 `127.0.0.1`/unix socket；
   跨机部署必须走 TLS 或 SSH 隧道。
6. Nginx 侧建议：`server_tokens off;`、`add_header Strict-Transport-Security "max-age=31536000" always;`（确认全站 HTTPS 后再开 HSTS）。

---

## 7. 常见错误对照表（现象 → 原因 → 修法）

| # | 现象 | 原因 | 修法 |
|---|---|---|---|
| 1 | 打开 `/pcc/` 是空白页，控制台一堆 `GET /assets/index-xxx.js 404` | 反代剥了前缀但**没告诉 PCC 外部前缀**（没设 `PCC_BASE_PATH`，也没传 `X-Forwarded-Prefix`），`<base href="/">` 把资源指到宿主根 | 用方式 A；或方式 B 加 `proxy_set_header X-Forwarded-Prefix /pcc;`（§3） |
| 2 | 页面能开，但所有接口 404 / 登录时弹 `Unexpected token '<'` | 同上；另外"既不剥前缀、又没设 base path"时，`/pcc/api/...` 会落到 SPA 回退返回 HTML（实测 §10 C） | 配 `PCC_BASE_PATH=/pcc`（方式 A）或传 `X-Forwarded-Prefix`（方式 B） |
| 3 | 终端打不开，WS 握手 101 失败（404/400） | 缺 `proxy_http_version 1.1` + `Upgrade`/`Connection` | §4 三行 + `map $http_upgrade` |
| 4 | 终端 101 后 60s 空闲就断 | `proxy_read_timeout` 太短 / `proxy_buffering on` | `proxy_read_timeout 3600s; proxy_buffering off;` |
| 5 | 登录"成功"但立刻又回登录页 / 每个接口 401；或 Cookie 出现在宿主站其它应用里 | `PCC_BASE_PATH`（或 `X-Forwarded-Prefix`）与浏览器实际前缀**不一致**：Cookie 写到了错误 Path，浏览器不回传 | 让三者一致：外部 location、`PCC_BASE_PATH`、`X-Forwarded-Prefix` 必须是同一个字符串（大小写、尾斜杠都算） |
| 6 | 静态资源 200、接口 200，但 `/pcc`（无尾斜杠）打不开 | Nginx 的 `location /pcc/` 不匹配 `/pcc` | 加 `location = /pcc { return 301 /pcc/; }` |
| 7 | 深链 `/pcc/cores` 刷新 404 | 反代直接按文件找（例如 `try_files`/静态站点根），没把未知路径交给 PCC；或 PCC 的 `web/dist` 缺失 | 让 `/pcc/` 全部 `proxy_pass` 给 PCC；确认 `web/dist` 存在（`proxyctl diag` 会打印 `web dist: present`） |
| 8 | CSRF 403（`{"error":{"code":"csrf",…}}`） | 前端拿到了会话 Cookie 但 CSRF token 丢失/没带 `X-CSRF-Token`；常见于反代改写了响应、或从两个不同前缀同时访问（一个前缀下登录、另一个前缀下发请求） | 只用**一个**前缀访问；别在同一浏览器里混用 `http://ip:8788/` 和 `https://host/pcc/` |
| 9 | 上传 Logo / 导入配置报 413 | Nginx `client_max_body_size` 小于请求体；PCC 自身请求体上限 **4 MiB**（`_read_body()` 的 `MAX_AGENT_BODY`） | `client_max_body_size 16m;`，并接受 PCC 侧 4 MiB 的硬上限 |
| 10 | 操作日志/内核日志下载超时 | 反代 `proxy_read_timeout` 太短，或 `proxy_buffering` 把大响应攒在内存里 | 对下载路径放长超时、关缓冲；PCC 侧单次最多 1 MiB 并标注截断 |
| 11 | `403 bad origin`（只在终端上） | 反代改了 `Host` 又没传 `X-Forwarded-Host`，PCC 的同源校验认为跨站 | `proxy_set_header Host $host;`（推荐）或补 `X-Forwarded-Host $host;` |
| 12 | 证书不匹配 / `ERR_CERT_COMMON_NAME_INVALID` | `server_name` 与证书域名不一致，或用 IP 访问 | 用证书里的域名访问；`server_name` 对齐；`certbot renew --dry-run` |

---

## 8. "秘密路径"这件事：诚实的安全评估

### 8.1 它属于 obscurity（隐蔽性），不是安全边界

把面板挂在 `https://example.com/9f3c…/` 之类没人猜得到的路径上，**只能减少噪声，
不能阻止任何有目标的人**。会被看到的渠道（按实际泄露概率排序）：

1. **扫描器与路径爆破**：`ffuf`/`gobuster`/`dirsearch` 用几万条字典跑一遍；PCC 的
   `/pcc/` 前缀本身就在常见字典里，随机串也在 `raft-*` 一类字典的枚举范围内（长随机串
   能显著降低命中率，但不是零）。
2. **Nginx / CDN 访问日志**：`$request` 里就是完整路径；日志常被集中到第三方日志平台、
   被 `grep`、被截图、被工单附件带走。
3. **浏览器侧**：地址栏历史与同步、密码管理器的"保存的登录地址"、书签、恢复上次会话。
4. **Referer**：PCC 自己发的是 `Referrer-Policy: same-origin`（跨站不带 Referer），
   但同源页面/用户贴的链接仍可能带出去；从 PCC 点出去的外链也会带上路径。
5. **人的渠道**：聊天记录、工单、截图、录屏、演示。
6. **证书透明日志 / DNS / Shodan / Censys**：泄露的是**主机名**（`cc.example.com`），
   不是路径 —— 这反而说明"换个长路径"挡不住"发现你有这个面板"。
7. **错误页/调试信息**：`404` 页、`Location` 头、JS 里的静态资源路径都可能暴露前缀。

结论：**秘密路径 = 降低被顺手扫到的概率，不能替代认证、TLS、限速**。它也不是"零成本"：
路径一换，所有对外链接、书签、Cookie 全废（§8.4）。

### 8.2 真正该做的（按性价比排序）

| 措施 | 现状 / 做法 |
|---|---|
| **TLS** | 必须。见 §6。明文 HTTP 上密码和会话 Cookie 是裸的。 |
| **强密码** | PCC 强制：≥10 位、至少两类字符、内置常见弱口令黑名单（`security.password_strength_ok()`）。安装器生成的是随机串，并在首次登录时**强制改密**、改完销毁初始凭据文件。 |
| **登录失败限速** | **本次已补上按来源 IP 的锁定**（见 §8.3）。按用户的锁定原本就有（8 次 → 15 分钟）。 |
| **IP 白名单** | PCC 内**没有**应用层白名单（不做，避免运维把自己锁在门外）；在反代层做：`allow 203.0.113.0/24; deny all;`，或只允许 VPN 网段。这是"秘密路径"最有效的替代品 —— 它真的能挡住人。 |
| **减少暴露面** | `PCC_BIND=127.0.0.1`，只让反代能连；不要在公网直接监听 8788。 |
| **审计** | 登录失败/锁定、PTY 打开、订阅创建都写 `audit`/`oplog`；定期看 `auth.login` 的 `failed` 行。 |
| **及时升级** | 反代和 PCC 都保持更新；`/api/setup` 是公开但一次性的（已有管理员后返回 403）。 |
| **不要做的** | 把"长路径"当认证；把面板放在公网明文端口只为省事；多人共用 `admin`。 |

### 8.3 登录失败限速（本次实现，按 IP）

- 语义：同一个来源 IP，**15 分钟窗口内连续失败 10 次** ⇒ 锁 **15 分钟**；锁定期内
  即使密码正确也返回 `429 {"error":{"code":"ip_locked", …}}`。
- 与按用户锁定**并行**：只锁用户的话，撞库脚本换个用户名就能继续试（未知用户名
  根本没有用户行可锁）；只锁 IP 的话，NAT/办公网后面会误伤同事，所以 IP 阈值更高。
- **成功登录会清空该 IP 的计数**（避免历史失败把正常用户拖下水）。
- 每次触发都写审计：`action=auth.login.ip_locked`、`result=failed`、`ip=<来源>`、
  `detail={fails, user, lock_seconds, locks_total}`。
- 可调（`/etc/proxy-control-center/server.env`）：

  ```ini
  PCC_LOGIN_IP_MAX_FAILURES=10   # 窗口内允许的失败次数
  PCC_LOGIN_IP_LOCKOUT=900       # 锁多久（秒）
  PCC_LOGIN_IP_WINDOW=900        # 失败计数窗口（秒）
  # 按用户的（原有）：
  PCC_LOGIN_MAX_FAILURES=8
  PCC_LOGIN_LOCKOUT=900
  ```

- 反代后面记得开 `PCC_TRUST_PROXY_HEADER=1`（且只信回环/可信代理），否则所有请求看起来
  都来自 `127.0.0.1`，按 IP 限速会把整个站点锁死 —— 这是**唯一**需要注意的坑。
  （`PCC_TRUSTED_PROXIES` 默认 `127.0.0.1,::1`；若反代不在本机，必须把它的地址加进去。）
- 想在反代层再加一层：fail2ban 读 nginx 日志里 ` 429 ` 或 ` 401 ` 的状态码即可；
  但别把 `auth.login` 的失败当成"IP 是攻击者"——经过 NAT 时可能是同事手滑。

### 8.4 如果你仍然想用"秘密路径"：正确姿势

1. 反代层用**长随机前缀**（≥16 位随机字母数字，别用单词、别用 base64("admin")）：
   `location /9f3c1a7b5e2d4c60/ { … }`。
2. **不要剥前缀**（方式 A），并让 PCC 的前缀等于它：
   ```ini
   PCC_BASE_PATH=/9f3c1a7b5e2d4c60
   ```
   （或者剥前缀 + `X-Forwarded-Prefix: /9f3c1a7b5e2d4c60`，见方式 B。）
3. 同时把 §8.2 的其它措施配齐 —— 前缀只是"少被扫到"。
4. 知道代价：**换前缀后**
   - 所有书签/历史链接 404；
   - Cookie 的 `Path` 变了 ⇒ **所有人被登出**（要重新登录，这是好事也是"事故"）；
   - 已经发出去的**订阅链接**（`https://host/<旧前缀>/sub/<token>`）全部 404 —— token 本身
     仍然有效，重新生成/重新发一次链接即可；
   - 已经发出去的**分享链接**（`/share/<token>`）**不受影响**（它们在 Share-Service 上，
     与 PCC 前缀无关）；但如果分享服务也换了地址，同样会失效。
5. 别把"秘密路径"写进公开文档、README、镜像标签或群公告；访问日志按需关闭 `$request`
   或降低保留期（但排障时会变难，自己权衡）。

---

## 9. 反代自检清单（8–10 条，逐条勾）

> 把 `https://example.com/pcc` 换成你的实际入口；`-k` 只在自签证书时加。

- [ ] **1. 入口页 200 且 `<base href>` 正确**
      `curl -s https://example.com/pcc/ | grep -o '<base href="[^"]*"'`
      期望：`<base href="/pcc/"`（方式 B 是你的外部前缀）。
- [ ] **2. 静态资源不 404（按浏览器的方式解析）**
      `curl -s -o /dev/null -w "%{http_code}\n" https://example.com/pcc/assets/<index.html 里那个文件名>`
      期望：200。（等价页面动作：打开面板，F12 Console 无红色 404。）
- [ ] **3. 深链刷新不 404**
      `curl -s -o /dev/null -w "%{http_code}\n" https://example.com/pcc/cores`
      期望：200（返回 HTML）。（页面动作：在 `/pcc/cores` 按 F5，页面还在。）
- [ ] **4. API 路径正确**
      `curl -s https://example.com/pcc/api/health` → `{"ok":true,…,"base_path":"/pcc"}`
- [ ] **5. 登录 + Cookie Path 正确**
      `curl -si -X POST https://example.com/pcc/api/auth/login -H 'Content-Type: application/json' -d '{"username":"admin","password":"…"}' | grep -i set-cookie`
      期望：`Path=/pcc/`、`HttpOnly`、`SameSite=Lax`，HTTPS 下还有 `Secure`。
- [ ] **6. 登出清 Cookie（同 Path）**
      `curl -si -X POST https://example.com/pcc/api/auth/logout -b 'pcc_session=…' -H 'X-CSRF-Token: …' | grep -i set-cookie`
      期望：`Max-Age=0` 且 `Path=/pcc/`。
- [ ] **7. WebSocket 升级链路通**
      用 §4 的 `curl` 探针：期望 403（票据/Origin 校验）而**不是** 404。
      （页面动作：内核管理 → 打开终端，能看到原项目菜单并输入。）
- [ ] **8. CSRF 生效（不是被反代绕过）**
      不带 `X-CSRF-Token` 的写请求 → 403 `code=csrf`；带上 → 200。
- [ ] **9. 订阅链接带前缀**
      订阅页创建一条 → 链接形如 `https://example.com/pcc/sub/<token>`；
      `curl -s -o /dev/null -w "%{http_code}\n" <该链接>` → 200。
- [ ] **10. SSE 不缓冲 / 日志能实时刷新**
      打开"操作日志"或跑一个任务，观察日志是否逐行出现（不是跑完才一次性出现）；
      `curl -sN https://example.com/pcc/api/events -b 'pcc_session=…' | head -3` 应能立即出数据。
- [ ] **11. 上游只监听回环**
      `ss -lntp | grep 8788` → 只有 `127.0.0.1:8788`（不是 `0.0.0.0:8788`）。
- [ ] **12. 反代配置语法**
      `nginx -t && systemctl reload nginx`。

---

## 10. 实测证据（RN，真实实例 + 本机反代模拟）

测试拓扑（2026-12-07，RN 本机，**没有动 8788 上的在用实例**）：

| 角色 | 说明 |
|---|---|
| PCC 实例 1 | `127.0.0.1:8789`，`PCC_BASE_PATH=/pcc`，独立数据目录 `/tmp/pcc-bp-test` |
| PCC 实例 2 | `127.0.0.1:8790`，不设 base path，独立数据目录 `/tmp/pcc-bp-test2` |
| 反代模拟器 | 标准库写的 nginx 等价物（前缀保留/剥离、Upgrade 透传、Host 改写、`X-Forwarded-Prefix`），端口 18080–18086 |

本机没有 nginx（`nginx: command not found`），所以逐条复刻了 Nginx 的这几种行为做等价验证；
真实 Nginx 配置见 §2/§3，语义一一对应。

| 组合 | 配置 | 结果 |
|---|---|---|
| **A**（推荐） | 不剥前缀 + `PCC_BASE_PATH=/pcc` | ✅ 入口/静态/深链/登录/Cookie(`/pcc/`)/CSRF/PTY WebSocket 101+双向收发/`Host` 改写时 Origin 不误杀/订阅链接带前缀/登出清 Cookie —— **全通过** |
| **B** | 剥前缀 + `X-Forwarded-Prefix` | ✅ 入口 `<base href="/secret-xyz/">`、静态 200、深链 200、登录、Cookie(`/secret-xyz/`)、PTY WebSocket 101+收发、订阅链接带 `/secret-xyz` —— **全通过** |
| **B0** | 剥前缀 + 什么都不传 | ❌ `<base href="/">` ⇒ `/assets/…` 404、`/api/health` 404（**必须**加 `X-Forwarded-Prefix` 或设 `PCC_BASE_PATH`） |
| **C** | 不剥前缀 + 不设 base path | ❌ `/pcc/api/health` 被 SPA 回退吞成 **HTML 200**（前端 JSON 解析失败）、`/assets/…` 404 |
| **D** | 剥前缀 + `PCC_BASE_PATH=/pcc`，但外部前缀是 `/secret-xyz` | ❌ 入口页 `<base href="/pcc/">`，浏览器去 `/pcc/assets/…` → 404；`/pcc/api/health` → 404（**前缀不一致**的典型现场） |

`A` 的订阅链接实测：`http://<公网IP>:8789/pcc/sub/<token>`；
`B` 的订阅链接实测：`http://<公网IP>:8790/secret-xyz/sub/<token>`（自动探测 + 补前缀）。

> 注：D 里"剥前缀 + 设 base path"本身**不必然**坏 —— 只要 `PCC_BASE_PATH` 等于**外部**
> 前缀（B′），一切正常。真正会坏的是"两边写成不同的值"，以及"既不剥、又不设"。
> 常见的"双重前缀/前缀不匹配"事故，落地到 PCC 上就是这两种形态。

复现脚本与原始日志：`/tmp/basepath/`（`rn_verify.py`、`proxy_sim.py`、`rn-evidence.md`）。
单元/集成测试：`tests/test_base_path.py`（32 项，含前缀剥离、`<base href>` 改写、
SPA 回退、Cookie Path、PTY WebSocket（含前缀与无前缀两种）、`X-Forwarded-Prefix`
（含伪造与非法值）、订阅链接前缀、按 IP 登录锁定）。

---

## 11. 变更与回滚

改前缀（例如 `/pcc` → `/secret-xyz`）的最小步骤：

```bash
# 1) 改 Nginx location 与 PCC 配置（两边必须一致）
sed -i 's|PCC_BASE_PATH=.*|PCC_BASE_PATH=/secret-xyz|' /etc/proxy-control-center/server.env
systemctl restart pcc-server && nginx -t && systemctl reload nginx

# 2) 自检：§9 的 1–12 条
# 3) 重新生成需要对外发布的订阅链接（旧链接 404，token 本身仍有效）
```

回滚：

```bash
cp /etc/proxy-control-center/server.env.bak /etc/proxy-control-center/server.env
cp /etc/nginx/conf.d/pcc.conf.bak /etc/nginx/conf.d/pcc.conf
systemctl restart pcc-server && nginx -t && systemctl reload nginx
```

> 前缀变更**不会**动数据库；`/api`、会话、订阅 token 都还在，只是"对外地址"变了。

---

## 附录：相关配置项

| 变量 | 默认 | 作用 |
|---|---|---|
| `PCC_BASE_PATH` | 空 | 对外挂载前缀（`/pcc`）。只影响生成的 URL，入站路由是宽容的 |
| `PCC_PUBLIC_BASE_URL` | 空 | 生成订阅链接用的对外基址（含前缀）；不设则自动探测 + 补前缀 |
| `PCC_COOKIE_SECURE` | 0 | 反代终止 TLS 时置 1（Cookie 带 `Secure`） |
| `PCC_TRUST_PROXY_HEADER` | 0 | 是否采信 `X-Real-IP`/`X-Forwarded-For`（仅当对端在可信代理列表里） |
| `PCC_TRUSTED_PROXIES` | `127.0.0.1,::1` | 可信反代地址；`X-Forwarded-Prefix` 也只认它们 |
| `PCC_LOGIN_IP_MAX_FAILURES` / `PCC_LOGIN_IP_LOCKOUT` / `PCC_LOGIN_IP_WINDOW` | 10 / 900 / 900 | 按 IP 的登录失败限速 |
| `PCC_LOGIN_MAX_FAILURES` / `PCC_LOGIN_LOCKOUT` | 8 / 900 | 按用户的登录失败限速（原有） |
| `PCC_BIND` / `PCC_PORT` | `127.0.0.1` / `8788` | 上游监听地址（应保持回环） |

相关文档：`docs/03-operations.md`（访问控制与基础反代）、`docs/02-architecture.md`（安全模型）。
