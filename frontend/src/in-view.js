// Spec #338 (ticket #341, ADR 0029): entrance animations wait until they are in view.

// In view: wholly inside what shows above the bottom tab bar (bottomInset), or, for an element
// taller than half of that, filling at least half of it. Only something that tall can fill half,
// so the second rule needs no height check of its own.
export function isInView(rect, viewportHeight, bottomInset) {
  const visible = viewportHeight - bottomInset;
  const shown = Math.min(rect.bottom, visible) - Math.max(rect.top, 0);
  return (rect.top >= 0 && rect.bottom <= visible) || shown >= visible / 2;
}

// The bottomInset for isInView: on phones the tab bar is fixed over the foot of the screen; on
// wide screens it is in the page.
export function tabBarInset(win) {
  const nav = win.document.querySelector(".site-nav");
  return win.getComputedStyle(nav).position === "fixed" ? nav.offsetHeight : 0;
}

// A number counting up (spec #741, ADR 0077): from 0 to its own text in 0.9 seconds, quickly at
// first, then slowly. The text stays the end value all along, so a screen reader reads that; the
// number on screen is site.css's data-count-now, drawn over the text, which it hides meanwhile.
const COUNT_UP_MS = 900;

function countUp(element, win) {
  const end = Number(element.textContent);
  let start;
  const step = (time) => {
    start ??= time;
    const done = Math.min(1, (time - start) / COUNT_UP_MS);
    if (done === 1) {
      element.removeAttribute("data-count-now");
      element.setAttribute("data-count-done", "");
      return;
    }
    element.setAttribute("data-count-now", String(Math.round(end * (1 - (1 - done) ** 3))));
    win.requestAnimationFrame(step);
  };
  win.requestAnimationFrame(step);
}

// The play-once mechanism (spec #741, ADR 0077, on top of ADR 0029). Every entrance animation
// plays once, the first time it is in view; scrolling away and back does not play it again;
// reduced motion shows the end at once. A template opts in by marking:
// - data-play-in-view on the element, or on a box whose contents play together: site.css holds
//   its animations on their first frame until this adds data-in-view. The animation itself is
//   site.css's, for example the shared play-once-slide-up, play-once-stamp, play-once-ring and
//   play-once-gauge classes (see there for what each needs).
// - data-count-up on an element whose whole text is a number of days (a score is shown as it is,
//   ADR 0077 since 2026-11-21): it counts up from 0 once in view. It needs no data-play-in-view
//   of its own.
// Starts each of them the first time it is in view, and stops watching it. One inside something
// inert (a stacked card behind the front one, #754) is not seen yet: it waits until card-stack.js
// says, with a card-stack-show event, that its card came to the front. One put in later (the
// guest result page's result, fetched first: Codex cross review of #741) is watched from then on;
// one that played already stays played. One in a shut fold waits until the fold is opened.
const SHUT_FOLD = "details:not([open]) > :not(summary), details:not([open]) > :not(summary) *";
const MARKED = "[data-play-in-view]:not([data-in-view]), [data-count-up]:not([data-count-done]):not([data-in-view])";

// Spec #812 D1 (ticket #820, ADR 0092): the parts that come in on their own, and only this list
// says which: the clickable cards (可點的卡片) and the side-by-side blocks (並列區塊: a report's
// questionnaire, a family topic, an ear's result). Headings, text, scores and forms are not in
// it. Left out: one with an entrance of its own (data-play-in-view, a play-once-* class), one
// holding or inside such a one, and one inside another part (the outer one comes in for both).
const PARTS = ".link-card, .entry-card, .report-fold, .family-part, .audiogram-ear-block";
const OWN_ENTRANCE = "[data-play-in-view], [class*='play-once-']";

function entranceParts(doc) {
  return [...doc.querySelectorAll(PARTS)].filter(
    (part) =>
      !part.matches(OWN_ENTRANCE) &&
      !part.matches("[data-in-view]") && // seen before this return (endSeenEntrances)
      !part.parentElement.closest(`${PARTS}, ${OWN_ENTRANCE}`) &&
      !part.querySelector(OWN_ENTRANCE),
  );
}

// D3 (ticket #821): whether this tab is on this page (its path: each result's own address is a
// page of its own) for the first time, remembered in sessionStorage, so closing the tab starts
// afresh. A browser that will not keep it (a private window) has every visit be the first.
const SEEN_KEY = "hearwell:first-screen:";

function firstVisitInTab(win) {
  const key = SEEN_KEY + win.location.pathname;
  try {
    if (win.sessionStorage.getItem(key)) return false;
    win.sessionStorage.setItem(key, "1");
  } catch {
    // Not kept: plays every time.
  }
  return true;
}

// Not seen yet, wherever its box is: inside something inert (a stacked card behind the front
// one, #754), or in a shut fold past its summary (my guide's meters, #780), which a shut
// <details> still lays out when asked, so its box alone would say in view.
const putAway = (element) => element.closest("[inert]") || element.matches(SHUT_FOLD);

