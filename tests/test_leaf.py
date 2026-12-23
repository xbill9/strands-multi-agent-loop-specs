"""Offline: each generated leaf agent, through its framework's Gemini client, with the Gemini API faked."""

import asyncio
import os
import runpy
import unittest
from types import SimpleNamespace
from unittest import mock

from google.genai import types

from tests.built import ROOT

from app import leaf  # isort: skip


class FakeModels:
    def __init__(self, text, queries=()):
        self.requests = []
        grounding = types.GroundingMetadata(web_search_queries=list(queries)) if queries else None
        content = types.Content(role="model", parts=[types.Part(text=text)])
        self.reply = types.GenerateContentResponse(
            candidates=[types.Candidate(content=content, grounding_metadata=grounding, finish_reason="STOP")]
        )

    async def generate_content(self, **kwargs):
        self.requests.append(kwargs)
        return self.reply

    async def generate_content_stream(self, **kwargs):
        self.requests.append(kwargs)

        async def chunks():
            yield self.reply

        return chunks()


def request_config(request) -> types.GenerateContentConfig:
    """The request's config as google-genai reads it, which is where an empty tool dict would be lost."""
    return types.GenerateContentConfig.model_validate(request["config"])


def ask(project, models):
    client = SimpleNamespace(vertexai=True, aio=SimpleNamespace(models=models))
    env = {"GOOGLE_CLOUD_PROJECT": "p", "GOOGLE_CLOUD_LOCATION": "global"}
    with mock.patch.dict(os.environ, env), mock.patch.object(leaf.genai, "Client", return_value=client):
        ns = runpy.run_path(str(ROOT / f"build/{project}/app/agent.py"))
        reply = asyncio.run(leaf.run_once(ns["make_agent"], "topic"))
    return reply, request_config(models.requests[0])


class LeafTest(unittest.TestCase):
    def test_judge_uses_the_response_schema(self):
        verdict = '{"status": "pass", "feedback": "ok"}'
        reply, config = ask("judge", FakeModels(verdict))
        self.assertEqual(reply["text"], verdict)
        self.assertEqual(config.response_mime_type, "application/json")
        self.assertIn("status", str(config.response_schema or config.response_json_schema))
        self.assertFalse(config.tools)
        self.assertIn("strict editor", str(config.system_instruction))

    def test_researcher_searches_are_kept(self):
        reply, config = ask("researcher", FakeModels("facts", ["tokyo population"]))
        self.assertEqual(reply["searches"], ["tokyo population"])
        self.assertIsNotNone(config.tools[0].google_search)

    def test_no_search(self):
        reply, _ = ask("researcher", FakeModels("facts"))
        self.assertEqual(reply["searches"], [])


if __name__ == "__main__":
    unittest.main()
