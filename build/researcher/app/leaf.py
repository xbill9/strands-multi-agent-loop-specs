"""What every generated leaf agent shares: Nova on Amazon Bedrock, and the A2A server."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable

from a2a.types import AgentSkill
from fastapi import FastAPI
from pydantic import BaseModel
from strands import Agent
from strands.models.bedrock import BedrockModel
from strands.multiagent.a2a import A2AServer

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("loop.leaf")

# Nova's built-in web search. Bedrock runs it inside the model call.
nova_grounding = {"systemTool": {"name": "nova_grounding"}}

# Nova 2 Lite's default output limit can stop a course part way.
MAX_TOKENS = 10000

# Nova sometimes opens a grounded reply with its reasoning, as plain text in these tags.
THINKING = "<thinking>"
LEADING_THINKING = re.compile(r"\s*(<thinking>.*?</thinking>\s*)+", re.DOTALL)


class Bedrock(BedrockModel):
    """BedrockModel with Bedrock's built-in tools, and the search queries they ran kept in `searches`."""

    def __init__(self, model_id: str, builtin_tools: list[dict] | None = None):
        self.searches: list[str] = []
        self._builtin = bool(builtin_tools)
        extra = {"additional_args": {"toolConfig": {"tools": builtin_tools}}} if builtin_tools else {}
        super().__init__(
            model_id=model_id,
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
            max_tokens=MAX_TOKENS,
            **extra,
        )

    async def stream(self, *args, **kwargs):
        """The model's events; with built-in tools, only its text and its sources, as one block.

        Bedrock streams a built-in tool's call and result as tool blocks. Strands would take
        the call for one of the agent's own tools, fail to find it, and call the model again.
        The cited pages go at the end of the text: AWS requires that they stay with the output.
        Thinking blocks that open the reply are dropped; the start is held back until it is clear
        whether there is one. A block that never closes is passed on, so no reply is lost.
        """
        events = super().stream(*args, **kwargs)
        if not self._builtin:
            async for event in events:
                yield event
            return
        query, held, opened, sources = "", "", False, []
        async for event in events:
            if "contentBlockStart" in event:
                query = ""
            elif "contentBlockDelta" in event:
                delta = event["contentBlockDelta"]["delta"]
                query += (delta.get("toolUse") or {}).get("input", "")
                web = ((delta.get("citation") or {}).get("location") or {}).get("web") or {}
                if web.get("url") and web["url"] not in sources:
                    sources.append(web["url"])
                if "text" in delta:
                    text = delta["text"]
                    if not opened:
                        held += text
                        text = held[m.end() :] if (m := LEADING_THINKING.match(held)) else held
                        start = text.lstrip()
                        if start.startswith(THINKING) or THINKING.startswith(start):
                            continue
                        if text != held:
                            log.info("dropped %d characters of thinking", len(held) - len(text))
                        opened = True
                        yield {"contentBlockStart": {"start": {}}}
                    yield {"contentBlockDelta": {"delta": {"text": text}}}
            elif "contentBlockStop" in event:
                if query:
                    self.searches.append(json.loads(query).get("query", query))
                    log.info("search %r", self.searches[-1])
                query = ""
            else:
                if "messageStop" in event and held and not opened and not LEADING_THINKING.fullmatch(held):
                    opened = True
                    yield {"contentBlockStart": {"start": {}}}
                    yield {"contentBlockDelta": {"delta": {"text": held}}}
                if "messageStop" in event and opened:
                    if sources:
                        text = "\n\nSources:\n" + "\n".join(f"- {u}" for u in sources)
                        yield {"contentBlockDelta": {"delta": {"text": text}}}
                    yield {"contentBlockStop": {}}
                yield event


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
    """The agent over A2A (a new Agent per A2A context), and at /run for evals.

    A2A is served at /a2a/app, or at / when A2A_URL gives a public address that a gateway maps to /.
    """
    url = os.environ.get("APP_URL", f"http://127.0.0.1:{os.environ.get('PORT', '8080')}").rstrip("/")
    card = make_agent("")
    skill = AgentSkill(id=card.name, name=card.name, description=card.description, tags=[card.name])
    public = os.environ.get("A2A_URL")
    server = A2AServer(agent_factory=make_agent, http_url=public or f"{url}/a2a/app", skills=[skill], serve_at_root=bool(public))
    app = server.to_fastapi_app()

    @app.get("/ping")
    @app.get("/health")
    def health():
        return {"status": "ok", "agent": card.name}

    @app.post("/run")
    async def run(req: RunRequest):
        return await run_once(make_agent, req.prompt)

    return app
