"""HTTP adapters for TCMB: the EVDS3 web service and the daily XML bulletin.

No Frappe imports: base URL and key are injected, so both adapters are testable with a fake session.
"""

from __future__ import annotations

from datetime import date, datetime
from xml.etree import ElementTree as ET

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from trtcmb.rates import BUYING, SELLING, DayRates, Rates, Series, parse_evds_items, previous_business_day

DEFAULT_SERVICE_PATH = "https://evds3.tcmb.gov.tr/igmevdsms-dis"
DAILY_FX_DATAGROUP = "bie_dkdovizgn"
BULLETIN_BASE_URL = "https://www.tcmb.gov.tr/kurlar/"
BULLETIN_LOOKBACK_BUSINESS_DAYS = 10
USER_AGENT = "Mozilla/5.0 (compatible; trtcmb ERPNext integration)"
TIMEOUT = 60


class TCMBError(Exception):
    """TCMB answered with something that is not a usable rate payload."""


def make_session(retries: int = 4) -> requests.Session:
    """One pooled session with exponential back-off on transient failures (1s, 2s, 4s, …)."""
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = USER_AGENT
    return session


class EVDSClient:
    """EVDS3 web service. Parameters are path-style and the API key travels in the `key` header."""

    def __init__(self, base_url: str, key: str, session: requests.Session | None = None):
        self.base_url = (base_url or DEFAULT_SERVICE_PATH).strip().rstrip("/")
        self.session = session or make_session()
        self.session.headers["key"] = key or ""

    def _get_json(self, path: str) -> dict | list:
        response = self.session.get(f"{self.base_url}/{path}", timeout=TIMEOUT)
        if response.status_code != 200:
            raise TCMBError(f"EVDS HTTP {response.status_code}: {response.text[:250]}")
        try:
            return response.json()
        except ValueError:
            raise TCMBError(
                f"EVDS returned non-JSON (check the service path): {response.text[:250]}"
            ) from None

    def forex_series(self, currencies: set[str]) -> list[Series]:
        """Daily forex buying/selling series that TCMB publishes for the given currency codes."""
        payload = self._get_json(f"serieList/code={DAILY_FX_DATAGROUP}&type=json")
        items = payload if isinstance(payload, list) else payload.get("items") or []
        codes = (str(i.get("SERIE_CODE") or i.get("Serie_Code") or "") for i in items if isinstance(i, dict))
        series = {s.code: s for c in codes if (s := Series.parse(c)) and s.currency in currencies}
        return sorted(series.values(), key=lambda s: (s.currency, s.rate))

    def rates(self, series: list[Series], start: date, end: date) -> tuple[DayRates, int]:
        """Rates for start..end and EVDS's totalCount (0 on a weekday range means an outage)."""
        if not series:
            return {}, 0
        codes = "-".join(s.code for s in series)
        payload = self._get_json(
            f"series={codes}&startDate={start:%d-%m-%Y}&endDate={end:%d-%m-%Y}&type=json"
        )
        if not isinstance(payload, dict) or "totalCount" not in payload:
            raise TCMBError(f"Unexpected EVDS response: {str(payload)[:250]}")
        return parse_evds_items(payload), int(payload.get("totalCount") or 0)


# ---------------------------------------------------------------- bulletin (Immediate Day)


def bulletin_url(day: date) -> str:
    return f"{BULLETIN_BASE_URL}{day:%Y%m}/{day:%d%m%Y}.xml"


def parse_bulletin(xml_text: str, expected: date) -> dict[str, dict[str, float]]:
    """{currency: {"A": rate, "S": rate}} per unit, Forex only (Banknote is ignored)."""
    root = ET.fromstring(xml_text)
    stamp = (root.attrib.get("Tarih") or "").strip()
    try:
        stamped = datetime.strptime(stamp, "%d.%m.%Y").date()
    except ValueError:
        stamped = None
    if stamped != expected:
        raise TCMBError(f"Bulletin date {stamp or '(empty)'} does not match {expected:%d.%m.%Y}")

    rates: dict[str, dict[str, float]] = {}
    for node in root.iter("Currency"):
        code = (node.attrib.get("CurrencyCode") or node.attrib.get("Kod") or "").strip()
        unit = float(node.findtext("Unit") or 1) or 1
        per_code = {}
        for rate, tag in ((BUYING, "ForexBuying"), (SELLING, "ForexSelling")):
            try:
                value = float((node.findtext(tag) or "").strip())
            except ValueError:
                continue
            if value > 0:
                per_code[rate] = value / unit
        if code and per_code:
            rates[code] = per_code
    return rates


class Bulletin:
    """Callable Rates source: the newest bulletin on or before a day (walks back over holidays).

    Results, including "no bulletin", are memoised, so one import run fetches each day at most once.
    """

    def __init__(self, series: list[Series], session: requests.Session | None = None, logger=None):
        self.series = series
        self.session = session or make_session()
        self.logger = logger
        self._cache: dict[date, Rates] = {}

    def fetch(self, day: date) -> Rates:
        response = self.session.get(bulletin_url(day), timeout=TIMEOUT)
        if response.status_code == 404:  # no bulletin on that day
            return {}
        if response.status_code != 200 or "<Tarih_Date" not in response.text:
            raise TCMBError(f"Bulletin HTTP {response.status_code}: {response.text[:250]}")
        parsed = parse_bulletin(response.text, day)
        return {
            s.key: parsed[s.currency][s.rate] for s in self.series if s.rate in parsed.get(s.currency, {})
        }

    def __call__(self, day: date, lookback: int = BULLETIN_LOOKBACK_BUSINESS_DAYS) -> Rates:
        for _ in range(lookback):
            if day not in self._cache:
                try:
                    self._cache[day] = self.fetch(day)
                except (requests.RequestException, TCMBError, ET.ParseError) as exc:
                    if self.logger:
                        self.logger.warning(f"TCMB bulletin for {day} skipped: {exc}")
                    self._cache[day] = {}
            if self._cache[day]:
                return self._cache[day]
            day = previous_business_day(day)
        return {}
