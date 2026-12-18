"""The printer's loaded filaments via beambam (pokefit/printer.py), against a fake `beambam status`."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
import trimesh

from pokefit.pipeline import (BUNDLED_REFERENCE, Params, _print_slots, analyse, open_session, print_ams_slots,
                              printed_filaments)
from pokefit.printer import (CameraProxy, PrinterError, ams_slots, beambam_command, print_file_check,
                             print_file_summary,
                             print_progress, read_state, send_print, track_switch)

STATE = {"print": {
    "ams": {"ams": [
        {"id": "1", "info": "10001103", "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "FFFFFFFF", "state": 11}]},
        {"id": "0", "info": "10001003", "tray": [
            {"id": "1", "tray_type": "PETG", "tray_color": "1414C8FF", "tray_sub_brands": "PETG HF", "state": 11},
            {"id": "0", "tray_type": "PETG", "tray_color": "C81414FF", "state": 11},
            {"id": "2", "state": 0},                                   # empty
            {"id": "3", "tray_type": "", "tray_color": "", "state": 11},   # no filament reported
        ]},
    ]},
    "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "000000FF"},
}}


def test_slots_in_ams_order_with_labels() -> None:
    got = [(a.label, a.slot, a.type, a.colour) for a in ams_slots(STATE)]
    assert got == [("A1", 0, "PETG", "#C81414"), ("A2", 1, "PETG", "#1414C8"), ("B1", 4, "PLA", "#FFFFFF"),
                   ("Ext", 254, "TPU", "#000000")]


def test_nozzle_routing_from_the_unit_info() -> None:
    # Unit 0 feeds nozzle 0, unit 1 nozzle 1, the external spool is not an AMS unit.
    assert [a.extruder for a in ams_slots(STATE)] == [0, 0, 1, None]
    assert not track_switch(STATE)
    # With a Filament Track Switch (X2D report): bits 8-11 read 0xE and `device.fila_switch` is present.
    fts = json.loads(json.dumps(STATE))
    for unit in fts["print"]["ams"]["ams"]:
        unit["info"] = "10001E03"
    fts["print"]["device"] = {"fila_switch": {"in": [-1, -1], "info": 0, "out": [1, 0], "stat": 0}}
    assert [a.extruder for a in ams_slots(fts)] == [None] * 4
    assert track_switch(fts)
    # The switch's inlet is bits 24-27 (the user's X2D: A/C 10001E03 = inlet 0, B/D 11001E03 = inlet 1).
    assert [a.inlet for a in ams_slots(fts)] == [0, 0, 0, None]
    fts["print"]["ams"]["ams"][0]["info"] = "11001E03"           # the unit holding B1
    assert [a.inlet for a in ams_slots(fts)] == [0, 0, 1, None]
    assert [a.inlet for a in ams_slots(STATE)] == [None, None, None, None]     # no switch: no inlet


def _fake(tmp_path: Path, body: str, code: int = 0) -> str:
    script = tmp_path / "fake_beambam.py"
    script.write_text(f"import sys\nprint({body!r})\nsys.exit({code})\n", encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


def test_read_state_runs_beambam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POKEFIT_BEAMBAM", _fake(tmp_path, "connecting...\n" + json.dumps(STATE)))
    assert beambam_command() is not None
    assert ams_slots(read_state())[0].label == "A1"
    monkeypatch.setenv("POKEFIT_BEAMBAM", _fake(tmp_path, "auth failed", 2))
    with pytest.raises(PrinterError, match="failed"):
        read_state()
    monkeypatch.setenv("POKEFIT_BEAMBAM", _fake(tmp_path, "no json here"))
    with pytest.raises(PrinterError, match="no JSON"):
        read_state()


def test_figure_colours_match_the_loaded_filaments(tmp_path: Path) -> None:
    s = trimesh.Scene()
    for i, (c, x) in enumerate((((200, 20, 20, 255), -6.0), ((20, 20, 200, 255), 6.0))):
        b = trimesh.creation.box((10.0, 10.0, 16.0))
        b.apply_translation([x, 0, 8.0])
        b.visual.face_colors = c
        s.add_geometry(b, node_name=f"b{i}")
    path = tmp_path / "two.glb"
    path.write_bytes(s.export(file_type="glb"))
    sess = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    sess.ams = ams_slots(STATE)
    rep, _ = analyse(sess, Params(magnets=0, bend=0, flat_base=0))
    by_colour = {m["colour"].upper(): m for m in rep.import_map}
    # Red goes to A1 (target 1), blue to A2 (target 2): the AMS order, not the project's slots.
    assert by_colour["#C81414"]["target"] == 1 and by_colour["#1414C8"]["target"] == 2


def test_print_progress_unpacks_both_nozzles() -> None:
    report = {"print": {
        "gcode_state": "RUNNING", "subtask_name": "squirtle", "mc_percent": 42, "layer_num": 80,
        "total_layer_num": 190, "mc_remaining_time": 72, "bed_temper": 69.5, "bed_target_temper": 70.0,
        "print_error": 0,
        # X2D: current temperature in bits 0-15, target in 16-31.
        "device": {"extruder": {"info": [{"id": 1, "temp": 27}, {"id": 0, "temp": (250 << 16) | 248}]}},
    }}
    p = print_progress(report)
    assert (p.state, p.job, p.percent, p.layer, p.layers, p.remaining_min) == ("RUNNING", "squirtle", 42, 80, 190, 72)
    assert [(n.id, n.temp, n.target) for n in p.nozzles] == [(0, 248.0, 250.0), (1, 27.0, 0.0)]
    assert (p.bed, p.bed_target, p.error) == (69.5, 70.0, 0)
    # A single-nozzle report (no device.extruder): the top-level nozzle fields.
    one = print_progress({"print": {"gcode_state": "IDLE", "nozzle_temper": 30, "nozzle_target_temper": 0}})
    assert [(n.temp, n.target) for n in one.nozzles] == [(30.0, 0.0)] and one.layers == 0


def _alive(pid: int) -> bool:
    if sys.platform == "win32":     # (os.kill on Windows would TERMINATE the process)
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_camera_proxy_starts_and_kills_its_whole_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake `beambam camera --bind HOST:PORT` that, like the real one, has a child (ffmpeg) and listens.
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "fake_camera.py"
    script.write_text(
        "import socket, subprocess, sys, time\n"
        "host, port = sys.argv[sys.argv.index('--bind') + 1].split(':')\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
        "s = socket.socket(); s.bind((host, int(port))); s.listen()\n"
        "time.sleep(120)\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{script}"')
    cam = CameraProxy(_free_port())
    url = cam.start(timeout=20)
    assert url == f"http://127.0.0.1:{cam.port}/cam.mjpeg"
    assert cam.start() == url                       # already running: reused
    child = int(pidfile.read_text())
    assert _alive(child)
    cam.stop()
    t = time.time()
    while _alive(child) and time.time() - t < 10:
        time.sleep(0.2)
    assert not _alive(child)                        # the grandchild (ffmpeg) went too
    assert not cam._listening()


def test_camera_proxy_reports_a_failed_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # beambam exits through sys.exit(message): the message goes to stderr.
    script = tmp_path / "fake_fail.py"
    script.write_text("import sys\nsys.exit('credentials missing - provide --ip --code --serial')\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{script}"')
    with pytest.raises(PrinterError, match="credentials missing"):
        CameraProxy(_free_port()).start(timeout=20)


def _print_file(path: Path) -> Path:
    import zipfile
    ps = {"curr_bed_type": "Supertack Plate", "supertack_plate_temp_initial_layer": ["45", "70"],
          "filament_type": ["PLA", "PETG"], "filament_colour": ["#8ECAD8", "#B49478"],
          "filament_settings_id": ["Generic PLA @BBL X2D 0.4 nozzle", "Generic PETG @BBL X2D 0.4 nozzle"]}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps(ps))
    return path


def test_print_file_summary(tmp_path: Path) -> None:
    got = print_file_summary(_print_file(tmp_path / "f.gcode.3mf"))
    assert got["plate"] == "Supertack Plate"
    assert [(f["filament"], f["type"], f["colour"], f["bed_temp"]) for f in got["filaments"]] == [
        (1, "PLA", "#8ECAD8", "45"), (2, "PETG", "#B49478", "70")]


def test_send_print_passes_one_slot_per_filament(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake beambam that records its arguments (no printer is touched).
    log = tmp_path / "args.json"
    script = tmp_path / "fake_print.py"
    script.write_text("import json, sys\n"
                      f"open({str(log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                      "print('start_print queued: f.gcode.3mf (slot=8,10)')\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{script}"')
    f = _print_file(tmp_path / "f.gcode.3mf")
    out = send_print(f, [8, 10])
    assert json.loads(log.read_text()) == ["print", str(f), "--slot", "8,10"]
    assert "queued" in out
    with pytest.raises(PrinterError, match="0..15"):
        send_print(f, [8, 99])
    fail = tmp_path / "fake_refuse.py"
    fail.write_text("import sys\nsys.exit('AMS slot 10 is empty')\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{fail}"')
    with pytest.raises(PrinterError, match="slot 10 is empty"):
        send_print(f, [8, 10])


def test_print_file_check_reads_beambams_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake `beambam analyze --json` (the real one reads only the file; nothing here touches a printer).
    log = tmp_path / "args.json"
    report = {"plate": {"predicted_seconds": 6030, "weight_g": 19.62},
              "filaments": [{"id": 1, "nozzle": 0}, {"id": 2, "nozzle": 1}],
              "totals": {"nozzle_swaps": 0, "tool_calls_total": 150, "flush_volume_g": 0.0,
                         "prime_tower_g": 3.25, "waste_g": 3.25},
              "warnings": ["purge over 10 g"], "hints": ["put filament 2 on the other nozzle"]}
    script = tmp_path / "fake_analyze.py"
    script.write_text("import json, sys\n"
                      f"open({str(log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                      f"print({json.dumps(json.dumps(report))})\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{script}"')
    f = _print_file(tmp_path / "f.gcode.3mf")
    got = print_file_check(f)
    assert json.loads(log.read_text()) == ["analyze", "--json", str(f)]
    assert got == {"seconds": 6030, "grams": 19.62, "waste_g": 3.25, "purge_g": 0.0, "tower_g": 3.25,
                   "nozzle_swaps": 0, "tool_changes": 150, "nozzles": {"1": 0, "2": 1},
                   "warnings": ["purge over 10 g"], "hints": ["put filament 2 on the other nozzle"]}
    # An older beambam reports only the commanded purge: that is the waste then.
    del report["totals"]["prime_tower_g"], report["totals"]["waste_g"]  # type: ignore[attr-defined]
    report["totals"]["flush_volume_g"] = 1.5  # type: ignore[index]
    script.write_text(f"print({json.dumps(json.dumps(report))})\n", encoding="utf-8")
    old = print_file_check(f)
    assert (old["waste_g"], old["purge_g"], old["tower_g"]) == (1.5, 1.5, None)
    fail = tmp_path / "fake_fail.py"
    fail.write_text("import sys\nsys.exit('not a .gcode.3mf')\n", encoding="utf-8")
    monkeypatch.setenv("POKEFIT_BEAMBAM", f'"{sys.executable}" "{fail}"')
    with pytest.raises(PrinterError, match="not a .gcode.3mf"):
        print_file_check(f)


def test_print_slots_give_a_filament_without_a_close_spool_the_nearest_one(tmp_path: Path) -> None:
    """A green part matches none of the loaded spools: it still gets one (the nearest of the material the other
    filaments print in), so the slice offers Send to printer and the confirm panel shows beambam's verdict."""
    s = trimesh.Scene()
    for i, (c, x) in enumerate((((200, 20, 20, 255), -12.0), ((20, 20, 200, 255), 0.0), ((20, 200, 20, 255), 12.0))):
        b = trimesh.creation.box((10.0, 10.0, 16.0))
        b.apply_translation([x, 0, 8.0])
        b.visual.face_colors = c
        s.add_geometry(b, node_name=f"b{i}")
    path = tmp_path / "three.glb"
    path.write_bytes(s.export(file_type="glb"))
    sess = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    p = Params(magnets=0, bend=0, flat_base=0, texture_colours=3)
    assert print_ams_slots(sess, p) is None                     # the printer was not read
    sess.ams = ams_slots(STATE)
    spools = sess.ams_spools(p)
    green = [i for i, c in enumerate(sess.colours(p)) if c.upper() == "#14C814"]
    assert green and spools[green[0]] is None                   # nothing close to green is loaded
    slots = print_ams_slots(sess, p)
    assert slots is not None and len(slots) == len(spools)
    _, guessed = _print_slots(sess, p)
    assert guessed == [green[0] + 1]                            # the panel names it
    kind = sess.print_settings(p, False)[0]["filament_type"][green[0]]
    chosen = next(a for a in sess.ams if a.slot == slots[green[0]])
    assert chosen.type == kind or not any(a.type == kind for a in sess.ams if a.slot <= 15)
    # A colour matched to the external spool (254: beambam's --slot takes 0..15) is guessed onto an AMS tray too.
    ext = next(a for a in sess.ams if a.slot == 254)
    sess.ams_spools = lambda _p: [ext] + [None] * (len(spools) - 1)   # type: ignore[method-assign]
    slots2, guessed2 = _print_slots(sess, p)
    assert slots2 is not None and all(0 <= x <= 15 for x in slots2) and 1 in guessed2


