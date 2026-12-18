"""How a figure lies on the bed for printing (not how it stands in the ball): turned so fewer layers mix colours.

A painted figure printed upright often has every colour in every layer (a Cyndaquil's flame runs down its whole back:
115 of 135 layers held 3+ colours, 186 filament changes). Tipped forward 60 degrees its colours lie in bands up the
print instead: 66 changes, 147 instead of 353 minutes of colour changes, and less surface over the support angle
(168 vs 251 mm2). The fit, the pockets and the paint are unchanged: only the print file's placement turns.

A turn is (rx, ry) in degrees: about the figure's X axis (left-right: + tips the front down, the back up), then
about Y. `choose` scores candidate turns with the colour-change model (toolchange.py) plus a per-layer cost for the
taller print, and keeps those that need no more support than upright (`SUPPORT_SLACK`); "auto" takes the best only
when it saves at least `MIN_GAIN` of the upright cost.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from . import toolchange as tc
from .model3mf import Part

# Candidate turns: a coarse grid, then the neighbours of its best at half the step.
COARSE = (-90.0, -60.0, -30.0, 0.0, 30.0, 60.0, 90.0)
FINE_STEP = 15.0
# Seconds a taller print costs per extra layer at the same volume: the prime tower's layer, travel and the layer
# change (the colour-change model counts only changes). A rough figure: it decides only between near ties.
LAYER_SECONDS = 8.0
# Auto turns the figure only when that saves at least this share of the upright cost.
MIN_GAIN = 0.1
# A turn may need this much more surface over the support angle than upright (share, plus mm2) and still count.
SUPPORT_SLACK = (1.05, 5.0)
# Faces within this of the bed rest on it and need no support.
ON_BED = 0.3
DEFAULT_SUPPORT_ANGLE = 30.0       # Bambu's support_threshold_angle when the settings have none
# Heights are checked for gaps on this grid (mm): a gap a layer's slice plane can fall into is refused by Bambu
# ("empty layer": three boxes stacked 0.22 mm apart in height).
GAP_STEP = 0.02
TOUCH = 0.05                       # mm: shells whose boxes come this close hold each other (`_pieces`)


def _pieces(parts: list[Part]) -> list[np.ndarray]:
    """The vertices (float32) of each separate piece of `parts`, for the on-the-bed test of a turn. Connected
    surfaces whose boxes overlap or touch count as one piece: a flame seated in a body's socket, eyes set into a
    head, are held by what they sit in, not floating."""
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
    if len(shells) < 2:
        return shells
    lo = np.array([s.min(axis=0) for s in shells]) - TOUCH
    hi = np.array([s.max(axis=0) for s in shells]) + TOUCH
    touch = np.all((lo[:, None] <= hi[None]) & (lo[None] <= hi[:, None]), axis=2)
    k, label = connected_components(coo_matrix(touch.astype(np.int8)), directed=False)
    return [np.concatenate([s for s, g in zip(shells, label) if g == i]) for i in range(k)]


def rotation(turn: tuple[float, float]) -> np.ndarray:
    """3x3 matrix of a turn: about X by rx, then about Y by ry (degrees); points move as R @ p."""
    a, b = np.radians(turn[0]), np.radians(turn[1])
    rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    ry = np.array([[np.cos(b), 0, np.sin(b)], [0, 1, 0], [-np.sin(b), 0, np.cos(b)]])
    return ry @ rx


def turned(parts: list[Part], turn: tuple[float, float]) -> list[Part]:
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


@dataclass
class PrintPose:
    """The turn a print uses and what it is expected to save (minutes of colour changes and extra layers)."""
    turn: tuple[float, float]
    auto: bool                       # chosen by `choose` (False: the user's turn)
    changes: int                     # filament changes, this turn
    minutes: float                   # colour changes + extra layers, this turn
    support_mm2: float               # surface steeper than the support angle, off the bed
    height_mm: float
    upright_changes: int
    upright_minutes: float
    upright_support_mm2: float
    upright_height_mm: float

    def to_dict(self) -> dict:
        d = asdict(self)
        d["turn"] = list(self.turn)
        for k in ("minutes", "support_mm2", "height_mm", "upright_minutes", "upright_support_mm2",
                  "upright_height_mm"):
            d[k] = round(d[k], 1)
        return d


@dataclass
class _Score:
    turn: tuple[float, float]
    changes: int
    seconds: float
    support: float
    height: float
    gaps: bool                       # a height where nothing prints (pieces stacked apart): Bambu refuses the file
    floating: int                    # separate pieces whose lowest point is off the bed


class _Scorer:
    """Scores turns of one figure: its colour soup and face areas computed once."""

    def __init__(self, parts: list[Part], object_extruder: int, n_filaments: int, settings: dict,
                 allowed: list[set[int]] | None) -> None:
        corners, self.state = tc.colour_soup(parts, object_extruder)
        self.pieces = _pieces(parts)
        self.corners = corners.astype(np.float32)
        edge = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        self.area = np.linalg.norm(edge, axis=1) / 2
        self.normal = (edge / np.maximum(2 * self.area, 1e-12)[:, None]).astype(np.float32)
        self.n = n_filaments
        self.lh = float(settings.get("layer_height", 0.2) or 0.2)
        self.first = float(settings.get("initial_layer_print_height", self.lh) or self.lh)
        self.flush = tc.flush_matrix(settings, n_filaments)
        self.nozzles = tc.nozzle_count(settings)
        self.allowed = allowed
        angle = float(settings.get("support_threshold_angle", 0) or 0) or DEFAULT_SUPPORT_ANGLE
        self.steep = float(np.cos(np.radians(angle)))
        self.seen: dict[tuple[float, float], _Score] = {}

    def score(self, turn: tuple[float, float]) -> _Score:
        if turn in self.seen:
            return self.seen[turn]
        up = rotation(turn)[2].astype(np.float32)          # the figure-frame direction that ends up pointing up
        use = tc.layer_use_turned(self.corners, self.state, up, self.n, self.lh, self.first)
        best, _ = tc.plan(use, self.flush, n_nozzles=self.nozzles, allowed=self.allowed)
        z = (self.corners.reshape(-1, 3) @ up).reshape(-1, 3)
        bottom = float(z.min())
        down = (self.normal @ up < -self.steep) & (z.mean(axis=1) - bottom > ON_BED)
        # Heights where nothing prints, on a GAP_STEP grid: +1 where a triangle starts, -1 after it ends.
        lo = ((z.min(axis=1) - bottom) / GAP_STEP).astype(np.int64)
        hi = np.ceil((z.max(axis=1) - bottom) / GAP_STEP).astype(np.int64)
        cover = np.cumsum(np.bincount(lo, minlength=int(hi.max()) + 2)
                          - np.bincount(hi, minlength=int(hi.max()) + 2))[:int(hi.max())]
        gaps = bool(np.any(cover <= 0))
        floating = sum(1 for pts in self.pieces if float((pts @ up).min()) - bottom > ON_BED)
        s = _Score(turn, best.changes, best.seconds + LAYER_SECONDS * len(use), float(self.area[down].sum()),
                   float(z.max()) - bottom, gaps, floating)
        self.seen[turn] = s
        return s


def choose(parts: list[Part], object_extruder: int, n_filaments: int, settings: dict,
           requested: tuple[float, float] | None = None, allowed: list[set[int]] | None = None,
           upright_only: bool = False) -> PrintPose:
    """The print pose of final-mm `parts`: `requested` when given, else the best candidate turn (upright when
    `upright_only`, for one colour, or when no turn saves `MIN_GAIN`)."""
    scorer = _Scorer(parts, object_extruder, n_filaments, settings, allowed)
    upright = scorer.score((0.0, 0.0))
    if requested is not None:
        pick = scorer.score((float(requested[0]), float(requested[1])))
    elif upright_only or n_filaments < 2 or len(scorer.state) == 0:
        pick = upright
    else:
        limit = upright.support * SUPPORT_SLACK[0] + SUPPORT_SLACK[1]

        def best_of(turns: list[tuple[float, float]]) -> _Score:
            # A turn that stacks separate pieces leaves empty layers ("Object can't be printed for empty layer"):
            # three boxes side by side, turned so one stood above the next.
            # Nor may it lift a piece off the bed that stood on it (a tipped box resting on an edge needs support
            # the overhang area does not see).
            ok = [s for s in (scorer.score(t) for t in turns)
                  if s.support <= limit and not s.gaps and s.floating <= upright.floating]
            return min(ok, key=lambda s: (s.seconds, abs(s.turn[0]) + abs(s.turn[1])))

        pick = best_of([(0.0, 0.0)] + [(a, b) for a in COARSE for b in COARSE])
        a0, b0 = pick.turn
        pick = best_of([pick.turn] + [(a0 + da, b0 + db) for da in (-FINE_STEP, 0.0, FINE_STEP)
                                      for db in (-FINE_STEP, 0.0, FINE_STEP)
                                      if (da or db) and abs(a0 + da) <= 90 and abs(b0 + db) <= 90])
        if pick.seconds > upright.seconds * (1 - MIN_GAIN):
            pick = upright
    return PrintPose(pick.turn, requested is None, pick.changes, pick.seconds / 60, pick.support, pick.height,
                     upright.changes, upright.seconds / 60, upright.support, upright.height)
