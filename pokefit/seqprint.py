"""Pieces on one plate printed one after another ("by object"), each primed on a pillar of its own.

Bambu Studio drops the prime tower when a plate of several objects prints by object (`PrintConfig.cpp`
`normalize_fdm_2` turns it off; the sequential G-code path never builds one; OrcaSlicer and PrusaSlicer do the same),
and without a tower the X2D goes from a tool change straight onto the part: a nozzle switch to a filament already in
that nozzle flushes nothing (`M620.10 ... L0`), and two Cyndaquil prints like that turned to spaghetti (NOTES 31).

So each object carries a prime pillar: a grid of square cells beside it, as parts OF THAT OBJECT (so Bambu prints it
layer by layer with the piece). There is one cell per filament the piece prints; at a layer where that filament is not
used the cell is printed in one the layer does use, so the pillar adds no tool change. The pillar rises to the piece's
last layer that changes filament. Which filaments each layer uses, in which order, is read from a first slice without
pillars (`layer_orders`), so the bands match Bambu's own layers exactly (`pillar_bands`).

Like Bambu's tower, a cell is solid only on the layers where a change primes on it, sized so that layer holds Bambu's
prime volume (`cell_size`: 45 mm³ at 0.2 mm = 15 mm), and sparse on the others (`PILLAR_SPARSE`). The first pillars
were 10 mm cells solid on every layer: compact, heavy, and 20 mm³ of prime per change (the user, 2026-12-19).

Bambu prints a layer's islands in travel order, so after a change it often goes to the piece before its pillar
(measured: 29 of 143 changes primed). `reorder` moves each change's pillar unit (travel, unretract, extrusions,
wipe, retract) to right after the change, keeping retraction balanced, and `primed` checks that every change now
extrudes on a pillar first. `rewrite` stores the new G-code and its md5 in the print file.

Two slices of the Cyndaquil (body + flame, 5 filaments, X2D 0.20 mm): by object without pillars 145 min / 30.1 g,
with 7 mm pillars 160 min / 35.5 g, all 143 changes primed after `reorder`; by layer with the tower 297 min.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import trimesh

from .model3mf import Part

CELL = 10.0            # mm, a pillar cell's side when the settings give no prime volume (`cell_size`)
CELL_RANGE = (10.0, 20.0)   # mm, the side `cell_size` keeps to
PRIME_MM3 = 45.0       # Bambu's `filament_prime_volume` default: what its tower primes after a change
OFFSET = 5.0           # mm between a piece and its pillar, as it lies on the bed
PILLAR_NAME = "prime pillar"
PILLAR_SETTINGS = {"sparse_infill_density": "100%"}                      # a band where a change primes
PILLAR_SPARSE = {"sparse_infill_density": "15%", "wall_loops": "2"}    # the bands between: mostly hollow, as a tower
MAX_TOOL = 64          # T numbers at or above this are not filaments (T255, T1000, ...)
BAND_LIFT = 0.25       # band edges sit this many layer heights above each layer's top (see `pillar_bands`)
CLEARANCE_MARGIN = 2.0  # mm added to the printer's extruder clearance between pieces printed by object

_TOOL = re.compile(r"(?:T|M620\.6 I)(\d+)\b")       # a tool change, or the start G-code's first filament
_T_LINE = re.compile(r"T(\d+)\b")
_EXTRUDE = re.compile(r"G1 X([-\d.]+) Y([-\d.]+) E(\.?\d[\d.]*)")
_TRAVEL = re.compile(r"G1 X[-\d.]+ Y[-\d.]+(?: Z[-\d.]+)?(?: F\d+)?$")
_UNRETRACT = re.compile(r"G1 E(\.?\d[\d.]*) F(\d+)$")
_RETRACT = re.compile(r"G1 E-[\d.]+ F\d+$")
_NEG_E = re.compile(r"\bE(-[\d.]+)")
_FLUSH_L = re.compile(r"\bL([\d.]+)")                  # M620.10's flush length, mm of filament
_OBJ_START = "; start printing object, unique label id:"
_OBJ_STOP = "; stop printing object"

Box = tuple[float, float, float, float]          # x0, y0, x1, y1 on the plate


# ------------------------------------------------------------------------------------------------ reading a slice

def layer_tools(gcode: str) -> dict[int, dict[float, set[int]]]:
    """Object label id -> layer height (the G-code's Z_HEIGHT) -> the filaments (0-based T numbers) extruding on it.
    The first layers print with the start G-code's filament, named by `M620.6 I<n>` (it loads without a T line)."""
    out: dict[int, dict[float, set[int]]] = {}
    obj: int | None = None
    z, tool = 0.0, -1
    for ln in gcode.splitlines():
        if ln.startswith("; Z_HEIGHT:"):
            z = round(float(ln.split(":")[1]), 3)
        elif ln.startswith(_OBJ_START):
            obj = int(ln.rsplit(":", 1)[1])
        elif ln.startswith(_OBJ_STOP):
            obj = None
        elif (m := _TOOL.match(ln)) and int(m.group(1)) < MAX_TOOL:
            tool = int(m.group(1))
        elif obj is not None and tool >= 0 and _EXTRUDE.match(ln):
            out.setdefault(obj, {}).setdefault(z, set()).add(tool)
    return out


def layer_orders(gcode: str) -> dict[int, dict[float, list[int]]]:
    """Object label id -> layer height -> the filaments in the order the layer prints them (a pillar must leave
    this as a first slice had it: it adds no tool change)."""
    out: dict[int, dict[float, list[int]]] = {}
    obj: int | None = None
    z, tool = 0.0, -1
    for ln in gcode.splitlines():
        if ln.startswith("; Z_HEIGHT:"):
            z = round(float(ln.split(":")[1]), 3)
        elif ln.startswith(_OBJ_START):
            obj = int(ln.rsplit(":", 1)[1])
        elif ln.startswith(_OBJ_STOP):
            obj = None
        elif (m := _TOOL.match(ln)) and int(m.group(1)) < MAX_TOOL:
            tool = int(m.group(1))
        elif obj is not None and _EXTRUDE.match(ln):
            seq = out.setdefault(obj, {}).setdefault(z, [])
            if not seq or seq[-1] != tool:
                seq.append(tool)
    return out


def pillar_boxes(gcode: str, objects: list[int], depth: float | dict[int, float] = CELL) -> list[Box]:
    """XY boxes of the pillars of the objects (label ids) that have one: each stands in front of its piece, so its
    extrusions are the object's within the pillar's `depth` (per object, or one for all) + OFFSET / 2 of the
    object's front edge."""
    ext = object_extents(gcode)
    pts: dict[int, list[tuple[float, float]]] = {k: [] for k in objects}
    obj: int | None = None
    for ln in gcode.splitlines():
        if ln.startswith(_OBJ_START):
            obj = int(ln.rsplit(":", 1)[1])
        elif ln.startswith(_OBJ_STOP):
            obj = None
        elif obj in pts and (m := _EXTRUDE.match(ln)):
            y = float(m.group(2))
            d = depth.get(obj, CELL) if isinstance(depth, dict) else depth
            if y <= ext[obj][1] + d + OFFSET / 2:
                pts[obj].append((float(m.group(1)), y))
    out: list[Box] = []
    for v in pts.values():
        if v:
            a = np.array(v)
            out.append((float(a[:, 0].min()) - 0.3, float(a[:, 1].min()) - 0.3,
                        float(a[:, 0].max()) + 0.3, float(a[:, 1].max()) + 0.3))
    return out


def object_extents(gcode: str) -> dict[int, tuple[float, float, float, float]]:
    """Object label id -> (x0, y0, x1, y1) of its extrusions, in print order (dicts keep insertion order)."""
    pts: dict[int, list[tuple[float, float]]] = {}
    obj: int | None = None
    for ln in gcode.splitlines():
        if ln.startswith(_OBJ_START):
            obj = int(ln.rsplit(":", 1)[1])
            pts.setdefault(obj, [])
        elif ln.startswith(_OBJ_STOP):
            obj = None
        elif obj is not None and (m := _EXTRUDE.match(ln)):
            pts[obj].append((float(m.group(1)), float(m.group(2))))
    out = {}
    for k, v in pts.items():
        if v:
            a = np.array(v)
            out[k] = (float(a[:, 0].min()), float(a[:, 1].min()), float(a[:, 0].max()), float(a[:, 1].max()))
    return out


def print_file_gcode(path: str | Path) -> tuple[str, str]:
    """(G-code entry name, G-code text) of a sliced .gcode.3mf."""
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".gcode"))
        return name, z.read(name).decode("utf-8", "replace")


