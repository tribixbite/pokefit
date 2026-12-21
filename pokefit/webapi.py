"""The pokefit engine as called from the browser (Pyodide in a Web Worker).

Mirrors the local server's JSON API (server.py) without HTTP: the worker
passes JSON strings and file bytes in, and gets JSON strings and bytes back.
Sessions live in memory; files are written to Pyodide's in-memory filesystem.
Bambu slicing needs a slicer: the local version (`python -m pokefit serve`)
runs Bambu Studio; the site hands `print_project`'s file to a beambam daemon
on the user's own machine (`web/src/beambam.ts`), which slices and prints it.
The page reads the printer from that daemon too and passes its state report
in (`set_printer`), so colours match the loaded spools as in the local version.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from .pipeline import (Params, Session, analyse, app_config, auto_simplify, colour_split_groups, export, inlet_advice, limb_region, open_session, pick, pieces_of_colour, weak_points,
                       pose_estimate, pose_for_face, pose_savings, pose_search_start, pose_search_step,
                       print_project as _print_project, reopened,
                       prepare_paint, preview_faces, preview_glb, safe_stem, split_by_colour, steel_table)
from .presets import PresetLibrary, load_settings_file
from .printer import PLATE_MARKERS, AmsSlot, ams_slots, plate_id, print_progress as _print_progress, track_switch

WORK = Path("/tmp/pokefit")
_sessions: dict[str, Session] = {}
_reference: dict | None = None          # the user's own Bambu project settings, if they loaded one
_reference_name = ""
_presets = PresetLibrary()              # imported Bambu presets (no system profiles in the browser)
_ball_model: Path | None = None         # the user's copy of the ball model (for the steel seat shell)
_ams: list[AmsSlot] | None = None       # the printer's loaded filaments, read by the page from beambam
_track_switch = False                   # ... and whether a Filament Track Switch feeds either nozzle
_plate_id: str | None = None            # ... and the build plate marker it read (printer.plate_id)
_reference_path: Path | None = None     # the file the user's project came from (for "Download the updated project")


def _dump(o: Any) -> str:
    import numpy as np

    def default(x: Any) -> Any:
        if isinstance(x, (np.floating, np.integer)):
            return x.item()
        if isinstance(x, np.ndarray):
            return x.tolist()
        if isinstance(x, Path):
            return str(x)
        raise TypeError(f"not JSON serialisable: {type(x).__name__}")

    return json.dumps(o, default=default)


def _raw(data: Any) -> bytes:
    """Bytes from a JS Uint8Array / ArrayBuffer proxy (or Python bytes in tests)."""
    return data.to_bytes() if hasattr(data, "to_bytes") else bytes(data)


def _session(sid: str) -> Session:
    if sid not in _sessions:
        raise KeyError("Unknown session — load a file first.")
    return _sessions[sid]


def config() -> str:
    return _dump({**app_config(None, _reference, _reference_name, _presets, _ams), "engine": "browser",
                  "track_switch": _track_switch, "printer_plate": _plate_id,
                  "printer_plate_name": PLATE_MARKERS.get(_plate_id or "")})


def set_printer(state_json: str) -> str:
    """Match colours to the printer's loaded spools: `state_json` is its state report as the beambam daemon
    sends it (`GET /state`); "" forgets them (back to the project's slots). The config, with `ams`."""
    global _ams, _track_switch, _plate_id
    if not state_json:
        _ams, _track_switch, _plate_id = None, False, None
    else:
        state = json.loads(state_json)
        slots = ams_slots(state)
        if not slots:
            raise ValueError("The printer reports no loaded filament.")
        _ams, _track_switch, _plate_id = slots, track_switch(state), plate_id(state)
    for s in _sessions.values():
        s.ams, s.track_switch = _ams, _track_switch
    return config()


def load(name: str, data: Any, params_json: str = "{}", quick: bool = False) -> str:
    """Open an uploaded .3mf / .stl / .obj / .glb (bytes) and analyse it with the UI's settings (simplified as
    they ask), so the first analysis is the one shown. `quick`: without the printability checks (`analyse`)."""
    params = Params.from_dict(json.loads(params_json))
    folder = WORK / uuid.uuid4().hex[:8]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(name).name
    path.write_bytes(_raw(data))
    s = open_session(path, work_dir=folder / "work", simplify=params.simplify)
    if _reference is not None:
        s.reference = _reference
    s.presets = _presets
    s.ams, s.track_switch = _ams, _track_switch
    _sessions[s.id] = s
    params = reopened(s, auto_simplify(s, params))
    rep, _ = analyse(s, params, printing=not quick)
    return _dump({"session": s.id, "file": path.name, "report": rep.to_dict()})


def set_reference(name: str, data: Any) -> str:
    """Use the user's own Bambu project (filament slots, printer settings) or add exported presets."""
    global _reference, _reference_name, _reference_path
    path = WORK / "reference" / Path(name).name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_raw(data))
    ref = load_settings_file(path, _presets)
    if ref is not None:
        _reference, _reference_name, _reference_path = ref, path.name, path
        for s in _sessions.values():
            s.reference = _reference
    return config()


