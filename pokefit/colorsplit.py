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

The cut, flat. A plane through the seam: the plane of the seam's points (PCA) and the line from the seam to the group,
each refined by Nelder-Mead on a smooth count of the group's triangles below the plane and the rest's above it
(near the group only), and scored by what a real cut would take (`misplaced`: the triangles on the group's side
connected to it). The solid (`manifold3d`, the browser's WASM build too) is trimmed by the plane; the connected
pieces of that side that are mostly the group's colours are the piece, the rest stays with the body.

The cut along the seam (`fit_shell`), when no plane separates the colours cleanly (a flame over a back and a head):
seen along an axis d, the region covers an outline; the piece is the solid inside that outline (a prism along d) and
above the region's own surface swept `SHELL` print mm down by a ball (`_under`): a shell at least that thick under its
paint, which slides out along d (so it goes in along d too). Its walls run through the seam itself, so the surface
splits at the paint's edge wherever the region is a height field along d; what d cannot reach (body surface inside the
outline over the underside: under an overhang, or over the region) is what such a cut gets wrong, and d is the axis
that gets least wrong (a search over the sphere, then refined). The body keeps a recess as deep as the shell; the
piece is `CLEAR` smaller a side and underneath (joinpieces narrows only the peg). The peg stands on a flat landing
flattened into the underside where the body under it is thickest (`_shell_peg`). A flat cut that is clean
(`FLAT_CLEAN`) is kept: a plane is simpler to print and fit.

Peg and socket. On the cut, where the piece's section (inset by `PEG_MARGIN`) and the body's (inset by `WALL`)
overlap: a square at the overlap's pole of inaccessibility, along its minimum rectangle, as large as fits up to
`PEG_SIDE_MAX` print mm; the socket as deep as the body holds with `WALL` round and under it (up to `PEG_DEPTH`).
The peg is as long as the socket is deep (joinpieces seats it on the floor). Sizes are in print mm at the figure's
current print size (`scale`: print mm per file unit). The cut faces, the peg and the socket take the colour of the
piece's (or the body's) surface round the joint, so the joint adds no colour of its own.

numpy, scipy, shapely, trimesh and manifold's plane trim and booleans only: runs in Pyodide."""
from __future__ import annotations

# TODO: a thin neck (a Charmander's flame on its 2.8 mm tail tip) holds no socket with walls round it: it would need
# the socket in the piece and the peg on the body (joinpieces moves the peg's piece), or a pin under PEG_SIDE_MIN.

import itertools
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import shapely
import trimesh
from scipy import ndimage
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
from .shell import extrude, from_manifold, to_manifold

MIN_SHARE = 0.03           # a piece's colours cover at least this share of the surface ...
MAX_SHARE = 0.5            # ... and at most this (the body keeps the larger part)
CONNECTED = 0.6            # the piece's region (its colours' largest connected patch group) holds this share of them
MAX_COLOURS = 4            # colours in one suggested piece
MISPLACED_MAX = 0.2        # share of a piece's area a cut may get wrong (its colour left on the body + body taken)
# Suggested pieces meet the body along a seam at most this long (`compactness`): a loose cap now that a cut can follow
# the seam (the Cyndaquil's red flame: 4.5, its winding paint edge).
SUGGEST_COMPACT = 6.0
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
FLAT_CLEAN = 0.02          # a flat cut getting at most this share wrong is taken as it is (no cut along the seam)
SHELL = 2.0                # print mm: a piece cut along the seam is at least this thick under its surface ...
CLEAR = 0.15               # ... and this far (print mm) from the body's recess, a side and underneath
SHELL_CELL = 0.15          # print mm: the cells its underside is built on
SHELL_DIRS = 240           # axes tried for it (Fibonacci sphere), then refined ...
SHELL_REFINE = (6.0, 3.0, 1.5)   # ... in steps of these degrees round the best few
SHELL_STARTS = 6           # axes of the coarse search refined ...
SHELL_TRIES = 4            # ... and how many of them are built before giving up on a usable one (`fit_shell`)
SHELL_GRID = 80            # cells across the region for the axis search's raster ...
SHELL_SAMPLE = 20000       # ... body faces sampled for it ...
SHELL_POINTS = 40000       # ... and points on the region
# What a share of the outline cut right through the figure (no body under the piece for a socket) weighs against
# the share of the colours cut wrong, choosing the axis.
THROUGH_WEIGHT = 0.1
THROUGH_MAX = 0.5          # ... and the most of it a cut along the seam may cut through
OUTLINE_CELL = 0.05        # print mm: the raster the outline of a cut along the seam is traced on ...
OUTLINE_SMOOTH = 0.15      # ... and how far its teeth are smoothed (`footprint`)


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
    # A cut along the seam: the outlines of the piece and of the body's recess (lines in the frame's xy), whose walls
    # along the frame's z belong to the joint, and the undersides of both (`height_solid` grids: origin, cell, heights
    # at the corners relative to the frame's z = 0), which do too.
    walls: BaseGeometry | None = None
    surfaces: list[tuple[np.ndarray, float, np.ndarray]] = field(default_factory=list)
    lift: float = 0.0       # how far over the frame's z = 0 the piece's own landing lies (its clearance)
    band: float = 0.0       # faces this close to the walls (in the frame's xy) are the cut's slivers: painted to match

    def box(self, half: float, z0: float, z1: float) -> trimesh.Trimesh:
        """A box along the square (half side `half`) from z0 to z1 in the cut's frame, in file coordinates."""
        b = trimesh.creation.box(extents=[2 * half, 2 * half, z1 - z0])
        c, s = np.cos(self.angle), np.sin(self.angle)
        place = np.array([[c, -s, 0, self.centre[0]], [s, c, 0, self.centre[1]], [0, 0, 1, (z0 + z1) / 2],
                          [0, 0, 0, 1.0]])
        b.apply_transform(np.linalg.inv(self.frame) @ place)
        return b

    def _floor_near(self, xy: np.ndarray) -> np.ndarray:
        """The lowest height surface (`surfaces[0]`, the recess's floor) within two cells of each point; inf off its
        grid or where it has no height."""
        origin, cell, nodes = self.surfaces[0]
        low = ndimage.minimum_filter(np.where(np.isfinite(nodes), nodes, np.inf), size=5, mode="constant",
                                     cval=np.inf)
        ij = np.rint((xy - origin) / cell).astype(np.int64)
        ok = (ij >= 0).all(axis=1) & (ij[:, 0] < nodes.shape[0]) & (ij[:, 1] < nodes.shape[1])
        out = np.full(len(xy), np.inf)
        out[ok] = low[ij[ok, 0], ij[ok, 1]]
        return out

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
        in_box = (np.abs(x) <= half) & (np.abs(y) <= half) & (p[:, 2] >= -self.depth - eps) & \
            (p[:, 2] <= self.lift + eps)
        # The slivers of a flat cut lie along its plane; a cut along the seam has none there (that slab would cross
        # the figure's surface far from the piece).
        near_cut = np.abs(p[:, 2]) < (band if self.walls is None else 0.0)
        out = on_cut | in_box | near_cut
        tol = max(10 * eps, 1e-5 * float(np.abs(p).max(initial=1.0)))
        for origin, cell, nodes in self.surfaces:
            hz = height_at(origin, cell, nodes, p[:, :2])
            out |= np.abs(p[:, 2] - np.nan_to_num(hz, nan=np.inf)) < tol
        if self.walls is not None:
            # A wall face lies on an outline (manifold's float32 vertices: within ~1e-6 of the size) and along z, no
            # lower than the underside round it (which dips under the landing's level away from the peg; the figure's
            # far side under the outline is lower still).
            idx = np.flatnonzero(p[:, 2] > self._floor_near(p[:, :2]) - tol)
            if len(idx):
                d = shapely.distance(shapely.points(p[idx, :2]), self.walls)
                beside = np.abs(n[idx, 2]) < 0.1
                out[idx[(beside & (d < tol)) | (d < self.band)]] = True
        return out


