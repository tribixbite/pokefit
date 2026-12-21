"""Split a painted figure into pieces by colour, each to print round its own prime tower (a spliced plate).

A figure whose colours fall into groups that touch along one short seam (a Cyndaquil's red and yellow flame on its
green back) prints faster as pieces: printed whole, every layer through the flame swaps between all five colours;
printed as a body and a flame one after the other, each piece's layers swap only between its own colours. This does
for any painted figure what the Cyndaquil's designer did by hand: the figure is cut flat along the seam, a square peg
stands on the cut piece and a matching socket goes into the body, and the pieces are written as the objects of a
new file. Opened, that file joins (joinpieces.py finds the peg and socket and seats them), fits and paints as one
figure, and prints as its pieces (`Params.join_apart`, `ALL_PIECES`, `SPLICED`), the peg narrowed to fit.

Groups. The surface is split into patches (edge-connected triangles of one filament, welded by position across
parts). A piece is a set of colours that are not the figure's main one (the colour of the largest area stays with
the body) whose patches are connected to each other, cover `MIN_SHARE`..`MAX_SHARE` of the surface, and meet the rest
along a short seam (`compactness`: seam length / sqrt(area), 2 sqrt(pi) for a flat disc; a flame or a hat standing
out from the body is well under that). `suggest` takes the best that also cuts cleanly (`misplaced`), then looks for
more among the colours left.

The cut. A plane through the seam: the plane of the seam's points (PCA) and the line from the seam to the group,
each refined by Nelder-Mead on a smooth count of the group's triangles below the plane and the rest's above it
(near the group only), and scored by what a real cut would take (`misplaced`: the triangles on the group's side
connected to it). The solid (`manifold3d`, the browser's WASM build too) is trimmed by the plane; the connected
pieces of that side that are mostly the group's colours are the piece, the rest stays with the body.

Peg and socket. On the cut, where the piece's section (inset by `PEG_MARGIN`) and the body's (inset by `WALL`)
overlap: a square at the overlap's pole of inaccessibility, along its minimum rectangle, as large as fits up to
`PEG_SIDE_MAX` print mm; the socket as deep as the body holds with `WALL` round and under it (up to `PEG_DEPTH`).
The peg is as long as the socket is deep (joinpieces seats it on the floor). Sizes are in print mm at the figure's
current print size (`scale`: print mm per file unit). The cut faces, the peg and the socket take the colour of the
piece's (or the body's) surface round the joint, so the joint adds no colour of its own.

numpy, scipy, shapely, trimesh and manifold's plane trim and booleans only: runs in Pyodide."""
from __future__ import annotations

# TODO: flat cuts only. A colour group that wraps round the body (a Cyndaquil's flame over back and head: 20 % of it
# on the wrong side of the best plane) needs a cut that follows the seam (the piece's surface offset inward, kept
# insertable along the peg's axis), and a thin neck (a Charmander's tail tip, 2.8 mm) a smaller pin than PEG_SIDE_MIN.

import itertools
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import trimesh
from scipy.optimize import minimize
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from shapely.geometry import MultiPoint, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import polylabel, unary_union

from .model3mf import Part, remesh_part
from .paint import attr_paint, distinct_attrs, encode_tree
from .planar import layer_regions
from .repair import repaired
from .shell import from_manifold, to_manifold

MIN_SHARE = 0.03           # a piece's colours cover at least this share of the surface ...
MAX_SHARE = 0.5            # ... and at most this (the body keeps the larger part)
CONNECTED = 0.6            # the piece's region (its colours' largest connected patch group) holds this share of them
MAX_COLOURS = 4            # colours in one suggested piece
MISPLACED_MAX = 0.2        # share of a piece's area a flat cut may get wrong (its colour left on the body + body taken)
SUGGEST_COMPACT = 3.0      # suggested pieces meet the body along a seam at most this long (`compactness`)
SUGGEST_MISPLACED = 0.12   # ... and cut at least this cleanly
SUGGEST_SAVING = 0.75     # ... and need at most this share of the colour changes printing it whole (`changes`)
ON_PLANE = 1e-3            # share of the figure's span within which a face's centroid lies on the cut
LAYER = 0.2                # print mm per layer for the colour-change estimate
# print mm the cut sits inside the piece past the seam: a cut exactly along a flat side of the body leaves that face,
# zero thick, on the piece (it doubled a side tail's size and its peg); the slivers either side are painted as the
# joint (`_paint_joints`).
NUDGE = 0.02
SLIDE = 0.5                # print mm the cut slides towards the body at a time when no peg fits the seam ...
SLIDE_STEPS = 12           # ... at most this many times
MAX_PIECES = 3             # pieces suggested besides the body
PEG_SIDE_MAX = 8.0         # print mm: the largest peg (the Cyndaquil's flame: 8.5)
PEG_SIDE_MIN = 3.0         # print mm: the smallest peg worth printing
PEG_DEPTH = 5.0            # print mm: socket depth (the Cyndaquil's: ~5)
PEG_DEPTH_MIN = 2.0        # print mm
PEG_MARGIN = 0.8           # print mm of the piece's cut face round the peg
WALL = 1.2                 # print mm of body round and under the socket (3 walls of 0.4)
FUSE = 0.1                 # print mm the peg reaches into the piece (and the socket past the cut) so they fuse / open
SECTION = 0.05             # print mm off the cut where the sections are taken
WELD = 1e-6                # share of the figure's size: vertices closer are one for the surface graph


