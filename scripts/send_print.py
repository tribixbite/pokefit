"""Check a sliced print file against the printer and (only with --send) start it: the steps an agent runs before
every print (AGENTS.md "Testing the UI with a browser agent", NOTES item 0).

    POKEFIT_BEAMBAM_URL=http://127.0.0.1:8765 python scripts/send_print.py FILE.gcode.3mf --slots 7,0 [--send]

Without --send it only reads:
1. The printer's state: it must be idle (IDLE / FINISH / FAILED). A RUNNING or PAUSE job is the user's: leave it.
2. The print file: filament `T` commands (below 255), nozzle temperatures, `slicer.unprimed_changes` (must be 0).
3. One camera frame from the daemon's `/camera.mjpeg`, written next to the file as `<stem>_plate.jpg`. Look at it:
   the plate must be clear (a purge blob beside the plate is fine).
4. beambam's spool plan for `--slots` (filament i prints from AMS slot slots[i]; slot = unit * 4 + tray, so A1 = 0,
   B4 = 7, D2 = 13). Errors refuse; warnings are printed.
With --send (only on the user's OK for this print, and after you looked at the frame) it sends with
`accept_warnings` and the plan's digest, then waits until the printer reports the job RUNNING.

Slots the user names are binding: never swap in another slot of the same reported colour.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pokefit import printer, seqprint, slicer  # noqa: E402

IDLE_STATES = {"IDLE", "FINISH", "FAILED"}
START_WAIT_S = 600.0           # the printer heats and levels before it reports RUNNING with a remaining time


def daemon() -> str:
    """The beambam daemon's base URL (`POKEFIT_BEAMBAM_URL`); this script talks to the daemon only."""
    url = os.environ.get("POKEFIT_BEAMBAM_URL", "").rstrip("/")
    if not url:
        sys.exit("set POKEFIT_BEAMBAM_URL (e.g. http://127.0.0.1:8765) to a running beambam daemon")
    return url


def state() -> dict:
    """The printer's `print` report from the daemon's `/state`."""
    with urllib.request.urlopen(f"{daemon()}/state", timeout=20) as r:
        return dict(json.load(r).get("print", {}))


def camera_frame(dest: Path) -> Path:
    """One JPEG from the daemon's MJPEG stream (the bytes from the first FFD8 to the FFD9 after it)."""
    buf = b""
    with urllib.request.urlopen(f"{daemon()}/camera.mjpeg", timeout=20) as r:
        while True:
            chunk = r.read(4096)
            if not chunk:
                raise RuntimeError("camera stream ended before a whole frame")
            buf += chunk
            i = buf.find(b"\xff\xd8")
            j = buf.find(b"\xff\xd9", i + 2) if i >= 0 else -1
            if j > 0:
                dest.write_bytes(buf[i:j + 2])
                return dest


def file_check(path: Path) -> list[str]:
    """Problems in the print file (empty when it looks printable), after printing what it holds."""
    gcode = seqprint.print_file_gcode(path)[1]
    tools = [int(t) for t in re.findall(r"^\s*T(\d+)(?:\s|$)", gcode, re.M) if int(t) < 255]
    temps = sorted({int(t) for t in re.findall(r"M104 S(\d+)", gcode)})
    unprimed = slicer.unprimed_changes(gcode)
    print(f"file: {len(tools)} filament T commands (filaments {sorted(set(tools))}), nozzle temps {temps}, "
          f"unprimed changes {unprimed}")
    return [f"{unprimed} tool changes go straight onto the part"] if unprimed else []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path)
    ap.add_argument("--slots", required=True, help="AMS slot per filament, comma-separated (A1=0 ... D4=15)")
    ap.add_argument("--send", action="store_true", help="start the print (only on the user's OK)")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")    # beambam's warnings carry non-cp1252 characters (a Greek delta)
    slots = [int(s) for s in a.slots.split(",")]
    st = state()
    print(f"printer: {st.get('gcode_state')} {st.get('subtask_name')!r} error {st.get('print_error')}")
    problems: list[str] = []
    if st.get("gcode_state") not in IDLE_STATES:
        problems.append(f"the printer is {st.get('gcode_state')}: wait for it (never pause/stop the user's job)")
    problems += file_check(a.file)
    frame = camera_frame(a.file.with_name(a.file.name.split(".")[0] + "_plate.jpg"))
    print(f"camera frame: {frame} (check the plate is clear)")
    plan = printer.print_plan(a.file, slots)
    for f in plan.get("filaments", []):
        tray = f.get("tray") or {}
        print(f"filament {f.get('filament')} {f.get('type')} {f.get('colour')} -> {tray.get('label')} "
              f"{tray.get('type')} {tray.get('colour')}, {f.get('nozzle')} nozzle")
    for w in plan.get("warnings", []):
        print(f"warning: {w}")
    problems += [f"plan: {e}" for e in plan.get("errors", [])]
    if problems:
        print("NOT SENT:\n  " + "\n  ".join(problems))
        return 1
    if not a.send:
        print("checks passed; re-run with --send once the user OKs this print and the frame shows a clear plate")
        return 0
    print(printer.send_print(a.file, slots, accept_warnings=True, beambam_digest=plan.get("beambam_digest")))
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        st = state()
        if st.get("gcode_state") == "RUNNING" and int(st.get("mc_remaining_time") or 0) > 0:
            print(f"RUNNING {st.get('subtask_name')!r}: {st.get('mc_remaining_time')} min left, bed target "
                  f"{st.get('bed_target_temper')}, error {st.get('print_error')}")
            return 0
        if st.get("gcode_state") in {"FAILED", "PAUSE"}:
            print(f"printer went {st.get('gcode_state')} (error {st.get('print_error')}): tell the user")
            return 1
        time.sleep(5)
    print("sent, but the printer did not report RUNNING within 10 min: check /state")
    return 1


if __name__ == "__main__":
    sys.exit(main())
