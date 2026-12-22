/**
 * Typed client for the pokefit engine. Two back ends, same calls:
 *   - "local":   the Python server (`python -m pokefit serve`), with Bambu slicing;
 *   - "browser": the same Python engine in a Web Worker (Pyodide), as on pokefit.party.
 * The local server is used whenever the page is served by it (/api/config answers JSON).
 * In the browser, the printer calls (read the AMS, slice, print) go to a beambam daemon on the user's own
 * device once they connect to it (`connectBeambam`, ./beambam.ts).
 * Every call rejects with the engine's error text.
 */
import type {
  WeakReport, HistoryTask, PrintHistory, ReprintCopy, ReprintResult, ReprintSource,
  InletAdvice, PoseFace, PoseReply, PoseSearchProgress, SavingsReply, Turn,
  ColourPiece, Config, SplitGroups, SplitResult, ExportResponse, Job, LoadResponse, Params, PickRequest, PickResult, PrepareResult, PreviewFaces, PrintMapping, PrintPlan, PrintProgress, RegionView, Report, LimbRegion, SliceVariants, SteelRow,
} from "./types";
import { versioned } from "./version";
import * as bb from "./beambam";
import { browserStore } from "./prefs";

export type Mode = "local" | "browser";
let mode: Mode = "browser";
/** Settles once `getConfig` has chosen the back end. The file input works from the first paint, before
 * /api/config answers: a figure opened then must not load in the worker while every later call goes to the
 * server (which has never seen that session: "Unknown session" and no figure). */
let decide: () => void = () => {};
const decided = new Promise<void>((resolve) => { decide = resolve; });

// ------------------------------------------------------------------ local server (HTTP)

async function check(res: Response): Promise<Response> {
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { error?: string };
      if (body.error) msg = body.error;
    } catch {
      /* non-JSON error body: keep the status text */
    }
    throw new Error(msg);
  }
  return res;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const res = await check(
    await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  );
  return (await res.json()) as T;
}

// ------------------------------------------------------------------ browser engine (Web Worker)

let worker: Worker | null = null;
let nextId = 1;
const pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>();
const statusListeners = new Set<(text: string) => void>();
let lastStatus = "";

/** Follow the browser engine's start-up ("ready" once it can take calls). */
export function onEngineStatus(cb: (text: string) => void): void {
  statusListeners.add(cb);
  if (lastStatus) cb(lastStatus);
}

function startWorker(): Worker {
  if (worker) return worker;
  worker = new Worker(versioned(new URL("worker.js", location.href)), { type: "module" });
  worker.onmessage = (ev: MessageEvent): void => {
    const d = ev.data as { id?: number; ok?: boolean; result?: unknown; error?: string; status?: string };
    if (d.status !== undefined) {
      lastStatus = d.status;
      statusListeners.forEach((cb) => cb(d.status!));
      return;
    }
    const p = pending.get(d.id!);
    if (!p) return;
    pending.delete(d.id!);
    if (d.ok) p.resolve(d.result);
    else p.reject(new Error(d.error ?? "engine error"));
  };
  worker.onerror = (ev): void => {
    const msg = `engine crashed: ${ev.message || "unknown error"}`;
    lastStatus = `failed: ${msg}`;
    statusListeners.forEach((cb) => cb(lastStatus));
    pending.forEach((p) => p.reject(new Error(msg)));
    pending.clear();
  };
  return worker;
}

function call<T>(fn: string, args: unknown[] = [], transfer: Transferable[] = []): Promise<T> {
  const w = startWorker();
  const id = nextId++;
  return new Promise<T>((resolve, reject) => {
    pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
    w.postMessage({ id, fn, args }, transfer);
  });
}

const json = <T>(s: unknown): T => JSON.parse(s as string) as T;

// ------------------------------------------------------------------ public API

export function engineMode(): Mode {
  return mode;
}

// ------------------------------------------------------------------ beambam daemon link (browser engine)

let link: bb.Link = bb.readLink(browserStore());

/** Where the beambam daemon is and whether the user connected to it (remembered in this browser). */
export function beambamLink(): bb.Link {
  return { ...link };
}