@dataclass
class Surface:
    """A figure's surface as one triangle soup with a filament per triangle and the edges between triangles."""
    v: np.ndarray            # (n, 3) vertices
    f: np.ndarray            # (m, 3) faces
    filament: np.ndarray     # (m,) filament per face (paint majority, else its part's)
    area: np.ndarray         # (m,)
    centre: np.ndarray       # (m, 3) centroids
    pairs: np.ndarray        # (k, 2) faces sharing an edge (welded by position)
    length: np.ndarray       # (k,) that edge's length
    mid: np.ndarray          # (k, 3) its midpoint

    @property
    def span(self) -> float:
        return float(np.ptp(self.v, axis=0).max()) if len(self.v) else 0.0

    def shares(self) -> dict[int, float]:
        """Area share of each filament."""
        total = float(self.area.sum()) or 1.0
        return {int(c): float(self.area[self.filament == c].sum()) / total for c in np.unique(self.filament)}


@dataclass
class Joint:
    """A cut with its peg and socket: `frame` (4x4) takes file coordinates to the cut's (z = 0 on the cut, +z into
    the piece), the square's centre and direction in that plane and its side and depth (file units)."""
    frame: np.ndarray
    centre: tuple[float, float]
    angle: float
    side: float
    depth: float

    def box(self, half: float, z0: float, z1: float) -> trimesh.Trimesh:
        """A box along the square (half side `half`) from z0 to z1 in the cut's frame, in file coordinates."""
        b = trimesh.creation.box(extents=[2 * half, 2 * half, z1 - z0])
        c, s = np.cos(self.angle), np.sin(self.angle)
        place = np.array([[c, -s, 0, self.centre[0]], [s, c, 0, self.centre[1]], [0, 0, 1, (z0 + z1) / 2],
                          [0, 0, 0, 1.0]])
        b.apply_transform(np.linalg.inv(self.frame) @ place)
        return b

    def region(self, centres: np.ndarray, normals: np.ndarray, eps: float, band: float = 0.0) -> np.ndarray:
        """Faces (centroids, unit normals in file coordinates) on the cut, on the peg / in the socket, or (`band`)
        within that distance of the cut: the slivers a cut leaves of the faces it crosses."""
        p = centres @ self.frame[:3, :3].T + self.frame[:3, 3]
        n = normals @ self.frame[:3, :3].T
        c, s = np.cos(self.angle), np.sin(self.angle)
        x = (p[:, 0] - self.centre[0]) * c + (p[:, 1] - self.centre[1]) * s
        y = -(p[:, 0] - self.centre[0]) * s + (p[:, 1] - self.centre[1]) * c
        half = self.side / 2 + eps
        on_cut = (np.abs(p[:, 2]) < eps) & (np.abs(n[:, 2]) > 0.99)
        in_box = (np.abs(x) <= half) & (np.abs(y) <= half) & (p[:, 2] >= -self.depth - eps) & (p[:, 2] <= eps)
        near_cut = np.abs(p[:, 2]) < band
        return on_cut | in_box | near_cut


@dataclass
class Piece:
    """One piece of the split: its part (paint carried) and how it was cut from the body."""
    name: str
    filaments: list[int]
    part: Part
    joint: Joint | None = None          # None for the body
    misplaced: float = 0.0              # share of the piece's colour area the flat cut got wrong
    peg_mm: float = 0.0                 # print mm
    depth_mm: float = 0.0               # print mm


@dataclass
class Split:
    pieces: list[Piece]                 # the body first
    notes: list[str] = field(default_factory=list)
    changes: tuple[int, int] = (0, 0)   # estimated colour changes printed whole, and as these pieces (`changes`)


# ------------------------------------------------------------------ surface


def face_filaments(part: Part, default: int) -> np.ndarray:
    """Filament per face: paint majority, else the part's, else `default`."""
    ext = np.full(len(part.faces), part.extruder or default, np.int64)
    if part.tri_extra:
        faces, ids, uniq = distinct_attrs(part.tri_extra)
        maj = np.asarray([fp.majority if (fp := attr_paint(a)) is not None else 0 for a in uniq], np.int64)
        own = maj[ids] > 0
        ext[faces[own]] = maj[ids][own]
    return ext


def solid_parts(parts: list[Part]) -> list[Part]:
    return [p for p in parts if p.subtype == "normal_part" and len(p.faces)]


def _shells(parts: list[Part]) -> list[trimesh.Trimesh]:
    """Every edge-connected shell of the normal parts (a part may hold several: legs overlapping a body in one
    STL)."""
    out = []
    for p in solid_parts(parts):
        m = trimesh.Trimesh(p.vertices, p.faces, process=False)
        comps = _components_of(m)
        out.extend([m] if len(comps) == 1 else [_submesh(m, c) for c in comps])
    return out


def union(parts: list[Part]) -> trimesh.Trimesh | None:
    """The normal parts' shells united (manifold), or None when one is not a closed solid."""
    shells = _shells(parts)
    if not shells:
        return None
    try:
        whole = to_manifold(shells[0])
        for m in shells[1:]:
            whole = whole + to_manifold(m)
    except RuntimeError:
        return None
    return from_manifold(whole)


