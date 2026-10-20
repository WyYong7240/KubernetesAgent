"""Subprocess fixture for a real OS-level crash after a committed lease claim."""

import asyncio
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import DemoHandler
from app.work_orders.worker import ContextWorker


class CrashBarrierHandler(DemoHandler):
    async def prepare(self, claim):
        print("CLAIMED", flush=True)
        await asyncio.Event().wait()


async def main():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"], connect_args={
        "server_settings": {"search_path": os.environ["PR2_TEST_SCHEMA"]},
    })
    try:
        worker = ContextWorker(
            async_sessionmaker(engine, expire_on_commit=False), owner="killed-process",
            handler=CrashBarrierHandler(), queue_name=os.environ["PR2_TEST_QUEUE"],
            settings=WorkerSettings(lease_seconds=0.3, heartbeat_seconds=0.05, max_processing_seconds=10),
        )
        await worker.run_once()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
