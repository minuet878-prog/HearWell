// Spec #861 (ticket #863, ADR 0094): going back finds each fold as it was left, open or shut.
// Every <details> on every page, with nothing for the page to add, but the home page's 照顧旅程
// steps, which open as one (step-list.js). Kept with the page's place by return-place.js.
import { keepState } from "./return-place.js";

// Each fold under its id or else its number on the page, never its title, which may tell of the
// person's health. What React draws after the page has opened is counted by itself, so a number
// never changes as it comes; folds that come and go within it need an id.
function namedFolds(doc) {
  const counts = {};
  return [...doc.querySelectorAll("details:not(.journey-about)")].map((fold) => {
    if (fold.id) return [fold.id, fold];
    const part = fold.closest("[data-drawn-later]")?.id ?? "page";
    counts[part] = (counts[part] ?? 0) + 1;
    return [`${part}-${counts[part]}`, fold];
  });
}

// Pressed by the person since the page opened (layout.html notes it), it or another of its group of
// which only one opens at a time: setting one could shut the one they have just opened.
function setByPerson(fold, folds) {
  const group = fold.getAttribute("name");
  return folds.some(
    ([, other]) => other.personSet && (other === fold || (group && other.getAttribute("name") === group)),
  );
}

export function setUpReturnFolds(doc = document) {
  const read = () => Object.fromEntries(namedFolds(doc).map(([name, fold]) => [name, fold.open]));

  const put = (left) => {
    const due = new Map(Object.entries(left));
    // Once each, as soon as it is there: from then on it is the person's.
    const putBack = () => {
      const folds = namedFolds(doc);
      for (const [name, fold] of folds) {
        if (!due.has(name)) continue;
        if (!setByPerson(fold, folds)) fold.open = due.get(name);
        due.delete(name);
      }
    };
    putBack();
    if (due.size === 0) return;
    // Told of a drawing before its new height is, so the place still comes after the folds.
    const drawings = new MutationObserver(() => {
      putBack();
      if (due.size === 0) drawings.disconnect();
    });
    drawings.observe(doc.body, { childList: true, subtree: true });
  };

  keepState("folds", { read, put });
}
