"""Local operator helper: new isolated schema/roles only, never migrate PR10 history.

Requires the local migration connection and existing private PR10 operator setup.
Credentials remain under ~/.k8sagent/pr11-acceptance, never in the workspace bundle.
"""
import asyncio
import json
from pathlib import Path
import secrets
import os
import subprocess
from uuid import uuid4
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from app.security.database import validate_runtime_database

ROOT=Path(__file__).resolve().parents[1]
PRIVATE=Path.home()/'.k8sagent/pr11-acceptance'
REPORT=ROOT/'dist/pr11-database-preparation.json'


async def main():
    if PRIVATE.exists():
        raise RuntimeError('Private acceptance directory already exists; retained, not overwritten')
    old=Path.home()/'.k8sagent/pr10-acceptance'
    config=json.loads((old/'config.json').read_text())
    assert (old/'control.env').is_file()
    url=make_url(dotenv_values(ROOT/'.env')['MIGRATION_DATABASE_URL']).set(drivername='postgresql+asyncpg')
    schema='pr11_live_'+uuid4().hex
    roles={k:'pr11_'+k+'_'+uuid4().hex[:16] for k in ('api','executor')}
    passwords={k:secrets.token_urlsafe(40) for k in roles}
    PRIVATE.mkdir(mode=0o700)
    if os.name=='nt':
        user=subprocess.run(['whoami'],capture_output=True,text=True,check=True).stdout.strip()
        subprocess.run(['icacls',str(PRIVATE),'/inheritance:r','/grant:r',user+':(OI)(CI)F'],
                       capture_output=True,check=True)
    state={'schema':schema,'roles':roles,'status':'PREPARING','business_schema_migrated':False}
    (PRIVATE/'state.json').write_text(json.dumps(state,indent=2))
    for k in roles:
        (PRIVATE/(k+'-url')).write_text(url.set(username=roles[k],password=passwords[k]).render_as_string(hide_password=False))
    config['database_schema']=schema
    (PRIVATE/'config.json').write_text(json.dumps(config,indent=2))
    (PRIVATE/'control.env').write_bytes((old/'control.env').read_bytes())
    engine=create_async_engine(url,echo=False,hide_parameters=True)
    try:
        async with engine.begin() as c:
            await c.execute(text(f'CREATE SCHEMA "{schema}"'))
            await c.execute(text(f'REVOKE CREATE ON SCHEMA "{schema}" FROM PUBLIC'))
            for k,role in roles.items():
                await c.execute(text(f'CREATE ROLE "{role}" LOGIN PASSWORD \x27{passwords[k]}\x27 NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'))
                await c.execute(text(f'ALTER ROLE "{role}" SET search_path TO "{schema}"'))
        scoped=create_async_engine(url,connect_args={'server_settings':{'search_path':schema}},hide_parameters=True)
        try:
            async with scoped.begin() as c:
                cfg=Config(str(ROOT/'alembic.ini'))
                def migrate(connection):
                    cfg.attributes['connection']=connection
                    command.upgrade(cfg,'head')
                    command.check(cfg)
                await c.run_sync(migrate)
                # PR7 base grants without psql metacommands; later phase grants tighten new ledgers.
                role=roles['api']
                for sql in [f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"',
                            f'GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"',
                            f'GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{role}"',
                            f'REVOKE ALL ON "{schema}".alembic_version FROM "{role}"']:
                    await c.execute(text(sql))
                for table in ('audit_events','security_events','command_plans','workflow_policies'):
                    await c.execute(text(f'REVOKE UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER ON "{schema}"."{table}" FROM "{role}"'))
                for kind,files in {'api':['pr8-runtime-grants.sql','pr9-runtime-grants.sql','pr10-runtime-grants.sql','pr11-runtime-grants.sql'],
                                   'executor':['pr10-executor-grants.sql','pr11-runtime-grants.sql']}.items():
                    for name in files:
                        raw=(ROOT/'deploy'/name).read_text()
                        raw='\n'.join(line for line in raw.splitlines() if not line.startswith(('--','\\')))
                        raw=raw.replace(':"schema_name"',f'"{schema}"').replace(':"runtime_role"',f'"{roles[kind]}"')
                        for statement in raw.split(';'):
                            if statement.strip() and statement.strip() not in {'BEGIN','COMMIT'}:
                                await c.execute(text(statement))
                head=await c.scalar(text('SELECT version_num FROM alembic_version'))
                assert head=='20261031_0014'
        finally:
            await scoped.dispose()
        for kind in roles:
            runtime=create_async_engine((PRIVATE/(kind+'-url')).read_text(),hide_parameters=True)
            try:
                await validate_runtime_database(runtime)
                async with runtime.connect() as c:
                    assert await c.scalar(text('SELECT current_schema()'))==schema
                    assert await c.scalar(text('SELECT count(*) FROM verification_runs'))==0
                    assert await c.scalar(text('SELECT count(*) FROM execution_runs'))==0
                    assert not await c.scalar(text("SELECT has_table_privilege(current_user,'verification_runs','DELETE')"))
                    assert not await c.scalar(text("SELECT has_column_privilege(current_user,'verification_runs','binding','UPDATE')"))
                    if kind=='executor':
                        assert not await c.scalar(text("SELECT has_table_privilege(current_user,'auth_sessions','SELECT')"))
            finally:
                await runtime.dispose()
        state.update(status='READY',migration_head=head,runtime_identity_checks='api and executor passed')
        (PRIVATE/'state.json').write_text(json.dumps(state,indent=2))
        summary={**state,'executor_started':False,'secret_bundle_created':False,
                 'backup_restore_exercised':False,'note':'New empty isolated session; PR10 history and business schema untouched.'}
        REPORT.write_text(json.dumps(summary,indent=2))
        print(json.dumps(summary,indent=2))
    finally:
        await engine.dispose()


if __name__=='__main__':
    try:
        asyncio.run(main())
    except Exception as exc:
        print('Preparation stopped; private state retained. Failure type:',type(exc).__name__)
        raise SystemExit(1) from None