# ------------------------------------------------------------------------------------------------ the pillar

@dataclass
class Band:
    """One layer of a pillar: from z0 to z1 (print mm above the bed), the filament (1-based) of each cell, and whether
    a tool change primes on it there (`primed`, per cell: printed solid; the others sparse). No `primed`: all solid."""
    z0: float
    z1: float
    fils: list[int]
    primed: list[bool] | None = None


def cell_size(settings: dict | None, layer_height: float) -> float:
    """A cell's side so that one solid layer of it holds what Bambu's tower primes after a change (the largest
    `filament_prime_volume`, else `PRIME_MM3`): 15 mm at 0.2 mm layers; kept within `CELL_RANGE`."""
    vols = []
    for v in (settings or {}).get("filament_prime_volume") or []:
        try:
            vols.append(float(v))
        except (TypeError, ValueError):
            continue
    prime = max(vols) if vols else PRIME_MM3
    side = (prime / max(layer_height, 0.04)) ** 0.5
    return float(min(max(side, CELL_RANGE[0]), CELL_RANGE[1]))


def grid_shape(n: int) -> tuple[int, int]:
    """(columns, rows) of a pillar of n cells: as square as it goes (5 cells: 3 x 2), so it stands like a tower."""
    cols = max(1, int(np.ceil(np.sqrt(n))))
    return cols, max(1, int(np.ceil(n / cols)))


