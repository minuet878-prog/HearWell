// #334 (spec #326 D3, ADR 0028): site.css opts every page into the browser's cross-document view
// transition, in which only the blue pill of 問卷｜聽力圖 and 右耳｜左耳 takes part. Left alone,
// every change of page would run one, and leaving a page with a pill would fade that pill out.
// So the page being left skips the transition unless the last thing pressed was a switch.
// #748 (spec #741 P9): the tab bar's solid blue pill slides the same way.
const SWITCHES = ".records-switch, .ear-switch, .site-nav";
// #822 (spec #812 D5): pressing another tab, the whole page takes part too and fades out, then the
// next one in (site.css). The page left marks itself; this note tells the next page, whose head
// (layout.html) marks it before its first paint. layout.html spells the key out itself: change
// both together.
export const TAB_FADE_KEY = "hearwell:tab-fade";

export function setUpSwitchSlide(win) {
  const doc = win.document;
  const root = doc.documentElement;
  let switching = false;
  let tabbing = false;

  doc.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    switching = Boolean(link?.closest(SWITCHES) && !link.hasAttribute("aria-current"));
    tabbing = switching && Boolean(link.closest(".site-nav"));
  });
  doc.addEventListener("submit", () => {
    switching = false;
    tabbing = false;
  });
  // The back button can bring this page back from the cache with its switch pressed.
  // A page that arrived by a tab keeps its mark through its own fade in, which can outlast its load.
  win.addEventListener("pageshow", (event) => {
    switching = false;
    tabbing = false;
    if (event.persisted) root.classList.remove("tab-fade");
  });

  win.addEventListener("pageswap", (event) => {
    if (!event.viewTransition) return;
    if (!switching) {
      event.viewTransition.skipTransition();
      return;
    }
    // A page that arrived by a tab is still marked: only a tab pressed here fades it.
    root.classList.toggle("tab-fade", tabbing);
    if (!tabbing) return;
    try {
      win.sessionStorage.setItem(TAB_FADE_KEY, "1");
    } catch {
      // Nothing kept (a private window, blocked storage): the next page just arrives, its pill slid.
    }
  });
}
