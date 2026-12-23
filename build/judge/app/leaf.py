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
    record of whether the model searched. The built-in tools are set again as objects:
    GeminiModel sends them as dicts, and google-genai 3.x drops the empty google_search one.
    """

    def __init__(self, target, searches: list[str], tools: list[types.Tool]):
        self._target, self._searches, self._tools = target, searches, tools

    def __getattr__(self, name):
        value = getattr(self._target, name)
        return _Recording(value, self._searches, self._tools) if name in ("aio", "models") else value

    async def generate_content_stream(self, *, config: dict, **kwargs):
        if self._tools:
            config = {**config, "tools": self._tools}
        stream = await self._target.generate_content_stream(config=config, **kwargs)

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
    """GeminiModel on Vertex AI, with three attempts per request and the search queries kept in `searches`.

    `output_schema` goes to Gemini as its response schema, and the reply is the JSON text.
    Strands' own structured_output_model sends it as a forced tool call instead, and with
    that the judge fails research it passes with the response schema (see README).
    """

    def __init__(
        self,
        model_id: str,
        builtin_tools: list[types.Tool] | None = None,
        output_schema: type[BaseModel] | None = None,
    ):
        self.searches: list[str] = []
        client = genai.Client(
            vertexai=True,
            project=os.environ["GOOGLE_CLOUD_PROJECT"],
            location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=3)),
        )
        extra: dict = {"gemini_tools": builtin_tools} if builtin_tools else {}
        if output_schema:
            extra["params"] = {"response_mime_type": "application/json", "response_schema": output_schema.model_json_schema()}
        super().__init__(client=_Recording(client, self.searches, builtin_tools or []), model_id=model_id, **extra)


class RunRequest(BaseModel):
    prompt: str


async def run_once(make_agent: Callable[[str], Agent], prompt: str) -> dict:
    """One prompt through a new agent, with what the evals need to know about the reply."""
    agent, t0 = make_agent(""), time.time()
    result = await agent.invoke_async(prompt)
    return {
        "agent": agent.name,
        "text": str(result).strip(),
        "searches": agent.model.searches,
        "seconds": round(time.time() - t0, 2),
        "usage": dict(result.metrics.accumulated_usage),
    }


def leaf_app(make_agent: Callable[[str], Agent]) -> FastAPI:
    """The agent over A2A at /a2a/app (a new Agent per A2A context), and at /run for evals."""
    url = os.environ.get("APP_URL", f"http://127.0.0.1:{os.environ.get('PORT', '8080')}").rstrip("/")
    card = make_agent("")
    skill = AgentSkill(id=card.name, name=card.name, description=card.description, tags=[card.name])
    app = A2AServer(agent_factory=make_agent, http_url=f"{url}/a2a/app", skills=[skill]).to_fastapi_app()

    @app.get("/health")
    def health():
        return {"status": "ok", "agent": card.name}

    @app.post("/run")
    async def run(req: RunRequest):
        return await run_once(make_agent, req.prompt)

    return app
