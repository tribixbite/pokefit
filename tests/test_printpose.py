"""How a print lies on the bed (pokefit/printpose.py): turned so fewer layers mix colours, the figure itself upright;
arbitrary [rx, ry, rz] turns, the quick/exact estimates, the stepped "Fastest" search and what savings are offered."""
from __future__ import annotations

import copy
import math
from pathlib import Path

import numpy as np
import pytest
import trimesh

from conftest import BALL_3MF, shaped, write_inline_3mf
from pokefit import printpose as pp
from pokefit import toolchange as tc
from pokefit.model3mf import PRINT_TURN, Part, read_project, world_parts, write_project
from pokefit.pipeline import Params, analyse, open_session, pose_estimate, pose_savings, pose_search_start, pose_search_step
from pokefit.printpose import (PoseModel, angle_between, choose, normal_turn, pose_name, rotation, search, turn_for_up,
                               turned, up_of)

# Bambu paint codes of a whole triangle: filament 1, 2, 3.
CODES = {1: "4", 2: "8", 3: "C"}
SETTINGS = {"layer_height": "0.2", "initial_layer_print_height": "0.2", "support_threshold_angle": "30",
            "nozzle_diameter": ["0.4", "0.4"], "printable_area": ["0x0", "256x0", "256x256", "0x256"]}


def striped_column(subdivide: int = 4) -> Part:
    """A 12 x 12 x 30 mm column in three colours side by side along X: upright, every layer holds all three."""
    box = trimesh.creation.box([12.0, 12.0, 30.0])
    for _ in range(subdivide):
        box = box.subdivide()
    v = np.asarray(box.vertices, np.float64).copy()
    v[:, 2] -= v[:, 2].min()
    f = np.asarray(box.faces, np.int64)
    cx = v[f].mean(axis=1)[:, 0]
    band = np.digitize(cx, [-2.0, 2.0]) + 1                     # 1, 2, 3 across X
    extra = {i: f'paint_color="{CODES[int(b)]}"' for i, b in enumerate(band)}
    return Part("column", 1, v, f, extra, "normal_part")


def model(parts: list[Part], n: int = 3, **kw: object) -> PoseModel:
    return PoseModel(parts, 1, n, SETTINGS, **kw)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------------ rotation model


def test_turns_wrap_and_are_checked() -> None:
    assert normal_turn((200, 0)) == (-160.0, 0.0, 0.0)
    assert normal_turn((-180, 0, 540)) == (180.0, 0.0, 180.0)                 # (-180, 180]
    assert normal_turn((0.04, -0.04, 10.06)) == (0.0, 0.0, 10.1)              # 0.1 degree, never -0.0
    assert math.copysign(1.0, normal_turn((-0.01, 0))[0]) == 1.0
    for bad in ((1,), (1, 2, 3, 4), (float("nan"), 0), (0, float("inf"))):
        with pytest.raises(ValueError):
            normal_turn(bad)


def test_rotation_order_and_spin() -> None:
    assert rotation((90.0, 0.0)) @ [0, 1, 0] == pytest.approx([0, 0, 1], abs=1e-12)   # + about X: the back up
    assert rotation((0.0, 90.0)) @ [-1, 0, 0] == pytest.approx([0, 0, 1], abs=1e-12)  # + about Y: the left side up
    assert rotation((0.0, 0.0, 90.0)) @ [1, 0, 0] == pytest.approx([0, 1, 0], abs=1e-12)
    # Rz . Ry . Rx: X first, then Y, then the spin on the bed.
    a, b, c = (np.radians(v) for v in (30.0, 40.0, 50.0))
    rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    ry = np.array([[np.cos(b), 0, np.sin(b)], [0, 1, 0], [-np.sin(b), 0, np.cos(b)]])
    rz = np.array([[np.cos(c), -np.sin(c), 0], [np.sin(c), np.cos(c), 0], [0, 0, 1]])
    assert rotation((30.0, 40.0, 50.0)) == pytest.approx(rz @ ry @ rx, abs=1e-12)
    assert up_of((30.0, 40.0, 50.0)) == pytest.approx(up_of((30.0, 40.0, 0.0)), abs=1e-12)  # spin moves no layer


