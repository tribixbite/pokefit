"""Write pokefit/profiles/x2d_figure_process.json: Bambu's own "0.20mm Standard @BBL X2D" process, resolved
through its `inherits` chain from the installed Bambu Studio's system profiles.

Figures print with it by default (`pipeline.figure_process`): the reference project is the user's ball-shell
project, whose process (0.16 mm, 0.2 mm outer wall first) starved a small figure's walls after every nozzle
switch; the figures that printed well (Jigglypuff, Mew) used this one. Run again after a Bambu Studio update:
    python scripts/figure_process.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pokefit.presets import Preset, default_system_profiles, resolve  # noqa: E402

NAME = "0.20mm Standard @BBL X2D"
OUT = Path(__file__).resolve().parents[1] / "pokefit" / "profiles" / "x2d_figure_process.json"
# Bambu Studio's built-in defaults (PrintConfig.cpp) for keys the system chain leaves unset: without them a
# reference project's own value stays (the ball-shell project prints the outer wall first, no brim).
BAMBU_DEFAULTS = {"wall_sequence": "inner wall/outer wall", "brim_type": "auto_brim"}
# Keys that describe the preset file, not a print setting.
DROP = {"name", "inherits", "from", "setting_id", "instantiation", "type", "filament_id", "version", "is_custom_defined",
        "print_settings_id"}


def main() -> None:
    system = default_system_profiles()
    if system is None:
        raise SystemExit("Bambu Studio not found: its system profiles are needed")
    data = system.load("process", NAME)
    if data is None:
        raise SystemExit(f"no system process {NAME!r}")
    values, exact = resolve(Preset("process", NAME, data, "system"), system)
    if not exact:
        raise SystemExit(f"{NAME}: part of its inherits chain is missing")
    values = {**BAMBU_DEFAULTS, **values}
    printers = values.get("compatible_printers") or []
    out = {"name": NAME, "printer_model": "Bambu Lab X2D", "compatible_printers": printers,
           "values": {k: v for k, v in sorted(values.items()) if k not in DROP and k != "compatible_printers"}}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({len(out['values'])} settings; layer {values.get('layer_height')}, "
          f"outer wall {values.get('outer_wall_line_width')}, walls {values.get('wall_loops')})")


if __name__ == "__main__":
    main()
