/**
 * Run the browser engine (Pyodide + manifold-3d WASM) under Node on a small
 * synthetic figure, the way the Web Worker does. CI runs this before deploying.
 *
 *   node scripts/engine-smoke.ts [figure.3mf|.stl]
 */
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { strFromU8, unzipSync } from "fflate";
import Module from "manifold-3d";
import { loadPyodide } from "pyodide";
import { bootPokefit, fetchWheels, PYODIDE_CDN } from "../src/engine/boot.ts";
import { pokefitZip } from "../pack.ts";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..", "..");
const t0 = performance.now();
const secs = (): string => ((performance.now() - t0) / 1000).toFixed(1);

// Node keeps downloaded Pyodide packages in a local cache folder (git-ignored).
const pyodide = await loadPyodide({ packageBaseUrl: PYODIDE_CDN, packageCacheDir: join(here, "..", ".pyodide-cache") });
const manifold = await Module();
manifold.setup();
const zip = pokefitZip(root);
const api = await bootPokefit({ pyodide, manifold, pokefitZip: zip.buffer as ArrayBuffer, wheels: await fetchWheels(), onStatus: (s) => console.log(`[${secs()} s] ${s}`) });

// Two-footed block figure (same as the Python tests' critter): STL written by trimesh inside Pyodide.
const file = process.argv[2];
let name = "critter.stl";
let data: Uint8Array;
if (file) {
  name = file.split(/[\\/]/).pop()!;
  data = new Uint8Array(readFileSync(file));
} else {
  pyodide.runPython(`
import trimesh
def box(size, at):
    return trimesh.creation.box(size).apply_translation(at)
legs = [box([9, 9, 12], [s * 8.5, 0, 6]) for s in (-1, 1)]
body = box([26, 9, 18], [0, 0, 12 + 9 - 0.01])
m = trimesh.util.concatenate(legs + [body])
m.export("/tmp/critter.stl")
`);
  data = pyodide.FS.readFile("/tmp/critter.stl");
}

const loaded = JSON.parse(api.load(name, data));
const rep = loaded.report;
console.log(`[${secs()} s] loaded ${loaded.file}: scale ${(rep.fit.scale * 100).toFixed(1)} %, ${rep.fit.height_mm.toFixed(1)} mm, ` +
  `${rep.pockets.length} pockets, status ${rep.status}`);
for (const c of rep.checks) if (c.status !== "pass") console.log(`  ${c.status}: ${c.title} — ${c.message}`);

const params = JSON.stringify({ ...rep.params, magnets: 3, rotate_z: 45, ball_diameter: 50 });
const rep2 = JSON.parse(api.run_analyse(loaded.session, params));
console.log(`[${secs()} s] 3 magnets, 45°, Ø50: scale ${(rep2.fit.scale * 100).toFixed(1)} %, ${rep2.pockets.length} pockets`);

// With the (third-party, not in the repo) ball model present, exports must include the shell.
const ballModel = join(root, "pokeball.3mf");
const haveBall = existsSync(ballModel);
if (haveBall) console.log(`[${secs()} s] ball model: ${api.set_ball_model("pokeball.3mf", new Uint8Array(readFileSync(ballModel)))}`);

// Colorize: tap the left leg's outer side (figure frame, file size); a region stops at the box edges,
// a piece is the whole leg. Paint the leg with a second, added colour.
const plain = JSON.stringify(rep.params);
const side = JSON.parse(api.pick_face(loaded.session, plain,
  JSON.stringify({ point: [-13, 0, 6], normal: [-1, 0, 0], mode: "region", angle: 30 })));
const leg = JSON.parse(api.pick_face(loaded.session, plain,
  JSON.stringify({ point: [-13, 0, 6], normal: [-1, 0, 0], mode: "piece", angle: 30 })));
const painted = JSON.stringify({ ...rep.params, colours: ["#E05028", "#161616"],
  paint: [{ part: leg.part, face: leg.face, filament: 2, mode: "piece", angle: 30 }] });
