// #467: the guide chapters' folds (H2). #779: my guide no longer draws the 選配路線, so its
// entrance went with it.
import { keepState } from "./return-place.js";

// H2: a chapter's folds come open in the page, so without JavaScript every part shows in full.
// Here they fold away, all but the one a jump lands on (from the route, 補助檢核 or the
// assistant): the fold holding the target, or the one in the target's part. A later jump within
// the page opens its fold too. Until this has run, chapter.html hides the folds' contents, so the
// page does not show them all and then shrink.
export function openFoldsForJump(win = window) {
  const doc = win.document;
  const foldFor = (hash) => {
    const target = hash && doc.getElementById(decodeURIComponent(hash.slice(1)));
    if (!target) return null;
    return (
      target.closest("[data-guide-fold]") ??
      target.closest("section")?.querySelector("[data-guide-fold]") ??
      null
    );
  };
  const kept = foldFor(win.location.hash);
  for (const fold of doc.querySelectorAll("[data-guide-fold]")) {
    fold.open = fold === kept;
  }
  win.clearTimeout(win.guideFoldsFallback);
  doc.documentElement.classList.remove("guide-folds-pending");
  win.addEventListener("hashchange", () => {
    const fold = foldFor(win.location.hash);
    if (fold) fold.open = true;
  });
}

const STAMP_SHOWN_MS = 1500;

export function setUpGuideSplit(row, win = window) {
  const controls = row.parentElement;
  const cards = [...row.querySelectorAll(":scope > .guide-card")];
  if (!controls || !cards.length) return;

  const nav = document.createElement("ol");
  nav.className = "guide-split-nav";
  nav.setAttribute("role", "list");

  const buttons = cards.map((card, index) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "guide-split-btn";
    const done = Boolean(card.querySelector(".done-stamp"));
    if (done) button.setAttribute("data-done", "");
    const title = card.querySelector(".guide-card-title")?.textContent?.trim() ?? `步驟 ${index + 1}`;
    // As step 5's list on the home page (ADR 0093): a tick or a dot, said as 已完成 or 還沒做.
    const num = document.createElement("span");
    num.className = "guide-split-num";
    num.setAttribute("aria-hidden", "true");
    if (done) num.textContent = "✓";
    const said = document.createElement("span");
    said.className = "visually-hidden";
    said.textContent = done ? " 已完成" : " 還沒做";
    const label = document.createElement("span");
    label.className = "guide-split-label";
    label.textContent = title;
    const arrow = document.createElement("span");
    arrow.className = "guide-split-arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "›";
    button.append(num, label, said, arrow);
    button.addEventListener("click", () => select(index, true));
    button.addEventListener("keydown", (event) => {
      let next = null;
      if (event.key === "ArrowDown" || event.key === "ArrowRight") next = (index + 1) % cards.length;
      else if (event.key === "ArrowUp" || event.key === "ArrowLeft") next = (index - 1 + cards.length) % cards.length;
      if (next === null) return;
      event.preventDefault();
      select(next, true);
      buttons[next].focus();
    });
    item.append(button);
    nav.append(item);
    return button;
  });

  function select(activeIndex, reveal = false) {
    if (reveal) row.setAttribute("data-in-view", "");
    cards.forEach((card, index) => {
      const active = index === activeIndex;
      card.hidden = !active;
      if (active) {
        buttons[index].setAttribute("aria-current", "step");
        if (reveal) {
          for (const el of card.querySelectorAll("[data-play-in-view]")) {
            el.setAttribute("data-in-view", "");
          }
        }
      } else {
        buttons[index].removeAttribute("aria-current");
      }
    });
  }

  // The card the server says the user is at (by 我的進度).
  const current = Math.max(0, cards.findIndex((card) => card.hasAttribute("data-current")));
  // 已收到 pressed (?done=): that card first, stamped, then on to the current one. The address
  // drops it, so a reload does not play it again.
  const url = new URL(win.location.href);
  const finished = cards.findIndex((card) => card.dataset.card === url.searchParams.get("done"));
  if (finished >= 0) {
    url.searchParams.delete("done");
    win.history.replaceState(win.history.state, "", url);
  }
  if (finished >= 0 && finished !== current && !win.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    select(finished, true);
    const goOn = win.setTimeout(() => select(current, true), STAMP_SHOWN_MS);
    nav.addEventListener("click", () => win.clearTimeout(goOn), { once: true });
  } else {
    select(current);
  }
  controls.insertBefore(nav, row);
  controls.setAttribute("data-guide-split", "");

  // A return is at the card left (#866, ADR 0094), known by its code, as the cards come and go with
  // the user's answers: with it gone, the current one stays.
  keepState("guide", {
    read: () => cards.find((card) => !card.hidden).dataset.card,
    put: (left) => {
      const index = cards.findIndex((card) => card.dataset.card === left);
      if (index >= 0) select(index);
    },
  });
}
