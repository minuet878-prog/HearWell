import { describe, expect, it, vi } from "vitest";

import { setUpSaveBuzz } from "./save-buzz.js";

// Spec #812 F8, acceptance 32–35 (ticket #819): a short buzz on Android when a button that saves
// or finishes something is pressed. Each test gets its own document, so listeners from earlier
// tests never answer.
let doc;

function page(main, navigator = { vibrate: vi.fn(() => true) }, win = {}) {
  doc = document.implementation.createHTMLDocument("");
  doc.body.innerHTML = `
    <header><form id="logout-form" method="post"><button type="submit">登出</button></form></header>
    <nav class="tab-bar"><a href="/my_hearing">我的聽力</a></nav>
    <main>${main}</main>
    <footer><button type="button" data-copy="hearwellweb@gmail.com">複製信箱</button></footer>`;
  setUpSaveBuzz({ document: doc, navigator, ...win });
  return navigator;
}

function click(selector) {
  const event = new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 });
  doc.querySelector(selector).dispatchEvent(event);
}

function submit(selector) {
  const button = doc.querySelector(selector);
  const event = new SubmitEvent("submit", { bubbles: true, cancelable: true, submitter: button });
  button.form.dispatchEvent(event);
}

const SAVE_FORM = `<form method="post"><input name="note"><button id="save" type="submit">儲存</button></form>`;

describe("buttons that buzz", () => {
  it("buzzes 20 ms once when a form that saves something is sent (the 送出中… kind)", () => {
    const { vibrate } = page(SAVE_FORM);
    submit("#save");
    expect(vibrate).toHaveBeenCalledTimes(1);
    expect(vibrate).toHaveBeenCalledWith(20);
  });

  it.each([
    ["複製連結", '<button id="copy-link" type="button" data-url="https://example.com/s/a">複製連結</button>', "#copy-link"],
    ["複製信箱", "", "[data-copy]"],
    ["the questionnaire's 送出", '<button type="button" class="btn" data-buzz><span>送出</span></button>', "[data-buzz] span"],
  ])("buzzes when %s is pressed", (_, main, selector) => {
    const { vibrate } = page(main);
    click(selector);
    expect(vibrate).toHaveBeenCalledWith(20);
  });
});

describe("presses that do not buzz", () => {
  it.each([
    ["a plain link", '<a href="/guide">選配指引</a>', "main a"],
    ["a card", '<a class="entry-card" href="/screening/1"><h2>HHIE-S</h2></a>', ".entry-card h2"],
    ["a tab", "", ".tab-bar a"],
    ["an answer choice", '<label><input type="radio" name="a" value="4">是</label>', "input"],
    ["上一題", '<button type="button" class="btn">上一題</button>', "button"],
    ["下一題", '<button type="button" class="btn">下一題</button>', "button"],
    ["取消", '<a class="btn btn-outline-primary" href="/account">取消</a>', "main a"],
  ])("does not buzz for %s", (_, main, selector) => {
    const { vibrate } = page(main);
    click(selector);
    expect(vibrate).not.toHaveBeenCalled();
  });

  it.each([
    ["the header's 登出", "", "#logout-form button"],
    ["a search form", '<form method="get"><button id="find" type="submit">搜尋</button></form>', "#find"],
  ])("does not buzz when %s is sent", (_, main, selector) => {
    const { vibrate } = page(main);
    submit(selector);
    expect(vibrate).not.toHaveBeenCalled();
  });

  it("does not buzz for a sending another helper has already stopped (a second press)", () => {
    const { vibrate } = page(SAVE_FORM);
    doc.querySelector("main form").addEventListener("submit", (event) => event.preventDefault());
    submit("#save");
    expect(vibrate).not.toHaveBeenCalled();
  });
});

// Acceptance 35: a buzz is not motion on the screen, so reduced motion buzzes as before.
describe("reduced motion", () => {
  it("still buzzes 20 ms for a save and a copy", () => {
    const matchMedia = vi.fn((query) => ({ media: query, matches: query.includes("reduce") }));
    const { vibrate } = page(SAVE_FORM, undefined, { matchMedia });
    submit("#save");
    click("[data-copy]");
    expect(vibrate.mock.calls).toEqual([[20], [20]]);
  });
});

describe("browsers without vibration (iPhone)", () => {
  it("still sends and copies without an error", () => {
    // An error in a listener does not reach the dispatcher; the browser reports it on the window.
    const errors = [];
    const onError = (event) => {
      errors.push(event.error);
      event.preventDefault();
    };
    window.addEventListener("error", onError);
    try {
      page(SAVE_FORM, {});
      submit("#save");
      click("[data-copy]");
    } finally {
      window.removeEventListener("error", onError);
    }
    expect(errors).toEqual([]);
  });
});
