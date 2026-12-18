/**
 * The beambam daemon, called straight from the page: pokefit.party open in the browser of a phone or
 * computer that runs beambam (github.com/tribixbite/beambam) on the printer's network. The site cannot slice
 * or reach the printer itself; the daemon can:
 *
 *   GET  /state            the printer's report (loaded spools) — the page passes it to the engine
 *   POST /slice            a project .3mf -> job -> the .gcode.3mf on the daemon's machine
 *   POST /print/plan       beambam's filament -> tray check of that file against the live AMS
 *   POST /print            {confirm: true} after the user pressed Start print -> job -> accepted / rejected
 *
 * The daemon refuses POSTs from web pages it was not told about, so it must be started with this site's
 * origin: `beambam daemon --http 127.0.0.1:8765 --cors-origin https://pokefit.party` (`startCommand`). Chrome
 * also asks the user once to let the site reach apps on the device (Local Network Access); the daemon
 * answers the older Private Network Access preflight. The link is opt-in (`readLink`): a page that probed
 * 127.0.0.1 for every visitor would show them that prompt.
 */
import type { PrefStore } from "./prefs";
import type { PrintMapping } from "./types";

export const DEFAULT_URL = "http://127.0.0.1:8765";
const KEY = "pokefit.beambam";
const TIMEOUT_MS = 8000;
const SLICE_POLL_MS = 1000;
const PRINT_POLL_MS = 1500;
/** Uploading, signing and the printer's answer: `beambam print` waits 15 s for it. */
const PRINT_TIMEOUT_MS = 180_000;
const SLICE_TIMEOUT_MS = 20 * 60_000;

/** Where the daemon is, and whether the user turned the link on (remembered in this browser). */
export interface Link {
  url: string;
  enabled: boolean;
  /** The daemon's `--auth-token` (a daemon on another machine needs one), sent as `Authorization: Bearer`. */
  token?: string;
}

export function readLink(store: PrefStore | null): Link {
  try {
    const raw = store?.getItem(KEY);
    const v = raw ? (JSON.parse(raw) as Partial<Link>) : {};
    const token = typeof v.token === "string" && v.token ? v.token : undefined;
    return { url: normaliseUrl(v.url ?? DEFAULT_URL), enabled: v.enabled === true, ...(token ? { token } : {}) };
  } catch {
    return { url: DEFAULT_URL, enabled: false };
  }
}

/** The host is this device (no token needed, no Local Network Access "local" space). */
export function isLoopback(url: string): boolean {
  try {
    const h = new URL(url).hostname;
    return h === "localhost" || h === "[::1]" || /^127\./.test(h);
  } catch {
    return false;
  }
}

/**
 * Every call's fetch options: no caching, the token when there is one, and Chrome's Local Network Access opt-in
 * for an https page calling a LAN address (loopback is a secure origin already). Mirrors beambam's site client.
 */
function daemonInit(link: Link, init: RequestInit = {}): RequestInit {
  const out: RequestInit & { targetAddressSpace?: string } = { ...init, cache: "no-store" };
  if (!isLoopback(link.url) && typeof location !== "undefined" && location.protocol === "https:") {
    out.targetAddressSpace = "local";
  }
  if (link.token) out.headers = { ...(init.headers as Record<string, string> | undefined), Authorization: `Bearer ${link.token}` };
  return out;
}

/** What beambam answered 401 with, in plain words. */
function tokenProblem(link: Link): string {
  return link.token
    ? `beambam at ${link.url} refused the access token: enter the --auth-token it was started with.`
    : `beambam at ${link.url} needs its access token: enter the --auth-token it was started with.`;
}

export function writeLink(store: PrefStore | null, link: Link): void {
  try {
    store?.setItem(KEY, JSON.stringify(link));
  } catch { /* storage blocked: the link lasts for this visit */ }
}

