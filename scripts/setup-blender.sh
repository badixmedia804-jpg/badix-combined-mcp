#!/usr/bin/env bash
# Install headless Blender for the 25 blender_* tools (user order 2026-12-12).
# Downloads the official Blender 4.2 LTS Linux tarball (~350MB) into
# ~/blender and installs libEGL so Eevee renders work headless.
# Idempotent: safe to re-run. Without libEGL the tools fall back to
# Cycles CPU automatically (slower but works).
set -euo pipefail
BLENDER_VERSION="${BLENDER_VERSION:-4.2.9}"
DEST="$HOME/blender"

if [ -x "$DEST/blender" ]; then
  echo "Blender already installed: $("$DEST/blender" --version | head -1)"
else
  echo "== downloading Blender $BLENDER_VERSION =="
  URL="https://download.blender.org/release/Blender${BLENDER_VERSION%.*}/blender-${BLENDER_VERSION}-linux-x64.tar.xz"
  curl -fL "$URL" -o /tmp/blender.tar.xz
  mkdir -p "$DEST"
  tar -xf /tmp/blender.tar.xz -C "$DEST" --strip-components=1
  rm -f /tmp/blender.tar.xz
  "$DEST/blender" --version | head -1
fi

echo "== libEGL for headless Eevee =="
if ldconfig -p | grep -q "libEGL.so.1"; then
  echo "libEGL present"
else
  sudo apt-get update -y && sudo apt-get install -y libegl1 libgl1-mesa-dri || \
    echo "WARN: libEGL install failed — renders will fall back to Cycles CPU"
fi

echo
echo "Blender ready. The aggregator finds it via BLENDER_BIN or PATH;"
echo "export BLENDER_BIN=$DEST/blender before bash scripts/start.sh"
echo "(start.sh does this automatically when ~/blender/blender exists)."
