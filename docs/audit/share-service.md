# Share-Service — Control-Plane Invocation Audit

- Repo: `/root/deepseek/audit-pcc/Share-Service` (GitHub `mi1314cat/Share-Service`, branch `main`)
- Files audited: `README.md`, `install.sh`, `panel.sh`, `src/share_service.py`, `client/share_client.py`, `docs/INTEGRATION.md`
- Files were **read only**; nothing in the repo was modified.
- Versions: service `VERSION = "1.1.0"`, `API_VERSION = 1` (`src/share_service.py:68-69`). All commits are dated `2026-10-09` (`6595d7f` v1.0.0 → `6a358c6` file sharing → `9cd5584` providers/file column).

---

## 1. Architecture

### 1.1 Process

Single-file Python 3, **standard library only**, `ThreadingTCPServer` HTTP/1.1 (`src/share_service.py:66,400-402,812-828`). One process, one port, dual-stack. It is a *byte container*: it never parses `content`, and contains no `if provider == …` branch (`README.md:34-36`, `src/share_service.py:5-22`).

- Bind: `SHARE_BIND` default `"::"` (`:76`); `try_bind` tries `::` (with `IPV6_V6ONLY=0`, so IPv4 too) then `0.0.0.0` (`:812-839`).
- Port: `SHARE_PORT`, default **9443** (`:73`), with **port avoidance**: if bind fails it scans `port+1 … port+SHARE_PORT_SCAN(200)` (`:83,889-903`) and writes the actual port to `SHARE_PORT_FILE` = `/run/proxy-share-service/port` (`:79,842-848,905`).
- State dirs: `SHARE_DATA_DIR` default `/var/lib/proxy-share-service` (`:72`), `shares/` and `.share.lock` under it (`:191-192`).
- Auth file: `SHARE_ADMIN_TOKEN_FILE` default `/etc/proxy-share-service/admin.token` (`:77-78`).
- Admin source restriction: `SHARE_ADMIN_LOOPBACK_ONLY` default `1` (`:81`); peer must be `127.0.0.1`, `::1`, `127.*`, `::ffff:127.*` (`:432-435`).
- Auto-clean thread: `SHARE_AUTO_CLEAN=1`, `SHARE_CLEAN_INTERVAL=300`, `SHARE_CLEAN_GRACE=0` (`:98-100,318-394`).
- Also usable as a one-shot CLI: `--port`, `--data-dir`, `--print-port`, `--cleanup`, `--dry-run` (`:851-882`).

### 1.2 HTTP API — endpoints, auth, purpose

| Method | Path | Auth | Purpose | Code |
|---|---|---|---|---|
| GET | `/api/v1/health` | none | status, `version`, `api_version`, `port`, `types`, `max_content_bytes`, `max_file_bytes`, `admin_configured`, per-provider counts | `:486-509`, route `:770-771` |
| GET | `/share/<token>` | none (token *is* the secret) | serve content; 200 / 404 / 410 / 503 | `:512-559`, route `:781-782` |
| HEAD | `/share/<token>` | none | existence probe, **does not consume a use**, real `Content-Length` | `:547-552`, `do_HEAD :765-766` |
| POST | `/api/v1/shares` | Bearer + loopback | create; 201 + metadata view | `:562-662`, route `:785-790` |
| GET | `/api/v1/shares?provider=P[&type=T]` | Bearer + loopback | list (provider **required**, else 400) | `:665-679`, route `:772-775` |
| GET | `/api/v1/shares/<token>?provider=P` | Bearer + loopback | single metadata (no content, has `content_sha256`) | `:682-691`, route `:776-780` |
| PUT | `/api/v1/shares/<token>` | Bearer + loopback | update `content`/`content_type`/`content_encoding`/`filename`/`meta`/`enabled`/`max_uses`/`used_count`/`ttl` | `:694-749`, route `:792-798` |
| DELETE | `/api/v1/shares/<token>?provider=P` | Bearer + loopback | delete (provider required) | `:752-762`, route `:800-806` |

Auth implementation: `Authorization: Bearer <admin.token>` compared with `hmac.compare_digest` (`:437-447`). Missing/empty token file ⇒ management API rejects everything (`:441-443`, warn at `:909-911`). Any other path ⇒ `404 not found` (`:783`).

Status codes: 400 bad request / invalid provider / invalid type / invalid base64; 401 unauthorized (incl. non-loopback); 404 not found (also used for provider mismatch, deliberately not 403 — `README.md:242-243`); 409 token already exists (`:635`); 410 disabled/expired/used-up (`:529-534`); 413 body or content too large (`:468-470,565,587`); 503 content unavailable (`:536-538`).

### 1.3 Token format

- **Share token**: 32 lowercase hex chars, `secrets.token_hex(16)` = 128 bits (`:638`), validated by `TOKEN_RE = ^[0-9a-f]{32}$` (`:102`) before being used in a path (path-traversal guard).
- Client may supply `token` (lowercased, `:628-636`) **only for migration**; uniqueness is then enforced across *all* providers (`:632-636`, 409 otherwise). Because tokens are globally unique, `/share/<token>` resolves by scanning provider dirs (`:517-526`).
- **Admin token**: 64 hex chars from `openssl rand -hex 32` (fallback `head -c 32 /dev/urandom | od`), file mode `0600`, dir `/etc/proxy-share-service` mode `0700` (`install.sh:191-199,189`).

