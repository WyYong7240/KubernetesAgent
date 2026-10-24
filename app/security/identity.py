from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import and_, not_


@dataclass(frozen=True)
class Principal:
    id: str
    kind: str
    roles: tuple[str, ...]
    cluster: str
    namespaces: tuple[str, ...]
    development: bool = False

    def permits_scope(self, scope: dict) -> bool:
        return self.development or (scope.get("cluster") == self.cluster and scope.get("namespace") in self.namespaces)


current_principal: ContextVar[Principal | None] = ContextVar("principal", default=None)
current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def actor(request: Request) -> str:
    return request.state.principal.id


def order_scope_condition():
    """Apply before paging/counting; an order with any out-of-scope event is hidden."""
    from app.db.models import RootCauseEvent, WorkOrder
    principal = current_principal.get()
    if principal is None or principal.development:
        return True
    scope = RootCauseEvent.payload["scope"]
    permitted = and_(scope["cluster"].as_string() == principal.cluster,
                     scope["namespace"].as_string().in_(principal.namespaces))
    # coalesce makes NULL/malformed historical scopes fail closed.
    from sqlalchemy import func
    return and_(WorkOrder.root_cause_events.any(),
                not_(WorkOrder.root_cause_events.any(not_(func.coalesce(permitted, False)))))


def require_scope(scope: dict):
    principal = current_principal.get()
    if principal is not None and not principal.permits_scope(scope):
        raise HTTPException(403, "Target scope is not authorized.")
