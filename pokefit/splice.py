"""Two by-layer prints with their own prime towers joined into one print job: piece A, then piece B.

The other way to print a plate of pieces one after another (seqprint.py puts a prime pillar in each piece and slices
the plate by object). Here each piece is sliced on its own, by layer, round its own prime tower, at its place in a
shared row (`pipeline._slice_spliced`: the pieces the extruder's clearance apart, A's tower on the far side of A, B's
on the far side of B, so the toolhead never comes near a finished piece below its top). `splice` then joins the
G-code:

- A from its start to the end of its last layer (its machine end G-code dropped);
- a transition: up to `SAFE_LIFT` over the tallest finished piece; B's flush settings and material load (the start
  G-code's "switch again" block: `M620` / `T` / `M621`); B's nozzle load line at the front edge of the bed (`G130`,
  far from A); back up to the safe height. B's homing, bed probing, levelling and calibration are NOT run: they
  probe the bed where A stands. The bed mesh and offsets from A's start stay in force (same plate, same print);
- B from the end of its start G-code to its end, its first travel at the safe height (Bambu's first move drops to
  Z 0.6 at the load line, then travels across the bed at that height), its object label ids, object masks (`M624` /
  `M639`, a 64-bit bitmask of object indices) and layer numbers (`M73 L`) moved past A's, its progress (`M73 P R`)
  rescaled to the whole job.

`rewrite_file` writes the joined G-code into A's print file with its md5 and the summed slice metadata (time, weight,
filament used, B's objects); the plate pictures stay A's.

# TODO: not yet printed. The transition's firmware commands (M620/T/M621 load, G130 load line) are copied from
# Bambu's own start G-code, but their behaviour after a finished piece (not at the start of a job) is untested.
"""

from __future__ import annotations

import base64
import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

SAFE_LIFT = 5.0          # mm above the tallest finished piece for every move outside a piece (travel, load)

_EXEC_START = "; EXECUTABLE_BLOCK_START"
_START_END = "; MACHINE_START_GCODE_END"
_END_START = "; MACHINE_END_GCODE_START"
_SWITCH = ";============switch again=================="
_LOAD = ";===== nozzle load line"
_LOAD_END = ";===== noozle load line end"            # sic: Bambu's spelling
_PREPARE = ";===== prepare print temperature and material"
_LABEL = re.compile(r"(unique label id: |; OBJECT_ID: )(\d+)")
_IDS = re.compile(r"(; (?:remaining object ids|object ids of layer \d+ (?:start|end)): )([\d,]+)")
_MASK = re.compile(r"^(M624|M639) ([A-Za-z0-9+/=]+)(.*)$")
_LAYER = re.compile(r"^M73 L(\d+)(.*)$")
_PROGRESS = re.compile(r"^M73 P(\d+) R(\d+)(.*)$")
_Z = re.compile(r"^; Z_HEIGHT: ([\d.]+)")
_FIRST_Z = re.compile(r"^G1 Z[\d.]+ F\d+$")


@dataclass
class Parts:
    """A print's G-code cut at Bambu's markers (lines, each list without the next one's marker)."""
    head: list[str]          # header + config block, up to the executable block
    start: list[str]         # the machine start G-code (from the executable block's start to its end marker)
    body: list[str]          # from the start G-code's end marker to the machine end G-code
    end: list[str]           # the machine end G-code to the end of the file


def cut(gcode: str) -> Parts:
    """Cut a Bambu G-code at its markers; ValueError when one is missing."""
    lines = gcode.splitlines()
    try:
        a = lines.index(_EXEC_START)
        b = next(i for i, ln in enumerate(lines) if ln.startswith(_START_END))
        c = next(i for i, ln in enumerate(lines) if ln.startswith(_END_START))
    except (ValueError, StopIteration) as e:
        raise ValueError("not a Bambu G-code with start/end markers") from e
    return Parts(lines[:a], lines[a:b], lines[b:c], lines[c:])


def _block(lines: list[str], marker: str, end_marker: str | None = None) -> list[str]:
    """The lines from the first `marker` line to the next line starting with `end_marker` (or `marker` again),
    both included; [] when absent."""
    starts = [i for i, ln in enumerate(lines) if ln.strip().startswith(marker)]
    if not starts:
        return []
    i = starts[0]
    stop = end_marker or marker
    j = next((k for k in range(i + 1, len(lines)) if lines[k].strip().startswith(stop)), None)
    return lines[i: j + 1] if j is not None else []


