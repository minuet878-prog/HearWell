// Spec #812 F7 (#818, ADR 0092): a field back with an error (its red frame: Django's aria-invalid
// on a .form-control) shakes once, left and right, the first time it is in view. This only marks
// it for in-view.js (data-play-in-view), which says when; site.css's play-once-shake plays it.
// A field with its icon (login, register) or its 民國…年 words shakes with them as one box.
// It runs before in-view.js looks for marked elements.
const WRONG = ".form-control[aria-invalid='true']";

export function markFieldErrors(doc = document) {
  for (const input of doc.querySelectorAll(WRONG)) {
    const field = input.closest(".auth-input, .input-group") ?? input;
    field.classList.add("play-once-shake");
    field.setAttribute("data-play-in-view", "");
  }
}