@dataclass
class Piece:
    """One piece of the split: its part (paint carried) and how it was cut from the body."""
    name: str
    filaments: list[int]
    part: Part
    joint: Joint | None = None          # None for the body
    misplaced: float = 0.0              # share of the piece's colour area the cut got wrong
    peg_mm: float = 0.0                 # print mm
    depth_mm: float = 0.0               # print mm
    cut: str = "flat"                   # "flat" or "shell" (along the colour seam)
    pocket_mm: float = 0.0              # shell: how deep the body's recess is at least (print mm)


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


def _flat_taken(surf: Surface, in_s: np.ndarray, active: np.ndarray, normal: np.ndarray, offset: float
                ) -> np.ndarray:
    """The faces a cut by the plane puts on the piece: those above it connected to faces mostly of the group."""
    # A face lying in the plane (a flat side the cut runs along) is on the cut, not above it: its centroid's distance
    # is rounding noise, or a slightly tilted normal's sliver of it.
    d = surf.centre @ normal - offset
    above = active & (d > ON_PLANE * surf.span)
    keep = above[surf.pairs[:, 0]] & above[surf.pairs[:, 1]]
    _, label = _components(len(surf.f), surf.pairs, keep)
    n = int(label.max()) + 1
    s_area = np.bincount(label, weights=surf.area * (in_s & above), minlength=n)
    r_area = np.bincount(label, weights=surf.area * (~in_s & above), minlength=n)
    return np.asarray(above & (s_area > r_area)[label], bool)


def misplaced(surf: Surface, in_s: np.ndarray, active: np.ndarray, normal: np.ndarray, offset: float) -> float:
    """What a cut by the plane would get wrong, as a share of the group's area: the group's triangles not on the
    piece (`_flat_taken`) and the body's on it."""
    taken = _flat_taken(surf, in_s, active, normal, offset)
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


@dataclass
class Cut:
    """How a piece comes off the body. `flat`: by the plane `normal . x = offset` (`normal` into the piece).
    `shell`: along the colour seam (module doc): inside `outline` (the region's footprint: polygons in
    `cut_frame(normal, 0)`'s xy), above `under` (heights along `normal` on cells `cell` wide from `origin` in that xy;
    +inf where it takes nothing); `below`: the figure's next surface under `under` per cell (-inf where none was seen).
    `misplaced`: the share of the region's area the cut gets wrong."""
    kind: Literal["flat", "shell"]
    normal: np.ndarray
    offset: float
    misplaced: float
    outline: list[Polygon] = field(default_factory=list)
    origin: np.ndarray = field(default_factory=lambda: np.zeros(2))
    cell: float = 0.0
    under: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    below: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    through: float = 0.0        # shell: the share of the outline it cuts right through the figure (`_ShellScore`)


BIG = 1e18                 # "no height" inside the grey morphology (inf would turn into nan)


def _fibonacci(n: int) -> np.ndarray:
    """`n` unit vectors spread evenly over the sphere."""
    i = np.arange(n) + 0.5
    polar = np.arccos(1.0 - 2.0 * i / n)
    turn = np.pi * (1.0 + np.sqrt(5.0)) * i
    return np.c_[np.cos(turn) * np.sin(polar), np.sin(turn) * np.sin(polar), np.cos(polar)]