/** "127.0.0.1:8765/" -> "http://127.0.0.1:8765"; throws on something that is not an http(s) address. */
export function normaliseUrl(raw: string): string {
  const t = raw.trim().replace(/\/+$/, "");
  const u = new URL(/^https?:\/\//i.test(t) ? t : `http://${t}`);
  if (u.protocol !== "http:" && u.protocol !== "https:") throw new Error(`not a web address: ${raw}`);
  return `${u.protocol}//${u.host}`;
}

/** The command that starts a daemon this page may use. Off this device it listens on every interface with an
 * access token (beambam refuses a non-loopback bind without one), which the page then sends. */
export function startCommand(origin: string, url: string = DEFAULT_URL): string {
  const host = new URL(url).host;
  if (!isLoopback(url)) {
    const port = new URL(url).port || "8765";
    return `beambam daemon --http 0.0.0.0:${port} --auth-token "$(openssl rand -hex 16)" --cors-origin ${origin}`;
  }
  return `beambam daemon --http ${host} --cors-origin ${origin}`;
}

/** A daemon failure; `unreachable` when no answer came at all (not running, blocked, or wrong origin). */
export class DaemonError extends Error {
  constructor(message: string, readonly unreachable = false) {
    super(message);
  }
}

type Json = Record<string, unknown>;

async function request(link: Link, path: string, init: RequestInit = {}, timeoutMs = TIMEOUT_MS): Promise<Json> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(link.url + path, { ...daemonInit(link, init), signal: ctl.signal });
  } catch (e) {
    // A refused connection, a blocked one and a CORS refusal all look the same to the page.
    const why = (e as Error).name === "AbortError" ? "no answer" : "no connection";
    throw new DaemonError(`beambam is not reachable at ${link.url} (${why}). Start it on this device with ` +
      `\`${startCommand(location.origin, link.url)}\`, and allow pokefit to reach apps on this device if ` +
      "the browser asks.", true);
  } finally {
    clearTimeout(timer);
  }
  let body: unknown = null;
  try {
    body = await res.json();
  } catch { /* not JSON: reported below */ }
  const reply = (body && typeof body === "object" ? body : {}) as Json;
  if (res.status === 401) throw new DaemonError(tokenProblem(link));
  // A plan with errors is still a plan: the panel shows why the print is refused.
  if (!res.ok && !(Array.isArray(reply.filaments) && (res.status === 409 || res.status === 422))) {
    throw new DaemonError(`beambam: ${typeof reply.error === "string" ? reply.error : `HTTP ${res.status}`}`);
  }
  return reply;
}

const postJson = (link: Link, path: string, body: unknown, timeoutMs?: number): Promise<Json> =>
  request(link, path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    timeoutMs);

/** The daemon's `/healthz`: what it can do, plus whether it can sign a print start and hand a file to Bambu
 * Connect. Older daemons send only `capabilities`; the rest is null from them. */
export interface Health {
  /** `/healthz` capabilities; empty for a beambam that predates them. */
  capabilities: string[];
  /** Whether this beambam can sign a print start itself (`beambam key`); null from one that does not say. */
  signing: { ready: boolean; problem: string } | null;
  /** Why POST /connect (hand the file to Bambu Connect) cannot work on the daemon's machine: '' when it can
   * (installed and supported), a reason when it cannot, null from a beambam without it. */
  bambuConnect: string | null;
}

/** `/healthz` `signing` ({ready, problem}) -> itself, or null when absent or malformed. */
export function signingOf(raw: unknown): { ready: boolean; problem: string } | null {
  if (!raw || typeof raw !== "object") return null;
  const s = raw as { ready?: unknown; problem?: unknown };
  return typeof s.ready === "boolean"
    ? { ready: s.ready, problem: typeof s.problem === "string" ? s.problem : "" }
    : null;
}

/** Read `/healthz`. A 503 (the printer is quiet) still carries these; unreachable or an older daemon gives the
 * empty/null defaults, so the page assumes nothing beyond the basics. */
