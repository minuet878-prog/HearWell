// Ticket #865 (spec #861, ADR 0094): a return puts back words a live region holds already said
// before the page was left. The region is off while they change, and says the person's next
// change again once the browser has told screen readers of this one.
const TOLD_MS = 1000;

export function quietly(region, change) {
  const politeness = region.getAttribute("aria-live");
  region.setAttribute("aria-live", "off");
  change();
  setTimeout(() => region.setAttribute("aria-live", politeness), TOLD_MS);
}
