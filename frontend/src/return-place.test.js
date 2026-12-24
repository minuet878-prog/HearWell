import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Spec #861 (ticket #862): the way in for a part of the page that keeps its own state over a
// return, and the records that go. Positions on real pages are in e2e/main_flow.py
// (ReturnsToPlace); jsdom has no layout.
const PREFIX = "hearwell:return-place:";
let module;
let arrival;

beforeEach(async () => {
  vi.resetModules();
  module = await import("./return-place.js");
  arrival = "navigate";
  sessionStorage.clear();
  document.documentElement.removeAttribute("data-signed-in");
  document.documentElement.removeAttribute("data-no-return-place");
  history.replaceState(null, "");
  document.fonts ??= { ready: Promise.resolve() };
});

afterEach(() => vi.restoreAllMocks());

// jsdom's own window, at the history entry called "here", with the way the page was come to.
function pageWindow() {
  let listeners = [];
  const win = {
    document,
    sessionStorage,
    history,
    scrollY: 640,
    scrollTo: vi.fn(({ top }) => {
      win.scrollY = top;
    }),
    navigation: { currentEntry: { key: "here" } },
    performance: { getEntriesByType: () => [{ type: arrival }] },
    addEventListener: (type, listener) => listeners.push([type, listener]),
    removeEventListener: (type, listener) => {
      listeners = listeners.filter(([name, fn]) => name !== type || fn !== listener);
    },
    setTimeout: (...args) => setTimeout(...args),
    clearTimeout: (...args) => clearTimeout(...args),
    fire: (type, event) =>
      [...listeners].filter(([name]) => name === type).forEach(([, run]) => run(event)),
  };
  return win;
}

const records = () => Object.keys(sessionStorage).filter((name) => name.startsWith(PREFIX));

describe("keepState", () => {
  it("keeps a part's state with the position and gives it back before the position", () => {
    let card = 3;
    const calls = [];
    module.keepState("cards", { read: () => card, put: (value) => calls.push(["put", value]) });
    const left = pageWindow();
    module.setUpReturnPlace(left);
    left.fire("pagehide");
    expect(JSON.parse(sessionStorage.getItem(`${PREFIX}here`))).toEqual({
      y: 640,
      states: { cards: 3 },
    });

    arrival = "back_forward";
    card = 0;
    const back = pageWindow();
    back.scrollTo = ({ top }) => calls.push(["scrollTo", top]);
    module.setUpReturnPlace(back);
    document.dispatchEvent(new Event("DOMContentLoaded"));
    expect(calls).toEqual([["put", 3], ["scrollTo", 640]]);
  });

  it("goes on with the other parts and the position when one part fails", () => {
    const put = vi.fn();
    const fail = () => {
      throw new Error("broken");
    };
    module.keepState("broken", { read: fail, put: fail });
    module.keepState("cards", { read: () => 2, put });
    const left = pageWindow();
    module.setUpReturnPlace(left);
    left.fire("pagehide");
    arrival = "back_forward";
    const back = pageWindow();
    module.setUpReturnPlace(back);
    document.dispatchEvent(new Event("DOMContentLoaded"));
    expect(put).toHaveBeenCalledWith(2);
    expect(back.scrollTo).toHaveBeenCalledWith({ top: 640, behavior: "instant" });
  });
});