/** Printer calls go to the beambam daemon (the site, connected), not the local server. */
export function viaDaemon(): boolean {
  return mode === "browser" && link.enabled;
}

const linked = (cfg: Config): Config => ({ ...cfg, printer_link: true, beambam: link.url });

/** Connect to the beambam daemon at `url` (with its access token, for one on another machine): read the
 * printer's spools and match colours to them. Matching runs in the engine, so a connect made while the engine is
 * still starting (the reconnect on page load) waits for it; `onWait` then gets the engine's start-up status, so
 * the page can say what the wait is (beambam itself answers in milliseconds). */
export async function connectBeambam(url: string, token = "",
  onWait?: (engine: string, spools: string[]) => void): Promise<Config> {
  if (mode !== "browser") throw new Error("The local version reaches beambam itself.");
  const t = token.trim();
  const next: bb.Link = { url: bb.normaliseUrl(url), enabled: true, ...(t ? { token: t } : {}) };
  // Both from beambam in one round trip (`health` never throws; a 401 or no report fails `readState`).
  const [st, hp] = await Promise.all([bb.readState(next), bb.health(next)]);
  const spools = bb.loadedSpools(st);          // listed now: beambam answered; the matching waits for the engine
  const waiting = (s: string): void => {
    if (s !== "ready" && !s.startsWith("failed")) onWait?.(s, spools);
  };
  if (onWait && lastStatus !== "ready") {
    statusListeners.add(waiting);
    waiting(lastStatus);
  }
  let cfg: Config;
  try {
    cfg = json<Config>(await call("setPrinter", [JSON.stringify(st)]));
  } finally {
    statusListeners.delete(waiting);
  }
  daemonHealth = hp;
  link = next;
  bb.writeLink(browserStore(), link);
  return linked(cfg);
}

/** The connected daemon's `/healthz` (capabilities, signing, Bambu Connect; beambam.ts `health`). */
let daemonHealth: bb.Health = { capabilities: [], signing: null, bambuConnect: null };

/** The live view through beambam (the site, connected): its MJPEG response, for `readMjpeg`. */
export async function daemonCamera(signal: AbortSignal): Promise<Response> {
  if (!viaDaemon()) throw new Error("Watching the printer needs beambam: connect to it under Print.");
  if (!daemonCan("camera")) throw new Error("this beambam cannot show the camera: update it and start the daemon with --camera");
  return bb.camera(link, signal);
}

export function daemonCan(capability: string): boolean {
  return viaDaemon() && daemonHealth.capabilities.includes(capability);
}

/** Whether the connected daemon can sign a print start itself (`beambam key`), or null if it does not say. When it
 * cannot, Bambu Connect is the way to print with the user's Bambu login. */
export function daemonSigning(): { ready: boolean; problem: string } | null {
  return viaDaemon() ? daemonHealth.signing : null;
}

/** Whether the connected daemon can hand a file to Bambu Connect: '' when it can (installed and supported), a
 * reason when it cannot, null from a beambam without it. */
export function daemonConnectProblem(): string | null {
  return viaDaemon() ? daemonHealth.bambuConnect : null;
}

/** Hand a daemon-side sliced `file` to Bambu Connect on the daemon's machine (the user's Bambu login, no signing
 * key). Resolves with the `bambu-connect://` URL opened. */
export function daemonConnect(file: string, name?: string): Promise<string> {
  if (!viaDaemon()) return Promise.reject(new Error("Not connected to beambam: connect under Print first."));
  return bb.connect(link, file, name);
}

/** Stop using the daemon (and the spools read from it). */
export async function disconnectBeambam(): Promise<Config> {
  link = { url: link.url, enabled: false };           // the token is forgotten with the link
  daemonHealth = { capabilities: [], signing: null, bambuConnect: null };
  bb.writeLink(browserStore(), link);
  return json<Config>(await call("setPrinter", [""]));
}

