"""Offline: each generated leaf agent through Strands' Bedrock model, with the Bedrock API faked.

The researcher's events have the shape Nova 2 Lite streams with web grounding on.
"""

import asyncio
import json
import os
import runpy
import unittest
from unittest import mock

import boto3

from tests.built import ROOT

from app import leaf  # isort: skip


def block(i, delta, start=None):
    return [
        *([{"contentBlockStart": {"start": start, "contentBlockIndex": i}}] if start else []),
        {"contentBlockDelta": {"delta": delta, "contentBlockIndex": i}},
        {"contentBlockStop": {"contentBlockIndex": i}},
    ]


def message(*blocks, stop="end_turn"):
    usage = {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}
    return [
        {"messageStart": {"role": "assistant"}},
        *(e for b in blocks for e in b),
        {"messageStop": {"stopReason": stop}},
        {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}},
    ]


GROUNDED = message(
    block(0, {"toolUse": {"input": '{"query":"tokyo population"}'}},
          {"toolUse": {"toolUseId": "t1", "name": "nova_grounding", "type": "server_tool_use"}}),
    [{"contentBlockStart": {"start": {"toolResult": {"toolUseId": "t1", "type": "nova_grounding_result", "status": "success"}},
                            "contentBlockIndex": 1}},
     {"contentBlockStop": {"contentBlockIndex": 1}}],
    block(2, {"text": "Tokyo had 14 million "}),
    block(3, {"citation": {"location": {"web": {"url": "https://example.org", "domain": "example.org"}}}}),
    block(4, {"text": "people."}),
)  # fmt: skip


def ask(project, *replies):
    """The generated agent's reply, and every request it sent to Bedrock."""
    client = mock.MagicMock()
    client.converse_stream.side_effect = [{"stream": r} for r in replies]
    with mock.patch.dict(os.environ, AWS_REGION="us-east-1"), mock.patch.object(boto3.Session, "client", return_value=client):
        ns = runpy.run_path(str(ROOT / f"build/{project}/app/agent.py"))
        reply = asyncio.run(leaf.run_once(ns["make_agent"], "topic"))
    return reply, [c.kwargs for c in client.converse_stream.call_args_list]


class LeafTest(unittest.TestCase):
    def test_grounded_reply_is_one_call_and_plain_text(self):
        reply, requests = ask("researcher", GROUNDED)
        self.assertEqual(reply["text"], "Tokyo had 14 million people.\n\nSources:\n- https://example.org")
        self.assertEqual(reply["searches"], ["tokyo population"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["toolConfig"]["tools"], [{"systemTool": {"name": "nova_grounding"}}])

    def test_no_search(self):
        reply, _ = ask("researcher", message(block(0, {"text": "facts"})))
        self.assertEqual((reply["text"], reply["searches"]), ("facts", []))

    def test_thinking_that_opens_the_reply_is_dropped(self):
        text = "<thinking>\nplan < 3 steps\n</thinking>\n\n<thinking>more</thinking>\n### Tokyo\nUse <thinking>tags</thinking>."
        for size in (1, 7, len(text)):  # the tags can be split across deltas
            with self.subTest(size=size):
                parts = [block(0, {"text": text[i : i + size]}) for i in range(0, len(text), size)]
                reply, _ = ask("researcher", message(*parts))
                self.assertEqual(reply["text"], "### Tokyo\nUse <thinking>tags</thinking>.")

    def test_text_that_only_looks_like_thinking_is_kept(self):
        for text in ("<think", "<b>facts</b>", "<thinking>never closed"):
            with self.subTest(text=text):
                reply, _ = ask("researcher", message(*(block(0, {"text": c}) for c in text)))
                self.assertEqual(reply["text"], text)

    def test_judge_reply_is_the_verdict_json(self):
        verdict = {"status": "pass", "feedback": "ok"}
        call = block(0, {"toolUse": {"input": json.dumps(verdict)}}, {"toolUse": {"toolUseId": "t1", "name": "JudgeFeedback"}})
        reply, requests = ask("judge", message(call, stop="tool_use"))
        self.assertEqual(json.loads(reply["text"]), verdict)
        self.assertIn("strict editor", str(requests[0]["system"]))


if __name__ == "__main__":
    unittest.main()
