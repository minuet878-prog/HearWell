#!/usr/bin/env python3
"""推送和合併 PR 前檢查 CSS 大小，超過 frontend/src/bundle.test.js 的上限就擋下。

測的是「分支併進最新 origin/main 之後」的 CSS：#839、#840 各自都沒超過，
合併在一起才多 2 bytes，讓 main 的 CI 變紅（#841 補救）。只看分支自己會漏掉這種情況。
Tailwind 依模板裡用到的 class 產生 CSS，所以改模板也算在內。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

data = json.load(sys.stdin)
command = data.get("tool_input", {}).get("command", "")
push = re.search(r"\bgit\s+(?:-C\s+(\S+)\s+)?push\b", command)
merge = re.search(r"\bgh\s+pr\s+merge\b(?:\s+(\d+))?", command)
if not push and not merge:
    sys.exit(0)

cwd = data.get("cwd", ".")
cd = re.search(r"\bcd\s+(\S+)\s*&&", command)
folder = (push and push.group(1)) or (cd.group(1) if cd else None) or cwd
folder = os.path.join(cwd, os.path.expanduser(folder.strip("\"'")))


def run(*args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, **kwargs)


def git(*args):
    return run("git", "-C", folder, *args)


def deny(reason):
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    print(json.dumps(output, ensure_ascii=False))
    sys.exit(0)


if git("fetch", "-q", "origin", "main").returncode != 0:
    deny("推送／合併前要檢查 CSS 大小，但 git fetch origin main 失敗，請確認網路後再試。")

if push:
    head = git("rev-parse", "HEAD").stdout.strip()
else:
    number = (
        merge.group(1)
        or run("gh", "pr", "view", "--json", "number", "-q", ".number", cwd=folder).stdout.strip()
    )
    if not number or git("fetch", "-q", "origin", f"pull/{number}/head").returncode != 0:
        deny("合併前要檢查 CSS 大小，但找不到這個 PR 的 commit。請在指令裡寫 PR 編號。")
    head = git("rev-parse", "FETCH_HEAD").stdout.strip()

changed = git("diff", "--name-only", f"origin/main...{head}").stdout.splitlines()
if not any(f.startswith("frontend/") or f.endswith((".html", ".css")) for f in changed):
    sys.exit(0)

common = git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
node_modules = os.path.join(os.path.dirname(common), "frontend", "node_modules")
if not os.path.isdir(node_modules):
    deny(f"推送／合併前要檢查 CSS 大小，但 {node_modules} 不存在，先跑 npm ci --prefix frontend。")

trial = os.path.join(tempfile.mkdtemp(), "css-check")
try:
    git("worktree", "add", "-q", "--detach", trial, "origin/main")
    if run("git", "-C", trial, "merge", "-q", "--no-commit", "--no-ff", head).returncode != 0:
        sys.exit(0)  # 有衝突的話 GitHub 本來就不讓合併，留給衝突處理
    os.symlink(node_modules, os.path.join(trial, "frontend", "node_modules"))
    vitest = os.path.join(node_modules, ".bin", "vitest")
    result = run(vitest, "run", "src/bundle.test.js", "-t", "site's CSS", cwd=f"{trial}/frontend")
finally:
    git("worktree", "remove", "--force", trial)
    shutil.rmtree(os.path.dirname(trial), ignore_errors=True)

if result.returncode != 0:
    tail = "\n".join((result.stdout + result.stderr).splitlines()[-30:])
    deny(
        "併進最新 origin/main 後，CSS 超過 frontend/src/bundle.test.js 的上限，"
        f"CI 會失敗，先縮小再推送／合併：\n{tail}"
    )
