import { useEffect, useRef, useState } from "react";

import AudiogramChart from "./AudiogramChart.jsx";
import AudiogramDemo from "./AudiogramDemo.jsx";
import AudiogramReading, { readingText } from "./AudiogramReading.jsx";
import FoldSummary from "./FoldSummary.jsx";
import { DB_MAX, DB_MIN, SYMBOLS, frequenciesFor, missedAir, place, pointKey } from "./audiogram.js";
import { newReceiptKey } from "./receipt-key.js";

const FAILED = "存檔失敗，請再按一次存檔";
// #330 (spec #326 B1): how long ✓ 已存檔 stays before the saved audiogram opens.
const SENT_FOR = 600;
// DRF nests a list item's errors by index ({points: {0: {...}}}), so collect strings at any depth.
const texts = (value) => (typeof value === "string" ? [value] : Object.values(value ?? {}).flatMap(texts));
const NO_RESPONSE = "nr";
// #199, #200 (spec #183 stories 80-93): one thing per step on one screen; only saving checks.
const STEPS = ["哪一種、哪一天", "標右耳", "標左耳", "確認存檔"];
const STEP_EAR = { 2: "right", 3: "left" };
// Spec #702 (#703 mockup 5A): the owner's words for each source, and what the confirm step calls it.
const SOURCES = [
  ["exam", "聽力檢查（醫院、診所、聽力所）"],
  ["self_test", "自我測試（手機、耳機、App）"],
];
const SOURCE_NAMES = { exam: "聽力檢查", self_test: "自我測試" };
const SOURCE_REQUIRED = "請選擇這是哪一種";
const EAR_STEP = { right: 2, left: 3 };
const EAR_LABEL = { right: "右耳", left: "左耳" };
const CONDUCTION_LABEL = { air: "氣導", bone: "骨導" };
const HOW_TO = [
  "選下面的符號",
  "在圖上按住，上下拖到報告上的位置",
  "放開就標好了；標錯就在那個點上點一下，可以刪除",
];
const FORWARD = { 1: "下一步：標右耳", 2: "右耳標完了，換左耳", 3: "左耳標完了，確認存檔" };
// The 2026-11-14 walkthrough (mockup 12A): the date is typed as a Taiwanese report writes it,
// 民國 year, month and day, and sent in the western calendar.
const ROC_OFFSET = 1911;
const WRONG_DATE = "檢查日期不對，請照報告再填一次";
const dateParts = (iso) => {
  if (!iso) return { year: "", month: "", day: "" };
  const [year, month, day] = iso.split("-").map(Number);
  return { year: String(year - ROC_OFFSET), month: String(month), day: String(day) };
};
// "" when nothing is typed, null when it is not a day on the calendar, else YYYY-MM-DD.
const isoDate = ({ year, month, day }) => {
  if (!year && !month && !day) return "";
  if (![year, month, day].every((part) => /^\d+$/.test(part))) return null;
  const [y, m, d] = [Number(year) + ROC_OFFSET, Number(month), Number(day)];
  const date = new Date(Date.UTC(y, m - 1, d));
  if (date.getUTCFullYear() !== y || date.getUTCMonth() !== m - 1 || date.getUTCDate() !== d) return null;
  return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
};
// Spec #611 N3 (ticket #616): Enter on 年 or 月 (the phone keyboard's 下一個) moves to the next
// box; the Enter that picks a character in 注音 or another input method only picks it.
const nextOnEnter = (e) => {
  if (e.key !== "Enter" || e.nativeEvent.isComposing || e.keyCode === 229) return;
  e.preventDefault();
  e.currentTarget.closest(".date-part").nextElementSibling.querySelector("input").focus();
};

// "氣導 n 個、骨導 n 個" for one ear, with no total: a report rarely tests every frequency.
function earCount(points, ear) {
  const marked = Object.values(points).filter((p) => p.ear === ear);
  const count = (conduction) => marked.filter((p) => p.conduction === conduction).length;
  return `氣導 ${count("air")} 個、骨導 ${count("bone")} 個`;
}
const hasMarks = (points, ear) => Object.values(points).some((p) => p.ear === ear);

