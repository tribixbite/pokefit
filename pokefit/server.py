"""Local web server: JSON API over the pipeline + the static web UI (web/dist).

stdlib only (ThreadingHTTPServer). Sessions live in memory; uploads and
outputs go under .pokefit_cache/ and pokefit_out/ next to the repo.

API (all JSON unless noted):
  GET  /api/config                         steel discs/washers, filament slots, defaults, slicer availability
  POST /api/load        body = file bytes, header X-Filename [, X-Params, X-Quick: 1] -> {session, report}
  POST /api/load_path   {path[, params, quick]}                            -> {session, report}
  POST /api/analyse     {session, params[, quick]} (quick: printability checks left for a second call) -> report
  POST /api/steels     {session, params}                          -> [steel rows: largest figure per catalogue steel]
  GET  /api/preview.glb ?session&object&rx&ry                      -> GLB (figure at scale 1)
  POST /api/preview     {session, params, regions?: {mode, angle}} -> GLB (one uncoloured mesh per part)
  POST /api/preview_faces {session, params, regions?}              -> {signature, colours, parts} (its face colours)
  POST /api/pick        {session, params, point, normal, mode, angle, radius, stroke?} -> {part, face, path, faces, ...}
  POST /api/paint_prepare {session, params, mode, angle} -> builds tap structures before the first tap
  POST /api/colour_pieces {session, params, filament} -> {pieces: [{part, face, area_mm2, faces}]}
  POST /api/split_groups {session, params} -> pipeline.colour_split_groups (the figure's colours, suggested pieces)
  POST /api/split {session, params, groups} -> pipeline.split_by_colour + {url} (a new 3MF of the pieces)
  POST /api/inlets {session, params, slots, nozzles} -> pipeline.inlet_advice (spools sharing a track-switch inlet)
  POST /api/pose {session, params, turn: [rx, ry, rz] | null, quick?} -> pipeline.pose_estimate (time of a print pose)
  POST /api/pose/search {session, params} -> {search}; POST /api/pose/search/step {session, search} -> progress
  POST /api/pose/savings {session, params, turn?, slots?, nozzles?} -> pipeline.pose_savings (what saves time)
  POST /api/pose/face {session, params, point, normal?} -> pipeline.pose_for_face (lay that flat area down)
  POST /api/weak_points {session, params} -> {scale, height_mm, points: [{grade, force_n, width_mm, ... part, face,
                          view_faces}], grades, probe_mm, seconds}
  POST /api/limb        {session, params, point, normal | part, face; angle?} -> {part, face, faces, share, length_mm, joined}
  POST /api/slice       {session, params, x10}                     -> {job}
  GET  /api/job         ?id                                        -> {state, result|error}
  POST /api/export      {session, params}                          -> {files: [{name, url}], ...}
  GET  /api/download    ?file                                      -> file bytes
  POST /api/printer     {clear?}                                   -> config (AMS read through beambam)
  POST /api/printer/status {}                                      -> {progress} (read-only)
  POST /api/printer/camera {on}                                    -> {url | null} (beambam camera child)
  POST /api/printer/control {action: pause|resume|stop}            -> {message} (changes the running print)
  POST /api/printer/print {file, slots, confirm?, accept_warnings?} -> preview (+ beambam mapping), or with confirm {job} (starts a print)
  POST /api/printer/history {limit?}                                -> {tasks, cloud, note, errors} (reads only)
  POST /api/printer/reprint_source {task}                          -> {job} -> {source, print_file, objects, colours}
  POST /api/printer/reprint {source, print_file?, copies, by_object, title} -> {job} -> sliced {file, seconds, grams, order}
"""
from __future__ import annotations

import base64
import json
import mimetypes
import re
import os
import sys
import threading
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from .pipeline import (CACHE_DIR, DEFAULT_REFERENCE, ROOT, Params, Session, analyse, app_config, auto_simplify, colour_split_groups, export, reopened,
                       inlet_advice, input_checks, limb_region, weak_points, pose_estimate, pose_for_face, pose_savings,
                       pose_search_start, pose_search_step,
                       open_session, pick, pieces_of_colour, prepare_paint, preview_faces, preview_glb, safe_stem,
                       slice_variants, split_by_colour, steel_table)
from . import reprint
from .gltf import GLTF_SUFFIXES
from .model3mf import read_project
from .presets import PresetLibrary, default_system_profiles, load_settings_file
from .printer import (CAMERA_PORT, CONTROL_VERBS, control_print, DAEMON_PORTS, AmsSlot, CameraProxy, PrinterError, ams_slots, beambam_command, beambam_url,
                      PlanChanged, confirm_plan, print_file_check, print_plan,
                      find_local_daemon, print_file_summary,
                      PLATE_MARKERS, plate_id, print_history, print_progress, pull_design, pull_printer_file,
                      read_state, send_print, track_switch)
