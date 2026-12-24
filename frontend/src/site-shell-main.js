// Site-wide shell helpers loaded once by layout.html on every page (ADR 0080): combines PWA
// pull-to-refresh, page-loading indicator, view-transition switch slide, and scroll/header helpers
// into one module request while keeping each underlying module independently testable.
import { setUpBackLink } from "./back-link.js";
import { setUpBackToTop } from "./back-to-top.js";
import { setUpChoiceFill } from "./choice-fill.js";
import { markFieldErrors } from "./field-shake.js";
import { endSeenEntrances, setUpPlayInView } from "./in-view.js";
import { setUpJumpHighlight } from "./jump-highlight.js";
import { setUpPageGlow } from "./page-glow.js";
import { setUpPageLoading } from "./page-loading.js";
import { setUpPwaNav } from "./pwa-nav.js";
import { setUpReturnFolds } from "./return-folds.js";
import { setUpReturnLinks } from "./return-link.js";
import { setUpReturnPlace } from "./return-place.js";
import { setUpSaveBuzz } from "./save-buzz.js";
import { setUpScrollHint } from "./scroll-hint.js";
import { setUpAccountMenu, setUpSiteHeader } from "./site-header.js";
import { setUpSwitchSlide } from "./switch-slide.js";
import { setUpTabBar } from "./tab-bar.js";

// Each on its own: one that stops with an error leaves the others working. Play-in-view first,
// as the page's entrance animations hold their first frame until it takes over; on a return
// return-place.js starts it once the page is at its place (#862).
const helpers = [
  // Marks the fields with errors for play-in-view, so it has to come before it.
  () => markFieldErrors(document),
  () => setUpReturnPlace(window, { startEntrances: setUpPlayInView, endSeenEntrances }),
  () => setUpReturnFolds(document),
  setUpPwaNav,
  () => setUpPageGlow(window),
  () => setUpPageLoading(window),
  // After page-loading, which passes over a click already taken over.
  () => setUpReturnLinks(window),
  () => setUpSwitchSlide(window),
  setUpBackToTop,
  () => setUpBackLink(document, window),
  setUpJumpHighlight,
  setUpScrollHint,
  setUpTabBar,
  setUpSiteHeader,
  setUpAccountMenu,
  setUpChoiceFill,
  () => setUpSaveBuzz(window),
];
for (const setUp of helpers) {
  try {
    setUp();
  } catch (error) {
    console.error(error);
  }
}