def test_ams_ht_tray_is_numbered_by_its_unit() -> None:
    """An AMS HT (unit 128.., one tray) is slot 128.., as the firmware and beambam number it (u*4+t gave 512)."""
    st = json.loads(json.dumps(STATE))
    st["print"]["ams"]["ams"].append({"id": "128", "info": "10001003",
                                      "tray": [{"id": "0", "tray_type": "ABS", "tray_color": "202020FF", "state": 11}]})
    ht = [a for a in ams_slots(st) if a.type == "ABS"]
    assert [(a.slot, a.label) for a in ht] == [(128, "HT1")]


def _boxes(tmp_path: Path, colours: list[tuple[int, int, int]]) -> Path:
    s = trimesh.Scene()
    for i, c in enumerate(colours):
        b = trimesh.creation.box((8.0, 8.0, 12.0))
        b.apply_translation([i * 10.0 - 10.0, 0, 6.0])
        b.visual.face_colors = (*c, 255)
        s.add_geometry(b, node_name=f"b{i}")
    path = tmp_path / "boxes.glb"
    path.write_bytes(s.export(file_type="glb"))
    return path


def test_spool_plan_keeps_one_material(tmp_path: Path) -> None:
    """A colour matched more closely by a spool of another material takes the figure's main material when one of
    those is still "the same colour"; a filament with no close spool of the main material keeps the other one, and
    the plan says the materials mix. The profile each filament is sliced with is its tray's."""
    from pokefit.printer import AmsSlot
    path = _boxes(tmp_path, [(230, 230, 230), (30, 30, 230), (12, 12, 12)])
    sess = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    sess.ams = [AmsSlot(0, "A1", "#E6E6E6", "PLA", "", None, "GFL99"),
                AmsSlot(1, "A2", "#1E1EE6", "PLA", "", None, "GFL99"),
                AmsSlot(2, "A3", "#0C0C0C", "PETG", "", None, "GFG99"),        # black: only PETG is black
                AmsSlot(3, "A4", "#282828", "PLA", "", None, "GFL99")]        # dark grey PLA, ΔE ~10 from black
    p = Params(magnets=0, bend=0, flat_base=0, texture_colours=3)     # filaments: black, blue, white
    plan = sess.spool_plan(p)
    assert plan is not None
    # The black detail prints from the dark grey PLA (still "the same colour"), not the closer black PETG.
    assert [a.label for a in plan.spools] == ["A4", "A2", "A1"] and plan.guessed == []
    assert any("rather than A3" in n for n in plan.notes)
    assert _print_slots(sess, p)[0] == [3, 1, 0]
    # Without the grey PLA the black PETG stays, and the plan says the materials mix.
    sess.ams = sess.ams[:3]
    plan = sess.spool_plan(p)
    assert plan is not None and [a.label for a in plan.spools] == ["A3", "A2", "A1"]
    assert any(n.startswith("Mixed materials (PETG + PLA)") for n in plan.notes)
    ps = sess.print_settings(p, False)
    assert ps is not None and ps[0]["filament_type"] == ["PETG", "PLA", "PLA"]
    # A print that uses only the PLA filaments (a piece printed apart) is not warned about the PETG one, and a
    # guessed slot it never prints is not listed; the spools are the same.
    scoped = sess.spool_plan(p, used={2, 3})
    assert scoped is not None and [a.label for a in scoped.spools] == ["A3", "A2", "A1"]
    assert not any(n.startswith("Mixed materials") for n in scoped.notes)
    black = sess.ams[2]
    sess.ams = sess.ams[:2]                                  # no black spool at all: filament 1 is guessed
    full, part = sess.spool_plan(p), sess.spool_plan(p, used={2, 3})
    assert full is not None and full.guessed == [1] and part is not None and part.guessed == []
    sess.ams = [*sess.ams, black]
    # The figure's own print uses all three.
    rep, final = analyse(sess, p)
    assert printed_filaments(sess, p, final, float(rep.fit["scale"])) == {1, 2, 3}
    # The user's own choice is kept as it is, even another material than a close spool of the main one.
    sess.ams.append(AmsSlot(3, "A4", "#282828", "PLA", "", None, "GFL99"))
    p.filament_map = {"1": 3}
    plan = sess.spool_plan(p)
    assert plan is not None and plan.spools[0].label == "A3"


