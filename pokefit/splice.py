"""By-layer prints with their own prime towers joined into one print job: piece 1, then piece 2, and so on.

The other way to print a plate of pieces one after another (seqprint.py puts a prime pillar in each piece and slices
the plate by object). Here each piece is sliced on its own, by layer, round its own prime tower, at its place in a
shared row (`pipeline._slice_spliced`: the pieces the extruder's clearance apart, each piece's tower on its far
side, so the toolhead never comes near a finished piece below its top). `splice_all` then joins the G-code:

- the first piece from its start to the end of its last layer (its machine end G-code dropped);
- before each later piece, a transition: up to `SAFE_LIFT` over the tallest finished piece; the next piece's flush
  settings and material load (its start G-code's "switch again" block: `M620` / `T` / `M621`); its nozzle load line
  at the front edge of the bed (`G130`, far from the pieces); back up to the safe height. Its homing, bed probing,
  levelling and calibration are NOT run: they probe the bed where the finished pieces stand. The bed mesh and offsets
  from the first piece's start stay in force (same plate, same print);
- each later piece from the end of its start G-code to the end of its last layer (the last piece: to its end), its
  first travel at the safe height (Bambu's first move drops to Z 0.6 at the load line, then travels across the bed at
  that height), its object label ids, object masks (`M624` / `M639`, a 64-bit bitmask of object indices) and layer
  numbers (`M73 L`) moved past those before it, its progress (`M73 P R`) rescaled to the whole job.

`rewrite_files` writes the joined G-code into the first piece's print file with its md5 and the summed slice metadata
(time, weight, filament used, every piece's objects); the plate pictures stay the first piece's.

Printed 2026-12-20: 4 Cyndaquil bodies then 4 flames (two slices, 234 min); the mid-job load and load line ran as
at the start of a job and the flames printed cleanly. Three or more pieces repeat the same transition (not printed
yet).
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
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


def safe_first_travel(body: list[str], safe_z: float, name: str = "piece 2") -> list[str]:
    """A later piece's body reaching its first point over the finished pieces: the Z move before its first layer
    (Bambu: `G1 Z.6 F60000` at the load line) becomes `safe_z`, followed by a travel to the piece's first XY at that
    height; the first layer's own moves (its layer-change block drops to Z 1 where the nozzle is) then bring it down
    at the piece, not at the load line with a low travel across the bed past the finished ones."""
    out = list(body)
    first_layer = next((i for i, ln in enumerate(out) if ln.startswith("; CHANGE_LAYER")), len(out))
    first_xy = next((m for ln in out[first_layer:] if (m := _XY_MOVE.match(ln))), None)
    lines = [f"G1 Z{safe_z:.3g} F1200 ; pokefit splice: over the finished pieces"]
    if first_xy is not None:
        lines.append(f"G1 X{first_xy.group(1)} Y{first_xy.group(2)} F12000 ; pokefit splice: to {name}")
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
    safe_z: float            # the travel height after the first piece (its top + SAFE_LIFT)
    tops: list[float] = field(default_factory=list)      # each piece's top (its highest layer)


def _done_marker(k: int, n: int) -> str:
    """The comment opening the transition after piece `k` (0-based) of `n` (`check` reads it)."""
    return f"; ===== pokefit splice: piece {k + 1} of {n} done, load piece {k + 2}'s first filament ====="


def splice_all(gcodes: list[str], seconds: list[float], objects: list[int] | None = None,
               label_base: int = 100) -> Spliced:
    """The pieces' G-code joined in order as one job (module doc). `seconds`: each piece's print time; `objects`:
    how many objects each piece's print labels (default 1 each: the later pieces' label ids and masks follow all
    before them); `label_base`: the first piece's first object label id (Bambu: 100)."""
    if len(gcodes) < 2 or len(seconds) != len(gcodes):
        raise ValueError("splicing joins two or more pieces, each with its print time")
    objects = list(objects) if objects is not None else [1] * len(gcodes)
    parts = [cut(g) for g in gcodes]
    layers = [layer_count(p.body) for p in parts]
    tops = [top_z(p.body) for p in parts]
    total = float(sum(seconds))
    n = len(parts)
    lines = _header(parts[0].head, sum(layers), total) +         rescale_progress(parts[0].start + parts[0].body, 0.0, seconds[0], total - seconds[0])
    for k in range(1, n):
        safe_z = round(max(tops[:k]) + SAFE_LIFT, 2)
        before = float(sum(seconds[:k]))
        lines += [
            _done_marker(k - 1, n),
            "G90",
            f"G1 Z{safe_z:.3g} F1200",
            *load_sequence(parts[k].start),
            "G90",
            f"G1 Z{safe_z:.3g} F1200",
            f"; ===== pokefit splice: piece {k + 1} of {n} =====",
        ]
        body = renumber(parts[k].body, sum(objects[:k]), label_base, sum(layers[:k]))
        body = safe_first_travel(body, safe_z, f"piece {k + 1}")
        lines += rescale_progress(body, before, seconds[k], total - before - seconds[k])
    lines += parts[-1].end
    return Spliced("\n".join(lines) + "\n", sum(layers), round(tops[0] + SAFE_LIFT, 2), tops)