/** The figure sliced by the daemon's Bambu Studio, ready for `daemonPlan` / `daemonPrint`. */
export interface DaemonSliceResult extends bb.DaemonSlice {
  /** The print file's name. */
  name: string;
  /** The AMS slot each filament was matched to (null: the printer's AMS was not read). */
  ams_slots: number[] | null;
  /** Filaments (1-based) whose slot is pokefit's guess: no loaded spool was close to their colour. */
  ams_guessed: number[];
  /** Material swaps and mixes to know of before Start print (`SpoolPlan.notes`). */
  ams_notes: string[];
}

/** Build the print project in the engine and have the daemon slice it. */
export async function sliceOnPrinter(session: string, params: Params,
  onTick?: (seconds: number, what: string) => void): Promise<DaemonSliceResult> {
  if (!viaDaemon()) throw new Error("Connect to beambam first.");
  const [resJson, files] = await call<[string, [string, Uint8Array][]]>("printProject", [session, JSON.stringify(params)]);
  const res = JSON.parse(resJson) as { name: string; ams_slots: number[] | null; ams_guessed?: number[];
    ams_notes?: string[] };
  const [name, bytes] = files[0];
  onTick?.(0, "sending to beambam");
  const sliced = await bb.slice(link, name, bytes, onTick);
  return { ...sliced, name: sliced.file.split("/").pop() ?? name, ams_slots: res.ams_slots,
    ams_guessed: res.ams_guessed ?? [], ams_notes: res.ams_notes ?? [] };
}

/** beambam's filament -> tray plan of a daemon-side print file (`slots` null: beambam chooses). */
export function daemonPlan(file: string, slots: number[] | null): Promise<PrintMapping> {
  if (!viaDaemon()) return Promise.reject(new Error("Not connected to beambam: connect under Print first."));
  return bb.plan(link, file, slots);
}

/** START THE PRINT through the daemon (the user's explicit "Start print"). */
export function daemonPrint(file: string, slots: number[], acceptWarnings: boolean,
  onTick?: (seconds: number, what: string) => void, digest?: string): Promise<string> {
  if (!viaDaemon()) return Promise.reject(new Error("Not connected to beambam: connect under Print first."));
  return bb.print(link, file, slots, acceptWarnings, onTick, digest);
}

/** Engine configuration: steels, filament slots, slicer availability. Decides local vs browser. */
export async function getConfig(): Promise<Config> {
  try {
    const res = await fetch("/api/config", { headers: { Accept: "application/json" } });
    if (res.ok && (res.headers.get("content-type") ?? "").includes("json")) {
      mode = "local";
      decide();
      return (await res.json()) as Config;
    }
  } catch {
    /* no server: static hosting */
  }
  mode = "browser";
  decide();
  startWorker();                     // warm the engine up while the user picks a file
  // The same config the engine would return, generated at build time (build.ts), so the
  // page is usable at once instead of after the ~30 MB engine download.
  return (await (await check(await fetch(versioned("config.json")))).json()) as Config;
}

/**
 * Open a .3mf/.stl/.obj/.glb; the engine simplifies it as `params` ask and analyses it with them, quickly: the
 * printability checks come from a second `analyse` (the report says `printing_pending`).
 */
export async function loadFile(file: File, params: Params): Promise<LoadResponse> {
  await decided;
  if (mode === "local") {
    const res = await check(
      await fetch("/api/load", {
        method: "POST", body: file,
        headers: { "X-Filename": encodeURIComponent(file.name), "X-Params": encodeURIComponent(JSON.stringify(params)),
          "X-Quick": "1" },
      }),
    );
    return (await res.json()) as LoadResponse;
  }
  const bytes = new Uint8Array(await file.arrayBuffer());
  return json<LoadResponse>(await call("load", [file.name, bytes, JSON.stringify(params), true], [bytes.buffer]));
}

/** Load a file already on the server's disk (local engine only); quick, as `loadFile`. */
export async function loadPath(path: string, params: Params): Promise<LoadResponse> {
  await decided;
  if (mode !== "local") throw new Error("Opening a path needs the local version; drop the file instead.");
  return postJson<LoadResponse>("/api/load_path", { path, params, quick: true });
}

