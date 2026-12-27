/** pokefit web UI: wires the panel controls, the 3D view and the underside editor to the API. */
import * as api from "./api";
import { makeCollapsible, sectionToggle } from "./collapse";
import { Reshape } from "./reshape";
import { carriedOver, modelChanges } from "./changes";
import { WeakPanel } from "./weak";
import { PosePanel, normalTurn, type SliceAnchor } from "./printpose";
import { ColorizePanel } from "./colorize";
import { ColourSplit } from "./colorsplit";
import { textOn } from "./colour";
import { formatDuration, pct } from "./geometry";
import { handoffFile, trustedOrigin, urlFileName } from "./handoff";
import { applicableParams, decodeFit, hashToken, sharedParams, shareUrl } from "./share";
import { Projects, browserBackend, savedAgo, sizeText, type ProjectMeta } from "./projects";
import { PrinterCard } from "./printer";
import { ReferencePanel } from "./reference";
import { Viewer } from "./scene";
import {
  budgetCount, budgetShare, countBudget, LEVELS, levelName, shareToSlider, SLIDER_MAX, sliderBudget,
} from "./simplify";
import { closeSlotPicker, slotPicker, type SlotChoice } from "./slotpicker";
import { SliceGate } from "./slicegate";
import { initHistory } from "./history";
import { openPrintConfirm, planNamesSlicedNozzles, remapFilamentMap, type ConfirmSource } from "./printconfirm";
import { bindPrintSettings, poseText, showPrintSettings } from "./printsettings";
import { renderProjectSync } from "./projectsync";
import { engineWaitText, isLoopback, normaliseUrl, startCommand } from "./beambam";
import type {
  AmsSlot, Check, Config, FillArea, Params, PrintPlan, RegionView, Report, SliceResult, SliceVariants, SteelRow,
  PrintPose, ToolchangeInfo,
} from "./types";
import { ALL_PIECES } from "./types";
import { browserStore, clearPrefs, readPrefs, REMEMBERED_KEYS, writePrefs } from "./prefs";
import { UndersideEditor } from "./underside";

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => {
  const e = document.getElementById(id);
  if (!e) throw new Error(`#${id} missing`);
  return e as T;
};

interface State {
  config: Config | null;
  session: string | null;
  params: Params;
  report: Report | null;
  focus: Check | null;
  seq: number;
}

/** The engine's defaults (`pipeline.Params`); the steel becomes the config's default once it is known. */
let defaults: Params = {
  ball_scale: 0.6, ball_diameter: null, steel: "D20", floor_diameter: null, simplify_auto: true, clearance: 1, figure_scale: null, figure_height: null,
  rotate_x: 0, rotate_y: 0, rotate_z: 0, magnets: 2,
  pockets: null, pocket_diameter: 4.18, pocket_depth: 2.2, pocket_wall: 0.8, pocket_ceiling: 0.6,
  pocket_grip: 1.2, pocket_max_seat: 2.0, pocket_seat: "steel", object_id: null, slot: null, settings_source: "reference",
  process: null, bend: 0, flat_base: null, flat_depth: 0, flat_fill: 0, fill_circle: null, fill_area: "steel", fill_shape: null, paint_depth: null, core_filament: null,
  filament_map: null, colours: null, paint: null, colour_map: null, texture_colours: null, texture_details: 0, strengthen: 0,
  simplify: null, despeckle: 0.5, strengthen_at: null, reinforce: true, flexi_gap: 0.3, flexi_wall: 1.0,
  supports: "auto", layer_height: null, wall_loops: 3, infill: 15, brim: "no_brim", bed_type: null, nozzles: null,
};
/** Settings the user changed are remembered in this browser and are the next figure's defaults (prefs.ts). */
const prefStore = browserStore();
const remembered = readPrefs(prefStore);

const state: State = {
  config: null,
  session: null,
  params: { ...defaults, ...remembered },
  report: null,
  focus: null,
  seq: 0,
};

const viewer = new Viewer($("viewport"));
const underside = new UndersideEditor($("underside"), (pockets) => {
  state.params.pockets = pockets;
  void runAnalyse();
}, (c) => {
  // The fill circle is kept at scale 1 (it moves with the figure when its size changes).
  const s = state.report?.fit.scale;
  const fc = state.params.fill_circle;
  if (!fc || !s) return;
  state.params.fill_circle = { ...fc, x: +(c.x / s).toFixed(4), y: +(c.y / s).toFixed(4) };
  state.params.pockets = null;
  void runAnalyse();
}, (pts) => {
  // A drawn fill outline, kept at scale 1 like the circle.
  const s = state.report?.fit.scale;
  if (!s) return;
  state.params.fill_shape = pts.map((p) => [+(p.x / s).toFixed(4), +(p.y / s).toFixed(4)]);
  state.params.fill_area = "shape";
  state.params.pockets = null;
  syncFillCircle();
  void runAnalyse();
});
/** Paint/colours changed since the last analysis (its import-file colour map is stale). */
let paintDirty = false;
let colourTimer = 0;
const colorize = new ColorizePanel({
  params: () => state.params,
  report: () => state.report,
  // Paint changes colours only: the figure keeps its place (a reloaded one is placed again at once).
  refresh: async (regions) => {
    if (await refreshFigure(regions) && state.report) viewer.update(state.report, state.focus);
  },
  pick: (hit, mode, angle, radius, stroke, mirror, stampAxes) =>
    api.pick(state.session ?? "", state.params, { point: hit.point, normal: hit.normal, mode, angle, radius,
      ...(stroke?.length ? { stroke } : {}), ...(mirror ? { mirror } : {}),
      ...(stampAxes ? { stamp_axes: stampAxes } : {}) }),
  prepare: (mode, angle, mirror) => api.preparePaint(state.session ?? "", state.params, { mode, angle, mirror }),
  pieces: (filament) => api.colourPieces(state.session ?? "", state.params, filament),
  setPicking: (fn) => {
    if (fn) {
      reshape.stop();
      pose.released();                          // "Lay a face down" loses the taps
    }
    viewer.setPickHandler(fn);
  },
  setStroking: (fn) => viewer.setStrokeHandler(fn),
  setStamping: (fn) => viewer.setStampHandler(fn),
  setViewInset: (px) => viewer.setBottomInset(px),
  focusFigure: (on) => {
    if (on) {
      viewer.enterFocus("paint", false);
      painting = true;
      // The dock sizes the view's free area as it appears: frame the figure once that is known.
      requestAnimationFrame(() => requestAnimationFrame(() => { if (painting) viewer.focusFigure(); }));
    } else {
      painting = false;
      viewer.leaveFocus("paint");
    }
  },
  changed: () => { paintDirty = true; },
  settled: () => { if (paintDirty) void runAnalyse(); },
  // A colour edit only re-runs the colour part of the analysis (shape work is cached): quick enough to do at once,
  // so "Prints from" and the swatches' slot dots follow the new colour. Debounced for quick successive edits.
  coloursChanged: () => {
    window.clearTimeout(colourTimer);
    colourTimer = window.setTimeout(() => void runAnalyse(), 300);
  },
  toast: (msg) => toast(msg),
  slotOf: (n) => slotOf(n),
});

/** "Colours from a picture" (Colours card): official art or any picture; tap it to set a filament's colour. */
const reference = new ReferencePanel({
  palette: () => colorize.palette(),
  selected: () => colorize.selected(),
  setColours: (cols) => colorize.setColours(cols),
  names: () => [$("fileName").textContent ?? "", state.report?.object.name ?? ""],
  toast: (msg) => toast(msg),
});
colorize.onRender = () => reference.render();

/** The paint dock frames the figure (scene `enterFocus("paint")`); false once it has let go. */
let painting = false;

/** "Reshape a part": limbs resized or bent (Figure card). */
const reshape = new Reshape({
  params: () => state.params,
  limb: (req, angle) => api.limb(state.session ?? "", state.params,
    "hit" in req ? { point: req.hit.point, normal: req.hit.normal, angle } : { ...req, angle }),
  setPicking: (fn) => {
    if (fn) pose.released();
    viewer.setPickHandler(fn);
  },
  highlight: (part, faces) => viewer.highlightFaces(part, faces),
  stopOthers: () => colorize.stopPainting(),
  apply: () => void runAnalyse(),
  toast: (msg) => toast(msg),
});

/** "Weak points" (Figure card): thin parts graded, each thickened on its own; "print weak parts solid". */
// "Print as pieces by colour": the pieces open as a new file through the normal open path.
const colourSplit = new ColourSplit({
  session: () => state.session,
  params: () => state.params,
  groups: () => api.splitGroups(state.session ?? "", state.params),
  split: (groups) => api.splitByColour(state.session ?? "", state.params, groups),
  open: (file) => load((p) => api.loadFile(file, p), file.name),
  busy: (on, text) => busy(on, text),
  toast: (msg) => toast(msg),
});

const weak = new WeakPanel({
  params: () => state.params,
  grade: () => api.weakPoints(state.session ?? "", state.params),
  highlight: (part, faces) => viewer.highlightFaces(part, faces),
  apply: () => void runAnalyse(),
  busy: (on, text) => busy(on, text),
  toast: (msg) => toast(msg),
});

/** "Lies on the bed" (Print card): the print's pose with its predicted time, Fastest…, and ways to cut the time. */
const pose = new PosePanel({
  params: () => state.params,
  ready: () => state.session !== null && state.report !== null && state.report.fit.scale > 0,
  estimate: (turn, quick, sliced) => api.poseEstimate(state.session ?? "", state.params, turn, quick, sliced),
  searchStart: () => api.poseSearchStart(state.session ?? "", state.params),
  searchStep: (id) => api.poseSearchStep(state.session ?? "", id),
  savings: (turn) => api.poseSavings(state.session ?? "", state.params, turn),
  sliced: () => (sliceAnchor && sliceAnchor.key === poseSliceKey() ? sliceAnchor : null),
  face: async (hit) => (state.session ? api.poseFace(state.session, state.params, hit.point, hit.normal) : null),
  // Bambu's default support threshold (the engine reads the project's own; the tint is a guide).
  showPose: (turn, supportAngle, plate) => viewer.setPrintPose(turn, supportAngle ?? 30, plate ?? []),
  setPicking: (fn) => {
    if (fn) {
      colorize.stopPainting();
      reshape.stop();
    }
    viewer.setPickHandler(fn);
  },
  changed: () => {
    sliceStale("How it lies on the bed changed: Slice again to print it that way.");
    showPrintSettings(state.params, state.config);
    if (state.session) void runAnalyse();
  },
  mergeColour: (k, j) => colorize.mergeColour(k, j),
  useSpools: (slots) => useSpoolsFor(state.params, slots),
  toast: (msg) => toast(msg),
});

/** The prefs a figure opened with (prefs.ts): what "Changes to your model" calls carried over from the last figure. */
let carried: Partial<Params> = { ...remembered };
/** The open figure's public address (`?url=`, or typed in the Export card): what a share link names. Null for a
 * dropped or picked file. */
let modelUrl: string | null = null;
/** Saved projects in this browser (projects.ts); null where IndexedDB is unavailable. */
const projectBackend = browserBackend();
const projects = projectBackend ? new Projects(projectBackend) : null;
/** A storage failure is said once per page, not on every autosave. */
let projectError = false;

// ------------------------------------------------------------------ helpers

function toast(msg: string): void {
  console.warn("[pokefit]", msg);
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  window.clearTimeout((t as HTMLElement & { _h?: number })._h);
  (t as HTMLElement & { _h?: number })._h = window.setTimeout(() => (t.hidden = true), 6000);
}

function busy(on: boolean, text = "Analysing…"): void {
  $("busy").hidden = !on;
  $("busyText").textContent = text;
}

function h<K extends keyof HTMLElementTagNameMap>(tag: K, props: Partial<HTMLElementTagNameMap[K]> & { cls?: string } = {},
  ...kids: (Node | string)[]): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  const { cls, ...rest } = props;
  if (cls) e.className = cls;
  Object.assign(e, rest);
  e.append(...kids);
  return e;
}

/**
 * Export card "Copy share link": the open fit as a link (share.ts) to the model at the typed public URL. The model
 * must be the same file as the one open (paint names its triangles), so a URL other than the one it came from is
 * the user's word for that.
 */
async function copyShareLink(): Promise<void> {
  const out = $("shareOut");
  const say = (cls: string, text: string): void => void out.replaceChildren(h("p", { cls }, text));
  if (!state.session) return say("err", "Open a figure first.");
  const typed = $<HTMLInputElement>("shareModelUrl").value.trim();
  if (!typed || !urlFileName(typed)) {
    return say("err", "Give a public link to the model file: https://…, ending in .3mf, .stl, .obj, .glb or .gltf.");
  }
  const link = shareUrl(location.origin + location.pathname, { url: typed, params: sharedParams(state.params, defaults) });
  const field = h("input", { type: "url", readOnly: true, value: link, cls: "share-link" });
  field.setAttribute("aria-label", "Share link");
  field.addEventListener("focus", () => field.select());
  const tail = ` ${link.length.toLocaleString()} characters.` +
    (typed !== modelUrl ? " It opens the file at that link: it must be the same file as the one open here." : "");
  const note = h("p", { cls: "muted" }, "Select the link and copy it." + tail);
  // The link shows at once; copying comes after. Chrome holds a clipboard write while the page lacks focus, and it
  // can be refused (no permission, an http page): then the field is copied by hand.
  out.replaceChildren(field, note);
  const copied = await Promise.race([
    navigator.clipboard?.writeText(link).then(() => true, () => false) ?? Promise.resolve(false),
    new Promise<boolean>((r) => window.setTimeout(() => r(false), 3000)),
  ]);
  if (copied) note.textContent = "Copied." + tail;
}

// ------------------------------------------------------------------ saved projects

/** The open figure's settings as a project keeps them (the same subset a share link carries). */
function projectParams(): Partial<Params> {
  return sharedParams(state.params, defaults);
}

/** Say a storage failure once (quota full, site data blocked); saving then stops quietly. */
function projectFailed(e: unknown): void {
  if (projectError) return;
  projectError = true;
  toast(`This browser would not save the figure for Recent: ${(e as Error).message}`);
}

/** Save the open figure's fit if it changed (every few seconds, and when the page is hidden). */
async function saveProject(): Promise<void> {
  if (!projects?.current || !state.session || projectError) return;
  try {
    if (await projects.save(projectParams())) void renderRecent();
  } catch (e) {
    projectFailed(e);
  }
}

/** Reopen a saved project: its file through `load()` with its settings on top, as a share link does. */
async function openProject(id: string): Promise<void> {
  if (!projects) return;
  showRecent(false);
  const got = await projects.get(id).catch(() => null);
  if (!got) {
    toast("That saved figure is gone (deleted, or this browser cleared its site data).");
    void renderRecent();
    return;
  }
  const { meta, file } = got;
  await load((p) => api.loadFile(file, p), meta.name,
    { url: meta.url, shared: applicableParams(meta.params, defaults), file, project: meta.id });
}

/** The row whose Delete was pressed once (a second press within `DELETE_ARMED_MS` deletes). */
let deleteArmed: { id: string; timer: number } | null = null;
const DELETE_ARMED_MS = 6000;

/** One row of the Recent list: open by tapping it; Delete asks again on the row before it deletes. */
function recentRow(meta: ProjectMeta): HTMLLIElement {
  const current = meta.id === projects?.current;
  const li = h("li", { cls: "recent-item" + (current ? " current" : "") });
  const paint = Array.isArray(meta.params.paint) ? meta.params.paint.length : 0;
  const bits = [savedAgo(meta.saved), sizeText(meta.bytes)];
  if (paint) bits.push(`${paint} paint step${paint > 1 ? "s" : ""}`);
  if (current) bits.unshift("open now");
  const open = h("button", { cls: "recent-open", type: "button", disabled: current,
    title: current ? "This figure is open" : `Open ${meta.name} as you left it` });
  open.append(h("span", { cls: "recent-name", textContent: meta.name }), h("span", { cls: "recent-meta", textContent: bits.join(" · ") }));
  open.addEventListener("click", () => void openProject(meta.id));
  const armed = deleteArmed?.id === meta.id;
  const del = h("button", { cls: "btn" + (armed ? " danger" : ""), type: "button", textContent: armed ? "Delete?" : "Delete",
    title: "Delete this saved figure" });
  del.setAttribute("aria-label", `Delete ${meta.name}`);
  del.addEventListener("click", () => {
    if (deleteArmed?.id !== meta.id) {
      // First press: ask on the row (no browser dialog). The armed row survives a re-render (an autosave).
      if (deleteArmed) window.clearTimeout(deleteArmed.timer);
      deleteArmed = { id: meta.id, timer: window.setTimeout(() => { deleteArmed = null; void renderRecent(); }, DELETE_ARMED_MS) };
      void renderRecent();
      return;
    }
    window.clearTimeout(deleteArmed.timer);
    deleteArmed = null;
    void projects?.remove(meta.id).then(() => renderRecent(), (e) => toast((e as Error).message));
  });
  li.append(open, del);
  return li;
}

