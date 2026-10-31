"""Opt-in local UI harness. Explicit test adapters, no deployed service changes."""
import os
import asyncio
import json
from dataclasses import replace
from pathlib import Path
import pytest
import uvicorn
from starlette.staticfiles import StaticFiles
from test_approvals import validation_db, prepared, security, approval_ready, application

@pytest.mark.skipif(os.getenv('PR9_BROWSER_ACCEPTANCE') != '1',reason='Explicit browser harness opt-in required')
async def test_local_browser(validation_db,approval_ready):
    app=application(validation_db,approval_ready,config=replace(approval_ready[0],origins=('http://127.0.0.1:38919',)))
    root=Path(__file__).resolve().parents[1]
    static=StaticFiles(directory=root/'k8sAgentUI/dist',html=True)
    async def ui_app(scope,receive,send):
        await (app if scope.get('path','').startswith('/api/') else static)(scope,receive,send)
    (root/'dist/pr9-browser-info.json').write_text(json.dumps({'url':f'http://127.0.0.1:38919/#/approvals/{approval_ready[1]}'}))
    done=root/'dist/pr9-browser-done'
    if done.exists():
        done.unlink()
    server=uvicorn.Server(uvicorn.Config(ui_app,host='127.0.0.1',port=38919,lifespan='off',log_level='warning'))
    task=asyncio.create_task(server.serve())
    try:
        for _ in range(900):
            if done.exists():
                break
            await asyncio.sleep(1)
    finally:
        server.should_exit=True
        await task
