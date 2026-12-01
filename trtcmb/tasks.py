from datetime import datetime, time

import frappe
from frappe.utils import get_time, getdate, now_datetime

from trtcmb.api import enqueue_import
from trtcmb.importer import COMPANY_SETTINGS

DEFAULT_RUN_TIME = time(0, 58)


def import_due_companies():
    """Every 15 minutes: queue each enabled company whose daily time has passed and today is not imported."""
    now = now_datetime()
    today = getdate(now)
    for company in frappe.get_all(
        COMPANY_SETTINGS, filters={"enable": 1}, fields=["name", "daily_run_time", "last_updated"]
    ):
        if company_import_is_due(now, company.daily_run_time, company.last_updated, today):
            enqueue_import(
                company.name,
                incremental=True,
                job_id=f"trtcmb-daily-{frappe.scrub(company.name)}-{today}",
                after_commit=False,
            )


every_day_at_00_58 = import_due_companies  # an older Scheduled Job Type may still call this


def company_import_is_due(now: datetime, daily_run_time, last_updated, today=None) -> bool:
    today = today or getdate(now)
    if now.time() < (get_time(daily_run_time) if daily_run_time else DEFAULT_RUN_TIME):
        return False
    return not last_updated or getdate(last_updated) < today
