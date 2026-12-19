"""How a figure lies on the bed for printing (not how it stands in the ball): turned so it prints fastest.

A painted figure printed upright often has every colour in every layer (a Cyndaquil's flame runs down its whole back:
115 of 135 layers held 3+ colours, 186 filament changes). Turned, its colours can lie in bands up the print instead:
the joined two-piece Cyndaquil sliced by Bambu took 6 h 34 upright, 5 h 58 on its side and 4 h 23 lying on its
belly (2026-12-18). The fit, the pockets and the paint are unchanged: only the print file's placement turns.

A turn is (rx, ry, rz) in degrees: about the figure's X axis (left-right: + tips the front down, the back up), then
about Y, then about the bed's vertical (rz spins the print on the plate; it changes no layer). Stored turns of two
angles are (rx, ry, 0).

The time of a pose (`PoseEstimate`) counts what toolchange.py's model plans for the layers it prints (filament changes,
nozzle switches, and the track-switch reloads of the spools as loaded), the prime tower's height, the model's volume
and its supports, weighted by a regression on Bambu slices of three prints (`scripts/pose_refit.py`; see the
constants below and NOTES).

`PoseModel` holds one figure's colour soup and answers estimates for any turn, exact or from a thinned soup (`quick`,
for live dragging); `search` walks the sphere of "up" directions (Fibonacci points, then local refinement) as a
generator so callers can stop between steps; `choose` is the automatic pose: the fastest turn needing no more support
than upright, when it saves `MIN_GAIN`.
"""
from __future__ import annotations

import itertools
import math
import time
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field

import numpy as np

from . import toolchange as tc
from .model3mf import Part
from .seqprint import cell_size as pillar_cell

Turn = tuple[float, float, float]

# --- time model (seconds), fitted on Bambu slices: scripts/pose_calibrate.py, scripts/pose_refit.py ------------
# Whole-print time (Bambu Studio's estimate, supports and track-switch reloads aside) as a regression on the pose's
# features, fitted 2026-12-18 on 22 X2D slices at 0.20 mm (`scripts/pose_refit.py`, relative errors): the joined
# Cyndaquil (5 poses, supports off and on), the Charmander (4-5 poses, off and on), and the Cyndaquil apart (all on
# one plate, body alone, flame alone). Worst row 14 % (rms 18 min); the previous single LAYER_S 35 s read the
# flame alone 90 % long (66 min against 35: few layers change colour, so its layers are quick). These are fitted
# weights, not each step's own cost: the colour card keeps toolchange.py's CHANGE_S / SWITCH_S (Squirtle fit).
LAYER_S = 0.0               # per layer (absorbed by the volume and tower terms on these figures)
TOWER_S = 5.5               # per layer the prime tower rises through (`tower_layers`)
VOLUME_S_PER_MM3 = 0.304    # per mm³ of the print (walls and infill)
CHANGE_S = 99.3             # per filament change on a nozzle (flush into the tower included)
SWITCH_S = 46.7             # per nozzle switch
# Support printing per mm² of surface over the support angle (the area Bambu must hold up). Fitted 2026-12-18 on
# 11 slices with supports on vs off (Cyndaquil x5, Charmander x4, a cap-on-stem mushroom x2; supports added 1-15
# min): 1.2 s/mm², rms 87 s. Column volume (area x height) fitted worse (0.066 s/mm³, rms 152 s): Bambu's tree
# supports cost about the same per supported area whatever the drop.
SUPPORT_S_PER_MM2 = 1.2

# --- search --------------------------------------------------------------------------------------------------
AUTO_DIRECTIONS = 48         # "up" directions scored by the automatic pose (inside every analysis)
SEARCH_DIRECTIONS = 162      # ... by the "Fastest" search the user asks for
REFINE = (10.0, 5.0)         # local refinement steps (degrees) round the best directions
N_REFINE = 6                 # directions refined
SHORTLIST = 5                # distinct poses the search offers
SEPARATION = 25.0            # degrees between two poses of the shortlist
STEP_SECONDS = 0.15          # `search` yields after about this much work
# Auto turns the figure only when that saves at least this share of the upright time.
MIN_GAIN = 0.1
# A turn needing this much more surface over the support angle than upright (share, plus mm²) is tagged
# `more_support`: automatic never takes it, the search shows it with a note.
SUPPORT_SLACK = (1.05, 5.0)
MIN_BED_MM2 = 4.0            # a pose standing on less than this needs supports to stay put
# Faces within this of the bed rest on it and need no support.
ON_BED = 0.3
DEFAULT_SUPPORT_ANGLE = 30.0       # Bambu's support_threshold_angle when the settings have none
# Heights between separate shells closer than this are no gap (a layer's slice plane cannot fall into it). Bambu
# refuses a file with an empty layer ("Object can't be printed for empty layer": boxes stacked 0.22 mm apart).
GAP_STEP = 0.02
TOUCH = 0.05                       # mm: shells whose boxes come this close hold each other (`_pieces`)
# The thinned soup of quick estimates: about this many triangles in all, never fewer than COARSE_MIN of a filament
# (a filament with fewer keeps all of its own). A filament's layers are the union of its triangles' heights; a
# thinned patch still crosses each layer many times, and exact estimates re-score what the search keeps.
COARSE_MAX = 60000
SPLITS_KEPT = 4            # nozzle splits quick estimates try (`PoseModel._plan`)
DISCOVER_EVERY = 6         # ... and every this many quick estimates, all splits (finding new winners)
COARSE_MIN = 3000


