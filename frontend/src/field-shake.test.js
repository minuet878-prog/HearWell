import { describe, expect, it } from "vitest";

import { markFieldErrors } from "./field-shake.js";

// Spec #812 F7 (#818): a field back with an error (its red frame) shakes once when it is in
// view. The script only marks which box shakes; in-view.js says when, site.css plays it.
function page(html) {
  const doc = document.implementation.createHTMLDocument("");
  doc.body.innerHTML = html;
  markFieldErrors(doc);
  return doc;
}

const shaking = (doc) =>
  [...doc.querySelectorAll(".play-once-shake[data-play-in-view]")].map(
    (el) => el.id || el.className.replace(" play-once-shake", ""),
  );

describe("markFieldErrors", () => {
  it("marks each field with an error, and only those", () => {
    const doc = page(`
      <input class="form-control" id="wrong" aria-invalid="true">
      <input class="form-control" id="right">
      <textarea class="form-control" id="wrong-text" aria-invalid="true"></textarea>`);
    expect(shaking(doc)).toEqual(["wrong", "wrong-text"]);
  });

  it("shakes the box around a field with its icon or its words, so they move as one", () => {
    const doc = page(`
      <div class="auth-input"><svg></svg><input class="form-control" aria-invalid="true"></div>
      <div class="input-group"><span>民國</span><input class="form-control" aria-invalid="true"><span>年</span></div>`);
    expect(shaking(doc)).toEqual(["auth-input", "input-group"]);
  });

  it("leaves answer choices alone: they have no red frame", () => {
    const doc = page(`<input type="radio" class="form-check-input" aria-invalid="true">`);
    expect(shaking(doc)).toEqual([]);
  });
});