def test_inlet_advice_asks_with_a_time_for_each_way(tmp_path: Path) -> None:
    """Two colours, one per nozzle, both on track-switch inlet 0 (the flame's orange A4 + yellow C4): nothing is
    swapped behind the user's back (the spool plan keeps the closest colours), and the advice offers keeping it (with
    its reloads), the same yellow on the other inlet (B1, no new slice), and, with no such spool, moving one."""
    from pokefit.pipeline import inlet_advice
    from pokefit.printer import AmsSlot
    path = _boxes(tmp_path, [(249, 140, 54), (244, 238, 42)])
    sess = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    sess.track_switch = True
    a4 = AmsSlot(3, "A4", "#F98C36", "PLA", "", None, "GFL99", 0)
    b1 = AmsSlot(4, "B1", "#FFF144", "PLA", "", None, "GFL99", 1)
    b2 = AmsSlot(5, "B2", "#FCECD6", "PETG", "", None, "GFG99", 1)
    c4 = AmsSlot(11, "C4", "#F4EE2A", "PLA", "", None, "GFA00", 0)
    sess.ams = [a4, b1, b2, c4]
    p = Params(magnets=0, bend=0, flat_base=0, texture_colours=2)
    cols = sess.colours(p)
    yellow = 1 + max(range(2), key=lambda i: int(cols[i][3:5], 16))      # the greener one
    orange = 3 - yellow
    slots = [0, 0]
    slots[orange - 1], slots[yellow - 1] = 3, 11
    nozzles = [0, 0]
    nozzles[orange - 1], nozzles[yellow - 1] = 2, 1
    p.filament_map = {str(orange): 1, str(yellow): 4}                # A4 and C4, as the flame was sliced
    plan = sess.spool_plan(p)
    assert plan is not None and [a.label for a in plan.spools][yellow - 1] == "C4"     # not swapped silently
    adv = inlet_advice(sess, p, slots, nozzles)
    assert adv["reloads"] > 0 and set(adv["shared"]) == {"A4", "C4"}
    kinds = {o["kind"]: o for o in adv["options"]}
    assert kinds["keep"]["seconds"] == adv["seconds"] and kinds["keep"]["reloads"] == adv["reloads"]
    sp = kinds["spools"]
    assert sp["reloads"] == 0 and sp["nozzles"] is None and sp["seconds"] < adv["seconds"]
    assert sp["slots"][yellow - 1] == 4 and sp["slots"][orange - 1] == 3 and "B1 rather than C4" in sp["detail"]
    assert "move" not in kinds                                       # a loaded spool already reaches the best time
    # No yellow on the other inlet: move one of the two spools into a free slot of a unit on inlet 1 (B1, B3, B4).
    sess.ams = [a4, b2, c4]
    adv = inlet_advice(sess, p, slots, nozzles)
    kinds = {o["kind"]: o for o in adv["options"]}
    assert "spools" not in kinds
    mv = kinds["move"]
    assert mv["reloads"] == 0 and len(mv["moves"]) == 1 and mv["moves"][0]["to"] == "B1"
    assert mv["moves"][0]["swap_with"] is None and mv["seconds"] < adv["seconds"]
    moved = mv["moves"][0]["filament"]
    assert mv["slots"][moved - 1] == 4 and sorted(mv["nozzles"]) == [1, 2]
    # Unit B full of spools this print does not use: swap with the first of them.
    sess.ams = [a4, AmsSlot(4, "B1", "#000000", "PETG", "", None, "GFG99", 1), b2,
                AmsSlot(6, "B3", "#FFFFFF", "PLA", "", None, "GFL99", 1),
                AmsSlot(7, "B4", "#FF0000", "PLA", "", None, "GFL99", 1), c4]
    mv = {o["kind"]: o for o in inlet_advice(sess, p, slots, nozzles)["options"]}["move"]
    assert mv["moves"][0]["to"] == "B1" and mv["moves"][0]["swap_with"] == "B1"
    # Different inlets already, or no track switch: nothing to ask.
    sess.ams = [a4, b1, b2, c4]
    slots[yellow - 1] = 4
    assert inlet_advice(sess, p, slots, nozzles) == {"reloads": 0}
    sess.track_switch = False
    assert inlet_advice(sess, p, slots, nozzles) == {}
    # Before slicing, the report says it is coming (the closest colours share inlet 0).
    sess.track_switch = True
    rep, _ = analyse(sess, p)
    assert rep.toolchange.get("inlets", {}).get("reloads", 0) > 0


def test_import_file_new_slots_come_after_its_own(tmp_path: Path) -> None:
    """With the AMS read, the import file's filament i is the i-th loaded tray (`import_settings`), and a colour no
    spool is close to gets a slot after ALL of the file's filaments: numbered after the trays alone it named one of
    the project's own filaments, so nothing was added on import."""
    path = _boxes(tmp_path, [(200, 20, 20), (20, 20, 200), (20, 200, 20)])
    sess = open_session(path, reference_path=BUNDLED_REFERENCE, work_dir=tmp_path / "w")
    sess.ams = ams_slots(STATE)                       # red PETG A1, blue PETG A2, white PLA B1, TPU Ext
    p = Params(magnets=0, bend=0, flat_base=0, texture_colours=3)
    st = sess.import_settings()
    assert st is not None
    n = len(st["filament_settings_id"])
    assert st["filament_colour"][:3] == ["#C81414", "#1414C8", "#FFFFFF"]
    green = [m for m in sess.slot_matches(p) if m.colour.upper().startswith("#14C8")]
    assert len(green) == 1 and green[0].new and green[0].target == n + 1
