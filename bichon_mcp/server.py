import os
import re
import time
from collections import Counter
from datetime import date, datetime, timezone

import html2text as _html2text
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from bichon_mcp.client import BichonClient

MAX_BODY_CHARS = 16_000
_STATS_CACHE_TTL = int(os.environ.get("BICHON_STATS_CACHE_TTL", "300"))
_stats_cache: dict[tuple, tuple[float, dict]] = {}

_EMAIL_RE = re.compile(r'^[^@\s]{1,64}@[^@\s]{1,255}$')

mcp = MCPServer("bichon-email")
_client: BichonClient | None = None


def _get_client() -> BichonClient:
    global _client
    if _client is None:
        base_url = os.environ.get("BICHON_BASE_URL", "http://localhost:15630")
        token = os.environ.get("BICHON_ACCESS_TOKEN", "")
        if not token:
            raise ToolError("BICHON_ACCESS_TOKEN env var not set")
        _client = BichonClient(base_url, token)
    return _client


def _iso_to_ms(date_str: str | None, name: str, end_of_day: bool = False) -> int | None:
    """ISO date -> unix ms (Bichon's date unit). end_of_day gives the last ms of that UTC day,
    since Bichon's `before` bound is inclusive."""
    if not date_str:
        return None
    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        raise ToolError(f"{name} must be an ISO date (YYYY-MM-DD)")
    start = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()) * 1000
    return start + 86_400_000 - 1 if end_of_day else start


def _validate_id(value: int, name: str) -> None:
    if value <= 0:
        raise ToolError(f"{name} must be a positive integer")


def _validate_str(value: str | None, name: str, max_len: int) -> None:
    if value is not None and len(value) > max_len:
        raise ToolError(f"{name} exceeds maximum length of {max_len}")


def _format_envelope(env: dict) -> dict:
    return {
        "id": env["id"],
        "account_id": env["account_id"],
        "mailbox": env.get("mailbox_name"),
        "subject": env["subject"],
        "from": env["from"],
        "from_name": env.get("from_name"),
        "to": env.get("to", []),
        "cc": env.get("cc", []),
        "date": env["date"],
        "preview": env.get("preview", ""),
        "thread_id": env["thread_id"],
        "has_attachments": env.get("attachment_count", 0) > 0,
        "tags": env.get("tags") or [],
    }


@mcp.tool()
async def list_accounts() -> list[dict]:
    """List all email accounts configured in Bichon. Returns account id and email address."""
    return await _get_client().list_accounts()


@mcp.tool()
async def list_mailboxes(account_id: int) -> list[dict]:
    """List mailbox folders for an account (INBOX, Sent, etc.).
    Use list_accounts to find account_id. Returns id, name, total message count, unseen count."""
    _validate_id(account_id, "account_id")
    result = await _get_client().list_mailboxes(account_id)
    return [
        {
            "id": m["id"],
            "name": m["name"],
            "total": m["exists"],
            "unseen": m.get("unseen", 0),
        }
        for m in result.get("mailboxes", [])
    ]


@mcp.tool()
async def get_mailbox_stats(account_id: int, mailbox_id: int) -> dict:
    """Stats for a specific mailbox folder: total count, top senders, top subjects by frequency.
    Use list_mailboxes to find mailbox_id. Samples up to 200 most recent emails.
    Results cached for BICHON_STATS_CACHE_TTL seconds (default 300). Set to 0 to disable."""
    _validate_id(account_id, "account_id")
    _validate_id(mailbox_id, "mailbox_id")

    cache_key = (account_id, mailbox_id)
    if _STATS_CACHE_TTL > 0 and cache_key in _stats_cache:
        cached_at, cached_result = _stats_cache[cache_key]
        if time.time() - cached_at < _STATS_CACHE_TTL:
            return {**cached_result, "cached": True}

    client = _get_client()

    first = await client.search_messages(
        mailbox_ids=[mailbox_id], account_ids=[account_id], page_size=1
    )
    total = first.get("total_items", 0)

    sample = await client.search_messages(
        mailbox_ids=[mailbox_id], account_ids=[account_id], page_size=200
    )
    items = sample.get("items", [])

    senders = [e["from"] for e in items]
    subjects = [e["subject"] for e in items]
    dates = [e["date"] for e in items]

    top_senders = [{"sender": s, "count": c} for s, c in Counter(senders).most_common(10)]
    top_subjects = [{"subject": s, "count": c} for s, c in Counter(subjects).most_common(10)]

    result = {
        "account_id": account_id,
        "mailbox_id": mailbox_id,
        "total_emails": total,
        "sampled": len(items),
        "top_senders": top_senders,
        "top_subjects": top_subjects,
        "oldest_in_sample": min(dates) if dates else None,
        "newest_in_sample": max(dates) if dates else None,
    }
    if _STATS_CACHE_TTL > 0:
        _stats_cache[cache_key] = (time.time(), result)
    return {**result, "cached": False}