def test_turn_for_up_round_trips() -> None:
    rng = np.random.default_rng(3)
    for u in [*rng.normal(size=(200, 3)), [1, 0, 0], [-1, 0, 0], [0, 0, -1], [0, 1e-9, -1]]:
        u = np.asarray(u, float) / np.linalg.norm(u)
        t = turn_for_up(u, rz=25.0)
        assert t[2] == 25.0
        assert angle_between(up_of(t), u) < 0.15, (u, t)                       # 0.1-degree rounding
    assert turn_for_up([0, 0, 1]) == (0.0, 0.0, 0.0)


def test_pose_names() -> None:
    assert pose_name((0, 0, 0)) == "upright"
    assert pose_name((90, 0, 0)) == "on its front"
    assert pose_name((180, 0, 0)) == "upside down"
    assert pose_name((0, -90, 45)) == "on its right side, spun 45°"


def test_turned_parts_stand_on_the_bed() -> None:
    col = striped_column()
    (t,) = turned([col], (90.0, 0.0, 30.0))
    assert t.vertices[:, 2].min() == pytest.approx(0.0, abs=1e-9)
    assert np.ptp(t.vertices[:, 2]) == pytest.approx(12.0)
    assert t.tri_extra == col.tri_extra                                      # the paint goes with the faces


# ------------------------------------------------------------------------------------------------ estimates


def test_a_striped_column_lies_down_so_its_colours_print_in_bands() -> None:
    m = model([striped_column()])
    pose = choose(m)
    assert pose.auto and abs(pose.turn[1]) == pytest.approx(90, abs=6) and abs(pose.turn[0]) <= 6   # X up
    assert pose.estimate.changes < pose.upright.changes / 3
    assert pose.estimate.seconds < pose.upright.seconds * 0.9
    assert pose.estimate.support_mm2 <= pose.upright.support_mm2 + 5          # a box lying flat needs no support
    assert pose.upright.height_mm == pytest.approx(30.0)
    d = pose.to_dict()
    assert d["turn"] == list(pose.turn) and d["upright_changes"] == pose.upright.changes


def test_one_colour_flexi_and_a_chosen_turn() -> None:
    col = striped_column()
    plain = Part(col.name, 1, col.vertices, col.faces, {}, col.subtype)
    assert choose(model([plain], 1)).turn == (0.0, 0.0, 0.0)                  # nothing to gain
    assert choose(model([col]), upright_only=True).turn == (0.0, 0.0, 0.0)
    mine = choose(model([col]), requested=(30.0, 0.0))
    assert mine.turn == (30.0, 0.0, 0.0) and not mine.auto


def test_quick_estimates_follow_the_exact_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """The thinned soup (here forced with a small COARSE_MAX) ranks poses as the whole one does."""
    monkeypatch.setattr(pp, "COARSE_MAX", 2000)
    monkeypatch.setattr(pp, "COARSE_MIN", 300)
    m = model([striped_column(5)])
    assert m.thinned
    turns = [(0.0, 0.0), (0.0, 90.0), (45.0, 0.0), (30.0, 60.0)]
    quick = [m.estimate(t, quick=True) for t in turns]          # first: a quick ask reuses a cached exact answer
    exact = [m.estimate(t).seconds for t in turns]
    assert not quick[0].exact and m.estimate(turns[0]).exact and m.estimate(turns[0], quick=True).exact
    for e, q in zip(exact, quick):
        assert q.seconds == pytest.approx(e, rel=0.15)
    assert int(np.argmin(exact)) == int(np.argmin([q.seconds for q in quick]))


