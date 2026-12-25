"""Tests for live bed-mesh plotting (issue #1235).

While BED_MESH_CALIBRATE runs, Klipper reports every probe point as a gcode
response ("probe: at X,Y bed will contact at z=Z").  The bed_mesh panel parses
these and fills a partial mesh matrix -- sized to the configured grid, with
None in every cell that has not been probed yet -- which is rendered through
the same BedMap.update_bm() path as a completed mesh, so unprobed cells are
simply skipped (the same treatment as the replicated corners of a round bed).

Guarantees checked here:

1. Geometry: the partial grid mirrors Klipper's generate_points() -- floored
   spacings, round-bed origin +/- (count // 2) * spacing bounds, and a
   [y][x] matrix orientation matching Klipper's probed_matrix (rows ascending
   y, columns ascending x) so the existing renderer places cells correctly
   under every inversion/rotation the transform path can produce.
2. Validation: only points Klipper would actually mesh are plotted -- strays
   from Z_TILT_ADJUST/QUAD_GANTRY_LEVEL, off-grid points and (on a round bed)
   points outside the circle are rejected.
3. Lifecycle: probing is only tracked for our own calibration; the placeholder
   names the running stage ("Homing" for G28, "Leveling" for Z_TILT_ADJUST /
   QUAD_GANTRY_LEVEL, "Calibrating" for BED_MESH_CALIBRATE) and gives way to
   the partial mesh at the first probe point; a failed script reverts to
   "No mesh has been loaded"; the final mesh status replaces the partial mesh.
4. Rendering: probed cells reach the canvas colored exactly like the final
   mesh would, unprobed cells stay blank, and a fully probed partial mesh
   renders byte-identically to the final mesh.
"""

import pytest

pytestmark = pytest.mark.render

import cairo
from fakes.runtime import FakeScreen
from gi.repository import GLib

from panels.bed_mesh import Panel


def _pump():
    GLib.MainContext.default().iteration(False)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FakeCalibKlipper:
    """Captures ``_send_action`` calls in send order.

    Every queued script keeps its ``response_callback`` in ``callbacks`` so a
    test can deliver the replies the way Klipper does -- one script completes
    at a time, in queue order (``respond()``).  ``response_callback``
    additionally tracks the BED_MESH_CALIBRATE callback (the calibration end
    signal) for tests that only care about that one.
    """

    def __init__(self):
        self.scripts = []
        self.callbacks = []  # [(script, widget, response_callback), ...]
        self.response_callback = None

    def on_send_action(self, widget, method, params, response_callback=None):
        script = params["script"]
        self.scripts.append(script)
        self.callbacks.append((script, widget, response_callback))
        if script == "BED_MESH_CALIBRATE":
            self.response_callback = response_callback

    def respond(self, script, result=None):
        """Deliver a JSON-RPC reply for a queued script, the way moonraker
        would once that script finished.

        ``result`` defaults to a success reply; pass ``{"error": ...}`` to
        simulate a failure.  Returns True if a callback was found."""
        for name, _widget, cb in self.callbacks:
            if name == script and cb is not None:
                cb(result if result is not None else {"jsonrpc": "2.0", "result": None, "id": 0})
                return True
        return False


def _build_panel(config=None, homed=True, leveling=False):
    """A bed_mesh panel on a 10..200 x 10..200 bed with a 3x3 probe grid.

    The default config yields spacing floor(190/2*100)/100 = 95.0 and grid
    points (10|105|200, 10|105|200).

    ``homed`` / ``leveling`` control which pre-scripts calibrate_mesh()
    queues.  By default the printer is homed and Z_TILT_ADJUST /
    QUAD_GANTRY_LEVEL are trimmed from available_commands, so a calibration
    sends only BED_MESH_CALIBRATE.  homed=False adds the G28 step;
    leveling=True keeps the leveling steps.
    """
    screen = FakeScreen(width=800, height=480)
    screen.printer.config["bed_mesh"] = config or {
        "mesh_min": "10,10",
        "mesh_max": "200,200",
        "probe_count": "3,3",
    }
    if not homed:
        screen.printer.data["toolhead"]["homed_axes"] = ""
    if not leveling:
        screen.printer.available_commands -= {"Z_TILT_ADJUST", "QUAD_GANTRY_LEVEL"}
    klipper = _FakeCalibKlipper()
    screen._send_action = klipper.on_send_action
    panel = Panel(screen, "Bed Mesh")
    panel.activate()
    _pump()
    return screen, panel, klipper


def _probe(panel, x, y, z, legacy=False):
    """Deliver one probe point the way Klipper/Moonraker report it.

    gcode.respond_info() prefixes every message with "// " and Moonraker
    forwards that prefix verbatim, so the wire format is the prefixed one."""
    if legacy:
        message = f"// probe at {x:.3f},{y:.3f} is z={z:.6f}"
    else:
        message = f"// probe: at {x:.3f},{y:.3f} bed will contact at z={z:.6f}"
    panel.process_update("notify_gcode_response", message)


def _filled_cells(partial):
    return {(i, j) for i, row in enumerate(partial) for j, v in enumerate(row) if v is not None}


def _render(map_widget, width=400, height=200):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surface)

    class _Allocation:
        def get_allocated_width(self):
            return width

        def get_allocated_height(self):
            return height

    map_widget.draw_graph(_Allocation(), ctx)
    surface.flush()
    return bytes(surface.get_data()), surface.get_stride()