const rep3 = JSON.parse(api.run_analyse(loaded.session, painted));
const regionGlb = api.preview(loaded.session, painted, JSON.stringify({ mode: "region", angle: 30 }));
const regionBytes = regionGlb.toJs().length;
regionGlb.destroy();
// Face colours of the painted preview: same geometry as unpainted (the view recolours in place), the leg in colour 2.
const facesPlain = JSON.parse(api.faces(loaded.session, plain, "null"));
const facesPainted = JSON.parse(api.faces(loaded.session, painted, "null"));
const legFaces = [...atob(facesPainted.parts[0])].filter((c) => c.charCodeAt(0) === 1).length;
if (facesPainted.signature !== facesPlain.signature || legFaces !== leg.faces) {
  throw new Error(`preview face colours: signature ${facesPlain.signature} -> ${facesPainted.signature}, ` +
    `${legFaces} faces in colour 2, expected ${leg.faces}`);
}
console.log(`[${secs()} s] colorize: region ${side.faces} faces, piece ${leg.faces} faces; ` +
  `painted ${rep3.object.parts.map((x: { painted: number }) => x.painted).join("+")} faces; regions preview ${regionBytes} B`);
const [paintedJson] = api.run_export(loaded.session, painted).toJs({ create_proxies: false });

// "Lies on the bed": a pose estimate (exact and quick), the stepped Fastest search, and the ways to cut the time.
const poseFrom = secs();
const msOf = <T>(fn: () => T): [T, number] => {
  const t0 = performance.now();
  const out = fn();
  return [out, performance.now() - t0];
};
// Upright first (builds the pose model), then an exact estimate of another turn, timed on its own.
const poseUp = JSON.parse(api.pose(loaded.session, painted, JSON.stringify({ turn: [0, 0, 0], sliced: [0, 90, 0] })));
const [poseLeanJson, exactMs] = msOf(() => api.pose(loaded.session, painted, JSON.stringify({ turn: [30, 20, 0] })));
const poseLean = JSON.parse(poseLeanJson);
if (!(poseLean.estimate?.exact) || exactMs > 1000) {
  throw new Error(`exact pose estimate took ${exactMs.toFixed(0)} ms (limit 1 s): ${poseLeanJson.slice(0, 200)}`);
}
if (poseUp.at_slice?.turn.join() !== "0,90,0") throw new Error(`pose at_slice: ${JSON.stringify(poseUp.at_slice)}`);
const poseSide = JSON.parse(api.pose(loaded.session, painted, JSON.stringify({ turn: [0, 90, 30], quick: true })));
if (!(poseUp.estimate?.seconds > 0) || poseUp.estimate.turn.join() !== "0,0,0" || poseSide.estimate.turn.join() !== "0,90,30") {
  throw new Error(`pose estimate: ${JSON.stringify(poseUp).slice(0, 200)} / ${JSON.stringify(poseSide).slice(0, 200)}`);
}
const searchFrom = performance.now();
const searchId = JSON.parse(api.pose_search(loaded.session, painted)).search;
let poseStep = { finished: false, done: 0, total: 0, shortlist: [] as { turn: number[]; seconds: number }[] };
let poseSteps = 0;
while (!poseStep.finished && poseSteps < 400) {
  poseStep = JSON.parse(api.pose_search_next(loaded.session, searchId));
  poseSteps++;
}
const searchMs = performance.now() - searchFrom;
if (searchMs > 20000) throw new Error(`pose search took ${(searchMs / 1000).toFixed(1)} s (limit 20 s)`);
const saves = JSON.parse(api.pose_save(loaded.session, painted, JSON.stringify({ turn: [0, 0, 0] })));
// Lay a face down: the left leg's outer side (tapped above for paint) to the bed: lying on its left side.
const face = JSON.parse(api.pose_face(loaded.session, painted, JSON.stringify({ point: [-13, 0, 6], normal: [-1, 0, 0] })));
if (!(face.faces >= 1) || face.turn.join() !== "0,-90,0") throw new Error(`pose face: ${JSON.stringify(face)}`);
if (!poseStep.finished || !poseStep.shortlist?.length || !Array.isArray(saves.options)) {
  throw new Error(`pose search: ${JSON.stringify(poseStep).slice(0, 300)}; savings ${JSON.stringify(saves).slice(0, 200)}`);
}
console.log(`[${secs()} s] pose (from ${poseFrom} s): upright ${Math.round(poseUp.estimate.seconds / 60)} min, side ` +
  `${Math.round(poseSide.estimate.seconds / 60)} min (quick); exact ${exactMs.toFixed(0)} ms; fastest ` +
  `${poseStep.shortlist[0].turn.join(",")} ${Math.round(poseStep.shortlist[0].seconds / 60)} min in ${poseSteps} ` +
  `steps, ${(searchMs / 1000).toFixed(1)} s; face down ${face.turn.join(",")} (${face.faces} faces); ` +
  `${saves.options.length} ways to cut ` +
  `the time (${saves.options.map((o: { kind: string }) => o.kind).join(", ")})`);

