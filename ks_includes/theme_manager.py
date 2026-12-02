import copy
import json
import logging
import os
import pathlib
import traceback

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk

klipperscreendir = pathlib.Path(__file__).parent.parent.resolve()


class ThemeManager:
    """
    Loads, applies, and re-applies themes.
    Owns the style provider and the base CSS.
    """

    def __init__(self, screen):
        self.screen = screen
        self.style_provider = None
        self.base_style_options = {}
        self.style_options = {}
        self.base_css = ""

    def setup_gtk_settings(self):
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-theme-name", "Adwaita")
        settings.set_property("gtk-application-prefer-dark-theme", False)

    def load_base_styles(self):
        base_conf_path = os.path.join(klipperscreendir, "styles", "base.conf")
        with open(base_conf_path) as f:
            self.base_style_options = json.load(f)
        self.style_options = copy.deepcopy(self.base_style_options)
        self.screen.gtk.color_list = self.style_options["graph_colors"]
        base_css_path = os.path.join(klipperscreendir, "styles", "base.css")
        self.base_css = pathlib.Path(base_css_path).read_text()
        self.base_css = self.base_css.replace("KS_FONT_SIZE", f"{self.screen.gtk.font_size}")
        self.base_css = self.customize_graph_colors(self.base_css)

        self.style_provider = Gtk.CssProvider()
        self.style_provider.load_from_data(self.base_css.encode())
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            self.style_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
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
            theme_name = self.screen._config.get_main_config().get("theme")
        self.screen.theme = theme_name
        self.screen.gtk.update_themedir(theme_name)
        theme_css, theme_options = self.load_custom_theme(theme_name)
        self.style_options = copy.deepcopy(self.base_style_options)
        self.style_options.update(theme_options)
        self.screen.gtk.color_list = self.style_options["graph_colors"]
        self.update_style_provider(theme_css)
        self.reload_icon_theme()

    def reload_icon_theme(self):
        self.screen.panels_reinit = list(self.screen.panels)
        if self.screen.base_panel is not None:
            self.screen.base_panel.reload_icons()
