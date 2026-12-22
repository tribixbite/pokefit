import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from conftest import write_inline_3mf
from pokefit import flush
from pokefit.model3mf import Part, read_project, write_project
from pokefit.filkeys import filament_keys
from pokefit.pipeline import BUNDLED_REFERENCE
from pokefit.slicer import (adapt_settings, resize_filaments, cli_kept_settings, default_slot, find_exe, grid_positions, read_result, reference_settings,
                            slice_3mf)

REF = Path(__file__).resolve().parent.parent / "pokeball60goodPrinted.3mf"


def fake_ref(n_ref: int = 3, n_ext: int = 2) -> dict:
    return {
        "filament_settings_id": ["PLA a", "PETG b", "PLA c"][:n_ref],
        "filament_type": ["PLA", "PETG", "PLA"][:n_ref],
        "filament_colour": ["#FF0000", "#00FF00", "#0000FF"][:n_ref],
        "nozzle_temperature": ["220", "250", "221"][:n_ref],
        "filament_extruder_variant": [f"f{i}v{j}" for i in range(n_ref) for j in range(2)],
        "different_settings_to_system": ["print"] + [f"fil{i}" for i in range(n_ref)] + ["printer"],
        "flush_volumes_matrix": [str(e * 1000 + 10 * a + b) for e in range(n_ext) for a in range(n_ref) for b in range(n_ref)],
        "flush_multiplier": ["1"] * n_ext,
        "printable_area": ["0x0", "256x0", "256x256", "0x256"],
        "layer_height": "0.16",
        "enable_support": "0",
        "support_type": "normal(auto)",
    }


def test_adapt_settings_shapes() -> None:
    ref = fake_ref()
    out = adapt_settings(ref, ["#FF1010", "#0000EE"], slot=default_slot(ref), supports=True)
    assert out["filament_settings_id"] == ["PETG b", "PETG b"]
    assert out["nozzle_temperature"] == ["250", "250"]
    assert out["filament_extruder_variant"] == ["f1v0", "f1v1", "f1v0", "f1v1"]
    assert out["different_settings_to_system"] == ["print", "fil1", "fil1", "printer"]
    assert out["filament_colour"] == ["#FF1010", "#0000EE"]
    assert out["printable_area"] == ref["printable_area"] and out["layer_height"] == "0.16"
    # Flush: 2 nozzles x 2 x 2, Bambu's volumes for the colours given (flush.matrix), not the reference's slots.
    m = np.array(out["flush_volumes_matrix"], float).reshape(2, 2, 2)
    assert out["flush_volumes_matrix"] == flush.matrix(out, ["#FF1010", "#0000EE"])
    assert m[0, 0, 0] == 0 and m[1, 1, 1] == 0 and m[0, 0, 1] >= 60 and m[0, 1, 0] >= 60
    assert out["enable_support"] == "1" and out["support_type"] == "normal(auto)"   # auto kept as chosen
    manual = adapt_settings({**ref, "support_type": "normal(manual)"}, ["#FF1010"], 1, supports=True)
    assert manual["support_type"] == "tree(auto)"
    assert adapt_settings(ref, ["#FF1010"], 1, supports=False)["enable_support"] == "0"


def test_filament_self_index_renumbered() -> None:
    """Bambu Studio finds filament i's per-nozzle-variant values (temperature, flow, retraction) through
    `filament_self_index`, which must read i+1 for every entry of filament i's block. Copied unchanged from the
    reference slots, it sent a Cyndaquil's PLA filaments to the PETG's block: printed at 255 °C, a stringy tangle."""
    ref = {**fake_ref(), "filament_self_index": [str(i + 1) for i in range(3) for _ in range(2)]}
    out = adapt_settings(ref, ["#111111", "#222222", "#333333"], 0, False, src=[2, 1, 2])
    assert out["filament_self_index"] == ["1", "1", "2", "2", "3", "3"]
    assert out["nozzle_temperature"] == ["221", "250", "221"]


