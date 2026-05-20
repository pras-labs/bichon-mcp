# PRD: Phase 2 — Mailbox Stats + Account/Mailbox Filtering

## Context

Bichon supports multi-account setups. The existing `search_emails` tool lacked
account and mailbox scoping, and there was no way for an AI agent to discover
available accounts/folders or get per-mailbox statistics.

This phase adds:
1. Account + mailbox discovery tools
2. Mailbox-scoped search (via existing `mailbox_ids`/`account_ids` filter fields)
3. Per-mailbox statistics (client-side aggregation)

## Bichon API endpoints added

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/api/v1/minimal-account-list` | List all accounts |
| `GET` | `/api/v1/list-mailboxes/{account_id}` | List mailbox folders |

### `MailBox` schema

| Field | Type | Description |
|-------|------|-------------|
| `id` | uint64 | Mailbox ID |
| `account_id` | uint64 | Parent account ID |
| `name` | string | Human-readable name (e.g. `INBOX`, `Sent Items`) |
| `exists` | uint32 | Total message count |
| `unseen` | uint32? | Unread count |

No per-mailbox stats endpoint exists in Bichon — stats are computed client-side
by searching with `mailbox_ids` filter and aggregating results.

## Changes

### `client.py`

New methods:
```python
async def list_accounts(self) -> list[dict]
    # GET /api/v1/minimal-account-list

async def list_mailboxes(self, account_id: int) -> dict
    # GET /api/v1/list-mailboxes/{account_id}
```

Extended `search_messages` signature:
```python
async def search_messages(
    self,
    text, sender, since, before,
    mailbox_ids: list[int] | None = None,   # NEW
    account_ids: list[int] | None = None,   # NEW
    page, page_size,
) -> dict
```

### `server.py`

#### `search_emails` — 2 new optional params

| Param | Type | Description |
|-------|------|-------------|
| `account_id` | int? | Scope to specific account |
| `mailbox_id` | int? | Scope to specific mailbox folder |

#### New tool: `list_accounts()`

Returns all accounts configured in Bichon.

```
Output: [{id, email}]
```

#### New tool: `list_mailboxes(account_id)`

Returns folder list for one account.

```
Input:  account_id: int
Output: [{id, name, total, unseen}]
```

#### New tool: `get_mailbox_stats(account_id, mailbox_id)`

Per-mailbox statistics via two search calls:
1. `page_size=1` → get `total_items` (cheap)
2. `page_size=200` → sample most recent 200 for frequency analysis

```
Input:  account_id: int, mailbox_id: int
Output:
  total_emails: int          (exact, from API)
  sampled: int               (up to 200)
  top_senders: [{sender, count}]   (top 10)
  top_subjects: [{subject, count}] (top 10)
  oldest_in_sample: int?     (unix timestamp)
  newest_in_sample: int?     (unix timestamp)
```

## Typical agent workflow

```
list_accounts()
  → [{id: 6316287040027549, email: "user@example.com"}]

list_mailboxes(account_id=6316287040027549)
  → [{id: 8177897..., name: "INBOX", total: 3702, unseen: 12}, ...]

get_mailbox_stats(account_id=6316287040027549, mailbox_id=8177897...)
  → {total_emails: 3702, top_senders: [...], top_subjects: [...]}

search_emails(query="invoice", account_id=6316287040027549, mailbox_id=8177897...)
  → [email summaries scoped to INBOX]
```

## Verification

```bash
# list accounts
mcp__bichon-email__list_accounts

# list mailboxes
mcp__bichon-email__list_mailboxes '{"account_id": <id>}'

# mailbox stats
mcp__bichon-email__get_mailbox_stats '{"account_id": <id>, "mailbox_id": <inbox_id>}'

# scoped search
mcp__bichon-email__search_emails '{"query":"invoice","account_id":<id>,"mailbox_id":<inbox_id>}'
```

## Limitations

- `get_mailbox_stats` frequency analysis samples only the 200 most recent emails.
  For large mailboxes (thousands of emails), top subjects/senders reflect recent activity only.
- Bichon's `list-mailboxes` endpoint requires a running account sync to return accurate `exists` counts.
