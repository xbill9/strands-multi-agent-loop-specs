"""Serves the generated pipeline: POST /run streams one JSON line per agent turn."""

from app.agent import pipeline
from app.pipeline import pipeline_app

app = pipeline_app(pipeline)
