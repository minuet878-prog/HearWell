// Spec #812 F4b (#816): on both answer pages, the answer the user just chose fills from the left
// and draws its tick (site.css plays it on .is-just-chosen). Marked on the user's change, never on
// being chosen, so an answer already chosen when the page shows (a draft, 上一題, the form back
// with errors) just is. The mark goes once the tick is drawn, leaving the plain chosen look.
const CHOICE = ":is(.answer-app, #answer-form) div.choice-group input[type=radio]";
const JUST_CHOSEN = "is-just-chosen";

export function setUpChoiceFill(doc = document) {
  doc.addEventListener("change", (event) => {
    if (!event.target.matches?.(CHOICE)) return;
    const label = event.target.closest("label");
    // The one chosen before goes back at once (unchosen, its fill already gone).
    for (const other of label.closest(".choice-group").querySelectorAll(`label.${JUST_CHOSEN}`)) {
      other.classList.remove(JUST_CHOSEN);
    }
    label.classList.add(JUST_CHOSEN);
  });
  doc.addEventListener("animationend", (event) => {
    if (event.animationName === "choice-tick") event.target.classList.remove(JUST_CHOSEN);
  });
}
