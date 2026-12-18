"""Calibrate the print-pose time model (pokefit/printpose.py) against Bambu Studio slices.

    python scripts/pose_calibrate.py FIGURE.3mf OUT_DIR [--turns "0,0;60,0;90,0"] [--supports auto,off]
                                     [--magnets 2] [--layer 0.2]

For each turn (and supports setting) it writes the print 3MF exactly as the UI's export does (`_write_print`, the
build item turned), slices it with the Bambu Studio CLI (never the printer), and prints one row: the slicer's time,
grams, tool changes (T commands in the G-code), the model's estimate and its parts. The last lines fit
`MODEL_LAYER_S` (seconds per layer at this figure's size) and the change cost by least squares over the rows, so
the constants in printpose.py / toolchange.py can be checked on a new figure. Rows go to OUT_DIR/calibration.json.
Needs Bambu Studio installed (pokefit.slicer.find_exe). Local tool only: the site never slices.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pokefit.pipeline import Params, _slice_settings, _write_print, analyse, open_session, pose_estimate  # noqa: E402
from pokefit.slicer import slice_3mf  # noqa: E402

TOOL = re.compile(r"^T(\d+)(?:\s|$)", re.M)
MAX_FILAMENT_T = 255        # T numbers below this load a filament


def tool_changes(print_file: Path) -> int:
    """Filament T commands in the sliced G-code: every filament change and nozzle switch the slicer planned."""
    with zipfile.ZipFile(print_file) as z:
        name = next(n for n in z.namelist() if n.endswith(".gcode"))
        text = z.read(name).decode("utf-8", "replace")
    # Filament numbers run past 16 in a project with many filaments (Charmander's 19: T15..T18 are filaments);
    # T255 and up (65279, 65535) are Bambu's own commands, not loads.
    return sum(1 for m in TOOL.finditer(text) if int(m.group(1)) < MAX_FILAMENT_T) - 1   # the first T loads


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("figure", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--turns", default="0,0;60,0;90,0;-90,0;0,90")
    ap.add_argument("--supports", default="auto")
    ap.add_argument("--magnets", type=int, default=2)
    ap.add_argument("--layer", type=float, default=None)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    session = open_session(a.figure)
    base = Params(magnets=a.magnets, layer_height=a.layer)
    rows = []
    for sup in a.supports.split(","):
        for t in a.turns.split(";"):
            turn = [float(v) for v in t.split(",")]
            params = replace(base, supports=sup, print_turn=turn)
            rep, final = analyse(session, params)
            est = pose_estimate(session, params, turn)["estimate"]
            # The settings the app's Slice uses: "auto" slices with supports on (the figure process keeps
            # enable_support 0, so export_settings alone never printed a support: the first mushroom run).
            st = _slice_settings(session, params, sup != "off")
            tag = f"t{'_'.join(f'{v:g}' for v in turn)}_{sup}"
            path = _write_print(session, params, final, float(rep.fit["scale"]), a.out / f"{tag}.3mf", st)
            work = a.out / tag
            t0 = time.time()
            res = slice_3mf(path, work_dir=work, export_name=f"{tag}.gcode.3mf")
            if not res.ok:
                print(tag, "slice FAILED:", res.error, flush=True)
                continue
            changes = tool_changes(Path(res.print_file)) if res.print_file else -1
            row = {"turn": turn, "supports": sup, "slicer_s": round(res.seconds), "grams": round(res.grams, 1),
                   "tool_changes": changes, "support_s": round(res.support_seconds), "slice_wall": round(time.time() - t0),
                   "estimate": est}
            rows.append(row)
            print(f"{tag}: slicer {res.seconds / 60:.0f} min {res.grams:.1f} g T={changes} support {res.support_seconds / 60:.1f} min"
                  f" | model {est['seconds'] / 60:.0f} min changes {est['changes']} switches {est['switches']}"
                  f" layers {est['layers']}", flush=True)
            (a.out / "calibration.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    if len(rows) >= 3:
        # slicer = changes * C + switches * S + layers * L + support_s (support time as the slicer reports it).
        x = np.array([[r["estimate"]["changes"], r["estimate"]["switches"], r["estimate"]["layers"]] for r in rows], float)
        y = np.array([r["slicer_s"] - r["support_s"] for r in rows], float)
        sw = 18.0
        coef, *_ = np.linalg.lstsq(x[:, [0, 2]], y - sw * x[:, 1], rcond=None)
        print(f"fit (switch fixed at {sw:g} s): change {coef[0]:.1f} s, layer {coef[1]:.1f} s")
        for r in rows:
            e = r["estimate"]
            pred = e["changes"] * coef[0] + e["switches"] * sw + e["layers"] * coef[1] + r["support_s"]
            print(f"  {r['turn']} {r['supports']}: slicer {r['slicer_s'] / 60:.0f} fit {pred / 60:.0f} "
                  f"model {e['seconds'] / 60:.0f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
