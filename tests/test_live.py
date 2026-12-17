"""Checks against the real MCP server. Free, but off by default: pytest -m live"""

import asyncio

import httpx2
import pytest

from config import Settings
from data import TOOLS, DataServer

pytestmark = pytest.mark.live


def test_tools_match_the_server():
    reply = httpx2.post(Settings().mcp_url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers={"accept": "application/json, text/event-stream"}, timeout=40).json()
    server = {t["name"]: t["inputSchema"] for t in reply["result"]["tools"]}
    assert set(server) == {t["name"] for t in TOOLS}
    for tool in TOOLS:
        ours, theirs = tool["input_schema"], server[tool["name"]]
        assert set(ours["properties"]) == set(theirs["properties"])
        for name, field in ours["properties"].items():
            assert field.get("enum") == theirs["properties"][name].get("enum")


def test_each_tool_answers():
    async def run():
        async with httpx2.AsyncClient() as http:
            server = DataServer(http, Settings())
            return [await server.call(*c) for c in [
                ("list_datasets", {}),
                ("get_data_definitions", {"dataset": "weather_5min"}),
                ("describe_pipeline", {"name": "swing-trader"}),
                ("query", {"sql": "SELECT count(*) AS n FROM weather_5min"}),
                ("query", {"sql": "DROP VIEW weather_5min"}),
                ("query", {"sql": "SELECT repeat(chr(120), 900000) AS x FROM weather_5min LIMIT 1"}),
            ]]

    results = asyncio.run(run())
    assert [r.is_error for r in results] == [False, False, False, False, True, True]
    assert "weather_5min" in results[0].text and results[3].table["columns"] == ["n"]
    # The size limit must never cut off a dataset's definitions.
    assert results[1].text.endswith("}")
