"""The bed_mesh Calibrate button must say "Calibrating" while it is disabled."""

import pytest

pytestmark = pytest.mark.render

from fakes.runtime import FakeScreen
from gi.repository import Gtk

from ks_includes.KlippyGtk import KlippyGtk, find_widget
from panels.bed_mesh import Panel


def test_calibrate_label_follows_busy_state():
    screen = FakeScreen(width=800, height=480)
    screen.printer.set_stat("bed_mesh", {"profile_name": "", "profiles": []})
    sent = []

    def _send_action(widget, method, params):
        KlippyGtk.Button_busy(widget, True)
        sent.append(params["script"])

    screen._send_action = _send_action
    button = Panel(screen, "Bed Mesh").buttons["calib"]
    spinner = find_widget(button, Gtk.Spinner)

    def label():
        return find_widget(button, Gtk.Label).get_text().strip()

    assert label() == "Calibrate"

    button.clicked()
    assert sent == ["BED_MESH_CALIBRATE"]
    assert label() == "Calibrating"
    assert find_widget(button, Gtk.Spinner) is spinner

    KlippyGtk.Button_busy(button, False)
    assert label() == "Calibrate"
