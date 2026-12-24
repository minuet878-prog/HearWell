// A guest's results kept in this browser (spec #492, ADR 0055): one per questionnaire, the newest,
// for 7 days. Beside the answer drafts (draft.js) under a key of their own, so neither touches
// the other. Every storage call may throw (private mode, blocked storage): then nothing is kept.
//
// A result: { code, questionnaireId, answers: [{ question, score }], wearing, key (the receipt
// number its saving will send), finishedAt, total, level: { code, text, color } }; total and
// level are the server's, for the home page.
export const GUEST_PREFIX = "hearwell:guest-result:";
export const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
// Codex cross review of #492, Spec 1: a press of the save card, remembered in this tab only
// (sessionStorage) with the receipt numbers kept then; the save page takes it once. An address
// with ?from=card cannot make one, so without it the save page asks.
export const SAVE_INTENT = "hearwell:guest-save-intent";
// The owner, 2026-11-21: right after the answers are sent the result page's bird says 做完了，
// 辛苦了。, as a signed-in one's does; opened again later, 這是您這一次的結果。. The server cannot
// tell for a guest, so the answer page leaves this tab a one-shot mark, the result's receipt
// number, which the result page takes once it has shown that result. Without it (blocked storage,
// another tab, opened again) the page keeps the words true either way: 這是您這一次的結果。.
export const JUST_FINISHED = "hearwell:guest-just-finished";
const LOAD_FAILED = "結果載入失敗，請重新整理這一頁";

function attempt(action) {
  try {
    return action();
  } catch {
    return null;
  }
}

