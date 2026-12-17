"""Stand-ins for Claude and the MCP server. The real SDK talks to them, so its parsing is tested too."""

import json

import anthropic
import httpx2

USAGE = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


def text(value, stop="end_turn", output_tokens=100):
    return {"blocks": [{"type": "text", "text": value}], "stop": stop, "output_tokens": output_tokens}


def tool(name, _note=None, output_tokens=100, **arguments):
    blocks = [{"type": "thinking", "thinking": "", "signature": "sig-1"}]
    if _note:
        blocks.append({"type": "text", "text": _note})
    blocks.append({"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": arguments})
    return {"blocks": blocks, "stop": "tool_use", "output_tokens": output_tokens}


def sse(reply):
    """A reply in the Messages API's streaming format."""
    events = [{"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {**USAGE, "output_tokens": 1}}}]
    for i, block in enumerate(reply["blocks"]):
        if block["type"] == "text":
            start = {"type": "text", "text": ""}
            deltas = [{"type": "text_delta", "text": word} for word in block["text"].split(" ")]
            for d in deltas[1:]:
                d["text"] = " " + d["text"]
        elif block["type"] == "tool_use":
            start = {**block, "input": {}}
            deltas = [{"type": "input_json_delta", "partial_json": json.dumps(block["input"])}]
        else:
            start = {"type": "thinking", "thinking": "", "signature": ""}
            deltas = [{"type": "signature_delta", "signature": block["signature"]}]
        events.append({"type": "content_block_start", "index": i, "content_block": start})
        events += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": i})
    events.append({"type": "message_delta", "delta": {"stop_reason": reply["stop"], "stop_sequence": None},
                   "usage": {"output_tokens": reply["output_tokens"]}})
    events.append({"type": "message_stop"})
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class FakeClaude:
    """Plays back scripted replies. The last one repeats. An httpx2.Response is sent as it is."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.client = anthropic.AsyncAnthropic(
            api_key="test", max_retries=0, base_url="https://claude.test",
            http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(self._reply)))

    async def _reply(self, request):
        self.requests.append(json.loads(request.content))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if callable(reply):
            reply = await reply()
        if isinstance(reply, httpx2.Response):
            return reply
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse(reply))


def claude_error(status, message):
    return httpx2.Response(status, json={"type": "error", "error": {"type": "error", "message": message}})


def rows(count, columns=("day", "high"), truncated=False):
    return {"columns": list(columns), "rows": [[i, i * 1.5] for i in range(count)], "row_count": count,
            "truncated": truncated}


class FakeData:
    """The MCP server. Set result to a query result, an error string, or an httpx2.Response."""

    def __init__(self):
        self.result = rows(2)
        self.calls = []
        self.http = httpx2.AsyncClient(transport=httpx2.MockTransport(self._reply))

    def _reply(self, request):
        call = json.loads(request.content)["params"]
        self.calls.append(call)
        if isinstance(self.result, httpx2.Response):
            return self.result
        if isinstance(self.result, str):
            result = {"content": [{"type": "text", "text": self.result}], "isError": True}
        elif call["name"] == "query":
            result = {"content": [{"type": "text", "text": json.dumps(self.result)}], "isError": False}
        else:
            result = {"content": [{"type": "text", "text": "{\n}"}], "isError": False,
                      "structuredContent": {"name": "weather_5min"}}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})
