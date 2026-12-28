import logging
import os.path
import pathlib

import gi

gi.require_version("Gtk", "3.0")
from datetime import datetime

from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk, Pango

from ks_includes.screen_panel import ScreenPanel
from ks_includes.svg_gradient import apply_filament_gradient, filament_colors_from_dict
from ks_includes.widgets.combo import ComboBoxPlus

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo


def format_date(date):
    if not date:
        return ""
    if date.endswith("Z"):
        date = f"{date[:-1]}+00:00"

    formats = ["%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"]
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(date, fmt)
            # If there's no timezone info, assume UTC
            if parsed_date.tzinfo is None:
                parsed_date = parsed_date.replace(tzinfo=ZoneInfo("UTC"))
            return parsed_date
        except ValueError:
            continue

    logging.error(f"Date parsing failed for: {date}")
    return None


class SpoolmanVendor:
    id: int
    name: str
    registered: datetime = None

    def __init__(self, **entries):
        self.__dict__.update(entries)
        for date in ["registered"]:
            if date in entries:
                self.__setattr__(date, format_date(entries[date]))


class SpoolmanFilament:
    article_number: str
    color_hex: str
    multi_color_hexes: str
    multi_color_direction: str
    comment: str
    density: float
    diameter: float
    id: int
    material: str
    name: str
    price: float
    registered: datetime = None
    settings_bed_temp: int
    settings_extruder_temp: int
    spool_weight: float
    vendor: SpoolmanVendor = None
    weight: float

    def __init__(self, **entries):
        self.__dict__.update(entries)
        if "vendor" in entries:
            self.vendor = SpoolmanVendor(**(entries["vendor"]))
        for date in ["registered"]:
            if date in entries:
                self.__setattr__(date, format_date(entries[date]))


class SpoolmanSpool(GObject.GObject):
    archived: bool
    id: int
    price: float = None
    remaining_length: float
    remaining_weight: float
    used_length: float
    used_weight: float
    lot_nr: str
    filament: SpoolmanFilament = None
    first_used: datetime = None
    last_used: datetime = None
    registered: datetime = None
    _icon: Gtk.Image = None
    theme_path: str = None
    _spool_icon: str = None

    def __init__(self, **entries):
        GObject.GObject.__init__(self)
        self.__dict__.update(entries)
        if "filament" in entries:
            self.filament = SpoolmanFilament(**(entries["filament"]))
        for date in ["first_used", "last_used", "registered"]:
            if date in entries:
                self.__setattr__(date, format_date(entries[date]))

    @property
    def name(self):
        parts = []
        vendor_name = getattr(self.filament.vendor, "name", None) if self.filament.vendor else None
        if vendor_name:
            parts.append(vendor_name)
        if getattr(self.filament, "name", None):
            parts.append(self.filament.name)
        if getattr(self.filament, "material", None):
            parts.append(self.filament.material)
        return " - ".join(parts) if parts else self.filament.name

    @property
    def _filament_colors(self):
        return filament_colors_from_dict(vars(self.filament) if self.filament else None)

    @property
    def icon(self):
        if self._icon is None:
            if SpoolmanSpool._spool_icon is None:
                klipperscreendir = pathlib.Path(__file__).parent.resolve().parent
                _spool_icon_path = os.path.join(
                    klipperscreendir, "styles", SpoolmanSpool.theme_path, "images", "spool.svg"
                )
                if not os.path.isfile(_spool_icon_path):
                    _spool_icon_path = os.path.join(klipperscreendir, "styles", "spool.svg")
                SpoolmanSpool._spool_icon = pathlib.Path(_spool_icon_path).read_text()

            svg = apply_filament_gradient(SpoolmanSpool._spool_icon, self._filament_colors)
            loader = GdkPixbuf.PixbufLoader()
            loader.write(svg.encode())
            loader.close()
            self._icon = loader.get_pixbuf()
        return self._icon


