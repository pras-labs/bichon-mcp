"""End-to-end smoke test: runs bichon_mcp over stdio against a stub Bichon REST API.

Run: .venv/bin/python tests/smoke.py
"""
import json
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

TOKEN = "test-token"
UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
THREAD = "0123456789abcdef0123456789abcdef"


def envelope(eid: str) -> dict:
    return {
        "id": eid, "account_id": 1, "mailbox_id": 3, "mailbox_name": "INBOX",
        "subject": "Invoice", "from": "billing@example.com", "from_name": "Billing",
        "to": ["me@example.com"], "cc": [], "bcc": [], "date": 1767225600000,
        "preview": "Your invoice", "thread_id": THREAD, "attachment_count": 1, "tags": ["finance"],
    }


ROUTES = {
    "/api/v1/minimal-account-list": [{"id": 1, "email": "me@example.com"}],
    "/api/v1/search-messages": {"items": [envelope(UUID_A)], "total_items": 1},
    "/api/v1/get-thread-messages/1": {"items": [envelope(UUID_A), envelope(UUID_B)], "total_items": 2},
    f"/api/v1/message-content/1/{UUID_A}": {
        "text": "Hello", "html": None,
        "attachments": [{"filename": "inv.pdf", "file_type": "application/pdf", "size": 10, "inline": False}],
    },
    f"/api/v1/message-content/1/{UUID_B}": {"text": "Hi", "html": None, "attachments": None},
}
requests: list[tuple[str, dict]] = []  # (path, body-or-query) as Bichon received them


class Stub(BaseHTTPRequestHandler):
    def _reply(self, payload):
        assert self.headers["Authorization"] == f"Bearer {TOKEN}", self.headers
        url = urlparse(self.path)
        if url.path not in ROUTES:
            self.send_response(404); self.end_headers(); return
        requests.append((url.path, payload if payload is not None else parse_qs(url.query)))
        body = json.dumps(ROUTES[url.path]).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(None)

    def do_POST(self):
        self._reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=srv.serve_forever, daemon=True).start()

repo = Path(__file__).resolve().parent.parent
env = {"BICHON_BASE_URL": f"http://127.0.0.1:{srv.server_port}", "BICHON_ACCESS_TOKEN": TOKEN, "PYTHONPATH": str(repo)}
proc = subprocess.Popen([sys.executable, "-m", "bichon_mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, env=env, text=True, cwd=repo)  # -m imports from cwd first
_next_id = 0


def send(msg):
    proc.stdin.write(json.dumps(msg) + "\n"); proc.stdin.flush()


def rpc(method, params):
    global _next_id
    _next_id += 1
    send({"jsonrpc": "2.0", "id": _next_id, "method": method, "params": params})
    while True:
        r = json.loads(proc.stdout.readline())
        if r.get("id") == _next_id:
            return r


def call(name, **arguments):
    """Returns (is_error, payload): payload is the tool's structured result or its error text."""
    res = rpc("tools/call", {"name": name, "arguments": arguments})["result"]
    if res.get("isError"):
        return True, res["content"][0]["text"]
    sc = res.get("structuredContent")
    return False, sc.get("result", sc) if sc is not None else json.loads(res["content"][0]["text"])


def ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp()) * 1000


try:
    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "smoke", "version": "0"}})
    assert init["result"]["serverInfo"]["name"] == "bichon-email", init
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    tools = {t["name"] for t in rpc("tools/list", {})["result"]["tools"]}
    assert tools == {"list_accounts", "list_mailboxes", "get_mailbox_stats", "search_emails", "get_email",
                     "get_thread", "list_threads", "get_sender_summary"}, tools

    err, accounts = call("list_accounts")
    assert not err and accounts[0]["email"] == "me@example.com", accounts

    # Dates go out as inclusive unix-ms bounds; new filters pass through; unset filters are omitted.
    err, hits = call("search_emails", query="invoice", date_from="2026-01-01", date_to="2026-01-31",
                     any_participant="alice@example.com", tags=["finance"], has_attachment=True, match_all=False)
    assert not err, hits
    f = requests[-1][1]["filter"]
    assert f["since"] == ms(2026, 1, 1) and f["before"] == ms(2026, 2, 1) - 1, f
    assert f["any_participant"] == "alice@example.com" and f["tags"] == ["finance"], f
    assert f["has_attachment"] is True and f["match_all"] is False and "from" not in f and "subject" not in f, f
    assert hits[0]["mailbox"] == "INBOX" and hits[0]["from_name"] == "Billing" and hits[0]["tags"] == ["finance"], hits

    err, msg = call("search_emails", query="x", date_to="31/01/2026")
    assert err and "date_to must be an ISO date" in msg, msg

    err, thread = call("get_thread", account_id=1, thread_id=THREAD, limit=500)
    assert not err and [m["id"] for m in thread] == [UUID_A, UUID_B], thread
    q = requests[-1][1]
    assert q["thread_id"] == [THREAD] and q["page_size"] == ["100"], q

    err, msg = call("get_thread", account_id=1, thread_id="not-a-thread")
    assert err and "Invalid thread_id" in msg, msg

    err, email = call("get_email", account_id=1, envelope_id=UUID_A)
    assert not err and email["attachments"] == [
        {"filename": "inv.pdf", "type": "application/pdf", "size": 10, "inline": False}], email
    err, email = call("get_email", account_id=1, envelope_id=UUID_B)
    assert not err and email["attachment_count"] == 0 and email["attachments"] == [], email

    err, msg = call("list_mailboxes", account_id=0)
    assert err and "account_id must be a positive integer" in msg, msg

    srv.shutdown(); srv.server_close()
    err, msg = call("list_accounts")
    assert err and "Bichon unreachable" in msg, msg
finally:
    proc.terminate()

print(f"smoke OK: {len(tools)} tools")
