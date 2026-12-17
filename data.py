"""The four data tools, which run on the data542 MCP server."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx2

from config import Settings

# The same tools the MCP server lists. They are written out here so that the text Claude
# reads is fixed, and tests/test_live.py checks that they still match the server.
TOOLS = [
    {
        "name": "list_datasets",
        "description": "List every dataset that can be queried, with a one-line description of each. Call this "
                       "first, unless you already know which dataset you need.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_data_definitions",
        "description": "Get one dataset's grain, refresh schedule, notes, and columns with types and units. Read "
                       "this before writing SQL: the notes cover known problems in the data.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"dataset": {"type": "string", "description": "A name from list_datasets."}},
            "required": ["dataset"],
            "additionalProperties": False,
        },
    },
    {
        "name": "query",
        "description": "Run one read-only SELECT (DuckDB SQL) on the datasets from list_datasets. Use dataset names "
                       "as table names. Joins, CTEs, and window functions work. Anything other than a single SELECT "
                       "on those datasets is rejected. At most 100 rows come back, and truncated is true when there "
                       "were more, so aggregate or filter in SQL. Returns JSON with columns, rows, and truncated.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_pipeline",
        "description": "Explain how one pipeline is built, from its source through S3 to Power BI.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": ["tempest-weather", "swing-trader", "currency-volatility"]}},
            "required": ["name"],
            "additionalProperties": False,
        },
    },
]
NAMES = {tool["name"] for tool in TOOLS}


class DataUnavailable(Exception):
    """The MCP server could not be reached or did not answer properly."""


@dataclass
class Result:
    text: str  # what Claude reads
    is_error: bool = False
    table: dict[str, Any] | None = None  # what the page shows, for a query that worked


def compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class DataServer:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings):
        self.http = http
        self.settings = settings

    async def call(self, name: str, arguments: dict[str, Any]) -> Result:
        if name not in NAMES:
            return Result(f"There is no tool named {name}.", is_error=True)
        reply = await self._post(name, arguments)
        structured = reply.get("structuredContent")
        if structured is not None:
            text = compact(structured)
        else:
            text = "\n".join(part["text"] for part in reply["content"] if part["type"] == "text")
        if reply.get("isError"):
            return Result(text[:2_000], is_error=True)
        if name == "query":
            return self._shape(arguments["sql"], json.loads(text))
        return Result(text[: self.settings.result_chars])

    async def _post(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        # The server keeps no state between requests, so a tool call needs no handshake.
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        headers = {"accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"}
        try:
            response = await self.http.post(self.settings.mcp_url, json=request, headers=headers, timeout=35)
            response.raise_for_status()
            return response.json()["result"]
        except (httpx2.HTTPError, ValueError, KeyError) as exc:
            raise DataUnavailable(f"{name}: {type(exc).__name__}: {exc}") from exc

    def _shape(self, sql: str, found: dict[str, Any]) -> Result:
        """Cut a query result down to what Claude may read."""
        columns, rows = found["columns"], found["rows"][: self.settings.rows]
        while True:
            truncated = found["truncated"] or len(rows) < len(found["rows"])
            text = compact({"columns": columns, "rows": rows, "truncated": truncated})
            if len(text) <= self.settings.result_chars:
                break
            if len(rows) <= 1:
                return Result("That result is too large to read. Select fewer columns or shorter values.", is_error=True)
            rows = rows[: len(rows) // 2]
        shown = rows[: self.settings.page_rows]
        table = {"sql": sql, "columns": columns, "rows": shown, "truncated": truncated or len(shown) < len(rows)}
        return Result(text, table=table)