// The site printing through beambam: the daemon's state report in (two loaded spools near the two colours,
// a track switch), the print project out — the file the daemon's POST /slice turns into the print file.
const printerState = { print: { device: { fila_switch: { in: [0, 1] } }, ams: { ams: [{ id: "0", info: "10001E03", tray: [
  { id: "0", tray_type: "PLA", tray_color: "E3522AFF", tray_info_idx: "GFL99", state: 11 },
  { id: "1", tray_type: "PLA", tray_color: "1A1A1AFF", tray_info_idx: "GFL99", state: 11 },
  { id: "2", state: 0 }] }] } } };
const linkedCfg = JSON.parse(api.set_printer(JSON.stringify(printerState)));
const pp = api.print_project(loaded.session, painted);
const [ppJson, ppFiles] = pp.toJs({ create_proxies: false });
pp.destroy();
const ppRes = JSON.parse(ppJson);
if (linkedCfg.ams.length !== 2 || !linkedCfg.track_switch || ppRes.ams_slots?.join() !== "0,1" || ppFiles.length !== 1
  || !ppFiles[0][0].endsWith(".3mf") || ppFiles[0][1][0] !== 0x50) {
  throw new Error(`print project: ams ${linkedCfg.ams.length}, switch ${linkedCfg.track_switch}, ${ppJson}`);
}
// Read with a track switch: the project says so (as Bambu Studio's printer sync does), so beambam does not ask
// for a re-slice.
const ppSettings = JSON.parse(strFromU8(unzipSync(ppFiles[0][1])["Metadata/project_settings.config"]));
if (ppSettings.has_filament_switcher !== "1") throw new Error(`has_filament_switcher ${ppSettings.has_filament_switcher}`);
const progress = JSON.parse(api.print_progress(JSON.stringify({ print: { gcode_state: "IDLE", bed_temper: 25 } })));
// POKEFIT_SMOKE_OUT=<dir>: keep the print project, e.g. to slice it with beambam's slice_service.
if (process.env.POKEFIT_SMOKE_OUT) {
  const { writeFileSync } = await import("node:fs");
  writeFileSync(join(process.env.POKEFIT_SMOKE_OUT, ppFiles[0][0]), ppFiles[0][1]);
}
console.log(`[${secs()} s] beambam link: ${linkedCfg.ams.length} spools, print project ${ppFiles[0][0]} ` +
  `(${ppFiles[0][1].length} B) for trays ${ppRes.ams_slots}; printer ${progress.state}`);
JSON.parse(api.set_printer(""));

// Brush stroke along the leg's side (a path of triangles, joined), a fill that stops at the painted leg,
// the tap structures prepared up front, and thin parts strengthened (voxels + distance transform + dijkstra).
api.paint_prepare(loaded.session, plain, JSON.stringify({ mode: "part", angle: 15 }));
const stroke = JSON.parse(api.pick_face(loaded.session, plain, JSON.stringify({
  point: [-13, -2, 3], normal: [-1, 0, 0], mode: "brush", angle: 15, radius: 0.8,
  stroke: [5, 7, 9].map((z) => ({ point: [-13, 2, z], normal: [-1, 0, 0] })) })));
const bounded = JSON.parse(api.pick_face(loaded.session, painted,
  JSON.stringify({ point: [0, -4.5, 15], normal: [0, -1, 0], mode: "part", angle: 15 })));
const strong = JSON.parse(api.run_analyse(loaded.session, JSON.stringify({ ...rep.params, strengthen: 1.6 })));
if (!stroke.path.length || bounded.faces <= 0 || !strong.fit.strengthen) {
  throw new Error(`stroke path ${stroke.path.length}, bounded fill ${bounded.faces}, strengthen ${JSON.stringify(strong.fit.strengthen)}`);
}
console.log(`[${secs()} s] stroke ${stroke.path.length + 1} samples ${stroke.faces} faces; fill beside paint ${bounded.faces} faces; ` +
  `strengthen ${(strong.fit.strengthen.thin_share * 100).toFixed(1)} % thin`);