def _sample_triangles(tri: np.ndarray, spacing: float, limit: int = 4_000_000) -> np.ndarray:
    """Points over triangles (k, 3, 3) no further apart than `spacing` along their edges (a barycentric lattice),
    the spacing widened when that would pass `limit` points."""
    if not len(tri):
        return np.zeros((0, 3))
    edge = np.max(np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2), axis=1)
    area = float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()) / 2
    spacing = max(spacing, float(np.sqrt(2.0 * area / limit)), 1e-12)
    n = np.clip(np.ceil(edge / spacing), 1, 400).astype(np.int64)
    out = [tri.mean(axis=1)]
    for k in np.unique(n).tolist():
        sel = tri[n == k]
        i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        keep = (i + j) <= k
        a, b = i[keep] / k, j[keep] / k
        e1, e2 = sel[:, 1] - sel[:, 0], sel[:, 2] - sel[:, 0]
        out.append((sel[:, None, 0] + a[None, :, None] * e1[:, None] + b[None, :, None] * e2[:, None])
                   .reshape(-1, 3))
    return np.vstack(out)


def _footprint_grid(xy: np.ndarray, cell: float, pad: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """The cells (`cell` wide) that points `xy` cover, gaps of a cell closed and holes filled, with the grid's
    origin (the low corner)."""
    lo = xy.min(axis=0) - pad * cell
    ij = np.floor((xy - lo) / cell).astype(np.int64)
    shape = tuple(int(x) for x in ij.max(axis=0) + pad + 1)
    grid = np.zeros(shape, bool)
    grid[ij[:, 0], ij[:, 1]] = True
    grid = ndimage.binary_fill_holes(ndimage.binary_closing(grid, iterations=1))
    return grid, lo


def _disk(radius: float, cell: float) -> np.ndarray:
    """A disc footprint of `radius` on cells `cell` wide (at least the centre cell)."""
    r = max(0, int(np.ceil(radius / cell)))
    i, j = np.mgrid[-r:r + 1, -r:r + 1]
    return np.asarray(np.hypot(i, j) * cell <= radius + 1e-9, bool)


def _under(env: np.ndarray, t: float, cell: float) -> np.ndarray:
    """The piece's underside over cells `cell` wide: the region's lowest height per cell (`env`, +inf where none)
    swept down by a ball of radius `t`, so the piece is at least `t` thick across its surface, not just along the
    axis (a steep flank would otherwise be paper thin). +inf where no region is within `t`."""
    r = max(1, int(np.ceil(t / cell)))
    i, j = np.mgrid[-r:r + 1, -r:r + 1]
    dist = np.hypot(i, j) * cell
    foot = dist <= t + 1e-12
    ball = np.where(foot, np.sqrt(np.maximum(t * t - dist * dist, 0.0)), 0.0)
    src = np.where(np.isfinite(env), env, BIG)
    out = ndimage.grey_erosion(src, footprint=foot, structure=ball, mode="constant", cval=BIG)
    return np.where(out > BIG / 2, np.inf, out)


def _cells(xy: np.ndarray, origin: np.ndarray, cell: float, shape: tuple[int, ...]
           ) -> tuple[np.ndarray, np.ndarray]:
    """Cell indices (k, 2) of points `xy` and whether each falls on the grid."""
    ij = np.floor((xy - origin) / cell).astype(np.int64)
    ok = (ij >= 0).all(axis=1) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
    return np.where(ok[:, None], ij, 0), ok


class _ShellScore:
    """What a cut along the seam with axis d gets wrong (module doc), on a raster of the region's footprint and a
    sample of the body's faces: the body's surface inside the outline and above the piece's underside, as a share of
    the region's area. Its `key` adds a small preference between equally clean axes for a recess that does not open
    downwards (the body prints upright: a recess facing down is an overhang)."""

    def __init__(self, surf: Surface, in_s: np.ndarray, active: np.ndarray, scale: float):
        tri = surf.v[surf.f[in_s]]
        self.size = float(np.linalg.norm(np.ptp(tri.reshape(-1, 3), axis=0))) or 1.0
        self.cell = self.size / SHELL_GRID
        points = _sample_triangles(tri, 0.7 * self.cell, limit=400_000)
        if len(points) > SHELL_POINTS:          # a dense sculpt: a random share still covers every cell
            points = points[np.random.default_rng(1).choice(len(points), SHELL_POINTS, replace=False)]
        self.points = points
        body = np.flatnonzero(active & ~in_s)
        if len(body) > SHELL_SAMPLE:
            body = np.random.default_rng(0).choice(body, SHELL_SAMPLE, replace=False)
        self.centres = surf.centre[body]
        full = float(surf.area[active & ~in_s].sum())
        part = float(surf.area[body].sum()) or 1.0
        self.weights = surf.area[body] * (full / part)
        self.region_area = float(surf.area[in_s].sum()) or 1.0
        self.t = SHELL / scale

    def __call__(self, d: np.ndarray) -> tuple[float, float]:
        """(misplaced, through): the share of the region's area the cut along axis d gets wrong, and the share of
        its outline where no body is left under the piece (the cut goes right through the figure there, as along a
        flame seen from its side: no socket can go there)."""
        r = cut_frame(d, 0.0)[:3, :3]
        p = self.points @ r.T
        grid, lo = _footprint_grid(p[:, :2], self.cell)
        ij, _ = _cells(p[:, :2], lo, self.cell, grid.shape)
        env = np.full(grid.shape, np.inf)
        np.minimum.at(env, (ij[:, 0], ij[:, 1]), p[:, 2])
        under = _under(env, self.t, self.cell)
        inner = ndimage.binary_erosion(grid, iterations=1)
        c = self.centres @ r.T
        cij, ok = _cells(c[:, :2], lo, self.cell, grid.shape)
        at = under[cij[:, 0], cij[:, 1]]
        taken = ok & inner[cij[:, 0], cij[:, 1]] & (c[:, 2] > at)
        held = np.zeros(grid.shape, bool)
        low = ok & (c[:, 2] < at)
        held[cij[low, 0], cij[low, 1]] = True
        # A sample of the body's faces leaves gaps between cells: a cell is held when one near it is.
        held = ndimage.binary_dilation(held, iterations=2)
        through = float((inner & ~held).sum()) / max(int(inner.sum()), 1)
        return float(self.weights[taken].sum()) / self.region_area, through

    def key(self, d: np.ndarray) -> float:
        wrong, through = self(d)
        # An axis that cuts through more than THROUGH_MAX is unusable (`best_cut` refuses it): it ranks behind every
        # usable one. Weighting it alone let a slab through a 24 mm Piplup (2 % wrong, through 1.0) beat a usable
        # shell; the 2 mm shell is a larger share of a smaller figure, so more axes cut through.
        unusable = 1.0 if through > THROUGH_MAX else 0.0
        return wrong + THROUGH_WEIGHT * through + unusable + 0.01 * max(0.0, -float(d[2]))


def _turned(d: np.ndarray, degrees: float, k: int = 8) -> np.ndarray:
    """`k` directions `degrees` off d, evenly round it."""
    u = _unit(np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0]))
    w = np.cross(d, u)
    a = np.radians(degrees)
    t = np.linspace(0.0, 2 * np.pi, k, endpoint=False)
    return np.cos(a) * d[None] + np.sin(a) * (np.cos(t)[:, None] * u[None] + np.sin(t)[:, None] * w[None])