class Panel(ScreenPanel):
    _prev_active_id: int = None

    @staticmethod
    def spool_compare_id(model, row1, row2, user_data):
        spool1 = model.get_value(row1, 0)
        spool2 = model.get_value(row2, 0)
        return spool1.id - spool2.id

    @staticmethod
    def spool_compare_date(model, row1, row2, user_data):
        spool1 = model.get_value(row1, 0)
        spool2 = model.get_value(row2, 0)

        # Fall back to a timezone-aware UTC minimum datetime
        tz_min = datetime.min.replace(tzinfo=ZoneInfo("UTC"))

        date1 = spool1.last_used if spool1.last_used else tz_min
        date2 = spool2.last_used if spool2.last_used else tz_min

        return 1 if date1 > date2 else -1

    def _on_material_filter_clear(self, sender, combobox):
        self._filters["material"] = None
        self._filterable.refilter()
        self._filter_expander.set_expanded(False)
        combobox.set_active_iter(self._materials.get_iter_first())

    def _on_material_filter_changed(self, sender):
        treeiter = sender.get_active_iter()
        if treeiter is not None:
            model = sender.get_model()
            self._filters["material"] = model[treeiter][0]
            self._filterable.refilter()

    def __init__(self, screen, title):
        title = title or "Spoolman"
        super().__init__(screen, title)
        if self._config.get_main_config().getboolean("24htime", True):
            self.timeFormat = "%Y-%m-%d %H:%M"
        else:
            self.timeFormat = "%Y-%m-%d %I:%M %p"
        self.active_spool_id = None
        SpoolmanSpool.theme_path = screen.theme
        # The icon SVG is cached at class level; drop it so a theme switch
        # (which reinitializes this panel) picks up the new theme's spool.svg.
        SpoolmanSpool._spool_icon = None
        GObject.type_register(SpoolmanSpool)
        self._filters = {}
        self._model = Gtk.TreeStore(SpoolmanSpool.__gtype__)
        self._materials = Gtk.ListStore(str, str)

        self._filterable = self._model.filter_new()
        self._filterable.set_visible_func(self._filter_spools)

        sortable = Gtk.TreeModelSort(self._filterable)
        sortable.set_sort_func(0, self.spool_compare_id)
        sortable.set_sort_func(1, self.spool_compare_date)

        self.scroll = self._gtk.ScrolledWindow()

        clear_active_spool = self._gtk.Button(
            "cancel", _("Clear"), "color2", self.bts, Gtk.PositionType.LEFT, 1
        )
        clear_active_spool.get_style_context().add_class("buttons_slim")
        clear_active_spool.connect("clicked", self.clear_active_spool)

        refresh = self._gtk.Button("refresh", style="color1", scale=0.66)
        refresh.get_style_context().add_class("buttons_slim")
        refresh.connect("clicked", self.refresh)

        sort_btn_id = self._gtk.Button(None, _("ID"), "color4", self.bts, Gtk.PositionType.RIGHT, 1)
        sort_btn_id.connect("clicked", self.change_sort, "id")
        sort_btn_id.get_style_context().add_class("buttons_slim")

        sort_btn_used = self._gtk.Button(
            None, _("Used"), "color3", self.bts, Gtk.PositionType.RIGHT, 1
        )
        sort_btn_used.connect("clicked", self.change_sort, "last_used")
        sort_btn_used.get_style_context().add_class("buttons_slim")

        switch = Gtk.Switch(hexpand=False, vexpand=False)
        switch.set_active(
            self._config.get_config().getboolean("spoolman", "hide_archived", fallback=True)
        )
        switch.connect(
            "notify::active",
            self.switch_config_option,
            "spoolman",
            "hide_archived",
            self.load_spools,
        )

        archived = Gtk.Box(valign=Gtk.Align.CENTER)
        archived.add(self._gtk.Image("archived", self._gtk.img_scale * self.bts * 2))
        archived.add(switch)

        sbox = Gtk.Box(hexpand=True, vexpand=False)
        sbox.pack_start(sort_btn_id, True, True, 0)
        sbox.pack_start(sort_btn_used, True, True, 0)
        sbox.pack_start(clear_active_spool, True, True, 0)
        sbox.pack_start(refresh, True, True, 0)
        sbox.pack_start(archived, False, False, 5)

        filter_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._filter_expander = Gtk.Expander(label=_("Filter"))
        self._filter_expander.add(filter_box)

        row = Gtk.ListBoxRow()
        hbox = Gtk.Box(spacing=5)
        row.add(hbox)

        label = Gtk.Label(_("Material"))
        _material_filter = ComboBoxPlus(model=self._materials, hexpand=True)
        _material_filter.connect("changed", self._on_material_filter_changed)
        cellrenderertext = Gtk.CellRendererText()
        _material_filter.pack_start(cellrenderertext, True)
        _material_filter.add_attribute(cellrenderertext, "text", 1)

        _material_reset_filter = self._gtk.Button(
            "cancel", _("Clear"), "color2", self.bts, Gtk.PositionType.LEFT, 1
        )
        _material_reset_filter.get_style_context().add_class("buttons_slim")
        _material_reset_filter.connect("clicked", self._on_material_filter_clear, _material_filter)

        hbox.pack_start(label, False, True, 0)
        hbox.pack_start(_material_filter, True, True, 0)
        hbox.pack_end(_material_reset_filter, False, True, 0)

        filter_box.add(row)

        self.main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.main.pack_start(sbox, False, False, 0)
        self.main.pack_start(self._filter_expander, False, True, 0)
        self.main.pack_start(self.scroll, True, True, 0)

        self.load_spools()
        self._treeview = Gtk.TreeView(model=sortable, headers_visible=False, show_expanders=False)

        text_renderer = Gtk.CellRendererText()
        # Using wrapping causes unwanted vertical space, and it adds more each times it wraps
        text_renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
        pixbuf_renderer = Gtk.CellRendererPixbuf(xpad=5, ypad=5)
        checkbox_renderer = Gtk.CellRendererToggle()
        # Ensure id column does not ellipsize text
        id_renderer = Gtk.CellRendererText()

        column_id = Gtk.TreeViewColumn(cell_renderer=id_renderer)
        column_id.set_cell_data_func(id_renderer, self._set_cell_id)
        column_id.set_sort_column_id(0)

        column_icon = Gtk.TreeViewColumn(cell_renderer=pixbuf_renderer)
        column_icon.set_cell_data_func(pixbuf_renderer, self._set_cell_icon)

        column_spool = Gtk.TreeViewColumn(cell_renderer=text_renderer)
        column_spool.set_expand(True)
        column_spool.set_cell_data_func(text_renderer, self._set_cell_spool)

        column_last_used = Gtk.TreeViewColumn(cell_renderer=text_renderer)
        column_last_used.set_visible(False)
        column_last_used.set_sort_column_id(1)

        edit_renderer = Gtk.CellRendererPixbuf(xpad=8, ypad=8)
        self._column_edit = Gtk.TreeViewColumn(cell_renderer=edit_renderer)
        self._column_edit.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        edit_icon_size = self._gtk.img_scale * self.bts * 2
        self._column_edit.set_fixed_width(
            max(edit_icon_size + 20, round(self._gtk.font_size * 6.5))
        )
        edit_icon = self._gtk.PixbufFromIcon("edit", edit_icon_size, edit_icon_size)
        self._edit_icon = edit_icon
        self._column_edit.set_cell_data_func(edit_renderer, self._set_cell_edit)

        checkbox_renderer.connect("toggled", self._set_active_spool)
        column_toggle_active_spool = Gtk.TreeViewColumn(cell_renderer=checkbox_renderer)
        column_toggle_active_spool.set_cell_data_func(checkbox_renderer, self._set_cell_toggle)

        self._treeview.append_column(column_id)
        self._treeview.append_column(column_icon)
        self._treeview.append_column(column_spool)
        self._treeview.append_column(column_last_used)
        self._treeview.append_column(self._column_edit)
        self._treeview.append_column(column_toggle_active_spool)
        self._treeview.connect("button-press-event", self._open_spool_detail)

        self.current_sort_widget = sort_btn_id
        sort_btn_used.clicked()

        self.scroll.add(self._treeview)
        self.content.add(self.main)

    def _open_spool_detail(self, treeview, event):
        if event.button != 1:
            return False
        path_info = treeview.get_path_at_pos(event.x, event.y)
        if not path_info:
            return False

        path, column, _, _ = path_info
        if column is not self._column_edit:
            return False

        model = treeview.get_model()
        it = model.get_iter(path)
        if it is None:
            return False
        spool = model.get_value(it, 0)
        if spool is None:
            logging.error(f"Spool object is None at path {path}")
            return False
        logging.info(f"Opening spool editor for ID: {spool.id}")
        self._screen.show_panel("spool_editor", extra=spool)
        return True

    def _filter_spools(self, model, i, data):
        spool: SpoolmanSpool = model[i][0]
        matches = True
        if ("material" in self._filters) and (self._filters["material"] is not None):
            matches &= spool.filament.material == self._filters["material"]
        return matches

    def _set_cell_background(self, cell, spool: SpoolmanSpool):
        if not spool:
            cell.set_property("cell-background-rgba", None)
            return True
        cell.set_property(
            "cell-background-rgba",
            Gdk.RGBA(1, 1, 1, 0.1) if spool.id == self.active_spool_id else None,
        )
        return True

    def _set_cell_id(self, column, cell, model, it, data):
        spool = model.get_value(it, 0)
        if not spool:
            return
        self._set_cell_background(cell, spool)
        cell.set_property("text", f"{spool.id}")

    def _set_cell_icon(self, column, cell, model, it, data):
        spool = model.get_value(it, 0)
        if not spool:
            return
        self._set_cell_background(cell, spool)
        cell.set_property("pixbuf", spool.icon)

    def _set_cell_spool(self, column, cell, model, it, data):
        spool = model.get_value(it, 0)
        if not spool:
            return
        self._set_cell_background(cell, spool)
        cell.set_property("markup", self._get_filament_formated(spool))

    def _set_cell_edit(self, column, cell, model, it, data):
        spool = model.get_value(it, 0)
        if not spool:
            return
        self._set_cell_background(cell, spool)
        cell.set_property("pixbuf", self._edit_icon)

    def _set_cell_toggle(self, column, cell, model, it, data):
        spool = model.get_value(it, 0)
        if not spool:
            return
        self._set_cell_background(cell, spool)
        cell.set_property("active", spool.id == self.active_spool_id)

    def _get_filament_formated(self, spool: SpoolmanSpool):
        if spool.id == self.active_spool_id:
            result = f"<big><b>{spool.name}</b></big>\n"
        else:
            result = f"<big>{spool.name}</big>\n"

        if hasattr(spool, "comment"):
            result += f"{_('Comment')}:<b> {spool.comment}</b>\n"
        if spool.last_used:
            result += f"{_('Used')}:<b> {spool.last_used.astimezone():{self.timeFormat}}</b>\n"
        price = getattr(spool, "price", None)
        if price is None and getattr(spool.filament, "price", None) is not None:
            price = spool.filament.price
        if price is not None:
            price = self._screen.spoolman_api.format_price(price)
            result += f"{_('Price')}: <b>{price}</b>\n"
        if hasattr(spool, "remaining_weight"):
            result += f"{_('Remaining weight')}: <b>{round(spool.remaining_weight, 2)} g</b>\n"
        if hasattr(spool, "remaining_length"):
            result += (
                f"{_('Remaining length')}: <b>{round(spool.remaining_length / 1000, 2)} m</b>\n"
            )

        return result.strip()

    def _set_active_spool(self, sender, path):
        model = self._treeview.get_model()
        it = model.get_iter(path)
        spool = model.get_value(it, 0)

        if spool.id == self.active_spool_id:
            self.active_spool_id = None
            self.clear_active_spool()
        else:
            self.active_spool_id = spool.id
            self.set_active_spool(spool)
        self.update_active_spool()

    def change_sort(self, widget, sort_type):
        self.current_sort_widget.set_image(None)
        self.current_sort_widget = widget
        if sort_type == "id":
            logging.info("Sorting by ID")
            column = 0
        elif sort_type == "last_used":
            logging.info("Sorting by Last Used")
            column = 1
        else:
            logging.error("Unknown sort type")
            return
        if self._treeview.get_column(column).get_sort_order() == Gtk.SortType.DESCENDING:
            new_sort_order = Gtk.SortType.ASCENDING
        else:
            new_sort_order = Gtk.SortType.DESCENDING
        self._treeview.get_column(column).set_sort_order(new_sort_order)
        self._treeview.get_model().set_sort_column_id(column, new_sort_order)
        icon = "arrow-down" if new_sort_order == Gtk.SortType.DESCENDING else "arrow-up"
        widget.set_image(self._gtk.Image(icon, self._gtk.img_scale * self.bts))

    def process_update(self, action, data):
        if action == "notify_active_spool_set" and self.active_spool_id != data.get("spool_id"):
            self.active_spool_id = data["spool_id"]
            self.update_active_spool(data["spool_id"])
            if self.active_spool_id is not None:
                GLib.idle_add(self._scroll_to_active, self.active_spool_id)
        if action == "notify_spoolman_status_changed":
            if data.get("spoolman_connected", False):
                self.load_spools()

    def update_active_spool(self, spool_id=None):
        if not self._treeview:
            return

        current_id = spool_id if spool_id is not None else self.active_spool_id
        model = self._treeview.get_model()
        for row in model:
            spool = row[0]
            if not spool:
                continue
            if current_id is None or spool.id == current_id or spool.id == self._prev_active_id:
                model.row_changed(row.path, row.iter)

        self._treeview.queue_draw()
        self._prev_active_id = current_id

    def refresh(self, *args):
        self.load_spools()

    def load_spools(self, *args):
        self._screen.spoolman_api.load_currency(self._load_currency_cb)
        hide_archived = self._config.get_config().getboolean(
            "spoolman", "hide_archived", fallback=True
        )
        self._screen.spoolman_api.load_all_spools(
            allow_archived=not hide_archived, callback=self._load_spools_cb
        )

    def _load_currency_cb(self):
        # The prices are formatted when the rows are drawn
        self._treeview.queue_draw()

    def _load_spools_cb(self, spools):
        if spools is None:
            self._screen.show_popup_message(_("Error trying to fetch spools"))
            return
        self._model.clear()
        self._materials.clear()
        materials = []
        for spool in spools:
            spoolObject = SpoolmanSpool(**spool)
            self._model.append(None, [spoolObject])
            if not hasattr(spoolObject.filament, "material"):
                spoolObject.filament.material = ""
            elif spoolObject.filament.material not in materials:
                materials.append(spoolObject.filament.material)

        materials.sort()
        self._materials.append([None, _("All")])
        for material in materials:
            self._materials.append([material, material])

        self._prev_active_id = None
        self.get_active_spool()

    def get_active_spool(self):
        self._screen.get_active_spool()

    def _scroll_to_active(self, spool_id):
        if not self._treeview:
            return False
        model = self._treeview.get_model()
        for row in model:
            if row[0].id == spool_id:
                self._treeview.scroll_to_cell(row.path, None, True, 0.5, 0.5)
                break
        return False

    def clear_active_spool(self, sender: Gtk.Button = None):
        self.active_spool_id = None
        self._screen.spoolman_api.clear_active_spool(self._clear_active_spool_cb)
        self.update_active_spool()

    def _clear_active_spool_cb(self, result):
        if not result:
            self._screen.show_popup_message(_("Error clearing active spool"))
            return
        self._screen.set_active_spool_details()

    def set_active_spool(self, spool: SpoolmanSpool):
        self._screen.spoolman_api.set_active_spool_id(spool.id, self._set_active_spool_cb)

    def _set_active_spool_cb(self, result):
        if not result:
            self._screen.show_popup_message(_("Error setting active spool"))
            return
        self._screen.set_active_spool_details(self.active_spool_id)

    def activate(self):
        if self.active_spool_id is not None:
            GLib.idle_add(self._scroll_to_active, self.active_spool_id)
