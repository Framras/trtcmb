"""Import orchestration: resumable, checkpointed, never fabricates weekday rates."""

from datetime import date, timedelta
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from trtcmb.importer import LOOKBACK_LIMIT_DAYS, RateImporter, RateNotFound
from trtcmb.rates import Series, days

USD_A, EUR_A = Series.parse("TP.DK.USD.A.YTL"), Series.parse("TP.DK.EUR.A.YTL")


class FakeClient:
    """Serves a {day: {key: rate}} table; `{}` is a holiday row (counted, no rate) as EVDS returns it.

    `fail_after` simulates a killed job.
    """

    def __init__(self, table, series=(USD_A,), fail_after=None):
        self.table, self.series, self.fail_after, self.calls = table, list(series), fail_after, []

    def forex_series(self, currencies):
        return self.series

    def rates(self, series, start, end):
        self.calls.append((start, end))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise RuntimeError("killed")
        found = {d: dict(self.table[d]) for d in days(start, end) if self.table.get(d)}
        return found, sum(d in self.table for d in days(start, end))


class FakeStore:
    def __init__(self):
        self.saved = {}

    def save(self, day_rates, series_by_key):
        self.saved.update(day_rates)
        return sorted(d for d, r in day_rates.items() if r)


def weekdays(start, end, key=USD_A.key):
    return {d: {key: 1 + (d - start).days / 1000} for d in days(start, end) if d.weekday() < 5}


