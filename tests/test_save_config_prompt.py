"""Unit tests for the deferred SAVE_CONFIG prompt.

Panels can opt in to deferring the "Save configuration?" prompt via
``defer_save_config_prompt``.  While such a panel is anywhere in the panel
stack the gcode-response prompt is suppressed, and KlipperScreen asks again
when the panel is exited (``KlipperScreen.prompt_save_config``).
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import screen
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    screen = None

from ks_includes.notification_handler import NotificationHandler

# A realistic bed_mesh informational response (klippy/extras/bed_mesh.py)
# that contains "SAVE_CONFIG" and used to trigger the prompt.
MESH_RESPONSE = (
    "Bed Mesh state has been saved to profile [default]\n"
    "for the current session.  The SAVE_CONFIG command will\n"
    "update the printer config file and restart the printer."
)


class GcodeResponsePromptTest(unittest.TestCase):
    def _handler(self, stack, defer=(), state="ready"):
        confirms = []

        def confirm(widget, text, method, params=None, on_confirm=None):
            confirms.append((text, method, params))

        panels = {name: SimpleNamespace(defer_save_config_prompt=name in defer) for name in stack}
        fake_screen = SimpleNamespace(
            printer=SimpleNamespace(state=state),
            panels=panels,
            _cur_panels=list(stack),
            _confirm_send_action=confirm,
            show_popup_message=lambda *args, **kwargs: None,
        )
        return NotificationHandler(fake_screen), confirms

    def test_prompt_when_no_panel_defers(self):
        handler, confirms = self._handler(["main_menu"])
        handler._gcode_response(MESH_RESPONSE)
        self.assertEqual(len(confirms), 1)
        self.assertEqual(confirms[0][1], "printer.gcode.script")
        self.assertEqual(confirms[0][2], {"script": "SAVE_CONFIG"})

    def test_prompt_with_empty_stack(self):
        handler, confirms = self._handler([])
        handler._gcode_response(MESH_RESPONSE)
        self.assertEqual(len(confirms), 1)

    def test_deferred_by_top_panel(self):
        handler, confirms = self._handler(["main_menu", "bed_mesh"], defer=["bed_mesh"])
        handler._gcode_response(MESH_RESPONSE)
        self.assertEqual(confirms, [])

    def test_deferred_by_panel_buried_in_stack(self):
        handler, confirms = self._handler(["main_menu", "bed_mesh", "settings"], defer=["bed_mesh"])
        handler._gcode_response(MESH_RESPONSE)
        self.assertEqual(confirms, [])

    def test_no_prompt_while_printing(self):
        handler, confirms = self._handler(["main_menu", "bed_mesh"], state="printing")
        handler._gcode_response(MESH_RESPONSE)
        self.assertEqual(confirms, [])


@unittest.skipIf(screen is None, "screen module (GTK) unavailable")
class PromptSaveConfigTest(unittest.TestCase):
    def _screen(self, printer):
        confirms = []
        fake = SimpleNamespace(
            printer=printer,
            _confirm_send_action=lambda *args: confirms.append(args),
        )
        return fake, confirms

    def test_prompts_when_pending_and_ready(self):
        fake, confirms = self._screen(SimpleNamespace(save_config_pending=True, state="ready"))
        screen.KlipperScreen.prompt_save_config(fake)
        self.assertEqual(len(confirms), 1)

    def test_skipped_while_printing(self):
        fake, confirms = self._screen(SimpleNamespace(save_config_pending=True, state="printing"))
        screen.KlipperScreen.prompt_save_config(fake)
        self.assertEqual(confirms, [])

    def test_skipped_when_nothing_pending(self):
        fake, confirms = self._screen(SimpleNamespace(save_config_pending=False, state="ready"))
        screen.KlipperScreen.prompt_save_config(fake)
        self.assertEqual(confirms, [])

    def test_skipped_when_no_printer(self):
        fake, confirms = self._screen(None)
        screen.KlipperScreen.prompt_save_config(fake)
        self.assertEqual(confirms, [])


if __name__ == "__main__":
    unittest.main()
