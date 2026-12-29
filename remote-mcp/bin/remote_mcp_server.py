#!/usr/bin/env python3
"""Remote-exec MCP server (stdlib only).

MCP JSON-RPC over HTTP POST /mcp. Bearer token required (env REMOTE_MCP_TOKEN
or token file). Tools: health, exec, upload, download.
Security: constant-time token compare, command allowlist prefixes from config,
audit log (no token / no file contents), bind loopback by default (expose via
Argo tunnel / nginx TLS), body size cap, exec timeout cap.
"""
import base64, hashlib, hmac, json, os, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CFG_PATH = os.environ.get("REMOTE_MCP_CONFIG", "/root/catmi/remote-mcp/config.json")
def load_cfg():
    cfg = {"bind": "127.0.0.1", "port": 8799, "allow_prefixes": [],
           "audit_log": "/root/catmi/remote-mcp/audit.log",
           "max_body": 32 * 1024 * 1024, "exec_timeout_max": 600}
    if os.path.exists(CFG_PATH):
        cfg.update(json.load(open(CFG_PATH)))
    cfg["token"] = os.environ.get("REMOTE_MCP_TOKEN") or cfg.get("token", "")
    return cfg
CFG = load_cfg()

def audit(event, **kw):
    try:
        os.makedirs(os.path.dirname(CFG["audit_log"]) or ".", exist_ok=True)
        rec = {"ts": int(time.time()), "event": event, **kw}
        with open(CFG["audit_log"], "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass

def allowed(cmd):
    prefs = CFG.get("allow_prefixes") or []
    if not prefs:
        return False  # fail closed: no allowlist configured = no exec
    c = cmd.strip()
    return any(c == p or c.startswith(p + " ") for p in prefs)

def tool_exec(a):
    cmd = str(a.get("command", ""))
    if not allowed(cmd):
        audit("exec_denied", cmd=cmd[:200])
        return {"ok": False, "error": "command not in allowlist"}
    timeout = min(int(a.get("timeout", 120)), CFG["exec_timeout_max"])
    audit("exec", cmd=cmd[:500])
    p = subprocess.run(["/bin/bash", "-lc", cmd], capture_output=True,
                       text=True, timeout=timeout, cwd=a.get("cwd") or None)
    return {"ok": p.returncode == 0, "exit": p.returncode,
            "stdout": p.stdout[-200000:], "stderr": p.stderr[-50000:]}

def tool_upload(a):
    path, data = str(a["path"]), base64.b64decode(a["content_b64"])
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if a.get("mode"):
        os.chmod(path, int(str(a["mode"]), 8))
    audit("upload", path=path, bytes=len(data),
          sha256=hashlib.sha256(data).hexdigest())
    return {"ok": True, "path": path, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}

def tool_download(a):
    path = str(a["path"])
    data = open(path, "rb").read()
    audit("download", path=path, bytes=len(data))
    return {"ok": True, "path": path, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "content_b64": base64.b64encode(data).decode()}

TOOLS = {
    "health": lambda a: {"ok": True, "service": "remote-mcp",
                         "hostname": os.uname().nodename, "ts": int(time.time())},
    "exec": tool_exec, "upload": tool_upload, "download": tool_download,
}
TOOL_DEFS = [{"name": n, "description": d, "inputSchema": {"type": "object"}}
             for n, d in [("health", "health check"), ("exec", "run allowlisted command"),
                          ("upload", "upload file base64"), ("download", "download file base64")]]

class H(BaseHTTPRequestHandler):
    def log_message(self, *x):
        pass
    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def authed(self):
        tok = CFG.get("token", "")
        given = self.headers.get("Authorization", "")
        return bool(tok) and hmac.compare_digest(given, "Bearer " + tok)
    def do_GET(self):
        if self.path == "/health":
            return self.send_json(200, TOOLS["health"]({}))
        self.send_json(404, {"error": "not found"})
    def do_POST(self):
        if self.path != "/mcp":
            return self.send_json(404, {"error": "not found"})
        if not self.authed():
            audit("auth_fail", ip=self.client_address[0])
            return self.send_json(401, {"error": "unauthorized"})
        n = int(self.headers.get("Content-Length", 0))
        if n > CFG["max_body"]:
            return self.send_json(413, {"error": "too large"})
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.send_json(400, {"error": "bad json"})
        method, rid = req.get("method", ""), req.get("id")
        params = req.get("params") or {}
        try:
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05",
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "remote-mcp", "version": "1.0.0"}}
            elif method == "tools/list":
                result = {"tools": TOOL_DEFS}
            elif method == "tools/call":
                name = params.get("name", "")
                if name not in TOOLS:
                    raise ValueError("unknown tool " + name)
                out = TOOLS[name](params.get("arguments") or {})
                result = {"content": [{"type": "text",
                                       "text": json.dumps(out, ensure_ascii=False)}],
                          "isError": not out.get("ok", True)}
            elif method == "ping":
                result = {}
            else:
                return self.send_json(200, {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": "method not found"}})
        except Exception as e:
            result = {"content": [{"type": "text",
                                   "text": json.dumps({"ok": False, "error": str(e)})}],
                      "isError": True}
        self.send_json(200, {"jsonrpc": "2.0", "id": rid, "result": result})

if __name__ == "__main__":
    if not CFG.get("token"):
        sys.exit("REMOTE_MCP_TOKEN required (fail closed)")
    srv = ThreadingHTTPServer((CFG["bind"], int(CFG["port"])), H)
    print(f"remote-mcp on {CFG['bind']}:{CFG['port']}", flush=True)
    srv.serve_forever()