# ------------------------------------------------------------------------------------------------ turns


def normal_turn(values: Sequence[float]) -> Turn:
    """(rx, ry, rz) from 2 or 3 finite angles in degrees, each wrapped into (-180, 180] and rounded to 0.1."""
    if len(values) not in (2, 3):
        raise ValueError("a turn is [rx, ry] or [rx, ry, rz] in degrees")
    out = []
    for v in values:
        a = float(v)
        if not math.isfinite(a):
            raise ValueError("turn angles must be finite numbers")
        a = round(-((-round(a, 1) + 180.0) % 360.0 - 180.0), 1)   # (-180, 180], rounded before the wrap
        out.append(0.0 if a == 0 else a)                       # no -0.0
    if len(out) == 2:
        out.append(0.0)
    return out[0], out[1], out[2]


def rotation(turn: Sequence[float]) -> np.ndarray:
    """3x3 matrix of a turn: about X by rx, then about Y by ry, then about Z by rz (degrees); points move as R @ p.
    Two angles mean rz = 0."""
    a, b = np.radians(turn[0]), np.radians(turn[1])
    c = np.radians(turn[2]) if len(turn) > 2 else 0.0
    rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    ry = np.array([[np.cos(b), 0, np.sin(b)], [0, 1, 0], [-np.sin(b), 0, np.cos(b)]])
    rz = np.array([[np.cos(c), -np.sin(c), 0], [np.sin(c), np.cos(c), 0], [0, 0, 1]])
    return rz @ ry @ rx


def up_of(turn: Sequence[float]) -> np.ndarray:
    """The figure-frame unit vector that points up on the bed after `turn` (rz does not move it)."""
    return rotation(turn)[2]


def turn_for_up(up: Sequence[float] | np.ndarray, rz: float = 0.0) -> Turn:
    """A turn whose `up_of` is the unit vector `up` (figure frame): ry = -asin(x), rx = atan2(y, z)."""
    u = np.asarray(up, np.float64)
    u = u / max(float(np.linalg.norm(u)), 1e-12)
    ry = -math.degrees(math.asin(max(-1.0, min(1.0, float(u[0])))))
    rx = 0.0 if abs(float(u[0])) > 0.9999 else math.degrees(math.atan2(float(u[1]), float(u[2])))
    return normal_turn((rx, ry, rz))


def angle_between(a: np.ndarray, b: np.ndarray) -> float:
    """Degrees between two unit vectors."""
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(a, b))))))


def angle_between_turns(a: Sequence[float], b: Sequence[float]) -> float:
    """Degrees between the up directions of two turns (0: the same layers; rz is ignored)."""
    return angle_between(up_of(a), up_of(b))


def pose_name(turn: Sequence[float]) -> str:
    """How a turn reads ("upright", "on its front", "tipped forward 60°, leaning left 30°"); the UI's `poseText`."""
    # Whole degrees: a found pose (59.8, -0.9) reads "tipped forward 60°, leaning right 1°".
    rx, ry = round(turn[0]), round(turn[1])
    rz = round(turn[2]) if len(turn) > 2 else 0
    parts = []
    if rx:
        parts.append(("on its front" if rx > 0 else "on its back") if abs(rx) == 90
                     else ("upside down" if abs(rx) == 180 else f"tipped {'forward' if rx > 0 else 'back'} {abs(rx):g}°"))
    if ry:
        parts.append(f"on its {'left' if ry > 0 else 'right'} side" if abs(ry) == 90
                     else f"leaning {'left' if ry > 0 else 'right'} {abs(ry):g}°")
    if rz:
        parts.append(f"spun {rz:g}°")
    return ", ".join(parts) if parts else "upright"


def turned(parts: list[Part], turn: Sequence[float]) -> list[Part]:
    """`parts` turned and set back on the bed (lowest point at z = 0), XY about the same origin."""
    if not any(turn):
        return parts
    m = np.eye(4)
    m[:3, :3] = rotation(turn)
    out = [p.transformed(m) for p in parts]
    bottom = min((float(p.vertices[:, 2].min()) for p in out if len(p.vertices)), default=0.0)
    for p in out:
        p.vertices[:, 2] -= bottom
    return out


def directions(n: int) -> np.ndarray:
    """`n` unit vectors spread evenly over the sphere (Fibonacci lattice) plus the six axis directions."""
    k = np.arange(n) + 0.5
    z = 1 - 2 * k / n
    r = np.sqrt(np.maximum(0.0, 1 - z * z))
    phi = k * math.pi * (3 - math.sqrt(5))
    pts = np.column_stack([r * np.cos(phi), r * np.sin(phi), z])
    axes = np.array([[0, 0, 1], [0, 0, -1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]], np.float64)
    return np.vstack([axes, pts])


