// @vitest-environment node
import { brotliCompressSync } from "node:zlib";
import { fileURLToPath } from "node:url";

import { build } from "vite";
import { expect, it } from "vitest";

const LIMIT = 80 * 1024;
// Before the migration every page loaded the framework CSS (22,970 bytes) and the old
// styles.css (5,489 bytes), measured brotli in the same way as below (#124): 28,459 bytes, the
// budget until ADR 0091 (2026-12-01) raised it to 29,000 for the desktop-wide card bands, when
// 29 bytes were left. Spec #812 (the owner, 2026-12-01; ADR 0092) could add up to 1.5 KB for the
// scroll-linked glow, press feedback and entrance motion; it added 536 bytes on top of main
// (28,545 -> 29,081), so the budget is cut to exactly that. Spec #794 (the owner, 2026-12-02)
// added 164 bytes for the red delete row, red-framed delete button and 我的紀錄 管理 layout
// (29,081 -> 29,245), so the budget moves to that exact size. Dropping the reading progress
// line (the owner, 2026-12-02) took it to 29,169, so the budget is cut to exactly that.
// Spec #829 (#831, #832, group headings at var(--text-section-title)) swapped the red-framed
// button and 管理 mode's layout for the 管理紀錄 page's cards, 刪除這筆 strip and centred confirm
// titles, 52 bytes more (29,169 -> 29,221).
// A grey last band joining the footer with a line and the bird in a coin (the owner, 2026-12-07,
// mockup-footer-gap.html B), less the result actions' wide grid, 70 bytes more (29,221 -> 29,291).
// #839's hearing aid drawings, merged beside it, compress with it to 2 bytes more (29,293).
// The glow's fade moved to --glow-fade, off the compositor, where it made scrolling stick on Linux
// (the owner, 2026-12-20; ADR 0092), 24 bytes more (29,293 -> 29,317).
// The owner's canvas layouts and the ratio calculator (2026-12-22), 911 bytes more
// (29,317 -> 30,228). Step 5's list, 我的進度 and 全部步驟 (ADR 0093), 201 bytes more
// (30,228 -> 30,429).
const CSS_BUDGET = 30_429;
// Until #181 every page also loaded Google Fonts' Noto Sans TC stylesheet, 20,405 bytes measured
// the same way; its @font-face rules now ship inside site.css (ADR 0014).
const FONT_CSS_LIMIT = 20_405;
const FONT_FACE = /@font-face\s*\{[^}]*\}/g;

async function buildOutput() {
  const root = fileURLToPath(new URL("..", import.meta.url));
  // Vitest sets NODE_ENV=test, which would bundle React's larger development build.
  const nodeEnv = process.env.NODE_ENV;
  process.env.NODE_ENV = "production";
  const result = await build({ root, logLevel: "silent", build: { write: false } }).finally(() => {
    process.env.NODE_ENV = nodeEnv;
  });
  return [result].flat().flatMap((r) => r.output);
}

async function entryDownload(name) {
  const chunks = (await buildOutput()).filter((o) => o.type === "chunk");
  const byFile = Object.fromEntries(chunks.map((c) => [c.fileName, c]));

  // The entry plus everything it imports statically is what the browser downloads.
  const seen = new Set();
  const visit = (chunk) => {
    if (seen.has(chunk)) return;
    seen.add(chunk);
    chunk.imports.forEach((file) => visit(byFile[file]));
  };
  visit(chunks.find((c) => c.isEntry && c.name === name));

  return {
    modules: [...seen].flatMap((c) => c.moduleIds),
    size: [...seen].reduce((sum, c) => sum + brotliCompressSync(c.code).length, 0),
  };
}

// The audiogram pages and the hearing loss simulator draw their own SVG; none should pull in
// Recharts.
for (const name of ["answer", "audiogram-input", "audiogram-view", "speech-banana", "simulator"]) {
  it(`the ${name} page loads no chart library and stays under 80 KB (brotli)`, async () => {
    const { modules, size } = await entryDownload(name);
    expect(modules.some((id) => id.includes("recharts"))).toBe(false);
    expect(size).toBeLessThanOrEqual(LIMIT);
  }, 60_000);
}

// Every page loads the site's CSS on its first visit: its own rules cost no more than the
// budget above, and the font's rules no more than the Google Fonts stylesheet they replace.
it("the site's CSS is built and costs no more than the CSS it replaced (brotli)", async () => {
  const css = (await buildOutput()).filter((o) => o.fileName.endsWith(".css"));
  expect(css.map((o) => o.fileName)).toContain("site.css");
  const source = css.map((o) => o.source).join("\n");
  const brotli = (text) => brotliCompressSync(text).length;
  expect(brotli(source.replace(FONT_FACE, ""))).toBeLessThanOrEqual(CSS_BUDGET);
  expect(brotli((source.match(FONT_FACE) ?? []).join("\n"))).toBeLessThanOrEqual(FONT_CSS_LIMIT);
}, 60_000);
