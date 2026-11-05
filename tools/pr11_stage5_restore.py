"""Consistent whole-database snapshot restored only to a new isolated database.

Operator password comes from stdin. Private archives stay on the server, mode 0700.
No scheduler or executor is started; existing databases are never restored over.
"""
import argparse
import asyncio
from datetime import datetime, UTC
import json
from pathlib import Path
import re
import shlex
import sys
from uuid import uuid4

from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from pr11_live_operator import Operator

ROOT = Path(__file__).resolve().parents[1]
BASE = 'nerdctl --namespace k8sagent-infra exec k8sagent-postgres '


async def inventory(connection):
    tables = (await connection.execute(text("""SELECT schemaname,tablename
        FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')
        ORDER BY schemaname,tablename"""))).all()
    result = {}
    for schema, table in tables:
        qualified = '"'+schema.replace('"','""')+'"."'+table.replace('"','""')+'"'
        row = (await connection.execute(text(
            'SELECT count(*), md5(coalesce(string_agg(h,\'\' ORDER BY h),\'\')) '
            'FROM (SELECT md5(row_to_json(t)::text) h FROM '+qualified+' t) hashes'))).one()
        result[schema+'.'+table] = {'rows':row[0], 'digest':row[1]}
    return result


async def run(user, password, source_database=None):
    token = uuid4().hex[:12]
    destination = 'pr11_restore_'+token
    private = '/tmp/pr11-stage5-'+token
    archive = private+'/database.dump'
    report = {'started_at':datetime.now(UTC).isoformat(), 'passed':False,
              'destination_database':destination, 'archive_private_path':archive,
              'workers_started':False, 'cluster_mutations':0}
    output = ROOT/'dist'/('pr11-stage5-restore-'+token+'.json')
    op = Operator(user,password)
    url = make_url(dotenv_values(ROOT/'.env')['MIGRATION_DATABASE_URL'])
    if source_database:
        assert re.fullmatch(r'pr11_restore_[a-f0-9]{12}', source_database)
        url = url.set(database=source_database)
    report['source_database'] = url.database
    assert re.fullmatch(r'[a-zA-Z0-9_]+', url.database)
    source = create_async_engine(url, hide_parameters=True, isolation_level='REPEATABLE READ')
    restored = None
    try:
        op.locked()
        before = op.target()
        async with source.connect() as c:
            async with c.begin():
                await c.execute(text('SET TRANSACTION READ ONLY'))
                snapshot = await c.scalar(text('SELECT pg_export_snapshot()'))
                assert re.fullmatch(r'[A-Fa-f0-9-]+', snapshot)
                report['snapshot'] = snapshot
                original = await inventory(c)
                print('Snapshot frozen; dumping all control-plane, Agent and Checkpoint tables',flush=True)
                script = ('umask 077; mkdir '+shlex.quote(private)+' && '
                    'pg_dump -U "$POSTGRES_USER" -d '+shlex.quote(url.database)+
                    ' --format=custom --snapshot='+shlex.quote(snapshot)+' -f '+shlex.quote(archive))
                await asyncio.to_thread(op.remote,BASE+'sh -c '+shlex.quote(script),timeout=60)
        print('Restoring into fresh database '+destination,flush=True)
        script = ('createdb -U "$POSTGRES_USER" '+destination+' && '
                  'pg_restore -U "$POSTGRES_USER" --exit-on-error --single-transaction -d '+
                  destination+' '+shlex.quote(archive))
        await asyncio.to_thread(op.remote,BASE+'sh -c '+shlex.quote(script),timeout=60)
        restored = create_async_engine(url.set(database=destination),hide_parameters=True)
        async with restored.connect() as c:
            copy = await inventory(c)
            assert original == copy, 'Restored table counts/content differ from exported snapshot'
            protections = (await c.execute(text("""SELECT n.nspname,c.relname,t.tgname
                FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE NOT t.tgisinternal ORDER BY 1,2,3"""))).all()
        async with source.connect() as c:
            expected = (await c.execute(text("""SELECT n.nspname,c.relname,t.tgname
                FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE NOT t.tgisinternal ORDER BY 1,2,3"""))).all()
        assert protections == expected
        op.locked()
        after = op.target()
        assert before['spec'] == after['spec'] and before['metadata']['uid'] == after['metadata']['uid']
        report.update(passed=True,tables=original,table_count=len(original),
            trigger_count=len(protections),all_table_contents_equal=True,
            checkpoint_rows=sum(v['rows'] for k,v in original.items() if k.endswith('.checkpoints')),
            target_spec_unchanged=True,executor_replicas=0,bootstrap_lock='Deny',
            limitation='Physical data/trigger restore verified; application read-only recovery and grants validation pending')
    except Exception as error:
        report['failure_type'] = type(error).__name__
        raise
    finally:
        report['finished_at'] = datetime.now(UTC).isoformat()
        output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(str(output),flush=True)
        if restored: await restored.dispose()
        await source.dispose()
        op.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user',required=True)
    args = parser.parse_args()
    asyncio.run(run(args.user,sys.stdin.readline().strip()))
