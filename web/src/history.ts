/**
 * Printer card "Print history" and "Print again": past prints from the Bambu Cloud (with the MakerWorld design each
 * came from) and the print files on the printer, each printable again with changes: how many copies of each object,
 * in which colours, printed by object (every copy finished before the next, in the order listed: one colour change
 * per colour) or by layer. The server fetches the print's settings (its file on the printer) and meshes (its design),
 * slices a new plate (pokefit/reprint.py) and the usual Send to printer panel takes it from there: nothing is sent
 * without "Start print". Local version only (the beambam CLI reads the history).
 */
import * as api from "./api";
import { deltaE, matchLevel, textOn } from "./colour";
import { formatDuration } from "./geometry";
import type { AmsSlot, HistoryTask, ReprintCopy, ReprintObject, ReprintResult, ReprintSource } from "./types";

/** What the panel needs from the page. */
export interface HistoryDeps {
  /** The spools loaded now (the Print card's last reading of the AMS; empty before one). */
  trays(): AmsSlot[];
  /** The spools read from the printer now (for the send panel's first choice of tray per colour). */
  freshTrays(): Promise<AmsSlot[]>;
  /** Open the Send to printer panel for a print file in `box` (`slots`: a tray per filament, file order). */
  send(file: string, slots: number[], guessed: number[], notes: string[], box: HTMLElement): void;
}