@pytest.mark.parametrize("n_ref", [1, 2, 3, 4, 6, 12])
def test_small_projects_keep_printer_arrays(n_ref: int) -> None:
    """A project with few filaments: arrays whose length the filament count divides (X2D `nozzle_diameter` 2,
    `printable_area` 4, `outer_wall_speed` 6 nozzle variants, `machine_max_*` 12) are NOT per filament. Judged by
    length they were re-ordered with the filaments: one nozzle printed with the other's speeds and retraction."""
    big = reference_settings(BUNDLED_REFERENCE)
    small = resize_filaments(big, [f"#{i:06X}" for i in range(n_ref)])       # an X2D project with n_ref filaments
    keys = filament_keys()
    out = adapt_settings(small, ["#FF0000", "#00FF00", "#0000FF"], 0, False,
                         src=[n_ref - 1, 0, n_ref // 2])                     # re-ordered: any mixing would show
    for key, val in small.items():
        if key in keys or key in ("flush_volumes_matrix", "different_settings_to_system", "inherits_group",
                                  "enable_support", "support_type"):
            continue
        assert out[key] == val, key
    for key in keys & set(small) - {"filament_colour", "filament_self_index"}:      # those two are rewritten
        k = len(small[key]) // n_ref
        assert len(out[key]) == 3 * k, key
        assert out[key][:k] == small[key][(n_ref - 1) * k:n_ref * k], key
    assert out["filament_self_index"] == [str(i + 1) for i in range(3)
                                          for _ in range(len(small["filament_self_index"]) // n_ref)]


def test_filament_key_list_covers_the_reference() -> None:
    """Every array of the 17-filament reference whose length 17 divides is a per-filament key (17 is prime: nothing
    else has such a length) or one of the known exceptions; regenerate with scripts/filament_keys.py."""
    ref = reference_settings(BUNDLED_REFERENCE)
    n = len(ref["filament_settings_id"])
    by_length = {k for k, v in ref.items() if isinstance(v, list) and len(v) >= n and len(v) % n == 0}
    assert by_length - filament_keys() == {"filament_nozzle_map", "filament_volume_map", "flush_volumes_matrix"}


@pytest.mark.skipif(not REF.exists(), reason="reference project not present")
def test_adapt_real_reference_lengths() -> None:
    ref = reference_settings(REF)
    n_ref = len(ref["filament_settings_id"])
    out = adapt_settings(ref, ["#E05028", "#161616"], default_slot(ref), supports=False)
    for k, v in ref.items():
        if isinstance(v, list) and k not in ("different_settings_to_system", "inherits_group",
                                             "flush_volumes_matrix") and len(v) % n_ref == 0 and len(v) >= n_ref:
            assert len(out[k]) == len(v) // n_ref * 2, k
    n_ext = len(ref["flush_volumes_matrix"]) // (n_ref * n_ref)
    assert len(out["flush_volumes_matrix"]) == n_ext * 4


def test_missing_exe_warns(tmp_path: Path) -> None:
    r = slice_3mf(tmp_path / "x.3mf", exe=tmp_path / "nope.exe")
    assert not r.ok and "not found" in r.error


def test_read_result(tmp_path: Path) -> None:
    (tmp_path / "result.json").write_text(json.dumps({
        "return_code": 0, "error_string": "Success.",
        "sliced_plates": [{"total_predication": 100.5, "warning_message": "w",
                           "feature_type_times": {"Support": 7.0, "Support interface": 3.0, "Outer wall": 50},
                           "filaments": [{"total_used_g": 1.5}, {"total_used_g": 0.5}]}]}))
    r = read_result(tmp_path, 1)
    assert r.ok and r.seconds == 100.5 and r.grams == 2.0 and r.support_seconds == 10.0 and r.warnings == ["w"]
    (tmp_path / "result.json").write_text(json.dumps({"return_code": -50, "error_string": "Nothing to be sliced"}))
    bad = read_result(tmp_path, 1)
    assert not bad.ok and "Nothing" in bad.error


def test_grid_positions() -> None:
    pos = grid_positions((30, 30), 10, (256, 256))
    assert pos is not None and len(pos) == 10
    xs = sorted({round(x, 3) for x, _ in pos})
    assert min(np.diff(xs)) >= 38 - 1e-9
    assert all(15 <= x <= 241 and 15 <= y <= 241 for x, y in pos)
    assert grid_positions((200, 200), 10, (256, 256)) is None


@pytest.mark.slow
@pytest.mark.skipif(find_exe() is None or not REF.exists(), reason="Bambu Studio or reference not present")
def test_slice_t_shape_supports(tmp_path: Path) -> None:
    stem = trimesh.creation.box([6, 6, 12]).apply_translation([0, 0, 6])
    bar = trimesh.creation.box([30, 6, 3]).apply_translation([0, 0, 13.4])
    t = trimesh.boolean.union([stem, bar], engine="manifold")
    proj = read_project(write_inline_3mf(tmp_path / "t.3mf", t, np.eye(4)))
    ref = reference_settings(REF)
    part = Part("t", 0, np.asarray(t.vertices), np.asarray(t.faces))
    res = {}
    for sup in (False, True):
        f = write_project(proj, "t", 1, [part], tmp_path / f"t_{sup}.3mf",
                          settings=adapt_settings(ref, ["#FF0000"], default_slot(ref), sup))
        res[sup] = slice_3mf(f, work_dir=tmp_path / f"out_{sup}")
        assert res[sup].ok, res[sup].error
    assert res[False].support_seconds == 0
    assert res[True].support_seconds > 0
    assert res[True].seconds > res[False].seconds


def test_exit_hang_is_cut_short(tmp_path: Path) -> None:
    """A CLI that writes result.json and then never exits is killed after the grace period."""
    import sys
    import time

    from pokefit.slicer import _run_until_result

    script = tmp_path / "fake.py"
    script.write_text("import json, time\n"
                      "json.dump({'return_code': 0, 'sliced_plates': [{'total_predication': 5}]}, open('result.json', 'w'))\n"
                      "time.sleep(60)\n")
    t0 = time.time()
    rc = _run_until_result([sys.executable, str(script)], tmp_path, timeout=30, grace=1.0)
    assert rc is None and time.time() - t0 < 10
    assert read_result(tmp_path, 1).seconds == 5


@pytest.mark.skipif(find_exe() is None or not REF.exists(), reason="Bambu Studio or reference not present")
def test_slice_writes_a_print_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--export-3mf: the sliced .gcode.3mf a printer takes (G-code, its md5, plate thumbnail). Also a
    RELATIVE output folder (the CLI runs inside it, so a relative --outputdir once landed one deeper)."""
    import zipfile
    box = trimesh.creation.box([10, 10, 6]).apply_translation([0, 0, 3])
    proj = read_project(write_inline_3mf(tmp_path / "b.3mf", box, np.eye(4)))
    ref = reference_settings(REF)
    f = write_project(proj, "b", 1, [Part("b", 0, np.asarray(box.vertices), np.asarray(box.faces))], tmp_path / "b1.3mf",
                      settings=adapt_settings(ref, ["#FF0000"], default_slot(ref), False))
    monkeypatch.chdir(tmp_path)
    res = slice_3mf(f, work_dir="out", export_name="b.gcode.3mf")
    assert res.ok, res.error
    names = zipfile.ZipFile(res.print_file).namelist()
    assert {"Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5", "Metadata/plate_1.png"} <= set(names)


def test_cli_keeps_the_projects_track_switch(tmp_path: Path) -> None:
    # The Bambu CLI resets these to false unless passed as options; a project that has them on passes them on.
    import zipfile
    f = tmp_path / "p.3mf"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("Metadata/project_settings.config",
                   json.dumps({"has_filament_switcher": "1", "enable_filament_dynamic_map": "0"}))
    assert cli_kept_settings(f) == ["--has-filament-switcher=1"]
    assert cli_kept_settings(tmp_path / "missing.3mf") == []



def _gcode_header(gcode: Path) -> dict[str, list[str]]:
    """The settings Bambu Studio printed at the top of a G-code file (`; key = v1,v2,...`)."""
    import re
    out: dict[str, list[str]] = {}
    for m in re.finditer(r"^; ([A-Za-z0-9_]+) = (.*)$", gcode.read_text(encoding="utf-8", errors="replace"), re.M):
        v = m.group(2)
        sep = ";" if (";" in v and '"' in v) or m.group(1) in ("filament_type", "filament_ids") else ","
        out[m.group(1)] = v.split(sep)
    return out


def _tool_temperatures(gcode: Path) -> dict[int, set[int]]:
    """The nozzle temperatures set after each tool change (`T<i> H..`, then `M104/M109 ... S<t>`)."""
    import re
    tool: int | None = None
    temps: dict[int, set[int]] = {}
    for line in gcode.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        m = re.match(r"T(\d+) H", line)
        if m:
            tool = int(m.group(1))
            continue
        m = re.match(r"M10[49] .*?S(\d+)", line)
        if m and tool is not None and ("set nozzle temperature" in line or "Wipe tower reheat" in line):
            temps.setdefault(tool, set()).add(int(m.group(1)))
    return temps


# Header keys that differ between a mixed slice and single-filament ones by design: colours, maps, indices, and what
# depends on the nozzle grouping.
E2E_SKIP = {"filament_colour", "filament_multi_colour", "filament_map", "filament_nozzle_map", "filament_volume_map",
            "filament_self_index", "default_filament_colour", "filament_colour_type", "flush_volumes_vector",
            "filament_notes", "filament_extruder_variant", "filament_map_2", "retraction_distances_when_ec"}


@pytest.mark.skipif(find_exe() is None, reason="Bambu Studio not installed")
def test_each_filament_slices_as_its_own_profile(tmp_path: Path) -> None:
    """End to end through the real path (AMS spools -> presets -> adapt_settings -> write_project -> Bambu CLI): in a
    slice mixing PLA, PETG and a preset the project lacks (Bambu PETG HF), every per-filament value the G-code reports
    for filament i, and every nozzle temperature set after tool i, equals what filament i's own preset gives when it
    is sliced alone. This is what failed when a stale `filament_self_index` printed PLA at a PETG's 255 °C."""
    from pokefit.pipeline import Params, _slice_settings, open_session, slice_variants
    from pokefit.presets import PresetLibrary, default_system_profiles
    from pokefit.printer import AmsSlot
    system = default_system_profiles()
    if system is None:
        pytest.skip("no Bambu Studio system profiles")
    scene = trimesh.Scene()
    for i, (c, x) in enumerate((((200, 20, 20, 255), -12.0), ((20, 20, 200, 255), 0.0), ((20, 200, 20, 255), 12.0))):
        b = trimesh.creation.box((10.0, 10.0, 3.0))
        b.apply_translation([x, 0, 1.5])
        b.visual.face_colors = c
        scene.add_geometry(b, node_name=f"b{i}")
    glb = tmp_path / "three.glb"
    glb.write_bytes(scene.export(file_type="glb"))
    s = open_session(glb, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    s.presets = PresetLibrary(system=system)
    s.ams = [AmsSlot(0, "A1", "#C81414", "PLA", "", None, "GFL99"), AmsSlot(1, "A2", "#1414C8", "PETG", "", None, "GFG99"),
             AmsSlot(2, "A3", "#14C814", "PETG", "", None, "GFG02"), AmsSlot(3, "A4", "#FFFFFF", "PLA", "", None, "GFA00")]
    p = Params(magnets=0, bend=0, flat_base=0, texture_colours=3, supports="off", nozzles=[1, 1, 1])
    st = _slice_settings(s, p, False)
    assert st is not None
    names = list(st["filament_settings_id"])
    plan = s.spool_plan(p)
    assert plan is not None and len(set(a.type for a in plan.spools)) == 2          # really mixed
    res = slice_variants(s, p, x10=False, work_root=tmp_path / "mixed")
    assert res["auto"]["ok"], res["auto"]
    mixed_g = tmp_path / "mixed" / "auto" / "plate_1.gcode"
    mixed = _gcode_header(mixed_g)
    box = trimesh.creation.box((10.0, 10.0, 3.0))
    box.apply_translation([0, 0, 1.5])
    single: dict[str, dict[str, list[str]]] = {}
    for i, (name, spool) in enumerate(zip(names, plan.spools)):          # the oracle: each spool sliced alone
        stl = tmp_path / f"one{i}.stl"
        box.export(stl)
        s1 = open_session(stl, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / f"w{i}")
        s1.presets = s.presets
        s1.ams = [spool]
        p1 = Params(magnets=0, bend=0, flat_base=0, supports="off", colours=[spool.colour], nozzles=[1])
        r1 = slice_variants(s1, p1, x10=False, work_root=tmp_path / f"one{i}")
        assert r1["auto"]["ok"], r1["auto"]
        single[name] = _gcode_header(tmp_path / f"one{i}" / "auto" / "plate_1.gcode")
        assert single[name]["filament_settings_id"][0].strip('"') == name
    n = len(names)
    bad = [(key, i + 1, vals[i], single[name][key][0]) for key, vals in mixed.items()
           if key not in E2E_SKIP and len(vals) == n
           for i, name in enumerate(names) if len(single[name].get(key, [])) == 1 and single[name][key][0] != vals[i]]
    assert not bad, bad[:20]
    want = {i: int(single[name]["nozzle_temperature"][0]) for i, name in enumerate(names)}
    temps = _tool_temperatures(mixed_g)
    assert temps and all(v == {want[t]} for t, v in temps.items()), (temps, want)


def test_unprimed_tool_changes_are_counted() -> None:
    # A change inside the wipe-tower block (Bambu with the tower) or followed by tower extrusion is primed; one that
    # goes straight onto a wall (by object / tower off: the failed Cyndaquils) is not. The start G-code's load is not
    # counted.
    from pokefit.slicer import unprimed_changes
    start = "T0\n; FEATURE: Custom\nG1 E5\n"
    bare = "; CHANGE_LAYER\nM620 S1A\nT1 H-1\nM621 S1A\nG1 E2 F1200\n; FEATURE: Outer wall\nG1 X1 E.1\n"
    towered = "; CHANGE_LAYER\n; WIPE_TOWER_START\nT1 H-1\nG1 E9\n; WIPE_TOWER_END\n; FEATURE: Outer wall\nG1 E.1\n"
    labelled = "; CHANGE_LAYER\nT0\n; FEATURE: Prime tower\nG1 E9\n; FEATURE: Inner wall\nG1 E.1\n"
    assert unprimed_changes(start + bare + bare) == 2
    assert unprimed_changes(start + towered + labelled) == 0
    assert unprimed_changes(start + "; CHANGE_LAYER\nT255\n; FEATURE: Outer wall\n") == 0   # not a filament
    # The firmware's flush into the chute before the change primes it (by object, one colour per piece); L0 does not.
    flush = "; CHANGE_LAYER\nM620 S1A\nM620.10 A0 F187 L137.6 H0.4 T240\nM620.10 A1 F187 L137.6 H0.4 T240\nT1 H-1\n" \
            "; FEATURE: Outer wall\nG1 E.1\n"
    assert unprimed_changes(start + flush) == 0
    assert unprimed_changes(start + flush.replace("L137.6", "L0")) == 1
