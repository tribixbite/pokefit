import { describe, expect, test } from "bun:test";
import { copiesOf, nearestTrays, orderText } from "./history";
import type { AmsSlot, ReprintObject, ReprintResult } from "./types";

const tray = (slot: number, colour: string): AmsSlot => ({ slot, label: `A${slot}`, colour, type: "PLA", name: "" });

describe("print again", () => {
  test("each colour goes to the closest loaded spool; a far one is flagged for the user to check", () => {
    const trays = [tray(4, "#FFF144"), tray(5, "#2850E0"), tray(0, "#F95D73")];
    expect(nearestTrays(["#FFF144", "#46A8F9"], trays)).toEqual({ slots: [4, 5], guessed: [2] });
    expect(nearestTrays(["#FFF144"], [])).toEqual({ slots: [0], guessed: [1] });
  });

  test("the order line counts runs of one filament; a copy naming none keeps the one before", () => {
    const res = { colours: ["#FFF144", "#46A8F9"], order: [
      { object: "100", filaments: [] }, { object: "101", filaments: [] }, { object: "102", filaments: [1] },
      { object: "103", filaments: [1] }] } as unknown as ReprintResult;
    expect(orderText(res)).toBe("2 × #FFF144, then 2 × #46A8F9");
  });

  test("copies follow the objects and their colours in order, empty groups dropped", () => {
    const objs = [{ id: "4", name: "Holder" }, { id: "2", name: "Tag" }] as ReprintObject[];
    expect(copiesOf(objs, [[{ count: 4, colour: "#fff144" }, { count: 4, colour: "#46a8f9" }], [{ count: 0, colour: "#000000" }]]))
      .toEqual([{ object: "4", count: 4, colour: "#FFF144" }, { object: "4", count: 4, colour: "#46A8F9" }]);
  });
});
