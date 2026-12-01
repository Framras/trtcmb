"""Pure-core tests: run with plain `python -m unittest` or `bench run-tests`."""

import unittest
from datetime import date

from trtcmb.rates import (
    BUYING,
    SELLING,
    ImmediateDay,
    RateOptions,
    RecordingRule,
    Series,
    batches,
    latest_rates,
    make_rule,
    normalize_batch_days,
    parse_evds_items,
    previous_business_day,
    resolve_import_start,
)

USD = "TP_DK_USD_A_YTL"
EUR = "TP_DK_EUR_A_YTL"


class TestDates(unittest.TestCase):
    def test_batches_cover_the_range(self):
        self.assertEqual(
            list(batches(date(2026, 1, 1), date(2026, 1, 12), 5)),
            [
                (date(2026, 1, 1), date(2026, 1, 5)),
                (date(2026, 1, 6), date(2026, 1, 10)),
                (date(2026, 1, 11), date(2026, 1, 12)),
            ],
        )
        self.assertEqual(
            list(batches(date(2026, 11, 3), date(2026, 11, 3), 5)), [(date(2026, 11, 3), date(2026, 11, 3))]
        )

    def test_batch_size_defaults_and_caps(self):
        self.assertEqual([normalize_batch_days(v) for v in (None, 0, 12, 90)], [5, 5, 12, 30])

    def test_resolve_import_start(self):
        today = date(2026, 11, 6)
        self.assertEqual(resolve_import_start(None, today), date(2026, 1, 1))
        self.assertEqual(resolve_import_start(date(2026, 3, 15), today), date(2026, 3, 15))
        self.assertEqual(
            resolve_import_start(None, today, last_updated=date(2026, 11, 5), incremental=True), today
        )
        self.assertEqual(resolve_import_start(date(1950, 1, 2), today), date(1950, 1, 2))
        self.assertEqual(resolve_import_start(date(1950, 1, 1), today), today)
        self.assertEqual(
            resolve_import_start(date(1940, 1, 1), today, last_updated=date(1949, 12, 31), incremental=True),
            today,
        )

    def test_previous_business_day_skips_weekend(self):
        self.assertEqual(previous_business_day(date(2026, 10, 17)), date(2026, 10, 16))
        self.assertEqual(previous_business_day(date(2026, 10, 19)), date(2026, 10, 16))


class TestSeriesAndOptions(unittest.TestCase):
    def test_only_forex_buying_and_selling_series_match(self):
        self.assertEqual(Series.parse("TP.DK.USD.A.YTL"), Series("TP.DK.USD.A.YTL", "USD", BUYING))
        self.assertEqual(Series.parse("TP.DK.EUR.S").key, "TP_DK_EUR_S")
        # Banknote (efektif) and cross rates share the TP.DK.<CCY>.A prefix and must not win.
        for code in ("TP.DK.USD.A.EF.YTL", "TP.DK.USD.S.EF.YTL", "TP.DK.USD.C.YTL", "TP.DK.USD", ""):
            self.assertIsNone(Series.parse(code), code)

    def test_flags_follow_each_rate_checkboxes(self):
        options = RateOptions.of(1, 1, 1, 1, 0, 0)
        self.assertEqual(options.flags(BUYING), (1, 1))
        self.assertIsNone(options.flags(SELLING))
        self.assertEqual(RateOptions.of(0, 0, 0, 0, 0, 0), RateOptions())

    def test_same_transaction_type_cannot_use_both_rates(self):
        self.assertEqual(
            RateOptions.of(1, 1, 0, 1, 1, 1).error(), "Buying transactions can use only one TCMB rate."
        )
        self.assertIsNone(RateOptions().error())


class TestEvdsItems(unittest.TestCase):
    def test_parse_keeps_positive_rates_and_drops_holidays(self):
        payload = {
            "totalCount": 3,
            "items": [
                {"Tarih": "02-01-2026", USD: "42.92", "UNIXTIME": {"$numberLong": "1"}},
                {"Tarih": "03-01-2026", USD: None},
                {"Tarih": "bad", USD: 1},
            ],
        }
        self.assertEqual(parse_evds_items(payload), {date(2026, 1, 2): {USD: 42.92}})

    def test_latest_rates_is_per_series(self):
        evds = {date(2026, 1, 2): {USD: 42.92, EUR: 50.37}, date(2026, 1, 5): {EUR: 50.38}}
        self.assertEqual(latest_rates(evds), {USD: 42.92, EUR: 50.38})


class TestRecordingRules(unittest.TestCase):
    evds = {date(2026, 10, 16): {USD: 55.41}, date(2026, 10, 19): {USD: 55.62}}
    window = (date(2026, 10, 16), date(2026, 10, 19))

    def test_first_working_day_repeats_previous_rate(self):
        filled = RecordingRule().fill(self.evds, *self.window, seeds={})
        self.assertEqual([filled[d][USD] for d in sorted(filled)], [55.41, 55.41, 55.41, 55.62])

    def test_seed_fills_days_before_first_evds_day(self):
        filled = RecordingRule().fill(
            {date(2026, 1, 5): {USD: 50}}, date(2026, 1, 2), date(2026, 1, 5), {USD: 40}
        )
        self.assertEqual([filled[d][USD] for d in sorted(filled)], [40, 40, 40, 50])

    def test_series_first_quoted_mid_range_is_not_backfilled(self):
        filled = RecordingRule().fill({date(2026, 1, 3): {EUR: 1.0}}, date(2026, 1, 1), date(2026, 1, 4), {})
        self.assertEqual(sorted(filled), [date(2026, 1, 3), date(2026, 1, 4)])

    def test_immediate_day_uses_previous_business_day_bulletin(self):
        asked = []

        def bulletin(day):
            asked.append(day)
            return {USD: 55.62} if day == date(2026, 10, 16) else {}

        filled = ImmediateDay(bulletin).fill(self.evds, *self.window, seeds={})
        self.assertEqual(filled[date(2026, 10, 16)][USD], 55.41)  # EVDS day untouched
        self.assertEqual(filled[date(2026, 10, 17)][USD], 55.62)
        self.assertEqual(filled[date(2026, 10, 18)][USD], 55.62)
        self.assertEqual(filled[date(2026, 10, 19)][USD], 55.62)
        self.assertEqual(asked, [date(2026, 10, 16), date(2026, 10, 16)])

    def test_immediate_day_falls_back_to_previous_evds_rate(self):
        filled = ImmediateDay(lambda _day: {}).fill(self.evds, *self.window, seeds={})
        self.assertEqual(filled[date(2026, 10, 18)][USD], 55.41)

    def test_make_rule_dispatch(self):
        self.assertIsInstance(make_rule("Immediate Day", dict), ImmediateDay)
        self.assertIs(type(make_rule("First Working Day", dict)), RecordingRule)
        self.assertIs(type(make_rule(None, dict)), RecordingRule)


if __name__ == "__main__":
    unittest.main()