def footprint(surf: Surface, in_s: np.ndarray, normal: np.ndarray, cell: float, smooth: float = 0.0
              ) -> list[Polygon]:
    """The region's outline seen along `normal` (polygons in `cut_frame(normal, 0)`'s xy, holes filled), traced on a
    raster of `cell` (file units), then closed and opened by `smooth`: where the surface runs almost along `normal`
    (a shell's flanks) the raster's teeth, a cell wide in the outline, are millimetres long on the surface, and cut it
    into strips."""
    import contourpy

    r = cut_frame(normal, 0.0)[:3, :3]
    xy = (_sample_triangles(surf.v[surf.f[in_s]], 0.7 * cell) @ r.T)[:, :2]
    grid, lo = _footprint_grid(xy, cell)
    z = ndimage.gaussian_filter(grid.astype(np.float64), 0.7)
    xs = lo[0] + (np.arange(grid.shape[0]) + 0.5) * cell
    ys = lo[1] + (np.arange(grid.shape[1]) + 0.5) * cell
    gen = contourpy.contour_generator(x=xs, y=ys, z=z.T, fill_type=contourpy.FillType.OuterOffset)
    filled = gen.filled(0.5, 2.0)
    polys = []
    for pts, offs in zip(filled[0], filled[1]):
        cuts = np.asarray(offs, np.int64)
        ring = np.asarray(pts)[int(cuts[0]):int(cuts[1])]
        if len(ring) < 4:
            continue
        poly = Polygon(ring).buffer(0)
        for g in getattr(poly, "geoms", [poly]):
            if isinstance(g, Polygon) and g.area > 4 * cell * cell:
                polys.append(Polygon(g.exterior))
    if smooth > 0 and polys:
        merged = unary_union(polys).buffer(smooth).buffer(-smooth).buffer(-smooth).buffer(smooth)
        polys = [Polygon(g.exterior) for g in getattr(merged, "geoms", [merged])
                 if isinstance(g, Polygon) and g.area > 4 * cell * cell]
    return [shapely.geometry.polygon.orient(q.simplify(0.25 * cell), 1.0) for q in polys]


def _shell_at(surf: Surface, in_s: np.ndarray, d: np.ndarray, score: _ShellScore, scale: float) -> Cut:
    """The cut along the seam lifted along axis d: its outline traced at `OUTLINE_CELL`, its underside on cells of
    `SHELL_CELL` print mm, with the figure's next surface under it (for the socket)."""
    r = cut_frame(d, 0.0)[:3, :3]
    cell = SHELL_CELL / scale
    p = _sample_triangles(surf.v[surf.f[in_s]], 0.7 * cell) @ r.T
    origin = p[:, :2].min(axis=0) - 4 * cell
    shape = tuple(int(x) for x in np.floor((p[:, :2].max(axis=0) - origin) / cell) + 5)
    ij, _ = _cells(p[:, :2], origin, cell, shape)
    env = np.full(shape, np.inf)
    np.minimum.at(env, (ij[:, 0], ij[:, 1]), p[:, 2])
    under = _under(env, SHELL / scale, cell)
    # The figure's next surface under the underside, per cell: how deep a socket can go.
    q = _sample_triangles(surf.v[surf.f], 0.7 * cell) @ r.T
    qij, ok = _cells(q[:, :2], origin, cell, shape)
    ok &= q[:, 2] < under[qij[:, 0], qij[:, 1]]
    below = np.full(shape, -np.inf)
    np.maximum.at(below, (qij[ok, 0], qij[ok, 1]), q[ok, 2])
    wrong, through = score(d)
    return Cut("shell", d, 0.0, wrong, footprint(surf, in_s, d, OUTLINE_CELL / scale, OUTLINE_SMOOTH / scale),
               origin, cell, under, below, through)