/** Use the filament slots of the user's own Bambu project (for the import file). */
export async function setReference(file: File): Promise<Config> {
  if (mode === "local") {
    const res = await check(
      await fetch("/api/reference", { method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file }),
    );
    return (await res.json()) as Config;
  }
  const bytes = new Uint8Array(await file.arrayBuffer());
  const cfg = json<Config>(await call("setReference", [file.name, bytes], [bytes.buffer]));
  // Still linked to the beambam daemon: keep the printer's card and AMS row (the engine's config does not say so).
  return viaDaemon() ? linked(cfg) : cfg;
}

/** Browser engine: the user's copy of the ball model, so exports include the steel-seat shell. */
export async function setBallModel(file: File): Promise<string> {
  if (mode === "local") throw new Error("The local version reads pokeball.3mf from its folder.");
  const bytes = new Uint8Array(await file.arrayBuffer());
  return (json<{ name: string }>(await call("setBallModel", [file.name, bytes], [bytes.buffer]))).name;
}

/** Analyse with `params`; `quick`: leave the printability checks out unless cached (`printing_pending`). */
export async function analyse(session: string, params: Params, quick = false): Promise<Report> {
  if (mode === "local") return postJson<Report>("/api/analyse", { session, params, quick });
  return json<Report>(await call("analyse", [session, JSON.stringify(params), quick]));
}

export async function steels(session: string, params: Params): Promise<SteelRow[]> {
  if (mode === "local") return postJson<SteelRow[]>("/api/steels", { session, params });
  return json<SteelRow[]>(await call("steels", [session, JSON.stringify(params)]));
}

let lastPreview = "";

/**
 * A blob URL of the figure preview (GLB) for three.js, with the colorize paint applied.
 * With `regions`, the figure is coloured by the regions a colorize tap would paint.
 */
export async function previewSource(session: string, params: Params, regions: RegionView | null = null): Promise<string> {
  let bytes: Uint8Array;
  if (mode === "local") {
    const r = await check(await fetch("/api/preview", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ session, params, regions }),
    }));
    bytes = new Uint8Array(await r.arrayBuffer());
  } else {
    bytes = await call<Uint8Array>("preview", [session, JSON.stringify(params), JSON.stringify(regions)]);
  }
  if (lastPreview) URL.revokeObjectURL(lastPreview);
  lastPreview = URL.createObjectURL(new Blob([bytes], { type: "model/gltf-binary" }));
  return lastPreview;
}

/** Colours of the preview's faces; while `signature` matches the shown glTF, only these need to change. */
export async function previewFaces(session: string, params: Params, regions: RegionView | null = null): Promise<PreviewFaces> {
  if (mode === "local") return postJson<PreviewFaces>("/api/preview_faces", { session, params, regions });
  return json<PreviewFaces>(await call("faces", [session, JSON.stringify(params), JSON.stringify(regions)]));
}

/** The triangle under a tap on the preview (figure frame, scale 1) and how big its region is. */
export async function pick(session: string, params: Params, req: PickRequest): Promise<PickResult> {
  if (mode === "local") return postJson<PickResult>("/api/pick", { session, params, ...req });
  return json<PickResult>(await call("pick", [session, JSON.stringify(params), JSON.stringify(req)]));
}

/** Build what taps need (pick trees, edge topology, the mode's regions; the mirror plane) before the first tap. */
export async function preparePaint(session: string, params: Params,
  req: { mode: string; angle: number; mirror?: boolean }): Promise<PrepareResult> {
  if (mode === "local") return postJson<PrepareResult>("/api/paint_prepare", { session, params, ...req });
  return json<PrepareResult>(await call("paintPrepare", [session, JSON.stringify(params), JSON.stringify(req)]));
}

/** The connected patches of filament `filament`, largest first ("Split by piece"). */
/** The limb under a tap, for "Reshape a part" (its triangles are highlighted while it is being changed). */
export async function limb(session: string, params: Params,
  req: { point: number[]; normal: number[]; angle: number } | { part: number; face: number; angle: number }): Promise<LimbRegion> {
  if (mode === "local") return postJson<LimbRegion>("/api/limb", { session, params, ...req });
  return json<LimbRegion>(await call("limb", [session, JSON.stringify(params), JSON.stringify(req)]));
}

