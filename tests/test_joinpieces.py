"""Joining a file's pieces: a peg seated in its socket (pokefit/joinpieces.py)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from pokefit.joinpieces import OVERLAP, features, find_joint
from pokefit.model3mf import Part


def _part(mesh: trimesh.Trimesh, name: str, extruder: int = 1) -> Part:
    return Part(name, extruder, np.asarray(mesh.vertices, float), np.asarray(mesh.faces, np.int64))


def _body_with_socket(side: float = 6.0, depth: float = 5.0) -> trimesh.Trimesh:
    """A 30 x 20 x 16 block with a square socket in its top, `side` wide and `depth` deep."""
    body = trimesh.creation.box((30.0, 20.0, 16.0))
    body.apply_translation([0.0, 0.0, 8.0])
    hole = trimesh.creation.box((side, side, depth + 1.0))
    hole.apply_translation([4.0, 2.0, 16.0 - depth + (depth + 1.0) / 2])
    return trimesh.boolean.difference([body, hole], engine="manifold")


def _piece_with_peg(side: float = 5.94, length: float = 4.8) -> trimesh.Trimesh:
    """A 12 x 9 x 10 block standing on a square peg (`side` wide, `length` long) whose end is at z = 0."""
    block = trimesh.creation.box((12.0, 9.0, 10.0))
    block.apply_translation([1.0, 0.0, length + 5.0])
    peg = trimesh.creation.box((side, side, length + 0.5))
    peg.apply_translation([0.0, 0.0, (length + 0.5) / 2])
    return trimesh.boolean.union([block, peg], engine="manifold")


def _rotation(axis: list[float], deg: float) -> np.ndarray:
    return trimesh.transformations.rotation_matrix(np.radians(deg), axis)


def test_features_find_the_peg_and_the_socket() -> None:
    sock = [f for f in features([_part(_body_with_socket(), "body")]) if f.kind == "socket"]
    peg = [f for f in features([_part(_piece_with_peg(), "piece")]) if f.kind == "peg"]
    assert len(sock) == 1 and len(peg) == 1
    assert np.allclose(sock[0].size, (6.0, 6.0), atol=0.02) and abs(sock[0].depth - 5.0) < 0.1
    assert np.allclose(sock[0].normal, [0, 0, 1], atol=1e-6) and np.allclose(sock[0].centre, [4.0, 2.0, 11.0])
    assert np.allclose(peg[0].normal, [0, 0, -1], atol=1e-6) and abs(peg[0].depth - 4.8) < 0.1


@pytest.mark.parametrize("deg", [0.0, 37.0])
def test_the_piece_is_seated_in_the_socket(deg: float) -> None:
    """Wherever the piece lies (moved aside, turned), its peg ends up in the socket and the rest of it on the body:
    the peg (4.8 mm) is shorter than the socket (5 mm), so its shoulder rests on the rim, OVERLAP into it."""
    body = _part(_body_with_socket(), "body")
    pose = _rotation([1.0, 0.3, 0.0], deg)
    pose[:3, 3] = [60.0, -20.0, 3.0]
    piece = _part(_piece_with_peg(), "piece").transformed(pose)
    j = find_joint("1", [body], "2", [piece])
    assert j is not None and j.piece_has_peg and j.inside == 0.0
    seated = piece.transformed(j.transform)
    v = seated.vertices
    # The shoulder on the rim (z = 16) less OVERLAP: the peg's end 4.8 mm below that, centred on the socket.
    assert abs(v[:, 2].min() - (16.0 - OVERLAP - 4.8)) < 1e-6
    end = v[np.abs(v[:, 2] - v[:, 2].min()) < 1e-6]
    assert np.allclose(end[:, :2].mean(axis=0), [4.0, 2.0], atol=1e-6)
    # The block above stands upright on the body's top (z = 16): turned back to the pose it was modelled in.
    assert np.allclose(np.abs(j.transform[:3, :3] @ pose[:3, :3]), np.eye(3), atol=1e-6)


def test_the_socket_piece_moves_onto_a_peg_of_the_base() -> None:
    """The figure chosen may hold the peg (a head on a neck peg): then the other piece, holding the socket, moves."""
    base = _part(_piece_with_peg(), "neck")
    other = _part(_body_with_socket(), "head").transformed(_rotation([0.0, 0.0, 1.0], 90.0))
    j = find_joint("1", [base], "2", [other])
    assert j is not None and not j.piece_has_peg
    seated = other.transformed(j.transform)
    sock = [f for f in features([seated]) if f.kind == "socket"]
    # The peg points down (its end at z = 0): the socket faces up under it, its rim OVERLAP above the shoulder
    # (the peg is 0.2 mm shorter than the socket is deep, so the floor is 0.2 below the peg's end).
    assert len(sock) == 1 and np.allclose(sock[0].normal, [0, 0, 1], atol=1e-6)
    assert np.allclose(sock[0].centre, [0.0, 0.0, -0.2 + OVERLAP], atol=1e-6)


def test_no_joint_without_a_matching_peg() -> None:
    body = _part(_body_with_socket(side=6.0), "body")
    assert find_joint("1", [body], "2", [_part(_piece_with_peg(side=4.0), "small")]) is None
    plain = trimesh.creation.box((10.0, 10.0, 10.0))
    assert find_joint("1", [body], "2", [_part(plain, "box")]) is None


def _two_object_3mf(path, meshes: list[tuple[trimesh.Trimesh, np.ndarray]]):
    """A core-spec 3MF with one object and build item per (mesh, transform)."""
    import zipfile
    objs, items = [], []
    for k, (mesh, m) in enumerate(meshes, 1):
        verts = "".join(f'<vertex x="{a}" y="{b}" z="{c}"/>' for a, b, c in mesh.vertices.tolist())
        tris = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.faces.tolist())
        objs.append(f'<object id="{k}" type="model" name="piece{k}"><mesh><vertices>{verts}</vertices>'
                    f'<triangles>{tris}</triangles></mesh></object>')
        tf = " ".join(f"{x:.9g}" for x in np.vstack([m[:3, :3].T, m[:3, 3]]).ravel())
        items.append(f'<item objectid="{k}" transform="{tf}"/>')
    model = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>' + "".join(objs) +
             '</resources><build>' + "".join(items) + '</build></model>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", model)
    return path


def test_the_pipeline_fits_the_joined_figure(tmp_path) -> None:
    """Opening a file whose pieces plug together fits them as ONE figure (whichever object is picked, the socket's
    piece is the base), and `join: []` leaves them apart."""
    from pokefit.pipeline import BUNDLED_REFERENCE, Params, analyse, open_session
    aside = np.eye(4)
    aside[:3, 3] = [70.0, 0.0, 0.0]
    path = _two_object_3mf(tmp_path / "two.3mf", [(_body_with_socket(), np.eye(4)), (_piece_with_peg(), aside)])
    s = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    for picked in ("1", "2"):
        p = Params(magnets=0, bend=0, flat_base=0, object_id=picked)
        rep, final = analyse(s, p)
        o = rep.to_dict()["object"]
        assert o["id"] == "1+2" and o["chosen"] == picked
        assert [j["joined"] for j in o["joins"]] == [True]
        # Body 16 mm tall plus the block standing 10 mm on its top (less the overlap): one piece 25.8 mm tall.
        v = np.vstack([q.vertices for q in final]) / rep.fit["scale"]
        assert abs(np.ptp(v[:, 2]) - (26.0 - OVERLAP)) < 1e-3
    p = Params(magnets=0, bend=0, flat_base=0, object_id="1", join=[])
    rep, final = analyse(s, p)
    o = rep.to_dict()["object"]
    assert o["id"] == "1" and [j["joined"] for j in o["joins"]] == [False]
    v = np.vstack([q.vertices for q in final]) / rep.fit["scale"]
    assert abs(np.ptp(v[:, 2]) - 16.0) < 1e-3


def test_printed_apart_each_piece_stands_on_its_peg(tmp_path) -> None:
    """`join_apart`: the same fit, printed one piece at a time (`print_piece`) with the tower: the body as fitted,
    the piece turned to stand on its peg's end, the peg `peg_clearance` thinner a side (print size)."""
    import json
    import zipfile

    from pokefit.pipeline import (BUNDLED_REFERENCE, JOIN_PEG_CLEARANCE, JOIN_PEG_TILT, Params, analyse, open_session,
                                  peg_clearance, pieces_apart, print_project)
    pose = _rotation([1.0, 0.0, 0.0], 90.0)              # the piece lies on its side in the file
    pose[:3, 3] = [70.0, 0.0, 20.0]
    path = _two_object_3mf(tmp_path / "two.3mf", [(_body_with_socket(), np.eye(4)), (_piece_with_peg(), pose)])
    s = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    p = Params(magnets=0, bend=0, flat_base=0, object_id="1", join_apart=True)
    rep, final = analyse(s, p)
    scale = float(rep.fit["scale"])
    assert rep.to_dict()["object"]["id"] == "1+2"
    pieces = pieces_apart(s, p, final, scale)
    assert pieces is not None and [n for n, _ in pieces] == ["piece1", "piece2"]
    body = np.vstack([q.vertices for q in pieces[0][1]]) / scale
    assert abs(np.ptp(body[:, 2]) - 16.0) < 1e-3                    # the body alone, upright
    v = np.vstack([q.vertices for q in pieces[1][1]]) / scale
    assert abs(np.ptp(v[:, 2]) - 14.8) < 1e-3 and abs(v[:, 2].min()) < 1e-9   # standing on the peg: 4.8 + 10
    end = v[v[:, 2] < 1e-6]                                           # the peg's end on the bed
    # The pose is automatic here (not known when the peg is narrowed): the socket counts as lying on its side.
    narrow = JOIN_PEG_CLEARANCE + JOIN_PEG_TILT
    assert np.allclose(np.ptp(end[:, :2], axis=0) * scale, 5.94 * scale - 2 * narrow, atol=1e-6)
    # Posed upright with the socket's axis vertical, only the base clearance; tipped 50° about X, sin 50° of the tilt
    # part (the socket here opens along the figure's Z).
    assert peg_clearance(Params(print_turn=[0.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0])) == pytest.approx(
        JOIN_PEG_CLEARANCE)
    assert peg_clearance(Params(print_turn=[50.0, 0.0, 0.0]), np.array([0.0, 0.0, -1.0])) == pytest.approx(
        JOIN_PEG_CLEARANCE + JOIN_PEG_TILT * np.sin(np.radians(50.0)))
    top = v[v[:, 2] > 4.8 + 1e-6]                                     # the block above keeps its size
    assert np.allclose(np.ptp(top[:, :2], axis=0), [12.0, 9.0], atol=1e-6)
    # One piece per print, by layer with the prime tower (never "by object": no tower then).
    for i, name in enumerate(["piece1", "piece2"]):
        res = print_project(s, Params(**{**p.__dict__, "print_piece": i}), tmp_path / f"print{i}")
        assert Path(res["file"]).name.startswith(name)
        with zipfile.ZipFile(res["file"]) as z:
            st = json.loads(z.read("Metadata/project_settings.config"))
            assert st["print_sequence"] == "by layer" and st["enable_prime_tower"] == "1"
            assert z.read("3D/3dmodel.model").decode().count("<item ") == 1
    assert rep.to_dict()["object"]["pieces"] == ["piece1", "piece2"]
    # All pieces on one plate (the default apart): ONE print, by layer with the tower, two objects side by side.
    res = print_project(s, p, tmp_path / "plate")
    with zipfile.ZipFile(res["file"]) as z:
        st = json.loads(z.read("Metadata/project_settings.config"))
        assert st["print_sequence"] == "by layer" and st["enable_prime_tower"] == "1"
        model = z.read("3D/3dmodel.model").decode()
        assert model.count("<item ") == 2
        xs = sorted(float(t.split()[9]) for t in __import__("re").findall(r'<item [^>]*transform="([^"]+)"', model))
        assert xs[1] - xs[0] > 12.0                      # side by side, not on top of each other
    # The time model counts both pieces' layers: the plate's layers are the taller piece's, its support both's.
    from pokefit.pipeline import _pose_final, pose_model
    whole = pose_model(s, p, _pose_final(s, p)).estimate((0.0, 0.0, 0.0))
    body = pose_model(s, Params(**{**p.__dict__, "print_piece": 0}),
                      _pose_final(s, Params(**{**p.__dict__, "print_piece": 0}))).estimate((0.0, 0.0, 0.0))
    assert whole.height_mm >= body.height_mm and whole.layers >= body.layers
    # The "Print pose" check says what one print per piece would take instead.
    from pokefit.pipeline import BY_LAYER, _one_plate_note, plate_by_object
    layered = Params(**{**p.__dict__, "one_plate": BY_LAYER})
    assert "one print per piece would take" in _one_plate_note(s, layered, final, scale, whole.seconds)
    # By object (the default where Bambu Studio slices here) the pieces print in turn, each on its own pillar.
    if plate_by_object(p):
        assert "one after another" in _one_plate_note(s, p, final, scale, whole.seconds)
    # The bed view's layout: the preview's piece (scale 1) moved by its matrix lands where the print file has it.
    from pokefit.pipeline import plate_layout
    lay = plate_layout(s, p, final, scale)
    assert [x["name"] for x in lay] == ["piece2"]
    fp = s.figure_parts(p)
    m = np.array(lay[0]["matrix"]).reshape(4, 4)
    v = np.vstack([fp[i].vertices for i in lay[0]["parts"]])
    moved = v @ m[:3, :3].T + m[:3, 3]
    want = np.vstack([q.vertices for q in pieces[1][1]])
    assert np.allclose(moved.min(axis=0), want.min(axis=0), atol=1e-3)
    assert np.allclose(moved.max(axis=0), want.max(axis=0), atol=1e-3)
    # Joined (the default): one object, as before.
    res = print_project(s, Params(magnets=0, bend=0, flat_base=0, object_id="1"), tmp_path / "print1")
    with zipfile.ZipFile(res["file"]) as z:
        assert z.read("3D/3dmodel.model").decode().count("<item ") == 1


