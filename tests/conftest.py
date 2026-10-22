"""Windows needs the selector loop for psycopg's async checkpointer."""

import asyncio
import sys

if sys.platform == "win32":  # pragma: no cover - platform setup
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
