import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango

from ks_includes.screen_panel import ScreenPanel
from ks_includes.widgets.objectmap import ObjectMap


class Panel(ScreenPanel):
    def __init__(self, screen, title):
        title = title or _("Exclude Object")
        super().__init__(screen, title)
        self._screen = screen
        self.object_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        self.buttons = {}
        self.current_object = self._gtk.Button(
            "exclude", "", scale=self.bts, position=Gtk.PositionType.LEFT, lines=1
        )
        self.current_object.connect("clicked", self.exclude_current)
        self.current_object.set_vexpand(False)
        self.objects = []
        self.excluded_objects = []
        self.labels["map"] = None
        self.scroll = self._gtk.ScrolledWindow()
        self.scroll.add(self.object_list)
        self.grid = Gtk.Grid(column_homogeneous=True)
        self.grid.attach(self.current_object, 0, 0, 2, 1)
        self.grid.attach(Gtk.Separator(), 0, 1, 2, 1)
        self.grid.attach(self.scroll, 0, 2, 2, 1)
        self.content.add(self.grid)
        self.update_objects(self._printer.get_stat("exclude_object"))
        self.content.show_all()

    def update_objects(self, status):
        objects = status.get("objects", self.objects)
        excluded = status.get("excluded_objects", self.excluded_objects)
        if objects != self.objects:
            self.objects = objects
            self.update_layout()
        elif excluded == self.excluded_objects:
            return

        self.excluded_objects = excluded
        for button in self.object_list.get_children():
            button.destroy()
        self.buttons.clear()
        for obj in self.objects:
            self.add_object(obj["name"])
        self.object_list.show_all()
        self.update_graph()

    def update_layout(self):
        # ObjectMap caches its bounds. Recreate it when the geometry changes.
        if self.labels["map"] is not None:
            self.labels["map"].destroy()
            self.labels["map"] = None
        self.grid.remove(self.scroll)
        if not self.objects or not all(obj.get("polygon") for obj in self.objects):
            self.grid.attach(self.scroll, 0, 2, 2, 1)
            return

        self.labels["map"] = ObjectMap(self._screen, self._printer, self._gtk.font_size)
        self.labels["map"].show()
        if self._screen.vertical_mode:
            self.grid.attach(self.labels["map"], 0, 2, 2, 1)
            self.grid.attach(self.scroll, 0, 3, 2, 1)
        else:
            self.grid.attach(self.labels["map"], 0, 2, 1, 1)
            self.grid.attach(self.scroll, 1, 2, 1, 1)

    def add_object(self, name):
        if name not in self.buttons and name not in self.excluded_objects:
            self.buttons[name] = self._gtk.Button(label=name.replace("_", " "))
            self.buttons[name].get_children()[0].set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.buttons[name].get_children()[0].set_line_wrap(True)
            self.buttons[name].connect("clicked", self.exclude_object, name)
            self.buttons[name].get_style_context().add_class("frame-item")
            self.object_list.add(self.buttons[name])

    def exclude_object(self, widget, name):
        if len(self.excluded_objects) == len(self.objects) - 1:
            # Do not exclude the last object, this is a workaround for a bug of klipper that starts
            # to move the toolhead really fast skipping gcode until the file ends
            # Remove this if they fix it.
            self._screen._confirm_send_action(
                widget,
                _("Are you sure you wish to cancel this print?"),
                "printer.print.cancel",
            )
            return
        script = {"script": f"EXCLUDE_OBJECT NAME={name}"}
        self._screen._confirm_send_action(
            widget,
            _("Are you sure do you want to exclude the object?") + f"\n\n{name}",
            "printer.gcode.script",
            script,
        )

    def exclude_current(self, widget):
        current = self._printer.data["exclude_object"]["current_object"]
        if current is None:
            return
        self.exclude_object(widget, f"{current}")

    def process_update(self, action, data):
        if action == "notify_status_update" and "exclude_object" in data:
            status = data["exclude_object"]
            self.update_objects(status)
            if "current_object" in status:
                self.current_object.set_label((status["current_object"] or "").replace("_", " "))
                self.update_graph()
            if (
                "excluded_objects" in status
                and self.objects
                and len(self.excluded_objects) == len(self.objects)
            ):
                self._screen._menu_go_back()
        elif action == "notify_gcode_response" and "Excluding object" in data:
            self._screen.show_popup_message(data, level=1)
            self.update_graph()

    def activate(self):
        self.update_graph()

    def update_graph(self):
        if self.labels["map"]:
            self.labels["map"].queue_draw()
