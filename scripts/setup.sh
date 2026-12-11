#!/usr/bin/env bash
# badix-combined-mcp setup — run once inside the Codespace (or any Linux box).
# Installs: FreeLLMAPI gateway (cloned alongside), editing-tool Python venv,
# ffmpeg + Urdu/Arabic fonts. Idempotent: safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"

echo "== system packages (ffmpeg, python venv, fonts) =="
if ! command -v ffmpeg >/dev/null 2>&1 || ! fc-list 2>/dev/null | grep -qi nastaliq; then
  sudo apt-get update -y
  sudo apt-get install -y ffmpeg python3-venv fonts-noto-core fonts-noto-nastaliq-urdu || \
  sudo apt-get install -y ffmpeg python3-venv fonts-noto-core
fi
ffmpeg -version | head -1

echo "== FreeLLMAPI gateway =="
if [ ! -d freellmapi/.git ]; then
  git clone https://github.com/badixmedia804-jpg/freellmapi.git freellmapi
else
  git -C freellmapi pull --ff-only || true
fi
(cd freellmapi && npm install --no-audit --no-fund && npm run build -w server && npm run build -w client)

echo "== badix-edit python venv =="
if [ ! -x .venv-edit/bin/python ]; then
  python3 -m venv .venv-edit
fi
.venv-edit/bin/pip install --upgrade pip
.venv-edit/bin/pip install -r edit-tools/requirements.txt
.venv-edit/bin/python -c "import mcp, numpy, cv2, faster_whisper; print('edit deps ok')"

echo
echo "Setup complete. Start everything with:  bash scripts/start.sh"
echo "Then set Codespace port 3001 to Public and point the Claude"
echo "custom connector at https://<codespace>-3001.app.github.dev/mcp"