def usable(cut: Cut, scale: float, size: float) -> bool:
    """Whether a cut along the seam can be made: it has an outline, cuts through the figure under at most
    `THROUGH_MAX` of it, and a peg and socket fit under it (`peg_room`)."""
    return bool(cut.outline) and cut.through <= THROUGH_MAX and peg_room(cut, scale, size)


def fit_shell(surf: Surface, in_s: np.ndarray, active: np.ndarray, scale: float) -> Cut:
    """The cut along the seam (module doc) whose axis gets least wrong among those that can be made (`usable`):
    `SHELL_DIRS` axes, the best `SHELL_STARTS` refined in `SHELL_REFINE` steps, then built in order of their score
    until one is usable (at most `SHELL_TRIES`; else the best-scored). The score cannot see whether a peg fits: on a
    24 mm Piplup, turned to stand in the ball, the best axis cut 36 % through and left no room for a socket while the
    next was usable."""
    score = _ShellScore(surf, in_s, active, scale)
    dirs = _fibonacci(SHELL_DIRS)
    keys = np.array([score.key(d) for d in dirs])
    found: list[tuple[float, np.ndarray]] = []
    for start in np.argsort(keys)[:SHELL_STARTS]:
        d, k = dirs[start], float(keys[start])
        for step in SHELL_REFINE:
            moved = True
            while moved:
                moved = False
                for e in _turned(d, step):
                    ke = score.key(e)
                    if ke < k - 1e-9:
                        d, k, moved = _unit(e), ke, True
        # Starts that climb to the same axis are tried once.
        if all(float(d @ f) < np.cos(np.radians(SHELL_REFINE[0])) for _, f in found):
            found.append((k, d))
    found.sort(key=lambda kd: kd[0])
    size = _size(surf, in_s)
    first: Cut | None = None
    for _, d in found[:SHELL_TRIES]:
        cut = _shell_at(surf, in_s, d, score, scale)
        if usable(cut, scale, size):
            return cut
        first = first or cut
    assert first is not None
    return first


def best_cut(surf: Surface, in_s: np.ndarray, active: np.ndarray, scale: float) -> Cut:
    """The flat cut when it is clean (`FLAT_CLEAN`), else the cut along the seam when it is cleaner, cuts through
    the figure under at most `THROUGH_MAX` of its outline and has room for a peg (`peg_room`), else the flat cut (the
    Cyndaquil's red flame: flat 4.7 % wrong; along the seam 1.3 %, but only as a slab through the figure seen from
    below, the spikes overhanging its back too closely to lift off it from behind). ValueError when the group does not
    touch the rest of the surface."""
    normal, offset, wrong = fit_plane(surf, in_s, active)
    flat = Cut("flat", normal, offset, wrong)
    if wrong <= FLAT_CLEAN:
        return flat
    shell = fit_shell(surf, in_s, active, scale)
    if shell.misplaced < wrong - 0.005 and usable(shell, scale, _size(surf, in_s)):
        return shell
    return flat


def _size(surf: Surface, in_s: np.ndarray) -> float:
    """The region's size: its bounding box's diagonal (file units)."""
    return float(np.linalg.norm(np.ptp(surf.v[surf.f[in_s]].reshape(-1, 3), axis=0))) if in_s.any() else 0.0


def piece_faces(surf: Surface, in_s: np.ndarray, active: np.ndarray, cut: Cut) -> np.ndarray:
    """The faces of the surface the cut puts on the piece: what the colour-change estimate counts (a piece that takes
    strips of the body's colours prints them too: a Squirtle's shell cut along its seam took 6 % of white rim, and
    its layers then swapped colours as often as the whole figure's)."""
    if cut.kind == "flat":
        return _flat_taken(surf, in_s, active, cut.normal, cut.offset)
    p = surf.centre @ cut_frame(cut.normal, 0.0)[:3, :3].T
    ij, ok = _cells(p[:, :2], cut.origin, cut.cell, cut.under.shape)
    idx = np.flatnonzero(active & ~in_s & ok & (p[:, 2] > cut.under[ij[:, 0], ij[:, 1]]))
    taken = np.zeros(len(surf.f), bool)
    if len(idx):
        # Inside the outline, past the band along it where the cut's slivers are painted to match (`Joint.band`).
        whole = unary_union(cut.outline)
        pts = shapely.points(p[idx, :2])
        keep = shapely.contains(whole, pts) & (shapely.distance(pts, whole.boundary) > OUTLINE_SMOOTH * cut.cell
                                                / SHELL_CELL)
        taken[idx[keep]] = True
    return np.asarray(active & (in_s | taken), bool)


