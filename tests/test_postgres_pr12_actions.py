"""PR12 full local workflows on migrated PostgreSQL; cluster/metrics remain explicit fakes."""
import pytest
from test_postgres_worker import database
from test_pr12_actions import (
    execution_ready, security,
    test_approval_execution_health_and_catalog_are_connected,
    test_resource_compensation_is_bounded_and_health_verified,
    test_failed_revision_rollback_escalates_without_returning_to_bad_image,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]