def test_a_peg_moved_off_its_found_centre_is_narrowed_evenly() -> None:
    """The pipeline's vertex moves (conform, fit) can shift a piece's peg from where it was found on the file: the
    Cyndaquil's sat 0.79 mm off, and narrowing about the found centre missed a whole wall (8.54 mm -> 8.25 x 8.49 for
    0.33 a side). `_stand_on_peg` re-measures the peg on the parts it is given, so both sides lose 2 x clearance."""
    from pokefit.pipeline import _stand_on_peg
    piece = _piece_with_peg()
    found = next(f for f in features([_part(piece, "found")]) if f.kind == "peg")
    shifted = piece.copy()
    shifted.apply_translation([0.8, -0.5, 0.0])                     # the parts as the pipeline left them
    parts, _ = _stand_on_peg([_part(shifted, "p")], found, np.eye(4), 1.0, 0.3)
    v = parts[0].vertices
    peg = v[v[:, 2] < 4.8 - 0.5]                                    # the peg below its eased-off shoulder
    assert np.allclose(np.ptp(peg[:, :2], axis=0), 5.94 - 0.6, atol=1e-6)
    top = v[v[:, 2] > 4.8 + 1e-6]
    assert np.allclose(np.ptp(top[:, :2], axis=0), [12.0, 9.0], atol=1e-6)


