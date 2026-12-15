"""Flexi figures (pokefit/flexi.py): print-in-place links found, left out of the fit and the pockets, joints opened."""
from pathlib import Path

import numpy as np
import pytest
import trimesh

from conftest import BALL_3MF
from pokefit import flexi
from pokefit.model3mf import Part
from pokefit.pipeline import Params, analyse, open_session, scaled

R = 3.0           # the rings' major radius, file mm
GAP = 0.6         # the designed joint clearance, file mm (0.3 at half size)


def _centre_distance(zc: float) -> float:
    """Smallest distance between the two rings' centre circles (ring A flat, ring B upright 3 mm further out)."""
    t = np.linspace(0, 2 * np.pi, 721)
    a = np.column_stack([R * np.cos(t), 7 + R * np.sin(t), np.full_like(t, zc)])
    b = np.column_stack([np.zeros_like(t), 10 + R * np.cos(t), zc + R * np.sin(t)])
    return float(np.min(np.linalg.norm(a[:, None] - b[None], axis=2)))


def chain() -> tuple[trimesh.Trimesh, trimesh.Trimesh, trimesh.Trimesh]:
    """A body (a box) with ring A sunk into its side, and ring B hooked through ring A with a GAP clearance: the
    smallest flexi. All on the bed (z = 0)."""
    # The tube radius r makes the surfaces GAP apart: centre circles d apart -> d - 2r. d depends on the height only
    # through r (both rings' centres sit at z = 3 + r), so solve it once at a guess, then again.
    r = 1.0
    for _ in range(3):
        r = (_centre_distance(R + r) - GAP) / 2
    zc = R + r
    body = trimesh.creation.box(extents=(16, 12, 2 * zc))
    body.apply_translation((0, -1, zc))            # y -7..5: ring A sinks into it, ring B stays 1.8 mm clear
    a = trimesh.creation.torus(R, r, major_sections=96, minor_sections=32)
    a.apply_translation((0, 8, zc))
    b = trimesh.creation.torus(R, r, major_sections=96, minor_sections=32)
    b.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (0, 1, 0)))
    b.apply_translation((0, 11, zc))
    return body, a, b


def _parts(*meshes: trimesh.Trimesh) -> list[Part]:
    return [Part(f"p{i}", 1, np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64), {}, "normal_part")
            for i, m in enumerate(meshes)]


def test_finds_the_link_and_keeps_the_rest_rigid() -> None:
    body, a, b = chain()
    parts, info = flexi.find(_parts(body, a, b))
    assert info is not None
    assert info.parts == [2] and info.pieces == 1 and info.joints == 1
    assert info.piece == [0, 0, 1]                  # ring A is fused into the body: rigid
    assert info.reach == pytest.approx(b.vertices[:, 1].max() - a.vertices[:, 1].max(), abs=0.01)
    assert parts[2] is not None and len(parts) == 3


def test_one_part_holding_every_body_is_split() -> None:
    """An STL flexi is one part with every link a body in it: the links become parts of their own."""
    body, a, b = chain()
    parts, info = flexi.find(_parts(trimesh.util.concatenate([body, a, b])))
    assert info is not None and info.split == 1
    assert len(parts) == 2 and info.parts == [1]
    assert len(parts[1].faces) == len(b.faces)
    assert len(parts[0].faces) == len(body.faces) + len(a.faces)


def test_a_part_lying_beside_the_body_is_not_a_link() -> None:
    """A gap alone is no joint: a ball lying 0.5 mm from the body (boxes not interpenetrating) stays rigid, and a
    single body is not searched at all."""
    body = trimesh.creation.box(extents=(10, 10, 6))
    ball = trimesh.creation.icosphere(3, 2.0)
    ball.apply_translation((7.5, 0, 0))
    assert flexi.find(_parts(body, ball))[1] is None
    assert flexi.find(_parts(body))[1] is None


def test_clear_joints_opens_a_scaled_joint_and_cuts_only_the_link() -> None:
    body, a, b = chain()
    parts, info = flexi.find(_parts(body, a, b))
    assert info is not None
    half = scaled(parts, 0.5)                       # the joint is now 0.3 mm
    out, res = flexi.clear_joints(half, info.piece, 0.4)
    assert res.thickened == 0                       # a 1.2 mm tube is thicker than the 1 mm wall
    assert res.before == pytest.approx(GAP / 2, abs=0.03)
    assert res.after >= 0.4 and res.opened == 1 and not res.broken
    assert res.removed_mm3 > 0
    for i in (0, 1):                                # the body and the fused ring keep their shape
        assert np.array_equal(out[i].vertices, half[i].vertices)
    assert trimesh.Trimesh(out[2].vertices, out[2].faces).is_watertight
    # Off: the joints are left as scaled. Already wide enough: nothing is cut.
    same, off = flexi.clear_joints(half, info.piece, 0.0)
    assert off.opened == 0 and same[2] is half[2]
    _, wide = flexi.clear_joints(scaled(parts, 1.0), info.piece, 0.4)
    assert wide.opened == 0


