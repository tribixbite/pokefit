"""How a print lies on the bed (pokefit/printpose.py): turned so fewer layers mix colours, the figure itself upright."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from conftest import write_inline_3mf
from pokefit.model3mf import PRINT_TURN, Part, read_project, world_parts, write_project
from pokefit.pipeline import Params
from pokefit.printpose import choose, rotation, turned

# Bambu paint codes of a whole triangle: filament 1, 2, 3.
CODES = {1: "4", 2: "8", 3: "C"}
SETTINGS = {"layer_height": "0.2", "initial_layer_print_height": "0.2", "support_threshold_angle": "30",
            "nozzle_diameter": ["0.4", "0.4"], "printable_area": ["0x0", "256x0", "256x256", "0x256"]}


def striped_column() -> Part:
    """A 12 x 12 x 30 mm column in three colours side by side along X: upright, every layer holds all three."""
    box = trimesh.creation.box([12.0, 12.0, 30.0])
    for _ in range(4):
        box = box.subdivide()
    v = np.asarray(box.vertices, np.float64).copy()
    v[:, 2] -= v[:, 2].min()
    f = np.asarray(box.faces, np.int64)
    cx = v[f].mean(axis=1)[:, 0]
    band = np.digitize(cx, [-2.0, 2.0]) + 1                     # 1, 2, 3 across X
    extra = {i: f'paint_color="{CODES[int(b)]}"' for i, b in enumerate(band)}
    return Part("column", 1, v, f, extra, "normal_part")


def test_a_striped_column_lies_down_so_its_colours_print_in_bands() -> None:
    col = striped_column()
    pose = choose([col], 1, 3, SETTINGS)
    assert pose.auto and abs(pose.turn[1]) == 90 and pose.turn[0] == 0      # on its side: X (the stripes) up
    assert pose.changes < pose.upright_changes / 3
    assert pose.minutes < pose.upright_minutes
    assert pose.support_mm2 <= pose.upright_support_mm2 + 5                 # a box lying flat needs no support
    assert pose.height_mm == pytest.approx(12.0, abs=0.01) and pose.upright_height_mm == pytest.approx(30.0)


def test_pieces_are_never_stacked_with_empty_layers_between_them() -> None:
    """Three one-colour boxes side by side mix all colours in every layer upright; standing one above the next
    would leave empty layers, which Bambu refuses to slice."""
    parts = []
    for k, x in enumerate((-12.0, 0.0, 12.0), 1):
        b = trimesh.creation.box([10.0, 10.0, 3.0])
        v = np.asarray(b.vertices, np.float64) + [x, 0.0, 1.5]
        parts.append(Part(f"b{k}", k, v, np.asarray(b.faces, np.int64), {}, "normal_part"))
    pose = choose(parts, 1, 3, SETTINGS)
    (low, high) = (0.0, 0.0)
    for p in turned(parts, pose.turn):
        low, high = min(low, float(p.vertices[:, 2].min())), max(high, float(p.vertices[:, 2].max()))
    zs = sorted((float(p.vertices[:, 2].min()), float(p.vertices[:, 2].max())) for p in turned(parts, pose.turn))
    reach = zs[0][1]
    for lo, hi in zs[1:]:
        assert lo <= reach + 0.2, (pose.turn, zs)                          # no gap a layer could fall into
        reach = max(reach, hi)


def test_one_colour_flexi_and_a_chosen_turn() -> None:
    col = striped_column()
    plain = Part(col.name, 1, col.vertices, col.faces, {}, col.subtype)
    assert choose([plain], 1, 1, SETTINGS).turn == (0.0, 0.0)               # nothing to gain
    assert choose([col], 1, 3, SETTINGS, upright_only=True).turn == (0.0, 0.0)
    mine = choose([col], 1, 3, SETTINGS, requested=(30.0, 0.0))
    assert mine.turn == (30.0, 0.0) and not mine.auto


def test_turned_parts_stand_on_the_bed() -> None:
    col = striped_column()
    (t,) = turned([col], (90.0, 0.0))
    assert t.vertices[:, 2].min() == pytest.approx(0.0, abs=1e-9)
    assert np.ptp(t.vertices[:, 2]) == pytest.approx(12.0)
    assert t.tri_extra == col.tri_extra                                      # the paint goes with the faces
    up = rotation((90.0, 0.0))[2]
    assert up == pytest.approx([0, 1, 0], abs=1e-12)                        # + about X: the back (+Y) up


def test_a_turned_print_file_places_the_figure_turned_and_reads_back_upright(tmp_path: Path) -> None:
    box = trimesh.creation.box([10.0, 20.0, 30.0])
    proj = read_project(write_inline_3mf(tmp_path / "b.3mf", box, np.eye(4)))
    parts = proj.default_object().parts
    out = write_project(proj, "box", 1, parts, tmp_path / "turned.3mf", settings=SETTINGS,
                        made={PRINT_TURN: [0.0, 90.0]}, turn=rotation((0.0, 90.0)))
    # What a slicer sees: the build item applied (read as any other file would be, without pokefit's own note).
    raw = read_project(write_project(proj, "box", 1, parts, tmp_path / "raw.3mf", settings=SETTINGS,
                                     turn=rotation((0.0, 90.0))))
    (placed,) = world_parts(raw.default_object())
    assert np.ptp(placed.vertices, axis=0) == pytest.approx([30.0, 20.0, 10.0], abs=1e-6)
    assert placed.vertices[:, 2].min() == pytest.approx(0.0, abs=1e-6)
    assert placed.vertices[:, :2].min(axis=0) + np.ptp(placed.vertices[:, :2], axis=0) / 2 == \
        pytest.approx([128.0, 128.0], abs=1e-6)                             # centred on the plate
    # Reopened in pokefit: upright, as it stands in the ball.
    (back,) = world_parts(read_project(out).default_object())
    assert np.ptp(back.vertices, axis=0) == pytest.approx([10.0, 20.0, 30.0], abs=1e-6)


def test_print_turn_is_checked() -> None:
    assert Params(print_turn=[60, 0]).print_turn == [60.0, 0.0]
    assert Params().print_turn is None
    with pytest.raises(ValueError, match="print_turn"):
        Params(print_turn=[1, 2, 3])
    with pytest.raises(ValueError, match="print_turn"):
        Params(print_turn=[200, 0])