// Spec #861 (ticket #862, ADR 0094): back on a page left at y, whatever was on screen there or
// above it has been seen, so its entrance is over: at its end from the start, not played again.
// What is below, or put away, still plays the first time it is in view.
export function endSeenEntrances(y, win = window) {
  const doc = win.document;
  const foot = y - win.scrollY + win.innerHeight - tabBarInset(win);
  const seen = (element) => !putAway(element) && element.getBoundingClientRect().top < foot;
  for (const element of doc.querySelectorAll(`${MARKED}, ${PARTS}`)) {
    if (!seen(element)) continue;
    element.setAttribute("data-in-view", "");
    if (element.hasAttribute("data-count-up")) element.setAttribute("data-count-done", "");
    // Its line is drawn by React later, so there is nothing to end yet.
    element.classList.remove("play-once-trace");
  }
  // Every other one under way in the page, a start button's ring for example. iPhones before
  // iOS 14 have no getAnimations: there they play again.
  const main = doc.querySelector("main");
  for (const animation of doc.getAnimations?.() ?? []) {
    const target = animation.effect?.target;
    if (animation.timeline === doc.timeline && main.contains(target) && seen(target)) animation.finish();
  }
}

export function setUpPlayInView(win = window) {
  const doc = win.document;
  const reducedMotion = win.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // The marked elements in these nodes, the nodes included. Reduced motion: every number is
  // simply its end value (site.css has no animation to hold).
  const marked = (nodes) => {
    const found = nodes.flatMap((node) => [node, ...node.querySelectorAll(MARKED)]);
    if (reducedMotion) {
      for (const element of found) {
        if (element.matches("[data-count-up]")) element.setAttribute("data-count-done", "");
      }
    }
    return found.filter((element) => element.matches(MARKED));
  };
  let waiting = marked([doc.documentElement]);
  // D1: a part off the screen on arrival slides up (site.css's play-once-rise) once it is in
  // view. One showing already, even partly, is the first screen's (D3) rather than vanish until
  // wholly in view. One not laid out (hidden, no height) is simply there; one put away shows as
  // it is when opened.
  if (!reducedMotion) {
    const visible = win.innerHeight - tabBarInset(win);
    const firstScreen = [];
    for (const part of entranceParts(doc)) {
      const box = part.getBoundingClientRect();
      if (putAway(part) || box.bottom === box.top) continue;
      if (box.top < visible && box.bottom > 0) {
        firstScreen.push({ part, box });
        continue;
      }
      part.classList.add("play-once-rise");
      part.setAttribute("data-play-in-view", "");
      waiting.push(part);
    }
    // D3 (ticket #821): on the tab's first visit to this page, those showing on arrival come in
    // at once, one after another in the screen's order (top to bottom, then left to right), 80ms
    // apart; the eighth and any after it start together, so all have started within about 0.6
    // seconds. Later visits in the tab find them simply there.
    if (firstVisitInTab(win)) {
      firstScreen
        .sort((a, b) => a.box.top - b.box.top || a.box.left - b.box.left)
        .forEach(({ part }, i) => {
          part.classList.add("play-once-rise");
          part.style.setProperty("--rise-delay", `${Math.min(i, 7) * 80}ms`);
        });
    }
  }
  let layout;
  const check = () => {
    const inset = tabBarInset(win);
    waiting = waiting.filter((element) => {
      // Opening a fold grows the page; card-stack.js says when a card comes forward.
      if (putAway(element)) return true;
      const rect = element.getBoundingClientRect();
      if (!isInView(rect, win.innerHeight, inset)) return true;
      const guideRow = element.closest(".guide-cards");
      if (guideRow) {
        const row = guideRow.getBoundingClientRect();
        if (rect.left < row.left || rect.right > row.right) return true;
      }
      element.setAttribute("data-in-view", "");
      if (element.hasAttribute("data-count-up")) countUp(element, win);
      return false;
    });
    if (waiting.length === 0) {
      win.removeEventListener("scroll", check);
      win.removeEventListener("resize", check);
      doc.removeEventListener("scroll", checkGuideScroll, true);
      doc.removeEventListener("card-stack-show", check);
      layout?.disconnect();
    }
  };
  // Element scroll events do not bubble; capture the guide row's horizontal scroll.
  const checkGuideScroll = (event) => {
    if (event.target.matches?.(".guide-cards")) check();
  };
  // Adding a listener it has already does nothing, so this starts watching again or goes on.
  const watch = () => {
    win.addEventListener("scroll", check, { passive: true });
    win.addEventListener("resize", check);
    doc.addEventListener("scroll", checkGuideScroll, { capture: true, passive: true });
    doc.addEventListener("card-stack-show", check);
    layout?.observe(doc.body);
  };
  // The page changing height without a scroll (a fold opening, a late font, a chart growing, the
  // text size) can bring an element into view too. iPhones before iOS 13.4 have no ResizeObserver.
  if (win.ResizeObserver) layout = new win.ResizeObserver(check);
  watch();
  check();
  // Taken over: layout.html's fallback, which would play them all at once, is called off.
  win.clearTimeout(win.playInViewFallback);

  new win.MutationObserver((records) => {
    const added = records.flatMap((record) => [...record.addedNodes]);
    const fresh = marked(added.filter((node) => node.nodeType === Node.ELEMENT_NODE));
    const more = fresh.filter((element) => !waiting.includes(element));
    if (more.length === 0) return;
    waiting.push(...more);
    watch();
    check();
  }).observe(doc.body, { childList: true, subtree: true });
}
