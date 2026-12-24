// Spec #861 (ticket #862, ADR 0094): the ‹ and the browser's back button return to the place
// left. The browser puts the position back by itself, but before the page's own scripts have
// changed its height; its scroll anchoring then moved the page off again (Safari 27, about half
// of the time). So a return puts it back last: the page's scripts run first, then the states
// the page's parts keep (keepState), then the position, and the position again each time the
// height changes until the page and its fonts have loaded.
//
// Kept in sessionStorage, so for this tab only: one record for each entry of the tab's history,
// { y, states }, named by the browser's own key for the entry, never by the page's address.
// Every storage call may throw (private mode, blocked storage): then nothing is kept and the
// browser goes back as it always did.
//
// layout.html says, on <html>: data-signed-in (yes or no; absent on the server error page) and
// data-no-return-place (the answer page, and a page a sent form was answered with). It also sets
// window.personMoved at the first scroll by hand or key pressed, before this file has loaded.
export const RETURN_PREFIX = "hearwell:return-place:";
// Whether this tab's last page was a signed-in one: records never outlive a change.
const SIGNED_IN = "hearwell:signed-in";

export function attempt(action) {
  try {
    return action();
  } catch {
    return null;
  }
}

// A part of the page that keeps its own state over a return, for example a stack of cards: read
// gives what to keep (a number or a code, never words from the page), put takes it back. Called
// by the page's own script as it starts, before DOMContentLoaded.
const parts = new Map();

export function keepState(name, { read, put }) {
  parts.set(name, { read, put });
}

// The record's name for the entry the page is on. Browsers without the Navigation API (Safari
// before 26.2) get a name of our own in the entry's state.
function recordName(win) {
  const entry = win.navigation?.currentEntry;
  if (entry) return RETURN_PREFIX + entry.key;
  if (!win.history.state?.returnPlace) {
    const returnPlace = Math.random().toString(36).slice(2);
    win.history.replaceState({ ...win.history.state, returnPlace }, "");
  }
  return RETURN_PREFIX + win.history.state.returnPlace;
}

function clearAfterSigningInOrOut(win) {
  const { signedIn } = win.document.documentElement.dataset;
  if (!signedIn || win.sessionStorage.getItem(SIGNED_IN) === signedIn) return;
  Object.keys(win.sessionStorage)
    .filter((name) => name.startsWith(RETURN_PREFIX))
    .forEach((name) => win.sessionStorage.removeItem(name));
  win.sessionStorage.setItem(SIGNED_IN, signedIn);
}

// What the height still waits for once the page has loaded: a part asking the server (a guest's
// result), and one React has yet to draw (data-drawn-later, in the page's template).
const STILL_DRAWING = "[data-still-drawing], [data-drawn-later]:empty";

// Another page's state may have changed since this one was drawn: one the browser kept whole
// over a signing out would write a record back as it is left again.
function outdated(win) {
  const { signedIn } = win.document.documentElement.dataset;
  return signedIn && win.sessionStorage.getItem(SIGNED_IN) !== signedIn;
}

// Safari gives a tapped link's focus to the nearest thing around it that can take one: <main>, there
// for "跳到主要內容" to land on. Bringing back a page it kept whole, it scrolls to what has the focus,
// just after pageshow, so the page showed its top. It lets no focus change from pagehide on, so
// pageshow is the first chance. Only <main> itself: a link reached by keyboard keeps its focus.
function letGoOfMain({ document: doc }, { persisted }) {
  if (persisted && doc.activeElement?.id === "main-content") doc.activeElement.blur();
}