class TestRateImporter(UnitTestCase):
    def importer(
        self, client, *, start, last_updated=None, rule="First Working Day", batch_days=5, bulletin=None
    ):
        settings = frappe._dict(
            enable=1,
            key="k",
            start_date=start,
            last_updated=last_updated,
            batch_days=batch_days,
            rate_recording_rule=rule,
            enable_update=1,
        )
        self.checkpoints = []
        with patch("trtcmb.importer.frappe.db.get_value", return_value=settings):
            importer = RateImporter(
                "Test Co", client=client, store=FakeStore(), bulletin=bulletin or (lambda d: {})
            )
        patcher = patch(
            "trtcmb.importer.frappe.db.set_value",
            side_effect=lambda dt, name, field, value: self.checkpoints.append(value),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        currencies = patch("trtcmb.importer.frappe.get_all", return_value=["USD", "EUR"])
        currencies.start()
        self.addCleanup(currencies.stop)
        return importer

    def test_weekend_repeats_friday_and_last_updated_follows_batches(self):
        table = {
            date(2026, 1, 8): {USD_A.key: 7},
            date(2026, 1, 9): {USD_A.key: 9},
            date(2026, 1, 12): {USD_A.key: 11},
        }
        imp = self.importer(FakeClient(table), start=date(2026, 1, 9), batch_days=2)
        self.assertEqual(imp.run(incremental=False, today=date(2026, 1, 12)), date(2026, 1, 12))
        saved = imp.store.saved
        self.assertEqual([saved[d][USD_A.key] for d in sorted(saved)], [9, 9, 9, 11])
        self.assertEqual(self.checkpoints, [date(2026, 1, 10), date(2026, 1, 12)])

    def test_immediate_day_takes_bulletin_on_weekend(self):
        table = {date(2026, 1, 9): {USD_A.key: 9}, date(2026, 1, 12): {USD_A.key: 11}}
        imp = self.importer(
            FakeClient(table),
            start=date(2026, 1, 9),
            rule="Immediate Day",
            bulletin=lambda d: {USD_A.key: 12.5},
        )
        imp.run(incremental=False, today=date(2026, 1, 12))
        saved = imp.store.saved
        self.assertEqual([saved[d][USD_A.key] for d in sorted(saved)], [9, 12.5, 12.5, 11])

    def test_carried_rate_is_kept_per_series(self):
        table = {
            date(2025, 12, 31): {USD_A.key: 42.90, EUR_A.key: 50.50},
            date(2026, 1, 2): {USD_A.key: 42.92, EUR_A.key: 50.37},
            date(2026, 1, 5): {EUR_A.key: 50.38},
            date(2026, 1, 6): {},
        }
        imp = self.importer(FakeClient(table, [USD_A, EUR_A]), start=date(2026, 1, 1), batch_days=1)
        imp.run(incremental=False, today=date(2026, 1, 6))
        self.assertEqual(imp.store.saved[date(2026, 1, 6)], {USD_A.key: 42.92, EUR_A.key: 50.38})

    def test_outage_records_nothing_and_does_not_move_last_updated(self):
        client = FakeClient({date(2026, 1, 4): {USD_A.key: 10}})
        imp = self.importer(client, start=date(2026, 1, 5), batch_days=1)
        with self.assertRaises(frappe.ValidationError) as caught:
            imp.run(incremental=False, today=date(2026, 1, 7))
        self.assertNotIsInstance(caught.exception, RateNotFound)
        self.assertEqual((imp.store.saved, self.checkpoints), ({}, []))

    def test_outage_after_recording_stops_so_the_next_run_resumes(self):
        table = weekdays(date(2026, 1, 1), date(2026, 1, 9))
        imp = self.importer(FakeClient(table), start=date(2026, 1, 5), batch_days=1)
        # Sat/Sun repeat Friday; Monday's empty answer is an outage and ends the run.
        self.assertEqual(imp.run(incremental=False, today=date(2026, 1, 16)), date(2026, 1, 11))
        self.assertEqual(self.checkpoints[-1], date(2026, 1, 11))

    def test_no_data_anywhere_fails_fast(self):
        client = FakeClient({})
        imp = self.importer(client, start=date(1990, 1, 1))
        with self.assertRaises(RateNotFound):
            imp.run(incremental=False, today=date(1990, 12, 31))
        self.assertEqual(len(client.calls), 2)  # one lookback + one forward probe, not 60 single-day calls

    def test_anchor_is_one_request_over_the_lookback_window(self):
        client = FakeClient(weekdays(date(2026, 1, 1), date(2026, 3, 1)))
        self.importer(client, start=date(2026, 2, 2)).run(incremental=False, today=date(2026, 2, 2))
        self.assertEqual(
            client.calls[0], (date(2026, 2, 1) - timedelta(LOOKBACK_LIMIT_DAYS), date(2026, 2, 1))
        )

    def test_missing_anchor_but_range_has_data_proceeds(self):
        imp = self.importer(
            FakeClient({date(1999, 1, 4): {USD_A.key: 1}}), start=date(1998, 12, 28), batch_days=1
        )
        self.assertEqual(imp.run(incremental=False, today=date(1999, 1, 4)), date(1999, 1, 4))
        self.assertEqual(sorted(imp.store.saved), [date(1999, 1, 4)])

    def test_first_maintained_day_is_a_valid_start(self):
        imp = self.importer(FakeClient({date(1950, 1, 2): {USD_A.key: 4}}), start=date(1950, 1, 2))
        self.assertEqual(imp.run(incremental=False, today=date(1950, 1, 3)), date(1950, 1, 3))

    def test_import_resumes_after_interruption(self):
        table = weekdays(date(1960, 1, 1), date(1960, 1, 20))
        first = self.importer(FakeClient(table, fail_after=2), start=date(1960, 1, 4))
        with self.assertRaises(RuntimeError):
            first.run(incremental=False, today=date(1960, 1, 20))
        self.assertEqual(self.checkpoints, [date(1960, 1, 8)])

        resumed = self.importer(FakeClient(table), start=date(1960, 1, 4), last_updated=date(1960, 1, 8))
        resumed.run(incremental=True, today=date(1960, 1, 20))
        self.assertEqual(
            (min(resumed.store.saved), max(resumed.store.saved)), (date(1960, 1, 9), date(1960, 1, 20))
        )

    def test_manual_rerun_does_not_move_last_updated_backwards(self):
        imp = self.importer(
            FakeClient(weekdays(date(2026, 1, 1), date(2026, 1, 8))),
            start=date(2026, 1, 5),
            last_updated=date(2026, 1, 10),
        )
        imp.run(incremental=False, today=date(2026, 1, 8))
        self.assertEqual((self.checkpoints, imp.last_updated), ([], date(2026, 1, 10)))

    def test_disabled_company_does_nothing(self):
        imp = self.importer(FakeClient({}), start=date(2026, 1, 1))
        imp.settings.enable = 0
        self.assertIsNone(imp.run(today=date(2026, 1, 2)))
