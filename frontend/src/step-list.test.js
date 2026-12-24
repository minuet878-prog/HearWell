import { beforeEach, describe, expect, it, vi } from "vitest";

import { keepState } from "./return-place.js";
import { openOneAtATime, playOnceATab, playOnceOpened, syncSplitStepper } from "./step-list.js";

vi.mock("./return-place.js", () => ({ keepState: vi.fn() }));

// Steps on a line: the home page's 照顧旅程 (#459) and my guide's 選配路線 (#467), the owner's
// pick I1 + I2 on the step interactions page (ADR 0028's 2026-11-12 exception).

function fakeWindow({ reduce = false } = {}) {
  window.sessionStorage.clear();
  document.documentElement.className = "";
  window.matchMedia = (query) => ({
    matches: query === "(prefers-reduced-motion: reduce)" && reduce,
  });
  return window;
}

const plays = (name) => document.documentElement.classList.contains(name);

describe("playOnceATab", () => {
  it("plays the entrance on the tab's first visit", () => {
    playOnceATab(fakeWindow(), "journey-played", "journey-plays");
    expect(plays("journey-plays")).toBe(true);
  });

  it("does not play it again later in the same tab", () => {
    const win = fakeWindow();
    playOnceATab(win, "journey-played", "journey-plays");
    document.documentElement.className = "";
    playOnceATab(win, "journey-played", "journey-plays");
    expect(plays("journey-plays")).toBe(false);
  });

  it("never plays with reduced motion, nor counts as played", () => {
    const win = fakeWindow({ reduce: true });
    playOnceATab(win, "journey-played", "journey-plays");
    expect(plays("journey-plays")).toBe(false);
    expect(win.sessionStorage.length).toBe(0);
  });

  it("keeps each list's first visit its own", () => {
    const win = fakeWindow();
    playOnceATab(win, "journey-played", "journey-plays");
    playOnceATab(win, "route-played", "route-plays");
    expect(plays("journey-plays")).toBe(true);
    expect(plays("route-plays")).toBe(true);
  });
});

describe("openOneAtATime", () => {
  for (const [kind, list, item, card] of [
    ["照顧旅程", "journey-steps", "journey-about", "journey-card"],
    ["選配路線", "route", "route-about", "route-card"],
  ]) {
    describe(kind, () => {
      beforeEach(() => {
        document.body.innerHTML = `
          <ol class="${list}">
            <li><details class="${item}"><summary>1</summary><p>一</p></details></li>
            <li><details class="${item}"><summary>2</summary><p>二</p></details></li>
            <li><div class="${card}">現在</div></li>
            <li><details class="${item}"><summary>4</summary><p>四</p></details></li>
          </ol>`;
        openOneAtATime(document, `.${list}`, `.${item}`);
      });

      const steps = () => [...document.querySelectorAll(`.${item}`)];
      const open = (index) =>
        new Promise((resolve) => {
          steps()[index].addEventListener("toggle", resolve, { once: true });
          steps()[index].open = true;
        });
      // Each close sends its own toggle event; let them all arrive.
      const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

      it("opens one step at a time", async () => {
        await open(0);
        await open(1);
        await settle();
        expect(steps().map((step) => step.open)).toEqual([false, true, false]);
        await open(2);
        await settle();
        expect(steps().map((step) => step.open)).toEqual([false, false, true]);
      });

      it("leaves the current step's card as it is", async () => {
        await open(0);
        expect(document.querySelector(`.${card}`).textContent).toBe("現在");
      });

      it("closes an open step on its own", async () => {
        await open(0);
        steps()[0].open = false;
        await settle();
        expect(steps().map((step) => step.open)).toEqual([false, false, false]);
      });
    });
  }
});

