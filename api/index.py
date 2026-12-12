"""Vercel Python Serverless entrypoint exporting the FastAPI ASGI application."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.api.app import app  # noqa: E402, F401
