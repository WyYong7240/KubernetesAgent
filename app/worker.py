"""Independent context Worker entry point; no business handler is enabled in PR2."""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
import logging
import os
import signal
from uuid import uuid4

from sqlalchemy import select

from app.core.config import Settings
from app.db.models import WorkOrder
from app.db.session import create_session_factory
from app.models.api import RootCauseEventCreate
from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import DemoHandler
from app.work_orders.service import WorkOrderService
from app.work_orders.transitions import TERMINAL_STATUSES
from app.work_orders.worker import ContextWorker


async def demo(args: argparse.Namespace) -> None:
    settings = Settings.from_environment()
    if settings.environment.lower() not in {"development", "dev", "test"}:
        raise ValueError("Worker demos require APP_ENV=development or test")
    if not settings.database_url:
        raise ValueError("DATABASE_URL is required for an isolated demo")
    worker_settings = WorkerSettings.from_environment()
    engine, sessions = create_session_factory(settings.database_url)
    queue_name = "demo:" + uuid4().hex
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    previous_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[sig] = signal.getsignal(sig)
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    monitor = None
    try:
        ids = []
        for index in range(args.demo_count):
            async with sessions() as session:
                _, order, _ = await WorkOrderService(session).ingest_event(RootCauseEventCreate(
                    source="worker-demo", external_event_id=f"{queue_name}:{index}",
                    occurred_at=datetime.now(UTC), automation_mode="auto_triage",
                    scope={"cluster": "demo-no-cluster"},
                    root_cause={"summary": "Worker framework demonstration; no real fault analysis"},
                ), queue_name=queue_name)
                ids.append(order.id)
        print(json.dumps({"demo_queue": queue_name, "work_order_ids": [str(item) for item in ids]}), flush=True)

        async def monitor_completion():
            while not stop.is_set():
                async with sessions() as session:
                    states = (await session.scalars(select(WorkOrder.status).where(WorkOrder.id.in_(ids)))).all()
                if len(states) == len(ids) and all(state in TERMINAL_STATUSES for state in states):
                    stop.set()
                    return
                await asyncio.sleep(worker_settings.poll_seconds)

        monitor = asyncio.create_task(monitor_completion())
        worker = ContextWorker(
            sessions, owner=f"demo-{os.getpid()}-{uuid4().hex[:8]}", queue_name=queue_name,
            handler=DemoHandler(args.demo_scenario), settings=worker_settings,
        )
        await worker.run(stop)
        async with sessions() as session:
            orders = (await session.scalars(select(WorkOrder).where(WorkOrder.id.in_(ids)))).all()
            print(json.dumps({"demo_only": True, "results": [{
                "id": str(order.id), "status": order.status, "attempt_count": order.attempt_count,
                "auto_retry_count": order.auto_retry_count, "lease_generation": order.lease_generation,
                "last_error_code": order.last_error_code,
            } for order in orders]}), flush=True)
    finally:
        if monitor is not None:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Seed and process only a fresh isolated demo queue")
    parser.add_argument("--demo-scenario", choices=["success", "transient", "permanent", "timeout"], default="success")
    parser.add_argument("--demo-count", type=int, default=1)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if not args.demo:
        print("No business context handler configured; no work orders consumed. Use --demo for an isolated demonstration.")
        return
    if not 1 <= args.demo_count <= 20:
        parser.error("--demo-count must be between 1 and 20")
    try:
        asyncio.run(demo(args))
    except (ValueError, RuntimeError) as error:
        # Only controlled configuration messages are printed; database/driver errors omit their payload.
        parser.exit(2, f"Worker configuration error: {type(error).__name__}\n")
    except Exception as error:
        parser.exit(1, f"Worker demo failed: {type(error).__name__}; check database configuration and migrations\n")


if __name__ == "__main__":
    main()