def neighbours(up: np.ndarray, step: float) -> list[np.ndarray]:
    """Six directions `step` degrees from `up`, evenly round it."""
    helper = np.array([1.0, 0, 0]) if abs(up[0]) < 0.9 else np.array([0, 1.0, 0])
    a = np.cross(up, helper)
    a /= np.linalg.norm(a)
    b = np.cross(up, a)
    s, c = math.sin(math.radians(step)), math.cos(math.radians(step))
    out = []
    for k in range(6):
        t = math.radians(60 * k)
        v = up * c + (a * math.cos(t) + b * math.sin(t)) * s
        out.append(v / np.linalg.norm(v))
    return out


# ------------------------------------------------------------------------------------------------ pieces


def _shells(parts: list[Part]) -> list[np.ndarray]:
    """The vertices (float32) of each connected surface of the printed parts."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    shells: list[np.ndarray] = []
    for p in parts:
        if p.subtype != "normal_part" or len(p.faces) == 0:
            continue
        f = np.asarray(p.faces)
        n = len(p.vertices)
        a = np.concatenate([f[:, 0], f[:, 1], f[:, 2]])
        b = np.concatenate([f[:, 1], f[:, 2], f[:, 0]])
        k, label = connected_components(coo_matrix((np.ones(len(a), np.int8), (a, b)), shape=(n, n)), directed=False)
        used = np.zeros(n, bool)
        used[f.ravel()] = True
        v = np.asarray(p.vertices, np.float32)
        shells += [v[m] for m in ((label == i) & used for i in range(k)) if m.any()]
    return shells


def _pieces(parts: list[Part], shells: list[np.ndarray] | None = None) -> list[np.ndarray]:
    """The vertices of each separate piece of `parts`, for the on-the-bed test of a turn. Connected surfaces whose
    boxes overlap or touch count as one piece: a flame seated in a body's socket, eyes set into a head, are held by
    what they sit in, not floating."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    shells = _shells(parts) if shells is None else shells
    if len(shells) < 2:
        return shells
    lo = np.array([s.min(axis=0) for s in shells]) - TOUCH
    hi = np.array([s.max(axis=0) for s in shells]) + TOUCH
    touch = np.all((lo[:, None] <= hi[None]) & (lo[None] <= hi[:, None]), axis=2)
    k, label = connected_components(coo_matrix(touch.astype(np.int8)), directed=False)
    return [np.concatenate([s for s, g in zip(shells, label) if g == i]) for i in range(k)]


def _hull(points: np.ndarray) -> np.ndarray:
    """The convex hull's vertices of `points` (all of them when the hull is degenerate): their extremes along any
    direction are the points' extremes, at a fraction of the cost."""
    if len(points) < 5:
        return points
    try:
        from scipy.spatial import ConvexHull
        return points[ConvexHull(points.astype(np.float64)).vertices]
    except Exception:               # QhullError (flat or degenerate): every point, still exact
        return points


# ------------------------------------------------------------------------------------------------ estimates


@dataclass
class PoseEstimate:
    """The predicted print time of one pose and what it is made of (seconds; `seconds` is their sum)."""
    turn: Turn
    seconds: float
    model_s: float                   # layers x LAYER_S + volume x VOLUME_S_PER_MM3
    tower_s: float                   # prime-tower layers x TOWER_S
    change_s: float                  # filament changes x CHANGE_S (load, unload, flush, tower share)
    switch_s: float                  # nozzle switches x SWITCH_S
    reload_s: float                  # track-switch reloads x RELOAD_S for the spools as loaded (Bambu leaves them out)
    support_s: float                 # area needing support x SUPPORT_S_PER_MM2 (0 with supports off)
    changes: int
    switches: int
    reloads: int
    layers: int
    tower_layers: int                # layers up to the last that changes filament (the prime tower's height)
    purge_g: float
    height_mm: float
    support_mm2: float               # surface steeper than the support angle, off the bed
    support_mm3: float               # that surface's columns down to the bed (an upper bound)
    bed_mm2: float                   # surface resting on the bed
    floating: int                    # separate pieces whose lowest point is off the bed
    gaps: bool                       # a height where nothing prints between shells: Bambu refuses the file
    nozzle_of: list[int]             # the nozzle split the estimate assumes (Bambu's auto split, as modelled)
    exact: bool                      # False: scored on the thinned soup (`quick`)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["turn"] = list(self.turn)
        for k in ("seconds", "model_s", "tower_s", "change_s", "switch_s", "reload_s", "support_s"):
            d[k] = round(d[k])
        for k in ("purge_g", "height_mm", "support_mm2", "support_mm3", "bed_mm2"):
            d[k] = round(d[k], 1)
        return d


_SERIALS = itertools.count(1)


PILLAR_WALLS_MM = 0.9      # two 0.45 mm walls round a sparse pillar cell (seqprint.PILLAR_SPARSE)
PILLAR_SPARSE_FILL = 0.15  # its infill


def pillar_mm3(use: np.ndarray, layer_height: float, cell: float | None = None) -> float:
    """The prime pillar of one piece printed by object (seqprint.py): a cell per filament it prints, up to its last
    layer that changes filament, sparse (two walls, 15 % infill) except a solid layer where a change primes on it."""
    layers = tc.layer_lists(use)
    used = int(use.any(axis=0).sum()) if use.size else 0
    if not used:
        return 0.0
    cell = pillar_cell(None, layer_height) if cell is None else cell
    inner = max(cell - 2 * PILLAR_WALLS_MM, 0.0) ** 2
    sparse = (cell * cell - inner) + PILLAR_SPARSE_FILL * inner          # mm² a sparse cell prints a layer
    rise = tower_layers(layers)
    # Changes onto a cell: each layer's filaments after its first, and its first when no filament carries over.
    primes = sum(max(len(cur) - 1, 0) + (0 if k and set(cur) & set(layers[k - 1]) else 1)
                 for k, cur in enumerate(layers[:rise]) if cur)
    return layer_height * (rise * used * sparse + primes * (cell * cell - sparse))


