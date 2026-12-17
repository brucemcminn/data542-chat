"""Run the site locally, with its chat page connected to the live chat.

    .venv/bin/python tests/dev_server.py

Then open http://localhost:8002/chat/. The site comes from the data542 repo next to this one.
Claude writes every answer, so questions cost real credits and count toward the daily limits.
When the live chat is turned off, the page says so.
"""

from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

SITE = Path(__file__).resolve().parents[2] / "data542"
PAGE = "http://localhost:8002"
LIVE = "https://oxnxfifneyi3etobbwxcwjvem40pcpfh.lambda-url.us-west-2.on.aws/ask"

client = httpx2.AsyncClient(timeout=120)


async def ask(request):
    # Another site open in the same browser must not be able to spend credits through this server.
    if request.headers.get("origin") != PAGE:
        return JSONResponse({"code": "wrong_site", "message": "Use the local chat page."}, 403)
    headers = {"content-type": "application/json", "origin": "https://data542.com"}
    reply = await client.send(
        client.build_request("POST", LIVE, content=await request.body(), headers=headers), stream=True)
    return StreamingResponse(reply.aiter_bytes(), reply.status_code, media_type=reply.headers.get("content-type"),
                             background=BackgroundTask(reply.aclose))


@asynccontextmanager
async def lifespan(_):
    yield
    await client.aclose()


app = Starlette(routes=[Route("/ask", ask, methods=["POST"]), Mount("/", StaticFiles(directory=SITE, html=True))],
                lifespan=lifespan)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8002)
