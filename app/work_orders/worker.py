from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.work_orders.config import WorkerSettings
from app.work_orders.handlers import ContextClaim, ContextHandler, ContextTaskError, DemoHandler
from app.work_orders.queue import ContextQueue, LeaseLostError


logger = logging.getLogger(__name__)


class ContextWorker:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *, owner: str,
        handler: ContextHandler | None = None, queue_name: str = "context",
        settings: WorkerSettings | None = None,
    ):
        self.settings = settings or WorkerSettings()
        self.handler = handler
        self.queue = None
        if handler is not None:
            if not handler.readonly or not handler.reentrant:
                raise ValueError("PR2 supports only readonly, reentrant context handlers")
            if isinstance(handler, DemoHandler) and not queue_name.startswith("demo:"):
                raise ValueError("Demo handlers require an isolated demo: queue before any work is claimed")
            self.queue = ContextQueue(
                sessions, owner=owner, handler_key=handler.key, queue_name=queue_name, settings=self.settings,
            )

    async def _heartbeat(self, claim: ContextClaim) -> None:
        while True:
            await asyncio.sleep(self.settings.heartbeat_seconds)
            await self.queue.renew(claim)

    async def _fail(self, claim: ContextClaim, code: str, retryable: bool) -> None:
        try:
            await self.queue.fail(claim, code=code, retryable=retryable)
        except LeaseLostError:
            logger.info("Submission refused for stale lease: order=%s generation=%s", claim.work_order_id, claim.generation)

    async def run_once(self) -> bool:
        if self.queue is None:
            return False
        await self.queue.recover_expired()
        claim = await self.queue.claim()
        if claim is None:
            return False
        prepare = asyncio.create_task(self.handler.prepare(claim))
        heartbeat = asyncio.create_task(self._heartbeat(claim))
        try:
            remaining = max(0, (claim.deadline - claim.database_time).total_seconds())
            done, _ = await asyncio.wait(
                {prepare, heartbeat}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat in done:
                # A failed renewal means no result is trusted, even if preparation also finished.
                heartbeat.result()
            if prepare not in done:
                await self._fail(claim, "processing_timeout", True)
                return True
            result = prepare.result()
            await self.queue.complete(claim, result)
        except ContextTaskError as error:
            await self._fail(claim, error.code, error.retryable)
        except LeaseLostError:
            logger.info("Lease lost: order=%s generation=%s", claim.work_order_id, claim.generation)
        except asyncio.CancelledError:
            # Grace period elapsed. No result is committed; expired claims are recovered later.
            await self._fail(claim, "worker_shutdown", True)
            raise
        except Exception as error:
            # Do not persist or log arbitrary exception messages (may contain credentials).
            logger.warning("Context processing failed: order=%s type=%s", claim.work_order_id, type(error).__name__)
            await self._fail(claim, "handler_exception", True)
        finally:
            prepare.cancel()
            heartbeat.cancel()
            await asyncio.gather(prepare, heartbeat, return_exceptions=True)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        if self.handler is None:
            logger.info("No business context handler configured; no work orders will be consumed")
            return
        stopped = asyncio.create_task(stop.wait())
        active = None
        try:
            while not stop.is_set():
                active = asyncio.create_task(self.run_once())
                done, _ = await asyncio.wait({active, stopped}, return_when=asyncio.FIRST_COMPLETED)
                if stopped in done:
                    finished, _ = await asyncio.wait({active}, timeout=self.settings.shutdown_seconds)
                    if not finished:
                        active.cancel()
                    with suppress(asyncio.CancelledError):
                        await active
                    break
                try:
                    processed = active.result()
                except Exception as error:
                    logger.warning("Worker iteration failed: type=%s", type(error).__name__)
                    processed = False
                if not processed:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), timeout=self.settings.poll_seconds)
        finally:
            stopped.cancel()
            if active is not None and not active.done():
                active.cancel()
            await asyncio.gather(*([stopped] + ([active] if active is not None else [])), return_exceptions=True)
