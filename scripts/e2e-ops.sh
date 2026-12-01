#!/usr/bin/env bash
# End-to-end operation tests against a running control center.
# Usage: bash scripts/e2e-ops.sh <base_url> <cookie_jar> [host_name]
set -uo pipefail
B="${1:?base url}"
J="${2:?cookie jar}"
HOST_NAME="${3:-local}"
PASS="${PCC_PASS:-Pcc-SelfTest-2026!x}"

login() {
  local r
  r=$(curl -sS -k -c "$J" -X POST "$B/api/auth/login" -H 'Content-Type: application/json' \
    -d "{\"username\":\"admin\",\"password\":\"$PASS\"}")
  CSRF=$(printf '%s' "$r" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf"])')
}

hid() {
  curl -sS -k -b "$J" "$B/api/hosts" \
    | python3 -c "import sys,json;print([h['id'] for h in json.load(sys.stdin)['hosts'] if h['name']=='$HOST_NAME'][0])"
}

dispatch() { # project action role params_json [confirm]
  local pid="$1" act="$2" role="$3" params="${4:-{\}}" confirm="${5:-}"
  local body
  body=$(python3 - "$hid_val" "$pid" "$act" "$role" "$params" "$confirm" <<'PY'
import json, sys
host, pid, act, role, params, confirm = sys.argv[1:7]
b = {"host_id": host, "project_id": pid, "action_id": act, "params": json.loads(params)}
if role: b["role"] = role
if confirm: b["confirm"] = confirm
print(json.dumps(b))
PY
)
  curl -sS -k -b "$J" -X POST "$B/api/actions" -H 'Content-Type: application/json' \
    -H "X-CSRF-Token: $CSRF" -d "$body"
}

wait_task() { # task_id timeout_s
  local tid="$1" limit="${2:-180}" i=0
  while (( i < limit )); do
    local st
    st=$(curl -sS -k -b "$J" "$B/api/tasks/$tid" \
      | python3 -c 'import sys,json;print(json.load(sys.stdin)["state"])')
    case "$st" in
      succeeded|failed|cancelled|timeout) echo "$st"; return 0 ;;
    esac
    sleep 3; i=$((i+3))
  done
  echo "still-running"; return 1
}

task_logs() {
  curl -sS -k -b "$J" "$B/api/tasks/$1/logs?after=0&limit=400" \
    | python3 -c '
import sys, json
d = json.load(sys.stdin)
for e in d["entries"][-18:]:
    print("    [" + e["stream"] + "] " + e["line"][:150])
'
}

run_case() { # label project action role params confirm
  local label="$1"; shift
  printf '\n=== %s\n' "$label"
  local resp tid
  resp=$(dispatch "$@")
  tid=$(printf '%s' "$resp" | python3 -c 'import sys,json
try:
    d=json.load(sys.stdin); print(d.get("task_id") or "")
except Exception: print("")')
  if [[ -z "$tid" ]]; then
    printf '  DISPATCH REJECTED: %s\n' "$(printf '%s' "$resp" | head -c 400)"
    return 1
  fi
  printf '  task=%s ' "$tid"
  local st; st=$(wait_task "$tid" 200)
  printf 'state=%s\n' "$st"
  task_logs "$tid"
  return 0
}

login || { echo "login failed"; exit 1; }
hid_val=$(hid) || { echo "host $HOST_NAME not found"; exit 1; }
printf 'host=%s (%s)\n' "$HOST_NAME" "$hid_val"

run_case "1. xray server config validate" xray config.validate server
run_case "2. mihomo server config validate" mihomo config.validate server
run_case "3. sing-box server config validate" sing-box config.validate server
run_case "4. share service health" share-service service.status server
run_case "5. share list" share-service share.list server
run_case "6. config backup (xray)" xray config.backup server
run_case "7. service status (sing-box)" sing-box service.status server
run_case "8. logs (mihomo, 40 lines)" mihomo logs.view server '{"lines":40}'
