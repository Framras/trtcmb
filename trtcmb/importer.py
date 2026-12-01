"""Import TCMB rates into ERPNext Currency Exchange for one company (the Frappe-facing layer)."""

from __future__ import annotations

import time
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from trtcmb.evds import Bulletin, EVDSClient
from trtcmb.rates import (
    EARLIEST_TCMB_DATE,
    ONE_DAY,
    DayRates,
    RateOptions,
    Rates,
    Series,
    batches,
    days,
    is_business_day,
    latest_rates,
    make_rule,
    normalize_batch_days,
    resolve_import_start,
    to_date,
)

DOCTYPE = "Currency Exchange"
COMPANY_SETTINGS = "TR TCMB EVDS Integration Company Setting"
GLOBAL_SETTINGS = "TR TCMB EVDS Integration Setting"
TO_CURRENCY = "TRY"
EXCLUDED_CURRENCIES = (TO_CURRENCY, "XAU")
LOOKBACK_LIMIT_DAYS = 30
BATCH_PAUSE_SECONDS = 1.0
OPTION_FIELDS = (
    "fetch_buying_rate",
    "buying_rate_for_buying",
    "buying_rate_for_selling",
    "fetch_selling_rate",
    "selling_rate_for_buying",
    "selling_rate_for_selling",
)
SETTING_FIELDS = (
    "enable",
    "key",
    "start_date",
    "last_updated",
    "enable_update",
    "batch_days",
    "rate_recording_rule",
    *OPTION_FIELDS,
)


class RateNotFound(frappe.ValidationError):
    """TCMB has no rate around the requested start day."""


def log():
    return frappe.logger("trtcmb")


def rate_options(doc) -> RateOptions:
    return RateOptions.of(*(doc.get(field) for field in OPTION_FIELDS))


class CurrencyExchangeStore:
    """Repository for Currency Exchange: one read per batch, then insert or update per rate."""

    def __init__(self, options: RateOptions, allow_update: bool):
        self.options = options
        self.allow_update = allow_update

    def save(self, day_rates: DayRates, series_by_key: dict[str, Series]) -> list[date]:
        day_rates = {day: rates for day, rates in day_rates.items() if rates}
        if not day_rates:
            return []
        rows = frappe.get_all(
            DOCTYPE,
            filters={
                "to_currency": TO_CURRENCY,
                "date": ["between", [min(day_rates), max(day_rates)]],
                "from_currency": ["in", sorted({s.currency for s in series_by_key.values()})],
            },
            fields=["name", "date", "from_currency", "for_buying", "for_selling", "exchange_rate"],
        )
        existing = {
            (getdate(r.date), r.from_currency, cint(r.for_buying), cint(r.for_selling)): r for r in rows
        }

        for day, rates in day_rates.items():
            for key, rate in rates.items():
                series = series_by_key.get(key)
                flags = series and self.options.flags(series.rate)
                if not flags:
                    continue
                row = existing.get((day, series.currency, *flags))
                if row is None:
                    self._insert(day, series.currency, flags, rate)
                elif self.allow_update and flt(row.exchange_rate) != rate:
                    frappe.db.set_value(DOCTYPE, row.name, "exchange_rate", rate)
        return sorted(day_rates)

    def _insert(self, day: date, currency: str, flags: tuple[int, int], rate: float) -> None:
        values = {
            "date": day,
            "from_currency": currency,
            "to_currency": TO_CURRENCY,
            "for_buying": flags[0],
            "for_selling": flags[1],
        }
        try:
            frappe.get_doc({"doctype": DOCTYPE, **values, "exchange_rate": rate}).insert(
                ignore_permissions=True
            )
        except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            # Written concurrently or by hand since the batch read.
            name = frappe.db.exists(DOCTYPE, values)
            if name and self.allow_update:
                frappe.db.set_value(DOCTYPE, name, "exchange_rate", rate)