const glb = api.preview(loaded.session, params, "null");
const bytes = glb.toJs();
glb.destroy();
const [resJson, files] = api.run_export(loaded.session, params).toJs({ create_proxies: false });
const res = JSON.parse(resJson);
console.log(`[${secs()} s] preview ${bytes.length} B; export ${files.map(([n, b]) => `${n} (${b.length} B)`).join(", ")}`);

// GLB: the critter as a glTF scene (Y-up, metres) with red legs and a (larger, so first) blue body,
// and a sphere textured red/blue: both open as one part with their colours painted on, in mm.
pyodide.runPython(`
import numpy as np, trimesh
from PIL import Image
from trimesh.visual.material import PBRMaterial
def box(size, at, rgb):
    m = trimesh.creation.box([s / 1000 for s in size]).apply_translation([a / 1000 for a in at])
    m.visual = trimesh.visual.TextureVisuals(material=PBRMaterial(baseColorFactor=[*rgb, 255]))
    return m
y_up = trimesh.transformations.rotation_matrix(-1.5707963267948966, [1, 0, 0])
s = trimesh.Scene()
for i, m in enumerate([box([9, 9, 12], [x * 8.5, 0, 6], (200, 20, 20)) for x in (-1, 1)] +
                      [box([26, 9, 18], [0, 0, 20.99], (20, 20, 200))]):
    s.add_geometry(m.apply_transform(y_up), node_name=f"n{i}")
open("/tmp/critter.glb", "wb").write(s.export(file_type="glb"))
ball = trimesh.creation.icosphere(subdivisions=3, radius=0.02)
n = ball.vertices / np.linalg.norm(ball.vertices, axis=1, keepdims=True)
img = np.zeros((64, 64, 3), np.uint8); img[:, :32] = (220, 30, 30); img[:, 32:] = (30, 30, 220)
ball.visual = trimesh.visual.TextureVisuals(uv=np.stack([0.5 + 0.5 * n[:, 0], 0.5 + 0.5 * n[:, 1]], 1),
                                            material=PBRMaterial(baseColorTexture=Image.fromarray(img)))
open("/tmp/ball.glb", "wb").write(trimesh.Scene(ball).export(file_type="glb"))
`);
const glbLoaded = JSON.parse(api.load("critter.glb", pyodide.FS.readFile("/tmp/critter.glb")));
const glbObj = glbLoaded.report.object;
const ballLoaded = JSON.parse(api.load("ball.glb", pyodide.FS.readFile("/tmp/ball.glb")));
const ballObj = ballLoaded.report.object;
console.log(`[${secs()} s] GLB: ${glbObj.parts.length} part, colours ${glbObj.colours.join(" ")}, ` +
  `${glbObj.parts[0].painted} faces painted, ${glbLoaded.report.fit.height_mm.toFixed(1)} mm at ` +
  `${(glbLoaded.report.fit.scale * 100).toFixed(1)} %; textured: ${ballObj.colours.join(" ")}, ` +
  `${ballObj.parts[0].painted} painted, texture_colours ${JSON.stringify(ballObj.texture_colours)}`);

// Bambu preset export (a "Filament presets.zip"): its filament becomes a selectable slot.
pyodide.runPython(`
import io, json, zipfile
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("eSUN PETG Basic.json", json.dumps({"filament_settings_id": ["eSUN PETG Basic"], "from": "User",
        "inherits": "Generic PETG @BBL X2D 0.4 nozzle", "name": "eSUN PETG Basic", "nozzle_temperature": ["250"]}))
open("/tmp/presets.zip", "wb").write(buf.getvalue())
`);
const presetCfg = JSON.parse(api.set_reference("Filament presets.zip", pyodide.FS.readFile("/tmp/presets.zip")));
const imported = presetCfg.slots.filter((x: { imported?: boolean }) => x.imported);
console.log(`[${secs()} s] presets: ${imported.map((x: { name: string }) => x.name).join(", ")} ` +
  `(${presetCfg.presets.map((x: { status: string }) => x.status).join(", ")})`);

