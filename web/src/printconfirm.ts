/**
 * "Send to printer": the filament -> spool confirm before a print starts, kept in step with the printer.
 *
 * One row per filament of the print file: its colour and material -> the AMS spool it prints from (a slot
 * picker of the spools loaded now, closest colour first) and beambam's verdict for that pair. While the
 * panel is open the printer's spools are read again every few seconds; when they change (a spool loaded,
 * swapped or run out) beambam checks the plan again and the rows update, so what is on screen is what
 * "Start print" sends. beambam's errors (empty tray, other material, a nozzle the tray cannot reach) disable
 * Start print; its warnings (brand, profile, colour) stay visible and pressing Start print accepts them.
 *
 * On a two-nozzle printer each filament also shows the nozzle it was sliced for, and the user can move it to the
 * other one: that is a different print (Bambu's tool order, purge and time all change), so the source slices again
 * (`renozzle`) and the header, time and spool check follow the new print file. With a Filament Track Switch any
 * spool reaches either nozzle; without one beambam's check refuses a spool that cannot reach its filament's nozzle.
 *
 * Filament Track Switch inlets: the X2D keeps ONE filament per inlet (units A/C on one, B/D on the other), so two
 * filaments on one inlet but different nozzles unload and reload at every nozzle switch. When the print as planned
 * does that, the panel says so and asks how to print it (`inletPanel`): as it is, other loaded spools, other nozzles,
 * or a spool moved by hand, each with its estimated print time (`ConfirmSource.inlets`). Start print waits for the
 * answer; nothing is changed without it.
 *
 * Back-end neutral: `ConfirmSource` is the local server (`/api/printer/*`) or the beambam daemon the site
 * is connected to (main.ts builds both).
 */
import { textOn } from "./colour";
import { formatDuration } from "./geometry";
import { closeSlotPicker, slotPicker, type SlotChoice } from "./slotpicker";
import type { AmsSlot, InletAdvice, InletOption, PrintMapping } from "./types";

export interface ConfirmSource {
  /** beambam's plan with `slots` (one tray per filament, file order), or its own choice for null. */
  plan(slots: number[] | null): Promise<PrintMapping>;
  /** The spools loaded now. */
  trays(): Promise<AmsSlot[]>;
  /** Start the print (the user pressed Start print). Resolves with beambam's last word. */
  start(slots: number[], acceptWarnings: boolean, onTick: (seconds: number, what: string) => void,
    digest?: string): Promise<string>;
  /** How often to read the spools again while the panel is open. */
  pollMs: number;
  /** A line under filament `filament` (1-based; e.g. the preset it was sliced with). */
  note?(filament: number): string;
  /** Slice again with filament i on nozzle nozzles[i - 1] (1 = left, 2 = right), or null for Bambu's own choice;
   *  resolves with the new header (time, weight). Absent: the nozzles cannot be changed here. */
  renozzle?(nozzles: number[] | null, onTick: (seconds: number, what: string) => void): Promise<(string | HTMLElement)[]>;
  /** The nozzles the user chose for the current print file (null: Bambu chose them). */
  nozzles?(): number[] | null;
  /** Whether plan `m` names the nozzles the file was really sliced on (absent: it does). An older beambam reports
   *  the map asked for (all left under Bambu's own split), and a Left/Right pick built on that would move the other
   *  filaments too: without it the nozzle switches are not offered. */
  nozzlesKnown?(m: PrintMapping): boolean;
  /** The build plate on the printer as last read (its marker): a change re-checks the plan like a spool change. */
  plate?(): string | null | undefined;
  /** Hand this file to Bambu Connect (the daemon's machine, the user's Bambu login, no signing key); resolves with
   *  the URL opened. Present only where that can work (beambam reports Bambu Connect installed). Shown below Start
   *  as another way to print, for a beambam that cannot sign a print start itself. */
  connect?(): Promise<string>;
  /** Why this beambam cannot sign a print start itself (so Bambu Connect is the way): a short reason, shown as a
   *  note above the Bambu Connect button. Absent when it can sign, or does not say. */
  signingNote?: string;
  /** Track-switch inlets shared across the nozzles for these trays (file order) and sliced nozzles (1 left, 2 right),
   *  with the ways round them (`pipeline.inlet_advice`). Absent: not checked here. */
  inlets?(slots: number[], nozzles: number[]): Promise<InletAdvice>;
  /** The current print file's time (s), for the time of each way; null when unknown. */
  seconds?(): number | null;
  /** The user chose these trays (file order) in the panel: later slices of this figure should print from them. */
  useSpools?(slots: number[]): void;
}

