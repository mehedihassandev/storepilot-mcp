"""Vercel Python ASGI entrypoint exposing the Starlette + FastMCP app."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.webhook_server import app  # noqa: E402

__all__ = ["app"]
