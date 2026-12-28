"""GET /admin/usage — per-user and per-model calls, tokens, cost and latency (PRD F6).

`admin` scope only (alice / viewer get 403). Not rate limited: it is a read-only report.
"""

from fastapi import APIRouter, Depends, Query

from app.core.deps import get_usage_report_service, require_scope
from app.schemas.admin import UsageReport
from app.services.usage_report import UsageReportService

router = APIRouter(tags=["admin"])

MAX_WINDOW_HOURS = 24 * 30


@router.get(
    "/admin/usage",
    response_model=UsageReport,
    dependencies=[Depends(require_scope("admin"))],
)
async def usage(
    window_hours: int = Query(default=24, alias="windowHours", ge=1, le=MAX_WINDOW_HOURS),
    service: UsageReportService = Depends(get_usage_report_service),
) -> UsageReport:
    return await service.report(window_hours)
