"""Flexi figures: print-in-place jointed pieces, such as an articulated tail printed as a chain of links.

A flexi prints its links as separate solids hooked into one another with a small clearance between them (the
joint), so the links move once printed. For pokefit that changes three things:

- The links are not a rigid shape. A tail printed straight curls or lies loose in the ball, so fitting it straight
  sizes the figure for the wrong shape (a Mew keychain's 94 mm tail made its 43 mm body fit at 31 %). `find` names
  the flexible parts as the file loads; the fit, the floor choice, the conform step (bend, press, flat base), the
  pads, the magnet pockets and strengthen use the rest (`rigid`). How far the links reach past the body is reported
  (`FlexiInfo.reach`), so the user can choose the size (the "Scale %" override goes past the largest fit).
- Bending, pressing, filling under or thickening a link would close its joint, so none of those touch the links.
- Scaling the figure down scales its joints' clearance down too: 0.4 mm at 60 % is 0.24 mm and the links fuse.
  `clear_joints` opens every joint back to `Params.flexi_gap` at the print size, taking the material from the
  flexible side only (the body keeps its shape, pockets and paint).

Finding them (`find`): each part is split into bodies (faces joined through shared vertices); bodies closer than
TOUCH are one rigid piece (a link fused to the body, an eye on a head). A piece is flexible when it is joined to the
main piece (the largest by volume) through a chain of joints: two pieces with a gap of TOUCH..JOINT_GAP between
them and interpenetrating bounding boxes (one hooks into the other; a part merely lying near the body is not a joint).
Distances are measured between surface samples SPACING apart, inside the boxes where they can be that close.
A part holding bodies of different pieces is split so each flexible piece is a part of its own (the parts are what
the rest of pokefit works on; an STL flexi is one part with every link a body in it).
"""
from __future__ import annotations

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
CLEARANCE = 0.4      # mm at print size: joints are opened to this by default (`Params.flexi_gap`)
GRID = 0.04          # mm at print size: the grid the grown neighbours are built on (`clear_joints`)
PAD = 3              # grid steps round a link's box (the cutting solid closes there, clear of the link)
MAX_NODES = 6_000_000     # grid points per joint (the EDT's index arrays: the browser engine is 32-bit); coarser beyond
TOOL_ERROR = 0.01    # mm at print size the cutting solid's surface may move when it is simplified (`_lighter`)
GAP_SLACK = 1.0      # grid steps added to the clearance: a node marks a surface up to 0.87 steps off, simplifying moves it
NEAR_STEP = 0.1      # mm at print size: the coarse samples that find where a link comes near a neighbour
JOIN = 1.0           # mm at print size: such places closer than this are one joint (one box cut, `_joint_boxes`)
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
        d, _ = around[0].query(c, distance_upper_bound=around[1] + float(half.max()) + 1e-9)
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
    d, _ = cKDTree(pb).query(pa, distance_upper_bound=reach)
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
    opened: int                      # links cut
    removed_mm3: float
    broken: list[str]                # links the cut split into more than one body (a thin hook cut through)

    def to_dict(self) -> dict[str, Any]:
        return {"before_mm": round(self.before, 3) if np.isfinite(self.before) else None,
                "after_mm": round(self.after, 3) if np.isfinite(self.after) else None,
                "opened": self.opened, "removed_mm3": round(self.removed_mm3, 3), "broken": self.broken}


def _samples_of(parts: list[Part], idx: list[int], lo: np.ndarray, hi: np.ndarray, spacing: float) -> np.ndarray:
    """Surface samples of parts `idx` about `spacing` apart in the box lo..hi."""
    pts = []
    for j in idx:
        q = parts[j]
        if len(q.faces) == 0 or np.any(q.vertices.min(axis=0) > hi) or np.any(q.vertices.max(axis=0) < lo):
            continue
        tri = q.vertices[q.faces]
        pts.append(_near_points(q, np.arange(len(q.faces)), tri.min(axis=1), tri.max(axis=1), lo, hi, spacing))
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
    d, _ = tree.query(own, distance_upper_bound=reach)
    return tree, own, d