def surface(parts: list[Part], default: int) -> Surface:
    """The normal parts' surface (`Surface`). Several shells are united first (their outer surface: shells that touch,
    a flame plugged into a back, meet along a real seam, and what one buries inside another is gone), each triangle
    taking the filament of the nearest original one."""
    solid = solid_parts(parts)
    if not solid:
        raise ValueError("the figure has no solid part to split")
    offs = np.cumsum([0] + [len(p.vertices) for p in solid])
    v = np.vstack([p.vertices for p in solid]).astype(np.float64)
    f = np.vstack([p.faces + o for p, o in zip(solid, offs[:-1])]).astype(np.int64)
    filament = np.concatenate([face_filaments(p, default) for p in solid])
    if len(_shells(solid)) > 1 and (whole := union(solid)) is not None and len(whole.faces):
        _, nearest = cKDTree(v[f].mean(axis=1)).query(np.asarray(whole.triangles_center))
        v, f, filament = np.asarray(whole.vertices, np.float64), np.asarray(whole.faces, np.int64), filament[nearest]
    tri = v[f]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(cross, axis=1) / 2
    centre = tri.mean(axis=1)
    # Weld by position (one int64 key per quantised vertex: np.unique(axis=0) sorts rows and is slow).
    lo = v.min(axis=0)
    tol = max(float(np.ptp(v, axis=0).max()) * WELD, 1e-12)
    q = np.round((v - lo) / tol).astype(np.int64)
    m = int(q.max()) + 1
    _, weld = np.unique((q[:, 0] * m + q[:, 1]) * m + q[:, 2], return_inverse=True)
    wf = weld.reshape(-1)[f]
    e = np.sort(np.concatenate([wf[:, [0, 1]], wf[:, [1, 2]], wf[:, [2, 0]]]), axis=1)
    corners = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    owner = np.tile(np.arange(len(f)), 3)
    key = e[:, 0] * (int(wf.max()) + 1) + e[:, 1]
    order = np.argsort(key, kind="stable")
    k, o = key[order], owner[order]
    same = np.flatnonzero(k[1:] == k[:-1])
    pairs = np.c_[o[same], o[same + 1]]
    ends = corners[order][same]
    a, b = v[ends[:, 0]], v[ends[:, 1]]
    return Surface(v, f, filament, area, centre, pairs, np.linalg.norm(b - a, axis=1), (a + b) / 2)


def _components(n: int, pairs: np.ndarray, keep: np.ndarray) -> tuple[int, np.ndarray]:
    """Connected components of `n` faces over the `pairs` where `keep` holds."""
    p = pairs[keep]
    g = coo_matrix((np.ones(len(p)), (p[:, 0], p[:, 1])), shape=(n, n))
    count, label = connected_components(g, directed=False)
    return int(count), label


# ------------------------------------------------------------------ groups


def region(surf: Surface, group: list[int] | tuple[int, ...], active: np.ndarray | None = None) -> np.ndarray:
    """The faces a piece of `group`'s colours cuts off: the largest (by area) edge-connected set of the active
    faces in those colours. The same colours elsewhere (a Charmander's red mouth beside its red flame) are details
    of the body and stay on it."""
    act = np.ones(len(surf.f), bool) if active is None else active
    in_g = act & np.isin(surf.filament, list(group))
    if not in_g.any():
        return in_g
    keep = in_g[surf.pairs[:, 0]] & in_g[surf.pairs[:, 1]]
    _, label = _components(len(surf.f), surf.pairs, keep)
    sizes = np.bincount(label[in_g], weights=surf.area[in_g])
    return in_g & (label == int(sizes.argmax()))


@dataclass(frozen=True)
class Candidate:
    filaments: tuple[int, ...]
    share: float
    compactness: float              # seam length / sqrt(area)


def candidates(surf: Surface, active: np.ndarray | None = None, exclude: set[int] | None = None
               ) -> list[Candidate]:
    """Colour sets that could be a piece (module doc), most compact first: the main colour (largest area) stays with
    the body; `active` limits the surface (faces already cut off are not), `exclude` the colours."""
    act = np.ones(len(surf.f), bool) if active is None else active
    total = float(surf.area[act].sum())
    if total <= 0:
        return []
    cols = [int(c) for c in np.unique(surf.filament[act])]
    areas = {c: float(surf.area[act & (surf.filament == c)].sum()) for c in cols}
    main = max(areas, key=lambda c: areas[c])
    others = [c for c in cols if c != main and c not in (exclude or set())]
    # Patches: same-colour components; their adjacency carries the seams.
    same = surf.filament[surf.pairs[:, 0]] == surf.filament[surf.pairs[:, 1]]
    both = act[surf.pairs[:, 0]] & act[surf.pairs[:, 1]]
    _, patch = _components(len(surf.f), surf.pairs, same & both)
    n_patch = int(patch.max()) + 1
    patch_area = np.bincount(patch, weights=surf.area * act, minlength=n_patch)
    patch_col = np.zeros(n_patch, np.int64)
    patch_col[patch] = surf.filament
    cross = both & ~same
    pa, pb = patch[surf.pairs[cross, 0]], patch[surf.pairs[cross, 1]]
    seam = surf.length[cross]
    out = []
    for size in range(1, min(MAX_COLOURS, len(others)) + 1):
        for combo in itertools.combinations(others, size):
            share = sum(areas[c] for c in combo) / total
            if not MIN_SHARE <= share <= MAX_SHARE:
                continue
            in_s = np.isin(patch_col, combo) & (patch_area > 0)
            inner = in_s[pa] & in_s[pb]
            g = coo_matrix((np.ones(int(inner.sum())), (pa[inner], pb[inner])), shape=(n_patch, n_patch))
            _, lab = connected_components(g, directed=False)
            sizes = np.bincount(lab[in_s], weights=patch_area[in_s])
            if sizes.max() < CONNECTED * sizes.sum():
                continue
            # Every colour of the group mostly in its region (a Cyndaquil's eyes are 2 % of a flame group's area,
            # under CONNECTED's slack, but none of them is on the flame).
            main_patch = in_s & (lab == int(sizes.argmax()))
            if any(patch_area[main_patch & (patch_col == c)].sum() < 0.5 * patch_area[in_s & (patch_col == c)].sum()
                   for c in combo):
                continue
            # The region's own seam: details of the same colours elsewhere stay on the body (`region`).
            boundary = float(seam[main_patch[pa] != main_patch[pb]].sum())
            area = float(patch_area[main_patch].sum())
            out.append(Candidate(tuple(combo), share, boundary / np.sqrt(area)))
    return sorted(out, key=lambda c: c.compactness)


