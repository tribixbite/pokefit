"""Pieces printed by object, each primed on its own pillar (pokefit/seqprint.py, pipeline by-object plates)."""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

from pokefit import pipeline as pl
from pokefit import seqprint as sq
from pokefit.model3mf import Part, PlateObject


def test_pillar_bands_one_cell_per_filament_up_to_the_last_change() -> None:
    # Layers 0.2..1.0: one filament, then two, then one again; the last two layers print filament 1 (T0) alone.
    tools = {0.2: {0}, 0.4: {0, 3}, 0.6: {3}, 0.8: {0}, 1.0: {0}}
    cells, bands = sq.pillar_bands(tools, 0.2)
    assert cells == [1, 4]
    assert len(bands) == 4                       # up to 0.8, where the filament last changes (3 -> 0)
    # A cell whose filament a layer does not print takes one it does (no extra change).
    assert [b.fils for b in bands] == [[1, 1], [1, 4], [4, 4], [1, 1]]
    # Band edges sit a quarter layer above each layer's top, the first from the bed.
    assert bands[0].z0 == 0.0
    assert bands[0].z1 == pytest.approx(0.25)
    assert bands[-1].z1 == pytest.approx(0.85)


def test_no_pillar_for_one_filament() -> None:
    tools = {0.2: {2}, 0.4: {2}}
    assert not sq.needs_pillar(tools)
    assert sq.pillar_bands(tools, 0.2) == ([], [])
    assert sq.needs_pillar({0.2: {2}, 0.4: {1}})


def test_pillar_parts_are_full_infill_boxes_per_run() -> None:
    cells, bands = sq.pillar_bands({0.2: {0}, 0.4: {0, 1}, 0.6: {1}}, 0.2)
    parts = sq.pillar_parts(cells, bands, np.array([10.0, 20.0, 0.0]))
    # Cell 1: filament 1, 1, then 2 (filler) = 2 runs; cell 2: filament 1 (filler), 2, 2 = 2 runs.
    assert len(parts) == 4
    assert all(p.settings == sq.PILLAR_SETTINGS for p in parts)
    v = np.vstack([p.vertices for p in parts])
    assert v.min(axis=0) == pytest.approx([10.0, 20.0, 0.0])
    assert v.max(axis=0) == pytest.approx([10.0 + 2 * sq.CELL, 20.0 + sq.CELL, 0.65])
    for p in parts:
        assert trimesh.Trimesh(p.vertices, p.faces).is_watertight


def test_cells_hold_bambus_prime_and_are_solid_only_where_a_change_primes() -> None:
    # 45 mm³ of prime in one 0.2 mm layer: 15 mm cells; the settings' prime volume rules, within CELL_RANGE.
    assert sq.cell_size(None, 0.2) == pytest.approx(15.0)
    assert sq.cell_size({"filament_prime_volume": ["20", "30"]}, 0.2) == pytest.approx(30 ** 0.5 / 0.2 ** 0.5)
    assert sq.cell_size({"filament_prime_volume": ["200"]}, 0.2) == sq.CELL_RANGE[1]
    assert sq.grid_shape(5) == (3, 2) and sq.grid_shape(4) == (2, 2) and sq.grid_shape(1) == (1, 1)
    # Layer orders (0-based T): 0.2 prints T0 then T3, 0.4 T3 then T0, 0.6 T0, 0.8 T3.
    orders = {0.2: [0, 3], 0.4: [3, 0], 0.6: [0], 0.8: [3]}
    # Changes switch to: the first layer's start filament and T3; at 0.4 only T0 (T3 carried over); then T3 at 0.8.
    assert sq.primed_into(orders) == {0.2: {0, 3}, 0.4: {0}, 0.6: set(), 0.8: {3}}
    tools = {z: set(v) for z, v in orders.items()}
    cells, bands = sq.pillar_bands(tools, 0.2, orders)
    assert cells == [1, 4]
    assert [b.primed for b in bands] == [[True, True], [True, False], [False, False], [False, True]]
    parts = sq.pillar_parts(cells, bands, np.array([0.0, 0.0, 0.0]), 15.0)
    solid = [p for p in parts if p.settings == sq.PILLAR_SETTINGS]
    sparse = [p for p in parts if p.settings == sq.PILLAR_SPARSE]
    assert len(solid) + len(sparse) == len(parts) and solid and sparse
    # Cell 2 (filament 4 = T3): primed at 0.2 (solid), carried over at 0.4 (sparse), the filler T0 at 0.6 (sparse,
    # another filament: a new run), primed again at 0.8 (solid): 4 runs.
    assert len([p for p in parts if p.name.startswith(f"{sq.PILLAR_NAME} 2.")]) == 4
    v = np.vstack([p.vertices for p in parts])
    assert v.max(axis=0)[:2] == pytest.approx([30.0, 15.0])      # two cells side by side, 15 mm each
    assert sq.pillar_depth(5, 15.0) == 30.0
    assert sq.pillar_corner(np.array([4.0, 50.0, 0.0]), 0.0, 30.0) == pytest.approx([4.0, 50.0 - sq.OFFSET - 30.0, 0.0])