def test_pieces_are_never_stacked_with_empty_layers_between_them() -> None:
    """Three one-colour boxes side by side mix all colours in every layer upright; standing one above the next
    would leave empty layers, which Bambu refuses to slice."""
    parts = []
    for k, x in enumerate((-12.0, 0.0, 12.0), 1):
        b = trimesh.creation.box([10.0, 10.0, 3.0])
        v = np.asarray(b.vertices, np.float64) + [x, 0.0, 1.5]
        parts.append(Part(f"b{k}", k, v, np.asarray(b.faces, np.int64), {}, "normal_part"))
    m = model(parts)
    assert m.estimate((0.0, 90.0)).gaps                                       # on its side: stacked with gaps
    pose = choose(m)
    zs = sorted((float(p.vertices[:, 2].min()), float(p.vertices[:, 2].max())) for p in turned(parts, pose.turn))
    reach = zs[0][1]
    for lo, hi in zs[1:]:
        assert lo <= reach + 0.2, (pose.turn, zs)                          # no gap a layer could fall into
        reach = max(reach, hi)


def test_reloads_count_two_filaments_on_one_inlet() -> None:
    """Reloads come from filaments on different nozzles fed through one track-switch inlet."""
    col = striped_column()
    none = model([col]).estimate((0.0, 0.0))
    noz = none.nozzle_of                                                     # the estimated split (same model)
    one, other = next((a, b) for a in range(3) for b in range(3) if noz[a] != noz[b])
    shared_in = [1, 1, 1]
    shared_in[one] = shared_in[other] = 0                                    # two nozzles' filaments on inlet 0
    by_nozzle = [noz[f] - 1 for f in range(3)]                               # each nozzle its own inlet
    shared = model([col], inlet_of=shared_in).estimate((0.0, 0.0))
    apart = model([col], inlet_of=by_nozzle).estimate((0.0, 0.0))
    assert none.reloads == 0 and none.reload_s == 0
    assert shared.reloads > 0 and shared.reload_s == pytest.approx(shared.reloads * tc.RELOAD_S)
    assert shared.seconds > none.seconds
    assert apart.reloads == 0


def test_the_bed_warning_only_without_supports() -> None:
    col = striped_column()
    tipped = (45.0, 45.0)                                                     # stands on a corner
    off = model([col], supports=False).estimate(tipped)
    on = model([col], supports=True).estimate(tipped)
    assert off.bed_mm2 < pp.MIN_BED_MM2
    assert any("of the bed" in w for w in off.warnings)
    assert not any("of the bed" in w for w in on.warnings)


def test_the_search_steps_and_shortlists_distinct_poses() -> None:
    m = model([striped_column()])
    steps = list(search(m, n_directions=40, step_seconds=0.0))
    assert len(steps) > 3
    assert all(s.done <= s.total for s in steps) and steps[-1].done == steps[-1].total
    last = steps[-1]
    assert last.shortlist and last.to_dict()["finished"]
    ranks = [pp._rank(c) for c in last.shortlist]
    assert ranks == sorted(ranks)
    ups = [up_of(c.estimate.turn) for c in last.shortlist]
    for i in range(len(ups)):
        for j in range(i):
            assert angle_between(ups[i], ups[j]) >= pp.SEPARATION - 1e-6
    assert all(c.estimate.exact for c in last.shortlist)
    assert last.shortlist[0].estimate.seconds <= m.estimate((0.0, 0.0)).seconds


def test_simulate_costs_grow_evenly_with_repeated_layers() -> None:
    """The cycle skip in `toolchange.simulate` is exact: k repeats of one layer pattern cost affinely in k."""
    pattern = np.array([[1, 1, 0], [0, 1, 1], [1, 0, 1], [1, 1, 1]], bool)
    flush = np.full((3, 3), 100.0)
    np.fill_diagonal(flush, 0.0)

    def cost(k: int) -> tuple[float, ...]:
        e = tc.simulate(np.vstack([pattern] * k), [1, 2, 1], flush, 2, inlet_of=[0, 0, 1])
        return e.changes, e.switches, e.reloads, e.purge_mm3

    c3, c4, c5 = cost(3), cost(4), cost(5)
    for a, b, c in zip(c3, c4, c5):
        assert b - a == pytest.approx(c - b)


# ------------------------------------------------------------------------------------------------ print files


