#!/usr/bin/env python3
"""開工時回報目前分支落後 origin/main 多少、是不是已經合併過。

多個 session 平行時，代理常接著在已合併或落後很多的分支上改，做完才發現要重來。
"""

import json
import subprocess
import sys

data = json.load(sys.stdin)
cwd = data.get("cwd", ".")


def git(*args, timeout=5):
    return subprocess.run(
        ["git", "-C", cwd, *args], capture_output=True, text=True, timeout=timeout
    )


try:
    fetched = git("fetch", "-q", "origin", "main").returncode == 0
except subprocess.TimeoutExpired:
    fetched = False

branch = git("symbolic-ref", "--short", "HEAD").stdout.strip() or "（detached HEAD）"
behind = git("rev-list", "--count", "HEAD..origin/main").stdout.strip() or "?"
ahead = git("rev-list", "--count", "origin/main..HEAD").stdout.strip() or "?"
dirty = len(git("status", "--porcelain").stdout.splitlines())

lines = [
    f"目前分支：{branch}（資料夾 {cwd}）",
    f"比 origin/main 落後 {behind} 個 commit、多出 {ahead} 個；未 commit 的檔案 {dirty} 個。",
]
if not fetched:
    lines.append("git fetch 失敗或逾時，以上用的是本機上次抓到的 origin/main。")
if branch != "main" and ahead == "0" and behind not in ("0", "?"):
    lines.append(
        "這個分支沒有 origin/main 以外的 commit：內容已合併進 main，或從舊的 main 開出來。"
    )

text = "\n".join(lines)
print(
    json.dumps(
        {
            "systemMessage": text,
            "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text},
        },
        ensure_ascii=False,
    )
)
