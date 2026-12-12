#!/usr/bin/env bash
# Start FreeLLMAPI gateway (internal :3002) + combined MCP aggregator (:3001).
# The aggregator spawns the badix-edit Python server itself on first use.
# Run in a Codespace terminal; keep it running. Port 3001 must be Public.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"

if [ ! -d freellmapi/server/dist ]; then
  echo "freellmapi not built yet — run: bash scripts/setup.sh" >&2
  exit 1
fi

echo "Starting FreeLLMAPI gateway on :3002 (internal)..."
(cd freellmapi && PORT=3002 nohup npm run start -w server > "$ROOT/freellmapi.log" 2>&1 & echo $! > "$ROOT/.gateway.pid")

# Wait for the gateway to answer (any HTTP status means it is up).
for i in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:3002/ || true)
  [ "$code" != "000" ] && break
  sleep 2
done
echo "Gateway answering (HTTP $code)."

echo "Starting badix-combined-mcp aggregator on :3001 (public port)..."
echo "Claude connector URL: https://<codespace-name>-3001.app.github.dev/mcp"
echo "Auth: FreeLLMAPI unified API key as Bearer token (dashboard -> Keys;"
echo "      also enable MCP there: Keys -> Agent compatibility)."
# Blender tools: use ~/blender if setup-blender.sh installed it there.
if [ -z "${BLENDER_BIN:-}" ] && [ -x "$HOME/blender/blender" ]; then
  export BLENDER_BIN="$HOME/blender/blender"
fi

PORT=3001 FREELLMAPI_MCP_URL=http://127.0.0.1:3002/mcp \
  node aggregator/server.mjs
