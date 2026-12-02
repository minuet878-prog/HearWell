import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AnswerApp from "./AnswerApp.jsx";
import { DRAFT_PREFIX, saveDraft } from "./draft.js";
import { setUpSaveBuzz } from "./save-buzz.js";

const CHOICES = [
  { value: 4, label: "常常" },
  { value: 2, label: "有時" },
  { value: 0, label: "從未" },
];
const QUESTIONS = Array.from({ length: 10 }, (_, i) => ({
  id: 11 + i,
  number: i + 1,
  text: `第${i + 1}題的完整題目文字`,
  choices: CHOICES,
}));
const QUESTIONNAIRE = {
  id: 1, code: "hhie-s", name: "HHIE-S", levels: [], wearing_question: "這次填答時，您有沒有戴助聽器？", questions: QUESTIONS,
};
const USER_ID = 7;
const DRAFT_KEY = `${DRAFT_PREFIX}1`;
const FAILED = "送出失敗，請再按一次送出";
const CHOOSE_FIRST = "請先選一個答案";
const INTRO = "<p>本問卷的目的在幫助您了解自己的聽力。</p><p>請圈選常常、有時或從未。</p>";

// POSTs answer from `posts` in order: {status, body}, or an Error for a network failure.
function mockApi(posts = [{ status: 201, body: { id: 99 } }], questionnaire = QUESTIONNAIRE) {
  const queue = [...posts];
  globalThis.fetch = vi.fn((url, options = {}) => {
    if (!options.method || options.method === "GET") {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(questionnaire) });
    }
    const next = queue.shift();
    if (next instanceof Error) return Promise.reject(next);
    return Promise.resolve({
      ok: next.status < 300,
      status: next.status,
      json: () => Promise.resolve(next.body ?? {}),
    });
  });
}

const postCalls = () => fetch.mock.calls.filter(([, options]) => options?.method === "POST");
const postBody = (index = 0) => JSON.parse(postCalls()[index][1].body);
const postHeaders = (index = 0) => postCalls()[index][1].headers;

let navigate;
let onReady;

async function renderApp(props = {}) {
  render(
    <AnswerApp
      questionnaireId={1} userId={USER_ID} csrfToken="csrf-token" introHtml={INTRO}
      onReady={onReady} navigate={navigate} {...props}
    />,
  );
  await waitFor(() => expect(onReady).toHaveBeenCalled());
}

// The fieldset legend holds the progress and the question text.
const legend = () => screen.getByRole("group").querySelector("legend").textContent;
const radio = (label) => screen.getByRole("radio", { name: label });
const choose = (label) => fireEvent.click(radio(label));
const next = () => fireEvent.click(screen.getByRole("button", { name: "下一題" }));
const submit = () => fireEvent.click(screen.getByRole("button", { name: /送出/ }));

// Hearing aid page, then every question with `label`, ending on the last question.
function answerAll(label = "常常", wearing = "沒戴") {
  choose(wearing);
  next();
  QUESTIONS.forEach((_, i) => {
    choose(label);
    if (i < QUESTIONS.length - 1) next();
  });
}

beforeEach(() => {
  navigate = vi.fn();
  onReady = vi.fn();
  history.replaceState(null, "");
  mockApi();
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("pages", () => {
  it("starts with the hearing aid question and tells the page it is ready", async () => {
    await renderApp();
    expect(fetch).toHaveBeenCalledWith("/api/questionnaires/1/", expect.anything());
    expect(onReady).toHaveBeenCalledTimes(1);
    expect(legend()).toMatch(/這次填答時，您有沒有戴助聽器？/);
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(["沒戴", "有戴"]);
    expect(screen.queryByRole("button", { name: "上一題" })).toBeNull();
  });

  it("asks the wearing question the questionnaire's data gives (#212, THI)", async () => {
    mockApi(undefined, { ...QUESTIONNAIRE, code: "thi", name: "THI", wearing_question: "您現在有沒有配戴助聽器？" });
    await renderApp();
    expect(legend()).toBe("您現在有沒有配戴助聽器？");
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(["沒戴", "有戴"]);
  });

  // #755 (spec #741 acceptance 47): the question and its choices are the API's words, untouched.
  it("then shows one question per page with its full text and choices", async () => {
    await renderApp();
    choose("沒戴");
    next();
    QUESTIONS.forEach((question, i) => {
      const left = i < 9 ? `還有 ${9 - i} 題` : "最後一題";
      expect(legend()).toBe(`第 ${i + 1} 題，共 10 題${left}${question.text}`);
      expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(["常常", "有時", "從未"]);
      choose("有時");
      if (i < QUESTIONS.length - 1) next();
    });
    expect(screen.queryByRole("button", { name: "下一題" })).toBeNull();
    expect(screen.getByRole("button", { name: "送出" }).disabled).toBe(false);
  });

  it("does not show the questions if they cannot be loaded, so the Django form stays", async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) }));
    const { container } = render(
      <AnswerApp questionnaireId={1} userId={USER_ID} csrfToken="t" onReady={onReady} navigate={navigate} />,
    );
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(onReady).not.toHaveBeenCalled();
    expect(container.innerHTML).toBe("");
  });

  it("never shows a score", async () => {
    await renderApp();
    answerAll("常常");
    expect(document.body.textContent).not.toMatch(/分數|總分|分項/);
  });
});

