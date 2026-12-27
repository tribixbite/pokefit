"""Magnet pockets in the figure's underside.

Pockets are open-bottomed blind holes for disc magnets (default Ø4.18 × 2.20
mm: the pockets of the Zelda pot set, sized for 4 × 2 mm magnets). All
coordinates here are final print mm in the figure frame: XY as the figure
will be printed, z = 0 on the bed (= the plane the figure stands on).

The underside does not have to be flat. It is described by a height field
(`HeightField`): for each XY grid point, where material starts going up
(z1) and where that first solid span ends (z2). A pocket at (x, y) is cut
from below up to its ceiling at z_top = z + depth, where z is its seat (the
pocket's open end). Two seat modes (`PocketSpec.flush`):

  * on the steel (default): z = 0 everywhere, so the magnet always rests on
    the steel. Under a part that floats above the bed (a tail, a raised paw)
    the pocket only goes as far into the part as the magnet reaches, and the
    magnet shows below it;
  * raised: z is as low as possible such that the rules below hold, so on a
    floating part the pocket opening moves up into it (the magnet is then
    held all round but sits above the steel, which holds much less).

Rules (both modes):

  * z >= 0: the magnet never sticks out below the bed plane, so the figure
    still stands on its original underside;
  * at least `grip` mm of the pocket is surrounded by `wall` mm of material
    (z1 <= z_top - grip all over the walled disc), so a magnet pressed in
    is held; below that it stands proud of the surface. On the steel this is
    the amount wanted (less is cut, with a warning to glue the magnet) and
    MIN_CUT_GRIP the least that is cut;
  * the walls reach the ceiling (z2 >= z_top over the walled disc) and
    `ceiling` mm of material covers it (z2 >= z_top + ceiling over the disc);
  * (raised, automatic placement) z <= `max_seat`: higher up, the magnet is
    too far from the steel to hold much.

On the steel with `pad` > 0 (the gap fill's height), gaps up to `pad` under a
pocket's walled disc count as filled: the pipeline adds a pad of flat base there
(`pipeline.Session.pads`), so the magnet is walled from the steel up.

Up to three pockets are placed automatically: spread as far apart as possible
(stability), deep inside the valid area (thicker walls), low (a magnet any
distance above the steel holds much less) and, on the steel, where the
figure itself comes down to the steel (the magnet hidden and held all
round). Nothing is cut where a rule fails; the failure is reported with numbers.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import trimesh
from scipy import ndimage
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from .geom import mf
from .model3mf import Part, digest, remesh_part
from .planar import regions
from .repair import repaired
from .report import Check, Status
from .shell import from_manifold, to_manifold

Z_PROBE = 0.3        # height of the "feet" section above the bed, mm (underside outline)
SEGMENTS = 48        # polygon sides of the pocket cylinder (as in the Zelda pot)
MIN_CUT_WALL = 0.2   # mm; thinner than this the pocket would break through the side, so it is not cut
MIN_CUT_GRIP = 0.5   # mm of walled pocket; less than this holds nothing, so the pocket is not cut
GRID_CELLS = 400     # height-field cells across the figure's larger footprint side
LATER_SPANS = 3      # solid spans kept above the first one per cell (`HeightField.starts`, for gap fills)
LOW_SEAT = 0.5       # mm above the steel: higher than this, the hold is noticeably weaker
# Placement score, in mm: spread + DEPTH_WEIGHT × min(extra wall, DEPTH_CAP) − SEAT_PENALTY × seat
# − SHOW_PENALTY × how far the magnet shows below the figure.
# The first mm of wall beyond the minimum is worth 2 mm of spread (pockets centre
# in small feet); past that spread wins. 1 mm of seat height costs 5 mm of spread;
# 1 mm of magnet showing under a part that floats above the steel costs 8 mm
# (less of it is held, and it is on view), so a spot where the figure itself
# reaches the steel wins unless it is much worse placed.
DEPTH_WEIGHT = 2.0
DEPTH_CAP = 1.0
SEAT_PENALTY = 5.0
SHOW_PENALTY = 8.0
MAX_CANDIDATES = {1: 4000, 2: 400, 3: 120}   # thinned candidate centres per pocket count


@dataclass(frozen=True)
class PocketSpec:
    diameter: float = 4.18
    depth: float = 2.20
    wall: float = 0.8
    ceiling: float = 0.6
    grip: float = 1.2          # min. height of the pocket surrounded by wall
    max_seat: float = 2.0      # raised, auto placement: highest pocket opening above the steel (the hold fades fast)
    flush: bool = True         # True: every pocket opens on the steel (z = 0); False: raised into floating parts
    pad: float = 0.0           # on the steel: gaps up to this high under a pocket's walled disc are filled by a pad
                               # (`pocket_pads`), so the magnet is walled from the steel up (0 = no pads)


@dataclass
class Pocket:
    x: float
    y: float
    z: float = 0.0             # seat: height of the pocket's open end above the bed

    def to_dict(self) -> dict[str, float | None]:
        """JSON-safe: a pocket with no figure under it (seat inf: placed by hand off the underside, or an earlier
        export's pockets on a smaller figure) has z None. Python's json writes inf as `Infinity`, which the page's
        JSON.parse rejects (Eevee.3mf opened at a remembered 6 mm failed to load)."""
        d: dict[str, float | None] = dict(asdict(self))
        if not math.isfinite(self.z):
            d["z"] = None
        return d


# ------------------------------------------------------------- cross-sections


def section(meshes: list[trimesh.Trimesh], z: float) -> MultiPolygon | Polygon:
    """Union of the parts' cross-sections at height z (XY plane)."""
    polys: list[Polygon] = []
    for m in meshes:
        if not (m.bounds[0][2] < z < m.bounds[1][2]):
            continue
        sec = m.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
        if sec is None:
            continue
        planar, _ = sec.to_2D(to_2D=np.linalg.inv(trimesh.transformations.translation_matrix([0, 0, z])),
                              check=False)
        polys.extend(p for p in regions(planar) if p.is_valid and p.area > 1e-6)
    return unary_union(polys) if polys else Polygon()


def _parts(geom: Polygon | MultiPolygon) -> list[Polygon]:
    if geom.is_empty:
        return []
    return list(geom.geoms) if isinstance(geom, MultiPolygon) else [geom]


def find_feet(meshes: list[trimesh.Trimesh], z_probe: float = Z_PROBE) -> list[Polygon]:
    """Islands of the cross-section just above the bed, largest first."""
    return sorted(_parts(section(meshes, z_probe)), key=lambda p: -p.area)


# --------------------------------------------------------------- height field


@dataclass
class HeightField:
    """Underside of a solid on a regular XY grid (row i ↔ y0 + i·step, column j ↔ x0 + j·step).

    z1: height where material starts going up (+inf where there is none);
    z2: top of that first solid span (−inf where there is none);
    starts, ends: the next LATER_SPANS solid spans above it, (k, row, column) (+inf / −inf where there are fewer).
    A paw resting on the bed under a raised leg is a thin first span with the leg's span above it.
    """
    x0: float
    y0: float
    step: float
    z1: np.ndarray
    z2: np.ndarray
    starts: np.ndarray | None = None
    ends: np.ndarray | None = None

    def scaled(self, s: float) -> "HeightField":
        """The same underside after scaling the solid by s about the origin."""
        later = (None, None) if self.starts is None or self.ends is None else (self.starts * s, self.ends * s)
        return HeightField(self.x0 * s, self.y0 * s, self.step * s, self.z1 * s, self.z2 * s, *later)

    def bridged(self, gap: float) -> tuple[np.ndarray, np.ndarray]:
        """(start, end) per cell of the span a fill up to `gap` above the bed reaches: the first span, or where it
        starts at most `gap` up, the last of the spans above it that also start at most `gap` up (the air
        between them is what the fill fills). Where the first span starts higher it is unchanged."""
        lo, hi = self.z1.copy(), self.z2.copy()
        if self.starts is None or self.ends is None or gap <= 0:
            return lo, hi
        reach = self.z1 <= gap
        for a, b in zip(self.starts, self.ends):
            take = reach & (a <= gap)
            lo, hi = np.where(take, a, lo), np.where(take, b, hi)
        return lo, hi

    def padded(self, gap: float) -> "HeightField":
        """The underside with every gap up to `gap` mm under material filled to the bed (what a pocket pad does
        under its own disc: `pocket_pads`), the air above a low first span too (a paw on the bed under a leg
        starting within `gap`: the pad fills up to the leg, so the walls reach it)."""
        if gap <= 0:
            return self
        _, top = self.bridged(gap)
        return HeightField(self.x0, self.y0, self.step, np.where(self.z1 <= gap, 0.0, self.z1),
                           np.where(self.z1 <= gap, top, self.z2), self.starts, self.ends)

    def xy(self) -> tuple[np.ndarray, np.ndarray]:
        ny, nx = self.z1.shape
        return self.x0 + np.arange(nx) * self.step, self.y0 + np.arange(ny) * self.step

    def window(self, x: float, y: float, radius: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(distance to (x, y), z1, z2) of the cells within `radius` (cells off the grid count as empty)."""
        n = int(np.ceil(radius / self.step)) + 1
        j0, i0 = int(round((x - self.x0) / self.step)), int(round((y - self.y0) / self.step))
        ii, jj = np.mgrid[i0 - n:i0 + n + 1, j0 - n:j0 + n + 1]
        d = np.hypot(self.x0 + jj * self.step - x, self.y0 + ii * self.step - y)
        ny, nx = self.z1.shape
        on = (ii >= 0) & (ii < ny) & (jj >= 0) & (jj < nx)
        z1 = np.full(ii.shape, np.inf)
        z2 = np.full(ii.shape, -np.inf)
        z1[on], z2[on] = self.z1[ii[on], jj[on]], self.z2[ii[on], jj[on]]
        keep = d <= radius
        return d[keep], z1[keep], z2[keep]


def height_field(meshes: list[trimesh.Trimesh], cells: int = GRID_CELLS, margin: float = 0.0) -> HeightField:
    """Rasterise the parts onto an XY grid and record the first solid span above each cell.

    Every triangle is tested against the cell centres inside its XY bounding
    box (pure numpy, so it runs the same natively and in the browser). A
    triangle seen from below (projected winding clockwise) is an entry, one
    seen from above an exit. Parts may overlap (an eye inside a head): the span
    ends where the running entry count first returns to zero. Cell centres are
    offset by irrational fractions of a cell so they do not land on mesh edges.
    """
    m = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
    assert isinstance(m, trimesh.Trimesh)
    lo, hi = m.bounds
    step = float(max(hi[0] - lo[0], hi[1] - lo[1])) / cells or 0.1
    pad = margin + 2 * step
    # Different offsets in x and y: equal ones would put cell centres on every x = y diagonal edge.
    xs = np.arange(lo[0] - pad, hi[0] + pad + step, step) + 0.1234567 * step
    ys = np.arange(lo[1] - pad, hi[1] + pad + step, step) + 0.3183099 * step
    cell, z, sign = _crossings(np.asarray(m.triangles, np.float64), xs, ys)
    z1, z2, starts, ends = _spans(cell, z, sign, len(xs) * len(ys))
    shape = (len(ys), len(xs))
    return HeightField(float(xs[0]), float(ys[0]), step, z1.reshape(shape), z2.reshape(shape),
                       starts.reshape((LATER_SPANS, *shape)), ends.reshape((LATER_SPANS, *shape)))


def _crossings(tri: np.ndarray, xs: np.ndarray, ys: np.ndarray,
               chunk: int = 4_000_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(cell index, z, +1 entry / −1 exit) of every triangle-over-cell-centre crossing."""
    step = xs[1] - xs[0] if len(xs) > 1 else 1.0
    nx, ny = len(xs), len(ys)
    gx = (tri[:, :, 0] - xs[0]) / step
    gy = (tri[:, :, 1] - ys[0]) / step
    # np.intp: repeat counts must be the platform index type (int32 under WebAssembly).
    j0 = np.clip(np.ceil(gx.min(axis=1)), 0, nx).astype(np.intp)
    j1 = np.clip(np.floor(gx.max(axis=1)), -1, nx - 1).astype(np.intp)
    i0 = np.clip(np.ceil(gy.min(axis=1)), 0, ny).astype(np.intp)
    i1 = np.clip(np.floor(gy.max(axis=1)), -1, ny - 1).astype(np.intp)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    area2 = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    w = np.maximum(j1 - j0 + 1, 0)
    h = np.maximum(i1 - i0 + 1, 0)
    count = w * h
    use = np.nonzero((count > 0) & (np.abs(area2) > 1e-14))[0]
    out_c, out_z, out_s = [], [], []
    # Process triangles in batches so the expanded (triangle, cell) list stays bounded.
    csum = np.cumsum(count[use])
    start = 0
    while start < len(use):
        stop = int(np.searchsorted(csum, (csum[start - 1] if start else 0) + chunk, side="right"))
        stop = max(stop, start + 1)
        t = use[start:stop]
        n = count[t]
        tid = np.repeat(t, n)
        k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        ii = i0[tid] + k // w[tid]
        jj = j0[tid] + k % w[tid]
        px, py = xs[jj], ys[ii]
        ax, ay, bx, by, cx, cy = a[tid, 0], a[tid, 1], b[tid, 0], b[tid, 1], c[tid, 0], c[tid, 1]
        d = area2[tid]
        l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / d
        l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / d
        l2 = 1.0 - l0 - l1
        inside = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
        tz = l0 * a[tid, 2] + l1 * b[tid, 2] + l2 * c[tid, 2]
        out_c.append((ii * nx + jj)[inside])
        out_z.append(tz[inside])
        out_s.append(np.where(d[inside] < 0, 1, -1))      # clockwise from above = facing down = entry
        start = stop
    if not out_c:
        return np.zeros(0, np.int64), np.zeros(0), np.zeros(0, np.int64)
    return np.concatenate(out_c), np.concatenate(out_z), np.concatenate(out_s)


def _spans(cell: np.ndarray, z: np.ndarray, sign: np.ndarray, n: int
           ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Per cell: z where material first starts, where that span ends (inf / −inf where none), and the starts and
    ends of the next LATER_SPANS spans above it ((LATER_SPANS, n), inf / −inf where there are fewer)."""
    z1 = np.full(n, np.inf)
    z2 = np.full(n, -np.inf)
    up_lo = np.full((LATER_SPANS, n), np.inf)
    up_hi = np.full((LATER_SPANS, n), -np.inf)
    if not len(cell):
        return z1, z2, up_lo, up_hi
    # Entries before exits at the same height: two parts sharing a face (a flat base under a figure's flat bottom)
    # cross at one z, and an exit first would close the span at once (0 mm of material).
    order = np.lexsort((-sign, z, cell))
    cell, z, sign = cell[order], z[order], sign[order]
    starts = np.r_[0, np.nonzero(np.diff(cell))[0] + 1]
    lengths = np.diff(np.r_[starts, len(cell)])
    cs = np.cumsum(sign)
    before = np.r_[0, cs[:-1]][starts]                       # running count before each cell's first hit
    depth = cs - np.repeat(before, lengths)
    idx = np.arange(len(cell))
    closed = np.where((depth <= 0) & (idx > np.repeat(starts, lengths)), idx, len(cell))
    first_close = np.minimum.reduceat(closed, starts)
    last = starts + lengths - 1
    end = np.where(first_close < len(cell), first_close, last)
    c0 = cell[starts]
    z1[c0] = z[starts]
    z2[c0] = np.where(end > starts, z[end], z[starts])
    # Later spans: the count rising from 0 opens one, falling back to 0 closes it (unclosed: the cell's last hit).
    prev = depth - sign
    prev[starts] = 0
    opens = np.nonzero((depth > 0) & (prev <= 0))[0]
    closes = np.nonzero((depth <= 0) & (prev > 0))[0]
    last_of = np.repeat(last, lengths)[opens]
    nxt = np.searchsorted(closes, opens)                     # the first close after each open
    shut = closes[np.minimum(nxt, len(closes) - 1)] if len(closes) else last_of
    shut = np.where((nxt < len(closes)) & (shut <= last_of), shut, last_of)
    oc = cell[opens]
    later = z[opens] > z2[oc] + 1e-9                         # above the first span
    opens, shut, oc = opens[later], shut[later], oc[later]
    if len(opens):
        group = np.r_[0, np.nonzero(np.diff(oc))[0] + 1]     # first open of each cell (oc is sorted)
        rank = np.arange(len(opens)) - np.repeat(group, np.diff(np.r_[group, len(oc)]))
        keep = rank < LATER_SPANS
        up_lo[rank[keep], oc[keep]] = z[opens[keep]]
        up_hi[rank[keep], oc[keep]] = z[shut[keep]]
    return z1, z2, up_lo, up_hi


def _disc_filter(a: np.ndarray, radius_px: float, kind: str, fill: float) -> np.ndarray:
    """Min or max of `a` over a disc of `radius_px` cells around every cell.

    Decomposed into one 1-D filter per row offset (van Herk, O(n) each), much
    faster than a 2-D footprint filter of this size. Cells off the grid take `fill`.
    """
    n = int(np.floor(radius_px))
    fn = ndimage.maximum_filter1d if kind == "max" else ndimage.minimum_filter1d
    pad = np.pad(a, n + 1, constant_values=fill)
    rows: dict[int, np.ndarray] = {}
    h, w = a.shape
    out = np.full(a.shape, -np.inf if kind == "max" else np.inf)
    for dy in range(-n, n + 1):
        half = int(np.floor(np.sqrt(max(radius_px * radius_px - dy * dy, 0.0))))
        if half not in rows:
            rows[half] = fn(pad, size=2 * half + 1, axis=1, mode="constant", cval=fill)
        r = rows[half][n + 1 + dy:n + 1 + dy + h, n + 1:n + 1 + w]
        out = np.maximum(out, r) if kind == "max" else np.minimum(out, r)
    return out


@dataclass
class PocketMap:
    """Where a pocket centre may go on a height field, and how it would sit there."""
    field: HeightField
    seat: np.ndarray       # pocket seat height per cell (inf where no material)
    valid: np.ndarray      # a pocket centred here satisfies every rule
    room: np.ndarray       # raised: every rule but `max_seat`; on the steel: same as valid
    depth: np.ndarray      # mm from the cell to the nearest invalid one
    show: np.ndarray       # mm of the magnet showing below the figure (highest underside over the pocket − seat)
    raised_low: float      # on the steel with no valid cell: lowest seat a raised pocket would need (inf: none)
    grip: np.ndarray       # mm of the pocket surrounded by wall


def _raised(z_hi: np.ndarray, walls: np.ndarray, cover: np.ndarray, spec: PocketSpec
            ) -> tuple[np.ndarray, np.ndarray]:
    """(seat, room) of raised pockets: the lowest seat that keeps `grip` mm walled, and where it fits."""
    seat = np.maximum(0.0, z_hi + spec.grip - spec.depth)
    top = seat + spec.depth
    eps = 1e-6
    return seat, np.isfinite(z_hi) & (walls >= top - eps) & (cover >= top + spec.ceiling - eps)


def _seen(f: HeightField, spec: PocketSpec) -> HeightField:
    """The underside a pocket meets: on the steel with pads, its small gaps filled."""
    return f.padded(spec.pad) if spec.flush else f


def pocket_map(f: HeightField, spec: PocketSpec) -> PocketMap:
    f = _seen(f, spec)
    r = spec.diameter / 2 / f.step
    rw = (spec.diameter / 2 + spec.wall) / f.step
    z_hi = _disc_filter(f.z1, rw, "max", np.inf)              # highest underside point under the walled disc
    z_in = _disc_filter(f.z1, r, "max", np.inf)               # ... under the pocket itself
    walls = _disc_filter(f.z2, rw, "min", -np.inf)            # walls reach the ceiling
    cover = _disc_filter(f.z2, r, "min", -np.inf)             # material over the ceiling
    eps = 1e-6
    seat, room = _raised(z_hi, walls, cover, spec)
    raised_low = np.inf
    if spec.flush:
        # On the steel: seat 0; at least MIN_CUT_GRIP mm of the pocket walled, walls and cover as usual.
        valid = (np.isfinite(z_hi) & (spec.depth - z_hi >= MIN_CUT_GRIP - eps)
                 & (walls >= spec.depth - eps) & (cover >= spec.depth + spec.ceiling - eps))
        if not valid.any() and room.any():
            raised_low = float(seat[room].min())
        seat = np.where(np.isfinite(z_hi), 0.0, np.inf)
        room = valid
    else:
        valid = room & (seat <= spec.max_seat + eps)
    fin = np.isfinite(z_hi)
    grip = np.zeros(z_hi.shape)
    grip[fin] = seat[fin] + spec.depth - z_hi[fin]
    show = np.clip(np.where(np.isfinite(z_in), z_in, 0.0) - np.where(np.isfinite(seat), seat, 0.0), 0.0, None)
    depth = ndimage.distance_transform_edt(valid) * f.step
    return PocketMap(f, seat, valid, room, depth, show, raised_low, grip)


# Where pocket centres may go on the steel: (centre x, centre y, inner r, outer r) in the figure frame. A solid disc
# has inner r 0 (a whole disc); a washer's hole makes it a ring.
Ring = tuple[float, float, float, float]


def ring_polygon(ring: Ring) -> Polygon:
    cx, cy, lo, hi = ring
    disc = Point(cx, cy).buffer(hi, quad_segs=32)
    return disc if lo <= 0 else disc.difference(Point(cx, cy).buffer(lo, quad_segs=32))


def auto_pockets(meshes: list[trimesh.Trimesh], spec: PocketSpec, ring: Ring | None = None,
                 count: int = 2) -> tuple[list[Pocket], list[Check]]:
    """Choose `count` pocket positions; with `ring`, all must lie on the steel (`Ring`)."""
    f = height_field(meshes, margin=spec.diameter / 2 + spec.wall)
    return choose_pockets(pocket_map(f, spec), spec, count, ring)


def _no_room(pm: PocketMap, spec: PocketSpec) -> Check:
    """Why no cell is valid: the largest circle inside material thick enough for pocket + ceiling."""
    f = pm.field
    if spec.flush and np.isfinite(pm.raised_low):
        # Rounded UP to 0.1 mm, like the raised message below.
        low = float(np.ceil(pm.raised_low * 10 - 1e-9) / 10)
        return Check("pockets:feet", "Underside", "fail",
                     f"Nowhere a pocket fits does the figure come within {spec.depth - MIN_CUT_GRIP:.1f} mm of "
                     f"the steel, so a magnet resting on the steel would not be held. "
                     f"Raised into the figure, the lowest pocket would open {low:.1f} mm above the steel.",
                     value=low)
    if pm.room.any():
        # Rounded UP to 0.1 mm, so a limit set to this value admits the lowest spot.
        low = float(np.ceil(pm.seat[pm.room].min() * 10 - 1e-9) / 10)
        return Check("pockets:feet", "Underside", "fail",
                     f"The underside is at least {low:.1f} mm above the steel everywhere a pocket would fit; "
                     f"a magnet that high holds little (limit {spec.max_seat:.1f} mm).", value=low)
    thick = np.isfinite(f.z1) & (f.z2 - f.z1 >= spec.depth + spec.ceiling)
    largest = float(ndimage.distance_transform_edt(thick).max() * f.step) if thick.any() else 0.0
    need = spec.diameter / 2 + spec.wall
    return Check("pockets:feet", "Underside", "fail",
                 f"No spot on the underside holds a Ø{spec.diameter:.2f} mm pocket with {spec.wall:.1f} mm walls "
                 f"and {spec.ceiling:.1f} mm ceiling (needs an inscribed circle of r {need:.2f} mm in material "
                 f"≥ {spec.depth + spec.ceiling:.1f} mm thick; the largest has r {largest:.2f} mm).",
                 value=round(largest, 2))


def choose_pockets(pm: PocketMap, spec: PocketSpec, count: int = 2, ring: Ring | None = None,
                   allow_fewer: bool = True) -> tuple[list[Pocket], list[Check]]:
    """Up to `count` (1–3) pocket positions from a pocket map.

    Score (mm): spread (1 pocket: closeness to the footprint centre; 2: their
    distance; 3: 2·sqrt(triangle area)) + capped, weighted extra wall of each −
    SEAT_PENALTY × seat height of each (see the constants). Pockets keep a wall between them. With
    `allow_fewer`, fewer pockets are returned (with a warning) when `count`
    do not fit.
    """
    count = max(1, min(3, int(count)))
    if not pm.valid.any():
        return [], [_no_room(pm, spec)]
    f = pm.field
    xs, ys = f.xy()
    cand = pm.valid.copy()
    if ring is not None:
        cx, cy, lo, hi = ring
        d = np.hypot(xs[None, :] - cx, ys[:, None] - cy)
        cand &= (d >= lo) & (d <= hi)
    if not cand.any():
        return [], [Check("pockets:feet", "Underside", "fail",
                          "The underside has room for pockets, but none of it lies over the steel "
                          "with the figure placed to fit the ball.")]
    full = np.argwhere(cand)
    all_pts = np.c_[xs[full[:, 1]], ys[full[:, 0]]]
    all_seat = pm.seat[full[:, 0], full[:, 1]]
    d_all = pm.depth[full[:, 0], full[:, 1]]
    all_show = pm.show[full[:, 0], full[:, 1]]
    # Capped, weighted extra wall − seat and showing-magnet penalties; + 1 % of the raw depth to break
    # ties toward the middle.
    all_base = (DEPTH_WEIGHT * np.minimum(d_all, DEPTH_CAP) + 0.01 * d_all - SEAT_PENALTY * all_seat
                - SHOW_PENALTY * all_show)
    mat = np.isfinite(f.z1)
    centre = np.array([xs[mat.any(axis=0)].mean(), ys[mat.any(axis=1)].mean()])
    d_min = spec.diameter + spec.wall

    def spread(q: np.ndarray) -> float:
        """Stability term of a set of pocket centres (rows of q), mm."""
        if len(q) == 1:
            return -0.3 * float(np.hypot(*(q[0] - centre)))
        if len(q) == 2:
            return float(np.hypot(*(q[0] - q[1])))
        e1, e2 = q[1] - q[0], q[2] - q[0]
        return 2 * float(np.sqrt(0.5 * abs(e1[0] * e2[1] - e1[1] * e2[0])))

    # Search on a thinned lattice (pairs/triples grow fast), then refine each pocket at full resolution.
    k = int(np.ceil(np.sqrt(len(full) / MAX_CANDIDATES[count])))
    sel = np.arange(len(full))
    if k > 1:
        thin = sel[(full[:, 0] % k == 0) & (full[:, 1] % k == 0)]
        # A patch of room narrower than the lattice (under one foot, a strip a pressed base left) can hold no
        # lattice cell: then 2 or 3 pockets "did not fit" and fewer were placed. Each patch keeps its best cell
        # (the largest patches first, at most MAX_CANDIDATES more).
        labels, _ = ndimage.label(cand)
        lab = labels[full[:, 0], full[:, 1]]
        missing = np.setdiff1d(np.unique(lab), np.unique(lab[thin]))
        if len(missing):
            order = np.lexsort((-all_base, lab))
            first = np.unique(lab[order], return_index=True)[1]
            best = order[first]                                  # best cell of each patch, by label
            best = best[np.isin(lab[best], missing)]
            size = np.bincount(lab)[lab[best]]
            best = best[np.argsort(-size, kind="stable")][:MAX_CANDIDATES[count]]
            thin = np.union1d(thin, best)
        sel = thin if len(thin) >= count else sel
    pts, base = all_pts[sel], all_base[sel]
    dist = np.hypot(pts[:, None, 0] - pts[None, :, 0], pts[:, None, 1] - pts[None, :, 1])
    ok = dist >= d_min

    def pick(c: int) -> list[int] | None:
        """Indices into the thinned set."""
        if c == 1:
            return [int(np.argmax(base - 0.3 * np.hypot(*(pts - centre).T)))]
        if c == 2:
            score = np.where(ok, dist + base[:, None] + base[None, :], -np.inf)
            a, b = np.unravel_index(int(np.argmax(score)), score.shape)
            return [int(a), int(b)] if np.isfinite(score[a, b]) else None
        best: list[int] | None = None
        best_s = -np.inf
        for i in range(len(pts)):
            e = pts - pts[i]
            area = 0.5 * np.abs(e[:, None, 0] * e[None, :, 1] - e[:, None, 1] * e[None, :, 0])
            good = ok[i][:, None] & ok[i][None, :] & ok
            score = np.where(good, 2 * np.sqrt(area) + base[i] + base[:, None] + base[None, :], -np.inf)
            j, kk = np.unravel_index(int(np.argmax(score)), score.shape)
            if score[j, kk] > best_s:
                best, best_s = [i, int(j), int(kk)], float(score[j, kk])
        return best

    def refine(idx: list[int]) -> list[int]:
        """Move each pocket to the best full-resolution cell within ~1.5 lattice steps (others fixed)."""
        idx = list(idx)
        reach = 1.5 * k * f.step
        for n in range(len(idx)):
            near = np.nonzero(np.hypot(*(all_pts - all_pts[idx[n]]).T) <= reach)[0]
            others = [all_pts[m] for o, m in enumerate(idx) if o != n]
            best_m, best_s = idx[n], -np.inf
            for m in near.tolist():
                if any(np.hypot(*(all_pts[m] - q)) < d_min for q in others):
                    continue
                q = np.array([all_pts[m] if o == n else all_pts[mm] for o, mm in enumerate(idx)])
                sc = spread(q) + float(sum(all_base[mm] for mm in idx if mm != idx[n]) + all_base[m])
                if sc > best_s:
                    best_m, best_s = m, sc
            idx[n] = best_m
        return idx

    for c in (range(count, 0, -1) if allow_fewer else [count]):
        chosen = pick(c)
        if chosen is None:
            continue
        idx = refine([int(sel[i]) for i in chosen]) if k > 1 else [int(sel[i]) for i in chosen]
        pockets = [Pocket(float(all_pts[i, 0]), float(all_pts[i, 1]), float(all_seat[i])) for i in idx]
        if c < count:
            return pockets, [Check("pockets:feet", "Underside", "warn",
                                   f"Only room for {c} of {count} pockets (each needs a {spec.wall:.1f} mm wall "
                                   f"to the next); placed {c}.")]
        gaps = [float(np.hypot(*(all_pts[a] - all_pts[b]))) for n, a in enumerate(idx) for b in idx[n + 1:]]
        msg = ("One pocket." if c == 1 else
               f"{c} pockets, {min(gaps):.1f} mm apart (centre to centre{', closest pair' if c == 3 else ''}).")
        return pockets, [Check("pockets:feet", "Underside", "pass", msg)]
    return [], [Check("pockets:feet", "Underside", "fail", f"Room for fewer than {count} pockets.")]


def seat_of(f: HeightField, x: float, y: float, spec: PocketSpec) -> float:
    """Seat of a pocket at (x, y): 0 on the steel, else the lowest that keeps `grip` mm of it walled
    (≥ 0; inf without material)."""
    _, z1, _ = _seen(f, spec).window(x, y, spec.diameter / 2 + spec.wall)
    z1 = z1[np.isfinite(z1)]
    if not len(z1):
        return float("inf")
    return 0.0 if spec.flush else float(max(0.0, z1.max() + spec.grip - spec.depth))


def seat_pockets(f: HeightField, pockets: list[Pocket], spec: PocketSpec) -> list[Pocket]:
    """The same XY positions with their seat heights."""
    return [Pocket(p.x, p.y, seat_of(f, p.x, p.y, spec)) for p in pockets]


def validate_pockets(source: HeightField | list[trimesh.Trimesh], pockets: list[Pocket],
                     spec: PocketSpec) -> list[Check]:
    """Measured wall, ceiling and seat of each pocket, plus the spacing between them."""
    f = source if isinstance(source, HeightField) else height_field(source, margin=spec.diameter / 2 + spec.wall)
    f = _seen(f, spec)
    r = spec.diameter / 2
    checks = []
    for i, p in enumerate(pockets):
        seat = seat_of(f, p.x, p.y, spec)
        top = seat + spec.depth
        search = r + spec.wall + 1.0
        d, z1, z2 = f.window(p.x, p.y, search)
        # Walled height of the pocket: from the highest underside point over the walled disc to the ceiling.
        walled = (d <= r + spec.wall) & np.isfinite(z1)
        grip = float(top - z1[walled].max()) if walled.any() else 0.0
        # Raised pockets meet `grip` by construction; on the steel a hand-placed one may fall short, and its
        # wall is then measured at the height it has (at least MIN_CUT_GRIP).
        need = spec.grip if grip >= spec.grip - 1e-6 else max(grip, MIN_CUT_GRIP)
        bad = ~np.isfinite(z1) | (z1 > top - need + 1e-6) | (z2 < top - 1e-6)
        wall = float((d[bad].min() if bad.any() else search) - r)
        inner = d <= r
        solid = inner & np.isfinite(z1)
        covered = float(np.mean(solid[inner] & (z2[inner] >= top + spec.ceiling - 1e-6))) if inner.any() else 0.0
        ok_ceil = covered > 0.999
        status: Status
        if wall < MIN_CUT_WALL or not ok_ceil or not np.isfinite(seat) or grip < MIN_CUT_GRIP - 1e-6:
            status = "fail"            # breaks through the side or the top, or holds nothing: not cut
        elif wall < spec.wall - f.step / 2 or seat > LOW_SEAT or grip < spec.grip - 1e-6:
            status = "warn"            # cut, but the wall is thin, the magnet sits high or is barely held
        else:
            status = "pass"
        if not np.isfinite(seat) or (wall + r <= 0 and np.isfinite(z1[inner]).sum() == 0):
            msg = "Pocket centre is not under the figure."
        elif grip < MIN_CUT_GRIP - 1e-6:
            msg = (f"The figure is {z1[walled].max():.1f} mm above the steel here: a magnet resting on the "
                   f"steel would reach only {max(grip, 0.0):.1f} mm into it (needs {MIN_CUT_GRIP:.1f}). "
                   "Move it, or choose the raised seat.")
        else:
            msg = (f"Breaks through the side by {-wall:.2f} mm, " if wall < 0 else f"Wall {wall:.2f} mm (min {spec.wall:.1f}), ")
            msg = (msg +
                   f"ceiling {'covered' if ok_ceil else f'only {covered:.0%} covered'}. ")
            msg += ("Sits on the steel." if seat < 0.05 else
                    f"Opening {seat:.1f} mm above the steel" +
                    (" (too far to hold much)." if seat > spec.max_seat else
                     " (weaker hold)." if seat > LOW_SEAT else "."))
            proud = float(z1[solid].max() - seat) if solid.any() else 0.0
            # The magnet always rests on the steel (or its raised seat); what can be missing is wall round its
            # lower side, where the figure's underside lies above the steel and nothing fills the gap.
            rise = float(z1[walled].max() - seat) if walled.any() else 0.0
            where = "the steel" if spec.flush else "the pocket's opening"
            fix = (" Raise “Fill gaps up to” to at least that to wall it in." if spec.flush and rise <= 10 else "")
            if grip < spec.grip - 1e-6:
                msg += (f" The figure's underside is up to {rise:.1f} mm above {where} round it, so only "
                        f"{max(grip, 0.0):.1f} mm of the magnet is walled (grip {spec.grip:.1f} mm): glue it in."
                        + fix)
            elif proud > 0.05:
                msg += (f" The figure's underside is up to {proud:.1f} mm above {where} here, so the magnet's "
                        f"lower side shows by that much (it still rests on the steel)." + fix)
        if status == "fail":
            msg += " Not cut."
        checks.append(Check(f"pocket:{i + 1}", f"Pocket {i + 1}", status, msg, round(wall, 2),
                            [[p.x, p.y, seat if np.isfinite(seat) else 0.0]]))
    for a in range(len(pockets)):
        for b in range(a + 1, len(pockets)):
            gap = float(np.hypot(pockets[a].x - pockets[b].x, pockets[a].y - pockets[b].y)) - spec.diameter
            if gap < spec.wall:
                checks.append(Check("pocket:gap", "Pocket spacing", "fail",
                                    f"Pockets {a + 1} and {b + 1} are {gap:.2f} mm apart "
                                    f"(need ≥ {spec.wall:.1f} mm wall between)."))
    return checks


def pocket_solid(pockets: list[Pocket], spec: PocketSpec) -> mf.Manifold:
    """Cutting tool: cylinders from below the bed up to each pocket's ceiling."""
    r = spec.diameter / 2
    tool = None
    for p in pockets:
        c = mf.Manifold.cylinder(p.z + spec.depth + 1.0, r, r, SEGMENTS).translate((p.x, p.y, -1.0))
        tool = c if tool is None else tool + c
    assert tool is not None
    return tool


# Pocket cuts by (part geometry, pockets): a colour edit re-analyses the same shapes.
_CUTS: dict[tuple[bytes, str], tuple[np.ndarray, np.ndarray, float] | None] = {}
CUT_CACHE = 4


def _cut(part: Part, pockets: list[Pocket], spec: PocketSpec) -> tuple[np.ndarray, np.ndarray, float] | None:
    """(vertices, faces, mm³ removed) of the part minus the pockets, or None when they miss it.
    Raises RuntimeError when the part is not a closed solid."""
    key = (digest(part.vertices, part.faces), repr((pockets, spec)))
    if key in _CUTS:
        return _CUTS[key]
    mesh = part.mesh()
    mesh.merge_vertices()      # STL soups and some 3MF writers duplicate shared vertices
    body = to_manifold(mesh)
    cut = body - pocket_solid(pockets, spec)
    out: tuple[np.ndarray, np.ndarray, float] | None = None
    if abs(cut.volume() - body.volume()) >= 1e-6:
        m = from_manifold(cut)
        # Welded where surfaces touch (a pocket's rim on a pressed base): separate them again (repair.py).
        v, f = repaired(np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64))
        out = (v, f, body.volume() - cut.volume())
    while len(_CUTS) >= CUT_CACHE:
        _CUTS.pop(next(iter(_CUTS)))
    _CUTS[key] = out
    return out


# The cut parts with their paint carried over (`remesh_part`, ~0.3 s for 300k triangles), by the same key as
# `_CUTS`, kept with the source part's name, filament and paint: the quick and the full analysis cut the same
# parts, and a later analysis of an unchanged figure (a magnet setting undone) does too.
_REMESHED: dict[tuple[bytes, str], tuple[tuple[str, int, str, dict[int, Any]], Part]] = {}


def _remeshed(part: Part, pockets: list[Pocket], spec: PocketSpec, v: np.ndarray, f: np.ndarray) -> Part:
    """`remesh_part` of the cut mesh (v, f), reused when the same part with the same paint was cut the same way."""
    key = (digest(part.vertices, part.faces), repr((pockets, spec)))
    src = (part.name, part.extruder, part.subtype, part.tri_extra)
    hit = _REMESHED.get(key)
    if hit is not None and hit[0][:3] == src[:3] and hit[0][3] == src[3]:
        return hit[1]
    out = remesh_part(part, trimesh.Trimesh(v, f, process=False))
    while len(_REMESHED) >= CUT_CACHE:
        _REMESHED.pop(next(iter(_REMESHED)))
    _REMESHED[key] = (src, out)
    return out


def _cuts_part(part: Part, tb: np.ndarray) -> bool:
    """Whether a part is one `cut_pockets` cuts (a solid part reaching the pockets' bounding box `tb`)."""
    lo, hi = part.vertices.min(axis=0), part.vertices.max(axis=0)
    return part.subtype == "normal_part" and not (np.any(hi < tb[0]) or np.any(lo > tb[1]))


def pockets_cut_cached(parts: list[Part], pockets: list[Pocket], spec: PocketSpec) -> bool:
    """Whether `cut_pockets` would only read its caches (every part it cuts was cut the same way already)."""
    if not pockets:
        return True
    tb = np.asarray(pocket_solid(pockets, spec).bounding_box()).reshape(2, 3)
    return all((digest(p.vertices, p.faces), repr((pockets, spec))) in _CUTS for p in parts if _cuts_part(p, tb))


def cut_pockets(parts: list[Part], pockets: list[Pocket], spec: PocketSpec) -> tuple[list[Part], list[Check]]:
    """Subtract the pockets from every part they touch; returns new parts + per-part results."""
    if not pockets:
        return parts, []
    tool = pocket_solid(pockets, spec)
    tb = np.asarray(tool.bounding_box()).reshape(2, 3)
    out, checks = [], []
    for part in parts:
        if not _cuts_part(part, tb):
            out.append(part)
            continue
        try:
            cut = _cut(part, pockets, spec)
        except RuntimeError as exc:
            checks.append(Check(f"cut:{part.name}", f"Cut {part.name}", "fail",
                                f"Cannot cut pockets: part is not a closed solid ({exc}). Repair it first."))
            out.append(part)
            continue
        if cut is None:
            out.append(part)
            continue
        v, f, removed = cut
        out.append(_remeshed(part, pockets, spec, v, f))
        checks.append(Check(f"cut:{part.name}", f"Cut {part.name}", "pass",
                            f"Removed {removed:.1f} mm³ for {len(pockets)} pocket(s).", round(removed, 2)))
    return out, checks


def required_steel(pockets: list[Pocket], spec: PocketSpec) -> tuple[float, float]:
    """(min OD, max hole) for every pocket to lie fully on steel centred on the pockets' centroid (a solid disc:
    only the OD matters)."""
    if len(pockets) < 2:
        return spec.diameter, 0.0
    xy = np.array([[p.x, p.y] for p in pockets])
    r = np.hypot(*(xy - xy.mean(axis=0)).T)
    return float(2 * r.max() + spec.diameter), float(max(0.0, 2 * (r.min() - spec.diameter / 2)))