def _pixel(data, stride, x, y):
    offset = y * stride + x * 4
    # Native ARGB32 byte order: B, G, R, A
    return data[offset + 2], data[offset + 1], data[offset], data[offset + 3]


def _cell_pixel(bedmap, row, col, rows, cols, width=400, height=200):
    """A point inside cell (row, col) of the drawn grid, away from the 1px
    cell border and the value label (which sits near the cell's bottom)."""
    font_size = bedmap.font_size
    gwidth = int(width - font_size * 2.2)
    gheight = int(height - font_size * 1.8)
    x = font_size * 2.2 + (gwidth / cols) * (col + 0.5)
    y = (gheight / rows) * (row + 0.25)
    return int(x), int(y)


# ---------------------------------------------------------------------------
# 1. Grid geometry derived from the bed_mesh config
# ---------------------------------------------------------------------------


def test_build_live_grid_rectangular():
    screen, panel, _ = _build_panel()
    grid = panel._build_live_grid()
    assert grid["x_count"] == 3
    assert grid["y_count"] == 3
    assert grid["x_dist"] == pytest.approx(95.0)
    assert grid["y_dist"] == pytest.approx(95.0)
    assert (grid["min_x"], grid["min_y"]) == pytest.approx((10.0, 10.0))
    # max is the extent of the probed points: min + dist * (count - 1)
    assert (grid["max_x"], grid["max_y"]) == pytest.approx((200.0, 200.0))
    assert grid["radius"] is None
    assert grid["origin"] is None

    # a single probe_count value is duplicated (Klipper's parse_config_pair)
    screen.printer.config["bed_mesh"] = {
        "mesh_min": "10,10",
        "mesh_max": "200,200",
        "probe_count": "5",
    }
    grid = panel._build_live_grid()
    assert (grid["x_count"], grid["y_count"]) == (5, 5)
    assert grid["x_dist"] == pytest.approx(47.5)
    assert (grid["max_x"], grid["max_y"]) == pytest.approx((200.0, 200.0))


def test_build_live_grid_floors_spacing_below_configured_max():
    """Klipper floors the spacing to 0.01mm, so the outermost probed point can
    sit below the configured mesh_max -- the partial bounds must follow the
    probed extent, not the config."""
    screen, panel, _ = _build_panel()
    screen.printer.config["bed_mesh"] = {
        "mesh_min": "10,10",
        "mesh_max": "200.05,200.05",
        "probe_count": "3,3",
    }
    grid = panel._build_live_grid()
    # floor(190.05 / 2 * 100) / 100 = 95.02
    assert grid["x_dist"] == pytest.approx(95.02)
    assert grid["max_x"] == pytest.approx(200.04)
    assert grid["max_y"] == pytest.approx(200.04)


def test_parse_probe_count_mirrors_klipper():
    parse = Panel._parse_probe_count
    assert tuple(parse("3")) == (3, 3)
    assert tuple(parse("3,5")) == (3, 5)
    assert tuple(parse(5)) == (5, 5)
    # counts below 3 or unparseable are config errors in Klipper
    assert tuple(parse("2,3")) == (None, None)
    assert tuple(parse("3,2")) == (None, None)
    assert tuple(parse("abc")) == (None, None)
    assert tuple(parse("3.5")) == (None, None)
    assert tuple(parse("3,5,7")) == (None, None)


@pytest.mark.parametrize(
    "config",
    [
        {"mesh_min": "100,10", "mesh_max": "10,200"},  # max <= min
        {"mesh_min": "10,10", "mesh_max": "10.5,10.5"},  # spacing < 1mm
        {"mesh_min": "10,10", "mesh_max": "200,200", "probe_count": "2,3"},
        {"mesh_min": "10,10", "mesh_max": "200,200", "probe_count": "abc"},
        {"mesh_min": "10,10", "mesh_max": "200,200", "probe_count": "3,5,7"},
        {"probe_count": "3,3"},  # no bounds at all
        {"mesh_min": "10,10,10", "mesh_max": "200,200"},  # wrong component count
    ],
)
def test_build_live_grid_rejects_degenerate_config(config):
    screen, panel, _ = _build_panel()
    screen.printer.config["bed_mesh"] = config
    assert panel._build_live_grid() is None


def test_build_live_grid_without_section():
    screen, panel, _ = _build_panel()
    del screen.printer.config["bed_mesh"]
    assert panel._build_live_grid() is None


