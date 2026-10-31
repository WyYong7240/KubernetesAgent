"""Opt-in, isolated UI harness with a fake cluster; never deploys to business services."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import pytest
import uvicorn
from starlette.staticfiles import StaticFiles
from test_execution import (execution_ready,security,application,ControlledExecutor,
    WriteAPI,ExecutionSettings,load_policy,ExecutionWorker)
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from app.db.base import Base


@pytest.fixture
async def validation_db(tmp_path):
    # Browser requests and the background worker need independent SQLite connections.
    engine=create_async_engine('sqlite+aiosqlite:///'+str(tmp_path/'browser.sqlite3'))
    async with engine.begin() as c:await c.run_sync(Base.metadata.create_all)
    try:yield async_sessionmaker(engine,expire_on_commit=False)
    finally:await engine.dispose()


@pytest.mark.skipif(os.getenv('PR10_BROWSER_ACCEPTANCE')!='1',reason='Explicit PR10 UI harness opt-in')
async def test_local_execution_browser(validation_db,execution_ready):
    ready=execution_ready[4]
    app=application(validation_db,ready,config=replace(ready[0],origins=('http://127.0.0.1:38929',)))
    root=Path(__file__).resolve().parents[1]
    static=StaticFiles(directory=root/'k8sAgentUI/dist',html=True)
    async def ui(scope,receive,send):
        await (app if scope.get('path','').startswith('/api/') else static)(scope,receive,send)
    (root/'dist/pr10-browser-info.json').write_text(json.dumps({'url':f'http://127.0.0.1:38929/#/orders/{ready[1]}'}))
    done=root/'dist/pr10-browser-done'
    if done.exists():done.unlink()
    server=uvicorn.Server(uvicorn.Config(ui,host='127.0.0.1',port=38929,lifespan='off',log_level='warning'))
    task=asyncio.create_task(server.serve())
    worker=ExecutionWorker(validation_db,ControlledExecutor(validation_db,WriteAPI(),load_policy,ExecutionSettings.from_environment()))
    try:
        for _ in range(900):
            if done.exists():break
            await worker.run_once()
            await asyncio.sleep(1)
    finally:server.should_exit=True;await task