from .slicer import find_exe, reference_settings
from .steel import CATALOGUE, DEFAULT_STEEL

WEB_DIST = ROOT / "web" / "dist"
OUT_DIR = ROOT / "pokefit_out"
UPLOAD_DIR = CACHE_DIR / "uploads"
MAX_UPLOAD = 300 * 1024 * 1024

_sessions: dict[str, Session] = {}
_locks: dict[str, threading.Lock] = {}
_jobs: dict[str, dict[str, Any]] = {}
_registry_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _session(sid: str | None) -> tuple[Session, threading.Lock]:
    if not sid or sid not in _sessions:
        raise ApiError(404, "Unknown session — load a file first.")
    return _sessions[sid], _locks[sid]


def _register(s: Session) -> None:
    with _registry_lock:
        _sessions[s.id] = s
        _locks[s.id] = threading.Lock()


def _params(body: dict[str, Any]) -> Params:
    try:
        return Params.from_dict(body.get("params") or {})
    except (TypeError, ValueError) as exc:
        raise ApiError(400, f"bad params: {exc}") from exc


def _regions(body: dict[str, Any]) -> tuple[str, float] | None:
    """A preview request's "show regions" view: (colorize mode, angle), or None."""
    reg = body.get("regions")
    try:
        return (str(reg.get("mode", "part")), float(reg.get("angle", 15.0))) if isinstance(reg, dict) else None
    except (TypeError, ValueError) as exc:
        raise ApiError(400, f"bad regions: {exc}") from exc


def _load(path: Path, params: Params | None = None, quick: bool = False) -> dict[str, Any]:
    """Open a file and analyse it with `params` (the UI's settings, so the first analysis is the one it shows;
    default settings when None), simplified as they ask. `quick`: without the printability checks (`analyse`)."""
    params = params or Params()
    try:
        s = open_session(path, simplify=params.simplify)
    except Exception as exc:  # noqa: BLE001 — bad zip, bad XML, no objects...: all are "unreadable file"
        traceback.print_exc()
        raise ApiError(400, f"Cannot read {path.name}: {type(exc).__name__}: {exc}") from exc
    if _reference is not None:
        s.reference = _reference
    s.presets = _presets
    s.ams, s.track_switch = _ams, _track_switch
    _register(s)
    params = reopened(s, auto_simplify(s, params))
    with _locks[s.id]:
        rep, _ = analyse(s, params, printing=not quick)
    return {"session": s.id, "file": path.name, "report": rep.to_dict()}


# The user's own Bambu project (filament slots + printer settings), once they load one.
_reference: dict | None = None
_reference_name = ""
# Bambu presets the user imported (.bbscfg / .bbsflmt / presets .zip); inherits resolve against the
# installed Bambu Studio's system profiles.
_presets = PresetLibrary(system=default_system_profiles())
_ams: list[AmsSlot] | None = None        # the printer's loaded filaments, once read (POST /api/printer)
_track_switch = False                     # ... and whether a Filament Track Switch routes them to either nozzle
_plate_id: str | None = None              # ... and the build plate marker it read (printer.plate_id)
_reference_path: Path | None = None       # the file the user's project came from ("Download the updated project")
_camera = CameraProxy()                   # live view, started on demand (POST /api/printer/camera)


def _config() -> dict[str, Any]:
    exe = find_exe()
    from .imageto3d import Comfy
    return {**app_config(str(exe) if exe else None, _reference, _reference_name, _presets, _ams), "engine": "local",
            "photos": Comfy(COMFY_URL).alive(timeout=1.5), "printer_link": beambam_command() is not None or beambam_url() is not None,
            "track_switch": _track_switch, "printer_plate": _plate_id,
            "printer_plate_name": PLATE_MARKERS.get(_plate_id or "")}


def _run_job(job_id: str, fn: Any) -> None:
    try:
        _jobs[job_id].update(state="done", result=fn())
    except Exception as exc:  # noqa: BLE001 — reported to the UI, never crashes the server
        _jobs[job_id].update(state="error", error=f"{type(exc).__name__}: {exc}")
        traceback.print_exc()


def _start_job(fn: Any, jid: str | None = None) -> str:
    jid = jid or uuid.uuid4().hex[:10]
    _jobs.setdefault(jid, {}).update(state="running")
    threading.Thread(target=_run_job, args=(jid, fn), daemon=True).start()
    return jid


# Photos -> 3D: a local ComfyUI with Pixal3D (pokefit/imageto3d.py, AGENTS.md "Photos to 3D").
COMFY_URL = os.environ.get("POKEFIT_COMFY", "http://127.0.0.1:8188")