### 1.4 TTL / max_uses semantics

- `ttl` is **seconds**; `0` ⇒ `expires_at = 0` ⇒ **permanent** (`:602-607,623`).
- `expires_at` (absolute epoch) **overrides** `ttl` (`:609-623`); needed to migrate already-expired shares — otherwise `ttl = old_exp - now` clamps to 0 and resurrects them as permanent (documented bug, `:609-614`).
- `max_uses = 0` ⇒ unlimited; `used_count` increments only on a real `GET` of a servable record, **before** the body is written (`:554-559`); `last_used_at` updated at the same time. `HEAD` never consumes (`:547-552`).
- Effective state: `disabled` > `expired` > `used_up` > `active` (`:276-286`).
- Revocation without deletion: `enabled=false` via PUT (410, never auto-deleted — `:332-333`).
- Auto-clean deletes records that are **expired** or **used-up** only; disabled records are kept (`:318-366`, `:94`). Consequence: a used-up share returns 410 only until the cleaner runs (≤300 s), then 404 (`docs/INTEGRATION.md:211-212`).
- Update-side TTL: `PUT … {"ttl": N}` recomputes `expires_at = now + N`, `0` ⇒ permanent; **`expires_at` is accepted by create but not applied by update** (`:745-747`; `panel.sh:451` even sends it — it is silently ignored).

### 1.5 Providers table (isolation boundary)

`provider` is a free-form label constrained to `^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$` (`LABEL_RE :104`) because it becomes a **directory name** (`:211-216`). Isolation rules:

- list/delete/get **require** `provider`; omitting it is 400, deliberately not "list all" (`:667-670,684-686,754-756`; rationale `:669`).
- Delete with the wrong provider ⇒ 404 (not 403) so existence is not leaked (`:757-760`).
- Cross-provider "list everything" exists **only** in `panel.sh`, by reading `/api/v1/health` for provider names and merging per-provider queries locally (`panel.sh:340-361`).

Known providers in practice: kernel providers (`mihomo`, `sing-box`, `xray`) and the special `file` provider for generic file shares (`:78-79,112-114`, `panel.sh:503`).

`type` ∈ `{"node","config","file"}` (`:114`), default `node` on create (`:570`); purely a label; `file` gets the larger size limit (`:585`).

### 1.6 Storage — **JSON files, not SQLite**

```
/var/lib/proxy-share-service/            SHARE_DATA_DIR            src/share_service.py:72,191
├── .share.lock                          flock, mode 0600          :192,196-208
└── shares/
    ├── <provider>/<token>.json          one record per file, 0600 :211-235
    └── …
```

- Rationale for no SQLite is explicit in the source (`:185-190`).
- Writes are atomic-ish: temp file + `os.replace` (`:227-235`).
- Locking is **two-layer**: `threading.Lock` + `flock` on `.share.lock` (`:193-208`), because flock alone does not block threads sharing an fd (12× over-issue was measured, `:39-42`).
- `save_record` / `load_record` swallow `JSONDecodeError` ⇒ a corrupt record is invisible to list **and** unservable (404), never a 500 (`:219-224,265-269`).
- **Backward-compatibility constraints** for the storage layer: record JSON keys, per-provider directories, 32-hex token filenames, `.share.lock` name/location, and `SHARE_DATA_DIR` must remain stable; the public URL path shape `/share/<token>` must not change; the admin token file, env file and port file paths are part of the contract (`README.md:245-254,269-276`; `docs/INTEGRATION.md:62-69`).

---

## 2. URL shapes and the control-plane API sequence

### 2.1 URL shapes

| Shape | Meaning | Source |
|---|---|---|
| `http://<host>:<port>/share/<token>` | the share itself (public, unauthenticated) | `:313` |
| `url_path` = `/share/<token>` | returned in every metadata view | `:313` |
| `url` = `<SHARE_PUBLIC_BASE>/share/<token>` | absolute URL **only if** `SHARE_PUBLIC_BASE` is set, else empty string | `:75,314` |
| `http://127.0.0.1:<port>/api/v1/…` | management API | `panel.sh:135`, `client/share_client.py:98-99` |

There is **no subscription concept**: no `/sub/`, no per-client subscription endpoint, no User-Agent-driven format selection. A "subscription URL" for these kernels is just a `/share/<token>` whose `content` is a full config (`type: config`).

Port discovery order (must be respected — port avoidance is real):

```
1. /run/proxy-share-service/port        (actual bound port, preferred)   panel.sh:104-111 ; share_client.py:86-95
2. SHARE_PORT= in /etc/proxy-share-service/env                            install.sh:93 ; share_client.py:74-83
3. 9443                                                                   panel.sh:69 ; share_client.py:62
```

### 2.2 Exact calls a control plane should make

Read once at startup:

```bash
PORT=$(cat /run/proxy-share-service/port 2>/dev/null || sed -n 's/^SHARE_PORT=//p' /etc/proxy-share-service/env)
TOKEN_FILE=$(sed -n 's/^SHARE_ADMIN_TOKEN_FILE=//p' /etc/proxy-share-service/env 2>/dev/null || echo /etc/proxy-share-service/admin.token)
TOKEN=$(cat "$TOKEN_FILE")                      # 64 hex, mode 0600, root
H="Authorization: Bearer $TOKEN"
```

**Create** (`type` node|config|file):

```bash
curl -fsS -X POST "http://127.0.0.1:$PORT/api/v1/shares" \
  -H "$H" -H 'Content-Type: application/json' \
  -d '{"provider":"hysteria2","type":"node","content":"<bytes as utf-8 string>",
       "content_type":"text/yaml; charset=utf-8","content_encoding":"utf-8",
       "ttl":86400,"max_uses":5,"meta":{"tag":"all","node":"hk1"}}'
# 201 -> {"token":"…32hex…","url_path":"/share/…","url":"","state":"active", …}
```

- binary payloads: `"content_encoding":"base64"` and real base64 (`:156-160,590-594`).
- limits: 4 MiB for `node`/`config`, `SHARE_MAX_FILE_MB` (default 16) for `file` (`:105-108,585`); request body cap `2×file_limit + 64 KiB` (`:110`), over-limit ⇒ 413 **and connection close** (`:461-477`).
- share URL is `<host>:<port>/share/<token>` unless `SHARE_PUBLIC_BASE` is set.

**List** (provider mandatory):

```bash
curl -fsS -H "$H" "http://127.0.0.1:$PORT/api/v1/shares?provider=hysteria2&type=node"
# 200 {"provider":…,"count":N,"shares":[public_view,…]}   (content excluded, has content_sha256)
```

**Read one / decide whether to refresh**:

```bash
curl -fsS -H "$H" "http://127.0.0.1:$PORT/api/v1/shares/<tok>?provider=hysteria2"
# compare content_sha256, then PUT only if changed
```

**Refresh content in place (token/URL/TTL/counter unchanged)**:

```bash
curl -fsS -X PUT "http://127.0.0.1:$PORT/api/v1/shares/<tok>" -H "$H" -H 'Content-Type: application/json' \
  -d '{"provider":"hysteria2","content":"<new bytes>"}'
```

**Revoke** (preferred, keeps the audit row and returns 410):

```bash
curl -fsS -X PUT "http://127.0.0.1:$PORT/api/v1/shares/<tok>" -H "$H" -H 'Content-Type: application/json' \
  -d '{"provider":"hysteria2","enabled":false}'
```

**Delete** (irreversible):

```bash
curl -fsS -X DELETE -H "$H" "http://127.0.0.1:$PORT/api/v1/shares/<tok>?provider=hysteria2"
```

**Regenerate**: **no endpoint exists.** Recommended recipe that preserves the old link only if you keep the token (i.e. it is not a real rotation):

```bash
# (a) rotate token, carrying over counters/ttl — two calls, non-atomic:
NEW=$(openssl rand -hex 16)   # or omit "token" and let the service mint one
curl -fsS -X POST http://127.0.0.1:$PORT/api/v1/shares -H "$H" -H 'Content-Type: application/json' \
  -d "{\"provider\":\"hysteria2\",\"type\":\"node\",\"content\":\"…\",\"token\":\"$NEW\"}"
curl -fsS -X PUT  http://127.0.0.1:$PORT/api/v1/shares/$NEW -H "$H" -H 'Content-Type: application/json' \
  -d '{"provider":"hysteria2","used_count":<old_used_count>,"max_uses":<same>,"ttl":<remaining_seconds>}'
curl -fsS -X DELETE -H "$H" "http://127.0.0.1:$PORT/api/v1/shares/<old>?provider=hysteria2"
```

Supporting evidence for that recipe: `used_count` is settable exactly for the "regenerate token, keep counts" behaviour (`:741-744`); token may be supplied on create (`:625-636`). Note the window where both records exist and the *old link still works*.

**Never** call the shared endpoints for management: `/api/v1/shares` without `provider` is 400 by design; do not "fix" it (`README.md:170-173`).

### 2.3 `panel.sh` as the scriptable front-end

`panel.sh` is explicitly designed for non-interactive use (`panel.sh:9-24,88-97`): subcommand per action, stdout = data only, prompts/warnings on stderr, colour off when not a TTY or `NO_COLOR`, semantic exit codes:

| Exit | Meaning | Source |
|---|---|---|
| 0 | success | `panel.sh:16-21` |
| 1 | failure / service error | |
| 2 | usage error (missing/illegal arg) | `die_usage :95` |
| 3 | service unreachable | `die_down :96` |
| 4 | record not found **or provider mismatch** | `die_miss :97` |