def primed_into(orders: dict[float, list[int]]) -> dict[float, set[int]]:
    """Layer height -> the filaments (0-based) a tool change switches to on that layer: every one after the layer's
    first, and the first when the layer below ended on another (or it is the first layer)."""
    out: dict[float, set[int]] = {}
    last: int | None = None
    for z in sorted(orders):
        seq = [t for t in orders[z] if t >= 0]
        if not seq:
            continue
        into = set(seq[1:])
        if last is None or seq[0] != last:
            into.add(seq[0])
        out[z] = into
        last = seq[-1]
    return out


def pillar_bands(tools_by_z: dict[float, set[int]], layer_height: float,
                 orders: dict[float, list[int]] | None = None) -> tuple[list[int], list[Band]]:
    """A piece's pillar from its first slice: the cells (one per filament it prints, 1-based) and the bands, up to its
    last layer that changes filament (two filaments, or other than the layer below); ([], []) when none does.
    A cell whose filament a layer does not use takes one the layer does use (no extra tool change). Band edges sit
    `BAND_LIFT` layers above each layer's top: Bambu's slicing plane for a layer then lies inside the layer's band
    whether it slices at the layer's middle or its top (edges on the tops read one layer low). With the layers'
    filament `orders` (`layer_orders`), each band says which cells a change primes on (`Band.primed`)."""
    zs = sorted(tools_by_z)
    into = primed_into(orders) if orders is not None else None
    last = -1
    for k, z in enumerate(zs):
        cur = tools_by_z[z]
        if len(cur) >= 2 or (k and cur != tools_by_z[zs[k - 1]]):
            last = k
    if last < 0:
        return [], []
    cells = sorted({t + 1 for s in tools_by_z.values() for t in s})
    bands: list[Band] = []
    below = 0.0
    for z in zs[: last + 1]:
        used = sorted(t + 1 for t in tools_by_z[z])
        filler = used[0]
        top = z + BAND_LIFT * layer_height
        fils = [f if f in used else filler for f in cells]
        primed = None if into is None else [f in used and (f - 1) in into.get(z, set()) for f in cells]
        bands.append(Band(below, top, fils, primed))
        below = top
    return cells, bands


def needs_pillar(tools_by_z: dict[float, set[int]]) -> bool:
    """Whether a piece changes filament at all (two filaments in a layer, or another than the layer below)."""
    zs = sorted(tools_by_z)
    return any(len(tools_by_z[z]) >= 2 or (k and tools_by_z[z] != tools_by_z[zs[k - 1]]) for k, z in enumerate(zs))


