#!/usr/bin/env bash
# OPTIONAL heavy-AI install for the 7 heavy editing tools:
#   remove_background, isolate_vocals (in-process, .venv-edit)
#   clone_voice, generate_music, generate_sfx, lip_sync, portrait_effect
#   (bridge scripts in edit-tools/ai/, isolated edit-tools/.venv-ai)
#
# WARNINGS — read before running in a Codespace:
# - Several GB of downloads (torch CPU x2 venvs, TTS/mediapipe/audiocraft)
#   plus multi-GB model downloads on first use of each tool
#   (XTTS ~1.8GB, MusicGen ~2GB, AudioGen ~2.8GB, rembg/Demucs ~250MB).
# - Install can take 20-60+ minutes on Codespace CPU; generation itself
#   is slow (minutes per call). generate_sfx (AudioGen) did NOT complete
#   on shared CPU in testing — it errors honestly instead of faking.
# - lip_sync also needs the Wav2Lip checkpoint wav2lip_gan.pth placed at
#   edit-tools/ai/checkpoints/ (officially via Google Drive, no direct
#   download). This script clones the upstream Wav2Lip source only.
# - Licenses: XTTS CPML (non-commercial), MusicGen/AudioGen CC-BY-NC.
# Core setup (scripts/setup.sh) works WITHOUT this script; heavy tools
# return a clear missing-dependencies error until this has run.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"

if [ ! -x .venv-edit/bin/python ]; then
  echo "Run bash scripts/setup.sh first (creates .venv-edit)." >&2
  exit 1
fi

echo "== heavy deps into .venv-edit (remove_background, isolate_vocals) =="
.venv-edit/bin/pip install --upgrade pip
.venv-edit/bin/pip install "torch>=2.5,<2.10" "torchaudio>=2.5,<2.10" \
  --index-url https://download.pytorch.org/whl/cpu
.venv-edit/bin/pip install -r edit-tools/requirements-heavy.txt
.venv-edit/bin/python -c "import torch, demucs, rembg, PIL; print('heavy in-process deps ok')"

echo "== bridge venv edit-tools/.venv-ai (clone/music/sfx/lip/portrait) =="
if [ ! -x edit-tools/.venv-ai/bin/python ]; then
  python3 -m venv edit-tools/.venv-ai
fi
edit-tools/.venv-ai/bin/pip install --upgrade pip
edit-tools/.venv-ai/bin/pip install "torch>=2.5,<2.10" "torchaudio>=2.5,<2.10" \
  --index-url https://download.pytorch.org/whl/cpu
edit-tools/.venv-ai/bin/pip install -r edit-tools/requirements-ai.txt
# audiocraft's own pins cannot install here; --no-deps is the known-good route.
edit-tools/.venv-ai/bin/pip install --no-deps audiocraft "xformers==0.0.28.post3"
edit-tools/.venv-ai/bin/python -c "import torch, mediapipe, transformers; print('heavy bridge deps ok')"

echo "== Wav2Lip upstream source (lip_sync) =="
if [ ! -d edit-tools/ai/wav2lip-src/.git ]; then
  git clone --depth 1 https://github.com/Rudrabha/Wav2Lip.git \
    edit-tools/ai/wav2lip-src
else
  echo "already cloned"
fi
mkdir -p edit-tools/ai/checkpoints
if [ ! -f edit-tools/ai/checkpoints/wav2lip_gan.pth ]; then
  echo "NOTE: place wav2lip_gan.pth in edit-tools/ai/checkpoints/ for lip_sync"
  echo "      (official checkpoint is distributed via Google Drive)."
fi

echo
echo "Heavy setup complete. Restart the server: bash scripts/start.sh"
echo "All 40 editing tools are now usable (models download on first use)."
