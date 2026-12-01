// Spec #812 G5 (ticket #814, ADR 0091): a thin glowing blue line under the header grows with
// how far down the page you are (site.css, by the browser's scroll timeline). Only a page over
// about two screens long has it: this marks the line data-long-page there, and decides again
// when the page grows or shrinks (bigger text, a fold opened) or the window changes size.
// Without JavaScript there is no line.
export function setUpReadingProgress(win = window) {
  const doc = win.document;
  const line = doc.querySelector(".reading-progress");
  if (!line) return;

  const decide = () =>
    line.toggleAttribute("data-long-page", doc.documentElement.scrollHeight > 2 * win.innerHeight);
  decide();
  win.addEventListener("resize", decide);
  new win.ResizeObserver(decide).observe(doc.body);
}
