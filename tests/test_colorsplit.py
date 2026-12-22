"""Split a painted figure into pieces by colour (pokefit/colorsplit.py)."""
from __future__ import annotations

import numpy as np
import pytest
import trimesh

from pokefit import colorsplit as cs
from pokefit.joinpieces import find_joint
from pokefit.model3mf import Part
from pokefit.paint import encode_tree
from pokefit.shell import from_manifold, to_manifold


def _figure(hat_colours: tuple[int, ...] = (2,)) -> list[Part]:
    """A 30 x 20 x 20 box (filament 1, its front face 3: two colours on every layer) with a 12 mm round "tail"
    standing out of its right side at mid-height (filament 2; with two colours, its outer half 4), one mesh, the
    colours as paint. Printed whole, the tail's layers print three colours; split, each piece prints its own."""
    box = trimesh.creation.box(extents=[30, 20, 20])
    box.apply_translation([0, 0, 10])
    hat = trimesh.creation.cylinder(radius=6, height=12, sections=48)
    hat.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    hat.apply_translation([21, 0, 10])
    m = from_manifold(to_manifold(box) + to_manifold(hat))
    c = m.triangles_center
    extra = {}
    for i in np.flatnonzero(c[:, 0] > 15 + 1e-6).tolist():
        col = hat_colours[-1] if len(hat_colours) > 1 and c[i, 0] > 21 else hat_colours[0]
        extra[i] = f'paint_color="{encode_tree(col)}"'
    for i in np.flatnonzero((c[:, 1] < -10 + 1e-6) & (c[:, 0] < 15 - 1e-6)).tolist():
        extra[i] = f'paint_color="{encode_tree(3)}"'
    return [Part("figure", 1, np.asarray(m.vertices, float), np.asarray(m.faces, np.int64), extra)]


def test_the_hat_is_suggested_and_cut_off_with_a_peg_that_joinpieces_seats() -> None:
    parts = _figure()
    surf = cs.surface(parts, 1)
    assert surf.shares()[1] > surf.shares()[2] > 0
    sug = cs.suggest(surf, cs.LAYER)
    groups = sug.groups
    assert groups == [[1, 3], [2]]
    # Whole, each of the tail's ~60 layers prints three colours; split, the body two and the tail one.
    assert sug.split < cs.SUGGEST_SAVING * sug.whole
    res = cs.split(parts, 1, groups, scale=1.0, names=["body", "hat"])
    assert res.changes == (sug.whole, sug.split)
    body, hat = res.pieces
    assert hat.filaments == [2] and body.filaments == [1, 3]
    assert hat.misplaced < 0.05
    # The hat (12 mm across) takes the largest peg a piece of its size may hold (joinpieces: under half its size),
    # its socket 0.75 of its side deep.
    assert hat.peg_mm == pytest.approx(0.45 * 12, abs=0.01)
    assert hat.depth_mm == pytest.approx(min(cs.PEG_DEPTH, 0.75 * hat.peg_mm), abs=0.01)
    for pc in (body, hat):
        assert trimesh.Trimesh(pc.part.vertices, pc.part.faces).is_watertight
    # Volumes: body + hat (with its peg) = the figure (the peg fills the socket).
    v_fig = to_manifold(trimesh.Trimesh(parts[0].vertices, parts[0].faces)).volume()
    v_body = to_manifold(trimesh.Trimesh(body.part.vertices, body.part.faces)).volume()
    v_hat = to_manifold(trimesh.Trimesh(hat.part.vertices, hat.part.faces)).volume()
    assert v_body + v_hat == pytest.approx(v_fig, rel=0.01)
    assert v_body < 30 * 20 * 20 - 100                      # the socket is cut
    # The hat's faces print in its colour, peg and cut face included; the body's socket in the body's.
    assert set(cs.face_filaments(hat.part, 1).tolist()) == {2}
    assert set(cs.face_filaments(body.part, 1).tolist()) == {1, 3}
    # The written pieces plug together again (the file's own joint finder).
    j = find_joint("body", [body.part], "hat", [hat.part])
    assert j is not None and j.piece_has_peg
    assert np.allclose(j.transform[:3, :3], np.eye(3), atol=1e-6)


def _wavy_cap() -> list[Part]:
    """A ball 20 across (filament 1) whose cap above a wavy line (z = 4 + 2 sin 3a round it: three lobes up and
    down) is filament 2: no plane separates them, a cut along the seam seen from above does."""
    m = trimesh.creation.icosphere(subdivisions=5, radius=10.0)
    m.apply_translation([0, 0, 10])
    c = m.triangles_center
    wave = 14 + 2.0 * np.sin(3 * np.arctan2(c[:, 1], c[:, 0]))
    extra = {i: f'paint_color="{encode_tree(2)}"' for i in np.flatnonzero(c[:, 2] > wave).tolist()}
    return [Part("ball", 1, np.asarray(m.vertices, float), np.asarray(m.faces, np.int64), extra)]