// Conform: a round body with legs lying flat out bends its legs up and gets a flat base (scipy in Pyodide).
pyodide.runPython(`
import trimesh
body = trimesh.creation.icosphere(subdivisions=3, radius=7.0); body.apply_translation([0, 0, 9.0])
legs = [trimesh.creation.box((12.0, 4.0, 4.0)).subdivide().subdivide().subdivide() for _ in (0, 1)]
for leg, side in zip(legs, (-1, 1)): leg.apply_translation([side * 10.0, 0, 2.0])
trimesh.util.concatenate([body, *legs]).export("/tmp/sitting.stl")
`);
// On an M6 washer's own seat (a narrow floor), where bending pays; the floor chosen for it by default is wider. Shaping
// is off by default (2026-12-20): asked for here as the "Press and fill the base" offer and Bend Auto set it.
const sitting = JSON.parse(api.load("sitting.stl", pyodide.FS.readFile("/tmp/sitting.stl"),
  JSON.stringify({ steel: "M6", floor_diameter: 0, bend: null, flat_depth: 1.2, flat_fill: 2.5 })));
const shaped = sitting.report.checks.find((c: { id: string }) => c.id === "conform");
console.log(`[${secs()} s] conform: ${shaped?.message ?? "none"} parts ${sitting.report.object.parts.length}`);
const wide = JSON.parse(api.run_analyse(sitting.session, JSON.stringify({ ...sitting.report.params, steel: "D20",
  floor_diameter: null }), true));
// Reshape a leg (here a separate box, so it turns about its own middle): the limb under a tap, bent up 40 degrees.
const legTap = JSON.parse(api.limb(sitting.session, JSON.stringify(wide.params),
  JSON.stringify({ point: [14.0, 0.0, 4.0], normal: [0, 0, 1], angle: 15 })));
const bentLeg = JSON.parse(api.run_analyse(sitting.session, JSON.stringify({ ...wide.params,
  limbs: [{ part: legTap.part, face: legTap.face, angle: 15, scale: 1, bend: 40, swing: 0 }] }), true));
console.log(`[${secs()} s] floor: auto ${wide.ball.floor_diameter.toFixed(1)} mm, scale ${(wide.fit.max_scale * 100).toFixed(1)} %` +
  ` (seat: ${(sitting.report.fit.max_scale * 100).toFixed(1)} %); leg: ${legTap.faces.length} triangles, bent: ` +
  `${(bentLeg.fit.max_scale * 100).toFixed(1)} %`);

// Simplify (meshoptimizer's WebAssembly via the worker's WebAssembly) at load, and a mirror plane (scipy.ndimage).
pyodide.runPython(`
import trimesh
trimesh.creation.icosphere(subdivisions=5, radius=10.0).export("/tmp/dense.stl")
`);
const dense = JSON.parse(api.load("dense.stl", pyodide.FS.readFile("/tmp/dense.stl"),
  JSON.stringify({ simplify: 5000, magnets: 0 })));
const simp = dense.report.object.simplified;
const mirror = JSON.parse(api.paint_prepare(dense.session, JSON.stringify(dense.report.params),
  JSON.stringify({ mode: "fill", angle: 15, mirror: true }))).mirror;
const wand = JSON.parse(api.pick_face(dense.session, JSON.stringify(dense.report.params),
  JSON.stringify({ point: [0, 0, 20], normal: [0, 0, 1], mode: "wand", angle: 15, radius: 0 })));
console.log(`[${secs()} s] simplify: ${JSON.stringify(simp)}; mirror ${JSON.stringify(mirror)}; wand ${wand.faces} faces`);
// The wand step covering the engraved line round its region (`line`: scipy's dijkstra and the closings in Pyodide).
const lined = JSON.parse(api.run_analyse(dense.session, JSON.stringify({ ...dense.report.params,
  colours: ["#E05028", "#161616"],
  paint: [{ part: wand.part, face: wand.face, filament: 2, mode: "wand", angle: 15, radius: 0, line: true }] })));
if (!(lined.object.parts[0].painted > 0)) throw new Error("a wand step with line painted nothing");
console.log(`[${secs()} s] wand + line: ${lined.object.parts[0].painted} faces painted`);
// A stamp (an ellipse seen from above) painted with a soft edge: split triangles in the preview; the shape map view.
const denseParams = dense.report.params;
const stamp = JSON.parse(api.pick_face(dense.session, JSON.stringify(denseParams),
  JSON.stringify({ point: [0, 0, 20], normal: [0, 0, 1], mode: "stamp", angle: 15, radius: 0, stamp_axes: [3, 0, 0, 0, 2, 0] })));
const stamped = JSON.stringify({ ...denseParams, colours: ["#E05028", "#161616"],
  paint: [{ part: stamp.part, face: stamp.face, filament: 2, mode: "stamp", angle: 15, radius: 0, stamp: stamp.stamp }] });