/** Fill the Recent panel and the empty view's list; the header button shows once anything is saved. */
async function renderRecent(): Promise<void> {
  if (!projects) return;
  let list: ProjectMeta[];
  try {
    list = await projects.list();
  } catch (e) {
    projectFailed(e);
    return;
  }
  $("recentBtn").hidden = list.length === 0;
  $("recentList").replaceChildren(...list.map(recentRow));
  if (!list.length) showRecent(false);
  // The empty view lists the newest few (the current figure is never shown there: none is open).
  const drop = list.filter((m) => m.id !== projects.current).slice(0, 5);
  $("recentDrop").hidden = drop.length === 0;
  $("recentDropList").replaceChildren(...drop.map(recentRow));
}

/** Open or close the header's Recent panel. */
function showRecent(on: boolean): void {
  $("recentPanel").hidden = !on;
  $("recentBtn").setAttribute("aria-expanded", String(on));
  if (on) $("recentClose").focus();
}

/** After a figure opened: record it (or continue the saved project it came from). */
async function recordProject(file: File | undefined, url: string | null, reopened: string | null): Promise<void> {
  if (!projects || !file || projectError) return;
  try {
    const id = await projects.opened(file, projectParams(), { url, reopened });
    if (!id) toast("This file is too large to keep in Recent.");
  } catch (e) {
    projectFailed(e);
  }
  void renderRecent();
}

// ------------------------------------------------------------------ loading

async function init(): Promise<void> {
  api.onEngineStatus(engineStatus);
  try {
    state.config = await api.getConfig();
  } catch (e) {
    toast(`Engine not reachable: ${(e as Error).message}`);
    return;
  }
  const cfg = state.config;
  if (cfg.engine === "local") engineStatus("local");
  defaults = { ...defaults, steel: cfg.default_steel };
  if (!remembered.steel) state.params.steel = cfg.default_steel;
  state.params.slot = cfg.default_slot;
  const ballSel = $<HTMLSelectElement>("ballSelect");
  for (const s of cfg.ball_scales) {
    const d = 2 * cfg.ball_r_inner * s;
    ballSel.append(h("option", { value: String(s), textContent: `${Math.round(s * 100)} % · Ø ${d.toFixed(1)} mm` }));
  }
  ballSel.append(h("option", { value: "custom", textContent: "Inner diameter…" }));
  const ws = $<HTMLSelectElement>("steelSelect");
  for (const w of cfg.steels) ws.append(h("option", { value: w.key, textContent: w.label }));
  ws.append(h("option", { value: "custom", textContent: "Custom size…" }));
  if (!cfg.steels.some((w) => w.key === state.params.steel)) {
    const [od, id, t] = state.params.steel.split(",").map(Number);
    if (od > id && id >= 0 && t > 0) {
      ws.insertBefore(h("option", { value: state.params.steel, textContent: id > 0 ? `custom washer ${od} × ${id} × ${t} mm` : `custom disc ${od} × ${t} mm` }), ws.lastElementChild);
    } else state.params.steel = cfg.default_steel;     // a remembered steel this version no longer has
  }
  ws.value = state.params.steel;
  syncControls();
  renderSlots(cfg);
  renderPrinter(cfg);
  // The site, connected to beambam on an earlier visit: connect again (the browser already allowed it).
  $<HTMLInputElement>("beambamUrl").value = api.beambamLink().url;
  $<HTMLInputElement>("beambamToken").value = api.beambamLink().token ?? "";
  if (cfg.engine === "browser" && api.beambamLink().enabled) void linkBeambam(true, true);

  const query = new URLSearchParams(location.search);
  const path = query.get("path");
  if (path) await load((p) => api.loadPath(path, p), path.split(/[\\/]/).pop() ?? path);
  // A share link (share.ts): `#fit=` holds the fit's settings, the model is `?url=` (or named in the token).
  let shared: Partial<Params> = {};
  let url = query.get("url");
  const token = hashToken(location.hash);
  if (token) {
    try {
      const fit = decodeFit(token);
      shared = applicableParams(fit.params, defaults);
      url ??= fit.url;
      if (!url) toast("This share link names no model file, so there is nothing to open.");
    } catch (e) {
      toast((e as Error).message);
    }
  }
  // ?url=<model URL>: fetch it (the server must allow cross-origin reads).
  const urlName = url ? urlFileName(url) : null;
  if (url && urlName) {
    const from = url;
    let fetched: File | undefined;
    await load(async (p) => {
      let res: Response;
      try {
        res = await fetch(from);
      } catch {
        throw new Error(`Cannot fetch ${urlName}: its server does not allow other sites to read it (CORS), or it is offline.`);
      }
      if (!res.ok) throw new Error(`Cannot fetch ${urlName}: HTTP ${res.status}`);
      fetched = new File([await res.blob()], urlName);
      return api.loadFile(fetched, p);
      // `file` is read after the fetch above has run (load() records the project once the figure is open).
    }, urlName, { url: from, shared, get file() { return fetched; } });
  } else if (url) {
    toast("?url= must point to a .3mf, .stl, .obj, .glb or .gltf file.");
  }
  // Another app (craftmatic) that opened this tab can now send a model (handoff.ts).
  window.addEventListener("message", (e) => {
    if (!trustedOrigin(e.origin)) return;
    const file = handoffFile(e.data);
    if (file) void load((p) => api.loadFile(file, p), file.name, { file });
  });
  if (window.opener) {
    try {
      (window.opener as Window).postMessage({ type: "pokefit:ready" }, "*");
    } catch { /* the opener is gone or cross-origin restricted */ }
  }
}

/** Material and process pickers: the project's filament profiles, then imported presets. */
function renderSlots(cfg: Config): void {
  const ss = $<HTMLSelectElement>("slotSelect");
  const keep = state.params.slot;
  ss.replaceChildren();
  // One entry per distinct filament profile (the reference project lists AMS slots).
  const seen = new Set<string>();
  const own = h("optgroup", { label: "Your project" });
  const imported = h("optgroup", { label: "Imported presets" });
  for (const s of cfg.slots) {
    if (seen.has(s.name)) continue;
    seen.add(s.name);
    (s.imported ? imported : own).append(h("option", { value: s.slot, title: s.warning ?? "",
      textContent: s.warning ? `${s.name} ⚠ plate` : s.name }));
  }
  ss.append(own);
  if (imported.children.length) ss.append(imported);
  const valid = keep !== null && cfg.slots.some((s) => +s.slot === keep);
  if (!valid) state.params.slot = null;
  ss.value = String(valid ? keep : cfg.default_slot);

  const ps = $<HTMLSelectElement>("processSelect");
  // Values: "" = the default (the figure process when the config has one, else the project's own), "project" = the
  // project's own process next to a figure process, else an imported preset's name.
  const fig = !!cfg.figure_process;
  const procValue = (p: string, i: number): string => (i === 0 ? "" : fig && i === 1 ? "project" : p);
  ps.replaceChildren(...cfg.processes.map((p, i) => h("option", {
    value: procValue(p, i),
    textContent: i === 0 ? `${p} (${fig ? "figures" : "project"})` : fig && i === 1 ? `${p} (project)` : p,
  })));
  const values = cfg.processes.map(procValue);
  if (state.params.process && !values.includes(state.params.process)) state.params.process = null;
  ps.value = state.params.process ?? "";
  $("processRow").hidden = cfg.processes.length < 2;

  // One line per kind: how many were added, and why any were left out or are approximate.
  const notes = cfg.presets;
  const lines: string[] = [];
  for (const kind of ["filament", "process", "printer"] as const) {
    const of = notes.filter((n) => n.kind === kind);
    if (!of.length) continue;
    const skipped = of.filter((n) => n.status === "skipped");
    const approx = of.filter((n) => n.status === "approximate");
    let line = `${of.length - skipped.length} ${kind} preset${of.length - skipped.length === 1 ? "" : "s"} added`;
    if (approx.length) line += ` (${approx.length} approximate: Bambu Studio's base presets are not here, so unchanged settings come from your project's closest slot)`;
    if (skipped.length) line += `; skipped ${skipped.map((n) => `${n.name} — ${n.note}`).join("; ")}`;
    lines.push(line + ".");
  }
  const plate = cfg.slots.filter((s) => s.warning).map((s) => s.name);
  if (plate.length) lines.push(`⚠ ${plate.length} can't print on your project's plate (Bambu refuses to slice them): ` +
    `${plate.join(", ")}. Change the plate in Bambu Studio, or set that plate's temperature in the preset.`);
  $("presetInfo").textContent = lines.join(" ");
  $("presetInfo").hidden = !lines.length;
}

/** Print card: Bambu slicing needs the desktop slicer, so it only exists in the local version. */
function renderPrinter(cfg: Config): void {
  // The site slices and prints through a beambam daemon on the user's device once connected to it.
  const daemon = cfg.engine === "browser" && Boolean(cfg.beambam);
  $("printerInfo").textContent = daemon
    ? `Slices and prints through beambam at ${cfg.beambam}: its Bambu Studio slices with this figure's settings, ` +
      "and you confirm the spool of every filament before the print starts."
    : cfg.engine === "browser"
      ? "Print time and filament come from Bambu Studio itself, which does not run in a browser: connect to " +
        "beambam on this device (below) to slice and print, or install pokefit locally (see About). Everything " +
        "else runs here in your browser."
      : cfg.slicer
        ? `Sliced with your ${cfg.printer} / ${cfg.process} settings (from ${cfg.reference}).`
        : "Bambu Studio not found — slicing unavailable; geometry checks still run.";
  updateSliceBtn(cfg);
  // Slicing controls only where a slicer exists (the local version, or beambam for the site).
  // The material picker also sets the exported 3MF's filament settings, so it shows everywhere.
  $("sliceRow").hidden = cfg.engine === "browser" && !daemon;
  $("x10Row").hidden = daemon;               // beambam slices the one print file
  $("beambamRow").hidden = cfg.engine !== "browser";
  $("beambamBtn").textContent = daemon ? "Disconnect" : "Connect to beambam";
  $<HTMLInputElement>("beambamUrl").disabled = daemon;
  $<HTMLInputElement>("beambamToken").disabled = daemon;
  showLinkHelp();
  $("engineWhere").textContent = cfg.engine === "browser" ? "in your browser" : "local";
  // The bundled default project is a JSON profile: name it as such rather than by file name.
  $("refInfo").textContent = !cfg.reference ? "" : cfg.reference.endsWith(".json")
    ? "default slots — load your project to match its filaments" : `slots from ${cfg.reference}`;
  $("ballModelRow").hidden = cfg.engine !== "browser";
  $("photosRow").hidden = !cfg.photos;
  $("amsRow").hidden = !cfg.printer_link;
  $("printerCard").hidden = !cfg.printer_link;
  $("historyFold").hidden = api.engineMode() !== "local";
  $("amsClear").hidden = !cfg.ams.length;
  renderProjectSync($("projectSync"), cfg, { adopt: adoptPrinter, download: downloadProject,
    plate: () => state.params.bed_type ?? null });
  // Without a track switch each AMS unit is wired to one nozzle: show which (R / L) beside each spool.
  const side = (a: AmsSlot): string => (cfg.track_switch || a.extruder == null ? "" : a.extruder === 1 ? " (L)" : " (R)");
  $("amsInfo").textContent = cfg.ams.length
    ? `${cfg.ams.length} loaded: ${cfg.ams.map((a) => `${a.label} ${a.type}${side(a)}`).join(", ")}` +
      (cfg.track_switch ? ". Track switch: any spool can feed either nozzle." : "") : "";
}

/** Header chip: where the engine runs and, in the browser, its start-up progress. */
function engineStatus(text: string): void {
  const chip = $("engineChip");
  chip.hidden = false;
  /** Long label for wide screens, short one for phones (CSS picks). */
  const label = (long: string, short: string): void =>
    chip.replaceChildren(h("span", { cls: "long", textContent: long }), h("span", { cls: "short", textContent: short }));
  if (text === "local") {
    chip.className = "engine-chip ready";
    label("local engine · Bambu slicing", "local");
    return;
  }
  const failed = text.startsWith("failed");
  chip.className = `engine-chip ${text === "ready" ? "ready" : failed ? "failed" : "loading"}`;
  if (text === "ready") label("runs in your browser", "ready");
  else if (failed) label("engine failed to start", "failed");
  else label("starting engine…", "starting…");
  chip.title = text === "ready" ? "Your files never leave this device." : text;
  if (!$("busy").hidden && text !== "ready" && !failed) $("busyText").textContent = text;
  if (failed) toast(`The engine could not start (${text.slice(8)}). Reload to retry.`);
}

/**
 * Open a file: `fn` gets the settings a new figure starts from (the remembered ones, per-file fields reset), so
 * the engine simplifies and analyses it with them in one go.
 */
async function load(fn: (params: Params) => Promise<import("./types").LoadResponse>, name: string,
  opts: { url?: string | null; shared?: Partial<Params>; file?: File; project?: string | null } = {}): Promise<void> {
  busy(true, `Loading ${name}…`);
  // The project being saved is the open figure's: none while another loads (a failed load leaves none open to save).
  await saveProject();
  if (projects) projects.current = null;
  const shared = opts.shared ?? {};
  // A reopened export's own base settings were the last figure's, not the user's: start from the user's again.
  const user: Params = { ...state.params, ...madeBefore };
  const fresh: Params = { ...user, figure_scale: null, pockets: null, rotate_x: 0, rotate_y: 0, rotate_z: 0,
    object_id: null, join: null, join_apart: false, print_piece: ALL_PIECES, one_plate: "by object", copies: 1, print_turn: null, filament_map: null, colours: null, paint: null, colour_map: null, texture_colours: null,
    texture_details: 0, limbs: null, strengthen: 0, strengthen_at: null, nozzles: null,
    // A circle or outline belongs to the last figure; filling everywhere is a preference.
    fill_circle: null, fill_shape: null, fill_area: state.params.fill_area === "all" ? "all" : "steel",
    // A share link's fit applies from the first call: its paint names the triangles of the file as opened with its
    // Simplify and figure (share.ts).
    ...shared };
  try {
    const res = await fn(fresh);
    modelUrl = opts.url ?? null;
    $<HTMLInputElement>("shareModelUrl").value = modelUrl ?? "";
    $("shareOut").replaceChildren();
    state.session = res.session;
    colorize.reset();
    state.params.limbs = null;
    reshape.reset();
    state.params = fresh;
    carried = readPrefs(prefStore);
    weak.reset();
    pose.reset();
    colourSplit.reset();
    syncControls();
    $("fileName").textContent = res.file;
    reference.figureOpened();
    $("drop").classList.add("hidden");
    $("paintViewBtn").hidden = false;
    $("bedViewBtn").hidden = false;
    $("sliceOut").replaceChildren();
    $("exportOut").replaceChildren();
    $("steelTable").replaceChildren();
    // Initial analysis used server defaults; re-run if the UI's settings differ.
    // The first analysis used the engine's defaults: run again with the user's settings (remembered or set
    // before the file was opened) where any differ.
    const r = res.report;
    // A dense figure the engine simplified as it opened (`simplify_auto`): keep that setting for this file (asking
    // for none would load every triangle again), but never remember it for the next figure.
    if (state.params.simplify === null && r.params.simplify !== null) {
      state.params.simplify = r.params.simplify;
      autoSimplified = r.params.simplify;
      showSimplify(r.params.simplify);
      toast(`This figure has ${r.object.file_faces.toLocaleString()} triangles: opened simplified to ` +
        `${Number(r.params.simplify).toLocaleString()}. Simplify → Off keeps every triangle.`);
    } else autoSimplified = null;
    madeBefore = {};
    // A share link's settings win over what a reopened export recorded.
    const sharedKeys = Object.keys(shared);
    const madeWith = r.object.made_with
      ? Object.fromEntries(Object.entries(r.object.made_with).filter(([k]) => !sharedKeys.includes(k))) as Partial<Params>
      : r.object.made_with;
    let made = applyMadeWith(madeWith);
    if (sharedKeys.length) {
      // Like a reopened export's settings, a link's are this figure's, never remembered as the user's own
      // (`remember` puts the user's values back unless they changed these since).
      const p = state.params as unknown as Record<string, unknown>;
      const u = user as unknown as Record<string, unknown>;
      for (const k of sharedKeys) {
        if (JSON.stringify(u[k]) === JSON.stringify(p[k])) continue;
        (madeBefore as Record<string, unknown>)[k] = u[k];
        madeValues[k] = p[k];
      }
      made = true;
    }
    // An earlier export's pockets: the engine put the magnets back there as it opened the file
    // (pokefit/pipeline.py `reopened`), so its analysis is the one to show, not a reason for another. A share link's
    // own pockets come first.
    const old = sharedKeys.includes("pockets") ? [] : r.object.old_pockets ?? [];
    const placed = old.length > 0 && r.params.pockets !== null;
    if (placed) {
      state.params.magnets = r.params.magnets;
      state.params.pockets = r.params.pockets;
      state.params.pocket_diameter = r.params.pocket_diameter;
      syncControls();
    }
    // The engine opens an earlier export with its recorded settings and old pockets (pipeline `reopened`): a share
    // link's own values go back on top, and the figure is analysed again where that changed anything.
    if (sharedKeys.length) {
      Object.assign(state.params, shared);
      syncControls();
    }
    const got = r.params as unknown as Record<string, unknown>;
    const want = state.params as unknown as Record<string, unknown>;
    const differs = REMEMBERED_KEYS.some((k) => r.params[k] !== state.params[k]) ||
      sharedKeys.some((k) => JSON.stringify(got[k]) !== JSON.stringify(want[k]));
    shownGeometry = geometryKey();
    await showFigure(res.session, null, false);
    if (differs) await runAnalyse(!made);
    else {
      const seq = ++state.seq;
      show(r);
      await completeChecks(r, seq);
    }
    if (placed) oldPocketsToast(old.length);
    else if (old.length) await placeOldPockets(old);
    carriedToast();
    viewer.view("iso");
    await recordProject(opts.file, modelUrl, opts.project ?? null);
  } catch (e) {
    toast((e as Error).message);
  } finally {
    busy(false);
  }
}

