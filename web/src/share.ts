/**
 * Share links: one URL that opens a model and rebuilds the same fit (size, ball, magnets, pockets, paint, colours,
 * reshaped limbs, print pose).
 *
 *   https://pokefit.party/?url=<model URL>#fit=<token>
 *
 * The model itself never goes in the link: `?url=` names it (handoff.ts fetches it, so its server must allow
 * cross-origin reads, e.g. raw.githubusercontent.com). The token holds only the settings that differ from the
 * engine's defaults (`Params`), as JSON, deflated with a preset dictionary of the setting names and base64url
 * encoded; the idea and the dictionary trick come from Boxsmith's share links. Paint steps name triangles of that
 * exact file (after the same Simplify), so the link carries `simplify` whenever paint does and the file at the URL
 * must not change.
 *
 * Printer-specific settings (the AMS slot map, nozzles, the project or presets in use) stay out: they belong to the
 * person printing, not to the fit.
 */
import { deflateSync, inflateSync, strFromU8, strToU8 } from "fflate";
import type { Params } from "./types";

/** First byte of every token: the format. Bump it when the encoding changes; old links keep decoding. */
export const SHARE_FORMAT = 1;
/** Hash key of the token. */
export const SHARE_HASH = "fit";

/** Settings that describe the person's printer or local files, never the fit. */
export const NOT_SHARED: ReadonlySet<keyof Params> = new Set<keyof Params>([
  "slot", "settings_source", "process", "filament_map", "nozzles",
]);

/** Decimal places kept for numbers in a link (0.001 mm is far below a print's resolution). */
const DECIMALS = 4;

/**
 * Preset dictionary: text likely in a token, so even a short token compresses well (deflate can refer back into it).
 * Changing it breaks every link of this format: add a new format instead.
 */
const DICTIONARY = strToU8(
  '{"filament":1,"mode":"wand","angle":30,"radius":1,"part":0,"face":' +
  '"path":[],"points":[],"mirror":true,"grow":0,"level":0,"line":true,"stamp":[],"group":' +
  '"brush","region","piece","fill","face","stamp","part",' +
  '"paint":[{"part":0,"face":0,"filament":2,"mode":"wand","angle":30,"radius":0.5}],' +
  '"pockets":[[0,0]],"magnets":2,"pocket_diameter":4.18,"pocket_depth":2.2,"pocket_seat":"steel",' +
  '"colours":["#FFFFFF","#000000"],"colour_map":[1,2],"texture_colours":null,"texture_details":0,' +
  '"figure_scale":null,"figure_height":null,"rotate_x":0,"rotate_y":0,"rotate_z":0,"object_id":"1",' +
  '"ball_scale":0.6,"ball_diameter":null,"steel":"D20","floor_diameter":null,"clearance":1,"bend":0,' +
  '"flat_base":null,"flat_depth":0,"flat_fill":0,"fill_circle":null,"fill_area":"steel","fill_shape":null,' +
  '"limbs":[{"part":0,"face":0,"scale":1,"bend":0,"swing":0}],"strengthen":0,"strengthen_at":null,' +
  '"simplify":null,"simplify_auto":true,"despeckle":0.5,"print_turn":[0,0,0],"join":null,"join_apart":false,' +
  '"print_piece":-1,"one_plate":"by object","copies":1,"core_filament":null,"paint_depth":null,"u":"https://',
);

/** What a share link carries: the model's address and the settings that differ from the defaults. */
export interface SharedFit {
  /** The model file's URL (http/https), or null when the link carries settings only. */
  url: string | null;
  params: Partial<Params>;
}

/** A copy of `v` with every number rounded to `DECIMALS` places (a share link has no use for float noise). */
function rounded(v: unknown): unknown {
  if (typeof v === "number") return Number.isFinite(v) ? +v.toFixed(DECIMALS) : v;
  if (Array.isArray(v)) return v.map(rounded);
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, rounded(x)]));
  return v;
}

/** The settings of `params` worth sharing: those that differ from `defaults`, printer-specific ones left out. */
export function sharedParams(params: Params, defaults: Params): Partial<Params> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(params)) {
    if (NOT_SHARED.has(k as keyof Params) || v === undefined) continue;
    const d = (defaults as unknown as Record<string, unknown>)[k];
    if (JSON.stringify(v) === JSON.stringify(d)) continue;
    out[k] = rounded(v);
  }
  // The pockets always go: null = placed automatically. Left out as "the default", a file that is an earlier
  // export would get its old pockets back as it opens (pipeline `reopened`) where the link meant automatic ones.
  out.pockets = rounded(params.pockets);
  out.magnets = params.magnets;
  // Paint and reshaped limbs name triangles of the figure as opened: they only replay on the same triangles, so the
  // Simplify in force goes along even where it is the default.
  if ((params.paint?.length || params.limbs?.length || params.strengthen_at?.length) && !("simplify" in out)) {
    out.simplify = params.simplify;
  }
  return out as Partial<Params>;
}

function base64url(bytes: Uint8Array): string {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromBase64url(token: string): Uint8Array {
  if (!/^[\w-]*$/.test(token)) throw new Error("not base64url");
  const b = atob(token.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((token.length + 3) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
}

/** The token for a fit: format byte, then the deflated JSON `{u?, p}`. */
export function encodeFit(fit: SharedFit): string {
  const body: Record<string, unknown> = { p: fit.params };
  if (fit.url) body.u = fit.url;
  const packed = deflateSync(strToU8(JSON.stringify(body)), { level: 9, dictionary: DICTIONARY });
  const out = new Uint8Array(packed.length + 1);
  out[0] = SHARE_FORMAT;
  out.set(packed, 1);
  return base64url(out);
}

/** Read a token back; throws on anything that is not a valid token of a known format. */
export function decodeFit(token: string): SharedFit {
  const bytes = fromBase64url(token);
  if (bytes[0] !== SHARE_FORMAT) throw new Error("This share link is from a newer or unknown version of pokefit.");
  let body: unknown;
  try {
    body = JSON.parse(strFromU8(inflateSync(bytes.subarray(1), { dictionary: DICTIONARY })));
  } catch {
    throw new Error("This share link is damaged (it may have been cut short when it was copied).");
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("This share link holds no fit.");
  const { u, p } = body as { u?: unknown; p?: unknown };
  if (!p || typeof p !== "object" || Array.isArray(p)) throw new Error("This share link holds no settings.");
  const url = typeof u === "string" && /^https?:\/\//i.test(u) ? u : null;
  return { url, params: p as Partial<Params> };
}

/**
 * The settings of a decoded link that may apply here: only names this version knows (`known` = the defaults) and
 * none of the printer-specific ones, so an old or hand-edited link cannot set anything else.
 */
export function applicableParams(shared: Partial<Params>, known: Params): Partial<Params> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(shared)) {
    if (k in known && !NOT_SHARED.has(k as keyof Params)) out[k] = v;
  }
  return out as Partial<Params>;
}

/** The full share URL: `base` (the page, no query or hash), the model as `?url=`, the token as `#fit=`. */
export function shareUrl(base: string, fit: SharedFit): string {
  const q = fit.url ? `?url=${encodeURIComponent(fit.url)}` : "";
  return `${base}${q}#${SHARE_HASH}=${encodeFit({ url: null, params: fit.params })}`;
}

/** The token in a page hash (`#fit=…`), or null. */
export function hashToken(hash: string): string | null {
  const m = new RegExp(`^#(?:.*&)?${SHARE_HASH}=([\\w-]+)`).exec(hash);
  return m ? m[1] : null;
}