def test_a_turned_print_file_places_the_figure_turned_and_reads_back_upright(tmp_path: Path) -> None:
    box = trimesh.creation.box([10.0, 20.0, 30.0])
    proj = read_project(write_inline_3mf(tmp_path / "b.3mf", box, np.eye(4)))
    parts = proj.default_object().parts
    out = write_project(proj, "box", 1, parts, tmp_path / "turned.3mf", settings=SETTINGS,
                        made={PRINT_TURN: [0.0, 90.0, 0.0]}, turn=rotation((0.0, 90.0, 0.0)))
    # What a slicer sees: the build item applied (read as any other file would be, without pokefit's own note).
    raw = read_project(write_project(proj, "box", 1, parts, tmp_path / "raw.3mf", settings=SETTINGS,
                                     turn=rotation((0.0, 90.0, 0.0))))
    (placed,) = world_parts(raw.default_object())
    assert np.ptp(placed.vertices, axis=0) == pytest.approx([30.0, 20.0, 10.0], abs=1e-6)
    assert placed.vertices[:, 2].min() == pytest.approx(0.0, abs=1e-6)
    assert placed.vertices[:, :2].min(axis=0) + np.ptp(placed.vertices[:, :2], axis=0) / 2 == \
        pytest.approx([128.0, 128.0], abs=1e-6)                             # centred on the plate
    # Reopened in pokefit: upright, as it stands in the ball.
    (back,) = world_parts(read_project(out).default_object())
    assert np.ptp(back.vertices, axis=0) == pytest.approx([10.0, 20.0, 30.0], abs=1e-6)


def test_print_turn_is_checked() -> None:
    assert Params(print_turn=[60, 0]).print_turn == [60.0, 0.0, 0.0]
    assert Params(print_turn=[1, 2, 3]).print_turn == [1.0, 2.0, 3.0]
    assert Params(print_turn=[200, 0]).print_turn == [-160.0, 0.0, 0.0]
    assert Params().print_turn is None
    for bad in ([1], [1, 2, 3, 4], [float("nan"), 0]):
        with pytest.raises(ValueError, match="print_turn"):
            Params(print_turn=bad)


# ------------------------------------------------------------------------------------------------ the session API


@pytest.fixture(scope="module")
def striped_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    col = striped_column(3)
    mesh = trimesh.Trimesh(col.vertices, col.faces, process=False)
    paint = {i: a.split('"')[1] for i, a in col.tri_extra.items()}
    return write_inline_3mf(tmp_path_factory.mktemp("in") / "striped.3mf", mesh, np.eye(4), paint)


def test_session_estimates_search_and_savings(striped_file: Path, tmp_path: Path) -> None:
    s = open_session(striped_file, BALL_3MF, None, tmp_path)
    # Its three colours (the file names one filament): on its side the bands lie flat, upright every layer mixes all.
    params = Params(magnets=0, colours=RGB)
    rep, _ = analyse(s, params)
    assert rep.fit["scale"] > 0
    r = pose_estimate(s, params, [0, 90, 0])
    assert r["estimate"]["turn"] == [0.0, 90.0, 0.0] and r["upright"]["turn"] == [0.0, 0.0, 0.0]
    assert r["estimate"]["seconds"] < r["upright"]["seconds"]
    quick = pose_estimate(s, params, [0, 90, 0], quick=True)
    assert quick["estimate"]["seconds"] == pytest.approx(r["estimate"]["seconds"], rel=0.2)
    auto = pose_estimate(s, params)
    assert auto["auto"] and auto["estimate"]["turn"] != [0.0, 0.0, 0.0]
    anchored = pose_estimate(s, params, [0, 0, 0], sliced=[0, 90, 0])
    assert anchored["at_slice"] == r["estimate"] and "at_slice" not in r       # the sliced pose's exact estimate

    sid = pose_search_start(s, params)["search"]
    p: dict = {}
    for _ in range(500):
        p = pose_search_step(s, sid)
        if p["finished"]:
            break
    assert p["finished"] and p["shortlist"]
    assert pose_search_step(s, "nope")["unknown"]
    # A longer step budget (`budget_ms`) finishes the same search in fewer steps.
    sid = pose_search_start(s, params)["search"]
    steps = 0
    while not pose_search_step(s, sid, budget_ms=2000)["finished"]:
        steps += 1
    assert steps <= 2

    # Upright: thicker layers save time, and the finished search's pose is offered. Nothing is applied.
    before = copy.deepcopy(params)
    sv = pose_savings(s, params, [0, 0, 0])
    kinds = {o["kind"] for o in sv["options"]}
    assert "layer" in kinds and "pose" in kinds
    assert all(o["saves_s"] > 0 and o["seconds"] < sv["now"]["seconds"] for o in sv["options"])
    pose_opt = next(o for o in sv["options"] if o["kind"] == "pose")
    assert pose_opt["apply"]["print_turn"] == p["shortlist"][0]["turn"]
    assert params == before