/** One colour group of an object in the form: `count` copies in `colour`. */
interface Group {
  count: number;
  colour: string;
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

/** "21 Dec 2026, 12:16" in the user's time zone; "" for no date. */
export function whenText(iso: string): string {
  const t = Date.parse(iso);
  return Number.isFinite(t)
    ? new Date(t).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" })
    : "";
}

/** The row's second line: date · status · time · weight. */
export function metaText(t: HistoryTask): string {
  return [whenText(t.start), t.status, t.seconds > 0 ? formatDuration(t.seconds) : "", t.grams > 0 ? `${t.grams.toFixed(1)} g` : ""]
    .filter(Boolean).join(" · ");
}

/** The tray closest in colour to each of `colours` (ΔE): the send panel's first choice, which the user checks.
 *  `guessed`: 1-based filaments whose closest tray is far off in colour (or no tray at all). */
export function nearestTrays(colours: string[], trays: AmsSlot[]): { slots: number[]; guessed: number[] } {
  const slots: number[] = [];
  const guessed: number[] = [];
  colours.forEach((c, i) => {
    let best: AmsSlot | null = null;
    let bestDe = Infinity;
    for (const t of trays) {
      const de = deltaE(c, t.colour);
      if (de < bestDe) [best, bestDe] = [t, de];
    }
    slots.push(best ? best.slot : 0);
    if (!best || matchLevel(bestDe) === "far") guessed.push(i + 1);
  });
  return { slots, guessed };
}

/** "4 × #FFF144, then 4 × #46A8F9": the order a plate prints its copies in (runs of one filament). A copy whose
 *  G-code names no filament keeps the one before it (the first: filament 1, loaded by the start G-code). */
export function orderText(res: ReprintResult): string {
  const runs: [number, number][] = [];
  let tool = 0;
  for (const o of res.order) {
    tool = o.filaments.length ? o.filaments[o.filaments.length - 1] : tool;
    const last = runs[runs.length - 1];
    if (last && last[0] === tool) last[1]++;
    else runs.push([tool, 1]);
  }
  return runs.map(([t, n]) => `${n} × ${res.colours[t] ?? `filament ${t + 1}`}`).join(", then ");
}

/** The copies the form asks for, objects in the order listed and each object's colours in theirs. */
export function copiesOf(objects: ReprintObject[], groups: Group[][]): ReprintCopy[] {
  return objects.flatMap((o, i) => (groups[i] ?? []).filter((g) => g.count > 0)
    .map((g) => ({ object: o.id, count: g.count, colour: g.colour.toUpperCase() })));
}

function swatch(colour: string): HTMLElement {
  const s = el("span", "hist-swatch");
  s.style.background = colour;
  s.title = colour;
  return s;
}

/** Wire the "Print history" fold of the Printer card. */
export function initHistory(fold: HTMLDetailsElement, list: HTMLElement, deps: HistoryDeps): void {
  let loaded = false;
  const load = async (): Promise<void> => {
    list.replaceChildren(el("p", "muted", "Reading the history from the printer and your Bambu account…"));
    try {
      const h = await api.printHistory(30);
      const rows = h.tasks.map((t) => row(t));
      const head: HTMLElement[] = [];
      if (h.note) head.push(el("p", "hint", h.note));
      for (const e of h.errors) head.push(el("p", "err", e));
      const refresh = el("button", "btn", "Refresh");
      refresh.addEventListener("click", () => void load());
      list.replaceChildren(...head, ...(rows.length ? rows : [el("p", "muted", "No past prints found.")]), refresh);
      loaded = true;
    } catch (e) {
      list.replaceChildren(el("p", "err", (e as Error).message));
    }
  };
  let loading = false;                 // one read at a time (a toggle can fire twice)
  fold.addEventListener("toggle", () => {
    if (!fold.open || loaded || loading) return;
    loading = true;
    void load().finally(() => { loading = false; });
  });

  function row(t: HistoryTask): HTMLElement {
    const item = el("div", "hist-row");
    const img = el("img", "hist-cover");
    img.alt = "";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    if (t.cover) img.src = t.cover;
    else img.hidden = true;
    const text = el("div", "hist-text");
    const title = el("div", "hist-title", t.title || t.design || "(untitled)");
    if (t.design && t.design !== t.title) title.title = `MakerWorld: ${t.design}${t.profile ? ` (${t.profile})` : ""}`;
    const meta = el("div", "muted hist-meta", metaText(t));
    const sw = el("div", "hist-swatches");
    sw.append(...t.colours.map(swatch));
    text.append(title, meta, sw);
    const again = el("button", "btn", "Print again…");
    const can = Boolean(t.printer_file || t.design_id);
    again.disabled = !can;
    again.title = can ? "Choose copies and colours, then slice" :
      "Neither the print file nor its MakerWorld design can be fetched: open the model it was made from";
    const panel = el("div", "hist-panel");
    panel.hidden = true;
    again.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      if (!panel.hidden && !panel.childElementCount) void openPanel(t, panel);
    });
    const top = el("div", "hist-top");
    top.append(img, text, again);
    item.append(top, panel);
    return item;
  }

  async function openPanel(t: HistoryTask, panel: HTMLElement): Promise<void> {
    const wait = el("p", "muted", "Fetching the print file and its model…");
    panel.replaceChildren(wait);
    let src: ReprintSource;
    try {
      src = await api.reprintSource(t, (s) => { wait.textContent = `Fetching the print file and its model… ${Math.round(s)} s`; });
    } catch (e) {
      panel.replaceChildren(el("p", "err", (e as Error).message));
      return;
    }
    form(t, src, panel);
  }

  function form(t: HistoryTask, src: ReprintSource, panel: HTMLElement): void {
    const first = t.colours[0] ?? deps.trays()[0]?.colour ?? "#FFFFFF";
    // The objects the last print made, as many as it made, in its first colour (the rest at 0 to add).
    const anyCounted = src.objects.some((o) => o.count > 0);
    const groups: Group[][] = src.objects.map((o, i) => [{ count: anyCounted ? o.count : i === 0 ? 1 : 0, colour: first }]);
    const objectsBox = el("div", "hist-objects");
    const colourChoices = (): string[] => [...new Set([...t.colours, ...deps.trays().map((x) => x.colour.toUpperCase())])];

    const renderObjects = (): void => {
      objectsBox.replaceChildren(...src.objects.map((o, i) => {
        const box = el("div", "hist-object");
        box.append(el("div", "hist-object-name",
          `${o.name} · ${o.size.map((x) => x.toFixed(0)).join(" × ")} mm${o.count ? ` · last print: ${o.count}` : ""}`));
        groups[i].forEach((g, k) => {
          const line = el("div", "row hist-group");
          const n = el("input");
          n.type = "number";
          n.min = "0";
          n.max = "50";
          n.value = String(g.count);
          n.setAttribute("aria-label", `Copies of ${o.name} in this colour`);
          n.addEventListener("change", () => { g.count = Math.max(0, Math.min(50, Math.round(Number(n.value) || 0))); n.value = String(g.count); });
          const pick = el("input");
          pick.type = "color";
          pick.value = g.colour.toLowerCase();
          pick.setAttribute("aria-label", "Colour");
          pick.addEventListener("input", () => { g.colour = pick.value.toUpperCase(); });
          const chips = el("div", "hist-chips");
          for (const c of colourChoices()) {
            const b = el("button", "hist-chip");
            b.type = "button";
            b.style.background = c;
            b.style.color = textOn(c);
            b.title = `${c}${deps.trays().some((x) => x.colour.toUpperCase() === c) ? " (loaded)" : " (last print)"}`;
            b.addEventListener("click", () => { g.colour = c; pick.value = c.toLowerCase(); });
            chips.append(b);
          }
          line.append(n, el("span", "muted", "×"), pick, chips);
          if (groups[i].length > 1) {
            const rm = el("button", "linkbtn", "remove");
            rm.addEventListener("click", () => { groups[i].splice(k, 1); renderObjects(); });
            line.append(rm);
          }
          box.append(line);
        });
        const add = el("button", "linkbtn", "+ another colour");
        add.addEventListener("click", () => { groups[i].push({ count: 1, colour: first }); renderObjects(); });
        box.append(add);
        return box;
      }));
    };
    renderObjects();

    const orderRow = el("div", "row");
    const byObject = el("input");
    byObject.type = "checkbox";
    byObject.checked = true;
    const lab = el("label", "split-row");
    lab.append(byObject, el("span", "", "One after another (each copy finished before the next, in the order above: one colour change per colour). Off: all together, layer by layer."));
    orderRow.append(lab);
    const sliceBtn = el("button", "btn primary", "Slice");
    const out = el("div", "hist-out");
    const sendBox = el("div", "hist-send");
    sliceBtn.addEventListener("click", async () => {
      const copies = copiesOf(src.objects, groups);
      if (!copies.length) {
        out.replaceChildren(el("p", "err", "Choose at least one copy."));
        return;
      }
      sliceBtn.disabled = true;
      sendBox.replaceChildren();
      const wait = el("p", "muted", "Slicing in Bambu Studio…");
      out.replaceChildren(wait);
      try {
        const res = await api.reprint(src, copies, byObject.checked, (s) => { wait.textContent = `Slicing in Bambu Studio… ${Math.round(s)} s`; });
        const grams = res.grams_per_filament.map((g, i) => `${g.toFixed(1)} g ${res.colours[i] ?? ""}`).join(", ");
        const lines = [el("p", "", `${formatDuration(res.seconds)} · ${res.grams.toFixed(1)} g (${grams}). Prints ${orderText(res)}.`)];
        for (const w of res.warnings) lines.push(el("p", "warn", w));
        const send = el("button", "btn primary", "Send to printer…");
        send.addEventListener("click", async () => {
          send.disabled = true;
          sendBox.replaceChildren(el("p", "muted", "Reading the spools…"));
          try {
            const { slots, guessed } = nearestTrays(res.colours, await deps.freshTrays());
            deps.send(res.file, slots, guessed, [`Print again: ${src.title} (${orderText(res)})`], sendBox);
          } catch (e) {
            sendBox.replaceChildren(el("p", "err", (e as Error).message));
          } finally {
            send.disabled = false;
          }
        });
        const dl = el("a", "linkbtn", "download the print file");
        dl.href = res.url;
        out.replaceChildren(...lines, send, dl);
      } catch (e) {
        out.replaceChildren(el("p", "err", (e as Error).message));
      } finally {
        sliceBtn.disabled = false;
      }
    });
    const from = el("p", "hint",
      `Meshes from ${src.source_name}; settings from ${src.print_file ? "the file the printer printed" : "the model's own project"}.`);
    panel.replaceChildren(from, objectsBox, orderRow, sliceBtn, out, sendBox);
  }
}
