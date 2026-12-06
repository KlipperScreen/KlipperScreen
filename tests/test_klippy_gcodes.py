import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with patch.dict(sys.modules, {"gi": MagicMock(), "gi.repository": MagicMock()}):
    from ks_includes.KlippyGcodes import KlippyGcodes
    from ks_includes.printer import Printer


def make_printer(sections):
    printer = Printer(state_cb=None, state_callbacks={})
    config = {section: {} for section in sections}
    printer.reinit({"software_version": "test"}, {"configfile": {"config": config}})
    return printer


class SetExtTempTest(unittest.TestCase):
    def test_tool_temp_names_the_heater(self):
        self.assertEqual(
            KlippyGcodes.set_ext_temp(200, 0),
            'SET_HEATER_TEMPERATURE heater="extruder" target=200',
        )
        self.assertEqual(
            KlippyGcodes.set_ext_temp(200, 3),
            'SET_HEATER_TEMPERATURE heater="extruder3" target=200',
        )
        self.assertEqual(
            KlippyGcodes.set_ext_temp(0, 10),
            'SET_HEATER_TEMPERATURE heater="extruder10" target=0',
        )

    def test_no_tool_heats_the_active_extruder(self):
        self.assertEqual(KlippyGcodes.set_ext_temp(200, None), "M104 S200")

    def test_every_heated_extruder_targets_its_own_heater(self):
        extruders = ["extruder"] + [f"extruder{i}" for i in range(1, 11)]
        printer = make_printer(["extruder_stepper aux"] + list(reversed(extruders)))
        for name in extruders:
            self.assertEqual(
                KlippyGcodes.set_ext_temp(200, printer.get_heater_tool_number(name)),
                KlippyGcodes.set_heater_temp(name, 200),
            )

    def test_single_heated_extruder_still_omits_the_tool(self):
        printer = make_printer(["extruder", "extruder_stepper aux"])
        tool = printer.get_heater_tool_number("extruder")
        self.assertEqual(KlippyGcodes.set_ext_temp(200, tool), "M104 S200")


if __name__ == "__main__":
    unittest.main()