def test_a_wavy_cap_is_cut_along_its_seam_as_a_shell_that_joinpieces_seats() -> None:
    parts = _wavy_cap()
    surf = cs.surface(parts, 1)
    in_s = cs.region(surf, [2])
    _, _, flat = cs.fit_plane(surf, in_s, np.ones(len(surf.f), bool))
    assert flat > 0.1                                       # the lobes either side of any plane
    cut = cs.best_cut(surf, in_s, np.ones(len(surf.f), bool), 1.0)
    assert cut.kind == "shell" and cut.misplaced < 0.01 and cut.through < 0.05
    assert abs(cut.normal[2]) > 0.95                        # lifted off upwards (or downwards: the same cut)
    sug = cs.suggest(surf, cs.LAYER)
    assert sug.groups == [[1], [2]]
    assert sug.split < cs.SUGGEST_SAVING * sug.whole
    res = cs.split(parts, 1, sug.groups, scale=1.0, names=["ball", "cap"])
    ball, cap = res.pieces
    assert cap.cut == "shell" and ball.cut == "flat"
    for pc in (ball, cap):
        assert trimesh.Trimesh(pc.part.vertices, pc.part.faces).is_watertight
    # The cap is a shell (SHELL thick, solid only over the peg's flat landing): less than the ball above the wave's
    # lowest point (a cap 8 high: 35 % of the ball) and far less than a flat cut there would leave the body.
    v_cap = to_manifold(trimesh.Trimesh(cap.part.vertices, cap.part.faces)).volume()
    v_fig = to_manifold(trimesh.Trimesh(parts[0].vertices, parts[0].faces)).volume()
    v_ball = to_manifold(trimesh.Trimesh(ball.part.vertices, ball.part.faces)).volume()
    assert 0.1 * v_fig < v_cap < 0.45 * v_fig
    # The clearance round and under the shell is the only volume lost (the peg fills its socket).
    assert v_ball + v_cap == pytest.approx(v_fig, rel=0.03)
    assert v_ball + v_cap < v_fig
    # Each prints only its own colour: the cut, the recess, the peg and the socket are painted to match.
    fc = cs.face_filaments(cap.part, 1)
    fb = cs.face_filaments(ball.part, 1)
    area_c = trimesh.Trimesh(cap.part.vertices, cap.part.faces).area_faces
    area_b = trimesh.Trimesh(ball.part.vertices, ball.part.faces).area_faces
    assert area_c[fc == 2].sum() > 0.99 * area_c.sum()
    assert area_b[fb == 1].sum() > 0.99 * area_b.sum()
    assert cap.peg_mm >= cs.PEG_SIDE_MIN
    j = find_joint("ball", [ball.part], "cap", [cap.part])
    assert j is not None and j.piece_has_peg
    assert np.allclose(j.transform[:3, :3], np.eye(3), atol=1e-6)


def test_a_piece_whose_colours_share_no_layer_with_the_body_is_not_suggested() -> None:
    # A hat on top: whole, the hat's layers print only its colour already; a split would add a hand-off.
    box = trimesh.creation.box(extents=[30, 20, 20])
    box.apply_translation([0, 0, 10])
    hat = trimesh.creation.cylinder(radius=6, height=12, sections=48)
    hat.apply_translation([4, 0, 26])
    m = from_manifold(to_manifold(box) + to_manifold(hat))
    c = m.triangles_center
    extra = {i: f'paint_color="{encode_tree(2)}"' for i in np.flatnonzero(c[:, 2] > 20 + 1e-6).tolist()}
    surf = cs.surface([Part("f", 1, np.asarray(m.vertices, float), np.asarray(m.faces, np.int64), extra)], 1)
    assert cs.suggest(surf, cs.LAYER).groups == []


def test_change_estimate_counts_colours_per_layer() -> None:
    surf = cs.surface(_figure(), 1)
    up = np.array([0.0, 0.0, 1.0])
    # The body alone (front face 3 on its 100 layers of 0.2): one change a layer.
    body = ~np.isin(surf.filament, [2])
    assert 95 <= cs.changes(surf, body, up, 0.2) <= 101
    assert cs.changes(surf, np.isin(surf.filament, [2]), up, 0.2) == 0


def test_a_two_colour_tail_goes_as_one_piece() -> None:
    parts = _figure((2, 4))
    groups = cs.suggest(cs.surface(parts, 1), cs.LAYER).groups
    assert groups == [[1, 3], [2, 4]]


def test_bad_groups_are_refused() -> None:
    parts = _figure()
    with pytest.raises(ValueError, match="at least one piece"):
        cs.split(parts, 1, [[1]], 1.0)
    with pytest.raises(ValueError, match="none of filaments"):
        cs.split(parts, 1, [[1, 2], [5]], 1.0)
    # The hat is too small for a peg at a tenth of the size.
    with pytest.raises(ValueError, match="peg"):
        cs.split(parts, 1, [[1, 3], [2]], 0.1)