def _joint_boxes(close: np.ndarray, margin: float) -> list[tuple[np.ndarray, np.ndarray]]:
    """Boxes round the groups of points `close` (a link's samples near a neighbour: one group per joint), each grown
    by `margin`. Points within JOIN of each other are one group, so a link hooked at both ends is cut in two small
    boxes, not one over the whole link."""
    cells = np.unique(np.floor(close / (JOIN / 2)).astype(np.int64), axis=0)
    centres = (cells + 0.5) * (JOIN / 2)
    pairs = cKDTree(centres).query_pairs(JOIN, output_type="ndarray")
    n = len(centres)
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n, n)) if len(pairs) else \
        coo_matrix((n, n))
    k, label = connected_components(graph, directed=False)
    out = []
    for g in range(k):
        c = centres[label == g]
        out.append((c.min(axis=0) - JOIN / 4 - margin, c.max(axis=0) + JOIN / 4 + margin))
    return out


def _tool(near: np.ndarray, lo: np.ndarray, hi: np.ndarray, gap: float, h: float) -> trimesh.Trimesh | None:
    """The neighbours (their surface samples `near`) grown by `gap`, over the box lo..hi: phi = distance - gap on a
    grid h apart (negative within the gap), the grid's outer layer kept positive so the solid closes there.

    The distance is an exact Euclidean distance transform to the grid nodes nearest the samples (scipy's EDT: 1 s for
    3M nodes, where a KD-tree query per node took minutes against a million samples). A node stands up to h x sqrt(3)
    / 2 off the surface it marks, so the solid is grown by GAP_SLACK x h more (the opened gap errs wide)."""
    from scipy import ndimage

    from .strengthen import _marching_tets

    hs = h
    while np.prod(np.ceil((hi - lo) / hs) + 2 * PAD + 1) > MAX_NODES:     # a big joint: a coarser grid
        hs *= 1.25
    o = lo - PAD * hs
    n = np.ceil((hi - lo) / hs).astype(np.intp) + 2 * PAD + 1
    idx = np.rint((near - o) / hs).astype(np.intp)
    idx = idx[np.all((idx >= 0) & (idx < n), axis=1)]
    if len(idx) == 0:
        return None
    free = np.ones((int(n[0]), int(n[1]), int(n[2])), bool)
    free[idx[:, 0], idx[:, 1], idx[:, 2]] = False
    phi = np.asarray(ndimage.distance_transform_edt(free, sampling=hs), np.float64) - gap - GAP_SLACK * hs
    phi[[0, -1], :, :] = 2 * hs
    phi[:, [0, -1], :] = 2 * hs
    phi[:, :, [0, -1]] = 2 * hs
    nx, ny, nz = phi.shape
    cubes = (np.arange(nx - 1)[:, None, None] * ny + np.arange(ny - 1)[None, :, None]) * nz + \
        np.arange(nz - 1)[None, None, :]
    sv, sf = _marching_tets(phi, cubes.ravel(), o, hs)
    return _lighter(sv, sf) if len(sf) else None


def _lighter(v: np.ndarray, f: np.ndarray) -> trimesh.Trimesh:
    """The cutting solid simplified to within TOOL_ERROR mm (meshoptimizer, `simplify.py`): its grid-fine surface
    becomes the cut link's, and left as it was it took a Mew's 1,800-triangle links to 100-160k triangles each."""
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


# Opened parts by (geometry of the link and its neighbours, clearance): the quick and the full analysis open the
# same joints, and an unchanged figure re-analysed (a colour edit) reuses them.
_OPENED: dict[bytes, tuple[list[Part], JointResult]] = {}
OPENED_CACHE = 4