function parse(raw) {
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

function isUsable(result, code, now) {
  return (
    typeof result === "object" &&
    result !== null &&
    result.code === code &&
    Number.isFinite(result.finishedAt) &&
    now - result.finishedAt < MAX_AGE_MS &&
    Array.isArray(result.answers)
  );
}

// True only when the browser kept it.
export function saveGuestResult(result) {
  return attempt(() => {
    localStorage.setItem(GUEST_PREFIX + result.code, JSON.stringify(result));
    return true;
  }) ?? false;
}

// The answer page, as it opens the result it just kept.
export function rememberJustFinished(key) {
  attempt(() => sessionStorage.setItem(JUST_FINISHED, key));
}

// True once for the result with this receipt number: the mark goes as it is read.
function takeJustFinished(key) {
  const mark = attempt(() => sessionStorage.getItem(JUST_FINISHED));
  if (mark !== key) return false;
  attempt(() => sessionStorage.removeItem(JUST_FINISHED));
  return true;
}

// Implementation decision I4: asked before a guest starts answering. Writes and deletes a check
// entry; any throw (private mode, blocked storage) means the result could not be kept.
export function canKeepGuestResults() {
  return attempt(() => {
    localStorage.setItem(`${GUEST_PREFIX}check`, "1");
    localStorage.removeItem(`${GUEST_PREFIX}check`);
    return true;
  }) ?? false;
}

// Only the result with this receipt number (Codex cross review of #492, Spec 2): the same
// questionnaire done again in another tab since is a newer result, and stays.
export function clearGuestResult(code, key) {
  attempt(() => {
    if (parse(localStorage.getItem(GUEST_PREFIX + code))?.key === key) localStorage.removeItem(GUEST_PREFIX + code);
  });
}

// Every guest result, kept or not: logging out leaves none for the next person on this device.
export function clearAllGuestResults() {
  const keys = attempt(() => Object.keys(localStorage).filter((key) => key.startsWith(GUEST_PREFIX))) ?? [];
  keys.forEach((key) => attempt(() => localStorage.removeItem(key)));
}

// Every guest result kept, by its code; each one that must not stay (expired or broken) is
// deleted on the way, in one pass over the storage.
function keptResults(now) {
  const keys = attempt(() => Object.keys(localStorage).filter((key) => key.startsWith(GUEST_PREFIX))) ?? [];
  const kept = new Map();
  for (const key of keys) {
    const code = key.slice(GUEST_PREFIX.length);
    const result = parse(attempt(() => localStorage.getItem(key)));
    if (isUsable(result, code, now)) kept.set(code, result);
    else attempt(() => localStorage.removeItem(key));
  }
  return kept;
}

// Also deletes every guest result that must not stay: expired or broken.
export function loadGuestResult(code, now = Date.now()) {
  return keptResults(now).get(code) ?? null;
}

// Every guest result kept, the ones that must not stay deleted first.
export function loadGuestResults(now = Date.now()) {
  return [...keptResults(now).values()];
}

const DAY_MS = 24 * 60 * 60 * 1000;
// Whole days before it is deleted, a part of a day counted as one: 7 just finished, 5 two days after.
export const daysLeft = (finishedAt, now) => Math.ceil((finishedAt + MAX_AGE_MS - now) / DAY_MS);

const pad = (number) => String(number).padStart(2, "0");
export const day = (time) => {
  const date = new Date(time);
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`;
};

// Nothing of the result left on the page, so the browser's cache of it shows none either.
function emptyPage(root) {
  root.querySelector("[data-guest-shown]").hidden = true;
  root.querySelector("[data-guest-section]").innerHTML = "";
}

// #498 (the #493 mockup's E1): 清除這次結果 opens its question under it, with focus there and its
// buttons in view; 不要 folds it back to the row, 清除 forgets only this questionnaire's result and
// goes home (navigate replaces this page in the history, so going back skips it). Only a press takes
// the focus: a return opens the row again too (return-folds.js), and leaves the focus alone.
function offerClearing(root, navigate, key) {
  const { code, homeUrl } = root.dataset;
  const row = root.querySelector("[data-guest-clear]");
  const no = row.querySelector("[data-guest-clear-no]");
  row.querySelector("summary").addEventListener("click", () => {
    row.addEventListener("toggle", () => {
      if (!row.open) return;
      row.querySelector("[data-guest-clear-question]").focus();
      no.scrollIntoView({ block: "nearest" });
    }, { once: true });
  });
  no.addEventListener("click", () => {
    row.open = false;
    row.querySelector("summary").focus();
  });
  row.querySelector("[data-guest-clear-yes]").addEventListener("click", () => {
    clearGuestResult(code, key);
    emptyPage(root);
    navigate(homeUrl);
  });
}

// Any of the save card's ways in (註冊保存, 登入保存, LINE, Google) remembers the press.
function rememberSaveCardPress(root, clock) {
  const card = root.querySelector("[data-guest-save-card]");
  if (!card) return;
  card.addEventListener("click", (event) => {
    if (!event.target.closest("a")) return;
    const receipts = loadGuestResults(clock()).map((result) => result.key);
    attempt(() => sessionStorage.setItem(SAVE_INTENT, JSON.stringify(receipts)));
  });
}

// The guest result page (guest_result.html): the kept answers scored again by the server, which
// draws the result page's section; without a result (none, expired, cleared) it goes home.
export async function showGuestResult({
  root,
  now = Date.now(),
  clock = () => Date.now(),
  fetchScore = (...args) => fetch(...args),
  navigate = (url) => window.location.replace(url),
}) {
  const { code, scoreUrl, homeUrl } = root.dataset;
  const result = loadGuestResult(code, now);
  if (result === null) {
    // Back from the browser's cache after it went: nothing of it stays on screen.
    emptyPage(root);
    return navigate(homeUrl);
  }
  const error = root.querySelector("[data-guest-error]");
  // A return to this page waits for the result before it settles on the place (return-place.js).
  root.setAttribute("data-still-drawing", "");
  let response = null;
  try {
    response = await fetchScore(scoreUrl, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-CSRFToken": root.querySelector("[name=csrfmiddlewaretoken]")?.value,
      },
      body: JSON.stringify({
        questionnaire: result.questionnaireId,
        wearing_hearing_aid: result.wearing,
        answers: result.answers,
        just_finished: false,
      }),
    });
  } catch {
    // Network failure: the result stays for another try.
  }
  const body = response ? await response.json().catch(() => ({})) : {};
  if (response?.ok) {
    const section = root.querySelector("[data-guest-section]");
    // Read again as the browser brings the whole page back: its folds stay as they were left (#863).
    const left = [...section.querySelectorAll("details")].map((fold) => fold.open);
    section.innerHTML = body.html;
    section.querySelectorAll("details").forEach((fold, i) => {
      if (i in left) fold.open = left[i];
    });
    offerClearing(root, navigate, result.key);
    rememberSaveCardPress(root, clock);
    const { justFinishedTitle, reopenedTitle } = root.dataset;
    root.querySelector(".bird-title").textContent = takeJustFinished(result.key) ? justFinishedTitle : reopenedTitle;
    root.querySelector("[data-guest-shown]").hidden = false;
    error.textContent = "";
  } else if (response?.status === 400) {
    // Kept answers the server cannot score (changed by hand, or a questionnaire gone).
    clearGuestResult(code, result.key);
    navigate(homeUrl);
  } else {
    error.textContent = response?.status === 429 && body.detail ? body.detail : LOAD_FAILED;
  }
  root.removeAttribute("data-still-drawing");
}

// The save page (guest_save.html, spec #492): every guest result sent to the records API as the
// answer page sends an account's answers, with its own receipt number (a resend makes no second
// record) and the guest mark. One saved leaves this browser; one not saved stays and is named.
// All saved: the page stays and shows its box with 看我的下一步 and 看這次的紀錄 (the feedback
// batch, the owner's F3, in place of going home saying so); none here: home.
//
// receipts: the receipt numbers to save, the ones the person said yes to (Codex cross review of #492,
// Spec 2); a result in their place since, done again in another tab, is not theirs to save.
export async function saveGuestResults({
  root,
  receipts,
  now = Date.now(),
  clock = () => Date.now(),
  fetchSave = (...args) => fetch(...args),
  navigate = (url) => window.location.replace(url),
}) {
  const { submissionsUrl, homeUrl } = root.dataset;
  const results = loadGuestResults(now).filter((result) => receipts.includes(result.key));
  if (results.length === 0) return navigate(homeUrl);
  const saving = root.querySelector("[data-guest-saving]");
  const failedBox = root.querySelector("[data-guest-failed]");
  saving.hidden = false;
  failedBox.hidden = true;
  // Self-review B2: focus goes with what is happening, so a screen reader says it (and is not
  // left on 要 or 再試一次, now hidden).
  saving.focus();
  const failed = [];
  for (const result of results) {
    let response = null;
    try {
      response = await fetchSave(submissionsUrl, {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          "X-CSRFToken": root.querySelector("[name=csrfmiddlewaretoken]")?.value,
          "Idempotency-Key": result.key,
        },
        body: JSON.stringify({
          questionnaire: result.questionnaireId,
          wearing_hearing_aid: result.wearing,
          answers: result.answers,
          from_guest: true,
        }),
      });
    } catch {
      // Network failure: it stays, for 再試一次 with the same receipt number.
    }
    if (response?.ok) clearGuestResult(result.code, result.key);
    else failed.push(result);
  }
  if (failed.length === 0) {
    // The feedback batch (the owner's F3): the page stays and the saving line gives way to the
    // box with what comes next; the bird saying the title above it goes, the box's own bird
    // saying it is saved (#749).
    saving.hidden = true;
    root.querySelector("[data-guest-title]").closest(".bird-dialogue").hidden = true;
    root.querySelector("[data-guest-done]").hidden = false;
    root.querySelector("[data-guest-done-title]").focus();
    return;
  }
  const names = JSON.parse(root.querySelector("#guest-names").textContent);
  root.querySelector("[data-guest-failed-list]").replaceChildren(
    ...failed.map((result) => {
      const line = document.createElement("p");
      line.textContent = `「${names[result.code] ?? result.code}」沒有存成，還留在這支手機上，請再試一次。`;
      return line;
    }),
  );
  saving.hidden = true;
  failedBox.hidden = false;
  root.querySelector("[data-guest-failed-list]").focus();
  root
    .querySelector("[data-guest-retry]")
    .addEventListener(
      "click",
      // Looks again: what is kept may have changed in another tab, or run out of days.
      () => saveGuestResults({ root, receipts: failed.map((result) => result.key), now: clock(), clock, fetchSave, navigate }),
      { once: true },
    );
}

// #497: on every page someone signed in opens (layout.html's guest-ask.js, not on the save page
// itself), guest results kept here take them to the save page's question first.
export function askAboutGuestResults({ askUrl, now = Date.now(), navigate = (url) => window.location.replace(url) }) {
  if (loadGuestResults(now).length > 0) navigate(askUrl);
}

function span(className, text) {
  const element = document.createElement("span");
  element.className = className;
  element.textContent = text;
  return element;
}

// One result as the question shows it (the #493 mockup's F2), in its level's colour: one alone by
// its topic, score and level; two each with its questionnaire's name, score and level on a line.
function askTile(result, alone, names, topics) {
  const tile = document.createElement("div");
  tile.className = `journey-tile result-banner-${result.level.color}`;
  if (alone) {
    const score = span("journey-tile-score", `${result.total} `);
    score.append(Object.assign(document.createElement("small"), { textContent: "分" }));
    tile.append(
      span("journey-tile-label", `${day(result.finishedAt)}・${topics[result.code] ?? result.code}`),
      score,
      span("journey-tile-level", result.level.text),
    );
  } else {
    tile.append(
      span("journey-tile-label", `${day(result.finishedAt)}・${names[result.code] ?? result.code}`),
      span("journey-tile-level", `${result.total} 分・${result.level.text}`),
    );
  }
  return tile;
}

// The save page not come from the save card (#497, #492 acceptance 26, 27): 要，存進這個帳號 saves
// them all as from the card; 不要，清掉這次結果 clears every guest result here, saving none, and
// goes home. None here: home.
export function askToSaveGuestResults({
  root,
  now = Date.now(),
  // 要 reads the time when it is pressed: the question may have been left open past the 7 days.
  clock = () => Date.now(),
  fetchSave = (...args) => fetch(...args),
  navigate = (url) => window.location.replace(url),
}) {
  const results = loadGuestResults(now);
  if (results.length === 0) return navigate(root.dataset.homeUrl);
  const names = JSON.parse(root.querySelector("#guest-names").textContent);
  const topics = JSON.parse(root.querySelector("#guest-topics").textContent);
  const ask = root.querySelector("[data-guest-ask]");
  // From the card without a press remembered in this tab (Codex cross review of #492) the page
  // came ready to save: it asks instead, under the question's own title.
  const title = root.querySelector("[data-guest-title]");
  title.textContent = title.dataset.askTitle;
  root.querySelector("[data-guest-saving]").hidden = true;
  const count = results.length === 1 ? "一份" : ` ${results.length} 份`;
  root.querySelector("[data-guest-ask-lead]").textContent =
    `這支手機裡有${count}還沒保存的結果。如果是幫家人做的，請選「不要」。`;
  root
    .querySelector("[data-guest-ask-list]")
    .replaceChildren(...results.map((result) => askTile(result, results.length === 1, names, topics)));
  root.querySelector("[data-guest-ask-yes]").addEventListener("click", () => {
    ask.hidden = true;
    saveGuestResults({ root, receipts: results.map((result) => result.key), now: clock(), clock, fetchSave, navigate });
  }, { once: true });
  root.querySelector("[data-guest-ask-no]").addEventListener("click", () => {
    for (const result of results) clearGuestResult(result.code, result.key);
    navigate(root.dataset.homeUrl);
  }, { once: true });
  ask.hidden = false;
}

// The save page begins (guest-save-main.js): straight to saving only when it came from the save
// card (no data-asking, the server's reading of ?from=card) and the press was remembered in this
// tab, saving just what it remembered; otherwise it asks. The press is forgotten either way.
export function startSavePage({
  root,
  now = Date.now(),
  clock = () => Date.now(),
  fetchSave = (...args) => fetch(...args),
  navigate = (url) => window.location.replace(url),
}) {
  const remembered = parse(attempt(() => sessionStorage.getItem(SAVE_INTENT)));
  attempt(() => sessionStorage.removeItem(SAVE_INTENT));
  if (!("asking" in root.dataset) && Array.isArray(remembered)) {
    return saveGuestResults({ root, receipts: remembered, now, clock, fetchSave, navigate });
  }
  return askToSaveGuestResults({ root, now, clock, fetchSave, navigate });
}
