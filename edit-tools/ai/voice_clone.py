#!/usr/bin/env python3
"""Voice-clone bridge: XTTS v2 via coqui-tts, runs in edit-tools/.venv-ai.

Usage: voice_clone.py <text> <reference_audio> <output_path> <language>
Prints exactly one JSON line: {"ok": true, ...} or {"ok": false, "error": ...}.
XTTS v2 license is CPML (non-commercial). Urdu is not supported by XTTS v2;
closest supported languages are ar / hi. Model (~1.8GB) downloads on first use.
"""
import json
import os
import sys
import time

os.environ.setdefault("COQUI_TOS_AGREED", "1")


def main() -> None:
    text, reference, output, language = sys.argv[1:5]
    started = time.time()
    from TTS.api import TTS

    model = TTS("tts_models/multilingual/multi-dataset/xtts_v2")
    model.tts_to_file(text=text, speaker_wav=reference,
                      language=language, file_path=output)
    print(json.dumps({"ok": True, "output": output, "language": language,
                      "runtime_s": round(time.time() - started, 1)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # report honestly, never fake output
        print(json.dumps({"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
