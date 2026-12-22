/**
 * "Print as pieces by colour" (Colours card): cut a painted figure into pieces along the seams between its colour
 * groups, a square peg on each piece and a socket in the body (the engine's colorsplit.py), and open the pieces as a
 * new file that prints them one after another on one plate, each round its own prime tower (spliced). Each colour
 * is given to the body or to a piece; the engine suggests a grouping (a flame or a hat that meets the body along one
 * short seam), which the user can change.
 */
import type { Params, SplitGroups, SplitResult } from "./types";

export interface ColourSplitHost {
  session(): string | null;
  params(): Params;
  groups(): Promise<SplitGroups>;
  split(groups: number[][]): Promise<{ result: SplitResult; file: File }>;
  /** Open the new file of pieces (the normal open path: it joins, fits and analyses them). */
  open(file: File): Promise<void>;
  busy(on: boolean, text?: string): void;
  toast(msg: string): void;
}

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => document.getElementById(id) as T;

/** Pieces a colour can go to: the body (0) and up to this many more. */
export const MAX_PIECES = 3;

/** Filament groups from one choice per colour (index: 0 = body, 1.. = pieces), the body first, empty pieces
 * dropped and the rest renumbered in order; null when no colour goes to a piece. */
export function groupsFrom(choice: Map<number, number>): number[][] | null {
  const by: number[][] = Array.from({ length: MAX_PIECES + 1 }, () => []);
  for (const [filament, piece] of [...choice.entries()].sort((a, b) => a[0] - b[0])) {
    by[Math.max(0, Math.min(MAX_PIECES, piece))].push(filament);
  }
  const pieces = by.slice(1).filter((g) => g.length);
  if (!pieces.length || !by[0].length) return null;
  return [by[0], ...pieces];
}

/** The choice per colour that `groups` (body first) describes; colours in none go to the body. */
export function choiceFrom(filaments: number[], groups: number[][]): Map<number, number> {
  const out = new Map<number, number>();
  for (const f of filaments) {
    const k = groups.findIndex((g) => g.includes(f));
    out.set(f, k > 0 ? k : 0);
  }
  return out;
}

/** The line under the rows for a suggestion: how many pieces, and the estimated colour changes either way. */
export function suggestionText(g: SplitGroups): string {
  const n = g.groups.length - 1;
  if (n < 1) return "";
  const est = g.changes ? ` About ${g.changes.split} colour changes instead of ${g.changes.whole} printed whole (an estimate).` : "";
  return `Suggested: ${n} piece${n > 1 ? "s" : ""} besides the body.${est}`;
}

export class ColourSplit {
  private data: SplitGroups | null = null;
  private choice = new Map<number, number>();
  private shownFor = "";
  private running = false;

  constructor(private host: ColourSplitHost) {
    $<HTMLDetailsElement>("splitBox").addEventListener("toggle", () => {
      if ($<HTMLDetailsElement>("splitBox").open) void this.refresh();
    });
    $("splitSuggest").addEventListener("click", () => void this.refresh(true));
    $("splitGo").addEventListener("click", () => void this.run());
  }

  /** A new figure (or new colours): suggest again the next time the box is open. */
  reset(): void {
    this.data = null;
    this.shownFor = "";
    this.choice.clear();
    $("splitRows").replaceChildren();
    $("splitInfo").textContent = "";
    if ($<HTMLDetailsElement>("splitBox").open) void this.refresh();
  }

  private key(): string {
    const p = this.host.params();
    return JSON.stringify([this.host.session(), p.paint ?? null, p.colours ?? null, p.colour_map ?? null,
      p.texture_colours ?? null, p.rotate_x, p.rotate_y, p.rotate_z, p.limbs ?? null]);
  }

  private async refresh(force = false): Promise<void> {
    if (!this.host.session() || this.running) return;
    const key = this.key();
    if (!force && this.data && key === this.shownFor) return;
    $("splitInfo").textContent = "Looking for colours that come off along one seam…";
    $<HTMLButtonElement>("splitGo").disabled = true;
    try {
      this.data = await this.host.groups();
      this.shownFor = key;
      this.choice = choiceFrom(this.data.colours.map((c) => c.filament), this.data.groups);
      this.render();
      $("splitInfo").textContent = this.data.note || suggestionText(this.data);
    } catch (e) {
      $("splitInfo").textContent = (e as Error).message;
    }
  }

  private render(): void {
    const rows = $("splitRows");
    rows.replaceChildren();
    for (const c of this.data?.colours ?? []) {
      const sel = document.createElement("select");
      sel.setAttribute("aria-label", `Piece for filament ${c.filament}`);
      for (let k = 0; k <= MAX_PIECES; k++) {
        const o = document.createElement("option");
        o.value = String(k);
        o.textContent = k === 0 ? "Body" : `Piece ${k + 1}`;
        sel.append(o);
      }
      sel.value = String(this.choice.get(c.filament) ?? 0);
      sel.addEventListener("change", () => {
        this.choice.set(c.filament, Number(sel.value));
        this.updateButton();
      });
      const sw = document.createElement("span");
      sw.className = "swatch";
      sw.style.background = c.colour;
      const label = document.createElement("span");
      label.textContent = `${c.filament} · ${Math.round(c.share * 100)} %`;
      label.className = "muted";
      const row = document.createElement("label");
      row.className = "row split-row";
      row.append(sw, label, sel);
      rows.append(row);
    }
    this.updateButton();
  }

  private updateButton(): void {
    const groups = groupsFrom(this.choice);
    const go = $<HTMLButtonElement>("splitGo");
    go.disabled = !groups || this.running;
    go.textContent = groups ? `Split into ${groups.length} pieces` : "Split into pieces";
  }

  private async run(): Promise<void> {
    const groups = groupsFrom(this.choice);
    if (!groups || this.running) return;
    this.running = true;
    this.updateButton();
    this.host.busy(true, "Cutting the figure into pieces…");
    let opened = false;
    try {
      const { result, file } = await this.host.split(groups);
      this.host.busy(false);
      const pegs = result.pieces.slice(1).map((p) => `${p.name}: ${p.peg_mm.toFixed(1)} mm peg, ${p.depth_mm.toFixed(1)} mm deep`);
      await this.host.open(file);
      opened = true;
      const est = result.changes ? ` About ${result.changes.split} colour changes instead of ${result.changes.whole}.` : "";
      this.host.toast(`Opened ${result.name}: ${result.pieces.length} pieces, printed one after another on one plate, ` +
        `each round its own prime tower. ${pegs.join("; ")}.${est}${result.notes.length ? " " + result.notes.join(" ") : ""}`);
    } catch (e) {
      $("splitInfo").textContent = (e as Error).message;
    } finally {
      this.running = false;
      this.host.busy(false);
      this.updateButton();
      // The new file's reset asked while this ran: say what the opened file offers (it is already in pieces). After
      // a failed split the figure is unchanged: keep its reason on show (a refresh replaced it with the suggestion).
      if (opened && $<HTMLDetailsElement>("splitBox").open) void this.refresh(true);
    }
  }
}