/** Every filament's sliced nozzle (index 0 = filament 1) as plan `m` names it; unlisted and "both" = 1. */
export function slicedNozzles(m: PrintMapping, n: number): number[] {
  const out = new Array<number>(Math.max(n, ...m.filaments.map((f) => f.filament))).fill(1);
  for (const f of m.filaments) out[f.filament - 1] = nozzleNumber(f.nozzle) ?? 1;
  return out;
}

/**
 * "≈ 28 min (−16 min)": an inlet option's print time, or only its difference from printing as it is. The sliced
 * time leaves the reloads out (the printer's firmware does them, not the G-code), so printing as it is takes the
 * sliced time + `reload_s`, and each way that much minus what it saves.
 */
export function inletTime(opt: InletOption, advice: InletAdvice, sliced: number | null,
  fmt: (s: number) => string): string {
  const diff = opt.seconds - (advice.seconds ?? opt.seconds);
  const delta = Math.round(diff / 60);
  const d = opt.kind === "keep" ? (sliced != null && sliced > 0 ? `the slicer's ${fmt(sliced)} leaves the reloads out`
    : "as sliced, plus the reloads")
    : delta === 0 ? "same time" : `${delta < 0 ? "−" : "+"}${fmt(Math.abs(delta) * 60)}`;
  return sliced != null && sliced > 0 ? `≈ ${fmt(Math.max(60, sliced + (advice.reload_s ?? 0) + diff))} (${d})` : d;
}

/** A move option is done when every destination tray holds the moved spool's colour (and material reading). */
export function movesDone(opt: InletOption, trays: AmsSlot[]): string[] {
  const missing: string[] = [];
  for (const m of opt.moves) {
    const t = trays.find((x) => x.label === m.to);
    if (!t || t.colour.toUpperCase().slice(0, 7) !== m.colour.toUpperCase().slice(0, 7)) missing.push(`${m.spool} → ${m.to}`);
  }
  return missing;
}

/** The nozzle number (1 = left, 2 = right) beambam's plan names, or null ("-": one nozzle; "both": either). */
export function nozzleNumber(name: string): 1 | 2 | null {
  return name === "left" ? 1 : name === "right" ? 2 : null;
}

/** Every filament's nozzle (index 0 = filament 1) as the plan has it, with filament `filament` moved to `to`.
 *  Filaments the plan does not list (unused) and "both" print on the left, Bambu's default. */
export function nozzlesWith(m: PrintMapping, filament: number, to: 1 | 2): number[] {
  const n = Math.max(filament, ...m.filaments.map((f) => f.filament));
  const out = new Array<number>(n).fill(1);
  for (const f of m.filaments) out[f.filament - 1] = nozzleNumber(f.nozzle) ?? 1;
  out[filament - 1] = to;
  return out;
}

type Filament = PrintMapping["filaments"][number];

/**
 * Whether beambam's plan names the nozzles the print file was really sliced on: every filament the plan puts on
 * the left or right matches `sliced` (the file's own slice_info, `nozzle` 1 = left, 2 = right, per filament). An
 * older beambam reports the map asked for (all left under Bambu's own split); a file whose nozzles are unknown
 * cannot vouch for the plan either.
 */
export function planNamesSlicedNozzles(m: PrintMapping,
  sliced: readonly { filament: number; nozzle?: number | null }[]): boolean {
  return m.filaments.every((f) => {
    const n = nozzleNumber(f.nozzle);
    if (n === null) return true;                     // one nozzle, or "both": nothing to vouch for
    const s = sliced.find((x) => x.filament === f.filament)?.nozzle;
    return s === n;
  });
}