def outline_width(cut: Cut) -> float:
    """How wide a cut along the seam's outline is where it is widest inside (its largest inscribed circle)."""
    if not cut.outline:
        return 0.0
    poly = max(cut.outline, key=lambda q: q.area)
    pole = polylabel(poly, tolerance=1e-3 * float(np.sqrt(poly.area)))
    return 2.0 * float(poly.exterior.distance(pole))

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
    """Colour groups for a split (module doc): each piece the most cleanly cut candidate (`best_cut`: flat, or along
    the seam) whose seam is at least `min_seam` wide (a peg and its socket's walls fit: `seam_width`, `outline_width`)
    and that brings the estimated colour changes to at most `SUGGEST_SAVING` of the best so far; `step`: one layer in
    file units (`LAYER` print mm, which gives the print scale). `names`: a colour's name per filament for the reasons
    in `Suggestion.skipped` (filament numbers otherwise)."""
    scale = LAYER / step if step > 0 else 1.0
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
                cut = best_cut(surf, in_s, active, scale)
            except ValueError:
                continue
            if cut.misplaced > SUGGEST_MISPLACED:
                continue
            normal = cut.normal
            width = seam_width(surf, in_s, active, normal) if cut.kind == "flat" else outline_width(cut)
            if width < min_seam:
                skipped.append(f"{label(cand.filaments)}: the seam is {width / max(min_seam, 1e-12):.0%} of the "
                               "width a peg and its socket need")
                continue
            faces = piece_faces(surf, in_s, active, cut)
            cost = _split_changes(surf, [*regions, (faces, normal)], step)
            if cost > SUGGEST_SAVING * best:
                skipped.append(f"{label(cand.filaments)}: cuts cleanly, but its layers print about as many colour "
                               f"changes either way ({cost} split vs {best})")
            elif found is None or cost < found[1]:
                found = (cand, cost, faces, normal)
        if found is None:
            break
        cand, best, faces, normal = found
        pieces.append(list(cand.filaments))
        regions.append((faces, normal))
        taken |= set(cand.filaments)
        active &= ~faces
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
        # A cut along the seam runs round the whole piece: its faces take the part's own main colour.
        pool = near if near.any() and j.walls is None else ~region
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


def _prism(outline: list[Polygon], normal: np.ndarray, floor: float, top: float) -> Any:
    """The solid inside `outline` (in `cut_frame(normal, 0)`'s xy) along `normal` from `floor` to `top`."""
    rings = []
    for poly in outline:
        poly = shapely.geometry.polygon.orient(poly, 1.0)
        rings.append(np.asarray(poly.exterior.coords)[:-1, :2])
        rings.extend(np.asarray(h.coords)[:-1, :2] for h in poly.interiors)
    mesh = from_manifold(extrude(rings, top - floor))
    mesh.apply_transform(np.linalg.inv(cut_frame(normal, 0.0)) @ trimesh.transformations.translation_matrix(
        [0.0, 0.0, floor]))
    return to_manifold(mesh)


def _node_heights(cells: np.ndarray, cap: float) -> np.ndarray:
    """Heights at the grid's corners from heights per cell: the lowest of the (up to four) cells round each corner,
    so the surface through them stays under every cell's height; at most `cap`."""
    pad = np.pad(cells, 1, constant_values=np.inf)
    nodes = np.minimum.reduce([pad[:-1, :-1], pad[:-1, 1:], pad[1:, :-1], pad[1:, 1:]])
    return np.minimum(nodes, cap)


def height_solid(origin: np.ndarray, cell: float, nodes: np.ndarray, top: float) -> trimesh.Trimesh:
    """The solid between the height field `nodes` (heights at the corners of cells `cell` wide from `origin`; each cell
    split along its (0, 0)-(1, 1) diagonal: `height_at`) and the plane z = `top`, over the grid's rectangle, closed by
    walls round it and a fan on top."""
    nx, ny = nodes.shape
    gi, gj = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
    bottom = np.column_stack([origin[0] + gi.ravel() * cell, origin[1] + gj.ravel() * cell, nodes.ravel()])

    def idx(i: np.ndarray, j: np.ndarray) -> np.ndarray:
        return i * ny + j

    mi, mj = np.meshgrid(np.arange(nx - 1), np.arange(ny - 1), indexing="ij")
    ci, cj = mi.ravel(), mj.ravel()
    a, b, c, d = idx(ci, cj), idx(ci + 1, cj), idx(ci + 1, cj + 1), idx(ci, cj + 1)
    faces = [np.c_[a, c, b], np.c_[a, d, c]]                        # facing down
    # The rim, anticlockwise from above.
    ring_i = np.concatenate([np.arange(nx - 1), np.full(ny - 1, nx - 1), np.arange(nx - 1, 0, -1), np.zeros(ny - 1,
                                                                                                         np.int64)])
    ring_j = np.concatenate([np.zeros(nx - 1, np.int64), np.arange(ny - 1), np.full(nx - 1, ny - 1),
                             np.arange(ny - 1, 0, -1)])
    rim = idx(ring_i, ring_j)
    n0, k = len(bottom), len(rim)
    tops = np.column_stack([bottom[rim, :2], np.full(k, top)])
    centre = np.array([[origin[0] + (nx - 1) * cell / 2, origin[1] + (ny - 1) * cell / 2, top]])
    t0 = n0 + np.arange(k)
    t1 = n0 + (np.arange(k) + 1) % k
    b1 = np.roll(rim, -1)
    faces += [np.c_[rim, b1, t1], np.c_[rim, t1, t0], np.c_[np.full(k, n0 + k), t0, t1]]
    return trimesh.Trimesh(np.vstack([bottom, tops, centre]), np.vstack(faces), process=False)


def height_at(origin: np.ndarray, cell: float, nodes: np.ndarray, xy: np.ndarray) -> np.ndarray:
    """The height field of `height_solid` at points `xy` (nan off the grid), exactly as its triangles run."""
    f = (xy - origin) / cell
    i = np.floor(f[:, 0]).astype(np.int64)
    j = np.floor(f[:, 1]).astype(np.int64)
    ok = (i >= 0) & (j >= 0) & (i < nodes.shape[0] - 1) & (j < nodes.shape[1] - 1)
    i, j = np.where(ok, i, 0), np.where(ok, j, 0)
    u, v = f[:, 0] - i, f[:, 1] - j
    ha, hb, hc, hd = nodes[i, j], nodes[i + 1, j], nodes[i + 1, j + 1], nodes[i, j + 1]
    z = np.where(u >= v, ha + u * (hb - ha) + v * (hc - hb), ha + v * (hd - ha) + u * (hc - hd))
    return np.where(ok, z, np.nan)