def pillar_parts(cells: list[int], bands: list[Band], corner: np.ndarray, cell: float = CELL) -> list[Part]:
    """The pillar as boxes in the bed's frame (a `grid_shape` grid of `cell` mm cells from `corner`, the pillar's -x -y
    bottom corner): per cell, each run of bands of one filament and one kind is one part, solid where a change primes
    (`PILLAR_SETTINGS`), sparse between (`PILLAR_SPARSE`; bands without `primed` are solid)."""
    cols, _ = grid_shape(len(cells))
    parts: list[Part] = []

    def kind(b: Band, c: int) -> tuple[int, bool]:
        return b.fils[c], True if b.primed is None else b.primed[c]

    for c in range(len(cells)):
        x, y = (c % cols) * cell, (c // cols) * cell
        start = 0
        for k in range(1, len(bands) + 1):
            if k < len(bands) and kind(bands[k], c) == kind(bands[start], c):
                continue
            z0, z1 = bands[start].z0, bands[k - 1].z1
            fil, solid = kind(bands[start], c)
            box = trimesh.creation.box([cell, cell, z1 - z0])
            v = np.asarray(box.vertices, np.float64) + corner + [x + cell / 2, y + cell / 2, (z0 + z1) / 2]
            parts.append(Part(f"{PILLAR_NAME} {c + 1}.{start}", fil, v, np.asarray(box.faces, np.int64),
                              settings=dict(PILLAR_SETTINGS if solid else PILLAR_SPARSE)))
            start = k
    return parts


def pillar_depth(n: int, cell: float = CELL) -> float:
    """How far the pillar of n cells reaches in y (its rows)."""
    return grid_shape(n)[1] * cell


def pillar_corner(lo: np.ndarray, bed_z: float, depth: float = CELL) -> np.ndarray:
    """Where a piece's pillar stands: in front of it (-y), from its left edge, on the bed (`lo`: the piece's
    lowest corner as it lies on the bed, in the frame the pillar is built in; `depth`: `pillar_depth`)."""
    return np.array([lo[0], lo[1] - OFFSET - depth, bed_z])


# ------------------------------------------------------------------------------------------------ re-ordering

def _split_units(run: list[str]) -> tuple[list[str], list[list[str]], list[str]]:
    """A run of G-code after a tool change -> (head, units, tail). A unit (one island) starts at a travel after a
    retract and ends with its last retract; the tail holds what follows the last unit's retract."""
    head: list[str] = []
    units: list[list[str]] = []
    cur: list[str] | None = None
    retracted = True
    for ln in run:
        if retracted and _TRAVEL.match(ln):
            if cur is not None:
                units.append(cur)
            cur = [ln]
            retracted = False
            continue
        if _RETRACT.match(ln):
            retracted = True
        (cur if cur is not None else head).append(ln)
    if cur is not None:
        units.append(cur)
    tail: list[str] = []
    if units:
        last = units[-1]
        end = max((i for i, ln in enumerate(last) if _RETRACT.match(ln)), default=len(last) - 1)
        tail, units[-1] = last[end + 1:], last[: end + 1]
    return head, units, tail


def _lead(unit: list[str]) -> int | None:
    """Index of the unit's unretract (its first bare positive E move, before any extrusion)."""
    for i, ln in enumerate(unit):
        if _EXTRUDE.match(ln):
            return None
        if _UNRETRACT.match(ln):
            return i
    return None


def _lead_amount(unit: list[str]) -> float:
    i = _lead(unit)
    m = _UNRETRACT.match(unit[i]) if i is not None else None
    return float(m.group(1)) if m else 0.0


def _trail(unit: list[str]) -> float:
    """Filament retracted at the unit's end: its negative E moves after its last extrusion (wipe + retract)."""
    last = max((i for i, ln in enumerate(unit) if _EXTRUDE.match(ln)), default=-1)
    return -sum(float(m.group(1)) for ln in unit[last + 1:] if (m := _NEG_E.search(ln)))



def _on(unit: list[str], boxes: list[Box]) -> bool:
    pts = [(float(m.group(1)), float(m.group(2))) for ln in unit if (m := _EXTRUDE.match(ln))]
    return bool(pts) and any(all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in pts) for x0, y0, x1, y1 in boxes)


def _is_change(ln: str) -> bool:
    m = _T_LINE.match(ln)
    return m is not None and int(m.group(1)) < MAX_TOOL