def adopt_printer(bed_type: str = "") -> str:
    """The project's filament i becomes the printer's AMS tray i (projectsync.adopt), and its plate `bed_type`
    if given: for this visit's slices and exports. The config, whose `project_sync` then matches."""
    global _reference, _reference_name
    from .pipeline import DEFAULT_REFERENCE, reference_settings
    from .projectsync import adopt
    if not _ams:
        raise ValueError("Connect to beambam first: the printer's spools are not read.")
    ref = _reference if _reference is not None else reference_settings(DEFAULT_REFERENCE)
    _reference = adopt(ref, _ams, None, bed_type or None)
    base = _reference_name or DEFAULT_REFERENCE.name
    _reference_name = base if base.endswith(" (printer's filaments)") else f"{base} (printer's filaments)"
    for s in _sessions.values():
        s.reference = _reference
    return config()


def updated_project() -> tuple[str, bytes]:
    """The project with the filament list (and plate) now in use, to keep: a copy of the user's .3mf with these
    settings, else a project .json (projectsync.updated_project)."""
    from .pipeline import DEFAULT_REFERENCE, reference_settings
    from .projectsync import updated_project as _updated
    ref = _reference if _reference is not None else reference_settings(DEFAULT_REFERENCE)
    name = (_reference_name or DEFAULT_REFERENCE.name).replace(" (printer's filaments)", "")
    return _updated(_reference_path, ref, name)


def set_ball_model(name: str, data: Any) -> str:
    """Accept the user's copy of the ball model so exports include the steel seat shell."""
    global _ball_model
    from .pipeline import _shell_mesh
    path = WORK / "ball" / Path(name).name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_raw(data))
    _shell_mesh(path)                     # raises if it has no 0_ball_shell object
    _ball_model = path
    return _dump({"ok": True, "name": path.name})


def run_analyse(sid: str, params_json: str, quick: bool = False) -> str:
    """Analyse with the UI's settings; `quick`: the printability checks only if cached (`analyse(printing=)`)."""
    rep, _ = analyse(_session(sid), Params.from_dict(json.loads(params_json)), printing=not quick)
    return _dump(rep.to_dict())


def steels(sid: str, params_json: str) -> str:
    return _dump(steel_table(_session(sid), Params.from_dict(json.loads(params_json))))


def _regions(regions_json: str) -> tuple[str, float] | None:
    reg = json.loads(regions_json)
    return (str(reg.get("mode", "part")), float(reg.get("angle", 15.0))) if isinstance(reg, dict) else None


def preview(sid: str, params_json: str, regions_json: str = "null") -> bytes:
    """GLB of the figure (one uncoloured mesh per part); `regions_json` {mode, angle}: the unclipped parts."""
    return preview_glb(_session(sid), Params.from_dict(json.loads(params_json)), _regions(regions_json))


def faces(sid: str, params_json: str, regions_json: str = "null") -> str:
    """The preview's face colours (`preview_faces`): {signature, colours, parts}."""
    return _dump(preview_faces(_session(sid), Params.from_dict(json.loads(params_json)), _regions(regions_json)))


def pick_face(sid: str, params_json: str, req_json: str) -> str:
    """The triangle under a tap: req = {point, normal, mode, angle, radius, stroke?, mirror?, grow?, level?,
    stamp_axes?} (figure frame, scale 1)."""
    req = json.loads(req_json)
    return _dump(pick(_session(sid), Params.from_dict(json.loads(params_json)), req["point"], req.get("normal"),
                      str(req.get("mode", "part")), float(req.get("angle", 15.0)), float(req.get("radius", 0.0)),
                      req.get("stroke"), bool(req.get("mirror", False)), float(req.get("grow", 0.0)),
                      int(req.get("level", 0)),
                      [float(v) for v in req["stamp_axes"]] if req.get("stamp_axes") else None))


def paint_prepare(sid: str, params_json: str, req_json: str) -> str:
    """Build the tap structures (`pipeline.prepare_paint`) when painting starts: req = {mode, angle, mirror?}."""
    req = json.loads(req_json)
    return _dump(prepare_paint(_session(sid), Params.from_dict(json.loads(params_json)),
                               str(req.get("mode", "part")), float(req.get("angle", 15.0)),
                               bool(req.get("mirror", False))))


def limb(sid: str, params_json: str, req_json: str) -> str:
    """The limb under a tap (`pipeline.limb_region`): req = {point, normal, angle?} or {part, face, angle?}."""
    req = json.loads(req_json)
    at = (int(req["part"]), int(req["face"])) if "part" in req else None
    return _dump(limb_region(_session(sid), Params.from_dict(json.loads(params_json)), req.get("point"),
                             req.get("normal"), float(req.get("angle", 15.0)), at))


def weak(sid: str, params_json: str) -> str:
    """Thin features graded by how hard a push snaps them (`pipeline.weak_points`)."""
    return _dump(weak_points(_session(sid), Params.from_dict(json.loads(params_json))))


