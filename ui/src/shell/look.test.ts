import { expect, test } from "vitest";
import { ACCENTS, accentColours, contrast, readLook, scaleStep, USUAL } from "./look";

test("a damaged or unknown look falls back to the usual one", () => {
  for (const text of [null, "", "{", "null", "[]", '{"accent":"red","scale":1000,"shade":"pink"}']) expect(readLook(text)).toEqual(USUAL);
  expect(readLook('{"accent":"#7c4dff","scale":125,"corners":"round"}')).toEqual({ ...USUAL, accent: "#7c4dff", scale: 125, corners: "round" });
});

test("words on any accent colour stay readable", () => {
  for (const colour of [...ACCENTS.map((a) => a.colour), "#000000", "#ffffff", "#ffff00", "#808080", "#00ff88"]) {
    const made = accentColours(colour);
    for (const ground of ["--select", "--select-hover"]) expect(contrast(made[ground]!, made["--on-select"]!), `${colour} ${ground}`).toBeGreaterThanOrEqual(4.5);
  }
});

test("the size moves one step and stops at both ends", () => {
  expect([scaleStep(100, 1), scaleStep(100, -1), scaleStep(150, 1), scaleStep(80, -1)]).toEqual([110, 90, 150, 80]);
});