def test_build_live_grid_round():
    """Round bed: the grid spans origin +/- (count // 2) * spacing, which is
    also the extent the final mesh status reports (the axis-extreme grid points
    lie on the circle edge and are always probed)."""
    screen, panel, _ = _build_panel({"mesh_radius": "50", "mesh_origin": "100,100"})
    grid = panel._build_live_grid()
    assert (grid["x_count"], grid["y_count"]) == (5, 5)  # round_probe_count default
    # floor(2 * 50 / 4 * 100) / 100 = 25.0
    assert grid["x_dist"] == pytest.approx(25.0)
    assert grid["y_dist"] == pytest.approx(25.0)
    assert grid["radius"] == pytest.approx(50.0)
    assert grid["origin"] == pytest.approx((100.0, 100.0))
    assert (grid["min_x"], grid["min_y"]) == pytest.approx((50.0, 50.0))
    assert (grid["max_x"], grid["max_y"]) == pytest.approx((150.0, 150.0))

    # the radius is floored to 0.1mm like Klipper does
    screen.printer.config["bed_mesh"] = {"mesh_radius": "50.07"}
    assert panel._build_live_grid()["radius"] == pytest.approx(50.0)

    # mesh_radius takes precedence over mesh_min/mesh_max
    screen.printer.config["bed_mesh"] = {
        "mesh_radius": "40",
        "mesh_origin": "110,105",
        "mesh_min": "0,0",
        "mesh_max": "999,999",
    }
    grid = panel._build_live_grid()
    assert grid["radius"] == pytest.approx(40.0)
    assert grid["origin"] == pytest.approx((110.0, 105.0))
    # spacing floor(2 * 40 / 4 * 100) / 100 = 20.0, new_r = 2 * 20 = 40
    assert (grid["min_x"], grid["min_y"]) == pytest.approx((70.0, 65.0))
    assert (grid["max_x"], grid["max_y"]) == pytest.approx((150.0, 145.0))

    # without mesh_origin the bed is centered on (0, 0)
    screen.printer.config["bed_mesh"] = {"mesh_radius": "50"}
    grid = panel._build_live_grid()
    assert grid["origin"] == pytest.approx((0.0, 0.0))
    assert (grid["min_x"], grid["min_y"]) == pytest.approx((-50.0, -50.0))


@pytest.mark.parametrize(
    "config",
    [
        {"mesh_radius": "50", "round_probe_count": "4"},  # must be odd
        {"mesh_radius": "50", "round_probe_count": "2"},  # minimum 3
        {"mesh_radius": "1"},  # spacing floor(2/4*100)/100 = 0.5 < 1
        {"mesh_radius": "0"},
        {"mesh_radius": "-5"},
        {"mesh_radius": "50", "mesh_origin": "100,100,5"},  # wrong component count
    ],
)
def test_build_live_grid_rejects_invalid_round_config(config):
    screen, panel, _ = _build_panel()
    screen.printer.config["bed_mesh"] = config
    assert panel._build_live_grid() is None


# ---------------------------------------------------------------------------
# 2. Probe points fill the partial mesh
# ---------------------------------------------------------------------------


def test_probe_points_fill_partial_mesh():
    screen, panel, klipper = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _pump()
    assert panel.calibrating
    assert klipper.scripts[-1] == "BED_MESH_CALIBRATE"
    assert klipper.response_callback is not None

    partial = panel._partial_mesh
    assert len(partial) == 3 and all(len(row) == 3 for row in partial)
    assert all(v is None for row in partial for v in row)

    _probe(panel, 105.0, 105.0, -0.123456)
    assert partial[1][1] == pytest.approx(-0.123456)
    _probe(panel, 10.0, 10.0, 0.1)
    assert partial[0][0] == pytest.approx(0.1)
    # everything else is still unprobed
    assert _filled_cells(partial) == {(0, 0), (1, 1)}

    # the partial bounds fed to the widget match the probed extent
    bedmap = panel.labels["map"]
    assert bedmap.mesh_min == pytest.approx((10.0, 10.0))
    assert bedmap.mesh_max == pytest.approx((200.0, 200.0))


def test_serpentine_probe_order_keeps_matrix_orientation():
    """Klipper probes row by row, alternating x direction (row 0 ascending,
    row 1 descending, ...).  Whatever the message order, the partial matrix
    must come out as Klipper's probed_matrix: [y_row][x], rows ascending-y,
    columns ascending-x -- and the widget renders it top row = max Y."""
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    # z = row * 100 + col identifies every cell unambiguously
    for i in range(3):
        cols = range(3) if i % 2 == 0 else (2, 1, 0)
        for j in cols:
            _probe(panel, 10.0 + 95.0 * j, 10.0 + 95.0 * i, float(i * 100 + j))
    expected = [[float(i * 100 + j) for j in range(3)] for i in range(3)]
    assert panel._partial_mesh == expected
    # no inversion: the widget shows the matrix reversed (top = max y)
    assert panel.labels["map"].bm == list(reversed(expected))


def test_repeated_probes_of_one_point_keep_latest_sample():
    """Klipper probes each mesh point "samples" times (and retries when the
    samples exceed tolerance); repeats land on the same cell, so the latest
    measurement simply wins."""
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)
    # repeat probes of the same point, jittered within the message rounding
    _probe(panel, 105.002, 104.998, 0.12)
    _probe(panel, 104.997, 105.003, 0.09)
    # a genuinely different point is still added separately
    _probe(panel, 10.0, 10.0, 0.2)
    partial = panel._partial_mesh
    assert partial[1][1] == pytest.approx(0.09)
    assert partial[0][0] == pytest.approx(0.2)
    assert _filled_cells(partial) == {(0, 0), (1, 1)}


def test_probe_positions_within_message_rounding_are_accepted():
    """The probe message rounds coordinates to 0.001mm, so a point Klipper
    probed exactly on the grid can be reported a fraction off it."""
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.001, 104.999, 0.1)
    assert panel._partial_mesh[1][1] == pytest.approx(0.1)