def misplaced(surf: Surface, in_s: np.ndarray, active: np.ndarray, normal: np.ndarray, offset: float) -> float:
    """What a cut by the plane would get wrong, as a share of the group's area: the group's triangles not on the
    piece (the triangles above the plane connected to triangles mostly of the group) and the body's on it."""
    # A face lying in the plane (a flat side the cut runs along) is on the cut, not above it: its centroid's distance
    # is rounding noise, or a slightly tilted normal's sliver of it.
    d = surf.centre @ normal - offset
    above = active & (d > ON_PLANE * surf.span)
    keep = above[surf.pairs[:, 0]] & above[surf.pairs[:, 1]]
    _, label = _components(len(surf.f), surf.pairs, keep)
    n = int(label.max()) + 1
    s_area = np.bincount(label, weights=surf.area * (in_s & above), minlength=n)
    r_area = np.bincount(label, weights=surf.area * (~in_s & above), minlength=n)
    taken = above & (s_area > r_area)[label]
    group = float(surf.area[in_s & active].sum()) or 1.0
    return float(surf.area[in_s & active & ~taken].sum() + surf.area[~in_s & active & taken].sum()) / group


def _unit(a: np.ndarray) -> np.ndarray:
    return a / max(float(np.linalg.norm(a)), 1e-12)


def _angles(n: np.ndarray) -> tuple[float, float]:
    return float(np.arccos(np.clip(n[2], -1.0, 1.0))), float(np.arctan2(n[1], n[0]))


def _normal(theta: float, phi: float) -> np.ndarray:
    return np.array([np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi), np.cos(theta)])


def fit_plane(surf: Surface, in_s: np.ndarray, active: np.ndarray) -> tuple[np.ndarray, float, float]:
    """(unit normal into the group, offset, `misplaced`) of the flat cut that best separates the group (module
    doc). ValueError when the group does not touch the rest of the surface."""
    a, b = in_s[surf.pairs[:, 0]], in_s[surf.pairs[:, 1]]
    both = active[surf.pairs[:, 0]] & active[surf.pairs[:, 1]]
    seam = both & (a != b)
    if not seam.any():
        raise ValueError("these colours do not touch the rest of the figure: nothing to cut")
    pts, w = surf.mid[seam], surf.length[seam]
    mean = (pts * w[:, None]).sum(axis=0) / w.sum()
    group = in_s & active
    gc = (surf.centre[group] * surf.area[group, None]).sum(axis=0) / surf.area[group].sum()
    cov = ((pts - mean) * w[:, None]).T @ (pts - mean)
    pca = np.linalg.eigh(cov)[1][:, 0]
    inits = [pca if float(pca @ (gc - mean)) >= 0 else -pca]
    toward = gc - mean
    if np.linalg.norm(toward) > 1e-9:
        inits.append(_unit(toward))
    # The smooth objective sees the group and the rest near it (a flat cut is judged where it cuts).
    lo, hi = surf.centre[group].min(axis=0), surf.centre[group].max(axis=0)
    reach = 0.25 * float(np.linalg.norm(hi - lo))
    near = active & np.all((surf.centre >= lo - reach) & (surf.centre <= hi + reach), axis=1)
    sign = np.where(in_s, 1.0, -1.0)[near]
    cen, wt = surf.centre[near], surf.area[near] / float(surf.area[group].sum())
    tau = 0.02 * float(np.linalg.norm(hi - lo)) + 1e-9

    def loss(x: np.ndarray) -> float:
        d = cen @ _normal(x[0], x[1]) - x[2]
        z = np.clip(-sign * d / tau, -50.0, 50.0)
        return float((wt / (1.0 + np.exp(-z))).sum())

    best: tuple[float, np.ndarray, float] | None = None
    for n0 in inits:
        t0, p0 = _angles(n0)
        res = minimize(loss, np.array([t0, p0, float(n0 @ mean)]), method="Nelder-Mead",
                       options={"xatol": 1e-4, "fatol": 1e-6, "maxiter": 600})
        for x in (res.x, np.array([t0, p0, float(n0 @ mean)])):
            n = _normal(x[0], x[1])
            # Centroids place the plane anywhere between the seam and the first centroid past it (a coarse mesh's
            # long side triangles: 2 mm off on a test hat); the seam itself says where: its weighted median along n.
            d = pts @ n
            order = np.argsort(d)
            at_seam = float(d[order][np.searchsorted(np.cumsum(w[order]), 0.5 * w.sum())])
            for o in (at_seam, float(x[2])):
                score = misplaced(surf, in_s, active, n, o)
                # The seam's offset unless the optimiser's is clearly better.
                if best is None or score < best[0] - (0.01 if o != at_seam else -1e-12):
                    best = (score, n, o)
    assert best is not None
    return best[1], best[2], best[0]


