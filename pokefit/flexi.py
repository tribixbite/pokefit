"""Flexi figures: print-in-place jointed pieces, such as an articulated tail printed as a chain of links.

A flexi prints its links as separate solids hooked into one another with a small clearance between them (the
joint), so the links move once printed. For pokefit that changes three things:

- The links are not a rigid shape. A tail printed straight curls or lies loose in the ball, so fitting it straight
  sizes the figure for the wrong shape (a Mew keychain's 94 mm tail made its 43 mm body fit at 31 %). `find` names
  the flexible parts as the file loads; the fit, the floor choice, the conform step (bend, press, flat base), the
  pads, the magnet pockets and strengthen use the rest (`rigid`). How far the links reach past the body is reported
  (`FlexiInfo.reach`), so the user can choose the size (the "Scale %" override goes past the largest fit).
- Bending, pressing, filling under or thickening a link would close its joint, so none of those touch the links.
- Scaling the figure down scales its joints' clearance down too (0.4 mm at 60 % is 0.24 mm and the links fuse),
  and thins the links (a 58 % Mew's were 0.5-0.9 mm). `clear_joints` thickens links thinner than `Params.flexi_wall`
  and opens every joint back to `Params.flexi_gap` at the print size, splitting each joint's clearance between its
  two links so both stay equally thick; the body keeps its shape, pockets and paint.

Finding them (`find`): each part is split into bodies (faces joined through shared vertices); bodies closer than
TOUCH are one rigid piece (a link fused to the body, an eye on a head). A piece is flexible when it is joined to the
main piece (the largest by volume) through a chain of joints: two pieces with a gap of TOUCH..JOINT_GAP between
them and interpenetrating bounding boxes (one hooks into the other; a part merely lying near the body is not a joint).
Distances are measured between surface samples SPACING apart, inside the boxes where they can be that close.
A part holding bodies of different pieces is split so each flexible piece is a part of its own (the parts are what
the rest of pokefit works on; an STL flexi is one part with every link a body in it).
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from .model3mf import Part, remesh_part

TOUCH = 0.1          # file mm: bodies whose surfaces come this close are one rigid piece
JOINT_GAP = 1.5      # file mm: a gap up to this between interpenetrating pieces is a print-in-place joint
SPACING = 0.04       # file mm between surface samples when measuring those gaps
STEPS = (0.25, 0.1, SPACING)   # file mm: the sample spacing of each pass of that measurement, coarse to fine (`_gap`)
MAX_BODIES = 200     # more bodies than this (a LEGO model, a scan's crumbs): no flexi search
MAX_SAMPLES = 2_000_000   # per measured pair: the sample spacing is widened beyond this
CLEARANCE = 0.3      # mm at print size: joints are opened to this by default (`Params.flexi_gap`; 0.4 at first, but
                     # the user would rather a tail fused than broken)
WALL = 1.0           # mm at print size: links thinner than this are thickened towards it (`Params.flexi_wall`)
MAX_GROW = 0.3       # mm at print size: the most a link grows on each side
WALL_PCT = 25        # the percentile of a link's thickness over its surface (or round a joint) taken as its wall
THICK_SAMPLES = 15_000    # surface points per part a piece's thickness is measured at
THICK_K = 8          # a piece's thickness at a place: the median of its nearest this many measured points
RIDGE = 1.0          # mm: half the longest chord the thickness walk measures (walls up to 2 x RIDGE)
WALL_MAX = 2 * RIDGE  # the thickest `wall` that means anything: thicker reads as this
CONTACT = 0.1        # mm past a joint's narrowest point that still counts as where the two links meet
GRID = 0.04          # mm at print size: the grid links are rebuilt / cut on (`clear_joints`)
PAD = 3              # grid steps round a link's box (the solids close there, clear of the link)
MAX_NODES = 6_000_000     # grid points per link (the EDT's index arrays: the browser engine is 32-bit); coarser beyond
TOOL_ERROR = 0.01    # mm at print size a grid-built surface may move when it is simplified (`_lighter`)
CRUMB = 0.05         # mm³: bodies this small left by a cut are dropped
GAP_SLACK = 1.0      # grid steps added to the clearance: a node marks a surface up to 0.87 steps off, simplifying moves it
# KD-tree queries on every core (scipy's own threads); one under Pyodide, which has no threads.
WORKERS = 1 if sys.platform == "emscripten" else -1
KEEP_OUT = 1.0       # file mm round a flexible part, seen from above, that pockets and the flat base stay out of


@dataclass
class FlexiInfo:
    """What `find` found, in file units (the scale is applied when reported)."""

    parts: list[int]                 # indices of the flexible parts (after any split)
    piece: list[int]                 # piece id per part (0 = the main piece; flexible pieces 1..n)
    pieces: int                      # flexible pieces (links)
    joints: int                      # joints found (pairs of pieces hooked into each other)
    reach: float                     # how far the flexible parts reach past the main piece's box, file mm
    split: int = 0                   # parts that were split so each flexible piece is its own part

    def to_dict(self, scale: float = 1.0) -> dict[str, Any]:
        return {"parts": self.parts, "pieces": self.pieces, "joints": self.joints,
                "reach_mm": round(self.reach * scale, 2), "split": self.split}


@dataclass
class _Body:
    part: int
    faces: np.ndarray                # face indices of the part
    lo: np.ndarray
    hi: np.ndarray
    volume: float
    tri_lo: np.ndarray = field(repr=False)   # per-face bounds, for sampling only what is near another body
    tri_hi: np.ndarray = field(repr=False)


def body_labels(faces: np.ndarray, n_vertices: int) -> tuple[int, np.ndarray]:
    """(count, body label per face): faces sharing a vertex are one body (a graph of faces and vertices)."""
    m = len(faces)
    if m == 0:
        return 0, np.zeros(0, np.intp)
    rows = np.repeat(np.arange(m), 3)
    cols = faces.ravel() + m
    g = coo_matrix((np.ones(len(rows), np.int8), (rows, cols)), shape=(m + n_vertices, m + n_vertices))
    _, lab = connected_components(g, directed=False)
    face_lab = lab[:m]
    uniq, inv = np.unique(face_lab, return_inverse=True)
    return len(uniq), inv.astype(np.intp)


def _bodies(parts: list[Part]) -> list[_Body]:
    out: list[_Body] = []
    for i, p in enumerate(parts):
        if p.subtype != "normal_part" or len(p.faces) == 0:
            continue
        n, lab = body_labels(p.faces, len(p.vertices))
        tri = p.vertices[p.faces]
        tlo, thi = tri.min(axis=1), tri.max(axis=1)
        # Signed volume per face (tetrahedra to the origin): a body's sum is its volume.
        vol = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0
        for b in range(n):
            sel = np.flatnonzero(lab == b)
            out.append(_Body(i, sel, tlo[sel].min(axis=0), thi[sel].max(axis=0), abs(float(vol[sel].sum())),
                             tlo[sel], thi[sel]))
    return out


def _near_points(part: Part, faces: np.ndarray, tlo: np.ndarray, thi: np.ndarray, lo: np.ndarray, hi: np.ndarray,
                 spacing: float, around: tuple[cKDTree, float] | None = None) -> np.ndarray:
    """Surface samples of `faces` about `spacing` apart, only of the triangles reaching the box lo..hi (and with
    `around` = (tree of points, radius), only of those reaching within the radius of one of those points)."""
    from .strengthen import _samples

    keep = np.all(thi >= lo, axis=1) & np.all(tlo <= hi, axis=1)
    if around is not None and keep.any():
        sel = np.flatnonzero(keep)
        c, half = (tlo[sel] + thi[sel]) / 2, np.linalg.norm(thi[sel] - tlo[sel], axis=1) / 2
        d, _ = around[0].query(c, distance_upper_bound=around[1] + float(half.max()) + 1e-9, workers=WORKERS)
        keep[sel] = d <= around[1] + half
    if not keep.any():
        return np.zeros((0, 3))
    f = part.faces[faces[keep]]
    # Widen the spacing where the triangles' area would need too many samples.
    tri = part.vertices[f]
    area = float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()) / 2
    s = max(spacing, float(np.sqrt(2 * area / MAX_SAMPLES)))
    pts = _samples(part.vertices, f, s)[0]
    pts = pts[np.all((pts >= lo) & (pts <= hi), axis=1)]
    # Neighbouring triangles' lattices repeat their shared edges and corners: a KD-tree of many identical points
    # builds very slowly (295 s for a Mew's 13 pairs), so keep one point per s/2 cell.
    # One key per cell (np.unique over rows sorts them lexically: 25 s of a Mew's joint opening).
    cell = np.floor(pts / (s / 2)).astype(np.int64)
    if len(cell) == 0:
        return pts
    cell -= cell.min(axis=0)
    span = cell.max(axis=0) + 1
    _, first = np.unique((cell[:, 0] * span[1] + cell[:, 1]) * span[2] + cell[:, 2], return_index=True)
    return np.asarray(pts[np.sort(first)])


def _sampled_gap(parts: list[Part], a: _Body, b: _Body, lo: np.ndarray, hi: np.ndarray, reach: float,
                 spacing: float, within: float, around: np.ndarray | None = None,
                 radius: float = 0.0) -> tuple[float, np.ndarray]:
    """(smallest distance from a's samples in lo..hi to b's within `reach` of that box, a's samples at most `within`
    from b). With `around`: a's triangles within `radius` of those points only, b's within `radius` + `reach`."""
    tree = cKDTree(around) if around is not None else None
    pa = _near_points(parts[a.part], a.faces, a.tri_lo, a.tri_hi, lo, hi, spacing,
                      (tree, radius) if tree is not None else None)
    pb = _near_points(parts[b.part], b.faces, b.tri_lo, b.tri_hi, lo - reach, hi + reach, spacing,
                      (tree, radius + reach) if tree is not None else None)
    if len(pa) == 0 or len(pb) == 0:
        return float("inf"), pa[:0]
    d, _ = cKDTree(pb).query(pa, distance_upper_bound=reach, workers=WORKERS)
    return float(d.min()), pa[d <= within]


def _gap(parts: list[Part], a: _Body, b: _Body, reach: float) -> float:
    """The distance between the surfaces of bodies a and b as far as the pieces need it: at most TOUCH when they
    touch (measured down to SPACING apart), else a sampled distance (inf over `reach`).

    Samples lie on the surfaces, so a sampled distance d_s is never under the true one d, and d >= d_s - 2 x step
    (each of the closest pair is within one step of a sample). A coarse pass (STEPS[0] apart) decides most pairs (a
    joint's gap needs no finer measure); a pair that may touch (d_s - 2 x step <= TOUCH) is sampled again finer, only
    round the samples that may be within TOUCH (d_s <= TOUCH + 2 x step). Sampling every box two bodies share
    SPACING apart took 3-5 s a pair on a Mew's 1M-triangle body; one fine pass over a box round those samples, 1-4 s
    a pair of its small links (the box was most of a link)."""
    lo, hi = np.maximum(a.lo, b.lo - reach), np.minimum(a.hi, b.hi + reach)
    if np.any(lo > hi):
        return float("inf")
    step = STEPS[0]
    dc, close = _sampled_gap(parts, a, b, lo, hi, reach + 2 * step, step, TOUCH + 2 * step)
    if not np.isfinite(dc) or dc > reach:
        return float("inf")
    for finer in STEPS[1:]:
        if dc <= TOUCH or dc - 2 * step > TOUCH or len(close) == 0:
            break
        d, close = _sampled_gap(parts, a, b, lo, hi, TOUCH + 2 * step, finer, TOUCH + 2 * finer, close, step)
        dc, step = min(dc, d), finer
    return dc


def _boxes_cross(lo1: np.ndarray, hi1: np.ndarray, lo2: np.ndarray, hi2: np.ndarray) -> bool:
    """Whether two boxes interpenetrate (overlap with some depth on every axis)."""
    return bool(np.all(np.minimum(hi1, hi2) - np.maximum(lo1, lo2) > 0))


def find(parts: list[Part]) -> tuple[list[Part], FlexiInfo | None]:
    """The parts (split where a part holds bodies of different pieces) and what is flexible, or None (module doc)."""
    bodies = _bodies(parts)
    if not 2 <= len(bodies) <= MAX_BODIES:
        return parts, None
    n = len(bodies)
    # Pieces: bodies within TOUCH of each other (union-find); joints: gaps up to JOINT_GAP.
    root = list(range(n))

    def top(i: int) -> int:
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i

    near: list[tuple[int, int, float]] = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = bodies[i], bodies[j]
            if np.any(a.lo > b.hi + JOINT_GAP) or np.any(b.lo > a.hi + JOINT_GAP):
                continue
            d = _gap(parts, a, b, JOINT_GAP)
            if d <= TOUCH:
                root[top(i)] = top(j)
            elif d <= JOINT_GAP:
                near.append((i, j, d))
    piece_of = np.array([top(i) for i in range(n)])
    ids = sorted(set(piece_of.tolist()))
    vol = {p: sum(bodies[i].volume for i in range(n) if piece_of[i] == p) for p in ids}
    main = max(ids, key=lambda p: vol[p])
    box = {p: (np.min([bodies[i].lo for i in range(n) if piece_of[i] == p], axis=0),
               np.max([bodies[i].hi for i in range(n) if piece_of[i] == p], axis=0)) for p in ids}
    # Joints between pieces: a gap in range AND the pieces' boxes interpenetrating (hooked into each other).
    joints: dict[tuple[int, int], float] = {}
    for i, j, d in near:
        p, q = int(piece_of[i]), int(piece_of[j])
        if p == q or not _boxes_cross(*box[p], *box[q]):
            continue
        pair = (min(p, q), max(p, q))
        joints[pair] = min(d, joints.get(pair, float("inf")))
    # Flexible: reached from the main piece through joints.
    seen, front = {main}, [main]
    while front:
        p = front.pop()
        for (a2, b2) in joints:
            other = b2 if a2 == p else a2 if b2 == p else None
            if other is not None and other not in seen:
                seen.add(other)
                front.append(other)
    flex = sorted(seen - {main})
    if not flex:
        return parts, None
    number = {p: k + 1 for k, p in enumerate(flex)}          # flexible pieces 1..n; everything else 0
    # One part per (part, flexible piece); the rest of a split part keeps its place (and name).
    out: list[Part] = []
    piece: list[int] = []
    extra: list[tuple[Part, int]] = []
    split = 0
    for pi, part in enumerate(parts):
        mine = [i for i in range(n) if bodies[i].part == pi]
        kinds = {number.get(int(piece_of[i]), 0) for i in mine}
        if len(kinds) <= 1:
            out.append(part)
            piece.append(kinds.pop() if kinds else 0)
            continue
        split += 1
        groups: dict[int, list[np.ndarray]] = {}
        for i in mine:
            groups.setdefault(number.get(int(piece_of[i]), 0), []).append(bodies[i].faces)
        keep0 = 0 if 0 in groups else min(groups)
        for k in sorted(groups):
            sub = _subpart(part, np.sort(np.concatenate(groups[k])), part.name if k == keep0 else f"{part.name} link {k}")
            if k == keep0:
                out.append(sub)
                piece.append(k)
            else:
                extra.append((sub, k))
    for sub, k in extra:
        out.append(sub)
        piece.append(k)
    flexible = [i for i, k in enumerate(piece) if k > 0]
    main_lo, main_hi = box[main]
    reach = 0.0
    for i in flexible:
        v = out[i].vertices[np.unique(out[i].faces)]
        out_of = np.maximum(np.maximum(main_lo - v, v - main_hi), 0.0)
        reach = max(reach, float(np.linalg.norm(out_of, axis=1).max()))
    used = sum(1 for (p, q) in joints if p in seen and q in seen)
    return out, FlexiInfo(flexible, piece, len(flex), used, reach, split)


def _subpart(part: Part, faces: np.ndarray, name: str) -> Part:
    """The part's triangles `faces` (sorted) as a part of its own: vertices compacted, per-triangle attributes
    (paint) renumbered."""
    f = part.faces[faces]
    used, inv = np.unique(f, return_inverse=True)
    new_of = {int(old): k for k, old in enumerate(faces.tolist())}
    extra = {new_of[i]: a for i, a in part.tri_extra.items() if i in new_of}
    return replace(part, name=name, vertices=part.vertices[used], faces=inv.reshape(-1, 3).astype(np.int64),
                   tri_extra=extra, settings=dict(part.settings))


def rigid(parts: list[Part], flexible: set[int] | frozenset[int]) -> list[Part]:
    """The parts that are not flexible (the shape the fit, the floor and the pockets see)."""
    return [p for i, p in enumerate(parts) if i not in flexible]


Region = Callable[[np.ndarray, np.ndarray, float], np.ndarray]     # as conform.Region: cells (centres, size) -> bool


def keep_out(parts: list[Part], flexible: set[int] | frozenset[int]) -> Region | None:
    """Cells a magnet pocket or the flat base must not cover (None: no flexible parts): within KEEP_OUT of a
    flexible part seen from above. A pocket's cutting cylinder rises from under the bed, so a link lying beside the
    body would be cut; a flat base reaching it would fuse it. Each part's outline is its convex hull from above: a
    link is a compact solid, and where it is not the area is only larger (safe), never smaller."""
    import shapely
    from shapely.geometry import MultiPoint

    hulls = [MultiPoint(parts[i].vertices[:, :2]).convex_hull.buffer(KEEP_OUT)
             for i in sorted(flexible) if i < len(parts) and len(parts[i].vertices)]
    if not hulls:
        return None
    area = shapely.union_all(hulls)

    def inside(gx: np.ndarray, gy: np.ndarray, step: float) -> np.ndarray:
        # A cell is out when any of it reaches the area (its centre within half a cell of it).
        return np.asarray(shapely.intersects_xy(area.buffer(step / 2), gx, gy), bool)
    return inside


@dataclass
class JointResult:
    """`clear_joints`' result for the report (print mm)."""

    before: float                    # narrowest joint before, at the print size (inf: none within the clearance)
    after: float                     # ... after opening
    opened: int                      # links changed (cut and/or thickened)
    removed_mm3: float
    broken: list[str]                # links the cut split into more than one body (a thin hook cut through)
    added_mm3: float = 0.0
    thickened: int = 0               # links thickened (thinner than the wall)
    grow_mm: float = 0.0             # the most any link grew on each side

    def to_dict(self) -> dict[str, Any]:
        return {"before_mm": round(self.before, 3) if np.isfinite(self.before) else None,
                "after_mm": round(self.after, 3) if np.isfinite(self.after) else None,
                "opened": self.opened, "removed_mm3": round(self.removed_mm3, 3), "broken": self.broken,
                "added_mm3": round(self.added_mm3, 3), "thickened": self.thickened, "grow_mm": round(self.grow_mm, 3)}


# Each part's triangle bounds, by the arrays they were measured on (held, so an id is never reused while cached):
# a 1M-triangle body was re-measured on each of ~80 sample calls of one joint opening.
_TRI_BOUNDS: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
TRI_BOUNDS_CACHE = 24


def _tri_bounds(q: Part) -> tuple[np.ndarray, np.ndarray]:
    """(per-triangle min corner, max corner) of part q, cached."""
    key = (id(q.vertices), id(q.faces))
    hit = _TRI_BOUNDS.get(key)
    if hit is not None and hit[0] is q.vertices and hit[1] is q.faces:
        return hit[2], hit[3]
    tri = q.vertices[q.faces]
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    while len(_TRI_BOUNDS) >= TRI_BOUNDS_CACHE:
        _TRI_BOUNDS.pop(next(iter(_TRI_BOUNDS)))
    _TRI_BOUNDS[key] = (q.vertices, q.faces, lo, hi)
    return lo, hi


def _samples_of(parts: list[Part], idx: list[int], lo: np.ndarray, hi: np.ndarray, spacing: float) -> np.ndarray:
    """Surface samples of parts `idx` about `spacing` apart in the box lo..hi."""
    pts = []
    for j in idx:
        q = parts[j]
        if len(q.faces) == 0 or np.any(q.vertices.min(axis=0) > hi) or np.any(q.vertices.max(axis=0) < lo):
            continue
        tlo, thi = _tri_bounds(q)
        pts.append(_near_points(q, np.arange(len(q.faces)), tlo, thi, lo, hi, spacing))
    pts = [p for p in pts if len(p)]
    return np.vstack(pts) if pts else np.zeros((0, 3))


def _distance(parts: list[Part], i: int, others: list[int], lo: np.ndarray, hi: np.ndarray, reach: float,
              spacing: float) -> tuple[cKDTree | None, np.ndarray, np.ndarray]:
    """(KD-tree of the other parts' samples within `reach` of the box lo..hi, part i's samples in the box, their
    distance to the tree: inf beyond `reach`). Samples `spacing` apart."""
    nb = _samples_of(parts, others, lo - reach, hi + reach, spacing)
    own = _samples_of(parts, [i], lo, hi, spacing)
    if len(nb) == 0 or len(own) == 0:
        return None, own, np.full(len(own), np.inf)
    tree = cKDTree(nb)
    d, _ = tree.query(own, distance_upper_bound=reach, workers=WORKERS)
    return tree, own, d



@dataclass
class _Grid:
    """A box of grid nodes h apart from `o` (x, y, z order), n nodes per axis."""

    o: np.ndarray
    h: float
    n: tuple[int, int, int]

    @staticmethod
    def over(lo: np.ndarray, hi: np.ndarray, h: float) -> "_Grid":
        while np.prod(np.ceil((hi - lo) / h) + 2 * PAD + 1) > MAX_NODES:     # a big part: a coarser grid
            h *= 1.25
        n = np.ceil((hi - lo) / h).astype(np.intp) + 2 * PAD + 1
        return _Grid(lo - PAD * h, h, (int(n[0]), int(n[1]), int(n[2])))

    @property
    def lo(self) -> np.ndarray:
        return self.o

    @property
    def hi(self) -> np.ndarray:
        return self.o + (np.array(self.n) - 1) * self.h

    def axis(self, k: int) -> np.ndarray:
        return self.o[k] + np.arange(self.n[k]) * self.h

    def at(self, field: np.ndarray, p: np.ndarray) -> np.ndarray:
        """`field` at the nodes nearest points p (clamped into the grid)."""
        idx = np.clip(np.rint((p - self.o) / self.h).astype(np.intp), 0, np.array(self.n) - 1)
        return np.asarray(field[idx[:, 0], idx[:, 1], idx[:, 2]])


def _triangles_over(parts: list[Part], idx: list[int], g: _Grid) -> np.ndarray:
    """The triangles of parts `idx` over the grid's columns (seen from above, all heights: ray parity needs every
    crossing of a column)."""
    lo, hi = g.lo, g.hi
    out = []
    for j in idx:
        tri = parts[j].vertices[parts[j].faces]
        keep = np.all(tri[:, :, :2].max(axis=1) >= lo[:2], axis=1) & np.all(tri[:, :, :2].min(axis=1) <= hi[:2], axis=1)
        if keep.any():
            out.append(tri[keep])
    return np.vstack(out) if out else np.zeros((0, 3, 3))


def _signed(parts: list[Part], idx: list[int], g: _Grid, exact: bool = False) -> np.ndarray | None:
    """Signed distance (negative inside) of the union of parts `idx` at the grid's nodes, float32; None when none of
    them reaches the grid. Inside by ray parity along z (`strengthen._inside_grid`); the distance is scipy's EDT to the
    nodes nearest surface samples (up to 0.87 h off). `exact`: nodes within 2 h of the surface are measured again to
    samples h/3 apart, so a surface built on the field (a thickened link) has no grid steps."""
    from scipy import ndimage

    from .strengthen import _inside_grid

    near = _samples_of(parts, idx, g.lo - 2 * g.h, g.hi + 2 * g.h, g.h)
    if len(near) == 0:
        return None
    ix = np.rint((near - g.o) / g.h).astype(np.intp)
    ix = ix[np.all((ix >= 0) & (ix < np.array(g.n)), axis=1)]
    if len(ix) == 0:
        # Samples only in the margin round the grid: with no surface node the EDT would measure to the grid's
        # border instead (a field of small made-up distances).
        return None
    free = np.ones(g.n, bool)
    free[ix[:, 0], ix[:, 1], ix[:, 2]] = False
    d = np.asarray(ndimage.distance_transform_edt(free, sampling=g.h), np.float32)
    del free
    if exact:
        band = np.argwhere(d <= 2 * g.h)
        pts = g.o + band * g.h
        fine = _samples_of(parts, idx, pts.min(axis=0) - 3 * g.h, pts.max(axis=0) + 3 * g.h, g.h / 3)
        if len(fine):
            dd, _ = cKDTree(fine).query(pts, distance_upper_bound=4 * g.h, workers=WORKERS)
            d[band[:, 0], band[:, 1], band[:, 2]] = np.minimum(dd, 4 * g.h).astype(np.float32)
    tri = _triangles_over(parts, idx, g)
    if len(tri):
        inside = _inside_grid(tri, g.axis(0), g.axis(1), g.axis(2)).transpose(1, 0, 2)
        d[inside] *= -1
    return d


def _thickness(sd: np.ndarray, g: _Grid, pts: np.ndarray) -> np.ndarray:
    """How thick the solid of signed distance `sd` is at its surface points `pts`, walking inward along the field's
    gradient: twice the deepest point reached before leaving the solid (a wall's mid-surface lies half its thickness
    in), or the chord to where the walk leaves it where that is far longer. At most 2 x RIDGE.

    The depth reading is the calibrated one (it reads a 0.5 mm tube 0.37-0.49 thick on this grid, and the shrunk
    Mew's links thickened enough on it); but next to a convex edge the walk runs beside the side face and its depth
    stays under the distance to it, so a 3 mm square bar read 0.66 mm (25th percentile) and was "thickened". There
    the chord crosses to the far face: a chord over twice the depth reading (plus two steps) is an edge, not a wall."""
    if len(pts) == 0:
        return np.zeros(0)
    h = g.h
    grad = np.stack([g.at(sd, pts + h * e) - g.at(sd, pts - h * e) for e in np.eye(3)], axis=1)
    inward = -grad / np.maximum(np.linalg.norm(grad, axis=1, keepdims=True), 1e-9)
    steps = np.arange(1, int(np.ceil(2 * RIDGE / (h / 2))) + 1) * (h / 2)
    val = np.stack([g.at(sd, pts + inward * s) for s in steps], axis=1)          # < 0 inside
    inside = val < 0
    seen = np.cumsum(inside, axis=1) > 0                                         # been inside
    out = seen & ~inside                                                         # left again after that
    gone = np.cumsum(out, axis=1) > 0                                            # once out, stays out
    depth = np.where(gone, 0.0, -val)
    depth[steps[None, :].repeat(len(pts), 0) > RIDGE] = 0.0                      # the depth walk's own reach
    t_depth = 2 * np.clip(depth.max(axis=1), 0.0, None)
    # The chord: the first step out, interpolated to where the field crosses 0; 2 x RIDGE when no exit that far.
    has = out.any(axis=1)
    k = np.argmax(out, axis=1)
    chord = np.full(len(pts), 2 * RIDGE)
    r = np.flatnonzero(has)
    kk = k[r]
    v1, v0 = val[r, kk], val[r, np.maximum(kk - 1, 0)]
    frac = np.clip(-v0 / np.maximum(v1 - v0, 1e-9), 0.0, 1.0)
    chord[r] = steps[np.maximum(kk - 1, 0)] + frac * (h / 2)
    t = np.where(chord > 2 * t_depth + 2 * h, chord, t_depth)
    t[~seen.any(axis=1)] = 0.0                                                   # never inside: not measured
    return np.asarray(np.minimum(t, 2 * RIDGE))


@dataclass
class _Thick:
    """How thick a piece is over its surface: thickness (`_thickness`) at surface points, read anywhere as the
    median of the nearest few (so both links of a joint read the same values at the same place)."""

    tree: cKDTree
    t: np.ndarray

    def at(self, p: np.ndarray) -> np.ndarray:
        k = min(THICK_K, len(self.t))
        _, idx = self.tree.query(p, k=k, workers=WORKERS)
        idx = idx.reshape(len(p), k)
        return np.asarray(np.median(self.t[idx], axis=1))


def _piece_thickness(parts: list[Part], members: list[int]) -> tuple[_Thick | None, dict[int, float]]:
    """(thickness over the piece's surface, each member's wall: the WALL_PCT percentile of its thickness). The
    piece's parts are measured as one solid (they overlap and print as one), on its surface only."""
    lo = np.min([_bounds(parts[j])[0] for j in members], axis=0)
    hi = np.max([_bounds(parts[j])[1] for j in members], axis=0)
    g = _Grid.over(lo - RIDGE, hi + RIDGE, 2 * GRID)
    sd = _signed(parts, members, g, exact=True)
    walls: dict[int, float] = {}
    if sd is None:
        return None, walls
    rng = np.random.default_rng(0)
    pts_all, t_all = [], []
    for j in members:
        pts = _samples_of(parts, [j], lo, hi, g.h)
        if len(pts) > THICK_SAMPLES:
            pts = pts[rng.choice(len(pts), THICK_SAMPLES, replace=False)]
        pts = pts[np.abs(g.at(sd, pts)) <= 1.5 * g.h]          # on the piece's surface (not inside a piece-mate)
        t = _thickness(sd, g, pts)
        ok = t > 0
        walls[j] = float(np.percentile(t[ok], WALL_PCT)) if ok.any() else float("inf")
        pts_all.append(pts[ok])
        t_all.append(t[ok])
    pts = np.vstack(pts_all)
    if len(pts) == 0:
        return None, walls
    return _Thick(cKDTree(pts), np.concatenate(t_all)), walls


def _line_offset(sd_a: np.ndarray, sd_b: np.ndarray, g: _Grid, thick_a: _Thick | None, thick_b: _Thick | None,
                 grow_a: float, grow_b: float, gap: float) -> np.ndarray:
    """Where the line between pieces a and b lies, per grid node (`clear_joints`): a keeps the points with
    sd_b - sd_a >= gap + c, b those with sd_a - sd_b >= gap - c (so they end `gap` apart). c puts the line where both
    come out equally thick; 0 away from where they meet.

    Across the joint (1D): a's face at 0 and b's at g0 (g0 = sd_a + sd_b at a point between them). Each side can
    grow on its far face by `free`: its growth, less what the other piece needs there (a bar inside the other link's
    hook faces it on both sides and has no room; a hook's outside has all of it). With a's face at f and b's at
    f + gap, a ends t_a + free_a + f thick and b t_b + free_b + g0 - f - gap: equal at
    f = (t_b + free_b - t_a - free_a + g0 - gap) / 2, kept within what each can reach (a's face at most grow_a out,
    b's at most grow_b). a's face is where sd_b - sd_a = gap + c, so c = (t_a + free_a) - (t_b + free_b), within
    [g0 - gap - 2 grow_a, gap + 2 grow_b - g0]. Thickness is read where the joint is (`_Thick`), so a thin bar beside
    a thick hook on the same link keeps its own share (one figure per joint had cut a 0.6 mm bar to 0.3 mm)."""
    c = np.zeros(sd_a.shape, np.float32)
    if thick_a is None or thick_b is None:
        return c
    reach = gap + 2 * MAX_GROW + 2 * g.h
    band = np.argwhere((sd_a < reach) & (sd_b < reach))
    if len(band) == 0:
        return c
    nodes = g.o + band * g.h
    sa = sd_a[band[:, 0], band[:, 1], band[:, 2]].astype(np.float64)
    sb = sd_b[band[:, 0], band[:, 1], band[:, 2]].astype(np.float64)

    def side(sd_self: np.ndarray, own: np.ndarray, thick: _Thick, sd_other: np.ndarray, grow: float) -> np.ndarray:
        """Thickness plus the room to grow on the far face, seen from each node."""
        grad = np.stack([g.at(sd_self, nodes + g.h * e) - g.at(sd_self, nodes - g.h * e) for e in np.eye(3)], axis=1)
        out = grad / np.maximum(np.linalg.norm(grad, axis=1, keepdims=True), 1e-9)
        t = thick.at(nodes)
        far = nodes - out * (own + t + g.h)[:, None]          # just past the far face
        return np.asarray(t + np.clip(g.at(sd_other, far) - gap, 0.0, grow))

    want = side(sd_a, sa, thick_a, sd_b, grow_a) - side(sd_b, sb, thick_b, sd_a, grow_b)
    g0 = sa + sb
    lo, hi = g0 - gap - 2 * grow_a, gap + 2 * grow_b - g0
    c[band[:, 0], band[:, 1], band[:, 2]] = np.where(lo <= hi, np.clip(want, lo, hi), hi)
    return c


def _solid(phi: np.ndarray, g: _Grid) -> trimesh.Trimesh | None:
    """The surface phi = 0 (negative inside) over the grid, closed at its border, simplified (`_lighter`)."""
    from .strengthen import _marching_tets

    phi[[0, -1], :, :] = 2 * g.h
    phi[:, [0, -1], :] = 2 * g.h
    phi[:, :, [0, -1]] = 2 * g.h
    nx, ny, nz = phi.shape
    # Only the cubes the surface can pass through: phi changes by at most 2 per mm (a difference of two distances), so
    # a cube it crosses has a corner within 2 sqrt(3) h.
    band = np.argwhere(np.abs(phi[:-1, :-1, :-1]) <= 4 * g.h)
    if len(band) == 0:
        return None
    cubes = (band[:, 0].astype(np.int64) * ny + band[:, 1]) * nz + band[:, 2]
    sv, sf = _marching_tets(phi, cubes, g.o, g.h)
    return _lighter(sv, sf) if len(sf) else None


def _lighter(v: np.ndarray, f: np.ndarray) -> trimesh.Trimesh:
    """A grid-built solid simplified to within TOOL_ERROR mm (meshoptimizer, `simplify.py`): its grid-fine surface
    becomes the link's, and left as it was it took a Mew's 1,800-triangle links to 100-160k triangles each."""
    from .repair import repaired
    from .simplify import clean, compact, simplify_indices

    mesh = trimesh.Trimesh(v, f, process=False)
    mesh.merge_vertices()
    v0, f0 = np.asarray(mesh.vertices, np.float64), np.asarray(mesh.faces, np.int64)
    extent = float(np.ptp(v0, axis=0).max())
    if extent <= 0:
        return mesh
    fs, _ = simplify_indices(v0, f0, max(4, len(f0) // 100), TOOL_ERROR / extent)
    fs = clean(fs)
    if len(fs) == 0:
        return mesh
    # Collapses can pinch two sheets into one edge (on four faces, a few per joint): `repaired` separates them.
    vs, fs = repaired(*compact(v0, fs))
    light = trimesh.Trimesh(vs, fs, process=False)
    # The boolean needs a closed solid: keep the full one where the simplified surface is not (manifold's check).
    return light if light.is_watertight and light.is_winding_consistent else mesh


# Opened parts by (geometry of the links and their neighbours, clearance, wall): the quick and the full analysis open
# the same joints, and an unchanged figure re-analysed (a colour edit) reuses them.
_OPENED: dict[bytes, tuple[list[Part], JointResult]] = {}
OPENED_CACHE = 4


def clear_joints(parts: list[Part], piece: list[int], gap: float,
                 wall: float = WALL) -> tuple[list[Part], JointResult]:
    """`parts` (print mm) with every joint opened to at least `gap`, and links thinner than `wall` thickened first.
    `piece`: per part, its piece (0 = rigid; parts past the list, such as the flat base and the pads, are rigid).
    The rigid parts keep their shape: only links change. `gap` 0 leaves everything as it is.

    Per link, in order, on a grid over the link (GRID apart, `_signed`):
    - Thicken: a link whose typical wall (`_piece_thickness`) is under `wall` grows by half the difference on every side (at most
      MAX_GROW), so it is about `wall` thick: shrinking a figure thins its links (a 58 % Mew's were 0.5-0.9 mm, and a
      crossbar left 0.2 mm after the cut broke).
    - Cut: the link keeps out of `gap` round the rigid parts and the links already done (as they now are), and on
      its side of a dividing line with each link still to do (`_line_offset`: placed point by point so both come
      out equally thick where they meet; that link then keeps `gap` from this one as cut, which is what holds the
      gap).
      Cutting each joint wholly from the link done first had taken it all off a thin crossbar.
    A thickened link is the grid's surface (simplified to TOOL_ERROR); one only cut keeps its own surface (manifold
    difference with the grid-built cutter). The bed (the lowest point of all the parts) bounds the growth."""
    try:
        return _clear_joints(parts, piece, gap, wall)
    finally:
        _TRI_BOUNDS.clear()          # the bounds of a 1M-triangle body (~80 MB) are not kept between calls


def _clear_joints(parts: list[Part], piece: list[int], gap: float, wall: float) -> tuple[list[Part], JointResult]:
    """`clear_joints`' work (its doc)."""
    from .model3mf import parts_digest
    from .repair import repaired
    from .shell import from_manifold, to_manifold

    key = parts_digest(parts) + repr((piece, round(gap, 4), round(wall, 4))).encode()
    if key in _OPENED:
        return _OPENED[key]
    kind = [piece[i] if i < len(piece) else 0 for i in range(len(parts))]
    out = list(parts)
    before, after, opened, removed, added, thickened = float("inf"), float("inf"), 0, 0.0, 0.0, 0
    broken: list[str] = []
    links = [i for i, k in enumerate(kind) if k != 0 and parts[i].subtype == "normal_part" and len(parts[i].faces)]
    if gap <= 0 or not links:
        res = JointResult(before, after, 0, 0.0, broken)
        return out, res
    bed = float(min(p.vertices[:, 2].min() for p in parts if p.subtype == "normal_part" and len(p.vertices)))
    # Each flexible piece's thickness, and each link's growth: half what its wall lacks of `wall`.
    thick: dict[int, _Thick | None] = {}
    grow: dict[int, float] = {}
    for k in sorted({kind[i] for i in links}):
        members = [i for i in links if kind[i] == k]
        thick[k], walls = _piece_thickness(parts, members)
        for i in members:
            grow[i] = float(np.clip((wall - walls.get(i, np.inf)) / 2, 0.0, MAX_GROW)) if wall > 0 else 0.0
    piece_grow = {k: max(grow[i] for i in links if kind[i] == k) for k in thick}
    done: set[int] = set()
    for i in links:
        done.add(i)                     # whatever happens below, the link is final from here on
        mine = [j for j in range(len(parts)) if kind[j] == kind[i] and parts[j].subtype == "normal_part"]
        others = [j for j in range(len(parts)) if kind[j] != kind[i] and parts[j].subtype == "normal_part"]
        lo, hi = _bounds(parts[i])
        reach = gap + grow[i] + max(grow.values()) + 2 * GRID
        _, _, d0 = _distance(parts, i, others, lo, hi, reach + RIDGE, GRID)
        if len(d0):
            before = min(before, float(d0.min()))
        if grow[i] <= 0:
            # Nothing to do only if every neighbour is still clear as it now is (a link done earlier may have
            # grown towards this one).
            _, _, d_now = _distance(out, i, others, lo, hi, reach + RIDGE, GRID)
            if len(d_now) == 0 or d_now.min() >= gap + GAP_SLACK * GRID:
                continue
        g = _Grid.over(lo - grow[i] - RIDGE, hi + grow[i] + RIDGE, min(GRID, gap / 6))
        box = [j for j in range(len(parts)) if parts[j].subtype == "normal_part" and
               np.all(_bounds(parts[j])[0] <= g.hi) and np.all(_bounds(parts[j])[1] >= g.lo)]
        # The dividing lines are measured on the parts as they came; the gap itself is kept from what is final.
        sd_a = _signed(parts, [i], g, exact=grow[i] > 0)
        assert sd_a is not None
        sd_mine = sd_a if mine == [i] else _signed(parts, [j for j in mine if j in box], g)
        assert sd_mine is not None
        slack = np.float32(GAP_SLACK * g.h)
        # Negative where the link must not be: within `gap` of a rigid part or a link already done (as it now is),
        # or past its dividing line with a link still to do (which then keeps `gap` from this one as cut).
        cutter = None
        final = [j for j in others if j in box and (kind[j] == 0 or j in done)]
        if final and (sd_f := _signed(out, final, g)) is not None:
            cutter = sd_f - np.float32(gap) - slack
        for k in sorted({kind[j] for j in others if kind[j] != 0 and j in box and j not in done}):
            group = [j for j in others if kind[j] == k and j in box]
            if (sd_b := _signed(parts, group, g)) is None:
                continue
            c = _line_offset(sd_mine, sd_b, g, thick[kind[i]], thick[k], piece_grow[kind[i]], piece_grow[k], gap)
            line = sd_b - sd_mine - np.float32(gap) - c - 2 * slack
            cutter = line if cutter is None else np.minimum(cutter, line)
        mesh = out[i].mesh()
        mesh.merge_vertices()
        body = to_manifold(mesh)
        if grow[i] > 0:
            # The thickened link: within grow of the link, above the bed, out of the cutter (one field, no boolean).
            z = g.axis(2)[None, None, :].astype(np.float32)
            # The bed limit one grid step up: where it meets another limit the grid's surface dips up to a step
            # below it (and pushing those vertices back up after slid faces sideways into a joint: 0.27 mm).
            phi = np.maximum(sd_a - np.float32(grow[i]), np.float32(bed + g.h) - z)
            if cutter is not None:
                phi = np.maximum(phi, -cutter)
            solid = _solid(phi, g)
            cut = to_manifold(solid) if solid is not None else None
        else:
            if cutter is None or cutter.min() >= 0:
                continue
            tool = _solid(cutter, g)
            cut = body - to_manifold(tool) if tool is not None else body
        if cut is None or cut.volume() <= 0:
            broken.append(out[i].name)
            continue
        change = cut.volume() - body.volume()
        removed += max(0.0, -change)
        added += max(0.0, change)
        m = from_manifold(cut)
        v, f = _without_crumbs(*repaired(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64)))
        if body_labels(f, len(v))[0] > body_labels(mesh.faces, len(mesh.vertices))[0]:
            broken.append(out[i].name)
        out[i] = remesh_part(out[i], trimesh.Trimesh(v, f, process=False))
        opened += 1
        thickened += int(grow[i] > 0)
    for i in links:                     # measured when every link is done (a later link moves away from this one)
        others = [j for j in range(len(out)) if kind[j] != kind[i] and out[j].subtype == "normal_part"]
        lo, hi = _bounds(out[i])
        _, _, d1 = _distance(out, i, others, lo, hi, gap + 4 * GRID, GRID)
        if len(d1):
            after = min(after, float(d1.min()))
    res = JointResult(before, after, opened, removed, broken, added, thickened,
                      max(grow.values()) if grow else 0.0)
    while len(_OPENED) >= OPENED_CACHE:
        _OPENED.pop(next(iter(_OPENED)))
    _OPENED[key] = (out, res)
    return out, res


def _without_crumbs(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The mesh without bodies under CRUMB mm³: a dividing line passing a node or two outside the link leaves specks
    of the grid's surface there."""
    n, lab = body_labels(f, len(v))
    if n <= 1:
        return v, f
    tri = v[f]
    vol = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0
    per = np.abs(np.bincount(lab, weights=vol, minlength=n))
    keep = per >= min(CRUMB, float(per.max()))
    return v, f[keep[lab]]


def _bounds(part: Part) -> tuple[np.ndarray, np.ndarray]:
    return part.vertices.min(axis=0), part.vertices.max(axis=0)
