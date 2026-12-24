"""Unit tests for the position the Z Calibrate panel moves to.

X0 Y0 is the bed center on a delta printer, so 0 is a valid coordinate and must
not be treated as a missing one.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from panels.zcalibrate import Panel
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    Panel = None

KS_POSITION = {"calibrate_x_position": 0.0, "calibrate_y_position": 60.0}


@unittest.skipIf(Panel is None, "Gtk unavailable")
class ZCalibratePositionTest(unittest.TestCase):
    def setUp(self):
        # Only the attributes used below: the real __init__ builds the whole Gtk panel
        self.panel = Panel.__new__(Panel)
        self.panel._screen = mock.Mock()
        self.panel._printer = SimpleNamespace(
            available_commands={"DELTA_CALIBRATE": {}},
            get_config_section_list=lambda: ["printer"],
            get_config_section=lambda section: {"kinematics": "delta"},
        )
        self.panel.ks_printer_cfg = None
        self.panel.zero_ref = []
        self.panel.mesh_radius = None
        self.panel.mesh_origin = [0, 0]
        self.panel.x_offset = self.panel.y_offset = 0.0
        self.panel.z_hop, self.panel.z_hop_speed = 5.0, 15.0

    def move(self):
        self.panel._move_to_position(*self.panel._get_calibration_location())
        return [call.args[0] for call in self.panel._screen._ws.api.gcode_script.mock_calls]

    def test_moves_to_the_center_of_a_delta(self):
        self.assertIn("G90\nG0 X0.0 Y0.0 F3000", self.move())
        self.panel._screen.show_popup_message.assert_not_called()

    def test_uses_a_configured_position_of_zero(self):
        self.panel.ks_printer_cfg = SimpleNamespace(
            getfloat=lambda option, fallback: KS_POSITION.get(option, fallback)
        )
        self.assertIn("G90\nG0 X0.0 Y60.0 F3000", self.move())

    def test_reports_an_unknown_position(self):
        self.panel._move_to_position(None, None)
        self.panel._screen._ws.api.gcode_script.assert_not_called()
        self.panel._screen.show_popup_message.assert_called_once()


if __name__ == "__main__":
    unittest.main()
