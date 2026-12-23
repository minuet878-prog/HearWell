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
// window.personMoved at the first touch, wheel, press or key, before this file has loaded.
export const RETURN_PREFIX = "hearwell:return-place:";
// Whether this tab's last page was a signed-in one: records never outlive a change.
const SIGNED_IN = "hearwell:signed-in";

function attempt(action) {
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

// begin: starts the page's entrance animations, at once or, on a return, once the page is at its
// place. rest: ends those already seen; called each time the page may have changed on a return.
export function setUpReturnPlace(win = window, { begin = () => {}, rest = () => {} } = {}) {
  const doc = win.document;
  attempt(() => clearAfterSigningInOrOut(win));
  if ("noReturnPlace" in doc.documentElement.dataset) {
    // It may stand in for another page in the history (location.replace), whose record goes.
    attempt(() => win.sessionStorage.removeItem(recordName(win)));
    begin();
    return;
  }
  // Known before leaving: by pagehide, Safari's history.state is already the next page's. A jump
  // within the page is an entry of its own.
  let name = recordName(win);
  win.addEventListener("hashchange", () => {
    name = recordName(win);
  });

  const [arrival] = win.performance.getEntriesByType("navigation");
  const returning = arrival?.type === "back_forward";
  const record = returning
    ? attempt(() => JSON.parse(win.sessionStorage.getItem(name)))
    : null;

  // Set while a return is still being put back, when the record is truer than the page.
  let returningTo = record;
  win.addEventListener("pagehide", () => {
    if (returningTo && !win.personMoved) return;
    const kept = { y: win.scrollY };
    if (parts.size > 0) {
      kept.states = Object.fromEntries([...parts].map(([part, { read }]) => [part, attempt(read)]));
    }
    attempt(() => win.sessionStorage.setItem(name, JSON.stringify(kept)));
  });

  if (!record) {
    begin();
    return;
  }

  // The browser's own way back would only move the page once more, also after the person has
  // moved it. Handed back once loaded, as it still looks after reloading and jumps within the page.
  win.history.scrollRestoration = "manual";
  let loaded = false;
  let sizes;
  const done = () => {
    returningTo = null;
    sizes?.disconnect();
  };
  const putBack = () => {
    if (!returningTo) return;
    if (win.personMoved) {
      done();
      return;
    }
    win.scrollTo({ top: record.y, behavior: "instant" });
    rest();
    // data-still-drawing: a part waiting for the server's answer (a guest's result).
    if (loaded && !doc.querySelector("[data-still-drawing]")) done();
  };

  // After every deferred and module script, the page's own among them.
  doc.addEventListener("DOMContentLoaded", () => {
    for (const [part, { put }] of parts) {
      if (record.states && part in record.states) attempt(() => put(record.states[part]));
    }
    putBack();
    begin();
    if (win.ResizeObserver) {
      sizes = new win.ResizeObserver(putBack);
      sizes.observe(doc.body);
    }
  }, { once: true });
  win.addEventListener("load", async () => {
    await doc.fonts.ready;
    loaded = true;
    putBack();
    win.history.scrollRestoration = "auto";
  }, { once: true });
}