// ------------------------------------------------------------------ analysis

/**
 * Show the 3D preview for the current object/orientation/paint; `regions` colours it by colorize
 * region instead of by filament. Returns true when the figure was reloaded (it then stays hidden
 * until `viewer.update` places it again).
 */
async function refreshFigure(regions: RegionView | null = null): Promise<boolean> {
  if (!state.session) return false;
  shownGeometry = geometryKey();
  try {
    return await showFigure(state.session, regions, true);
  } catch (e) {
    toast((e as Error).message);
    return false;
  }
}

/**
 * The preview's face colours first (small); the glTF only when its geometry differs from the one
 * shown. A paint or palette edit then recolours the view in place, without re-sending, parsing and
 * re-lighting a mesh of hundreds of thousands of triangles. Returns true when the glTF was reloaded.
 */
async function showFigure(session: string, regions: RegionView | null, overlay: boolean): Promise<boolean> {
  const faces = await api.previewFaces(session, state.params, regions);
  let reloaded = false;
  if (faces.signature !== viewer.figureSignature) {
    if (overlay) busy(true, "Preparing the preview…");
    try {
      await viewer.setFigure(await api.previewSource(session, state.params, regions), faces.signature);
      reloaded = true;
    } finally {
      if (overlay) busy(false);
    }
  }
  viewer.setFaceColours(faces);
  if (faces.import_map && state.report) {
    // A paint step or colour edit: "Prints from" and the swatches' slot dots follow at once.
    state.report.import_map = faces.import_map;
    renderImportMap(state.report);
    colorize.render();
  }
  return reloaded;
}

/** What the figure's shape depends on: orientation and the conform step (designed for this ball, clearance,
 * steel and floor). */
function geometryKey(): string {
  const p = state.params;
  return JSON.stringify([state.session, p.object_id, JSON.stringify(p.join ?? null), p.rotate_x, p.rotate_y, p.rotate_z, p.bend, p.flat_base,
    p.steel, p.floor_diameter, JSON.stringify(p.limbs ?? null), p.flat_depth, p.flat_fill, p.fill_area, p.fill_circle, p.fill_shape, p.ball_scale, p.ball_diameter,
    p.clearance, p.strengthen, JSON.stringify(p.strengthen_at ?? null),
    p.strengthen || p.strengthen_at?.length ? p.figure_height : null, p.simplify]);
}
let shownGeometry = "";

/** Remember the settings the user changed (the next figure, or the next visit, starts from them). */
function remember(): void {
  // A Simplify the engine chose for a dense file is that file's, not a preference.
  let p = autoSimplified !== null && state.params.simplify === autoSimplified ? { ...state.params, simplify: null } : state.params;
  // Nor are a reopened export's base settings (`applyMadeWith`), unless changed since.
  const kept = Object.fromEntries(Object.entries(madeBefore).filter(([k]) => state.params[k as keyof Params] === madeValues[k]));
  if (Object.keys(kept).length) p = { ...p, ...kept };
  writePrefs(prefStore, p, defaults);
}
/** The user's own values of the settings a reopened export replaced (`applyMadeWith`), and the export's values. */
let madeBefore: Partial<Params> = {};
let madeValues: Record<string, unknown> = {};

/**
 * A pokefit export records the base settings it was made with (press, gap fill, pads: pokefit/pipeline.py `made_with`);
 * its mesh already has that base, so it opens with them rather than the app's defaults, which would press and fill a
 * figure exported without them. Not remembered for the next figure. True when any setting changed.
 */
function applyMadeWith(made: Partial<Params> | null | undefined): boolean {
  madeValues = {};
  if (!made) return false;
  const p = state.params as unknown as Record<string, unknown>;
  const before: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(made)) {
    if (!(k in p) || p[k] === v) continue;
    before[k] = p[k];
    p[k] = v;
    madeValues[k] = v;
  }
  madeBefore = before as Partial<Params>;
  if (!Object.keys(before).length) return false;
  syncControls();
  return true;
}
/** The Simplify budget the engine chose when the current figure opened (null: none). */
let autoSimplified: number | null = null;

/** Show `state.params` in the controls that the report does not set (before a file, or after a reset). */
function syncControls(): void {
  const p = state.params;
  const preset = !p.ball_diameter && (state.config?.ball_scales.includes(p.ball_scale) ?? false);
  $<HTMLSelectElement>("ballSelect").value = preset ? String(p.ball_scale) : "custom";
  $("ballCustomRow").hidden = preset;
  if (!preset && p.ball_diameter) $<HTMLInputElement>("ballCustom").value = p.ball_diameter.toFixed(1);
  $<HTMLSelectElement>("steelSelect").value = p.steel;
  $<HTMLInputElement>("floorD").value = p.floor_diameter === null ? "" : String(p.floor_diameter);
  $<HTMLInputElement>("clearanceInput").value = String(p.clearance);
  $<HTMLInputElement>("heightInput").value = p.figure_height ? String(p.figure_height) : "";
  $<HTMLSelectElement>("bendSelect").value = p.bend === null ? "auto" : String(p.bend);
  $<HTMLInputElement>("flatD").value = p.flat_base === null ? "" : String(p.flat_base);
  $<HTMLInputElement>("flatDepth").value = String(p.flat_depth);
  $<HTMLInputElement>("flatFill").value = String(p.flat_fill);
  $<HTMLSelectElement>("paintDepth").value = p.paint_depth === null ? "" : String(p.paint_depth);
  syncCore();
  $<HTMLSelectElement>("strengthenSelect").value = String(p.strengthen);
  showSimplify(p.simplify);
  $<HTMLInputElement>("simplifyAuto").checked = p.simplify_auto;
  $<HTMLSelectElement>("despeckleSelect").value = String(p.despeckle);
  document.querySelectorAll<HTMLButtonElement>("#magnetCount button").forEach((b) =>
    b.setAttribute("aria-checked", String(+(b.dataset.n ?? -1) === p.magnets)));
  document.querySelectorAll<HTMLButtonElement>("#seatMode button").forEach((b) =>
    b.setAttribute("aria-checked", String(b.dataset.seat === p.pocket_seat)));
  for (const [id, key] of POCKET_INPUTS) $<HTMLInputElement>(id).value = String(p[key]);
  syncFillCircle();
  weak.sync();
  showPrintSettings(p, state.config);
}

const ORIGIN_TEXT: Record<string, string> = {
  remembered: "from your last figure", default: "pokefit's default", "this figure": "set for this figure",
  file: "as the file opened",
};

/**
 * "Changes to your model" (changes.ts): each setting reshaping the figure now, where it came from, and an Undo; the
 * controls that set them are marked.
 */
function renderChanges(rep: Report | null): void {
  const changes = modelChanges(state.params, rep, defaults, carried);
  document.querySelectorAll(".changed-control").forEach((el) => el.classList.remove("changed-control"));
  const rows = changes.map((c) => {
    const row = h("div", { cls: "change-row" });
    const what = h("span", { cls: "what" });
    what.append(h("b", { textContent: c.label }), ` · ${c.detail}`);
    const origin = h("span", { cls: `origin ${c.origin === "remembered" ? "remembered" : ""}`, textContent: ORIGIN_TEXT[c.origin] });
    const undo = h("button", { cls: "btn small", textContent: "Undo", title: "Leave the model as it is here" });
    undo.addEventListener("click", () => {
      Object.assign(state.params, c.undo);
      if ("limbs" in c.undo) reshape.reset();
      syncControls();
      void runAnalyse();
    });
    row.append(what, origin, undo);
    const control = document.getElementById(c.control);
    (control?.closest("label") ?? control)?.classList.add("changed-control");
    return row;
  });
  $("changesList").replaceChildren(...rows);
  $("changesBox").hidden = !rows.length;
}

/** As a file opens: say which settings carried over from the last figure are reshaping this one (Undo is listed). */
function carriedToast(): void {
  const c = carriedOver(modelChanges(state.params, state.report, defaults, carried));
  if (!c.length) return;
  const msg = `Carried over from your last figure: ${c.map((x) => x.label.toLowerCase()).join(", ")}. ` +
    "Undo it under Figure → Changes to your model.";
  // Another message from the same load (old pockets put back) stays: this one is added to it.
  const t = $("toast");
  toast(t.hidden ? msg : `${t.textContent} ${msg}`);
}

/** The "Fill where" controls from `state.params` (the circle's Ø shown at the print size). */
function syncFillCircle(): void {
  const p = state.params;
  const drawing = underside.drawing;
  $<HTMLSelectElement>("fillWhere").value = drawing ? "shape" : p.fill_area;
  const fc = p.fill_area === "circle" ? p.fill_circle : null;
  $("fillCircleRow").hidden = !fc;
  $("fillShapeRow").hidden = !(drawing || p.fill_area === "shape");
  const draw = $("fillDraw");
  draw.setAttribute("aria-pressed", String(drawing));
  draw.textContent = drawing ? "Drag round the area below…" : p.fill_shape ? "Draw it again" : "Draw the outline";
  const s = state.report?.fit.scale;
  if (fc && s) $<HTMLInputElement>("fillCircleD").value = (fc.d * s).toFixed(1);
}

/** Start (or stop) drawing the gap fill's outline in the underside view, which is shown and scrolled to. */
function drawFillShape(on: boolean): void {
  underside.setDrawing(on);
  const u = $("underside");
  if (on) {
    u.hidden = false;
    u.scrollIntoView({ block: "center", behavior: "smooth" });
    toast("Drag round the area to fill in the underside view; let go to close the outline.");
  }
  syncFillCircle();
}

/** Triangles in the open file (the Simplify levels are shares of it); null before a file is open. */
let fileFaces: number | null = null;

/** Show a simplify budget (`Params.simplify`) on its control: level, slider, triangle count. `dragging`: the
 *  slider is moving, so it keeps its own position. */
function showSimplify(budget: number | null, dragging = false): void {
  const share = budgetShare(budget, fileFaces);
  if (!dragging) $<HTMLInputElement>("simplifySlider").value = String(shareToSlider(share));
  const level = levelName(budget);
  document.querySelectorAll<HTMLButtonElement>("#simplifyLevel button").forEach((b) =>
    b.setAttribute("aria-checked", String(b.dataset.level === level)));
  const count = budgetCount(budget, fileFaces);
  $<HTMLInputElement>("simplifyCount").value = count === null ? "" : String(count);
  $("simplifyOf").textContent = fileFaces
    ? `of ${fileFaces.toLocaleString()} (${share >= 1 ? "all" : `${Math.max(1, Math.round(share * 100))} %`})`
    : budget && budget < 1 ? `triangles (${Math.round(budget * 100)} % of the file's)` : "triangles";
}

/** Use another simplify budget: the engine loads the file again with fewer triangles. Paint steps name triangles,
 *  so they go; a glTF's colours are sampled again on the new triangles, so its palette follows the file again. */
function setSimplify(budget: number | null): void {
  const p = state.params;
  showSimplify(budget);
  if (budget === p.simplify) return;
  p.simplify = budget;
  if (p.paint?.length || p.limbs?.length) toast("Paint steps and reshaped parts cleared: they belong to the old triangles.");
  colorize.dropPaint();
  p.limbs = null;
  reshape.reset();
  if (state.report?.object.texture_colours) p.colours = null;
  p.figure_scale = null;
  p.pockets = null;
  void runAnalyse();
}

/**
 * A figure exported by pokefit before: its pockets were filled as it loaded (pokefit/oldpockets.py); the magnets go
 * back where they were, as pockets placed by hand (drag, remove or Auto place them in the Magnets card). Not
 * remembered as the next figure's settings.
 */
async function placeOldPockets(old: { x: number; y: number; diameter: number }[]): Promise<void> {
  const p = state.params;
  const scale = state.report?.fit.scale || 1;
  const kept = old.slice(0, 3);
  p.magnets = kept.length;
  p.pockets = kept.map((q) => ({ x: +(q.x * scale).toFixed(3), y: +(q.y * scale).toFixed(3) }));
  // Positions follow the figure's size; the diameter is the magnet's own (the old export's print mm).
  const d = kept[0].diameter;
  if (Math.abs(d - p.pocket_diameter) > 0.05) p.pocket_diameter = +d.toFixed(2);
  syncControls();
  await runAnalyse(false);
  oldPocketsToast(old.length);
}

/** Tell the user an earlier export's magnets were put back where they were. */
function oldPocketsToast(n: number): void {
  toast(`This file has ${n} magnet pocket${n > 1 ? "s" : ""} from an earlier export: filled in, and the ` +
    `magnets placed there again${n > 3 ? " (the first 3)" : ""}. Move or remove them in the Magnets card.`);
}

/** Analyse with the current settings; `rememberIt` = save them as the next figure's defaults (prefs.ts). */
async function runAnalyse(rememberIt = true): Promise<void> {
  if (rememberIt) remember();
  if (!state.session) return;
  if (geometryKey() !== shownGeometry) {
    // The new shape is built before its preview answers (thickening a 300k figure: ~1 min in the browser engine):
    // say so at once, or the setting looks as if it did nothing.
    busy(true, state.params.strengthen || state.params.strengthen_at?.length ? "Thickening thin parts…" : "Reshaping the figure…");
    weak.invalidate();
    await refreshFigure();
  }
  const seq = ++state.seq;
  paintDirty = false;
  busy(true);
  // Before the analysis, not only after it: a change that makes the slice stale also drops its nozzle choice
  // (`sliceStale`), and the colour-change estimate must not use that map for the changed figure.
  staleIfChanged();
  try {
    // Quick first (fit, pockets, preview): the printability checks follow in a second call.
    const rep = await api.analyse(state.session, state.params, true);
    if (seq !== state.seq) return;          // a newer request superseded this one
    staleIfChanged();
    show(rep);
    await completeChecks(rep, seq);
  } catch (e) {
    if (seq === state.seq) toast((e as Error).message);
  } finally {
    if (seq === state.seq) busy(false);
  }
}

/**
 * A quick report's printability checks (thickness, overhangs, islands, bed contact: about a quarter of a first
 * analysis) by a second, full analysis; the rest of it is cached, so it costs only those. Skipped when a newer
 * request has started (`seq`): that one completes its own.
 */
async function completeChecks(rep: Report, seq: number): Promise<void> {
  if (!rep.printing_pending || !state.session || seq !== state.seq) return;
  busy(true, "Checking printability…");
  const full = await api.analyse(state.session, state.params);
  if (seq === state.seq) show(full);
}

/** The estimate's warning when the spools it would print from share a track-switch inlet across the nozzles: each
 *  nozzle switch between them unloads one and feeds the other. The send panel asks what to do (`inletPanel`). */
function inletLine(inl: ToolchangeInfo["inlets"]): string {
  if (!inl?.reloads) return "";
  const who = inl.shared.length > 1 ? `${inl.shared.slice(0, -1).join(", ")} and ${inl.shared.at(-1)}` : inl.shared.join("");
  return ` ⚠ Filaments ${who} feed one track-switch inlet: about ${inl.reloads} reloads ` +
    `(+${formatDuration(inl.minutes * 60)}). Send to printer shows other ways, with their times.`;
}

/** The estimate's one sentence on how the print lies on the bed; the detail is in "Lies on the bed" (printpose.ts). */
function poseLine(p: PrintPose | undefined): string {
  if (!p) return "";
  const turned = p.turn[0] !== 0 || p.turn[1] !== 0;
  if (!turned) return p.auto ? " Printed upright: turning it would not save time (Lies on the bed, below)." : "";
  return ` Printed ${poseText(p.turn)}${p.auto ? " (automatic)" : ""}, ${p.upright_changes - p.changes} filament ` +
    "changes fewer than upright; the figure still stands upright in the ball. Lies on the bed, below, has the times.";
}