def reorder(gcode: str, boxes: list[Box]) -> tuple[str, int, int]:
    """Move, after each tool change past the first layer, the first unit printing on a pillar (`boxes`: pillar XY)
    to the front of that change's run. Retraction stays balanced: the moved-to-front unit takes the change's own
    unretract, every other unit unretracts what the unit before it retracted, and the run ends retracted as before.
    Returns (G-code, changes, changes whose first unit is on a pillar)."""
    lines = gcode.splitlines()
    out: list[str] = []
    i, n = 0, len(lines)
    layered = False
    changes = primed = 0
    while i < n:
        ln = lines[i]
        out.append(ln)
        i += 1
        if ln.startswith("; CHANGE_LAYER"):
            layered = True
        if not (layered and _is_change(ln)):
            continue
        j = i                                   # the change's template, up to the object's restart marker
        while j < n and not lines[j].startswith("M624") and not lines[j].startswith("; CHANGE_LAYER"):
            j += 1
        if j >= n or not lines[j].startswith("M624"):
            continue
        out.extend(lines[i: j + 1])
        k = j + 1
        while k < n and not (lines[k].startswith("; CHANGE_LAYER") or lines[k].startswith(_OBJ_STOP)
                             or _is_change(lines[k])):
            k += 1
        head, units, tail = _split_units(lines[j + 1: k])
        changes += 1
        pillar = next((u for u in units if _on(u, boxes)), None)
        if pillar is not None and pillar is not units[0]:
            first_lead, end_trail = _lead_amount(units[0]), _trail(units[-1])
            moved = [list(pillar)] + [list(u) for u in units if u is not pillar]
            prev: float | None = None
            for u in moved:
                li = _lead(u)
                if li is not None:
                    u[li] = f"G1 E{(first_lead if prev is None else prev):.4g} F1800"
                prev = _trail(u)
            if prev is not None and abs(prev - end_trail) > 1e-6:
                moved[-1].append(f"G1 E{prev - end_trail:.4g} F1800")      # end as retracted as the next change expects
            units = moved
        if units and _on(units[0], boxes):
            primed += 1
        out.extend(head)
        for u in units:
            out.extend(u)
        out.extend(tail)
        i = k
    return "\n".join(out) + "\n", changes, primed


def primed(gcode: str, boxes: list[Box]) -> tuple[int, int, int]:
    """(tool changes past the first layer, those whose first extrusion lands on a pillar, those that do not but were
    flushed in the chute first). The firmware flushes `L` mm on a change (`M620.10 A<n> ... L<mm>` before the `T`):
    a nozzle switch to a filament already in that nozzle has L0 (nothing: the failed prints); the change onto the next
    piece's first layer is a full change with its flush, so it needs no pillar."""
    changes = on = flushed = 0
    layered, pending = False, False
    flush = 0.0
    for ln in gcode.splitlines():
        if ln.startswith("; CHANGE_LAYER"):
            layered = True
        if ln.startswith("M620.10 A") and (m := _FLUSH_L.search(ln)):
            flush = max(flush, float(m.group(1)))
        if layered and _is_change(ln):
            pending = True
            changes += 1
        elif pending and (m := _EXTRUDE.match(ln)):
            x, y = float(m.group(1)), float(m.group(2))
            hit = any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in boxes)
            on += hit
            flushed += (not hit) and flush > 0
            pending, flush = False, 0.0
        elif _is_change(ln):
            flush = 0.0
    return changes, on, flushed


def rewrite(src: str | Path, dst: str | Path, gcode: str) -> None:
    """Copy the print file `src` to `dst` with `gcode` as its G-code and the md5 the printer checks."""
    name, _ = print_file_gcode(src)
    data = gcode.encode("utf-8")
    md5 = hashlib.md5(data).hexdigest().upper().encode()      # noqa: S324 (the printer's file checksum)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.infolist():
            if item.filename == name:
                zout.writestr(item, data)
            elif item.filename == name + ".md5":
                zout.writestr(item, md5)
            else:
                zout.writestr(item, zin.read(item.filename))


def clearance(settings: dict | None) -> tuple[float, float]:
    """(gap between pieces printed by object, the tallest a piece printed before another may be), from the printer's
    extruder clearance (X2D: radius 60, height to the rod 32.8 mm)."""
    st = settings or {}

    def num(key: str, default: float) -> float:
        v = st.get(key, default)
        v = v[0] if isinstance(v, list) and v else v
        try:
            return float(v)
        except (TypeError, ValueError):
            return default
    radius = num("extruder_clearance_max_radius", num("extruder_clearance_radius", 60.0))
    return radius + CLEARANCE_MARGIN, num("extruder_clearance_height_to_rod", 32.8)
