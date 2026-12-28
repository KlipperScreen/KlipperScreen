"""Unit tests for showing prices in the currency that is configured in Spoolman."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ks_includes.spoolman_api import SpoolmanAPI

try:
    from panels import spoolman as spoolman_panel
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    spoolman_panel = None


class FakeClient:
    """Answers every request with the same Spoolman response."""

    connected = True

    def __init__(self, response, error=None):
        self.result = {"response": response, "error": error}
        self.requests = []

    def send_method(self, method, params, callback):
        self.requests.append((method, params["request_method"], params["path"]))
        callback({"result": self.result})


def currency_setting(value):
    return {"value": value, "is_set": True, "type": "string"}


class SpoolmanCurrencyTest(unittest.TestCase):
    def load(self, response, error=None):
        self.client = FakeClient(response, error)
        self.calls = 0
        api = SpoolmanAPI(self.client)
        api.load_currency(self.loaded)
        return api

    def loaded(self):
        self.calls += 1

    def test_price_without_currency(self):
        self.assertEqual(SpoolmanAPI(None).format_price(15), "15.00")

    def test_currency_with_symbol(self):
        api = self.load(currency_setting('"EUR"'))
        self.assertEqual(
            self.client.requests,
            [("server.spoolman.proxy", "GET", "/v1/setting/currency")],
        )
        self.assertEqual(self.calls, 1)
        self.assertEqual(api.format_price(15), "€15.00")

    def test_currency_without_symbol(self):
        api = self.load(currency_setting('"SEK"'))
        self.assertEqual(api.format_price(149.5), "SEK 149.50")

    def test_invalid_currency_is_ignored(self):
        for response in (
            None,
            {"message": "not found"},
            currency_setting("EUR"),
            currency_setting('""'),
            currency_setting('"<b>"'),
            currency_setting("5"),
        ):
            with self.subTest(response=response):
                api = self.load(response)
                self.assertEqual(self.calls, 0)
                self.assertEqual(api.format_price(15), "15.00")

    def test_error_keeps_the_known_currency(self):
        api = self.load(currency_setting('"USD"'))
        api._client = FakeClient(None, {"message": "Spoolman is not reachable"})
        api.load_currency(self.loaded)
        self.assertEqual(api.format_price(15), "$15.00")

    @unittest.skipIf(spoolman_panel is None, "Gtk unavailable")
    def test_price_in_spool_list(self):
        api = self.load(currency_setting('"EUR"'))
        panel = SimpleNamespace(
            active_spool_id=None, _screen=SimpleNamespace(spoolman_api=api), timeFormat=""
        )
        for name, spool in {
            "price of the spool": {"price": 15, "filament": {"name": "PLA", "price": 20}},
            "price of the filament": {"filament": {"name": "PLA", "price": 15}},
        }.items():
            with self.subTest(name):
                spool = spoolman_panel.SpoolmanSpool(id=1, **spool)
                text = spoolman_panel.Panel._get_filament_formated(panel, spool)
                self.assertIn("<b>€15.00</b>", text)
