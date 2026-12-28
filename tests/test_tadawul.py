import importlib.util
import os
import unittest

from _load import ROOT


SPEC = importlib.util.spec_from_file_location(
    "fetch_tadawul", os.path.join(ROOT, "fetch_tadawul.py"))
fetch_tadawul = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_tadawul)


def chart_payload(meta):
    return {"chart": {"result": [{"meta": meta}], "error": None}}


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class TadawulQuotes(unittest.TestCase):
    def test_watchlist_has_23_unique_yahoo_symbols(self):
        stocks = fetch_tadawul.load_watchlist()
        self.assertEqual(len(stocks), 23)
        self.assertEqual(len(set(s["symbol"] for s in stocks)), 23)
        self.assertTrue(all(s["yahoo_symbol"].endswith(".SR") for s in stocks))

    def test_quote_requires_sar_price_and_exchange_timestamp(self):
        meta = {
            "regularMarketPrice": 13.82,
            "regularMarketTime": 1798452000,
            "currency": "SAR",
            "chartPreviousClose": 13.7,
            "regularMarketVolume": 12345,
        }
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return Response(chart_payload(meta))

        quote = fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Saudi Real Estate", get=get)
        self.assertEqual(quote["price"], 13.82)
        self.assertEqual(quote["currency"], "SAR")
        self.assertTrue(quote["quote_time_utc"].endswith("Z"))
        self.assertEqual(calls[0][0], "https://query1.finance.yahoo.com/v8/finance/chart/4020.SR")

    def test_quote_rejects_non_sar_and_missing_timestamp(self):
        def get_usd(url, **kwargs):
            return Response(chart_payload({
                "regularMarketPrice": 10, "regularMarketTime": 1798452000, "currency": "USD"}))

        with self.assertRaisesRegex(ValueError, "expected SAR"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_usd)

        def get_no_time(url, **kwargs):
            return Response(chart_payload({"regularMarketPrice": 10, "currency": "SAR"}))

        with self.assertRaisesRegex(ValueError, "timestamp"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_no_time)

    def test_no_yahoo_result_is_not_replaced_with_a_fallback_price(self):
        def get_empty(url, **kwargs):
            return Response({"chart": {"result": [], "error": None}})

        with self.assertRaisesRegex(ValueError, "no quote"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_empty)


if __name__ == "__main__":
    unittest.main()