export async function health(link: Link): Promise<Health> {
  try {
    const res = await fetch(`${link.url}/healthz`, daemonInit(link));
    const h = (await res.json()) as Json;
    return {
      capabilities: Array.isArray(h.capabilities) ? h.capabilities.map(String) : [],
      signing: signingOf(h.signing),
      bambuConnect: typeof h.bambu_connect === "string" ? h.bambu_connect : null,
    };
  } catch {
    return { capabilities: [], signing: null, bambuConnect: null };
  }
}

/** What the daemon says it can do (`/healthz` capabilities); empty for a beambam that predates them. */
export async function capabilities(link: Link): Promise<string[]> {
  return (await health(link)).capabilities;
}

/**
 * Hand the daemon-side sliced `file` to Bambu Connect on the daemon's machine (`POST /connect`): it prints with
 * the user's own Bambu login, no signing key, and the printer and filaments are chosen in Bambu Connect. Resolves
 * with the `bambu-connect://` URL it opened. Use it when `/healthz` `bambuConnect` is '' (installed and supported).
 */
export async function connect(link: Link, file: string, name?: string): Promise<string> {
  const reply = await postJson(link, "/connect", name ? { file, name } : { file });
  return typeof reply.url === "string" ? reply.url : "";
}

/**
 * Open the chamber camera's live MJPEG through beambam (`GET /camera.mjpeg`, capability "camera"); read it with
 * `readMjpeg`. A fetch, not an <img>: it carries the token and Local Network Access like every other call, and
 * `signal` ends it. A refusal throws in beambam's words (503: the camera proxy is down and how to start it).
 */
export async function camera(link: Link, signal: AbortSignal): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`${link.url}/camera.mjpeg`, { ...daemonInit(link), signal });
  } catch (e) {
    if (signal.aborted) throw e;
    throw new DaemonError(`beambam is not reachable at ${link.url}`, true);
  }
  if (res.ok) return res;
  if (res.status === 401) throw new DaemonError(tokenProblem(link));
  const text = (await res.text().catch(() => "")).trim();
  let said = text;
  try {
    const j: unknown = JSON.parse(text);
    if (j && typeof j === "object" && typeof (j as Json).error === "string") said = String((j as Json).error);
  } catch { /* plain text (the 503 says how to start the proxy) */ }
  throw new DaemonError(said || `beambam answered HTTP ${res.status}`);
}

/**
 * The Print card's text while beambam has answered but the in-browser engine is still starting (`engine`: its
 * start-up status, "" before the first one). On a first visit, and on a phone, that start takes 10-20 s, and
 * "Connecting to beambam…" would blame beambam, which answers in milliseconds.
 */
export function engineWaitText(engine: string, spools: string[] = []): string {
  if (spools.length) {
    const list = `${spools.length} spool${spools.length > 1 ? "s" : ""} loaded (${spools.join(", ")})`;
    return `beambam answered: ${list}. Matching colours once the engine has started${engine ? `: ${engine}` : "…"}`;
  }
  return engine ? `beambam answered; the engine is still starting: ${engine}` : "beambam answered; the engine is still starting…";
}

/**
 * The loaded spools in a printer state report, as "A1 PLA" labels in AMS order then the external spool: the same
 * trays and labels as the engine's `printer.ams_slots`, read without the engine so the Print card can list them the
 * moment beambam answers (the colour matching itself waits for the engine).
 */
export function loadedSpools(state: Json): string[] {
  if (!state || typeof state !== "object") return [];
  const pr = (state.print && typeof state.print === "object" ? state.print : state) as Json;
  const units = ((pr.ams as Json | undefined)?.ams ?? []) as Json[];
  const num = (v: unknown): number => Number.parseInt(String(v ?? 0), 10) || 0;
  const loaded = (t: Json): boolean => Boolean(t.tray_type) && Boolean(t.tray_color) && num(t.state ?? 11) !== 0;
  const out: string[] = [];
  for (const unit of [...(Array.isArray(units) ? units : [])].sort((a, b) => num(a.id) - num(b.id))) {
    const trays = (Array.isArray(unit.tray) ? unit.tray : []) as Json[];
    for (const tray of [...trays].sort((a, b) => num(a.id) - num(b.id))) {
      if (loaded(tray)) out.push(`${String.fromCharCode(65 + num(unit.id))}${num(tray.id) + 1} ${String(tray.tray_type)}`);
    }
  }
  const ext = pr.vt_tray;
  for (const tray of (Array.isArray(ext) ? ext : ext && typeof ext === "object" ? [ext] : []) as Json[]) {
    if (tray.tray_type && tray.tray_color) out.push(`Ext ${String(tray.tray_type)}`);
  }
  return out;
}

