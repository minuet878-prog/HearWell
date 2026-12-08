#!/usr/bin/env python3
"""推送前檢查 CSS 大小：分支改到前端或模板時，先跑 bundle.test.js 的 CSS 測試，超過就擋下。

Tailwind 依模板裡用到的 class 產生 CSS，所以改模板也會讓 CSS 變大。
在本機先抓到，不用等 CI 跑幾分鐘才知道。
"""

import json
import os
import re
import subprocess
import sys

data = json.load(sys.stdin)
command = data.get("tool_input", {}).get("command", "")
push = re.search(r"\bgit\s+(?:-C\s+(\S+)\s+)?push\b", command)
if not push:
    sys.exit(0)

cwd = data.get("cwd", ".")
cd = re.search(r"\bcd\s+(\S+)\s*&&[^;]*\bgit\b", command)
folder = push.group(1) or (cd.group(1) if cd else None) or cwd
folder = os.path.join(cwd, os.path.expanduser(folder.strip("\"'")))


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


changed = subprocess.run(
    ["git", "-C", folder, "diff", "--name-only", "origin/main...HEAD"],
    capture_output=True,
    text=True,
).stdout.splitlines()
if not any(f.startswith("frontend/") or f.endswith((".html", ".css")) for f in changed):
    sys.exit(0)

frontend = os.path.join(folder, "frontend")
vitest = os.path.join(frontend, "node_modules", ".bin", "vitest")
if not os.path.exists(vitest):
    deny(
        f"推送前要檢查 CSS 大小，但 {frontend} 沒有 node_modules。"
        "worktree 請先用捷徑連到主資料夾的 frontend/node_modules 再推送。"
    )

result = subprocess.run(
    [vitest, "run", "src/bundle.test.js", "-t", "site's CSS"],
    cwd=frontend,
    capture_output=True,
    text=True,
)
if result.returncode != 0:
    tail = "\n".join((result.stdout + result.stderr).splitlines()[-30:])
    deny(f"CSS 大小超過 frontend/src/bundle.test.js 的上限，CI 會失敗，先縮小再推送：\n{tail}")