# A layer after a tool change: the piece's island, then the pillar's. Units retract differently (0.8 and 0.6 mm).
_LAYER = """; CHANGE_LAYER
; Z_HEIGHT: 0.4
T1
M624 AQ==
G1 X50 Y50 F60000
G1 Z.4
G1 E.8 F1800
G1 X51 Y50 E.1
G1 X51 Y51 E.1
G1 X50.5 Y51 E-.76
G1 E-.04 F1800
G1 X10 Y10 F60000
G1 E.8 F1800
G1 X11 Y10 E.1
G1 X11 Y11 E.1
G1 X10.5 Y11 E-.5
G1 E-.1 F1800
M625
; CHANGE_LAYER
; Z_HEIGHT: 0.6
"""
_BOX = [(9.0, 9.0, 12.0, 12.0)]


def _net_e(text: str) -> float:
    return sum(float(m.group(1)) for m in re.finditer(r"E(-?\.?\d[\d.]*)", text))


def test_reorder_moves_the_pillar_first_and_keeps_extrusion_balanced() -> None:
    assert sq.primed(_LAYER, _BOX) == (1, 0, 0)
    out, changes, primed = sq.reorder(_LAYER, _BOX)
    assert (changes, primed) == (1, 1)
    assert sq.primed(out, _BOX) == (1, 1, 0)
    lines = out.splitlines()
    first = next(ln for ln in lines[lines.index("M624 AQ=="):] if ln.startswith("G1 X") and " E" in ln)
    assert first.startswith("G1 X11 Y10")                 # the pillar's first extrusion comes first
    # The same filament goes through the nozzle, and the layer ends as retracted as before (0.6 mm).
    assert _net_e(out) == pytest.approx(_net_e(_LAYER))
    # The piece's island now unretracts what the pillar retracted.
    piece = lines.index("G1 X50 Y50 F60000")
    assert lines[piece + 2] == "G1 E0.6 F1800"
    assert lines.count("M625") == 1


def test_primed_counts_a_flushed_change_apart() -> None:
    flushed = _LAYER.replace("T1\n", "M620.10 A0 F299 L125.9 H0.4 T240 P220 S1\nT1\n")
    assert sq.primed(flushed, _BOX) == (1, 0, 1)
    l0 = _LAYER.replace("T1\n", "M620.10 A1 F299 L0 H0.4 T240 P220 S1\nT1\n")
    assert sq.primed(l0, _BOX) == (1, 0, 0)               # a nozzle switch with no flush (the failed prints)


def test_layer_tools_reads_the_start_filament_and_objects() -> None:
    text = ("M620.6 I2 H1\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; start printing object, unique label id: 7\n"
            "G1 X1 Y1 E.1\nT0\nG1 X2 Y2 E.1\n; stop printing object, unique label id: 7\n")
    assert sq.layer_tools(text) == {7: {0.2: {0, 2}}}
    assert sq.layer_orders(text) == {7: {0.2: [2, 0]}}


def test_rewrite_replaces_gcode_and_md5(tmp_path: Path) -> None:
    src = tmp_path / "a.gcode.3mf"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("Metadata/plate_1.gcode", "old\n")
        z.writestr("Metadata/plate_1.gcode.md5", "X")
        z.writestr("Metadata/slice_info.config", "<config/>")
    dst = tmp_path / "b.gcode.3mf"
    sq.rewrite(src, dst, "new\n")
    with zipfile.ZipFile(dst) as z:
        assert z.read("Metadata/plate_1.gcode") == b"new\n"
        assert z.read("Metadata/plate_1.gcode.md5").decode() == hashlib.md5(b"new\n").hexdigest().upper()
        assert z.read("Metadata/slice_info.config") == b"<config/>"


