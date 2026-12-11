#!/usr/bin/env python3
"""SFX-generation bridge: AudioGen-medium via audiocraft, in .venv-ai.

Usage: audiogen.py <prompt> <output_wav> <duration_s>
Prints exactly one JSON line. Known limitation: AudioGen generation did
not complete on shared CPU in testing (2026-12-10) — if it cannot run,
the exact error is returned and no substitute sound is produced.
"""
import json
import sys
import time


def main() -> None:
    prompt, output, duration = sys.argv[1], sys.argv[2], float(sys.argv[3])
    started = time.time()
    from audiocraft.data.audio import audio_write
    from audiocraft.models import AudioGen

    model = AudioGen.get_pretrained("facebook/audiogen-medium")
    model.set_generation_params(duration=duration)
    wav = model.generate([prompt])
    stem = output.rsplit(".", 1)[0]
    audio_write(stem, wav[0].cpu(), model.sample_rate, strategy="loudness")
    print(json.dumps({"ok": True, "output": stem + ".wav",
                      "sample_rate": model.sample_rate,
                      "runtime_s": round(time.time() - started, 1)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