Commands (dispatch `panel.sh:685-708`): `status [--json]`, `health`, `port`, `info`, `providers [--json]`, `list [--provider P] [--json]`, `show <tok> --provider P`, `url <tok>`, `create --provider P --file F [--type node|config] [--tag T] [--ttl H|--expires-at E] [--max-uses N] [--token T]`, `set <tok> --provider P [--file F] [--enable|--disable] [--used-count N] [--max-uses N] [--ttl H]`, `del <tok> --provider P`, `file <path> [--provider file] [--ttl H] [--max-uses N] [--name N] [--binary]`, `fetch <tok> [--out P]`, `clean [--dry-run]`, `check|install|upgrade|start|stop|restart|logs [N]`, `uninstall [--force|--purge]`; bare `panel.sh` = interactive menu, refused when not a TTY (`:639-640`).

Gotchas for a control plane:

- `create`/`set` take **`--ttl` in HOURS** and multiply by 3600 (`:418,450`) while the HTTP API takes **seconds**; `file` does the same (`:566`).
- `create` and `set` read the content file as **UTF-8 text** (`:415,446`); binary must go through `file` (which auto-base64s, `:525-537`).
- `create` prints the **token** on stdout, `file` prints the **URL** (`:435,588`); use `--json` for the full record.
- `del` re-reads after deleting to confirm (404) (`:467-469`) — so a concurrently auto-cleaned record may make `del` exit 4 before it even calls DELETE.
- `panel.sh` talks to `http://127.0.0.1:<port>` only; it will read `admin.token`, so it must run as root (or a user able to read `/etc/proxy-share-service/admin.token`, mode 0600).
- `clean` executes `share_service.py --cleanup` locally with the env file sourced (`:482-484`) — it requires `/opt/proxy-share-service/share_service.py`.

`client/share_client.py` is the reference adapter for a provider-scoped caller: provider fixed by `SHARE_PROVIDER` (default `mihomo`, `:57`), subcommands `health|port|ensure|token-file|list|get|create|update|delete` (`:279-315`), JSON on stdout. `ensure` will **download and run `install.sh` as root** if health fails (`:171-190`) — a control plane that must not mutate the host should bypass `ensure` and use `health`/`port` only.

---

## 3. `install.sh` — what it installs

| Item | Value | Evidence |
|---|---|---|
| systemd unit | **`/etc/systemd/system/proxy-share-service.service`** (`SERVICE=proxy-share-service`) | `install.sh:33,39,234-252` |
| ExecStart | `/usr/bin/python3 /opt/proxy-share-service/share_service.py` | `:246` |
| User | **none → runs as root** | `:242-248` |
| Env file | `/etc/proxy-share-service/env` (mode 0600) | `:35,211-231` |
| Admin token | `/etc/proxy-share-service/admin.token` (mode 0600, `openssl rand -hex 32`) | `:36,191-199` |
| Data dir | `/var/lib/proxy-share-service` (+ `shares/`) | `:37,188` |
| Code | `/opt/proxy-share-service/share_service.py` (0755) | `:38,202-207` |
| Port file | `/run/proxy-share-service/port` (= `RuntimeDirectory`) | `:40,245` |
| Preferred port | `PSS_PORT` or **9443**, with avoidance `+1…+200` | `:41,74-81,160-185` |
| Bind | `SHARE_BIND=::` (dual stack) written into env | `:219` |
| Admin loopback | `SHARE_ADMIN_LOOPBACK_ONLY=1` written into env | `:218` |
| Public base | `SHARE_PUBLIC_BASE=` empty | `:220` |
| File limit | `SHARE_MAX_FILE_MB=16` | `:224` |
| Cleanup | `SHARE_AUTO_CLEAN=1`, interval 300, grace 0 | `:227-229` |
| Source fetch | local `src/share_service.py` if present, else `${PSS_REPO_RAW}/src/share_service.py` (default raw.githubusercontent main) | `:42,121-137` |

Actions: no arg = install (idempotent: if unit exists **and** health OK ⇒ "直接复用, 未做任何改动", `:147-158`); `--check` read-only status (`:99-118`); `upgrade` = replace code atomically (`.new` + `mv`) then restart, never touching port/data/token/env (`:286-321`); `uninstall [--force|--purge]` (`:324-366`) refuses when `n>0` records unless `--force`/`--purge` (`:345-351`), keeps data unless `--purge` (`:359-364`). Requires root (`:50,369`).

**Caveat:** a *repair* install rewrites `env` wholesale (`:211-230`), so any hand-edited `SHARE_MAX_FILE_MB` / `SHARE_ADMIN_LOOPBACK_ONLY=0` / `SHARE_PUBLIC_BASE` is lost on `install.sh` but preserved by `install.sh upgrade`.

---

## 4. `panel.sh` — management entry, scriptability

- Bare `bash panel.sh` → interactive menu, hard-refused when stdin/stdout is not a TTY (`:639-640`, exit 2). So it is *not* a hidden interactive dependency.
- All lifecycle actions delegate to `install.sh`, never reimplemented (`:605-630`): `install`, `upgrade`, `check`, `uninstall [--force|--purge]`, plus direct `systemctl start|stop|restart`, and `logs` via `journalctl -u proxy-share-service`.
- Scriptable contract is explicit and honoured: stdout=data only (`msg/ok/warn/err/title` all write to stderr, `:88-93`), exit codes 0/1/2/3/4, `--json` where it matters, port never hard-coded (`:104-111`).
- `need_root` is enforced only for service actions (`:613`), not for data reads; but the token file is 0600 so effectively root.

