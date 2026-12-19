"""Refit the pose model's time constants on Bambu slices of several figures.

    python scripts/pose_refit.py rows.json

`rows.json`: a list of {"figure": path, "params": {Params fields}, "turn": [rx, ry, rz], "supports": bool,
"slicer_s": seconds Bambu Studio reported}. For each row the pose model is rebuilt as the app builds it
(`pipeline.pose_model` on `_pose_final`) and its estimate's features read: layers, prime-tower layers, volume,
filament changes, nozzle switches and area needing support. The fit (non-negative least squares) is

    slicer_s - support_mm2 x SUPPORT_S_PER_MM2 (rows sliced with supports)
        = layers x LAYER_S + tower_layers x TOWER_S + volume x VOLUME_S_PER_MM3 + changes x CHANGE_S + switches x SWITCH_S

fitted on relative errors (each row divided by its time), printed with the error of each row under the fit and
under the constants in use. Nothing is written: copy the
numbers into `printpose.py` / `toolchange.py` with the evidence.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import nnls

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pokefit import printpose as pp  # noqa: E402
from pokefit import toolchange as tc  # noqa: E402
from pokefit.pipeline import Params, _pose_final, open_session, pose_model  # noqa: E402

NAMES = ("layer", "tower layer", "volume mm3", "change", "switch")


def main() -> int:
    rows = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    sessions: dict[str, object] = {}
    feats, ys, now, labels = [], [], [], []
    for r in rows:
        s = sessions.setdefault(r["figure"], open_session(r["figure"]))
        params = Params(**r["params"])
        model = pose_model(s, params, _pose_final(s, params))      # type: ignore[arg-type]
        e = model.estimate(r["turn"])
        support = e.support_mm2 * pp.SUPPORT_S_PER_MM2 if r["supports"] else 0.0
        feats.append([e.layers, e.tower_layers, model.volume, e.changes, e.switches])
        ys.append(r["slicer_s"] - support)
        now.append(e.seconds - e.reload_s - e.support_s + support)
        labels.append(f"{Path(r['figure']).stem} {r.get('label', '')} {r['turn'][:2]}")
        print(labels[-1], "features", [round(v, 1) for v in feats[-1]], "Bambu", round(r["slicer_s"] / 60), "min",
              flush=True)
    x, y = np.array(feats, float), np.array(ys, float)
    # Relative errors: a 35 min print and a 7 h one count alike (absolute least squares let the long figures set
    # every constant and the short flame read 90 % long).
    coef, _ = nnls(x / y[:, None], np.ones(len(y)))
    print("fit:", ", ".join(f"{n} {c:.4g} s" for n, c in zip(NAMES, coef)))
    print(f"in use: layer {pp.LAYER_S} tower {pp.TOWER_S} volume {pp.VOLUME_S_PER_MM3} change {tc.CHANGE_S} "
          f"switch {tc.SWITCH_S}")
    # The same with CHANGE_S / SWITCH_S as they are (toolchange.py's own calibration, shared by the colour card).
    keep = np.array([tc.CHANGE_S, tc.SWITCH_S])
    rest = y - x[:, 3:] @ keep
    held, _ = nnls(x[:, :3] / y[:, None], rest / y)
    held_pred = x[:, :3] @ held + x[:, 3:] @ keep
    print("fit with change/switch held:", ", ".join(f"{n} {c:.4g} s" for n, c in zip(NAMES[:3], held)),
          f"| rms {np.sqrt(np.mean((held_pred - y) ** 2)) / 60:.1f} min, worst {np.max(np.abs(held_pred - y) / y):.0%}")
    for lab, yy, ph in zip(labels, y, held_pred):
        print(f"  held {lab}: Bambu {yy / 60:.0f} fit {ph / 60:.0f} ({(ph - yy) / yy:+.0%}) min")
    pred = x @ coef
    for lab, yy, pf, pn in zip(labels, y, pred, now):
        print(f"  {lab}: Bambu {yy / 60:.0f} fit {pf / 60:.0f} ({(pf - yy) / yy:+.0%}) "
              f"now {pn / 60:.0f} ({(pn - yy) / yy:+.0%}) min")
    for name, p in (("fit", pred), ("now", np.array(now))):
        print(f"{name}: rms {np.sqrt(np.mean((p - y) ** 2)) / 60:.1f} min, worst {np.max(np.abs(p - y) / y):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
