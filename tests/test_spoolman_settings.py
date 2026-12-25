"""Unit tests for spoolman settings persistence.

spoolman options are panel_options persisted by the first loop of
save_user_config_options, not by the extra_sections boolean loop.  Numeric
values such as 0 and 1 must survive a save/reload cycle unchanged; previously
getboolean() turned them into False and the saved section failed validation,
so every UI-saved setting was lost on restart.
"""

import builtins
import configparser
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ks_includes.config import KlipperScreenConfig


class SpoolmanSettingsTest(unittest.TestCase):
    def setUp(self):
        # KlipperScreenConfig installs the active language into builtins
        self.addCleanup(setattr, builtins, "_", builtins._)
        self.addCleanup(setattr, builtins, "ngettext", builtins.ngettext)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        self.config_path = os.path.join(directory, "KlipperScreen.conf")
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write("[spoolman]\nspool_low_limit = 0\nsync_rate = 1\n")

    def new_config(self):
        return KlipperScreenConfig(self.config_path, screen=MagicMock())

    def _write(self, spool_low_limit, sync_rate):
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(f"[spoolman]\nspool_low_limit = {spool_low_limit}\nsync_rate = {sync_rate}\n")

    def test_numeric_values_survive_save_and_reload(self):
        # 0 and 1 are falsy as booleans: they must survive as numbers, not
        # become False, for both settings individually and together.
        for low_limit, rate in (("0", "0"), ("1", "1"), ("0", "1"), ("1", "0")):
            with self.subTest(spool_low_limit=low_limit, sync_rate=rate):
                self._write(low_limit, rate)
                config = self.new_config()
                config.save_user_config_options()

                config = self.new_config()
                saved = config.get_config()
                self.assertEqual(saved.get("spoolman", "spool_low_limit"), low_limit)
                self.assertEqual(saved.get("spoolman", "sync_rate"), rate)
                # No validation errors, and the values are usable as numbers
                self.assertFalse(config.errors)
                self.assertEqual(saved.getfloat("spoolman", "sync_rate"), float(rate))
                self.assertEqual(saved.getfloat("spoolman", "spool_low_limit"), float(low_limit))

    def test_hide_archived_toggle_persists(self):
        config = self.new_config()
        config.set("spoolman", "hide_archived", "False")
        config.save_user_config_options()

        config = self.new_config()
        self.assertEqual(config.get_config().get("spoolman", "hide_archived"), "False")

    def test_file_only_options_not_in_saved_section(self):
        # File-only numeric values in the user section must not be copied into
        # the auto-generated section; only hide_archived (UI toggle) may be.
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write("[main]\nprint_sort_dir = date_asc\n[spoolman]\nspool_low_limit = 0\n")
        config = self.new_config()
        config.save_user_config_options()
        self.assertNotIn("spoolman", self.saved_options(config))

        config.set("spoolman", "hide_archived", "False")
        config.save_user_config_options()
        saved = self.saved_options(config).get("spoolman", {})
        self.assertEqual(saved, {"hide_archived": "False"})

    def saved_options(self, config):
        # Parse the auto-generated (saved) part of the config file
        with open(self.config_path, encoding="utf-8") as f:
            data = f.read()
        self.assertIn(config.do_not_edit_line, data)
        saved_data = "\n".join(
            line[4:]
            for line in data.split(config.do_not_edit_line, 1)[1].splitlines()
            if line.startswith("#~# ")
        )
        parser = configparser.ConfigParser()
        parser.read_string(saved_data)
        return {s: dict(parser[s]) for s in parser.sections()}


class SyncRateClampTest(unittest.TestCase):
    def _stub(self, sync_rate=None):
        parser = configparser.ConfigParser()
        parser.add_section("spoolman")
        if sync_rate is not None:
            parser.set("spoolman", "sync_rate", sync_rate)
        config = MagicMock()
        config.get_config.return_value = parser
        return SimpleNamespace(_config=config, spoolman_update=None, fetch_spoolman=MagicMock())

    def test_sync_rate_clamped_to_minimum_one_second(self):
        from panels.base_panel import BasePanel

        cases = {"0": 1, "-5": 1, "1": 1, "20": 20, None: 20}
        for rate, expected in cases.items():
            with self.subTest(sync_rate=rate):
                with patch("panels.base_panel.GLib") as glib:
                    BasePanel.set_spoolman_refresh(self._stub(rate))
                    glib.timeout_add_seconds.assert_called_once_with(expected, ANY)


class SpoolLowLimitClampTest(unittest.TestCase):
    def test_negative_limit_clamped_to_zero(self):
        from ks_includes.screen_panel import ScreenPanel
        from panels.base_panel import BasePanel

        self.addCleanup(setattr, ScreenPanel, "ks_printer_cfg", ScreenPanel.ks_printer_cfg)
        had_hidden = hasattr(ScreenPanel, "hidden_sensors")
        saved_hidden = getattr(ScreenPanel, "hidden_sensors", None)

        def restore_hidden():
            if had_hidden:
                ScreenPanel.hidden_sensors = saved_hidden
            else:
                del ScreenPanel.hidden_sensors

        self.addCleanup(restore_hidden)

        class Stub:
            # Mirrors the class-attribute lookup the real panel gets from ScreenPanel
            def __init__(self, config):
                self._config = config

            @property
            def ks_printer_cfg(self):
                return ScreenPanel.ks_printer_cfg

        for value, expected in (("-5", 0.0), ("0", 0.0), ("1", 1.0), ("20", 20.0)):
            with self.subTest(spool_low_limit=value):
                printer_cfg = configparser.ConfigParser()
                printer_cfg.add_section("printer test")
                main_cfg = configparser.ConfigParser()
                main_cfg.add_section("spoolman")
                main_cfg.set("spoolman", "spool_low_limit", value)
                config = MagicMock()
                config.get_printer_config.return_value = printer_cfg["printer test"]
                config.get_config.return_value = main_cfg
                stub = Stub(config)
                BasePanel.set_ks_printer_cfg(stub, "test")
                self.assertEqual(stub.spoolman_low_limit, expected)


if __name__ == "__main__":
    unittest.main()
