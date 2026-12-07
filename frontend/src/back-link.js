// A link marked data-back-link goes back a page when the tab has one; otherwise (a page opened
// straight from LINE, a bookmark or a typed address) it follows its own href. Without JavaScript
// it is a plain link too.
export function setUpBackLink(doc = document, win = window) {
  for (const link of doc.querySelectorAll("a[data-back-link]")) {
    link.addEventListener("click", (event) => {
      if (win.history.length > 1) {
        event.preventDefault();
        win.history.back();
      }
    });
  }
}