def load_sequence(start: list[str]) -> list[str]:
    """From B's start G-code: its flush settings (`M620.10` / `M620.11`, set before its first load), its material
    load ("switch again"), its nozzle load line and what follows it up to the end marker (air-printing detection)."""
    prepare = _block(start, _PREPARE)
    flush = [ln for ln in prepare if ln.strip().startswith(("M620.10 ", "M620.11 "))]
    switch = _block(start, _SWITCH)
    load = _block(start, _LOAD, _LOAD_END)
    if not switch or not load:
        raise ValueError("the start G-code has no material switch or nozzle load line to reuse")
    k = start.index(load[-1]) if load[-1] in start else len(start)
    after = [ln for ln in start[k + 1:] if ln.strip() and not ln.strip().startswith(";")]
    return flush + switch + load + after


def top_z(body: list[str]) -> float:
    """The highest layer (`; Z_HEIGHT:`) a print reaches."""
    return max((float(m.group(1)) for ln in body if (m := _Z.match(ln))), default=0.0)


def layer_count(body: list[str]) -> int:
    return max((int(m.group(1)) for ln in body if (m := _LAYER.match(ln))), default=0)


def _shift_mask(token: str, by: int) -> str:
    """A base64 64-bit little-endian object bitmask moved `by` object indices up."""
    raw = base64.b64decode(token)
    value = int.from_bytes(raw, "little") << by
    return base64.b64encode(value.to_bytes(max(len(raw), 8), "little")).decode()


def renumber(body: list[str], objects: int, label_base: int, layers: int) -> list[str]:
    """B's body with its object label ids moved to follow A's (`label_base`: A's first label id; ids are
    label_base + object index), its object bitmasks moved `objects` up and its layers numbered after A's."""
    out = []
    for ln in body:
        if (m := _MASK.match(ln)):
            ln = f"{m.group(1)} {_shift_mask(m.group(2), objects)}{m.group(3)}"
        elif (m := _LAYER.match(ln)):
            ln = f"M73 L{int(m.group(1)) + layers}{m.group(2)}"
        else:
            ln = _LABEL.sub(lambda m: f"{m.group(1)}{int(m.group(2)) + objects}", ln)
            ln = _IDS.sub(lambda m: m.group(1) + ",".join(str(int(x) + objects) for x in m.group(2).split(",")), ln)
        out.append(ln)
    return out


def rescale_progress(lines: list[str], before_s: float, own_s: float, after_s: float) -> list[str]:
    """`M73 P<percent> R<minutes left>` of one piece's part of a job of before + own + after seconds."""
    total = max(before_s + own_s + after_s, 1.0)
    out = []
    for ln in lines:
        if (m := _PROGRESS.match(ln)):
            p, r = int(m.group(1)), int(m.group(2))
            pct = round((before_s + own_s * p / 100) / total * 100)
            ln = f"M73 P{min(pct, 100)} R{r + round(after_s / 60)}{m.group(3)}"
        out.append(ln)
    return out


_XY_MOVE = re.compile(r"^G[01] X([-\d.]+) Y([-\d.]+)")


def safe_first_travel(body: list[str], safe_z: float) -> list[str]:
    """B's body reaching its first point over the finished piece: the Z move before its first layer (Bambu:
    `G1 Z.6 F60000` at the load line) becomes `safe_z`, followed by a travel to B's first XY at that height; the
    first layer's own moves (its layer-change block drops to Z 1 where the nozzle is) then bring it down at B, not
    at the load line with a low travel across the bed past the piece."""
    out = list(body)
    first_layer = next((i for i, ln in enumerate(out) if ln.startswith("; CHANGE_LAYER")), len(out))
    first_xy = next((m for ln in out[first_layer:] if (m := _XY_MOVE.match(ln))), None)
    lines = [f"G1 Z{safe_z:.3g} F1200 ; pokefit splice: over the finished piece"]
    if first_xy is not None:
        lines.append(f"G1 X{first_xy.group(1)} Y{first_xy.group(2)} F12000 ; pokefit splice: to piece B")
    for i in range(first_layer):
        if _FIRST_Z.match(out[i]):
            return out[:i] + lines + out[i + 1:]
    return out[:first_layer] + lines + out[first_layer:]


def _header(head: list[str], layers: int, seconds: float) -> list[str]:
    def hms(s: float) -> str:
        s = int(round(s))
        return f"{s // 3600}h {s % 3600 // 60}m {s % 60}s"
    out = []
    for ln in head:
        if ln.startswith("; total layer number:"):
            ln = f"; total layer number: {layers}"
        elif ln.startswith("; model printing time:"):
            ln = f"; model printing time: {hms(seconds)}; total estimated time: {hms(seconds)}"
        out.append(ln)
    return out