---

## 5. Data directory, "schema", and what must not be destroyed

### 5.1 Exact paths

```
/var/lib/proxy-share-service/                 ← SHARE_DATA_DIR (install.sh:37, src:72)
├── .share.lock                               ← flock target, 0600 (src:192,196-208)
└── shares/
    ├── mihomo/<token>.json                   ← 0600 (src:215-235)
    ├── sing-box/<token>.json
    ├── xray/<token>.json
    └── file/<token>.json

/etc/proxy-share-service/env                  ← 0600, SHARE_PORT etc. (install.sh:35,211)
/etc/proxy-share-service/admin.token          ← 0600, 64 hex (install.sh:36,191)
/opt/proxy-share-service/share_service.py     ← 0755 (install.sh:38,206)
/etc/systemd/system/proxy-share-service.service
/run/proxy-share-service/port                 ← actual bound port (src:79,842)
```

### 5.2 Schema

**There is no SQLite database and no `CREATE TABLE` anywhere** (`grep -n 'sqlite\|CREATE TABLE' -r` → none; rationale in `src/share_service.py:185-190`). The schema is the record JSON written by `_create` (`:640-657`) and mutated only by `_serve_share` (`:555-557`) and `_update` (`:708-748`):

```jsonc
{
  "token": "32 lowercase hex",          // filename, global uniqueness (src:638,102)
  "provider": "hysteria2",              // directory name, LABEL_RE (src:104,211-216)
  "type": "node|config|file",           // label only (src:114)
  "content": "<string>",                // opaque; utf-8 text or base64
  "content_encoding": "utf-8|base64",   // base64 must really decode (src:590-594,719-723)
  "content_type": "text/yaml; charset=utf-8",
  "filename": "",                       // sanitised, drives Content-Disposition (src:117-142,649)
  "meta": {},                           // opaque, stored only (src:596-598,735-736)
  "created_at": 0,                      // epoch seconds
  "expires_at": 0,                      // 0 = never; abs epoch; ttl-derived unless given (src:609-623)
  "max_uses": 0,                        // 0 = unlimited
  "used_count": 0,
  "enabled": true,
  "last_used_at": 0
}
```

Served-content MIME/headers: `Content-Type` from `content_type`, `Cache-Control: no-store`, optional `Content-Disposition: attachment; filename="…"; filename*=UTF-8''…` (`:416-426,128-142,541-545`).

### 5.3 MUST NOT be destroyed

1. `/var/lib/proxy-share-service/shares/**` — every existing token, i.e. every link already handed out to users.
2. `/var/lib/proxy-share-service/.share.lock` — recreatable, but removing it while running breaks cross-process mutual exclusion (over-issue risk, `src:39-42`).
3. `/etc/proxy-share-service/admin.token` — rotating/deleting it breaks every caller (all kernels/panels) at once; there is no dual-token grace period.
4. `SHARE_PORT` in `/etc/proxy-share-service/env` and `/run/proxy-share-service/port` — a port change invalidates every previously published `host:port/share/<token>` URL (`README.md:175-177`).
5. `/etc/systemd/system/proxy-share-service.service` — kernel uninstallers are explicitly forbidden from deleting it (`README.md:104-120`, `docs/INTEGRATION.md:59-60`).
6. Provider subdirectory names — they are the isolation boundary; renaming orphans every record for that provider.

What *is* safe to delete: individual `<token>.json` (that is the revoke), and `/opt/proxy-share-service/share_service.py` only via `install.sh upgrade` (atomic replace).

---

## 6. What must keep working (existing tokens / subscription URLs)

- **Every already-issued `http(s)://<host>:<port>/share/<32-hex>` URL**, including:
  - URLs embedded in delivered client configs / QR codes / chat messages;
  - URLs generated by other kernels' panels for their own providers;
  - `file`-provider download links (they carry `Content-Disposition`, browsers may have bookmarked them).
- Therefore: token values must not be regenerated, `shares/<provider>/<token>.json` must not be migrated to a different layout without preserving filenames, and the `/share/<token>` route + 200/404/410/503 semantics must not change.
- Records with `expires_at=0` and `max_uses=0` are **permanent** — a control plane must not "normalise" them into TTLs.
- Records that are `enabled=false` must survive auto-clean (users expect to re-enable them).
- `content_sha256` / `content_bytes` are part of the metadata contract used to decide refreshes (`docs/INTEGRATION.md:183-191`).
- The admin API must stay callable from loopback with the existing token file; if a control plane runs off-host it needs `SHARE_ADMIN_LOOPBACK_ONLY=0`, which changes the security posture and is **not** the shipped default (`README.md:227-229`).
- Cleanup semantics (`used_count >= max_uses` and `now >= expires_at + grace`, disabled kept) are shared by the API, the panel and the cleaner (`src:318-366`) — reimplementing them elsewhere is a known source of drift (`src:351-358`, `panel.sh:478-481`).