REPRINT_DIR = OUT_DIR / "reprint"


def _out_file(rel: str, suffixes: tuple[str, ...]) -> Path:
    """A file under the output folder named by the page (path-traversal guarded)."""
    f = (OUT_DIR / rel).resolve()
    if not rel or not f.is_relative_to(OUT_DIR.resolve()) or not f.is_file() or not f.name.endswith(suffixes):
        raise ApiError(404, f"no such file: {rel}")
    return f


def _reprint_source(task: dict[str, Any]) -> dict[str, Any]:
    """Download a history entry's print file (settings) and, when it holds no mesh, its MakerWorld design (kept per
    design: Bambu puts a captcha in front of quick repeated downloads). ValueError when no mesh can be had."""
    key = re.sub(r"[^\w.-]+", "_", str(task.get("id") or task.get("title") or "print"))[:60]
    folder = REPRINT_DIR / key
    print_file: Path | None = None
    remote = str(task.get("printer_file") or "")
    if remote:
        print_file = folder / "printed.gcode.3mf"
        if not print_file.is_file():
            pull_printer_file(remote, print_file)
    source: Path | None = print_file if print_file and reprint.print_file_has_mesh(print_file) else None
    design_id = int(task.get("design_id") or 0)
    if source is None and design_id:
        cached = sorted((REPRINT_DIR / "designs" / str(design_id)).glob("*.3mf"))
        source = cached[0] if cached else pull_design(design_id, REPRINT_DIR / "designs" / str(design_id))
    if source is None:
        raise ValueError("this print's file holds only G-code and it names no MakerWorld design: open the model it "
                         "was made from to print it again")
    colours = [str(c) for c in task.get("colours") or []]
    rel = (lambda f: str(f.relative_to(OUT_DIR)).replace("\\", "/"))
    return {"source": rel(source), "source_name": source.name, "print_file": rel(print_file) if print_file else "",
            "objects": reprint.source_objects(source, print_file), "colours": colours,
            "title": str(task.get("title") or source.stem)}


