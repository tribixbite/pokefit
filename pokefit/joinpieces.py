"""Join a file's pieces into one figure: a piece whose peg fits a socket of another (a Cyndaquil's flame into its back,
a head into a body) is seated in it, so the figure is fitted, coloured and printed as ONE piece.

Printed apart, the pieces of a multi-colour figure either share every layer (one plate: each layer swaps colours for
both, ~75 g of purge on a 20 mm Cyndaquil) or print one after the other ("by object", where Bambu Studio drops the
prime tower and every nozzle swap restarts on the part). Joined, they are one object: the normal layer-by-layer print
with the prime tower, and no glue or press fit.

Features. A *flat* is a planar patch of the surface (edge-connected faces in one plane). A flat whose rim is lined with
walls at right angles to it is a peg's end (the walls face out, away from its centre) or a socket's floor (they face
in). Its shape is its minimum-area rectangle in the plane plus how much of that rectangle it fills (1 for a square peg,
~0.79 for a round one), and its depth is how far the walls run.

Matching. A peg and a socket match when their rectangles agree within `SIZE_TOL` (the peg may be smaller: clearance),
their fills within `FILL_TOL`, and the peg is at least half as long as the socket is deep. The peg's end is put on the
socket's floor, `OVERLAP` deeper so the two solids overlap and print fused; of the turns about the socket's axis that
fit the rectangle (4 for a square, 2 for a rectangle, 24 steps for a round peg), the one that leaves least of the piece
inside the other is taken, and among equals the smallest rotation from the file's own pose (a flame modelled upright
stays as upright as its socket allows).

The piece with the socket stays where it is (it is the body the other plugs into); the one with the peg moves.
Everything here is numpy + scipy (runs in Pyodide)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, cKDTree

from .model3mf import Part

COPLANAR = 0.9995          # cos of the largest angle between faces of one flat
PLANE_TOL = 0.02           # plane offset difference (as a share of the flat's size) still in one flat
WALL_COS = 0.05            # |cos| between a wall face's normal and the flat's: walls are at right angles
MIN_DEPTH = 0.15           # a peg/socket at least this deep (share of its larger side)
MIN_SIDE = 0.02            # a peg/socket's smaller side at least this share of its object's size
MAX_SIDE = 0.5             # ... and its longer side at most this share (a figure's flat bottom is no peg)
SIZE_TOL = 0.06            # rectangle sides agree within this share (and the peg is not larger by more than RIM)
RIM = 0.02                 # share of the side a peg may be wider than its socket (modelling slack)
FILL_TOL = 0.08            # filled share of the rectangle agrees within this
OVERLAP = 0.2              # mm (file units) the peg goes into the socket's floor: the solids overlap and fuse
ROUND_STEPS = 24           # turns tried for a round peg
SAMPLES = 400              # piece points tested against the other piece for the turn
BACK_OFF = 0.3             # mm the piece is backed out (beyond OVERLAP) for that test


@dataclass(frozen=True)
class Feature:
    """A peg's end or a socket's floor, in the frame of the parts it was found on."""
    kind: Literal["peg", "socket"]
    centre: np.ndarray          # the flat's centre (its rectangle's centre, in its plane)
    normal: np.ndarray          # out of the solid at a peg's end; out of the hole at a socket's floor
    axis: np.ndarray            # in-plane unit vector along the rectangle's longer side
    size: tuple[float, float]   # rectangle sides, longer first
    fill: float                 # flat area / rectangle area
    depth: float                # how far the walls run from the flat

    def frame(self) -> np.ndarray:
        """4x4: x along the longer side, z along the normal, origin at the centre."""
        z = self.normal
        x = self.axis
        m = np.eye(4)
        m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, np.cross(z, x), z, self.centre
        return m

    @property
    def round(self) -> bool:
        """A round (or many-sided) peg: any turn about its axis fits."""
        return abs(self.size[0] - self.size[1]) <= SIZE_TOL * self.size[0] and self.fill < 0.9


@dataclass(frozen=True)
class Joint:
    """How `piece` plugs into `base`: `transform` (4x4, the frame both objects' parts are given in) moves the piece's
    parts onto the base's. `piece_has_peg` says which of them holds the peg."""
    base: str
    piece: str
    transform: np.ndarray
    piece_has_peg: bool
    size: tuple[float, float]   # the socket's rectangle
    inside: float               # share of the piece's sample points left inside the base
    # The peg, in the frame of the object holding it (the piece's when `piece_has_peg`, else the base's): printed
    # apart, that object stands on the peg's end.
    peg: Feature | None = None


def _face_geometry(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Unit normals, areas, centroids."""
    n = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    a = np.linalg.norm(n, axis=1)
    return n / np.maximum(a, 1e-18)[:, None], a / 2, v[f].mean(axis=1)


def _edge_pairs(f: np.ndarray) -> np.ndarray:
    """(k, 2) pairs of faces sharing an edge (edges on more than two faces pair their first two)."""
    e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(len(f)), 3)
    key = e[:, 0].astype(np.int64) * (int(f.max()) + 1) + e[:, 1]
    order = np.argsort(key, kind="stable")
    k, o = key[order], owner[order]
    same = k[1:] == k[:-1]
    return np.c_[o[:-1][same], o[1:][same]]


def _min_rect(pts: np.ndarray) -> tuple[np.ndarray, tuple[float, float], np.ndarray]:
    """Minimum-area rectangle of 2D points: (unit direction of its longer side, (long, short), centre)."""
    try:
        hull = pts[ConvexHull(pts).vertices]
    except Exception:                       # degenerate (collinear): no area, not a feature
        return np.array([1.0, 0.0]), (0.0, 0.0), pts.mean(axis=0)
    best: tuple[float, np.ndarray, tuple[float, float], np.ndarray] | None = None
    edges = np.roll(hull, -1, axis=0) - hull
    for d in edges / np.maximum(np.linalg.norm(edges, axis=1), 1e-18)[:, None]:
        rot = np.array([[d[0], d[1]], [-d[1], d[0]]])
        q = hull @ rot.T
        lo, hi = q.min(axis=0), q.max(axis=0)
        w, h = hi - lo
        if best is None or w * h < best[0]:
            centre = rot.T @ ((lo + hi) / 2)
            if w >= h:
                best = (w * h, d, (float(w), float(h)), centre)
            else:
                best = (w * h, np.array([-d[1], d[0]]), (float(h), float(w)), centre)
    assert best is not None
    return best[1], best[2], best[3]


def _flats(v: np.ndarray, f: np.ndarray, n: np.ndarray, a: np.ndarray, c: np.ndarray,
           min_area: float) -> list[np.ndarray]:
    """Face index arrays of the planar patches of at least `min_area`."""
    pairs = _edge_pairs(f)
    if len(pairs) == 0:
        return []
    i, j = pairs[:, 0], pairs[:, 1]
    span = float(np.ptp(v, axis=0).max()) or 1.0
    ok = ((n[i] * n[j]).sum(axis=1) > COPLANAR) & (np.abs(((c[j] - c[i]) * n[i]).sum(axis=1)) < 1e-3 * span)
    g = coo_matrix((np.ones(int(ok.sum())), (i[ok], j[ok])), shape=(len(f), len(f)))
    _, label = connected_components(g, directed=False)
    area = np.bincount(label, weights=a)
    big = np.flatnonzero(area >= min_area)
    order = np.argsort(label, kind="stable")
    bounds = np.searchsorted(label[order], np.arange(label.max() + 2))
    return [order[bounds[k]:bounds[k + 1]] for k in big]


def features(parts: list[Part]) -> list[Feature]:
    """Pegs' ends and sockets' floors on `parts` (normal parts only), in their frame."""
    solid = [p for p in parts if p.subtype == "normal_part" and len(p.faces)]
    if not solid:
        return []
    offs = np.cumsum([0] + [len(p.vertices) for p in solid])
    v = np.vstack([p.vertices for p in solid])
    f = np.vstack([p.faces + o for p, o in zip(solid, offs[:-1])])
    n, a, c = _face_geometry(v, f)
    span = float(np.ptp(v, axis=0).max())
    min_side = MIN_SIDE * span
    out: list[Feature] = []
    tree: cKDTree | None = None             # face centroids, built when a flat first needs its neighbours
    for idx in _flats(v, f, n, a, c, min_side ** 2):
        nrm = (a[idx, None] * n[idx]).sum(axis=0)
        nrm /= np.linalg.norm(nrm)
        centre = (a[idx, None] * c[idx]).sum(axis=0) / a[idx].sum()
        u = np.cross(nrm, [1.0, 0.0, 0.0] if abs(nrm[0]) < 0.9 else [0.0, 1.0, 0.0])
        u /= np.linalg.norm(u)
        w = np.cross(nrm, u)
        pts = v[np.unique(f[idx])] - centre
        d2, (long, short), mid = _min_rect(np.c_[pts @ u, pts @ w])
        if short < min_side or long > MAX_SIDE * span:
            continue
        axis = d2[0] * u + d2[1] * w
        centre = centre + mid[0] * u + mid[1] * w
        # Only faces near the flat can be its walls (one flat's search over a 350k-face flame took seconds).
        if tree is None:
            tree = cKDTree(c)
        near = np.asarray(tree.query_ball_point(centre, 2.5 * long * np.sqrt(3.0)), dtype=np.int64)
        feat = _walls(v, f[near], n[near], c[near], centre, nrm, axis, (long, short))
        if feat is None:
            continue
        kind, depth = feat
        out.append(Feature(kind, centre, nrm, axis, (long, short), float(a[idx].sum() / (long * short)), depth))
    return out


def _walls(v: np.ndarray, f: np.ndarray, n: np.ndarray, c: np.ndarray, centre: np.ndarray, nrm: np.ndarray,
           axis: np.ndarray, size: tuple[float, float]) -> tuple[Literal["peg", "socket"], float] | None:
    """Whether the rectangle's rim is lined with walls on all four sides, which way they face, and how deep they run.
    A peg's walls run back from its end (against the normal), a socket's up from its floor (along it). A wall face
    lies in its side's plane (its centroid tells the side); its corners tell how far along the normal it reaches."""
    side = np.cross(nrm, axis)
    rel = c - centre
    x, y = rel @ axis, rel @ side
    h = (v[f] - centre) @ nrm                     # (faces, 3): each corner's height over the flat
    tol = 0.04 * size[0]
    hx, hy = size[0] / 2, size[1] / 2
    upright = np.abs(n @ nrm) < WALL_COS
    sides = [(np.abs(x - hx) < tol) & (np.abs(y) < hy), (np.abs(x + hx) < tol) & (np.abs(y) < hy),
             (np.abs(y - hy) < tol) & (np.abs(x) < hx), (np.abs(y + hy) < tol) & (np.abs(x) < hx)]
    outward = [axis, -axis, side, -side]
    best: tuple[Literal["peg", "socket"], float] | None = None
    kinds: tuple[tuple[Literal["peg", "socket"], float], ...] = (("peg", -1.0), ("socket", 1.0))
    for kind, sign in kinds:
        along = sign * h
        lo, hi = along.min(axis=1), along.max(axis=1)
        near = upright & (hi > -tol) & (lo < 2.0 * size[0])
        depths: list[float] = []
        for m, out_dir in zip(sides, outward):
            # A peg's walls face out of the rectangle, a socket's into it.
            facing = (n @ out_dir) * (1.0 if kind == "peg" else -1.0) > 0.95
            idx = np.flatnonzero(near & m & facing)
            if not len(idx):
                break
            depths.append(_run(lo[idx], hi[idx], tol))
        if len(depths) == 4 and min(depths) >= MIN_DEPTH * size[0]:
            depth = float(np.median(depths))
            if best is None or depth > best[1]:
                best = (kind, depth)
    return best


def _run(lo: np.ndarray, hi: np.ndarray, gap: float) -> float:
    """How far from the flat (height 0) the union of the intervals [lo, hi] runs without a gap wider than `gap`."""
    reach = 0.0
    for a, b in sorted(zip(lo.tolist(), hi.tolist())):
        if a > reach + gap:
            break
        reach = max(reach, b)
    return reach


def _matches(peg: Feature, socket: Feature) -> bool:
    (pl, ps), (sl, ss) = peg.size, socket.size
    if not (sl * (1 - SIZE_TOL) <= pl <= sl * (1 + RIM) and ss * (1 - SIZE_TOL) <= ps <= ss * (1 + RIM)):
        return False
    return abs(peg.fill - socket.fill) <= FILL_TOL and peg.depth >= 0.5 * socket.depth


def _turns(peg: Feature, socket: Feature) -> list[float]:
    if peg.round and socket.round:
        return list(np.linspace(0.0, 2 * np.pi, ROUND_STEPS, endpoint=False))
    square = abs(socket.size[0] - socket.size[1]) <= SIZE_TOL * socket.size[0]
    return [0.0, np.pi / 2, np.pi, 3 * np.pi / 2] if square else [0.0, np.pi]


def _seat(peg: Feature, socket: Feature, turn: float) -> np.ndarray:
    """M with peg_frame_world = socket_frame @ M: the peg in the socket facing into it, as deep as it goes (to the
    floor, or a shorter peg's shoulder on the rim), then OVERLAP deeper so the solids overlap."""
    c, s = np.cos(turn), np.sin(turn)
    rz = np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])
    flip = np.diag([1.0, -1.0, -1.0, 1.0])           # 180 degrees about x: the peg's normal against the floor's
    tz = np.eye(4)
    tz[2, 3] = max(0.0, socket.depth - peg.depth) - OVERLAP
    return tz @ rz @ flip


