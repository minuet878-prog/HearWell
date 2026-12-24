import { beforeEach, describe, expect, it, vi } from "vitest";

import { GIVE_BACK_AFTER } from "./page-loading.js";
import { setUpReturnLinks } from "./return-link.js";

// Spec #861 (ticket #864). Where the links lead on real pages is in e2e/main_flow.py
// (ReturnsByLink); here is what a browser there never does: a jump that fails.
let doc;
let win;

beforeEach(() => {
  sessionStorage.clear();
  sessionStorage.setItem("hearwell:return-place:family", '{"y":640}');
  doc = document.implementation.createHTMLDocument("");
  doc.body.innerHTML = '<a href="https://hearwell.test/family" data-return-link>回到家人專區</a>';
});

function pressLink() {
  const click = new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 });
  doc.querySelector("a").dispatchEvent(click);
  expect(click.defaultPrevented).toBe(true);
}

function press(traverseTo) {
  const entries = [
    { key: "family", index: 0, url: "https://hearwell.test/family" },
    { key: "talk", index: 1, url: "https://hearwell.test/family/talk" },
  ];
  win = {
    document: doc,
    sessionStorage,
    addEventListener: () => {},
    setTimeout: (...args) => setTimeout(...args),
    location: {
      href: "https://hearwell.test/family/talk",
      origin: "https://hearwell.test",
      assign: vi.fn(),
    },
    navigation: { currentEntry: entries[1], entries: () => entries, traverseTo: vi.fn(traverseTo) },
  };
  setUpReturnLinks(win);
  pressLink();
  expect(win.navigation.traverseTo).toHaveBeenCalledWith("family");
}

const failed = (name) => new DOMException("no", name);
const bothFail = (name) => () => ({
  committed: Promise.reject(failed(name)),
  finished: Promise.reject(failed(name)),
});

describe("a jump back that fails", () => {
  it("opens the page as a plain link would when the entry is gone", async () => {
    press(bothFail("InvalidStateError"));
    await vi.waitFor(() =>
      expect(win.location.assign).toHaveBeenCalledWith("https://hearwell.test/family"),
    );
  });

  it("does the same when the browser throws at once", async () => {
    press(() => {
      throw failed("InvalidStateError");
    });
    await vi.waitFor(() => expect(win.location.assign).toHaveBeenCalledOnce());
  });

  // Another link pressed meanwhile, or the browser's stop button.
  it("leaves the person where they went when something else came first", async () => {
    press(bothFail("AbortError"));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(win.location.assign).not.toHaveBeenCalled();
  });

  it("can be pressed again after it failed", async () => {
    press(bothFail("AbortError"));
    await new Promise((resolve) => setTimeout(resolve, 20));
    pressLink();
    expect(win.navigation.traverseTo).toHaveBeenCalledTimes(2);
  });
});

const onItsWay = () => ({ committed: new Promise(() => {}), finished: new Promise(() => {}) });

describe("a second press", () => {
  it("is passed over while the first is on its way, for as long as 載入中… shows", () => {
    vi.useFakeTimers();
    press(onItsWay);
    pressLink();
    expect(win.navigation.traverseTo).toHaveBeenCalledOnce();
    vi.advanceTimersByTime(GIVE_BACK_AFTER);
    pressLink();
    expect(win.navigation.traverseTo).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