def test_clearance_from_printer_settings() -> None:
    assert sq.clearance({"extruder_clearance_max_radius": "60", "extruder_clearance_height_to_rod": "32.8"}) == (
        60 + sq.CLEARANCE_MARGIN, 32.8)
    assert sq.clearance(None) == (60 + sq.CLEARANCE_MARGIN, 32.8)


def _box_object(name: str, size: tuple[float, float, float], turn: np.ndarray | None = None) -> PlateObject:
    box = trimesh.creation.box(size)
    v = np.asarray(box.vertices) + [0.0, 0.0, size[2] / 2]
    return PlateObject(name, 1, [Part(name, 1, v, np.asarray(box.faces, np.int64))], [(0.0, 0.0)], turn)


def test_sequence_keeps_the_plate_order_unless_the_rod_needs_otherwise() -> None:
    body, flame = _box_object("body", (20, 20, 21.6)), _box_object("flame", (14, 10, 19.6))
    assert [o.name for o in pl._sequence_order([body, flame], 32.8)] == ["body", "flame"]
    tall = _box_object("tall", (20, 20, 40))
    assert [o.name for o in pl._sequence_order([tall, flame], 32.8)] == ["flame", "tall"]
    with pytest.raises(ValueError, match="clearance"):
        pl._sequence_order([tall, _box_object("tall2", (10, 10, 35)), flame], 32.8)


def test_pillar_stands_in_front_on_the_bed_and_rows_keep_the_gap() -> None:
    piece = _box_object("flame", (14, 10, 2.0))
    tools = {0.2: {0}, 0.4: {0, 1}, 0.6: {1}}
    piece.parts += pl._pillar(piece, tools, 0.2)
    lo, hi = pl._bed_extent(piece)
    assert lo[2] == pytest.approx(0.0)                     # on the bed (an unturned piece is not lifted)
    assert lo[1] == pytest.approx(-5 - sq.OFFSET - sq.CELL)
    other = _box_object("body", (20, 20, 3.0))
    gap = 62.0
    (x0, y0), (x1, y1) = pl._row_positions([other, piece], None, gap)
    # Placed as they stand, the boxes are moved by their centres: the gap between them is exactly `gap`.
    left_hi = x0 + 10
    right_lo = x1 + lo[0]
    assert right_lo - left_hi == pytest.approx(gap)
    assert y1 + (lo[1] + hi[1]) / 2 == pytest.approx(y0)


def test_copies_stand_in_a_grid_per_piece_and_the_groups_keep_the_gap() -> None:
    body, flame = _box_object("body", (18, 24, 22.5)), _box_object("flame", (20, 18, 19.7))
    gap = 72.0
    (b, f) = pl._group_positions([body, flame], None, gap, copies=4)
    assert pl.copy_grid(4) == (2, 2) and pl.copy_grid(3) == (2, 2) and pl.copy_grid(1) == (1, 1)
    assert len(b) == len(f) == 4
    # Within a group: two columns and two rows, PIECE_GAP between neighbours.
    xs, ys = sorted({x for x, _ in b}), sorted({y for _, y in b})
    assert xs[1] - xs[0] == pytest.approx(18 + pl.PIECE_GAP) and ys[1] - ys[0] == pytest.approx(24 + pl.PIECE_GAP)
    body.positions, flame.positions = b, f
    bx0, by0, bx1, by1 = pl._plate_box(body)
    fx0, _, fx1, _ = pl._plate_box(flame)
    assert (bx1 - bx0, by1 - by0) == (pytest.approx(2 * 18 + pl.PIECE_GAP), pytest.approx(2 * 24 + pl.PIECE_GAP))
    assert fx0 - bx1 == pytest.approx(gap)                  # the groups, not the copies, keep the clearance
    # One copy is the plain row.
    assert pl._group_positions([body, flame], None, gap) == [[xy] for xy in pl._row_positions([body, flame], None,
                                                                                                  gap)]
    with pytest.raises(ValueError, match="deep"):
        pl._group_positions([_box_object("tall", (20, 200, 5))], None, gap, copies=4)
