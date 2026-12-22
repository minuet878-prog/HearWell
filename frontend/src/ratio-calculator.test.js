import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { beforeEach, describe, expect, it } from "vitest";

// The owner's spec, 2026-12-22: 身障鑑定's dual-ear ratio calculator. A plain static file, run as the
// page does, on the page's own form.
const read = (path) => readFileSync(resolve(process.cwd(), "../screening", path), "utf8");
const FORM = read("templates/screening/guide/assessment.html").match(
  /<form data-ratio-calculator[\s\S]*?<\/form>/,
)[0];
const form = () => document.querySelector("form");
const inputs = () => [...document.querySelectorAll("input")];
const result = () => document.querySelector("[data-ratio-result]").textContent.trim();
const error = () => document.querySelector("[data-ratio-error]").textContent.trim();

const left = () => document.querySelector("[data-ratio-left]").textContent;
const type = (input, value) => {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
};
const leave = (input) => input.dispatchEvent(new Event("change", { bubbles: true }));

// Four levels of the right ear, then of the left: 500, 1000, 2000 and 4000 Hz.
function calculate(right, left) {
  right.forEach((value, row) => (inputs()[row * 2].value = value));
  left.forEach((value, row) => (inputs()[row * 2 + 1].value = value));
  type(inputs()[7], inputs()[7].value);
}
const same = (level) => Array(4).fill(String(level));

beforeEach(() => {
  document.body.innerHTML = FORM;
  window.eval(read("static/screening/ratio-calculator.js"));
});

describe("ratio calculator", () => {
  it("stays hidden without JavaScript and shows with it", () => {
    expect(FORM).toMatch(/^<form data-ratio-calculator hidden/);
    expect(form().hidden).toBe(false);
  });

  it("says the ratio and the level it reaches as the last number goes in, and swings the needle", () => {
    expect(left()).toBe("還有 8 格沒填");
    calculate(["55", "60", "65", "70"], ["60", "65", "70", "80"]);
    expect(result()).toBe("57.8%達到第 1 級（輕度）的門檻");
    expect(left()).toBe("");
    expect(form().style.getPropertyValue("--ratio")).toBe("57.8");
    expect(form().textContent).toContain("這是估算，實際以鑑定醫院的結果為準。");
  });

  it.each([
    [55, 55, "45.0", "達到第 1 級（輕度）的門檻"],
    [90, 48, "45.0", "達到第 1 級（輕度）的門檻"], // the page's other way to level 1
    [54, 55, "43.8", "未達到門檻"], // (43.5 × 5 + 45) ÷ 6 = 43.75, half up
    [72, 71, "69.3", "達到第 1 級（輕度）的門檻"],
    [72, 72, "70.5", "達到第 2 級的門檻"],
    [85, 85, "90.0", "達到第 2 級的門檻"],
    [86, 85, "90.3", "達到第 3 級的門檻"],
    [120, 120, "100.0", "達到第 3 級的門檻"], // over 100% counts as 100%
    [10, 120, "16.7", "未達到門檻"], // under 25 dB counts as 0%, never below
  ])("%i and %i dB make %s%%", (right, left, ratio, level) => {
    calculate(same(right), same(left));
    expect(result()).toContain(`${ratio}%`);
    expect(result()).toContain(level);
  });

  it("reads full-width digits and a minus sign", () => {
    calculate(["５５", " 55 ", "55", "55"], ["-10", "−10", "-10", "-10"]);
    expect(result()).toContain("7.5%");
  });

  it("fills in each box that has a number, and counts the ones left", () => {
    type(inputs()[0], "55");
    expect(inputs().filter((i) => i.classList.contains("is-filled"))).toEqual([inputs()[0]]);
    expect(left()).toBe("還有 7 格沒填");
    expect(result()).toBe("");
  });

  it.each(["125", "-15", "55.5", "五十"])("points at a box with %s once it is left", (value) => {
    calculate(same(55), ["55", "55", "55", value]);
    expect(error()).toBe("");
    leave(inputs()[7]);
    expect(error()).toBe("左耳 4000 Hz 請填 -10～120 的整數。");
    expect(inputs()[7].getAttribute("aria-invalid")).toBe("true");
    expect(inputs()[7].getAttribute("aria-describedby")).toBe("ratio-error");
    expect(result()).toBe("");
    type(inputs()[7], "55");
    expect(error()).toBe("");
    expect(inputs()[7].hasAttribute("aria-invalid")).toBe(false);
    expect(result()).toContain("45.0%");
  });

  it("takes the old answer away and the needle back once a number goes", () => {
    calculate(same(55), same(55));
    type(inputs()[0], "");
    leave(inputs()[0]);
    expect(result()).toBe("");
    expect(error()).toBe("");
    expect(form().style.getPropertyValue("--ratio")).toBe("0");
  });

  it("steps a box by 5 dB with the buttons beside it, from 40 when empty, and says the number", () => {
    const [minus, plus] = ["減", "加"].map((word) =>
      document.querySelector(`[aria-label="右耳 500 Hz ${word} 5 dB"]`),
    );
    expect(minus.nextElementSibling).toBe(inputs()[0]);
    expect(inputs()[0].nextElementSibling).toBe(plus);
    plus.click();
    expect(inputs()[0].value).toBe("40");
    plus.click();
    expect(inputs()[0].value).toBe("45");
    expect(document.querySelector("[data-ratio-spoken]").textContent).toBe("右耳 500 Hz 45 dB");
    expect(left()).toBe("還有 7 格沒填");
    minus.click();
    expect(inputs()[0].value).toBe("40");
  });

  it("stops the buttons at -10 and 120, and works the ratio out again", () => {
    calculate(["-10", "55", "55", "55"], ["120", "55", "55", "55"]);
    const before = result();
    document.querySelector('[aria-label="右耳 500 Hz 減 5 dB"]').click();
    document.querySelector('[aria-label="左耳 500 Hz 加 5 dB"]').click();
    expect([inputs()[0].value, inputs()[1].value]).toEqual(["-10", "120"]);
    expect(result()).toBe(before);
    document.querySelector('[aria-label="右耳 500 Hz 加 5 dB"]').click();
    expect(inputs()[0].value).toBe("-5");
    expect(result()).not.toBe(before);
  });

  it("sends nothing: the send is stopped and no box has a name", () => {
    const send = new Event("submit", { cancelable: true, bubbles: true });
    form().dispatchEvent(send);
    expect(send.defaultPrevented).toBe(true);
    expect(inputs().some((i) => i.name)).toBe(false);
  });
});
