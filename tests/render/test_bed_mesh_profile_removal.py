"""Regression test for the bed_mesh profile-removal row bug.

``_get_position()`` prepended "default" even when it was already present in
the sorted list, so every profile after "default" was placed one grid row
too low.  ``remove_row()`` then removed the wrong row, leaving a phantom
widget attached to the grid (and its profile entry lingering on screen)
after the mesh is cleared.

Scenario 1: profiles [default, test_profile], active = default -> create
"fff" -> activate fff -> delete fff -> delete test_profile -> delete default
-> click "None".  After the click the fff entry must be gone from the grid.
"""

import pytest

pytestmark = pytest.mark.render

from fakes.runtime import FakeScreen
from gi.repository import GLib

from panels.bed_mesh import Panel


def _pump():
    GLib.MainContext.default().iteration(False)


class _FakeKlipper:
    """Applies gcode side effects and queues the status update moonraker would
    push later.  The status update is NOT applied until ``flush()`` is called,
    mimicking the async network trip."""

    def __init__(self, profiles, profile_name):
        self.profiles = list(profiles)
        self.profile_name = profile_name
        self.pending = []

    def on_script(self, script):
        if script.startswith("BED_MESH_PROFILE SAVE="):
            name = script.split("SAVE=")[1].strip("'")
            if name not in self.profiles:
                self.profiles.append(name)
            # mesh stays loaded -> profile_name unchanged
        elif script.startswith("BED_MESH_PROFILE LOAD="):
            self.profile_name = script.split("LOAD=")[1].strip("'")
        elif script.startswith("BED_MESH_PROFILE REMOVE="):
            name = script.split("REMOVE=")[1].strip("'")
            if name in self.profiles:
                self.profiles.remove(name)
            # Klipper keeps a deleted profile's mesh loaded -> profile_name unchanged
        elif script == "BED_MESH_CLEAR":
            self.profile_name = ""
        self.pending.append({"profile_name": self.profile_name, "profiles": list(self.profiles)})

    def flush(self, panel, printer):
        while self.pending:
            snap = self.pending.pop(0)
            printer.set_stat(
                "bed_mesh",
                {"profile_name": snap["profile_name"], "profiles": list(snap["profiles"])},
            )
            panel.process_update("notify_status_update", {"bed_mesh": printer.data["bed_mesh"]})


def _build(profiles, active):
    screen = FakeScreen(width=800, height=480)
    printer = screen.printer
    printer.set_stat(
        "bed_mesh",
        {"profile_name": active, "profiles": list(profiles)},
    )

    klipper = _FakeKlipper(profiles, active)

    def _send_action(widget, method, params):
        klipper.on_script(params["script"])

    def _confirm_send_action(widget, text, method, params=None, on_confirm=None):
        # mirrors screen.py: _send_action then on_confirm
        _send_action(widget, method, params)
        if on_confirm is not None:
            on_confirm()

    screen._send_action = _send_action
    screen._confirm_send_action = _confirm_send_action

    panel = Panel(screen, "Bed Mesh")
    panel.activate()
    _pump()
    klipper.flush(panel, printer)
    return screen, panel, klipper


def _grid_rows(panel):
    """Return the profile name each row in the grid belongs to (None = stale)."""
    grid = panel.labels["profiles"]
    rows = []
    for child in grid.get_children():
        found = [name for name, w in panel.profiles.items() if w["row"] is child]
        rows.append(found[0] if found else None)
    return rows


def test_none_click_removes_created_profile_entry():
    screen, panel, klipper = _build(["default", "test_profile"], "default")

    # create the "fff" profile from the loaded mesh
    panel.show_create_profile(None)
    panel.labels["profile_name"].set_text("fff")
    panel.create_profile(None)
    _pump()
    klipper.flush(panel, screen.printer)
    assert "fff" in panel.profiles

    # activate fff
    panel.profiles["fff"]["name"].set_active(True)
    _pump()
    klipper.flush(panel, screen.printer)
    assert panel.active_mesh == "fff"

    # delete fff (stays loaded by design), then test_profile, then default
    panel.send_remove_mesh(None, "fff")
    _pump()
    klipper.flush(panel, screen.printer)
    panel.send_remove_mesh(None, "test_profile")
    _pump()
    klipper.flush(panel, screen.printer)
    panel.send_remove_mesh(None, "default")
    _pump()
    klipper.flush(panel, screen.printer)

    # click "None": mesh unloads and the fff entry must be deleted
    panel.profiles[""]["name"].set_active(True)
    _pump()
    klipper.flush(panel, screen.printer)

    assert panel.active_mesh is None
    assert "fff" not in panel.profiles
    rows = _grid_rows(panel)
    # grid holds exactly the remaining profiles and nothing else
    assert rows == [""]


def test_get_position_unique_and_default_first():
    """Row slots must be unique; 'default' must sit directly under None."""
    screen, panel, klipper = _build(["default", "test_profile"], "default")

    panel.show_create_profile(None)
    panel.labels["profile_name"].set_text("a_first")
    panel.create_profile(None)
    _pump()
    klipper.flush(panel, screen.printer)

    panel.show_create_profile(None)
    panel.labels["profile_name"].set_text("z_last")
    panel.create_profile(None)
    _pump()
    klipper.flush(panel, screen.printer)

    pos = {p: panel._get_position(p) for p in panel.profiles}
    assert len(set(pos.values())) == len(pos)  # no collisions
    assert pos[""] == 0
    assert pos["default"] == 1
    assert pos["default"] < pos["test_profile"] < pos["z_last"]
    assert pos["default"] < pos["a_first"] < pos["z_last"]
