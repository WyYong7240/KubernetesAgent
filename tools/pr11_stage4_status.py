"""Read-only progress from the latest isolated stage-four runtime role."""
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.execution.models import ExecutionRun, ExecutionEvent
from app.verification.models import VerificationRun


async def main():
    candidates=sorted((Path.home()/'.k8sagent').glob('pr11-stage4-*/state.json'),key=lambda p:p.stat().st_mtime)
    private=candidates[-1].parent
    prepared=json.loads((private/'state.json').read_text())
    if prepared.get('status')!='READY':
        print(json.dumps({'session':private.name,'database':prepared.get('status')}))
        return
    engine=create_async_engine((private/'api-url').read_text().strip(),hide_parameters=True)
    try:
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        async with sessions() as session:
            run=await session.scalar(select(ExecutionRun).order_by(ExecutionRun.created_at.desc()).limit(1))
            task=await session.scalar(select(VerificationRun).where(VerificationRun.execution_id==run.id)) if run else None
            result={'session':private.name,'execution':run.status if run else None,'verification':task.status if task else None,
                    'attempts':task.compensation_attempts if task else None,'result':task.result if task else None}
            if run:
                expires=run.binding['approval_binding']['compensation'].get('expires_at')
                if expires:
                    result['compensation_grant_expired']=datetime.fromisoformat(expires)<=datetime.now(UTC)
            if task:
                deadline=task.deadline.replace(tzinfo=UTC) if task.deadline.tzinfo is None else task.deadline
                result['deadline_seconds_remaining']=round((deadline-datetime.now(UTC)).total_seconds())
                event=await session.scalar(select(ExecutionEvent).where(ExecutionEvent.execution_id==run.id,
                    ExecutionEvent.action=='VERIFICATION_SAMPLE').order_by(ExecutionEvent.sequence.desc()).limit(1))
                if event:
                    observation=event.payload.get('observation') or {}
                    result['latest_sample']={k:observation.get(k) for k in ('collected_at','requests','metrics','alert_firing')}
                    result['collection_error']=event.payload.get('error')
            print(json.dumps(result))
    finally:
        await engine.dispose()


if __name__=='__main__':asyncio.run(main())