@mcp.tool()
async def search_emails(
    query: str,
    date_from: str | None = None,
    date_to: str | None = None,
    sender: str | None = None,
    account_id: int | None = None,
    mailbox_id: int | None = None,
    limit: int = 20,
    subject: str | None = None,
    to: str | None = None,
    any_participant: str | None = None,
    has_attachment: bool | None = None,
    attachment_name: str | None = None,
    tags: list[str] | None = None,
    match_all: bool | None = None,
) -> list[dict]:
    """Search emails by full-text query, date range, sender, and/or mailbox folder.
    Returns summaries only (no body). Use get_email for full content, get_thread for the conversation.
    query may be "" when searching by other filters only.
    date_from/date_to accept ISO dates (YYYY-MM-DD), both inclusive (UTC). Max limit is 50.
    subject: words in the subject. to: recipient address.
    any_participant: address appearing in from/to/cc/bcc (e.g. "all email with alice@x.com").
    has_attachment: true/false. attachment_name: words in an attachment filename.
    tags: match messages with any of these tags. match_all: false = any query word may match
    (default: all words must match).
    Use list_accounts + list_mailboxes to find account_id and mailbox_id."""
    _validate_str(query, "query", 500)
    for value, name in ((sender, "sender"), (to, "to"), (any_participant, "any_participant")):
        _validate_str(value, name, 254)
    _validate_str(subject, "subject", 500)
    _validate_str(attachment_name, "attachment_name", 255)
    if tags is not None:
        if len(tags) > 20:
            raise ToolError("tags accepts at most 20 values")
        for t in tags:
            _validate_str(t, "tag", 100)
    if account_id is not None:
        _validate_id(account_id, "account_id")
    if mailbox_id is not None:
        _validate_id(mailbox_id, "mailbox_id")
    limit = max(1, min(limit, 50))
    client = _get_client()
    result = await client.search_messages(
        text=query or None,
        sender=sender,
        since=_iso_to_ms(date_from, "date_from"),
        before=_iso_to_ms(date_to, "date_to", end_of_day=True),
        mailbox_ids=[mailbox_id] if mailbox_id is not None else None,
        account_ids=[account_id] if account_id is not None else None,
        page_size=limit,
        subject=subject or None,
        to=to or None,
        any_participant=any_participant or None,
        has_attachment=has_attachment,
        attachment_name=attachment_name or None,
        tags=tags or None,
        match_all=match_all,
    )
    return [_format_envelope(e) for e in result.get("items", [])]


@mcp.tool()
async def get_email(account_id: int, envelope_id: str) -> dict:
    """Get full plain-text content of an email. account_id and envelope_id come from search_emails results.
    HTML is stripped. Body is truncated at ~4000 tokens."""
    _validate_id(account_id, "account_id")
    client = _get_client()
    content = await client.get_message_content(account_id, envelope_id)

    body = content.get("text") or ""
    html_body = content.get("html") or ""
    if not body and html_body:
        try:
            h = _html2text.HTML2Text()
            h.ignore_links = False
            h.ignore_images = True
            body = h.handle(html_body)
        except Exception:
            body = "[Error: could not parse HTML body]"

    truncated = False
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS]
        truncated = True

    attachments = [
        {"filename": a.get("filename"), "type": a.get("file_type"), "size": a.get("size"), "inline": a.get("inline", False)}
        for a in content.get("attachments") or []  # Bichon sends null when there are none
    ]
    return {
        "account_id": account_id,
        "envelope_id": envelope_id,
        "body": body + ("\n\n[truncated]" if truncated else ""),
        "attachment_count": len(attachments),
        "attachments": attachments,
    }


@mcp.tool()
async def get_thread(account_id: int, thread_id: str, limit: int = 50) -> list[dict]:
    """List all messages in a conversation thread, as summaries (no body).
    account_id and thread_id come from search_emails or list_threads results. Max limit is 100.
    Use get_email on a message id to read its content.
    Not available for Bichon view accounts; use search_emails there."""
    _validate_id(account_id, "account_id")
    limit = max(1, min(limit, 100))
    result = await _get_client().get_thread_messages(account_id, thread_id, page_size=limit)
    return [_format_envelope(e) for e in result.get("items", [])]


@mcp.tool()
async def list_threads(
    subject_contains: str | None = None,
    sender: str | None = None,
    limit: int = 10,
) -> list[dict]:
    """List email threads by grouping search results on thread_id.
    Returns one entry per thread with message count and latest date."""
    _validate_str(subject_contains, "subject_contains", 500)
    _validate_str(sender, "sender", 254)
    client = _get_client()
    result = await client.search_messages(
        text=subject_contains,
        sender=sender,
        page_size=200,
    )

    seen: dict[str, dict] = {}
    for env in result.get("items", []):
        tid = env["thread_id"]
        if tid not in seen:
            seen[tid] = {
                "thread_id": tid,
                "account_id": env["account_id"],
                "subject": env["subject"],
                "latest_from": env["from"],
                "latest_date": env["date"],
                "count": 1,
            }
        else:
            seen[tid]["count"] += 1
            if env["date"] > seen[tid]["latest_date"]:
                seen[tid]["latest_date"] = env["date"]
                seen[tid]["latest_from"] = env["from"]

    threads = sorted(seen.values(), key=lambda t: t["latest_date"], reverse=True)
    return threads[:limit]


@mcp.tool()
async def get_sender_summary(email_address: str) -> dict:
    """Aggregate stats for a sender: total count, date range, top subjects."""
    _validate_str(email_address, "email_address", 254)
    if not _EMAIL_RE.match(email_address):
        raise ToolError("email_address must be a valid email address")
    client = _get_client()
    result = await client.search_messages(sender=email_address, page_size=200)
    items = result.get("items", [])

    if not items:
        return {"email": email_address, "count": 0}

    dates = [e["date"] for e in items]
    subjects = [e["subject"] for e in items]
    top_subjects = [s for s, _ in Counter(subjects).most_common(10)]

    return {
        "email": email_address,
        "count": result.get("total_items", len(items)),
        "first_seen": min(dates),
        "last_seen": max(dates),
        "top_subjects": top_subjects,
    }


def main() -> None:
    mcp.run()
