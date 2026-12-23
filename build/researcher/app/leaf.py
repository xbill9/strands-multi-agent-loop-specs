"""What every generated leaf agent shares: Gemini on Vertex AI, and the A2A server."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable

from a2a.types import AgentSkill
from fastapi import FastAPI
from google import genai
from google.genai import types
from pydantic import BaseModel
from strands import Agent
from strands.models.gemini import GeminiModel
from strands.multiagent.a2a import A2AServer

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("loop.leaf")

google_search = types.Tool(google_search=types.GoogleSearch())


class _Recording:
    """A genai client (or part of one) that notes the Google Search queries in each streamed reply.

    Strands' GeminiModel drops grounding metadata from the stream, and it is the only
    record of whether the model searched.
    """

    def __init__(self, target, searches: list[str]):
        self._target, self._searches = target, searches

    def __getattr__(self, name):
        value = getattr(self._target, name)
        return _Recording(value, self._searches) if name in ("aio", "models") else value

    async def generate_content_stream(self, **kwargs):
        stream = await self._target.generate_content_stream(**kwargs)

        async def chunks():
            async for chunk in stream:
                for c in chunk.candidates or []:
                    for q in (c.grounding_metadata and c.grounding_metadata.web_search_queries) or []:
                        if q not in self._searches:
                            self._searches.append(q)
                            log.info("google_search %r", q)
                yield chunk

        return chunks()


class Gemini(GeminiModel):
    """GeminiModel on Vertex AI, with three attempts per request and the search queries kept in `searches`."""

    def __init__(self, model_id: str, builtin_tools: list[types.Tool] | None = None):
        self.searches: list[str] = []
        client = genai.Client(
            vertexai=True,
            project=os.environ["GOOGLE_CLOUD_PROJECT"],
            location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=3)),
        )
        extra = {"gemini_tools": builtin_tools} if builtin_tools else {}
        super().__init__(client=_Recording(client, self.searches), model_id=model_id, **extra)


class RunRequest(BaseModel):
    prompt: str


def leaf_app(make_agent: Callable[[str], Agent]) -> FastAPI:
    """The agent over A2A at /a2a/app (a new Agent per A2A context), and at /run for evals."""
    url = os.environ.get("APP_URL", f"http://127.0.0.1:{os.environ.get('PORT', '8080')}").rstrip("/")
    card = make_agent("")
    skill = AgentSkill(id=card.name, name=card.name, description=card.description, tags=[card.name])
    # Not enable_a2a_compliant_streaming: with it, a judge that writes any text before its
    # structured output would send that text and drop the JSON verdict.
    app = A2AServer(agent_factory=make_agent, http_url=f"{url}/a2a/app", skills=[skill]).to_fastapi_app()

    @app.get("/health")
    def health():
        return {"status": "ok", "agent": card.name}

    @app.post("/run")
    async def run(req: RunRequest):
        agent, t0 = make_agent(""), time.time()
        result = await agent.invoke_async(req.prompt)
        return {
            "agent": agent.name,
            "text": str(result).strip(),
            "searches": agent.model.searches,
            "seconds": round(time.time() - t0, 2),
            "usage": dict(result.metrics.accumulated_usage),
        }

    return app
