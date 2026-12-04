"""PR8-A version fencing against isolated migrated PostgreSQL schemas."""
import pytest
from test_postgres_worker import database
from test_operations import (
    prepared,
    test_legacy_plan_requires_new_generation,
    test_policy_change_before_submission_is_rejected,
    test_policy_change_fences_inflight_report,
    test_policy_change_invalidates_completed_validation,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
async def validation_db(database):
    return database[0]