---

## 7. Risks

1. **No regenerate/rotate primitive.** Rotation = create-new + copy counters + delete-old, three non-atomic calls, with a window where the old link still resolves. A control plane must implement and document that itself.
2. **Auto-clean races the control plane.** Default grace 0 and 300 s interval mean a just-exhausted or just-expired record may vanish between `list` and `DELETE`; `DELETE`/`panel.sh del` then returns **404** (exit 4). Treat 404 on revoke as success.
3. **`repair` install resets `env`.** `do_install` rewrites the whole env file (`install.sh:211-230`), silently reverting `SHARE_MAX_FILE_MB`, `SHARE_PUBLIC_BASE`, `SHARE_ADMIN_LOOPBACK_ONLY`, clean settings; only `upgrade` preserves them. Any automation that "ensures" by running `install.sh` can undo its own configuration.
4. **Env port vs runtime port split.** `install.sh`'s health check prefers `SHARE_PORT` from env (`install.sh:90-96`) while the service may have hopped to `shares`' actual port (`src:889-905`). After a hop, `install.sh` can conclude "unhealthy", attempt a repair, keep the old port, and the service hops again — a flapping loop, with `panel.sh` meanwhile reading the correct `/run` port.
5. **Management API is loopback-only by default.** Fine for same-host control planes; any container/remote caller gets 401 with no hint that the cause is the source address (`src:437-447`). Host networking or `SHARE_ADMIN_LOOPBACK_ONLY=0` is required, and the latter exposes a root-equivalent token endpoint if the port is reachable.
6. **Runs as root with no sandboxing** (`install.sh:242-248`: no `User=`, no `ProtectSystem`). It reads/writes `/var/lib`, holds the admin token path, and will happily serve any bytes uploaded by whoever holds the token.
7. **Token leakage via logs.** `log_message` writes the request line to stderr → journald (`src:405-414`). It is truncated to 200 chars, but `/share/<token>` requests therefore put tokens in `journalctl -u proxy-share-service`. Log access must be treated as token access.
8. **`enabled=false` records never expire from disk** (`src:331-333`) — unbounded growth if a control plane revokes by disabling only.
9. **Unvalidated `type` on update** — `PUT` accepts `content` without re-checking `type`, and ignores `expires_at` entirely (`src:708-748`), while `panel.sh set --expires-at` sends it (`panel.sh:451`). A caller expecting absolute expiry gets a silent no-op.
10. **Whole-body-in-memory design.** Up to `SHARE_MAX_FILE_MB` (16 MiB) per request, `MAX_BODY` ≈ 32 MiB, and `list` loads every record of a provider (`src:255-273`); no pagination (`:665-679`). Low-memory hosts and large providers are a scaling risk.
11. **No rate limiting / no auth on `/share/`.** Brute force is impractical (128-bit tokens) but there is no per-IP throttle, and `HEAD` lets anyone probe token existence cheaply.
12. **Corrupt record = silent black hole**: parse failure makes a share both unlistable and 404 (`src:219-224,265-269`), with no diagnostic beyond a skipped file.
13. **Idempotency is host-global, not project-scoped.** `install.sh` treats "unit exists + healthy" as "reuse" for *all* callers; a control plane cannot request its own tuning (e.g. bigger file limit) without editing the shared env, which then affects every other provider.
14. **`upgrade` is the only code path**; running `install.sh` after editing `share_service.py` is a no-op by design (`README.md:92-98`) — easy to "deploy" nothing.
15. **`share_client.py ensure` is a remote-code-execution path** (`:176-189`: downloads `install.sh` from GitHub and runs it as root). Do not expose `ensure` to untrusted input.
16. **Multi-writer consistency relies on the file lock only.** Any tool that edits `<token>.json` directly, bypassing `share_lock()`, can lose increments (used_count) or produce a torn read.

---

## YAML manifest draft (project id: `share-service`)

