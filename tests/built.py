"""Makes the generated code importable: app.agent and app.pipeline from the orchestrator, app.leaf from a leaf."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build/orchestrator"))

import app

app.__path__.append(str(ROOT / "build/researcher/app"))
