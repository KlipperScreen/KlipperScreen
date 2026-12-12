import contextlib
import logging
import math
import re

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from ks_includes.KlippyGcodes import KlippyGcodes
from ks_includes.screen_panel import ScreenPanel
from ks_includes.widgets.bedmap import BedMap

# Two Klipper message formats: current builds report bed coordinates with
# "probe: at X,Y bed will contact at z=Z"; Klipper <= v0.13 reports gcode
# coordinates with "probe at X,Y is z=Z" (converted below).  The "// " prefix
# is optional because Moonraker may forward it verbatim.
_PROBE_AT_RE = re.compile(
    r"^(?:\s*//\s*)?probe: at (-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"
    r" bed will contact at z=(-?\d+(?:\.\d+)?)"
)
_PROBE_LEGACY_RE = re.compile(
    r"^(?:\s*//\s*)?probe at (-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"
    r" is z=(-?\d+(?:\.\d+)?)"
)
# Points farther than this from a grid position are not mesh points (strays
# like Z_TILT_ADJUST/QUAD_GANTRY_LEVEL or zero-reference probes).
_PROBE_POS_TOL = 0.01


def _has_probe_matrix(matrix):
    # Klipper populates the matrix only at the end of calibration (an unloaded
    # mesh is [[]]), so a non-empty matrix means the mesh is complete.  This is
    # a backup signal; the BED_MESH_CALIBRATE response is authoritative.
    return bool(matrix) and any(matrix)


