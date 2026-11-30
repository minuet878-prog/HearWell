#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
cd ..
echo "==> project dir:" "$(pwd)"

PY=".venv/bin/python"

echo "==> update file from git:"
git pull --ff-only origin main

echo "==> install dependencies:"
"$PY" -m pip install -r requirements.txt

echo "==> check before deploy:"
"$PY" manage.py check --deploy --fail-level WARNING

echo "==> set up node:"
FNM="/home/jason/.local/share/fnm/fnm"
eval "$("$FNM" env --shell bash)"
"$FNM" use --install-if-missing

echo "==> build frontend:"
npm ci --include=dev --prefix frontend
npm run build --prefix frontend

echo "==> collect static files:"
"$PY" manage.py collectstatic --no-input

echo "==> apply migration:"
"$PY" manage.py migrate --plan
"$PY" manage.py migrate

echo "==> create cache table:"
"$PY" manage.py createcachetable

echo "==> load data fixture and seed questionnaires:"
"$PY" manage.py loaddata questions_fixture.json
"$PY" manage.py seed_questionnaires

echo "==> reload service and check if deploy successful:"
sudo systemctl reload hearwell
sleep 5
systemctl status hearwell --no-pager
curl -sS -o /dev/null --fail --retry 10 --retry-delay 1 --retry-connrefused https://tingpal.tw/

if systemctl is-enabled --quiet hearwell-mcp.service; then
    echo "==> restart MCP service:"
    sudo -n systemctl restart hearwell-mcp.service
    curl -sS -o /dev/null --fail --retry 5 --retry-delay 1 --retry-connrefused --max-time 5 \
        -H 'Host: tingpal.tw' \
        -H 'Content-Type: application/json' \
        -H 'Accept: application/json, text/event-stream' \
        -H 'Mcp-Protocol-Version: 2025-11-25' \
        --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
        http://127.0.0.1:8765/mcp
fi

echo "==> deploy done ✅"