/** Thin features graded by the push that snaps them, weakest first (pokefit/pipeline.py `weak_points`). */
export async function weakPoints(session: string, params: Params): Promise<WeakReport> {
  if (mode === "local") return postJson<WeakReport>("/api/weak_points", { session, params });
  return json<WeakReport>(await call("weak", [session, JSON.stringify(params)]));
}

/** Printed filaments sharing a track-switch inlet across the two nozzles, and the ways round it with a time for
 *  each (pokefit/pipeline.py `inlet_advice`). `slots`: the tray each filament prints from (file order); `nozzles`:
 *  the nozzle the print file put it on (1 left, 2 right), or null to estimate Bambu's split. */
export async function inletAdvice(session: string, params: Params, slots: number[],
  nozzles: number[] | null): Promise<InletAdvice> {
  if (mode === "local") return postJson<InletAdvice>("/api/inlets", { session, params, slots, nozzles });
  return json<InletAdvice>(await call("inlets", [session, JSON.stringify(params), JSON.stringify({ slots, nozzles })]));
}

/** The predicted time of a print pose (pokefit/pipeline.py `pose_estimate`): `turn` null = the pose the params
 *  print with. `quick`: the thinned estimate for a moving slider. In the browser engine a quick call replaced by a
 *  newer one while it waited resolves null (the worker's latest-wins queue). */
export async function poseEstimate(session: string, params: Params, turn: Turn | null,
  quick = false, sliced: Turn | null = null): Promise<PoseReply | null> {
  if (mode === "local") return postJson<PoseReply>("/api/pose", { session, params, turn, quick, sliced });
  const r = await call<string | null>("pose", [session, JSON.stringify(params),
    JSON.stringify({ turn, quick, sliced })]);
  return r === null ? null : json<PoseReply>(r);
}

/** Start the "Fastest" pose search; then call `poseSearchStep` until it finishes (each step ~0.15 s of work). */
export async function poseSearchStart(session: string, params: Params): Promise<{ search: string }> {
  if (mode === "local") return postJson<{ search: string }>("/api/pose/search", { session, params });
  return json<{ search: string }>(await call("poseSearch", [session, JSON.stringify(params)]));
}

export async function poseSearchStep(session: string, search: string): Promise<PoseSearchProgress> {
  if (mode === "local") return postJson<PoseSearchProgress>("/api/pose/search/step", { session, search });
  return json<PoseSearchProgress>(await call("poseSearchStep", [session, search]));
}

/** "Lay a face down": the turn putting the flat area under a tap on the bed (pokefit/pipeline.py `pose_for_face`;
 *  point and normal in the figure frame, scale 1, as `pick`). */
export async function poseFace(session: string, params: Params, point: number[], normal: number[] | null):
  Promise<PoseFace> {
  if (mode === "local") return postJson<PoseFace>("/api/pose/face", { session, params, point, normal });
  return json<PoseFace>(await call("poseFace", [session, JSON.stringify(params), JSON.stringify({ point, normal })]));
}

/** Ways to make a pose print faster, each with its predicted time (pokefit/pipeline.py `pose_savings`). */
export async function poseSavings(session: string, params: Params, turn: Turn | null,
  slots: number[] | null = null, nozzles: number[] | null = null): Promise<SavingsReply> {
  if (mode === "local") return postJson<SavingsReply>("/api/pose/savings", { session, params, turn, slots, nozzles });
  return json<SavingsReply>(await call("poseSavings", [session, JSON.stringify(params),
    JSON.stringify({ turn, slots, nozzles })]));
}

export async function colourPieces(session: string, params: Params, filament: number): Promise<ColourPiece[]> {
  if (mode === "local") {
    return (await postJson<{ pieces: ColourPiece[] }>("/api/colour_pieces", { session, params, filament })).pieces;
  }
  return json<{ pieces: ColourPiece[] }>(await call("colourPieces", [session, JSON.stringify(params),
    JSON.stringify({ filament })])).pieces;
}

