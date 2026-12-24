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
  const listeners = [];
  const win = {
    document,
    sessionStorage,
    history,
    scrollY: 640,
    scrollTo: vi.fn(),
    navigation: { currentEntry: { key: "here" } },
    performance: { getEntriesByType: () => [{ type: arrival }] },
    addEventListener: (type, listener) => listeners.push([type, listener]),
    fire: (type, event) =>
      listeners.filter(([name]) => name === type).forEach(([, run]) => run(event)),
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
});

// Safari gives a tapped link's focus to the nearest thing around it that takes one, <main>, and
// scrolls to what has the focus as it brings a whole page back. jsdom neither keeps a page whole
// nor scrolls: the returns themselves are in docs/verification/return-focus-on-main.md.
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