class Panel(ScreenPanel):
    defer_save_config_prompt = True

    def __init__(self, screen, title):
        title = title or _("Bed Mesh")
        super().__init__(screen, title)
        self.show_create = False
        self.active_mesh = None
        self.calibrating = False
        self._probe_offsets = (0.0, 0.0, 0.0)
        self._live_grid = None
        self._partial_mesh = None
        self.profile_group = None
        section = self._printer.get_config_section("bed_mesh")
        self.mesh_radius = section["mesh_radius"] if "mesh_radius" in section else None
        self.profiles = {}
        self.pending_removals = set()
        self.buttons = {
            "add": self._gtk.Button(
                "increase", " " + _("Add profile"), "color1", self.bts, Gtk.PositionType.LEFT, 1
            ),
            "calib": self._gtk.Button(
                "refresh", " " + _("Calibrate"), "color3", self.bts, Gtk.PositionType.LEFT, 1
            ),
            "clear": self._gtk.Button(
                "cancel", " " + _("Clear"), "color2", self.bts, Gtk.PositionType.LEFT, 1
            ),
        }
        self.buttons["add"].connect("clicked", self.show_create_profile)
        self.buttons["clear"].connect("clicked", self.send_clear_mesh)
        self.buttons["calib"].connect("clicked", self.calibrate_mesh)

        topbar = Gtk.Box(spacing=5, hexpand=True, vexpand=False)
        topbar.add(self.buttons["add"])
        topbar.add(self.buttons["clear"])
        topbar.add(self.buttons["calib"])

        # Create a grid for all profiles
        self.labels["profiles"] = Gtk.Grid(valign=Gtk.Align.CENTER)

        self.scroll = self._gtk.ScrolledWindow()
        self.scroll.add(self.labels["profiles"])

        none = self._make_radio(f"<big><b>{_('None')}</b></big>", group=None)
        none.set_active(True)
        none.connect("toggled", self.on_profile_toggled, None)
        none_row = Gtk.Box(spacing=5)
        none_row.get_style_context().add_class("frame-item")
        none_row.get_style_context().add_class("no-border")
        none_row.pack_start(none, True, True, 0)
        self.profiles[""] = {
            "name": none,
            "button_box": None,
            "row": none_row,
            "save": None,
            "delete": None,
        }
        self.profile_group = none
        self.labels["profiles"].attach(none_row, 0, 0, 1, 1)

        self.load_meshes()

        grid = Gtk.Grid(column_homogeneous=True)
        grid.attach(topbar, 0, 0, 2, 1)
        self.labels["map"] = BedMap(self._gtk.font_size, self.active_mesh)
        if self._screen.vertical_mode:
            grid.attach(self.labels["map"], 0, 2, 2, 1)
            grid.attach(self.scroll, 0, 3, 2, 1)
            self.labels["map"].set_size_request(
                self._gtk.content_width - 30, self._gtk.content_height * 0.4
            )
        else:
            grid.attach(self.labels["map"], 0, 2, 1, 1)
            grid.attach(self.scroll, 1, 2, 1, 1)
        self.labels["main_grid"] = grid
        self.content.add(self.labels["main_grid"])

    def activate(self):
        with contextlib.suppress(KeyError):
            self.activate_mesh(self._printer.get_stat("bed_mesh", "profile_name"))
        self.load_meshes()
        GLib.idle_add(self._scroll_to_active)

    def _scroll_to_active(self):
        if self.active_mesh in self.profiles:
            adjustment = self.scroll.get_vadjustment()
            row_top = self.profiles[self.active_mesh]["row"].get_allocation().y
            adjustment.set_value(min(row_top, adjustment.get_upper() - adjustment.get_page_size()))
        return False

    def activate_mesh(self, profile):
        if not profile:
            logging.info("Clearing active profile")
            self._clear_profile()
            return
        if self.active_mesh is not None:
            self.profiles[self.active_mesh]["row"].get_style_context().remove_class("button_active")
        if profile not in self.profiles:
            self.add_profile(profile)

        if self.active_mesh != profile:
            logging.info(f"Active {self.active_mesh} changing to {profile}")
        self.active_mesh = profile
        self.profiles[profile]["name"].set_active(True)
        self.profiles[profile]["row"].get_style_context().add_class("button_active")
        self.update_graph(profile=profile)
        self.buttons["clear"].set_sensitive(True)
        for widgets in self.profiles.values():
            if widgets["save"] is not None:
                widgets["save"].set_sensitive(True)

    def on_profile_toggled(self, widget, profile):
        if widget.get_active() and profile != self.active_mesh:
            if not profile:
                self.send_clear_mesh(widget)
            else:
                self.send_load_mesh(widget, profile)

    def retrieve_bm(self, profile):
        if profile is None:
            return None
        if profile == self.active_mesh:
            return self._printer.get_stat("bed_mesh")
        else:
            return self._printer.get_config_section(f"bed_mesh {profile}")

    def _set_map_transform(self):
        if self.ks_printer_cfg is not None:
            invert_x = self._config.get_config()["main"].getboolean("invert_x", False)
            invert_y = self._config.get_config()["main"].getboolean("invert_y", False)
            self.labels["map"].set_inversion(x=invert_x, y=invert_y)
            rotation = self.ks_printer_cfg.getint("screw_rotation", 0)
            if rotation not in (0, 90, 180, 270):
                rotation = 0
            self.labels["map"].set_rotation(rotation)
            logging.info(f"Inversion X: {invert_x} Y: {invert_y} Rotation: {rotation}")

    def update_graph(self, widget=None, profile=None):
        self._set_map_transform()
        self.labels["map"].update_bm(self.retrieve_bm(profile), self.mesh_radius)
        self.labels["map"].queue_draw()

    def _make_radio(self, label, group=None):
        name = Gtk.RadioButton(group=group, label=label)
        name.set_can_focus(True)
        name_label = name.get_children()[0]
        name_label.set_use_markup(True)
        name_label.set_line_wrap(True)
        name_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        name_label.set_halign(Gtk.Align.START)
        name.set_hexpand(True)
        name.set_vexpand(False)
        return name

    def add_profile(self, profile):
        logging.debug(f"Adding Profile: {profile}")
        if self.profile_group is None:
            self.profile_group = Gtk.RadioButton(group=None, label="")
        name = self._make_radio(f"<big><b>{profile}</b></big>", group=self.profile_group)
        name.connect("toggled", self.on_profile_toggled, profile)

        buttons = {
            "save": self._gtk.Button("sd", None, "color4", self.bts),
            "delete": self._gtk.Button("delete", None, "color2", self.bts),
        }
        buttons["save"].connect("clicked", self.send_save_mesh, profile)
        buttons["save"].set_sensitive(self.active_mesh is not None)
        buttons["delete"].connect("clicked", self.send_remove_mesh, profile)

        for b in buttons.values():
            b.set_hexpand(False)
            b.set_vexpand(False)
            b.set_halign(Gtk.Align.END)

        button_box = Gtk.Box()
        if profile != "default":
            button_box.add(buttons["save"])
        button_box.add(buttons["delete"])

        box = Gtk.Box(spacing=5)
        box.get_style_context().add_class("frame-item")
        box.get_style_context().add_class("no-border")
        box.pack_start(name, True, True, 0)
        box.pack_start(button_box, False, False, 0)

        self.profiles[profile] = {
            "name": name,
            "button_box": button_box,
            "row": box,
            "save": buttons["save"],
            "delete": buttons["delete"],
        }

        pos = self._get_position(profile)
        self.labels["profiles"].insert_row(pos)
        self.labels["profiles"].attach(self.profiles[profile]["row"], 0, pos, 1, 1)
        self.labels["profiles"].show_all()

    def back(self):
        if self.show_create is True:
            self.remove_create()
            return True
        return False

    def load_meshes(self):
        bm_profiles = self._printer.get_stat("bed_mesh", "profiles")
        self.pending_removals = {p for p in self.pending_removals if p in bm_profiles}
        for prof in bm_profiles:
            if prof not in self.profiles and prof not in self.pending_removals:
                self.add_profile(prof)
        # Klipper keeps a deleted profile's mesh loaded, so its row stays until another
        # mesh is loaded or the mesh is cleared, matching Mainsail and Fluidd.
        for prof in list(self.profiles):
            if not prof or prof == self.active_mesh:
                continue
            if prof not in bm_profiles or prof in self.pending_removals:
                self.remove_profile(prof)
        for prof, widgets in self.profiles.items():
            if widgets["delete"] is not None:
                widgets["delete"].set_sensitive(
                    prof in bm_profiles and prof not in self.pending_removals
                )

    def process_update(self, action, data):
        if action == "notify_gcode_response":
            self._handle_probe_response(data)
            return
        if action != "notify_status_update":
            return
        if "bed_mesh" in data:
            if self.calibrating and (
                _has_probe_matrix(data["bed_mesh"].get("probed_matrix"))
                or _has_probe_matrix(data["bed_mesh"].get("mesh_matrix"))
            ):
                self._end_calibration()
            if "profile_name" in data["bed_mesh"]:
                self.activate_mesh(data["bed_mesh"]["profile_name"])
            self.load_meshes()

    def _handle_probe_response(self, data):
        if not self.calibrating or self._live_grid is None:
            return
        # Z_TILT_ADJUST/QUAD_GANTRY_LEVEL probe points are not part of the
        # mesh; _probe_to_cell() rejects them and the final mesh replaces any
        # leftovers.
        match = _PROBE_AT_RE.match(data)
        if match is not None:
            x, y, z = (float(group) for group in match.groups())
        else:
            match = _PROBE_LEGACY_RE.match(data)
            if match is None:
                return
            x, y, z = (float(group) for group in match.groups())
            # Klipper <= v0.13 reports gcode positions; convert them to bed
            # coordinates so the cells line up with the final mesh.
            offset_x, offset_y, offset_z = self._probe_offsets
            x += offset_x
            y += offset_y
            z -= offset_z
        cell = self._probe_to_cell(x, y)
        if cell is None:
            return
        # Repeated samples and tolerance retries land on the same cell, so the
        # latest measurement wins.
        self._partial_mesh[cell[0]][cell[1]] = z
        self._show_partial_mesh()

    def _probe_to_cell(self, x, y):
        """Map a bed coordinate to its (row, column) in the partial mesh.

        Rows ascending-y, columns ascending-x (Klipper's probed_matrix
        orientation).  Returns None for points outside the grid, too far from a
        grid position to be a mesh point, or outside the circle on a round bed.
        """
        grid = self._live_grid
        col = round((x - grid["min_x"]) / grid["x_dist"])
        row = round((y - grid["min_y"]) / grid["y_dist"])
        if not 0 <= row < grid["y_count"] or not 0 <= col < grid["x_count"]:
            return None
        # Reject points not sitting on the grid: a stray probe between two grid
        # points would otherwise be rounded into that cell.
        grid_x = grid["min_x"] + col * grid["x_dist"]
        grid_y = grid["min_y"] + row * grid["y_dist"]
        if abs(x - grid_x) > _PROBE_POS_TOL or abs(y - grid_y) > _PROBE_POS_TOL:
            return None
        if grid["radius"] is not None:
            origin_x, origin_y = grid["origin"]
            # +0.01: positions are rounded to 0.001mm, so an edge point can
            # compute just outside the circle.
            if math.hypot(x - origin_x, y - origin_y) > grid["radius"] + 0.01:
                return None
        return row, col

    def _show_partial_mesh(self):
        # update_bm() consumes the inversion flags, so re-apply the transform
        # before every update (same as update_graph()) to keep repeats consistent.
        self._set_map_transform()
        self.labels["map"].update_bm(
            {
                "probed_matrix": self._partial_mesh,
                "mesh_min": (self._live_grid["min_x"], self._live_grid["min_y"]),
                "mesh_max": (self._live_grid["max_x"], self._live_grid["max_y"]),
            },
            self.mesh_radius,
        )
        self.labels["map"].queue_draw()

    def _get_probe_offsets(self):
        """Probe x/y/z offsets used to convert legacy probe positions.

        Klipper exposes them only through the probe device's config section;
        only one probe device can exist, so this is just a fallback chain.
        """
        for section in ("probe", "bltouch", "probe_eddy_current"):
            config = self._printer.get_config_section(section)
            if config:
                return tuple(
                    float(config.get(key, 0.0)) for key in ("x_offset", "y_offset", "z_offset")
                )
        return (0.0, 0.0, 0.0)

    def remove_create(self):
        if self.show_create is False:
            return

        self._screen.remove_keyboard()
        for child in self.content.get_children():
            self.content.remove(child)

        self.show_create = False
        self.content.add(self.labels["main_grid"])
        self.content.show()

    def remove_profile(self, profile):
        if profile not in self.profiles:
            return

        pos = self._get_position(profile)
        self.labels["profiles"].remove_row(pos)
        del self.profiles[profile]
        # Clearing must happen after the delete, so _clear_profile() has to
        # tolerate self.active_mesh pointing at the just-removed profile.
        if profile == self.active_mesh or not self.profiles:
            self._clear_profile()

    def _clear_profile(self):
        if self.active_mesh is not None and self.active_mesh in self.profiles:
            self.profiles[self.active_mesh]["row"].get_style_context().remove_class("button_active")
        self.active_mesh = None
        self.profiles[""]["name"].set_active(True)
        self.update_graph()
        self.buttons["clear"].set_sensitive(False)
        for widgets in self.profiles.values():
            if widgets["save"] is not None:
                widgets["save"].set_sensitive(False)
        self.remove_create()

    def _get_position(self, profile):
        if profile == "":
            return 0
        real = [p for p in self.profiles if p]
        ordered = sorted(real)
        # "default" is always listed first (before the other sorted profiles)
        if "default" in ordered:
            ordered = ["default"] + [p for p in ordered if p != "default"]
        return ordered.index(profile) + 1

    def show_create_profile(self, widget):

        for child in self.content.get_children():
            self.content.remove(child)

        if "create_profile" not in self.labels:
            pl = Gtk.Label(label=_("Profile Name:"), hexpand=False)
            self.labels["profile_name"] = Gtk.Entry(hexpand=True, text="")
            self.labels["profile_name"].connect("activate", self.create_profile)
            self.labels["profile_name"].connect("touch-event", self._screen.show_keyboard)
            self.labels["profile_name"].connect("button-press-event", self._screen.show_keyboard)

            save = self._gtk.Button("complete", _("Save"), "color3")
            save.set_hexpand(False)
            save.connect("clicked", self.create_profile)

            box = Gtk.Box()
            box.pack_start(self.labels["profile_name"], True, True, 5)
            box.pack_start(save, False, False, 5)

            self.labels["create_profile"] = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=5,
                valign=Gtk.Align.CENTER,
                hexpand=True,
                vexpand=True,
            )
            self.labels["create_profile"].pack_start(pl, True, True, 5)
            self.labels["create_profile"].pack_start(box, True, True, 5)

        self.content.add(self.labels["create_profile"])
        self.labels["create_profile"].show_all()
        self.labels["profile_name"].grab_focus_without_selecting()
        self.show_create = True

    def create_profile(self, widget):
        name = self.labels["profile_name"].get_text()
        self.pending_removals.discard(name)
        if self.active_mesh is None:
            self.calibrate_mesh(widget)

        self._screen._send_action(
            widget, "printer.gcode.script", {"script": f"BED_MESH_PROFILE SAVE={name}"}
        )
        self.remove_create()

    def calibrate_mesh(self, widget):
        # Sent all at once (Klipper queues them in order); each response
        # advances the placeholder to the stage running next.
        steps = []
        if self._printer.get_stat("toolhead", "homed_axes") != "xyz":
            steps.append(("G28", _("Homing")))
        if "Z_TILT_ADJUST" in self._printer.available_commands and not bool(
            self._printer.get_stat("z_tilt", "applied")
        ):
            steps.append(("Z_TILT_ADJUST", _("Leveling")))
        if "QUAD_GANTRY_LEVEL" in self._printer.available_commands and not bool(
            self._printer.get_stat("quad_gantry_level", "applied")
        ):
            steps.append(("QUAD_GANTRY_LEVEL", _("Leveling")))
        steps.append(("BED_MESH_CALIBRATE", _("Calibrating")))
        self._start_calibration(steps[0][1])
        widget.set_sensitive(False)
        for index in range(len(steps) - 1):
            # widget=None keeps the button busy until BED_MESH_CALIBRATE ends.
            next_stage = steps[index + 1][1]
            self._screen._send_action(
                None,
                "printer.gcode.script",
                {"script": steps[index][0]},
                response_callback=lambda result, stage=next_stage: self._advance_stage(stage),
            )
        self._screen._send_action(
            widget,
            "printer.gcode.script",
            {"script": "BED_MESH_CALIBRATE"},
            response_callback=self._calibration_response,
        )

    def _start_calibration(self, stage):
        self.calibrating = True
        self._probe_offsets = self._get_probe_offsets()
        # Rebuild from scratch; a previous run's cells must not be reused.
        self._live_grid = self._build_live_grid()
        if self._live_grid is None:
            self._partial_mesh = None
        else:
            self._partial_mesh = [
                [None] * self._live_grid["x_count"] for _ in range(self._live_grid["y_count"])
            ]
        # Placeholder names the stage about to run until the first probe point
        # replaces it with the partial mesh.
        self.labels["map"].calibrating = stage
        self.labels["map"].update_bm(None)
        self._set_map_transform()
        self.labels["map"].queue_draw()

    def _advance_stage(self, stage):
        # Responses arriving after the calibration ended are stale.
        if not self.calibrating:
            return
        self.labels["map"].calibrating = stage
        self.labels["map"].queue_draw()

    def _calibration_response(self, result):
        # An "error" key means the script failed and no mesh status will arrive.
        self._end_calibration(failed=isinstance(result, dict) and "error" in result)

    def _end_calibration(self, failed=False):
        if not self.calibrating:
            return
        self.calibrating = False
        self._live_grid = None
        self._partial_mesh = None
        self.labels["map"].calibrating = None
        if failed:
            # On failure nothing replaces the partial mesh; on success the final
            # mesh status arrives via process_update().
            self.labels["map"].update_bm(None)
            self.labels["map"].queue_draw()

    def _build_live_grid(self):
        """Grid geometry of BED_MESH_CALIBRATE, derived from the bed_mesh config.

        Mirrors Klipper's _init_mesh_config()/generate_points(): mesh_radius
        (with mesh_origin) beats mesh_min/mesh_max; counts come from probe_count
        or round_probe_count; spacings are floored to 0.01mm.  Round beds probe
        only the grid points inside the circle; the rest stay None.

        Returns None for a missing/degenerate config.  These are the statically
        configured bounds; adaptive meshing or runtime BED_MESH_CALIBRATE params
        can shift the effective probing area (known limitation).
        """
        section = self._printer.get_config_section("bed_mesh")
        if not section:
            return None
        try:
            if "mesh_radius" in section:
                # round bed
                radius = math.floor(float(section["mesh_radius"]) * 10) / 10
                if radius <= 0:
                    return None
                count = int(section.get("round_probe_count", 5))
                if count < 3 or count % 2 == 0:
                    return None
                origin = (
                    tuple(self._csv_to_array(section["mesh_origin"]))
                    if "mesh_origin" in section
                    else (0.0, 0.0)
                )
                if len(origin) != 2:
                    return None
                spacing = math.floor(2 * radius / (count - 1) * 100) / 100
                if spacing < 1:
                    return None
                new_r = (count // 2) * spacing
                return {
                    "x_count": count,
                    "y_count": count,
                    # Outermost axis points sit on the circle edge (always
                    # probed), so this matches the bounds the final mesh reports.
                    "min_x": origin[0] - new_r,
                    "min_y": origin[1] - new_r,
                    "max_x": origin[0] + new_r,
                    "max_y": origin[1] + new_r,
                    "x_dist": spacing,
                    "y_dist": spacing,
                    "radius": radius,
                    "origin": origin,
                }
            # rectangular bed
            x_count, y_count = self._parse_probe_count(section.get("probe_count", 3))
            if x_count is None:
                return None
            mesh_min = self._csv_to_array(section["mesh_min"])
            mesh_max = self._csv_to_array(section["mesh_max"])
            if len(mesh_min) != 2 or len(mesh_max) != 2:
                return None
            min_x, min_y = mesh_min
            max_x, max_y = mesh_max
            if max_x <= min_x or max_y <= min_y:
                return None
            x_dist = math.floor((max_x - min_x) / (x_count - 1) * 100) / 100
            y_dist = math.floor((max_y - min_y) / (y_count - 1) * 100) / 100
            if x_dist < 1 or y_dist < 1:
                return None
            return {
                "x_count": x_count,
                "y_count": y_count,
                "min_x": min_x,
                "min_y": min_y,
                # Spacings are floored, so this can be below the configured mesh_max.
                "max_x": min_x + x_dist * (x_count - 1),
                "max_y": min_y + y_dist * (y_count - 1),
                "x_dist": x_dist,
                "y_dist": y_dist,
                "radius": None,
                "origin": None,
            }
        except (KeyError, ValueError, IndexError, TypeError):
            return None

    @staticmethod
    def _parse_probe_count(value):
        # Klipper's parse_config_pair(): "3" -> (3, 3), "3,5" -> (3, 5);
        # anything else (or a count below 3) is a config error.
        try:
            parts = [int(part) for part in str(value).split(",")]
        except ValueError:
            return None, None
        if len(parts) == 1:
            parts *= 2
        if len(parts) != 2 or parts[0] < 3 or parts[1] < 3:
            return None, None
        return parts

    @staticmethod
    def _csv_to_array(string):
        return [float(i.strip()) for i in string.split(",")]

    def send_clear_mesh(self, widget):
        self._screen._send_action(widget, "printer.gcode.script", {"script": "BED_MESH_CLEAR"})

    def send_load_mesh(self, widget, profile):
        self._screen._send_action(
            widget, "printer.gcode.script", {"script": KlippyGcodes.bed_mesh_load(profile)}
        )

    def send_save_mesh(self, widget, profile):
        if self.active_mesh is None:
            return
        self._screen._confirm_send_action(
            widget,
            _("Overwrite %(target)s mesh profile with %(source)s?")
            % {
                "target": f"<b>{GLib.markup_escape_text(profile)}</b>",
                "source": f"<b>{GLib.markup_escape_text(self.active_mesh)}</b>",
            },
            "printer.gcode.script",
            {"script": KlippyGcodes.bed_mesh_save(profile)},
            on_confirm=lambda: self.pending_removals.discard(profile),
        )

    def send_remove_mesh(self, widget, profile):
        def on_confirm():
            self.pending_removals.add(profile)
            self.load_meshes()

        self._screen._confirm_send_action(
            widget,
            _("Delete mesh profile?") + "\n\n" + GLib.markup_escape_text(profile),
            "printer.gcode.script",
            {"script": KlippyGcodes.bed_mesh_remove(profile)},
            on_confirm=on_confirm,
        )