/** The figure's colours and the pieces "Split by colour" suggests. */
export async function splitGroups(session: string, params: Params): Promise<SplitGroups> {
  if (mode === "local") return postJson<SplitGroups>("/api/split_groups", { session, params });
  return json<SplitGroups>(await call("splitGroups", [session, JSON.stringify(params)]));
}

/** Cut the figure into pieces by colour (`groups`: filaments per piece, the body's first): the result and the new
 * 3MF of the pieces as a File, ready to open. */
export async function splitByColour(session: string, params: Params, groups: number[][]
): Promise<{ result: SplitResult; file: File }> {
  if (mode === "local") {
    const result = await postJson<SplitResult>("/api/split", { session, params, groups });
    const res = await check(await fetch(result.url ?? ""));
    return { result, file: new File([await res.blob()], result.name) };
  }
  const [resJson, files] = await call<[string, [string, Uint8Array][]]>("split",
    [session, JSON.stringify(params), JSON.stringify(groups)]);
  const result = JSON.parse(resJson) as SplitResult;
  const [name, bytes] = files[0];
  return { result, file: new File([bytes as BlobPart], name) };
}

export async function exportFiles(session: string, params: Params): Promise<ExportResponse> {
  if (mode === "local") return postJson<ExportResponse>("/api/export", { session, params });
  const [resJson, files] = await call<[string, [string, Uint8Array][]]>("export", [session, JSON.stringify(params)]);
  const res = JSON.parse(resJson) as ExportResponse;
  res.files = files.map(([name, bytes]) => ({
    name, path: "",
    url: URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" })),
  }));
  return res;
}

/** Read (or with `clear`, forget) the printer's loaded AMS filaments through beambam (local only). */
export async function readPrinter(clear = false): Promise<Config> {
  if (viaDaemon()) {
    const st = clear ? "" : JSON.stringify(await bb.readState(link));
    return linked(json<Config>(await call("setPrinter", [st])));
  }
  if (mode !== "local") throw new Error("Reading the printer needs beambam: connect to it under Print.");
  return postJson<Config>("/api/printer", { clear });
}

/**
 * Take the printer's loaded spools as the project's filament list (and `bedType` as its plate; "" keeps it).
 * `warnings`: what did not take (beambam's word for a spool without a bundled profile, or beambam failing — the
 * engine's own adoption then stands, with its fallback presets).
 */
export async function adoptPrinter(bedType = ""): Promise<{ config: Config; warnings: string[] }> {
  if (mode === "local") return { config: await postJson<Config>("/api/printer/adopt", { bed_type: bedType }), warnings: [] };
  const cfg = linked(json<Config>(await call("adoptPrinter", [bedType])));
  if (!viaDaemon() || !daemonCan("project-sync")) return { config: cfg, warnings: [] };
  // The engine has no Bambu system profiles in the browser, so a spool of a material the project lacks got a slot of
  // another material (a PETG spool, Generic PLA). beambam has the printer's profiles: it gives each slot its spool's
  // preset, material and colour (POST /project/update, beambam/project_sync.py), and that becomes the project.
  const [name, bytes] = await call<[string, Uint8Array]>("updatedProject", []);
  if (!/\.3mf$/i.test(name)) return { config: cfg, warnings: [] };   // presets only: nothing for beambam to rewrite
  try {
    const { blob, warnings } = await bb.updateProject(link, name, bytes, bb.traySpools(cfg.ams ?? []), bedType);
    return { config: await setReference(new File([blob], name.replace(/_printer(\.3mf)$/i, "$1"))), warnings };
  } catch (e) {
    return { config: cfg, warnings: [`beambam could not set the spools' presets (${(e as Error).message}): ` +
      "slots of a material the project lacks keep another slot's preset"] };
  }
}