// The page on http at a LAN address, or Safari before iOS 15.4: no crypto.randomUUID. It used to
// throw on the first draw, so the Django form showed every question at once.
describe("without crypto.randomUUID", () => {
  it("still shows one question per page and sends a receipt key", async () => {
    const { getRandomValues } = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: getRandomValues.bind(globalThis.crypto) });
    try {
      await renderApp();
      expect(legend()).toContain("這次填答時，您有沒有戴助聽器？");
      answerAll();
      submit();
      await waitFor(() => expect(postCalls()).toHaveLength(1));
      expect(postHeaders()["Idempotency-Key"]).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("progress (#153)", () => {
  // Segments of the bar above the question (the register steps' bar); answered ones are done.
  const segments = () => [...document.querySelectorAll(".step-progress-bar > .step-progress-segment")];
  const done = () => segments().filter((s) => s.classList.contains("is-done"));
  const progressText = () => document.querySelector(".question-progress").textContent;
  const leftText = () => document.querySelector(".question-left").textContent;

  async function answerUpTo(number) {
    await renderApp();
    choose("沒戴");
    next();
    for (let n = 1; n <= number; n++) {
      choose("有時");
      if (n < number) next();
    }
  }

  // #755 (canvas ProAnswer, spec #741 P10): the count, the questions after this one, then the bar.
  it("on question 3 of 10 shows the count, 7 to go, then 10 segments, 3 answered", async () => {
    await answerUpTo(3);
    expect(progressText()).toBe("第 3 題，共 10 題");
    expect(document.querySelector(".question-progress .question-number").textContent).toBe("3");
    expect(leftText()).toBe("還有 7 題");
    expect(segments()).toHaveLength(10);
    expect(done()).toHaveLength(3);
    const line = document.querySelector(".question-progress-line");
    expect(line.nextElementSibling).toBe(document.querySelector(".step-progress-bar"));
  });

  it("says 還有 9 題 on question 1 and 最後一題 on the last", async () => {
    await answerUpTo(1);
    expect(leftText()).toBe("還有 9 題");
    for (let n = 2; n <= 10; n++) {
      next();
      choose("有時");
    }
    expect(progressText()).toBe("第 10 題，共 10 題");
    expect(leftText()).toBe("最後一題");
    expect(done()).toHaveLength(10);
  });

  it("does not count the hearing aid question", async () => {
    await renderApp();
    expect(document.querySelector(".question-progress")).toBeNull();
    expect(segments()).toHaveLength(0);
    choose("有戴");
    next();
    expect(progressText()).toMatch(/^第 1 題，共 10 題/);
    expect(done()).toHaveLength(0);
  });

  it("only recolours on the next question: the same segments stay, nothing moves (ADR 0006)", async () => {
    await answerUpTo(2);
    const before = segments();
    next();
    choose("有時");
    expect(segments()).toEqual(before);
    segments().forEach((segment, i) => expect(segment).toBe(before[i]));
    expect(done()).toEqual(before.slice(0, 3));
    expect(segments().every((s) => !s.hasAttribute("style"))).toBe(true);
  });

  // #326 C3 (ADR 0028): the fill itself is checked in a browser, e2e ProgressSavedTest.
  it("fills only the segment a choice just answered, and never again after moving (#326 C3)", async () => {
    const filling = () => segments().filter((s) => s.classList.contains("is-filling")).map((s) => segments().indexOf(s));
    await answerUpTo(1);
    expect(filling()).toEqual([0]);
    choose("常常");
    expect(filling()).toEqual([0]);
    next();
    expect(filling()).toEqual([]);
    choose("有時");
    expect(filling()).toEqual([1]);
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(filling()).toEqual([]);
    choose("從未");
    expect(filling()).toEqual([]);
    expect(done()).toHaveLength(2);
  });

  // ADR 0028: besides colour, only the fill of a segment just answered, never with reduced motion.
  it("styles the bar with colour only but for the fill: answered blue, nothing moves", () => {
    const entry = readFileSync(resolve(process.cwd(), "src/site.css"), "utf-8");
    const imported = [...entry.matchAll(/@import\s+"(\.\/styles\/[^"]+)";/g)].map(([, rel]) =>
      readFileSync(resolve(process.cwd(), "src", rel), "utf-8"),
    );
    const css = [entry, ...imported].join("\n").replace(/\/\*[\s\S]*?\*\//g, "");
    const rules = [...css.matchAll(/([^{}]*\.step-progress-(?:bar|segment)[^{}]*)\{([^}]*)\}/g)];
    // #471 took the register page's brand banner, and its white-on-blue bar, away.
    expect(rules.map(([, selector]) => selector.trim())).toEqual([
      ".step-progress-bar",
      ".step-progress-segment",
      ".step-progress-segment.is-done",
      ".step-progress-segment.is-filling",
    ]);
    expect(css).toMatch(/@media \(prefers-reduced-motion: no-preference\) \{\s*\.step-progress-segment\.is-filling \{/);
    expect(rules[2][2]).toMatch(/background-color:\s*var\(--color-primary\)/);
    rules.slice(0, -1).forEach(([, , body]) => expect(body).not.toMatch(/transition|animation|transform/));
    const fill = rules.at(-1)[2];
    expect(fill).toMatch(/animation:\s*progress-fill 0\.35s/);
    expect(fill).not.toMatch(/transition|transform/);
    const keyframes = css.match(/@keyframes progress-fill \{([^{}]*\{[^}]*\})*\s*\}/)[0];
    expect(keyframes).toMatch(/background-size/);
    expect(keyframes).not.toMatch(/transform|translate|width/);
  });
});

describe("questionnaire intro (#153, #463)", () => {
  const introText = () => screen.queryByText("本問卷的目的在幫助您了解自己的聽力。");
  const toggle = () => screen.queryByRole("button", { name: "這份問卷在問什麼？" });
  const follows = (later, earlier) =>
    Boolean(earlier.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING);

  it("folds it on the hearing aid question too, under the button (#462 3A)", async () => {
    await renderApp();
    expect(introText()).toBeNull();
    expect(toggle().getAttribute("aria-expanded")).toBe("false");
    expect(follows(toggle(), screen.getByRole("button", { name: "下一題" }))).toBe(true);
    fireEvent.click(toggle());
    expect(introText()).not.toBeNull();
    expect(screen.getByText("請圈選常常、有時或從未。")).not.toBeNull();
  });

  it("folds it on every question, and 這份問卷在問什麼？ opens and closes it", async () => {
    await renderApp();
    choose("沒戴");
    next();
    expect(introText()).toBeNull();
    expect(toggle().getAttribute("aria-expanded")).toBe("false");
    expect(follows(toggle(), screen.getByRole("button", { name: "下一題" }))).toBe(true);
    fireEvent.click(toggle());
    expect(toggle().getAttribute("aria-expanded")).toBe("true");
    expect(introText()).not.toBeNull();
    expect(document.getElementById(toggle().getAttribute("aria-controls")).contains(introText())).toBe(true);
    fireEvent.click(toggle());
    expect(introText()).toBeNull();
  });

  it("puts it under 送出 on the last question too", async () => {
    await renderApp();
    answerAll();
    expect(follows(toggle(), screen.getByRole("button", { name: /送出/ }))).toBe(true);
  });
});

describe("autosave note (#153)", () => {
  // The owner's 2026-11-27 walkthrough took the note out; drafts still stay in this browser (draft.js).
  const NOTE = "答案會自動存在這支手機，中途離開也沒關係。";

  it("is not on the page on opening it, nor on any question", async () => {
    await renderApp();
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(document.querySelector(".answer-autosave")).toBeNull();
    choose("沒戴");
    next();
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(document.querySelector(".answer-autosave")).toBeNull();
  });
});

describe("saved flash (#326 B4)", () => {
  const SAVED = "✓ 已儲存";
  const flash = () => screen.queryByText(SAVED);

  async function onQuestion1() {
    await renderApp();
    choose("沒戴");
    next();
    // Only the 1.5 s the flash stays is faked; loading the questions used real timers.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  }

  afterEach(() => vi.useRealTimers());

  it("shows ✓ 已儲存 beside the progress for 1.5 s once a choice is kept, not read aloud", async () => {
    await onQuestion1();
    expect(flash()).toBeNull();
    choose("有時");
    expect(flash()).not.toBeNull();
    expect(flash().closest("legend")).not.toBeNull();
    expect(flash().closest('[aria-hidden="true"]')).not.toBeNull();
    expect(document.querySelector(".question-progress").parentElement.contains(flash())).toBe(true);
    act(() => vi.advanceTimersByTime(1400));
    expect(flash()).not.toBeNull();
    act(() => vi.advanceTimersByTime(100));
    expect(flash()).toBeNull();
    // The footer's autosave note (#326 B4) went in the owner's 2026-11-27 walkthrough.
    expect(screen.queryByText("答案會自動存在這支手機，中途離開也沒關係。")).toBeNull();
  });

  it("starts the 1.5 s again on another choice, and goes with the question", async () => {
    await onQuestion1();
    choose("有時");
    act(() => vi.advanceTimersByTime(1000));
    choose("常常");
    act(() => vi.advanceTimersByTime(1000));
    expect(flash()).not.toBeNull();
    next();
    expect(flash()).toBeNull();
    expect(legend()).toMatch(/^第 2 題/);
  });

  it("does not show it when the browser cannot keep the draft", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    await onQuestion1();
    choose("有時");
    expect(flash()).toBeNull();
    expect(radio("有時").checked).toBe(true);
  });
});

describe("catching up an unaided record (#154)", () => {
  const HINT = "請想沒戴助聽器時的情況來回答";
  // answer-main.jsx reads the hint from the Django form on the page.
  const PRESELECTED = { preselectUnaided: true, unaidedHint: HINT };
  const group = () => screen.getByRole("group");

  it("starts on 沒戴 with the hint, read with the question", async () => {
    await renderApp(PRESELECTED);
    expect(radio("沒戴").checked).toBe(true);
    expect(radio("有戴").checked).toBe(false);
    expect(screen.getByRole("button", { name: "下一題" }).disabled).toBe(false);
    expect(group().getAttribute("aria-describedby")).toBe("answer-hearing-aid-hint");
    expect(document.getElementById("answer-hearing-aid-hint").textContent).toBe(HINT);
  });

  it("shows the hint only while 沒戴 is chosen (site owner's choice 1.B)", async () => {
    await renderApp(PRESELECTED);
    choose("有戴");
    expect(screen.queryByText(HINT)).toBeNull();
    expect(group().hasAttribute("aria-describedby")).toBe(false);
    choose("沒戴");
    expect(document.getElementById("answer-hearing-aid-hint").textContent).toBe(HINT);
    expect(group().getAttribute("aria-describedby")).toBe("answer-hearing-aid-hint");
  });

  it("sends 有戴 when the user changes it", async () => {
    await renderApp(PRESELECTED);
    answerAll("常常", "有戴");
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(postBody().wearing_hearing_aid).toBe(true);
  });

  it("chooses nothing and says nothing without it", async () => {
    await renderApp();
    expect(screen.getAllByRole("radio").some((r) => r.checked)).toBe(false);
    expect(group().hasAttribute("aria-describedby")).toBe(false);
    expect(screen.queryByText(HINT)).toBeNull();
  });

  it("is no unfinished answer by itself: opening and leaving asks nothing next time", async () => {
    await renderApp(PRESELECTED);
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  it("gives way to the user's own draft; starting over starts on 沒戴 again", async () => {
    saveDraft({ userId: USER_ID, questionnaireId: 1, key: crypto.randomUUID(), wearing: true, answers: {}, step: 0, savedAt: Date.now() });
    await renderApp(PRESELECTED);
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(radio("有戴").checked).toBe(true);
    cleanup();
    await renderApp(PRESELECTED);
    fireEvent.click(screen.getByRole("button", { name: "重新開始" }));
    expect(radio("沒戴").checked).toBe(true);
  });
});

describe("the page head on the first screen only (readability batch 1)", () => {
  // The owner's A: the page's title, count and guest line above the first screen only; after it,
  // each question has just the progress above it. The app says which, the page does the hiding.
  it("is on the first screen at the hearing aid question, past it from question 1, on it again back there", async () => {
    const onPastFirst = vi.fn();
    await renderApp({ onPastFirst });
    expect(onPastFirst).toHaveBeenLastCalledWith(false);
    choose("沒戴");
    next();
    expect(onPastFirst).toHaveBeenLastCalledWith(true);
    choose("常常");
    next();
    expect(onPastFirst).toHaveBeenLastCalledWith(true);
    // 上一題 goes back through the browser's history, so the step changes a moment later.
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(onPastFirst).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toContain("有沒有戴助聽器"));
    expect(onPastFirst).toHaveBeenLastCalledWith(false);
  });

  it("counts question 1 as the first screen when there is no hearing aid question (IOI-HA)", async () => {
    const onPastFirst = vi.fn();
    await renderApp({ onPastFirst, skipWearing: true });
    expect(legend()).toContain("第 1 題");
    expect(onPastFirst).toHaveBeenLastCalledWith(false);
    choose("常常");
    next();
    expect(onPastFirst).toHaveBeenLastCalledWith(true);
  });

  it("keeps the head while asking whether to carry on, and leaves it once carried on past the start", async () => {
    saveDraft({ userId: USER_ID, questionnaireId: 1, key: crypto.randomUUID(), wearing: false, answers: { 11: 4 }, step: 2, savedAt: Date.now() });
    const onPastFirst = vi.fn();
    await renderApp({ onPastFirst });
    expect(screen.getByRole("button", { name: "接著答" })).toBeTruthy();
    expect(onPastFirst).not.toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(onPastFirst).toHaveBeenLastCalledWith(true);
  });
});

describe("next and previous", () => {
  it("without a choice, 下一題 stays on the question, asks for one and puts focus back on it (#326 C5)", async () => {
    await renderApp();
    const button = screen.getByRole("button", { name: "下一題" });
    expect(button.disabled).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
    button.focus();
    next();
    expect(legend()).toMatch(/有沒有戴助聽器/);
    expect(screen.getByRole("alert").textContent).toBe(CHOOSE_FIRST);
    // Inside the fieldset under the question so focusing <legend> keeps it in view on phones.
    const fieldset = document.querySelector("fieldset");
    expect(fieldset.contains(screen.getByRole("alert"))).toBe(true);
    expect(fieldset.getAttribute("aria-describedby")).toContain(screen.getByRole("alert").id);
    // #462: a warning sign before the words, so the red is not the only sign (#272).
    expect(screen.getByRole("alert").classList.contains("field-error")).toBe(true);
    expect(document.activeElement.tagName).toBe("LEGEND");
    choose("有戴");
    expect(screen.queryByRole("alert")).toBeNull();
    // A real click leaves focus on the button; the page change must move it to the question.
    screen.getByRole("button", { name: "下一題" }).focus();
    next();
    expect(legend()).toMatch(/^第 1 題，共 10 題/);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(document.activeElement.tagName).toBe("LEGEND");
  });

  it("does not carry the hint to another question (#326 C5)", async () => {
    await renderApp();
    choose("沒戴");
    next();
    next();
    expect(screen.getByRole("alert").textContent).toBe(CHOOSE_FIRST);
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toMatch(/有沒有戴助聽器/));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  // #326 C4 (ADR 0028): the fade itself is checked in a browser, e2e ProgressSavedTest.
  it("fades the question text in on another question, with focus on the question", async () => {
    const text = () => screen.getByText(/的完整題目文字$|有沒有戴助聽器？$/, { selector: "legend > span" });
    const fading = () => text().classList.contains("is-fading-in");
    await renderApp();
    expect(fading()).toBe(false);
    choose("沒戴");
    next();
    expect(text().textContent).toBe("第1題的完整題目文字");
    expect(fading()).toBe(true);
    expect(document.activeElement).toBe(screen.getByRole("group").querySelector("legend"));
    const shown = text();
    choose("有時");
    expect(text()).toBe(shown);
    next();
    expect(text()).not.toBe(shown);
    expect(fading()).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(text().textContent).toBe("第1題的完整題目文字"));
    expect(fading()).toBe(true);
    expect(document.activeElement).toBe(screen.getByRole("group").querySelector("legend"));
  });

  it("moves focus to the question after the browser back button too", async () => {
    await renderApp();
    choose("沒戴");
    next();
    screen.getByRole("button", { name: "上一題" }).focus();
    history.back();
    await waitFor(() => expect(legend()).toMatch(/有沒有戴助聽器/));
    expect(document.activeElement.tagName).toBe("LEGEND");
  });

  it("does not move focus on first load, so the title and instructions are read first", async () => {
    await renderApp();
    expect(document.activeElement).toBe(document.body);
  });

  it("上一題 goes back with the answer kept", async () => {
    await renderApp();
    choose("沒戴");
    next();
    choose("從未");
    next();
    choose("常常");
    next();
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toMatch(/^第 2 題/));
    expect(radio("常常").checked).toBe(true);
  });

  it("the browser back button is the previous question", async () => {
    await renderApp();
    choose("沒戴");
    next();
    choose("從未");
    next();
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(radio("從未").checked).toBe(true);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/有沒有戴助聽器/));
    expect(radio("沒戴").checked).toBe(true);
  });

  it("does not add a history entry for the first page, so back from it leaves", async () => {
    const before = history.length;
    await renderApp();
    expect(history.length).toBe(before);
  });
});

// #362's line under the buttons went in the owner's 2026-11-27 walkthrough: pressing still says
// 請先選一個答案 (CHOOSE_FIRST).
describe("what the buttons need (#362)", () => {
  const line = () => screen.queryByText(/先選一個答案，才能按/);

  it("no longer says under the buttons what they need, on any question", async () => {
    await renderApp();
    expect(line()).toBeNull();
    choose("沒戴");
    next();
    QUESTIONS.slice(0, -1).forEach(() => {
      expect(line()).toBeNull();
      choose("常常");
      next();
    });
    expect(line()).toBeNull();
    choose("常常");
    expect(line("送出")).toBeNull();
  });

  it("is not said where an answer is already chosen on arrival", async () => {
    await renderApp({ preselectUnaided: true, unaidedHint: "請想沒戴助聽器時的情況來回答" });
    expect(line("下一題")).toBeNull();
  });
});

describe("direction icons (#326 A6)", () => {
  // The icon each button shows, and whether it comes before or after the words; silent for screen readers.
  const icon = (name) => {
    const button = screen.getByRole("button", { name });
    const svg = button.querySelector("svg");
    expect(svg.getAttribute("aria-hidden")).toBe("true");
    return { first: button.firstElementChild === svg, last: button.lastElementChild === svg, path: svg.innerHTML };
  };

  it("puts a left arrow before 上一題, a right arrow after 下一題 and a tick before 送出, names unchanged", async () => {
    await renderApp();
    choose("沒戴");
    next();
    choose("常常");
    next();
    const back = icon("上一題");
    const forward = icon("下一題");
    expect(back.first).toBe(true);
    expect(forward.last).toBe(true);
    expect(back.path).not.toBe(forward.path);
    for (let i = 2; i < QUESTIONS.length; i++) {
      choose("常常");
      next();
    }
    choose("常常");
    const send = icon("送出");
    expect(send.first).toBe(true);
    expect([back.path, forward.path]).not.toContain(send.path);
  });
});

describe("short buzz (spec #812 F8, #819)", () => {
  it("buzzes for 送出 (IOI-HA's too), not for 下一題 or 上一題", async () => {
    const vibrate = vi.fn(() => true);
    setUpSaveBuzz({ document, navigator: { vibrate } });
    await renderApp({ skipWearing: true });
    choose("常常");
    next();
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(vibrate).not.toHaveBeenCalled();
    for (let i = 0; i < QUESTIONS.length - 1; i++) {
      choose("常常");
      next();
    }
    choose("常常");
    expect(vibrate).not.toHaveBeenCalled();
    submit();
    expect(vibrate).toHaveBeenCalledTimes(1);
    expect(vibrate).toHaveBeenCalledWith(20);
  });
});

describe("submitting", () => {
  it("posts the answers with a receipt number and goes to the result page", async () => {
    await renderApp();
    answerAll("常常", "有戴");
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(postCalls()[0][0]).toBe("/api/submissions/");
    expect(postBody()).toEqual({
      questionnaire: 1,
      wearing_hearing_aid: true,
      answers: QUESTIONS.map((q) => ({ question: q.id, score: 4 })),
    });
    const headers = postHeaders();
    expect(headers["X-CSRFToken"]).toBe("csrf-token");
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("treats 從未 (0) as an answer", async () => {
    await renderApp();
    answerAll("從未");
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(postBody().answers.every((a) => a.score === 0)).toBe(true);
    expect(postBody().wearing_hearing_aid).toBe(false);
  });

  it("sends only once on a double click and shows 送出中…", async () => {
    let release;
    globalThis.fetch = vi.fn((url, options = {}) => {
      if (options.method !== "POST") {
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(QUESTIONNAIRE) });
      }
      return new Promise((resolve) => {
        release = () => resolve({ ok: true, status: 201, json: () => Promise.resolve({ id: 99 }) });
      });
    });
    await renderApp();
    answerAll();
    const button = screen.getByRole("button", { name: "送出" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(postCalls()).toHaveLength(1);
    expect(screen.getByRole("button", { name: "送出中…" }).disabled).toBe(true);
    // C1 on the loading comparison page: a spinner before 送出中…, silent for screen readers.
    expect(button.querySelector(".spinner").getAttribute("aria-hidden")).toBe("true");
    // While sending, answers cannot change, not even after the browser back button.
    expect(screen.getByRole("button", { name: "上一題" }).disabled).toBe(true);
    expect(screen.getAllByRole("radio").every((r) => r.matches(":disabled"))).toBe(true);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 9 題/));
    expect(screen.getAllByRole("radio").every((r) => r.matches(":disabled"))).toBe(true);
    // #326 C5: 下一題 no longer waits for a choice, but still waits for the sending (ADR 0027).
    expect(screen.getByRole("button", { name: "下一題" }).disabled).toBe(true);
    release();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
  });

  // #330 (spec #326 B1, acceptance 5): the moment it is sent, before the result page.
  it("shows ✓ 已送出, says 已送出, and opens the result page 0.6 seconds later", async () => {
    await renderApp();
    answerAll();
    vi.useFakeTimers();
    submit();
    await act(() => vi.advanceTimersByTimeAsync(0));
    const sent = screen.getByRole("button", { name: "已送出" });
    expect(sent.disabled).toBe(true);
    expect(sent.querySelector("svg").getAttribute("aria-hidden")).toBe("true");
    expect(screen.getByText("已送出", { selector: "[role=status]" })).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(599));
    expect(navigate).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(navigate).toHaveBeenCalledWith("/submission/99");
  });

  // #330 (spec #326 B1, acceptance 7): a failure keeps today's messages and is never green.
  it.each([
    ["a network failure", new TypeError("Failed to fetch"), FAILED],
    ["400", { status: 400, body: { answers: ["有題目沒有作答"] } }, "送出的資料有誤：有題目沒有作答"],
    ["500", { status: 500 }, FAILED],
    ["403 (login expired)", { status: 403 }, "登入已經過期，請重新登入"],
    ["409 (already sent)", { status: 409 }, "這份作答之前已經送出過"],
  ])("does not say 已送出 after %s", async (_, reply, message) => {
    mockApi([reply]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText(message);
    expect(screen.queryByText("已送出")).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("after a network failure, sending again reuses the receipt number", async () => {
    mockApi([new TypeError("Failed to fetch"), { status: 201, body: { id: 99 } }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText(FAILED);
    expect(radio("常常").checked).toBe(true);
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(postHeaders(1)["Idempotency-Key"]).toBe(postHeaders(0)["Idempotency-Key"]);
  });

  it("shows the API's Chinese message on 400 and keeps the answers", async () => {
    mockApi([{ status: 400, body: { answers: ["有題目沒有作答"] } }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText(/送出的資料有誤：有題目沒有作答/);
    expect(radio("常常").checked).toBe(true);
    expect(navigate).not.toHaveBeenCalled();
  });

  it("asks to try again on 500", async () => {
    mockApi([{ status: 500 }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText(FAILED);
    expect(radio("常常").checked).toBe(true);
  });

  it("on 403 says the login expired and links to login and back", async () => {
    mockApi([{ status: 403, body: { detail: "Authentication credentials were not provided." } }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText("登入已經過期，請重新登入");
    expect(screen.getByRole("link", { name: "登入" }).getAttribute("href")).toBe("/login?next=%2Fquestionnaire%2F1");
    expect(localStorage.getItem(DRAFT_KEY)).not.toBeNull();
  });

  it("on 409 says it was already sent, links to the records and forgets the answers", async () => {
    mockApi([{ status: 409, body: { detail: "這個收據編號已經用過" } }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText("這份作答之前已經送出過");
    expect(screen.getByRole("link", { name: "到我的紀錄看結果" }).getAttribute("href")).toBe("/my_hearing");
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
    expect(postCalls()).toHaveLength(1);
    // Going back must not save the finished answers (with their used receipt number) again.
    const popped = new Promise((resolve) => window.addEventListener("popstate", resolve, { once: true }));
    history.back();
    await popped;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  it("does not save the answers again after a successful submit, even after going back", async () => {
    await renderApp();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 9 題/));
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  it("discards a draft with an empty answer when no choice offers N/A (#100)", async () => {
    const answers = Object.fromEntries(QUESTIONS.map((q) => [q.id, q.number === 3 ? null : 4]));
    saveDraft({ userId: USER_ID, questionnaireId: 1, key: crypto.randomUUID(), wearing: false, answers, step: 10, savedAt: Date.now() });
    await renderApp();
    expect(screen.queryByRole("button", { name: "接著答" })).toBeNull();
  });

  it("without a choice on the last question, 送出 sends nothing, asks for one and puts focus back on it (#326 C5)", async () => {
    await renderApp();
    choose("沒戴");
    next();
    for (let i = 1; i < QUESTIONS.length; i++) {
      choose("常常");
      next();
    }
    const button = screen.getByRole("button", { name: "送出" });
    expect(button.disabled).toBe(false);
    button.focus();
    submit();
    expect(postCalls()).toHaveLength(0);
    expect(legend()).toMatch(/^第 10 題/);
    expect(screen.getByRole("alert").textContent).toBe(CHOOSE_FIRST);
    expect(document.querySelector("fieldset").contains(screen.getByRole("alert"))).toBe(true);
    expect(document.activeElement.tagName).toBe("LEGEND");
    choose("從未");
    expect(screen.queryByRole("alert")).toBeNull();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
  });

  it("does not send with a missing answer and goes to the first missing question", async () => {
    // Only reachable through a broken saved draft: question 3 has no answer.
    const answers = Object.fromEntries(QUESTIONS.filter((q) => q.number !== 3).map((q) => [q.id, 4]));
    saveDraft({ userId: USER_ID, questionnaireId: 1, key: crypto.randomUUID(), wearing: false, answers, step: 10, savedAt: Date.now() });
    await renderApp();
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    submit();
    await screen.findByText("還有 1 題沒有回答");
    await waitFor(() => expect(legend()).toMatch(/^第 3 題/));
    expect(postCalls()).toHaveLength(0);
  });
});

describe("keeping unfinished answers", () => {
  async function answerUpToQuestion4() {
    await renderApp();
    choose("沒戴");
    next();
    for (const label of ["常常", "有時", "從未"]) {
      choose(label);
      next();
    }
  }

  // Like a real reload: the browser keeps the history entries, including the current one's state.
  async function reload() {
    cleanup();
    await renderApp();
  }

  it("asks to continue after a reload, and continuing restores every answer", async () => {
    await answerUpToQuestion4();
    await reload();
    screen.getByRole("heading", { level: 2, name: "您上次答到第 4 題，要接著答嗎？" });
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(legend()).toMatch(/^第 4 題/);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 3 題/));
    expect(radio("從未").checked).toBe(true);
    for (const [n, label] of [[2, "有時"], [1, "常常"]]) {
      fireEvent.click(screen.getByRole("button", { name: "上一題" }));
      await waitFor(() => expect(legend()).toMatch(new RegExp(`^第 ${n} 題`)));
      expect(radio(label).checked).toBe(true);
    }
    fireEvent.click(screen.getByRole("button", { name: "上一題" }));
    await waitFor(() => expect(radio("沒戴").checked).toBe(true));
  });

  it("starting over clears the answers and uses a new receipt number", async () => {
    await answerUpToQuestion4();
    const oldKey = JSON.parse(localStorage.getItem(DRAFT_KEY)).key;
    await reload();
    fireEvent.click(screen.getByRole("button", { name: "重新開始" }));
    expect(legend()).toMatch(/有沒有戴助聽器/);
    expect(screen.getAllByRole("radio").some((r) => r.checked)).toBe(false);
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(postHeaders()["Idempotency-Key"]).not.toBe(oldKey);
  });

  it("does not ask again after a successful submit", async () => {
    await renderApp();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
    await reload();
    expect(screen.queryByRole("button", { name: "接著答" })).toBeNull();
    expect(legend()).toMatch(/有沒有戴助聽器/);
  });

  it("keeps the receipt number across a reload when the response was lost", async () => {
    mockApi([new TypeError("Failed to fetch"), { status: 200, body: { id: 99 } }]);
    await renderApp();
    answerAll();
    submit();
    await screen.findByText(FAILED);
    await reload();
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(postHeaders(1)["Idempotency-Key"]).toBe(postHeaders(0)["Idempotency-Key"]);
  });

  it("still works when the browser refuses storage", async () => {
    const refuse = () => {
      throw new DOMException("denied", "SecurityError");
    };
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse);
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(refuse);
    await renderApp();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("history after a reload (review F1)", () => {
  // An entry for the questionnaire list, then the answer page's own entry.
  function openFromList() {
    history.replaceState({ page: "list" }, "");
    history.pushState(null, "");
  }

  async function back() {
    const popped = new Promise((resolve) => window.addEventListener("popstate", resolve, { once: true }));
    history.back();
    await popped;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }

  // Presses back until the questionnaire list; returns how many presses it took.
  async function backToList() {
    for (let presses = 1; presses <= 20; presses++) {
      await back();
      if (history.state?.page === "list") return presses;
    }
    return Infinity;
  }

  async function answerUpToQuestion3() {
    await renderApp();
    choose("沒戴");
    next();
    for (const label of ["常常", "有時"]) {
      choose(label);
      next();
    }
  }

  async function reload() {
    cleanup();
    await renderApp();
  }

  it("without a reload, question 3 is four presses from the list", async () => {
    openFromList();
    await answerUpToQuestion3();
    expect(await backToList()).toBe(4);
  });

  it("after a reload and continuing, question 3 is still four presses from the list", async () => {
    openFromList();
    await answerUpToQuestion3();
    await reload();
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(legend()).toMatch(/^第 3 題/);
    await back();
    expect(legend()).toMatch(/^第 2 題/);
    expect(radio("有時").checked).toBe(true);
    expect(await backToList()).toBe(3);
  });

  it("after a reload and starting over, the first page is one press from the list", async () => {
    openFromList();
    await answerUpToQuestion3();
    await reload();
    fireEvent.click(screen.getByRole("button", { name: "重新開始" }));
    await waitFor(() => expect(history.state).toEqual({ answerStep: 0 }));
    expect(legend()).toMatch(/有沒有戴助聽器/);
    expect(await backToList()).toBe(1);
  });

  it("coming back from the result page starts over one press from the list", async () => {
    openFromList();
    await renderApp();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    // The result page is its own entry; back from it reloads the answer page on step 10's entry.
    history.pushState({ page: "result" }, "");
    await back();
    await reload();
    await waitFor(() => expect(history.state).toEqual({ answerStep: 0 }));
    expect(legend()).toMatch(/有沒有戴助聽器/);
    expect(await backToList()).toBe(1);
  });
});


describe("SSQ12-TW", () => {
  const ssq = {
    ...QUESTIONNAIRE, code: "ssq12-tw", name: "SSQ12-TW",
    questions: QUESTIONS.map((q) => ({ ...q,
      choices: [...Array.from({ length: 11 }, (_, value) => ({ value, label: String(value) })), { value: null, label: "不適用" }],
      scale: { min_label: "完全不行", max_label: "輕鬆做到" },
    })),
  };

  it("does not answer by default and preserves explicit N/A and zero in drafts", async () => {
    mockApi(undefined, ssq);
    await renderApp();
    choose("沒戴");
    next();
    expect(screen.getByText("未作答")).toBeTruthy();
    // #326 C5: the 0–10 scale asks for a choice the same way.
    next();
    expect(legend()).toMatch(/^第 1 題/);
    expect(screen.getByRole("alert").textContent).toBe(CHOOSE_FIRST);
    expect(document.activeElement.tagName).toBe("LEGEND");
    fireEvent.pointerUp(screen.getByRole("slider"));
    expect(screen.getByText("5 分")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    next();
    expect(legend()).toMatch(/^第 2 題/);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    choose("不適用");
    next();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    expect(screen.getByText("0 分")).toBeTruthy();
    const saved = JSON.parse(localStorage.getItem(DRAFT_KEY));
    expect(saved.answers[11]).toBe(null);
    expect(saved.answers[12]).toBe(0);
    cleanup();
    await renderApp();
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(screen.getByText("0 分")).toBeTruthy();
  });

  it("keeps N/A in drafts for any questionnaire whose choices offer it (#100)", async () => {
    mockApi(undefined, { ...ssq, code: "another-questionnaire" });
    await renderApp();
    choose("沒戴");
    next();
    choose("不適用");
    next();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
    cleanup();
    await renderApp();
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(screen.getByText("0 分")).toBeTruthy();
  });

  it("increments by one and sends explicit N/A without treating it as missing", async () => {
    mockApi(undefined, ssq);
    await renderApp();
    choose("有戴");
    next();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "6" } });
    fireEvent.click(screen.getByRole("button", { name: "增加 1 分" }));
    expect(screen.getByText("7 分")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "減少 1 分" }));
    expect(screen.getByText("6 分")).toBeTruthy();
    for (let i = 0; i < QUESTIONS.length; i++) {
      choose("不適用");
      if (i < QUESTIONS.length - 1) next();
    }
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(postBody().answers.every((a) => a.score === null)).toBe(true);
  });

  it("lets keyboard confirm 5 on the slider and marks the scale when 不適用 is chosen", async () => {
    mockApi(undefined, ssq);
    await renderApp();
    choose("有戴");
    next();
    const slider = screen.getByRole("slider");
    fireEvent.keyDown(slider, { key: "Enter" });
    expect(screen.getByText("5 分")).toBeTruthy();
    choose("不適用");
    expect(document.querySelector(".ssq-scale").getAttribute("data-na")).toBe("true");
  });

  // The owner's pick A (2026-11-27): 0–10 under the slider, the chosen one marked; the slider
  // already says its value, so the numbers are not read aloud.
  it("shows 0–10 under the slider and marks the chosen score", async () => {
    mockApi(undefined, ssq);
    await renderApp();
    choose("有戴");
    next();
    const ticks = document.querySelector(".ssq-ticks");
    expect(ticks.getAttribute("aria-hidden")).toBe("true");
    expect([...ticks.children].map((t) => t.textContent)).toEqual(["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]);
    expect(ticks.querySelector(".is-chosen")).toBeNull();
    fireEvent.change(screen.getByRole("slider"), { target: { value: "7" } });
    expect(ticks.querySelector(".is-chosen").textContent).toBe("7");
    expect(screen.getByRole("slider", { name: "選擇分數（0–10）" })).toBeTruthy();
    choose("不適用");
    expect(ticks.querySelector(".is-chosen")).toBeNull();
  });
});

describe("always-aided (#170)", () => {
  // Same shape as SADL: 7 labelled choices, with 不適用 only on items 11 and 14.
  const SADL_LABELS = ["一點都沒有", "一點點", "有一些", "中等程度", "相當程度", "非常多", "極度"];
  const sadlChoices = (number) => {
    const choices = SADL_LABELS.map((label, i) => ({ value: i + 1, label }));
    return [11, 14].includes(number) ? [...choices, { value: null, label: "不適用" }] : choices;
  };
  const SADL_QUESTIONS = Array.from({ length: 15 }, (_, i) => {
    const number = i + 1;
    return { id: 200 + i, number, text: `SADL 第${number}題`, choices: sadlChoices(number) };
  });
  const SADL = { id: 2, code: "sadl", name: "SADL", levels: [], questions: SADL_QUESTIONS };

  function answerAllSadl(label = "一點都沒有") {
    SADL_QUESTIONS.forEach((_, i) => {
      choose(label);
      if (i < SADL_QUESTIONS.length - 1) next();
    });
  }

  it("starts directly on question 1, with no wearing step or 上一題 button", async () => {
    mockApi(undefined, SADL);
    await renderApp({ alwaysAided: true });
    expect(screen.queryByText("這次填答時，您有沒有戴助聽器？")).toBeNull();
    expect(legend()).toMatch(/^第 1 題，共 15 題還有 14 題SADL 第1題$/);
    expect(screen.queryByRole("button", { name: "上一題" })).toBeNull();
  });

  it("shows all seven labels on every item, and 不適用 only on items 11 and 14", async () => {
    mockApi(undefined, SADL);
    await renderApp({ alwaysAided: true });
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(SADL_LABELS);
    for (let i = 0; i < 10; i++) {
      choose(SADL_LABELS[0]);
      next();
    }
    expect(legend()).toMatch(/第11題$/);
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual([
      ...SADL_LABELS,
      "不適用",
    ]);
    choose("不適用");
    next();
    expect(legend()).toMatch(/第12題$/);
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(SADL_LABELS);
    choose(SADL_LABELS[0]);
    next();
    expect(legend()).toMatch(/第13題$/);
    choose(SADL_LABELS[0]);
    next();
    expect(legend()).toMatch(/第14題$/);
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual([
      ...SADL_LABELS,
      "不適用",
    ]);
  });

  it("sends wearing_hearing_aid true without ever asking", async () => {
    mockApi(undefined, SADL);
    await renderApp({ alwaysAided: true });
    answerAllSadl();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(postBody().wearing_hearing_aid).toBe(true);
  });

  it("keeps an unfinished answer and continues it from question 1, not a wearing step", async () => {
    mockApi(undefined, SADL);
    await renderApp({ alwaysAided: true });
    choose(SADL_LABELS[0]);
    next();
    choose(SADL_LABELS[1]);
    cleanup();
    await renderApp({ alwaysAided: true });
    screen.getByRole("heading", { name: "您上次答到第 2 題，要接著答嗎？" });
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(legend()).toMatch(/^第 2 題/);
    expect(radio(SADL_LABELS[1]).checked).toBe(true);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(radio(SADL_LABELS[0]).checked).toBe(true);
    expect(screen.queryByRole("button", { name: "上一題" })).toBeNull();
  });
});

describe("IOI-HA (#245)", () => {
  // Same shape as IOI-HA: 7 items, each with its own five labels for 1-5.
  const IOI_QUESTIONS = Array.from({ length: 7 }, (_, i) => ({
    id: 300 + i,
    number: i + 1,
    text: `IOI-HA 第${i + 1}題`,
    choices: [1, 2, 3, 4, 5].map((value) => ({ value, label: `第${i + 1}題選項${value}` })),
  }));
  const IOI_HA = { id: 3, code: "ioi-ha", name: "IOI-HA", levels: [], questions: IOI_QUESTIONS };
  const NORM_ERROR = "常模依據無法確認，請重新開啟問卷。";

  function answerAllIoi() {
    IOI_QUESTIONS.forEach((q, i) => {
      choose(`第${q.number}題選項3`);
      if (i < IOI_QUESTIONS.length - 1) next();
    });
  }

  it("starts on item 1 with no wearing step, showing each item's own labels", async () => {
    mockApi(undefined, IOI_HA);
    await renderApp({ skipWearing: true, normToken: "signed" });
    expect(screen.queryByText("這次填答時，您有沒有戴助聽器？")).toBeNull();
    expect(legend()).toMatch(/^第 1 題，共 7 題還有 6 題IOI-HA 第1題$/);
    expect(screen.queryByRole("button", { name: "上一題" })).toBeNull();
    choose("第1題選項1");
    next();
    expect(screen.getAllByRole("radio").map((r) => r.labels[0].textContent)).toEqual(
      [1, 2, 3, 4, 5].map((value) => `第2題選項${value}`),
    );
  });

  // ADR 0085 (the owner's 2026-11-27 walkthrough): no box of its own over item 1; the fold says it.
  it("says the norm basis only in the fold, on item 1 too", async () => {
    mockApi(undefined, IOI_HA);
    const norm = "<p>本次常模依據：HHIE-S，2026/10/20 未配戴紀錄，20 分。</p>";
    const brief = "<p>本量表適合已配戴助聽器的人。</p>";
    await renderApp({ skipWearing: true, normToken: "signed", introHtml: brief + norm });
    expect(document.querySelector(".answer-norm")).toBeNull();
    expect(screen.queryByText(/本次常模依據/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "這份問卷在問什麼？" }));
    expect(screen.getByText("本量表適合已配戴助聽器的人。")).toBeTruthy();
    expect(screen.getByText(/本次常模依據/).closest("#answer-intro-text")).not.toBeNull();
  });

  it("sends the page's norm token and no wearing answer", async () => {
    mockApi(undefined, IOI_HA);
    await renderApp({ skipWearing: true, normToken: "signed" });
    answerAllIoi();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/submission/99"));
    expect(postBody()).toEqual({
      questionnaire: 1,
      norm_token: "signed",
      answers: IOI_QUESTIONS.map((q) => ({ question: q.id, score: 3 })),
    });
  });

  it("sends no norm token when the page has none", async () => {
    mockApi();
    await renderApp();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(postBody()).not.toHaveProperty("norm_token");
    expect(postBody().wearing_hearing_aid).toBe(false);
  });

  it("says when the norm basis cannot be confirmed", async () => {
    mockApi([{ status: 400, body: { norm_token: [NORM_ERROR] } }], IOI_HA);
    await renderApp({ skipWearing: true, normToken: "stale" });
    answerAllIoi();
    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain(NORM_ERROR));
    expect(navigate).not.toHaveBeenCalled();
  });

  it("keeps an unfinished answer and continues it from item 1, not a wearing step", async () => {
    mockApi(undefined, IOI_HA);
    await renderApp({ skipWearing: true, normToken: "signed" });
    choose("第1題選項2");
    next();
    choose("第2題選項4");
    cleanup();
    await renderApp({ skipWearing: true, normToken: "signed" });
    screen.getByRole("heading", { name: "您上次答到第 2 題，要接著答嗎？" });
    fireEvent.click(screen.getByRole("button", { name: "接著答" }));
    expect(radio("第2題選項4").checked).toBe(true);
    history.back();
    await waitFor(() => expect(legend()).toMatch(/^第 1 題/));
    expect(radio("第1題選項2").checked).toBe(true);
  });
});

// #495 (spec #492): a guest answers HHIE-S or HHIA-S scored without saving; no draft is kept.
describe("guest", () => {
  const LIMIT = "剛才做了很多次，請過一小時再試。您的作答沒有不見。";
  const SCORED = {
    questionnaire: { code: "hhie-s", name: "HHIE-S" },
    wearing_hearing_aid: true,
    scores: { total: 40, emotional: 20, social: 20 },
    level: { code: "severe", text: "顯著影響", color: "severe" },
    html: "<div>結果</div>",
  };
  const renderGuest = () => renderApp({ guest: true, questionnaireCode: "hhie-s", userId: 0 });
  const kept = () => Object.keys(localStorage);

  it("asks the wearing question, keeps no draft and does not say it does", async () => {
    mockApi([{ status: 200, body: SCORED }]);
    await renderGuest();
    expect(legend()).toMatch(/這次填答時，您有沒有戴助聽器？/);
    choose("沒戴");
    next();
    choose("有時");
    expect(kept()).toEqual([]);
    expect(screen.queryByText("✓ 已儲存")).toBeNull();
    expect(screen.queryByText("答案會自動存在這支手機，中途離開也沒關係。")).toBeNull();
    // Coming back asks nothing: there was nothing kept to continue.
    cleanup();
    await renderGuest();
    expect(screen.queryByRole("button", { name: "接著答" })).toBeNull();
  });

  it("sends the answers to the scoring-only endpoint, keeps the guest result and opens its page", async () => {
    mockApi([{ status: 200, body: SCORED }]);
    const finishedAt = Date.parse("2026-11-13T10:00:00+08:00");
    vi.spyOn(Date, "now").mockReturnValue(finishedAt);
    await renderGuest();
    answerAll("常常", "有戴");
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/guest/result/hhie-s"));
    expect(postCalls()).toHaveLength(1);
    expect(postCalls()[0][0]).toBe("/api/guest-scores/");
    const answers = QUESTIONS.map((q) => ({ question: q.id, score: 4 }));
    expect(postBody()).toEqual({ questionnaire: 1, wearing_hearing_aid: true, answers, just_finished: true });
    expect(postHeaders()["X-CSRFToken"]).toBe("csrf-token");
    expect(postHeaders()).not.toHaveProperty("Idempotency-Key");
    expect(kept()).toEqual(["hearwell:guest-result:hhie-s"]);
    expect(JSON.parse(localStorage.getItem("hearwell:guest-result:hhie-s"))).toEqual({
      code: "hhie-s",
      questionnaireId: 1,
      answers,
      wearing: true,
      key: expect.stringMatching(/^[0-9a-f-]{36}$/),
      finishedAt,
      total: 40,
      level: SCORED.level,
    });
    // The owner, 2026-11-21: this tab's one-shot mark that it was just finished, so the result
    // page's bird says 做完了，辛苦了。 this once.
    const { key } = JSON.parse(localStorage.getItem("hearwell:guest-result:hhie-s"));
    expect(sessionStorage.getItem("hearwell:guest-just-finished")).toBe(key);
  });

  it("on 429 says the server's words and keeps the answers on screen", async () => {
    mockApi([{ status: 429, body: { detail: LIMIT } }]);
    await renderGuest();
    answerAll();
    submit();
    expect((await screen.findByRole("alert")).textContent).toBe(LIMIT);
    expect(radio("常常").checked).toBe(true);
    expect(screen.queryByText("已送出")).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
    expect(kept()).toEqual([]);
  });

  it("shows the API's message on 400 as for an account", async () => {
    mockApi([{ status: 400, body: { answers: ["有題目沒有作答"] } }]);
    await renderGuest();
    answerAll();
    submit();
    await screen.findByText("送出的資料有誤：有題目沒有作答");
    expect(navigate).not.toHaveBeenCalled();
  });

  // #492 acceptance 20: an account's draft in this browser is neither read nor cleared.
  it("leaves an account's draft of the same questionnaire alone", async () => {
    const draft = { userId: USER_ID, questionnaireId: 1, key: "k", wearing: false, answers: { 11: 4 }, step: 2, savedAt: Date.now() };
    saveDraft(draft);
    mockApi([{ status: 200, body: SCORED }]);
    await renderGuest();
    expect(screen.queryByRole("button", { name: "接著答" })).toBeNull();
    answerAll();
    submit();
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    expect(JSON.parse(localStorage.getItem(DRAFT_KEY))).toEqual(draft);
  });

  // Implementation decision I4: checked before answering, so nobody answers for nothing.
  it("asks to register, with no question, when the browser cannot keep the result", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("refused", "QuotaExceededError");
    });
    await renderApp({
      guest: true, questionnaireCode: "hhie-s", userId: 0, registerUrl: "/register?next=%2Fquestionnaire%2F1",
    });
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("這個瀏覽器不能暫存結果，請改用一般模式或註冊後作答。");
    expect(screen.getByRole("link", { name: "註冊新帳號" }).getAttribute("href")).toBe("/register?next=%2Fquestionnaire%2F1");
    expect(screen.queryByRole("group")).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.queryByText("這次填答時，您有沒有戴助聽器？")).toBeNull();
  });

  // Self-review B1: the check passed, but keeping the result itself failed (storage full meanwhile).
  it("stays on the answers and asks to register when the result cannot be kept after scoring", async () => {
    mockApi([{ status: 200, body: SCORED }]);
    const setItem = Storage.prototype.setItem;
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (key, value) {
      if (key === "hearwell:guest-result:hhie-s") throw new DOMException("full", "QuotaExceededError");
      return setItem.call(this, key, value);
    });
    await renderApp({
      guest: true, questionnaireCode: "hhie-s", userId: 0, registerUrl: "/register?next=%2Fquestionnaire%2F1",
    });
    answerAll();
    submit();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("這個瀏覽器不能暫存結果，請改用一般模式或註冊後作答。");
    expect(screen.getByRole("link", { name: "註冊新帳號" }).getAttribute("href")).toBe("/register?next=%2Fquestionnaire%2F1");
    expect(radio("常常").checked).toBe(true);
    expect(screen.queryByText("已送出")).toBeNull();
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(navigate).not.toHaveBeenCalled();
  });

  it("starts as usual when the browser can keep the result", async () => {
    await renderGuest();
    expect(legend()).toMatch(/這次填答時，您有沒有戴助聽器？/);
    expect(screen.queryByText(/這個瀏覽器不能暫存結果/)).toBeNull();
    expect(kept()).toEqual([]);
  });

  it("places 請先選一個答案 inside the fieldset and guards accidental 離開 clicks for guests", async () => {
    const leave = document.createElement("a");
    leave.className = "site-leave";
    leave.href = "/questionnaire_list";
    document.body.appendChild(leave);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    try {
      await renderGuest();
      next();
      const alert = screen.getByRole("alert");
      const fieldset = document.querySelector("fieldset");
      expect(fieldset.contains(alert)).toBe(true);
      expect(fieldset.getAttribute("aria-describedby")).toContain(alert.id);

      choose("沒戴");
      const clickEvent = new MouseEvent("click", { bubbles: true, cancelable: true });
      leave.dispatchEvent(clickEvent);
      expect(confirmSpy).toHaveBeenCalledOnce();
      expect(clickEvent.defaultPrevented).toBe(true);
    } finally {
      confirmSpy.mockRestore();
      leave.remove();
    }
  });
});

// Signed in, nothing is checked: an account's answers are saved by the server (I4).
describe("account and storage", () => {
  it("answers as before when the browser cannot keep anything", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("refused", "QuotaExceededError");
    });
    await renderApp();
    expect(legend()).toMatch(/這次填答時，您有沒有戴助聽器？/);
    expect(screen.queryByText(/這個瀏覽器不能暫存結果/)).toBeNull();
  });
});
