"""Unit tests for moonraker_port validation in KlipperScreenConfig.

``validate_config`` only checks that ``moonraker_port`` is numeric, so
float-like typos ("7125.5", "1e3") slip through and crash ``int()`` at
connect time.  KlipperScreenConfig must additionally record a config
error when the port is not an integer in 1..65535, so the startup error
modal surfaces it instead.
"""

import builtins
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ks_includes.config import KlipperScreenConfig


class MoonrakerPortValidationTest(unittest.TestCase):
    def _build(self, port_line):
        # KlipperScreenConfig.__init__ installs the active language into
        # builtins via gettext's .install().  Restore the previous values so
        # the side effect does not leak into other test modules (gio_nm
        # classifies errors by matching translated message text).
        self.addCleanup(setattr, builtins, "_", builtins._)
        self.addCleanup(setattr, builtins, "ngettext", builtins.ngettext)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        config_path = os.path.join(directory, "KlipperScreen.conf")
        with open(config_path, "w") as config_file:
            config_file.write("[main]\n")
            config_file.write("[printer TestPrinter]\n")
            config_file.write("moonraker_host: 127.0.0.1\n")
            if port_line is not None:
                config_file.write(f"moonraker_port: {port_line}\n")
        return KlipperScreenConfig(config_path, screen=MagicMock())

    @staticmethod
    def _port_errors(config):
        return [error for error in config.errors if "moonraker_port" in error]

    def test_valid_port_has_no_error(self):
        config = self._build("7125")
        self.assertEqual(self._port_errors(config), [])

    def test_omitted_port_uses_fallback_without_error(self):
        config = self._build(None)
        self.assertEqual(self._port_errors(config), [])
        self.assertEqual(config.printers[0]["TestPrinter"]["moonraker_port"], "7125")

    def test_numeric_but_invalid_ports_are_rejected(self):
        # is_float() accepts these in validate_config; the int/range check
        # must catch them with exactly one clear error each.
        for value in ("7125.5", "1e3", "0", "-1", "65536", "99999"):
            with self.subTest(value=value):
                config = self._build(value)
                errors = self._port_errors(config)
                self.assertEqual(len(errors), 1, f"expected one error for {value!r}")
                self.assertIn(value, errors[0])

    def test_non_numeric_port_is_rejected(self):
        config = self._build("abc")
        # validate_config flags non-numeric values too; the int/range check
        # must record its own error regardless (the modal shows all errors).
        self.assertTrue(self._port_errors(config), "no moonraker_port error for 'abc'")


if __name__ == "__main__":
    unittest.main()
