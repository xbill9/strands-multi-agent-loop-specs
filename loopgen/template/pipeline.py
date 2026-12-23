"""The orchestrator's runtime: a pipeline of steps and loops as one Strands Graph over A2A agents.

The generated app/agent.py declares a Pipeline. `Pipeline.next_agent` is the control
flow, in one pure function; the graph has an edge between every pair of agents, open
only when the target is the next agent. A node therefore gets the original task plus
the latest reply of every other agent that has run.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from a2a.client import ClientConfig
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from strands.agent.a2a_agent import A2AAgent
from strands.multiagent import GraphBuilder
from strands.multiagent.base import Status

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("loop.pipeline")

CARD_PATH = "/.well-known/agent-card.json"
# The text Strands' A2A server puts in a failed task; A2AAgent returns it as an ordinary reply.
REMOTE_FAILURE = "Agent execution failed"


# --------------------------------------------------------------------------- the declaration


@dataclass(frozen=True)
class ExitWhen:
    """Ends a loop when the JSON reply saved under `state` has `field` equal to `equals`."""

    state: str
    field: str
    equals: str

    def met(self, text: str) -> bool:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[text.index("{") :])
        except ValueError:
            return False
        return isinstance(value, dict) and str(value.get(self.field, "")).lower() == self.equals.lower()


@dataclass(frozen=True)
class Loop:
    """Agents run in order, again and again, until exit_when is met or max_iterations is reached."""

    name: str
    agents: tuple[str, ...]
    max_iterations: int
    exit_when: ExitWhen | None = None


@dataclass(frozen=True)
class Pipeline:
    name: str
    description: str
    steps: tuple[Loop | str, ...]
    saves: dict[str, str]  # state key -> the agent whose reply it holds
    cards: dict[str, str]  # agent -> its agent card URL

    def _agents(self, step: Loop | str) -> tuple[str, ...]:
        return step.agents if isinstance(step, Loop) else (step,)

    @property
    def entry(self) -> str:
        return self._agents(self.steps[0])[0]

    @property
    def max_turns(self) -> int:
        return sum(len(s.agents) * s.max_iterations if isinstance(s, Loop) else 1 for s in self.steps)

    def next_agent(self, order: list[str], replies: dict[str, str]) -> str | None:
        """Who runs after the agents in `order`, given each one's latest reply; None at the end.

        A loop that uses up max_iterations hands over to the next step, as ADK's LoopAgent does.
        """
        if not order:
            return self.entry
        last = order[-1]
        i = next(n for n, s in enumerate(self.steps) if last in self._agents(s))
        step = self.steps[i]
        if isinstance(step, Loop):
            pos = step.agents.index(last)
            if pos + 1 < len(step.agents):
                return step.agents[pos + 1]
            if not self.exited(step, replies) and order.count(last) < step.max_iterations:
                return step.agents[0]
        return self._agents(self.steps[i + 1])[0] if i + 1 < len(self.steps) else None

    def exited(self, loop: Loop, replies: dict[str, str]) -> bool:
        """Whether the loop's exit condition holds."""
        ex = loop.exit_when
        return ex is not None and ex.met(replies.get(self.saves[ex.state], ""))

    def graph(self, executors: dict):
        """The Strands Graph over `executors` (agent name -> any Strands agent)."""
        b = GraphBuilder()
        for name, executor in executors.items():
            b.add_node(executor, name)

        def opens(target: str):
            def condition(state) -> bool:
                replies = {n: reply_text(r) for n, r in state.results.items()}
                return self.next_agent([n.node_id for n in state.execution_order], replies) == target

            return condition

        for a in executors:
            for z in executors:
                if a != z:
                    b.add_edge(a, z, condition=opens(z))
        b.set_entry_point(self.entry)
        b.set_max_node_executions(self.max_turns)
        b.reset_on_revisit(True)
        return b.build()

    async def run(self, prompt: str, executors: dict | None = None) -> AsyncIterator[dict]:
        """Run the pipeline; yield a dict per agent turn, then one for the outcome."""
        t0, started = time.time(), {}
        order: list[str] = []
        replies: dict[str, str] = {}
        own = executors is None
        if own:
            executors = {name: RemoteAgent(name, url) for name, url in self.cards.items()}
        try:
            async for ev in self.graph(executors).stream_async(prompt):
                kind, node = ev.get("type"), ev.get("node_id")
                if kind == "multiagent_node_start":
                    started[node] = time.time()
                elif kind == "multiagent_node_stop":
                    order.append(node)
                    replies[node] = reply_text(ev["node_result"])
                    turn = {
                        "type": "turn",
                        "agent": node,
                        "round": order.count(node),
                        "seconds": round(time.time() - started[node], 2),
                        "text": replies[node],
                    }
                    log.info("%s round %d, %.1f s", node, turn["round"], turn["seconds"])
                    yield turn
                elif kind == "multiagent_result" and ev["result"].status != Status.COMPLETED:
                    raise RuntimeError(f"graph ended {ev['result'].status.value} after {order}")
            loops = {
                s.name: {"rounds": order.count(s.agents[-1]), "exited": self.exited(s, replies)}
                for s in self.steps
                if isinstance(s, Loop)
            }
            yield {
                "type": "result",
                "agent": order[-1],
                "order": order,
                "loops": loops,
                "seconds": round(time.time() - t0, 2),
                "text": replies[order[-1]],
            }
        finally:
            if own:
                for agent in executors.values():
                    await agent.http.aclose()