def tower_layers(layers: list[tuple[int, ...]]) -> int:
    """How many layers the prime tower rises through: up to the last layer that prints two filaments or another
    filament than the layer below (Bambu builds the tower to its last tool change). 0 for one filament."""
    last = -1
    for k, fil in enumerate(layers):
        if len(fil) >= 2 or (k and fil and layers[k - 1] and fil != layers[k - 1]):
            last = k
    return last + 1


class PoseModel:
    """One figure's colour soup, ready to estimate any turn (exact, or quick on a thinned soup).

    `parts`: final-mm parts as they stand in the ball; `allowed`: nozzles a filament may use (`Params.nozzles`);
    `inlet_of`: the track-switch inlet of each filament's spool as loaded (None: no switch, or no spool), so reloads
    count; `supports`: whether the print has supports (their time counts only then). `fixed`: pieces printed on the
    same plate that the turn does not move (a figure printed apart on one plate: each moved piece stands on its peg),
    print mm on z = 0: their layers share the print's layer grid from the bed up, so their colours join every layer
    they reach whatever the turn. `sequential`: the plate prints by object (seqprint.py): the fixed pieces' layers
    follow the turned piece's instead of joining them, and each piece is primed on its own pillar (its time in place
    of the tower's: `pillar_mm3`); `towers` (spliced, splice.py): each piece round a prime tower of its own instead
    of a pillar."""

    def __init__(self, parts: list[Part], object_extruder: int, n_filaments: int, settings: dict,
                 allowed: list[set[int]] | None = None, inlet_of: list[int | None] | None = None,
                 supports: bool = True, fixed: list[Part] | None = None, sequential: bool = False,
                 towers: bool = False) -> None:
        corners, state = tc.colour_soup(parts, object_extruder)
        self.corners = corners.astype(np.float32)
        self.state = state
        edge = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        self.area = (np.linalg.norm(edge, axis=1) / 2).astype(np.float32)
        self.normal = (edge / np.maximum(2 * self.area, 1e-12)[:, None]).astype(np.float32)
        # Signed tetrahedra to the origin: the enclosed volume of closed shells (leaves tile their faces).
        self.volume = abs(float(np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum()) / 6)
        self.n = n_filaments
        self.lh = float(settings.get("layer_height", 0.2) or 0.2)
        self.first = float(settings.get("initial_layer_print_height", self.lh) or self.lh)
        self.flush = tc.flush_matrix(settings, n_filaments)
        self.cell = pillar_cell(settings, self.lh)         # a prime pillar's cell side (pieces printed by object)
        self.nozzles = tc.nozzle_count(settings)
        self.allowed = allowed
        self.inlet_of = inlet_of if inlet_of and any(i is not None for i in inlet_of) else None
        self.supports = supports
        angle = float(settings.get("support_threshold_angle", 0) or 0) or DEFAULT_SUPPORT_ANGLE
        self.support_angle = angle                  # degrees (the bed view tints faces past it)
        self.steep = float(np.cos(np.radians(angle)))
        shells = _shells(parts)
        self.shells = [_hull(s) for s in shells]                 # gaps: every connected surface on its own
        self.pieces = [_hull(p) for p in _pieces(parts, shells)]  # floating: pieces held by what they touch
        self.coarse, self.weight = self._thin()
        self.thinned = len(self.coarse) < len(self.state)
        # The thinned soup's own arrays (indexing them out on every quick estimate cost more than scoring it).
        self.q_corners, self.q_state = self.corners[self.coarse], self.state[self.coarse]
        self.q_area, self.q_normal = self.area[self.coarse], self.normal[self.coarse]
        # Nozzle splits that were best for some pose: a quick estimate tries only these (most recent first).
        self.splits: list[tuple[int, ...]] = []
        self.quick_plans = 0
        # How many distinct splits there are at all (mirror images aside): with fewer, quick plans are exhaustive.
        self.split_count = (math.prod(len(a) for a in allowed) if allowed
                            else 2 ** max(0, n_filaments - 1)) if self.nozzles >= 2 else 1
        self.seen: dict[tuple[tuple[float, float, float], bool], PoseEstimate] = {}
        self.colours = int(len(np.unique(self.state))) if len(self.state) else 0
        self.serial = next(_SERIALS)       # names this model to the page (a reply from another model: new shortlist)
        self.total_area = float(self.area.sum())
        self.sequential = sequential and bool(fixed)
        self.towers = self.sequential and towers      # spliced (splice.py): each piece round its own prime tower
        self._fixed(fixed or [], object_extruder)

    def _fixed(self, fixed: list[Part], object_extruder: int) -> None:
        """The pieces standing beside the turned one (`fixed`): their soup, volume, height, the area they need held
        up, and (per layer height, lazily: `fixed_use`) the filaments each layer of theirs prints."""
        self.f_lo = self.f_hi = np.zeros(0, np.float32)
        self.f_state = np.zeros(0, np.int64)
        self.f_top = self.f_support_mm2 = self.f_support_mm3 = 0.0
        self._f_use: dict[tuple[float, float], np.ndarray] = {}
        if not fixed:
            return
        corners, state = tc.colour_soup(fixed, object_extruder)
        z = corners[:, :, 2]
        self.f_lo, self.f_hi, self.f_state = z.min(axis=1), z.max(axis=1), state
        self.f_top = float(z.max()) if len(z) else 0.0
        edge = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        area = np.linalg.norm(edge, axis=1) / 2
        cos = edge[:, 2] / np.maximum(2 * area, 1e-12)
        mid = z.mean(axis=1)
        down = (cos < -self.steep) & (mid > ON_BED)
        self.f_support_mm2 = float(area[down].sum())
        self.f_support_mm3 = float((area[down] * -cos[down] * mid[down]).sum())
        self.volume += abs(float(np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum()) / 6)
        self.colours = int(len(np.unique(np.concatenate([self.state, state])))) if len(state) else self.colours

    def fixed_use(self, layer_height: float) -> np.ndarray | None:
        """(layers, filaments) bool: which filaments each layer of the fixed pieces prints; None without any."""
        if not len(self.f_state):
            return None
        key = (layer_height, self.first)
        if key not in self._f_use:
            self._f_use[key] = tc.layer_use_arrays(self.f_lo, self.f_hi, self.f_state, max(1, self.n), layer_height,
                                                   self.first)
        return self._f_use[key]

    def _with_fixed(self, use: np.ndarray, layer_height: float) -> np.ndarray:
        """`use` (the turned piece's layers from the bed up) with the fixed pieces' layers printed alongside, or by
        object (`sequential`) after them."""
        fu = self.fixed_use(layer_height)
        if fu is None:
            return use
        if self.sequential:
            tail = np.zeros((len(fu), use.shape[1]), bool)
            tail[:, :fu.shape[1]] = fu[:, :use.shape[1]]
            return np.vstack([use, tail])
        rows = max(len(use), len(fu))
        out = np.zeros((rows, use.shape[1]), bool)
        out[:len(use)] |= use
        out[:len(fu), :fu.shape[1]] |= fu[:, :use.shape[1]]
        return out

    def filament_area(self, f: int) -> float:
        """Surface (mm², print size) painted filament f (0-based): what a merge of f into another colour changes."""
        return float(self.area[self.state == f + 1].sum())      # states are 1-based

    def _thin(self) -> tuple[np.ndarray, np.ndarray]:
        """Indices of the quick estimates' triangles and each one's weight (triangles it stands for)."""
        total = len(self.state)
        if total <= COARSE_MAX:
            return np.arange(total), np.ones(total, np.float32)
        rng = np.random.default_rng(7)
        keep: list[np.ndarray] = []
        weight: list[np.ndarray] = []
        for f in np.unique(self.state):
            idx = np.flatnonzero(self.state == f)
            k = min(len(idx), max(COARSE_MIN, int(math.ceil(len(idx) * COARSE_MAX / total))))
            pick = np.sort(rng.choice(idx, size=k, replace=False)) if k < len(idx) else idx
            keep.append(pick)
            weight.append(np.full(len(pick), len(idx) / len(pick), np.float32))
        order = np.argsort(np.concatenate(keep))
        return np.concatenate(keep)[order], np.concatenate(weight)[order]

    def estimate(self, turn: Sequence[float], quick: bool = False) -> PoseEstimate:
        """The predicted time of `turn` (rz is ignored: it changes no layer). Cached per turn."""
        t = normal_turn(turn)
        key = ((t[0], t[1], 0.0), quick)
        # A quick ask takes an exact answer already known (the better one), else a cached quick one.
        hit = (self.seen.get(((t[0], t[1], 0.0), False)) if quick else None) or self.seen.get(key)
        if hit is not None:
            return PoseEstimate(**{**asdict(hit), "turn": t, "warnings": list(hit.warnings)})
        est = self._score(up_of(t).astype(np.float32), quick)
        est.turn = t
        if len(self.seen) > 4000:
            self.seen.clear()
        self.seen[key] = est
        return PoseEstimate(**{**asdict(est), "turn": t, "warnings": list(est.warnings)})

    def estimate_up(self, up: np.ndarray, quick: bool = False) -> PoseEstimate:
        """`estimate` for the turn that points the figure-frame direction `up` up."""
        return self.estimate(turn_for_up(up), quick)

    def estimate_at_layer(self, turn: Sequence[float], layer_height: float) -> PoseEstimate:
        """The exact estimate of `turn` printed at another layer height (first layer unchanged). Not cached."""
        t = normal_turn(turn)
        est = self._score(up_of(t).astype(np.float32), False, layer_height)
        est.turn = t
        return est

    def layer_use(self, turn: Sequence[float]) -> np.ndarray:
        """(layers, filaments) bool of `turn` on the full soup: which filaments each layer prints."""
        up = up_of(normal_turn(turn)).astype(np.float32)
        bottom = min(float((h @ up).min()) for h in self.shells) if self.shells else 0.0
        if not len(self.state):
            return np.zeros((1, max(1, self.n)), bool)
        z = (self.corners.reshape(-1, 3) @ up).reshape(-1, 3)
        return self._with_fixed(tc.layer_use_arrays(z.min(axis=1) - bottom, z.max(axis=1) - bottom, self.state,
                                                    max(1, self.n), self.lh, self.first), self.lh)

    def _plan(self, use: np.ndarray, layers: list[tuple[int, ...]], quick: bool) -> tc.Estimate:
        """The best nozzle split's estimate (Bambu's auto split as modelled by `tc.plan`). Quick estimates try only
        splits that were best for some pose before (a search's neighbouring poses share them); every
        DISCOVER_EVERY-th quick plan, and every exact one, runs the full `tc.plan` and adds its winner to that list."""
        self.quick_plans += quick
        if (quick and self.nozzles >= 2 and len(self.splits) >= min(SPLITS_KEPT, self.split_count)
                and self.quick_plans % DISCOVER_EVERY):
            best: tc.Estimate | None = None
            for split in self.splits:
                e = tc.simulate(use, list(split), self.flush, self.nozzles, layers)
                if best is None or (round(e.seconds, 3), round(e.purge_mm3, 3)) < (round(best.seconds, 3),
                                                                                     round(best.purge_mm3, 3)):
                    best = e
            assert best is not None
            return best
        best, _ = tc.plan(use, self.flush, n_nozzles=self.nozzles, allowed=self.allowed)
        split = tuple(best.nozzle_of)
        if split in self.splits:
            self.splits.remove(split)
        self.splits.insert(0, split)
        del self.splits[SPLITS_KEPT:]
        return best

    def time_of_use(self, use: np.ndarray) -> float:
        """Seconds of the colour part of an estimate (prime tower, filament changes, nozzle switches, reloads; Bambu's
        split, spools as loaded) for a layer use: a changed palette (`pipeline.pose_savings` merging two colours)."""
        best, _ = tc.plan(use, self.flush, n_nozzles=self.nozzles, allowed=self.allowed)
        layers = tc.layer_lists(use)
        if self.inlet_of is not None and self.nozzles >= 2:
            best = tc.simulate(use, best.nozzle_of, self.flush, self.nozzles, layers, self.inlet_of)
        return float(tower_layers(layers) * TOWER_S + best.changes * CHANGE_S + best.switches * SWITCH_S
                     + best.reloads * tc.RELOAD_S)

    def _score(self, up: np.ndarray, quick: bool, layer_height: float | None = None) -> PoseEstimate:
        lh = self.lh if layer_height is None else layer_height
        thin = quick and self.thinned
        if thin:
            corners, state, area, normal, w = self.q_corners, self.q_state, self.q_area, self.q_normal, self.weight
        else:
            corners, state, area, normal = self.corners, self.state, self.area, self.normal
            w = np.ones(len(state), np.float32)
        # The lowest and highest points of the whole print from the hulls (exact, whatever soup is scored).
        lows = np.array([float((h @ up).min()) for h in self.shells]) if self.shells else np.zeros(1)
        highs = np.array([float((h @ up).max()) for h in self.shells]) if self.shells else np.zeros(1)
        bottom, top = float(lows.min()), float(highs.max())
        if len(state):
            z = (corners.reshape(-1, 3) @ up).reshape(-1, 3)
            lo = np.minimum(np.minimum(z[:, 0], z[:, 1]), z[:, 2])       # 10x faster than z.min(axis=1)
            hi = np.maximum(np.maximum(z[:, 0], z[:, 1]), z[:, 2])
            use = tc.layer_use_arrays(lo - bottom, hi - bottom, state, max(1, self.n), lh, self.first)
            mid = (z[:, 0] + z[:, 1] + z[:, 2]) / 3 - bottom
        else:
            use = np.zeros((max(1, int(math.ceil((top - bottom) / lh))), max(1, self.n)), bool)
            mid = np.zeros(0, np.float32)
        own = use
        use = self._with_fixed(use, lh)
        layers = tc.layer_lists(use)
        best = self._plan(use, layers, quick)
        est = best
        if self.inlet_of is not None and self.nozzles >= 2:
            # Bambu's own split (modelled by `plan` without inlets) as the spools are loaded: its reloads.
            est = tc.simulate(use, best.nozzle_of, self.flush, self.nozzles, layers, self.inlet_of)
        cos = normal @ up
        down = (cos < -self.steep) & (mid > ON_BED)
        support_mm2 = float((area[down] * w[down]).sum()) + self.f_support_mm2
        support_mm3 = float((area[down] * -cos[down] * mid[down] * w[down]).sum()) + self.f_support_mm3
        flat = (cos < -0.95) & (mid <= ON_BED)
        bed_mm2 = float((area[flat] * w[flat]).sum())
        # Gaps: the union of the shells' height intervals must have no hole a slice plane could fall into.
        gaps = False
        reach = None
        for a, b in sorted(zip(lows, highs)):
            if reach is not None and a > reach + GAP_STEP:
                gaps = True
                break
            reach = b if reach is None else max(reach, b)
        floating = sum(1 for h in self.pieces if float((h @ up).min()) - bottom > ON_BED)
        n_layers = len(layers)
        tower = tower_layers(layers)
        model_s = n_layers * LAYER_S + self.volume * VOLUME_S_PER_MM3
        if self.sequential:
            # By object there is no tower: each piece primes on its pillar (seqprint.py), printed like the model.
            fu = self.fixed_use(lh)
            if self.towers:
                tower = tower_layers(tc.layer_lists(own)) + (tower_layers(tc.layer_lists(fu)) if fu is not None else 0)
                tower_s = tower * TOWER_S
            else:
                tower_s = (pillar_mm3(own, lh, self.cell) +
                           (pillar_mm3(fu, lh, self.cell) if fu is not None else 0.0)) * VOLUME_S_PER_MM3
        else:
            tower_s = tower * TOWER_S
        support_s = support_mm2 * SUPPORT_S_PER_MM2 if self.supports else 0.0
        change_s = est.changes * CHANGE_S
        switch_s = est.switches * SWITCH_S
        reload_s = est.reloads * tc.RELOAD_S
        warnings = []
        if gaps:
            warnings.append("leaves empty layers between separate pieces: Bambu refuses to slice it")
        if floating:
            warnings.append(f"{floating} piece{'s' if floating > 1 else ''} start{'' if floating > 1 else 's'} "
                            "above the bed: needs supports under it")
        if bed_mm2 < MIN_BED_MM2 and not self.supports:      # with supports, Bambu holds it up
            warnings.append(f"stands on only {bed_mm2:.1f} mm² of the bed: needs supports or a brim to stay put")
        return PoseEstimate(
            turn=(0.0, 0.0, 0.0), seconds=model_s + tower_s + change_s + switch_s + reload_s + support_s, model_s=model_s, tower_s=tower_s,
            change_s=change_s, switch_s=switch_s, reload_s=reload_s, support_s=support_s, changes=est.changes,
            switches=est.switches, reloads=est.reloads, layers=n_layers, tower_layers=tower, purge_g=tc.grams(est),
            height_mm=max(top - bottom, self.f_top), support_mm2=support_mm2, support_mm3=support_mm3, bed_mm2=bed_mm2,
            floating=floating, gaps=gaps, nozzle_of=list(est.nozzle_of), exact=not quick,
            warnings=warnings)