def changes(surf: Surface, mask: np.ndarray, axis: np.ndarray, step: float) -> int:
    """About how many filament changes printing the faces `mask` takes, layer by layer (`step` file units) along
    `axis` (up): a colour is on every layer its triangles span; a layer of k colours takes k - 1 changes, one more when
    it does not start with the colour the layer below ended in (it starts with that one when it can, and ends in its
    largest other colour). An estimate to compare splits by, not a slice: Bambu's order and nozzles differ."""
    if not mask.any() or step <= 0:
        return 0
    tri = surf.v[surf.f[mask]] @ np.asarray(axis, np.float64)
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    z0 = float(lo.min())
    first = np.floor((lo - z0) / step).astype(np.int64)
    last = np.floor((hi - z0) / step).astype(np.int64)
    n = int(last.max()) + 1
    cols = surf.filament[mask]
    area = surf.area[mask]
    present = {}
    weight = {}
    for c in np.unique(cols):
        on = cols == c
        d = np.zeros(n + 1, np.int64)
        np.add.at(d, first[on], 1)
        np.add.at(d, last[on] + 1, -1)
        present[int(c)] = np.cumsum(d)[:n] > 0
        weight[int(c)] = float(area[on].sum())
    total = 0
    prev: int | None = None
    for layer in range(n):
        here = [c for c, p in present.items() if p[layer]]
        if not here:
            continue
        start = prev if prev in here else max(here, key=lambda c: weight[c])
        total += len(here) - 1 + (prev is not None and prev not in here)
        rest = [c for c in here if c != start]
        prev = max(rest, key=lambda c: weight[c]) if rest else start
    return total


@dataclass
class Suggestion:
    """`suggest`'s answer: the groups (the body's colours first: every colour no piece takes; [] = none), the
    estimated colour changes printing the figure whole and as those pieces (`changes`, plus one hand-off per piece),
    and why the clean cuts found were not suggested."""
    groups: list[list[int]]
    whole: int
    split: int
    skipped: list[str] = field(default_factory=list)


def seam_width(surf: Surface, in_s: np.ndarray, active: np.ndarray, normal: np.ndarray) -> float:
    """How wide the seam round the region is across its narrower side (file units): the minimum rectangle of the
    seam's points in the cut's plane. A peg and its socket's walls must fit inside it."""
    a, b = in_s[surf.pairs[:, 0]], in_s[surf.pairs[:, 1]]
    seam = active[surf.pairs[:, 0]] & active[surf.pairs[:, 1]] & (a != b)
    if seam.sum() < 3:
        return 0.0
    frame = cut_frame(normal, 0.0)
    pts = surf.mid[seam] @ frame[:3, :3].T
    rect = MultiPoint([tuple(p) for p in pts[:, :2]]).minimum_rotated_rectangle
    if not isinstance(rect, Polygon):
        return 0.0
    xs, ys = rect.exterior.coords.xy
    return float(min(np.hypot(xs[i + 1] - xs[i], ys[i + 1] - ys[i]) for i in range(2)))


def _split_changes(surf: Surface, regions: list[tuple[np.ndarray, np.ndarray]], step: float) -> int:
    """Estimated changes of the body (what no region takes, upright) and each region (standing on its cut: up is
    its normal), plus a hand-off per piece."""
    up = np.array([0.0, 0.0, 1.0])
    body = np.ones(len(surf.f), bool)
    total = len(regions)
    for mask, normal in regions:
        body &= ~mask
        total += changes(surf, mask, normal, step)
    return total + changes(surf, body, up, step)