const stampRep = JSON.parse(api.run_analyse(dense.session, stamped));
const stampFaces = JSON.parse(api.faces(dense.session, stamped, "null"));
const plainFaces = JSON.parse(api.faces(dense.session, JSON.stringify(denseParams), "null"));
const shapeView = JSON.parse(api.faces(dense.session, JSON.stringify(denseParams), JSON.stringify({ mode: "shape", angle: 0 })));
const splitShown = atob(stampFaces.parts[0]).length - atob(plainFaces.parts[0]).length;
console.log(`[${secs()} s] stamp: ${stamp.faces} faces, ${splitShown} sub-triangles shown, status ${stampRep.status}; ` +
  `shape map ${shapeView.shape?.length ?? 0} part(s)`);
// A fill outline drawn under the sitting figure, and magnets padded on the steel.
const outlined = JSON.parse(api.run_analyse(sitting.session, JSON.stringify({ ...sitting.report.params, magnets: 2,
  fill_area: "shape", fill_shape: [[-6, -5], [6, -5], [6, 5], [-6, 5]] })));
console.log(`[${secs()} s] fill outline: ${outlined.status}, pockets ${outlined.pockets.length}`);
// "Split by piece": the sitting figure's body and two legs are separate shells, three patches of its one colour.
// Its export joins the figure and the flat base into one coloured STL (manifold-3d's WASM union): closed, every
// edge on two triangles with vertices matched exactly, as Bambu Studio reads an STL.
const pieces = JSON.parse(api.colour_pieces(sitting.session, JSON.stringify(sitting.report.params),
  JSON.stringify({ filament: 1 }))).pieces;
const [, sitFiles] = api.run_export(sitting.session, JSON.stringify(sitting.report.params)).toJs({ create_proxies: false });
const colourStl = (sitFiles as [string, Uint8Array][]).find(([n]) => n.endsWith("_colour.stl"));
if (colourStl) pyodide.FS.writeFile("/tmp/sitting_colour.stl", colourStl[1]);
const stlEdges = colourStl ? pyodide.runPython(`
import numpy as np
data = open("/tmp/sitting_colour.stl", "rb").read()
n = int(np.frombuffer(data[80:84], "<u4")[0])
rec = np.frombuffer(data[84:84 + n * 50], np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
_, inv = np.unique(rec["v"].reshape(-1, 3).view(np.uint32).reshape(-1, 3), axis=0, return_inverse=True)
f = inv.reshape(-1, 3)
e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
_, cnt = np.unique(e, axis=0, return_counts=True)
f"{n} triangles, {int((cnt != 2).sum())} edges not on two"
`) as string : "missing";
console.log(`[${secs()} s] split by piece: ${pieces.length} patches; coloured STL ${stlEdges}`);
// "Print as pieces by colour" (colorsplit.py, manifold-3d's WASM plane trim and booleans): the critter with one leg
// painted blue is cut into the body and the leg, a peg on the leg; the new 3MF opens joined, to print spliced.
let colourSplit = "skipped (a file was given)";
if (!file) {
  const legTap = JSON.parse(api.pick_face(loaded.session, JSON.stringify(rep.params),
    JSON.stringify({ point: [-8.5, -4.5, 6], normal: [0, -1, 0], mode: "piece", angle: 30, radius: 0 })));
  const legParams = JSON.stringify({ ...rep.params, colours: ["#E05028", "#2050E0"],
    paint: [{ part: legTap.part, face: legTap.face, filament: 2, mode: "piece", angle: 30, radius: 0 }] });
  const offer = JSON.parse(api.split_groups(loaded.session, legParams));
  if (JSON.stringify(offer.groups) !== "[[1],[2]]") throw new Error(`split by colour suggested ${JSON.stringify(offer)}`);
  const [splitJson, splitFiles] = api.split(loaded.session, legParams, JSON.stringify(offer.groups))
    .toJs({ create_proxies: false }) as [string, [string, Uint8Array][]];
  const split = JSON.parse(splitJson);
  const reopened = JSON.parse(api.load(splitFiles[0][0], splitFiles[0][1]));
  const joins = reopened.report.object.joins ?? [];
  if (!joins.length || !reopened.report.params.join_apart || reopened.report.params.one_plate !== "spliced") {
    throw new Error(`the split file did not open joined and spliced: ${JSON.stringify(reopened.report.params)}`);
  }
  colourSplit = `${split.pieces.length} pieces, peg ${split.pieces[1].peg_mm} mm, changes ${split.changes.whole} -> ` +
    `${split.changes.split}; reopened with ${joins.length} joint(s), pieces ${JSON.stringify(reopened.report.object.pieces)}`;
}
console.log(`[${secs()} s] split by colour: ${colourSplit}`);
// The cut along a colour seam (manifold-3d's WASM extrude + intersect): a ball whose cap above a wavy line is another
// colour (no plane separates them) comes off as a shell in a recess of the ball, and the two pieces plug together.
const seamCut = pyodide.runPython(`
import numpy as np, trimesh
from pokefit import colorsplit as cs
from pokefit.joinpieces import find_joint
from pokefit.model3mf import Part
from pokefit.paint import encode_tree
m = trimesh.creation.icosphere(subdivisions=5, radius=10.0)
m.apply_translation([0, 0, 10])
c = m.triangles_center
up = np.flatnonzero(c[:, 2] > 14 + 2.0 * np.sin(3 * np.arctan2(c[:, 1], c[:, 0])))
parts = [Part("ball", 1, np.asarray(m.vertices, float), np.asarray(m.faces, np.int64),
              {int(i): f'paint_color="{encode_tree(2)}"' for i in up})]
res = cs.split(parts, 1, [[1], [2]], scale=1.0, names=["ball", "cap"])
ball, cap = res.pieces
tight = all(trimesh.Trimesh(p.part.vertices, p.part.faces).is_watertight for p in res.pieces)
joint = find_joint("ball", [ball.part], "cap", [cap.part])
f"{cap.cut} cut, peg {cap.peg_mm} mm, watertight {tight}, joined {joint is not None and joint.piece_has_peg}"
`) as string;
console.log(`[${secs()} s] cut along a seam: ${seamCut}`);
// Weak points (joints.py) and the export's reinforcement volumes (modifier meshes simplified by the WASM meshopt).
const weakRep = JSON.parse(api.weak(sitting.session, JSON.stringify(sitting.report.params)));
const [reinfJson] = api.run_export(sitting.session, JSON.stringify({ ...sitting.report.params, reinforce: true }))
  .toJs({ create_proxies: false }) as [string, unknown];