# ------------------------------------------------------------------------------------------------ audit regressions


def painted_cone() -> Part:
    """A cone on its base painted in wedges round a tilted axis: upright needs no support but mixes colours in every
    layer; every fast pose tips it and needs more support (the automatic pose must still find a calm one)."""
    m = trimesh.creation.cone(radius=10.0, height=30.0, sections=48)
    for _ in range(3):
        m = m.subdivide()
    v = np.asarray(m.vertices, np.float64).copy()
    v[:, 2] -= v[:, 2].min()
    f = np.asarray(m.faces, np.int64)
    c = v[f].mean(axis=1)
    band = np.digitize(np.arctan2(c[:, 1], c[:, 0] + 0.15 * c[:, 2]), [-1.0, 1.0]) + 1
    return Part("cone", 1, v, f, {i: f'paint_color="{CODES[int(b)]}"' for i, b in enumerate(band)}, "normal_part")


def test_the_automatic_pose_finds_a_calm_pose_behind_faster_supported_ones() -> None:
    m = model([painted_cone()], supports=True)
    upright = m.estimate((0.0, 0.0))
    last = pp.finish(m, pp.AUTO_DIRECTIONS)
    assert last.shortlist and all(c.more_support for c in last.shortlist)      # the fastest five all need more
    assert last.calm is not None and not last.calm.more_support
    pose = choose(m)
    assert pose.turn != (0.0, 0.0, 0.0) and pose.estimate.seconds < upright.seconds * 0.5
    assert not pp._more_support(pose.estimate, upright)
    # Without supports, a pose needing more of them is never offered.
    off = pp.finish(model([painted_cone()], supports=False), pp.AUTO_DIRECTIONS)
    assert off.shortlist and not any(c.more_support for c in off.shortlist)


def test_turns_round_before_they_wrap() -> None:
    assert normal_turn((-179.96, 0)) == (180.0, 0.0, 0.0)
    assert normal_turn((179.96, 0)) == (180.0, 0.0, 0.0)


def test_a_search_goes_stale_when_the_print_changes(striped_file: Path, tmp_path: Path) -> None:
    s = open_session(striped_file, BALL_3MF, None, tmp_path)
    params = Params(magnets=0)
    analyse(s, params)
    sid = pose_search_start(s, params)["search"]
    first = pose_search_step(s, sid)
    assert not first.get("stale") and first["model"] == pose_estimate(s, params)["model"]
    other = Params(magnets=0, supports="off")                 # another print: another pose model
    analyse(s, other)
    assert pose_estimate(s, other)["model"] != first["model"]
    gone = pose_search_step(s, sid)
    assert gone["finished"] and gone["stale"] and gone["shortlist"] is None


