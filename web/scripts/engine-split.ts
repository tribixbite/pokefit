/**
 * "Print as pieces by colour" on a real file with the browser engine (Pyodide + manifold-3d WASM) under Node, the
 * way the site runs it: load, the suggestion, then a split into the given groups (or the suggested ones), and the
 * split file reopened. Prints what the site would show, so a difference between the site and the local Python
 * engine can be told apart from one in the page.
 *
 *   node scripts/engine-split.ts FIGURE.3mf ['[[2,3,5],[1,4]]'] [params-json]
 */
import { readFileSync, writeFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import Module from "manifold-3d";
import { loadPyodide } from "pyodide";
import { bootPokefit, fetchWheels, PYODIDE_CDN } from "../src/engine/boot.ts";
import { pokefitZip } from "../pack.ts";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..", "..");
const t0 = performance.now();
const secs = (): string => ((performance.now() - t0) / 1000).toFixed(1);

const [file, groupsArg, paramsArg] = process.argv.slice(2);
if (!file) throw new Error("usage: node scripts/engine-split.ts FIGURE.3mf ['[[body],[piece]]'] [params-json]");
const pyodide = await loadPyodide({ packageBaseUrl: PYODIDE_CDN, packageCacheDir: join(here, "..", ".pyodide-cache") });
const manifold = await Module();
manifold.setup();
const api = await bootPokefit({ pyodide, manifold, pokefitZip: pokefitZip(root).buffer as ArrayBuffer,
  wheels: await fetchWheels(), onStatus: () => undefined });

const loaded = JSON.parse(api.load(basename(file), new Uint8Array(readFileSync(file))));
const params = JSON.stringify({ ...loaded.report.params, ...(paramsArg ? JSON.parse(paramsArg) : {}) });
console.log(`[${secs()} s] loaded ${loaded.file}: scale ${(loaded.report.fit.scale * 100).toFixed(1)} %`);
const offer = JSON.parse(api.split_groups(loaded.session, params));
console.log(`[${secs()} s] suggestion: ${JSON.stringify({ groups: offer.groups, changes: offer.changes, note: offer.note })}`);
const groups = groupsArg ? JSON.parse(groupsArg) : offer.groups;
if (!groups.length) process.exit(0);
try {
  const [splitJson, files] = api.split(loaded.session, params, JSON.stringify(groups))
    .toJs({ create_proxies: false }) as [string, [string, Uint8Array][]];
  const split = JSON.parse(splitJson);
  console.log(`[${secs()} s] split: ${JSON.stringify(split.pieces)} ${JSON.stringify(split.notes)}`);
  const out = join(dirname(file), files[0][0]);
  writeFileSync(out, files[0][1]);
  const reopened = JSON.parse(api.load(files[0][0], files[0][1]));
  console.log(`[${secs()} s] reopened ${out}: joins ${(reopened.report.object.joins ?? []).length}, pieces ` +
    `${JSON.stringify(reopened.report.object.pieces)}, one_plate ${reopened.report.params.one_plate}`);
} catch (e) {
  console.log(`[${secs()} s] split failed: ${(e as Error).message.split("\n").slice(-3).join(" | ")}`);
}
