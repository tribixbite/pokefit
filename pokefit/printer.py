"""The user's printer, read through beambam (github.com/tribixbite/beambam): which filaments are loaded.

beambam talks to Bambu printers over the LAN (signed MQTT, FTPS). Both projects are AGPL-3.0-or-later, but
pokefit does not import it (beambam lives in its own venv, and pokefit's engine also runs in the browser): it
runs its CLI as a separate program (`beambam status` prints the printer's full state report as JSON) and
reads the AMS block. Local version only; set `POKEFIT_BEAMBAM` to the beambam
command (e.g. `C:/git/beambam/.venv/Scripts/beambam.exe`) if it is not on PATH, and configure the
printer for beambam itself (`beambam init` / `~/.x2d/credentials`).

The loaded trays, in order — AMS A slots 1–4, B 1–4, … then the external spool — are what Bambu
Studio's "sync AMS" makes a project's filament list, so they serve as the slots the figure's colours
are matched to (`remap.match_slots`), and their colours can replace the figure's palette.

Two ways to reach beambam (both local-only):

* its CLI as a child process (default; `POKEFIT_BEAMBAM` or `beambam` on PATH): every call opens its own
  printer connection (`beambam status` ≈ 2.6 s);
* a running beambam daemon (`beambam daemon --http 127.0.0.1:8765`), when `POKEFIT_BEAMBAM_URL` is set or
  `pokefit serve` found one on this machine at start (`find_local_daemon`; `POKEFIT_BEAMBAM_TOKEN` for its
  `--auth-token`): one long-lived connection, `/state` answers from its
  cache in milliseconds, and printing goes through `POST /print/plan` + `POST /print`. The daemon must run on
  this machine, or files are first sent with `POST /print/upload`.

Printing is two steps either way: `print_plan` (beambam's filament -> tray check, touches nothing) is shown
to the user, and `send_print(..., accept_warnings=True)` only after they press "Start print" having seen its
warnings — beambam refuses a plan with warnings otherwise, and hard errors always.

Dual-nozzle printers (H2D, X2D): each AMS unit's `info` hex word holds, in bits 8-11, the nozzle it is
wired to (0 right, 1 left), or 0xE when a Filament Track Switch is installed and routes any unit to either
nozzle (`device.fila_switch` is then present; bambuddy's reading, matching the user's X2D: 4 units, all 0xE).
With the switch the filament-to-nozzle split is free, which is what `toolchange.plan` assumes; the CLI slice
measured identical with `has_filament_switcher` 0 or 1 (Manex Squirtle, 7 colours: 10.19 h / 145.7 g both),
but the CLI resets that setting to 0 unless passed as `--has-filament-switcher=1`, so both were probably sliced
without the switch. TODO: re-measure with the option.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from dataclasses import asdict, dataclass
from typing import Any

TIMEOUT_S = 30.0
POLL_S = 1.0                # daemon print-job poll interval


HT_UNIT = 128      # the first AMS HT unit's id (one tray each; its tray's slot number is the unit id)


@dataclass
class AmsSlot:
    slot: int          # global AMS slot index (unit × 4 + tray), the firmware's ams_mapping number; 254 = external
    label: str         # "A1".."D4", "Ext"
    colour: str        # "#RRGGBB"
    type: str          # "PETG", "PLA", ...
    name: str          # brand / sub-brand if the printer knows it
    extruder: int | None = None   # nozzle the unit feeds (firmware id: 0 right, 1 left); None = either / unknown
    filament_id: str = ""         # Bambu filament id of the spool (tray_info_idx, e.g. GFL99 = Generic PLA)
    inlet: int | None = None      # Filament Track Switch inlet the unit feeds (0/1); None without a switch

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PrinterError(RuntimeError):
    pass


def beambam_command() -> list[str] | None:
    """How to run beambam: `POKEFIT_BEAMBAM` (a command line) or `beambam` on PATH."""
    env = os.environ.get("POKEFIT_BEAMBAM")
    if env:
        if os.name != "nt":
            return shlex.split(env)
        # Windows: keep backslashes (non-POSIX split), then drop the quotes it leaves on each token.
        return [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'" else t for t in shlex.split(env, posix=False)]
    found = shutil.which("beambam")
    return [found] if found else None


def beambam_url() -> str | None:
    """The beambam daemon's HTTP address (`POKEFIT_BEAMBAM_URL`, e.g. http://127.0.0.1:8765), if set."""
    url = (os.environ.get("POKEFIT_BEAMBAM_URL") or "").strip().rstrip("/")
    return url or None


# Where a beambam daemon on this machine listens by default (`beambam daemon --http 127.0.0.1:8765`), and the port
# its plan moves it to (8780: `pokefit serve` also defaults to 8765).
DAEMON_PORTS = (8765, 8780)