/** The project with the filament list and plate now in use, to keep (a copy of the user's .3mf, else .json). */
export async function updatedProject(): Promise<{ name: string; blob: Blob }> {
  if (mode === "local") {
    const res = await fetch("/api/project/updated", { method: "POST" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? "project_printer.3mf";
    return { name, blob: await res.blob() };
  }
  const [name, bytes] = await call<[string, Uint8Array]>("updatedProject", []);
  return { name, blob: new Blob([bytes as BlobPart]) };
}

/** What the printer is doing (read-only, local only). */
export async function printerStatus(): Promise<PrintProgress> {
  if (viaDaemon()) return json<PrintProgress>(await call("printProgress", [JSON.stringify(await bb.readState(link))]));
  if (mode !== "local") throw new Error("Watching the printer needs beambam: connect to it under Print.");
  return (await postJson<{ progress: PrintProgress }>("/api/printer/status", {})).progress;
}

/** Pause, resume or stop the running print (beambam daemon, else the local server's beambam). CHANGES THE PRINTER:
 * only from the printer card's buttons. */
export async function printerControl(action: bb.ControlVerb): Promise<string> {
  if (viaDaemon()) return await bb.control(link, action);
  if (mode !== "local") throw new Error("Controlling the printer needs beambam: connect to it under Print.");
  return (await postJson<{ message: string }>("/api/printer/control", { action })).message;
}

/**
 * Local version: start (`on`) or stop the `beambam camera` child; returns its MJPEG URL when on. Through the
 * beambam daemon (the site) the card reads the daemon's relay with `daemonCamera` instead; nothing to start here.
 */
export async function printerCamera(on: boolean): Promise<string | null> {
  if (viaDaemon()) return null;
  if (mode !== "local") throw new Error("Watching the printer needs beambam: connect to it under Print.");
  return (await postJson<{ url: string | null }>("/api/printer/camera", { on })).url;
}

/** Pixal3D generation settings (pokefit/imageto3d.py GenOptions; the same defaults). */
export interface GenOptions {
  seed: number;
  faces: number;
  detail: number;
  remesh: number;
  smooth: number;
  steps: number;
  /** 0 = per-vertex colour; else the size of a baked colour texture. */
  texture: number;
  /** One photo: "pixal3d" or "trellis2". */
  model: string;
  /** CFG of the shape samplers (1-15) and of the colour sampler (1-10). */
  guidance: number;
  tex_guidance: number;
  /** Structure sampler shift (1-10). */
  shift: number;
  /** KSampler sampler of every stage (imageto3d.SAMPLERS). */
  sampler: string;
  /** Loose pieces under this share of the largest are dropped (0-0.2). */
  min_piece: number;
}

export const GEN_DEFAULTS: GenOptions = {
  seed: 0, faces: 200_000, detail: 1536, remesh: 768, smooth: 20, steps: 1, texture: 0, model: "pixal3d",
  guidance: 7.5, tex_guidance: 1, shift: 5, sampler: "euler", min_piece: 0.01,
};

/** Photos of a figure (by view) -> a coloured 3D figure via the local ComfyUI, loaded like a file. */
export async function photosToFigure(
  photos: Partial<Record<"front" | "left" | "back" | "right" | "photo", File>>,
  mirrorRight: boolean,
  onTick?: (seconds: number, progress: string) => void,
  options: GenOptions = GEN_DEFAULTS,
  photoColour = true,
  /** Ordinary photos (1-3) to redraw as clean views first (pokefit/photoclean.py), and whether to re-pose. */
  clean: File[] = [],
  pose = false,
): Promise<LoadResponse> {
  if (mode !== "local") throw new Error("Photos to 3D runs on your computer: install pokefit and ComfyUI (see About).");
  const dataUrl = (f: File): Promise<string> => new Promise((ok, fail) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result));
    r.onerror = () => fail(r.error ?? new Error(`cannot read ${f.name}`));
    r.readAsDataURL(f);
  });
  const views: Record<string, string> = {};
  for (const [v, f] of Object.entries(photos)) if (f) views[v] = await dataUrl(f);
  const noisy = await Promise.all(clean.slice(0, 3).map(dataUrl));
  const name = (photos.front?.name ?? clean[0]?.name ?? "figure").replace(/\.[^.]+$/, "").replace(/[-_ ]?front$/i, "") || "figure";
  const { job } = await postJson<{ job: string }>("/api/photos", { views, mirror_right: mirrorRight, name, options,
    // Redrawn views keep the model's own colours (the server's default for them; see post_photos).
    ...(noisy.length ? {} : { photo_colour: photoColour }), clean: noisy, pose });
  return waitJob<LoadResponse>(job, 2000, onTick, "photos to 3D failed");
}

