from app.db.models import WorkOrder
from app.models.enums import WorkOrderStatus
from app.work_orders.transitions import DISCUSSION_STATUSES


def plan_responses(order: WorkOrder) -> list[dict]:
    return [{"id": str(p.id), "version": p.version, "run_id": str(p.run_id),
             "analysis_generation": p.analysis_generation, "accepted": p.accepted, "intent": p.intent,
             "plan_hash": p.plan_hash, "payload": p.payload, "created_at": p.created_at.isoformat(),
             "current": p.analysis_generation == order.analysis_generation and order.status in DISCUSSION_STATUSES}
            for p in order.command_plans]
