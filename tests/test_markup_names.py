"""Unit tests for names shown in labels with markup.

Pango rejects the whole text when it has a bare "&" or "<", and the label stays
empty. File names, metadata from the slicer, spools and commits can have them.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import gi

    gi.require_version("Pango", "1.0")
    from gi.repository import Pango

    from panels import gcodes, spool_editor, updater
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    gcodes = None

NAME = "Nuts & Bolts <v2>"


def shown(markup):
    """The text a label shows for this markup. Raises when Pango rejects it."""
    return Pango.parse_markup(markup, -1, "\0")[2]


@unittest.skipIf(gcodes is None, "Gtk unavailable")
class MarkupNamesTest(unittest.TestCase):
    def panel(self, module, **attributes):
        # Labels need a display: replace Gtk and keep the markup they get
        patcher = mock.patch.object(module, "Gtk")
        self.gtk = patcher.start()
        self.addCleanup(patcher.stop)
        panel = module.Panel.__new__(module.Panel)
        panel._screen = mock.Mock(width=800, height=480, vertical_mode=False)
        panel._gtk = mock.Mock(dialog_buttons_height=80, font_size=16)
        panel._printer = mock.Mock(extrudercount=1)
        for name, value in attributes.items():
            setattr(panel, name, value)
        return panel

    def markup(self):
        calls = self.gtk.Label.return_value.set_markup.call_args_list
        return [shown(call.args[0]) for call in calls]

    def test_print_dialog_shows_the_file_name(self):
        panel = self.panel(gcodes, load_image_async=mock.Mock())
        panel._screen.files.get_file_info.return_value = {}
        panel.confirm_print(None, f"{NAME}.gcode")
        self.assertEqual(self.markup(), [f"{NAME}.gcode"])

    def test_file_list_shows_the_file_name(self):
        panel = self.panel(
            gcodes,
            cur_directory="gcodes",
            image_load=mock.Mock(),
            list_button_size=32,
            list_mode=True,
            thumbsize=64,
            time_24=True,
        )
        panel._screen.files.get_file_info.return_value = {"filament_name": NAME}
        with mock.patch.object(gcodes, "PrintListItem"):
            panel.create_item({"filename": f"{NAME}.gcode", "modified": 0, "size": 1})
        info, name = self.markup()
        self.assertIn(NAME, info)
        self.assertEqual(name, NAME)

    def test_delete_dialogs_show_the_name(self):
        panel = self.panel(gcodes)
        for confirm in (panel.confirm_delete_file, panel.confirm_delete_directory):
            confirm(None, f"gcodes/{NAME}")
            _, text, _, params = panel._screen._confirm_send_action.call_args.args
            self.assertIn(f"gcodes/{NAME}", shown(text))
            self.assertEqual(params["path"], f"gcodes/{NAME}")

    def test_file_info_shows_the_metadata(self):
        panel = self.panel(gcodes, time_24=True)
        info = {"filament_name": NAME, "slicer": "A&B", "slicer_version": "1", "size": 5}
        text = shown(panel.get_file_info_extended(info))
        self.assertIn(NAME, text)
        self.assertIn("A&B 1", text)

    def test_spool_editor_shows_the_vendor(self):
        filament = SimpleNamespace(vendor=SimpleNamespace(name="R&D"), name=NAME)
        panel = self.panel(
            spool_editor,
            spool=mock.Mock(filament=filament),
            _build_measurement_details_box=mock.Mock(),
        )
        panel._build_first_panel()
        self.assertEqual(self.markup(), [f"R&D - {NAME}"])

    def test_updater_shows_the_commits(self):
        commit = {"subject": "fix: a & b", "author": "A <a@example.com>", "message": ""}
        info = {
            "configured_type": "git_repo",
            "is_valid": True,
            "is_dirty": False,
            "version": "v1",
            "remote_version": "v2",
            "commits_behind": [commit],
        }
        panel = self.panel(updater, update_status={"version_info": {"klipper": info}})
        panel.show_update_info(None, "klipper")
        self.assertIn("\nfix: a & b\nA <a@example.com>\n", self.markup())


if __name__ == "__main__":
    unittest.main()
