import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with patch.dict(sys.modules, {"gi": MagicMock(), "gi.repository": MagicMock()}):
    from ks_includes.functions import natural_sort_key
    from ks_includes.printer import Printer


def make_printer(sections):
    printer = Printer(state_cb=None, state_callbacks={})
    config = {section: {} for section in sections}
    printer.reinit({"software_version": "test"}, {"configfile": {"config": config}})
    return printer


class ToolOrderTest(unittest.TestCase):
    def test_extruders_are_ordered_by_number(self):
        extruders = ["extruder"] + [f"extruder{i}" for i in range(1, 12)]
        printer = make_printer(reversed(extruders))
        self.assertEqual(printer.get_tools(), extruders)
        self.assertEqual(printer.get_tool_number("extruder2"), 2)
        self.assertEqual(printer.get_tool_number("extruder10"), 10)

    def test_extruder_steppers_follow_extruders(self):
        printer = make_printer(
            ["extruder_stepper belt", "extruder10", "extruder", "extruder_stepper aux"]
            + [f"extruder{i}" for i in range(1, 10)]
        )
        tools = printer.get_tools()
        self.assertEqual(tools[:11], ["extruder"] + [f"extruder{i}" for i in range(1, 11)])
        self.assertEqual(tools[11:], ["extruder_stepper aux", "extruder_stepper belt"])


class ZThermalAdjustTest(unittest.TestCase):
    def test_z_thermal_adjust_is_registered_as_a_temp_device(self):
        printer = make_printer(["extruder", "heater_bed", "z_thermal_adjust"])
        self.assertIn("z_thermal_adjust", printer.get_temp_devices())
        self.assertEqual(printer.get_stat("z_thermal_adjust", "temperature"), 0)

    def test_z_thermal_adjust_has_no_target(self):
        printer = make_printer(["extruder", "z_thermal_adjust"])
        self.assertFalse(printer.device_has_target("z_thermal_adjust"))
        self.assertTrue(printer.device_has_target("extruder"))

    def test_z_thermal_adjust_getter(self):
        printer = make_printer(["extruder", "z_thermal_adjust"])
        self.assertEqual(printer.get_z_thermal_adjust(), ["z_thermal_adjust"])

    def test_z_thermal_adjust_absent(self):
        printer = make_printer(["extruder", "heater_bed"])
        self.assertEqual(printer.get_z_thermal_adjust(), [])
        self.assertNotIn("z_thermal_adjust", printer.get_temp_devices())


class GcodeMacroTest(unittest.TestCase):
    def test_macro_is_not_hidden_by_a_longer_name(self):
        printer = make_printer(["gcode_macro BED_MESH_CALIBRATE", "gcode_macro BED_MESH"])
        printer.config["gcode_macro BED_MESH_CALIBRATE"]["rename_existing"] = "_BED_MESH_CALIBRATE"
        self.assertEqual(printer.get_gcode_macros(), ["BED_MESH"])

    def test_macro_returns_its_own_section(self):
        printer = make_printer(["gcode_macro UNLOAD", "gcode_macro   LOAD"])
        printer.config["gcode_macro   LOAD"]["gcode"] = "load"
        self.assertEqual(printer.get_macro("LOAD"), {"gcode": "load"})


class NaturalSortKeyTest(unittest.TestCase):
    def test_panel_devices_are_ordered_by_number(self):
        devices = [
            "temperature_sensor sensor10",
            "extruder10",
            "heater_bed",
            "extruder2",
            "temperature_sensor sensor2",
            "extruder",
        ]
        self.assertEqual(
            sorted(devices, key=natural_sort_key),
            [
                "extruder",
                "extruder2",
                "extruder10",
                "heater_bed",
                "temperature_sensor sensor2",
                "temperature_sensor sensor10",
            ],
        )

    def test_names_starting_with_a_digit_do_not_raise(self):
        self.assertEqual(sorted(["b", "10a", "2a"], key=natural_sort_key), ["2a", "10a", "b"])


if __name__ == "__main__":
    unittest.main()
