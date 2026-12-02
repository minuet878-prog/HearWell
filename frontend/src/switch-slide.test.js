import { describe, expect, it, vi } from "vitest";

import { TAB_FADE_KEY, setUpSwitchSlide } from "./switch-slide.js";

// #334 (spec #326 D3, ADR 0028): site.css lets every change of page run a view transition in
// which only the switch's pill moves; this script skips all but those the switch itself starts.
// Each test gets its own document, so listeners from earlier tests never answer.
let doc;
let win;

function page() {
  doc = document.implementation.createHTMLDocument("");
  doc.body.innerHTML = `
    <nav aria-label="主要導覽" class="site-nav"><a href="/"><span>首頁</span></a></nav>
    <main>
      <nav class="records-switch" aria-label="紀錄種類">
        <a href="/my_hearing?view=questionnaires" aria-current="page">問卷</a>
        <a href="/audiograms"><span>聽力圖</span></a>
      </nav>
      <nav class="ear-switch" aria-label="選耳朵">
        <a href="?ear=right" aria-current="true">右耳</a>
        <a href="?ear=left">左耳</a>
      </nav>
      <a class="link-card" href="/audiograms/1">2026/09/28</a>
      <form><button type="submit">比較</button></form>
    </main>`;
  sessionStorage.clear();
  win = Object.assign(new EventTarget(), { document: doc, sessionStorage });
  setUpSwitchSlide(win);
}

function click(selector) {
  doc.querySelector(selector).dispatchEvent(new MouseEvent("click", { bubbles: true }));
}

// The browser fires pageswap on the page being left, just before the next one shows.
function leave(viewTransition = { skipTransition: vi.fn() }) {
  win.dispatchEvent(Object.assign(new Event("pageswap"), { viewTransition }));
  return viewTransition.skipTransition;
}

describe("the pill slides", () => {
  it("when the other side of 問卷｜聽力圖 is pressed", () => {
    page();
    click(".records-switch a:not([aria-current]) span");
    expect(leave()).not.toHaveBeenCalled();
  });

  it("when the other ear is pressed", () => {
    page();
    click('.ear-switch a[href="?ear=left"]');
    expect(leave()).not.toHaveBeenCalled();
  });

  // #748 (spec #741 acceptance 37): the tab bar's solid blue pill, by the same means.
  it("when a bottom tab is pressed", () => {
    page();
    click('nav[aria-label="主要導覽"] a span');
    expect(leave()).not.toHaveBeenCalled();
  });
});

describe("every other change of page has no transition", () => {
  it("pressing a card", () => {
    page();
    click(".link-card");
    expect(leave()).toHaveBeenCalledOnce();
  });

  it("sending a form, even after pressing the switch", () => {
    page();
    click(".records-switch a:not([aria-current])");
    doc.querySelector("form").dispatchEvent(new SubmitEvent("submit", { bubbles: true }));
    expect(leave()).toHaveBeenCalledOnce();
  });

  it("the back button, with nothing pressed", () => {
    page();
    expect(leave()).toHaveBeenCalledOnce();
  });

  it("the back button on a page that came back from the cache after its switch was pressed", () => {
    page();
    click(".records-switch a:not([aria-current])");
    win.dispatchEvent(new Event("pageshow"));
    expect(leave()).toHaveBeenCalledOnce();
  });

  it("a press elsewhere after the switch", () => {
    page();
    click(".records-switch a:not([aria-current])");
    click(".link-card");
    expect(leave()).toHaveBeenCalledOnce();
  });

  it("pressing the already active switch tab (aria-current) does not leave switching true (D4)", () => {
    page();
    click('.records-switch a[aria-current="page"]');
    expect(leave()).toHaveBeenCalledOnce();
  });
});

it("leaves a page without any transition alone", () => {
  page();
  expect(() => win.dispatchEvent(new Event("pageswap"))).not.toThrow();
});

// #822 (spec #812 D5): pressing another tab of the tab bar fades the whole page out, then the next
// one in. The page left marks itself for the fade and leaves a note for the next page.
function fades() {
  return doc.documentElement.classList.contains("tab-fade");
}

describe("the whole page fades", () => {
  it("when another tab is pressed", () => {
    page();
    click('nav[aria-label="主要導覽"] a span');
    leave();
    expect(fades()).toBe(true);
    expect(sessionStorage.getItem(TAB_FADE_KEY)).toBe("1");
  });

  it.each([
    ["the other side of 問卷｜聽力圖", ".records-switch a:not([aria-current])"],
    ["the other ear", '.ear-switch a[href="?ear=left"]'],
    ["a card", ".link-card"],
  ])("not when %s is pressed", (_, selector) => {
    page();
    click(selector);
    leave();
    expect(fades()).toBe(false);
    expect(sessionStorage.getItem(TAB_FADE_KEY)).toBeNull();
  });

  it("not when the switch is pressed on a page that arrived by a tab", () => {
    page();
    doc.documentElement.classList.add("tab-fade");
    click(".records-switch a:not([aria-current])");
    leave();
    expect(fades()).toBe(false);
  });

  it("not when the current tab is pressed", () => {
    page();
    doc.querySelector(".site-nav a").setAttribute("aria-current", "page");
    click(".site-nav a span");
    leave();
    expect(fades()).toBe(false);
    expect(sessionStorage.getItem(TAB_FADE_KEY)).toBeNull();
  });

  it("not when a form is sent after a tab is pressed", () => {
    page();
    click(".site-nav a");
    doc.querySelector("form").dispatchEvent(new SubmitEvent("submit", { bubbles: true }));
    leave();
    expect(fades()).toBe(false);
  });

  it("not in a browser without the transition (or with reduced motion)", () => {
    page();
    click(".site-nav a");
    win.dispatchEvent(new Event("pageswap"));
    expect(fades()).toBe(false);
    expect(sessionStorage.getItem(TAB_FADE_KEY)).toBeNull();
  });

  it("not again on a page that came back from the cache after a tab was pressed", () => {
    page();
    click(".site-nav a");
    leave();
    win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    expect(fades()).toBe(false);
    click(".link-card");
    leave();
    expect(fades()).toBe(false);
  });

  it("on the page arrived at, through to the end of its first load", () => {
    page();
    doc.documentElement.classList.add("tab-fade");
    win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: false }));
    expect(fades()).toBe(true);
  });

  it("still changes page when storage is blocked", () => {
    page();
    win.sessionStorage = {
      setItem() {
        throw new Error("blocked");
      },
    };
    click(".site-nav a");
    expect(() => leave()).not.toThrow();
  });
});