def reply_text(node_result) -> str:
    return str(node_result.result).strip()


# --------------------------------------------------------------------------- remote agents


class _IdToken(httpx.Auth):
    """Adds a Google ID token for the service's origin; none for loopback URLs.

    On Cloud Run the token comes from the metadata server for the service's own
    identity; on a workstation, from `gcloud auth print-identity-token`.
    """

    def __init__(self, url: str):
        u = urlparse(url)
        self.audience = f"{u.scheme}://{u.netloc}"
        self.local = u.hostname in ("127.0.0.1", "localhost")
        self.token: str | None = None
        self.expires = 0.0

    def _fetch(self) -> str:
        try:
            import google.auth.transport.requests
            from google.oauth2 import id_token

            return id_token.fetch_id_token(google.auth.transport.requests.Request(), self.audience)
        except Exception as e:  # noqa: BLE001 -- not on GCP, or ADC is a user account
            log.debug("metadata ID token unavailable (%s); using gcloud", e)
            return subprocess.check_output(["gcloud", "auth", "print-identity-token", "-q"], text=True).strip()

    def auth_flow(self, request):
        if not self.local:
            if not self.token or time.time() > self.expires:
                self.token, self.expires = self._fetch(), time.time() + 45 * 60
            request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


class RemoteAgent(A2AAgent):
    """A leaf agent over A2A, for one pipeline run.

    From its second turn on, it is sent its own previous reply with the new input: each
    A2A call starts a new context on the leaf, and the graph passes on other agents' replies only.
    A failed or empty remote call raises, so the run stops there.
    """

    def __init__(self, name: str, card_url: str, timeout: float = 600.0):
        self.http = httpx.AsyncClient(auth=_IdToken(card_url), follow_redirects=True, timeout=timeout)
        self.previous: str | None = None
        super().__init__(
            endpoint=card_url.removesuffix(CARD_PATH),
            name=name,
            client_config=ClientConfig(httpx_client=self.http),
        )

    async def stream_async(self, prompt=None, **kwargs):
        if self.previous is not None:
            blocks = [{"text": prompt}] if isinstance(prompt, str) else list(prompt)
            prompt = [*blocks, {"text": f"\nYour previous reply:\n{self.previous}"}]
        async for event in super().stream_async(prompt, **kwargs):
            if "result" in event:
                text = str(event["result"]).strip()
                if text in ("", REMOTE_FAILURE):
                    raise RuntimeError(f"{self.name}: {text or 'empty reply'} (see that service's log)")
                self.previous = text
            yield event


# --------------------------------------------------------------------------- server


class RunRequest(BaseModel):
    prompt: str


def pipeline_app(pipeline: Pipeline) -> FastAPI:
    app = FastAPI(title=pipeline.name, description=pipeline.description)

    @app.get("/health")
    def health():
        return {"status": "ok", "agent": pipeline.name}

    @app.post("/run")
    async def run(req: RunRequest):
        async def lines():
            with suppress(GeneratorExit):
                try:
                    async for ev in pipeline.run(req.prompt):
                        yield json.dumps(ev) + "\n"
                except Exception as e:  # the 200 is already sent; report it as the last line
                    log.exception("pipeline failed")
                    yield json.dumps({"type": "error", "error": str(e)}) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson")

    return app
