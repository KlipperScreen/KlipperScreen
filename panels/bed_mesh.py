import contextlib
import logging

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from ks_includes.KlippyGcodes import KlippyGcodes
from ks_includes.KlippyGtk import find_widget
from ks_includes.screen_panel import ScreenPanel
from ks_includes.widgets.bedmap import BedMap


class Panel(ScreenPanel):
    defer_save_config_prompt = True

    def __init__(self, screen, title):
        title = title or _("Bed Mesh")
        super().__init__(screen, title)
        self.show_create = False
        self.active_mesh = None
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
        self.buttons["calib"].connect("notify::sensitive", self.update_calibrate_label)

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

    def update_graph(self, widget=None, profile=None):
        if self.ks_printer_cfg is not None:
            invert_x = self._config.get_config()["main"].getboolean("invert_x", False)
            invert_y = self._config.get_config()["main"].getboolean("invert_y", False)
            self.labels["map"].set_inversion(x=invert_x, y=invert_y)
            rotation = self.ks_printer_cfg.getint("screw_rotation", 0)
            if rotation not in (0, 90, 180, 270):
                rotation = 0
            self.labels["map"].set_rotation(rotation)
            logging.info(f"Inversion X: {invert_x} Y: {invert_y} Rotation: {rotation}")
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
        if action != "notify_status_update":
            return
        if "bed_mesh" in data:
            if "profile_name" in data["bed_mesh"]:
                self.activate_mesh(data["bed_mesh"]["profile_name"])
            self.load_meshes()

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
        widget.set_sensitive(False)
        self._screen.show_popup_message(_("Calibrating"), level=1)
        if self._printer.get_stat("toolhead", "homed_axes") != "xyz":
            self._screen._ws.api.gcode_script("G28")
        if "Z_TILT_ADJUST" in self._printer.available_commands and not bool(
            self._printer.get_stat("z_tilt", "applied")
        ):
            self._screen._ws.api.gcode_script("Z_TILT_ADJUST")
        if "QUAD_GANTRY_LEVEL" in self._printer.available_commands and not bool(
            self._printer.get_stat("quad_gantry_level", "applied")
        ):
            self._screen._ws.api.gcode_script("QUAD_GANTRY_LEVEL")
        self._screen._send_action(widget, "printer.gcode.script", {"script": "BED_MESH_CALIBRATE"})

    @staticmethod
    def update_calibrate_label(button, *args):
        # Gtk.Button.set_label() would rebuild the content and lose the spinner
        text = _("Calibrate") if button.get_sensitive() else _("Calibrating")
        find_widget(button, Gtk.Label).set_text(" " + text)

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