def _inside(cut: Cut) -> np.ndarray:
    """Which cells of a cut along the seam's grid have their centre inside its outline."""
    nx, ny = cut.under.shape
    gx = cut.origin[0] + (np.arange(nx) + 0.5) * cut.cell
    gy = cut.origin[1] + (np.arange(ny) + 0.5) * cut.cell
    return np.asarray(shapely.contains_xy(unary_union(cut.outline), *np.meshgrid(gx, gy, indexing="ij")), bool)


def peg_room(cut: Cut, scale: float, size: float) -> bool:
    """Whether a peg and socket fit under a cut along the seam (`_shell_peg` on its maps, not checked on the
    solid); `size`: the region's size (file units)."""
    try:
        _shell_peg(cut, _inside(cut), None, scale, size)
    except ValueError:
        return False
    return True


def _shell_peg(cut: Cut, inside: np.ndarray, body: Any | None, scale: float, size: float
               ) -> tuple[tuple[int, int], float, float, float]:
    """Where the peg and socket of a cut along the seam go: (cell, side, depth, the landing's height). The landing is
    flat, at the piece's lowest underside round the peg (`PEG_MARGIN` of piece round it, inside the outline); the socket
    goes down from it with `WALL` of body round and under it, checked against the body (manifold). Largest peg first
    (`PEG_SIDE_MAX` down to `PEG_SIDE_MIN`, at most 0.45 of the region's size), then the deepest socket, then the most
    central. `body` None: the first that the maps allow, unchecked. ValueError when none fits."""
    mm = 1.0 / scale
    under = np.where(np.isfinite(cut.under), cut.under, BIG)
    below = np.where(np.isfinite(cut.below), cut.below, -BIG)
    edt = ndimage.distance_transform_edt(inside) * cut.cell
    frame0 = cut_frame(cut.normal, 0.0)
    top = min(PEG_SIDE_MAX * mm, 0.45 * size)
    for side in np.linspace(top, PEG_SIDE_MIN * mm, 11):
        if side < PEG_SIDE_MIN * mm - 1e-9:
            continue
        land = (side / 2 + PEG_MARGIN * mm) * np.sqrt(2.0)
        sock = (side / 2 + WALL * mm) * np.sqrt(2.0)
        # Squares round the discs (separable, so fast on a fine grid; a little stricter than the discs).
        level = ndimage.minimum_filter(under, size=2 * int(np.ceil(land / cut.cell)) + 1, mode="constant", cval=BIG)
        floor = ndimage.maximum_filter(below, size=2 * int(np.ceil(sock / cut.cell)) + 1, mode="constant", cval=-BIG)
        room = level - WALL * mm - floor
        deepest = min(PEG_DEPTH * mm, max(PEG_DEPTH_MIN * mm, 0.75 * float(side)))
        ok = (edt >= land) & (level < BIG / 2) & (room >= PEG_DEPTH_MIN * mm)
        if not ok.any():
            continue
        cand = np.flatnonzero(ok.ravel())
        rank = np.minimum(room.ravel()[cand], deepest) + 0.01 * edt.ravel()[cand]
        for flat in cand[np.argsort(-rank)][:6].tolist():
            i, j = np.unravel_index(flat, inside.shape)
            depth = float(np.floor(min(room[i, j], deepest) / (0.5 * mm)) * 0.5 * mm)
            depth = max(depth, PEG_DEPTH_MIN * mm)
            centre = (float(cut.origin[0] + (i + 0.5) * cut.cell), float(cut.origin[1] + (j + 0.5) * cut.cell))
            frame = frame0.copy()
            frame[2, 3] = -float(level[i, j])
            hull = Joint(frame, centre, 0.0, float(side), depth).box(float(side) / 2 + WALL * mm,
                                                                     -depth - WALL * mm, -SECTION * mm)
            if body is None or (to_manifold(hull) - body).volume() <= 1e-3 * float(hull.volume):
                return (int(i), int(j)), float(side), depth, float(level[i, j])
    raise ValueError(f"no peg of {PEG_SIDE_MIN:.0f} mm fits under the piece with {WALL} mm of body round its socket")