@dataclass
class Spliced:
    gcode: str
    layers: int
    safe_z: float            # the travel height after A (A's top + SAFE_LIFT)


def splice(a: str, b: str, a_seconds: float, b_seconds: float, a_objects: int = 1, label_base: int = 100) -> Spliced:
    """A's G-code, then B's, as one job (module doc). `a_objects`: how many objects A's print labels (B's ids and
    masks follow them); `label_base`: A's first object label id (Bambu: 100)."""
    pa, pb = cut(a), cut(b)
    safe_z = round(top_z(pa.body) + SAFE_LIFT, 2)
    layers_a, layers_b = layer_count(pa.body), layer_count(pb.body)
    transition = [
        "; ===== pokefit splice: piece A done, load piece B's first filament =====",
        "G90",
        f"G1 Z{safe_z:.3g} F1200",
        *load_sequence(pb.start),
        "G90",
        f"G1 Z{safe_z:.3g} F1200",
        "; ===== pokefit splice: piece B =====",
    ]
    body_b = safe_first_travel(renumber(pb.body, a_objects, label_base, layers_a), safe_z)
    lines = (_header(pa.head, layers_a + layers_b, a_seconds + b_seconds)
             + rescale_progress(pa.start + pa.body, 0.0, a_seconds, b_seconds)
             + transition
             + rescale_progress(body_b, a_seconds, b_seconds, 0.0)
             + pb.end)
    return Spliced("\n".join(lines) + "\n", layers_a + layers_b, safe_z)


def _sum_attr(xml: str, tag: str, key: str, add: dict[str, dict[str, float]], attrs: tuple[str, ...]) -> str:
    """`xml` with each <tag key=".."> element's numeric `attrs` increased by `add[key value][attr]`."""
    def one(m: re.Match[str]) -> str:
        el = m.group(0)
        k = re.search(rf'{key}="([^"]+)"', el)
        extra = add.get(k.group(1), {}) if k else {}
        for a in attrs:
            v = re.search(rf'{a}="([\d.]+)"', el)
            if v and a in extra:
                el = el.replace(v.group(0), f'{a}="{float(v.group(1)) + extra[a]:.2f}"')
        return el
    return re.sub(rf"<{tag} [^>]*/>", one, xml)


def _filament_id(element: str) -> int:
    """The id of a slice_info `<filament id=".." .../>` element."""
    m = re.search(r'id="(\d+)"', element)
    return int(m.group(1)) if m else 0


def merge_slice_info(a: str, b: str, a_objects: int) -> str:
    """A's `Metadata/slice_info.config` with B's time, weight and filament use added and B's objects listed."""
    def meta(xml: str, key: str) -> float:
        m = re.search(rf'<metadata key="{key}" value="([\d.]+)"', xml)
        return float(m.group(1)) if m else 0.0
    out = a
    for key, fmt in (("prediction", "{:.0f}"), ("weight", "{:.2f}")):
        value = fmt.format(meta(a, key) + meta(b, key))
        out = re.sub(rf'(<metadata key="{key}" value=")[\d.]+(")', rf"\g<1>{value}\g<2>", out)
    used = {m.group(1): {"used_m": float(m.group(2)), "used_g": float(m.group(3))}
            for m in re.finditer(r'<filament id="(\d+)"[^>]*used_m="([\d.]+)" used_g="([\d.]+)"', b)}
    out = _sum_attr(out, "filament", "id", used, ("used_m", "used_g"))
    # Filaments only B prints (the flames' red and yellow beside a body's green) must be listed too: the printer's
    # spool mapping (and beambam's plan) reads this list, and a filament missing from it has no spool at its `T`.
    have = {m.group(1) for m in re.finditer(r'<filament id="(\d+)"', out)}
    extra = [m.group(0) for m in re.finditer(r'<filament id="(\d+)"[^>]*/>', b) if m.group(1) not in have]
    if extra:
        own = list(re.finditer(r'<filament id="\d+"[^>]*/>', out))
        if own:
            indent = out[:own[0].start()].rsplit("\n", 1)[-1]
            between = [out[p.end():q.start()] for p, q in zip(own, own[1:])]
            if all(not s.strip() for s in between):
                # One run of filament elements (as Bambu writes them): rewritten in filament order.
                every = sorted([m.group(0) for m in own] + extra, key=_filament_id)
                out = out[:own[0].start()] + ("\n" + indent).join(every) + out[own[-1].end():]
            else:
                out = out[:own[-1].end()] + "".join("\n" + indent + el for el in extra) + out[own[-1].end():]
        else:
            i = out.rindex("</plate>")
            out = out[:i] + "".join("  " + el + "\n  " for el in extra) + out[i:]
    objs = []
    for m in re.finditer(r'<object identify_id="(\d+)"([^>]*)/>', b):
        objs.append(f'<object identify_id="{int(m.group(1)) + a_objects}"{m.group(2)}/>')
    if objs:
        last = list(re.finditer(r'<object identify_id="\d+"[^>]*/>', out))
        if last:
            i = last[-1].end()
            out = out[:i] + "".join("\n    " + o for o in objs) + out[i:]
    return out


