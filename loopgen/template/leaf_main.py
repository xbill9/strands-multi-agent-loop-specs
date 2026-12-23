"""Serves the generated agent: A2A at /a2a/app, plain JSON at /run."""

from app.agent import make_agent
from app.leaf import leaf_app

app = leaf_app(make_agent)