function levelOptions(conduction) {
  const values = [];
  for (let db = DB_MIN; db <= DB_MAX[conduction]; db += 5) values.push(db);
  return values;
}

// The keyboard and screen-reader way in (spec 3): one select and one masking box per frequency,
// in sync with the chart.
function ValueTable({ points, symbols, onSet, onMask }) {
  return (
    <details id="audiogram-values" className="audiogram-table result-details mb-4">
      <FoldSummary icon="table" title="用數值輸入（鍵盤或螢幕閱讀器）" />
      {symbols.map((symbol) => (
        <fieldset key={symbol.key} className="result-details-body mt-2">
          <legend className="text-xl/normal font-bold">{symbol.label}</legend>
          <div className="audiogram-table-grid">
            {frequenciesFor(symbol.conduction).map((frequency) => {
              const point = points[pointKey(symbol.ear, symbol.conduction, frequency)];
              const value = point ? (point.no_response ? NO_RESPONSE : String(point.db)) : "";
              const id = `value-${symbol.key}-${frequency}`;
              const name = `${symbol.label} ${frequency} Hz`;
              return (
                <div key={frequency}>
                  <label htmlFor={id} className="visually-hidden">{name}</label>
                  <span aria-hidden="true">{frequency} Hz</span>
                  <select id={id} className="form-select" value={value} onChange={(e) => onSet(symbol, frequency, e.target.value)}>
                    <option value="">未標記</option>
                    {levelOptions(symbol.conduction).map((db) => (
                      <option key={db} value={db}>{`${db} dB`}</option>
                    ))}
                    <option value={NO_RESPONSE}>無反應</option>
                  </select>
                  <label className="form-check">
                    <input
                      type="checkbox"
                      className="form-check-input"
                      aria-label={`${name} 遮蔽`}
                      checked={Boolean(point?.masked)}
                      disabled={!point}
                      onChange={(e) => onMask(symbol, frequency, e.target.checked)}
                    />
                    <span aria-hidden="true">遮蔽</span>
                  </label>
                </div>
              );
            })}
          </div>
        </fieldset>
      ))}
    </details>
  );
}

