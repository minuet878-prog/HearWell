#!/usr/bin/env python3
"""改畫面的分支交驗收前，截基準和分支的全站截圖、逐像素比對，列出哪些畫面變了。

用法（在要比對的資料夾裡跑，用主資料夾的 py313）：
    py313/bin/python scripts/visual_diff.py [基準，預設 HEAD 和 origin/main 的分岔點]

結果在 e2e-artifacts/visual-diff/：base/、branch/ 兩份截圖；branch-diff/ 有 report.md、
gallery.html（前後並排）和每張的差異圖。導覽列、頁首、頁尾（chrome 群組）變了會特別標出：
沒被要求就不該動它們。結束碼：0 沒有差異、1 有差異、2 截圖或比對失敗。

- 兩邊都用這個分支的 e2e/screenshots.py 截，差異只來自網站本身。
- 基準在 .claude/worktrees/ 底下的臨時資料夾截，測試資料庫因此自動用自己的名字
  （config/test_settings.py）。
- 同一台電腦一次只跑一組 e2e，這支也算：兩次截圖各約 70 秒。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path


def run(*args, cwd, env=None, log=None):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
    if log:
        log.write_text(result.stdout + result.stderr, encoding="utf-8")
    return result


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def git(*args, cwd):
    return run("git", *args, cwd=cwd).stdout.strip()


def capture(folder, shots, log):
    """在 folder 建置前端、截全站到 shots；失敗就印出紀錄結尾並結束。"""
    for step in (
        ["npm", "run", "build", "--prefix", "frontend"],
        [sys.executable, "manage.py", "test", "--settings=config.test_settings", "e2e.screenshots"],
    ):
        env = {**os.environ, "SHOTS_DIR": str(shots)}
        if run(*step, cwd=folder, env=env, log=log).returncode != 0:
            tail = "\n".join(log.read_text(encoding="utf-8").splitlines()[-20:])
            fail(f"{folder} 截圖失敗（{' '.join(step[:3])}），完整紀錄在 {log}：\n{tail}")


folder = Path(git("rev-parse", "--show-toplevel", cwd=Path.cwd()))
main_root = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=folder)).parent
if len(sys.argv) > 1:
    base = sys.argv[1]
else:
    run("git", "fetch", "-q", "origin", "main", cwd=folder)
    base = git("merge-base", "HEAD", "origin/main", cwd=folder)

out = folder / "e2e-artifacts" / "visual-diff"
shutil.rmtree(out, ignore_errors=True)
out.mkdir(parents=True)

trial = main_root / ".claude" / "worktrees" / f"vdiff-{folder.name}"
run("git", "worktree", "remove", "--force", str(trial), cwd=folder)
try:
    if run("git", "worktree", "add", "-q", "--detach", str(trial), base, cwd=folder).returncode:
        fail(f"建不出基準 {base} 的臨時資料夾 {trial}")
    (trial / "frontend" / "node_modules").symlink_to(main_root / "frontend" / "node_modules")
    shutil.copy(folder / "e2e" / "screenshots.py", trial / "e2e" / "screenshots.py")
    print(f"截基準 {base[:10]}……")
    capture(trial, out / "base", out / "base.log")
finally:
    run("git", "worktree", "remove", "--force", str(trial), cwd=folder)

print(f"截分支 {folder.name}……")
capture(folder, out / "branch", out / "branch.log")

compare = run(
    sys.executable,
    "e2e/compare_shots.py",
    str(out / "base"),
    str(out / "branch"),
    cwd=folder,
    log=out / "compare.log",
)
report = out / "branch-diff" / "report.md"
if compare.returncode not in (0, 1) or not report.exists():
    fail(f"比對失敗，紀錄在 {out / 'compare.log'}")

# report.md 每一列：| 檔名 | 怎麼不同 |
rows = [line for line in report.read_text().splitlines() if line.startswith("| ")]
changed = [row.split("|")[1].strip() for row in rows]
changed = [name for name in changed if name.endswith(".png")]
chrome = [name for name in changed if "chrome--" in name]
print(f"\n{len(changed)} 張截圖不同；前後對照：{out / 'branch-diff' / 'gallery.html'}")
for name in changed[:40]:
    print(f"  {name}")
if len(changed) > 40:
    print(f"  ……其餘見 {report}")
if compare.returncode and not changed:
    print(f"字型或根字級不同，見 {report}")
if chrome:
    print(f"\n注意：導覽列、頁首或頁尾有 {len(chrome)} 張不同，確認這次真的要改它們。")
sys.exit(1 if changed or compare.returncode else 0)