function show(rep: Report): void {
  state.report = rep;
  state.focus = null;
  const f = rep.fit;
  const fitCheck = rep.checks.find((c) => c.id === "fit");

  $("sumHeight").textContent = f.scale > 0 ? f.height_mm.toFixed(1) : "–";
  $("sumScale").textContent = f.scale > 0
    ? `${pct(f.scale)} of the file · max ${pct(f.max_scale)} (${f.max_height_mm.toFixed(1)} mm)`
    : "does not fit";
  $("sumLimit").textContent = f.limit_kind ? `Tightest at the ${limitText(f.limit_kind)}` : "";
  // Colour changes: what the colours cost to print (estimated; two nozzles keep a colour loaded each).
  const tcv = rep.toolchange;
  const tcText = !tcv?.changes && !tcv?.switches ? "" :
    `Colour changes (estimated${tcv.nozzles === 2 ? ", 2 nozzles" : ""}): about ${tcv.changes} filament changes` +
    `${tcv.switches ? ` and ${tcv.switches} nozzle switches` : ""}, ≈ +${formatDuration((tcv.minutes ?? 0) * 60)} and ` +
    `${tcv.purge_g} g of purge.` + (tcv.nozzles === 2 && tcv.one_nozzle && tcv.one_nozzle.changes > (tcv.changes ?? 0)
      ? ` On one nozzle it would be ${tcv.one_nozzle.changes} changes (+${formatDuration(tcv.one_nozzle.minutes * 60)}).` : "") +
    " Fewer colours cut this most." + poseLine(tcv.pose) + inletLine(tcv.inlets);
  $("tcInfo").textContent = tcText;
  $("tcInfo").hidden = !tcText;
  pose.refresh(tcv?.pose);
  // What the conform step did (bend / flat base), or why it left the figure alone.
  // Off (the default since 2026-12-20: nothing reshapes the model unasked): say so and offer it in one click.
  const shaped = rep.checks.find((c) => c.id === "conform")?.message ?? f.conform?.note ?? "";
  const info = $("conformInfo");
  if (shaped) info.textContent = shaped;
  else {
    const offer = h("button", { cls: "btn small", textContent: "Press and fill the base",
      title: "Press low bumps flat by up to 1.2 mm and fill gaps up to 2.5 mm over the steel disc with a solid flat base " +
        "(it changes the model: listed under Changes to your model, with Undo)" });
    offer.addEventListener("click", () => {
      Object.assign(state.params, { flat_depth: 1.2, flat_fill: 2.5, pockets: null });
      syncControls();
      void runAnalyse();
    });
    info.replaceChildren("The base is left as the model has it (no bend, press or flat base). ", offer);
  }
  info.hidden = false;
  // What Simplify did: triangles before / after, and how far the surface moved at this size.
  const simp = rep.object.simplified;
  const scale = f.scale || f.max_scale;
  $("simplifyInfo").textContent = simp
    ? `Simplified ${simp.faces_before.toLocaleString()} → ${simp.faces_after.toLocaleString()} triangles; the surface ` +
      `moved by at most ${scale ? `${Math.max(0.001, simp.error * scale).toFixed(3)} mm at this size` : `${simp.error.toFixed(3)} mm`}.`
    : state.params.simplify ? `${rep.object.faces.toLocaleString()} triangles: already within ${state.params.simplify.toLocaleString()}.` : "";
  $("simplifyInfo").hidden = !$("simplifyInfo").textContent;
  renderChanges(rep);
  fileFaces = rep.object.file_faces;
  showSimplify(state.params.simplify);
  renderStatus(rep);

  const pill = $("fitPill");
  pill.hidden = false;
  pill.className = `fit-pill ${fitCheck?.status ?? "fail"}`;
  const spare = f.margin ?? 0;
  pill.textContent = fitCheck?.status !== "pass" ? "Does not fit"
    : spare < 0.05 ? `Fits · touches the ${limitText(f.limit_kind ?? "")} clearance`
      : `Fits · ${spare.toFixed(1)} mm to spare`;

  // Slider in % of the file's size, up to 125 % of the max, with a marker at the max.
  const slider = $<HTMLInputElement>("scaleSlider");
  const maxPct = f.max_scale * 100;
  slider.min = "5";
  // A scale typed past that (Scale %) widens the slider to include it.
  const curPct = (f.scale || f.max_scale) * 100;
  slider.max = String(Math.max(10, Math.ceil(maxPct * 1.25), Math.ceil(curPct)));
  slider.value = String(curPct);
  $<HTMLInputElement>("scaleInput").value = curPct.toFixed(1);
  // A flexi (print-in-place links): the fit counts the body only, so the size is the user's call.
  const flexi = rep.object.flexi;
  $("flexiRow").hidden = !flexi;
  if (flexi) {
    $<HTMLInputElement>("flexiGap").value = String(rep.params.flexi_gap);
    $<HTMLInputElement>("flexiWall").value = String(rep.params.flexi_wall);
    $("flexiInfo").textContent = `${flexi.pieces} moving link${flexi.pieces === 1 ? "" : "s"}, reaching `
      + `${(flexi.reach_mm * f.scale).toFixed(0)} mm past the body`;
  }
  const mark = $("maxMark");
  const frac = (maxPct - +slider.min) / (+slider.max - +slider.min);
  mark.style.left = `calc(${(frac * 100).toFixed(2)}% + ${(8 - frac * 16).toFixed(1)}px)`;
  $<HTMLInputElement>("heightInput").value = f.height_mm.toFixed(1);

  const preset = !rep.params.ball_diameter && (state.config?.ball_scales.includes(rep.params.ball_scale) ?? false);
  $<HTMLSelectElement>("ballSelect").value = preset ? String(rep.params.ball_scale) : "custom";
  $("ballCustomRow").hidden = preset;
  if (!preset) $<HTMLInputElement>("ballCustom").value = rep.ball.inner_diameter.toFixed(1);
  // The floor the fit used: chosen for this figure (blank field), or the one typed (at least the steel's seat).
  const floor = rep.ball.floor_diameter;
  $<HTMLInputElement>("floorD").placeholder = rep.params.floor_diameter === null ? `auto ${floor.toFixed(1)}` : "auto";
  $("floorInfo").textContent = rep.params.floor_diameter !== null && Math.abs(floor - rep.params.floor_diameter) > 0.05
    ? `${floor.toFixed(1)} (the steel's seat)` : "";
  $<HTMLInputElement>("rotX").value = String(rep.params.rotate_x);
  $<HTMLInputElement>("rotY").value = String(rep.params.rotate_y);
  $<HTMLInputElement>("rotZ").value = String(rep.params.rotate_z);
  $("rotLabel").textContent = "";

  renderObjects(rep);
  renderChecks(rep);
  renderMagnets(rep);
  renderImportMap(rep);
  colorize.render();
  $("timing").textContent = `analysed in ${rep.timings.total?.toFixed(1)} s`;
  viewer.update(rep);
}

function renderStatus(rep: Report): void {
  const chip = $("sumStatus");
  // A quick report has no printability checks yet: "ready" would be premature.
  const status = rep.printing_pending && rep.status !== "fail" ? "info" : rep.status;
  chip.className = `status-chip ${status}`;
  chip.textContent = rep.printing_pending && rep.status !== "fail" ? "checking…"
    : { pass: "ready", warn: "check warnings", fail: "problems", info: "info" }[rep.status];
}

function limitText(kind: string): string {
  return ({ ring: "connector ring", shell: "shell wall", top: "top of the ball", aperture: "ring opening" } as Record<string, string>)[kind] ?? kind;
}

function renderObjects(rep: Report): void {
  const o = rep.object;
  $("objectCard").hidden = o.objects.length < 2;
  $("objectCount").textContent = `${o.objects.length} figures in this file — pick one`;
  const sel = $<HTMLSelectElement>("objectSelect");
  sel.replaceChildren(...o.objects.map((x) => h("option", { value: x.id, textContent: `${x.name} (${x.faces.toLocaleString()} faces)` })));
  sel.value = o.chosen ?? o.id;
  // Pieces that plug into this one (a flame into a socket on the back): joined, they print as ONE piece, layer by
  // layer with the prime tower; apart they would need gluing, or printing one after the other without a tower.
  const joins = o.joins ?? [];
  $("joinRow").hidden = !joins.length;
  $<HTMLInputElement>("joinPieces").checked = joins.some((j) => j.joined);
  $("apartRow").hidden = !joins.some((j) => j.joined);
  $<HTMLInputElement>("joinApart").checked = !!rep.params.join_apart;
  // Printed apart: every piece on one plate in one print (ALL_PIECES = -1, the default), or one piece per print.
  const pieces = o.pieces ?? [];
  $("pieceRow").hidden = pieces.length < 2;
  const ps = $<HTMLSelectElement>("pieceSelect");
  ps.replaceChildren(
    h("option", { value: String(ALL_PIECES), textContent: `All ${pieces.length} pieces on one plate (one print)` }),
    ...pieces.map((name, i) =>
      h("option", { value: String(i),
        textContent: `Only ${i + 1} of ${pieces.length}: ${name} (${i === 0 ? "has the socket" : "stands on its peg"})` })));
  const chosen = rep.params.print_piece ?? ALL_PIECES;
  ps.value = String(chosen < 0 ? ALL_PIECES : Math.min(chosen, Math.max(pieces.length - 1, 0)));
  // A plate of pieces: one after another (by object, pillar-primed) or together by layer round the tower.
  const onePlate = pieces.length >= 2 && chosen < 0;
  $("plateRow").hidden = !onePlate;
  $<HTMLSelectElement>("plateSelect").value = rep.params.one_plate ?? "by object";
  $<HTMLInputElement>("copiesInput").value = String(rep.params.copies ?? 1);
  const fallback = onePlate && (rep.params.one_plate ?? "by object") !== "by layer" && !o.plate_by_object;
  $("plateNote").hidden = !fallback;
  // The site slices through beambam, which prints a plate of pieces layer by layer round one tower: one piece after
  // another (a pillar each, or spliced round a tower each) needs pokefit's own slice with Bambu Studio.
  $("plateNote").textContent = !fallback ? ""
    : rep.params.one_plate === "spliced"
      ? "Here the plate prints layer by layer round one prime tower: one piece after another, each round its own " +
        "tower, needs pokefit's own slice (the local app with Bambu Studio), which slices each piece alone and joins them."
      : "Here the plate prints layer by layer round the prime tower: one piece after another needs pokefit's own slice " +
        "(the local app with Bambu Studio), which puts each tool change on the piece's pillar first.";
  $("joinText").textContent = joins.length
    ? `Join ${joins.map((j) => j.name).join(", ")} (peg into its ${j0Size(joins[0].size)} socket): one piece to print`
    : "";
  $("partsList").replaceChildren(...o.parts.map((p) => {
    const col = o.colours[(p.extruder - 1 + o.colours.length) % o.colours.length] ?? "#888";
    return h("div", {}, swatch(col), `${p.name} — ${p.faces.toLocaleString()} faces${p.painted ? `, ${p.painted} painted` : ""}`);
  }));
}

/** "11.4 × 11.3 mm" for a socket's rectangle (file mm). */
function j0Size(size: number[]): string {
  return `${size.map((v) => v.toFixed(1)).join(" × ")} mm`;
}

/** Pocket fields of the "Pocket size and limits" form, by element id. */
const POCKET_INPUTS: [string, "pocket_diameter" | "pocket_depth" | "pocket_wall" | "pocket_ceiling" | "pocket_grip" | "pocket_max_seat"][] = [
  ["pkD", "pocket_diameter"], ["pkDepth", "pocket_depth"], ["pkWall", "pocket_wall"],
  ["pkCeil", "pocket_ceiling"], ["pkGrip", "pocket_grip"], ["pkMaxSeat", "pocket_max_seat"],
];

function renderMagnets(rep: Report): void {
  const n = rep.params.magnets;
  document.querySelectorAll<HTMLButtonElement>("#magnetCount button").forEach((b) =>
    b.setAttribute("aria-checked", String(+(b.dataset.n ?? -1) === n)));
  for (const [id, key] of POCKET_INPUTS) $<HTMLInputElement>(id).value = String(rep.params[key]);
  const raised = rep.params.pocket_seat === "raised";
  document.querySelectorAll<HTMLButtonElement>("#seatMode button").forEach((b) =>
    b.setAttribute("aria-checked", String(b.dataset.seat === rep.params.pocket_seat)));
  $("seatHint").textContent = raised
    ? "Where the figure floats above the bed, that pocket's opening moves up into it, each only as far as its own spot needs (one over the flat base stays on the steel disc): the magnet is hidden but sits above the steel, so it holds less."
    : "Every magnet rests on the steel disc. Gaps under the figure up to the “Fill gaps” height are filled round each magnet, so it is walled from the steel up; where the figure floats higher, the magnet's lower side shows.";
  $<HTMLInputElement>("pkMaxSeat").disabled = !raised;
  $("maxSeatLabel").classList.toggle("off", !raised);
  for (const e of [$("seatMode").closest<HTMLElement>(".seat-row"), $("seatHint")]) if (e) e.hidden = n === 0;
  const area = rep.params.fill_area ?? (rep.params.fill_circle ? "circle" : "steel");
  const fc = area === "circle" ? rep.params.fill_circle : null;
  const shape = area === "shape" ? rep.params.fill_shape : null;
  const s = rep.fit.scale;
  $("underside").hidden = n === 0 && !fc && !shape && !underside.drawing;
  underside.render(rep.underside, rep.pockets, fc && s ? { x: fc.x * s, y: fc.y * s, r: (fc.d / 2) * s } : null,
    shape && s ? shape.map(([x, y]) => ({ x: x * s, y: y * s })) : null);
  syncFillCircle();
  $("pocketInfo").textContent = !n ? "no magnets" : rep.params.pockets ? "placed by hand"
    : rep.pockets.length ? "automatic" : "";
  $("autoPockets").hidden = n === 0;
  const under = rep.checks.find((x) => x.id === "pockets:feet");
  if (n && !rep.pockets.length && under) {
    // Nothing placed: say why, and offer the one fix that is a single number.
    const items: HTMLElement[] = [h("li", { cls: under.status }, h("span", { textContent: under.message }))];
    const low = typeof under.value === "number" ? under.value : NaN;
    if (!raised && /Raised into the figure/.test(under.message)) {
      const b = h("button", { cls: "btn", textContent: "Raise the pockets into the figure" });
      b.addEventListener("click", () => {
        state.params.pocket_seat = "raised";
        state.params.pocket_max_seat = Math.max(state.params.pocket_max_seat, low);
        void runAnalyse();
      });
      items.push(h("li", {}, b));
    }
    if (raised && /above the steel everywhere/.test(under.message) && low > rep.params.pocket_max_seat) {
      const allow = low;                    // already rounded up to 0.1 mm by the server
      const b = h("button", { cls: "btn", textContent: `Allow pockets up to ${allow.toFixed(1)} mm high` });
      b.addEventListener("click", () => { state.params.pocket_max_seat = allow; void runAnalyse(); });
      items.push(h("li", {}, b));
    }
    const more = roomItem(rep, n);
    if (more) items.push(more);
    $("pocketList").replaceChildren(...items);
    return;
  }
  // One line per pocket: how high its opening is and its check status.
  const items: HTMLElement[] = rep.pockets.map((p, i) => {
    const c = rep.checks.find((x) => x.id === `pocket:${i + 1}`);
    let seat = p.z === null ? "no figure under it: not cut"
      : p.z < 0.05 ? "on the steel" : `${p.z.toFixed(1)} mm above the steel`;
    const shows = c?.message.match(/up to ([\d.]+) mm above the steel here/);
    const short = c?.message.match(/only ([\d.]+) mm of the magnet is walled/);
    if (short) seat += ` · only ${short[1]} mm walled, glue it`;
    else if (shows) seat += ` · shows ${shows[1]} mm`;
    return h("li", { cls: c?.status ?? "" }, h("span", { cls: "n", textContent: String(i + 1) }),
      h("span", { textContent: c?.status === "fail" ? c.message : seat }));
  });
  const more = roomItem(rep, n);
  if (more) items.push(more);
  $("pocketList").replaceChildren(...items);
}

/** Fewer pockets placed than asked: the deeper fill that may make room, one click (pipeline._more_room). */
function roomItem(rep: Report, n: number): HTMLElement | null {
  const room = rep.checks.find((x) => x.id === "pockets:room");
  if (!room || typeof room.value !== "number" || rep.pockets.length >= n) return null;
  const fill = room.value;
  const b = h("button", { cls: "btn", textContent: `Fill gaps up to ${fill} mm` });
  b.addEventListener("click", () => {
    state.params.flat_fill = fill;
    state.params.pockets = null;
    syncControls();
    void runAnalyse();
  });
  return h("li", { cls: "info" }, h("span", { textContent: `Room for ${rep.pockets.length} of ${n}. ` }), b);
}

/** The slots the figure's colours can map to: the printer's loaded AMS trays when read, else the reference
 * project's filament slots; plus one "new slot" past them (Bambu adds a filament on import). */
