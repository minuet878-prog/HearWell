// Steps on a line: the home page's 照顧旅程 (#459) and my guide's 選配路線 (#467), the owner's
// pick I1 + I2 on the step interactions page.
import { keepState } from "./return-place.js";

// I2 (ADR 0028's 2026-11-12 exception): the ticks, the blue line and the ring play on the tab's
// first visit only (its own key, played, for each list), as the header wave does: the class
// plays on the page sets them going. Later visits and reduced motion show the end at once; until
// this runs the page shows the end too, so a visit that will not play never flickers. When in
// view is in-view.js's (data-play-in-view, ADR 0029).
export function playOnceATab(win, played, plays) {
  if (win.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  if (win.sessionStorage.getItem(played)) return;
  win.sessionStorage.setItem(played, "1");
  win.document.documentElement.classList.add(plays);
}

// I1: in each list, a step (a <details> matching item) opens to say what it is, one at a time;
// the current step's card stays open, not a <details>. Without JavaScript each step still opens,
// several at once.
export function openOneAtATime(doc, list, item) {
  for (const steps of doc.querySelectorAll(list)) {
    // toggle does not bubble: listen on the way down.
    steps.addEventListener(
      "toggle",
      (event) => {
        if (!event.target.open) return;
        for (const other of steps.querySelectorAll(`${item}[open]`)) {
          if (other !== event.target) other.open = false;
        }
      },
      true,
    );
  }
}

// Spec #741 (ADR 0075, 0077): a done step's 已完成 stamp presses down when the step first opens
// (in-view.js and site.css's play-once-stamp); a closed step is not drawn, so opening it again
// would play it again. Once played it keeps its place at rest.
export function playOnceOpened(doc, list) {
  for (const steps of doc.querySelectorAll(list)) {
    steps.addEventListener("animationend", (event) => {
      event.target.classList.remove("play-once-stamp");
    });
  }
}

// Responsive split stepper: desktop (>= 52em) shows a left sidebar + right detail pane, while
// mobile (< 52em) shows wrapping pill chips above the active detail card (matching /guide).
// Without JavaScript, the native <details> list stays an accessible vertical accordion.
export function syncSplitStepper(win, doc, list, item, query = "(min-width: 52em)") {
  const wide = win.matchMedia(query);

  for (const steps of doc.querySelectorAll(list)) {
    const items = [...steps.querySelectorAll(item)];
    if (!items.length) continue;

    const nav = doc.createElement("ol");
    nav.className = "guide-split-nav journey-pills";
    nav.setAttribute("role", "list");

    const buttons = items.map((details, index) => {
      const stepEl = details.closest(".journey-step");
      const done = Boolean(stepEl?.classList.contains("is-done"));
      const title =
        details.querySelector(".journey-step-body > span")?.textContent?.trim() ??
        `步驟 ${index + 1}`;
      const body = details.querySelector(".journey-about-body");
      if (body) {
        body.dataset.stepHeading = `第 ${index + 1} 步｜${title}`;
      }

      const li = doc.createElement("li");
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = "guide-split-btn";
      if (done) btn.setAttribute("data-done", "");
      const num = doc.createElement("span");
      num.className = "guide-split-num";
      num.setAttribute("aria-hidden", "true");
      num.textContent = done ? "✓" : String(index + 1);
      const label = doc.createElement("span");
      label.className = "guide-split-label";
      label.textContent = title;
      btn.append(num, label);
      btn.addEventListener("click", () => select(index));
      btn.addEventListener("keydown", (event) => {
        let next = null;
        if (event.key === "ArrowDown" || event.key === "ArrowRight") next = (index + 1) % items.length;
        else if (event.key === "ArrowUp" || event.key === "ArrowLeft")
          next = (index - 1 + items.length) % items.length;
        if (next === null) return;
        event.preventDefault();
        select(next);
        buttons[next].focus();
      });
      li.append(btn);
      nav.append(li);
      return btn;
    });

    const syncButtons = () => {
      items.forEach((details, index) => {
        if (details.open) buttons[index].setAttribute("aria-current", "step");
        else buttons[index].removeAttribute("aria-current");
      });
    };

    const select = (activeIndex) => {
      items.forEach((details, index) => {
        details.open = index === activeIndex;
      });
      syncButtons();
    };

    const ensureOneOpen = () => {
      if (!steps.querySelector(`${item}[open]`)) {
        const target = steps.querySelector(`.is-current ${item}`) || items[0];
        if (target) target.open = true;
      }
      syncButtons();
    };

    steps.addEventListener("toggle", syncButtons, true);
    steps.addEventListener("click", (event) => {
      if (!wide.matches) return;
      const summary = event.target.closest?.("summary");
      const details = summary?.parentElement;
      if (details?.matches(item) && details.open) {
        event.preventDefault();
      }
    });

    steps.before(nav);
    steps.setAttribute("data-ready", "");
    // #855: back from a button inside a step (its address after the #), that step is the open one.
    const target = doc.getElementById(win.location.hash.slice(1));
    const landed = items.findIndex((details) => details.contains(target));
    if (landed >= 0) select(landed);
    ensureOneOpen();
    wide.addEventListener?.("change", ensureOneOpen);

    // A return is at the step left (#866, ADR 0094), whatever the address's # names, but for one
    // the person has opened since, before this ran (layout.html notes it).
    keepState("journey", {
      read: () => items.findIndex((details) => details.open),
      put: (left) => {
        if (items[left] && !items.some((details) => details.personSet)) select(left);
      },
    });
  }
}
