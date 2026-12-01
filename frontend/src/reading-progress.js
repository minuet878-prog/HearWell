// Spec #812 G5 (ticket #814, ADR 0091): a thin glowing blue line under the header grows with
// how far down the page you are (site.css, by the browser's scroll timeline). It is hidden in
// layout.html; this shows it only on a page over about two screens long, and decides again when
// the page grows or shrinks (bigger text, a fold opened) or the window changes size. A browser
// without scroll timelines could not grow it, and without JavaScript there is none either.
export function setUpReadingProgress(win = window) {
  const doc = win.document;
  const line = doc.querySelector(".reading-progress");
  if (!line || !win.CSS?.supports("animation-timeline: scroll()")) return;

  const decide = () => {
    line.hidden = doc.documentElement.scrollHeight <= 2 * win.innerHeight;
  };
  decide();
  win.addEventListener("resize", decide);
  new win.ResizeObserver(decide).observe(doc.body);
}
