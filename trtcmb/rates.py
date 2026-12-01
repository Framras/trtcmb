"""Pure rate logic: dates, series codes, rate options and recording rules.

Nothing here imports Frappe or does I/O, so it is unit-testable with plain unittest.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import NamedTuple

EARLIEST_TCMB_DATE = date(1950, 1, 2)  # TCMB keeps no rates before this day.
DEFAULT_BATCH_DAYS, MAX_BATCH_DAYS = 5, 30
BUYING, SELLING = "A", "S"
FIRST_WORKING_DAY, IMMEDIATE_DAY = "First Working Day", "Immediate Day"
ONE_DAY = timedelta(days=1)

Rates = dict[str, float]  # EVDS response key (TP_DK_USD_A_YTL) -> rate
DayRates = dict[date, Rates]

# Forex buying/selling only: TP.DK.USD.A (EVDS2) or TP.DK.USD.A.YTL (EVDS3).
# Banknote (TP.DK.USD.A.EF.YTL) and cross (…C…) series are deliberately rejected.
_FOREX_SERIES = re.compile(r"^TP\.DK\.([A-Z]{3})\.([AS])(?:\.YTL)?$")


# ---------------------------------------------------------------- dates


def to_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def days(start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        yield day
        day += ONE_DAY


def batches(start: date, end: date, size: int = DEFAULT_BATCH_DAYS) -> Iterator[tuple[date, date]]:
    """Inclusive windows of `size` days covering start..end."""
    if size < 1:
        raise ValueError("batch size must be at least 1 day")
    while start <= end:
        stop = min(start + timedelta(days=size - 1), end)
        yield start, stop
        start = stop + ONE_DAY


def is_business_day(day: date) -> bool:
    """Mon–Fri. Official holidays are not modelled; the bulletin walk-back covers them."""
    return day.weekday() < 5


def previous_business_day(day: date) -> date:
    day -= ONE_DAY
    while not is_business_day(day):
        day -= ONE_DAY
    return day


def resolve_import_start(start_date, today: date, *, last_updated=None, incremental: bool = False) -> date:
    """First day to save: day after last_updated (incremental), else start_date, else 1 January.

    A day before 2 January 1950 is replaced by today, because TCMB keeps no rates before it.
    """
    if incremental and last_updated:
        start = to_date(last_updated) + ONE_DAY
    else:
        start = to_date(start_date) or date(today.year, 1, 1)
    return start if start >= EARLIEST_TCMB_DATE else today


def normalize_batch_days(value) -> int:
    value = int(value or 0)
    return DEFAULT_BATCH_DAYS if value < 1 else min(value, MAX_BATCH_DAYS)


# ---------------------------------------------------------------- series and options


@dataclass(frozen=True)
class Series:
    code: str  # as requested from EVDS, e.g. TP.DK.USD.A.YTL
    currency: str
    rate: str  # BUYING or SELLING

    @property
    def key(self) -> str:
        """Column name EVDS uses for this series in data responses."""
        return self.code.replace(".", "_")

    @classmethod
    def parse(cls, code: str) -> Series | None:
        match = _FOREX_SERIES.match(code or "")
        return cls(code, *match.groups()) if match else None


class RateOptions(NamedTuple):
    fetch_buying: int = 1
    buying_for_buying: int = 1
    buying_for_selling: int = 0
    fetch_selling: int = 1
    selling_for_buying: int = 0
    selling_for_selling: int = 1

    @classmethod
    def of(cls, *values) -> RateOptions:
        """Build from checkbox values; all-unset means the default (buy→buying, sell→selling)."""
        options = cls(*(int(v or 0) for v in values))
        return cls() if not any(options) else options

    def flags(self, rate: str) -> tuple[int, int] | None:
        """Currency Exchange (for_buying, for_selling) for one TCMB rate, or None when unused."""
        if rate == BUYING and self.fetch_buying:
            flags = (self.buying_for_buying, self.buying_for_selling)
        elif rate == SELLING and self.fetch_selling:
            flags = (self.selling_for_buying, self.selling_for_selling)
        else:
            return None
        return flags if any(flags) else None

    def error(self) -> str | None:
        buying, selling = self.flags(BUYING), self.flags(SELLING)
        if self.fetch_buying and not buying:
            return "Select a transaction type for the TCMB buying rate."
        if self.fetch_selling and not selling:
            return "Select a transaction type for the TCMB selling rate."
        if not buying and not selling:
            return "Select at least one TCMB rate."
        if buying and selling:
            if buying[0] and selling[0]:
                return "Buying transactions can use only one TCMB rate."
            if buying[1] and selling[1]:
                return "Selling transactions can use only one TCMB rate."
        return None


# ---------------------------------------------------------------- EVDS payloads


def parse_evds_date(value) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%d-%m-%Y").date()
    except ValueError:
        return None


def parse_evds_items(payload: dict) -> DayRates:
    """{day: {series_key: rate}} with only positive numeric rates (nulls/holidays dropped)."""
    out: DayRates = {}
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or not (day := parse_evds_date(item.get("Tarih"))):
            continue
        rates = {}
        for key, value in item.items():
            if key in ("Tarih", "UNIXTIME") or value in (None, ""):
                continue
            try:
                rate = float(value)
            except (TypeError, ValueError):
                continue
            if rate > 0:
                rates[key] = rate
        if rates:
            out.setdefault(day, {}).update(rates)
    return out


def latest_rates(day_rates: DayRates, into: Rates | None = None) -> Rates:
    """Fold day_rates in date order into the latest rate of each series."""
    latest = dict(into or {})
    for day in sorted(day_rates):
        latest.update(day_rates[day])
    return latest


# ---------------------------------------------------------------- recording rules (strategy)


class RecordingRule:
    """First Working Day: an EVDS rate stays on its day; empty days repeat the previous rate."""

    name = FIRST_WORKING_DAY

    def substitute(self, day: date, missing: set[str]) -> Rates:
        """Hook for rates on a day EVDS left empty. The base rule has none."""
        return {}

    def fill(self, evds: DayRates, start: date, end: date, seeds: Rates) -> DayRates:
        """Return a rate for every known series on every day of start..end.

        A series is known from its seed (last rate before `start`) or its first EVDS day.
        Gaps take `substitute()` first, then the previous rate.
        """
        last, out = dict(seeds), {}
        for day in days(start, end):
            rates = dict(evds.get(day, {}))
            if missing := last.keys() - rates.keys():
                substitutes = self.substitute(day, missing)
                for series in missing:
                    rates[series] = substitutes.get(series, last[series])
            last.update(rates)
            if rates:
                out[day] = rates
        return out


class ImmediateDay(RecordingRule):
    """Like First Working Day, but empty days take the previous business day's bulletin first."""

    name = IMMEDIATE_DAY

    def __init__(self, bulletin: Callable[[date], Rates]):
        self.bulletin = bulletin

    def substitute(self, day: date, missing: set[str]) -> Rates:
        return self.bulletin(previous_business_day(day))


RECORDING_RULES = (FIRST_WORKING_DAY, IMMEDIATE_DAY)


def make_rule(name: str | None, bulletin: Callable[[date], Rates]) -> RecordingRule:
    return ImmediateDay(bulletin) if name == IMMEDIATE_DAY else RecordingRule()
