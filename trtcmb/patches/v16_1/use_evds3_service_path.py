import frappe

from trtcmb.evds import DEFAULT_SERVICE_PATH
from trtcmb.importer import GLOBAL_SETTINGS


def execute() -> None:
    """EVDS2 (evds2.tcmb.gov.tr/service/evds) is retired; point empty or EVDS2 paths at EVDS3."""
    current = (frappe.db.get_single_value(GLOBAL_SETTINGS, "service_path") or "").strip()
    if not current or "evds2.tcmb.gov.tr" in current:
        frappe.db.set_single_value(GLOBAL_SETTINGS, "service_path", DEFAULT_SERVICE_PATH)