def inlets(sid: str, params_json: str, req_json: str) -> str:
    """Spools sharing a track-switch inlet across the nozzles, and the ways round it (`pipeline.inlet_advice`):
    req = {slots, nozzles}."""
    req = json.loads(req_json)
    return _dump(inlet_advice(_session(sid), Params.from_dict(json.loads(params_json)),
                              [int(x) for x in req.get("slots") or []],
                              [int(x) for x in req["nozzles"]] if req.get("nozzles") else None))


def pose(sid: str, params_json: str, req_json: str) -> str:
    """The predicted time of a print pose (`pipeline.pose_estimate`): req = {turn: [rx, ry, rz] | null, quick,
    sliced: the turn of the user's slice | null}."""
    req = json.loads(req_json)
    turn = [float(v) for v in req["turn"]] if req.get("turn") is not None else None
    sliced = [float(v) for v in req["sliced"]] if req.get("sliced") is not None else None
    return _dump(pose_estimate(_session(sid), Params.from_dict(json.loads(params_json)), turn, bool(req.get("quick")),
                               sliced))


def pose_search(sid: str, params_json: str) -> str:
    """Start the "Fastest" pose search (`pipeline.pose_search_start`): {search: id}."""
    return _dump(pose_search_start(_session(sid), Params.from_dict(json.loads(params_json))))


def pose_search_next(sid: str, search_id: str, budget_ms: int | None = None) -> str:
    """One step of a pose search (`pipeline.pose_search_step`), about `budget_ms` long."""
    return _dump(pose_search_step(_session(sid), search_id, budget_ms))


def pose_face(sid: str, params_json: str, req_json: str) -> str:
    """"Lay a face down" (`pipeline.pose_for_face`): req = {point, normal} (figure frame, scale 1)."""
    req = json.loads(req_json)
    normal = [float(v) for v in req["normal"]] if req.get("normal") is not None else None
    return _dump(pose_for_face(_session(sid), Params.from_dict(json.loads(params_json)),
                               [float(v) for v in req["point"]], normal))


def pose_save(sid: str, params_json: str, req_json: str) -> str:
    """What would make a pose print faster, each way with its time (`pipeline.pose_savings`):
    req = {turn, slots, nozzles} (each may be null)."""
    req = json.loads(req_json)
    turn = [float(v) for v in req["turn"]] if req.get("turn") is not None else None
    slots = [int(x) for x in req["slots"]] if req.get("slots") is not None else None
    nozzles = [int(x) for x in req["nozzles"]] if req.get("nozzles") else None
    return _dump(pose_savings(_session(sid), Params.from_dict(json.loads(params_json)), turn, slots, nozzles))


def colour_pieces(sid: str, params_json: str, req_json: str) -> str:
    """The connected patches of one colour (`pipeline.pieces_of_colour`): req = {filament}."""
    req = json.loads(req_json)
    return _dump(pieces_of_colour(_session(sid), Params.from_dict(json.loads(params_json)), int(req["filament"])))


def split_groups(sid: str, params_json: str) -> str:
    """What "Split by colour" offers (`pipeline.colour_split_groups`)."""
    return _dump(colour_split_groups(_session(sid), Params.from_dict(json.loads(params_json))))


def split(sid: str, params_json: str, groups_json: str) -> tuple[str, list[tuple[str, bytes]]]:
    """The figure cut into pieces by colour (`pipeline.split_by_colour`): (result JSON, [(file name, bytes)])."""
    s = _session(sid)
    out = WORK / "out" / uuid.uuid4().hex[:8]
    groups = [[int(c) for c in g] for g in json.loads(groups_json)]
    res = split_by_colour(s, Params.from_dict(json.loads(params_json)), groups, out)
    f = Path(res["file"])
    return _dump(res), [(f.name, f.read_bytes())]


def run_export(sid: str, params_json: str) -> tuple[str, list[tuple[str, bytes]]]:
    """(result JSON, [(file name, bytes)]) — the files are offered as downloads by the page."""
    s = _session(sid)
    out = WORK / "out" / uuid.uuid4().hex[:8] / safe_stem(s.project.path.name)
    res = export(s, Params.from_dict(json.loads(params_json)), out, ball_model=_ball_model)
    files = [Path(p) for p in (res["figure_3mf"], res["import_3mf"], res["colour_stl"], res["shell_stl"], res["report"]) if p]
    return _dump(res), [(f.name, f.read_bytes()) for f in files]


def print_progress(state_json: str) -> str:
    """What the printer is doing (`printer.print_progress`) from the daemon's state report."""
    return _dump(_print_progress(json.loads(state_json)).to_dict())


def print_project(sid: str, params_json: str) -> tuple[str, list[tuple[str, bytes]]]:
    """The project for beambam to slice and print (`pipeline.print_project`): ({"name", "ams_slots", "ams_guessed"} JSON,
    [(file name, bytes)])."""
    s = _session(sid)
    res = _print_project(s, Params.from_dict(json.loads(params_json)), WORK / "print" / uuid.uuid4().hex[:8])
    f = Path(res["file"])
    return _dump({"name": f.name, "ams_slots": res["ams_slots"], "ams_guessed": res["ams_guessed"],
                  "ams_notes": res["ams_notes"]}), [(f.name, f.read_bytes())]