class Handler(BaseHTTPRequestHandler):
    server_version = "pokefit/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter console: errors only
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)

    # -------------------------------------------------------------- helpers
    def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, default=_jsonable).encode("utf-8"), "application/json")

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_UPLOAD:
            raise ApiError(413, f"File too large ({n / 1e6:.0f} MB > {MAX_UPLOAD / 1e6:.0f} MB).")
        return self.rfile.read(n) if n else b""

    def _json_body(self) -> dict[str, Any]:
        try:
            data = json.loads(self._body() or b"{}")
        except json.JSONDecodeError as exc:
            raise ApiError(400, f"bad JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "JSON object expected")
        return data

    def _dispatch(self, method: str) -> None:
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path.startswith("/api/"):
                handler = getattr(self, f"{method}_{url.path[5:].replace('.', '_').replace('/', '_')}", None)
                if handler is None:
                    raise ApiError(404, f"no API {method.upper()} {url.path}")
                handler(q)
            elif method == "get":
                self._static(url.path)
            else:
                raise ApiError(405, "method not allowed")
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("get")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("post")

    # -------------------------------------------------------------- static
    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        f = (WEB_DIST / rel).resolve()
        if not str(f).startswith(str(WEB_DIST.resolve())) or not f.is_file():
            if "." not in rel.rsplit("/", 1)[-1]:
                f = WEB_DIST / "index.html"
            else:
                raise ApiError(404, "not found")
        if not f.exists():
            raise ApiError(500, "web UI not built: run `bun install && bun run build` in web/")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if f.suffix == ".js":
            ctype = "text/javascript"
        self._send(200, f.read_bytes(), ctype)

    # -------------------------------------------------------------- API
    def get_config(self, q: dict[str, str]) -> None:
        self._json(_config())

    def post_load(self, q: dict[str, str]) -> None:
        name = Path(unquote(self.headers.get("X-Filename") or "upload.3mf")).name
        if Path(name).suffix.lower() not in (".3mf", ".stl", ".obj", *GLTF_SUFFIXES):
            raise ApiError(400, "Supported files: .3mf, .stl, .obj, .glb, .gltf")
        data = self._body()
        if not data:
            raise ApiError(400, "empty upload")
        d = UPLOAD_DIR / uuid.uuid4().hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        path = d / name
        path.write_bytes(data)
        raw = self.headers.get("X-Params")
        try:
            params = _params({"params": json.loads(unquote(raw))}) if raw else None
        except json.JSONDecodeError as exc:
            raise ApiError(400, f"bad X-Params: {exc}") from exc
        self._json(_load(path, params, quick=self.headers.get("X-Quick") == "1"))

    def post_reference(self, q: dict[str, str]) -> None:
        """Use the user's own Bambu project (filament slots, printer settings) or add exported presets."""
        global _reference, _reference_name, _reference_path
        name = Path(unquote(self.headers.get("X-Filename") or "project.3mf")).name
        d = UPLOAD_DIR / "reference"
        d.mkdir(parents=True, exist_ok=True)
        path = d / name
        path.write_bytes(self._body())
        try:
            ref = load_settings_file(path, _presets)
        except Exception as exc:  # noqa: BLE001 — any unreadable project is a 400
            raise ApiError(400, f"Cannot read {name}: {exc}") from exc
        if ref is not None:
            _reference, _reference_name, _reference_path = ref, name, path
            with _registry_lock:
                for s in _sessions.values():
                    s.reference = ref
        self._json(_config())

    def post_photos(self, q: dict[str, str]) -> None:
        """Photos of a figure (base64, by view) -> a coloured GLB via ComfyUI, then loaded like a file.

        Runs as a job (minutes); its `progress` says what it is doing."""
        from .imageto3d import VIEWS, GenOptions, photo_to_glb, photos_to_glb
        body = self._json_body()
        views = body.get("views") or {}
        # "clean": 1-3 ordinary photos (stock, off-angle, in a ball) to redraw as views first (photoclean.py).
        noisy = body.get("clean") or []
        if not isinstance(views, dict) or not isinstance(noisy, list) or len(noisy) > 3:
            raise ApiError(400, "views must be an object and clean a list of up to 3 photos")
        if not (views.get("front") or views.get("photo") or noisy):
            raise ApiError(400, "a front photo (or one photo from any angle, or ordinary photos to clean) is required")
        d = UPLOAD_DIR / f"photos_{uuid.uuid4().hex[:8]}"
        d.mkdir(parents=True, exist_ok=True)

        def save(key: str, data: Any) -> Path:
            raw = str(data).split(",", 1)[-1]          # a data: URL or bare base64
            try:
                (d / f"{key}.png").write_bytes(base64.b64decode(raw))
            except ValueError as exc:
                raise ApiError(400, f"{key} photo is not base64 image data") from exc
            return d / f"{key}.png"

        photos = {v: save(v, views[v]) for v in (*VIEWS, "photo") if views.get(v)}
        noisy_files = [save(f"noisy{i}", x) for i, x in enumerate(noisy)]
        name = safe_stem(str(body.get("name") or "figure")) or "figure"
        jid = uuid.uuid4().hex[:10]
        _jobs[jid] = {"state": "running", "progress": "starting"}

        def log(text: str) -> None:
            _jobs[jid]["progress"] = text.strip()

        try:      # generation options (imageto3d.GenOptions), checked before the job starts
            opts = GenOptions.from_dict({"seed": body.get("seed"), **(body.get("options") or {})})
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"bad generation options: {exc}") from exc

        # False keeps the model's own colours instead of projecting the photos' (CLI --model-colours). Redrawn
        # views (clean) default to the model's: they do not register pixel-exactly with the mesh, and projecting
        # them gave the Charmander doubled eyes and highlight specks the model's own colours do not have.
        photo_colour = bool(body.get("photo_colour", not noisy))

        mirror = bool(body.get("mirror_right", True))

        def run() -> dict[str, Any]:
            if noisy_files:
                from .photoclean import CleanOptions, clean_photos, report
                copts = CleanOptions(seed=opts.seed, pose=bool(body.get("pose")),
                                     views=("left", "back") if mirror else ("left", "back", "right"))
                clean = clean_photos(noisy_files, d / "clean", url=COMFY_URL, opts=copts, log=log)
                rep = photos_to_glb(clean, d / f"{name}.glb", url=COMFY_URL, opts=opts, mirror_right=mirror,
                                    log=log, photo_colour=photo_colour)
                rep["clean"] = report(copts, clean)
            elif "photo" in photos and "front" not in photos:
                rep = photo_to_glb(photos["photo"], d / f"{name}.glb", url=COMFY_URL, opts=opts, log=log,
                                   photo_colour=photo_colour)
            else:
                rep = photos_to_glb({v: f for v, f in photos.items() if v != "photo"}, d / f"{name}.glb",
                                    url=COMFY_URL, opts=opts, mirror_right=mirror, log=log,
                                    photo_colour=photo_colour)
            log("fitting the figure")
            return {**_load(d / f"{name}.glb"), "photos": rep}
        self._json({"job": _start_job(run, jid)})

    def post_printer(self, q: dict[str, str]) -> None:
        """Read the printer's loaded AMS filaments through beambam; {"clear": true} forgets them."""
        global _ams, _track_switch, _plate_id
        if self._json_body().get("clear"):
            _ams, _track_switch, _plate_id = None, False, None
        else:
            try:
                state = read_state()
            except PrinterError as exc:
                raise ApiError(502, str(exc)) from exc
            slots = ams_slots(state)
            if not slots:
                raise ApiError(404, "The printer reports no loaded filament.")
            _ams, _track_switch, _plate_id = slots, track_switch(state), plate_id(state)
        with _registry_lock:
            for s in _sessions.values():
                s.ams, s.track_switch = _ams, _track_switch
        self._json(_config())

    def post_printer_adopt(self, q: dict[str, str]) -> None:
        """The project's filament list becomes the printer's AMS trays (and its plate `bed_type`, if given):
        projectsync.adopt, for this run's slices and exports."""
        global _reference, _reference_name
        from .projectsync import adopt
        if not _ams:
            raise ApiError(409, "Read the printer's AMS first (Use my printer's AMS).")
        bed = str(self._json_body().get("bed_type") or "") or None
        ref = _reference if _reference is not None else reference_settings(DEFAULT_REFERENCE)
        try:
            new = adopt(ref, _ams, _presets.system, bed)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from exc
        base = _reference_name or DEFAULT_REFERENCE.name
        _reference = new
        _reference_name = base if base.endswith(" (printer's filaments)") else f"{base} (printer's filaments)"
        with _registry_lock:
            for s in _sessions.values():
                s.reference = new
        self._json(_config())

    def post_project_updated(self, q: dict[str, str]) -> None:
        """The project as now in use, to download (projectsync.updated_project)."""
        from .projectsync import updated_project
        ref = _reference if _reference is not None else reference_settings(DEFAULT_REFERENCE)
        name, data = updated_project(_reference_path, ref,
                                     (_reference_name or DEFAULT_REFERENCE.name).replace(" (printer's filaments)", ""))
        ctype = "application/json" if name.endswith(".json") else "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
        self._send(200, data, ctype, {"Content-Disposition": f'attachment; filename="{name}"'})

    def post_printer_status(self, q: dict[str, str]) -> None:
        """What the printer is doing (state, progress, temperatures); read-only."""
        try:
            self._json({"progress": print_progress(read_state()).to_dict()})
        except PrinterError as exc:
            raise ApiError(502, str(exc)) from exc

    def post_printer_camera(self, q: dict[str, str]) -> None:
        """{"on": true} starts the live view (beambam camera) and returns its MJPEG URL; false stops it."""
        if not self._json_body().get("on"):
            _camera.stop()
            self._json({"url": None})
            return
        try:
            self._json({"url": _camera.start()})
        except PrinterError as exc:
            raise ApiError(502, str(exc)) from exc

    def post_printer_control(self, q: dict[str, str]) -> None:
        """Pause, resume or stop the running print: the card's buttons (Stop asks once more on the page)."""
        action = str(self._json_body().get("action") or "")
        if action not in CONTROL_VERBS:
            raise ApiError(400, f"action must be one of {', '.join(CONTROL_VERBS)}")
        try:
            self._json({"message": control_print(action)})
        except PrinterError as exc:
            raise ApiError(502, str(exc)) from exc

    def post_printer_print(self, q: dict[str, str]) -> None:
        """Send a sliced print file to the printer. Without `confirm`: what would print (each filament ->
        its AMS spool, the plate). With `confirm: true` (the user pressed "Start print"): upload and start it
        through beambam as a job. `file` is a Slice print file (under the output folder); `slots` the AMS
        slot per filament that Slice returned (`ams_slots`)."""
        body = self._json_body()
        f = (OUT_DIR / str(body.get("file") or "")).resolve()
        if not str(f).startswith(str(OUT_DIR.resolve())) or not f.is_file() or not f.name.endswith(".gcode.3mf"):
            raise ApiError(404, "no such print file: slice the figure first")
        try:
            slots = [int(x) for x in body.get("slots") or []]
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "slots must be AMS slot numbers") from exc
        summary = print_file_summary(f)
        if len(slots) != len(summary["filaments"]):
            raise ApiError(400, f"the file has {len(summary['filaments'])} filaments but {len(slots)} AMS slots were "
                                "given: read the printer's AMS, then slice again")
        by_slot = {a.slot: a for a in _ams or []}
        for fil, slot in zip(summary["filaments"], slots):
            a = by_slot.get(slot)
            fil["slot"] = slot
            fil["spool"] = a.to_dict() if a else None
        if not body.get("confirm"):
            # beambam's reading of the G-code (reads the file only) and its filament -> tray check against the
            # live AMS (reads the printer, changes nothing): both shown before "Start print".
            try:
                check: dict[str, Any] | None = print_file_check(f)
                check_error = ""
            except PrinterError as exc:
                check, check_error = None, str(exc)
            try:
                mapping: dict[str, Any] | None = print_plan(f, slots)
                mapping_error = ""
            except PrinterError as exc:
                mapping, mapping_error = None, str(exc)
            self._json({**summary, "file": body.get("file"), "name": f.name, "check": check,
                        "check_error": check_error, "mapping": mapping, "mapping_error": mapping_error})
            return
        # `accept_warnings`: the page showed beambam's mapping warnings and the user still pressed Start print.
        # `plan_digest`: the plan on screen then. It is planned again here, just before the start, and a changed
        # plan (spools, plate, file, new warnings) is refused: the OK covers only the warnings that were shown.
        accept = body.get("accept_warnings") is True
        digest = body.get("plan_digest")
        if accept and not (isinstance(digest, str) and digest):
            raise ApiError(400, "accepting beambam's warnings needs the plan they belong to (plan_digest): "
                                "check the spools again, then Start print")
        now: dict[str, Any] | None = None
        if isinstance(digest, str) and digest:
            try:
                now = confirm_plan(f, slots, digest)
            except PlanChanged as exc:
                raise ApiError(409, "The spools, the plate or the file changed since this check: look at it "
                                    "again, then Start print.") from exc
            except PrinterError as exc:
                raise ApiError(502, str(exc)) from exc
        bb_digest = (now or {}).get("beambam_digest")
        jid = uuid.uuid4().hex[:10]
        _jobs[jid] = {"state": "running", "progress": "uploading to the printer and starting"}
        self._json({"job": _start_job(lambda: {"output": send_print(f, slots, accept_warnings=accept,
                                                                    beambam_digest=bb_digest), **summary},
                                      jid)})

    def post_printer_history(self, q: dict[str, str]) -> None:
        """Past prints (Printer card "Print history"): the Bambu Cloud's list and the printer's own print files."""
        try:
            limit = max(1, min(100, int(self._json_body().get("limit") or 30)))
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "limit must be a number") from exc
        self._json(print_history(limit))

    def post_printer_reprint_source(self, q: dict[str, str]) -> None:
        """Fetch what a reprint of a history entry needs (a job: downloads): its print file off the printer (the
        settings it printed with) and, when that holds no mesh, its MakerWorld design (the meshes). Reads only."""
        task = self._json_body().get("task")
        if not isinstance(task, dict):
            raise ApiError(400, "task (a history entry) expected")
        self._json({"job": _start_job(lambda: _reprint_source(task))})

    def post_printer_reprint(self, q: dict[str, str]) -> None:
        """Slice a reprint (a job): `copies` [{object, count, colour}] of `source`'s objects on the settings of
        `print_file` (else the source's own), by object (in the order given) or by layer. The print file it makes
        goes to the Send to printer panel like any slice; nothing is sent here."""
        body = self._json_body()
        source = _out_file(str(body.get("source") or ""), (".3mf",))
        print_file = _out_file(str(body["print_file"]), (".gcode.3mf",)) if body.get("print_file") else None
        try:
            copies = [reprint.CopySpec(str(c["object"]), int(c["count"]), str(c["colour"]))
                      for c in body.get("copies") or [] if int(c["count"]) > 0]
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, "copies must be [{object, count, colour}]") from exc
        if not copies or any(not re.fullmatch(r"#[0-9A-Fa-f]{6}", c.colour) for c in copies):
            raise ApiError(400, "give at least one copy, each with a colour #RRGGBB")
        by_object = body.get("by_object") is not False
        title = str(body.get("title") or "reprint")[:80]

        def run() -> dict[str, Any]:
            settings = (reprint.print_file_settings(print_file) if print_file else
                        read_project(source, as_written=True).settings)
            if not settings:
                raise ValueError("the source carries no Bambu settings to print with")
            material = reprint.used_filament(print_file) if print_file else 0
            res = reprint.slice_reprint(source, copies, settings, source.parent / "out", by_object, material, title)
            rel = str(res.print_file.relative_to(OUT_DIR)).replace("\\", "/")
            return {"file": rel, "seconds": res.seconds, "grams": res.grams,
                    "grams_per_filament": res.grams_per_filament, "colours": res.colours,
                    "order": [{"object": o, "filaments": t} for o, t in res.order], "warnings": res.warnings,
                    "by_object": by_object, "url": "/api/download?file=" + quote(rel)}
        self._json({"job": _start_job(run)})

    def post_load_path(self, q: dict[str, str]) -> None:
        body = self._json_body()
        p = Path(str(body.get("path", ""))).expanduser()
        if not p.is_file():
            raise ApiError(404, f"no such file: {p}")
        self._json(_load(p, _params(body) if body.get("params") else None, quick=bool(body.get("quick"))))

    def post_analyse(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            rep, _ = analyse(s, params, printing=not body.get("quick"))
        self._json(rep.to_dict())

    def post_steels(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            input_checks(s, params)   # warm the per-object caches; the table itself only reads them
            s.unit_parts(params)
        self._json(steel_table(s, params))

    def get_preview_glb(self, q: dict[str, str]) -> None:
        s, lock = _session(q.get("session"))
        try:
            params = Params(object_id=q.get("object") or None, rotate_x=float(q.get("rx", 0)),
                            rotate_y=float(q.get("ry", 0)), rotate_z=float(q.get("rz", 0)))
        except ValueError as exc:
            raise ApiError(400, f"bad rotation: {exc}") from exc
        with lock:
            glb = preview_glb(s, params)
        self._send(200, glb, "model/gltf-binary")

    def post_preview(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            glb = preview_glb(s, params, _regions(body))
        self._send(200, glb, "model/gltf-binary")

    def post_preview_faces(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            res = preview_faces(s, params, _regions(body))
        self._json(res)

    def post_pick(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            point = [float(v) for v in body["point"]][:3]
            normal = [float(v) for v in body["normal"]][:3] if body.get("normal") else None
            mode, angle = str(body.get("mode", "part")), float(body.get("angle", 15.0))
            with lock:
                res = pick(s, params, point, normal, mode, angle, float(body.get("radius", 0.0)), body.get("stroke"),
                           bool(body.get("mirror", False)), float(body.get("grow", 0.0)), int(body.get("level", 0)),
                           [float(v) for v in body["stamp_axes"]] if body.get("stamp_axes") else None)
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, f"bad pick: {exc}") from exc
        self._json(res)

    def post_paint_prepare(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            res = prepare_paint(s, params, str(body.get("mode", "part")), float(body.get("angle", 15.0)),
                                bool(body.get("mirror", False)))
        self._json(res)

    def post_limb(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            at = (int(body["part"]), int(body["face"])) if "part" in body else None
            point = [float(v) for v in body["point"]][:3] if at is None else None
            normal = [float(v) for v in body["normal"]][:3] if body.get("normal") else None
            with lock:
                res = limb_region(s, params, point, normal, float(body.get("angle", 15.0)), at)
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, str(exc)) from exc
        self._json(res)

    def post_weak_points(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            res = weak_points(s, params)
        self._json(res)

    def post_inlets(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            slots = [int(x) for x in body.get("slots") or []]
            nozzles = [int(x) for x in body["nozzles"]] if body.get("nozzles") else None
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"bad request: {exc}") from exc
        with lock:
            res = inlet_advice(s, params, slots, nozzles)
        self._json(res)

    @staticmethod
    def _turn(body: dict[str, Any]) -> list[float] | None:
        """A request's pose turn: [rx, ry(, rz)] degrees or null (400 when malformed)."""
        t = body.get("turn")
        if t is None:
            return None
        try:
            return [float(v) for v in t]
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"bad turn: {exc}") from exc

    def post_pose(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        turn = self._turn(body)
        sliced = self._turn({"turn": body.get("sliced")})
        with lock:
            try:
                res = pose_estimate(s, params, turn, bool(body.get("quick")), sliced)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        self._json(res)

    def post_pose_search(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            try:
                res = pose_search_start(s, params)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        self._json(res)

    def post_pose_search_step(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        with lock:
            budget = body.get("budget_ms")
            res = pose_search_step(s, str(body.get("search") or ""),
                                   int(budget) if isinstance(budget, (int, float)) else None)
        self._json(res)

    def post_pose_savings(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        turn = self._turn(body)
        try:
            slots = [int(x) for x in body["slots"]] if body.get("slots") is not None else None
            nozzles = [int(x) for x in body["nozzles"]] if body.get("nozzles") else None
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"bad request: {exc}") from exc
        with lock:
            try:
                res = pose_savings(s, params, turn, slots, nozzles)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        self._json(res)

    def post_pose_face(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            point = [float(v) for v in body["point"]][:3]
            normal = [float(v) for v in body["normal"]][:3] if body.get("normal") else None
            with lock:
                res = pose_for_face(s, params, point, normal)
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, f"bad face: {exc}") from exc
        self._json(res)

    def post_colour_pieces(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            filament = int(body["filament"])
            with lock:
                res = pieces_of_colour(s, params, filament)
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, f"bad request: {exc}") from exc
        self._json(res)

    def post_split_groups(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        with lock:
            res = colour_split_groups(s, params)
        self._json(res)

    def post_split(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        try:
            groups = [[int(c) for c in g] for g in body["groups"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(400, f"bad groups: {exc}") from exc
        try:
            with lock:
                res = split_by_colour(s, params, groups, OUT_DIR / safe_stem(s.project.path.name))
        except ValueError as exc:
            raise ApiError(422, str(exc)) from exc
        f = Path(res["file"])
        res["url"] = "/api/download?file=" + quote(str(f.relative_to(OUT_DIR)).replace("\\", "/"))
        self._json(res)

    def post_slice(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        x10 = bool(body.get("x10", True))

        with lock:
            input_checks(s, params)
            s.unit_parts(params)

        def run() -> dict[str, Any]:
            res = slice_variants(s, params, x10=x10)
            # Offer the print file (.gcode.3mf) as a download next to the exports.
            if res.get("print_file"):
                src = Path(res["print_file"])
                # One directory per slice: a superseded slice still running must not overwrite the file a
                # newer one shows (and Start would upload). Written to a temp name, then moved in whole.
                dest = OUT_DIR / safe_stem(s.project.path.name) / uuid.uuid4().hex[:8] / src.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".part")
                tmp.write_bytes(src.read_bytes())
                tmp.replace(dest)
                rel = str(dest.relative_to(OUT_DIR)).replace("\\", "/")
                res["print_file"] = {"name": dest.name, "path": str(dest), "file": rel,
                                     "url": "/api/download?file=" + quote(rel)}
            return res
        self._json({"job": _start_job(run)})

    def get_job(self, q: dict[str, str]) -> None:
        job = _jobs.get(q.get("id", ""))
        if job is None:
            raise ApiError(404, "unknown job")
        self._json(job)

    def post_export(self, q: dict[str, str]) -> None:
        body = self._json_body()
        s, lock = _session(body.get("session"))
        params = _params(body)
        out = OUT_DIR / safe_stem(s.project.path.name)
        with lock:
            res = export(s, params, out)
        files = [Path(p) for p in (res["figure_3mf"], res["import_3mf"], res["colour_stl"], res["shell_stl"], res["report"]) if p]
        res["files"] = [{"name": f.name, "path": str(f),
                         "url": "/api/download?file=" + quote(str(f.relative_to(OUT_DIR)).replace("\\", "/"))}
                        for f in files]
        self._json(res)

    def get_download(self, q: dict[str, str]) -> None:
        f = (OUT_DIR / q.get("file", "")).resolve()
        if not str(f).startswith(str(OUT_DIR.resolve())) or not f.is_file():
            raise ApiError(404, "no such output file")
        self._send(200, f.read_bytes(), "application/octet-stream",
                   {"Content-Disposition": f'attachment; filename="{f.name}"'})


def _jsonable(o: Any) -> Any:
    import numpy as np
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, Path):
        return str(o)
    raise TypeError(f"not JSON serialisable: {type(o).__name__}")


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind a port that is already serving, and
    # requests then reach whichever one Windows picks: refuse instead ("address in use").
    allow_reuse_address = sys.platform != "win32"


def make_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    return _Server((host, port), Handler)


# Ports `serve` moves on to when its own is taken; never the camera proxy's or a beambam daemon's.
PORT_TRIES = 12
MAX_PORT = 65535          # highest TCP port: bind_free tries no further


def bind_free(host: str, port: int) -> ThreadingHTTPServer:
    """A server on `port`, or the next free port after it when that one is taken (a beambam daemon also defaults
    to 8765). Skips the camera proxy's and the daemon's ports."""
    if not 0 <= port <= MAX_PORT:
        raise OSError(f"port must be 0..{MAX_PORT} (0 = any free one), not {port}")
    skip = {CAMERA_PORT, *DAEMON_PORTS} - {port}
    last: OSError | None = None
    for p in range(port, min(port + PORT_TRIES, MAX_PORT + 1)):
        if p in skip:
            continue
        try:
            return make_server(host, p)
        except OSError as exc:
            last = exc
    raise OSError(f"no free port in {port}..{min(port + PORT_TRIES, MAX_PORT + 1) - 1}: {last}")


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    if not beambam_url():
        # A beambam daemon on this machine: use it (one printer read in 0.06 s, not a 2.3 s CLI call).
        found = find_local_daemon()
        if found:
            os.environ["POKEFIT_BEAMBAM_URL"] = found
            print(f"using the beambam daemon at {found} (set POKEFIT_BEAMBAM_URL to choose another)")
    httpd = bind_free(host, port)
    bound = httpd.server_address[1]
    if bound != port:
        print(f"port {port} is taken (a beambam daemon also defaults to it): using {bound}")
    url = f"http://{host}:{bound}/"
    print(f"pokefit UI at {url}  (Ctrl+C to stop)")
    if not (WEB_DIST / "index.html").exists():
        print("note: web UI not built yet — run `bun install && bun run build` in web/")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _camera.stop()                    # never leave ffmpeg streaming from the printer
        httpd.server_close()


if __name__ == "__main__":
    serve()
