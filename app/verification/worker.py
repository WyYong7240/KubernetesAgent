"""Durable verification dispatcher. The remote executor collects evidence and writes the ledger."""
import argparse
import asyncio
from app.verification.service import VerificationQueue


async def main(once):
    from app.core.config import Settings
    from app.db.session import create_session_factory
    from app.security.database import validate_runtime_if_required
    from app.execution.config import ExecutionSettings
    from app.execution.remote import HTTPSExecutor
    config=ExecutionSettings.from_environment()
    if not config.enabled or not config.url:
        raise ValueError("Verification requires explicit isolated execution configuration")
    engine,sessions=create_session_factory(Settings.from_environment().database_url)
    await validate_runtime_if_required(engine)
    try:
        worker=VerificationQueue(sessions,HTTPSExecutor(config))
        while True:
            await worker.run_once()
            if once:break
            await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",action="store_true")
    asyncio.run(main(parser.parse_args().once))
