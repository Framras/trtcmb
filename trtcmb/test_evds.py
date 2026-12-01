"""HTTP adapter tests with a fake session (no network, no Frappe)."""

import unittest
from datetime import date

from trtcmb.evds import Bulletin, EVDSClient, TCMBError, bulletin_url, parse_bulletin
from trtcmb.rates import BUYING, SELLING, Series

BULLETIN = """<?xml version="1.0" encoding="UTF-8"?>
<Tarih_Date Tarih="16.10.2026" Date="10/16/2026" Bulten_No="2026/196">
  <Currency Kod="USD" CurrencyCode="USD"><Unit>1</Unit>
    <ForexBuying>49.3573</ForexBuying><ForexSelling>49.4463</ForexSelling>
    <BanknoteBuying>49.3228</BanknoteBuying><BanknoteSelling>49.5204</BanknoteSelling></Currency>
  <Currency Kod="JPY" CurrencyCode="JPY"><Unit>100</Unit>
    <ForexBuying>31.4000</ForexBuying><ForexSelling>31.6000</ForexSelling></Currency>
  <Currency Kod="XDR" CurrencyCode="XDR"><Unit>1</Unit><ForexBuying>.</ForexBuying></Currency>
</Tarih_Date>"""

PRE_2003 = """<Tarih_Date Tarih="04.12.1998"><Currency CurrencyCode="USD"><Unit>1</Unit>
<ForexBuying>301670</ForexBuying><ForexSelling>302210</ForexSelling></Currency></Tarih_Date>"""


class Response:
    def __init__(self, status_code=200, text="", payload=None):
        self.status_code, self.text, self._payload = status_code, text, payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, responder):
        self.headers, self.urls, self.responder = {}, [], responder

    def get(self, url, timeout):
        self.urls.append(url)
        return self.responder(url)


class TestEVDSClient(unittest.TestCase):
    def test_rates_url_key_header_and_parsing(self):
        session = FakeSession(
            lambda url: Response(
                payload={"totalCount": 1, "items": [{"Tarih": "05-01-2026", "TP_DK_USD_A_YTL": "41.5"}]}
            )
        )
        client = EVDSClient("https://evds3.tcmb.gov.tr/igmevdsms-dis/", "secret", session)
        rates, total = client.rates(
            [Series.parse("TP.DK.USD.A.YTL"), Series.parse("TP.DK.USD.S.YTL")],
            date(2026, 1, 5),
            date(2026, 1, 9),
        )
        self.assertEqual(
            session.urls,
            [
                "https://evds3.tcmb.gov.tr/igmevdsms-dis/series=TP.DK.USD.A.YTL-TP.DK.USD.S.YTL"
                "&startDate=05-01-2026&endDate=09-01-2026&type=json"
            ],
        )
        self.assertEqual(session.headers["key"], "secret")
        self.assertEqual((rates, total), ({date(2026, 1, 5): {"TP_DK_USD_A_YTL": 41.5}}, 1))

    def test_forex_series_ignores_banknote_and_disabled_currencies(self):
        codes = [
            "TP.DK.USD.A.YTL",
            "TP.DK.USD.A.EF.YTL",
            "TP.DK.USD.S.YTL",
            "TP.DK.USD.S.EF.YTL",
            "TP.DK.EUR.A.YTL",
            "TP.DK.GBP.A.YTL",
        ]
        session = FakeSession(lambda url: Response(payload=[{"SERIE_CODE": c} for c in codes]))
        series = EVDSClient("", "k", session).forex_series({"USD", "EUR"})
        self.assertEqual([s.code for s in series], ["TP.DK.EUR.A.YTL", "TP.DK.USD.A.YTL", "TP.DK.USD.S.YTL"])
        self.assertTrue(session.urls[0].startswith("https://evds3.tcmb.gov.tr/igmevdsms-dis/serieList/"))

    def test_html_answer_is_an_error(self):
        session = FakeSession(lambda url: Response(text="<html>EVDS</html>"))
        with self.assertRaises(TCMBError):
            EVDSClient("", "k", session).rates(
                [Series.parse("TP.DK.USD.A")], date(2026, 1, 5), date(2026, 1, 5)
            )


class TestBulletin(unittest.TestCase):
    def test_url(self):
        self.assertEqual(
            bulletin_url(date(2026, 10, 16)), "https://www.tcmb.gov.tr/kurlar/202610/16102026.xml"
        )

    def test_parse_forex_per_unit(self):
        parsed = parse_bulletin(BULLETIN, date(2026, 10, 16))
        self.assertEqual(parsed["USD"], {BUYING: 49.3573, SELLING: 49.4463})
        self.assertAlmostEqual(parsed["JPY"][SELLING], 0.316)
        self.assertNotIn("XDR", parsed)
        self.assertEqual(parse_bulletin(PRE_2003, date(1998, 12, 4))["USD"][BUYING], 301670)
        with self.assertRaises(TCMBError):
            parse_bulletin(BULLETIN, date(2026, 10, 17))

    def test_walks_back_over_missing_days_and_caches(self):
        """01.05.2026 (Friday) is a holiday: Thursday's bulletin is used."""
        thursday = bulletin_url(date(2026, 4, 30))
        xml = BULLETIN.replace("16.10.2026", "30.04.2026")
        session = FakeSession(lambda url: Response(text=xml) if url == thursday else Response(404))
        bulletin = Bulletin([Series.parse("TP.DK.USD.S.YTL")], session)
        self.assertEqual(bulletin(date(2026, 5, 1)), {"TP_DK_USD_S_YTL": 49.4463})
        self.assertEqual(bulletin(date(2026, 5, 1)), {"TP_DK_USD_S_YTL": 49.4463})
        self.assertEqual(len(session.urls), 2)

    def test_lookback_is_bounded(self):
        session = FakeSession(lambda url: Response(404))
        self.assertEqual(Bulletin([], session)(date(2026, 5, 1), lookback=3), {})
        self.assertEqual(len(session.urls), 3)


if __name__ == "__main__":
    unittest.main()