@pytest.mark.parametrize(
    "x,y",
    [
        (52.0, 10.0),  # rounds into column 0, but 42mm away from it
        (107.0, 10.0),  # rounds into column 1, but 2mm away from it
        (205.0, 10.0),  # rounds into column 2, beyond the grid edge
        (10.0, 7.0),  # rounds into row 0, below the grid
        (98.0, 112.0),  # between four grid points
    ],
)
def test_probes_not_on_the_grid_are_rejected(x, y):
    """Z_TILT_ADJUST/QUAD_GANTRY_LEVEL and faulty-region substitute points sit
    at arbitrary positions; rounding them into the nearest cell would
    overwrite real mesh values, so anything not within the message rounding
    tolerance of a grid position is dropped."""
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, x, y, 0.1)
    assert all(v is None for row in panel._partial_mesh for v in row)


def test_legacy_probe_format_converts_gcode_coordinates_with_offsets():
    """Klipper up to v0.13 emits "probe at X,Y is z=Z" with gcode coordinates;
    the panel converts them with the probe offsets, the same way bed_mesh's
    probe_finalize() builds the final mesh."""
    screen, panel, _ = _build_panel()
    screen.printer.config["probe"] = {
        "x_offset": "10.5",
        "y_offset": "-2.25",
        "z_offset": "0.4",
    }
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._probe_offsets == (10.5, -2.25, 0.4)
    # gcode (94.5, 107.25) + offsets = bed (105.0, 105.0) -> cell (1, 1);
    # unconverted, the gcode coordinates would not be on the grid at all.
    _probe(panel, 94.5, 107.25, -0.5, legacy=True)
    partial = panel._partial_mesh
    assert partial[1][1] == pytest.approx(-0.9)  # z = reported z - z_offset
    assert _filled_cells(partial) == {(1, 1)}


def test_legacy_probe_format_without_probe_section():
    screen, panel, _ = _build_panel()
    screen.printer.config.pop("probe", None)
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._probe_offsets == (0.0, 0.0, 0.0)
    _probe(panel, 105.0, 105.0, -0.5, legacy=True)
    assert panel._partial_mesh[1][1] == pytest.approx(-0.5)


def test_probe_offsets_fall_back_to_bltouch_section():
    screen, panel, _ = _build_panel()
    screen.printer.config.pop("probe", None)
    screen.printer.config["bltouch"] = {"x_offset": "2.0", "z_offset": "-0.42"}
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._probe_offsets == (2.0, 0.0, -0.42)


def test_probe_offsets_fall_back_to_eddy_section():
    screen, panel, _ = _build_panel()
    screen.printer.config.pop("probe", None)
    screen.printer.config.pop("bltouch", None)
    screen.printer.config["probe_eddy_current"] = {
        "x_offset": "1.0",
        "y_offset": "2.0",
        "z_offset": "0.05",
    }
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._probe_offsets == (1.0, 2.0, 0.05)


def test_probe_messages_parsed_with_and_without_klipper_prefix():
    """Regression test for the "// " prefix.

    Klipper's respond_info() prepends "// " to every message and Moonraker
    forwards it verbatim, so real probe points arrive prefixed.  The parser
    must accept both the prefixed wire format and a bare (prefix-stripped)
    message, for the current and the legacy format alike."""
    screen, panel, _ = _build_panel()
    # drop the default probe offsets so the legacy format converts 1:1
    screen.printer.config.pop("probe", None)
    panel.calibrate_mesh(panel.buttons["calib"])
    cases = [
        ("// probe: at 10.000,10.000 bed will contact at z=0.100000", (0, 0)),
        ("probe: at 105.000,10.000 bed will contact at z=0.100000", (0, 1)),
        ("//probe: at 200.000,10.000 bed will contact at z=0.100000", (0, 2)),
        ("// probe at 10.000,105.000 is z=0.200000", (1, 0)),
        ("probe at 10.000,200.000 is z=0.200000", (2, 0)),
    ]
    for message, (row, col) in cases:
        panel.process_update("notify_gcode_response", message)
        assert panel._partial_mesh[row][col] is not None, message
    assert _filled_cells(panel._partial_mesh) == {(0, 0), (0, 1), (0, 2), (1, 0), (2, 0)}


def test_probe_status_responses_are_not_plot_points():
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    for message in (
        "probe: open",
        "probe: TRIGGERED",
        "Probe samples exceed tolerance. Retrying...",
        "Bed has not been probed",
        "Bed mesh calibration completed.",
    ):
        panel.process_update("notify_gcode_response", message)
    assert all(v is None for row in panel._partial_mesh for v in row)


def test_probe_messages_ignored_outside_calibration():
    screen, panel, klipper = _build_panel()
    # No calibration running: probe messages (e.g. from a manual PROBE on the
    # console) must not plot anything.
    _probe(panel, 105.0, 105.0, 0.1)
    assert panel._partial_mesh is None

    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)
    assert panel._partial_mesh[1][1] == pytest.approx(0.1)

    # after the script responded, late probe messages are ignored again
    klipper.response_callback({"jsonrpc": "2.0", "result": None, "id": 1})
    _probe(panel, 10.0, 10.0, 0.2)
    assert panel._partial_mesh is None


# ---------------------------------------------------------------------------
# 3. Round beds: only the cells inside the circle are probed
# ---------------------------------------------------------------------------