/** The printer's state report (the daemon's cached copy: milliseconds). */
export async function readState(link: Link): Promise<Json> {
  const st = await request(link, "/state");
  if (!st.print || typeof st.print !== "object") {
    throw new DaemonError("beambam has no report from the printer yet: is the printer on and on this network?");
  }
  return st;
}

/** One project filament's spool for beambam's `spools` option (null id / type: keep the slot's preset). */
export interface SpoolOption {
  id: string | null;
  type: string | null;
  colour: string;
}

/**
 * The project with filament i set to `spools[i]` (the spool's Bambu system preset, material and colour) and, with
 * `bedType`, its plate: beambam's POST /project/update ("project-sync"), which has the printer's bundled profiles.
 */
export async function updateProject(link: Link, name: string, bytes: Uint8Array, spools: SpoolOption[],
  bedType = ""): Promise<{ blob: Blob; warnings: string[] }> {
  const options: Record<string, unknown> = { spools };
  if (bedType) options.bed_type = bedType;
  let res: Response;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 180_000);
  try {
    res = await fetch(`${link.url}/project/update`, {
      ...daemonInit(link, { method: "POST", body: bytes as BodyInit,
        headers: { "Content-Type": "application/octet-stream", "X-Filename": headerName(name),
          "X-Slice-Options": JSON.stringify(options) } }),
      signal: ctl.signal,
    });
  } catch {
    throw new DaemonError(`beambam is not reachable at ${link.url}`, true);
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    let said = "";
    try {
      const j = (await res.json()) as Json;
      said = typeof j.error === "string" ? j.error : "";
    } catch { /* not JSON */ }
    throw new DaemonError(`beambam could not update the project: ${said || `HTTP ${res.status}`}`);
  }
  // What the spools could not change (a material without a bundled profile, another nozzle size).
  let warnings: string[] = [];
  try {
    const w: unknown = JSON.parse(res.headers.get("X-Beambam-Warnings") ?? "[]");
    if (Array.isArray(w)) warnings = w.map(String);
  } catch { /* none */ }
  return { blob: await res.blob(), warnings };
}

/** The AMS trays in order (A1 … D4, then AMS HT) as `spools`: what "Use the printer's filaments" takes. */
export function traySpools(ams: { slot: number; type: string; colour: string; filament_id?: string }[]): SpoolOption[] {
  return ams.filter((a) => a.slot < 254).sort((a, b) => a.slot - b.slot)
    .map((a) => ({ id: a.filament_id || null, type: a.type || null, colour: a.colour.slice(0, 7).toUpperCase() }));
}

/** A finished slice on the daemon's machine. */
export interface DaemonSlice {
  /** The .gcode.3mf's path on the daemon's machine (what /print/plan and /print take). */
  file: string;
  seconds: number;
  grams: number;
  grams_per_filament: number[];
  warnings: string[];
}

/** Failed polls in a row before a print job is given up on. */
const POLL_RETRIES = 4;

const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

/** An ASCII file name for the X-Filename header (header values cannot carry other characters). */
export function headerName(name: string): string {
  return name.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 120) || "figure.3mf";
}