def test_a_peg_printed_apart_can_have_its_corners_rounded() -> None:
    """A printed socket's inside corners come out rounded, and a square peg narrow enough for the walls still jammed
    on them (the Cyndaquil's flame): `round_mm` cuts the peg's corners to that radius along its length, the walls'
    middles stay where the narrowing put them and the shoulder above is untouched."""
    from pokefit.pipeline import _stand_on_peg
    piece = _piece_with_peg()
    # Vertices along the peg's walls, as a real figure's mesh has (the narrowing moves vertices).
    piece = trimesh.Trimesh(*trimesh.remesh.subdivide_to_size(piece.vertices, piece.faces, 0.4))
    found = next(f for f in features([_part(piece, "found")]) if f.kind == "peg")
    parts, _ = _stand_on_peg([_part(piece, "p")], found, np.eye(4), 1.0, 0.3, 1.0)
    mesh = trimesh.Trimesh(parts[0].vertices, parts[0].faces, process=False)
    assert mesh.is_watertight and mesh.volume > 0
    half = (5.94 - 0.6) / 2
    # A section through the peg: a rounded square, its sides still 2 x half across.
    sec = mesh.section(plane_origin=[0, 0, 2.0], plane_normal=[0, 0, 1]).to_2D()[0]
    poly = sec.polygons_full[0]
    lo, hi = np.array(poly.bounds[:2]), np.array(poly.bounds[2:])
    assert np.allclose(hi - lo, 2 * half, atol=1e-3)
    c = (lo + hi) / 2
    # The corner is cut back to the arc: its farthest point from the centre is r (sqrt2 - 1) inside the square's.
    far = float(np.max(np.linalg.norm(np.asarray(poly.exterior.coords) - c, axis=1)))
    assert far == pytest.approx(np.hypot(half - 1.0, half - 1.0) + 1.0, abs=0.01)
    assert poly.area == pytest.approx((2 * half) ** 2 - (4 - np.pi) * 1.0, abs=0.02)
    # The block above the shoulder is as it was.
    v = mesh.vertices
    top = v[v[:, 2] > 4.8 + 1e-6]
    assert np.allclose(np.ptp(top[:, :2], axis=0), [12.0, 9.0], atol=1e-6)