def test_round_bed_probes_only_cells_inside_circle():
    """radius 50, origin (100, 100), count 5: the 5x5 grid spans 50..150 with
    spacing 25, and exactly 13 of its 25 points lie inside the circle.  The
    other 12 cells stay None, like the replicated corners of the final round
    mesh."""
    screen, panel, _ = _build_panel({"mesh_radius": "50", "mesh_origin": "100,100"})
    panel.calibrate_mesh(panel.buttons["calib"])
    partial = panel._partial_mesh
    assert len(partial) == 5 and all(len(row) == 5 for row in partial)

    in_circle = [
        (100, 100),  # center
        (75, 100),
        (125, 100),
        (100, 75),
        (100, 125),
        (50, 100),  # on the circle edge
        (150, 100),
        (100, 50),
        (100, 150),
        (75, 75),
        (125, 75),
        (75, 125),
        (125, 125),
    ]
    for n, (x, y) in enumerate(in_circle):
        _probe(panel, x, y, 0.01 * (n + 1))
    # strays that must be rejected
    _probe(panel, 50, 50, 0.5)  # a grid point, but outside the circle
    _probe(panel, 150, 150, 0.5)  # a grid point, but outside the circle
    _probe(panel, 55, 55, 0.5)  # not on the grid at all
    _probe(panel, 25, 100, 0.5)  # outside the grid bounds

    assert len(_filled_cells(partial)) == 13
    assert partial[2][2] == pytest.approx(0.01)  # center (100, 100)
    assert partial[2][4] == pytest.approx(0.07)  # (150, 100), on the edge
    assert partial[1][1] == pytest.approx(0.10)  # (75, 75)
    # the four square corners are never probed
    assert partial[0][0] is None
    assert partial[0][4] is None
    assert partial[4][0] is None
    assert partial[4][4] is None


def test_round_bed_partial_bounds_match_klipper_status_bounds():
    """The partial mesh reports origin +/- (count // 2) * spacing as its
    bounds -- exactly the extent the final round mesh status reports, so the
    axis labels do not jump when calibration completes."""
    screen, panel, _ = _build_panel({"mesh_radius": "50", "mesh_origin": "100,100"})
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 100.0, 100.0, 0.1)
    bedmap = panel.labels["map"]
    assert bedmap.mesh_min == pytest.approx((50.0, 50.0))
    assert bedmap.mesh_max == pytest.approx((150.0, 150.0))


# ---------------------------------------------------------------------------
# 4. Calibration lifecycle
# ---------------------------------------------------------------------------


def test_calibration_lifecycle_toggles_map_calibrating_flag():
    screen, panel, klipper = _build_panel()
    bedmap = panel.labels["map"]
    assert not bedmap.calibrating

    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel.calibrating and bedmap.calibrating

    # a successful script response ends the calibration...
    klipper.response_callback({"jsonrpc": "2.0", "result": None, "id": 1})
    assert not panel.calibrating and not bedmap.calibrating

    # ...and the next one starts it again
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel.calibrating and bedmap.calibrating
    # a final mesh status is an equally authoritative end signal
    panel.process_update(
        "notify_status_update", {"bed_mesh": {"probed_matrix": [[0.1, 0.2], [0.3, 0.4]]}}
    )
    assert not panel.calibrating and not bedmap.calibrating


def test_failed_calibration_reverts_to_no_mesh_message():
    screen, panel, klipper = _build_panel()
    bedmap = panel.labels["map"]
    data_idle, _ = _render(bedmap)  # "No mesh has been loaded"

    panel.calibrate_mesh(panel.buttons["calib"])
    data_calibrating, _ = _render(bedmap)  # "Calibrating"
    assert data_idle != data_calibrating
    _probe(panel, 105.0, 105.0, 0.1)
    data_partial, _ = _render(bedmap)
    assert data_calibrating != data_partial

    # a JSON-RPC error means no final mesh status will ever arrive
    klipper.response_callback({"jsonrpc": "2.0", "error": {"message": "Probe fail"}, "id": 7})
    assert not panel.calibrating and not bedmap.calibrating
    assert panel._live_grid is None and panel._partial_mesh is None
    assert bedmap.bm is None
    # the map is back to "No mesh has been loaded"
    data_failed, _ = _render(bedmap)
    assert data_failed == data_idle

    # and nothing is plotted into the dead calibration anymore
    _probe(panel, 105.0, 105.0, 0.2)
    assert panel._partial_mesh is None


def test_final_mesh_status_replaces_partial_mesh():
    screen, panel, klipper = _build_panel()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.5)  # a value the final mesh will overwrite
    assert panel._partial_mesh[1][1] == pytest.approx(0.5)

    matrix = [[0.01, 0.02, 0.03], [0.04, 0.05, 0.06], [0.07, 0.08, 0.09]]
    screen.printer.set_stat(
        "bed_mesh",
        {
            "profile_name": "default",
            "profiles": ["default"],
            "mesh_min": [10.0, 10.0],
            "mesh_max": [200.0, 200.0],
            "probed_matrix": matrix,
            "mesh_matrix": matrix,
        },
    )
    panel.process_update("notify_status_update", {"bed_mesh": screen.printer.data["bed_mesh"]})
    _pump()

    assert not panel.calibrating
    assert panel._live_grid is None and panel._partial_mesh is None
    # the final mesh replaced the partial one (top row = max y)
    assert bedmap.bm == [[0.07, 0.08, 0.09], [0.04, 0.05, 0.06], [0.01, 0.02, 0.03]]
    assert bedmap.bm[1][1] == pytest.approx(0.05)


