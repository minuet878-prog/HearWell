#!/usr/bin/env python3
"""交叉審查：同時叫 Codex 和 Gemini（agy）在背景唯讀審查，各寫一個結果檔。

用法：python3 scripts/cross_review.py <資料夾> <交辦檔> <輸出資料夾> [檔名前綴，預設 review]
結果：<輸出資料夾>/<前綴>-codex.md、<前綴>-gemini.md，執行紀錄在同名 .log。

兩個 CLI 在背景模式各有一個會卡住的地方（2026-12-02 #794 踩過）：
- Codex 會把標準輸入接在交辦後面，標準輸入沒關就一直等，所以接 /dev/null。
- agy 在背景模式不能跳出權限詢問，不在允許清單的讀檔和指令一律被拒，
  所以每次產生一份只准讀檔、只准唯讀指令的設定檔（只在這次有效）。
  清單比對的是整行指令，交辦後面會列出可用的指令、要求一次只跑一個。
"""

import json
import pathlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

# PATH 上沒有 codex 時，用 ChatGPT.app 裡附的那支
CODEX = shutil.which("codex") or "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
HOME = pathlib.Path.home()
# 審查要讀的 code-review 技能放在這些地方
SKILL_DIRS = [
    HOME / ".claude/plugins",
    HOME / ".agents/skills",
    HOME / ".gemini/config/plugins",
    HOME / ".gemini/config/skills",
]
READ_ONLY_COMMANDS = [
    "git diff",
    "git log",
    "git show",
    "git status",
    "git merge-base",
    "git rev-parse",
    "git ls-files",
    "git grep",
    "git blame",
    "ls",
    "cat",
    "head",
    "tail",
    "wc",
    "grep",
    "rg",
]
# 交辦後面加上可用的指令：agy 跑到清單外的指令會被拒，而且常常整次沒有輸出
SHELL_RULES = (
    "\nShell commands available: " + ", ".join(READ_ONLY_COMMANDS) + ". Read files with your file"
    " tools. Run one shell command per tool call, without && or ;.\n"
)

if len(sys.argv) not in (4, 5):
    sys.exit(__doc__)
folder, brief_file, out = (pathlib.Path(arg).resolve() for arg in sys.argv[1:4])
tag = sys.argv[4] if len(sys.argv) == 5 else "review"
brief = brief_file.read_text() + SHELL_RULES
out.mkdir(parents=True, exist_ok=True)

settings = out / f"{tag}-agy-settings.json"
allow = [f"read_file({d})" for d in [folder, out, brief_file.parent, *SKILL_DIRS]]
allow += [f"command({c})" for c in READ_ONLY_COMMANDS]
settings.write_text(json.dumps({"permissions": {"allow": allow}}, indent=1))

# 每位審查者的指令，以及審查結果是不是印在標準輸出（agy 是；Codex 用 -o 寫檔）
reviewers = {
    "codex": (
        [CODEX, "exec", "-s", "read-only", "-C", folder, "-o", out / f"{tag}-codex.md", brief],
        False,
    ),
    "gemini": (
        [
            "agy",
            "--mode",
            "plan",
            "--print-timeout",
            "1800s",
            "--settings",
            settings,
            f"-p={brief}",
        ],
        True,
    ),
}


def review(name):
    command, prints_report = reviewers[name]
    with open(out / f"{tag}-{name}.log", "w") as log:
        report = open(out / f"{tag}-{name}.md", "w") if prints_report else log
        with report:
            return subprocess.run(
                command, cwd=folder, stdin=subprocess.DEVNULL, stdout=report, stderr=log
            ).returncode


def snapshot():
    """工作區和分支、標籤的狀態；審查前後不同，代表有人動了東西。"""
    git = ["git", "-C", folder]
    status = subprocess.run([*git, "status", "--short"], capture_output=True).stdout
    return status + subprocess.run([*git, "for-each-ref"], capture_output=True).stdout


before = snapshot()
with ThreadPoolExecutor() as pool:
    codes = dict(zip(reviewers, pool.map(review, reviewers), strict=True))
changed = snapshot() != before

failed = False
for name, code in codes.items():
    report = out / f"{tag}-{name}.md"
    size = report.stat().st_size if report.exists() else 0
    print(f"{name}: 結束碼 {code}，結果檔 {report}（{size} bytes）")
    if code or not size:
        failed = True
        print(f"  {name} 沒有產出結果，原因看 {out / f'{tag}-{name}.log'}")
if changed:
    print(
        "注意：審查前後工作區或分支不同，審查代理可能改了東西（同時有人在這個資料夾工作也會這樣）。"
    )
sys.exit(1 if changed or failed else 0)
