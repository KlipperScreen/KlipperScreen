#!/usr/bin/python

import argparse
import ast
import gc
import json
import logging
import os
import pathlib
import subprocess
import sys
import traceback  # noqa
from dataclasses import dataclass

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from datetime import datetime
from importlib import import_module
from signal import SIGTERM

from gi.repository import Gdk, GLib, Gtk, Pango
from jinja2 import Environment

from ks_includes import functions
from ks_includes.config import KlipperScreenConfig
from ks_includes.files import KlippyFiles
from ks_includes.KlippyGtk import KlippyGtk
from ks_includes.KlippyUDS import KlippyUDS
from ks_includes.KlippyWebsocket import KlippyWebsocket
from ks_includes.notification_handler import NotificationHandler
from ks_includes.printer import Printer
from ks_includes.spoolman_api import SpoolmanAPI
from ks_includes.widgets.keyboard import Keyboard
from ks_includes.widgets.lockscreen import LockScreen
from ks_includes.widgets.prompts import Prompt
from ks_includes.widgets.screensaver import ScreenSaver
from panels.base_panel import BasePanel

logging.getLogger("urllib3").setLevel(logging.WARNING)

klipperscreendir = pathlib.Path(__file__).parent.resolve()


@dataclass
class AppState:
    printer_name: str = ""
    printer_is_local: bool = False
    connected: bool = False
    connecting: bool = False
    updating: bool = False
    initialized: bool = False
    reinit_count: int = 0
    klippy_retry_count: int = 0
    notification_log = []