def test_split_by_colour_writes_a_file_that_opens_joined_and_printed_spliced(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from conftest import write_inline_3mf
    from pokefit import pipeline as pl
    from pokefit.model3mf import read_project, write_project

    # A plain 3MF to write the painted figure into (as an export writes one), with two filaments.
    blank = read_project(write_inline_3mf(tmp_path / "blank.3mf", trimesh.creation.box([1, 1, 1]), np.eye(4)))
    settings = {"filament_colour": ["#20A040", "#E02020", "#2020E0"], "filament_type": ["PLA", "PLA", "PLA"]}
    src = write_project(blank, "hatbox", 1, _figure(), tmp_path / "hatbox.3mf", settings=settings)
    s = pl.open_session(src, work_dir=tmp_path / "w")
    p = pl.Params(strengthen=0.0)
    offer = pl.colour_split_groups(s, p)
    assert offer["groups"] == [[1, 3], [2]] and [c["filament"] for c in offer["colours"]] == [1, 2, 3]
    assert offer["changes"]["split"] < offer["changes"]["whole"]
    res = pl.split_by_colour(s, p, offer["groups"], tmp_path / "out")
    assert [pc["filaments"] for pc in res["pieces"]] == [[1, 3], [2]] and res["pieces"][1]["peg_mm"] > 3
    s2 = pl.open_session(res["file"], work_dir=tmp_path / "w2")
    assert len(s2.project.objects) == 2
    p2 = pl.reopened(s2, p)
    assert p2.join_apart and p2.print_piece == pl.ALL_PIECES and p2.one_plate == pl.SPLICED
    joined = s2.joined(p2)
    assert joined is not None and len(joined.moved) == 1
    assert pl.piece_names(s2, p2) == ["hatbox body", "hatbox piece 1"]
    # Joined again, the figure is the one that was cut (the peg seated in its socket, 0.2 mm deeper: OVERLAP).
    a = np.vstack([q.vertices for q in s.unit_parts(p)])
    b = np.vstack([q.vertices for q in s2.unit_parts(p2)])
    assert np.allclose(np.ptp(a, axis=0), np.ptp(b, axis=0), atol=0.25)
    with pytest.raises(ValueError, match="already made of pieces"):
        pl.split_by_colour(s2, p2, [[1, 3], [2]], tmp_path / "again")


def _field_volume(origin: np.ndarray, cell: float, nodes: np.ndarray) -> float:
    """The volume under a height field split along each cell's (0, 0)-(1, 1) diagonal (mean of each triangle's
    corners x its area)."""
    a, b, c, d = nodes[:-1, :-1], nodes[1:, :-1], nodes[1:, 1:], nodes[:-1, 1:]
    return float(((a + b + c) / 3 + (a + c + d) / 3).sum() * cell * cell / 2)


def test_a_height_solid_is_watertight_and_height_at_follows_its_triangles() -> None:
    rng = np.random.default_rng(3)
    nodes = 1.0 + rng.random((9, 7))
    origin, cell = np.array([2.0, -1.0]), 0.5
    m = cs.height_solid(origin, cell, nodes, 5.0)
    assert m.is_watertight and m.is_winding_consistent and m.volume > 0
    # The solid is everything between the height field and the plane at 5 over the grid; off it, height_at is nan.
    xy = origin + rng.random((400, 2)) * cell * np.array([8, 6])
    z = cs.height_at(origin, cell, nodes, xy)
    ok = np.isfinite(z)
    assert ok.all() and np.isnan(cs.height_at(origin, cell, nodes, origin[None] - 0.1)).all()
    assert m.volume == pytest.approx(5.0 * 4.0 * 3.0 - _field_volume(origin, cell, nodes), rel=1e-9)
    # height_at is the solid's floor: each sample lies on the downward-facing triangle under it (barycentric,
    # brute force; trimesh's `contains` needs rtree, which CI lacks).
    tri = m.vertices[m.faces[m.face_normals[:, 2] < -1e-9]]       # the walls stand exactly upright
    a, b, c = tri[:, 0, :2], tri[:, 1, :2], tri[:, 2, :2]
    q = xy[:, None, :]
    den = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    l1 = ((b[:, 1] - c[:, 1]) * (q[..., 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (q[..., 1] - c[:, 1])) / den
    l2 = ((c[:, 1] - a[:, 1]) * (q[..., 0] - c[:, 0]) + (a[:, 0] - c[:, 0]) * (q[..., 1] - c[:, 1])) / den
    l3 = 1 - l1 - l2
    hit = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
    assert hit.any(axis=1).all()
    k = hit.argmax(axis=1)
    r = np.arange(len(xy))
    zf = l1[r, k] * tri[k, 0, 2] + l2[r, k] * tri[k, 1, 2] + l3[r, k] * tri[k, 2, 2]
    assert np.allclose(zf, z, atol=1e-9)