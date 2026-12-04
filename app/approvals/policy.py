import os
from pathlib import Path
from typing import Literal
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field
from app.core.config import PROJECT_ROOT
from app.agent_gateway.contracts import canonical_hash
from app.validation.remote import unique_object
import json


class ApprovalPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    schema_version: Literal[1] = 1
    policy_version: str = Field(default="pr9-default-v1", min_length=1, max_length=128)
    require_distinct_approver: bool = False
    allow_restore_replicas: bool = False
    allow_restore_resources: bool = False

    @property
    def digest(self):
        return canonical_hash(self.model_dump(mode="json"))


def load_policy():
    values = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
    path = values.get("APPROVAL_POLICY_FILE")
    if not path:
        return ApprovalPolicy()
    source = Path(path)
    if not source.is_absolute():
        source = PROJECT_ROOT / source
    try:
        with source.open(encoding="utf-8") as stream:
            raw = stream.read(65537)
        if len(raw.encode()) > 65536:
            raise ValueError()
        value = json.loads(raw, object_pairs_hook=unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(value.get("schema_version", 1)) is not int:
            raise ValueError()
        return ApprovalPolicy.model_validate(value)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError("Approval policy cannot be loaded or is invalid") from error
