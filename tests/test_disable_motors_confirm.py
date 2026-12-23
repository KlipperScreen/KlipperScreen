"""Unit tests for the optional confirmation of the Move panel's Disable Motors button."""

import builtins
import configparser
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from panels.move import Panel
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    Panel = None


@unittest.skipIf(Panel is None, "Gtk unavailable")
class DisableMotorsConfirmTest(unittest.TestCase):
    def click(self, options):
        parser = configparser.ConfigParser()
        parser.read_dict({"main": options})
        panel = SimpleNamespace(
            _config=SimpleNamespace(get_main_config=lambda: parser["main"]),
            _screen=mock.Mock(),
        )
        with mock.patch.object(builtins, "_", lambda text: text, create=True):
            Panel.disable_motors(panel, "button")
        return panel._screen

    def test_asks_by_default(self):
        screen = self.click({})
        screen._confirm_send_action.assert_called_once_with(
            "button", mock.ANY, "printer.gcode.script", {"script": "M18"}
        )
        screen._send_action.assert_not_called()

    def test_sends_directly_when_turned_off(self):
        screen = self.click({"confirm_disable_motors": "False"})
        screen._send_action.assert_called_once_with(
            "button", "printer.gcode.script", {"script": "M18"}
        )
        screen._confirm_send_action.assert_not_called()


if __name__ == "__main__":
    unittest.main()
