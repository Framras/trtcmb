# Copyright (c) 2019, Framras AS-Izmir and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from trtcmb.importer import rate_options
from trtcmb.rates import FIRST_WORKING_DAY, MAX_BATCH_DAYS, RECORDING_RULES


class TRTCMBEVDSIntegrationCompanySetting(Document):
    def validate(self) -> None:
        if not 1 <= cint(self.batch_days) <= MAX_BATCH_DAYS:
            frappe.throw(_("Batch Size must be between 1 and {0} days.").format(MAX_BATCH_DAYS))
        self.rate_recording_rule = self.rate_recording_rule or FIRST_WORKING_DAY
        if self.rate_recording_rule not in RECORDING_RULES:
            frappe.throw(_("Rate Recording Rule must be {0} or {1}.").format(*RECORDING_RULES))
        if message := rate_options(self).error():
            frappe.throw(_(message))
