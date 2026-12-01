#!/usr/bin/env bash
# Sandboxed verification of manifest->argv mapping and host-level actions.
set -uo pipefail
B=${B:-https://127.0.0.1:18788}
J=/tmp/pcc-cj-node.txt
PASS=${PCC_PASS:-Pcc-SelfTest-2026!x}
export NO_COLOR=1

R=$(curl -sS -k -c "$J" -X POST "$B/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"username\":\"admin\",\"password\":\"$PASS\"}")
CSRF=$(printf '%s' "$R" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf"])')
HID=$(curl -sS -k -b "$J" "$B/api/hosts" | python3 -c '
import sys, json
print([h["id"] for h in json.load(sys.stdin)["hosts"] if h["name"] == "local"][0])')

act() { local pid="$1" a="$2" role="$3" pj="$4"
  curl -sS -k -b "$J" -X POST "$B/api/actions" -H 'Content-Type: application/json' \
    -H "X-CSRF-Token: $CSRF" \
    -d "{\"host_id\":\"$HID\",\"project_id\":\"$pid\",\"action_id\":\"$a\",\"role\":\"$role\",\"params\":$pj}"
}
tid_of() { python3 -c 'import sys,json;print(json.load(sys.stdin).get("task_id") or "")'; }
wait_t() { local t="$1" i=0 st
  while [ $i -lt 40 ]; do
    st=$(curl -sS -k -b "$J" "$B/api/tasks/$t" | python3 -c 'import sys,json;print(json.load(sys.stdin)["state"])')
    case "$st" in succeeded|failed|cancelled|timeout) printf '%s' "$st"; return 0;; esac
    sleep 2; i=$((i+2))
  done
  printf 'still-running'
}
logs() { curl -sS -k -b "$J" "$B/api/tasks/$1/logs?after=0&limit=200" | python3 -c '
import sys, json
for e in json.load(sys.stdin)["entries"][-16:]:
    print("   [" + e["stream"] + "] " + e["line"][:200])'; }
case_run() { local label="$1" pid="$2" a="$3" role="$4" pj="$5"
  echo "=== $label"
  local t; t=$(act "$pid" "$a" "$role" "$pj" | tid_of)
  if [ -z "$t" ]; then echo "   DISPATCH FAILED"; return; fi
  echo "   task=$t state=$(wait_t "$t")"
  logs "$t"
}

case_run "A. project.sync (clone original sing-box repo into agent cache)" \
  sing-box core.update_project any '{}'

case_run "B. sing-box node.create DRY RUN (argv mapping only)" \
  sing-box node.create server \
  '{"protocol":"anytls","port":39091,"server_addr":"203.0.113.9","transport":"tcp","cert":"self","listen_addr":"::","dry_run":true}'

case_run "C. xray node.create DRY RUN" \
  xray node.create server '{"protocol":"reality","name":"pcc-lab-01","port":39092,"dry_run":true}'

case_run "D. hysteria2 node.delete DRY RUN (pty recipe)" \
  hysteria2 node.delete server '{"node_keys":["rnhy2no"],"dry_run":true}'

case_run "E. system.diag (host-level action)" share-service system.diag any '{}'

case_run "F. system.ping (host-level action)" share-service system.ping any '{}'
