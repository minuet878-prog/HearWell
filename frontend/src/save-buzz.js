// F8 (spec #812, ticket #819): a short buzz when a button that saves or finishes something is
// pressed, so the hand feels the press. Android only; iPhone browsers have no navigator.vibrate,
// and then nothing happens. Not motion on the screen, so it buzzes with reduced motion too.
import { savesSomething } from "./page-loading.js";

export const BUZZ_FOR = 20;
// Copy buttons (copy-link.js's own selectors) and the questionnaire's 送出 (data-buzz).
const BUZZ_BUTTONS = "#copy-link, [data-copy], [data-buzz]";

export function setUpSaveBuzz(win) {
  const doc = win.document;
  const buzz = () => win.navigator.vibrate?.(BUZZ_FOR);

  // The same forms that show 送出中… (ADR 0027); a second press page-loading.js stops does not buzz.
  doc.addEventListener("submit", (event) => {
    if (!event.defaultPrevented && savesSomething(event.target, event.submitter)) buzz();
  });

  doc.addEventListener("click", (event) => {
    if (event.target.closest(BUZZ_BUTTONS)) buzz();
  });
}
