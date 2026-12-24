// Spec #861 (ticket #864, ADR 0094): the 「回到…」 and 「回…」 links (data-return-link) return to
// the last time their page was left in this tab, however many pages ago, as the back button
// would: return-place.js then puts the place back. With nothing to return to (the page was not
// seen, was the answer to a sent form, or was seen before signing in or out) they are plain links.
import { GIVE_BACK_AFTER, opensPage } from "./page-loading.js";
import { attempt, RETURN_PREFIX } from "./return-place.js";

// For browsers without the Navigation API: the record name of the page this tab showed last.
const LAST_PLACE = "hearwell:last-place";

function hasRecord(win, place) {
  return Boolean(attempt(() => win.sessionStorage.getItem(RETURN_PREFIX + place)));
}

// The key of the nearest entry behind this one with this path. What follows the ? may differ:
// the questionnaire chosen on 我的聽力 is in its address and not in the link's.
function keyBehind(win, path) {
  const { index } = win.navigation.currentEntry;
  return win.navigation
    .entries()
    .slice(0, index)
    .findLast(
      ({ key, url }) => url && new URL(url).pathname === path && hasRecord(win, key),
    )?.key;
}

async function goTo(win, key, href) {
  try {
    const { committed, finished } = win.navigation.traverseTo(key);
    finished.catch(() => {});
    await committed;
  } catch (error) {
    // AbortError: another page was asked for meanwhile, or the browser's stop was pressed. Any
    // other: the entry is gone. When the page does change, the wait never ends.
    if (error.name !== "AbortError") win.location.assign(href);
  }
}

// Browsers without the Navigation API (Safari before 26.2) say nothing of the entries behind, so
// each entry keeps in its state which page came before it, and only that one is returned to. A
// jump within the page adds an entry without it: one back would be this same page.
function rememberPageBefore(win) {
  const showing = () =>
    attempt(() => win.sessionStorage.setItem(LAST_PLACE, win.history.state.returnPlace));
  attempt(() => {
    const [arrival] = win.performance.getEntriesByType("navigation");
    if (arrival?.type !== "navigate") return;
    const placeBefore = win.sessionStorage.getItem(LAST_PLACE);
    win.history.replaceState({ ...win.history.state, placeBefore }, "");
  });
  showing();
  win.addEventListener("pageshow", showing);
  win.addEventListener("hashchange", showing);
}

// The referrer too: another site may have been open in between.
function isPageBefore(win, url) {
  const { referrer } = win.document;
  if (!referrer || win.history.length < 2) return false;
  const before = new URL(referrer);
  return (
    before.origin === url.origin &&
    before.pathname === url.pathname &&
    hasRecord(win, win.history.state?.placeBefore)
  );
}

// Set up after page-loading.js, whose 載入中… is only for clicks nothing has taken over yet.
export function setUpReturnLinks(win) {
  if (!win.navigation?.currentEntry) rememberPageBefore(win);
  // The address on its way. The same link pressed again is passed over: asking twice, WebKit
  // drops both and Chromium refuses the second. As long as page-loading.js waits, no longer.
  let going = null;
  const arrivedOrFailed = () => {
    going = null;
  };
  win.addEventListener("pageshow", arrivedOrFailed);

  win.document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-return-link]");
    if (!link || !opensPage(event, link, win)) return;
    const url = new URL(link.href);
    const key = win.navigation?.currentEntry && keyBehind(win, url.pathname);
    if (!key && !isPageBefore(win, url)) return;
    event.preventDefault();
    if (going === link.href) return;
    going = link.href;
    win.setTimeout(arrivedOrFailed, GIVE_BACK_AFTER);
    if (key) goTo(win, key, link.href).then(arrivedOrFailed);
    else win.history.back();
  });
}
