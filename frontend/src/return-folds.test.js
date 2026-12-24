import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Spec #861 (ticket #863): which fold is which, and when a return leaves one alone. Folds on real
// pages are in e2e/main_flow.py (ReturnsToFolds).
const keepState = vi.fn();
vi.mock("./return-place.js", () => ({ keepState }));

let state;

beforeEach(async () => {
  const { setUpReturnFolds } = await import("./return-folds.js");
  setUpReturnFolds(document);
  state = keepState.mock.lastCall[1];
});

afterEach(() => document.body.replaceChildren());

const open = () => [...document.querySelectorAll("details")].map((fold) => fold.open);
// What a drawing's observer is told, it is told once the drawing's own code is done.
const drawn = () => new Promise((resolve) => setTimeout(resolve));

describe("folds over a return", () => {
  it("are kept by id or number, never by their words, but the 照顧旅程 steps", () => {
    document.body.innerHTML = `
      <details><summary>中度聽損</summary></details>
      <details class="journey-about" open></details>
      <div id="chart" data-drawn-later><details open></details></div>
      <details id="sources"></details>
      <details open></details>`;
    expect(state.read()).toEqual({
      "page-1": false,
      "chart-1": true,
      sources: false,
      "page-2": true,
    });
  });

  it("are each put back once, one drawn later as it comes, without moving the others' numbers", async () => {
    document.body.innerHTML = `<div id="chart" data-drawn-later></div><details></details>`;
    state.put({ "chart-1": true, "page-1": false });
    const chart = document.getElementById("chart");
    chart.innerHTML = "<details></details>";
    await drawn();
    expect(open()).toEqual([true, false]);

    chart.innerHTML = "<details></details>";
    await drawn();
    expect(open()).toEqual([false, false]);
  });

  it("stay as the person has set them meanwhile, and so does the rest of a group", () => {
    document.body.innerHTML = `
      <details></details>
      <details name="part"></details><details name="part" open></details>
      <details></details>`;
    const [alone, , pressed] = document.querySelectorAll("details");
    alone.personSet = true;
    pressed.personSet = true;
    state.put({ "page-1": true, "page-2": true, "page-3": false, "page-4": true });
    expect(open()).toEqual([false, false, true, true]);
  });
});