// startEntrances: starts the page's entrance animations, at once or, on a return, once the page
// is at its place. endSeenEntrances: ends those already seen down to the place, each time a return
// moves the page.
export function setUpReturnPlace(
  win = window,
  { startEntrances = () => {}, endSeenEntrances = () => {} } = {},
) {
  win.addEventListener("pageshow", (event) => letGoOfMain(win, event));
  attempt(() => clearAfterSigningInOrOut(win));
  if ("noReturnPlace" in win.document.documentElement.dataset) {
    // It may stand in for another page in the history (location.replace), whose record goes.
    attempt(() => win.sessionStorage.removeItem(recordName(win)));
    startEntrances();
    return;
  }
  let name = recordName(win);
  const [arrival] = win.performance.getEntriesByType("navigation");
  const record =
    arrival?.type === "back_forward"
      ? attempt(() => JSON.parse(win.sessionStorage.getItem(name)))
      : null;
  const putting = record
    ? putBack(win, record, { startEntrances, endSeenEntrances })
    : { going: () => false, stop: () => {} };

  const keep = () => {
    // Left before the return was done: the record is truer than the page.
    if (putting.going() || attempt(() => outdated(win))) return;
    const kept = { y: win.scrollY };
    if (parts.size > 0) {
      kept.states = Object.fromEntries([...parts].map(([part, { read }]) => [part, attempt(read)]));
    }
    attempt(() => win.sessionStorage.setItem(name, JSON.stringify(kept)));
  };
  win.addEventListener("pagehide", keep);
  // A jump within the page is an entry of its own, and leaves this one where it is now. The name
  // is known before leaving: by pagehide, Safari's history.state is already the next page's.
  win.document.addEventListener(
    "click",
    (event) => {
      if (event.target.closest?.("a[href^='#']")) {
        keep();
        putting.stop();
      } else if (event.target.closest?.(".back-to-top")) {
        putting.stop();
      }
    },
    { capture: true },
  );
  win.addEventListener("hashchange", () => {
    putting.stop();
    name = recordName(win);
  });
  if (!record) startEntrances();
}

// How long after the page and its fonts have loaded to keep putting the position back, for a
// browser that still scrolls to the address's # after load (WebKit on /guide#contents-title).
const SETTLE_AFTER = 200;

// Puts a return back to its record; gives back whether it is still at it and a way to stop.
function putBack(win, record, { startEntrances, endSeenEntrances }) {
  const doc = win.document;
  // The browser's own way back would only move the page once more, also after the person has
  // moved it. Handed back once loaded, as it still looks after reloading and jumps within the page.
  win.history.scrollRestoration = "manual";
  let going = true;
  let loaded = false;
  let placedAt = null;
  let sizes;
  let settleTimer;

  const stop = () => {
    if (!going) return;
    going = false;
    sizes?.disconnect();
    win.removeEventListener("scroll", onScroll);
    win.clearTimeout(settleTimer);
    if (loaded) win.history.scrollRestoration = "auto";
  };

  const putPosition = () => {
    win.scrollTo({ top: record.y, behavior: "instant" });
    placedAt = win.scrollY;
  };

  const onScroll = () => {
    if (!going) return;
    if (win.personMoved) {
      stop();
      return;
    }
    if (Math.abs(win.scrollY - record.y) > 1 && win.scrollY !== placedAt) {
      putPosition();
    }
  };

  const place = () => {
    if (!going) return;
    if (!win.personMoved) putPosition();
    endSeenEntrances(record.y);
    if (win.personMoved) {
      stop();
    } else if (loaded && !doc.querySelector(STILL_DRAWING) && settleTimer === undefined) {
      settleTimer = win.setTimeout(stop, SETTLE_AFTER);
    }
  };

  // After every deferred and module script, the page's own among them.
  doc.addEventListener("DOMContentLoaded", () => {
    for (const [part, { put }] of parts) {
      if (record.states && part in record.states) attempt(() => put(record.states[part]));
    }
    place();
    startEntrances();
    if (!going) return;
    win.addEventListener("scroll", onScroll, { passive: true });
    if (win.ResizeObserver) {
      sizes = new win.ResizeObserver(place);
      sizes.observe(doc.body);
    }
  }, { once: true });
  win.addEventListener("load", async () => {
    await doc.fonts.ready;
    loaded = true;
    place();
    if (!going) win.history.scrollRestoration = "auto";
  }, { once: true });
  return { going: () => going, stop };
}