const reinf = JSON.parse(reinfJson);
console.log(`[${secs()} s] weak points: ${weakRep.points.length} (${weakRep.points.map((w: { grade: string }) => w.grade).join("")})` +
  ` in ${weakRep.seconds} s; reinforced ${reinf.reinforced?.length ?? "?"}, volumes ${reinf.reinforce_volumes ?? "?"}`);

// Flexi (flexi.py): a box with a ring sunk into it and a second ring hooked through that one 0.6 mm clear. At 30 % the
// joint is 0.18 mm and the tube 0.72 mm: the link is found, left out of the fit, thickened towards the 1 mm wall and
// its joint opened to 0.3 (scipy EDT + ray parity + WASM meshopt).
pyodide.runPython(`
import numpy as np, trimesh
r, zc = 1.2, 4.2                  # centre circles 3.0 apart: surfaces 0.6
body = trimesh.creation.box(extents=(16, 12, 2 * zc)); body.apply_translation((0, -1, zc))
a = trimesh.creation.torus(3.0, r, major_sections=64, minor_sections=24); a.apply_translation((0, 8, zc))
b = trimesh.creation.torus(3.0, r, major_sections=64, minor_sections=24)
b.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, (0, 1, 0))); b.apply_translation((0, 11, zc))
trimesh.util.concatenate([body, a, b]).export("/tmp/flexi.stl")
`);
const flexiLoaded = JSON.parse(api.load("flexi.stl", pyodide.FS.readFile("/tmp/flexi.stl"),
  JSON.stringify({ figure_scale: 0.3 })));
const flexiFull = JSON.parse(api.run_analyse(flexiLoaded.session, JSON.stringify(flexiLoaded.report.params), true));
const flexiCheck = flexiFull.checks.find((c: { id: string }) => c.id === "flexi");
console.log(`[${secs()} s] flexi: ${JSON.stringify(flexiLoaded.report.object.flexi)}; ${flexiCheck?.message ?? "no check"}`);

const problems: string[] = [];
if (flexiLoaded.report.object.flexi?.pieces !== 1 || !(flexiCheck?.value >= 0.3)
  || !String(flexiCheck?.message).includes("thickened")) problems.push("flexi link and joint");
