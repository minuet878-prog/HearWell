#!/bin/bash
# Claude Desktop 預覽用（.claude/launch.json）：在 8001 開網站。
# 電腦有裝 dev-prompt 就帶上畫面標註工具，沒裝就照舊只開網站。
cd "$(dirname "$0")/.." || exit 1

# worktree 裡沒有 py313/，改用主資料夾的 Python。
python="py313/bin/python"
if [ ! -x "$python" ]; then
  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  python="$main/py313/bin/python"
fi

if command -v dev-prompt >/dev/null; then
  exec dev-prompt --port 8001 --project "$PWD" --exec "exec '$python' manage.py runserver {port}"
fi
exec "$python" manage.py runserver 8001