def clear_joints(parts: list[Part], piece: list[int], gap: float) -> tuple[list[Part], JointResult]:
    """`parts` (print mm) with every flexible part cut back to at least `gap` from every part of another piece
    (module doc). `piece`: per part, its piece (0 = rigid; parts past the list, such as the flat base and the pads,
    are rigid). Each link in turn loses the solid within `gap` of its neighbours as they are by then (a link cut
    earlier is a neighbour as cut), so every pair ends at least `gap` apart and the rigid parts keep their shape.

    Coarse to fine, as `find`: samples NEAR_STEP apart find where a link comes within `gap` (+ 2 steps) of a
    neighbour; only boxes round those places (one per joint, `_joint_boxes`) are sampled GRID apart and cut.
    Sampling the neighbours finely over a whole link's box and filling a grid over most of it took 500 s for a Mew's
    five links (the body beside them is 1M triangles)."""
    from .model3mf import parts_digest
    from .repair import repaired
    from .shell import from_manifold, to_manifold

    key = parts_digest(parts) + repr((piece, round(gap, 4))).encode()
    if key in _OPENED:
        return _OPENED[key]
    kind = [piece[i] if i < len(piece) else 0 for i in range(len(parts))]
    out = list(parts)
    h = min(GRID, gap / 6) if gap > 0 else GRID
    before, after, opened, removed = float("inf"), float("inf"), 0, 0.0
    broken: list[str] = []
    for i, k in enumerate(kind):
        if k == 0 or out[i].subtype != "normal_part" or gap <= 0:
            continue
        others = [j for j in range(len(out)) if kind[j] != k and out[j].subtype == "normal_part"]
        lo, hi = _bounds(out[i])
        step = max(NEAR_STEP, h)
        _, own, d = _distance(out, i, others, lo, hi, gap + 2 * step, step)
        close = own[d <= gap + 2 * step]
        if len(close) == 0:
            far = float(d.min()) if len(d) else float("inf")
            before, after = min(before, far), min(after, far)
            continue
        boxes = _joint_boxes(close, step + gap + h)
        tools: list[trimesh.Trimesh] = []
        for blo, bhi in boxes:
            tree, _, d0 = _distance(out, i, others, blo, bhi, gap + 2 * h, h)
            if tree is None or len(d0) == 0:
                continue
            before = min(before, float(d0.min()))
            if d0.min() >= gap - 1e-3:
                after = min(after, float(d0.min()))
                continue
            tool = _tool(tree.data, blo, bhi, gap, h)
            if tool is not None:
                tools.append(tool)
        if not tools:
            continue
        mesh = out[i].mesh()
        mesh.merge_vertices()
        body = to_manifold(mesh)
        cut = body
        for tool in tools:              # each box's solid on its own: two that overlap are not one valid solid
            cut = cut - to_manifold(tool)
        if cut.volume() <= 0:
            broken.append(out[i].name)
            continue
        removed += body.volume() - cut.volume()
        m = from_manifold(cut)
        v, f = repaired(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64))
        if body_labels(f, len(v))[0] > body_labels(mesh.faces, len(mesh.vertices))[0]:
            broken.append(out[i].name)
        out[i] = remesh_part(out[i], trimesh.Trimesh(v, f, process=False))
        opened += 1
        for blo, bhi in boxes:          # the cut only removes material: the joints are where they were
            _, _, d1 = _distance(out, i, others, blo, bhi, gap + 2 * h, h)
            if len(d1):
                after = min(after, float(d1.min()))
    res = JointResult(before, after, opened, removed, broken)
    while len(_OPENED) >= OPENED_CACHE:
        _OPENED.pop(next(iter(_OPENED)))
    _OPENED[key] = (out, res)
    return out, res


def _bounds(part: Part) -> tuple[np.ndarray, np.ndarray]:
    return part.vertices.min(axis=0), part.vertices.max(axis=0)