def rewrite_file(a_file: str | Path, b_file: str | Path, dst: str | Path, gcode: str, a_objects: int) -> None:
    """`dst` = A's print file with `gcode` (and its md5, uppercase hex: what the printer checks) and the summed
    slice metadata."""
    with zipfile.ZipFile(a_file) as za, zipfile.ZipFile(b_file) as zb:
        name = next(n for n in za.namelist() if n.endswith(".gcode"))
        info = merge_slice_info(za.read("Metadata/slice_info.config").decode("utf-8"),
                                zb.read("Metadata/slice_info.config").decode("utf-8"), a_objects)
        data = gcode.encode("utf-8")
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in za.infolist():
                if item.filename == name:
                    zout.writestr(item, data)
                elif item.filename == name + ".md5":
                    zout.writestr(item, hashlib.md5(data).hexdigest().upper())   # noqa: S324 (file checksum)
                elif item.filename == "Metadata/slice_info.config":
                    zout.writestr(item, info)
                else:
                    zout.writestr(item, za.read(item.filename))


def extent(gcode: str) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) of every extruding move (the piece, its supports and brim, and its prime tower: Bambu writes
    the tower's moves as `G1  X.. Y..  E..`, double-spaced and with X or Y left out when unchanged)."""
    x = y = 0.0
    xs: list[float] = []
    ys: list[float] = []
    for raw in gcode.splitlines():
        ln = raw.strip()
        if not ln.startswith(("G1 ", "G0 ", "G2 ", "G3 ")):
            continue
        code = ln.split(";")[0]
        if (mx := re.search(r"\bX(-?[\d.]+)", code)):
            x = float(mx.group(1))
        if (my := re.search(r"\bY(-?[\d.]+)", code)):
            y = float(my.group(1))
        me = re.search(r"\bE(-?[\d.]+)", code)
        if me and float(me.group(1)) > 0 and (mx or my):
            xs.append(x)
            ys.append(y)
    if not xs:
        raise ValueError("no extrusion in the G-code")
    return min(xs), min(ys), max(xs), max(ys)


def check(gcode: str, a_box: tuple[float, float, float, float], a_top: float, clearance: float) -> list[str]:
    """Problems in a joined job: after piece A's last layer, any move below A's top within `clearance` of A's XY box
    (the toolhead would hit the finished piece). [] when none."""
    problems = []
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    relative = False
    after = False
    x0, y0, x1, y1 = a_box
    for n, raw in enumerate(gcode.splitlines()):
        ln = raw.strip()
        if ln.startswith("; ===== pokefit splice: piece A done"):
            after = True
        if ln.startswith(("G90", "G91")):
            relative = ln.startswith("G91")
            continue
        if not ln.startswith(("G0 ", "G1 ", "G2 ", "G3 ")):
            continue
        before = dict(pos)
        for axis, val in re.findall(r"\b([XYZ])(-?[\d.]+)", ln.split(";")[0]):
            pos[axis] = pos[axis] + float(val) if relative else float(val)
        if not after:
            continue
        # The whole segment, not only its end: a low travel can cross near the piece between two far points.
        steps = max(1, int(((pos["X"] - before["X"]) ** 2 + (pos["Y"] - before["Y"]) ** 2) ** 0.5 / 2.0))
        for t in (k / steps for k in range(1, steps + 1)):
            x = before["X"] + (pos["X"] - before["X"]) * t
            y = before["Y"] + (pos["Y"] - before["Y"]) * t
            z = before["Z"] + (pos["Z"] - before["Z"]) * t          # a G1 moves all axes together
            if z >= a_top + 0.5:
                continue
            dx = max(x0 - x, 0.0, x - x1)
            dy = max(y0 - y, 0.0, y - y1)
            if (dx * dx + dy * dy) ** 0.5 < clearance:
                problems.append(f"line {n + 1}: ({x:.1f}, {y:.1f}, z {z:.2f}) within {clearance:.0f} mm of piece A")
                break
        if len(problems) >= 20:
            break
    return problems