function slotChoices(extra: number): SlotChoice[] {
  const ams = state.config?.ams ?? [];
  const choices: SlotChoice[] = ams.length
    ? ams.map((a, i) => ({ value: i + 1, label: a.label || `Tray ${i + 1}`, detail: slotDetail(a.type, a.name) + nozzleOf(a),
      colour: a.colour.slice(0, 7) }))
    : (state.config?.slots ?? []).map((s, i) => ({ value: i + 1, label: `Slot ${i + 1}`,
      detail: slotDetail(s.type, s.name), colour: s.colour.slice(0, 7) }));
  // With the AMS read, "new" means no loaded spool is near this colour: the print cannot be sent until one is.
  choices.push(ams.length
    ? { value: extra, label: "No spool", detail: "load one near this colour and read the AMS again", colour: null }
    : { value: extra, label: `Slot ${extra} (new)`, detail: "Bambu adds it on import; set its colour there", colour: null });
  return choices;
}

/** Which nozzle an AMS spool feeds, when each AMS unit is wired to one (X2D/H2D without a track switch). */
function nozzleOf(a: AmsSlot): string {
  if (state.config?.track_switch || a.extruder == null) return "";
  return a.extruder === 1 ? " · left nozzle" : " · right nozzle";
}

/** "PETG-CF · Generic PETG-CF": the preset name without its printer suffix ("@BBL X2D 0.4 nozzle"),
 * and the material only when the name does not already say it. */
function slotDetail(type: string, name: string): string {
  const bare = name.replace(/\s*@.*$/, "").trim();
  if (!bare) return type;
  return type && !bare.toUpperCase().includes(type.toUpperCase()) ? `${type} · ${bare}` : bare;
}

/** Label and colour of the slot figure filament `n` prints from, per the last analysis (Colours palette dots). */
/** "Inside prints in": one option per palette filament (number and colour, as the swatches), the chosen one kept
 * while it is still in the palette (Remove colour can drop it). */
function syncCore(): void {
  const sel = $<HTMLSelectElement>("coreSelect");
  const cols = colorize.palette();
  if (state.params.core_filament !== null && state.params.core_filament > cols.length) state.params.core_filament = null;
  sel.replaceChildren(new Option("The figure's own filament", ""), ...cols.map((c, i) => {
    const o = new Option(`${i + 1} · ${c.toUpperCase()}`, String(i + 1));
    o.style.color = c;
    return o;
  }));
  sel.value = state.params.core_filament === null ? "" : String(state.params.core_filament);
}

function slotOf(n: number): { label: string; colour: string | null } | null {
  const m = state.report?.import_map.find((x) => x.source === n);
  if (!m) return null;
  const ams = state.config?.ams ?? [];
  if (m.new) return { label: ams.length ? "?" : "+", colour: null };
  return { label: ams.length ? ams[m.target - 1]?.label ?? String(m.target) : String(m.target), colour: m.target_colour || null };
}

/** Colours card "Prints from": one row per figure colour, figure swatch -> slot picker (closest colours first). */
function renderImportMap(rep: Report): void {
  const ams = state.config?.ams ?? [];
  const n = ams.length || (state.config?.slots ?? []).length;
  closeSlotPicker();
  $("snapColours").hidden = !rep.import_map.some((m) => !m.new && m.target_colour && m.target_colour !== m.colour);
  $("importMapBox").hidden = rep.import_map.length === 0;
  $("slotMapBox").hidden = rep.import_map.length === 0;
  $("slotMapSource").textContent = ams.length ? "your printer's AMS" : "your project's filament slots";
  const src = $<HTMLButtonElement>("slotSourceBtn");
  src.hidden = !state.config?.printer_link;
  src.textContent = ams.length ? "Use project slots" : "Use my printer's AMS";
  $("importMap").replaceChildren(...rep.import_map.map((m) => {
    const fig = h("span", { cls: "fig-sw", textContent: String(m.source), title: `Figure colour ${m.source} (${m.colour})` });
    fig.style.background = m.colour;
    fig.style.color = textOn(m.colour.slice(0, 7));
    const picker = slotPicker({
      choices: slotChoices(Math.max(n + 1, m.new ? m.target : 0)),
      value: m.target,
      figureColour: m.colour.slice(0, 7),
      ariaLabel: `Slot for figure colour ${m.source}`,
      onChange: (v) => {
        state.params.filament_map = { ...(state.params.filament_map ?? {}), [String(m.source)]: v };
        void runAnalyse();
      },
    });
    const row = h("div", { cls: `slot-row${m.manual ? " manual" : ""}${m.used === false ? " unused" : ""}` }, fig,
      h("span", { cls: "arrow", textContent: "→" }), picker);
    if (m.used === false) row.title = "Not painted yet: choose its slot now, it is used once you paint with it.";
    row.setAttribute("role", "listitem");
    row.dataset.n = String(m.source);
    return row;
  }));
  // Folded: one chip per colour, its swatch and the slot it prints from (as the palette's corner dots show).
  $("slotMapSummary").replaceChildren(...rep.import_map.map((m) => {
    const slot = slotOf(m.source);
    const fig = h("span", { cls: "mini-sw", textContent: String(m.source) });
    fig.style.background = m.colour;
    fig.style.color = textOn(m.colour.slice(0, 7));
    const to = h("span", { cls: `mini-sw slot${slot?.colour ? "" : " none"}`, textContent: slot?.label ?? "?" });
    if (slot?.colour) { to.style.background = slot.colour; to.style.color = textOn(slot.colour); }
    return h("span", { cls: `slot-chip${m.used === false ? " unused" : ""}` }, fig, h("span", { cls: "arrow", textContent: "→" }), to);
  }));
}

/** "Prints from" in the Colours card: folded to a line of chips by default (it grew long with many colours). */
const openSlotMap = sectionToggle($<HTMLButtonElement>("slotMapToggle"), "prints-from", false, (open) => {
  $("slotMapBody").hidden = !open;
  $("slotMapSummary").hidden = open;
});

function renderChecks(rep: Report): void {
  const order = { fail: 0, warn: 1, info: 2, pass: 3 } as const;
  const list = [...rep.checks].sort((a, b) => order[a.status] - order[b.status]);
  $("checks").replaceChildren(...list.map((c) => {
    const icon = { pass: "✓", warn: "!", fail: "✕", info: "i" }[c.status];
    const li = h("li", { cls: c.status, tabIndex: 0, title: c.highlight.length ? "Show in 3D" : "" },
      h("span", { cls: "ic", textContent: icon }), h("span", { cls: "t", textContent: c.title }),
      h("span", { cls: "m", textContent: c.message }));
    const toggle = (): void => {
      const on = state.focus?.id !== c.id;
      state.focus = on ? c : null;
      document.querySelectorAll(".checks li").forEach((x) => x.classList.remove("focus"));
      if (on) li.classList.add("focus");
      if (state.report) viewer.update(state.report, state.focus);
    };
    li.addEventListener("click", toggle);
    li.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
    return li;
  }));
}

// ------------------------------------------------------------------ slicing / export / steels

function sliceLine(label: string, r: SliceResult | undefined): HTMLElement {
  if (!r) return h("div");
  if (!r.ok) return h("div", { cls: "err", textContent: `${label}: unavailable — ${r.error}` });
  const tower = r.features["Prime tower"] ?? 0;
  const extra = [
    r.support_seconds ? `supports ${formatDuration(r.support_seconds)}` : "",
    tower ? `prime tower ${formatDuration(tower)}` : "",
  ].filter(Boolean).join(", ");
  return h("tr", {},
    h("td", { textContent: label }),
    h("td", { textContent: formatDuration(r.seconds) }),
    h("td", { textContent: `${r.grams.toFixed(1)} g` }),
    h("td", { cls: "muted", textContent: extra }));
}

/** A slice (and any confirm panel under it) made with settings that changed since: replace it with `why`, so
 * Start print cannot send a print file that no longer matches what the page shows. */
function sliceStale(why: string): void {
  // A nozzle choice belongs to the print file it was sliced for: kept past it, Export and the colour-change
  // estimate would apply a map keyed by filament number to another palette or setup.
  state.params.nozzles = null;
  const out = $("sliceOut");
  if (out.childElementCount) out.replaceChildren(h("div", { cls: "muted", textContent: why }));
  gate.stale();        // a slice still running was made with the old settings: its result is dropped
}
/** Which slice is current and whether Slice can run (a dropped beambam slice keeps the daemon busy). */
const gate = new SliceGate(() => updateSliceBtn());

/** Slice is on with a slicer (the local one or beambam's), and off while the current slice runs or the daemon is
 * still busy with one (it slices one at a time: a new one would be refused until that ends). */
function updateSliceBtn(cfg: Config | null = state.config): void {
  const btn = document.getElementById("sliceBtn") as HTMLButtonElement | null;
  if (!btn) return;
  const { disabled, waiting } = gate.button(Boolean(cfg?.slicer), api.viaDaemon());
  btn.disabled = disabled;
  btn.title = waiting ? "beambam is still slicing: Slice is back when it is done." : "";
  const out = document.getElementById("sliceOut");
  const wait = document.getElementById("sliceWait");
  if (waiting && out && !wait && out.childElementCount) {
    // Under the slice output (e.g. "Slice again to print it"): why the button is still off.
    out.append(h("div", { id: "sliceWait", cls: "muted",
      textContent: "beambam is finishing a slice it started (it slices one at a time): Slice is back when it is done." }));
  } else if (!waiting) {
    wait?.remove();
  }
}
/** What the slice on screen was made from (`sliceKey`); null: no slice shown. */
let slicedKey: string | null = null;

/** The last slice's time and the turn it was made in: pose totals start from it while only the pose differs
 *  (`poseSliceKey`; the printpose panel's "from your slice"). */
let sliceAnchor: (SliceAnchor & { key: string }) | null = null;

/** `sliceKey` without the pose: a slice anchors every pose of the same print. */
function poseSliceKey(): string {
  const c = state.config;
  return JSON.stringify([{ ...state.params, nozzles: null, print_turn: null }, state.session, c?.reference,
    c?.beambam ?? null, (c?.ams ?? []).map((a) => [a.slot, a.type, a.colour, a.filament_id ?? ""])]);
}

/** Remember a finished slice of `seconds` (Bambu's time) for pose totals: made in the pose the print uses now. */
function anchorSlice(seconds: number): void {
  const turn = state.params.print_turn ?? state.report?.toolchange?.pose?.turn ?? [0, 0, 0];
  sliceAnchor = seconds > 0 ? { turn: normalTurn(turn), seconds, key: poseSliceKey() } : null;
  pose.refresh(state.report?.toolchange?.pose);
}

/** Everything a slice depends on: the figure's params (not the nozzle choice, which a re-slice in the confirm
 * panel changes itself), the project, the printer link and its spools. */
function sliceKey(): string {
  const c = state.config;
  return JSON.stringify([{ ...state.params, nozzles: null }, state.session, c?.reference, c?.beambam ?? null,
    (c?.ams ?? []).map((a) => [a.slot, a.type, a.colour, a.filament_id ?? ""])]);
}

/** After any change: a slice made from something else is out of date. */
function staleIfChanged(): void {
  if (slicedKey !== null && sliceKey() !== slicedKey) {
    slicedKey = null;
    sliceStale("The figure, its project or the spools changed since this slice: Slice again to print it.");
  }
}

async function doSlice(): Promise<void> {
  if (!state.session) return;
  const btn = $<HTMLButtonElement>("sliceBtn");
  const out = $("sliceOut");
  if (btn.disabled) return;               // e.g. beambam still running a dropped slice (updateSliceBtn)
  out.replaceChildren(h("div", { cls: "muted", textContent: "Slicing with Bambu Studio…" }));
  // A Slice from here is Bambu's own nozzle split: nozzles are chosen per print file, in its confirm panel (a
  // map kept across slices would pin by filament number, which a palette change renumbers).
  state.params.nozzles = null;
  confirmPanel?.stop();
  const gen = gate.begin();
  const key = sliceKey();
  if (api.viaDaemon()) {
    await sliceWithDaemon(state.session, out, gen, key);
    return;
  }
  try {
    const x10 = $<HTMLInputElement>("x10Toggle").checked;
    const res: SliceVariants = await api.slice(state.session, state.params, x10, (s) => {
      if (gate.isCurrent(gen)) out.firstElementChild!.textContent = `Slicing with Bambu Studio… ${Math.round(s)} s`;
    });
    if (!gate.isCurrent(gen)) return;            // settings changed meanwhile: sliceStale said so
    slicedKey = key;
    const needs = res.supports_needed;
    const printed = needs ? res.auto : res.off;      // the variant pokefit says to print
    if (printed?.ok) anchorSlice(printed.seconds);
    const mode = state.params.supports ?? "auto";
    // Supports chosen by the user: one slice, so "needed" was not tested.
    const verdict = h("div", {
      cls: `verdict ${needs ? "yes" : "no"}`,
      textContent: mode === "off" ? "Supports: off (your choice)"
        : mode === "plate" ? `Supports from the plate only: ${needs ? "Bambu added some" : "none needed"}`
          : needs === null ? "Supports: unknown" : needs ? "Supports needed" : "No supports needed",
    });
    // The rows are the plate as sliced: `Params.copies` figures (written into the print file; a change of copies
    // clears this output, so the setting is the one sliced).
    const n = Math.max(1, state.params.copies ?? 1);
    const per = res.x10?.ok ? h("div", { cls: "muted", textContent:
      `10× plate: ${formatDuration(res.x10.seconds / 10)} and ${(res.x10.grams / 10).toFixed(1)} g per figure` }) : "";
    const tbl = h("table", { cls: "tbl" },
      h("thead", {}, h("tr", {}, ...["", "time", "filament", ""].map((t) => h("th", { textContent: t })))),
      h("tbody", {},
        ...(mode === "auto" ? [sliceLine(`${n}× no supports`, res.off), sliceLine(`${n}× auto supports`, res.auto)]
          : [sliceLine(`${n}× ${mode === "off" ? "no supports" : "supports from the plate"}`, res.auto)]),
        res.x10 ? sliceLine(`10× ${needs ? "with" : "no"} supports`, res.x10) : h("tr")));
    applySlicerVerdict(res);
    const warn = [...new Set([...res.off.warnings, ...res.auto.warnings])].filter(Boolean);
    const pf = res.print_file;
    const print = pf ? h("div", {},
      h("a", { href: pf.url, download: pf.name, textContent: `⬇ ${pf.name}`,
        title: "Sliced and ready to print: send it from Bambu Studio or Handy, copy it to the SD card, or beambam print" }),
      h("span", { cls: "muted", textContent: ` — ready to print (${needs ? "with" : "no"} supports)` })) : "";
    const current = pf ? { file: pf.file, slots: res.ams_slots ?? [], guessed: res.ams_guessed ?? [],
      notes: res.ams_notes ?? [] } : null;
    // Send to printer: only when the slice was made for the printer's AMS spools (ams_slots).
    const send = pf && res.ams_slots && state.config?.printer_link
      ? h("div", { cls: "row" }, h("button", { cls: "btn", textContent: "Send to printer…",
        onclick: () => void showPrintPlan(current!) }))
      : pf && state.config?.printer_link
        ? h("div", { cls: "muted", textContent: unmappedText() })
        : "";
    out.replaceChildren(verdict, tbl, per, print, send, h("div", { id: "printPlan" }),
      ...warn.map((w) => h("div", { cls: "muted", textContent: `Bambu: ${w}` })));
  } catch (e) {
    if (gate.isCurrent(gen)) out.replaceChildren(h("div", { cls: "err", textContent: (e as Error).message }));
  } finally {
    // Only the current slice's end turns Slice back on: a dropped one ending must not while a newer one runs.
    gate.end(gen);
  }
}

/** The site: the engine builds the print project, the beambam daemon on this device slices it. */
async function sliceWithDaemon(session: string, out: HTMLElement, gen: number, key: string): Promise<void> {
  try {
    const res = await gate.daemonSlice(() => api.sliceOnPrinter(session, state.params, (s, what) => {
      if (gate.isCurrent(gen)) out.firstElementChild!.textContent = `${what ? what[0].toUpperCase() + what.slice(1) : "Slicing"}… ${Math.round(s)} s`;
    }));
    if (!gate.isCurrent(gen)) return;            // settings changed meanwhile: sliceStale said so
    slicedKey = key;
    anchorSlice(res.seconds);
    // One holder for the current print file: a re-slice in the panel replaces it, and "Send to printer…"
    // opened again must show and print that one, not the first.
    const current = { res };
    out.replaceChildren(
      h("div", { id: "sliceSummary", textContent: daemonSummary(res) }),
      h("div", { cls: "row" }, h("button", { cls: "btn", textContent: "Send to printer…",
        onclick: () => showDaemonPlan(session, current) })),
      h("div", { id: "printPlan" }),
      ...res.warnings.map((w) => h("div", { cls: "muted", textContent: `Bambu: ${w}` })));
  } catch (e) {
    if (gate.isCurrent(gen)) out.replaceChildren(h("div", { cls: "err", textContent: (e as Error).message }));
  } finally {
    gate.end(gen);
  }
}