# ------------------------------------------------------------------------------------------------ search


@dataclass
class Candidate:
    """A pose the search found: its estimate and how it compares with upright."""
    estimate: PoseEstimate
    more_support: bool               # needs more support than upright (SUPPORT_SLACK)

    def to_dict(self) -> dict:
        return {**self.estimate.to_dict(), "more_support": self.more_support}


@dataclass
class SearchProgress:
    done: int
    total: int
    best: Candidate | None
    shortlist: list[Candidate] | None = None      # set on the last step
    calm: Candidate | None = None                 # last step: the fastest exact pose needing no more support

    def to_dict(self) -> dict:
        return {"done": self.done, "total": self.total, "finished": self.shortlist is not None,
                "best": self.best.to_dict() if self.best else None,
                "shortlist": [c.to_dict() for c in self.shortlist] if self.shortlist is not None else None}


def _allowed(model: PoseModel, est: PoseEstimate, upright: PoseEstimate) -> bool:
    """Never offered: empty layers, more floating pieces than upright, or no footing without supports."""
    if est.gaps or est.floating > upright.floating:
        return False
    return model.supports or est.bed_mm2 >= MIN_BED_MM2 or upright.bed_mm2 < MIN_BED_MM2


def _more_support(est: PoseEstimate, upright: PoseEstimate) -> bool:
    return est.support_mm2 > upright.support_mm2 * SUPPORT_SLACK[0] + SUPPORT_SLACK[1]


