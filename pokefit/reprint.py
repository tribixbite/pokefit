"""Reprint a past print with changes: other colours, more or fewer copies, printed by object or by layer.

A print file a printer keeps (`.gcode.3mf` in its `cache/` folder, sent by Bambu Studio, Handy or the cloud) holds
the G-code and the project's settings but usually no mesh (its `3D/3dmodel.model` is metadata only), so a reprint
takes the meshes from a source file (the MakerWorld design the print came from: `beambam cloud-pull-design`, or the
user's own project) and the settings from the print file: the plate prints as the last one did, with only what the
user changed.

`build_plate` writes a Bambu project of `CopySpec` copies (an object of the source, a count, a colour), each copy
its own object so a plate printed by object prints them in the order given (`print_order` reads the order back out
of the sliced G-code). By object, every copy but the last must stay under the gantry rod (`seqprint.clearance`).
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .model3mf import PlateObject, Project, plate_size, read_project, world_parts, write_objects
from .seqprint import clearance
from .slicer import _filaments_from

PLATE_MARGIN = 10.0        # mm kept clear round the plate's edge


@dataclass
class CopySpec:
    """`count` copies of the source's object `object_id`, printed in `colour` (filament `#RRGGBB`)."""
    object_id: str
    count: int
    colour: str


def print_file_settings(path: str | Path) -> dict:
    """The project settings a sliced print file (`.gcode.3mf`) was made with."""
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


def print_file_has_mesh(path: str | Path) -> bool:
    """Whether a print file carries its meshes (a project saved with G-code) or only G-code (a sent plate)."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if any(n.startswith("3D/Objects/") for n in names):
            return True
        return b"<vertices" in z.read("3D/3dmodel.model") if "3D/3dmodel.model" in names else False


def used_filament(settings_file: str | Path) -> int:
    """0-based index of the first filament a print file's plate really used (`slice_info.config`), else 0."""
    with zipfile.ZipFile(settings_file) as z:
        try:
            info = z.read("Metadata/slice_info.config").decode("utf-8", "replace")
        except KeyError:
            return 0
    m = re.search(r'<filament id="(\d+)"', info)
    return int(m.group(1)) - 1 if m else 0


def _standing(obj_parts: list) -> list:
    """Parts moved so the object's XY box centre is at the origin and its lowest point on z = 0."""
    v = np.vstack([p.vertices for p in obj_parts if len(p.vertices)])
    lo, hi = v.min(axis=0), v.max(axis=0)
    m = np.eye(4)
    m[:3, 3] = (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2])
    return [p.transformed(m) for p in obj_parts]


def build_plate(source: str | Path, copies: list[CopySpec], settings: dict, out_path: str | Path,
                by_object: bool = True, material: int = 0, title: str = "reprint") -> Path:
    """Write a Bambu project with `copies` of the source's objects on plate 1, each copy its own object, in the
    order given (by object, Bambu prints them in that order). Filaments: one per distinct colour, in order of first
    use, each a copy of `settings`' filament `material` (the one the last print used). Copies are laid in columns,
    front to back, then left to right (by object: `seqprint.clearance` apart, the gantry's reach; Bambu's arrange
    may move them). ValueError when a copy but the last is too tall to print by object, or they do not fit."""
    src: Project = read_project(source, as_written=True)
    colours: list[str] = []
    for c in copies:
        if c.colour.upper() not in colours:
            colours.append(c.colour.upper())
    st = _filaments_from(settings, [material] * len(colours), colours)
    st["print_sequence"] = "by object" if by_object else "by layer"
    gap, rod = clearance(st) if by_object else (6.0, float("inf"))
    objects: list[PlateObject] = []
    for spec in copies:
        parts = _standing(world_parts(src.object(spec.object_id)))
        name = src.object(spec.object_id).name
        for k in range(spec.count):
            objects.append(PlateObject(f"{name} {spec.colour.upper()} {k + 1}", colours.index(spec.colour.upper()) + 1,
                                       parts, []))
    if not objects:
        raise ValueError("no copies to print")
    boxes = []
    for o in objects:
        v = np.vstack([p.vertices for p in o.parts])
        boxes.append((float(np.ptp(v[:, 0])), float(np.ptp(v[:, 1])), float(v[:, 2].max())))
    for o, (_, _, h) in zip(objects[:-1], boxes[:-1]):
        if h > rod:
            raise ValueError(f"{o.name} is {h:.1f} mm tall: printed by object, every copy but the last must stay "
                             f"under the printer's {rod:.1f} mm clearance; print it by layer")
    w_plate, d_plate = plate_size(st)
    x, y, col_w = PLATE_MARGIN, PLATE_MARGIN, 0.0
    for o, (w, d, _) in zip(objects, boxes):
        if y + d > d_plate - PLATE_MARGIN:                  # next column
            x, y, col_w = x + col_w + gap, PLATE_MARGIN, 0.0
        if x + w > w_plate - PLATE_MARGIN:
            raise ValueError(f"{len(objects)} copies do not fit on the plate"
                             + (" printed by object (each needs the print head's clearance)" if by_object else ""))
        o.positions = [(x + w / 2, y + d / 2)]
        y += d + gap
        col_w = max(col_w, w)
    return write_objects(src, title, objects, out_path, st, None)