/** "Sliced by beambam: 2h 44m and 31.7 g (19.2 g + …), supports where needed, filament 2 on the right nozzle." */
function daemonSummary(res: api.DaemonSliceResult): string {
  const sup = { auto: "supports only where Bambu finds the figure needs them", plate: "supports from the plate only",
    off: "no supports" }[state.params.supports ?? "auto"];
  return `Sliced by beambam: ${formatDuration(res.seconds)} and ${res.grams.toFixed(1)} g ` +
    `(${res.grams_per_filament.map((g) => `${g.toFixed(1)} g`).join(" + ")}), ${sup}` +
    (state.params.nozzles ? `, ${nozzleText(state.params.nozzles)}.` : ".");
}

/** "filaments 1, 4 on the left nozzle, 2, 3 on the right" */
function nozzleText(nozzles: number[]): string {
  const side = (n: number): string => nozzles.map((x, i) => (x === n ? i + 1 : 0)).filter(Boolean).join(", ");
  const l = side(1), r = side(2);
  return [l && `filament${l.includes(",") ? "s" : ""} ${l} on the left nozzle`,
    r && `${l ? "" : "filament" + (r.includes(",") ? "s " : " ")}${r} on the right`].filter(Boolean).join(", ");
}

/**
 * The start command for the address typed, and the access-token field where it is needed: a daemon on another
 * machine requires one (beambam refuses a LAN bind without it); one on this device does not, so the usual connect
 * stays one field.
 */
function showLinkHelp(): void {
  const typed = $<HTMLInputElement>("beambamUrl").value;
  let url = api.beambamLink().url;
  try {
    if (typed.trim()) url = normaliseUrl(typed);
  } catch { /* not an address yet: keep the last good one */ }
  $("beambamCmd").textContent = startCommand(location.origin, url);
  const token = $<HTMLInputElement>("beambamToken");
  token.hidden = isLoopback(url) && !token.value && !api.beambamLink().token;
}

/** The site: connect to (or disconnect from) the beambam daemon on this device. `quiet`: the automatic
 * reconnect on page load, which reports in the Print card instead of covering the page. */
async function linkBeambam(on: boolean, quiet: boolean): Promise<void> {
  const info = $("beambamInfo");
  info.textContent = on ? "Connecting to beambam…" : "";
  if (!quiet) busy(true, on ? "Connecting to beambam…" : "Disconnecting…");
  try {
    state.config = on ? await api.connectBeambam($<HTMLInputElement>("beambamUrl").value,
      $<HTMLInputElement>("beambamToken").value, (engine, spools) => { info.textContent = engineWaitText(engine, spools); })
      : await api.disconnectBeambam();
    renderPrinter(state.config);
    if (!on) printerCard.stop();          // the camera stream and status poll were that daemon's
    staleIfChanged();                     // a print file on the daemon just left is no longer reachable
    info.textContent = on ? `Connected: ${state.config.ams.length} spools loaded. Slice, then Send to printer.` : "";
    state.params.filament_map = null;
    if (state.session) await runAnalyse();
  } catch (err) {
    info.textContent = (err as Error).message;
    if (state.config) renderPrinter(state.config);
    if (/access token/.test(info.textContent)) $("beambamToken").hidden = false;   // beambam answered 401
  } finally {
    if (!quiet) busy(false);
  }
}

/** "Use the printer's filaments": the project's filament list becomes the loaded spools (and its plate the one
 * chosen in Print settings), then everything is matched and checked again. */
async function adoptPrinter(): Promise<void> {
  busy(true, "Taking the printer's filaments…");
  try {
    // The plate on the printer when its marker is a known one (what the button names), else the one chosen in
    // Print settings. Once the project has it, the Print settings choice is no longer needed.
    const plate = state.config?.printer_plate_name ?? state.params.bed_type ?? "";
    const { config, warnings } = await api.adoptPrinter(plate);
    state.config = config;
    if (plate) state.params.bed_type = null;
    renderSlots(state.config);
    renderPrinter(state.config);
    syncControls();
    state.params.filament_map = null;
    state.params.slot = config.default_slot ?? state.params.slot;   // its old index named another material
    sliceStale("The project's filaments changed: Slice again to print with them.");
    if (state.session) await runAnalyse();
    const left = config.project_sync?.differs ? config.project_sync.printer - config.project_sync.same : 0;
    toast(warnings.length || left
      ? [left ? `${left} slot${left > 1 ? "s" : ""} could not take the spool's material (see Slot by slot).` : "",
        ...warnings].filter(Boolean).join(" ")
      : "The project now lists the printer's filaments. Download the updated project to keep it.");
  } catch (e) {
    toast((e as Error).message);
  } finally {
    busy(false);
  }
}

/** Save the project as now in use (a copy of the user's .3mf with the new settings, else a project .json). */
async function downloadProject(): Promise<void> {
  try {
    const { name, blob } = await api.updatedProject();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 30_000);
  } catch (e) {
    toast(`Could not build the project: ${(e as Error).message}`);
  }
}

/** Read the printer's spools for an open confirm panel, keeping the Print card and colour matching current. */
async function liveTrays(): Promise<AmsSlot[]> {
  const before = state.config?.ams ?? [];
  const cfg = await api.readPrinter(false);
  // The engine now matches against the new reading: a manual colour -> slot choice is a position in that list, so
  // a spool loaded or run out would shift it onto another tray for the next re-slice. Keep each on its tray.
  state.params.filament_map = remapFilamentMap(state.params.filament_map, before, cfg.ams);
  state.config = cfg;
  renderPrinter(cfg);
  return cfg.ams;
}

/**
 * The confirm panel on screen, if any: only one at a time, and none opened while it re-slices or sends a print
 * (the panels of one slice share its print-file holder, so a second one could show file A and print file B).
 */
let confirmPanel: { stop: () => void; busy: number } | null = null;
/** The Printer card (camera + status): stopped when the printer link goes. */
let printerCard: PrinterCard;

/** Open the confirm panel for `src`, closing the previous one; refuses (false) while that one is busy. */
function openConfirm(src: ConfirmSource, initial: number[] | null, header: (string | HTMLElement)[],
  notes: string[] = [], box: HTMLElement = $("printPlan")): boolean {
  if (confirmPanel && confirmPanel.busy > 0) {
    toast("Wait for the panel below: it is slicing again or sending the print.");
    return false;
  }
  confirmPanel?.stop();
  const me = { stop: () => {}, busy: 0 };
  const track = <A extends unknown[], R>(fn: (...a: A) => Promise<R>) => async (...a: A): Promise<R> => {
    me.busy++;
    try {
      return await fn(...a);
    } finally {
      me.busy--;
    }
  };
  const tracked: ConfirmSource = { ...src, start: track(src.start), renozzle: src.renozzle && track(src.renozzle) };
  me.stop = openPrintConfirm(box, tracked, initial, header, notes);
  confirmPanel = me;
  return true;
}

/** The confirm panel's track-switch hooks for the open figure (`ConfirmSource.inlets` / `useSpools`). */
function inletHooks(session: string | null): Pick<ConfirmSource, "inlets" | "useSpools"> {
  if (!session) return {};
  const p = state.params;            // the figure this panel is for, even if another opens meanwhile
  return {
    inlets: (slots, nozzles) => api.inletAdvice(session, p, slots, nozzles),
    // Trays the user chose in the panel become their colour -> spool choices (positions in the AMS list), so a
    // slice again (other nozzles) prints from the same spools and with their profiles.
    useSpools: (slots) => useSpoolsFor(p, slots),
  };
}

/** Print `p`'s filaments from these trays (file order; -1 keeps a filament's choice): its colour -> spool choices
 *  (positions in the AMS list), so a slice again prints from the same spools and with their profiles. */
function useSpoolsFor(p: Params, slots: number[]): void {
  const ams = state.config?.ams ?? [];
  const map = { ...(p.filament_map ?? {}) };
  slots.forEach((slot, i) => {
    const at = ams.findIndex((a) => a.slot === slot);
    if (slot >= 0 && at >= 0) map[String(i + 1)] = at + 1;
  });
  p.filament_map = Object.keys(map).length ? map : null;
}

/** The site: confirm and print a file the beambam daemon sliced. Choosing other nozzles slices it again there. */
function showDaemonPlan(session: string, current: { res: api.DaemonSliceResult }): void {
  const head = (): string[] => [`${current.res.name}: ${formatDuration(current.res.seconds)}, ` +
    `${current.res.grams.toFixed(1)} g. Each filament prints from:`,
    ...(guessedText(current.res.ams_guessed) ? [guessedText(current.res.ams_guessed)] : []),
    ...current.res.ams_notes];
  const src: ConfirmSource = {
    ...inletHooks(session),
    seconds: () => current.res.seconds,
    pollMs: 4000,                   // the daemon answers from its cache in milliseconds
    plan: (slots) => api.daemonPlan(current.res.file, slots),
    trays: liveTrays,
    plate: () => state.config?.printer_plate ?? null,
    start: (slots, accept, onTick, digest) => api.daemonPrint(current.res.file, slots, accept, onTick, digest),
    nozzles: () => state.params.nozzles ?? null,
    // Only from a daemon whose plan names the nozzles Bambu really sliced on: an older one reports the map asked
    // for (all left under Bambu's own split), and a pick built on that would move the other filaments too.
    renozzle: api.daemonCan("plan-sliced-nozzles") ? async (nozzles, onTick) => {
      const p = state.params;        // the figure this panel is for, even if another opens meanwhile
      const before = p.nozzles ?? null;
      const gen = gate.gen;
      p.nozzles = nozzles;
      try {
        current.res = await gate.daemonSlice(() => api.sliceOnPrinter(session, p, onTick));
      } catch (e) {
        gate.restoreNozzles(p, before, gen);
        throw e;
      }
      // The summary on screen is this slice's only while no newer Slice or change replaced it.
      const sum = gate.isCurrent(gen) ? document.getElementById("sliceSummary") : null;
      if (sum) sum.textContent = daemonSummary(current.res);
      return head();
    } : undefined,
    // No signing key on this beambam? Offer Bambu Connect (its machine, the user's Bambu login) where it is
    // installed. `current.res.file` follows a re-slice (renozzle), so the closure sends whatever is current.
    connect: api.daemonConnectProblem() === "" ? () => api.daemonConnect(current.res.file, current.res.name) : undefined,
    signingNote: (() => { const s = api.daemonSigning(); return s && !s.ready ? s.problem : undefined; })(),
  };
  openConfirm(src, current.res.ams_slots, head(),
    api.daemonCan("plan-sliced-nozzles") ? [] : ["Update beambam to choose each filament's nozzle here."]);
}

/** Why a sliced file cannot be sent. A colour without a close spool no longer stops it (the engine takes the
 *  nearest spool and the confirm panel names it: `ams_guessed`), so only these remain: the AMS was not read, only
 *  the external spool is loaded (beambam sends to AMS trays 0..15), or the AMS was read after this slice. */
function unmappedText(): string {
  const ams = state.config?.ams ?? [];
  if (!ams.length) return "To send it to the printer, use my printer's AMS (Colours → Prints from), then slice again.";
  if (!ams.some((a) => a.slot >= 0 && a.slot <= 15)) {
    return "Only the external spool is loaded: load the filaments into the AMS and read it again to send this print.";
  }
  return "Slice again to send it to the printer with the spools just read.";
}

/** A small colour square (`.sw`). */
function swatch(colour: string): HTMLSpanElement {
  const e = h("span", { cls: "sw" });
  e.style.background = colour || "transparent";
  return e;
}

/** Local version: what the print file will print, each filament from its AMS spool, with "Start print" (the
 * only control in pokefit that starts the printer; beambam re-checks every spool before it starts). */
/** The confirm panel's line naming the filaments whose spool pokefit guessed (none loaded was close in colour). */
function guessedText(guessed: number[]): string {
  if (!guessed.length) return "";
  const which = guessed.length > 1 ? `filaments ${guessed.join(", ")}` : `filament ${guessed[0]}`;
  return `No loaded spool is close to the colour of ${which}: the nearest was picked. Check ` +
    `${guessed.length > 1 ? "them" : "it"} below (or load a closer spool and slice again) before Start print.`;
}

/** The bed temperature the print heats to: Bambu heats for the hottest filament (`bed_temperature_formula`
 *  by_highest_temp), so a PLA print with PETG eyes runs at the PETG's bed, not filament 1's. */
function bedTemp(plan: PrintPlan): string {
  const t = plan.filaments.map((f) => Number(f.bed_temp)).filter((x) => Number.isFinite(x) && x > 0);
  return t.length ? String(Math.max(...t)) : "?";
}

/**
 * `current.reprint`: a file made by "Print again" (Printer card history), not a slice of the open figure: the
 * panel goes in `current.box` and offers no re-slice (nozzle picks, track-switch ways), which would slice the figure.
 */
async function showPrintPlan(current: { file: string; slots: number[]; guessed?: number[]; notes?: string[];
  reprint?: boolean; box?: HTMLElement }): Promise<void> {
  if (confirmPanel && confirmPanel.busy > 0) {
    toast("Wait for the panel below: it is slicing again or sending the print.");
    return;
  }
  const slots = current.slots;
  const box = current.box ?? $("printPlan");
  box.replaceChildren(h("div", { cls: "muted", textContent: "Reading the print file…" }));
  let plan: PrintPlan;
  try {
    plan = await api.printPlan(current.file, slots);
  } catch (e) {
    box.replaceChildren(h("div", { cls: "err", textContent: (e as Error).message }));
    return;
  }
  let last: PrintPlan | null = plan;
  let fresh = true;                       // the panel's first plan is the one just read
  const session = state.session;
  const src: ConfirmSource = {
    ...(current.reprint ? {} : inletHooks(session)),
    seconds: () => last?.check?.seconds ?? null,
    pollMs: 6000,                         // `beambam status` alone takes ~2.6 s without its daemon
    nozzles: () => (current.reprint ? null : state.params.nozzles ?? null),
    renozzle: current.reprint ? undefined : async (nozzles, onTick) => {
      if (!session) throw new Error("Open the figure again first.");
      const p = state.params;        // the figure this panel is for, even if another opens meanwhile
      const before = p.nozzles ?? null;
      const gen = gate.gen;
      p.nozzles = nozzles;
      try {
        const res = await api.slice(session, p, false, (sec) => onTick(sec, "slicing"));
        if (!res.print_file) throw new Error([...res.auto.warnings, res.auto.error ?? "Bambu made no print file"].filter(Boolean).join("; "));
        plan = await api.printPlan(res.print_file.file, slots);
        current.file = res.print_file.file;          // "Send to printer…" again opens this one
      } catch (e) {
        gate.restoreNozzles(p, before, gen);
        throw e;
      }
      last = plan;
      fresh = true;
      return [`${plan.name} on the ${plan.plate} (bed ${bedTemp(plan)} °C). Each filament prints from:`,
        printCheckView(plan)];
    },
    async plan(s) {
      if (!(fresh && s && s.join() === slots.join())) last = await api.printPlan(current.file, s ?? slots);
      fresh = false;
      if (!last?.mapping) throw new Error(`Spool check unavailable: ${last?.mapping_error ?? "no answer"}`);
      return last.mapping;
    },
    // Left / Right only when beambam's plan names the nozzles the file was sliced on (it reads slice_info since
    // "plan-sliced-nozzles"): checked against the file itself, whichever beambam (CLI or daemon) answers.
    nozzlesKnown: (m) => planNamesSlicedNozzles(m, last?.filaments ?? []),
    trays: liveTrays,
    plate: () => state.config?.printer_plate ?? null,
    // The plan's digest: the local server plans again just before it starts and refuses a changed plan, so
    // accepting the warnings covers only the ones on screen.
    start: (s, accept, onTick, digest) => api.startPrint(current.file, s, onTick, accept, digest),
    note: (filament) => {
      const p = last?.filaments.find((x) => x.filament === filament)?.preset;
      return p ? `sliced as ${p.replace(/ @BBL.*$/, "")}` : "";
    },
  };
  openConfirm(src, slots, [
    `${plan.name} on the ${plan.plate} (bed ${bedTemp(plan)} °C). Each filament prints from:`,
    ...(guessedText(current.guessed ?? []) ? [guessedText(current.guessed ?? [])] : []),
    ...(current.notes ?? []),
    printCheckView(plan)],
  // Shown when the plan's nozzles do not match the file's (`nozzlesKnown`): an older beambam.
  ["Update beambam to choose each filament's nozzle here."], box);
}

/** beambam's check of the G-code before "Start print": time, weight, waste (purge + prime tower), nozzle swaps, its warnings. */
function printCheckView(plan: PrintPlan): HTMLElement {
  const c = plan.check;
  if (!c) return h("div", { cls: "muted", textContent: `File check unavailable: ${plan.check_error}` });
  const parts = [
    c.seconds != null ? formatDuration(c.seconds) : "",
    c.grams != null ? `${c.grams.toFixed(1)} g` : "",
    c.tool_changes != null ? `${c.tool_changes} tool changes` : "",
    c.waste_g != null ? `waste ${c.waste_g.toFixed(1)} g` + (c.tower_g != null
      ? ` (purge ${(c.purge_g ?? 0).toFixed(1)} g + prime tower ${c.tower_g.toFixed(1)} g)` : "") : "",
    c.nozzle_swaps != null ? `${c.nozzle_swaps} nozzle swaps` : "",
  ].filter(Boolean);
  const notes = [...c.warnings.map((w) => h("div", { cls: "warn-text", textContent: `⚠ ${w}` })),
    ...c.hints.map((t) => h("div", { cls: "muted", textContent: t }))];
  return h("div", { cls: "print-check" },
    h("div", { textContent: `File check (beambam, reads the file only): ${parts.join(" · ")}` }), ...notes);
}