/** Start the Bambu slices and poll until they finish (local engine only). */
export async function slice(
  session: string,
  params: Params,
  x10: boolean,
  onTick?: (seconds: number) => void,
): Promise<SliceVariants> {
  if (mode !== "local") throw new Error("Slicing needs Bambu Studio: run pokefit locally.");
  const { job } = await postJson<{ job: string }>("/api/slice", { session, params, x10 });
  return waitJob<SliceVariants>(job, 1000, onTick, "slicing failed");
}

/** Poll a local-server job (GET /api/job) every `everyMs` until it is done; `onTick` gets the seconds so
 * far and the job's progress text. */
async function waitJob<T>(job: string, everyMs: number, onTick: ((seconds: number, progress: string) => void) | undefined,
  failed: string): Promise<T> {
  const t0 = performance.now();
  for (;;) {
    await new Promise((r) => setTimeout(r, everyMs));
    const j = (await (await check(await fetch(`/api/job?id=${job}`))).json()) as Job<T>;
    onTick?.((performance.now() - t0) / 1000, j.progress ?? "");
    if (j.state === "done" && j.result) return j.result;
    if (j.state === "error") throw new Error(j.error ?? failed);
  }
}

/** Past prints: the Bambu Cloud's list (when beambam is logged in) and the print files on the printer. Reads only;
 *  local version (the beambam CLI). */
export async function printHistory(limit = 30): Promise<PrintHistory> {
  if (mode !== "local") throw new Error("Print history needs the local version with beambam.");
  return postJson<PrintHistory>("/api/printer/history", { limit });
}

/** Download what "Print again" needs for `task`: its print file (settings) and its MakerWorld design (meshes). */
export async function reprintSource(task: HistoryTask, onTick?: (seconds: number) => void): Promise<ReprintSource> {
  if (mode !== "local") throw new Error("Printing again needs the local version with beambam.");
  const { job } = await postJson<{ job: string }>("/api/printer/reprint_source", { task });
  return waitJob<ReprintSource>(job, 1000, onTick && ((s) => onTick(s)), "could not fetch the print's model");
}

/** Slice a reprint: `copies` of the source's objects on the last print's settings. Sends nothing to the printer. */
export async function reprint(source: ReprintSource, copies: ReprintCopy[], byObject: boolean,
  onTick?: (seconds: number) => void): Promise<ReprintResult> {
  if (mode !== "local") throw new Error("Printing again needs the local version with beambam.");
  const { job } = await postJson<{ job: string }>("/api/printer/reprint", {
    source: source.source, print_file: source.print_file || undefined, copies, by_object: byObject,
    title: source.title,
  });
  return waitJob<ReprintResult>(job, 1500, onTick && ((s) => onTick(s)), "slicing failed");
}

/** What a sliced print file would print, each filament from its AMS slot (no printer action). */
export async function printPlan(file: string, slots: number[]): Promise<PrintPlan> {
  if (mode !== "local") throw new Error("Printing needs the local version with beambam.");
  return postJson<PrintPlan>("/api/printer/print", { file, slots });
}

/** Upload the print file and START THE PRINT (the user's explicit "Start print"). Returns beambam's output.
 * `digest`: the plan the user confirmed (`PrintMapping.digest`); the server plans again just before it starts and
 * answers 409 when that plan differs (spools, plate, file or warnings), so the OK covers only what was shown. */
export async function startPrint(file: string, slots: number[], onTick?: (seconds: number, progress: string) => void,
  acceptWarnings = false, digest?: string,
): Promise<string> {
  if (mode !== "local") throw new Error("Printing needs the local version with beambam.");
  const { job } = await postJson<{ job: string }>("/api/printer/print",
    { file, slots, confirm: true, accept_warnings: acceptWarnings, ...(digest ? { plan_digest: digest } : {}) });
  return (await waitJob<{ output: string }>(job, 1500, onTick, "the print did not start")).output;
}
