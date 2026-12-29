#!/usr/bin/env python3
"""Client: remote_mcp_client.py <base_url> <tool> [json_args]
Token from env REMOTE_MCP_TOKEN. Example:
  REMOTE_MCP_TOKEN=... remote_mcp_client.py https://rn.example.com exec '{"command":"hostname"}'
"""
import json, os, sys, urllib.request
base, tool = sys.argv[1].rstrip("/"), sys.argv[2]
args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
req = urllib.request.Request(base + "/mcp", method="POST",
    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": tool, "arguments": args}}).encode(),
    headers={"Content-Type": "application/json",
             "Authorization": "Bearer " + os.environ["REMOTE_MCP_TOKEN"]})
with urllib.request.urlopen(req, timeout=660) as r:
    print(r.read().decode())