def suggest(surf: Surface, step: float, max_pieces: int = MAX_PIECES, min_seam: float = 0.0,
            names: dict[int, str] | None = None) -> Suggestion:
    """Colour groups for a split (module doc): each piece the most cleanly cut candidate whose seam is at least
    `min_seam` wide (a peg and its socket's walls fit: `seam_width`) and that brings the estimated colour changes to
    at most `SUGGEST_SAVING` of the best so far; `step`: one layer in file units. `names`: a colour's name per
    filament for the reasons in `Suggestion.skipped` (filament numbers otherwise)."""
    active = np.ones(len(surf.f), bool)
    taken: set[int] = set()
    pieces: list[list[int]] = []
    regions: list[tuple[np.ndarray, np.ndarray]] = []
    whole = changes(surf, active, np.array([0.0, 0.0, 1.0]), step)
    best = whole
    skipped: list[str] = []

    def label(cols: tuple[int, ...]) -> str:
        return " + ".join((names or {}).get(c, f"filament {c}") for c in cols)

    for _ in range(max_pieces):
        found = None
        for cand in candidates(surf, active, taken)[:6]:
            if cand.compactness > SUGGEST_COMPACT:
                break
            in_s = region(surf, cand.filaments, active)
            try:
                normal, _, wrong = fit_plane(surf, in_s, active)
            except ValueError:
                continue
            if wrong > SUGGEST_MISPLACED:
                continue
            width = seam_width(surf, in_s, active, normal)
            if width < min_seam:
                skipped.append(f"{label(cand.filaments)}: the seam is {width / max(min_seam, 1e-12):.0%} of the "
                               "width a peg and its socket need")
                continue
            cost = _split_changes(surf, [*regions, (in_s, normal)], step)
            if cost > SUGGEST_SAVING * best:
                skipped.append(f"{label(cand.filaments)}: cuts cleanly, but its layers print about as many colour "
                               f"changes either way ({cost} split vs {best})")
            elif found is None or cost < found[1]:
                found = (cand, cost, in_s, normal)
        if found is None:
            break
        cand, best, in_s, normal = found
        pieces.append(list(cand.filaments))
        regions.append((in_s, normal))
        taken |= set(cand.filaments)
        active &= ~in_s
    if not pieces:
        return Suggestion([], whole, whole, skipped)
    body = sorted(int(c) for c in np.unique(surf.filament) if int(c) not in taken)
    return Suggestion([body, *pieces], whole, best, skipped)


# ------------------------------------------------------------------ the cut


def cut_frame(normal: np.ndarray, offset: float) -> np.ndarray:
    """4x4 from file coordinates to the cut's: z = distance above the plane along `normal`."""
    n = _unit(np.asarray(normal, np.float64))
    u = _unit(np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0]))
    w = np.cross(n, u)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = u, w, n
    m[2, 3] = -offset
    return m


def _largest(g: BaseGeometry) -> Polygon | None:
    if isinstance(g, Polygon):
        return g if not g.is_empty else None
    if isinstance(g, MultiPolygon) and len(g.geoms):
        return max(g.geoms, key=lambda p: p.area)
    polys = [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon) and not p.is_empty]
    return max(polys, key=lambda p: p.area) if polys else None


def _square(centre: tuple[float, float], angle: float, side: float) -> Polygon:
    c, s = np.cos(angle), np.sin(angle)
    h = side / 2
    pts = [(centre[0] + c * x - s * y, centre[1] + s * x + c * y) for x, y in ((-h, -h), (h, -h), (h, h), (-h, h))]
    return Polygon(pts)


def place_joint(piece: trimesh.Trimesh, body: trimesh.Trimesh, normal: np.ndarray, offset: float,
                scale: float) -> Joint:
    """The peg and socket on a cut (module doc). ValueError when no peg of `PEG_SIDE_MIN` fits."""
    frame = cut_frame(normal, offset)
    mm = 1.0 / scale                                         # file units per print mm
    h = SECTION * mm
    pt, bt = piece.copy(), body.copy()
    pt.apply_transform(frame)
    bt.apply_transform(frame)
    fp = layer_regions(pt, [h])[0]
    fb = layer_regions(bt, [-h])[0]
    if not fp or not fb:
        raise ValueError("the cut leaves no flat face between the pieces for a peg")
    allowed = _largest(unary_union(fp).buffer(-PEG_MARGIN * mm).intersection(unary_union(fb).buffer(-WALL * mm)))
    if allowed is None or allowed.area <= 0:
        raise ValueError("the seam is too thin for a peg and socket")
    pole = polylabel(allowed, tolerance=0.05 * mm)
    centre = (float(pole.x), float(pole.y))
    rect = np.asarray(allowed.minimum_rotated_rectangle.exterior.coords)
    edge = rect[1] - rect[0]
    angle = float(np.arctan2(edge[1], edge[0]))
    span = float(np.ptp(piece.vertices, axis=0).max())
    top = min(PEG_SIDE_MAX * mm, 0.45 * span)                # joinpieces: a peg is at most half its piece's size
    try:
        body_m = to_manifold(bt)
    except RuntimeError as exc:
        raise ValueError(f"the body is not a closed solid after the cut ({exc})") from exc
    for side in np.linspace(top, PEG_SIDE_MIN * mm, 11):
        if side < PEG_SIDE_MIN * mm - 1e-9 or not allowed.contains(_square(centre, angle, float(side))):
            continue
        deepest = min(PEG_DEPTH * mm, max(PEG_DEPTH_MIN * mm, 0.75 * float(side)))
        for depth in np.arange(deepest, PEG_DEPTH_MIN * mm - 1e-9, -0.5 * mm):
            joint = Joint(np.eye(4), centre, angle, float(side), float(depth))
            hull = joint.box(float(side) / 2 + WALL * mm, -float(depth) - WALL * mm, -h)
            outside = (to_manifold(hull) - body_m).volume()
            if outside <= 1e-3 * float(hull.volume):
                return Joint(frame, centre, angle, float(side), float(depth))
    raise ValueError(f"no peg of {PEG_SIDE_MIN:.0f} mm fits the seam with {WALL} mm of body round its socket")