class RateImporter:
    """Template of one import run: discover series → anchor → per batch fetch, fill, save, checkpoint."""

    def __init__(
        self,
        company: str,
        *,
        client: EVDSClient | None = None,
        store=None,
        bulletin=None,
        pause: float = BATCH_PAUSE_SECONDS,
    ):
        self.company = company
        self.settings = (
            frappe.db.get_value(COMPANY_SETTINGS, company, list(SETTING_FIELDS), as_dict=True) or frappe._dict()
        )
        self.options = rate_options(self.settings)
        self.batch_days = normalize_batch_days(self.settings.batch_days)
        self.last_updated = to_date(self.settings.last_updated)
        self.client = client or EVDSClient(
            frappe.db.get_single_value(GLOBAL_SETTINGS, "service_path"), self.settings.key
        )
        self.store = store or CurrencyExchangeStore(self.options, bool(cint(self.settings.enable_update)))
        self.bulletin = bulletin
        self.pause = pause

    def run(self, incremental: bool = True, today: date | None = None) -> date | None:
        """Import up to today. Returns the last recorded day; last_updated is checkpointed per batch."""
        if not cint(self.settings.enable):
            return None
        if not self.settings.key:
            frappe.throw(_("Set the TCMB EVDS Integration Key for company {0}.").format(self.company))
        today = today or getdate(nowdate())
        start = resolve_import_start(
            self.settings.start_date, today, last_updated=self.last_updated, incremental=incremental
        )
        if start > today:
            return None

        series = self.series()
        by_key = {s.key: s for s in series}
        rule = make_rule(self.settings.rate_recording_rule, self.bulletin or Bulletin(series, logger=log()))
        carried = self.anchor(series, start, today)
        recorded, last = 0, None

        for chunk_start, chunk_end in batches(start, today, self.batch_days):
            self._sleep()
            evds, total = self.client.rates(series, chunk_start, chunk_end)
            if total == 0 and any(map(is_business_day, days(chunk_start, chunk_end))):
                # Outage: never fabricate weekday rates. Once something was recorded,
                # stop so the next run resumes here.
                log().warning(f"TCMB returned no rates for {self.company} from {chunk_start} to {chunk_end}")
                if recorded:
                    break
                continue
            written = self.store.save(rule.fill(evds, chunk_start, chunk_end, carried), by_key)
            carried = latest_rates(evds, carried)
            if written:
                recorded += len(written)
                last = written[-1]
                self._checkpoint(last)

        log().info(f"TCMB import for {self.company} from {start} to {today}: {recorded} days, last {last}")
        if not recorded:
            frappe.throw(
                _("No TCMB rates were recorded for {0} from {1} to {2}.").format(self.company, start, today)
            )
        return last

    def series(self) -> list[Series]:
        currencies = set(
            frappe.get_all(
                "Currency", filters={"enabled": 1, "name": ["not in", list(EXCLUDED_CURRENCIES)]}, pluck="name"
            )
        )
        series = [s for s in self.client.forex_series(currencies) if self.options.flags(s.rate)]
        if not series:
            frappe.throw(_("No enabled currencies match TCMB EVDS series."))
        return series

    def anchor(self, series: list[Series], start: date, today: date) -> Rates:
        """Latest rate of each series in the 30 days before start, in one request.

        With no anchor the run may still proceed when the range itself has data (a currency TCMB
        started quoting later); otherwise it fails fast instead of walking every batch.
        """
        prior = start - ONE_DAY
        if prior >= EARLIEST_TCMB_DATE:
            evds, _total = self.client.rates(
                series, max(prior - timedelta(LOOKBACK_LIMIT_DAYS), EARLIEST_TCMB_DATE), prior
            )
            if evds:
                return latest_rates(evds)
        evds, _total = self.client.rates(
            series, start, min(start + timedelta(LOOKBACK_LIMIT_DAYS - 1), today)
        )
        if not evds:
            frappe.throw(
                _("No TCMB rate was found within {0} days of {1}.").format(LOOKBACK_LIMIT_DAYS, start),
                exc=RateNotFound,
            )
        log().info(f"TCMB anchor is missing for {self.company}; first data is on {min(evds)}")
        return {}

    def _checkpoint(self, day: date) -> None:
        if not self.last_updated or day > self.last_updated:
            self.last_updated = day
            frappe.db.set_value(COMPANY_SETTINGS, self.company, "last_updated", day)
        if not frappe.flags.in_test:
            frappe.db.commit()  # resumable: a killed job restarts after the last committed batch

    def _sleep(self) -> None:
        if self.pause > 0 and not frappe.flags.in_test:
            time.sleep(self.pause)
