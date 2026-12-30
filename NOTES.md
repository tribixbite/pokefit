# Pokeball / pokefit — working tracker

Agents: read `AGENTS.md` first (rules, setup, architecture, gotchas). This file holds open work and the
measurements decisions still need. Paths under `~/Downloads`, `%APPDATA%` or `C:\git\pokeball_backup_*`
exist only on the original Windows machine (ask the user for the files).

## To do (prioritised)
000. **Nerf Elite-compatible squishy darts** (2026-12-29, user: <1 g each, aim 0.6 g; exact outside, exact socket; solid
   only the socket wall and the tip cone, the rest a springy hollow web). `printed/nerf_darts/` (git-ignored):
   `dart.py OUT [--variants 1,2,3,4] [--slice]` (module doc = design + why), checks `floating.py`, `layer_png.py`,
   `feature_mass.py`, `render.py`. User's measurements of an original: 72.5 long (ours may be shorter), 1/2" OD,
   1/4" hole 2 1/4" deep -> ours 12.7 x 66.0, socket 6.35 x 57.15 + 0.6 cap, 45 deg skirt + 5.5 mm blunt cone nose
   (one line), rim + spokes, a net of helical strands. The measured socket wall alone is ~0.63 g, so 0.6 g cannot be
   met; all four are 0.92-0.94 g. Socket is its own part with `wall_generator classic` (Arachne broke the one-line
   tube into pieces; classic alone drops the 0.5 mm strands). A 0.36 mm wall is dropped by the slicer entirely.
   v8 PRINTED 2026-12-29 in PETG (C4, slot 11, glow PETG, Generic PETG X2D 255 C = right settings): FAILED, the
   strands broke on touch and hundreds of strings ran between the darts. Cause: a strand rising through the layers is
   a stack of separate 0.5 mm dots (weak layer bonds), ~25 islands a layer -> 1.5-2.5k retractions per dart. Rule:
   springs must be lines in the layer plane joined to the socket, every layer one region per dart.
   v10 printed 2026-12-29: the user says it does not seal around the blaster's air peg; their reference
   (MakerWorld "1.47g Advanced Nerf Dart", copy in `printed/nerf_darts/ref_147/`, `analyse_ref.py`) seals: one
   closed wall, 0 % infill, a 5.68 mm rear cup only 9.4 mm deep. v11 SLICED, NOT PRINTED (awaiting OK + slot):
   `printed/nerf_darts/v11/slice/darts.gcode.3mf` (`dart.py v11 --slice --colour "#76D9F4" --settings
   ../ams_rails/ams_rails_x6.gcode.3mf --set wall_generator=arachne --set wall_loops=1`, 40.1 min, 3.04 g).
   All four: bore tapers 6.35 -> 5.3 mm over 10 mm (`throat_id`), fins 0.40, one part each. Alone with brim:
   #1 long 57 mm socket + 2 fins 0.873 g; #2 12 mm cup + 2 fins on the axis 0.583; #3 cup + 3 curved fins 0.755;
   #4 #3 + 3 mm rear collar + 0.4 floor 0.828. Found: the PETG settings file is classic, 2 loops, no thin walls,
   so v10's 0.45 fins printed as two-bead loops (+~50 % mass) and, as separate socket/rest parts, stood loose
   beside the socket; part-level wall settings are ignored by the CLI (set them project-wide). Short cups depart
   from the original "exact 2 1/4 in socket" spec (the reference does the same). `band_mass.py` = mass per height.
   v13 PRINTED 2026-12-30 (330 layers, FINISH, all 4 stood, almost no strings, `v13/done.jpg`) from D4 (slot 15, SUNLU PETG: 245/250 C, bed 70 Supertack), tip up, no brim (the
   user; both reviews, Fable + Gemini Neon, said tip up): `printed/nerf_darts/v13/slice/darts.gcode.3mf`
   (`dart.py v13 --slice --colour "#D4B1DD" --settings ../ams_rails/ams_rails_x6.gcode.3mf --set
   wall_generator=arachne --set wall_loops=1 --set nozzle_temperature=245 --set nozzle_temperature_initial_layer=250`,
   46.2 min, 3.53 g). User-measured air peg: ~4.5 mm x ~47 mm, so back to the 57.15 socket + 45 deg nose skirt;
   bore 5.0 with a 5.4 lead-in (`Dart.bore_profile`): TIGHT = 4.6 x 9 mm, RINGS = three 2-layer wiper ridges to 4.4.
   Alone: #1 TIGHT 2 straight fins 0.817 g; #2 RINGS 2 fins 0.823; #3 TIGHT 3 curved 0.961; #4 RINGS 2 curved +
   solid 3 mm nose front (CG 43 %) 0.929. Front +1 layer on all. Printed bore checked from G-code per layer.
   Blasters: A straight peg ~4.5 x 47 mm; B peg tapers ~4 -> 5.5 mm (length unmeasured). v15 (66 mm, funnel + cone
   bore, grip bands at z 30-39): one smooth band broke in retrieval, the other "worked better than anything so far";
   none seated fully in either blaster. Research report: `printed/nerf_darts/reports/Nerf dart blaster compatibility.md`
   (notes in `research_notes/`): Hasbro pegs sit in a valve the dart's rear face must push open (US7287526B1), so
   full seating matters; the barrel seals on the OD; B looks like a Buzz Bee thick post (needs ~5.8 bore).
   v16 PRINTED 2026-12-30 (FINISH, 270 layers, error 0, all 8 standing: `v16/done.jpg`) from D4 (slot 15), sent after the user's "start print, don't ask": 8 darts, 2 rows
   (dart 1 front left, 5 back left), `v16/slice/darts.gcode.3mf` (v13 command with `v16 --variants 1,2,3,4,5,6,7,8`;
   70.3 min, 6.54 g). User's changes: 54 long, body 12.3 + nose 12.7, rear cup then gentler taper, 0.2 spring tooth
   1.5 tall. Designed with Fable + Gemini Neon xhigh (`scratchpad v16_brief.md`; dart.py v16 comment): bore CUP 9.8 x 2
   -> 5.8 at z 8 -> 4.8 at z 30, socket 48.0; grip 4.5 at z 43-46 for A. #1 closed tooth ring 12.7; #2-#8 split arcs
   (`tooth_arc` 50 deg, free tips): #2 tips 12.7, #3 13.1, #4 13.5, #5 13.1 no grip, #6 13.1 + v15 long band 4.45 at
   z 37-46, #7 3 fins, #8 solid 3 mm nose front (CG 42 %). Alone 0.81 / 0.79 x5 / 0.89 / 0.87 g. Fixed: fins now fill
   inside the nose skirt (a 48 mm socket's top stood alone there); my section checks had swapped trimesh args
   (always z=1): use keywords (`floating.py` was right).
   Next: the user's results per dart (seating on A and B, hold, firing, flight, breakage) -> v17.
00. **Boxsmith box in beambam** (live at beambam.boo/print, "Make a box" > "Copy a Boxsmith box exactly";
   `site/src/lib/box/sheets.ts`, CLI `site/scripts/boxsheets.ts <sheets.zip> <out> --title NAME`). Push to beambam and
   pokefit main is allowed any time (pull first, watch CI).
   READY TO PRINT, not printed: pokebox-8x3-04 (`printed/magnet_box/pokebox_04_svg_sheets.zip`) rebuilt 2026-12-29 into
   `printed/magnet_box/pokebox_04_sheets3d_v5/` (7 plate 3MFs, all-plates, assembled*.3mf). Sliced with the fixed
   code (real X2D process): 12.4 h, 412 g in total; per plate h: 2.55 / 1.33 / 2.12 / 0.97 / 3.27 / 1.25 / 0.96.
   Assembled view checked on beambam.boo 29 Dec (screenshots: closed/open, nothing missing). Engraving on plates 1, 2, 5, 6; plates 2 and 6 have a prime tower (room found), 1 and 5 none (bed full: watch
   plate 1's face for the 2 nozzle switches on layers 1-2). Re-slice: scratchpad-style `slice_plates.py SRC OUT`
   calling `beambam.slice_service.slice_project` per plate. Needs the user's spools/slots and OK before any print.
   Checked live 2026-12-29: stroke-only SVG accepted on the box panel (cut keeps only the outer closed stroke, the
   rest is dropped as loose, by design; engrave keeps all). Lid art orientation pinned by a box.test.
   beambam CI: macOS jobs get cancelled by GitHub runner capacity ("not acquired by Runner"), not test failures:
   `gh run rerun <id> --failed`.
   Open: PRINT_FIT 0.05 untested (needs a print); Thingiverse import never run against the live API (needs an app
   token); the daemon fix reaches other machines only with a beambam release (ask before tagging).
0. **Print history and "Print again"** (2026-12-22, local app; Printer card fold, `web/src/history.ts`,
   `pokefit/reprint.py`, `printer.print_history`; server `/api/printer/history|reprint_source|reprint`).
   - Done and checked in the local UI: history = Bambu Cloud tasks (`beambam cloud-history --json`: the user ran
     `beambam cloud-login`, session in `~/.x2d/cloud_session.json`, valid to 2027-12) + `beambam files cache`.
     A printer's print file is G-code only, so meshes come from the MakerWorld design (`beambam cloud-pull-design`,
     cached in `pokefit_out/reprint/designs/`) and settings from the printed file.
   - **NEXT PRINT (queued): Yoto card holders, 4 white then 4 darker blue, by object** (the user asked for "darker
     blue and white", 22 Dec). File: `printed/yoto_reprint/yoto_wb.gcode.3mf` (git-ignored; Bambu 3 h 27 min,
     40.6 g, filament 1 = white #FFFFFF, filament 2 = blue #2850E0, 0 unprimed changes). It was sliced for slot 7
     (B4) white + slot 5 (B2) blue, but on 25 Dec B4 holds pink #F95D73, no white spool is loaded and B2 is empty
     (the #2850E0 blue now sits in C1 = slot 8): the white must be loaded first and the user names the slots. Steps for the agent:
     1. `POKEFIT_BEAMBAM_URL=http://127.0.0.1:8765 .venv/Scripts/python scripts/send_print.py
        printed/yoto_reprint/yoto_wb.gcode.3mf --slots <white>,<blue>` (reads only: printer state, the file's T/M104/
        unprimed check, a camera frame `printed/yoto_reprint/yoto_wb_plate.jpg`, beambam's spool plan).
        The daemon must be running: `C:/git/beambam/.venv/Scripts/beambam.exe daemon --http 127.0.0.1:8765
        --cors-origin https://pokefit.party --camera` (check `curl -s 127.0.0.1:8765/state` first).
     2. Look at the frame (plate clear?) and the plan (colour per slot). Slots the user names are binding: never
        substitute a same-coloured slot. A RUNNING/PAUSE job is the user's: never pause, resume or stop it.
     3. With the user's OK for this print: the same command with `--send` (it waits for RUNNING).
     On 24 Dec 18:40 the printer was PAUSED (error 117604392) on a caddy job the user started themselves.
   - Printed 23-24 Dec by script (files and scripts in `printed/ams_rails/`, `printed/yoto_caddy/`): the user's AMS
     2 Pro -> 1" extrusion rails (6, PETG, laid on the 2 mm backbone; how they fit is not known yet); the Yoto caddy
     handle + 4 heart caps as ONE spliced plate of two single-colour slices (`caddy_splice.py`: a hand-off's nozzle
     load line runs at X100 Y0, keep finished pieces 60 mm from it: `splice.check_all` caught it); the caddy's name
     tag (`nametag.py`, by layer with tower). Settings for the caddy parts came from the printer's file of the last
     caddy body print (`printer.pull_printer_file`, X2D 5 walls 10 % infill Generic PLA). `slicer.unprimed_changes`
     takes the G-code TEXT (`seqprint.print_file_gcode(f)[1]`), not a path: a path returns 0 for anything.
     25 Dec: 2 more caps in yellow B1 (`caps_one.py`, `send_print.py --slots 4`), printed; then a second name tag
     (`nametag.py SRC SETTINGS OUT TEXT_COLOUR PLATE_COLOUR`): text C1 #2850E0 on plate B1 #FFF144, `--slots 8,4`,
     23.6 min, 6.0 g, 0 unprimed, RUNNING. AMS on 25 Dec: C1 is now blue #2850E0 and B2 is empty.
     25 Dec: the name tag paused on HMS 0702-8028 (Bambu's text: "Failed to feed filament to the extruder", e.g. a wrong
     AMS-track switch binding). It was not the binding (C1 printed fine through it on 10-14 Dec, cloud history): the
     user fixed the freshly moved spool. Decode codes from `C:/Program Files/Bambu Studio/resources/hms/hms_en_20P.json`
     (`ecode` = print_error in hex). Then a reindeer hoof-print snow stamp, designed for speed
     (`printed/reindeer/stamp.py SETTINGS OUT '#RRGGBB' 0.76 4.5`: two egg-cut halves 108 x 95 mm as 0.76 mm plates
     face down + a 1.6 mm cross of ribs as the handle, 0.28 layers, the eSUN PLA+ spool's 16 mm3/s, fast first
     layer): Bambu 14 min 49 s total (5 min 9 s of it start-up), 8.1 g, A2 brown, sent.
     26 Dec: a laser-cut gift box for 24 magnet figures in Boxsmith (boxsmith.svideo.org, a friend's tool), now with
     a 1" cell per figure: inside 224.2 x 82.2 x 25.4 mm (8 x 25.4 + 7 x 3 walls), `cfg.doubleBottom` insert (walnut)
     with 24 x 15.6 mm holes CUT through it at 28.4 mm pitch over the solid floor (Luma's approach; checked on the
     exported sheet: centred, pitch exact). Link `printed/magnet_box/boxsmith_link.txt`, rebuilt by
     `node build_link.mjs boxsmith_base.json boxsmith_link.txt out.json` with Boxsmith's own `share.js` (copied to
     `boxsmith_src/`; links are zlib with a preset dictionary now: decode with its `decodeLink`). Art coordinates must
     be 0..100 units (its compact packing rejects larger) with `patterns.innerbase.artWidth` giving the real width.
     Boxsmith has no dividers: `printed/magnet_box/dividers.py out.svg` draws the egg-crate (2 long + 7 cross half-lap
     strips, 25.0 mm tall, 3.1 mm slots, kerf 0.15, fit-test comb). Exports: hook `URL.createObjectURL`, click
     "All SVG sheets as ZIP", unzip in-page with `DecompressionStream('deflate-raw')` (the per-sheet button ignores
     the sheet select). Render: `scene.py example.png` (imports dividers.py dims). Open: holes 3 mm deep (insert =
     wall stock) vs the spec's 1-2 mm: `cfg.innerThickness` 1.5 would do it but also thins the inner walls.
   - Open: (a) slices with the last print's filament preset (Generic PLA Silk) for every colour: beambam warns
     profile vs loaded spool; use each chosen spool's preset (as `Session.print_settings` does). (b) Our prints do
     not appear in the cloud history (beambam sends task_id 0; Bambu Studio's `lan_file` jobs do, after it registers
     a cloud task): find Studio's task-registration call, or print through `beambam cloud-print`, and check on the
     next approved print. (c) The design's default profile is fetched (beambam has no instance id option). (d) The
     site cannot show history: the daemon has no history routes. (e) "Add magnet pockets" = open the design in the
     editor (not wired from the panel yet). (f) Bambu's captcha after ~10 quick design downloads.
0b. **Share links** (2026-12-26, idea from Boxsmith's `share.js`; `web/src/share.ts` + tests, main.ts `load(...,
   {url, shared})`, `copyShareLink`, Export card "Copy share link"): `?url=<model>#fit=<token>`, token = format byte 1
   + deflate (fflate, preset `DICTIONARY`) of `{p: Params that differ from main.ts defaults}`, base64url. Printer
   settings (`NOT_SHARED`: slot, settings_source, process, filament_map, nozzles) stay out; `pockets` and `magnets`
   always go (null = automatic), else an earlier export reopens with its old pockets (`pipeline.reopened`); paint /
   limbs carry `simplify`. A link's values apply from the first engine call, win over `made_with`, and are never
   remembered as prefs (`madeBefore`/`madeValues`). CHECKED in Chrome on the browser engine (served `web/dist` on
   8772, `printed/pokemon/` with CORS on 8773): height 22, 3 magnets, piece paint applied; the page's own link decodes
   to the same fit (156 chars). Open: (a) the Share box was not seen in a screenshot (the tab's captures timed out);
   (b) the link also carries load-time values main.ts `defaults` lacks (join, copies, one_plate, print_turn...):
   harmless bytes; (c) Reshape's UI list is not rebuilt from shared `limbs` (the engine applies them); (d) a
   dropped file has no URL: the user types where it is hosted (GitHub raw allows CORS; release assets do not).
0c. **Saved projects** (2026-12-26, `web/src/projects.ts` + tests, main.ts "saved projects" block, header "Recent"
   panel + the empty view's list): every figure opened from a file/drop/handoff/link is kept in IndexedDB (file once
   per SHA-256, fit = `sharedParams`), autosaved every 3 s when it changed; reopening = `load()` with the saved
   settings as `shared` and `project` (continues that record). CHECKED in Chrome on the browser engine (local
   `web/dist`): open records it, rotate 45 deg + height 21 autosaved, reload -> Recent -> reopened at 45 deg, same
   single record; two-step Delete removed project and file (first try failed: the 4 s arm window ran out, now 6 s
   and kept across re-renders); no console errors. Not saved: figures from photos or `?path=` (no file), files over
   120 MB. LIVE (pokefit.party after 2edaff2, CI green): a generated STL opened, rotate 30 autosaved, reload ->
   Recent -> reopened at 30, one record; test project deleted again. 26 Dec LIVE with `printed/pokemon/Eevee.3mf`: its 2
   old pockets found, height 28 autosaved, reload -> Recent -> 28 with the same pockets while the remembered height
   (prefs) stayed 24; no console errors. Phone width (390 px iframe): the panel ran 3 px off the left (`100vw` counts
   a desktop scrollbar) -> `max-width: calc(100% - 24px)`. Open: no thumbnails; no rename; a file opens at the
   REMEMBERED height (prefs), not its own size, so an export's old pockets can fall off a smaller figure (the user's
   phone remembered 6 mm: Eevee failed to load on an inf pocket seat in the JSON, fixed: z null + Not cut). Ask the
   user whether a fitted export should open at its own size.
0d. **Printed Pokemon library** (2026-12-26): `printed/pokemon/` (git-ignored): 13 figures, one 3MF each,
   `index.json`: per figure `height_mm` apart from `footprint_mm` (x/y) and `footprint_min_rect_mm` (smallest
   rectangle from above, for box sizes), pockets, prints per cloud task; Cyndaquil (2 pieces) also `assembled`
   (19.48 x 33.14 x 22.49 via pokefit's join at the printed scale 0.7498). Rebuild:
   `.venv/Scripts/python printed/pokemon/build_library.py SURVEY_DIR` (survey*.json = pocket survey, in the session
   scratchpad `pkdex/`). Cloud history: `printed/pokemon/cloud_history/` (`fetch_history.py` -> tasks.json, all 161
   tasks 2026-10-05..12-23; task_details.json = raw `get_task` records; task_plates.json). Printer storage:
   `beambam files /` lists ~50 old print files (root) + 7 in cache/; pulled the Squirtle-ish ones to
   `printed/pokemon/printer_files/` (none is the mini Squirtle plate: `eevee_v1.stl` now holds an Eevee plate).
   KEY METHOD: a task's `plate_N.json` (cloud configs, small) gives each object's FIRST-LAYER bbox and area, so
   pockets show as missing area. Squirtle mini (48 printed): first layer 16.17 x 17.62 mm, 115.33 mm2 vs the local
   file's 142.54: two 4.18 pockets (27.4); so the prints HAD 2 pockets though no local file has them (Downloads,
   printed/, .pokefit_cache, Temp all checked). Re-cut: `printed/squirtle_mini_2pockets.3mf` (pocket_wall 0.5; at 0.8
   only 1 fits; fill 2.5 also gives 2): 115.72 mm2. `oldpockets.strip_pockets` does NOT find its pockets on reopen
   (also the 1-pocket export): not looked into. Jolteon pockets 3.9-4.2 deep; Jolteon's first layer 98.89 vs cloud
   99.16 (validates the method). Jigglypuff (3) and Cyndaquil (~8) counts from the tracker (LAN prints).
   Storage box, figures lying on a side (27 Dec; the user: skip Mew, Jigglypuff printed smaller, every cell the same
   size). `printed/magnet_box/boxes.json` holds both boxes ("standing" = the 26 Dec 1" box, "lying"); build_link.mjs,
   dividers.py and scene.py take the box name as their last argument (standing still rebuilds the old link and
   divider sheet byte for byte). Lying: 8 x 3 cells 26.5 wide x 37.5 front-back, 25.4 clear height, inside 233 x
   118.5 x 25.4, walnut insert with the divider grid ENGRAVED (Boxsmith has no dividers; a plain insert showed no
   grid): lines 5 mm short of the walls (full width: "SVG exceeds the available area") inside a 3 mm frame (Boxsmith
   engraves all inside the art's outline but enclosed holes: without it the end rows came out solid); checked on its
   exported walnut sheet: 24 clear cells, strips 3 wide on the divider lines. 2 long + 7 cross strips 25.0 tall: `boxsmith_link_lying.txt`,
   `dividers_lying.svg`, `example_lying.png` (`scene.py example_lying.png 1600 lying` prints each library figure's
   pose and clear space; sizes from `printed/pokemon/box_sizes.py`; it draws the engraved grid, and a 4th
   argument `empty` leaves the figures out: `assembled_lying_empty.png`). Tightest: Jolteon 1.3 up, Eevee 1.4 up,
   Charmander (detailed) 1.1 across, Umbreon 1.5 front-back; Jigglypuff fits at 80 % (about 24.8 mm tall).
   9 of 11 lie feet to the back wall (a D20 steel plate glued there would catch the magnets: drawn, not tried);
   Bulbasaur and Charmander (detailed) only fit feet to a side divider. Boxsmith opens the link at 233 x 118.5 x
   25.4 (each link opened adds a copy to Boxsmith's local project list: 4 test copies there).
1. **First real print** — pressed once, with the user's OK in chat (2026-11-25, from https://pokefit.party): jolteon
   (2 h 44 min, 4 filaments, all on the left nozzle) uploaded and the X2D went PREPARE → RUNNING in 8 s; stopped by
   plan 2 s later (`POST /control/stop`: err 0), bed still 25 °C, nozzles 27 °C, so nothing extruded (print_error
   0x0300400C = cancelled). So the dual-nozzle `project_file` does start. **Every later print needs the user's click.**
   2026-12-14, with the user's OK ("you have permission even to start a multicolor multi extruder small print"):
   the strong flexi Mew printed in full, both nozzles: `printed/mew_flexi_25mm_strong/Mew_strong_X2D.gcode.3mf`,
   PLA A1 (pink, left) + C1/B4 (teal, white, right), track switch on, 56 layers, PREPARE 10:27 -> FINISH 11:23,
   error 0 (pokefit `send_print` via the beambam 1.10.1 CLI). Not yet known: how the tail holds up (ask the user).
   `beambam cam start` + `cam snap` returned no frame afterwards (proxy started, snap failed): not looked into. Everything before it is built and checked:
   - Local: Slice → "Send to printer…" → the confirm panel → `beambam print <file> --slot … [--yes]`, or the daemon's
     `POST /print` with `POKEFIT_BEAMBAM_URL` (live X2D: state 0.06 s, plan 0.006 s vs ≈ 2.3 s per CLI call).
   - The confirm panel (`web/src/printconfirm.ts`, local and site): a spool picker per filament with beambam's verdict
     (`/print/plan` or `ams map --json`), spools re-read every 4 s (daemon) / 6 s (local) and re-planned on change;
     errors disable Start print, warnings are accepted by it (`accept_warnings` → `--yes`). Without this, any
     colour/profile difference made `beambam print` refuse with no terminal (rumi_frame on D2: GFA05 vs GFL96, ΔE 38).
   - Signing: the Handy app cert was renewed 2026-11-25 (valid to 2028-01-25); a signed command now passes the
     signature and certificate checks (err 84033544 = stage 4, the command itself refused).
   - Still to learn from the first print: whether the dual-nozzle `project_file` starts (beambam notes disagree,
     err 84033544). Then: AMS load/unload. `beambam print --dry-run` (purge check only) is always safe.
2. **The site's print flow in the deployed page** (2026-11-25, docs/integration.md "The site"). Print → "Connect to
   beambam" (daemon on the same device: `beambam daemon --http 127.0.0.1:8765 --cors-origin https://pokefit.party`,
   beambam ≥ 1.6.2) → Slice (`POST /slice`, the phone's headless Bambu Studio: critter 2 s, jolteon 18 s) → confirm
   panel → Start print.
   - Verified: the engine smoke under Node (`set_printer`, `print_project`, the switch flag); that project sliced by
     beambam and planned against the live X2D; the whole flow in Chrome on the phone against a local copy of the
     page served on 127.0.0.1:8770 (16 spools read, jolteon sliced 2 h 44 min / 31.7 g, picker re-plan, a PLA spool
     for a PETG filament disabling Start print). The live site serves the code and the daemon answers its preflight.
   - Verified 2026-11-25: https://pokefit.party itself, in headless Chromium 138 on the phone (412 px wide): open
     jolteon.3mf → Connect (16 spools) → Slice → confirm panel → Start print (stopped before heating, item 1).
     Found there: the spool list stayed put while its button scrolled away (the page scrolls on a phone, not
     `.panel`), covering other rows and Start print; fixed by listening for scroll in the capture phase.
   - Not verified: Chrome's Local Network Access prompt (the headless run turned the check off; it needs the
     user's tap on the phone, which was locked).
   - Added 2026-11-25: Print settings (supports where needed / from the plate only / off, layer height, walls,
     infill, brim; `print_overrides`) and a Left | Right nozzle per filament in the confirm panel that slices again
     and updates the time (`Params.nozzles` → Bambu "Manual" grouping, written on the plate too: the CLI reads the
     plate's mode first). Measured on jolteon at 0.20 mm / 3 walls / 20 %: Bambu's split (yellow left, the rest
     right) 2 h 09 min 27.3 g; brown moved left 2 h 44 min 25.9 g. Earlier, on the 0.16 mm project: auto 2 h 43 min,
     L R L R 3 h 26 min, all left 4 h 57 min. A layer as tall as the project's 0.2 mm outer wall was refused
     (code -51 "Too small line width"): those lines now widen to layer + 0.02 mm.
   - 2026-11-26: headed run in Edge Canary on the phone (pokefit.party + beambam 1.7.0): Edge asked "pokefit.party
     wants to access other apps and services on this device" (allowed), then connect → slice → nozzles → re-slice
     all worked. "Project vs printer" added (projectsync). The plate marker P0301 is the SuperTack plate (the
     owner, 2026-11-26): `printer.PLATE_MARKERS`, the same table as beambam's.
   - Needs beambam ≥ 1.7.0 (released 2026-11-26) for the nozzle switch (/healthz "plan-sliced-nozzles"); with an
     older one the panel says to update. Before d57bf47: older ones label Bambu's own split all "left" (they read
     project_settings' `filament_map`, all 1 in Auto For Flush), so the first Left/Right pick starts from that
     wrong split. A manual map reads correctly on any version. Verified 2026-11-25 from the site: yellow + brown
     left, white + black right started on the X2D (PREPARE → RUNNING in 8 s) and was stopped before the bed heated.
   - 2026-11-26: with beambam's "camera" (GET /camera.mjpeg, `daemon --camera`) the site's Printer card shows the
     live camera too; checked headed in Edge on the phone. With "project-sync", "Use the printer's filaments" on
     the site asks beambam (POST /project/update) to give each slot its spool's system preset: the browser
     engine has no Bambu profiles, so a PETG spool used to get the project's Generic PLA slot (0 → 12 of 16
     matched; now 16 of 16). Loading a project while linked no longer hides the Printer card and AMS row.
   - 2026-11-26: a daemon on the LAN (`--http 0.0.0.0:8765 --auth-token …`) works from the site: token field,
     sent on every call, and the camera read with fetch (an <img> cannot send the token). Checked against a
     token daemon on the phone's LAN address: 401 explained without the token, spools + live camera with it.
   - The daemon runs from a shell on the phone and dies with Termux under memory pressure: it needs a service
     entry (operad / boot script) before the site can rely on it.
   - 2026-11-26: beambam now slices a project for the printer's track switch when the X2D reports one (pokefit's
     projects say 0, which drew "sliced without the Filament Track Switch" on every plan). jolteon_pokefit_60:
     1 h 42 min with 0, 1 h 46 min with 1 (`has_filament_switcher = 1` in the G-code).
   - 2026-11-26: the reconnect on page load sat on "Connecting to beambam…" for 10-20 s. beambam answers in
     milliseconds; the colour matching (`setPrinter`) waits for the engine to start (headless Chromium: /state at
     0.4 s, engine ready at 9.9 s; slower in Edge on the phone). The card now says "beambam answered; the engine is
     still starting: <stage>", and /state and /healthz are asked together. The wait itself remains: showing the
     spools before the engine starts would need the matching outside Python.
3. **Palettes on generated figures** (the open quality gap; shapes are good). Auto = best value, capped at 2 h of colour
   changes (`toolchange.AUTO_MAX_MIN`); "Keep details" (`texture_details`, off by default) adds filaments on top of the
   auto count. Weak spots seen in the 12-figure batch (below): Pikachu's red cheeks (~1 % of the surface, close to its
   dark brown) merge into brown below 5 colours and +1 detail picks a 0.08 % beige; Squirtle at auto 2 merges belly,
   shell and eyes into one tan; Mew finds no detail. Ideas: score detail candidates by hue distance and share, not
   only ΔE to the group mean; ask the user whether "Keep details +1" should be the default (pupils on Squirtle cost
   1.98 -> 2.70 h, 20.9 -> 34.1 g).
4. **Generated-figure batch** (2026-10-21; photos in `imageto3d/<name>/`, git-ignored, Takara Tomy MonColle studio shots
   + a Jazwares Togepi; scratchpad `batch_figs.py` = generate + fit + slice, `sheet.py` = painted renders,
   results `batch3/summary.jsonl`, sheets `figures_1.png`/`figures_2.png`). Pixal3D multi-view 96-235 s each; Mew via
   `--clean` (3 photos) 231 s. Defaults, Bambu slices (auto | auto + 1 detail):
   | figure | mm | magnets | auto | h / g | +1 detail h / g |
   |---|---|---|---|---|---|
   | Squirtle (gloss-fixed) | 31.6 | 2 | 2 | 1.98 / 20.9 | 2.70 / 34.1 |
   | Charmander, `--pose` | 33.8 | 2 | 3 | 2.83 / 35.5 | 3.67 / 44.8 |
   | Pikachu | 36.0 | 2 | 2 | 2.01 / 22.8 | 2.33 / 28.6 |
   | Eevee | 29.8 | 1 (fill 4 mm) | 2 | 1.38 / 15.3 | 1.73 / 22.3 |
   | Jigglypuff | 29.8 | 2 | 4 | 2.23 / 28.8 | 2.42 / 28.9 |
   | Bulbasaur | 22.1 | 2 | 2 | 1.48 / 15.6 | 2.25 / 27.2 |
   | Charmander (arms up) | 25.0 | 2 | 3 | 2.00 / 26.0 | 2.34 / 30.6 |
   | Snorlax | 28.3 | 2 | 2 | 1.76 / 20.2 | 2.15 / 26.6 |
   | Psyduck | 33.0 | 2 | 3 | 1.91 / 24.1 | 3.27 / 42.6 |
   | Togepi | 30.7 | 2 | 2 | 1.63 / 16.5 | 3.11 / 38.7 |
   | Piplup | 37.8 | 1 (fill 6 mm) | 2 | 1.37 / 12.9 | 1.75 / 19.5 |
   | Mew | 39.6 | 0: FAIL | 3 | 3.54 / 47.1 | (no detail) |
   All need supports (chins, arms). Open: Mew (thin looping tail and feet: no pocket, small bed contact; glue it or a
   stand); Bulbasaur only 22 mm (long and wide); several "magnets overhang the steel" warnings (measured with washers, before steel discs).
5. **Photo pipeline**: Pixal3D multi-view + mirrored right is the default. `--pose` (OpenPose skeleton reference, arms
   down) turned the arms-up Charmander into a sitting, arms-down one: 33.8 mm vs 32.8, 2 magnets. Gloss
   (`imageto3d.gloss_free`) clears streaks on head and shell; a faint darker blotchiness remains on the Squirtle's head
   side where reflections were replaced. Side-view naming confirmed on a second figure (Mew). In-browser TRELLIS.2: only
   after the user switches Chrome to the high-performance GPU. llama-server is stopped (restart command in memory
   `local-installs`).
6. **Paint depth / inside filament** (UI "Paint depth", "Inside prints in" = `Params.core_filament`, CLI `--core N`;
   `pipeline.cored`: unpainted triangles painted the filament they showed, then the parts' filament = the core;
   export and slices only, the coloured STL is surface only). Cost depends on the inside colour: Charmander at the
   app's 31 mm (`printed/charmander.3mf`, bundled reference, verify_export): paint all the way in 58 changes 3.93 h
   58.0 g; 1.6 mm with the file's red inside 118 / 6.04 h / 87.5 g; 1.6 mm, inside orange (4) 58 / 3.90 h / 57.8 g.
   Local UI checked (Playwright, 2026-11-12): 19 palette options, 1.6 mm (option added) + inside 4 sent in
   `/api/export`; the file: every part filament 4, max width 1.6, 13,118 triangles all painted. Not checked in
   G-code for this export (the hand-made `printed/charmander_tail3.8mm_core.3mf` with the same structure was: orange
   core in the flame). Open: suggest the inside filament (the colour on most layers' surface;
   `toolchange` could score it) instead of leaving the user to pick; `mmu_segmented_region_interlocking_depth`
   (0 / 0.4 / 0.8 mm: no time effect on an 8-colour figure) is still not exposed; strength needs a physical test.
7. **Send to printer** now shows beambam's file check (`printer.print_file_check` = `beambam analyze --json`, file only;
   waste = beambam `waste_g`, purge + prime tower: `flush_volume_g` alone read 0 g with a tower).
8. **MakerWorld URLs**: not supported, by design (no public API; files need a Bambu Cloud login; Terms s.9 forbid
   automated download). The user downloads, then opens the file.
9. **Conform limits**: designed for the largest-fit scale and the figure's floor (`Session.floor`); the flat base's walls are
   vertical (a pedestal between the legs). Fill where: steel / everywhere / circle / drawn outline (`Params.fill_area`,
   `fill_shape`). Magnet pads (`Session.pads`): on the steel seat each pocket's walled disc gets the gap fill too, so
   magnets are walled from the steel up; Downloads Charmander with a 10.7 mm fill circle: both pockets now pass
   ("Sits on the washer"; before: "only 0.5-0.7 mm walled, glue it"). The raised seat lifts each pocket only as far as
   its own spot needs (one over the flat base stays on the washer): by design, explained in the seat hint. Pads stay
   within the cavity's flat floor radius; not checked against a hand-placed pocket outside it (clipped there).
10. **Big meshes**: Simplify (`pokefit/simplify.py`, `Params.simplify`, Figure card "Simplify mesh", off by default,
   remembered; the analysis shows a "Dense mesh" hint above 300k triangles). UI: Low / Medium / High = 7 / 20 / 50 %
   of the file's triangles (`web/src/simplify.ts`; `Params.simplify` < 1 is a share), log slider 1-100 %, typed count.
   Mesh repair (`pokefit/repair.py`) runs on every load and boolean: the user's site export of MINI EEVEE at 100k had
   65 edges on >2 faces after welding (Bambu offered to repair it), every level now 0 open / 0 over / 0 flipped in the
   exported 3MF (scratchpad `manifold_check.py`); 100k export slices (0.42 h, 1.3 g at 25.4 mm). DamagedHelmet.glb:
   fully closed after load repair (was "not a valid solid"). Repair cost: 2.2 s on the 1.45M-triangle mesh unsimplified
   (0.15 s at 100k) on top of loading; not timed in Pyodide (smoke test passes). 1.45M-triangle MINI EEVEE at 100k,
   local engine (scratchpad `bench_simplify.py`): open + analyse 39.5 -> 11.5 s, prepare paint (mirror) 5.4 -> 1.0 s,
   tap 0.80 -> 0.03 s, re-analysis after a paint step 3.7 -> 0.3 s, export 13.5 -> 1.4 s (19.3 -> 2.5 MB); surface
   change 0.017 mm at 25.4 mm tall (exact closest-point check, rtree: max 0.024 mm of 40 before RegularizeLight).
   Watertight in, watertight out (fold cleanup). Local and Pyodide give identical triangles (same WASM).
   Open: (a) should Simplify default to on (e.g. 200k)? The user's call - it changes face numbers, so a session's
   paint steps belong to one setting; (b) of the remaining 11.5 s, parsing the 1.45M-triangle 3MF XML is the bulk
   (not measured separately); (c) a GLB loads its texture again on every Simplify change (k-means, a few s).
11. **Strengthen thin parts** (`pokefit/strengthen.py`, `Params.strengthen`, UI "Strengthen thin parts", off by default).
   Charmander at 26.9 mm, 1.6 mm: 5-6 % of the surface thin (flame tips, flame/tail join, toes, claws), up to
   0.37-0.45 mm out, +2.5 s local; smooth result (scratchpad renders `char_flame_zoom.png`). Synthetic checks
   (tests/test_strengthen.py): a 0.7 mm neck between a tail and a flame ball -> ~1.6 mm all along; a 0.6 mm free
   fin -> 1.3-1.45 mm near its join tapering to ~0.8 mm at the tip. Open: (a) never printed: needs a physical
   test (does 1.6 mm at the join stop the flame snapping off? PETG at 0.16 mm layers); (b) a sharp 90-degree join
   (a flat fin on a box) is under-thickened in its first ~half target (smoothed normals tilt into the box; TODO in
   `strengthen()`); (c) low-poly meshes move only their few vertices (the smoke critter reads 33 % "thin": box
   corners), so it suits dense sculpts; (d) measured at the asked height or the largest, not at a slider scale.
   2026-10-27, user saw knobs on Pikachu (`Downloads/Pikachu_3MF(2)+gjhkddkhhfjljgmkdgfhjk.3mf`): the code had not
   changed since it was added (bit-identical output at 2e0c3c1, 35dc094 and HEAD, scratchpad `strengthen_cmp.py`);
   the knob was the push growing points and rims outward (lightning-bolt tail point from 1.6 mm, ear tips at 3 mm),
   worse at the 2.5-4 mm options added on request. Fix: push only across (`ACROSS`, exit distance along the inward
   ray), gated through the blend. Pikachu 3 mm: ear-tip move 0.89 -> 0.26 mm, surface moved 28 -> 25 %, largest push
   1.08 -> 0.87 mm; renders scratchpad `pikachu_ears.png`, `strengthen_before_after.png`. Open: (e) a fine point
   still rises up to 0.22 mm at 4 mm (tests/test_strengthen cone); (f) the Eevee nose grows a little at 3 mm.
12. **Paint tools** (colorize). Wand (default; `Topology.wand`, ~0.4 s a tap on 100k triangles + ~0.1 s for the soft
   edge), Stamp (drag a box: ellipse decal), Brush, Fill, Mirror, Grow/Shrink, Pick colour, Undo/Redo, "Drop specks
   under", "Shape map" view (crease shading + relief contours). Wand, brush, stamp and grown steps paint soft edges
   (`colorize.Field` -> split paint via `paint.overlay`, depth 4, a stamp on big triangles up to 8); a fill bounded
   by colour fills up to an earlier soft edge. Grow/shrink: within 3-4 % of the asked mm (tests).
   - Dense Charmander (`printed/obj_2_Charmander mini.stl` at 100k): wand eyes are smooth ovals now (scratchpad
     `soft3/eyeL.png`); the white disc fills up to the blue's edge. Belly still runs over the claws (left off).
   - Downloads `Charmander mini.stl` (6.7k triangles): stamps give both eyes + white discs (mirrored), the flame is
     wand level +4 from the front, +4 from the back and two side stamps. Export `pokefit_out/charmander_lowpoly_stamp/`:
     1.80 h, 25.3 g, 21 colour changes, 137 split triangles, sliced by Bambu CLI. Open: (a) a crease's inner wall
     inside an eye's outline faces the view and takes the stamp; from some angles it shows as blue streaks beside the
     mirrored eye (`scripts/render_export.py --zoom=-3.0,20.5,8`); (b) the wand on this decimated flame is unstable
     (grow changed which candidate the back tap took).
   - MINI EEVEE with the wand (`pokefit_out/eevee_wand/`, 100k): one tap each (with Mirror) for ears, eyes, eye
     highlights, collar; the tail tip has no crease, so a stamp. 1.61 h, 20.4 g, 7 colour changes (the old part/brush
     job: 1.59 h, 20.1 g, 7).
   - Open: (c) mirror now prefers an upright plane within 1.5x of the best (`MIRROR_UPRIGHT`; the figure's up from its
     rotation), so a rotation after painting can change the plane on an ambiguous shape; (d) the Shape map view
     replaces the paint colours while on; (e) a soft edge's split triangles change the preview's geometry, so a wand
     tap re-sends the mesh to the view (not only colours).
13. **Split by piece + coloured STL** (2026-10-26). Split: `colorize.colour_pieces` -> `pipeline.pieces_of_colour` ->
   `POST /api/colour_pieces` / worker `colourPieces`; the UI (`colorize.ts splitColour`) appends one "fill" step per
   extra patch (shared `group`, undone/redone as one, palette restored) with the colour most unlike the palette
   (`colour.distinctColour`). A bucket fill now also takes its colour's slivers in split triangles round it
   (`SLIVER_RINGS`), so a split patch moves whole. Measured (scratchpad `real_split_stl.py`): Eevee multicolour 3MF
   black = 5 patches over 0.5 mm², each new filament's area equals its patch to 0.001 mm²; Manex GLB grey 11 patches;
   MINI EEVEE (single colour) 2 shells. Coloured STL (`pokefit/stlcolour.py`, `<stem>_colour.stl` in every export):
   parts joined (manifold union), 0 open / 0 over edges with exact float32 matching on all three files, Bambu CLI
   slices it; export +~5 s on the 1M-triangle Eevee (888k STL triangles). Open: (a) the STL's colours are read by
   MeshLab/VisCAM/SolidView, not by Bambu/Orca/Prusa (they want the 3MF); a coloured OBJ would carry colour into
   Bambu Studio 2.x / PrusaSlicer if the user wants that; (b) not opened in MeshLab here (decoder in
   `stlcolour.read_coloured_stl` + trimesh only); (c) split steps are "fill" steps at a triangle: a later Simplify
   change drops them like any paint. UI: every panel card collapses (`collapse.ts`, remembered); the busy pill is
   fixed at the top on phones (desktop: in the view, which never scrolls).
14. **Remove colour + re-opening exports** (2026-10-27). Remove colour: `Params.colour_map` (file filament n ->
   colour_map[n-1], applied in `Session.mapped_parts` before paint; `Session.extruder` = renumbered object filament
   everywhere a file is written), UI `colorize.ts removeColour` (closest by CIE76, later ones move down, paint steps
   and "Prints from" choices renumbered; Undo and Redo while nothing changed since). Old pockets:
   `pokefit/oldpockets.py`; round trips (export with pockets, reopen) on 7 figures found every pocket within 0.001 mm,
   the refilled meshes closed; the user's old exports: Eevee_pokefit_60 (2), MINI EEVEE 30k (1), Manex (3 at 2.09 mm);
   no false finds on 5 originals. Open: (a) a pocket cut by an older pokefit with a different shape (none known)
   would not be found; (b) a found pocket's diameter sets the pocket size for the session (the Manex export used
   2.09 mm); (c) more than 3 found pockets: the first 3 are placed. Busy pill: a child of `body`, `position: fixed`
   at every width (style.css `.busy`).
15. **Magnet count with press + fill** (fixed 563734b; details in its commit). Open: the fill also builds up over
   paws inside the fill area ("fill gaps up to X" literally: the multicolour Eevee stands on a ~6 mm block at the
   default); not yet looked at in Bambu Studio on the user's figures.
16. **Paint dock, "Prints from" fold, faster loads** (2026-10-30, bc6645b; details in its commit). Open: on a phone the
   open dock is ~205-246 px of a 460 px view. Load hotspots (CPython, Little+Pikachu 8.7 MB, before this round's fit
   speed-up): conform 5.5 s, height fields 3.3 s, 3MF parse 3 s, mesh checks 1.7 s, pocket cut 1.5 s, pads 1.2 s;
   engine import ~4 s in the browser (networkx cannot be dropped: trimesh path traversal). Scratchpad `prof_load.py`.
17. **Steel discs, flat floor, reshape a part, fine brush** (2026-11-04, b64a5a1; details in its commit). Thin discs
   D20 (0.8" x 0.01", default) / D15; washers kept. Auto flat floor per figure (`Session.floor`, `fit.best_floor`);
   `conform.lift_start` = floor reach - 2.1 mm (0.2 mm off cut a bend gain from 8 % to 0.4 %). Open: (a) a reshaped
   limb is not checked for running into the body; (b) the auto floor changes the shell per figure (a user reusing a
   printed shell must type its floor); (c) thin-steel hold strength not measured; (d) `Steel` labels show 20.32 x
   0.254; (e) Bambu 2.8.2.61 "invalid config, load geometry data only" on every geometry-only import cannot be
   avoided from the file (fixed in 2.9.1); the slicer CLI was not retested on 2.9.1.
18. **Crease noise, paint lag, export links/names** (2026-11-04, 1af978a; details in its commit). Open: a stroke with
   soft edges re-sends the whole preview mesh and rebuilds the BVH (main-thread time not measured); the rest of a
   paint step (~1.2 s in the browser engine on the 300k Jolteon) is mostly `paint.overlay` (Python recursion).
19. **Fill height, faster analysis, base widening, smoother thickening** (2026-11-05). Test figure: the Jolteon
   (`~/Downloads/Eevee+Evolutions.3mf`, simplify 300k), scripts in the session scratchpad (`jolt_fill2.py`,
   `jolt_edits.py`, `strength_probe.py`, `strength_ear.py`).
   - "Fill gaps up to" made the base taller than the gap: a cell was admitted by its lowest underside point and built
     to its highest. 0.5 mm fill: base 1.39 mm tall, edges under the belly 2.8-4.9 mm up; 2.5 mm: 5.04 mm tall.
     Now a cell needs ALL its underside within the fill: 0.9 mm (0.5 + 0.4 overlap) and 2.9 mm. Open: the default
     still rises to 4 / 6 mm when the magnets asked for do not fit (`_auto_fill`, reported in the conform check).
   - Analysis, first result after an edit (CPython, s): open 13.3 -> 9.3, fill 9.2 -> 6.2, rotate 10.0 -> 7.6,
     clearance 10.1 -> 8.5. How: conform's bend+press cached apart from its fill (`Session._shapes`); quick analysis
     leaves the pocket cut and the self-intersection check (pymeshlab, 2.5 s, local only) to the full one; cut
     parts' paint re-laid per distinct string and cached (`magnets._REMESHED`); `fit.prepare_points` pre-filters
     hull candidates (`_maybe_on_hull`, 0.28 -> 0.16 s). The full (second) analysis is slower by what moved (open:
     6.5 -> 11 s). Tried and dropped: SLSQP/secant fit search (no faster: the margin is kinked, `max_scale` is
     ~0.1 s already) and a narrower floor-search bracket (0.3 s saved, but it picked another floor: 29.72 -> 30.22).
     Open: `best_floor` (~2 s, 17 fits) and the auto-bend trial (~1 s, rejected for the Jolteon) dominate an open.
   - Reshape a part: Base width (x1-3) / Reach / Taper widen a limb only round its joint (`reshape.thickened`).
     Checked in the local UI on the Jolteon's ear (Joint 10 deg: 5.2 mm, 4 % of the surface). A tap on the inner ear
     takes only the panel inside its incised line (deeper than 60 deg); tap the rim.
   - Thicken thin parts is volumetric now (2026-11-05, user: 2 mm made the Jolteon's smooth ears scaly). The push
     sizes are measured as before; the part then gains a solid (`strengthen._shell`: offset of the surface by the
     push of the nearest point, plus each sample pushed >= 0.1 mm grown in front of it within its push, so a concave
     join is not shadowed by its unpushed body; 0.1 mm grid, two passes, marching tetrahedra, Taubin + meshopt tidy)
     united with it (manifold). Paint/taps name `Session.base_parts` (before strengthen); `figure_parts` = painted
     base parts + the same shells (`Session.thickened`), paint carried by `remesh_part`. The incised line round the
     ear's panel was gated out (its rays read "along the sheet") and left a seam: `_fill_grooves` closes the gate
     over one edge between vertices whose smoothed normals agree. User's Jolteon (object "2" of
     `~/Downloads/Eevee_Evolutions_pokefit_60_import__2_pokefit_60_import.3mf`) at 2 mm: ear smooth front and back
     (scratchpad `ear_vol.py OUT 2.0`, renders `v11/`); 26 s locally (44 % of the surface thin; threads in cKDTree
     queries; Pyodide single-threaded, not timed), 296k -> 439k triangles. Open: (a) where many fine fur spikes meet
     the head at the ear base, spike fragments poke through the shell's fading edge (ragged look, sub-0.1 mm);
     (b) a cone's point rises 0.26 mm at 4 mm (0.11 at 3, 0 at 1.6; the groove closing reaches a point's cap);
     (c) thin spikes become rounded sausages (that is what 2 mm on a 0.5 mm spike is); (d) printed black showing
     through the ear = paint depth (`mmu_segmented_region_max_width` 0 = unlimited): use Paint depth 0.4 mm (not
     sliced or printed to confirm).
   - 2026-11-07 (user: "thicken thin parts doesn't work anymore"): it worked, but ran inside the preview call with
     no busy pill: 57 s of nothing on the Vaporeon in the browser engine (then 10 s of analysis). Now the pill shows at
     once ("Thickening thin parts…"); the 4D ball search takes `KD_EPS` 0.5 (single-threaded 47 -> 35 s; the same on
     the 3D search left a fin unthickened); it is no longer remembered (`prefs.ts`): a remembered 2 mm ran on every
     figure opened. Open: still ~45 s in the browser engine on a 300k figure (`_shell` KD queries, 780k fine points).
   - Paint (2026-11-05): "Drop specks under" cleared an Umbreon's wand-painted eye ovals (0.3-0.6 mm², under the
     0.5 default at print size): a patch that is at least half of the paint step that last covered it is now kept
     (`PaintState.owner`/`step_area`/`deliberate`); only leftovers of a step and the file's own specks go. Grow /
     Shrink step 0.1 mm. Reshape's highlight showed specks on the head: it indexed the preview mesh, whose split
     paint is drawn as sub-triangles, by the part's triangle numbers; `limb_region` now answers `view_faces`
     (`PreviewMeshes.sources`), checked in the local UI on the Jolteon's ear.
20. **Eevee evolutions batch** (2026-11-06, fourth pass; user's request: official colours, 300k, 1-2 pockets as large
   as fit, like `printed/umbreon3.3mf`; no flat feet, no gap fill / filler; paint on the model's lines; inspect each
   in pokefit.party). Source `~/Downloads/Eevee+Evolutions.3mf`; results `~/Downloads/eevee_evolutions_pokefit_300k/`
   (`<name>_pokefit_60.3mf`, `_import.3mf`, `review_<name>.png`; older versions with pads in
   `superseded_2026-11-06_with_pads/`). Colours from official Pokedex art (assets.pokemon.com .../full/<n>.png).
   Scripts in the session scratchpad: `fig2.py NAME [export]` (`FIG_NOPAD=1` = `flat_base` 0 and `flat_fill` 0, to
   `batch/export3_nopad/`), `insp.py NAME` close-ups, `gx.py` region ids, `live_shots.py OUT FILES` (Playwright +
   real Chrome on pokefit.party: 8 orbit shots per figure; `sheet.py` contact sheet).
   - The filler the user saw in pokefit was the APP: reopening an export re-applied the default press + gap fill.
     Fixed in 6ba9b4b (exports record `Metadata/pokefit.json`, report `object.made_with`, UI applies it, not
     remembered). Live-checked: all 8 open with flat base 0 / fill 0.
   - pokefit.party auto-simplifies a 300k file to 200k on open (paint resampled: edges look ragged that are clean in
     the file). Inspect with Simplify off (prefs `{simplify: 0}`).
   - Paint helpers added this pass: `band` (mask + smooth offset band via a smoothed per-vertex distance field: eyes,
     inner ears, gem, head leaf), straight soft cuts across ribbon ends (Sylveon stripe/fork/pink band), Glaceon tail
     crystal facets at 1.2 degrees (front diamond + back facets). Nearest-face and ray "through the blade" guesses
     failed (5 of 99 mm2): the tip is a 4-sided crystal, not a blade.
   | figure | mm | pockets (no pads) |
   |---|---|---|
   | Espeon | 32.6 | 1 |
   | Flareon | 31.6 | 2 |
   | Glaceon | 34.5 | 2 |
   | Jolteon | 31.6 | 1 |
   | Leafeon | 34.3 | 1 |
   | Sylveon | 38.5 | 1 |
   | Umbreon | 38.5 | 2 |
   | Vaporeon | 27.9 | 1 |
   2026-11-07 (user: Umbreon's rings warped and moved, one tail ring missing, the other partial; check the others):
   the Umbreon came from the user's `umbreon3.3mf` paint per triangle (stepped, ~10 % off each engraved band) and one
   hand-placed tail band. Now every ring is the model's band between two grooves (`gregions` 2.5 deg for ears, forehead,
   legs: the user's patches only say which; 0.8 deg for the two tail bands) painted with the app's Cover line
   (`line_width` medians 0.15-0.22 mm); under the tail, where the grooves fade on the bed, each band is closed between
   planes fitted to its two grooves (`groove_planes`), `bottoms()` skips those faces (`Fig.keep_bottom`). Check tool:
   scratchpad `linecheck.py EXPORT OUT [TH] [SIZE] [x,y,z,span] [yaw:pitch;...]` (split paint as written, engraved lines
   in blue): the other 6 follow their lines, except Leafeon's tail stem, whose green ran ~6 mm past the join along the
   foot of the rump (no line there): now a straight soft cut square to the stem at the join. Both re-exported to
   Downloads (old ones in `superseded_2026-11-06_rings_stem/`). Open: a ~0.3 mm jagged notch where each Umbreon tail
   band meets the inside of the curl, on the bed side.
   Open: not re-sliced this pass (user: don't worry about slicing; third pass sliced fine with pads, ~1.5-5 h);
   pockets without pads are walled only 0.5-1.2 mm of the 2 mm magnet on most figures; pupils/highlights not
   modelled on Leafeon/Flareon/Jolteon/Umbreon/Vaporeon (one colour per eye); Vaporeon fins under 0.4 mm in places;
   `band` is now the app's "Cover line" (item 22); straight soft cuts are not a paint mode.
22. **Colours from a picture** (2026-11-06; user: make colouring like the Eevee batch easy in the app; test with
   Ninetales). `web/src/reference.ts` (+ `reference.test.ts`), Colours card fold "Colours from a picture": official art
   by name/number via PokeAPI (species list `pokeapi.co/api/v2/pokemon-species?limit=2000`, art
   `raw.githubusercontent.com/PokeAPI/sprites/.../official-artwork/<id>.png`, both CORS *), name suggested from the
   file/figure name (`guessName`, typos: "Ninetails" -> ninetales); or open / drop on the view / paste a picture. Tap
   picture or chip = selected filament's colour; "Match the palette" = per filament the mode of the picture's pixels
   within 15 ΔE of its closest one (none within 45: kept). Engine: a pokefit export never auto-simplifies (`auto_simplify`).
   Test file: user's `ninetales-50mbpart2.3mf` (231,650 triangles, painted by its designer in 5 filaments; copy in the
   session scratchpad `nt/`, scripts `nt_ui.py` (local UI, Playwright + Chrome), `nt_drop.py` (drop at 390 px),
   `nt_export.py OUT [base]`). Match gave black #010101, tips #E3A94D, body #F1E5A2, eyes #C26955; the 5th filament
   (#898989, the designer's plate, unused on the figure) also moved to #A2927B. Exports in `~/Downloads/ninetales_pokefit/`:
   no base/fill = 21.1 mm, **0 pockets** (paws and tail curls too thin, raised seat too); with the default base
   (`with_base_2_pockets/`) = 19.9 mm, 2 pockets, a 199 mm² filled block under the tails. User to choose.
   Open: (a) match also recolours filaments unused on the figure (no usage per filament in the report);
   (b) a file chosen within ~1 s of page load, before `/api/config` answers, loads in the browser engine while later
   calls go to the local server ("Unknown session"; api.ts `mode` set after config) — seen only from automation;
   (c) live since f3cf1ec, checked on pokefit.party with `nt_ui.py live https://pokefit.party/` (same palette as
   locally; console: only the usual local-engine probes).
23. **Cover line** (2026-11-06; user: "add the engraved lines feat"). `PaintOp.line` (wand/part/region/fill),
   UI "Cover line" button + L key on the last step (`colorize.ts lineLast`). Engine: `Topology.line_depth` (relief over
   the surface smoothed ~LINE_REACH edges, grey closings at LINE_RINGS 2/4/8/16 rings), `Topology.line_width` (depth
   profile vs straight distance from the outline; smallest scale whose peak is >= 0.75 of the next; none -> smallest
   (domes); per 6-edge stretch of outline, Gaussian-blended) -> `soft(widen=)`. Also fixed `Topology.outline`: the
   outside normal was flipped on any fold over 90 degrees (a groove's rim), which put the surface beyond the rim inside.
   Checked (scratchpad `line_diag.py NAME EYE MODE`, renders in `linechk/`): Leafeon eyes widths 0.08-0.38 mm (median
   0.18; the hand-tuned band was 0.15), Espeon sunk eye 0.07-0.25 (reaches its wall), synthetic ring 0.89 (to the far
   rim, < 0.05 mm past it on average); 0.13 s a tap warm on 300k. UI: `nt/line_ui.py` (Ninetales, button + key, no errors).
   Open: (a) a step (block on a slab, Part mode) gets a ~0.6 mm band at its foot (TODO in `line_depth`; capping by
   high ground outside the region did not help); (b) Leafeon runs ~1 edge onto the face below the eye; Espeon's narrow
   tip stops ~1 edge short (Grow/Shrink fix both); (c) live since 706b97b: `nt/line_ui.py OUT https://pokefit.party/`
   passes in the browser engine (live `pokefit.zip` has `line_width`; console: only the usual local-engine probes).
24. **Opening an export** (2026-11-07; user: loading an Eevee evolution takes forever). Browser engine, Vaporeon export:
   38 s -> 14 s. It was analysed three times: with the app's defaults (incl. gap fill and pads, 6 s), again with the
   export's own base settings, again with its old pockets placed. `pipeline.reopened` applies both before the first
   analysis (UI takes the pockets from the report: `main.ts load`); old pockets are placed at the size it fits at
   (`max_scale`, as manual pockets are analysed; the UI used the auto-placement's scale). Fixed on the way:
   `Session.old_pockets` was empty until something else read the parts. Calls now: load 9.2 s, faces 0.6, full analysis
   5.9 (scratchpad `nt/str_ui.py OUT FILE [URL]`: load + strengthen timings per worker call, live or local).
25. **Weak points, per-feature thickening, reinforcement, Changes to your model** (2026-11-09; user: Leafeon's ears and
   tail look brittle; a tool grading thin connections; thicken tail + ears; more walls/infill inside; flag settings
   that reshape the model). `pokefit/joints.py` (module doc), `Params.strengthen_at` / `reinforce`, UI `web/src/weak.ts`,
   `web/src/changes.ts`. Measured: rod 1.5 x 10 mm 1.34 N vs 1.33 N beam formula (tests/test_joints.py). Leafeon
   at 34.3 mm (grader after the projected-area fix): tail 1.5 N (D), ears 2.0-2.4 N (D), ear tips F. Reinforcement:
   Bambu honours the modifiers (10 % box: -0.4 g), but the X2D 0.20 Standard process is already 100 % infill.
   **Stretch** (2026-11-09, second pass): single features are stretched across their thin directions
   (`strengthen._stretch`, module doc), replacing the shell union for `Local`: veins, outline and the ears' brown
   panels stay. Leafeon tail 4.5 / ears 3.0: ears 6.3-6.4 N (C); the tail is no longer a thin feature at the 3 mm
   probe; at a 6 mm probe its weakest is 2.6 N at the stalk's join to the body (behind the weak section, not stretched).
   Rods test: 1.3 N -> >= 3.6 N along the whole rod, triangles unchanged.
   **Even sheets** (third pass): `strengthen._even_sheet`, a bent sheet thickens on its convex side (the ear's brown
   panel had shrunk 11 %). **v3** (2026-11-10, fourth pass): forehead leaf added (`{"part":0,"face":208384,"root":296339,
   "mm":3.0}`: 2.0 N D -> 4.0 N C); overlapping features' moves blended by length^4 (`OVERLAP_POWER`; picking the longer
   drew crack lines on the forehead where the ear's and leaf's eases met); the final move smoothing uses the cotangent
   Laplacian (`_Graph.cot_lap`) in 3 heat steps (lumps on the tail stalk and ear backs gone; measuring steps keep
   `plain_lap`: with cot everywhere the rod test's gain fell to 2.3x). Leafeon v3 (tail 4.5 / ears 3 / leaf 3): brown
   112.6 mm2 (v2 110.6, current file 117.5); probe-3 list: ears C 3.3 / 3.8 N, leaf C 4.0 N, remaining D/F are tips
   <= 4 mm3 and a 20 mm3 piece low at the front (3.0 N); scale 0.8508 (v2 0.8516). Slice 3.13 h, 45.0 g, 55 changes.
   `_stretched` for tail + ears 46 s in Python (not timed in the browser this round). Files: Downloads
   `leafeon_pokefit_60_stretched_v3_tail4.5_ears3_leaf3*.3mf`, `review_leafeon_stretched_v3_{head,forehead,tail}.png`
   (rows: current / v2 / v3); scratchpad `batch/export_stretch12/leafeon`, `weak/leafeon_lf3_at.json`, `weak_list.py`
   (app's weak list + handles), `raw_view.py` (export triangles, no paint), `panel_area.py`, `closeup.py`.
   Open: (c) the stalk's join behind the weak section (probe 6: 2.2 N): reach the stretch back into the join?; (d) the
   panel keeps ~4 % less than the original (exact cancellation left a 0.1 mm ripple); (e) the user picks a Leafeon
   variant (current / v2 / v3); (f) no test yet for overlapping features' blend (verified on Leafeon only).
26. **beambam / phone printing**: audit (76 findings, 7 P0) + design + phased task list in
   `C:\git\beambam\docs\plan-2026-11\` (TASKS.md first; not committed there: security findings in a public repo).
   That clone's own git identity is a personal address: commit there with `-c user.name=tribixbite -c
   user.email=381345+tribixbite@users.noreply.github.com`. 2026-12-14: clone fast-forwarded to origin (1.10.1 +
   site fixes), venv reinstalled (`beambam --version` 1.10.1). Pushed 2026-12-14 with the user's OK: 8936063
   (analyze counted purges and hinted from `filament_maps`, which Auto For Flush leaves all 1; now slice_info
   `group_id`), a7498c2 (8936063 read a value `optimal_assignment` had overwritten by list position: 23 swaps, really
   7), 3651271 (CI: Windows pip 26.3 refuses `pip install --upgrade pip`, so `python -m pip`; Python 3.10 gets aiortc
   1.15.0, whose DTLS never completes with pyOpenSSL 26.5.1: capped `<26.5` there, bisected locally: 26.4.0 passes).
   Open there: AMS HT / `vir_slot` numbering between pokefit (0..15 + 254) and beambam; pokefit adopts a local daemon
   once, when `serve` starts.
   pokefit side, 2026-12-14: `pokefit serve` finds a local daemon (`printer.find_local_daemon`) and moves off a
   taken port (`server.bind_free`; both default to 8765); a filament with no close spool no longer hides Send to
   printer (`print_ams_slots` gives it the nearest of the usual material); the site lists the spools while the
   engine starts (`beambam.loadedSpools`). Next there: Phase 0 (S6 runner, port 8780, one AMS parser).
27. **Neck under a heavy end** (2026-11-11; user: Charmander's tail flame snaps off, PLA, "printed a bunch"; then "make
   it print both colors ... the tail color keeps printing in the middle of the tip"). `printed/charmander.3mf` (Bambu-
   resaved, 6892 tris, prints 24 mm tall, PLA 0.20 HQ, 15 % infill, 2 walls, object filament 16 = red, paint depth
   unlimited): hourglass neck under the flame, 2.31 x 2.64 mm at 9 mm up, 2.9 N at the tip by hand.
   Engine (this commit): `joints.thin_parts` keeps only each solid's biggest thick piece as body (a flame bulb belongs
   to its neck's feature: lever to the flame tip), a NECK_PROBE (4 mm) pass for necks under a thick piece (skips skins:
   NECK_THIN, and necks seen at PROBE: NECK_SEEN), `WeakPoint.probe` -> `strengthen_at[].probe` -> `Local.probe`;
   `strengthen._widen_neck` for such features (rings from voxel cuts across a centre line carried a target back into
   the stalk, soft max of width and target). Charmander: graded C 3.2 N at 24 mm (was not listed), C 5.1 N at the app's
   31 mm (probe 4); `strengthen_at` 4 mm at 31 mm: neck 2.97 -> 3.71 mm, no longer listed; at 24 mm / 3.8 mm: 2.31 ->
   3.37 (the hand script reached 3.64: smoothing takes the peak). Leafeon v3 now also lists its whole tail from the base
   (D 2.1 N, lever 29 mm = NOTES 24 (c)'s join); grading 9.5 -> 12.7 s (second labelling at 4 mm).
   User's files (`printed/`, scripts beside them): `charmander_tail{3.5,3.8}mm.3mf` (widened by script, 8.1 / 10.3 N)
   and `..._core.3mf` (+ paint depth 1.6 mm, object filament 4 = orange so the flame's core is orange from the tail up,
   + a "Solid tail and flame" modifier: 6 walls / 100 %); slice 1.88 h 28.2 g 24 changes. G-code drawing
   `review_charmander_tail_layers.png` (top: original, bottom: core): orange core in the flame at 10-14 mm (~1.2 mm
   wide just above the neck, ~2.5 mm in the bulb). The original neck already printed solid (walls + solid infill: it is
   thin), so the modifier adds little there. Open: the user prints and reports; belly cream is now 1.6 mm over an
   orange core (should be opaque in PLA; unverified); the app's version of the core: item 5; `_widen_neck` is not
   capped by open space (TODO in code). Browser engine (Pyodide in Node, 2026-11-11): load 6.3 s, weak points 7.9 s
   (C 5.1 N probe 4, C 6.2, A 48.8), thicken the weakest to 4 mm 9.3 s, then C 6.2 / B 13.2 / A 48.8 (the neck gone).
   The file's status is "fail" before and after: it carries pockets from an earlier export that miss the steel.
28. **Flexi figures** (2026-12-13; user: "add support for flexies ... make a shrunk [Mew] where the body (excluding
   flexie tail) is 25.4mm tall and there are 2 magnet pockets"; then "the tail is too weak ... rather it be inflexible
   than break - particularly the vertical crossbars"). `pokefit/flexi.py`, `Params.flexi_gap` 0.3 (was 0.4) and
   `flexi_wall` 1.0 (CLI `--flexi-gap`, `--flexi-wall`), Size card "Scale %", "Joint clearance", "Thicken links to".
   User's file `printed/Simple_Mew.3mf` (object 11 = no keychain loop; 10 has it): 1.16M triangles, 5 moving pieces;
   the last joint (Object_1_4b + Object_1_2 + tip Object_1_8) is fused in the design itself.
   Current delivery `printed/mew_flexi_25mm_strong/` (git-ignored; the 0.4 mm one-sided `mew_flexi_25mm/` is the one
   whose tail was too weak): `pokefit fit printed/Simple_Mew.3mf --object 11 --scale 0.5857 --out
   printed/mew_flexi_25mm_strong`. Head-to-toe 25.40 mm (the user confirmed: body + head, the tail excluded); 6 links
   thickened 0.3 mm a side; joints 0.315-0.366 mm (`verify.log`, re-measured in the 3MF); 2 pockets 16.1 mm apart;
   Bambu slice 0.77 h, 10.6 g, 8 colour changes (`slice.log`). Links' bars (medial ridge of a 0.02 mm voxel model,
   scratch `link_bars.py`): the old export had 1.0-1.4 mm long runs at 0.40 mm in two links (the crossbars); the new
   one has none above the first layer, and the open vertical bars (cantilevers with a 0.2-0.5 mm slot) are closed
   into loops round the next link's hook. Thin readings left at z 0.1-0.2 are the links' bottom edges.
   Speed (2026-12-14, cProfile, scratch `prof_flexi.py`): `clear_joints` 105 -> 86 s on this Mew (KD queries on
   every core: `flexi.WORKERS`, 1 under Pyodide; per-part triangle bounds cached: `_tri_bounds`). Left: `_signed`
   38 s (samples at h/3 + EDT), `_samples_of` 33 s (the 1M-triangle body re-sampled per link: sample it once per
   spacing and filter by box), `_solid` 13 s. In the browser expect several times that: not measured on the Mew.
   Links hanging below the body (conform moved it down) now make the Flexible parts check warn (`_links_below`).
   Fable audit fixes (2026-12-14): the wall read twice the walk's depth, which next to a convex edge stays under
   the distance to the side face (a 3 mm square bar read 0.66 mm and was thickened): the chord counts where it is
   over twice that (`_thickness`); `flexi_wall` capped at 2 mm (the walk's reach). The depth reading also reads a
   0.5 mm tube 0.37 on this grid: that bias is kept, it is what gave the printed Mew 0.21-0.3 mm growth (with the
   hybrid the Mew's links get 0.17-0.22; the pure chord would have given 0.06-0.13 and a weak tail again).
   Open: wall from the medial ridge would be the honest measure (needs re-tuning `WALL` against a print).
   Open: links sit 0.04 mm (one grid step) above the bed after thickening (prints in the first layer). Whether the
   tail (25 mm past the body) curls into the 44.2 mm ball is NOT checked. Weak points still grade links.
29. **manifold3d 4** (released by 2026-12-13): CI picked up 4.0.0 and failed `test_checks::test_open_cube_fails`
   (constructor raises `ManifoldError` instead of status) and `test_strengthen::test_a_neck_between_two_thick_parts_
   thickens_to_the_target` (far-side vertices moved 0.25 mm). Pinned `manifold3d<4` in pyproject (TODO there);
   port: catch the error in `shell.to_manifold`, then find what the union changed.
30. **Jigglypuff test figure** (PP2.3mf object 4; `printed/jigglypuff_2mag/`, git-ignored; scratch `jiggly_paint.py`,
   `jiggly_slice.py`). Printed 3 times by 2026-12-16 (history in `git log -- NOTES.md`); the last one with all 4
   colours and the light defaults (`Jigglypuff_white_X2D.gcode.3mf`, slots [0, 8, 7, 1]: 26.5 g, 1 h 32, waste 14.7 g).
   User rules from it: no brim by default, figures light (15 % infill, 3 walls, weak parts solid), and never drop a
   painted detail (eye whites) to save weight without asking.
   Open: reinforce now grades weak points on every export (llms.txt: ~18 s in the browser engine) — not timed in the
   browser with the default on. The white highlights cost ~6.7 g and 20 min (a third colour on the right nozzle in
   the eye layers forces purges): pokefit could warn when a small detail colour shares a nozzle in the same layers.
31. **Cyndaquil, joined and apart** (2026-12-17/18; `printed/cyndaquil/`, git-ignored; full story in `git log`
   around cecf3b8). Apart prints worked: body (print 3, 2 h 00) and flame (print 5, 28 min, red D1 inlet 1 / yellow
   C4 inlet 0: no reloads; one pause, HMS 0703_2000_0002_0025 = AMS D1 feed resistance, not a reload). The user
   then wanted the whole figure joined, on its side, faster than ~6 h: that led to item 32. Bambu slices of the
   joined figure at 0.20 mm (live site): upright 6h 34m / 96.7 g; belly down (90,0; flames up) 4h 23m / 65.2 g +
   117 reloads as loaded (move A3<->B1 by hand: none); left side 5h 58m; 0.28 mm layers on its side 4h 15m.
   **Waiting on the user's pick** (now with the pose tool: Fastest found tipped forward ~58° at ~4h 24m model time,
   Bambu 264 min for 60,0, the fastest sliced). Open: a better attachment than the friction peg; RELOAD_S 37 s
   (re-fit when more prints log reloads); "Prints from" not redrawn when the send panel changes `filament_map`;
   the automatic match shows red -> B3 PETG in "Prints from" although the print takes D1 PLA (`spool_plan`'s
   main-material rule): the card should show what prints; a PETG spool sharing layers with PLA deserves a question
   before slicing; D1 reads GFSNL04 (sliced as Generic PLA, beambam warns "profile").
32. **Print orientation: "Lies on the bed"** (2026-12-18; spec `docs/superpowers/specs/2026-12-18-print-orientation.md`,
   built + Fable-audited; AGENTS rows printpose.py / printpose.ts / focusstack.ts / joinpieces.py).
   Time model refit (`scripts/pose_refit.py` on 22 X2D 0.20 mm slices; rows file
   `refit_rows.json` in the session scratchpad: Cyndaquil joined 5 poses x supports off/on, Charmander 4-5 poses x
   off/on, Cyndaquil apart plate/body/flame): tower layer 5.5 s, volume 0.304 s/mm³, change 99.3 s, switch 46.7 s,
   plain layer 0; supports 1.2 s/mm² (separate fit). Worst row 14 % (Cyndaquil -124,0 -13 %, Charmander 0,0 +14 %,
   body alone -13 %), rms 18 min; the old LAYER_S 35 had the flame alone at +90 %.
   Printed apart on ONE plate (`ALL_PIECES`, default; user 2026-12-18 "fix separate object printing ... in one
   plate"): Cyndaquil Bambu 297 min / 68.5 g, 219 T, 0 unprimed, tower on; model 301. One print per piece: 131 +
   35 min. The "Print pose" check gives both.
   Open:
   - BUILT (2026-12-18, `seqprint.py`, `Params.one_plate` "by object" default): a plate of pieces printed piece
     after piece, each primed on a pillar of its own (Bambu has no tower by object: PrintConfig normalize_fdm_2;
     Fable checked Bambu/Orca/Prusa, nothing keeps one). Cyndaquil, printer spools, supports off, upright: Bambu
     164 min / 40.4 g (131 min without pillars; by layer with the tower 297), 158 changes: 157 extrude on a pillar
     first after the re-order, 1 (onto the next piece's first layer) has a 126 mm firmware flush; filament order per
     layer identical to the pillar-less slice. Evidence: session scratchpad `real3/` (`seq_real.py`, `seq_verify.py`).
     PRINTED 2026-12-19 (`printed/cyndaquil/byobject1/Cyndaquil_byobject_pillars.gcode.3mf`, auto pose 49.8°
     tipped, supports, test spools red D1 / A3 purple / D2 magenta / B4 white / C4 yellow; one pause on an AMS D feed
     error the user cleared). User's verdict: pillars stood but were "overly solid and compact"; red and magenta bled
     into the white (pink bands); detail poorer than the upright body print 3; the flame peg needed cutting to fit.
     Causes found and fixed (2026-12-19):
     - Bleed: the slice purged by the PAINT colours (body #887929), not the spools: red -> white 215 mm³ flushed
       where Bambu gives 612, magenta -> white 367 vs 552. `flush.py` ports Bambu's purge calculation (exact on 4
       projects, 1693 entries); `print_settings` colours filaments as their spools. Evidence: scratchpad
       `flush_should.py`, `flush_validate.py`, `change_audit.py`.
     - Pillar: 15 mm cells (Bambu's 45 mm³ prime per change, was 20), solid only on layers a change primes, sparse
       (2 walls, 15 %) between, in a grid. Re-slice `real7/` (same spools, pose, supports): Bambu 176 min / 44.6 g
       vs 158 / 34.0 printed; pillars 38 min / 14.6 g (were 31 / 10.7), bigger purges +12 min / +6.6 g; 140/141
       changes on a pillar + 1 flushed; same filament order.
     - Upright print 1 (`byobject2_upright`, 2026-12-20) STOPPED by the user at layer 7: the body loaded the
       flame's orange on its wide base layers (its inside printed in the file's object filament 1) and AMS A paused
       (0x07008004). Fixed: `pipeline.hidden_core`.
     - Upright plate printed 2026-12-20 (`printed/cyndaquil/byobject3_upright.gcode.3mf`, scratchpad `real13/`;
       pink A1 / blue B3 / eyes C2 PETG / cream C3 / yellow B1, tree(auto), Bambu 141 min). User: detail pretty good,
       colour bleeding resolved, but "the tail flame was missing about half" and the peg still too big. Not
       explained yet: the G-code holds the whole flame (same extrusion per layer as the pillar-less slice), and the
       daemon log (scratchpad `flame_timeline.py`) shows no error, pause or reload over the flame's layers 108-206
       (pink loaded at layer 144 and stayed). ASK THE USER which half (tips, one side, the pink part) / a photo.
     - Peg: the narrowing pivoted about the peg as found on the FILE, but the printed parts come after the
       pipeline's vertex moves: the Cyndaquil's peg sat 0.79 mm off, so one wall never moved (0.12 a side printed
       about 8.42 x 8.50 of 8.54 x 8.50; 0.28 printed 8.25 x 8.49). Fixed: `_refit_peg` re-measures the peg on the
       parts; constants now 0.10 + 0.12 x sin(tilt) = 0.20 for this socket (8.12 mm; user: "very slightly smaller").
     - Printed 2026-12-20: `printed/cyndaquil/flame2_peg020.gcode.3mf` (scratchpad `flame2/`), the flame alone,
       peg about 8.12 mm. User: still does not go into the `byobject3` body. CAUSE (user's photo + scratchpad
       `settings_diff.py`): print 3's body was made with bend 0, flat_depth 0, flat_fill 0, strengthen 3
       (scratchpad `apart_try.py`), but `byobject3` was sliced by a script (`seq_real.py`) with the ENGINE DEFAULTS:
       bend auto, base pressed 1.2, flat base filled 2.5. Body height 22.49 -> 21.56 mm, a "flat base" plate (17.6
       mm across) sticking out behind the feet (the user's arrow), and the socket squeezed 8.544 x 8.506 -> 8.537 x
       8.283. Not localStorage: the engine reported it (check "Shaped for the ball", info) and the script ignored it.
       The UI lists these under Figure -> "Changes to your model" with Undo (changes.ts), defaults included.
       User 2026-12-20 ("yes to all"): the 8.12 peg fits print 3's body; re-slice the body with print 3's settings;
       bend / press / fill OFF by default (done: `Params`, CLI, web defaults; UI "Press and fill the base" offer in
       `conformInfo`; `_more_room` offers a 2.5 mm fill when magnets lack room). Tests of the shaping use
       `conftest.shaped()` / `SHAPED` (the old defaults; the joined-Cyndaquil pose calibration was made with them).
       The new defaults exposed a browser-only crash: strengthen's `_tidy` caught only RuntimeError, but the WASM
       manifold throws a JsException for a rejected mesh; `shell.to_manifold` now raises RuntimeError for both.
       Printed 2026-12-20: `printed/cyndaquil/body5_green.gcode.3mf` (`seq_real.py ... '{"print_piece": 0, "bend":
       0, "flat_depth": 0, "flat_fill": 0, "strengthen": 3, filament_map {"1":1,"2":7,"3":10,"4":11,"5":5},
       print_turn [0,0,0], nozzles [1,2,1,1,2]}'`; A4 now loaded, so list positions shifted): dark green #057748 in
       B3 (the user swapped it with the blue, now A4: on A4 it shared an inlet with black/cream, 100 reloads), black
       PETG C2, cream C3, slots [0,6,9,10,4]. User: the 8.12 peg does not go in, "corners are a bit rounded".
       New `Params.peg_extra` (mm a side on top of `peg_clearance`) and `peg_round` (corner radius; `_round_peg`
       cuts the corners with a boolean, since a peg's walls can be single triangles). Flame with pink A1 stopped at
       0 % (user: "use red not pink"). Red flame `flame4_red` (peg_extra 0.05 = 8.02 x 8.00, round 1.0) printed;
       the user had to trim ~0.1 mm a side to fit ("0.1 mm per side"): peg_extra 0.15 -> 7.83 x 7.81 measured
       (scratchpad `peg_round_check.py`). Next: consider rounding by default (`JOIN_PEG_ROUND`) + UI control.
       Note: `_stand_on_peg`'s narrowing is a vertex move weighted by height: a peg whose walls have no vertices
       between end and shoulder comes out tapered, not narrowed (seen on a test box; the Cyndaquil's peg is dense).
       TODO (engine): the press deforms a joint's socket non-rigidly; with `join_apart` the conform step should
       keep sockets/pegs rigid, or the check should warn (today: info, no mention of the joint).
     - TODO: `Params.filament_map` values are positions in the printer's spool LIST (`Session.ams`), not tray
       numbers: an empty tray (A4 ran out) shifts every later choice by one (caught in this print's check: white
       and PETG cream came out where blue and black were meant). Make it tray numbers (UI + engine) or re-check.
     - Detail: the earlier body printed upright (before the pose feature); this one 49.8° tipped (layers across the
       face, supported side) by the auto pose, which weighs time only. Open: offer upright / a quality weight.
   - SPLICED 4x CYNDAQUIL PRINTED FINE (2026-12-20; the user: "It worked perfectly"): the mid-job hand-off
     (lift, M620/T/M621 load, G130 load line, second piece without homing) behaves as at the start. File
     `printed/cyndaquil/splice4x.gcode.3mf`, Params `{"one_plate":"spliced","copies":4,"bend":0,"flat_depth":0,
     "flat_fill":0,"strengthen":3,"supports":"auto","filament_map":{"1":13,"2":7,"3":10,"4":11,"5":12},
     "print_turn":[0,0,0],"nozzles":[1,2,1,1,2],"peg_extra":0.15,"peg_round":1.0}`, slots [12,6,9,10,11]; send with
     `beambam_digest=plan["beambam_digest"]` (the daemon answers 409 to pokefit's own `plan["digest"]`).
     Same 4 figures, same settings, Bambu estimates (scratchpad `count_changes.py`, dirs `cmp_joined4`, `cmp_bylayer4`):
     joined one piece each by layer 524 min / 135.8 g / 279 changes; apart by layer round one tower 439 min / 113.5 g /
     244; spliced 234 min / 49.6 g / 147 (bodies 178 min 122 changes, flames 56 min 24, 1 hand-off).
     Open: 3+ pieces (`splice_all`) repeat the same hand-off, sliced and checked but not printed (the slice warns);
     the 15 mm sparse pillars (by object) are untested in print; the bed view orders pieces as the plate, not as
     `_sequence_order` when the rod forces the tallest last; the site (beambam slice) prints the plate by layer.
   - SPLIT BY COLOUR (2026-12-21, not printed, not pushed): Colours card "Print as pieces by colour"
     (`web/src/colorsplit.ts`, `pokefit/colorsplit.py`, `pipeline.colour_split_groups` / `split_by_colour`,
     `POST /api/split_groups` + `/api/split`, worker `splitGroups` / `split`). A one-object painted figure is cut where
     a colour group's main region meets the rest: flat, or ALONG THE SEAM (`best_cut` -> `fit_shell`, 2026-12-21: a
     shell >= 2 mm thick lifting out of a recess along d, 0.15 mm loose, peg on a flattened landing), a square peg +
     socket, written as `<stem>_split.3mf` that reopens joined, `join_apart`, ALL_PIECES, `one_plate` spliced.
     Verified: tests (wavy-cap ball: shell cut, joined; height solid), engine smoke (critter leg flat; wavy cap shell
     under Pyodide), Bambu slices (scratchpad `split_try.py FILE OUT GROUPS`): Squirtle shell split [[1,2,7],[3]]
     slices and splices clean, 250 min vs 203 whole; fused Cyndaquil flat split [[2,3,4,5],[1]] 369 min vs 196.
     The estimate now counts the faces each cut really gives a piece (`piece_faces`): the old one (region only) said
     292 -> 206 for that Cyndaquil split, the new 292 -> 270 (refused), matching Bambu's verdict. NOTHING is
     suggested on any of the user's 8 figures (scratchpad `suggest_all.py FILE...`): Cyndaquil (flat; along the seam
     only as a slab through it), Charmander (flame seam 52 % of peg + walls; belly shell cut 137 vs 160: under the
     0.8 saving), Bulbasaur 97 vs 85, Squirtle shell 229 vs 214, Jolteon (no peg room under its shell), Eevee,
     Umbreon, Pikachu (no candidate). 2026-12-22, 4 new files (git-ignored `printed/new4/`: piplup, sylveon,
     vulpix, flareon) and the user's remembered 24 mm height (site prefs `figure_height` 24): nothing suggested on
     Piplup (teal+yellow seam cut 242 vs 264 at 35 mm; at 24 mm the axis search took a slab THROUGH the figure until
     `_ShellScore.key` ranked through > THROUGH_MAX last: now a 12 % seam cut), Vulpix, Flareon (red body between
     cream mane and tail: flat 23 % wrong); Sylveon is one colour. Charmander IS suggested at 24 mm (belly, est. 130
     -> 79): Bambu, 4 copies, whole 133 min 30.9 g vs split spliced 135 min 26.3 g (3 mm peg, clean check). Piplup
     forced [[3,5],[1,4]] at 35 mm, 4 copies: whole 399 min 97.4 g vs spliced 603 min 132.9 g. Live site
     (pokefit.party, Pyodide): opens all four, the suggestion matches the local engine, Sylveon slices through the
     beambam daemon (21 min 1.6 g); a failed split's reason was wiped by the re-run suggestion (fixed). Reproduce the
     site's engine on a real file: `node web/scripts/engine-split.ts FILE ['[[body],[piece]]'] ['{params}']`.
     The axis search's best score can still leave no peg room: on the site's oriented 24 mm Piplup the best axis cut
     36 % through; `fit_shell` now builds its refined axes in score order until one is `usable` (11 % seam cut, splits
     in Pyodide). LIVE (pokefit.party, 2026-12-22): Charmander at 24 mm suggested (130 -> 79), split along its belly
     seam in the browser, reopened joined; 4 copies sliced through the beambam daemon 3 h 16 min 34.2 g: the daemon
     prints the plate BY LAYER (the page says so); spliced = local app only (same plate 2 h 15 min 26.3 g).
     Vulpix (1.63M triangles, the user's prefs turn auto-simplify off) took 10-18 min to open in the browser at 3.5 GB
     (near wasm32's 4 GB): a dense file without simplify is the browser's limit.
     Print card "Copies" (2026-12-22, `copiesInput` -> `Params.copies`; was script-only): local UI, Charmander split
     at 24 mm, spliced, 4 copies sliced 2 h 15 min 26.3 g with supports (= the script's).
     Open: the per-layer change count misses most of what a split costs in Bambu
     (two towers, the piece lying on its peg): a sliced estimate (two slices) before splitting would judge it; a
     smaller pin / socket in the piece for thin necks (Charmander's tail tip); nothing printed.
     Found on the way: Bambu's rib-wall prime tower reaches ~13 mm past its 35 mm square, so a spliced piece could
     come within the extruder clearance of the one before: `_slice_spliced` now moves a piece along the row until
     `splice.shortfall` (every move, travels included) is 0, re-slicing at most `SHIFT_TRIES`.
   - NEXT: Bambu prints 1-4 filaments from BOTH nozzles per slice (`group_id="0,1"`); the model gives each one
     nozzle (likely the remaining per-pose misses). Cause, read in BambuStudio master 2026-12-18: the user's project
     sets `enable_filament_dynamic_map` 1 ("Assign one filament to multiple nozzles", needs Auto For Flush + 2
     nozzles; the bundled reference has it 0). `ToolOrdering::plan_filament_mapping_and_order_by_combo_ranges`
     splits the print into runs of consecutive layers with the same filament set, re-solves the min-flush grouping
     (`FilamentGroup::calc_min_flush_group`, brute force under 10k groupings, score flush*0.4536 + change time) per
     run from the nozzles' current state, and relabels groups to the nozzle already holding the filament
     (`refine_groups_by_Nozzle_State`). Within a layer each filament has one nozzle. With a filament switcher the
     AMS-capacity limit is off. Model: per-run regrouping in `toolchange.plan` when the settings carry the key,
     then refit (`scripts/pose_refit.py`). The agent's source copies were in the old session's scratchpad `bbs1/`.
   - Support islands: a part whose lowest point starts in mid-air (mushroom cap at 45°: Bambu +3.6 min) is not seen
     (only faces past the support angle and whole floating pieces are).
   - One-colour prints are absent from the fit (the mushroom's paint never reached its slice): their pose time is
     volume only, so they stay upright.
   - In-browser (Pyodide) UI not clicked through (engine smoke covers the engine). Spool/nozzle savings rows need
     the printer's AMS read.
