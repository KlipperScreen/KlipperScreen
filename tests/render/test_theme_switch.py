"""Render -- theme option handling under real Wayland.

``ThemeManager.change_theme`` must rebuild ``style_options`` from base.conf +
the active theme's style.conf instead of merging into the previously applied
theme's options: a theme whose style.conf omits a key (e.g. ``printers``,
which has none) has to fall back to base.conf rather than keep whatever the
last theme defined.

The pristine base copy must also be *deep*: the nested ``graph_colors`` dicts
are mutated at runtime (the ``state`` counter cycled by
``KlippyGtk.get_temp_color``), and a shallow copy would leak those mutations
back into base.conf.

These drive the real ThemeManager through FakeScreen's delegates -- the same
path the preview harness uses.
"""

import json
import os

import pytest
from fakes.runtime import FakeScreen

pytestmark = pytest.mark.render

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _graph_colors(*relpath):
    with open(os.path.join(REPO_ROOT, "styles", *relpath)) as f:
        return json.load(f)["graph_colors"]


BASE_COLORS = _graph_colors("base.conf")
COLORIZED_COLORS = _graph_colors("colorized", "style.conf")


def test_theme_switch_falls_back_to_base_not_previous_theme():
    screen = FakeScreen(width=800, height=480)
    screen.load_base_styles()
    screen.change_theme("colorized")
    assert screen.gtk.color_list == COLORIZED_COLORS

    # styles/printers has no style.conf: graph colors must fall back to
    # base.conf, not keep the colorized ones.
    screen.change_theme("printers")
    assert screen.gtk.color_list == BASE_COLORS


def test_runtime_mutations_do_not_pollute_base_options():
    screen = FakeScreen(width=800, height=480)
    screen.load_base_styles()
    screen.change_theme("material-dark")

    # get_temp_color() increments the per-device state counter on the live
    # color_list dicts; it must not leak into the pristine base copy.
    screen.gtk.color_list["extruder"]["state"] = 7
    assert screen.theme_manager.base_style_options["graph_colors"]["extruder"]["state"] == 0

    screen.change_theme("printers")
    assert screen.theme_manager.base_style_options["graph_colors"]["extruder"]["state"] == 0
    assert screen.gtk.color_list["extruder"]["state"] == 0