def test_success_response_keeps_partial_mesh_until_final_status():
    """On success the final mesh status arrives through process_update(); the
    response callback must not clobber the partial mesh still on screen."""
    screen, panel, klipper = _build_panel()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)
    partial_display = [list(row) for row in bedmap.bm]

    klipper.response_callback({"jsonrpc": "2.0", "result": None, "id": 7})
    assert not panel.calibrating
    assert bedmap.bm is not None
    assert bedmap.bm == partial_display


def test_empty_matrix_status_does_not_end_calibration():
    """The bed_mesh status always carries the matrix keys; an empty matrix
    (e.g. a status snapshot after a websocket reconnect) must not end the
    live calibration, but a real matrix still does."""
    screen, panel, klipper = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)
    panel.process_update(
        "notify_status_update", {"bed_mesh": {"probed_matrix": [[]], "mesh_matrix": [[]]}}
    )
    assert panel.calibrating
    assert panel._partial_mesh[1][1] == pytest.approx(0.1)
    panel.process_update(
        "notify_status_update",
        {"bed_mesh": {"probed_matrix": [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6], [0.7, 0.8, 0.9]]}},
    )
    assert not panel.calibrating


def test_start_calibration_resets_stale_state():
    """A new calibration starts from a clean slate: cells from a previous run
    are dropped, and a config whose grid cannot be derived plots nothing
    instead of reusing stale coordinates."""
    screen, panel, _ = _build_panel()
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)
    assert panel._partial_mesh[1][1] == pytest.approx(0.1)

    # a new calibration whose config has no usable grid
    screen.printer.config["bed_mesh"] = {"probe_count": "3,3"}
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._live_grid is None
    assert panel._partial_mesh is None
    # probe points are ignored rather than accepted against stale coordinates
    _probe(panel, 105.0, 105.0, 0.1)
    assert panel._partial_mesh is None

    # a valid config again: the matrix is fresh (all None), not reused
    screen.printer.config["bed_mesh"] = {
        "mesh_min": "10,10",
        "mesh_max": "200,200",
        "probe_count": "3,3",
    }
    panel.calibrate_mesh(panel.buttons["calib"])
    assert panel._partial_mesh == [[None, None, None] for _ in range(3)]


# ---------------------------------------------------------------------------
# 5. Staged calibration placeholder ("Homing" / "Leveling" / "Calibrating")
# ---------------------------------------------------------------------------


def test_calibration_stages_track_the_running_script():
    """The map placeholder names the stage that is actually running: "Homing"
    while G28 runs, "Leveling" while Z_TILT_ADJUST / QUAD_GANTRY_LEVEL run,
    then "Calibrating" for BED_MESH_CALIBRATE.  All scripts are queued at
    once; each response advances the placeholder to the stage running next."""
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    # queued in the order Klipper executes them
    assert klipper.scripts == ["G28", "Z_TILT_ADJUST", "QUAD_GANTRY_LEVEL", "BED_MESH_CALIBRATE"]
    # G28 is running -> "Homing"
    assert bedmap.calibrating == "Homing"
    # G28 done -> Z_TILT_ADJUST runs -> "Leveling"
    assert klipper.respond("G28")
    assert bedmap.calibrating == "Leveling"
    # Z_TILT_ADJUST done -> QUAD_GANTRY_LEVEL runs -> still "Leveling"
    assert klipper.respond("Z_TILT_ADJUST")
    assert bedmap.calibrating == "Leveling"
    # QUAD_GANTRY_LEVEL done -> BED_MESH_CALIBRATE runs -> "Calibrating"
    assert klipper.respond("QUAD_GANTRY_LEVEL")
    assert bedmap.calibrating == "Calibrating"
    # BED_MESH_CALIBRATE done -> calibration ends
    assert klipper.respond("BED_MESH_CALIBRATE")
    assert not panel.calibrating and not bedmap.calibrating


def test_calibration_starts_at_leveling_when_already_homed():
    screen, panel, klipper = _build_panel(homed=True, leveling=True)
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    assert klipper.scripts == ["Z_TILT_ADJUST", "QUAD_GANTRY_LEVEL", "BED_MESH_CALIBRATE"]
    assert bedmap.calibrating == "Leveling"
    assert klipper.respond("Z_TILT_ADJUST")
    assert bedmap.calibrating == "Leveling"
    assert klipper.respond("QUAD_GANTRY_LEVEL")
    assert bedmap.calibrating == "Calibrating"


def test_calibration_skips_leveling_when_already_applied():
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    screen.printer.set_stat("z_tilt", {"applied": True})
    screen.printer.set_stat("quad_gantry_level", {"applied": True})
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    assert klipper.scripts == ["G28", "BED_MESH_CALIBRATE"]
    assert bedmap.calibrating == "Homing"
    assert klipper.respond("G28")
    assert bedmap.calibrating == "Calibrating"


