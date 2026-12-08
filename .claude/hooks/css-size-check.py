#!/usr/bin/env python3
"""推送和合併 PR 前檢查 CSS 大小，超過 frontend/src/bundle.test.js 的上限就擋下。

測的是「分支併進最新 origin/main 之後」的 CSS：#839、#840 各自都沒超過，
合併在一起才多 2 bytes，讓 main 的 CI 變紅（#841 補救）。只看分支自己會漏掉這種情況。
Tailwind 依模板裡用到的 class 產生 CSS，所以改模板也算在內。
檢查做不完（建不出臨時資料夾、有衝突、找不到 vitest）一律擋下並說明原因。
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

data = json.load(sys.stdin)
command = data.get("tool_input", {}).get("command", "")
push = re.search(r"\bgit((?:\s+-[Cc]\s+\S+)*)\s+push\b", command)
merge = re.search(r"\bgh\s+pr\s+merge\b", command)
if not push and not merge:
    sys.exit(0)

# gh pr merge 帶值的旗標：跳過旗標和它的值，剩下的第一個才是 PR（編號、網址或分支）
GH_VALUE_FLAGS = {"-t", "--subject", "-b", "--body", "-F", "--body-file", "-R", "--repo"}
GH_VALUE_FLAGS |= {"-A", "--author-email", "--match-head-commit"}
# git push 帶值的旗標。第一個位置參數一律是遠端
# （--repo 和位置參數同時出現時，以位置參數為準，見 git help push）
PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def args_after(match):
    """指令的參數，不含導向（2>&1、> 檔案）和背景執行的 &：它們不是 git 或 gh 的參數。"""
    rest = re.split(r"&&|\|\||[;|\n]", command[match.end() :])[0]
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    args, target = [], False
    for token in tokens:
        if target:
            target = False
        elif re.match(r"\d*[<>]", token):
            # 只有符號（> 檔案、2> 檔案）時，下一個字是導向的目標
            target = re.fullmatch(r"\d*(>>?|<)", token) is not None
        elif token != "&":
            args.append(token)
    return args


cwd = data.get("cwd", ".")
git_options = shlex.split(push.group(1)) if push else []
cd = re.search(r"\bcd\s+(\S+)\s*&&", command)
folder = git_options[git_options.index("-C") + 1] if "-C" in git_options else None
folder = folder or (cd.group(1) if cd else None) or cwd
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


def pushed_heads(args):
    """git push 的 refspec 來源；沒寫 refspec 就是 HEAD，「:分支」是刪除，不用檢查。"""
    positional, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-d", "--delete"):
            return []
        elif arg in PUSH_VALUE_FLAGS:
            skip = True
        elif not arg.startswith("-"):
            positional.append(arg)
    refspecs = positional[1:]
    if not refspecs:
        return ["HEAD"]
    return [r.lstrip("+").split(":")[0] or "HEAD" for r in refspecs if not r.startswith(":")]


def merged_pr_head(args):
    selector, repo, skip = None, [], False
    for i, arg in enumerate(args):
        if skip:
            skip = False
        elif arg in GH_VALUE_FLAGS:
            skip = True
            if arg in ("-R", "--repo") and i + 1 < len(args):
                repo = ["--repo", args[i + 1]]
        elif not arg.startswith("-") and selector is None:
            selector = arg
    view = ["gh", "pr", "view", *([selector] if selector else []), *repo, "--json", "number"]
    number = run(*view, "-q", ".number", cwd=folder).stdout.strip()
    if not number or git("fetch", "-q", "origin", f"pull/{number}/head").returncode != 0:
        deny("合併前要檢查 CSS 大小，但找不到這個 PR 的 commit。請在指令裡寫 PR 編號。")
    return git("rev-parse", "FETCH_HEAD").stdout.strip()


def check(head):
    """把 head 併進最新 origin/main 測 CSS；沒改到前端或模板就不測。"""
    changed = git("diff", "--name-only", f"origin/main...{head}")
    if changed.returncode != 0:
        deny(f"推送／合併前要檢查 CSS 大小，但找不到 {head}：{changed.stderr.strip()}")
    files = changed.stdout.splitlines()
    if not any(f.startswith("frontend/") or f.endswith((".html", ".css")) for f in files):
        return
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    node_modules = os.path.join(os.path.dirname(common), "frontend", "node_modules")
    vitest = os.path.join(node_modules, ".bin", "vitest")
    if not os.path.exists(vitest):
        deny(f"推送／合併前要檢查 CSS 大小，但找不到 {vitest}，先跑 npm ci --prefix frontend。")

    trial = os.path.join(tempfile.mkdtemp(), "css-check")
    try:
        added = git("worktree", "add", "-q", "--detach", trial, "origin/main")
        if added.returncode != 0:
            deny(f"建不出檢查 CSS 用的臨時資料夾：{added.stderr.strip()}")
        if run("git", "-C", trial, "merge", "-q", "--no-commit", "--no-ff", head).returncode != 0:
            deny(f"{head} 和最新 origin/main 有衝突，先併進 origin/main 解完衝突，再推送／合併。")
        os.symlink(node_modules, os.path.join(trial, "frontend", "node_modules"))
        result = run(
            vitest, "run", "src/bundle.test.js", "-t", "site's CSS", cwd=f"{trial}/frontend"
        )
    finally:
        git("worktree", "remove", "--force", trial)
        shutil.rmtree(os.path.dirname(trial), ignore_errors=True)

    if result.returncode != 0:
        tail = "\n".join((result.stdout + result.stderr).splitlines()[-30:])
        deny(
            "併進最新 origin/main 後，CSS 超過 frontend/src/bundle.test.js 的上限，"
            f"CI 會失敗，先縮小再推送／合併：\n{tail}"
        )


def main():
    if git("fetch", "-q", "origin", "main").returncode != 0:
        deny("推送／合併前要檢查 CSS 大小，但 git fetch origin main 失敗，請確認網路後再試。")
    heads = pushed_heads(args_after(push)) if push else [merged_pr_head(args_after(merge))]
    for head in heads:
        check(head)


# hook 自己出錯時 Claude Code 會照常執行原指令，所以出錯也要擋下
try:
    main()
except Exception as error:
    deny(f"檢查 CSS 大小時出錯，沒辦法確認：{error!r}")