def splice(a: str, b: str, a_seconds: float, b_seconds: float, a_objects: int = 1, label_base: int = 100) -> Spliced:
    """Piece A's G-code, then B's, as one job (`splice_all` of two). `a_objects`: how many objects A's print labels
    (B's ids and masks follow them); `label_base`: A's first object label id (Bambu: 100)."""
    return splice_all([a, b], [a_seconds, b_seconds], [a_objects, 1], label_base)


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


def rewrite_files(files: list[str | Path], dst: str | Path, gcode: str, objects: list[int]) -> None:
    """`dst` = the first piece's print file with `gcode` (and its md5, uppercase hex: what the printer checks) and
    the slice metadata of every piece summed (`merge_slice_info` in turn; `objects`: each piece's object count)."""
    with zipfile.ZipFile(files[0]) as za:
        name = next(n for n in za.namelist() if n.endswith(".gcode"))
        info = za.read("Metadata/slice_info.config").decode("utf-8")
        for k, f in enumerate(files[1:], start=1):
            with zipfile.ZipFile(f) as zb:
                info = merge_slice_info(info, zb.read("Metadata/slice_info.config").decode("utf-8"),
                                        sum(objects[:k]))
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


def rewrite_file(a_file: str | Path, b_file: str | Path, dst: str | Path, gcode: str, a_objects: int) -> None:
    """`rewrite_files` of two pieces, A labelling `a_objects` objects."""
    rewrite_files([a_file, b_file], dst, gcode, [a_objects, 1])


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


def _samples(lines: Iterable[str]) -> Iterator[tuple[int, str, float, float, float]]:
    """Every move of G-code `lines` sampled every 2 mm along it: (line number from 1, the stripped line, x, y, z),
    absolute and relative (`G91`) moves alike; comment lines come through once with x = nan so the caller sees
    markers. The whole segment, not only its end: a low travel can cross near a piece between two far points. Until
    X and Y have both been given, where the head is is unknown: moves before yield nothing, the move that gives
    them only its end."""
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    given: set[str] = set()
    relative = False
    for n, raw in enumerate(lines):
        ln = raw.strip()
        if ln.startswith(";"):
            yield n + 1, ln, math.nan, math.nan, math.nan
            continue
        if ln.startswith(("G90", "G91")):
            relative = ln.startswith("G91")
            continue
        if not ln.startswith(("G0 ", "G1 ", "G2 ", "G3 ")):
            continue
        before = dict(pos)
        known = {"X", "Y"} <= given
        for axis, val in re.findall(r"\b([XYZ])(-?[\d.]+)", ln.split(";")[0]):
            pos[axis] = pos[axis] + float(val) if relative else float(val)
            given.add(axis)
        if not {"X", "Y"} <= given:
            continue                # still nowhere known
        if not known:
            before = dict(pos)
        steps = max(1, int(((pos["X"] - before["X"]) ** 2 + (pos["Y"] - before["Y"]) ** 2) ** 0.5 / 2.0))
        for t in (k / steps for k in range(1, steps + 1)):
            # A G1 moves all axes together.
            yield (n + 1, ln, before["X"] + (pos["X"] - before["X"]) * t, before["Y"] + (pos["Y"] - before["Y"]) * t,
                   before["Z"] + (pos["Z"] - before["Z"]) * t)


def _distance(box: tuple[float, float, float, float], x: float, y: float) -> float:
    x0, y0, x1, y1 = box
    dx = max(x0 - x, 0.0, x - x1)
    dy = max(y0 - y, 0.0, y - y1)
    return float((dx * dx + dy * dy) ** 0.5)


def check_all(gcode: str, finished: list[tuple[tuple[float, float, float, float], float]],
              clearance: float) -> list[str]:
    """Problems in a joined job: after piece k's last layer (its transition marker, `_done_marker`), any move below
    its top within `clearance` of its XY box (the toolhead would hit the finished piece). `finished`: (box, top) of
    every piece but the last, in print order. [] when none."""
    problems: list[str] = []
    done: list[tuple[tuple[float, float, float, float], float, int]] = []
    last = -1
    for n, ln, x, y, z in _samples(gcode.splitlines()):
        if math.isnan(x):
            if ln.startswith("; ===== pokefit splice: piece ") and " done" in ln and len(done) < len(finished):
                k = len(done)
                done.append((finished[k][0], finished[k][1], k + 1))
            continue
        if n == last:
            continue                # one problem per line
        for box, top, num in done:
            if z < top + 0.5 and _distance(box, x, y) < clearance:
                problems.append(f"line {n}: ({x:.1f}, {y:.1f}, z {z:.2f}) within {clearance:.0f} mm of piece {num}")
                last = n
                break
        if len(problems) >= 20:
            break
    return problems


def shortfall(body: Iterable[str], finished: list[tuple[tuple[float, float, float, float], float]],
              clearance: float) -> float:
    """How much nearer than `clearance` a piece's own G-code (`body`, sliced alone) comes to the finished pieces'
    boxes below their tops (`check_all`'s rule, every move: travels and wipes reach past the extrusion); 0 when
    it keeps clear. `_slice_spliced` moves the piece along the row by this much."""
    worst = 0.0
    for _, _, x, y, z in _samples(body):
        if math.isnan(x):
            continue
        for box, top in finished:
            if z < top + 0.5:
                worst = max(worst, clearance - _distance(box, x, y))
    return worst


def check(gcode: str, a_box: tuple[float, float, float, float], a_top: float, clearance: float) -> list[str]:
    """`check_all` of a two-piece job: piece A's box and top."""
    return check_all(gcode, [(a_box, a_top)], clearance)