def _rank(c: Candidate) -> tuple[float, float, float]:
    """Fastest; within a minute, less support, then nearer upright."""
    e = c.estimate
    return (round(e.seconds / 60), e.support_mm2, abs(e.turn[0]) + abs(e.turn[1]))


@dataclass
class StepBudget:
    """How long each step of a running `search` works before yielding (seconds); the caller may change it between
    steps (`pipeline.pose_search_step(budget_ms=)`)."""
    seconds: float = STEP_SECONDS


def search(model: PoseModel, n_directions: int = SEARCH_DIRECTIONS, current: Sequence[float] | None = None,
           step_seconds: float | StepBudget = STEP_SECONDS) -> Iterator[SearchProgress]:
    """Score "up" directions over the whole sphere on the thinned soup, refine round the best, then re-score the
    best distinct poses exactly. Yields progress about every `step_seconds` (a `StepBudget` is read at every check);
    the last yield has `shortlist`: up to SHORTLIST poses at least SEPARATION apart, fastest first (upright among
    them when it is that fast)."""
    budget = step_seconds if isinstance(step_seconds, StepBudget) else StepBudget(step_seconds)
    upright = model.estimate((0.0, 0.0, 0.0))
    if model.colours < 2:
        # One colour: no changes to save; a turn moves only the tower-free layers and supports, which the model
        # barely prices (one-colour prints are absent from its fit): upright only, as `choose` does.
        c = Candidate(upright, False)
        yield SearchProgress(1, 1, c, [c], c)
        return
    ups = list(directions(n_directions))
    if current is not None:
        ups.append(up_of(current))
    total = len(ups) + N_REFINE * 6 * len(REFINE) + SHORTLIST * 3
    done = 0
    found: list[Candidate] = []
    best: Candidate | None = None
    clock = time.perf_counter()

    def add(est: PoseEstimate) -> None:
        nonlocal best
        if not _allowed(model, est, upright):
            return
        c = Candidate(est, _more_support(est, upright))
        found.append(c)
        if best is None or _rank(c) < _rank(best):
            best = c

    def tick() -> bool:
        nonlocal clock
        if time.perf_counter() - clock >= budget.seconds:
            clock = time.perf_counter()
            return True
        return False

    for u in ups:
        add(model.estimate_up(u, quick=True))
        done += 1
        if tick():
            yield SearchProgress(done, total, best)
    for step in REFINE:
        seeds = _distinct(sorted(found, key=_rank), N_REFINE, SEPARATION / 2)
        for c in seeds:
            for v in neighbours(up_of(c.estimate.turn), step):
                add(model.estimate_up(v, quick=True))
                done += 1
                if tick():
                    yield SearchProgress(done, total, best)
    # Exact re-score of the best distinct poses, and of the best ones needing no more support than upright (the
    # automatic pose comes from those: the fastest few can all need more), with upright as the reference.
    exact: list[Candidate] = [Candidate(upright, False)]
    ranked = sorted(found, key=_rank)
    pool = _distinct(ranked, SHORTLIST * 2, SEPARATION)
    pool += _distinct([c for c in ranked if not c.more_support], SHORTLIST, SEPARATION)
    scored: set[tuple[float, float]] = set()
    for c in pool:
        t = (c.estimate.turn[0], c.estimate.turn[1])
        if t not in scored:
            scored.add(t)
            e = model.estimate(c.estimate.turn)
            if _allowed(model, e, upright):
                exact.append(Candidate(e, _more_support(e, upright)))
        done += 1
        if tick():
            yield SearchProgress(done, total, best)
    calm = min((c for c in exact if not c.more_support), key=_rank)         # upright at least
    # Without supports a pose needing more of them is not offered at all.
    offer = exact if model.supports else [c for c in exact if not c.more_support]
    shortlist = _distinct(sorted(offer, key=_rank), SHORTLIST, SEPARATION)
    yield SearchProgress(total, total, shortlist[0], shortlist, calm)


