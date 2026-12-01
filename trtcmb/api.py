import frappe
from frappe import _

from trtcmb.importer import RateImporter


@frappe.whitelist()
def initiate_currency_exchange_rates(company: str | None = None):
    frappe.has_permission("Currency Exchange", ptype="write", throw=True)
    company = company or frappe.defaults.get_user_default("Company")
    if not company:
        frappe.throw(_("Select a company before initiating TCMB EVDS integration."))

    enqueue_import(
        company, incremental=False, job_id=f"trtcmb-import-{frappe.scrub(company)}", after_commit=True
    )
    frappe.msgprint(
        _("TCMB exchange rates are being imported in the background."), alert=True, indicator="blue"
    )
    return "queued"


def enqueue_import(company: str, *, incremental: bool, job_id: str, after_commit: bool) -> None:
    frappe.enqueue(
        run_import,
        queue="long",
        timeout=3600,
        company=company,
        incremental=incremental,
        enqueue_after_commit=after_commit,
        job_id=job_id,
        deduplicate=True,
    )


def run_import(company: str, incremental: bool = False):
    return RateImporter(company).run(incremental=incremental)


# Jobs queued by v16.1.0 and earlier still name these.
enqueue_currency_exchange_import = enqueue_import
run_currency_exchange_import = run_import