/** The slicer has the final word on supports: replace the geometric estimate in the checklist. */
function applySlicerVerdict(res: SliceVariants): void {
  const rep = state.report;
  if (!rep || res.supports_needed === null) return;
  const c = rep.checks.find((x) => x.id === "supports");
  if (!c) return;
  const estimate = c.message;
  c.status = res.supports_needed ? "warn" : "pass";
  c.value = res.supports_needed ? "yes" : "no";
  c.message = res.supports_needed
    ? `Yes — Bambu auto supports add ${formatDuration(res.auto.support_seconds)} of support printing.`
    : `No — Bambu's auto supports generated none. (Geometry estimate: ${estimate.replace(/\.$/, "")}.)`;
  renderChecks(rep);
  rep.status = rep.checks.some((x) => x.status === "fail") ? "fail"
    : rep.checks.some((x) => x.status === "warn") ? "warn" : "pass";
  renderStatus(rep);
}

async function doExport(): Promise<void> {
  if (!state.session) return;
  const btn = $<HTMLButtonElement>("exportBtn");
  btn.disabled = true;
  busy(true, "Exporting…");
  // The last export's links go at once: until the new files are made, none is offered (an old one is easy to
  // take for the new one).
  $("exportOut").replaceChildren(h("div", { cls: "muted", textContent: "Making the files…" }));
  try {
    const res = await api.exportFiles(state.session, state.params);
    $("exportOut").replaceChildren(
      ...res.files.map((f) => h("a", { href: f.url, textContent: `⬇ ${f.name}`, download: f.name })),
      h("div", { cls: "muted", textContent: res.files[0]?.path
        ? `Also saved in ${res.files[0].path.replace(/[\\/][^\\/]+$/, "")}`
        : "Made in your browser: click each file to save it." }),
      ...(res.note ? [h("div", { cls: "err", textContent: res.note })] : []),
    );
  } catch (e) {
    $("exportOut").replaceChildren(h("div", { cls: "err", textContent: (e as Error).message }));
  } finally {
    btn.disabled = false;
    busy(false);
  }
}

async function compareSteel(): Promise<void> {
  if (!state.session) return;
  const btn = $<HTMLButtonElement>("steelCompare");
  btn.disabled = true;
  $("steelTable").replaceChildren(h("div", { cls: "muted", textContent:
    api.engineMode() === "browser" ? "Trying every steel disc and washer (about a minute in the browser)…" : "Trying every steel disc and washer (≈ 30 s)…" }));
  try {
    const rows: SteelRow[] = await api.steels(state.session, state.params);
    const best = rows.find((r) => r.pockets_on_steel)?.key;
    $("steelTable").replaceChildren(h("table", { cls: "tbl" },
      h("thead", {}, h("tr", {}, ...["steel disc / washer", "figure", "magnets", ""].map((t) => h("th", { textContent: t })))),
      h("tbody", {}, ...rows.map((r) => {
        const use = h("button", { cls: "btn", textContent: "Use" });
        use.addEventListener("click", () => {
          $<HTMLSelectElement>("steelSelect").value = r.key;
          state.params.steel = r.key;
          state.params.pockets = null;
          void runAnalyse();
        });
        const tr = h("tr", { cls: `${r.key === best ? "best" : ""} ${r.key === state.params.steel ? "current" : ""}` },
          h("td", { textContent: r.key }), h("td", { textContent: `${r.height_mm.toFixed(1)} mm` }),
          h("td", { textContent: { full: "on steel", partial: "half on steel", off: "off steel" }[r.steel] }),
          h("td", {}, use));
        tr.title = `${r.label}, on a ${r.floor_diameter.toFixed(1)} mm floor`;
        return tr;
      }))));
  } catch (e) {
    $("steelTable").replaceChildren(h("div", { cls: "err", textContent: (e as Error).message }));
  } finally {
    btn.disabled = false;
  }
}

// ------------------------------------------------------------------ events

