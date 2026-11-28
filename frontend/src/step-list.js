// Steps on a line: the home page's 照顧旅程 (#459) and my guide's 選配路線 (#467), the owner's
// pick I1 + I2 on the step interactions page.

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

// Spec #741 (ADR 0075, 0077): a done step's 已完成 stamp presses down, and step 7's countdown
// semicircle draws (#746), when the step first opens (in-view.js and site.css's play-once-stamp and
// play-once-ring); a closed step is not drawn, so opening it again would play them again. Once
// played they keep their place at rest.
export function playOnceOpened(doc, list) {
  for (const steps of doc.querySelectorAll(list)) {
    steps.addEventListener("animationend", (event) => {
      event.target.classList.remove("play-once-stamp", "play-once-ring");
    });
  }
}

// Desktop split master-detail stepper (>= 52em): stamps each step's heading onto its detail body
// for CSS ::before, keeps the current step open on desktop so the right detail pane is never empty,
// and lets mobile (< 52em) keep its collapsible accordion untouched.
export function syncSplitStepper(win, doc, list, item, query = "(min-width: 52em)") {
  const wide = win.matchMedia(query);

  for (const steps of doc.querySelectorAll(list)) {
    const items = [...steps.querySelectorAll(item)];
    items.forEach((details, index) => {
      const title = details.querySelector(".journey-step-body > span")?.textContent?.trim();
      const body = details.querySelector(".journey-about-body");
      if (title && body) {
        body.dataset.stepHeading = `第 ${index + 1} 步｜${title}`;
      }
    });

    const ensureOneOpen = () => {
      if (!wide.matches || steps.querySelector(`${item}[open]`)) return;
      const target = steps.querySelector(`.is-current ${item}`) || items[0];
      if (target) target.open = true;
    };

    steps.addEventListener("click", (event) => {
      if (!wide.matches) return;
      const summary = event.target.closest?.("summary");
      const details = summary?.parentElement;
      if (details?.matches(item) && details.open) {
        event.preventDefault();
      }
    });

    ensureOneOpen();
    wide.addEventListener?.("change", ensureOneOpen);
  }
}