describe("playOnceOpened", () => {
  // Spec #741 (ADR 0075, 0077): a done step's stamp presses down, and step 7's countdown semicircle
  // draws, the first time the step opens only; opening it again shows them at rest.
  beforeEach(() => {
    document.body.innerHTML = `
      <ol class="journey-steps">
        <li><details class="journey-about"><summary>1</summary>
          <span class="done-stamp play-once-stamp">已完成</span></details></li>
      </ol>`;
    playOnceOpened(document, ".journey-steps");
  });

  const stamp = () => document.querySelector(".done-stamp");

  it("keeps the stamp at rest once it has pressed down", () => {
    stamp().dispatchEvent(new Event("animationend", { bubbles: true }));
    expect(stamp().classList.contains("play-once-stamp")).toBe(false);
  });

  it("leaves it to play until then", () => {
    expect(stamp().classList.contains("play-once-stamp")).toBe(true);
  });
});

describe("syncSplitStepper", () => {
  function setup(wide) {
    let listener = null;
    const mql = {
      matches: wide,
      addEventListener: (_type, fn) => {
        listener = fn;
      },
    };
    window.matchMedia = () => mql;
    document.body.innerHTML = `
      <ol class="journey-steps">
        <li class="journey-step is-done">
          <details class="journey-about">
            <summary><span class="journey-step-body"><span>填生活影響問卷</span></span></summary>
            <div class="journey-about-body"><p id="first">第一步內容</p></div>
          </details>
        </li>
        <li class="journey-step is-current">
          <details class="journey-about">
            <summary><span class="journey-step-body"><span>到醫院進行聽力檢查</span></span></summary>
            <div class="journey-about-body"><p>第二步內容</p></div>
          </details>
        </li>
      </ol>`;
    syncSplitStepper(window, document, ".journey-steps", ".journey-about");
    return {
      mql,
      triggerResize: (nextWide) => {
        mql.matches = nextWide;
        listener?.();
      },
      items: () => [...document.querySelectorAll(".journey-about")],
    };
  }

  it("opens the step the address's # is in", () => {
    window.history.replaceState(null, "", "#first");
    const { items } = setup(false);
    window.history.replaceState(null, "", "/");
    expect(items().map((d) => d.open)).toEqual([true, false]);
  });

  it("opens the current step and stamps headings on desktop", () => {
    const { items } = setup(true);
    expect(items().map((d) => d.open)).toEqual([false, true]);
    expect(items()[0].querySelector(".journey-about-body").dataset.stepHeading).toBe(
      "第 1 步｜填生活影響問卷",
    );
    expect(items()[1].querySelector(".journey-about-body").dataset.stepHeading).toBe(
      "第 2 步｜到醫院進行聽力檢查",
    );
  });

  it("keeps the active step open when clicked again on desktop", () => {
    const { items } = setup(true);
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    items()[1].querySelector("summary").dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });

  it("builds mobile pill chips that switch the active step by click and arrow keys", () => {
    const { items } = setup(false);
    const pills = [...document.querySelectorAll(".journey-pills .guide-split-btn")];
    expect(pills).toHaveLength(2);
    expect(pills[0].hasAttribute("data-done")).toBe(true);
    expect(pills[1].getAttribute("aria-current")).toBe("step");
    expect(items().map((d) => d.open)).toEqual([false, true]);

    pills[0].click();
    expect(items().map((d) => d.open)).toEqual([true, false]);
    expect(pills[0].getAttribute("aria-current")).toBe("step");
    expect(pills[1].hasAttribute("aria-current")).toBe(false);

    pills[0].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    expect(items().map((d) => d.open)).toEqual([false, true]);
    expect(pills[1].getAttribute("aria-current")).toBe("step");
  });

  // Ticket #866: what return-place.js keeps for a return to the page and gives back. A return on
  // the real page is in e2e/main_flow.py (ReturnsToSteps).
  describe("the step over a return", () => {
    const kept = () => vi.mocked(keepState).mock.lastCall[1];

    it("is kept by its place, and comes back without taking the focus", () => {
      const { items } = setup(false);
      expect(kept().read()).toBe(1);
      kept().put(0);
      expect(items().map((d) => d.open)).toEqual([true, false]);
      expect(document.querySelector("[aria-current]").textContent).toBe("✓填生活影響問卷");
      expect(document.activeElement).toBe(document.body);
    });

    it("is the one the person has opened meanwhile", () => {
      const { items } = setup(false);
      items()[1].personSet = true;
      kept().put(0);
      expect(items().map((d) => d.open)).toEqual([false, true]);
    });
  });
});