def _cut_shell(body: Any, cut: Cut, tree: cKDTree, in_s: np.ndarray, eps: float, scale: float, size: float
               ) -> tuple[Any, Any, Joint]:
    """(the piece, the rest, their joint) of a cut along the seam (module doc): the peg's landing flattened into the
    underside (`_shell_peg`), the piece = the body inside the outline narrowed by `CLEAR` and above the underside
    raised by `CLEAR` (its bits mostly of other colours stay on the body), the body losing the full outline above the
    underside (its recess). ValueError when the piece is empty, not a solid, or no peg fits."""
    mm = 1.0 / scale
    nx, ny = cut.under.shape
    inside = _inside(cut)
    (ci, cj), side, depth, level = _shell_peg(cut, inside, body, scale, size)
    lo, hi = body.bounding_box()[:3], body.bounding_box()[3:]
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    top = float((corners @ cut.normal).max()) + mm
    # The landing: flat at `level` wherever the socket's walls reach (the underside elsewhere may dip under it).
    cx, cy = np.meshgrid(np.arange(nx) - ci, np.arange(ny) - cj, indexing="ij")
    flat = np.hypot(cx, cy) * cut.cell <= (side / 2 + WALL * mm) * np.sqrt(2.0) + 2 * cut.cell
    under = np.where(flat, level, cut.under)
    nodes = _node_heights(under, top - mm)
    floor = float(nodes.min()) - mm
    narrow = [g for p in cut.outline for g in getattr(p.buffer(-CLEAR * mm), "geoms", [p.buffer(-CLEAR * mm)])
              if isinstance(g, Polygon) and not g.is_empty]
    if not narrow:
        raise ValueError("the outline is too thin for a piece")
    back = np.linalg.inv(cut_frame(cut.normal, 0.0))

    def solid(heights: np.ndarray) -> Any:
        m = height_solid(cut.origin, cut.cell, heights, top)
        m.apply_transform(back)
        return to_manifold(m)

    try:
        piece_cutter = _prism(narrow, cut.normal, floor, top) ^ solid(nodes + CLEAR * mm)
        recess = _prism(cut.outline, cut.normal, floor, top) ^ solid(nodes)
        inside_m = from_manifold(body ^ piece_cutter)
    except RuntimeError as exc:
        raise ValueError(f"the cut along the seam failed ({exc})") from exc
    if not len(inside_m.faces):
        raise ValueError("the cut finds no part of these colours")
    centre = (float(cut.origin[0] + (ci + 0.5) * cut.cell), float(cut.origin[1] + (cj + 0.5) * cut.cell))
    frame = cut_frame(cut.normal, level)
    joint = Joint(frame, centre, 0.0, side, depth,
                  walls=unary_union([*[p.boundary for p in narrow], *[p.boundary for p in cut.outline]]),
                  lift=CLEAR * mm, band=OUTLINE_SMOOTH * mm, surfaces=[(cut.origin, cut.cell, nodes - level),
                                             (cut.origin, cut.cell, nodes + CLEAR * mm - level)])
    # Which bits are the piece: their faces off the cutter (the figure's own surface) mostly the region's.
    tri = inside_m.vertices[inside_m.faces]
    fc = tri.mean(axis=1)
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    fa = np.linalg.norm(nrm, axis=1) / 2
    nrm = nrm / np.maximum(2 * fa, 1e-18)[:, None]
    off_cut = ~joint.region(fc, nrm, eps)
    _, nearest = tree.query(fc)
    fs = in_s[nearest]
    keep: list[np.ndarray] = []
    others: list[np.ndarray] = []
    for comp in _components_of(inside_m):
        on = comp[off_cut[comp]]
        (keep if float(fa[on][fs[on]].sum()) > float(fa[on][~fs[on]].sum()) else others).append(comp)
    if not keep:
        raise ValueError("the cut finds no part of these colours")
    piece_mesh = _submesh(inside_m, np.concatenate(keep))
    try:
        piece_m = to_manifold(piece_mesh)
    except RuntimeError as exc:
        raise ValueError(f"the cut piece is not a closed solid ({exc})") from exc
    rest = body - recess
    if others:
        rest = rest + to_manifold(_submesh(inside_m, np.concatenate(others)))
    return piece_m, rest, joint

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
        cut = best_cut(surf, in_s, active, scale)
        wrong = cut.misplaced
        if wrong > MISPLACED_MAX:
            raise ValueError(f"piece {k + 1} (filaments {', '.join(map(str, group))}): no cut separates these "
                             f"colours from the rest ({wrong:.0%} of their area would end up on the wrong piece)")
        joint = None
        why = ""
        slid = 0.0
        normal, offset = cut.normal, cut.offset
        if cut.kind == "flat":
            # The seam may be too narrow for a peg (a Charmander's flame on its thin tail tip): the cut then slides
            # towards the body, SLIDE print mm at a time, while it still gets at most MISPLACED_MAX wrong.
            for step in range(SLIDE_STEPS + 1):
                # NUDGE into the piece: a cut exactly along a flat side of the body leaves that face, zero thick, on
                # the piece (it doubled a side tail's size and so its peg).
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
        else:
            try:
                piece_m, rest, joint = _cut_shell(body, cut, tree, in_s, eps, scale, _size(surf, in_s))
            except ValueError as exc:
                why = str(exc)
        if joint is None:
            raise ValueError(f"piece {k + 1}: {why or 'the cut finds no part of these colours'}")
        mm = 1.0 / scale
        peg = joint.box(joint.side / 2, -joint.depth, joint.lift + FUSE * mm)
        hole = joint.box(joint.side / 2, -joint.depth, FUSE * mm)
        piece_m = piece_m + to_manifold(peg)
        body = rest - to_manifold(hole)
        name = names[k] if names and k < len(names) else f"piece {k + 1}"
        part = _as_part(piece_m, src, name, default, [joint], eps, 2 * NUDGE / scale)
        pieces.append(Piece(name, list(group), part, joint, wrong, joint.side * scale, joint.depth * scale,
                            cut.kind, SHELL + CLEAR if cut.kind == "shell" else 0.0))
        joints.append(joint)
        faces = piece_faces(surf, in_s, active, Cut("flat", normal, offset, wrong) if cut.kind == "flat" else cut)
        cut_regions.append((faces, normal))
        active &= ~(faces | in_s)
        if slid:
            notes.append(f"{name}: the seam is too narrow for a peg, so the cut is {slid:g} mm into the body: the piece "
                         "takes a band of the body's colour")
        if cut.kind == "shell":
            notes.append(f"{name}: cut along its colour seam (no flat cut fits it): a shell at least {SHELL:g} mm "
                         f"thick in a recess of the body, {CLEAR:g} mm loose")
        if wrong > 0.02:
            notes.append(f"{name}: the cut moves {wrong:.0%} of its colours' area to the other piece")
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
