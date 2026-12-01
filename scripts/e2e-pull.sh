#!/usr/bin/env bash
# 一次性拉取链路验证：生成密钥 → 构建 → 拉取一次 → 二次拉取必须失败
set -uo pipefail
B=${B:-https://127.0.0.1:18788}
J=/tmp/pull-cj.txt
PASS=${PCC_PASS:-Pcc-SelfTest-2026!x}

login() {
  local r; r=$(curl -sS -k -c "$J" -X POST "$B/api/auth/login" \
    -H 'Content-Type: application/json' -d "{\"username\":\"admin\",\"password\":\"$PASS\"}")
  CSRF=$(printf '%s' "$r" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf"])')
}
post_json() { curl -sS -k -b "$J" -X POST "$B$1" -H 'Content-Type: application/json' \
  -H "X-CSRF-Token: $CSRF" -d "${2:-{\}}"; }

login || { echo "login failed"; exit 1; }

echo "=== 1. 生成一次性拉取密钥（四个内核）"
RESP=$(post_json /api/pull-keys '{"label":"e2e-all"}')
echo "$RESP" | python3 -c 'import sys,json;d=json.load(sys.stdin);print("   id=%s state=%s kernels=%s host=%s" % (d.get("id"),d.get("state"),d.get("kernels"),d.get("host")))'
KEY=$(printf '%s' "$RESP" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("key",""))')
KID=$(printf '%s' "$RESP" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("id",""))')
[ -n "$KEY" ] || { echo "   创建失败"; exit 1; }

echo "=== 2. 等待 bundle 构建"
for i in $(seq 1 20); do
  sleep 3
  ST=$(curl -sS -k -b "$J" "$B/api/pull-keys" | python3 -c "
import sys, json
d = json.load(sys.stdin)
k = [x for x in d['keys'] if x['id'] == '$KID']
print(k[0]['state'] if k else 'gone')")
  echo "   +$((i*3))s state=$ST"
  case "$ST" in ready|failed|revoked|used) break;; esac
done

if [ "$ST" != "ready" ]; then
  echo "   构建未成功，取任务日志："
  TID=$(curl -sS -k -b "$J" "$B/api/pull-keys" | python3 -c "
import sys,json
d=json.load(sys.stdin)
k=[x for x in d['keys'] if x['id']=='$KID']
print((k[0].get('error') or '') if k else '')")
  curl -sS -k -b "$J" "$B/api/tasks/$TID/logs?after=0&limit=100" | python3 -c "
import sys,json
for e in json.load(sys.stdin)['entries']: print('     ['+e['stream']+'] '+e['line'][:150])"
  exit 1
fi

echo "=== 3. 第一次拉取（应当成功）"
curl -sS -k -o /tmp/bundle.json -w "   http=%{http_code} bytes=%{size_download}\n" "$B/api/pull/$KEY"
python3 - <<'PY'
import json
try:
    d = json.load(open("/tmp/bundle.json"))
except Exception as e:
    print("   bundle 不是 JSON:", e); raise SystemExit
print("   bundle_id:", d.get("bundle_id"), " host:", d.get("host"))
for k, v in (d.get("kernels") or {}).items():
    print("   %-10s %3s 项  %-24s %s" % (k, v.get("count"), v.get("format"),
                                         (v.get("content") or "")[:46].replace("\n", " ")))
sk = d.get("skipped") or {}
if sk:
    print("   跳过的内核:", sk)
PY

echo "=== 4. 第二次用同一个密钥拉取（必须被拒绝）"
curl -sS -k -o /tmp/bundle2.json -w "   http=%{http_code}\n" "$B/api/pull/$KEY"
head -c 200 /tmp/bundle2.json; echo

echo "=== 5. 拉取日志"
curl -sS -k -b "$J" "$B/api/pull-log?limit=5" | python3 -c "
import sys, json
for e in json.load(sys.stdin)['entries']:
    print('   %-8s ip=%-16s kernels=%-28s bytes=%s  %s' % (
        e.get('result'), e.get('ip'), e.get('kernels') or '-', e.get('bytes'), e.get('detail') or ''))"

echo "=== 6. 单内核子集密钥"
RESP2=$(post_json /api/pull-keys '{"label":"e2e-xray-only","kernels":["xray"]}')
K2=$(printf '%s' "$RESP2" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("key",""))')
ID2=$(printf '%s' "$RESP2" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("id",""))')
for i in $(seq 1 15); do
  sleep 3
  ST2=$(curl -sS -k -b "$J" "$B/api/pull-keys" | python3 -c "
import sys,json
k=[x for x in json.load(sys.stdin)['keys'] if x['id']=='$ID2']
print(k[0]['state'] if k else 'gone')")
  [ "$ST2" = "ready" ] && break
done
echo "   state=$ST2"
curl -sS -k -o /tmp/b2.json -w "   http=%{http_code}\n" "$B/api/pull/$K2"
python3 -c "
import json
d=json.load(open('/tmp/b2.json'))
print('   只包含:', list((d.get('kernels') or {}).keys()))"