def _bars(part: Part) -> np.ndarray:
    """Thickness of a part's bars: twice the inside distance along its medial ridge (voxels 0.02 mm)."""
    from scipy import ndimage

    from pokefit.strengthen import _inside_grid

    h = 0.02
    lo, hi = part.vertices.min(axis=0) - 3 * h, part.vertices.max(axis=0) + 3 * h
    xs, ys, zs = (np.arange(lo[k], hi[k], h) for k in range(3))
    inside = _inside_grid(part.vertices[part.faces], xs, ys, zs)
    d = ndimage.distance_transform_edt(inside, sampling=h)
    ridge = inside & (d >= ndimage.maximum_filter(d, size=3)) & (d > h)
    return np.asarray(2 * d[ridge])


def two_links() -> tuple[list[trimesh.Trimesh], float]:
    """A body with ring A (flat) sunk into it, ring B (upright, major radius 6) hooked through A, and ring C (flat, well clear of A)
    hooked through B, both joints GAP wide: (meshes, tube radius)."""
    def circle(c: tuple[float, float, float], upright: bool, rad: float) -> np.ndarray:
        t = np.linspace(0, 2 * np.pi, 721)
        if upright:
            return np.column_stack([np.zeros_like(t), c[1] + rad * np.cos(t), c[2] + rad * np.sin(t)])
        return np.column_stack([rad * np.cos(t), c[1] + rad * np.sin(t), np.full_like(t, c[2])])

    zc = 7.0
    ca, cb = circle((0, 8, zc), False, R), circle((0, 14, zc), True, 6.0)
    r = (float(np.min(np.linalg.norm(ca[:, None] - cb[None], axis=2))) - GAP) / 2
    body = trimesh.creation.box(extents=(16, 12, 2 * zc))
    body.apply_translation((0, -1, zc))
    a = trimesh.creation.torus(R, r, major_sections=96, minor_sections=32)
    a.apply_translation((0, 8, zc))
    b = trimesh.creation.torus(6.0, r, major_sections=128, minor_sections=32)
    b.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (0, 1, 0)))
    b.apply_translation((0, 14, zc))
    c = a.copy()
    c.apply_translation((0, 12, 0))                 # mirror of A about y = 14: the same gap to B
    return [body, a, b, c], r


def test_thin_links_are_thickened_and_both_sides_of_a_joint_share_the_cut() -> None:
    """Two links in a row (ring B on the rigid ring A, ring C on B), shrunk so their tubes are 0.5 mm and C's hole is
    0.75 mm round B's tube: each link is thickened towards the 1 mm wall, the joints still open to the clearance, and
    the thinnest tube stays at least as thick as it was. Opening the joints alone (no thickening) takes C's tube, the
    one cut second, to 0.27 mm."""
    meshes, r = two_links()
    parts, info = flexi.find(_parts(*meshes))
    assert info is not None and info.pieces == 2 and info.piece == [0, 0, 1, 2]
    small = scaled(parts, 0.25 / r)                # tubes 0.5 mm thick
    out, res = flexi.clear_joints(small, info.piece, 0.3, 1.0)
    assert res.thickened == 2 and not res.broken and res.grow_mm > 0.2
    assert res.after >= 0.3
    plain, off = flexi.clear_joints(small, info.piece, 0.3, 0.0)
    bed = min(float(q.vertices[:, 2].min()) for q in small)   # ring B's foot, a little under the box
    assert off.thickened == 0 and off.after >= 0.3
    for i in (2, 3):
        before, after, cut_only = (np.percentile(_bars(q[i]), 10) for q in (small, out, plain))
        assert after >= before + 0.05
        assert after >= cut_only + 0.05
        assert trimesh.Trimesh(out[i].vertices, out[i].faces).is_watertight
        assert out[i].vertices[:, 2].min() >= bed - 1e-6  # never below the bed
    for i in (0, 1):
        assert np.array_equal(out[i].vertices, small[i].vertices)


def _session(tmp_path: Path, mesh: trimesh.Trimesh, name: str):
    stl = tmp_path / f"{name}.stl"
    mesh.export(stl)
    return open_session(stl, BALL_3MF, None, tmp_path / f"w_{name}")


