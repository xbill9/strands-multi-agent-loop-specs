"""Offline: how the orchestrator reaches its leaves on AgentCore, and where a leaf serves A2A there."""

import asyncio
import os
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from tests.built import ROOT

from app import leaf, pipeline  # isort: skip

URL = "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/arn%3Aaws%3Ax/invocations/"
KEYS = {"AWS_ACCESS_KEY_ID": "a", "AWS_SECRET_ACCESS_KEY": "b", "AWS_SESSION_TOKEN": "c", "AWS_REGION": "us-east-1"}


class AwsTest(unittest.TestCase):
    def test_only_agentcore_requests_are_signed(self):
        seen = []

        def reply(request):
            seen.append(request)
            return httpx.Response(200)

        async def go(url):
            client = pipeline.http_client(url, 5)
            client._transport, client._mounts = httpx.MockTransport(reply), {}
            async with client:
                await client.post(url, json={"x": 1})

        with mock.patch.dict(os.environ, KEYS):
            for url in (URL, "http://127.0.0.1:8301/a2a/app", "https://bedrock-agentcore.example.org/"):
                asyncio.run(go(url))
        self.assertIn("us-east-1/bedrock-agentcore/aws4_request", seen[0].headers["Authorization"])
        self.assertEqual(seen[0].headers["X-Amz-Security-Token"], "c")
        self.assertGreaterEqual(len(seen[0].headers[pipeline.SESSION_HEADER]), 33)
        self.assertEqual([("Authorization" in r.headers) for r in seen], [True, False, False])

    def test_a_deployed_leaf_serves_its_card_at_the_root(self):
        import runpy

        with mock.patch.dict(os.environ, {**KEYS, "A2A_URL": URL}):
            make = runpy.run_path(str(ROOT / "build/judge/app/agent.py"))["make_agent"]
            client = TestClient(leaf.leaf_app(make))
        self.assertEqual(client.get("/.well-known/agent-card.json").json()["url"], URL)
        self.assertEqual(client.get("/ping").status_code, 200)


if __name__ == "__main__":
    unittest.main()