def test_savings_price_the_split_the_estimate_uses(tmp_path: Path) -> None:
    """Pinned nozzles: the spool ways are priced on the pinned split (a move row once priced against Bambu's own
    split claimed to save 1961 s on a print with no reloads at all)."""
    from pokefit.pipeline import BUNDLED_REFERENCE, inlet_advice
    from pokefit.printer import AmsSlot
    scene = trimesh.Scene()
    for i, c in enumerate([(249, 140, 54), (244, 238, 42), (249, 140, 54), (244, 238, 42)]):
        b = trimesh.creation.box((5.0, 8.0, 14.0))
        b.apply_translation([i * 5.0 - 7.5, 0, 7.0])
        b.visual.face_colors = (*c, 255)
        scene.add_geometry(b, node_name=f"b{i}")
    path = tmp_path / "boxes.glb"
    path.write_bytes(scene.export(file_type="glb"))
    s = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    s.track_switch = True
    s.ams = [AmsSlot(3, "A4", "#F98C36", "PLA", "", None, "GFL99", 0),
             AmsSlot(5, "B2", "#FCECD6", "PETG", "", None, "GFG99", 1),
             AmsSlot(11, "C4", "#F4EE2A", "PLA", "", None, "GFA00", 0)]
    for pins, reloads in ((None, True), ([1, 2], True), ([1, 1], False)):
        p = Params(magnets=0, bend=0, flat_base=0, texture_colours=2, nozzles=pins)
        analyse(s, p)
        sv = pose_savings(s, p, [0, 0, 0])
        assert (sv["now"]["reloads"] > 0) == reloads
        inlet_rows = [o for o in sv["options"] if o["kind"] in ("spools", "nozzles", "move")]
        if not reloads:
            assert not inlet_rows                                 # nothing to save on a print without reloads
        for o in inlet_rows:
            assert o["seconds"] >= sv["now"]["seconds"] - sv["now"]["reload_s"] - 1
        # The same ways, priced alike, as the send panel's question (`inlet_advice`) for this split.
        plan = s.spool_plan(p)
        assert plan is not None
        advice = inlet_advice(s, p, [a.slot for a in plan.spools], sv["now"]["nozzle_of"])
        ways = [o for o in advice.get("options", []) if o["kind"] != "keep"]
        assert sorted(o["kind"] for o in ways if advice["seconds"] - o["seconds"] >= 60) == \
            sorted(o["kind"] for o in inlet_rows)
        for o in inlet_rows:
            w = next(x for x in ways if x["kind"] == o["kind"])
            assert o["saves_s"] == pytest.approx(advice["seconds"] - w["seconds"], abs=1)


# ------------------------------------------------------------------------------------------------ robustness (spec 6)

RGB = ["#E02020", "#20C040", "#2040E0"]   # the striped file's three filaments (the file names only one)


