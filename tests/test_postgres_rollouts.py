"""Real PostgreSQL migration, concurrent slot reservation and immutable membership."""
import asyncio
import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_postgres_worker import database
from test_rollouts import make_campaign, reserve, seed
from app.work_orders.service import WorkOrderStateError

pytestmark = pytest.mark.postgres


async def test_campaign_serializes_concurrent_service_starts(database, monkeypatch):
    sessions = database[0]
    ids, approvals, _ = await make_campaign(sessions, monkeypatch, batch_size=3)
    async def attempt(index):
        try:
            async with sessions.begin() as s:
                await reserve(s, ids[index], approvals[index])
                await asyncio.sleep(.1)
            return True
        except WorkOrderStateError as error:
            assert str(error) == "rollout_concurrency_limit"
            return False
    outcomes = await asyncio.gather(attempt(0), attempt(1))
    assert sum(outcomes) == 1
    async with sessions() as s:
        assert await s.scalar(text("SELECT count(*) FROM rollout_members WHERE execution_id IS NOT NULL")) == 1
    for statement in ("UPDATE rollouts SET binding='{}'", "DELETE FROM rollouts", "TRUNCATE rollout_members",
                      "UPDATE rollout_members SET position=position+10", "UPDATE rollout_members SET execution_id=NULL WHERE execution_id IS NOT NULL"):
        with pytest.raises(DBAPIError):
            async with sessions.begin() as s:
                await s.execute(text(statement))


@pytest.mark.parametrize("database", ["20261031_0014"], indirect=True)
async def test_upgrade_from_pr11_and_metadata_consistency(database):
    sessions, engine, _, config = database
    ids, _, _ = await seed(sessions, count=1)
    def upgrade(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.check(config)
    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == "20261105_0015"
        assert await connection.scalar(text("SELECT count(*) FROM work_orders WHERE id=:id"), {"id":ids[0]}) == 1
