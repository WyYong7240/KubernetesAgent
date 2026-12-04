"""Independent context Worker entry point.

PR4 enables the real read-only handler when ``CONTEXT_*`` collection settings are
configured. The demo path stays isolated in ``demo:<random>`` queues and never
touches real work orders.
"""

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

from app.context.collector import ContextCollector
from app.context.config import ContextSettings
from app.context.handler import FaultContextHandler
from app.core.config import Settings
from app.db.models import WorkOrder
from app.db.session import create_session_factory
from app.models.api import RootCauseEventCreate
from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import DemoHandler
from app.work_orders.service import WorkOrderService
from app.work_orders.transitions import TERMINAL_STATUSES
from app.work_orders.worker import ContextWorker


logger = logging.getLogger(__name__)


def _install_signal_handlers(stop: asyncio.Event) -> dict[int, object]:
    loop = asyncio.get_running_loop()
    previous: dict[int, object] = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    return previous


def _restore_signal_handlers(previous: dict[int, object]) -> None:
    for sig, handler in previous.items():
        signal.signal(sig, handler)  # type: ignore[arg-type]


async def run_context(args: argparse.Namespace) -> int:
    settings = Settings.from_environment()
    context_settings = ContextSettings.from_environment()
    if not context_settings.enabled:
        print(
            "Real context collection is not configured; no work orders consumed. "
            "Set CONTEXT_MCP_URL, CONTEXT_CLUSTER_ID and CONTEXT_ALLOWED_NAMESPACES, "
            "or use --demo for the isolated framework demonstration.",
            flush=True,
        )
        return 0
    if not settings.database_url:
        raise ValueError("DATABASE_URL is required for the context Worker")

    worker_settings = WorkerSettings.from_environment()
    engine, sessions = create_session_factory(settings.database_url)
    from app.security.database import validate_runtime_if_required
    await validate_runtime_if_required(engine)
    stop = asyncio.Event()
    previous = _install_signal_handlers(stop)
    try:
        worker = ContextWorker(
            sessions,
            owner=args.owner or f"context-{os.getpid()}-{uuid4().hex[:8]}",
            queue_name="context",
            handler=FaultContextHandler(ContextCollector(context_settings)),
            settings=worker_settings,
        )
        print(
            json.dumps(
                {
                    "mode": "context",
                    "cluster": context_settings.cluster_id,
                    "allowed_namespaces": list(context_settings.allowed_namespaces),
                    "prometheus": bool(context_settings.prometheus_url),
                    "collector_version": context_settings.collector_version,
                }
            ),
            flush=True,
        )
        if args.once:
            while not stop.is_set() and await worker.run_once():
                pass
            return 0
        await worker.run(stop)
        return 0
    finally:
        _restore_signal_handlers(previous)
        await engine.dispose()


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
    previous_handlers = _install_signal_handlers(stop)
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
        _restore_signal_handlers(previous_handlers)
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Seed and process only a fresh isolated demo queue")
    parser.add_argument("--demo-scenario", choices=["success", "transient", "permanent", "timeout"], default="success")
    parser.add_argument("--demo-count", type=int, default=1)
    parser.add_argument("--context", action="store_true", help="Run the real read-only context Worker")
    parser.add_argument("--once", action="store_true", help="Drain currently due work orders, then exit")
    parser.add_argument("--owner", default=None, help="Stable lease owner name (default: process based)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if args.demo:
        if not 1 <= args.demo_count <= 20:
            parser.error("--demo-count must be between 1 and 20")
        try:
            asyncio.run(demo(args))
        except (ValueError, RuntimeError) as error:
            parser.exit(2, f"Worker configuration error: {type(error).__name__}\n")
        except Exception as error:
            parser.exit(1, f"Worker demo failed: {type(error).__name__}; check database configuration and migrations\n")
        return
    try:
        exit_code = asyncio.run(run_context(args))
    except (ValueError, RuntimeError) as error:
        parser.exit(2, f"Worker configuration error: {type(error).__name__}\n")
    except Exception as error:
        parser.exit(1, f"Context Worker failed: {type(error).__name__}; check database and CONTEXT_* configuration\n")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