def test_calibration_placeholder_is_calibrating_without_pre_scripts():
    """Default environment: homed, no leveling commands -> the sequence is a
    single BED_MESH_CALIBRATE and the placeholder starts at "Calibrating"."""
    screen, panel, klipper = _build_panel()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    assert klipper.scripts == ["BED_MESH_CALIBRATE"]
    assert bedmap.calibrating == "Calibrating"


def test_only_bed_mesh_calibrate_carries_the_busy_widget():
    """The pre-scripts are sent without the button widget (an explicit
    set_sensitive(False) keeps the button busy for the whole sequence, and a
    mid-chain re-enable would allow a double-click), while BED_MESH_CALIBRATE
    carries the widget so its response re-enables the button."""
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    button = panel.buttons["calib"]
    panel.calibrate_mesh(button)
    widgets = {script: widget for script, widget, _cb in klipper.callbacks}
    assert widgets["G28"] is None
    assert widgets["Z_TILT_ADJUST"] is None
    assert widgets["QUAD_GANTRY_LEVEL"] is None
    assert widgets["BED_MESH_CALIBRATE"] is button


def test_each_stage_renders_a_distinct_placeholder():
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    homing, _ = _render(bedmap)  # "Homing"
    assert klipper.respond("G28")
    leveling, _ = _render(bedmap)  # "Leveling"
    assert klipper.respond("Z_TILT_ADJUST")
    assert klipper.respond("QUAD_GANTRY_LEVEL")
    calibrating, _ = _render(bedmap)  # "Calibrating"
    assert homing != leveling
    assert leveling != calibrating
    assert homing != calibrating


def test_failed_pre_script_keeps_sequence_and_bmc_reply_ends_it():
    """A pre-script error does not derail the sequence: the queued scripts
    keep running in Klipper, and the BED_MESH_CALIBRATE reply stays the
    authoritative end signal (here a failure -> back to the idle placeholder)."""
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    # G28 fails, but the sequence continues
    assert klipper.respond(
        "G28", result={"jsonrpc": "2.0", "error": {"message": "home fail"}, "id": 1}
    )
    assert bedmap.calibrating == "Leveling"
    assert klipper.respond("Z_TILT_ADJUST")
    assert klipper.respond("QUAD_GANTRY_LEVEL")
    assert bedmap.calibrating == "Calibrating"
    # BED_MESH_CALIBRATE fails -> calibration ends, back to the idle placeholder
    assert klipper.respond(
        "BED_MESH_CALIBRATE",
        result={"jsonrpc": "2.0", "error": {"message": "probe fail"}, "id": 7},
    )
    assert not panel.calibrating and not bedmap.calibrating
    assert bedmap.bm is None


def test_late_stage_response_after_calibration_end_is_ignored():
    """Once the calibration has ended (final mesh status), a pre-script
    response landing afterwards must not resurrect the placeholder."""
    screen, panel, klipper = _build_panel(homed=False, leveling=True)
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    # the final mesh status ends the calibration
    panel.process_update(
        "notify_status_update", {"bed_mesh": {"probed_matrix": [[0.1, 0.2], [0.3, 0.4]]}}
    )
    assert not panel.calibrating and not bedmap.calibrating
    # a pre-script response that lands afterwards is stale
    assert klipper.respond("G28")
    assert not bedmap.calibrating
    assert panel._partial_mesh is None


def test_create_profile_calibrates_before_saving_when_no_mesh_loaded():
    """create_profile() on a printer with no loaded mesh calibrates first.
    The whole sequence is sent at once in execution order, so BED_MESH_CALIBRATE
    (and any pre-scripts) are queued before BED_MESH_PROFILE SAVE -- Klipper
    then saves the freshly calibrated mesh, not a stale/empty one."""
    screen, panel, klipper = _build_panel(homed=False)
    assert panel.active_mesh is None

    class _SaveButton:
        """Stands in for the Save button; create_profile() only calls
        set_sensitive() on the widget it passes to calibrate_mesh()."""

        def set_sensitive(self, value):
            pass

    panel.show_create_profile(None)
    panel.labels["profile_name"].set_text("my_mesh")
    panel.create_profile(_SaveButton())
    assert klipper.scripts == ["G28", "BED_MESH_CALIBRATE", "BED_MESH_PROFILE SAVE=my_mesh"]


# ---------------------------------------------------------------------------
# 6. screen.py response-callback semantics
# ---------------------------------------------------------------------------


def test_action_response_invokes_callback_then_reenables():
    """screen.py keeps the busy-widget semantics while also invoking the
    optional response callback (callback first, then re-enable)."""
    from screen import KlipperScreen

    events = []

    class _Stub:
        def enable_widget(self, *args):
            events.append(("enable", args))

    result = {"jsonrpc": "2.0", "result": None, "id": 7}
    KlipperScreen._action_response(
        _Stub(),
        result,
        "printer.gcode.script",
        {"script": "BED_MESH_CALIBRATE"},
        lambda r: events.append(("callback", r)),
        "the-widget",
    )
    assert events == [("callback", result), ("enable", ("the-widget",))]