def _distinct(cands: list[Candidate], k: int, apart: float) -> list[Candidate]:
    """The first `k` of `cands` whose up directions are at least `apart` degrees from every one kept before."""
    out: list[Candidate] = []
    ups: list[np.ndarray] = []
    for c in cands:
        u = up_of(c.estimate.turn)
        if all(angle_between(u, v) >= apart for v in ups):
            out.append(c)
            ups.append(u)
            if len(out) == k:
                break
    return out


def finish(model: PoseModel, n_directions: int = SEARCH_DIRECTIONS) -> SearchProgress:
    """`search` to the end: its last step (shortlist and calm pose set)."""
    last: SearchProgress | None = None
    for last in search(model, n_directions, step_seconds=1e9):
        pass
    assert last is not None and last.shortlist is not None
    return last


def run(model: PoseModel, n_directions: int = SEARCH_DIRECTIONS) -> list[Candidate]:
    """`search` to the end: the shortlist."""
    shortlist = finish(model, n_directions).shortlist
    assert shortlist is not None
    return shortlist


# ------------------------------------------------------------------------------------------------ the pose used


@dataclass
class PrintPose:
    """The turn a print uses, its estimate and upright's (the reference the UI compares with)."""
    turn: Turn
    auto: bool                       # chosen by `choose` (False: the user's turn)
    estimate: PoseEstimate
    upright: PoseEstimate

    def to_dict(self) -> dict:
        e, u = self.estimate, self.upright
        return {"turn": list(self.turn), "auto": self.auto, "estimate": e.to_dict(), "upright": u.to_dict(),
                # The summary fields older pages read (types.ts PrintPose).
                "changes": e.changes, "minutes": round(e.seconds / 60, 1), "support_mm2": round(e.support_mm2, 1),
                "height_mm": round(e.height_mm, 1), "upright_changes": u.changes,
                "upright_minutes": round(u.seconds / 60, 1), "upright_support_mm2": round(u.support_mm2, 1),
                "upright_height_mm": round(u.height_mm, 1)}


def choose(model: PoseModel, requested: Sequence[float] | None = None, upright_only: bool = False,
           n_directions: int = AUTO_DIRECTIONS) -> PrintPose:
    """The print pose: `requested` when given; else upright when `upright_only` (a flexi), for one colour, or when
    no turn saves `MIN_GAIN`; else the fastest turn that needs no more support than upright."""
    upright = model.estimate((0.0, 0.0, 0.0))
    if requested is not None:
        t = normal_turn(requested)
        return PrintPose(t, False, model.estimate(t), upright)
    if upright_only or model.colours < 2:
        return PrintPose((0.0, 0.0, 0.0), True, upright, upright)
    calm = finish(model, n_directions).calm
    pick = calm.estimate if calm is not None else upright
    if pick.seconds > upright.seconds * (1 - MIN_GAIN):
        pick = upright
    return PrintPose(pick.turn, True, pick, upright)