```yaml
manifest_version: 1
project:
  id: share-service
  name: proxy-share-service (Share-Service)
  repo: https://github.com/mi1314cat/Share-Service
  branch: main
  language: [bash, python3]
  service_version: "1.1.0"          # src/share_service.py:68
  api_version: 1                    # src/share_service.py:69
  dependencies: "python3 stdlib only; curl + python3 for install/panel"
  non_interactive: true             # panel.sh + install.sh are subcommand-driven
  role: "provider-agnostic token/TTL/max_uses content container (no config generation)"

runtime:
  bind_default: "::"                # dual stack
  port_default: 9443
  port_avoidance: "port+1 .. port+200"   # src:83,889-903
  privileged: true                  # systemd unit has no User= -> root
  systemd_unit: proxy-share-service.service
  paths:
    data_dir: /var/lib/proxy-share-service
    shares: /var/lib/proxy-share-service/shares
    lock: /var/lib/proxy-share-service/.share.lock
    etc: /etc/proxy-share-service
    env: /etc/proxy-share-service/env
    admin_token: /etc/proxy-share-service/admin.token
    code: /opt/proxy-share-service/share_service.py
    port_file: /run/proxy-share-service/port
    unit: /etc/systemd/system/proxy-share-service.service

storage:
  kind: json_files
  sqlite: ABSENT
  schema_equivalent: /var/lib/proxy-share-service/shares/<provider>/<token>.json
  record_fields: [token, provider, type, content, content_encoding, content_type, filename, meta,
                  created_at, expires_at, max_uses, used_count, enabled, last_used_at]
  token_format: "^[0-9a-f]{32}$"    # 128-bit, secrets.token_hex(16)
  provider_format: "^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"
  types: [node, config, file]
  locking: "threading.Lock + flock(.share.lock)"

http:
  public:
    - {method: GET,  path: "/share/{token}", auth: none, codes: [200, 404, 410, 503]}
    - {method: HEAD, path: "/share/{token}", auth: none, note: "does not consume quota"}
    - {method: GET,  path: "/api/v1/health",  auth: none}
  admin:
    auth: "Authorization: Bearer <admin.token>"
    source_restriction: "loopback only unless SHARE_ADMIN_LOOPBACK_ONLY=0"
    endpoints:
      - {method: POST,   path: "/api/v1/shares",                  purpose: create,  success: 201}
      - {method: GET,    path: "/api/v1/shares?provider=P",       purpose: list,    note: "provider required, else 400"}
      - {method: GET,    path: "/api/v1/shares/{token}?provider=P", purpose: metadata}
      - {method: PUT,    path: "/api/v1/shares/{token}",          purpose: "update content/meta/enabled/ttl/max_uses/used_count"}
      - {method: DELETE, path: "/api/v1/shares/{token}?provider=P", purpose: delete}
  url_shapes:
    share: "{scheme}://{host}:{port}/share/{token}"
    url_path: "/share/{token}"
    url_absolute: "only when SHARE_PUBLIC_BASE is set"
    subscription_endpoint: ABSENT

semantics:
  ttl: {unit: seconds, zero_means: permanent}
  expires_at: {type: epoch, overrides: ttl, on_update: ABSENT}
  max_uses: {zero_means: unlimited, increments_on: GET_only}
  states: [active, disabled, expired, used_up]
  auto_clean:
    enabled_default: true
    interval_s: 300
    grace_s: 0
    deletes: [expired, used_up]
    keeps: [disabled]
  limits:
    content_node_config_bytes: 4194304
    content_file_bytes_env: SHARE_MAX_FILE_MB
    content_file_default_bytes: 16777216
    request_body_bytes: "2*file_limit + 65536"

capabilities:
  create_share:
    status: SUPPORTED
    invoke: "POST /api/v1/shares  (or panel.sh create --provider P --file F [--ttl H] [--max-uses N])"
    evidence: [src/share_service.py:562-662, panel.sh:406-436]
  list_shares:
    status: SUPPORTED
    invoke: "GET /api/v1/shares?provider=P[&type=T]  (or panel.sh list [--provider P] [--json])"
    evidence: [src/share_service.py:665-679, panel.sh:329-378]
  read_share_meta:
    status: SUPPORTED
    invoke: "GET /api/v1/shares/<token>?provider=P  (panel.sh show <tok> --provider P)"
    evidence: [src/share_service.py:682-691, panel.sh:380-399]
  update_share_content:
    status: SUPPORTED
    invoke: "PUT /api/v1/shares/<token> {\"provider\":P,\"content\":…}   # token/URL/TTL/counter unchanged"
    evidence: [src/share_service.py:694-749, docs/INTEGRATION.md:177-195]
  revoke_share:
    status: SUPPORTED
    soft: "PUT {\"enabled\":false} -> 410 (record kept)"
    hard: "DELETE /api/v1/shares/<token>?provider=P (panel.sh del)"
    evidence: [src/share_service.py:737-738,752-762, panel.sh:461-472]
  regenerate_share_token:
    status: ABSENT
    recipe: "POST new record (optionally with explicit token) + PUT used_count/max_uses/ttl + DELETE old"
    evidence: [src/share_service.py:628-636,741-744]
  list_all_providers:
    status: SUPPORTED_PANEL_ONLY
    invoke: "panel.sh list [--json]  (merges per-provider queries locally)"
    note: "service-side 'list all' is intentionally 400"
    evidence: [panel.sh:340-361, src/share_service.py:667-670]
  file_share:
    status: SUPPORTED
    invoke: "panel.sh file <path> [--ttl H] [--max-uses N] [--name N] [--binary] -> prints URL"
    evidence: [panel.sh:494-589]
  fetch_share:
    status: SUPPORTED
    invoke: "panel.sh fetch <token> [--out P]   # consumes one use"
    evidence: [panel.sh:591-603]
  cleanup:
    status: SUPPORTED
    invoke: "panel.sh clean [--dry-run]   (or python3 share_service.py --cleanup [--dry-run])"
    evidence: [panel.sh:474-485, src/share_service.py:851-867]
  service_lifecycle:
    status: SUPPORTED
    install:   "bash install.sh            (idempotent)"
    check:     "bash install.sh --check"
    upgrade:   "bash install.sh upgrade    (only code)"
    uninstall: "bash install.sh uninstall [--force|--purge]"
    systemd:   "systemctl start|stop|restart proxy-share-service.service"
    evidence: [install.sh:369-376, panel.sh:612-630]
  health:
    status: SUPPORTED
    invoke: "GET /api/v1/health   (panel.sh health | port | status --json)"
    evidence: [src/share_service.py:486-509, panel.sh:245-303]

caller_contract:
  port_lookup_order: [/run/proxy-share-service/port, "/etc/proxy-share-service/env SHARE_PORT", 9443]
  token_lookup: "/etc/proxy-share-service/env SHARE_ADMIN_TOKEN_FILE or /etc/proxy-share-service/admin.token"
  provider_must_be_supplied: true
  stdout_is_data: true
  exit_codes: {0: success, 1: service_error, 2: usage, 3: service_unreachable, 4: not_found_or_provider_mismatch}
  ttl_unit_warning: "panel.sh --ttl is HOURS; HTTP ttl is SECONDS"

must_not_destroy:
  - /var/lib/proxy-share-service/shares/**
  - /var/lib/proxy-share-service/.share.lock
  - /etc/proxy-share-service/admin.token
  - /etc/proxy-share-service/env        # SHARE_PORT etc.
  - /run/proxy-share-service/port
  - /etc/systemd/system/proxy-share-service.service
  - "provider directory names (isolation boundary)"
  - "token filenames (they ARE the public URLs)"

must_keep_working:
  - "all issued /share/<32hex> URLs, on the same host:port"
  - "expires_at=0 / max_uses=0 records must stay permanent"
  - "enabled=false records must survive auto-clean"
  - "content_sha256 / content_bytes metadata contract"
  - "loopback admin access with the existing token file"
  - "cleanup semantics (expired/used-up only) shared by API, panel, cleaner"

risks:
  - {id: no_rotate_primitive, severity: medium, detail: "regenerate = 3 non-atomic calls, old link live during the window"}
  - {id: autoclean_vs_delete_race, severity: medium, detail: "DELETE after clean -> 404; treat as success"}
  - {id: repair_install_resets_env, severity: high, detail: "install.sh rewrites env, reverting loopback/file-limit/public-base settings"}
  - {id: env_port_vs_runtime_port, severity: medium, detail: "install.sh health uses env port; service may have hopped -> false unhealthy/repair loop"}
  - {id: loopback_only_default, severity: medium, detail: "remote/container control plane gets 401 until SHARE_ADMIN_LOOPBACK_ONLY=0"}
  - {id: runs_as_root, severity: medium, detail: "systemd unit without User=, no sandboxing"}
  - {id: tokens_in_journal, severity: medium, detail: "request line with /share/<token> is logged (truncated 200 chars)"}
  - {id: disabled_records_never_expire, severity: low, detail: "disk growth if revoke-only-by-disable"}
  - {id: put_ignores_expires_at, severity: low, detail: "absolute expiry silently ignored on update"}
  - {id: no_pagination, severity: low, detail: "list loads all records of a provider; content up to 16 MiB in memory"}
  - {id: corrupt_record_black_hole, severity: low, detail: "JSON parse failure => unlistable and 404, no diagnostic"}
  - {id: share_client_ensure_rce, severity: medium, detail: "downloads install.sh from GitHub and runs it as root"}
  - {id: no_rate_limit, severity: low, detail: "/share/ unthrottled; HEAD allows cheap token probing"}

control_plane_recommendation:
  preferred_surface: "HTTPS-less loopback HTTP API (127.0.0.1:<port>/api/v1/…)"
  avoid:
    - "reading/writing /var/lib/proxy-share-service/shares directly (bypasses lock)"
    - "calling install.sh merely to 'ensure' (resets env)"
    - "relying on an expiry that only the cleaner enforces"
  generate_share_flow:
    - "GET /api/v1/health -> confirm status ok + max_file_bytes"
    - "POST /api/v1/shares with provider=<self>, type, content, ttl, max_uses, meta"
    - "build URL as <public-host>:<port>/share/<token> (port from /run/…/port)"
    - "on refresh: GET meta, compare content_sha256, PUT content only if changed"
    - "on revoke: PUT enabled=false (keep record) or DELETE (accept 404)"
```

---

## Evidence index (file:line)

- `src/share_service.py:68-110,117-169,177-246,255-315,318-394,400-483,486-559,562-662,665-679,682-691,694-749,752-806,812-848,851-916`
- `install.sh:33-42,50,57-97,99-118,121-137,140-199,201-231,234-267,286-321,324-366,369-376`
- `panel.sh:9-58,61-79,82-97,104-124,126-175,183-242,245-303,305-321,329-378,380-399,401-436,438-472,474-485,494-603,605-636,639-682,685-708`
- `client/share_client.py:57-66,74-99,102-145,149-196,198-276,279-315`
- `docs/INTEGRATION.md:22-38,44-69,86-101,107-121,127-173,177-195,198-212,216-229,235-247`
- `README.md:23-51,53-79,81-120,122-177,179-230,232-243,245-257,259-276`
