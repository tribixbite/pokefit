import { describe, expect, test } from "bun:test";
import { choiceFrom, groupsFrom, suggestionText } from "./colorsplit";

describe("Split by colour choices", () => {
  test("groups put the body first, drop empty pieces and renumber the rest", () => {
    const choice = new Map([[1, 0], [3, 0], [2, 3], [4, 3], [5, 1]]);
    expect(groupsFrom(choice)).toEqual([[1, 3], [5], [2, 4]]);
  });

  test("no piece or no body is no split", () => {
    expect(groupsFrom(new Map([[1, 0], [2, 0]]))).toBeNull();
    expect(groupsFrom(new Map([[1, 1], [2, 2]]))).toBeNull();
  });

  test("a suggestion becomes a choice per colour; colours it does not name go to the body", () => {
    const c = choiceFrom([1, 2, 3, 4], [[1, 3], [2]]);
    expect([...c.entries()]).toEqual([[1, 0], [2, 1], [3, 0], [4, 0]]);
    expect(groupsFrom(c)).toEqual([[1, 3, 4], [2]]);
  });

  test("the suggestion line gives the estimate", () => {
    expect(suggestionText({ colours: [], groups: [[1], [2]], note: "", changes: { whole: 160, split: 90 } }))
      .toBe("Suggested: 1 piece besides the body. About 90 colour changes instead of 160 printed whole (an estimate).");
    expect(suggestionText({ colours: [], groups: [], note: "" })).toBe("");
  });
});