def print_order(print_file: str | Path) -> list[tuple[str, list[int]]]:
    """(object name, filaments it printed with) in the order a sliced print file prints its objects: the order of
    their first `; start printing object` block, filaments from the `T` commands inside each object's blocks."""
    with zipfile.ZipFile(print_file) as z:
        name = next(n for n in z.namelist() if re.fullmatch(r"Metadata/plate_\d+\.gcode", n))
        text = io.TextIOWrapper(z.open(name), encoding="utf-8", errors="replace")
        order: list[str] = []
        tools: dict[str, list[int]] = {}
        current: str | None = None
        tool = -1
        for line in text:
            if line.startswith("; start printing object"):
                m = re.search(r"unique label id: (\d+)", line)
                current = m.group(1) if m else line.strip()
                if current not in tools:
                    order.append(current)
                    tools[current] = []
                if tool >= 0 and tool not in tools[current]:
                    tools[current].append(tool)
            elif line.startswith("; stop printing object"):
                current = None
            else:
                m = re.match(r"T(\d+)\b", line)
                if m and int(m.group(1)) < 255:
                    tool = int(m.group(1))
                    if current is not None and tool not in tools[current]:
                        tools[current].append(tool)
    return [(o, tools[o]) for o in order]


def printed_counts(print_file: str | Path) -> dict[str, int]:
    """How many copies of each object name a print file's plate printed (`slice_info.config` objects; Bambu names a
    copy "<name>_1", "_2"... after the first, which count as the same object)."""
    with zipfile.ZipFile(print_file) as z:
        try:
            info = z.read("Metadata/slice_info.config").decode("utf-8", "replace")
        except KeyError:
            return {}
    counts: dict[str, int] = {}
    for m in re.finditer(r'<object [^>]*name="([^"]*)"[^>]*skipped="false"', info):
        name = re.sub(r"_\d+$", "", m.group(1))
        counts[name] = counts.get(name, 0) + 1
    return counts


def source_objects(source: str | Path, print_file: str | Path | None = None) -> list[dict]:
    """The source's objects for the reprint panel, identical ones (same name and triangle count) listed once:
    {id, name, faces, size [x, y, z] mm, count (copies the last print made, else 0), objects (all ids)}."""
    src = read_project(source, as_written=True)
    counts = printed_counts(print_file) if print_file else {}
    out: dict[tuple[str, int], dict] = {}
    for o in src.objects:
        key = (o.name, o.face_count)
        if key in out:
            out[key]["objects"].append(o.id)
            continue
        v = np.vstack([p.vertices for p in world_parts(o) if len(p.vertices)])
        out[key] = {"id": o.id, "name": o.name, "faces": o.face_count,
                    "size": [round(float(x), 1) for x in np.ptp(v, axis=0)],
                    "count": counts.get(o.name, 0), "objects": [o.id]}
    return list(out.values())


@dataclass
class Reprint:
    """A sliced reprint: Bambu's time and weight, the print file, and the objects in the order they print."""
    seconds: float
    grams: float
    grams_per_filament: list[float]
    colours: list[str]
    print_file: Path
    order: list[tuple[str, list[int]]]
    warnings: list[str]


def slice_reprint(source: str | Path, copies: list[CopySpec], settings: dict, out_dir: Path,
                  by_object: bool = True, material: int = 0, title: str = "reprint") -> Reprint:
    """`build_plate` then a Bambu Studio slice into `out_dir`; ValueError with Bambu's reason when it refuses."""
    from .slicer import slice_3mf
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", title).strip("_")[:60] or "reprint"
    plate = build_plate(source, copies, settings, out_dir / f"{stem}.3mf", by_object, material, title)
    res = slice_3mf(plate, work_dir=out_dir / "slice", export_name=f"{stem}.gcode.3mf")
    if not res.ok or not res.print_file:
        raise ValueError(f"Bambu Studio did not slice it: {res.error or '; '.join(res.warnings) or 'no print file'}")
    colours: list[str] = []
    for c in copies:
        if c.colour.upper() not in colours:
            colours.append(c.colour.upper())
    return Reprint(res.seconds, res.grams, res.grams_per_filament, colours, Path(res.print_file),
                   print_order(res.print_file), res.warnings)
