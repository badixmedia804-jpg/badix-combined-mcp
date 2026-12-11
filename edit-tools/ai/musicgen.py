#!/usr/bin/env python3
"""Music-generation bridge: MusicGen-small via transformers, in .venv-ai.

Usage: musicgen.py <prompt> <output_wav> <duration_s>
Prints exactly one JSON line. Model facebook/musicgen-small (CC-BY-NC),
~2GB download on first use; CPU generation takes minutes.
"""
import json
import sys
import time
import wave

import numpy as np


def main() -> None:
    prompt, output, duration = sys.argv[1], sys.argv[2], float(sys.argv[3])
    started = time.time()
    from transformers import AutoProcessor, MusicgenForConditionalGeneration

    processor = AutoProcessor.from_pretrained("facebook/musicgen-small")
    model = MusicgenForConditionalGeneration.from_pretrained(
        "facebook/musicgen-small")
    inputs = processor(text=[prompt], padding=True, return_tensors="pt")
    # MusicGen emits 50 audio tokens per second.
    tokens = max(50, int(duration * 50))
    audio = model.generate(**inputs, max_new_tokens=tokens)
    sample_rate = model.config.audio_encoder.sampling_rate
    samples = np.clip(audio[0, 0].cpu().numpy(), -1, 1)
    with wave.open(output, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes((samples * 32767).astype(np.int16).tobytes())
    print(json.dumps({"ok": True, "output": output,
                      "sample_rate": sample_rate,
                      "samples": int(len(samples)),
                      "runtime_s": round(time.time() - started, 1)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