def _inside(points: np.ndarray, v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Points inside a closed mesh: parity of a +z ray's crossings (chunked, numpy only)."""
    tri = v[f]
    lo, hi = tri[:, :, :2].min(axis=1), tri[:, :, :2].max(axis=1)
    a, b, cc = tri[:, 0], tri[:, 1], tri[:, 2]
    det = (b[:, 0] - a[:, 0]) * (cc[:, 1] - a[:, 1]) - (cc[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    out = np.zeros(len(points), bool)
    for k, p in enumerate(points):
        m = (lo[:, 0] <= p[0]) & (hi[:, 0] >= p[0]) & (lo[:, 1] <= p[1]) & (hi[:, 1] >= p[1]) & (np.abs(det) > 1e-18)
        if not m.any():
            continue
        am, bm, cm, dm = a[m], b[m], cc[m], det[m]
        l1 = ((bm[:, 0] - p[0]) * (cm[:, 1] - p[1]) - (cm[:, 0] - p[0]) * (bm[:, 1] - p[1])) / dm
        l2 = ((cm[:, 0] - p[0]) * (am[:, 1] - p[1]) - (am[:, 0] - p[0]) * (cm[:, 1] - p[1])) / dm
        l3 = 1.0 - l1 - l2
        hit = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
        z = l1 * am[:, 2] + l2 * bm[:, 2] + l3 * cm[:, 2]
        out[k] = int(np.count_nonzero(hit & (z > p[2]))) % 2 == 1
    return out


def _rotation_angle(m: np.ndarray) -> float:
    return float(np.arccos(np.clip((np.trace(m[:3, :3]) - 1) / 2, -1.0, 1.0)))


def _solid(parts: list[Part]) -> tuple[np.ndarray, np.ndarray]:
    solid = [p for p in parts if p.subtype == "normal_part"]
    offs = np.cumsum([0] + [len(p.vertices) for p in solid])
    return (np.vstack([p.vertices for p in solid]),
            np.vstack([p.faces + o for p, o in zip(solid, offs[:-1])]))


def find_joint(base_id: str, base: list[Part], piece_id: str, piece: list[Part]) -> Joint | None:
    """How `piece` plugs into `base` (both given in one frame, e.g. the plate), or None when no peg of one fits a
    socket of the other. The piece moves; when the BASE holds the peg the piece (holding the socket) is moved so its
    socket takes it."""
    fb, fp = features(base), features(piece)
    pairs = [(p, s, True) for p in fp if p.kind == "peg" for s in fb if s.kind == "socket" and _matches(p, s)]
    pairs += [(p, s, False) for p in fb if p.kind == "peg" for s in fp if s.kind == "socket" and _matches(p, s)]
    if not pairs:
        return None
    bv, bf = _solid(base)
    pv, pf = _solid(piece)
    rng = np.random.default_rng(0)
    best: tuple[float, float, Joint] | None = None
    for peg, socket, piece_has_peg in pairs:
        for turn in _turns(peg, socket):
            seat = _seat(peg, socket, turn)
            if piece_has_peg:
                t = socket.frame() @ seat @ np.linalg.inv(peg.frame())
            else:
                t = peg.frame() @ np.linalg.inv(seat) @ np.linalg.inv(socket.frame())
            # The piece's points away from the joint (its peg or socket) must not end up inside the base. Tested
            # with the piece backed out along the socket's axis past the overlap: where its shoulder rests on the
            # rim it touches the base by design, and touching points read either way.
            axis = socket.normal if piece_has_peg else -(t[:3, :3] @ socket.normal)
            moved = pv @ t[:3, :3].T + t[:3, 3] + axis * (OVERLAP + BACK_OFF)
            own = peg if piece_has_peg else socket
            keep = np.linalg.norm(pv - own.centre, axis=1) > 1.5 * max(own.size[0], own.depth)
            pick = np.flatnonzero(keep)
            if len(pick) > SAMPLES:
                pick = rng.choice(pick, SAMPLES, replace=False)
            inside = float(_inside(moved[pick], bv, bf).mean()) if len(pick) else 0.0
            # Least of the piece inside the base first; then the smallest turn from the file's pose (2 % steps).
            score = (round(inside / 0.02), _rotation_angle(t))
            joint = Joint(base_id, piece_id, t, piece_has_peg, socket.size, inside, peg)
            if best is None or score < best[:2]:
                best = (score[0], score[1], joint)
    assert best is not None
    return best[2]
