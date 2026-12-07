import { afterEach, expect, it, vi } from "vitest";

import { setUpBackLink } from "./back-link.js";

afterEach(() => {
  document.body.innerHTML = "";
});

function page(historyLength) {
  document.body.innerHTML = '<a href="/" data-back-link>回上一頁</a>';
  const win = { history: { length: historyLength, back: vi.fn() } };
  setUpBackLink(document, win);
  const link = document.querySelector("a");
  const click = new MouseEvent("click", { bubbles: true, cancelable: true });
  link.dispatchEvent(click);
  return { win, click };
}

// The 404 page's 回上一頁 (wording review 2026-12-07, the owner's pick): back when there is a
// page to go back to.
it("goes back when the tab has a page before this one", () => {
  const { win, click } = page(3);
  expect(win.history.back).toHaveBeenCalledOnce();
  expect(click.defaultPrevented).toBe(true);
});

// Opened straight from LINE, a bookmark or a typed address: the link's own href, the home page.
it("follows its link to the home page when there is no page before", () => {
  const { win, click } = page(1);
  expect(win.history.back).not.toHaveBeenCalled();
  expect(click.defaultPrevented).toBe(false);
});
