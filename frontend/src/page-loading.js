// Waiting for the next page shows nothing, and many people press again. Chosen by the site owner
// on the loading comparison page: A3, a bar along the top with 載入中…, and C1, 送出中… with a
// spinner on the pressed button of a form that saves something. Moving parts wait 0.3 s (site.css).
export const SHOW_AFTER = 300;
// Same as the answer form had (spec docs/specs/phase-06/phase6_web_double_submit.md 4.2), so a
// lost answer never leaves the button stuck. Only the answer form's server refuses a second save.
export const GIVE_BACK_AFTER = 10000;
const LOADING = "載入中…";
const SENDING = "送出中…";

// Links the browser opens as a new page in this tab: not downloads, other sites or jumps within
// this page, which leave the page where it is.
export function opensPage(event, link, win) {
  if (event.defaultPrevented || event.button !== 0) return false;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;
  if (link.hasAttribute("download") || (link.target && link.target !== "_self")) return false;
  const rawHref = link.getAttribute("href");
  if (rawHref === "#") return false;
  const here = new URL(win.location.href);
  const url = new URL(rawHref, here);
  if (url.origin !== here.origin) return false;
  return !(url.hash && url.pathname === here.pathname && url.search === here.search);
}

// C1's forms: only forms in the page's main part that save something (POST), sent with a button;
// the header's 登出 and search forms just get the bar. save-buzz.js buzzes for the same ones.
export function savesSomething(form, button) {
  return form.method === "post" && Boolean(form.closest("main")) && button?.tagName === "BUTTON";
}

export function setUpPageLoading(win) {
  const doc = win.document;
  const status = doc.getElementById("page-loading-status");
  let showTimer;
  let giveBackTimer;
  let sending = null; // { form, button, label }

  function reset(restoreFocus = false) {
    win.clearTimeout(showTimer);
    win.clearTimeout(giveBackTimer);
    doc.documentElement.classList.remove("page-loading");
    status.textContent = "";
    if (sending) {
      const { button, label } = sending;
      button.disabled = false;
      button.classList.remove("is-sending");
      button.replaceChildren(...label);
      if (restoreFocus && doc.activeElement === doc.body) button.focus();
      sending = null;
    }
  }

  function wait() {
    reset();
    showTimer = win.setTimeout(() => {
      doc.documentElement.classList.add("page-loading");
      status.textContent ||= LOADING;
    }, SHOW_AFTER);
    giveBackTimer = win.setTimeout(() => reset(true), GIVE_BACK_AFTER);
  }

  doc.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    if (link && opensPage(event, link, win)) wait();
  });

  doc.addEventListener("submit", (event) => {
    if (event.defaultPrevented) return;
    const form = event.target;
    if (form === sending?.form) {
      event.preventDefault();
      return;
    }
    wait();
    const button = event.submitter;
    if (!savesSomething(form, button)) return;
    sending = { form, button, label: [...button.childNodes] };
    button.classList.add("is-sending");
    const spinner = doc.createElement("span");
    spinner.className = "spinner";
    spinner.setAttribute("aria-hidden", "true");
    button.replaceChildren(spinner, SENDING);
    status.textContent = SENDING;
    // The browser reads the pressed button's name and value (consent's agree) right after this
    // event and skips disabled buttons, so disable it a moment later.
    win.setTimeout(() => {
      button.disabled = true;
    }, 0);
  });

  // The back button can bring this page back from cache still waiting.
  win.addEventListener("pageshow", () => reset());
}
