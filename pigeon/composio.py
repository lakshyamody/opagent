"""Talks to Composio for the sheet and Gmail.

Two kinds of key work in config "composio": {"api_key"}:
- a "For You" consumer key (starts with ck_): calls go through Composio's MCP endpoint, using the
  Gmail / Google Sheets accounts connected on that Composio login;
- a project API key: calls go through the REST API (backend.composio.dev).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import urllib.request
from pathlib import Path

MCP_URL = "https://connect.composio.dev/mcp"
API = "https://backend.composio.dev"


def is_consumer(key: str) -> bool:
    return (key or "").strip().startswith("ck_")


def mcp(key: str, name: str, args: dict, timeout: int = 150) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode()
    req = urllib.request.Request(MCP_URL, data=body, method="POST", headers={
        "x-consumer-api-key": key.strip(), "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
    msg = None
    for line in raw.splitlines():
        if line.startswith("data:"):
            try:
                m = json.loads(line[5:])
            except Exception:
                continue
            if "result" in m or "error" in m:
                msg = m
    if msg is None:
        try:
            msg = json.loads(raw)
        except Exception:
            raise RuntimeError(f"{name}: bad reply {raw[:200]}")
    if msg.get("error"):
        raise RuntimeError(f"{name}: {str(msg['error'])[:200]}")
    text = "".join(c.get("text", "") for c in msg["result"].get("content", []) if c.get("type") == "text")
    try:
        return json.loads(text)
    except Exception:
        return {"text": text}


def accounts(key: str, toolkit: str) -> list[dict]:
    """Active accounts for a toolkit on the consumer login: [{"id", "alias", "email"}]."""
    out = mcp(key, "COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [{"name": toolkit, "action": "list"}]})
    accs = (((out.get("data") or {}).get("results") or {}).get(toolkit) or {}).get("accounts") or []
    return [{"id": a["id"], "alias": a.get("alias", ""), "email": ((a.get("user_info") or {}).get("email") or "").lower()}
            for a in accs if a.get("status") == "active"]


def _unwrap(r: dict) -> dict:
    d = r.get("response", r)
    if isinstance(d, dict) and "data" in d and isinstance(d["data"], dict):
        d = d["data"]
    if isinstance(d, dict) and isinstance(d.get("response_data"), dict):
        d = d["response_data"]
    return d if isinstance(d, dict) else {}


def execute(key: str, slug: str, args: dict, account: str | None = None) -> dict:
    item = {"tool_slug": slug, "arguments": args}
    if account:
        item["account"] = account
    out = mcp(key, "COMPOSIO_MULTI_EXECUTE_TOOL", {"sync_response_to_workbench": False, "tools": [item]})
    res = ((out.get("data") or {}).get("results") or [])
    r = res[0] if res else {}
    resp = r.get("response") if isinstance(r.get("response"), dict) else {}
    err = r.get("error") or resp.get("error")
    if not res or err or resp.get("successful") is False:
        raise RuntimeError(f"{slug}: {str(err or out.get('error') or r)[:300]}")
    if "data_preview" in resp and "data" not in resp:  # Composio only sent a preview: never act on partial data
        raise RuntimeError(f"{slug}: response too large to read in one go")
    return _unwrap(r)


def send_with_attachment(key: str, account: str, args: dict, file: str) -> dict:
    """Gmail needs an uploaded file key, so this runs in Composio's workbench: write the file, upload it, send."""
    p = Path(file)
    b64 = base64.b64encode(p.read_bytes()).decode()
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    code = (
        "import base64, json, os\n"
        f"name = {json.dumps(p.name)}\n"
        "os.makedirs('/home/user/pigeon_out', exist_ok=True)\n"
        "path = '/home/user/pigeon_out/' + name\n"
        f"open(path, 'wb').write(base64.b64decode({json.dumps(b64)}))\n"
        "up, err = upload_local_file(path)\n"
        "if err:\n    print(json.dumps({'ok': False, 'error': 'upload: ' + str(err)[:300]}))\n"
        "else:\n"
        "    d = up.get('data', up) if isinstance(up, dict) else {}\n"
        "    s3 = d.get('s3key') or up.get('s3key')\n"
        f"    args = json.loads({json.dumps(json.dumps(args))})\n"
        f"    args['attachment'] = {{'name': name, 'mimetype': {json.dumps(mime)}, 's3key': s3}}\n"
        f"    res, err = run_composio_tool('GMAIL_SEND_EMAIL', args, account={json.dumps(account)})\n"
        "    ok = not err and (res or {}).get('successful', True) is not False\n"
        "    print(json.dumps({'ok': ok, 'error': str(err or (res or {}).get('error') or '')[:300]}))\n"
    )
    out = mcp(key, "COMPOSIO_REMOTE_WORKBENCH", {"code_to_execute": code, "thought": "send list email with attachment"}, timeout=200)
    blob = json.dumps(out)
    if '\\"ok\\": true' in blob or '"ok": true' in blob:
        return {"ok": True}
    raise RuntimeError(f"email with attachment failed: {blob[:400]}")
