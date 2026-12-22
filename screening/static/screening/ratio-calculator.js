// 身障鑑定's dual-ear ratio calculator (the owner's spec, 2026-12-22). The same rules as
// audiogram.assessment_estimate, worked out here: nothing typed is sent or kept. The form comes
// hidden, so without JavaScript only the formula below it shows.
(function () {
  const form = document.querySelector("[data-ratio-calculator]");
  const inputs = [...form.querySelectorAll("input")];
  const error = form.querySelector("[data-ratio-error]");
  const result = form.querySelector("[data-ratio-result]");
  const left = form.querySelector("[data-ratio-left]");
  const spoken = form.querySelector("[data-ratio-spoken]");
  const LEVELS = [
    [901, "達到第 3 級的門檻"],
    [701, "達到第 2 級的門檻"],
    [450, "達到第 1 級（輕度）的門檻"],
    [0, "未達到門檻"],
  ];

  // Whole decibels from -10 to 120, full-width digits read as digits; null for anything else.
  function level(input) {
    const text = input.value
      .trim()
      .replace(/[０-９]/g, (d) => String.fromCharCode(d.charCodeAt(0) - 0xfee0))
      .replace(/^[−－]/, "-");
    const value = Number(text);
    return /^-?[0-9]+$/.test(text) && value >= -10 && value <= 120 ? value : null;
  }

  // One ear's ratio in eighths of a percent, so every step stays a whole number:
  // (sum / 4 - 25) x 1.5 = (sum - 100) x 3 / 8, from 0% to 100%.
  function earRatio(ear) {
    const sum = inputs
      .filter((input) => input.dataset.ear === ear)
      .reduce((total, input) => total + level(input), 0);
    return Math.min(Math.max((sum - 100) * 3, 0), 800);
  }

  // The better ear five times and the worse once, over six, in tenths of a percent, half up.
  function ratioInTenths() {
    const [better, worse] = [earRatio("右耳"), earRatio("左耳")].sort((a, b) => a - b);
    return Math.floor(((better * 5 + worse) * 20 + 48) / 96);
  }

  function line(className, text) {
    const p = document.createElement("p");
    p.className = className;
    p.textContent = text;
    return p;
  }

  // Each number typed: its box fills in, and with all eight the needle swings to the ratio.
  function update() {
    const missing = inputs.filter((input) => level(input) === null).length;
    inputs.forEach((input) => input.classList.toggle("is-filled", level(input) !== null));
    left.textContent = missing ? `還有 ${missing} 格沒填` : "";
    if (missing) {
      result.replaceChildren();
      form.style.setProperty("--ratio", 0);
      return;
    }
    const tenths = ratioInTenths();
    const reached = tenths >= 450 ? "ratio-level is-reached" : "ratio-level";
    result.replaceChildren(
      line("ratio-number", `${(tenths / 10).toFixed(1)}%`),
      line(reached, LEVELS.find(([from]) => tenths >= from)[1]),
    );
    form.style.setProperty("--ratio", tenths / 10);
  }

  function clearError(input) {
    if (input.getAttribute("aria-describedby") === error.id) {
      error.textContent = "";
      error.hidden = true;
      input.removeAttribute("aria-describedby");
    }
    input.removeAttribute("aria-invalid");
  }

  // − and ＋ beside each box, 5 dB a press as an audiogram is drawn; an empty box starts at 40.
  // Out of the Tab order, so typing goes from box to box; the new number is read out.
  function stepButton(input, step) {
    const button = document.createElement("button");
    button.type = "button";
    button.tabIndex = -1;
    button.className = "ratio-step";
    button.textContent = step < 0 ? "−" : "+";
    const name = `${input.dataset.ear} ${input.dataset.frequency} Hz`;
    button.setAttribute("aria-label", `${name} ${step < 0 ? "減" : "加"} 5 dB`);
    button.addEventListener("click", () => {
      const now = level(input);
      input.value = now === null ? 40 : Math.min(Math.max(now + step, -10), 120);
      spoken.textContent = `${name} ${input.value} dB`;
      clearError(input);
      update();
    });
    return button;
  }
  inputs.forEach((input) => {
    input.before(stepButton(input, -5));
    input.after(stepButton(input, 5));
  });

  form.addEventListener("input", (event) => {
    clearError(event.target);
    update();
  });
  // On leaving the box, not while it is being typed: a number it cannot be is pointed at.
  form.addEventListener("change", ({ target }) => {
    if (!target.value.trim() || level(target) !== null) return;
    inputs.forEach((input) => input.removeAttribute("aria-describedby"));
    target.setAttribute("aria-invalid", "true");
    target.setAttribute("aria-describedby", error.id);
    error.textContent = `${target.dataset.ear} ${target.dataset.frequency} Hz 請填 -10～120 的整數。`;
    error.hidden = false;
  });
  form.addEventListener("submit", (event) => event.preventDefault());
  update();
  form.hidden = false;
})();
