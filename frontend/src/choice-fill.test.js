import { beforeEach, describe, expect, it } from "vitest";

import { setUpChoiceFill } from "./choice-fill.js";

// Spec #812 F4b (#816): an answer the user just chose fills from the left and draws its tick;
// one already chosen when the page shows (a draft, 上一題, the form back with errors) does not.
// The script only says which answer was just chosen; site.css plays it. Each test gets its own
// document, so listeners from earlier tests never answer.
let doc;

function page() {
  doc = document.implementation.createHTMLDocument("");
  doc.body.innerHTML = `
    <div class="answer-app"><div class="choice-group">
      <label><input type="radio" name="q1" value="0" checked>不會</label>
      <label><input type="radio" name="q1" value="2">有時</label>
      <label><input type="radio" name="q1" value="4">會</label>
    </div></div>
    <form id="answer-form"><div class="choice-group">
      <label><input type="radio" name="form-0-score" value="0">不會</label>
      <label><input type="radio" name="form-0-score" value="2">有時</label>
    </div></form>
    <form class="compare"><div class="choice-group">
      <label><input type="radio" name="pick" value="1">2026/09/01</label>
    </div></form>`;
  setUpChoiceFill(doc);
}

const label = (name, value) => doc.querySelector(`input[name="${name}"][value="${value}"]`).closest("label");

// What the browser does when the user clicks an answer or moves to it with the arrow keys.
function choose(name, value) {
  const input = doc.querySelector(`input[name="${name}"][value="${value}"]`);
  input.checked = true;
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

const justChosen = () => [...doc.querySelectorAll("label.is-just-chosen")].map((l) => l.textContent);

function tickDrawn(name, value) {
  label(name, value).dispatchEvent(
    Object.assign(new Event("animationend", { bubbles: true }), { animationName: "choice-tick", pseudoElement: "::after" }),
  );
}

describe("answer choices fill when just chosen", () => {
  beforeEach(page);

  it("marks nothing for answers already chosen when the page shows", () => {
    expect(justChosen()).toEqual([]);
  });

  it("marks the answer the user chooses, on both answer pages", () => {
    choose("q1", "2");
    expect(justChosen()).toEqual(["有時"]);
    choose("form-0-score", "0");
    expect(justChosen()).toEqual(["有時", "不會"]);
  });

  it("leaves the answer chosen before at once when another is chosen", () => {
    choose("q1", "2");
    choose("q1", "4");
    expect(justChosen()).toEqual(["會"]);
  });

  it("lets it go once the tick is drawn, so the plain chosen look stays", () => {
    choose("q1", "2");
    tickDrawn("q1", "2");
    expect(justChosen()).toEqual([]);
  });

  it("keeps it while only the fill has ended", () => {
    choose("q1", "2");
    label("q1", "2").dispatchEvent(Object.assign(new Event("animationend", { bubbles: true }), { animationName: "choice-fill" }));
    expect(justChosen()).toEqual(["有時"]);
  });

  it("does not mark choices off the answer pages", () => {
    choose("pick", "1");
    expect(justChosen()).toEqual([]);
  });

  it("marks nothing when the page sets an answer without the user", () => {
    doc.querySelector('input[name="q1"][value="4"]').checked = true;
    expect(justChosen()).toEqual([]);
  });
});