def find_local_daemon(ports: tuple[int, ...] = DAEMON_PORTS, timeout: float = 0.5) -> str | None:
    """The URL of a beambam daemon answering on this machine without a token, else None. A daemon is ~40x faster
    than a `beambam` CLI call per printer read (0.06 s vs 2.3 s on the X2D) and slices; `pokefit serve` uses one
    it finds when `POKEFIT_BEAMBAM_URL` is not set. Recognised by `/healthz` carrying `capabilities` and
    `version` (a 503, printer quiet, still carries them). `POKEFIT_BEAMBAM_TOKEN`, when set, goes with the probe
    (later calls send it to the daemon found, so it must be one that accepts it); a daemon that refuses (401) is
    skipped. Chosen once, when `pokefit serve` starts: a daemon stopped later makes printer calls fail, not fall
    back to the CLI."""
    import urllib.error
    import urllib.request
    token = (os.environ.get("POKEFIT_BEAMBAM_TOKEN") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    for port in ports:
        url = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{url}/healthz", headers=headers),
                                        timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code != 503:
                continue
            body = exc.read()
        except (OSError, ValueError):
            continue
        try:
            info = json.loads(body)
        except ValueError:
            continue
        if isinstance(info, dict) and isinstance(info.get("capabilities"), list) and "version" in info:
            return url
    return None


def _daemon(method: str, path: str, body: Any = None, *, timeout: float = TIMEOUT_S,
            raw: bytes | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """One request to the beambam daemon; its JSON reply. A 4xx/5xx with a JSON `error` raises PrinterError
    with that message (the daemon's refusals are written for the user)."""
    import urllib.error
    import urllib.request
    url = beambam_url()
    if url is None:
        raise PrinterError("POKEFIT_BEAMBAM_URL is not set")
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={"Content-Type": "application/json" if raw is None
                                          else "application/octet-stream", **(headers or {})})
    token = os.environ.get("POKEFIT_BEAMBAM_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            reply = json.loads(exc.read() or b"{}")
        except ValueError:
            reply = {}
        if isinstance(reply, dict) and exc.code in (409, 422) and "filaments" in reply:
            return reply                              # a plan with errors is still an answer
        msg = reply.get("error") if isinstance(reply, dict) else None
        raise PrinterError(f"beambam daemon: {msg or exc}") from exc
    except (OSError, ValueError) as exc:
        raise PrinterError(f"beambam daemon at {url} not reachable ({exc}): start it with "
                           "`beambam daemon --http 127.0.0.1:8765` (or unset POKEFIT_BEAMBAM_URL), then restart pokefit serve "
                           "to use the CLI instead") from exc
    if not isinstance(reply, dict):
        raise PrinterError(f"beambam daemon sent no JSON object for {path}")
    return reply


def _daemon_is_local() -> bool:
    from urllib.parse import urlparse
    return (urlparse(beambam_url() or "").hostname or "") in ("127.0.0.1", "localhost", "::1")


def _daemon_file(path: Path) -> str:
    """The file path the daemon should read: this one when it runs here, else an uploaded copy."""
    if _daemon_is_local():
        return str(path.resolve())
    up = _daemon("POST", "/print/upload", raw=path.read_bytes(), timeout=PRINT_TIMEOUT_S,
                 headers={"X-Filename": path.name})
    return str(up["file"])


def read_state(timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """The printer's state report (the daemon's `/state`, else `beambam status`)."""
    if beambam_url():
        cached = _daemon("GET", "/state", timeout=timeout)
        if not cached.get("print"):
            raise PrinterError("the beambam daemon has no printer state yet (just started, or the printer is off)")
        return cached
    cmd = beambam_command()
    if cmd is None:
        raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
    try:
        # UTF-8 both ways: Windows would otherwise decode beambam's output as cp1252 (mangled dashes).
        out = subprocess.run([*cmd, "status"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrinterError(f"beambam status failed: {exc}") from exc
    if out.returncode != 0:
        raise PrinterError(f"beambam status failed ({out.returncode}): {(out.stderr or out.stdout).strip()[-400:]}")
    text = out.stdout
    start = text.find("{")                   # log lines may come first
    try:
        data = json.loads(text[start:]) if start >= 0 else None
    except ValueError as exc:
        raise PrinterError(f"beambam status printed no JSON state: {exc}") from exc
    if not isinstance(data, dict):
        raise PrinterError("beambam status printed no JSON state")
    return data


def _colour(raw: Any) -> str:
    c = str(raw or "").lstrip("#")
    return f"#{c[:6].upper()}" if len(c) >= 6 else ""


def _unit_extruder(info: Any) -> int | None:
    """The nozzle an AMS unit feeds, from its `info` hex word (bits 8-11); None if routed by a track switch."""
    try:
        nib = (int(str(info), 16) >> 8) & 0xF
    except ValueError:
        return None
    return nib if nib in (0, 1) else None


def _unit_inlet(info: Any) -> int | None:
    """The Filament Track Switch inlet an AMS unit feeds, from its `info` hex word (bits 24-27), for a unit routed by
    the switch (bits 8-11 = 0xE); None otherwise. On the user's X2D units A and C read 10001E03 (inlet 0), B and D
    11001E03 (inlet 1); the switch's report agreed (`device.fila_switch.in` = [515, -1]: C4 parked on inlet 0)."""
    try:
        word = int(str(info), 16)
    except ValueError:
        return None
    if (word >> 8) & 0xF != 0xE:
        return None
    nib = (word >> 24) & 0xF
    return nib if nib in (0, 1) else None


# TODO: without a switch, pass each colour's allowed nozzle (its matched slot's `extruder`) to
# `toolchange.plan(allowed=...)`; needs the firmware-id -> Bambu `filament_map` (1-based) side mapping verified.
# Build plate markers confirmed against a known plate -> Bambu Studio's `curr_bed_type`. No public table exists, so
# only checked markers are listed (P0301 = the SuperTack plate, an X2D owner's, 2026-11-26); the same table as
# beambam's filament_mapping.PLATE_MARKERS.
PLATE_MARKERS: dict[str, str] = {"P0301": "Supertack Plate"}


def plate_id(state: dict[str, Any]) -> str | None:
    """The build plate's marker id the printer read (X2D `device.plate.cur_id`, e.g. "P0301"), if it reports one."""
    pr = state.get("print") or state
    cur = ((pr.get("device") or {}).get("plate") or {}).get("cur_id")
    return str(cur) if cur else None


def plate_name(state: dict[str, Any]) -> str | None:
    """The plate on the printer as Bambu Studio names it (`curr_bed_type`), when its marker is a known one."""
    return PLATE_MARKERS.get(plate_id(state) or "")


def track_switch(state: dict[str, Any]) -> bool:
    """Whether a Filament Track Switch is installed (any AMS unit can feed either nozzle)."""
    pr = state.get("print") or state
    return isinstance((pr.get("device") or {}).get("fila_switch"), dict)


def ams_slots(state: dict[str, Any]) -> list[AmsSlot]:
    """Loaded trays in the printer's report, AMS units in order, then the external spool(s)."""
    pr = state.get("print") or state
    out: list[AmsSlot] = []
    for unit in sorted(((pr.get("ams") or {}).get("ams") or []), key=lambda u: int(u.get("id", 0))):
        u = int(unit.get("id", 0))
        ext, inlet = _unit_extruder(unit.get("info")), _unit_inlet(unit.get("info"))
        for tray in sorted(unit.get("tray") or [], key=lambda t: int(t.get("id", 0))):
            colour = _colour(tray.get("tray_color"))
            if not colour or not tray.get("tray_type") or int(tray.get("state", 11) or 0) == 0:
                continue                      # empty slot
            t = int(tray.get("id", 0))
            # AMS units 0..3 hold 4 trays (slots u*4+t, "A1".."D4"); an AMS HT is unit 128.. with one tray, and the
            # firmware (and beambam) number it by its unit id: u*4+t gave 512 and a label past "Z".
            ht = u >= HT_UNIT
            slot, label = (u, f"HT{u - HT_UNIT + 1}") if ht else (u * 4 + t, f"{chr(ord('A') + u)}{t + 1}")
            out.append(AmsSlot(slot, label, colour, str(tray.get("tray_type")),
                               str(tray.get("tray_sub_brands") or tray.get("tray_id_name") or ""), ext,
                               str(tray.get("tray_info_idx") or ""), inlet))
    ext = pr.get("vt_tray")
    for tray in ext if isinstance(ext, list) else [ext] if isinstance(ext, dict) else []:
        colour = _colour(tray.get("tray_color"))
        if colour and tray.get("tray_type"):
            out.append(AmsSlot(254, "Ext", colour, str(tray.get("tray_type")), str(tray.get("tray_sub_brands") or ""),
                               None, str(tray.get("tray_info_idx") or "")))
    return out


@dataclass
class Nozzle:
    id: int            # firmware extruder id: 0 right, 1 left (single-nozzle printers: 0)
    temp: float        # °C now
    target: float      # °C set (0 = off)


@dataclass
class PrintProgress:
    """What the printer is doing, from its state report (read-only; for the local "Printer" card)."""
    state: str         # gcode_state: IDLE, PREPARE, RUNNING, PAUSE, FINISH, FAILED, ...
    job: str           # the plate / project being (or last) printed
    percent: int
    layer: int
    layers: int
    remaining_min: int
    nozzles: list[Nozzle]
    bed: float
    bed_target: float
    error: int         # print_error (0 = none)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def print_progress(state: dict[str, Any]) -> PrintProgress:
    """Progress, temperatures and errors from a state report (`beambam status`)."""
    pr = state.get("print") or state
    nozzles: list[Nozzle] = []
    # Dual-nozzle printers: device.extruder.info[].temp packs current (bits 0-15) and target (16-31) °C
    # (Bambu Fleet Hub HTTP API v1.0.0, "device.extruder.info.temp").
    for e in ((pr.get("device") or {}).get("extruder") or {}).get("info") or []:
        packed = int(_num(e.get("temp")))
        nozzles.append(Nozzle(int(_num(e.get("id"))), float(packed & 0xFFFF), float((packed >> 16) & 0xFFFF)))
    if not nozzles and "nozzle_temper" in pr:
        nozzles.append(Nozzle(0, _num(pr.get("nozzle_temper")), _num(pr.get("nozzle_target_temper"))))
    return PrintProgress(
        state=str(pr.get("gcode_state") or "UNKNOWN"), job=str(pr.get("subtask_name") or ""),
        percent=int(_num(pr.get("mc_percent"))), layer=int(_num(pr.get("layer_num"))),
        layers=int(_num(pr.get("total_layer_num"))), remaining_min=int(_num(pr.get("mc_remaining_time"))),
        nozzles=sorted(nozzles, key=lambda n: n.id), bed=_num(pr.get("bed_temper")),
        bed_target=_num(pr.get("bed_target_temper")), error=int(_num(pr.get("print_error"))))


CAMERA_PORT = int(os.environ.get("POKEFIT_CAMERA_PORT", "8766"))   # beambam camera's default


class CameraProxy:
    """`beambam camera` as a child process: the printer's RTSPS feed re-served as MJPEG on
    http://127.0.0.1:<port>/cam.mjpeg (ffmpeg runs only while someone watches). Read-only.

    If something already answers on the port (a `beambam camera` the user started), it is used as is
    and left running. Stopping kills the whole process tree: on Windows the `beambam.exe` launcher runs
    Python, which runs ffmpeg, and terminating the launcher alone would orphan both.
    """

    def __init__(self, port: int = CAMERA_PORT) -> None:
        self.port = port
        self._proc: subprocess.Popen[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/cam.mjpeg"

    def _listening(self) -> bool:
        import socket
        with socket.socket() as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", self.port)) == 0

    def start(self, timeout: float = 20.0) -> str:
        """Start (or reuse) the proxy; returns the MJPEG URL. Raises PrinterError if it does not come up."""
        if self._proc is not None and self._proc.poll() is None or self._listening():
            return self.url
        cmd = beambam_command()
        if cmd is None:
            raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
        kwargs: dict[str, Any] = ({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt"
                                  else {"start_new_session": True})
        self._proc = subprocess.Popen([*cmd, "camera", "--bind", f"127.0.0.1:{self.port}"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
        import time
        t = time.time()
        while time.time() - t < timeout:
            if self._listening():
                return self.url
            if self._proc.poll() is not None:
                assert self._proc.stderr is not None
                err = self._proc.stderr.read().decode("utf-8", "replace").strip()[-400:]
                self._proc = None
                raise PrinterError(f"beambam camera stopped: {err or 'no output'}")
            time.sleep(0.2)
        self.stop()
        raise PrinterError(f"beambam camera did not start within {timeout:.0f} s")

    def stop(self) -> None:
        """Stop the proxy this object started (with its children). A proxy it did not start is left alone."""
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        if sys.platform == "win32":      # (sys.platform, not os.name: mypy narrows on it for os.killpg)
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# Bambu plate name -> its settings-key prefix (`<prefix>_plate_temp_initial_layer`), as beambam maps them.
PLATE_KEYS = {"Cool Plate": "cool", "Engineering Plate": "eng", "High Temp Plate": "hot",
              "Textured PEI Plate": "textured", "Supertack Plate": "supertack"}
PRINT_TIMEOUT_S = 600.0    # upload (FTPS) + live AMS check + start; a 20 MB file uploads in well under this


def print_file_summary(path: Path) -> dict[str, Any]:
    """What a sliced print file (.gcode.3mf) will print: per filament its preset, material and colour, and
    the plate with its first-layer bed temperature per filament (what beambam derives and checks too)."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        ps = json.loads(z.read("Metadata/project_settings.config"))
        sliced = _sliced_nozzles(z)
    bed = str(ps.get("curr_bed_type", ""))
    temps = ps.get(f"{PLATE_KEYS.get(bed, '')}_plate_temp_initial_layer") or []
    names, types, cols = (list(ps.get(k) or []) for k in ("filament_settings_id", "filament_type", "filament_colour"))
    return {"plate": bed, "filaments": [
        {"filament": i + 1, "preset": names[i] if i < len(names) else "", "type": types[i] if i < len(types) else "",
         "colour": cols[i] if i < len(cols) else "", "bed_temp": temps[i] if i < len(temps) else "",
         "nozzle": sliced.get(i + 1)}
        for i in range(len(types))]}


def _sliced_nozzles(z: Any) -> dict[int, int | None]:
    """The nozzle each filament of a sliced file was really sliced on (1 left, 2 right), from slice_info.config's
    `<filament id group_id>` (0 = left; Bambu's own split lands there, while project_settings' `filament_map` is
    only the request and stays all 1 under "Auto For Flush"). None for a filament on both (dynamic, "0,1") or
    without a group; {} for a file without slice_info (not sliced by Bambu Studio)."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(z.read("Metadata/slice_info.config"))
    except (KeyError, ET.ParseError):
        return {}
    out: dict[int, int | None] = {}
    for f in root.iter("filament"):
        try:
            fid = int(f.get("id") or "")
        except ValueError:
            continue
        group = (f.get("group_id") or "").strip()
        out.setdefault(fid, int(group) + 1 if group.isdigit() else None)
    return out


ANALYZE_TIMEOUT_S = 60.0


def print_file_check(path: Path, timeout: float = ANALYZE_TIMEOUT_S) -> dict[str, Any]:
    """beambam's own reading of a sliced print file (`beambam analyze --json`: the G-code's tool changes, waste (purge + prime tower),
    nozzle swaps, its warnings and hints). Reads only the file: it never contacts the printer. The same
    analysis `beambam print --dry-run` gates on."""
    cmd = beambam_command()
    if cmd is None:
        raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
    try:
        out = subprocess.run([*cmd, "analyze", "--json", str(path)], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=timeout,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrinterError(f"beambam analyze failed: {exc}") from exc
    if out.returncode != 0:
        raise PrinterError(f"beambam analyze failed ({out.returncode}): {(out.stderr or out.stdout).strip()[-400:]}")
    try:
        d = json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise PrinterError(f"beambam analyze printed no JSON: {exc}") from exc
    plate, totals = d.get("plate") or {}, d.get("totals") or {}
    purge, tower = totals.get("flush_volume_g"), totals.get("prime_tower_g")
    # With a prime tower, same-nozzle purges go into the tower and `flush_volume_g` reads 0: beambam's `waste_g`
    # (purge + tower) is what is thrown away. Older beambam builds have only `flush_volume_g`.
    waste = totals.get("waste_g", purge if tower is None else (purge or 0.0) + tower)
    return {"seconds": plate.get("predicted_seconds"), "grams": plate.get("weight_g"),
            "waste_g": waste, "purge_g": purge, "tower_g": tower, "nozzle_swaps": totals.get("nozzle_swaps"),
            "tool_changes": totals.get("tool_calls_total"),
            "nozzles": {str(f.get("id")): f.get("nozzle") for f in d.get("filaments") or []},
            "warnings": [str(w) for w in d.get("warnings") or []], "hints": [str(h) for h in d.get("hints") or []]}


def _check_slots(slots: list[int]) -> None:
    if not slots or any(not 0 <= s <= 15 for s in slots):
        raise PrinterError(f"AMS slots must be 0..15, one per filament: {slots}")


def plan_digest(plan: dict[str, Any], path: Path, slots: list[int]) -> str:
    """A short hash of what the user confirms in a plan (beambam's `plan_digest`, computed here so the CLI's
    `ams map`, which has none, and a remote daemon, which sees a fresh upload each time, both get a stable one):
    the local print file (size, mtime), the slots asked for, the plate on the file and the printer, each
    filament's nozzle and tray, the mapping arrays and every warning / error. `confirm_plan` refuses a start whose
    plan differs, so accepting the warnings covers only the ones that were shown."""
    import hashlib
    try:
        st = path.stat()
        stamp = [st.st_size, st.st_mtime_ns]
    except OSError:
        stamp = []
    key = {"stamp": stamp, "slots": list(slots), "plate": plan.get("plate"), "bed": plan.get("bed"),
           "filaments": [[f.get("filament"), f.get("nozzle"), (f.get("tray") or {}).get("tray_id")]
                         for f in plan.get("filaments") or []],
           "ams_mapping": plan.get("ams_mapping"), "ams_mapping2": plan.get("ams_mapping2"),
           "warnings": plan.get("warnings"), "errors": plan.get("errors")}
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


class PlanChanged(PrinterError):
    """The plan made just before a start differs from the one the user confirmed (`plan` is the new one)."""

    def __init__(self, plan: dict[str, Any]):
        super().__init__("the spools, the plate or the file changed since the plan you confirmed: check the new plan")
        self.plan = plan


def confirm_plan(path: Path, slots: list[int], digest: str, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """Plan `path` again just before starting it and return that plan, or raise `PlanChanged` when its digest is
    not `digest` (the plan on the user's screen when they pressed Start print). Reads the printer, changes
    nothing. What is left open: a change in the seconds between this plan and beambam starting the print, which
    beambam's own check at start covers for errors (and, through a local daemon, `beambam_digest` for all of it)."""
    now = print_plan(path, slots, timeout=timeout)
    if now.get("digest") != digest:
        raise PlanChanged(now)
    return now


def print_plan(path: Path, slots: list[int], timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """beambam's filament -> tray plan for printing `path` with `slots` against the live AMS (`ams map --json`
    or the daemon's `/print/plan`). Reads the printer, changes nothing. The dict has `filaments` (each with
    its `tray`, `errors`, `warnings`), flat `errors` / `warnings` and `notes`: errors refuse the print,
    warnings need the user's OK (`send_print(accept_warnings=True)`)."""
    _check_slots(slots)
    if beambam_url():
        plan = _daemon("POST", "/print/plan", {"file": _daemon_file(path), "slot": slots}, timeout=timeout)
    else:
        cmd = beambam_command()
        if cmd is None:
            raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
        try:
            out = subprocess.run([*cmd, "ams", "map", str(path), "--slot", ",".join(map(str, slots)), "--json"],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PrinterError(f"beambam ams map failed: {exc}") from exc
        # Exit 0 clean, 2 warnings, 1 errors — all with the JSON plan, unless the file or printer failed.
        start = out.stdout.find("{")
        try:
            parsed: Any = json.loads(out.stdout[start:]) if start >= 0 else None
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise PrinterError(f"beambam ams map failed ({out.returncode}): "
                               f"{(out.stderr or out.stdout).strip()[-400:]}")
        plan = parsed
    if "errors" not in plan:          # beambam before 1.6.1 has only per-filament lists
        plan["errors"] = [f"filament {f.get('filament')}: {e}" for f in plan.get("filaments") or []
                          for e in f.get("errors") or []]
        plan["warnings"] = [f"filament {f.get('filament')}: {w}" for f in plan.get("filaments") or []
                            for w in f.get("warnings") or []]
    # The daemon's own digest names the file path it read: stable for a daemon on this machine (the same path),
    # so `send_print` can hand it back for the daemon's check at start; a remote one reads a new upload each time.
    if isinstance(plan.get("digest"), str) and beambam_url() and _daemon_is_local():
        plan["beambam_digest"] = plan["digest"]
    else:
        plan.pop("beambam_digest", None)
    plan["digest"] = plan_digest(plan, path, slots)
    return plan


def send_print(path: Path, slots: list[int], timeout: float = PRINT_TIMEOUT_S, *,
               accept_warnings: bool = False, beambam_digest: str | None = None) -> str:
    """Upload `path` (a sliced .gcode.3mf) to the printer and start it, filament i from AMS slot slots[i]
    (`beambam print <file> --slot a,b,...`, or the daemon's `POST /print`). CHANGES THE PRINTER: call only on
    the user's explicit action. beambam re-checks each slot's spool against the file: errors (empty slot,
    wrong material) always refuse; warnings (colour, brand, profile) refuse unless `accept_warnings` — pass
    it only when the user was shown `print_plan`'s warnings before pressing "Start print". `beambam_digest`
    (a local daemon's, from `print_plan`): the daemon starts only that plan, refusing (409) a changed one."""
    _check_slots(slots)
    if beambam_url():
        req: dict[str, Any] = {"file": _daemon_file(path), "slot": slots, "confirm": True,
                               "accept_warnings": accept_warnings}
        if beambam_digest:
            req["plan_digest"] = beambam_digest
        reply = _daemon("POST", "/print", req, timeout=TIMEOUT_S)
        poll = str(reply.get("poll") or "")
        deadline = time.monotonic() + timeout
        while poll:
            job = _daemon("GET", poll)
            if job.get("done"):
                if job.get("state") in ("accepted", "sent"):
                    return str(job.get("message") or job.get("state"))
                raise PrinterError(f"beambam print {job.get('state')}: {job.get('message')}")
            if time.monotonic() > deadline:
                raise PrinterError(f"beambam print still {job.get('state')} after {timeout:.0f} s: check the printer")
            time.sleep(POLL_S)
        raise PrinterError(f"beambam daemon did not start a print job: {reply}")
    cmd = beambam_command()
    if cmd is None:
        raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
    argv = [*cmd, "print", str(path), "--slot", ",".join(map(str, slots))]
    if accept_warnings:
        argv.append("--yes")          # the user saw beambam's plan and pressed Start print
    try:
        out = subprocess.run(argv, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=timeout,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrinterError(f"beambam print failed: {exc}") from exc
    text = (out.stdout + "\n" + out.stderr).strip()
    if out.returncode != 0:
        raise PrinterError(f"beambam print refused or failed ({out.returncode}): {text[-600:]}")
    return text[-1500:]


# What the printer card may do to a running print (beambam's print-control verbs).
CONTROL_VERBS = ("pause", "resume", "stop")


def control_print(verb: str, timeout: float = TIMEOUT_S) -> str:
    """Pause, resume or stop the running print (the daemon's `POST /control/<verb>`, else `beambam <verb>`).
    CHANGES THE PRINTER: call only on the user's explicit action (the card's Stop asks once more first).
    Returns beambam's words once the printer acknowledged; raises PrinterError when it refused."""
    if verb not in CONTROL_VERBS:
        raise PrinterError(f"unknown print control {verb!r}: use one of {', '.join(CONTROL_VERBS)}")
    if beambam_url():
        reply = _daemon("POST", f"/control/{verb}", {}, timeout=timeout)
        raw = reply.get("reply")
        answer: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if reply.get("ok") is False or (answer and answer.get("result") == "failed"):
            why = reply.get("error") or answer.get("reason") or answer.get("err_code") or reply
            raise PrinterError(f"the printer refused {verb}: {why}")
        return f"{verb}: {answer.get('reason') or 'sent'}"
    cmd = beambam_command()
    if cmd is None:
        raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
    try:
        out = subprocess.run([*cmd, verb], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrinterError(f"beambam {verb} failed: {exc}") from exc
    text = (out.stdout + "\n" + out.stderr).strip()
    if out.returncode != 0:
        raise PrinterError(f"beambam {verb} refused or failed ({out.returncode}): {text[-400:]}")
    return text[-400:] or f"{verb}: sent"


# ---------------------------------------------------------------------------------------------- print history
# What the printer and the user's Bambu account remember of past prints, for "Print history" (Printer card) and a
# reprint with changes (`reprint.py`). Through the beambam CLI: its daemon has no history routes yet.
# TODO: daemon routes (/cloud/history, /files, /pull) so the site can show history too.

HISTORY_TIMEOUT_S = 90.0
CLOUD_STATUS = {1: "printing", 2: "finished", 3: "cancelled", 4: "failed"}


def _beambam_run(args: list[str], timeout: float = HISTORY_TIMEOUT_S) -> str:
    """stdout of `beambam <args>`; PrinterError with its last words when it fails."""
    cmd = beambam_command()
    if cmd is None:
        raise PrinterError("beambam not found: install it (pip install -e <beambam>) or set POKEFIT_BEAMBAM")
    try:
        out = subprocess.run([*cmd, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, stdin=subprocess.DEVNULL,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8", "MSYS_NO_PATHCONV": "1"},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrinterError(f"beambam {args[0]} failed: {exc}") from exc
    if out.returncode != 0:
        raise PrinterError(f"beambam {args[0]}: {(out.stderr or out.stdout).strip()[-400:]}")
    return out.stdout


def _json_out(text: str) -> Any:
    """The JSON a beambam command printed (after any progress lines)."""
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise PrinterError(f"beambam printed no JSON: {text[-200:]}")
    return json.loads(text[start:])


def cloud_logged_in() -> bool:
    """Whether beambam holds a Bambu Cloud session (`beambam cloud-login`, which the user runs: it asks for the
    password or an emailed code)."""
    try:
        return bool(_json_out(_beambam_run(["cloud-status"], 30.0)).get("logged_in"))
    except (PrinterError, ValueError, AttributeError):
        return False


def _py_literal(raw: Any) -> Any:
    """Bambu's history sends some fields as Python-repr strings ("[{'ams': 3, ...}]")."""
    if not isinstance(raw, str) or not raw[:1] in "[{":
        return raw
    import ast
    try:
        return ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return None


def printer_file_name(title: str) -> str:
    """The name the printer gives a job's file in its `cache/` folder: the title with "/" written "2f"."""
    return title.replace("/", "2f") + ".gcode.3mf"


def history_entry(task: dict[str, Any], on_printer: dict[str, str]) -> dict[str, Any]:
    """One cloud task (`beambam cloud-history --json`) as the Printer card lists it. `on_printer`: file name ->
    path of the print files in the printer's `cache/` folder (a reprint takes its settings from there)."""
    title = str(task.get("title") or task.get("designTitle") or "")
    mapping = _py_literal(task.get("amsDetailMapping")) or []
    colours = [f"#{str(m.get('targetColor') or m.get('sourceColor') or '')[:6]}" for m in mapping
               if isinstance(m, dict) and (m.get("targetColor") or m.get("sourceColor"))]
    return {
        "id": str(task.get("id") or ""),
        "title": title,
        "design": str(task.get("designTitle") or ""),
        "design_id": int(task.get("designId") or 0),
        "instance_id": int(task.get("instanceId") or 0),
        "profile": str(task.get("instanceTitle") or ""),
        "plate": int(task.get("plateIndex") or 1),
        "status": CLOUD_STATUS.get(int(task.get("status") or 0), str(task.get("status"))),
        # cloud_slice: printed from MakerWorld / Handy; lan_file: sent over the network by Bambu Studio;
        # auto_repeat: the printer's own repeat.
        "mode": str(task.get("mode") or ""),
        "start": str(task.get("startTime") or ""),
        "seconds": int(task.get("costTime") or 0),
        "grams": float(task.get("weight") or 0.0),
        "colours": colours,
        "cover": str(task.get("cover") or ""),
        "snapshot": str(task.get("snapShot") or ""),
        "printer_file": on_printer.get(printer_file_name(title), ""),
    }


def print_history(limit: int = 30) -> dict[str, Any]:
    """Past prints: the Bambu Cloud's record (finished, failed, cancelled; with the MakerWorld design they came from)
    when beambam is logged in, plus the print files still in the printer's `cache/` folder that the cloud does not
    list (prints sent by beambam itself are not reported to the cloud). Reads only."""
    files: dict[str, str] = {}
    files_error = ""
    try:
        for f in _json_out(_beambam_run(["files", "cache", "--json"])):
            if not f.get("is_dir") and str(f.get("name", "")).endswith(".gcode.3mf"):
                files[str(f["name"])] = str(f["path"])
    except (PrinterError, ValueError) as exc:
        files_error = str(exc)
    tasks: list[dict[str, Any]] = []
    cloud = cloud_logged_in()
    cloud_error = ""
    if cloud:
        try:
            tasks = [history_entry(t, files) for t in _json_out(_beambam_run(
                ["cloud-history", "--limit", str(int(limit)), "--json"]))]
        except (PrinterError, ValueError) as exc:
            cloud_error = str(exc)
    # The printer keeps one file per name (the latest job's): only the newest task of that name prints from it.
    seen: set[str] = set()
    for t in tasks:
        if t["printer_file"] in seen:
            t["printer_file"] = ""
        seen.add(t["printer_file"])
    listed = {t["printer_file"] for t in tasks}
    for name, path in sorted(files.items()):
        if path not in listed:
            tasks.append({"id": "", "title": name[:-len(".gcode.3mf")], "design": "", "design_id": 0,
                          "instance_id": 0, "profile": "", "plate": 1, "status": "on the printer", "mode": "file",
                          "start": "", "seconds": 0, "grams": 0.0, "colours": [], "cover": "", "snapshot": "",
                          "printer_file": path})
    note = "" if cloud else ("Log in to Bambu Cloud for the full history with each print's MakerWorld design: run "
                             "`beambam cloud-login` (it asks for your password or an emailed code).")
    return {"tasks": tasks, "cloud": cloud, "note": note, "errors": [e for e in (files_error, cloud_error) if e]}


def pull_printer_file(remote: str, dest: Path) -> Path:
    """Copy a file off the printer's storage (`beambam pull`, FTPS). Reads only."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    _beambam_run(["pull", remote, str(dest)], 300.0)
    if not dest.is_file():
        raise PrinterError(f"beambam pull wrote nothing for {remote}")
    return dest


def pull_design(design_id: int, dest_dir: Path) -> Path:
    """Download a MakerWorld design's 3MF (its default profile) with the user's Bambu Cloud session (`beambam
    cloud-pull-design`). Bambu puts a captcha in front after ~10 quick downloads: callers keep what they got.
    TODO: pick the profile the print used (`instance_id`): beambam takes only an index today."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    text = _beambam_run(["cloud-pull-design", str(int(design_id)), "--out-dir", str(dest_dir), "--json"], 300.0)
    path = Path(str(_json_out(text[text.rfind("{"):]).get("path") or ""))
    if not path.is_file():
        raise PrinterError(f"beambam cloud-pull-design wrote no file: {text[-300:]}")
    return path
