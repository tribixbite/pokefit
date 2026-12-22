"""Print again with changes (pokefit/reprint.py) and the print history entries (printer.history_entry)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

from pokefit import reprint
from pokefit.model3mf import read_project
from pokefit.printer import history_entry, printer_file_name
from pokefit.slicer import reference_settings

REF = Path(__file__).resolve().parents[1] / "pokefit" / "profiles" / "x2d_petg_printed_ball_shells.json"


def _source(tmp_path: Path, height: float = 30.0) -> Path:
    from conftest import write_inline_3mf
    # A thin plate standing on its edge, like the Yoto card holder: 3 x 56 mm, `height` tall.
    return write_inline_3mf(tmp_path / "src.3mf", trimesh.creation.box([3.0, 56.0, height]), np.eye(4))


def test_a_plate_of_copies_prints_by_object_in_the_order_given_in_its_colours(tmp_path: Path) -> None:
    st = reference_settings(REF)
    src = _source(tmp_path)
    oid = read_project(src).objects[0].id
    out = reprint.build_plate(src, [reprint.CopySpec(oid, 4, "#fff144"), reprint.CopySpec(oid, 4, "#46A8F9")], st,
                              tmp_path / "plate.3mf", by_object=True, title="holders")
    back = read_project(out)
    assert len(back.objects) == 8
    # Each copy its own object, yellow ones first (Bambu prints by object in the file's order).
    assert [o.extruder for o in back.objects] == [1, 1, 1, 1, 2, 2, 2, 2]
    assert back.colours[:2] == ["#FFF144", "#46A8F9"]
    assert back.settings is not None and back.settings["print_sequence"] == "by object"
    assert len(back.settings["filament_settings_id"]) == 2
    # Laid out inside the plate, columns the print head's clearance apart.
    xs = sorted({round(float(o.transform[0, 3]), 1) for o in back.objects})
    assert len(xs) >= 2 and min(np.diff(xs)) >= 60.0
    width = 256.0
    for o in back.objects:
        v = np.vstack([p.vertices for p in o.parts]) + o.transform[:3, 3]
        assert v[:, :2].min() >= 0 and v[:, 0].max() <= width and abs(v[:, 2].min()) < 1e-6


def test_a_copy_too_tall_for_the_gantry_refuses_by_object_but_not_by_layer(tmp_path: Path) -> None:
    st = reference_settings(REF)
    src = _source(tmp_path, height=40.0)          # over the X2D's 32.8 mm clearance to the rod
    oid = read_project(src).objects[0].id
    copies = [reprint.CopySpec(oid, 2, "#FFFFFF")]
    with pytest.raises(ValueError, match="clearance"):
        reprint.build_plate(src, copies, st, tmp_path / "a.3mf", by_object=True)
    out = reprint.build_plate(src, copies, st, tmp_path / "b.3mf", by_object=False)
    assert read_project(out).settings["print_sequence"] == "by layer"  # type: ignore[index]


def _print_file(tmp_path: Path, gcode: str, info: str) -> Path:
    f = tmp_path / "x.gcode.3mf"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Metadata/plate_1.gcode", gcode)
        z.writestr("Metadata/slice_info.config", info)
        z.writestr("Metadata/project_settings.config", json.dumps({"filament_settings_id": ["a", "b"]}))
        z.writestr("3D/3dmodel.model", "<model><metadata name='Application'>BambuStudio</metadata></model>")
    return f


def test_print_order_and_counts_read_a_print_file(tmp_path: Path) -> None:
    gcode = ("T0\n; start printing object, unique label id: 7\nG1 E1\n; stop printing object, unique label id: 7\n"
             "; start printing object, unique label id: 8\nG1 E1\n; stop printing object, unique label id: 8\n"
             "M620 S1A\nT1 H-1\n; start printing object, unique label id: 9\nG1 E1\n")
    info = ('<config><plate><object identify_id="7" name="Holder.stl" skipped="false" />'
            '<object identify_id="8" name="Holder.stl_1" skipped="false" />'
            '<object identify_id="9" name="Holder.stl_2" skipped="false" />'
            '<object identify_id="10" name="Tag.stl" skipped="true" />'
            '<filament id="2" type="PLA" color="#F330F9FF" /></plate></config>')
    f = _print_file(tmp_path, gcode, info)
    assert reprint.print_order(f) == [("7", [0]), ("8", [0]), ("9", [1])]
    assert reprint.printed_counts(f) == {"Holder.stl": 3}
    assert reprint.used_filament(f) == 1
    assert not reprint.print_file_has_mesh(f)


def test_history_entries_carry_the_design_colours_and_the_printers_file() -> None:
    task = {"id": 1601432647, "title": "Caddy (2nd/3rd Gen)", "designTitle": "Caddy", "designId": 3415610,
            "instanceId": 9, "status": 2, "mode": "cloud_slice", "startTime": "2026-12-21T20:16:06Z",
            "costTime": 14043, "weight": 60.32, "plateIndex": 1,
            "amsDetailMapping": "[{'ams': 13, 'sourceColor': 'F7D959FF', 'targetColor': 'F330F9FF'}]"}
    name = printer_file_name(task["title"])                  # type: ignore[arg-type]
    assert name == "Caddy (2nd2f3rd Gen).gcode.3mf"       # the printer writes "/" as "2f"
    e = history_entry(task, {name: f"/cache/{name}"})
    assert e["status"] == "finished" and e["colours"] == ["#F330F9"] and e["design_id"] == 3415610
    assert e["printer_file"] == f"/cache/{name}" and e["seconds"] == 14043