describe("setUpReturnPlace", () => {
  it("leaves a reloaded page to the browser", () => {
    sessionStorage.setItem(`${PREFIX}here`, '{"y":640}');
    arrival = "reload";
    const win = pageWindow();
    const begin = vi.fn();
    module.setUpReturnPlace(win, { startEntrances: begin });
    document.dispatchEvent(new Event("DOMContentLoaded"));
    expect(begin).toHaveBeenCalledOnce();
    expect(win.scrollTo).not.toHaveBeenCalled();
  });

  it.each([
    ["signing in", "no", "yes"],
    ["signing out", "yes", "no"],
  ])("clears every record on %s, and only the records", (_case, before, after) => {
    document.documentElement.dataset.signedIn = before;
    module.setUpReturnPlace(pageWindow());
    sessionStorage.setItem(`${PREFIX}one`, '{"y":1}');
    sessionStorage.setItem("hearwell:other", "kept");
    module.setUpReturnPlace(pageWindow());
    expect(records()).toEqual([`${PREFIX}one`]);

    document.documentElement.dataset.signedIn = after;
    module.setUpReturnPlace(pageWindow());
    expect(records()).toEqual([]);
    expect(sessionStorage.getItem("hearwell:other")).toBe("kept");
  });

  it("keeps the records on a page that does not say who is signed in", () => {
    document.documentElement.dataset.signedIn = "yes";
    module.setUpReturnPlace(pageWindow());
    sessionStorage.setItem(`${PREFIX}one`, '{"y":1}');
    document.documentElement.removeAttribute("data-signed-in");
    module.setUpReturnPlace(pageWindow());
    expect(records()).toEqual([`${PREFIX}one`]);
  });

  it("writes nothing from a page kept whole over a signing out", () => {
    document.documentElement.dataset.signedIn = "yes";
    const kept = pageWindow();
    module.setUpReturnPlace(kept);
    kept.fire("pagehide");
    expect(records()).toEqual([`${PREFIX}here`]);

    document.documentElement.dataset.signedIn = "no";
    module.setUpReturnPlace(pageWindow());
    // The browser shows the first page again, as it was, and it is left once more.
    document.documentElement.dataset.signedIn = "yes";
    kept.fire("pagehide");
    expect(records()).toEqual([]);
  });

  it("keeps the place a jump within the page was made from", () => {
    const win = pageWindow();
    module.setUpReturnPlace(win);
    const link = Object.assign(document.createElement("a"), { href: "#part" });
    document.body.append(link);
    link.click();
    link.remove();
    win.navigation.currentEntry = { key: "part" };
    win.scrollY = 90;
    win.fire("hashchange");
    win.fire("pagehide");
    expect(JSON.parse(sessionStorage.getItem(`${PREFIX}here`))).toEqual({ y: 640 });
    expect(JSON.parse(sessionStorage.getItem(`${PREFIX}part`))).toEqual({ y: 90 });
  });

  it("keeps the record when the page is left before it is back at its place", () => {
    sessionStorage.setItem(`${PREFIX}here`, '{"y":640}');
    arrival = "back_forward";
    const win = { ...pageWindow(), scrollY: 0 };
    module.setUpReturnPlace(win);
    win.fire("pagehide");
    expect(sessionStorage.getItem(`${PREFIX}here`)).toBe('{"y":640}');
  });

  it("drops the record of the entry an answer page has taken over", () => {
    sessionStorage.setItem(`${PREFIX}here`, '{"y":640}');
    document.documentElement.dataset.noReturnPlace = "";
    const win = pageWindow();
    module.setUpReturnPlace(win);
    win.fire("pagehide");
    expect(records()).toEqual([]);
  });

  // Ticket #866: WebKit can still scroll to the URL's # fragment during load or shortly after
  // load + fonts.ready. Put the position back unless the person moved the page themselves.
  describe("guarding against a browser's late scroll to #", () => {
    beforeEach(() => {
      vi.useFakeTimers();
      sessionStorage.setItem(`${PREFIX}here`, '{"y":640}');
      arrival = "back_forward";
    });

    afterEach(() => {
      vi.useRealTimers();
    });

    it("puts the position back when the browser moves it during load or shortly after load", async () => {
      const win = pageWindow();
      win.scrollY = 0;
      module.setUpReturnPlace(win);
      document.dispatchEvent(new Event("DOMContentLoaded"));
      expect(win.scrollY).toBe(640);

      // Browser jumps to a # target before load.
      win.scrollY = 267;
      win.fire("scroll");
      expect(win.scrollY).toBe(640);

      win.fire("load");
      await Promise.resolve();
      expect(win.scrollY).toBe(640);

      // Browser jumps again ~50ms after load + fonts.ready (observed in WebKit on /guide#contents-title).
      vi.advanceTimersByTime(60);
      win.scrollY = 304;
      win.fire("scroll");
      expect(win.scrollY).toBe(640);

      // Once the short guard window ends, later scrolls are left alone.
      vi.advanceTimersByTime(300);
      win.scrollTo.mockClear();
      win.scrollY = 120;
      win.fire("scroll");
      expect(win.scrollTo).not.toHaveBeenCalled();
      expect(win.scrollY).toBe(120);
    });

    it("stops immediately once the person moves the page", async () => {
      const win = pageWindow();
      win.scrollY = 0;
      module.setUpReturnPlace(win);
      document.dispatchEvent(new Event("DOMContentLoaded"));
      win.fire("load");
      await Promise.resolve();

      win.scrollTo.mockClear();
      win.personMoved = true;
      win.scrollY = 100;
      win.fire("scroll");
      expect(win.scrollTo).not.toHaveBeenCalled();

      // Leaving now keeps the person's own position, not the old record.
      win.fire("pagehide");
      expect(JSON.parse(sessionStorage.getItem(`${PREFIX}here`))).toEqual({ y: 100 });
    });

    it("does not re-scroll when the page is shorter than the recorded position", () => {
      const win = pageWindow();
      win.scrollY = 0;
      win.scrollTo = vi.fn(({ top }) => {
        win.scrollY = Math.min(top, 400);
      });
      module.setUpReturnPlace(win);
      document.dispatchEvent(new Event("DOMContentLoaded"));
      expect(win.scrollY).toBe(400);

      win.scrollTo.mockClear();
      win.fire("scroll");
      expect(win.scrollTo).not.toHaveBeenCalled();
    });

    it("stops guarding when the person clicks an in-page # link or back-to-top", async () => {
      const win = pageWindow();
      win.scrollY = 0;
      module.setUpReturnPlace(win);
      document.dispatchEvent(new Event("DOMContentLoaded"));
      win.fire("load");
      await Promise.resolve();

      const button = document.createElement("button");
      button.className = "back-to-top";
      document.body.append(button);
      button.click();
      button.remove();

      win.scrollTo.mockClear();
      win.scrollY = 0;
      win.fire("scroll");
      expect(win.scrollTo).not.toHaveBeenCalled();
    });
  });
});