def test_action_response_reenables_widget_even_if_callback_raises():
    """A bug in a caller's response callback must not leave the busy widget
    stuck disabled: enable_widget() runs in a finally block."""
    from screen import KlipperScreen

    events = []

    class _Stub:
        def enable_widget(self, *args):
            events.append(("enable", args))

    def _boom(_result):
        raise RuntimeError("callback bug")

    with pytest.raises(RuntimeError):
        KlipperScreen._action_response(
            _Stub(),
            {"jsonrpc": "2.0", "result": None, "id": 7},
            "printer.gcode.script",
            {"script": "BED_MESH_CALIBRATE"},
            _boom,
            "the-widget",
        )
    assert events == [("enable", ("the-widget",))]


# ---------------------------------------------------------------------------
# 7. Rendering: the partial mesh reaches the canvas
# ---------------------------------------------------------------------------


def test_calibrating_placeholder_then_partial_mesh():
    screen, panel, _ = _build_panel()
    bedmap = panel.labels["map"]
    assert bedmap.bm is None and not bedmap.calibrating

    data_idle, _ = _render(bedmap)
    panel.calibrate_mesh(panel.buttons["calib"])
    assert bedmap.calibrating and bedmap.bm is None
    data_calibrating, _ = _render(bedmap)
    # "Calibrating" replaces "No mesh has been loaded" while calibrating
    assert data_idle != data_calibrating

    # the first probe point replaces the placeholder with the partial mesh
    _probe(panel, 105.0, 105.0, 0.1)
    assert bedmap.bm is not None
    data_partial, _ = _render(bedmap)
    assert data_calibrating != data_partial


def test_partial_mesh_renders_probed_cells_only():
    screen, panel, _ = _build_panel()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 105.0, 105.0, 0.1)  # matrix (1, 1) -> display (1, 1)
    _probe(panel, 10.0, 10.0, -0.1)  # matrix (0, 0) -> display (2, 0)

    data, stride = _render(bedmap)
    rows = cols = 3

    # probed cell: colorbar(0.1) is red-dominant and fully opaque
    x, y = _cell_pixel(bedmap, 1, 1, rows, cols)
    r, g, b, a = _pixel(data, stride, x, y)
    assert a == 255
    assert r > 200 and g < r

    # probed cell with a negative value: blue-dominant
    x, y = _cell_pixel(bedmap, 2, 0, rows, cols)
    r, g, b, a = _pixel(data, stride, x, y)
    assert a == 255
    assert b > 200 and r < b

    # every unprobed cell stays blank -- nothing is drawn into it
    for i in range(rows):
        for j in range(cols):
            if (i, j) in ((1, 1), (2, 0)):
                continue
            x, y = _cell_pixel(bedmap, i, j, rows, cols)
            assert _pixel(data, stride, x, y)[3] == 0


def test_full_partial_mesh_renders_identically_to_final_mesh():
    """A completely probed partial mesh must render byte-identically to the
    final mesh status: same cells, same colors, same axis labels."""
    screen, panel, _ = _build_panel()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    zmat = [[0.05, -0.1, 0.15], [-0.2, 0.0, 0.2], [0.1, -0.05, -0.15]]
    # feed every grid point in Klipper's serpentine order
    for i in range(3):
        cols = range(3) if i % 2 == 0 else (2, 1, 0)
        for j in cols:
            _probe(panel, 10.0 + 95.0 * j, 10.0 + 95.0 * i, zmat[i][j])
    assert _filled_cells(panel._partial_mesh) == {(i, j) for i in range(3) for j in range(3)}
    data_partial, _ = _render(bedmap)

    # the final mesh status arrives with the same values
    screen.printer.set_stat(
        "bed_mesh",
        {
            "profile_name": "default",
            "profiles": ["default"],
            "mesh_min": [10.0, 10.0],
            "mesh_max": [200.0, 200.0],
            "probed_matrix": zmat,
            "mesh_matrix": zmat,
        },
    )
    panel.process_update("notify_status_update", {"bed_mesh": screen.printer.data["bed_mesh"]})
    _pump()
    data_final, _ = _render(bedmap)
    assert data_partial == data_final


def test_partial_mesh_reapplies_inversion_on_every_update():
    """update_bm() consumes the inversion flags; _show_partial_mesh() must
    re-apply the transform before every update so repeated live updates keep
    a consistent orientation (here: double inversion == 180 degree rotation)."""
    screen, panel, _ = _build_panel()
    screen._config.set("main", "invert_x", "True")
    screen._config.set("main", "invert_y", "True")

    class _PrinterCfg:
        def getint(self, key, fallback=0):
            return 0

    panel.ks_printer_cfg = _PrinterCfg()
    bedmap = panel.labels["map"]
    panel.calibrate_mesh(panel.buttons["calib"])
    _probe(panel, 10.0, 10.0, 0.1)  # matrix cell (0, 0)
    first = [list(row) for row in bedmap.bm]
    _probe(panel, 200.0, 200.0, 0.2)  # matrix cell (2, 2)

    # The transform is re-applied on every update: the first point keeps its
    # display position instead of being flipped a second time.
    assert first[0][2] == pytest.approx(0.1)
    assert bedmap.rotation == 180
    # Both inversion flags flip the default (y-up) display by 180 degrees:
    # y grows downwards and x grows leftwards, i.e. the matrix keeps its row
    # order but every row is mirrored.
    assert bedmap.bm == [row[::-1] for row in panel._partial_mesh]
    assert bedmap.bm[2][0] == pytest.approx(0.2)
    assert bedmap.bm[0][2] == pytest.approx(0.1)
