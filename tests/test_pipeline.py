"""Offline: the generated pipeline over real A2A servers, with a scripted model in each leaf.

Runs the generated build/orchestrator/app/agent.py. No network beyond 127.0.0.1, no credentials.
"""

import asyncio
import json
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

import uvicorn
from strands import Agent
from strands.models import Model

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "build/orchestrator")]
import app

app.__path__.append(str(ROOT / "build/researcher/app"))  # leaf.py lives in the leaf projects
from app.agent import pipeline
from app.leaf import leaf_app
from app.pipeline import CARD_PATH, ExitWhen

FAIL, PASS = '{"status": "fail", "feedback": "more dates"}', '{"status": "pass", "feedback": "ok"}'


class Scripted(Model):
    """Answers with the next line of its script and keeps the prompts it was sent."""

    def __init__(self, script):
        self.script, self.prompts, self.searches = list(script), [], []

    def update_config(self, **_):
        pass

    def get_config(self):
        return {"model_id": "scripted"}

    async def structured_output(self, *_, **__):
        raise NotImplementedError
        yield

    async def stream(self, messages, *_, **__):
        self.prompts.append("\n".join(b.get("text", "") for m in messages for b in m["content"]))
        text = self.script.pop(0)
        if text is None:
            raise RuntimeError("scripted failure")
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {}}}
        for part in (text[:10], text[10:]):
            yield {"contentBlockDelta": {"delta": {"text": part}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}


def serve(name, model):
    """A leaf server for `model` on a free port; returns (server, agent card URL)."""
    import os
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["APP_URL"] = f"http://127.0.0.1:{port}"
    served = leaf_app(lambda _ctx: Agent(name=name, description=name, model=model, callback_handler=None))
    server = uvicorn.Server(uvicorn.Config(served, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    return server, f"http://127.0.0.1:{port}/a2a/app{CARD_PATH}"


def run(researcher, judge, builder):
    models = {"researcher": Scripted(researcher), "judge": Scripted(judge), "content_builder": Scripted(builder)}
    servers, cards = [], {}
    for name, model in models.items():
        server, cards[name] = serve(name, model)
        servers.append(server)

    async def go():
        return [ev async for ev in replace(pipeline, cards=cards).run("a course on curling")]

    try:
        return asyncio.run(go()), models
    finally:
        for s in servers:
            s.should_exit = True


class PipelineTest(unittest.TestCase):
    def test_pass_first_round(self):
        events, models = run(["facts v1"], [PASS], ["# Course"])
        self.assertEqual(events[-1]["order"], ["researcher", "judge", "content_builder"])
        self.assertEqual(events[-1]["text"], "# Course")
        self.assertEqual(events[-1]["loops"], {"research_loop": {"rounds": 1, "exited": True}})
        self.assertIn("facts v1", models["content_builder"].prompts[0])
        self.assertIn("a course on curling", models["content_builder"].prompts[0])

    def test_fail_then_pass(self):
        events, models = run(["facts v1", "facts v2"], [FAIL, PASS], ["# Course"])
        self.assertEqual(events[-1]["order"], ["researcher", "judge", "researcher", "judge", "content_builder"])
        second = models["researcher"].prompts[1]
        self.assertIn("more dates", second)
        self.assertIn("facts v1", second)
        self.assertIn("facts v2", models["judge"].prompts[1])
        self.assertIn("facts v2", models["content_builder"].prompts[0])
        self.assertNotIn("facts v1", models["content_builder"].prompts[0])

    def test_rounds_run_out(self):
        """As in the ADK build: max_iterations ends the loop and the next step still runs."""
        events, _ = run(["v1", "v2", "v3"], [FAIL, FAIL, FAIL], ["# Course"])
        self.assertEqual(events[-1]["order"], ["researcher", "judge"] * 3 + ["content_builder"])
        self.assertEqual(events[-1]["loops"], {"research_loop": {"rounds": 3, "exited": False}})

    def test_remote_failure_stops_the_run(self):
        with self.assertRaisesRegex(Exception, "judge"):
            run(["facts"], [None], ["# Course"])


class ExitWhenTest(unittest.TestCase):
    def test_met(self):
        ex = ExitWhen("judge_feedback", "status", "pass")
        for text, met in (
            (PASS, True),
            ("```json\n" + PASS + "\n```", True),
            (FAIL, False),
            ("pass", False),
            ("{oops", False),
            ("", False),
        ):
            self.assertEqual(ex.met(text), met, text)
        self.assertTrue(ex.met(json.dumps({"status": "PASS"})))


if __name__ == "__main__":
    unittest.main()
