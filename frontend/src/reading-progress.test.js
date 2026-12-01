import { beforeEach, describe, expect, it } from "vitest";

import { setUpReadingProgress } from "./reading-progress.js";

// Spec #812 G5 (ticket #814): the reading progress line shows only on a page over about two
// screens long. jsdom lays nothing out, so the page's height and the screen's are stood in for,
// and a stand-in ResizeObserver lets a test say "the page changed size" (the text grew).
function fakeWindow(screenHeight) {
  const observers = [];
  class ResizeObserver {
    constructor(callback) {
      this.callback = callback;
      observers.push(this);
    }

    observe() {}
  }
  const win = new EventTarget();
  Object.assign(win, {
    document,
    innerHeight: screenHeight,
    ResizeObserver,
    pageResized: () => observers.forEach((observer) => observer.callback([])),
  });
  return win;
}

function pageHeight(height) {
  Object.defineProperty(document.documentElement, "scrollHeight", {
    value: height,
    configurable: true,
  });
}

const shown = () => document.querySelector(".reading-progress").hasAttribute("data-long-page");

beforeEach(() => {
  document.body.innerHTML = `
    <header class="site-header"><div class="reading-progress" aria-hidden="true"></div></header>
    <main></main>`;
});

describe("setUpReadingProgress", () => {
  it("shows the line on a page over two screens long", () => {
    pageHeight(1800);
    setUpReadingProgress(fakeWindow(844));
    expect(shown()).toBe(true);
  });

  it("leaves it out on a page under two screens long", () => {
    pageHeight(1600);
    setUpReadingProgress(fakeWindow(844));
    expect(shown()).toBe(false);
  });

  it("brings it in when bigger text makes the page long enough, and out again", () => {
    pageHeight(1600);
    const win = fakeWindow(844);
    setUpReadingProgress(win);
    pageHeight(3200);
    win.pageResized();
    expect(shown()).toBe(true);
    pageHeight(1600);
    win.pageResized();
    expect(shown()).toBe(false);
  });

  it("decides again when the window gets shorter", () => {
    pageHeight(1600);
    const win = fakeWindow(844);
    setUpReadingProgress(win);
    win.innerHeight = 600;
    win.dispatchEvent(new Event("resize"));
    expect(shown()).toBe(true);
  });

  it("does nothing on a page without the line", () => {
    document.body.innerHTML = "<main></main>";
    pageHeight(3200);
    expect(() => setUpReadingProgress(fakeWindow(844))).not.toThrow();
  });
});