/**
 * The user's colour -> slot choices (`Params.filament_map`, 1-based positions in the AMS list) carried over a new
 * reading of the spools: each keeps the tray it named (by slot number), and is dropped when that tray is no longer
 * loaded. Positions past the list ("a new slot") keep their distance past its end. Null when nothing is left.
 */
export function remapFilamentMap(map: Record<string, number> | null, before: readonly AmsSlot[],
  after: readonly AmsSlot[]): Record<string, number> | null {
  if (!map) return null;
  const out: Record<string, number> = {};
  for (const [colour, pos] of Object.entries(map)) {
    if (pos > before.length) {
      out[colour] = pos - before.length + after.length;
      continue;
    }
    const slot = before[pos - 1]?.slot;
    const at = after.findIndex((a) => a.slot === slot);
    if (at >= 0) out[colour] = at + 1;
  }
  return Object.keys(out).length ? out : null;
}

/** What makes two readings of the printer different for printing: each tray's material, colour and name, and the
 *  build plate on it (beambam's plan warns when that is not the one the file was sliced for). */
export function traySignature(trays: AmsSlot[], plate: string | null = null): string {
  return trays.map((t) => `${t.slot}:${t.type}:${t.colour.toUpperCase()}:${t.name}`).sort().join("|") +
    `|plate:${plate ?? ""}`;
}

/** The trays beambam assigned, file order; null when one has none (it cannot print yet). */
export function slotsFromPlan(m: PrintMapping, base: number[] | null = null): number[] | null {
  if (m.filaments.some((f) => typeof f.tray?.tray_id !== "number")) return null;
  // Filament-indexed (index 0 = filament 1): beambam's plan lists the used filaments only, so filaments the
  // plate does not use keep their entry from `base` (the trays the print was sliced for: one per project
  // filament, which the local server requires), else -1. beambam reads either form by filament number.
  const n = Math.max(base?.length ?? 0, ...m.filaments.map((f) => f.filament));
  const out = Array.from({ length: n }, (_, i) => base?.[i] ?? -1);
  for (const f of m.filaments) out[f.filament - 1] = f.tray!.tray_id;
  return out;
}

/** Picker choices: the loaded spools, plus the filament's current tray if it is no longer loaded. */
export function trayChoices(trays: AmsSlot[], f: Filament, current: number | undefined): SlotChoice[] {
  const out: SlotChoice[] = trays.map((t) => ({
    value: t.slot, label: t.label, colour: t.colour, detail: [t.type, t.name].filter(Boolean).join(" · "),
  }));
  if (current === undefined) {
    out.push({ value: -1, label: "No spool", colour: null, detail: "pick the spool to print it from" });
  } else if (!trays.some((t) => t.slot === current)) {
    out.push({ value: current, label: f.tray?.label.replace(/ \(slot \d+\)$/, "") ?? `slot ${current}`,
      colour: null, detail: "not loaded now" });
  }
  return out;
}

/** "12:03:04" */
const clock = (d: Date): string => d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function swatch(colour: string, text = ""): HTMLSpanElement {
  const s = el("span", "fig-sw", text);
  s.style.background = colour || "transparent";
  if (/^#[0-9a-f]{6}/i.test(colour)) s.style.color = textOn(colour.slice(0, 7));
  return s;
}

/**
 * The "Send with Bambu Connect" way to print, below Start: for a beambam that cannot sign a print start itself but
 * can hand the sliced file to Bambu Connect (Bambu's own bridge app on its machine), which prints with the user's
 * Bambu login — no signing key. Nothing is added when the source offers neither (the usual case, and the local
 * server).
 */
export function appendConnect(panel: HTMLElement, src: ConfirmSource): void {
  if (!src.connect && !src.signingNote) return;
  const box = el("div", "pc-connect");
  if (src.signingNote) {
    box.append(el("div", "muted", `This beambam cannot sign a print start yet (${src.signingNote}).` +
      (src.connect ? " Bambu Connect can send it with your Bambu login instead:" : "")));
  }
  if (src.connect) {
    const send = src.connect;
    const btn = el("button", "btn wide", "Send with Bambu Connect…");
    btn.type = "button";
    const msg = el("div", "muted");
    msg.setAttribute("aria-live", "polite");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "Opening Bambu Connect…";
      msg.className = "muted";
      msg.textContent = "";
      try {
        await send();
        msg.className = "ok-text";
        msg.textContent = "Opened in Bambu Connect: choose the printer and filaments there, then press Send.";
      } catch (e) {
        msg.className = "err";
        msg.textContent = (e as Error).message;
      } finally {
        btn.disabled = false;
        btn.textContent = "Send with Bambu Connect…";
      }
    });
    box.append(btn, msg);
  }
  panel.append(box);
}

