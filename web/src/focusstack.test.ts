import { describe, expect, test } from "bun:test";
import { FocusStack } from "./focusstack";

/** A fake camera: a name for where it looks; `focus` frames the figure wherever it is now. */
function camera() {
  const log: string[] = [];
  const cam = {
    at: "ball",
    figureAt: "ball",
    focus(move: boolean): string {
      const saved = cam.at;
      if (move) cam.at = `figure@${cam.figureAt}`;
      log.push(`focus ${move}`);
      return saved;
    },
    restore(saved: string): void {
      cam.at = saved;
      log.push(`restore ${saved}`);
    },
  };
  return { cam, log };
}

describe("FocusStack", () => {
  test("nested views end last-in first-out and put each camera back", () => {
    const { cam } = camera();
    const s = new FocusStack(cam);
    s.enter("bed");
    cam.figureAt = "bed";
    s.enter("bed");                              // a new turn: framed again, nothing saved twice
    s.enter("paint");
    expect(s.tags).toEqual(["bed", "paint"]);
    cam.at = "zoomed";
    s.leave("paint");
    expect(cam.at).toBe("figure@bed");           // the camera from before painting (the bed framing)
    cam.figureAt = "ball";
    s.leave("bed");
    expect(cam.at).toBe("ball");
    expect(s.tags).toEqual([]);
  });

  test("the bed view ending while painting: the figure is framed again, the first camera kept for the end", () => {
    const { cam } = camera();
    const s = new FocusStack(cam);
    s.enter("bed");                              // saves "ball"
    cam.figureAt = "bed";
    s.enter("paint");                            // saves the bed framing
    cam.figureAt = "ball";                       // the bed view ends: the figure is back in the ball
    s.leave("bed");
    expect(cam.at).toBe("figure@ball");          // painting goes on, framed on the figure where it now is
    s.leave("paint");
    expect(cam.at).toBe("ball");                 // not the bed framing: the camera from before the bed view
  });

  test("painting ending under the bed view keeps the bed framing; the bed view then restores the start", () => {
    const { cam } = camera();
    const s = new FocusStack(cam);
    s.enter("paint", false);                     // the dock saves "ball" and frames after layout
    cam.at = "figure@ball";
    s.enter("bed");
    cam.figureAt = "bed";
    s.leave("paint");
    expect(cam.at).toBe("figure@bed");
    cam.figureAt = "ball";
    s.leave("bed");
    expect(cam.at).toBe("ball");
  });

  test("leaving a view that is not open does nothing", () => {
    const { cam, log } = camera();
    new FocusStack(cam).leave("bed");
    expect(log).toEqual([]);
  });
});