def merged_part(parts: list[Part], default: int, name: str = "figure") -> Part:
    """The normal parts as one part, every face's filament as paint (a part's own filament becomes paint on its
    faces), for `remesh_part` to carry onto the pieces."""
    solid = solid_parts(parts)
    offs = np.cumsum([0] + [len(p.vertices) for p in solid])
    extra: dict[int, str] = {}
    for p, o in zip(solid, offs[:-1]):
        own = p.extruder or default
        for i in range(len(p.faces)):
            ex = p.tri_extra.get(i)
            if ex and "paint_color" in ex:
                extra[int(o) + i] = ex
            elif own != default:
                extra[int(o) + i] = f'paint_color="{encode_tree(own)}"'
    return Part(name, default, np.vstack([p.vertices for p in solid]),
                np.vstack([p.faces + o for p, o in zip(solid, offs[:-1])]), extra, "normal_part")


def _components_of(mesh: trimesh.Trimesh) -> list[np.ndarray]:
    """Face index arrays of a mesh's connected pieces (by shared vertices)."""
    f = np.asarray(mesh.faces, np.int64)
    if not len(f):
        return []
    n = len(mesh.vertices)
    rows = np.repeat(np.arange(len(f)), 3)
    g = coo_matrix((np.ones(len(rows)), (rows, f.reshape(-1) + len(f))), shape=(len(f) + n, len(f) + n))
    _, label = connected_components(g, directed=False)
    fl = label[:len(f)]
    return [np.flatnonzero(fl == k) for k in np.unique(fl)]


def _submesh(mesh: trimesh.Trimesh, faces: np.ndarray) -> trimesh.Trimesh:
    f = np.asarray(mesh.faces, np.int64)[faces]
    used, inv = np.unique(f, return_inverse=True)
    return trimesh.Trimesh(np.asarray(mesh.vertices)[used], inv.reshape(-1, 3), process=False)


def _paint_joints(part: Part, joints: list[Joint], default: int, eps: float, band: float = 0.0) -> Part:
    """`part` with the faces of each joint (cut, peg, socket, the slivers within `band` of the cut) in the colour of
    its own surface round that joint."""
    if not joints or not len(part.faces):
        return part
    tri = part.vertices[part.faces]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(normals, axis=1) / 2
    normals = normals / np.maximum(2 * area, 1e-18)[:, None]
    centres = tri.mean(axis=1)
    fil = face_filaments(part, default)
    extra = dict(part.tri_extra)
    for j in joints:
        region = j.region(centres, normals, eps, band)
        if not region.any():
            continue
        inv = np.linalg.inv(j.frame)
        middle = inv[:3, :3] @ np.array([j.centre[0], j.centre[1], 0.0]) + inv[:3, 3]
        near = ~region & (np.linalg.norm(centres - middle, axis=1) <= 1.5 * j.side + 2 * eps)
        pool = near if near.any() else ~region
        if not pool.any():
            continue
        colour = int(np.bincount(fil[pool], weights=area[pool]).argmax())
        code = f'paint_color="{encode_tree(colour)}"'
        for i in np.flatnonzero(region).tolist():
            extra[i] = code
    return Part(part.name, part.extruder, part.vertices, part.faces, extra, part.subtype)


CRUMB = 1e-4               # share of a piece's volume under which a loose bit of it is a boolean's crumb


def _as_part(man: Any, src: Part, name: str, default: int, joints: list[Joint], eps: float, band: float) -> Part:
    """A cut solid as a part: repaired, its crumbs dropped (booleans leave zero-volume slivers along coplanar cuts,
    which the flexi finder took for print-in-place links), the figure's paint carried (`remesh_part`) and each
    joint's faces painted (`_paint_joints`)."""
    mesh = from_manifold(man)
    v, f = repaired(np.asarray(mesh.vertices, np.float64), np.asarray(mesh.faces, np.int64))
    m = trimesh.Trimesh(v, f, process=False)
    comps = _components_of(m)
    if len(comps) > 1:
        vols = np.array([abs(float(_submesh(m, c).volume)) for c in comps])
        keep = [c for c, vol in zip(comps, vols) if vol > CRUMB * vols.sum()]
        m = _submesh(m, np.concatenate(keep))
    part = remesh_part(src, m)
    return _paint_joints(Part(name, default, part.vertices, part.faces, part.tri_extra), joints, default, eps, band)


def _cut_once(body: Any, normal: np.ndarray, offset: float, tree: cKDTree, in_s: np.ndarray, eps: float,
              scale: float) -> tuple[Any, Any, Joint]:
    """(the piece, the rest, their joint) of one flat cut of the manifold `body`: the connected bits on the plane's
    side whose surface off the cut is mostly the region's (`in_s`, by nearest surface face of `tree`), the joint
    placed on the cut (`place_joint`). ValueError when none is, or no peg fits."""
    side = from_manifold(body.trim_by_plane(tuple(float(x) for x in normal), float(offset)))
    keep = []
    tri = side.vertices[side.faces]
    fc = tri.mean(axis=1)
    fa = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
    off_cut = np.abs(fc @ normal - offset) > eps
    _, nearest = tree.query(fc)
    fs = in_s[nearest]
    others = []
    for comp in _components_of(side):
        on = comp[off_cut[comp]]
        if float(fa[on][fs[on]].sum()) > float(fa[on][~fs[on]].sum()):
            keep.append(comp)
        else:
            others.append(comp)
    if not keep:
        raise ValueError("the cut finds no part of these colours")
    piece_mesh = _submesh(side, np.concatenate(keep))
    try:
        piece_m = to_manifold(piece_mesh)
    except RuntimeError as exc:
        raise ValueError(f"the cut piece is not a closed solid ({exc})") from exc
    # The rest is the plane's other half (exact), plus what on the piece's side is not the piece. `body - piece`
    # left the piece's outer skin behind as a zero-thick sheet: the two solids share that surface.
    rest = body.trim_by_plane(tuple(-float(x) for x in normal), -float(offset))
    if others:
        rest = rest + to_manifold(_submesh(side, np.concatenate(others)))
    return piece_m, rest, place_joint(piece_mesh, from_manifold(rest), normal, offset, scale)


