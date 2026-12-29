"""Exercise live object updates without reopening the Exclude Object panel."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fakes.runtime import FakeScreen

from panels.exclude import Panel

pytestmark = pytest.mark.render


def _update(screen, panel, **changes):
    screen.printer.set_stat("exclude_object", changes)
    panel.process_update("notify_status_update", {"exclude_object": changes})


@pytest.mark.parametrize("size", [(480, 272), (320, 480)])
def test_late_polygons_and_replaced_objects(size):
    screen = FakeScreen(width=size[0], height=size[1])
    names = [{"name": "A"}, {"name": "B"}]
    screen.printer.set_stat("exclude_object", {"objects": names})
    panel = Panel(screen, "Exclude Object")
    assert panel.labels["map"] is None

    a = dict(names[0], polygon=[[0, 0], [10, 0], [10, 10]])
    b = dict(names[1], polygon=[[20, 0], [30, 0], [30, 10]])
    _update(screen, panel, objects=[a, names[1]])
    assert panel.labels["map"] is None
    _update(screen, panel, objects=[a, b])
    assert panel.labels["map"] is not None
    assert panel.labels["map"].get_visible()
    grid = panel.labels["map"].get_parent()
    assert grid.get_child_at(0, 2) is panel.labels["map"]
    assert grid.get_child_at(*((0, 3) if screen.vertical_mode else (1, 2))) is panel.scroll
    assert len(panel.object_list.get_children()) == 2

    _update(screen, panel, objects=[{"name": "C"}, {"name": "D"}], excluded_objects=["D"])
    assert panel.labels["map"] is None
    assert panel.object_list.get_children() == [panel.buttons["C"]]
    assert grid.get_child_at(0, 2) is grid.get_child_at(1, 2) is panel.scroll


def test_exclusion_only_update_keeps_map_and_restores_buttons_on_reset(monkeypatch):
    screen = FakeScreen()
    objects = [
        {"name": "A", "polygon": [[0, 0], [10, 0], [10, 10]]},
        {"name": "B", "polygon": [[20, 0], [30, 0], [30, 10]]},
    ]
    screen.printer.set_stat("exclude_object", {"objects": objects})
    panel = Panel(screen, "Exclude Object")
    original = panel.labels["map"]
    assert original is not None
    screen._confirm_send_action = Mock()
    monkeypatch.setattr(original, "x_graph_to_bed", lambda *_: 5)
    monkeypatch.setattr(original, "y_graph_to_bed", lambda *_: 5)
    touch = SimpleNamespace(x=5, y=5)
    _update(screen, panel, excluded_objects=["A"])
    original.event_cb(original, touch)
    screen._confirm_send_action.assert_not_called()
    assert panel.object_list.get_children() == [panel.buttons["B"]]
    _update(screen, panel, excluded_objects=[])
    assert panel.labels["map"] is original
    assert len(panel.object_list.get_children()) == 2
    original.event_cb(original, touch)
    screen._confirm_send_action.assert_called_once()