function bind(): void {
  const fileInput = $<HTMLInputElement>("fileInput");
  fileInput.addEventListener("change", () => {
    const f = fileInput.files?.[0];
    if (f) void load((p) => api.loadFile(f, p), f.name, { file: f });
    fileInput.value = "";
  });
  const vp = $("viewport");
  const drop = $("drop");
  vp.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.remove("hidden"); drop.classList.add("over"); });
  vp.addEventListener("dragleave", () => { drop.classList.remove("over"); if (state.session) drop.classList.add("hidden"); });
  vp.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    const f = e.dataTransfer?.files?.[0];
    // A picture (official art, a photo of a print) is a colour reference, not a figure.
    if (f && f.type.startsWith("image/")) { void reference.useFile(f); if (state.session) drop.classList.add("hidden"); }
    else if (f) void load((p) => api.loadFile(f, p), f.name, { file: f });
    else if (state.session) drop.classList.add("hidden");
  });

  // "Bed": the print pose's bed view is the Print card's "Lies on the bed" block open: the chip opens or closes it
  // (expanding the card first) and shows whether the bed view is on.
  const bedBtn = $<HTMLButtonElement>("bedViewBtn");
  const poseBlock = $<HTMLDetailsElement>("poseBlock");
  const syncBed = (): void => bedBtn.setAttribute("aria-pressed", String(viewer.showingPrintPose));
  poseBlock.addEventListener("toggle", () => window.setTimeout(syncBed));
  bedBtn.addEventListener("click", () => {
    const card = poseBlock.closest<HTMLElement>(".card");
    if (card?.classList.contains("collapsed")) card.querySelector<HTMLButtonElement>(".card-toggle")?.click();
    poseBlock.open = !viewer.showingPrintPose;
    if (poseBlock.open) poseBlock.scrollIntoView({ block: "nearest", behavior: "smooth" });
    window.setTimeout(syncBed);
  });
  document.addEventListener("click", (e) => {
    if ((e.target as HTMLElement).closest?.(".card-toggle")) window.setTimeout(syncBed);
  });
  document.querySelectorAll<HTMLButtonElement>("[data-view]").forEach((b) =>
    b.addEventListener("click", () => viewer.view(b.dataset.view as "iso")));
  // The ball on or off (remembered): off shows the figure alone; Cut and Space only matter while it shows.
  const ballBtn = $<HTMLButtonElement>("ballBtn");
  sectionToggle(ballBtn, "view-ball", true, (on) => {
    ballBtn.setAttribute("aria-pressed", String(on));
    viewer.setBallVisible(on);
    for (const id of ["clipBtn", "spaceBtn"]) $<HTMLButtonElement>(id).disabled = !on;
  });
  const clip = $<HTMLButtonElement>("clipBtn");
  clip.addEventListener("click", () => {
    const on = clip.getAttribute("aria-pressed") !== "true";
    clip.setAttribute("aria-pressed", String(on));
    viewer.setClip(on);
  });
  const space = $<HTMLButtonElement>("spaceBtn");
  space.addEventListener("click", () => {
    const on = space.getAttribute("aria-pressed") !== "true";
    space.setAttribute("aria-pressed", String(on));
    viewer.setAllowedVisible(on);
  });

  const slider = $<HTMLInputElement>("scaleSlider");
  slider.addEventListener("input", () => {
    viewer.previewScale(+slider.value / 100);
    if (state.report) $("sumHeight").textContent = ((+slider.value / 100) * state.report.fit.unit_height).toFixed(1);
  });
  slider.addEventListener("change", () => {
    state.params.figure_scale = +slider.value / 100;
    void runAnalyse();
  });
  // A height typed here is remembered for the next figures too (it can be set before opening one).
  $<HTMLInputElement>("heightInput").addEventListener("change", (e) => {
    const mm = +(e.target as HTMLInputElement).value;
    if (!(mm >= 1 && mm <= 1000)) { toast("Height must be 1–1000 mm."); return; }
    state.params.figure_height = mm;
    state.params.figure_scale = null;
    void runAnalyse();
  });
  // Scale %: any size, not limited by the slider or the largest fit (a flexi's tail curls, so the fit can't judge it).
  $<HTMLInputElement>("scaleInput").addEventListener("change", (e) => {
    const pct = +(e.target as HTMLInputElement).value;
    if (!(pct > 0 && pct <= 1000)) { toast("Scale must be over 0 and at most 1000 %."); return; }
    state.params.figure_scale = pct / 100;
    void runAnalyse();
  });
  $<HTMLInputElement>("flexiGap").addEventListener("change", (e) => {
    const mm = +(e.target as HTMLInputElement).value;
    if (!(mm >= 0 && mm <= 2)) { toast("Joint clearance must be 0–2 mm."); return; }
    state.params.flexi_gap = mm;
    void runAnalyse();
  });
  $<HTMLInputElement>("flexiWall").addEventListener("change", (e) => {
    const mm = +(e.target as HTMLInputElement).value;
    if (!(mm >= 0 && mm <= 2)) { toast("Link thickness must be 0–2 mm."); return; }
    state.params.flexi_wall = mm;
    void runAnalyse();
  });
  $("maxBtn").addEventListener("click", () => {
    state.params.figure_scale = null;
    state.params.figure_height = null;
    if (!state.report) $<HTMLInputElement>("heightInput").value = "";
    state.params.pockets = null;
    void runAnalyse();
  });

  /** A preset ball (print scale) or a custom inner diameter in mm. */
  const setBall = (scale: number, diameter: number | null): void => {
    state.params.ball_scale = scale;
    state.params.ball_diameter = diameter;
    state.params.figure_scale = null;
    state.params.pockets = null;
    void runAnalyse();
  };
  $<HTMLSelectElement>("ballSelect").addEventListener("change", (e) => {
    const sel = e.target as HTMLSelectElement;
    const custom = sel.value === "custom";
    $("ballCustomRow").hidden = !custom;
    if (custom) {
      const inp = $<HTMLInputElement>("ballCustom");
      inp.value = (state.report?.ball.inner_diameter ?? 44.2).toFixed(1);
      inp.focus();
    } else setBall(+sel.value, null);
  });
  $<HTMLInputElement>("ballCustom").addEventListener("change", (e) => {
    const v = +(e.target as HTMLInputElement).value;
    if (v >= 15 && v <= 300) setBall(state.params.ball_scale, v);
    else toast("Inner diameter must be between 15 and 300 mm.");
  });
  $<HTMLSelectElement>("steelSelect").addEventListener("change", (e) => {
    const sel = e.target as HTMLSelectElement;
    $("steelCustomRow").hidden = sel.value !== "custom";
    if (sel.value === "custom") return;
    state.params.steel = sel.value;
    state.params.pockets = null;
    void runAnalyse();
  });
  $("wApply").addEventListener("click", () => {
    const od = +$<HTMLInputElement>("wOd").value;
    const id = +$<HTMLInputElement>("wId").value;
    const t = +$<HTMLInputElement>("wT").value;
    if (!(od > id && id >= 0 && t > 0)) { toast("Steel needs a diameter > hole ≥ 0 (0 = a solid disc) and a thickness > 0."); return; }
    const key = `${od},${id},${t}`;
    const sel = $<HTMLSelectElement>("steelSelect");
    if (![...sel.options].some((o) => o.value === key)) {
      sel.insertBefore(h("option", { value: key, textContent: `custom ${od} × ${id} × ${t} mm` }), sel.lastElementChild);
    }
    sel.value = key;
    $("steelCustomRow").hidden = true;
    state.params.steel = key;
    state.params.pockets = null;
    void runAnalyse();
  });
  // Shape for the ball (conform): any change reshapes the figure; runAnalyse reloads the preview.
  $<HTMLSelectElement>("bendSelect").addEventListener("change", (e) => {
    const v = (e.target as HTMLSelectElement).value;
    state.params.bend = v === "auto" ? null : +v;
    state.params.figure_scale = null;
    state.params.pockets = null;
    void runAnalyse();
  });
  for (const [id, key, lo, hi] of [["flatDepth", "flat_depth", 0, 5], ["flatFill", "flat_fill", 0, 10]] as const) {
    $<HTMLInputElement>(id).addEventListener("change", (e) => {
      const v = +(e.target as HTMLInputElement).value;
      if (!(v >= lo && v <= hi)) { toast(`Must be ${lo}–${hi} mm.`); return; }
      state.params[key] = v;
      state.params.pockets = null;
      void runAnalyse();
    });
  }
  // Paint depth only changes the exported/sliced settings, so no re-analyse.
  $<HTMLSelectElement>("paintDepth").addEventListener("change", (e) => {
    const v = (e.target as HTMLSelectElement).value;
    state.params.paint_depth = v === "" ? null : +v;
    remember();
  });
  // The inside's filament: export/slice settings only, like the paint depth. Its list follows the palette.
  const core = $<HTMLSelectElement>("coreSelect");
  for (const ev of ["focus", "pointerdown"]) core.addEventListener(ev, () => syncCore());
  core.addEventListener("change", () => { state.params.core_filament = core.value === "" ? null : +core.value; });
  // Strengthen thin parts: reshapes the figure (like the conform step), so size and pockets are found again.
  $<HTMLSelectElement>("strengthenSelect").addEventListener("change", (e) => {
    state.params.strengthen = +(e.target as HTMLSelectElement).value;
    state.params.figure_scale = null;
    state.params.pockets = null;
    void runAnalyse();
  });
  // Simplify: a level, the slider (a share of the file's triangles) or a typed count (simplify.ts).
  document.querySelectorAll<HTMLButtonElement>("#simplifyLevel button").forEach((b) =>
    b.addEventListener("click", () =>
      setSimplify(LEVELS.find((l) => l.name === b.dataset.level)?.share ?? null)));
  const simpSlider = $<HTMLInputElement>("simplifySlider");
  simpSlider.addEventListener("input", () => showSimplify(sliderBudget(+simpSlider.value), true));
  simpSlider.addEventListener("change", () => setSimplify(sliderBudget(+simpSlider.value)));
  $<HTMLInputElement>("simplifyAuto").addEventListener("change", (e) => {
    state.params.simplify_auto = (e.target as HTMLInputElement).checked;
    remember();
  });
  $<HTMLInputElement>("simplifyCount").addEventListener("change", (e) =>
    setSimplify(countBudget(+(e.target as HTMLInputElement).value, fileFaces)));
  $("simplifyTicks").replaceChildren(...[...LEVELS.map((l) => shareToSlider(l.share)), SLIDER_MAX].map((v) =>
    Object.assign(document.createElement("option"), { value: String(v) })));
  // Specks: only colours change (the shape work is reused), so the preview recolours and the analysis is quick.
  $<HTMLSelectElement>("despeckleSelect").addEventListener("change", (e) => {
    state.params.despeckle = +(e.target as HTMLSelectElement).value;
    if (state.params.paint?.length) void refreshFigure();
    void runAnalyse();
  });
  // Fill where: round the steel disc (automatic) or a circle the user places under the body.
  $<HTMLSelectElement>("fillWhere").addEventListener("change", (e) => {
    const area = (e.target as HTMLSelectElement).value as FillArea;
    const rep = state.report;
    const placed = area === "circle" || area === "shape";
    if (placed && !rep) {
      toast(`Open a figure first: the ${area} is placed under it.`);
      syncFillCircle();
      return;
    }
    if (area !== "steel" && state.params.flat_fill <= 0) {
      state.params.flat_fill = 2.5;
      $<HTMLInputElement>("flatFill").value = "2.5";
      toast("Fill gaps up to was 0 mm (nothing filled): set to 2.5 mm.");
    }
    if (area === "shape" && !state.params.fill_shape) {
      drawFillShape(true);       // analysed once the outline is drawn
      return;
    }
    underside.setDrawing(false);
    if (area === "circle" && rep && !state.params.fill_circle) {
      const s = rep.fit.scale || rep.fit.max_scale;
      const d = state.params.flat_base ?? rep.ball.steel.od;
      // Starts centred on the steel, as wide as the flat base.
      state.params.fill_circle = { x: +(rep.underside.ring.x / s).toFixed(4), y: +(rep.underside.ring.y / s).toFixed(4),
        d: +(d / s).toFixed(4) };
    }
    state.params.fill_area = area;
    state.params.pockets = null;
    syncFillCircle();
    void runAnalyse();
  });
  $("fillDraw").addEventListener("click", () => drawFillShape(!underside.drawing));
  $<HTMLInputElement>("fillCircleD").addEventListener("change", (e) => {
    const mm = +(e.target as HTMLInputElement).value;
    const fc = state.params.fill_circle;
    const s = state.report?.fit.scale;
    if (!fc || !s) return;
    if (!(mm >= 1 && mm <= 60)) { toast("Circle Ø must be 1–60 mm."); return; }
    state.params.fill_circle = { ...fc, d: +(mm / s).toFixed(4) };
    state.params.pockets = null;
    void runAnalyse();
  });
  $("resetPrefs").addEventListener("click", () => {
    clearPrefs(prefStore);
    const keep = state.params;
    state.params = { ...defaults, object_id: keep.object_id, slot: keep.slot, process: keep.process, rotate_x: keep.rotate_x,
      rotate_y: keep.rotate_y, rotate_z: keep.rotate_z, filament_map: keep.filament_map, colours: keep.colours,
      paint: keep.paint, texture_colours: keep.texture_colours, texture_details: keep.texture_details };
    syncControls();
    toast("Settings reset to the defaults.");
    void runAnalyse();
  });
  $<HTMLInputElement>("flatD").addEventListener("change", (e) => {
    const raw = (e.target as HTMLInputElement).value.trim();
    const v = +raw;
    if (raw !== "" && !(v >= 0 && v <= 60)) { toast("Flat base Ø must be 0–60 mm (blank = the steel's)."); return; }
    state.params.flat_base = raw === "" ? null : v;
    state.params.pockets = null;
    void runAnalyse();
  });
  $<HTMLInputElement>("floorD").addEventListener("change", (e) => {
    const raw = (e.target as HTMLInputElement).value.trim();
    const v = +raw;
    if (raw !== "" && !(v >= 0 && v <= 60)) { toast("Flat floor Ø must be 0–60 mm (blank = the best for this figure)."); return; }
    state.params.floor_diameter = raw === "" ? null : v;
    state.params.figure_scale = null;
    state.params.pockets = null;
    void runAnalyse();
  });
  $<HTMLInputElement>("clearanceInput").addEventListener("change", (e) => {
    const v = +(e.target as HTMLInputElement).value;
    if (v >= 0) { state.params.clearance = v; state.params.figure_scale = null; void runAnalyse(); }
  });
  /** Print the joined figure as its pieces (same fit and colours; only the print file changes). */
  $<HTMLInputElement>("joinApart").addEventListener("change", (e) => {
    state.params.join_apart = (e.target as HTMLInputElement).checked;
    $("sliceOut").replaceChildren();          // a slice of the other layout
    $("exportOut").replaceChildren();
    void runAnalyse();
  });
  /** Printed apart: which piece the next slice / export / print is (the fit and paint stay as they are). */
  $<HTMLSelectElement>("pieceSelect").addEventListener("change", (e) => {
    state.params.print_piece = +(e.target as HTMLSelectElement).value;
    state.params.print_turn = null;           // a turn chosen for one piece is not the other's
    pose.reset();
    $("sliceOut").replaceChildren();          // a slice of the other piece
    $("exportOut").replaceChildren();
    void runAnalyse();
  });
  /** A plate of pieces: one after another (by object) or together by layer. The pose model and slice follow. */
  $<HTMLSelectElement>("plateSelect").addEventListener("change", (e) => {
    state.params.one_plate = (e.target as HTMLSelectElement).value as "by object" | "by layer" | "spliced";
    pose.reset();
    $("sliceOut").replaceChildren();          // sliced the other way
    void runAnalyse();
  });
  /** Copies on the plate: only the print file changes (the analysis is for one figure), so just the slice is stale. */
  $<HTMLInputElement>("copiesInput").addEventListener("change", (e) => {
    const input = e.target as HTMLInputElement;
    const n = Math.max(1, Math.min(16, Math.round(Number(input.value) || 1)));
    input.value = String(n);
    state.params.copies = n;
    $("sliceOut").replaceChildren();
  });
  /** Join the file's pieces into the figure, or leave them apart: another shape, so paint and pockets start over. */
  $<HTMLInputElement>("joinPieces").addEventListener("change", async (e) => {
    state.params.join = (e.target as HTMLInputElement).checked ? null : [];
    colorize.reset();
    state.params.limbs = null;
    reshape.reset();
    state.params.figure_scale = null;
    state.params.pockets = null;
    $("exportOut").replaceChildren();
    $("sliceOut").replaceChildren();
    await refreshFigure();
    void runAnalyse();
  });
  $<HTMLSelectElement>("objectSelect").addEventListener("change", async (e) => {
    state.params.object_id = (e.target as HTMLSelectElement).value;
    state.params.join = null;
    colorize.reset();                       // paint refers to triangles of the previous figure
    state.params.limbs = null;               // ... and so do reshaped limbs
    reshape.reset();
    state.params.figure_scale = null;
    state.params.pockets = null;
    state.params.filament_map = null;
    $("exportOut").replaceChildren();        // those files are the other figure
    $("sliceOut").replaceChildren();
    await refreshFigure();
    void runAnalyse();
  });
  /** New orientation: reset size and pockets, reload the preview, re-analyse. */
  const rotate = async (x: number, y: number, z: number): Promise<void> => {
    const norm = (a: number): number => +(((a % 360) + 360) % 360).toFixed(3);
    state.params.rotate_x = norm(x);
    state.params.rotate_y = norm(y);
    state.params.rotate_z = norm(z);
    state.params.figure_scale = null;
    state.params.pockets = null;
    await refreshFigure();
    void runAnalyse();
  };
  document.querySelectorAll<HTMLButtonElement>("[data-rot]").forEach((b) =>
    b.addEventListener("click", () => {
      const p = state.params;
      const ax = b.dataset.rot;
      void rotate(p.rotate_x + (ax === "x" ? 90 : 0), p.rotate_y + (ax === "y" ? 90 : 0), p.rotate_z + (ax === "z" ? 90 : 0));
    }));
  $("rotReset").addEventListener("click", () => void rotate(0, 0, 0));
  for (const id of ["rotX", "rotY", "rotZ"]) {
    $<HTMLInputElement>(id).addEventListener("change", () => {
      const v = (k: string): number => +$<HTMLInputElement>(k).value || 0;
      void rotate(v("rotX"), v("rotY"), v("rotZ"));
    });
  }
  $<HTMLInputElement>("ballModelInput").addEventListener("change", async (e) => {
    const inp = e.target as HTMLInputElement;
    const f = inp.files?.[0];
    inp.value = "";
    if (!f) return;
    busy(true, `Reading ${f.name}…`);
    try {
      $("ballModelInfo").textContent = `✓ ${await api.setBallModel(f)} — exports include the shell`;
    } catch (err) {
      toast(`Not the ball model: ${(err as Error).message}`);
    } finally {
      busy(false);
    }
  });
  $<HTMLInputElement>("refInput").addEventListener("change", async (e) => {
    const inp = e.target as HTMLInputElement;
    const f = inp.files?.[0];
    inp.value = "";
    if (!f) return;
    busy(true, `Reading ${f.name}…`);
    try {
      state.config = await api.setReference(f);
      renderSlots(state.config);
      renderPrinter(state.config);
      state.params.filament_map = null;
      if (state.session) await runAnalyse();
    } catch (err) {
      toast((err as Error).message);
    } finally {
      busy(false);
    }
  });
  document.querySelectorAll<HTMLButtonElement>("#magnetCount button").forEach((b) =>
    b.addEventListener("click", () => {
      const n = +(b.dataset.n ?? 2);
      if (n === state.params.magnets) return;
      state.params.magnets = n;
      state.params.pockets = null;          // a new count is placed automatically
      void runAnalyse();
    }));
  document.querySelectorAll<HTMLButtonElement>("#seatMode button").forEach((b) =>
    b.addEventListener("click", () => {
      const seat = b.dataset.seat === "raised" ? "raised" : "steel";
      if (seat === state.params.pocket_seat) return;
      state.params.pocket_seat = seat;
      void runAnalyse();                    // hand-placed pockets keep their XY; their seats follow the mode
    }));
  for (const [id, key] of POCKET_INPUTS) {
    $<HTMLInputElement>(id).addEventListener("change", (e) => {
      const inp = e.target as HTMLInputElement;
      const v = +inp.value;
      if (!(v >= +inp.min && v <= +inp.max)) { toast(`${key.replace("pocket_", "").replace("_", " ")} must be ${inp.min}–${inp.max} mm.`); return; }
      state.params[key] = v;
      void runAnalyse();
    });
  }
  $("autoPockets").addEventListener("click", () => { state.params.pockets = null; void runAnalyse(); });
  $<HTMLSelectElement>("slotSelect").addEventListener("change", (e) => {
    state.params.slot = +(e.target as HTMLSelectElement).value;
    staleIfChanged();
  });
  bindPrintSettings({
    params: () => state.params,
    config: () => state.config,
    changed: (reanalyse) => {
      remember();
      sliceStale("Print settings changed: Slice again to print with them.");
      if (state.config) renderPrinter(state.config);          // the plate line compares the chosen plate
      if (reanalyse && state.session) void runAnalyse();      // layer height feeds the islands check
    },
  });
  $<HTMLSelectElement>("processSelect").addEventListener("change", (e) => {
    state.params.process = (e.target as HTMLSelectElement).value || null;
    showPrintSettings(state.params, state.config);   // "project's (…)" and the thin-line note follow the preset
    if (state.session) void runAnalyse();     // layer height feeds the islands check
  });
  // The printer's AMS (local engine with beambam): match colours to what is loaded.
  const printer = async (clear: boolean): Promise<void> => {
    busy(true, clear ? "Forgetting the printer's filaments…" : "Reading the printer's AMS…");
    try {
      state.config = await api.readPrinter(clear);
      renderPrinter(state.config);
      state.params.filament_map = null;
      if (state.session) await runAnalyse();
    } catch (err) {
      toast((err as Error).message);
    } finally {
      busy(false);
    }
  };
  $("amsBtn").addEventListener("click", () => void printer(false));
  printerCard = new PrinterCard($<HTMLButtonElement>("watchBtn"), $("printerStatus"), $<HTMLImageElement>("camView"), {
    row: $("printControls"), pause: $<HTMLButtonElement>("pauseBtn"), stop: $<HTMLButtonElement>("stopBtn"),
    confirm: $<HTMLButtonElement>("stopYes"), keep: $<HTMLButtonElement>("stopKeep"),
  });
  // Print history (local version: the server reads it through the beambam CLI; shown by renderPrinter).
  initHistory($<HTMLDetailsElement>("historyFold"), $("historyList"), {
    trays: () => state.config?.ams ?? [],
    freshTrays: liveTrays,
    send: (file, slots, guessed, notes, box) => void showPrintPlan({ file, slots, guessed, notes, reprint: true, box }),
  });
  $("amsClear").addEventListener("click", () => void printer(true));
  // The same switch beside the slot map: read the AMS, or go back to the project's slots.
  $("slotSourceBtn").addEventListener("click", () => void printer(Boolean(state.config?.ams.length)));
  $("beambamBtn").addEventListener("click", () => void linkBeambam(!state.config?.beambam, false));
  for (const id of ["beambamUrl", "beambamToken"]) {
    $(id).addEventListener("keydown", (e) => {
      if ((e as KeyboardEvent).key === "Enter") void linkBeambam(true, false);
    });
  }
  $("beambamUrl").addEventListener("input", showLinkHelp);
  // Recolour the figure with the matched filaments' colours (what will actually print).
  $("snapColours").addEventListener("click", () => {
    const rep = state.report;
    if (!rep) return;
    const cols = [...(rep.object.colours ?? [])];
    for (const m of rep.import_map) if (!m.new && m.target_colour && m.source <= cols.length) cols[m.source - 1] = m.target_colour.slice(0, 7);
    state.params.colours = cols;
    void refreshFigure().then(runAnalyse);
  });

  // Photos -> 3D (local engine with ComfyUI): a dialog of view photos, then a long job.
  const photosDlg = $("photos");
  const showPhotos = (on: boolean): void => { photosDlg.hidden = !on; };
  $("photosBtn").addEventListener("click", () => showPhotos(true));
  $("photosClose").addEventListener("click", () => showPhotos(false));
  photosDlg.addEventListener("click", (e) => { if (e.target === photosDlg) showPhotos(false); });
  // Generation options: one control per GenOptions field; "Defaults" puts the engine's back.
  const genIds: Record<keyof api.GenOptions, string> = {
    seed: "genSeed", faces: "genFaces", detail: "genDetail", remesh: "genRemesh",
    smooth: "genSmooth", steps: "genSteps", texture: "genTexture", model: "genModel",
    guidance: "genGuidance", tex_guidance: "genTexGuidance", shift: "genShift", sampler: "genSampler",
    min_piece: "genMinPiece",
  };
  const genOptions = (): api.GenOptions => {
    const o: Record<string, number | string> = { ...api.GEN_DEFAULTS };
    for (const [k, id] of Object.entries(genIds) as [keyof api.GenOptions, string][]) {
      const raw = $<HTMLInputElement>(id).value;
      // Text options (the model) stay text; the rest are numbers.
      if (typeof api.GEN_DEFAULTS[k] === "string") o[k] = raw;
      else if (Number.isFinite(Number(raw))) o[k] = Number(raw);
    }
    o.seed = Math.max(0, Math.round(Number(o.seed)));
    return o as unknown as api.GenOptions;
  };
  // Range inputs show their value beside the label (<span id="<input id>Val">).
  const rangeIds = ["genSmooth", "genGuidance", "genTexGuidance", "genShift"];
  const showRange = (id: string): void => { $(`${id}Val`).textContent = $<HTMLInputElement>(id).value; };
  for (const id of rangeIds) $(id).addEventListener("input", () => showRange(id));
  $("genReset").addEventListener("click", () => {
    for (const [k, id] of Object.entries(genIds) as [keyof api.GenOptions, string][]) {
      $<HTMLInputElement>(id).value = String(api.GEN_DEFAULTS[k]);
    }
    for (const id of rangeIds) showRange(id);
    $<HTMLInputElement>("genPhotoColour").checked = true;
  });
  $("photosGo").addEventListener("click", () => {
    const pick = (id: string): File | undefined => $<HTMLInputElement>(id).files?.[0];
    const any = pick("photoAny");
    const photos = { front: pick("photoFront"), left: pick("photoLeft"), back: pick("photoBack"), right: pick("photoRight"),
      photo: any };
    const noisy = [...($<HTMLInputElement>("photoNoisy").files ?? [])];
    if (!photos.front && !any && !noisy.length) {
      toast("Add a front photo (the pose the figure gets), one photo from any angle, or ordinary photos to clean up.");
      return;
    }
    if (noisy.length > 3) toast("Only the first 3 ordinary photos are used.");
    const mirror = $<HTMLInputElement>("photoMirror").checked;
    showPhotos(false);
    void load(async () => {
      const res = await api.photosToFigure(photos, mirror, (s, what) => {
        $("busyText").textContent = `Making the figure from photos (${Math.round(s)} s): ${what || "working"}…`;
      }, genOptions(), $<HTMLInputElement>("genPhotoColour").checked, noisy, $<HTMLInputElement>("photoPose").checked);
      // A one-photo model is turned to face front (imageto3d.facing_front): say so, and when it is unsure.
      const facing = res.photos?.facing;
      if (facing && facing.turn_deg) toast(`The figure was ${facing.note}.`);
      return res;
    }, `${(photos.front ?? any ?? noisy[0])?.name ?? "photo"} (from photos)`);
  });

  // About panel: ✕, Escape or a click outside the text closes it; /#about opens it directly.
  const about = $("about");
  const showAbout = (on: boolean): void => {
    about.hidden = !on;
    $("aboutBtn").setAttribute("aria-expanded", String(on));
    if (on) $("aboutClose").focus();
  };
  $("aboutBtn").addEventListener("click", () => showAbout(about.hidden));
  $("aboutClose").addEventListener("click", () => showAbout(false));
  about.addEventListener("click", (e) => { if (e.target === about) showAbout(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!about.hidden) showAbout(false);
    if (!photosDlg.hidden) showPhotos(false);
  });
  if (location.hash === "#about") showAbout(true);
  $("sliceBtn").addEventListener("click", () => void doSlice());
  $("exportBtn").addEventListener("click", () => void doExport());
  $("shareBtn").addEventListener("click", () => void copyShareLink());
  // Recent (projects.ts): the header button opens the list; Close, Escape or a click elsewhere closes it.
  const recent = $("recentPanel");
  $("recentBtn").addEventListener("click", () => { showRecent(recent.hidden); if (!recent.hidden) void renderRecent(); });
  $("recentClose").addEventListener("click", () => showRecent(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !recent.hidden) showRecent(false); });
  document.addEventListener("pointerdown", (e) => {
    const t = e.target as Node;
    if (!recent.hidden && !recent.contains(t) && !$("recentBtn").contains(t)) showRecent(false);
  });
  // The open figure's fit is saved as it changes, and when the page is hidden (tab switched, closed).
  window.setInterval(() => void saveProject(), 3000);
  document.addEventListener("visibilitychange", () => { if (document.hidden) void saveProject(); });
  window.addEventListener("pagehide", () => void saveProject());
  $("steelCompare").addEventListener("click", () => void compareSteel());
}

makeCollapsible($("panel"));
$("slotMapSummary").addEventListener("click", () => openSlotMap(true));
// The Export card's link to "Prints from" unfolds it.
document.querySelector<HTMLAnchorElement>('a[href="#slotMapBox"]')?.addEventListener("click", () => openSlotMap(true));
bind();
colorize.render();
void renderRecent();
void init();