class KlipperScreen(Gtk.ApplicationWindow):
    MAX_RETRIES = 4

    def __init__(self, args):
        try:
            super().__init__(title="KlipperScreen")
        except Exception as e:
            logging.exception(f"{e}\n\n{traceback.format_exc()}")
            raise RuntimeError from e
        self.state: AppState = AppState()
        self.panels = {}
        self.panels_reinit = []
        self._cur_panels = []

        self.server_info = None
        self.files = None
        self.printer = None
        self.printers = None
        self._ws = None

        self.keyboard = None
        self.keyboard_cache = {}
        self.wayland = False
        self.windowed = False

        self.blanking_time = 600
        self.check_dpms_timeout = None

        self.prompt = None
        self.dialogs = []
        self.confirm = None
        self.popup_message = None
        self.popup_timeout = None
        self.last_popup_time = datetime.now()
        self.last_error = ""
        self.inhibit_cookie = None

        configfile = os.path.normpath(os.path.expanduser(args.configfile))

        self._config = KlipperScreenConfig(configfile, self)
        self.env = Environment(extensions=["jinja2.ext.i18n"], autoescape=True)
        self.env.install_gettext_translations(self._config.get_lang())

        self.connect("key-press-event", self._key_press_event)
        self.connect("configure_event", self.update_size)
        display = Gdk.Display.get_default()
        self.display_number = os.environ.get("DISPLAY") or ":0"
        logging.debug(f"Display for xset: {self.display_number}")
        monitor_amount = Gdk.Display.get_n_monitors(display)
        if monitor_amount:
            for i in range(monitor_amount):
                m = display.get_monitor(i)
                logging.info(f"Screen {i}: {m.get_geometry().width}x{m.get_geometry().height}")
        else:
            logging.warning("WARNING: No monitors detected by Gdk")
        try:
            mon_n = int(args.monitor)
            if not (-1 < mon_n < monitor_amount):
                raise ValueError
        except ValueError:
            mon_n = 0
        logging.info(f"Monitors: {monitor_amount} using number: {mon_n}")
        monitor = display.get_monitor(mon_n)
        self.wayland = (
            display.get_name().startswith("wayland") or display.get_primary_monitor() is None
        )
        logging.info(f"Wayland: {self.wayland} Display name: {display.get_name()}")
        self.width = self._config.get_main_config().getint("width", None)
        self.height = self._config.get_main_config().getint("height", None)
        if "XDG_CURRENT_DESKTOP" in os.environ:
            logging.warning("Running inside a desktop environment is not recommended")
            if not self.width:
                self.width = max(int(monitor.get_geometry().width * 0.5), 480)
            if not self.height:
                self.height = max(int(monitor.get_geometry().height * 0.5), 320)
        if self.width or self.height:
            logging.info("Setting windowed mode")
            if mon_n > 0:
                logging.error("Monitor selection is only supported for fullscreen")
            self.set_resizable(True)
            self.windowed = True
        else:
            self.width = monitor.get_geometry().width
            self.height = monitor.get_geometry().height
            self.fullscreen_on_monitor(self.get_screen(), mon_n)
        self.set_default_size(self.width, self.height)
        self.aspect_ratio = self.width / self.height
        self.vertical_mode = self.aspect_ratio < 1.0
        logging.info(f"Screen resolution: {self.width}x{self.height}")
        self.theme = self._config.get_main_config().get("theme")
        self.show_cursor = self._config.get_main_config().getboolean("show_cursor", fallback=False)
        self.setup_gtk_settings()
        self.style_provider = Gtk.CssProvider()
        self.screensaver = ScreenSaver(self)
        self.lock_screen = LockScreen(self)
        self.gtk = KlippyGtk(self)
        self.base_css = ""
        self.load_base_styles()
        self.set_icon_from_file(os.path.join(klipperscreendir, "styles", "icon.svg"))
        self.base_panel = BasePanel(self)
        self.change_theme(self.theme)
        self.overlay = Gtk.Overlay()
        self.add(self.overlay)
        self.overlay.add_overlay(self.base_panel.main_grid)
        self.show_all()
        self.update_cursor(self.show_cursor)
        min_ver = (3, 8)
        if sys.version_info < min_ver:
            self.show_error_modal(
                "Error",
                _("The system doesn't meet the minimum requirement")
                + "\n"
                + _("Minimum:")
                + f" Python {min_ver[0]}.{min_ver[1]}"
                + "\n"
                + _("System:")
                + f" Python {sys.version_info.major}.{sys.version_info.minor}",
            )
            return
        if self._config.errors:
            self.show_error_modal("Invalid config file", self._config.get_errors())
            return
        self.base_panel.activate()
        self.use_dpms = self._config.get_main_config().getboolean("use_dpms", fallback=False)
        if not self.wayland:
            self.use_dpms &= functions.dpms_loaded
        self.set_dpms(self.use_dpms)
        autolock = self._config.get_main_config().getint("autolock_timeout", fallback=0)
        self.lock_screen.set_autolock_timeout(autolock)
        self.log_notification("KlipperScreen Started", 1)
        self._load_addons()
        self.initial_connection()
        if self._config.get_main_config().getboolean("start_locked", False):
            self.lock_screen.lock(None)
        self.set_screenblanking_timeout(self._config.get_main_config().get("screen_blanking"))

    def update_cursor(self, show: bool):
        self.show_cursor = show
        self.gtk.set_cursor(show, window=self.get_window())

    def state_execute(self, state, callback):
        self.screensaver.close()
        if "printer_select" in self._cur_panels:
            logging.debug(f"Connected printer changed {state}")
            return False
        if state in ("printing", "paused"):
            self.set_screenblanking_timeout(
                self._config.get_main_config().get("screen_blanking_printing")
            )
        else:
            self.set_screenblanking_timeout(self._config.get_main_config().get("screen_blanking"))
            for warning in self.printer.warnings:
                self.show_popup_message(f"Klipper:\n{warning['message']}", level=2)
        callback()
        return False

    def initial_connection(self):
        self.printers = self._config.get_printers()
        state_callbacks = {
            "disconnected": self.state_disconnected,
            "error": self.state_error,
            "paused": self.state_paused,
            "printing": self.state_printing,
            "ready": self.state_ready,
            "startup": self.state_startup,
            "shutdown": self.state_shutdown,
        }
        for printer in self.printers:
            printer["data"] = Printer(self.state_execute, state_callbacks)
        default_printer = self._config.get_main_config().get("default_printer")
        logging.debug(f"Default printer: {default_printer}")
        if [True for p in self.printers if default_printer in p]:
            self.connect_printer(default_printer)
        elif len(self.printers) == 1:
            pname = list(self.printers[0])[0]
            self.connect_printer(pname)
        else:
            self.base_panel.show_printer_select(True)
            self.show_printer_select()

    def close_connection(self):
        self._ws.close()
        self.printer.state = "disconnected"

    def connect_printer(self, name):
        self.state.printer_name = name
        if self._ws is not None and self._ws.connected:
            self.printer_initializing(_("Waiting connection closure"))
            self.close_connection()
            return
        self.printer_initializing(_("Initializing KlipperScreen"), True)
        gc.collect()
        self.state.connecting = True
        self.state.initialized = False
        ind = next(
            (self.printers.index(printer) for printer in self.printers if name == list(printer)[0]),
            0,
        )
        self.printer = self.printers[ind]["data"]
        moonraker_host = self.printers[ind][name]["moonraker_host"]
        is_uds = moonraker_host.startswith(("/", "~"))
        rest_host = "localhost" if is_uds else moonraker_host

        moonraker_port = self.printers[ind][name]["moonraker_port"]
        moonraker_path = self.printers[ind][name]["moonraker_path"]
        moonraker_ssl = self.printers[ind][name]["moonraker_ssl"]
        if moonraker_ssl is None:
            moonraker_ssl = int(moonraker_port) in {443, 7130}

        self.moonraker_endpoint = (
            f"{'https' if moonraker_ssl else 'http'}://{rest_host}:{moonraker_port}"
        )
        if moonraker_path:
            self.moonraker_endpoint += f"/{moonraker_path}"
        self.moonraker_api_key = self.printers[ind][name]["moonraker_api_key"]
        if self.moonraker_api_key == "False":
            self.moonraker_api_key = ""
        self._notification_handler = NotificationHandler(self)
        self.state.printer_is_local = is_uds or moonraker_host in ("localhost", "127.0.0.1")

        if is_uds:
            logging.info("Using Unix domain socket for %s", name)
            self._ws = KlippyUDS(
                {
                    "on_connect": self.socket_connected,
                    "on_message": self._socket_callback,
                    "on_close": self.socket_disconnected,
                    "on_error": self.socket_error,
                },
                moonraker_host,
                self.printers[ind][name]["moonraker_port"],
                self.printers[ind][name]["moonraker_path"],
            )
        else:
            self._ws = KlippyWebsocket(
                {
                    "on_connect": self.socket_connected,
                    "on_message": self._socket_callback,
                    "on_close": self.socket_disconnected,
                    "on_error": self.socket_error,
                },
                moonraker_host,
                self.printers[ind][name]["moonraker_port"],
                self.printers[ind][name]["moonraker_path"],
                self.printers[ind][name]["moonraker_ssl"],
            )
        self.spoolman_api = SpoolmanAPI(self._ws)
        if self.files is None:
            self.files = KlippyFiles(self)
        else:
            self.files.reinit()

        self.state.reinit_count = 0
        self.state.klippy_retry_count = 0
        self._init_printer(_("Connecting to %s") % self.state.printer_name)

    def ws_subscribe(self):
        requested_updates = {
            "objects": {
                "bed_mesh": ["profile_name", "mesh_max", "mesh_min", "probed_matrix", "profiles"],
                "configfile": ["config", "warnings", "save_config_pending"],
                "display_status": ["progress", "message"],
                "fan": ["speed"],
                "gcode_move": [
                    "extrude_factor",
                    "gcode_position",
                    "homing_origin",
                    "speed_factor",
                    "speed",
                ],
                "idle_timeout": ["state"],
                "pause_resume": ["is_paused"],
                "print_stats": [
                    "print_duration",
                    "total_duration",
                    "filament_used",
                    "filename",
                    "state",
                    "message",
                    "info",
                ],
                "toolhead": [
                    "homed_axes",
                    "estimated_print_time",
                    "print_time",
                    "position",
                    "extruder",
                    "max_accel",
                    "minimum_cruise_ratio",
                    "max_velocity",
                    "square_corner_velocity",
                ],
                "virtual_sdcard": ["file_position", "is_active", "progress"],
                "webhooks": ["state", "state_message"],
                "firmware_retraction": [
                    "retract_length",
                    "retract_speed",
                    "unretract_extra_length",
                    "unretract_speed",
                ],
                "motion_report": ["live_position", "live_velocity", "live_extruder_velocity"],
                "exclude_object": ["current_object", "objects", "excluded_objects"],
                "manual_probe": ["is_active"],
                "screws_tilt_adjust": ["results", "error", "max_deviation"],
            }
        }
        for extruder in self.printer.get_tools():
            requested_updates["objects"][extruder] = [
                "target",
                "temperature",
                "pressure_advance",
                "smooth_time",
                "power",
            ]
        for h in self.printer.get_heaters():
            requested_updates["objects"][h] = ["target", "temperature", "power"]
        for t in self.printer.get_temp_sensors():
            requested_updates["objects"][t] = ["temperature"]
        for t in self.printer.get_z_thermal_adjust():
            requested_updates["objects"][t] = ["temperature"]
        for f in self.printer.get_temp_fans():
            requested_updates["objects"][f] = ["target", "temperature"]
        for f in self.printer.get_fans():
            requested_updates["objects"][f] = ["speed"]
        for f in self.printer.get_filament_sensors():
            requested_updates["objects"][f] = ["enabled", "filament_detected"]
        for p in self.printer.get_pwm_tools() + self.printer.get_output_pins():
            requested_updates["objects"][p] = ["value"]
        for led in self.printer.get_leds():
            requested_updates["objects"][led] = ["color_data"]

        self._ws.api.object_subscription(requested_updates)

    @staticmethod
    def _load_panel(panel):
        logging.debug(f"Loading panel: {panel}")
        panel_path = os.path.join(os.path.dirname(__file__), "panels", f"{panel}.py")
        if not os.path.exists(panel_path):
            logging.error(f"Panel {panel} does not exist")
            raise FileNotFoundError(os.strerror(2), "\n" + panel_path)
        return import_module(f"panels.{panel}")

    def show_panel(self, panel, title=None, remove_all=False, panel_name=None, **kwargs):
        if panel_name is None:
            panel_name = panel
        if panel == "lock_screen":
            self.lock_screen.lock(None)
            return
        if self._cur_panels and panel_name == self._cur_panels[-1]:
            logging.error("Panel is already is in view")
            return
        try:
            if remove_all:
                self.panels_reinit = list(self.panels)
                if panel in self._cur_panels:
                    self._menu_go_back(home=True)
                else:
                    self._remove_all_panels()
                    for dialog in list(self.dialogs):
                        self.gtk.remove_dialog(dialog)
            else:
                self._remove_current_panel()
            if panel_name not in self.panels:
                try:
                    self.panels[panel_name] = self._load_panel(panel).Panel(self, title, **kwargs)
                except Exception as e:
                    self.show_error_modal(
                        f"Unable to load panel {panel}", f"{e}\n\n{traceback.format_exc()}"
                    )
                    return
            elif panel_name in self.panels_reinit:
                logging.info(f"Reinitializing panel {panel}")
                self.panels[panel_name].__init__(self, title, **kwargs)
                self.panels_reinit.remove(panel_name)
            self._cur_panels.append(panel_name)
            if "extra" in kwargs and hasattr(self.panels[panel], "set_extra"):
                self.panels[panel].set_extra(**kwargs)
            self.attach_panel(panel_name)
        except Exception as e:
            logging.exception(f"Error attaching panel:\n{e}\n\n{traceback.format_exc()}")
        if remove_all:
            self.set_titlebar_items(panel)

    def set_titlebar_items(self, panel):
        logging.debug("set_titlebar_items")
        if panel in {"main_menu", "job_status"}:
            self.base_panel.show_titlebar_items()
        elif panel in {"splash_screen", "printer_select"}:
            self.base_panel.clear_titlebar_items()

    def set_panel_title(self, title):
        self.base_panel.set_title(title)

    def attach_panel(self, panel):
        if panel in self.panels_reinit:
            # this happens when the first panel needs a reinit
            self.reload_panels()
            return
        self.base_panel.add_content(self.panels[panel])
        logging.debug(f"Current panel hierarchy: {' > '.join(self._cur_panels)}")
        while len(self.panels[panel].menu) > 1:
            self.panels[panel].unload_menu()
        if hasattr(self.panels[panel], "process_update") and self.printer:
            self.process_update("notify_status_update", self.printer.data)
        if hasattr(self.panels[panel], "activate"):
            self.panels[panel].activate()
        self.show_all()

    def log_notification(self, message, level=0):
        time = datetime.now().strftime("%H:%M:%S")
        log_entry = {"message": message, "level": level, "time": time}
        if len(self.state.notification_log) > 999:
            del self.state.notification_log[0]
        self.state.notification_log.append(log_entry)
        self.process_update("notify_log", log_entry)

    def notification_log_clear(self):
        self.state.notification_log.clear()
        self.base_panel.update_shortcut_icon(level=0)

    def show_popup_message(self, message, level=3, from_ws=False):
        if from_ws:
            if (datetime.now() - self.last_popup_time).seconds < 1:
                return
            self.last_popup_time = datetime.now()

        self.screensaver.close()
        if self.popup_message is not None:
            self.close_popup_message()

        self.log_notification(message, level)

        msg = Gtk.Button(label=f"{message}", hexpand=True, vexpand=True)
        for widget in msg.get_children():
            if isinstance(widget, Gtk.Label):
                widget.set_line_wrap(True)
                widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                widget.set_max_width_chars(40)
        msg.connect("clicked", self.close_popup_message)
        msg.get_style_context().add_class("message_popup")
        if level == 1:
            msg.get_style_context().add_class("message_popup_echo")
            logging.info(f"echo: {message}")
        elif level == 2:
            msg.get_style_context().add_class("message_popup_warning")
            logging.info(f"warning: {message}")
        else:
            msg.get_style_context().add_class("message_popup_error")
            logging.info(f"error: {message}")

        popup = Gtk.Popover(
            relative_to=self.base_panel.titlebar,
            halign=Gtk.Align.CENTER,
            width_request=int(self.width * 0.9),
        )
        popup.set_modal(False)
        popup.get_style_context().add_class("message_popup_popover")
        popup.add(msg)
        popup.popup()

        self.popup_message = popup
        self.popup_message.show_all()

        self.base_panel.update_shortcut_icon(level)

        if self._config.get_main_config().getboolean("autoclose_popups", True):
            if self.popup_timeout is not None:
                GLib.source_remove(self.popup_timeout)
                self.popup_timeout = None
            timeout = 300 if level == 2 else 10
            self.popup_timeout = GLib.timeout_add_seconds(timeout, self.close_popup_message)

        return False

    def close_popup_message(self, widget=None):
        if self.popup_message is None:
            return False
        self.popup_message.popdown()
        self.popup_message.destroy()
        if self.popup_timeout is not None:
            GLib.source_remove(self.popup_timeout)
            self.popup_timeout = None
        self.popup_message = None
        if widget is not None:
            self.base_panel.update_shortcut_icon(level=0)
        return False

    def show_error_modal(self, title_msg, description="", help_msg=None):
        logging.error(f"Showing error modal: {title_msg} {description}")

        title = Gtk.Label(
            wrap=True, wrap_mode=Pango.WrapMode.CHAR, hexpand=True, halign=Gtk.Align.START
        )
        title.set_markup(f"<b>{title_msg}</b>\n")
        version = Gtk.Label(label=f"{functions.get_software_version()}", halign=Gtk.Align.END)

        if not help_msg:
            help_msg = _("Provide KlipperScreen.log when asking for help.\n")
        message = Gtk.Label(
            label=f"{description}\n\n{help_msg}", wrap=True, wrap_mode=Pango.WrapMode.CHAR
        )
        scroll = self.gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(message)

        grid = Gtk.Grid()
        grid.attach(title, 0, 0, 1, 1)
        grid.attach(version, 1, 0, 1, 1)
        grid.attach(Gtk.Separator(), 0, 1, 2, 1)
        grid.attach(scroll, 0, 2, 2, 1)

        buttons = [{"name": _("Close"), "response": Gtk.ResponseType.CLOSE}]
        self.gtk.Dialog(_("Error"), buttons, grid, self.error_modal_response)

    @staticmethod
    def error_modal_response(dialog, response_id):
        os._exit(1)

    def restart_ks(self, *args):
        logging.debug(f"Restarting {sys.executable} {' '.join(sys.argv)}")
        os.execv(sys.executable, ["python"] + sys.argv)
        # noinspection PyUnreachableCode
        self._ws.send_method("machine.services.restart", {"service": "KlipperScreen"})  # Fallback

    def setup_gtk_settings(self):
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-theme-name", "Adwaita")
        settings.set_property("gtk-application-prefer-dark-theme", False)

    def load_base_styles(self):
        base_conf_path = os.path.join(klipperscreendir, "styles", "base.conf")
        with open(base_conf_path) as f:
            self.style_options = json.load(f)
        self.gtk.color_list = self.style_options["graph_colors"]
        base_css_path = os.path.join(klipperscreendir, "styles", "base.css")
        self.base_css = pathlib.Path(base_css_path).read_text()
        self.base_css = self.base_css.replace("KS_FONT_SIZE", f"{self.gtk.font_size}")
        self.base_css = self.customize_graph_colors(self.base_css)

        self.style_provider.load_from_data(self.base_css.encode())
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.style_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def load_custom_theme(self, theme_name):
        theme_dir = os.path.join(klipperscreendir, "styles", theme_name)
        theme_css_path = os.path.join(theme_dir, "style.css")
        theme_conf_path = os.path.join(theme_dir, "style.conf")

        theme_css = ""
        theme_options = {}

        if os.path.exists(theme_css_path):
            theme_css = pathlib.Path(theme_css_path).read_text()

        if os.path.exists(theme_conf_path):
            try:
                with open(theme_conf_path) as f:
                    theme_options = json.load(f)
            except Exception as e:
                logging.error(
                    f"Unable to parse custom template conf file:\n{e}\n\n{traceback.format_exc()}"
                )

        return theme_css, theme_options

    def customize_graph_colors(self, css_data):
        for category, category_data in self.style_options["graph_colors"].items():
            for i, color in enumerate(category_data["colors"], start=0):
                if category == "extruder":
                    class_name = (
                        f".graph_label_{category}{i}" if i > 0 else f".graph_label_{category}"
                    )
                elif category == "bed":
                    class_name = f".graph_label_heater_{category}"
                else:
                    class_name = f".graph_label_{category}_{i + 1}"
                css_data += f"\n{class_name} {{ border-left-color: #{color} }}"
        return css_data

    def update_style_provider(self, theme_css):
        css_data = self.customize_graph_colors(theme_css)
        css_data = self.base_css + css_data
        screen = Gdk.Screen.get_default()
        if self.style_provider:
            Gtk.StyleContext.remove_provider_for_screen(screen, self.style_provider)
        self.style_provider = Gtk.CssProvider()
        self.style_provider.load_from_data(css_data.encode())
        Gtk.StyleContext.add_provider_for_screen(
            screen, self.style_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def change_theme(self, theme_name=None):
        if not theme_name:
            theme_name = self._config.get_main_config().get("theme")
        self.gtk.update_themedir(theme_name)
        theme_css, theme_options = self.load_custom_theme(theme_name)
        self.style_options.update(theme_options)
        self.gtk.color_list = self.style_options["graph_colors"]
        self.update_style_provider(theme_css)
        self.reload_icon_theme()

    def reload_icon_theme(self):
        self.panels_reinit = list(self.panels)
        self.base_panel.reload_icons()

    def _go_to_submenu(self, widget, name):
        logging.info(f"#### Go to submenu {name}")
        # Find current menu item
        if "main_menu" in self._cur_panels:
            menu = "__main"
        elif "splash_screen" in self._cur_panels:
            menu = "__splashscreen"
        else:
            menu = "__print"

        logging.info(f"#### Menu {menu}")
        disname = self._config.get_menu_name(menu, name)
        menuitems = self._config.get_menu_items(menu, name)
        if len(menuitems) != 0:
            self.show_panel("menu", disname, panel_name=name, items=menuitems)
            logging.info(f"menu, {disname}, panel_name={name}, items={menuitems}")
        else:
            logging.info("No items in menu")

    def _remove_all_panels(self):
        logging.debug("Removing all panels")
        while len(self._cur_panels) > 0:
            self._remove_current_panel(prompt_save=False)
            del self._cur_panels[-1]
        self._cur_panels.clear()
        self.screensaver.close()
        gc.collect()

    def _remove_current_panel(self, prompt_save=True):
        if not self._cur_panels:
            return
        panel = self.panels[self._cur_panels[-1]]
        if prompt_save and panel.defer_save_config_prompt:
            self.prompt_save_config()
        if hasattr(panel, "deactivate"):
            panel.deactivate()
        self.base_panel.remove(panel.content)

    def _menu_go_back(self, widget=None, home=False, prompt_save=True):
        logging.info(f"#### Menu go {'home' if home else 'back'}")
        self.remove_keyboard()
        if len(self._cur_panels) <= 1:
            return
        deferred = False
        while len(self._cur_panels) > 1:
            deferred = deferred or self.panels[self._cur_panels[-1]].defer_save_config_prompt
            self._remove_current_panel(prompt_save=False)
            del self._cur_panels[-1]
            if not home:
                break
        if prompt_save and deferred:
            self.prompt_save_config()
        self.attach_panel(self._cur_panels[-1])

    def check_dpms_state(self):
        if not self.use_dpms or self.wayland:
            return False
        state = functions.get_DPMS_state()
        if state == functions.DPMS_State.Fail:
            self.show_popup_message(_("DPMS has failed and has been disabled"))
            self.set_dpms(False)
            return False
        elif state != functions.DPMS_State.On:
            if not self.screensaver.is_showing:
                self.screensaver.show()
        return True

    def wake_screen(self):
        if self.wayland:
            return
        # Wake the screen (it will go to standby as configured)
        if not self.use_dpms:
            logging.debug("DPMS is disabled cannot wake the screen")
            return
        if self._config.get_main_config().get("screen_blanking") != "off":
            logging.debug("Screen wake up")
        try:
            cmd = ["xset", "-display", self.display_number, "dpms", "force", "on"]
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as e:
            self.show_popup_message(f"Error: {e}")
            self.set_dpms(False)
            return

    def inhibit_idle(self):
        app = self.get_application()
        if app and self.inhibit_cookie is None:
            self.inhibit_cookie = app.inhibit(
                self, Gtk.ApplicationInhibitFlags.IDLE, "KlipperScreen"
            )
            logging.info(f"Idle inhibit acquired: {self.inhibit_cookie}")

    def uninhibit_idle(self):
        if self.inhibit_cookie is not None:
            app = self.get_application()
            if app:
                app.uninhibit(self.inhibit_cookie)
                self.inhibit_cookie = None
                logging.debug("Idle inhibit released")

    def set_dpms(self, use_dpms):
        if not use_dpms and not self.wayland:
            if self.check_dpms_timeout is not None:
                GLib.source_remove(self.check_dpms_timeout)
            self.check_dpms_timeout = None
            state = functions.get_DPMS_state()
            if state != functions.DPMS_State.Fail:
                try:
                    cmd = ["xset", "-display", self.display_number, "dpms", "0", "0", "0"]
                    subprocess.run(cmd, check=True)
                    cmd = ["xset", "-display", self.display_number, "-dpms"]
                    subprocess.run(cmd, check=True)
                except subprocess.CalledProcessError as e:
                    self.show_popup_message(
                        f"FAILED to turn DPMS off on {self.display_number}:\n {e}"
                    )
                    return
        elif use_dpms and self.wayland:
            if self.get_application() is not None:
                self.inhibit_idle()
            else:
                logging.debug("Warning too early call to set idle inhibit cookie")
                GLib.idle_add(self.inhibit_idle)
        self.use_dpms = use_dpms
        self._config.set("main", "use_dpms", use_dpms)
        self._config.save_user_config_options()
        if self.printer and self.printer.state in ("printing", "paused"):
            self.set_screenblanking_timeout(
                self._config.get_main_config().get("screen_blanking_printing")
            )
        else:
            self.set_screenblanking_timeout(self._config.get_main_config().get("screen_blanking"))

    def set_dpms_timeout(self):
        try:
            cmd = [
                "xset",
                "-display",
                self.display_number,
                "dpms",
                "0",
                f"{self.blanking_time}",
                "0",
            ]
            subprocess.run(cmd, check=True)
            logging.info(f"DPMS on {self.display_number} set to: {self.blanking_time}")
        except subprocess.CalledProcessError as e:
            self.show_popup_message(f"DPMS Error:\n {e}")
            self.set_dpms(False)
            return
        if self.blanking_time > 0 and self.check_dpms_timeout is None:
            self.check_dpms_timeout = GLib.timeout_add_seconds(1, self.check_dpms_state)
            return

    def set_autolock_timeout(self, time):
        self.lock_screen.set_autolock_timeout(time)

    def set_screensaver_wake_delay(self, time):
        self.screensaver.set_wake_delay(time)

    def set_screenblanking_printing_timeout(self, time):
        if self.printer and self.printer.state in ("printing", "paused"):
            self.set_screenblanking_timeout(time)

    def set_screenblanking_timeout(self, time):
        # disable screensaver we have our own
        if not self.wayland:
            cmd = ["xset", "-display", self.display_number, "s", "off"]
            subprocess.call(cmd)
            cmd = ["xset", "-display", self.display_number, "s", "noblank"]
            subprocess.call(cmd)
        if time == "off":
            self.blanking_time = 0
        else:
            try:
                self.blanking_time = abs(int(time))
            except Exception as exc:
                logging.exception(exc)
        if self.use_dpms and not self.wayland:
            self.set_dpms_timeout()
        else:
            self.screensaver.reset_timeout()
        logging.debug(f"Blanking timeout: {time}")

    def show_printer_select(self, widget=None):
        self.show_panel("printer_select", remove_all=True)

    def socket_error(self, status):
        self.last_error = f"{status}"

    def socket_connected(self):
        self.printer_initializing(_("Moonraker Connected"))
        self._ws.api.identify_client(functions.get_software_version(), self.moonraker_api_key)
        self.state.reinit_count = 0
        self.state.klippy_retry_count = 0
        self.last_error = ""
        self.state.connected = True
        self.state.connecting = False
        self.base_panel.set_ks_printer_cfg(self.state.printer_name)
        self._ws.api.query_server_info(self.init_moonraker_components)

    def socket_disconnected(self, status):
        logging.debug("### disconnected")
        self.server_info = None
        self.printer.state = "disconnected"
        go_to_splash = self.state.connected  # Go to splashscreen if it was connected
        self.state.connected = False
        self.reconnect(status, go_to_splash)

    def reconnect(self, status="", go_to_splash=False):
        self.state.initialized = False
        if "printer_select" in self._cur_panels:
            self.panels["printer_select"].disconnected_callback()
            self.state.connecting = False
            return

        message = _("Connecting to %s") % self.state.printer_name
        if self.last_error:
            message += "\n\n" + self.last_error
        if status:
            message += f"\n\n{status}"

        if self.state.reinit_count > self.MAX_RETRIES or "printer_select" in self._cur_panels:
            logging.info("Stopping Retries")
            self.state.connecting = False
            self.printer_initializing(message, go_to_splash)
            return

        message += "\n\n" + _("Retrying") + f" #{self.state.reinit_count}"
        self._init_printer(message, go_to_splash)

    def state_disconnected(self):
        logging.debug("### Going to disconnected")
        self.printer.stop_tempstore_updates()
        self.state.initialized = False
        self.state.reinit_count = 0
        self.state.klippy_retry_count = 0
        self._init_printer(_("Klipper has disconnected"), go_to_splash=True)

    def state_error(self):
        msg = _("Klipper has encountered an error.") + "\n"
        state = self.printer.get_stat("webhooks", "state_message")
        if "FIRMWARE_RESTART" in state:
            msg += _("A FIRMWARE_RESTART may fix the issue.") + "\n"
        elif "micro-controller" in state:
            msg += _("Please recompile and flash the micro-controller.") + "\n"
        self.printer_initializing(msg + "\n" + state, go_to_splash=True)
        self.state.initialized = False

    def state_paused(self):
        self.state_printing()
        if self._config.get_main_config().getboolean("auto_open_extrude", fallback=True):
            self.show_panel("extrude")

    def state_printing(self):
        self.base_panel.close_update_dialog(force=True)
        self.show_panel("job_status", remove_all=True)

    def state_ready(self, wait=True):
        # Do not return to main menu if completing a job, timeouts/user input will return
        if "job_status" in self._cur_panels and wait:
            return
        if not self.state.initialized:
            logging.debug("Printer not initialized yet")
            self.printer.state = "not ready"
            return
        self.files.refresh_files()
        self.show_panel("main_menu", remove_all=True, items=self._config.get_menu_items("__main"))
        self.check_active_commands()

    def state_startup(self):
        self.printer_initializing(_("Klipper is attempting to start"))

    def state_shutdown(self):
        self.printer.stop_tempstore_updates()
        msg = self.printer.get_stat("webhooks", "state_message")
        self.printer_initializing(_("Klipper has shutdown") + "\n\n" + msg, go_to_splash=True)

    def check_active_commands(self):
        if self.printer.get_stat("bed_screws", "is_active"):
            if "bed_level" not in self._cur_panels:
                self.show_panel("bed_level")
            return
        elif self.printer.get_stat("manual_probe", "is_active"):
            if "zcalibrate" not in self._cur_panels:
                self.show_panel("zcalibrate")
            return

    def update_shortcut(self, target):
        self.base_panel.update_shortcut(target)

    def change_language(self, widget, lang):
        self._config.install_language(lang)
        self.env.install_gettext_translations(self._config.get_lang())
        self._config._create_configurable_options(self)
        self._config.set("main", "language", lang)
        self._config.save_user_config_options()
        self.reload_panels()

    def reload_panels(self, *args):
        if "printer_select" in self._cur_panels:
            self.show_printer_select()
            return
        home = self._cur_panels[0]
        self.panels_reinit = list(self.panels)
        self._remove_all_panels()
        if home == "main_menu":
            self.show_panel(home, items=self._config.get_menu_items("__main"))
        else:
            self.show_panel(home)

    def _socket_callback(self, action, data):
        self._notification_handler.handle(action, data)

    def get_active_spool(self):
        self.spoolman_api.get_active_spool_id(lambda result: self.set_active_spool_details(result))

    def set_active_spool_details(self, spool_id=None):
        self.spoolman_api.get_spool_details(spool_id, lambda r: self._apply_spool_data(spool_id, r))

    def _apply_spool_data(self, spool_id, result):
        if result:
            self.printer.set_active_spool(spool_data=result)
        else:
            self.printer.set_active_spool(spool_data={"id": spool_id})
        self.process_update("notify_active_spool_set", {"spool_id": spool_id})

    def process_action(self, action):
        if action.startswith("prompt"):
            if action.startswith("prompt_begin"):
                if self.prompt is not None:
                    self.prompt.end()
                self.prompt = Prompt(self)
            if self.prompt is None:
                return
            self.prompt.decode(action)
        if action.startswith("ks_show"):
            self.parse_ks_action(action[8:].strip())

    def parse_ks_action(self, action):
        action = action.split(" ", 1)
        if len(action) == 2:
            panel, params = action
            key, value = params.split("=", 1)
            key = key.strip()
            value = value.strip()
            params = {key: ast.literal_eval(value)}
            if key == "panel_name":
                # panel_name is the key into self.panels; an arbitrary value
                # from a macro would grow it without bound. Reject it.
                logging.warning("Ignoring panel_name in ks_show action for panel '%s'", panel)
                return
            self.show_panel(panel, **params)
        else:
            self.show_panel(*action)

    def _load_addons(self):
        """Import each addons/<name> once at startup and call init(screen).

        process_update only reaches the panel on screen, so an add-on has
        nowhere else to run. Moonraker is deliberately not connected yet:
        this is where an add-on registers, before the first update arrives.

        Off unless enable_addons is set, since this runs code that did not
        come from this project. A broken one must never stop KlipperScreen
        starting, and must not fail quietly either -- this screen usually
        has no keyboard and nobody reads the log.
        """
        if not self._config.get_main_config().getboolean("enable_addons", False):
            return

        import importlib
        import types

        addon_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "addons")
        if not os.path.isdir(addon_dir):
            return

        # A private parent package rather than sys.path: addons/json.py becomes
        # ks_addons.json and cannot shadow the standard library. Giving it a
        # __path__ lets import_module take a single file or a package directory
        # alike, so relative imports inside a package work normally.
        parent = types.ModuleType("ks_addons")
        parent.__path__ = [addon_dir]
        sys.modules["ks_addons"] = parent

        names = sorted(
            {
                entry[:-3] if entry.endswith(".py") else entry
                for entry in os.listdir(addon_dir)
                if not entry.startswith("_")
                and (
                    entry.endswith(".py")
                    or os.path.isfile(os.path.join(addon_dir, entry, "__init__.py"))
                )
            }
        )
        loaded, failed = [], []
        for name in names:
            try:
                init = getattr(importlib.import_module(f"ks_addons.{name}"), "init", None)
                if callable(init):
                    init(self)
                # Recorded even without init(): it has still run.
                loaded.append(name)
                logging.info(f"Addon loaded: {name}")
            except Exception:
                failed.append(name)
                logging.exception(f"Failed to load addon {name}")
        if loaded:
            self.log_notification(
                ngettext("Add-on loaded", "Add-ons loaded", len(loaded)) + f": {', '.join(loaded)}",
                1,
            )
        if failed:
            # One popup for all: each call closes the last. It logs the
            # notification itself, so this is one call and not two.
            self.show_popup_message(
                ngettext("Add-on failed to load", "Add-ons failed to load", len(failed))
                + f": {', '.join(failed)}",
                3,
            )

    def process_update(self, *args):
        self.base_panel.process_update(*args)
        if (
            self.printer
            and self._cur_panels
            and hasattr(self.panels[self._cur_panels[-1]], "process_update")
        ):
            self.panels[self._cur_panels[-1]].process_update(*args)

    def confirm_save(self, widget):
        buttons = [
            {"name": _("Save"), "response": Gtk.ResponseType.OK, "style": "dialog-info"},
            {"name": _("Cancel"), "response": Gtk.ResponseType.CANCEL, "style": "dialog-error"},
        ]
        label = Gtk.Label(
            label=_("Save configuration?") + "\n\n" + _("Klipper will reboot"),
            hexpand=True,
            vexpand=True,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
        )
        grid = Gtk.Grid()
        grid.attach(label, 0, 3, 2, 1)
        offset = self.printer.get_stat("gcode_move", "homing_origin")
        zoffset = float(offset[2]) if offset else 0
        if zoffset != 0:
            sign = "+" if zoffset > 0 else "-"
            msg = f"Apply {sign}{abs(zoffset):.3f} offset?"
            zlabel = Gtk.Label(label=msg, hexpand=True, vexpand=True, wrap=True)
            zlabel.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            grid.attach(zlabel, 0, 1, 2, 1)
            if "Z_OFFSET_APPLY_PROBE" in self.printer.available_commands:
                apply_probe = self.gtk.Button(label=_("Save Z") + "\n" + "Probe", style="color1")
                apply_probe.set_vexpand(False)
                apply_probe.set_size_request(-1, self.gtk.dialog_buttons_height)
                apply_probe.connect("clicked", self.save, "Z_OFFSET_APPLY_PROBE")
                grid.attach(apply_probe, 0, 2, 1, 1)
            if "Z_OFFSET_APPLY_ENDSTOP" in self.printer.available_commands:
                apply_end = self.gtk.Button(label=_("Save Z") + "\n" + "Endstop", style="color2")
                apply_end.set_vexpand(False)
                apply_end.set_size_request(-1, self.gtk.dialog_buttons_height)
                apply_end.connect("clicked", self.save, "Z_OFFSET_APPLY_ENDSTOP")
                grid.attach(apply_end, 1, 2, 1, 1)
        if self.confirm is not None:
            self.gtk.remove_dialog(self.confirm)
        self.confirm = self.gtk.Dialog("KlipperScreen", buttons, grid, self.save)

    def save(self, dialog, response_id):
        self.gtk.remove_dialog(dialog)
        if response_id == Gtk.ResponseType.OK:
            self._ws.api.gcode_script("SAVE_CONFIG")
        if response_id == "Z_OFFSET_APPLY_PROBE":
            self._ws.api.gcode_script("Z_OFFSET_APPLY_PROBE")
            self._ws.api.gcode_script("SAVE_CONFIG")
        if response_id == "Z_OFFSET_APPLY_ENDSTOP":
            self._ws.api.gcode_script("Z_OFFSET_APPLY_ENDSTOP")
            self._ws.api.gcode_script("SAVE_CONFIG")

    def _confirm_send_action(self, widget, text, method, params=None, on_confirm=None):
        buttons = [
            {"name": _("Accept"), "response": Gtk.ResponseType.OK, "style": "dialog-info"},
            {"name": _("Cancel"), "response": Gtk.ResponseType.CANCEL, "style": "dialog-error"},
        ]

        try:
            j2_temp = self.env.from_string(text)
            text = j2_temp.render()
        except Exception as e:
            logging.debug(
                f"Error parsing jinja for confirm_send_action\n{e}\n\n{traceback.format_exc()}"
            )

        label = Gtk.Label(
            hexpand=True,
            vexpand=True,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
        )
        label.set_markup(text)

        if self.confirm is not None:
            self.gtk.remove_dialog(self.confirm)
        self.confirm = self.gtk.Dialog(
            "KlipperScreen",
            buttons,
            label,
            self._confirm_send_action_response,
            method,
            params,
            on_confirm,
        )

    def prompt_save_config(self):
        """Ask to save pending config changes, unless printing."""
        if not self.printer or not self.printer.save_config_pending:
            return
        if self.printer.state != "ready":
            return
        self._confirm_send_action(
            None,
            _("Save configuration?") + "\n\n" + _("Klipper will reboot"),
            "printer.gcode.script",
            {"script": "SAVE_CONFIG"},
        )

    def _confirm_send_action_response(self, dialog, response_id, method, params, on_confirm=None):
        self.gtk.remove_dialog(dialog)
        if response_id == Gtk.ResponseType.OK:
            self._send_action(None, method, params)
            if on_confirm is not None:
                on_confirm()

    def _send_action(self, widget, method, params):
        logging.info(f"{method}: {params}")
        if isinstance(widget, Gtk.Button):
            self.gtk.Button_busy(widget, True)
            self._ws.send_method(method, params, self.enable_widget, widget)
        else:
            self._ws.send_method(method, params)

    def enable_widget(self, *args):
        for x in args:
            if isinstance(x, Gtk.Button):
                GLib.timeout_add(150, self.gtk.Button_busy, x, False)

    def printer_initializing(self, msg, go_to_splash=False):
        if "splash_screen" not in self.panels or go_to_splash:
            self.show_panel("splash_screen", remove_all=True)
        self.panels["splash_screen"].update_text(msg)
        logging.info(msg.replace("\n\n", "\n"))
        self.log_notification(msg, 0)

    def search_power_devices(self, devices):
        found_devices = []
        if not devices or not self.state.connected or self.printer is None:
            return found_devices
        devices = [str(i.strip()) for i in devices.split(",")]
        power_devices = self.printer.get_power_devices()
        if power_devices:
            found_devices = [dev for dev in devices if dev in power_devices]
            logging.info(
                f"Found {found_devices}",
            )
        return found_devices

    def power_devices(self, widget=None, devices=None, on=False):
        if not self._ws:
            return
        devs = self.search_power_devices(devices)
        if on:
            self.log_notification(_("Powering on:") + f" {devices}")
            self._ws.api.power_device_on(devs)
        else:
            self.log_notification(_("Powering off:") + f" {devices}")
            self._ws.api.power_device_off(devs)

    def _init_printer(self, msg, go_to_splash=False):
        self.printer_initializing(msg, go_to_splash)
        self.state.connecting = True

        if self.state.reinit_count > self.MAX_RETRIES or "printer_select" in self._cur_panels:
            logging.info("Stopping Retries")
            return False
        first_try = self.state.reinit_count == 0
        self.state.reinit_count += 1
        if self._ws.connected and not self._ws.closing:
            action = self.init_klipper
            info = "reinitializing Klipper"
        else:
            action = self.connect_to_moonraker
            info = "connecting to Moonraker"

        if first_try:
            action()
        else:
            logging.info("Retry: waiting before %s", info)
            GLib.timeout_add_seconds(4, action)

    def connect_to_moonraker(self):
        if self._ws.closing:
            self.printer_initializing(_("Waiting for Moonraker connection to close"))
            return True
        self._ws.initial_connect()
        return False

    def init_moonraker_components(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            self.state.connecting = False
            self.printer_initializing(f"Error getting Moonraker server info: {error_msg}")
            return
        if not data or "result" not in data:
            self.state.connecting = False
            self.printer_initializing("Invalid response from Moonraker")
            return
        popup = ""
        level = 2
        self.server_info = data["result"]
        if self.server_info["warnings"]:
            popup += "\nMoonraker warnings:\n"
            for warning in self.server_info["warnings"]:
                warning = (
                    warning.replace("<br>", "")
                    .replace("<br/>", "\n")
                    .replace("</br>", "\n")
                    .replace(":", ":\n")
                )
                popup += f"{warning}\n"
        if self.server_info["failed_components"]:
            popup += "\nMoonraker failed components:\n"
            for failed in self.server_info["failed_components"]:
                popup += f"[{failed}]\n"
        if self.server_info["missing_klippy_requirements"]:
            popup += "\nMissing Klipper configuration:\n"
            for missing in self.server_info["missing_klippy_requirements"]:
                popup += f"[{missing}]\n"
                level = 3
        if popup:
            self.show_popup_message(popup, level)
        if "power" in self.server_info["components"]:
            self._ws.api.get_power_devices(self.set_power_devices)
        else:
            self.init_klipper()
        if "webcam" in self.server_info["components"]:
            self._ws.api.list_webcams(self.set_cameras)
        if "spoolman" in self.server_info["components"]:
            self.printer.enable_spoolman()

    def set_power_devices(self, data, method, params):
        if "error" in data:
            logging.error(
                f"Error getting power devices: {data['error'].get('message', 'Unknown error')}"
            )
        else:
            self.printer.configure_power_devices(data["result"])
            screen_on_devices = self._config.get_main_config().get("screen_on_devices", "")
            if screen_on_devices:
                self.power_devices(widget=None, devices=screen_on_devices, on=True)
        self.init_klipper()

    def set_cameras(self, data, method, params):
        self.printer.configure_cameras(data["result"]["webcams"])

    def set_printer_info(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            self._init_printer(f"Unable to get printer info from moonraker: {error_msg}")
            return
        printer_info = data["result"]
        self._ws.api.query_configfile(self.set_configfile, printer_info)

    def set_configfile(self, data, method, params, printer_info):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            self._init_printer(f"Error getting printer configuration: {error_msg}")
            return
        self.printer.reinit(printer_info, data["result"]["status"])
        self._ws.api.get_printer_objects(self.set_objects)

    def set_objects(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            self._init_printer(f"Error getting printer objects list: {error_msg}")
            return
        objects = data["result"]["objects"]
        self.printer.register_dynamic_sensors(objects)
        items = {item: None for item in objects}
        self._ws.api.query_objects(items, self.query_objects)

    def query_objects(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            self._init_printer(f"Error getting printer object data: {error_msg}")
            return
        self.printer.process_update(data["result"]["status"])
        self._finish_init()

    def set_commands(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            logging.error(f"Error getting available gcode commands: {error_msg}")
            return
        self.printer.available_commands = data["result"]

    def set_system_info(self, data, method, params):
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            logging.error(f"Error getting system info: {error_msg}")
            return
        self.printer.system_info = data["result"]["system_info"]

    def set_server_config(self, data, method, params):
        try:
            self.printer.tempstore_size = data["result"]["config"]["data_store"][
                "temperature_store_size"
            ]
            logging.info(f"Temperature store size: {self.printer.tempstore_size}")
        except KeyError:
            logging.error("Couldn't get the temperature store size")

    def init_klipper(self):
        if not self.server_info:
            self._ws.api.query_server_info(self.init_moonraker_components)
            return
        if self.server_info["klippy_connected"] is False:
            msg = _("Moonraker: connected") + "\n\n"
            msg += f"Klipper: {self.server_info['klippy_state']}" + "\n\n"
            self.printer_initializing(msg)
            self._ws.api.query_server_info(self._init_klipper_retry)
            return
        self.printer_initializing(_("Initializing Klipper Connection"))
        self._ws.api.get_printer_info(self.set_printer_info)

    def _init_klipper_retry(self, data, method, params):
        if not data.get("result", {}).get("klippy_connected", False):
            if self.state.klippy_retry_count > self.MAX_RETRIES:
                logging.info("Stopping Klipper init retries")
                self.printer_initializing(_("Klipper not responding after multiple attempts"))
                return
            self.state.klippy_retry_count += 1
            logging.debug(
                f"Klipper not connected, retry {self.state.klippy_retry_count}/{self.MAX_RETRIES}"
            )
            GLib.timeout_add_seconds(5, self.init_klipper)
            return
        self.server_info = data["result"]
        self.state.klippy_retry_count = 0
        self.printer_initializing(_("Initializing Klipper Connection"))
        self._ws.api.get_printer_info(self.set_printer_info)

    def _finish_init(self):
        self._ws.api.get_available_commands(self.set_commands)
        self._ws.api.get_system_info(self.set_system_info)
        self._ws.api.get_server_config(self.set_server_config)

        self.ws_subscribe()

        if len(self.printer.get_temp_devices()) > 0:
            self.init_tempstore()

        self.files.set_gcodes_path()
        if "spoolman" in self.server_info["components"]:
            self.get_active_spool()
        logging.info("Printer initialized")
        self.state.initialized = True
        self.state.reinit_count = 0
        self.state.klippy_retry_count = 0
        self.log_notification("Printer Initialized", 1)

    def init_tempstore(self):
        self._ws.api.get_temperature_store(self.set_tempstore)

    def set_tempstore(self, data, method, params):
        temp_devices = self.printer.get_temp_devices()
        if not temp_devices:
            return
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            logging.error(f"Error getting temperature store: {error_msg}")
        elif "result" not in data or not data["result"]:
            logging.info("Moonraker tempstore not yet available")
        else:
            self.printer.tempstore = data["result"]

        if not self.printer.tempstore:
            self.printer.tempstore = {}
            for device in temp_devices:
                self.printer.tempstore[device] = {
                    "temperatures": [0] * self.printer.tempstore_size,
                    "targets": [0] * self.printer.tempstore_size,
                }

        self.printer.init_temp_store(self.printer.tempstore)
        if self.panels and self._cur_panels:
            if hasattr(self.panels[self._cur_panels[-1]], "update_graph_visibility"):
                self.panels[self._cur_panels[-1]].update_graph_visibility()

    def show_keyboard(self, entry=None, event=None, box=None, close_cb=None):
        if entry is None:
            logging.debug("Error: no entry provided for keyboard")
            return
        if box is None:
            box = self.base_panel.content
        if close_cb is None:
            close_cb = self.remove_keyboard
        if self.keyboard is not None:
            self.remove_keyboard(box=box)
            entry.grab_focus()
        kbd_grid = Gtk.Grid()
        kbd_grid.set_size_request(self.gtk.content_width, self.gtk.keyboard_height)
        kbd_grid.set_vexpand(False)

        if self._config.get_main_config().getboolean("use-matchbox-keyboard", False):
            return self._show_matchbox_keyboard(kbd_grid)
        purpose = entry.get_input_purpose()
        kbd_width = 1
        if not self.vertical_mode and purpose in (Gtk.InputPurpose.DIGITS, Gtk.InputPurpose.NUMBER):
            kbd_grid.set_column_homogeneous(True)
            kbd_width = 2 if purpose == Gtk.InputPurpose.DIGITS else 3
        kbd_grid.attach(Gtk.Box(), 0, 0, 1, 1)
        kbd = self._get_keyboard(entry.get_input_purpose())
        kbd.reinit(close_cb=close_cb, entry=entry, box=box)
        kbd_grid.attach(kbd, 1, 0, kbd_width, 1)
        kbd_grid.attach(Gtk.Box(), kbd_width + 1, 0, 1, 1)
        self.keyboard = {"box": kbd_grid, "kbd": kbd}
        box.pack_end(kbd_grid, False, False, 0)
        box.show_all()

    def _get_keyboard(self, input_purpose):
        if input_purpose in self.keyboard_cache:
            return self.keyboard_cache[input_purpose]
        k = self.keyboard_cache[input_purpose] = Keyboard(
            self, lambda *args, **kwargs: None, purpose=input_purpose
        )
        return k

    def _show_matchbox_keyboard(self, kbd_grid):
        env = os.environ.copy()
        usrkbd = os.path.expanduser("~/.matchbox/keyboard.xml")
        if os.path.isfile(usrkbd):
            env["MB_KBD_CONFIG"] = usrkbd
        else:
            env["MB_KBD_CONFIG"] = "ks_includes/locales/keyboard.xml"
        p = subprocess.Popen(
            ["matchbox-keyboard", "--xid"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
        )
        xid = int(p.stdout.readline())
        logging.debug(f"XID {xid}")
        logging.debug(f"PID {p.pid}")

        keyboard = Gtk.Socket()
        kbd_grid.get_style_context().add_class("keyboard_matchbox")
        kbd_grid.attach(keyboard, 0, 0, 1, 1)
        self.base_panel.content.pack_end(kbd_grid, False, False, 0)

        self.show_all()
        keyboard.add_id(xid)

        self.keyboard = {"box": kbd_grid, "process": p, "socket": keyboard}
        return

    def remove_keyboard(self, entry=None, event=None, box=None):
        if self.keyboard is None:
            return
        if box is None:
            box = self.base_panel.content
        if "process" in self.keyboard:
            os.kill(self.keyboard["process"].pid, SIGTERM)
        if "kbd" in self.keyboard:
            self.keyboard["box"].remove(self.keyboard["kbd"])
        box.remove(self.keyboard["box"])
        self.keyboard = None
        if entry:
            entry.set_sensitive(False)  # Move the focus
            entry.set_sensitive(True)

    def _key_press_event(self, widget, event):
        keyval_name = Gdk.keyval_name(event.keyval)
        if keyval_name == "Escape":
            self.base_panel.back()

    def update_size(self, *args):
        width, height = self.get_size()
        if width != self.width or height != self.height:
            logging.info(f"Size changed: {width}x{height}")
        self.width, self.height = width, height
        new_ratio = self.width / self.height
        new_mode = new_ratio < 1.0
        ratio_delta = abs(self.aspect_ratio - new_ratio)
        if ratio_delta > 0.1 and self.vertical_mode != new_mode:
            self.vertical_mode = new_mode
            self.aspect_ratio = new_ratio
            logging.info(f"Vertical mode: {self.vertical_mode}")
            self.gtk.update_layout(width, height, new_mode)
            self.base_panel._reconfigure_main_grid()
            self.reload_panels()


class KlipperScreenApplication(Gtk.Application):
    def __init__(self, args):
        super().__init__(application_id="org.klipperscreen.KlipperScreen")
        self._args = args

    def do_activate(self):
        self._win = KlipperScreen(self._args)
        self._win.connect("destroy", self._on_destroy)
        self.add_window(self._win)

    @staticmethod
    def _on_destroy(win):
        if win.check_dpms_timeout is not None:
            GLib.source_remove(win.check_dpms_timeout)
            win.check_dpms_timeout = None
        win.gtk.shutdown()


def main():
    parser = argparse.ArgumentParser(description="KlipperScreen - A GUI for Klipper")
    homedir = os.path.expanduser("~")

    parser.add_argument(
        "-c",
        "--configfile",
        default="",
        metavar="<configfile>",
        help="Location of KlipperScreen configuration file",
    )
    logdir = os.path.join(homedir, "printer_data", "logs")
    if not os.path.exists(logdir):
        logdir = "/tmp"
    parser.add_argument(
        "-l",
        "--logfile",
        default=os.path.join(logdir, "KlipperScreen.log"),
        metavar="<logfile>",
        help="Location of KlipperScreen logfile output",
    )
    parser.add_argument(
        "-m",
        "--monitor",
        default="0",
        metavar="<monitor>",
        help="Number of the monitor, that will show Klipperscreen (default: 0)",
    )
    args = parser.parse_args()

    functions.setup_logging(os.path.normpath(os.path.expanduser(args.logfile)))
    functions.patch_threading_excepthook()

    app = KlipperScreenApplication(args)
    app.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        logging.exception(f"Fatal error in main loop:\n{ex}\n\n{traceback.format_exc()}")
        os._exit(1)
