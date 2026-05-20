# PRD: Phase 3 — TTL Cache for Mailbox Stats

## Context

`get_mailbox_stats` made 2 HTTP requests to Bichon on every call (one for total
count, one for 200-item sample). Stats don't change second-to-second, so repeated
calls within a short window wasted latency for no benefit.

This phase adds an in-process TTL cache keyed on `(account_id, mailbox_id)`.

## Design

- **Store**: module-level dict `_stats_cache: dict[tuple, tuple[float, dict]]`
  - key: `(account_id, mailbox_id)`
  - value: `(cached_at: float, result: dict)`
- **No extra dependency**: uses stdlib `time.time()` — no `cachetools` needed
- **TTL source**: `BICHON_STATS_CACHE_TTL` env var, read once at import time
- **Disable**: set `BICHON_STATS_CACHE_TTL=0`

## Configuration

| Env var | Default | Description |
|---------|---------|-------------|
| `BICHON_STATS_CACHE_TTL` | `300` | Cache TTL in seconds. `0` = disabled |

## Behavior

- Cache miss → 2 Bichon API calls, result stored with current timestamp
- Cache hit → return stored result immediately, no API calls
- Response includes `"cached": true/false` field so the caller knows

## Implementation (`server.py`)

```python
_STATS_CACHE_TTL = int(os.environ.get("BICHON_STATS_CACHE_TTL", "300"))
_stats_cache: dict[tuple, tuple[float, dict]] = {}

# in get_mailbox_stats:
cache_key = (account_id, mailbox_id)
if _STATS_CACHE_TTL > 0 and cache_key in _stats_cache:
    cached_at, cached_result = _stats_cache[cache_key]
    if time.time() - cached_at < _STATS_CACHE_TTL:
        return {**cached_result, "cached": True}

# ... compute result ...

if _STATS_CACHE_TTL > 0:
    _stats_cache[cache_key] = (time.time(), result)
return {**result, "cached": False}
```

## Verification

Call `get_mailbox_stats` twice with same args — second call returns `cached: true`
and completes in <1ms vs ~160ms for a live call.

```
call 1: cached=False, took 0.16s
call 2: cached=True,  took 0.00s
```

## Limitations

- Cache lives in-process only — restarting the server clears it
- No per-key invalidation — cache expires only on TTL
- `_stats_cache` grows unbounded if many unique `(account_id, mailbox_id)` pairs
  are queried; acceptable given typical single-user Bichon deployments
