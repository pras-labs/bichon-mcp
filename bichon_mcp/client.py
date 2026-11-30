import os
import re
import httpx
from mcp.server.mcpserver.exceptions import ToolError

_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.IGNORECASE)
_HEX32_RE = re.compile(r'^[0-9a-f]{32}$', re.IGNORECASE)
_REQUEST_TIMEOUT = float(os.environ.get("BICHON_REQUEST_TIMEOUT", "30"))


def _validate_envelope_id(envelope_id: str) -> None:
    if not _UUID_RE.match(envelope_id):
        raise ToolError(f"Invalid envelope_id format: must be a UUID")


def _validate_thread_id(thread_id: str) -> None:
    if not _HEX32_RE.match(thread_id) and not _UUID_RE.match(thread_id):
        raise ToolError(f"Invalid thread_id format")


class BichonClient:
    def __init__(self, base_url: str, access_token: str):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=_REQUEST_TIMEOUT,
        )

    async def _post(self, path: str, json: dict) -> dict:
        try:
            r = await self._client.post(path, json=json)
        except httpx.HTTPError as e:  # mcp 2.x hides non-ToolError messages from the model
            raise ToolError(f"Bichon unreachable: {e!r}") from e
        if not r.is_success:
            raise ToolError(f"Bichon API error {r.status_code}")
        return r.json()

    async def _get(self, path: str, params: dict | None = None) -> dict | list:
        try:
            r = await self._client.get(path, params=params)
        except httpx.HTTPError as e:  # mcp 2.x hides non-ToolError messages from the model
            raise ToolError(f"Bichon unreachable: {e!r}") from e
        if not r.is_success:
            raise ToolError(f"Bichon API error {r.status_code}")
        return r.json()

    async def list_accounts(self) -> list[dict]:
        return await self._get("/api/v1/minimal-account-list")

    async def list_mailboxes(self, account_id: int) -> dict:
        return await self._get(f"/api/v1/list-mailboxes/{account_id}")

    async def search_messages(
        self,
        text: str | None = None,
        sender: str | None = None,
        since: int | None = None,
        before: int | None = None,
        mailbox_ids: list[int] | None = None,
        account_ids: list[int] | None = None,
        page: int = 1,
        page_size: int = 20,
        **filters,
    ) -> dict:
        # since/before are unix milliseconds, matching Envelope.date.
        # filters: any other EmailSearchFilter field (subject, any_participant, tags, ...); None = unset.
        filter_obj: dict = {k: v for k, v in filters.items() if v is not None}
        if text:
            filter_obj["text"] = text
        if sender:
            filter_obj["from"] = sender
        if since is not None:
            filter_obj["since"] = since
        if before is not None:
            filter_obj["before"] = before
        if mailbox_ids:
            filter_obj["mailbox_ids"] = mailbox_ids
        if account_ids:
            filter_obj["account_ids"] = account_ids

        return await self._post("/api/v1/search-messages", {
            "filter": filter_obj,
            "page": page,
            "page_size": page_size,
            "sort_by": "DATE",
            "desc": True,
        })

    async def get_message_content(self, account_id: int, envelope_id: str) -> dict:
        _validate_envelope_id(envelope_id)
        return await self._get(f"/api/v1/message-content/{account_id}/{envelope_id}")

    async def get_thread_messages(
        self,
        account_id: int,
        thread_id: str,
        page: int = 1,
        page_size: int = 50,
    ) -> dict:
        _validate_thread_id(thread_id)
        return await self._get(
            f"/api/v1/get-thread-messages/{account_id}",
            params={"thread_id": thread_id, "page": page, "page_size": page_size},
        )

    async def close(self) -> None:
        await self._client.aclose()
