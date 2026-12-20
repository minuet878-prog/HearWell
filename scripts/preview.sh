#!/bin/bash
# Claude Desktop 預覽用（.claude/launch.json）：在 8001 開網站。
# 電腦有裝 dev-prompt 就帶上畫面標註工具，沒裝就照舊只開網站。
cd "$(dirname "$0")/.." || exit 1
port="${PREVIEW_PORT:-8001}" # 測試才會換埠號

# 分支名稱；沒有停在任何分支上時，改印 commit 短碼。
branch_of() {
  git -C "$1" symbolic-ref -q --short HEAD || git -C "$1" rev-parse --short HEAD
}

here=$(git rev-parse --show-toplevel)

# 埠號有人用就不啟動，說清楚是誰；不關掉對方，由本人決定。
pid=$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t | head -n 1)
if [ -n "$pid" ]; then
  folder=$(lsof -a -p "$pid" -d cwd -Fn | sed -n 's/^n//p')
  # 查不到資料夾時不能往下問 git：git -C "" 查的是目前這個資料夾，會報錯人。
  root=""
  [ -n "$folder" ] && root=$(git -C "$folder" rev-parse --show-toplevel 2>/dev/null)
  if [ -z "$root" ]; then
    echo "埠號 $port 已經有別的程式在用：$(ps -o comm= -p "$pid")（PID ${pid}，資料夾 ${folder:-查不到}）。沒有啟動預覽。" >&2
  elif [ "$root" = "$here" ]; then
    echo "這個資料夾的預覽已經開著，直接用 http://127.0.0.1:${port}（PID ${pid}）。沒有另外啟動。" >&2
  else
    echo "埠號 $port 已經被另一個資料夾占用：${root}（分支 $(branch_of "$root")，PID ${pid}）。沒有啟動預覽。" >&2
  fi
  exit 1
fi

echo "預覽的資料夾：${here}（分支 $(branch_of "$here")）"

# worktree 裡沒有 py313/，改用主資料夾的 Python。
python="py313/bin/python"
if [ ! -x "$python" ]; then
  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  python="$main/py313/bin/python"
fi

if command -v dev-prompt >/dev/null; then
  exec dev-prompt --port "$port" --project "$PWD" --exec "exec '$python' manage.py runserver {port}"
fi
exec "$python" manage.py runserver "$port"