def test_a_failing_pose_never_stops_the_analysis(striped_file: Path, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from pokefit import pipeline as pl
    s = open_session(striped_file, BALL_3MF, None, tmp_path)
    params = Params(magnets=0, colours=RGB)
    rep, _ = analyse(s, params)
    check = next(c for c in rep.checks if c["id"] == "pose")
    assert check["status"] == "info" and check["message"].startswith("Prints ") and "upright" in check["message"]

    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("no pose today")
    monkeypatch.setattr(pl, "print_pose", boom)
    rep, final = analyse(s, Params(magnets=0, colours=RGB, layer_height=0.28))        # a new analysis, not the cached one
    check = next(c for c in rep.checks if c["id"] == "pose")
    assert check["status"] == "warn" and "prints upright" in check["message"] and "no pose today" in check["message"]
    assert "pose" not in rep.toolchange and rep.toolchange["changes"] >= 0
    assert pl.safe_pose(s, params, final) is None


def test_one_colour_searches_only_upright() -> None:
    col = striped_column(2)
    col.tri_extra = {}
    m = model([col], n=1)
    last = pp.finish(m)
    assert last.shortlist is not None and [c.estimate.turn for c in last.shortlist] == [(0.0, 0.0, 0.0)]
    assert last.calm is not None and last.calm.estimate.turn == (0.0, 0.0, 0.0)


def test_merge_rows_say_how_much_changes_colour_and_unread_spools_are_flagged(striped_file: Path,
                                                                              tmp_path: Path) -> None:
    m = model([striped_column(2)])
    parts = [m.filament_area(f) for f in range(3)]
    assert all(a > 0 for a in parts) and sum(parts) == pytest.approx(m.total_area, rel=1e-5)
    s = open_session(striped_file, BALL_3MF, None, tmp_path)
    params = Params(magnets=0)
    analyse(s, params)
    sv = pose_savings(s, params, [0, 0, 0])
    st = s.settings(params) or {}
    assert sv["spools_unread"] == (tc.nozzle_count(st) >= 2)
    for o in sv["options"]:
        if o["kind"] == "merge":
            assert 0 < o["area_share"] < 1 and o["area_mm2"] > 0


def test_lay_a_face_down_averages_the_flat_area(tmp_path: Path) -> None:
    """A tilted box whose top is facetted with noise: the turn puts the whole face's mean normal down, where the
    tapped triangle alone would tilt it by its own noise."""
    from pokefit.pipeline import pose_for_face
    box = trimesh.creation.box((20.0, 20.0, 10.0))
    for _ in range(3):
        box = box.subdivide()
    v = np.asarray(box.vertices, float).copy()
    top = np.isclose(v[:, 2], 5.0)
    rng = np.random.default_rng(3)
    v[top, 2] += rng.uniform(-0.12, 0.12, top.sum())            # a facetted, not quite flat, top
    tilt = trimesh.transformations.rotation_matrix(math.radians(20), [1, 0, 0])
    mesh = trimesh.Trimesh(v, box.faces, process=False)
    mesh.apply_transform(tilt)
    path = write_inline_3mf(tmp_path / "box.3mf", mesh, np.eye(4))
    s = open_session(path, BALL_3MF, None, tmp_path / "w")
    params = Params(magnets=0)
    part = s.base_parts(params)[0]
    tri = part.vertices[part.faces]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(nrm, axis=1)
    unit = nrm / area[:, None]
    up_dir = tilt[:3, :3] @ np.array([0.0, 0.0, 1.0])
    on_top = unit @ up_dir > math.cos(math.radians(8))
    mean = (nrm[on_top]).sum(axis=0)
    mean /= np.linalg.norm(mean)
    worst = int(np.argmin(np.where(on_top, unit @ mean, 2.0)))  # the noisiest top triangle
    assert angle_between(unit[worst], mean) > 1.0
    hit = tri[worst].mean(axis=0)
    r = pose_for_face(s, params, hit.tolist(), unit[worst].tolist())
    assert r["faces"] > 0.9 * on_top.sum() and r["area_mm2"] == pytest.approx(area[on_top].sum() / 2, rel=0.1)
    down = -rotation(r["turn"])[2]                              # the figure-frame direction that now faces the bed
    assert angle_between(down, mean) < 0.3
    assert angle_between(-rotation(turn_for_up(-unit[worst]))[2], mean) > 1.0     # the tapped triangle alone: off


def test_merging_offers_only_close_colours_and_cuts_changes(striped_file: Path, tmp_path: Path) -> None:
    s = open_session(striped_file, BALL_3MF, None, tmp_path)
    params = Params(magnets=0, colours=["#E02020", "#D82A24", "#2040E0"])     # 1 and 2 within ΔE 25, 3 far
    analyse(s, params)
    sv = pose_savings(s, params, [0, 0, 0])
    merges = [o for o in sv["options"] if o["kind"] == "merge"]
    assert merges and all(sorted(o["apply"]["merge"]) == [1, 2] for o in merges)
    assert all(o["delta_e"] <= 25 and o["seconds"] < sv["now"]["seconds"] for o in merges)
    assert [o["kind"] for o in sv["options"]][-len(merges):] == ["merge"] * len(merges)     # listed last


def test_quick_estimates_rank_like_exact_ones_on_a_big_banded_sphere() -> None:
    """A 330k-triangle sphere painted in tilted bands: the thinned soup keeps the changes within 5 % and the order of
    the poses, at a fraction of the time."""
    import time
    m = trimesh.creation.icosphere(subdivisions=7, radius=12.0)
    v = np.asarray(m.vertices, float).copy()
    v[:, 2] += 12.0
    f = np.asarray(m.faces, np.int64)
    c = v[f].mean(axis=1)
    band = (np.floor((c[:, 2] + 0.5 * c[:, 0]) / 2.5).astype(int) % 3) + 1
    part = Part("sphere", 1, v, f, {i: f'paint_color="{CODES[int(b)]}"' for i, b in enumerate(band)}, "normal_part")
    pm = model([part])
    assert len(pm.state) > pp.COARSE_MAX and pm.thinned
    turns = [(0.0, 0.0), (0.0, 63.4), (45.0, 0.0), (90.0, 30.0)]
    quick = [pm.estimate(t, quick=True) for t in turns]       # first: a quick ask takes a cached exact answer
    exact = [pm.estimate(t) for t in turns]
    for e, q in zip(exact, quick):
        assert abs(q.changes - e.changes) <= max(2, 0.05 * e.changes) and not q.exact
    assert np.argsort([e.seconds for e in exact]).tolist() == np.argsort([q.seconds for q in quick]).tolist()
    t0 = time.perf_counter()
    for k in range(10):
        pm.estimate((10.0 + k, 5.0), quick=True)
    assert (time.perf_counter() - t0) / 10 < 0.15          # loose: the spec's 15 ms target, on any CI machine


CYNDAQUIL = Path(__file__).resolve().parents[1] / "printed" / "cyndaquil" / "Cyndaquil.3mf"


@pytest.mark.skipif(not CYNDAQUIL.exists(), reason="the user's Cyndaquil (printed/, not in the repo)")
def test_the_joined_cyndaquil_matches_its_calibration() -> None:
    """NOTES 32's table: the model's filament changes per pose on the joined Cyndaquil (2 magnets), the automatic
    pose and the search time."""
    import time
    s = open_session(CYNDAQUIL)
    params = shaped(magnets=2)
    analyse(s, params)
    table = {(0, 0): 186, (60, 0): 80, (90, 0): 112, (0, 90): 170, (-124, 0): 84}
    for (rx, ry), changes in table.items():
        e = pose_estimate(s, params, [rx, ry, 0])["estimate"]
        assert abs(e["changes"] - changes) <= 2, ((rx, ry), e["changes"])
    auto = pose_estimate(s, params)
    assert auto["auto"] and abs(auto["estimate"]["turn"][0] - 60) <= 5
    t0 = time.perf_counter()
    sid = pose_search_start(s, params)["search"]
    while not pose_search_step(s, sid)["finished"]:
        pass
    assert time.perf_counter() - t0 < 6.0


def test_a_plate_printed_by_object_stacks_the_pieces_layers_and_primes_on_pillars() -> None:
    """By object (seqprint.py) the fixed piece's layers follow the turned one's instead of joining them, and the
    tower's time becomes the pillars' (no tower)."""
    column = striped_column(2)
    beside = striped_column(2)
    together = model([column], fixed=[beside]).estimate((0.0, 0.0, 0.0))
    apart = model([column], fixed=[beside], sequential=True).estimate((0.0, 0.0, 0.0))
    assert apart.layers == 2 * together.layers               # 30 mm each, one after the other
    assert together.tower_layers > 0
    # Both pieces mix colours on every layer: each pillar (3 cells, sparse) rises to its top, and every layer primes
    # two changes solid on it (the third filament carries over from the layer below; the first layer primes all 3).
    side = pp.pillar_cell(SETTINGS, 0.2)
    inner = (side - 2 * pp.PILLAR_WALLS_MM) ** 2
    sparse = side * side - inner + pp.PILLAR_SPARSE_FILL * inner
    n = together.layers
    one = 0.2 * (n * 3 * sparse + (2 * n + 1) * (side * side - sparse))
    assert apart.tower_s == pytest.approx(2 * one * pp.VOLUME_S_PER_MM3, rel=0.05)
    # Spliced (splice.py): each piece round its own tower, as tall as that piece's colour changes.
    spliced = model([column], fixed=[beside], sequential=True, towers=True).estimate((0.0, 0.0, 0.0))
    assert spliced.layers == apart.layers
    assert spliced.tower_s == pytest.approx(2 * together.tower_layers * pp.TOWER_S)
    # Without fixed pieces "sequential" means nothing.
    assert model([column], sequential=True).estimate((0.0, 0.0, 0.0)).tower_s == model([column]).estimate(
        (0.0, 0.0, 0.0)).tower_s