// With audiogramId it edits a saved audiogram (spec phase5_audiogram_2.md 4.1): it opens with the
// saved points and date, and saving replaces the whole audiogram.
export default function AudiogramApp({
  today,
  csrfToken,
  audiogramId,
  initialPoints = [],
  initialTestedOn = "",
  initialSource = "",
  navigate = (url) => window.location.assign(url),
}) {
  const [step, setStep] = useState(1);
  const [symbolKey, setSymbolKey] = useState("right-air");
  // Stays as set within a step; every step opens with it off (this replaces spec question 18,
  // which kept it on across steps).
  const [masked, setMasked] = useState(false);
  const [points, setPoints] = useState(() =>
    Object.fromEntries(initialPoints.map((p) => [pointKey(p.ear, p.conduction, p.frequency), p])),
  );
  const [last, setLast] = useState(null);
  // #617 (K1): the point under a marking finger, and the words in the status area for a screen
  // reader, which hears a point once, on release or when picked in the table, never during a drag.
  const [dragged, setDragged] = useState(null);
  const [screenReaderText, setScreenReaderText] = useState("");
  const [date, setDate] = useState(() => dateParts(initialTestedOn));
  // Spec #702 acceptance 11, 12: which kind it is, nothing chosen until the user picks (or 修改
  // opens on the saved one).
  const [source, setSource] = useState(initialSource);
  const testedOn = isoDate(date);
  const thisYear = Number(today.slice(0, 4));
  const [errors, setErrors] = useState([]);
  const [dateInvalid, setDateInvalid] = useState(false);
  const [reachedConfirm, setReachedConfirm] = useState(false);
  const [sending, setSending] = useState(false);
  const [saved, setSaved] = useState(false);
  // One receipt number per page, so a retry after a lost response cannot save twice. Editing needs
  // none: putting the same audiogram again changes nothing.
  const key = useRef(newReceiptKey());
  const busy = useRef(false);
  const initialSnapshot = useRef(
    JSON.stringify({
      points: Object.fromEntries(initialPoints.map((p) => [pointKey(p.ear, p.conduction, p.frequency), p])),
      testedOn: isoDate(dateParts(initialTestedOn)),
      source: initialSource,
    }),
  );

  // Guard against accidental navigation or reload while unsaved marks are in progress.
  const hasUnsavedChanges =
    !saved && JSON.stringify({ points, testedOn, source }) !== initialSnapshot.current;
  useEffect(() => {
    if (!hasUnsavedChanges) return;
    const onBeforeUnload = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    const onLeaveClick = (event) => {
      const link = event.target?.closest?.("header a[href], .quiet-links a[href]");
      if (!link) return;
      if (!window.confirm("聽力圖還沒存檔，確定要離開嗎？")) event.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onLeaveClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onLeaveClick, true);
    };
  }, [hasUnsavedChanges]);

  const symbol = SYMBOLS.find((s) => s.key === symbolKey);
  const ear = STEP_EAR[step];
  const earSymbols = SYMBOLS.filter((s) => s.ear === ear);
  // Focus follows the step the user opens (65+ SPA risk), never on first load. Scrolled to as well:
  // an iPhone does not focus a tapped button, so the text may still have focus from the last step,
  // and focusing it again does not scroll.
  const stepText = useRef(null);
  const moved = useRef(false);
  useEffect(() => {
    if (!moved.current) return;
    stepText.current?.focus();
    stepText.current?.scrollIntoView({ block: "start" });
  }, [step]);

  const checkFirstStep = () => {
    const problems = [];
    if (!source) problems.push(SOURCE_REQUIRED);
    let badDate = false;
    if (testedOn === "") {
      problems.push("請填寫檢查日期");
      badDate = true;
    } else if (testedOn === null) {
      problems.push(WRONG_DATE);
      badDate = true;
    } else if (testedOn > today) {
      problems.push("檢查日期不能是未來");
      badDate = true;
    }
    setDateInvalid(badDate);
    setErrors(problems);
    return problems.length === 0;
  };

  const goTo = (next) => {
    if (step === 1 && next > 1 && !checkFirstStep()) return;
    moved.current = true;
    setErrors([]);
    setDateInvalid(false);
    setLast(null);
    setScreenReaderText("");
    if (STEP_EAR[next]) setSymbolKey(`${STEP_EAR[next]}-air`);
    if (next === 4) setReachedConfirm(true);
    setMasked(false);
    setStep(next);
  };

  const clearedText = (target, frequency) => `已清除 ${target.label} ${frequency} Hz`;

  const commit = (target, frequency, level, mark = masked) => {
    const next = place(points, target, frequency, level, mark);
    const changed = pointKey(target.ear, target.conduction, frequency);
    setPoints(next);
    if (next[changed]) setLast(changed);
    else if (last === changed) setLast(null);
    setScreenReaderText(next[changed] ? readingText(next[changed]) : clearedText(target, frequency));
  };

  const setFromTable = (target, frequency, value) => {
    const changed = pointKey(target.ear, target.conduction, frequency);
    if (value === "") {
      const { [changed]: _removed, ...others } = points;
      setPoints(others);
      if (last === changed) setLast(null);
      setScreenReaderText(clearedText(target, frequency));
      return;
    }
    // A select only fires on a new value, so place() never takes this as "same point, delete".
    const level = value === NO_RESPONSE ? { db: DB_MAX[target.conduction], noResponse: true } : { db: Number(value), noResponse: false };
    commit(target, frequency, level, points[changed]?.masked ?? masked);
  };

  const maskFromTable = (target, frequency, checked) => {
    const point = points[pointKey(target.ear, target.conduction, frequency)];
    commit(target, frequency, { db: point.db, noResponse: point.no_response }, checked);
  };

  const clearLast = () => {
    const removed = points[last];
    const { [last]: _removed, ...others } = points;
    setPoints(others);
    setLast(null);
    const target = removed && SYMBOLS.find((s) => s.ear === removed.ear && s.conduction === removed.conduction);
    setScreenReaderText(target ? clearedText(target, removed.frequency) : "");
  };

  async function save() {
    if (busy.current) return;
    const problems = [];
    if (!source) problems.push(SOURCE_REQUIRED);
    if (Object.keys(points).length === 0) problems.push("請至少標記一個點");
    if (testedOn === "") problems.push("請填寫檢查日期");
    else if (testedOn === null) problems.push(WRONG_DATE);
    else if (testedOn > today) problems.push("檢查日期不能是未來");
    setErrors(problems);
    if (problems.length > 0) return;

    busy.current = true;
    setSending(true);
    let response = null;
    const editing = audiogramId != null;
    const headers = { Accept: "application/json", "Content-Type": "application/json", "X-CSRFToken": csrfToken };
    if (!editing) headers["Idempotency-Key"] = key.current;
    try {
      response = await fetch(editing ? `/api/audiograms/${audiogramId}/` : "/api/audiograms/", {
        method: editing ? "PUT" : "POST",
        headers,
        body: JSON.stringify({ tested_on: testedOn, source, points: Object.values(points) }),
      });
    } catch {
      // Network failure: the next attempt sends the same receipt number.
    }
    if (response?.ok) {
      const { id } = await response.json();
      // Still sending as far as the button goes: green for a moment, and not pressed again.
      setSaved(true);
      setTimeout(() => navigate(`/audiograms/${id}`), SENT_FOR);
      return;
    }
    busy.current = false;
    setSending(false);
    if (response?.status === 400) {
      const body = await response.json().catch(() => ({}));
      setErrors(texts(body));
    } else if (response?.status === 403) {
      setErrors(["登入已經過期，請重新登入後再存檔"]);
    } else if (response?.status === 404) {
      setErrors(["這張聽力圖已經不存在，請到聽力圖清單查看"]);
    } else if (response?.status === 409) {
      setErrors(["這張聽力圖已經存過了，請到聽力圖清單查看"]);
    } else {
      setErrors([FAILED]);
    }
  }

  const lastPoint = last && points[last];
  const lastLabel = lastPoint && `${SYMBOLS.find((s) => s.ear === lastPoint.ear && s.conduction === lastPoint.conduction).label} ${lastPoint.frequency} Hz`;

  const howTo = (
    <>
      <p className="font-bold">報告上的 O 是右耳（通常是紅色），X 是左耳（通常是藍色）</p>
      {/* N3 numbered circles joined by a line (#454), as a guide chapter's process. */}
      <ol className="audiogram-howto step-list" role="list">
        {HOW_TO.map((words, i) => (
          <li key={words}>
            <span className="step-list-number">{i + 1}</span>
            <span className="step-list-body">{words}</span>
          </li>
        ))}
      </ol>
      <p className="mb-0">報告上符號下面有箭頭（無反應），就往下拖出圖外。</p>
      {/* #618 (K2): keyed by the ear, so the other ear's step starts it over. */}
      <AudiogramDemo key={ear} ear={ear} />
    </>
  );

  // #619 (R1, the #613 mockup's 6A): a tip, not a check; saving goes ahead with it shown.
  const missed = missedAir(Object.values(points));
  const missedTip = missed.length > 0 && (
    <div className="tip-box audiogram-missed">
      {missed.map(({ ear, frequencies }) => (
        <p key={ear} className="mb-0">{`${EAR_LABEL[ear]}沒有標 ${frequencies.join("、")} Hz。`}</p>
      ))}
      <p>報告上本來就沒有的話，直接存檔就好。</p>
    </div>
  );

  const errorList = errors.length > 0 && (
    <div role="alert" className="alert alert-danger">
      {errors.map((message) => (
        <p key={message} className="mb-0">{message}</p>
      ))}
    </div>
  );

  return (
    <div className="audiogram-app">
      <div className="step-progress">
        <p ref={stepText} tabIndex={-1} className="step-progress-text">
          第 {step} 步／共 {STEPS.length} 步：{STEPS[step - 1]}
        </p>
        <div className="step-progress-bar" aria-hidden="true">
          {STEPS.map((name, i) => (
            <span key={name} className={i < step ? "step-progress-segment is-done" : "step-progress-segment"} />
          ))}
        </div>
      </div>

      {step === 1 && (
        <fieldset className="mb-4">
          <legend className="form-label text-xl/normal font-bold">這是哪一種？</legend>
          <div className="choice-group choice-stack">
            {SOURCES.map(([value, label]) => (
              <label key={value}>
                <input type="radio" name="source" value={value} checked={source === value} onChange={() => setSource(value)} />
                {label}
              </label>
            ))}
          </div>
        </fieldset>
      )}

      {step === 1 && (
        <fieldset className="mb-4">
          <legend className="form-label text-xl/normal font-bold">日期</legend>
          {/* Each word and box its own piece, so at 200% text they wrap rather than run off a phone. */}
          <div className="date-parts">
            <span>民國</span>
            {[
              ["year", "民國年", "年", 3, "tested-on"],
              ["month", "月", "月", 2],
              ["day", "日", "日", 2],
            ].map(([part, name, after, length, id]) => (
              <span key={part} className="date-part">
                <input
                  id={id}
                  aria-label={name}
                  aria-invalid={dateInvalid ? "true" : undefined}
                  className={`form-control form-control-lg date-part-${part}`}
                  inputMode="numeric"
                  // 日 is the last: that step sends nothing, so its key is left to the phone.
                  enterKeyHint={part === "day" ? undefined : "next"}
                  onKeyDown={part === "day" ? undefined : nextOnEnter}
                  maxLength={length}
                  value={date[part]}
                  onChange={(e) => {
                    setDateInvalid(false);
                    setDate({ ...date, [part]: e.target.value.trim() });
                  }}
                />
                <span aria-hidden="true">{after}</span>
              </span>
            ))}
          </div>
          <p className="field-help mt-2 mb-0">照報告上的日期填。報告寫西元的話，{thisYear} 年就是民國 {thisYear - ROC_OFFSET} 年。</p>
        </fieldset>
      )}

      {ear && (
        <>
          <div className="audiogram-panel">
            {/* Editing (pages tidy-up): said on the ear steps, where the saved marks are in sight. */}
            {audiogramId != null && <p className="tip-box">原本標的點已經放在圖上，照報告移動、刪除或補上，再按存檔。</p>}
            {/* #465 (the #464 mockup 5A, 5B): shown on a new audiogram's first ear, folded under
                怎麼標記 on the second ear and while editing, so the chart comes up sooner. */}
            {audiogramId == null && step === 2 ? (
              <section className="audiogram-howto-box mb-4">{howTo}</section>
            ) : (
              <details id="audiogram-howto" className="result-details mb-4">
                <FoldSummary icon="info" title="怎麼標記" />
                <div className="result-details-body">{howTo}</div>
              </details>
            )}
            <div className="audiogram-symbols" role="group" aria-label="要標記的符號">
              {earSymbols.map((s) => (
                <button
                  key={s.key}
                  type="button"
                  className={`btn audiogram-symbol ear-${s.ear}`}
                  aria-pressed={s.key === symbolKey}
                  onClick={() => setSymbolKey(s.key)}
                >
                  {s.label} <span aria-hidden="true">{masked ? s.maskedMark : s.mark}</span>
                </button>
              ))}
            </div>
            {/* #333 (D4): a switch read as 遮蔽; a button, so the space bar toggles it. 開／關 is
                hidden from screen readers, which say the state from aria-checked. */}
            <button
              type="button"
              role="switch"
              className="btn btn-lg w-full mb-2 audiogram-mask-switch"
              aria-checked={masked}
              onClick={() => setMasked(!masked)}
            >
              遮蔽
              {/* One piece, so at large text it wraps under 遮蔽 as a whole. */}
              <span className="audiogram-mask-value" aria-hidden="true">
                <span className="audiogram-mask-track">
                  <span className="audiogram-mask-knob" />
                </span>
                <span className="audiogram-mask-state">{masked ? "開" : "關"}</span>
              </span>
            </button>
            {/* Under the switch, where the eyes are when deciding whether to turn it on. */}
            <div className="tip-box">
              <p className="font-bold mb-1">報告上是這些符號，就打開遮蔽再標：</p>
              <table className="audiogram-mask-table">
                <thead>
                  <tr>
                    <td />
                    <th scope="col">沒遮蔽</th>
                    <th scope="col">有遮蔽</th>
                  </tr>
                </thead>
                <tbody>
                  {earSymbols.map((s) => (
                    <tr key={s.key}>
                      <th scope="row">{CONDUCTION_LABEL[s.conduction]}</th>
                      <td>{s.mark}</td>
                      <td className="audiogram-mask-mark">{s.maskedMark}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p>遮蔽是檢查時在另一耳放雜音，不讓另一耳幫忙聽，結果比較準。</p>
            </div>
          </div>
          {/* #617 (K1): right over the chart, the point being dragged or else this step's last. */}
          <p className="visually-hidden" role="status">{screenReaderText}</p>
          <AudiogramReading point={dragged ?? lastPoint} />
          {/* The dashed frame keeps masking in sight while the eyes are on the chart. */}
          <div className={`audiogram-chart${masked ? " masking" : ""}`}>
            <AudiogramChart points={Object.values(points)} symbol={symbol} masked={masked} onCommit={(f, level) => commit(symbol, f, level)} onPreview={setDragged} />
          </div>
          <p className="audiogram-count font-bold mb-2">
            {EAR_LABEL[ear]}已標：{earCount(points, ear)}
          </p>
          <button type="button" className="btn btn-outline-secondary btn-lg w-full mb-4" disabled={!lastPoint} onClick={clearLast}>
            {lastPoint ? `清除 ${lastLabel}` : "清除剛標的點"}
          </button>
          <ValueTable points={points} symbols={earSymbols} onSet={setFromTable} onMask={maskFromTable} />
        </>
      )}

      {step === 4 && (
        <>
          <div className="audiogram-confirm-meta">
            <p className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-bold">哪一種：{SOURCE_NAMES[source] ?? "未選"}</span>
              <button type="button" className="btn btn-link" onClick={() => goTo(1)}>改哪一種</button>
            </p>
            <p className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-bold">日期：{testedOn ? testedOn.replaceAll("-", "/") : testedOn === null ? "日期不對" : "未填"}</span>
              <button type="button" className="btn btn-link" onClick={() => goTo(1)}>改日期</button>
            </p>
          </div>
          {/* Both ears, read only: nothing to mark with and no reading before saving. */}
          <div className="audiogram-chart">
            <AudiogramChart points={Object.values(points)} />
          </div>
          <div className="audiogram-confirm-ears">
            {["right", "left"].map((side) => (
              <p key={side} className="flex flex-wrap items-center justify-between gap-2">
                <span>{`${EAR_LABEL[side]}：${hasMarks(points, side) ? earCount(points, side) : "還沒有標任何點"}`}</span>
                <button type="button" className="btn btn-link" onClick={() => goTo(EAR_STEP[side])}>{`改${EAR_LABEL[side]}`}</button>
              </p>
            ))}
          </div>
          {missedTip}
          {errorList}
          <button type="button" className={`btn btn-primary btn-lg w-full mb-2${saved ? " is-sent" : ""}`} disabled={sending} onClick={save}>
            {saved ? (
              <>
                <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
                已存檔
              </>
            ) : sending ? (
              <>
                <span className="spinner" aria-hidden="true" />
                存檔中…
              </>
            ) : (
              "存檔"
            )}
          </button>
          {/* Always here, so a screen reader says 已存檔 when it is written in (#330). */}
          <p className="visually-hidden" role="status">{saved ? "已存檔" : ""}</p>
        </>
      )}

      {step === 1 && errorList}
      {step < 4 && (
        <button type="button" className="btn btn-primary btn-lg w-full mb-2" onClick={() => goTo(step + 1)}>
          {FORWARD[step]}
        </button>
      )}
      {step < 4 && reachedConfirm && (
        <button type="button" className="btn btn-outline-primary btn-lg w-full mb-2" onClick={() => goTo(4)}>
          改好了，回確認存檔
        </button>
      )}
      {step > 1 && (
        <button type="button" className="btn btn-outline-primary btn-lg w-full" onClick={() => goTo(step - 1)}>
          上一步
        </button>
      )}
      {/* #465: on the confirm step 存檔 comes first, the folded table after it. */}
      {step === 4 && (
        <div className="mt-4">
          <ValueTable points={points} symbols={SYMBOLS} onSet={setFromTable} onMask={maskFromTable} />
        </div>
      )}
    </div>
  );
}
