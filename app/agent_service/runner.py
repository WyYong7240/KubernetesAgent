from __future__ import annotations

import asyncio
from datetime import datetime
import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_gateway.contracts import AnalysisRequest
from app.agent_service.config import AgentServiceSettings
from app.agent_service.engine import DiagnosisEngine
from app.agent_service.errors import DiagnosisModelError, DraftRejected, EvidenceReferenceError
from app.agent_service.factory import build_engine
from app.agent_service.service import (
    RunClaim,
    claim_next_run,
    complete_run,
    database_now,
    recover_expired_runs,
    renew_run,
    running_run_count,
)


logger = logging.getLogger(__name__)


class RunLeaseLost(RuntimeError):
    pass


class AnalysisRunner:
    """Single-purpose background runner: lease a run, execute the engine, persist atomically.

    The engine runs outside any database transaction. Results are committed only while
    the same owner still holds a RUNNING lease, so a recovered or canceled run can never
    be overwritten by a late runner.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        owner: str,
        settings: AgentServiceSettings,
        engine: DiagnosisEngine | None = None,
    ):
        if not owner or len(owner) > 128:
            raise ValueError("owner must contain 1-128 characters")
        self.sessions = sessions
        self.owner = owner
        self.settings = settings
        self.engine = engine or build_engine(settings)

    @staticmethod
    async def _now(session: AsyncSession) -> datetime:
        return await database_now(session)

    async def _heartbeat(self, claim: RunClaim) -> None:
        try:
            while True:
                await asyncio.sleep(self.settings.lease_seconds / 3)
                async with self.sessions.begin() as session:
                    if not await renew_run(session, claim, owner=self.owner):
                        raise RunLeaseLost()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # If renewal cannot be confirmed, stop using this lease. Recovery owns
            # the next decision; a transient DB failure is not a model failure.
            raise RunLeaseLost() from error

    async def _execute(self, claim: RunClaim, request: AnalysisRequest):
        execution = asyncio.create_task(asyncio.wait_for(
            self.engine.run(request, session_id=claim.session_id),
            timeout=self.settings.max_run_seconds,
        ))
        heartbeat = asyncio.create_task(self._heartbeat(claim))
        try:
            done, _ = await asyncio.wait({execution, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat
            return await execution
        finally:
            for task in (execution, heartbeat):
                task.cancel()
            await asyncio.gather(execution, heartbeat, return_exceptions=True)

    async def recover(self) -> int:
        async with self.sessions.begin() as session:
            now = await self._now(session)
            return await recover_expired_runs(session, now=now, max_attempts=self.settings.max_attempts)

    async def claim(self) -> RunClaim | None:
        try:
            async with self.sessions.begin() as session:
                if await running_run_count(session) >= self.settings.max_concurrent_runs:
                    return None
                now = await self._now(session)
                return await claim_next_run(
                    session, owner=self.owner, settings=self.settings, now=now
                )
        except IntegrityError:
            # Another runner took the session's only execution slot at the same moment.
            logger.info("session already running elsewhere; will retry on the next poll")
            return None

    async def _complete(
        self, claim: RunClaim, *, result, error_code: str | None = None
    ) -> None:
        async with self.sessions.begin() as session:
            committed = await complete_run(
                session, claim, owner=self.owner, result=result, error_code=error_code
            )
        if not committed:
            logger.info("Lease lost before completion: run=%s", claim.run_id)

    async def run_once(self) -> bool:
        await self.recover()
        claim = await self.claim()
        if claim is None:
            return False
        try:
            request = AnalysisRequest.model_validate(claim.input_request)
        except Exception:
            await self._complete(claim, result=None, error_code="invalid_input")
            return True
        try:
            result = await self._execute(claim, request)
        except RunLeaseLost:
            logger.info("Stopped engine after lease loss: run=%s", claim.run_id)
            return True
        except TimeoutError:
            await self._complete(claim, result=None, error_code="run_timeout")
            return True
        except DiagnosisModelError as error:
            await self._complete(claim, result=None, error_code=error.code)
            return True
        except DraftRejected:
            await self._complete(claim, result=None, error_code="invalid_draft")
            return True
        except EvidenceReferenceError:
            await self._complete(claim, result=None, error_code="invalid_evidence")
            return True
        except Exception as error:  # noqa: BLE001 - never persist driver/model text
            logger.warning("Engine failed: run=%s type=%s", claim.run_id, type(error).__name__)
            await self._complete(claim, result=None, error_code="engine_failed")
            return True
        await self._complete(claim, result=result)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as error:  # noqa: BLE001 - keep the loop alive, log only the type
                logger.warning("Runner iteration failed: type=%s", type(error).__name__)
                processed = False
            if not processed:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.settings.poll_seconds)
                except TimeoutError:
                    pass


async def _run_service() -> None:
    import json
    import os
    import signal
    from uuid import uuid4

    from app.db.session import create_session_factory

    settings = AgentServiceSettings.from_environment()
    if not settings.database_url:
        raise ValueError("DATABASE_URL or AGENT_DATABASE_URL is required for the analysis runner")
    engine, sessions = create_session_factory(settings.database_url)
    from app.security.database import validate_runtime_if_required
    await validate_runtime_if_required(engine)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    try:
        runner = AnalysisRunner(
            sessions,
            owner=f"agent-runner-{os.getpid()}-{uuid4().hex[:8]}",
            settings=settings,
        )
        print(
            json.dumps(
                {
                    "mode": "analysis-runner",
                    "engine": runner.engine.name,
                    "max_run_seconds": settings.max_run_seconds,
                    "max_attempts": settings.max_attempts,
                }
            ),
            flush=True,
        )
        await runner.run(stop)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        await engine.dispose()


def configure_event_loop() -> None:
    """psycopg's async connection cannot use the Windows Proactor loop."""
    import asyncio
    import sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main() -> None:
    import argparse
    import logging

    configure_event_loop()
    parser = argparse.ArgumentParser(description="Run the KubernetesAgent analysis runner")
    parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(_run_service())
    except (ValueError, RuntimeError) as error:
        parser.exit(2, f"Agent runner configuration error: {type(error).__name__}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