/**
 * Fill `box` with the confirm panel. `header`: what the file is (name, time, weight, beambam's file check).
 * `initial`: the trays the print was sliced for, or null to start from beambam's choice. Returns a stop
 * function (also called by Cancel, and when `box` leaves the page).
 */
export function openPrintConfirm(box: HTMLElement, src: ConfirmSource, initial: number[] | null,
  header: (string | HTMLElement)[], notes: string[] = []): () => void {
  let slots = initial;
  let trays: AmsSlot[] = [];
  let traySig = "";
  let mapping: PrintMapping | null = null;
  let starting = false;
  let reslicing = false;
  let stopped = false;
  let timer: number | null = null;
  /** A spool read in flight: `tick` is single-flight, so a kick while one awaits (a failed Start, the tab shown
   *  again) cannot start a second poll loop; the running one schedules the next read. */
  let ticking = false;
  let replanning: Promise<void> | null = null;
  /** Spool checks asked for and not answered yet (Start print stays off meanwhile). */
  let pending = 0;
  const retryButton = (): HTMLButtonElement => {
    const b = el("button", "btn", "Check again");
    b.type = "button";
    b.addEventListener("click", () => void replan(""));
    return b;
  };

  const panel = el("div", "print-plan print-confirm");
  const head = el("div", "pc-head");
  head.append(...header.map((x) => (typeof x === "string" ? el("div", "", x) : x)));
  const nozzleInfo = el("div", "pc-nozzles");
  const inletBox = el("div", "pc-inlets");
  inletBox.setAttribute("aria-live", "polite");
  /** The inlet question: its key (trays + nozzles asked about), the answer, and the user's choice for that key. */
  let inletKey = "";
  let inletAdvice: InletAdvice | null = null;
  let inletAsking = false;
  let inletKept = "";                    // the key the user chose "Print as it is" for
  let inletMove: InletOption | null = null;   // a move the user is doing by hand
  let inletMsg = "";
  const sync = el("div", "muted pc-sync");
  sync.setAttribute("aria-live", "polite");
  const rows = el("div", "pc-rows");
  rows.setAttribute("role", "list");
  const check = el("div", "print-check");
  const startBtn = el("button", "btn primary", "Start print");
  const cancelBtn = el("button", "btn", "Cancel");
  const status = el("div", "muted");
  status.setAttribute("aria-live", "polite");
  const buttons = el("div", "row");
  buttons.append(startBtn, cancelBtn);
  panel.append(head, nozzleInfo, inletBox, sync, rows, check,
    el("div", "muted", "Check the plate is clean and the spools are right: this starts the printer."), buttons, status);
  appendConnect(panel, src);
  box.replaceChildren(panel);

  const stop = (): void => {
    stopped = true;
    if (timer !== null) clearTimeout(timer);
    timer = null;
    document.removeEventListener("visibilitychange", onVisible);
  };

  /** A panel replaced by another one (or whose box left the page) does nothing more: its late answers must not
   *  redraw, nor close the spool list open in the panel now on screen (`closeSlotPicker` is page-wide). */
  const inert = (): boolean => stopped || !panel.isConnected;
  /** The nozzle switches for plan `m`: the source can slice again and the plan names the sliced nozzles. */
  const canRenozzle = (m: PrintMapping): boolean => !!src.renozzle && (src.nozzlesKnown?.(m) ?? true);
  const readSig = (now: AmsSlot[]): string => traySignature(now, src.plate?.() ?? null);

  const render = (): void => {
    if (inert()) return;
    closeSlotPicker();
    const m = mapping;
    if (!m) return;
    rows.replaceChildren(...m.filaments.map((f) => {
      const row = el("div", `slot-row pc-row${f.errors.length ? " bad" : f.warnings.length ? " warn" : ""}`);
      row.setAttribute("role", "listitem");
      const what = el("span", "pc-fil");
      what.append(swatch(f.colour, String(f.filament)),
        el("span", "", `${f.type}${f.nozzle && !(canRenozzle(m) && nozzleNumber(f.nozzle)) ? ` · ${f.nozzle} nozzle` : ""} prints from`));
      const current = f.tray?.tray_id;
      const picker = slotPicker({
        choices: trayChoices(trays, f, current),
        value: current ?? -1,
        figureColour: f.colour.slice(0, 7),
        ariaLabel: `Spool for filament ${f.filament}`,
        onChange: (v) => {
          if (v < 0 || reslicing || starting) return;
          const base = [...(slotsFromPlan(m, slots ?? initial) ?? slots ?? initial ?? [])];
          while (base.length < f.filament) base.push(-1);
          base[f.filament - 1] = v;
          slots = base;
          void replan("");
        },
      });
      const verdict = el("span", "pc-verdict", f.errors.length ? "✗" : f.warnings.length ? "⚠" : "✓");
      verdict.title = [...f.errors, ...f.warnings].join("\n") || "matches";
      // Filament and verdict on one line, the spool picker under it: a phone-width card has no room for
      // all three side by side.
      row.append(what, verdict, picker);
      const lines = el("div", "pc-lines");
      const nz = nozzleNumber(f.nozzle);
      if (canRenozzle(m) && nz !== null) lines.append(nozzleSwitch(m, f.filament, nz));
      const note = src.note?.(f.filament);
      if (note) lines.append(el("div", "muted", note));
      for (const e of f.errors) lines.append(el("div", "err", `✗ ${e}`));
      for (const w of f.warnings) lines.append(el("div", "warn-text", `⚠ ${w}`));
      const wrap = el("div", "pc-item");
      wrap.append(row, lines);
      return wrap;
    }));
    const verdict = m.errors.length ? "beambam will not start this print: fix the ✗ rows (pick another spool, or load one)."
      : m.warnings.length ? "Check (beambam): Start print accepts the ⚠ warnings."
        : "Spool check (beambam): every spool matches.";
    check.replaceChildren(el("div", "", verdict), ...printWarnings(m).map((w) => el("div", "warn-text", `⚠ ${w}`)),
      ...m.notes.map((n) => el("div", "muted", n)));
    startBtn.disabled = starting || reslicing || pending > 0 || m.errors.length > 0 || !slotsFromPlan(m, slots) ||
      inletBlocks();
    if (inletBlocks() && !m.errors.length) {
      check.append(el("div", "warn-text", inletAsking ? "Checking the track-switch inlets…"
        : "⚠ Choose how to print it in the track-switch box above, then Start print."));
    }
    showNozzleInfo();
    showInlets();
    void askInlets(m);
  };

  /** Start print waits while the inlet question is open: asked and not answered, or reloads the user did not accept. */
  const inletBlocks = (): boolean => {
    if (!src.inlets) return false;
    if (inletAsking) return true;
    return !!inletAdvice?.reloads && inletKept !== inletKey;
  };

  /** Ask the engine about plan `m`'s trays and sliced nozzles, once per (trays, nozzles). */
  const askInlets = async (m: PrintMapping): Promise<void> => {
    const ask = src.inlets;
    const s = slotsFromPlan(m, slots ?? initial);
    if (!ask || !s || reslicing || starting) return;
    const nz = slicedNozzles(m, s.length);
    const key = `${s.join(",")}|${nz.join(",")}`;
    if (key === inletKey) return;
    inletKey = key;
    inletAdvice = null;
    inletAsking = true;
    inletMsg = "";
    render();
    try {
      const adv = await ask(s, nz);
      if (inert() || key !== inletKey) return;
      inletAdvice = adv;
    } catch (e) {
      if (inert() || key !== inletKey) return;
      inletAdvice = null;
      inletMsg = `Could not check the track-switch inlets: ${(e as Error).message}`;
    }
    inletAsking = false;
    render();
  };

  /** The track-switch box: what happens, and the ways to print it, each with its time and a button. */
  const showInlets = (): void => {
    const adv = inletAdvice;
    if (inletMsg && !adv) {
      inletBox.replaceChildren(el("div", "muted", inletMsg));
      return;
    }
    if (!adv?.reloads || !adv.options?.length) {
      inletBox.replaceChildren();
      return;
    }
    const sliced = src.seconds?.() ?? null;
    const shared = adv.shared ?? [];
    const intro = el("div", "warn-text", `⚠ ${shared.join(" and ")} come in through the same track-switch inlet. The ` +
      `printer keeps one filament per inlet, so each switch between the nozzles unloads one and feeds the other: ` +
      `about ${adv.reloads} reloads. How do you want to print it?`);
    const list = el("div", "pc-inlet-options");
    list.setAttribute("role", "list");
    for (const opt of adv.options) {
      const card = el("div", `pc-inlet-option${opt.kind === "keep" && inletKept === inletKey ? " chosen" : ""}`);
      card.setAttribute("role", "listitem");
      const top = el("div", "pc-inlet-top");
      top.append(el("strong", "", opt.title), el("span", "pc-inlet-time", inletTime(opt, adv, sliced, formatDuration)));
      card.append(top, el("div", "muted", opt.detail));
      if (opt.kind === "move" && inletMove) {
        const steps = el("ol", "pc-inlet-steps");
        for (const mv of opt.moves) {
          const li = el("li");
          li.append(swatch(mv.colour), el("span", "", ` Take the spool out of ${mv.spool} and put it in ${mv.to}` +
            (mv.swap_with ? `; put the spool from ${mv.to} into ${mv.spool}.` : ".")));
          steps.append(li);
        }
        const done = el("button", "btn small primary", "Done: check the spools");
        done.type = "button";
        done.disabled = reslicing || starting;
        done.addEventListener("click", () => void finishMove(opt));
        const back = el("button", "btn small", "Back");
        back.type = "button";
        back.addEventListener("click", () => { inletMove = null; inletMsg = ""; render(); });
        const row = el("div", "row");
        row.append(done, back);
        card.append(steps, row);
        if (inletMsg) card.append(el("div", "warn-text", inletMsg));
      } else {
        const btn = el("button", `btn small${opt.kind === "keep" ? "" : " primary"}`,
          opt.kind === "keep" ? (inletKept === inletKey ? "Chosen" : "Print as it is")
            : opt.kind === "move" ? "Show me what to move" : opt.nozzles ? "Use this (slices again)" : "Use this");
        btn.type = "button";
        btn.disabled = reslicing || starting || (opt.kind === "keep" && inletKept === inletKey);
        btn.addEventListener("click", () => void chooseInlet(opt));
        card.append(btn);
      }
      list.append(card);
    }
    inletBox.replaceChildren(intro, list);
  };

  /** Apply the way the user picked: nothing changes on the printer until Start print. */
  const chooseInlet = async (opt: InletOption): Promise<void> => {
    if (reslicing || starting) return;
    inletMsg = "";
    if (opt.kind === "keep") {
      inletKept = inletKey;
      render();
      return;
    }
    if (opt.kind === "move") {
      inletMove = opt;
      render();
      return;
    }
    await applyInlet(opt, opt.kind === "spools" ? "the other spools" : "the nozzles that suit the inlets");
  };

  /** Trays and/or nozzles of an option: new trays are checked with beambam; new nozzles slice again. */
  const applyInlet = async (opt: InletOption, what: string): Promise<void> => {
    if (opt.slots) {
      slots = [...opt.slots];
      src.useSpools?.(slots);
    }
    const nowNozzles = mapping ? slicedNozzles(mapping, opt.nozzles?.length ?? 0) : null;
    if (opt.nozzles && (!nowNozzles || opt.nozzles.some((n, i) => n !== (nowNozzles[i] ?? 1)))) {
      await renozzle(opt.nozzles, what);
    } else {
      await replan(`Printing from ${what}: checked with beambam.`);
    }
  };

  /** After moving spools by hand: read the spools; when each moved spool is where it should be, use it. */
  const finishMove = async (opt: InletOption): Promise<void> => {
    try {
      trays = await src.trays();
      traySig = readSig(trays);
    } catch (e) {
      inletMsg = `Could not read the printer's spools: ${(e as Error).message}`;
      render();
      return;
    }
    const missing = movesDone(opt, trays);
    if (missing.length) {
      inletMsg = `Not there yet (read at ${clock(new Date())}): ${missing.join(", ")}. The AMS reads a spool a few ` +
        "seconds after it is loaded.";
      render();
      return;
    }
    inletMove = null;
    // The advice was asked for the trays before the move: its option names where the spool is now.
    await applyInlet(opt, "the moved spool");
  };

  /** "Left | Right" for one filament: picking the other nozzle slices the print again. */
  const nozzleSwitch = (m: PrintMapping, filament: number, current: 1 | 2): HTMLElement => {
    const wrap = el("div", "pc-nozzle");
    const seg = el("div", "seg");
    seg.setAttribute("role", "radiogroup");
    seg.setAttribute("aria-label", `Nozzle for filament ${filament}`);
    for (const [n, name] of [[1, "Left"], [2, "Right"]] as const) {
      const b = el("button", "", name);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(n === current));
      b.disabled = reslicing || starting;
      b.addEventListener("click", () => {
        if (n !== current) void renozzle(nozzlesWith(m, filament, n), `filament ${filament} on the ${name.toLowerCase()} nozzle`);
      });
      seg.append(b);
    }
    wrap.append(el("span", "muted", "nozzle"), seg);
    return wrap;
  };

  /** Who chose the nozzles, with a way back to Bambu's choice. */
  const showNozzleInfo = (): void => {
    const twoNozzles = mapping?.filaments.some((f) => nozzleNumber(f.nozzle) !== null) ?? false;
    if (!mapping || !canRenozzle(mapping) || !twoNozzles) {
      // e.g. "Update beambam to choose each filament's nozzle here." (an older daemon)
      nozzleInfo.replaceChildren(...(twoNozzles ? notes.map((n) => el("div", "muted", n)) : []));
      return;
    }
    const mine = src.nozzles?.() ?? null;
    if (!mine) {
      nozzleInfo.replaceChildren(el("div", "muted",
        "Nozzles: Bambu's choice (fewest filament changes). Pick Left or Right under a filament to slice it again that way."));
      return;
    }
    const reset = el("button", "btn small", "Let Bambu choose");
    reset.type = "button";
    reset.disabled = reslicing || starting;
    reset.addEventListener("click", () => void renozzle(null, "Bambu's choice of nozzles"));
    nozzleInfo.replaceChildren(el("div", "muted", "Nozzles: your choice (the time above is for it)."), reset);
  };

  /** Slice again for other nozzles; the header and the spool check follow the new print file. */
  const renozzle = async (nozzles: number[] | null, what: string): Promise<void> => {
    if (!src.renozzle || reslicing || starting) return;
    reslicing = true;
    closeSlotPicker();
    render();
    status.textContent = `Slicing again with ${what}…`;
    try {
      const next = await src.renozzle(nozzles, (sec, step) => {
        status.textContent = `Slicing again with ${what}: ${step || "slicing"}… ${Math.round(sec)} s`;
      });
      if (stopped) return;
      head.replaceChildren(...next.map((x) => (typeof x === "string" ? el("div", "", x) : x)));
      reslicing = false;
      await replan("");
      // In the status line, not the spool line: the next spool read (every few seconds) rewrites that one.
      if (!stopped) status.textContent = `Sliced again with ${what} at ${clock(new Date())}: the time above is for it.`;
    } catch (e) {
      if (stopped) return;
      reslicing = false;
      status.textContent = `Could not slice again: ${(e as Error).message}`;
      render();
    }
  };

  const replan = (reason: string): Promise<void> => {
    // Until this check answers, Start print would send the previous spools: keep it off and say so.
    pending++;
    startBtn.disabled = true;
    check.replaceChildren(el("div", "muted", "Checking the spools with beambam…"));
    const run = async (): Promise<void> => {
      try {
        mapping = await src.plan(slots);
        if (stopped) return;
        slots = slotsFromPlan(mapping, slots ?? initial) ?? slots;
        pending--;
        render();
        if (reason) sync.textContent = reason;
      } catch (e) {
        pending--;
        if (stopped) return;
        // Keep the last plan's rows on screen and offer a retry (a one-off failure must not kill the panel).
        check.replaceChildren(el("div", "err", `Spool check failed: ${(e as Error).message}`),
          retryButton());
        startBtn.disabled = true;
      }
    };
    replanning = (replanning ?? Promise.resolve()).then(run);
    return replanning;
  };

  /** Read the spools; re-check the plan when they changed. Runs every `pollMs` while visible. */
  const tick = async (): Promise<void> => {
    if (ticking) return;                  // the read in flight schedules the next one
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (stopped) return;
    if (inert()) { stop(); return; }
    ticking = true;
    try {
      // An open spool list or a print being sent: read again later rather than redraw under the finger.
      if (!document.hidden && !starting && !reslicing && !document.querySelector(".slot-list")) {
        try {
          const now = await src.trays();
          if (inert()) return;
          const sig = readSig(now);
          const changed = traySig !== "" && sig !== traySig;
          trays = now;
          traySig = sig;
          if (changed) await replan(`The printer's spools or plate changed at ${clock(new Date())}: checked again.`);
          else sync.textContent = `Spools read from the printer at ${clock(new Date())} (every ${Math.round(src.pollMs / 1000)} s).`;
        } catch (e) {
          if (!inert()) sync.textContent = `Could not read the printer's spools: ${(e as Error).message}`;
        }
      }
    } finally {
      ticking = false;
    }
    if (!stopped && !document.hidden && timer === null) timer = window.setTimeout(() => void tick(), src.pollMs);
  };
  const onVisible = (): void => {
    if (!document.hidden && timer === null && !stopped) void tick();
  };
  document.addEventListener("visibilitychange", onVisible);

  startBtn.addEventListener("click", async () => {
    const m = mapping;
    const s = m ? slotsFromPlan(m, slots ?? initial) : null;
    if (!m || !s || m.errors.length || reslicing || pending > 0) return;
    starting = true;
    startBtn.disabled = true;
    cancelBtn.disabled = true;
    status.textContent = "Sending to the printer…";
    try {
      // The warnings on screen when Start print was pressed are the user's OK; beambam checks the spools again.
      const said = await src.start(s, m.warnings.length > 0, (sec, what) => {
        status.textContent = `${what || "Sending"}… ${Math.round(sec)} s`;
      }, m.digest);
      const last = said.split("\n").filter(Boolean).slice(-1)[0] ?? "";
      status.textContent = last ? `Started: ${last}.` : "Started.";
      stop();
    } catch (e) {
      if (inert()) return;
      status.textContent = (e as Error).message;
      starting = false;
      cancelBtn.disabled = false;
      render();
      // Check again: beambam may have refused because the plan changed since it was shown (its 409), and Start
      // must not stay on the plan it refused. Then resume the spool reads (single-flight: no second loop).
      void replan("");
      void tick();
    }
  });
  cancelBtn.addEventListener("click", () => {
    stop();
    closeSlotPicker();
    box.replaceChildren();
  });

  sync.textContent = "Reading the printer's spools…";
  startBtn.disabled = true;
  void (async () => {
    ticking = true;                       // the first read: a kick meanwhile must not start a second loop
    try {
      trays = await src.trays();
      traySig = readSig(trays);
      sync.textContent = `Spools read from the printer at ${clock(new Date())} (every ${Math.round(src.pollMs / 1000)} s).`;
    } catch (e) {
      sync.textContent = `Could not read the printer's spools: ${(e as Error).message}`;
    } finally {
      ticking = false;
    }
    await replan("");
    if (!stopped && timer === null) timer = window.setTimeout(() => void tick(), src.pollMs);
  })();
  return stop;
}

/**
 * The plan's warnings about the print as a whole (the plate on the printer is not the one the file was sliced for),
 * not shown on a filament's row: beambam's flat list names a filament's own as "filament N: …".
 */
export function printWarnings(m: PrintMapping): string[] {
  return m.warnings.filter((w) => !/^filament \d+: /.test(w));
}