def test_the_fit_and_the_pockets_leave_the_link_out(tmp_path: Path) -> None:
    """The figure is sized by its body (the link curls in the ball): the same as without the link. The joint is
    opened at the print size, reported, and no pocket reaches under the link."""
    body, a, b = chain()
    with_link = _session(tmp_path, trimesh.util.concatenate([body, a, b]), "flexi")
    without = _session(tmp_path, trimesh.util.concatenate([body, a]), "rigid")
    rep, final = analyse(with_link, Params(magnets=2))
    ref, _ = analyse(without, Params(magnets=2))
    assert rep.object["flexi"]["pieces"] == 1
    assert rep.fit["max_scale"] == pytest.approx(ref.fit["max_scale"], rel=1e-3)
    check = next(c for c in rep.checks if c["id"] == "flexi")
    assert check["status"] in ("info", "warn")
    # Unclamped scale: half size (the joint 0.3 mm) is opened to 0.4.
    half, _ = analyse(with_link, Params(magnets=2, figure_scale=0.5, flexi_gap=0.4))
    check = next(c for c in half.checks if c["id"] == "flexi")
    assert check["value"] is not None and check["value"] >= 0.4
    # No pocket under the link: each pocket's walled disc stays off the link seen from above.
    link = next(p for p in final if p.name.endswith("link 1"))
    xy = link.vertices[:, :2]
    reach = Params().pocket_diameter / 2 + Params().pocket_wall
    for p in rep.pockets:
        assert np.min(np.hypot(xy[:, 0] - p["x"], xy[:, 1] - p["y"])) > reach


def test_flexi_gap_is_checked() -> None:
    assert Params(flexi_gap=0).flexi_gap == 0
    with pytest.raises(ValueError):
        Params(flexi_gap=3)
    assert Params(flexi_wall=0).flexi_wall == 0
    with pytest.raises(ValueError):
        Params(flexi_wall=-1)
    assert Params(flexi_wall=2).flexi_wall == 2
    with pytest.raises(ValueError):
        Params(flexi_wall=2.5)                  # thicker than the walk measures: every link would grow


@pytest.mark.parametrize("extents,low,high", [
    ((3.0, 3.0, 10.0), 1.2, 2.01),     # a 3 mm square bar: over the default wall, so not thickened
    ((6.0, 6.0, 6.0), 1.2, 2.01),
    ((0.8, 6.0, 6.0), 0.6, 0.95),      # a 0.8 mm plate still reads thin
])
def test_a_blocky_link_reads_its_thickness_not_its_edges(extents: tuple[float, float, float], low: float,
                                                          high: float) -> None:
    """Twice the deepest point of an inward walk read a 3 mm square bar 0.66 mm thick (near each edge the walk
    stays shallow), so blocky links were "thickened"; where the chord across is far longer, it counts instead."""
    box = trimesh.creation.box(extents)
    part = Part("link", 0, np.asarray(box.vertices, np.float64), np.asarray(box.faces, np.int64))
    _, walls = flexi._piece_thickness([part], [0])
    assert low <= walls[0] <= high


def test_links_below_the_body_are_measured() -> None:
    """A link reaching under the body's lowest point is flagged by the Flexible parts check."""
    from pokefit.pipeline import _flexi_check, _links_below
    from pokefit.flexi import JointResult
    body = trimesh.creation.box((10, 10, 4))
    body.apply_translation((0, 0, 2))
    link = trimesh.creation.box((2, 2, 2))
    low = link.copy()
    low.apply_translation((8, 0, 0.5))           # bottom at -0.5
    on = link.copy()
    on.apply_translation((8, 0, 1))              # bottom at 0
    mk = lambda m, n: Part(n, 0, np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64))  # noqa: E731
    assert _links_below([mk(body, "b"), mk(on, "l")], [0, 1]) == 0.0
    assert _links_below([mk(body, "b"), mk(low, "l")], [0, 1]) == pytest.approx(0.5)
    info = type("I", (), {"reach": 3.0, "pieces": 1, "joints": 1})()
    res = JointResult(0.4, 0.4, 0, 0.0, [])
    assert _flexi_check(info, res, 1.0, 0.3, 1.0, 0.5).status == "warn"
    assert _flexi_check(info, res, 1.0, 0.3, 1.0, 0.0).status == "info"


def test_a_grid_the_part_only_grazes_has_no_field() -> None:
    """Surface samples only in the 2h margin round the grid: no field (an EDT with no surface node measured the
    distance to the grid's border instead)."""
    box = trimesh.creation.box(extents=(2, 2, 2))
    part = Part("p", 1, np.asarray(box.vertices, float), np.asarray(box.faces, np.int64))
    h = 0.1
    # The box's face x = 1 lies 1.5 h beyond the grid's low x side: within the margin the samples are taken from.
    g = flexi._Grid(np.array([1.0 + 1.5 * h, -0.5, -0.5]), h, (8, 8, 8))
    assert flexi._signed([part], [0], g) is None
    flexi._TRI_BOUNDS.clear()
