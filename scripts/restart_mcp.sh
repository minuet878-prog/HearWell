#!/usr/bin/env bash
set -euo pipefail

if ! systemctl is-enabled --quiet hearwell-mcp.service; then
    exit 0
fi

echo "==> restart MCP service:"
sudo -n systemctl restart hearwell-mcp.service
curl -sS --fail --retry 5 --retry-delay 1 --retry-connrefused --max-time 5 \
    -H 'Host: tingpal.tw' \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -H 'Mcp-Protocol-Version: 2025-11-25' \
    --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
    http://127.0.0.1:8765/mcp | "$1" -c '
import json, sys

reply = json.load(sys.stdin)
tools = reply.get("result", {}).get("tools")
if "error" in reply or not isinstance(tools, list) or not tools:
    sys.exit("MCP readiness check did not receive a tool list")
'