// jsdom neither keeps a page whole nor scrolls to the focus: the returns themselves are in
// docs/verification/return-focus-on-main.md.
describe("the focus as the browser brings a whole page back", () => {
  beforeEach(() => {
    document.body.innerHTML =
      '<main id="main-content" tabindex="-1"><a href="/family/visits">visits</a></main>';
  });
  afterEach(() => document.body.replaceChildren());

  it.each([
    ["a page that keeps its place", false],
    ["a page with no record", true],
  ])("lets go of the page's main part on %s", (_case, noReturnPlace) => {
    document.documentElement.toggleAttribute("data-no-return-place", noReturnPlace);
    const win = pageWindow();
    module.setUpReturnPlace(win);
    document.getElementById("main-content").focus();
    win.fire("pageshow", { persisted: true });
    expect(document.activeElement).toBe(document.body);
  });

  it("stays on a link inside it, for a keyboard", () => {
    const win = pageWindow();
    module.setUpReturnPlace(win);
    const link = document.querySelector("a");
    link.focus();
    win.fire("pageshow", { persisted: true });
    expect(document.activeElement).toBe(link);
  });

  it("stays on the main part as a page is first shown", () => {
    const win = pageWindow();
    module.setUpReturnPlace(win);
    const main = document.getElementById("main-content");
    main.focus();
    win.fire("pageshow", { persisted: false });
    expect(document.activeElement).toBe(main);
  });
});