/** Send a project .3mf to the daemon's slicer and wait for the print file. */
export async function slice(link: Link, name: string, bytes: Uint8Array,
  onTick?: (seconds: number, what: string) => void): Promise<DaemonSlice> {
  const t0 = performance.now();
  const started = await request(link, "/slice", {
    method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Filename": headerName(name) },
    body: bytes as BodyInit,
  }, 120_000);
  const poll = String(started.poll ?? "");
  if (!poll) throw new DaemonError("beambam did not start the slice");
  let failures = 0;
  for (;;) {
    await sleep(SLICE_POLL_MS);
    let job: Json;
    try {
      job = await request(link, poll);
      failures = 0;
    } catch (e) {
      if (++failures < POLL_RETRIES) continue;      // a blip: the slice goes on on beambam
      throw e;
    }
    onTick?.((performance.now() - t0) / 1000, String(job.message ?? job.state ?? ""));
    if (job.done) {
      if (job.state === "done") return job as unknown as DaemonSlice;
      throw new DaemonError(`Slicing failed: ${String(job.message ?? "unknown error")}`);
    }
    if (performance.now() - t0 > SLICE_TIMEOUT_MS) throw new DaemonError("Slicing is taking too long: check beambam");
  }
}

/** beambam's filament -> tray plan for `file`: `slots` one tray per filament in file order, or null for
 * beambam's own choice (closest loaded spool of the right material). Touches nothing. */
export async function plan(link: Link, file: string, slots: number[] | null): Promise<PrintMapping> {
  return await postJson(link, "/print/plan", slots ? { file, slot: slots } : { file }) as unknown as PrintMapping;
}

/** Print-control verbs the printer card sends (beambam's `POST /control/<verb>`). */
export type ControlVerb = "pause" | "resume" | "stop";

/** Pause, resume or stop the running print (the user pressed the card's button; Stop was confirmed on the page).
 * Resolves with the printer's acknowledgement; a refusal throws. CHANGES THE PRINTER. */
export async function control(link: Link, verb: ControlVerb): Promise<string> {
  const reply = await postJson(link, `/control/${verb}`, {});
  const answer = (reply.reply && typeof reply.reply === "object" ? reply.reply : {}) as Json;
  if (reply.ok === false || answer.result === "failed") {
    throw new DaemonError(`The printer refused ${verb}: ${String(reply.error ?? answer.reason ?? "no reason given")}`);
  }
  return String(answer.reason ?? "sent");
}

/** Start the print (the user pressed Start print, having seen the plan); resolves once the printer accepted it. */
export async function print(link: Link, file: string, slots: number[], acceptWarnings: boolean,
  onTick?: (seconds: number, what: string) => void, digest?: string): Promise<string> {
  const t0 = performance.now();
  // `plan_digest` (beambam ≥ 1.9): start only the plan on screen; a changed one answers 409 with the new plan.
  const req: Json = { file, slot: slots, confirm: true, accept_warnings: acceptWarnings };
  if (digest) req.plan_digest = digest;
  const reply = await postJson(link, "/print", req);
  if (reply.plan_changed === true) {
    throw new DaemonError("The spools, the plate or the file changed since this check: look at it again, then Start.");
  }
  if (reply.ok === false) throw new DaemonError(String(reply.error ?? "beambam refused the print"));
  const poll = String(reply.poll ?? "");
  if (!poll) throw new DaemonError("beambam did not start a print job");
  let failures = 0;
  for (;;) {
    await sleep(PRINT_POLL_MS);
    let job: Json;
    try {
      job = await request(link, poll);
      failures = 0;
    } catch {
      // beambam took the print: a lost poll must not read as "start it again".
      if (++failures < POLL_RETRIES) continue;
      throw new DaemonError("Lost contact with beambam after it took the print: it may have started. " +
        "Check the printer before trying again.");
    }
    onTick?.((performance.now() - t0) / 1000, String(job.message ?? job.state ?? ""));
    if (job.done) {
      if (job.state === "accepted" || job.state === "sent") return String(job.message ?? job.state);
      throw new DaemonError(`The print did not start (${String(job.state)}): ${String(job.message ?? "")}`);
    }
    if (performance.now() - t0 > PRINT_TIMEOUT_MS) {
      throw new DaemonError("No answer from the printer yet: check it before trying again");
    }
  }
}