if (!simp || simp.faces_before !== 20480 || !(simp.faces_after < 20480) || dense.report.object.parts[0].faces !== simp.faces_after) {
  problems.push("simplify at load");
}
if (!mirror?.ok) problems.push("mirror plane of a sphere");
if (!(wand.faces >= 1)) problems.push("wand tap");
if (stamp.stamp?.length !== 9 || !(stamp.faces > 0) || !(splitShown > 0)) problems.push("stamp with a soft edge");
if (!(shapeView.shape?.length >= 1) || !(atob(shapeView.shape[0]).length > 0)) problems.push("shape map view");
if (outlined.params.fill_area !== "shape" || outlined.status === undefined) problems.push("fill outline");
if (pieces.length !== 3) problems.push(`split by piece (${pieces.length} patches, expected 3)`);
if (!seamCut.startsWith("shell cut") || !seamCut.endsWith("watertight True, joined True")) {
  problems.push(`cut along a seam (${seamCut})`);
}
if (!Array.isArray(weakRep.points) || weakRep.points.some((w: { face: number; view_faces: number[] }) => w.face < 0 || !w.view_faces.length) ||
    !Array.isArray(reinf.reinforced)) {
  problems.push("weak points / reinforcement");
}
if (!stlEdges.endsWith(", 0 edges not on two")) problems.push(`coloured STL (${stlEdges})`);
if (!(wide.ball.floor_diameter > 21) || !(legTap.faces.length > 0 && legTap.share < 0.6) ||
    !(bentLeg.fit.max_scale > 0)) {
  problems.push("auto floor / reshape a leg");
}
if (!shaped || !(sitting.report.fit.conform?.bend > 0) ||
    !sitting.report.object.parts.some((p: { name: string }) => p.name === "flat base")) {   // + a pocket pad: 3
  problems.push("conform (bend + flat base)");
}
if (imported.length !== 1 || imported[0].name !== "eSUN PETG Basic") problems.push("preset import");
const tcv = glbLoaded.report.toolchange;
console.log(`[${secs()} s] toolchange: ${JSON.stringify({ ...tcv, by_count: undefined })}`);
if (tcv?.nozzles !== 2 || tcv.filaments !== 2 || !Array.isArray(tcv.by_count)) problems.push("toolchange estimate");
if (glbObj.parts.length !== 1 || glbObj.colours.join() !== "#1414C8,#C81414" || glbObj.parts[0].painted < 12) {
  problems.push("GLB colours");
}
if (ballObj.colours.length !== 2 || !(ballObj.parts[0].painted > 0) || ballObj.texture_colours?.auto !== 2) {
  problems.push("GLB texture colours");
}
if (Math.abs(glbLoaded.report.fit.scale - rep.fit.scale) > 0.01) problems.push("GLB scale differs from the STL's");
if (!(rep.fit.scale > 0)) problems.push("figure does not fit");
if (side.faces !== 2) problems.push(`region pick: expected 2 faces (one box side), got ${side.faces}`);
if (leg.faces !== 12) problems.push(`piece pick: expected 12 faces (the leg box), got ${leg.faces}`);
if (!rep3.object.parts.some((x: { painted: number }) => x.painted >= 12)) problems.push("paint was not applied");
if (JSON.parse(paintedJson).status === undefined) problems.push("painted export failed");
if (rep.pockets.length !== 2) problems.push(`expected 2 pockets, got ${rep.pockets.length}`);
if (rep2.ball.inner_diameter.toFixed(1) !== "50.0") problems.push(`diameter ${rep2.ball.inner_diameter}`);
if (String.fromCharCode(...bytes.slice(0, 4)) !== "glTF") problems.push("preview is not a GLB");
if (!files.some(([n]) => n.endsWith(".3mf"))) problems.push("no 3MF exported");
if (!rep.checks.some((c: { id: string }) => c.id.startsWith("cut:"))) problems.push("pockets were not cut");
if (res.status === undefined) problems.push("export result missing status");
if (haveBall && !files.some(([n]) => n.startsWith("shell_floor"))) problems.push(`no shell exported: ${res.note}`);
if (problems.length) {
  console.error(`FAILED: ${problems.join("; ")}`);
  process.exit(1);
}
console.log(`engine smoke test passed in ${secs()} s`);
