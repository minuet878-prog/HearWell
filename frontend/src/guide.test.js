import { beforeEach, describe, expect, it, vi } from "vitest";

import { openFoldsForJump, setUpGuideSplit } from "./guide.js";
import { keepState } from "./return-place.js";

vi.mock("./return-place.js", () => ({ keepState: vi.fn() }));

// #467: the chapters' folds (H2), which open where a jump lands. #779: my guide's 選配路線
// entrance went with the route.

function fakeWindow({ reduce = false, hash = "" } = {}) {
  window.sessionStorage.clear();
  document.documentElement.className = "";
  window.matchMedia = (query) => ({
    matches: query === "(prefers-reduced-motion: reduce)" && reduce,
  });
  window.history.replaceState(null, "", `/guide${hash}`);
  return window;
}

describe("openFoldsForJump", () => {
  // The folds come open in the page, so without JavaScript every part shows in full.
  beforeEach(() => {
    document.body.innerHTML = `
      <section><h2 id="who-title">我可以申請嗎？</h2><p>一句</p>
        <details data-guide-fold open><summary>看更多</summary><p>其他</p></details></section>
      <section><h2 id="steps-title">要怎麼辦？</h2><p>一句</p>
        <details data-guide-fold open><summary>看更多</summary><p>步驟</p></details></section>
      <section><h2 id="amount-title">可以補助多少錢？</h2>
        <details data-guide-fold open><summary>看更多</summary><h3 id="inside">裡面</h3></details></section>`;
  });

  const folds = () => [...document.querySelectorAll("[data-guide-fold]")].map((f) => f.open);

  it("folds every part away when the page is opened at its top", () => {
    openFoldsForJump(fakeWindow());
    expect(folds()).toEqual([false, false, false]);
  });

  it("keeps the part a jump lands on open", () => {
    openFoldsForJump(fakeWindow({ hash: "#steps-title" }));
    expect(folds()).toEqual([false, true, false]);
  });

  it("keeps the fold open when the jump lands inside it", () => {
    openFoldsForJump(fakeWindow({ hash: "#inside" }));
    expect(folds()).toEqual([false, false, true]);
  });

  it("opens the part a later jump in the page lands on", () => {
    const win = fakeWindow();
    openFoldsForJump(win);
    win.history.replaceState(null, "", "/guide#who-title");
    win.dispatchEvent(new HashChangeEvent("hashchange"));
    expect(folds()).toEqual([true, false, false]);
  });

  it("shows the folds once they are sorted", () => {
    const win = fakeWindow({ hash: "#steps-title" });
    document.documentElement.classList.add("guide-folds-pending");
    openFoldsForJump(win);
    expect(document.documentElement.classList.contains("guide-folds-pending")).toBe(false);
  });
});

describe("setUpGuideSplit", () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <div class="guide-card-controls">
        <ol id="guide-cards" class="guide-cards">
          <li class="guide-card" data-card="one"><span class="done-stamp">已完成</span><h3 class="guide-card-title">記錄聽力圖</h3></li>
          <li class="guide-card" data-card="two" data-current><h3 class="guide-card-title">看身障補助</h3></li>
          <li class="guide-card" data-card="three"><h3 class="guide-card-title">預約試戴</h3></li>
        </ol>
      </div>`;
  });

  it("opens the card the server marks and hides the others", () => {
    const row = document.querySelector(".guide-cards");
    setUpGuideSplit(row);
    const cards = [...row.querySelectorAll(".guide-card")];
    const buttons = [...document.querySelectorAll(".guide-split-btn")];
    expect(document.querySelector(".guide-card-controls").hasAttribute("data-guide-split")).toBe(true);
    expect(cards.map((c) => c.hidden)).toEqual([true, false, true]);
    expect(buttons[0].hasAttribute("data-done")).toBe(true);
    expect(buttons[0].querySelector(".guide-split-num").textContent).toBe("✓");
    expect(buttons.map((b) => b.querySelector(".visually-hidden").textContent)).toEqual([" 已完成", " 還沒做", " 還沒做"]);
    expect(buttons[1].getAttribute("aria-current")).toBe("step");
  });

  it("switches the visible detail card when another step is clicked", () => {
    const row = document.querySelector(".guide-cards");
    setUpGuideSplit(row);
    const buttons = [...document.querySelectorAll(".guide-split-btn")];
    buttons[2].click();
    const cards = [...row.querySelectorAll(".guide-card")];
    expect(cards.map((c) => c.hidden)).toEqual([true, true, false]);
    expect(buttons[1].hasAttribute("aria-current")).toBe(false);
    expect(buttons[2].getAttribute("aria-current")).toBe("step");
  });

  it("shows the card just finished stamped, then goes on, and drops it from the address", () => {
    vi.useFakeTimers();
    window.history.replaceState(null, "", "/guide?done=one#contents-title");
    window.matchMedia = () => ({ matches: false });
    const row = document.querySelector(".guide-cards");
    setUpGuideSplit(row);
    const hidden = () => [...row.querySelectorAll(".guide-card")].map((c) => c.hidden);
    expect(hidden()).toEqual([false, true, true]);
    expect(window.location.search).toBe("");
    vi.advanceTimersByTime(1500);
    expect(hidden()).toEqual([true, false, true]);
    vi.useRealTimers();
  });

  it("goes straight to the current card under reduced motion", () => {
    window.history.replaceState(null, "", "/guide?done=one");
    window.matchMedia = () => ({ matches: true });
    const row = document.querySelector(".guide-cards");
    setUpGuideSplit(row);
    expect([...row.querySelectorAll(".guide-card")].map((c) => c.hidden)).toEqual([true, false, true]);
  });

  // Ticket #866: what return-place.js keeps for a return to the page and gives back. A return on
  // the real page is in e2e/main_flow.py (ReturnsToSteps).
  describe("the card over a return", () => {
    const kept = () => vi.mocked(keepState).mock.lastCall[1];
    const shown = () =>
      [...document.querySelectorAll(".guide-card")].filter((c) => !c.hidden).map((c) => c.dataset.card);
    const current = () =>
      [...document.querySelectorAll(".guide-split-btn")].map((b) => b.getAttribute("aria-current"));

    beforeEach(() => {
      window.history.replaceState(null, "", "/guide");
      setUpGuideSplit(document.querySelector(".guide-cards"));
    });

    it("is kept by its code, and comes back without taking the focus or sliding up", () => {
      document.querySelectorAll(".guide-split-btn")[2].click();
      expect(kept().read()).toBe("three");

      document.querySelector(".guide-cards").removeAttribute("data-in-view");
      kept().put("one");
      expect(shown()).toEqual(["one"]);
      expect(current()).toEqual(["step", null, null]);
      expect(document.activeElement).toBe(document.body);
      expect(document.querySelector("[data-in-view]")).toBeNull();
    });

    it("is the current one when the card left is gone", () => {
      kept().put("four");
      expect(shown()).toEqual(["two"]);
      expect(current()).toEqual([null, "step", null]);
    });
  });
});