def split(parts: list[Part], default: int, groups: list[list[int]], scale: float,
          names: list[str] | None = None) -> Split:
    """Cut `parts` (one figure, file units) into a body (the colours of `groups[0]`, plus any not named) and one
    piece per later group, each with a socket in the body and a peg on the piece (module doc). `scale`: print mm per
    file unit at the figure's print size. ValueError when a group does not cut off cleanly or no peg fits."""
    if len(groups) < 2 or any(not g for g in groups[1:]):
        raise ValueError("a split needs the body's colours and at least one piece's")
    if scale <= 0:
        raise ValueError("the figure has no print size yet")
    seen: set[int] = set()
    for g in groups[1:]:
        if seen & set(g):
            raise ValueError("a colour is in two pieces")
        seen |= set(g)
    surf = surface(parts, default)
    src = merged_part(parts, default)
    united = union(parts)
    if united is None:
        raise ValueError("the figure is not a closed solid, so it cannot be cut (repair it in Bambu Studio first)")
    whole = to_manifold(united)
    tree = cKDTree(surf.centre)
    eps = max(surf.span * 1e-5, 1e-6)
    active = np.ones(len(surf.f), bool)
    body = whole
    pieces: list[Piece] = []
    joints: list[Joint] = []
    notes: list[str] = []
    cut_regions: list[tuple[np.ndarray, np.ndarray]] = []
    for k, group in enumerate(groups[1:], start=1):
        in_s = region(surf, group, active)
        if not in_s.any():
            raise ValueError(f"piece {k + 1}: the figure has none of filaments {group}")
        normal, offset, wrong = fit_plane(surf, in_s, active)
        if wrong > MISPLACED_MAX:
            raise ValueError(f"piece {k + 1} (filaments {', '.join(map(str, group))}): no flat cut separates these "
                             f"colours from the rest ({wrong:.0%} of their area would end up on the wrong piece)")
        # The seam may be too narrow for a peg (a Charmander's flame on its thin tail tip): the cut then slides
        # towards the body, SLIDE print mm at a time, while it still gets at most MISPLACED_MAX wrong.
        joint = None
        why = ""
        slid = 0.0
        for step in range(SLIDE_STEPS + 1):
            # NUDGE into the piece: a cut exactly along a flat side of the body leaves that face, zero thick, on the
            # piece (it doubled a side tail's size and so its peg).
            o = offset - step * SLIDE / scale + NUDGE / scale
            w = wrong if step == 0 else misplaced(surf, in_s, active, normal, o)
            if w > MISPLACED_MAX:
                break
            try:
                piece_m, rest, joint = _cut_once(body, normal, o, tree, in_s, eps, scale)
            except ValueError as exc:
                why = str(exc)
                continue
            offset, wrong = o, w
            if step:
                slid = step * SLIDE
            break
        if joint is None:
            raise ValueError(f"piece {k + 1}: {why or 'the cut finds no part of these colours'}")
        mm = 1.0 / scale
        peg = joint.box(joint.side / 2, -joint.depth, FUSE * mm)
        hole = joint.box(joint.side / 2, -joint.depth, FUSE * mm)
        piece_m = piece_m + to_manifold(peg)
        body = rest - to_manifold(hole)
        name = names[k] if names and k < len(names) else f"piece {k + 1}"
        part = _as_part(piece_m, src, name, default, [joint], eps, 2 * NUDGE / scale)
        pieces.append(Piece(name, list(group), part, joint, wrong, joint.side * scale, joint.depth * scale))
        joints.append(joint)
        cut_regions.append((in_s, normal))
        active &= ~in_s
        if slid:
            notes.append(f"{name}: the seam is too narrow for a peg, so the cut is {slid:g} mm into the body: the piece "
                         "takes a band of the body's colour")
        if wrong > 0.02:
            notes.append(f"{name}: the flat cut moves {wrong:.0%} of its colours' area to the other piece")
        left = np.isin(surf.filament, group) & active & ~in_s
        if left.any():
            share = float(surf.area[left].sum() / surf.area[np.isin(surf.filament, group)].sum())
            if share > 0.005:
                notes.append(f"{name}: {share:.0%} of its colours' area is elsewhere on the figure (details away "
                             "from it) and stays on the body, which then prints those colours too")
    name = names[0] if names else "body"
    part = _as_part(body, src, name, default, joints, eps, 2 * NUDGE / scale)
    body_cols = sorted(int(c) for c in np.unique(surf.filament[active]))
    layer = LAYER / scale
    estimate = (changes(surf, np.ones(len(surf.f), bool), np.array([0.0, 0.0, 1.0]), layer),
                _split_changes(surf, cut_regions, layer))
    return Split([Piece(name, body_cols, part), *pieces], notes, estimate)
