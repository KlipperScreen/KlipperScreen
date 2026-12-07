"""Unit tests for the dialog guard while an update is running.

While ``screen.state.updating`` is set, ``KlippyGtk.remove_dialog`` must keep
the update dialog (its Finish button resets the flag), but every other dialog,
for example a macro prompt opened on top of it, must still close.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from ks_includes import KlippyGtk as klippygtk
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    klippygtk = None


class FakeDialog:
    """Stands in for Gtk.Dialog, which needs a display to be created."""

    def destroy(self):
        pass


@unittest.skipIf(klippygtk is None, "Gtk unavailable")
class UpdateDialogGuardTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(klippygtk, "Gtk", SimpleNamespace(Dialog=FakeDialog))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.update_dialog = FakeDialog()
        self.prompt = FakeDialog()
        self.screen = SimpleNamespace(
            state=SimpleNamespace(updating=True),
            base_panel=SimpleNamespace(update_dialog=self.update_dialog),
            confirm=None,
            dialogs=[self.update_dialog, self.prompt],
        )
        self.gtk = SimpleNamespace(screen=self.screen)

    def remove(self, dialog):
        klippygtk.KlippyGtk.remove_dialog(self.gtk, dialog)

    def test_other_dialogs_close_while_updating(self):
        self.remove(self.prompt)
        self.assertEqual(self.screen.dialogs, [self.update_dialog])

    def test_update_dialog_is_kept_while_updating(self):
        self.remove(self.update_dialog)
        self.assertEqual(self.screen.dialogs, [self.update_dialog, self.prompt])

    def test_update_dialog_closes_after_update(self):
        self.screen.state.updating = False
        self.remove(self.update_dialog)
        self.assertEqual(self.screen.dialogs, [self.prompt])

    def test_removing_all_keeps_only_update_dialog(self):
        third = FakeDialog()
        self.screen.dialogs.append(third)
        for dialog in list(self.screen.dialogs):
            self.remove(dialog)
        self.assertEqual(self.screen.dialogs, [self.update_dialog])


if __name__ == "__main__":
    unittest.main()
