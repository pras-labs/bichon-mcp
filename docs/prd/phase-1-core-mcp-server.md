# PRD: Phase 1 — Core MCP Server

## Context

Build a Python MCP server that wraps the Bichon email archiver REST API so an
AI agent (Claude Code, Claude Desktop) can search and read locally-archived
emails without ever accessing Gmail/IMAP credentials directly.

Privacy guarantee: after initial sync, the AI only calls `localhost:15630`.

## Architecture

```
Email provider (Gmail/IMAP)
  → [one-time IMAP sync] → Bichon (Docker, localhost:15630)
  → [local Tantivy FTS + EML store]
  → [Bichon REST API, Bearer token auth]
  → [bichon-mcp] (MCP server, stdio transport)
  → AI agent (Claude Code / Claude Desktop)
```

## File structure

```
bichon-mcp/
├── .gitignore
├── pyproject.toml
├── bichon_mcp/
│   ├── __init__.py
│   ├── __main__.py
│   ├── client.py
│   └── server.py
```

## Dependencies

```toml
dependencies = [
    "mcp[cli]>=1.0",
    "httpx>=0.27",
    "html2text>=2024.2",
]
```

## Bichon API endpoints used

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/v1/search-messages` | Full-text + filter search |
| `GET`  | `/api/v1/message-content/{account_id}/{envelope_id}` | Email body (text + html) |
| `GET`  | `/api/v1/get-thread-messages/{account_id}` | Thread messages |

Auth: `Authorization: Bearer <token>` on all requests.

### Search filter fields (`EmailSearchFilter`)

| Field | Type | Description |
|-------|------|-------------|
| `text` | string | Full-text search |
| `from` | string | Sender filter |
| `since` | int64 | Unix timestamp (start) |
| `before` | int64 | Unix timestamp (end) |
| `mailbox_ids` | [uint64] | Filter by mailbox |
| `account_ids` | [uint64] | Filter by account |

Dates from tools are ISO strings (YYYY-MM-DD) — converted to unix timestamps before API call.

## MCP tools

### `search_emails(query, date_from?, date_to?, sender?, limit=20)`

- Maps to `POST /api/v1/search-messages`
- `limit` capped at 50
- Returns summaries only: `id`, `account_id`, `subject`, `from`, `to`, `date`, `preview`, `thread_id`, `has_attachments`
- Never returns full body

### `get_email(account_id, envelope_id)`

- Calls `GET /api/v1/message-content/{account_id}/{envelope_id}`
- Strips HTML via `html2text`
- Truncates body at 16,000 chars (~4000 tokens), appends `[truncated]`
- Returns: `account_id`, `envelope_id`, `body`, `attachment_count`

### `list_threads(subject_contains?, sender?, limit=10)`

- Searches with text/sender filter, groups client-side by `thread_id`
- Returns one entry per thread: `thread_id`, `account_id`, `subject`, `latest_from`, `latest_date`, `count`

### `get_sender_summary(email_address)`

- Searches with `sender` filter (page_size=200), aggregates client-side
- Returns: `email`, `count`, `first_seen`, `last_seen`, `top_subjects`

## Configuration

| Env var | Default | Description |
|---------|---------|-------------|
| `BICHON_BASE_URL` | `http://localhost:15630` | Bichon instance URL |
| `BICHON_ACCESS_TOKEN` | — | Bearer token (required) |

## Claude Desktop config

```json
{
  "mcpServers": {
    "bichon-email": {
      "command": "python",
      "args": ["-m", "bichon_mcp"],
      "env": {
        "BICHON_BASE_URL": "http://localhost:15630",
        "BICHON_ACCESS_TOKEN": "your-token-here"
      }
    }
  }
}
```

## Verification

```bash
pip install -e .

# tools/list smoke test
python3 -c "
import subprocess, json, os, threading, queue, time
proc = subprocess.Popen(['.venv/bin/python', '-m', 'bichon_mcp'],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    env={**os.environ, 'BICHON_BASE_URL':'http://localhost:15630','BICHON_ACCESS_TOKEN':'test'},
    text=True, bufsize=1)
q = queue.Queue()
threading.Thread(target=lambda: [q.put(l.strip()) for l in proc.stdout], daemon=True).start()
proc.stdin.write(json.dumps({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'t','version':'0'}}}) + '\n')
proc.stdin.write(json.dumps({'jsonrpc':'2.0','method':'notifications/initialized','params':{}}) + '\n')
proc.stdin.write(json.dumps({'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}}) + '\n')
proc.stdin.flush()
# read until id:2
deadline = time.time()+10
while time.time()<deadline:
    try:
        line = q.get(timeout=1)
        obj = json.loads(line)
        if obj.get('id')==2: print([t['name'] for t in obj['result']['tools']]); break
    except: pass
proc.terminate()
"
# Expected: ['search_emails', 'get_email', 'list_threads', 'get_sender_summary']
```
