"""Provision LangGraph tables with migration credentials before runtime grants."""
import asyncio
import os
import sys

from dotenv import dotenv_values
from app.core.config import PROJECT_ROOT
from app.agent_service.config import derive_checkpoint_dsn


async def prepare():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
    url = values.get("MIGRATION_DATABASE_URL")
    if not url:
        raise SystemExit("MIGRATION_DATABASE_URL is required; runtime credentials cannot provision checkpoint tables")
    async with AsyncPostgresSaver.from_conn_string(derive_checkpoint_dsn(url)) as saver:
        await saver.setup()
    print("Checkpoint schema provisioned. Apply runtime grants afterwards.")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(prepare())
