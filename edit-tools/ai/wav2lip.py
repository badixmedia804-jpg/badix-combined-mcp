#!/usr/bin/env python3
"""Lip-sync bridge: Wav2Lip, runs in edit-tools/.venv-ai.

Usage: wav2lip.py <video> <audio> <output> <checkpoint.pth>
Prints exactly one JSON line.

Needs the upstream Wav2Lip model code in ai/wav2lip-src (cloned by
scripts/setup-heavy.sh from github.com/Rudrabha/Wav2Lip — not vendored
in this repo) plus the wav2lip_gan.pth checkpoint (officially distributed
via Google Drive, no direct download). Face detection uses OpenCV Haar
cascades instead of the bundled S3FD detector. If anything is missing,
a clear error is returned; output is never faked.
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "wav2lip-src")
IMG_SIZE = 96
MEL_STEP = 16
FPS = 25


def fail(message):
    print(json.dumps({"ok": False, "error": message}))
    sys.exit(1)


def main() -> None:
    video_path, audio_path, output_path, checkpoint = sys.argv[1:5]
    started = time.time()
    if not os.path.isdir(SRC):
        fail("Wav2Lip source not found at ai/wav2lip-src — run "
             "scripts/setup-heavy.sh (it clones github.com/Rudrabha/Wav2Lip).")
    if not os.path.exists(checkpoint):
        fail(f"Wav2Lip checkpoint not found at {checkpoint}. Place "
             "wav2lip_gan.pth at edit-tools/ai/checkpoints/ or pass "
             "checkpoint_path.")
    sys.path.insert(0, SRC)

    import cv2
    import numpy as np
    import torch

    import librosa
    import librosa.filters

    _orig_mel = librosa.filters.mel

    def _mel_compat(sr=None, n_fft=None, **kwargs):
        # Upstream audio.py calls mel() positionally; modern librosa
        # made those arguments keyword-only.
        return _orig_mel(sr=sr, n_fft=n_fft, **kwargs)

    librosa.filters.mel = _mel_compat

    import audio as wav2lip_audio
    from models import Wav2Lip

    # Decode audio to 16kHz mono wav for mel extraction.
    tmp_wav = output_path + ".16k.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", audio_path,
         "-ac", "1", "-ar", "16000", tmp_wav],
        check=True, timeout=300)
    try:
        wav = wav2lip_audio.load_wav(tmp_wav, 16000)
    finally:
        if os.path.exists(tmp_wav):
            os.unlink(tmp_wav)
    mel = wav2lip_audio.melspectrogram(wav)
    mel_chunks = []
    mel_idx_multiplier = 80.0 / FPS
    i = 0
    while True:
        start = int(i * mel_idx_multiplier)
        if start + MEL_STEP > mel.shape[1]:
            mel_chunks.append(mel[:, mel.shape[1] - MEL_STEP:])
            break
        mel_chunks.append(mel[:, start:start + MEL_STEP])
        i += 1

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        fail(f"cannot open video {video_path}")
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    if not frames:
        fail(f"no frames decoded from {video_path}")
    height, width = frames[0].shape[:2]

    cascade = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    boxes = []
    last_box = None
    for frame in frames:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, 1.1, 4)
        if len(faces):
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            pad = int(0.25 * h)
            last_box = (max(0, x - pad), max(0, y - pad),
                        min(width, x + w + pad), min(height, y + h + pad))
        if last_box is None:
            last_box = (width // 4, height // 4,
                        3 * width // 4, 3 * height // 4)
        boxes.append(last_box)

    device = "cpu"
    model = Wav2Lip()
    state = torch.load(checkpoint, map_location=device)
    model.load_state_dict(
        {k.replace("module.", ""): v
         for k, v in state["state_dict"].items()})
    model = model.to(device).eval()

    tmp_video = output_path + ".silent.mp4"
    writer = cv2.VideoWriter(
        tmp_video, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (width, height))
    batch_imgs, batch_mels, batch_meta = [], [], []

    def flush():
        if not batch_imgs:
            return
        imgs = np.asarray(batch_imgs)
        mels = np.asarray(batch_mels)
        masked = imgs.copy()
        masked[:, IMG_SIZE // 2:] = 0
        combined = np.concatenate((masked, imgs), axis=3) / 255.0
        img_t = torch.FloatTensor(
            np.transpose(combined, (0, 3, 1, 2))).to(device)
        mel_t = torch.FloatTensor(
            np.transpose(mels, (0, 3, 1, 2))
            if mels.ndim == 4 else mels[:, None]).to(device)
        with torch.no_grad():
            pred = model(mel_t, img_t).cpu().numpy()
        pred = np.transpose(pred, (0, 2, 3, 1)) * 255.0
        for p, (frame, box) in zip(pred, batch_meta):
            x1, y1, x2, y2 = box
            face = cv2.resize(p.astype(np.uint8), (x2 - x1, y2 - y1))
            out = frame.copy()
            out[y1:y2, x1:x2] = face
            writer.write(out)
        batch_imgs.clear(); batch_mels.clear(); batch_meta.clear()

    for idx, mel_chunk in enumerate(mel_chunks):
        frame = frames[idx % len(frames)]
        box = boxes[idx % len(boxes)]
        x1, y1, x2, y2 = box
        face = cv2.resize(frame[y1:y2, x1:x2], (IMG_SIZE, IMG_SIZE))
        batch_imgs.append(face)
        batch_mels.append(mel_chunk)
        batch_meta.append((frame, box))
        if len(batch_imgs) >= 32:
            flush()
    flush()
    writer.release()

    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", tmp_video, "-i", audio_path,
         "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-ac", "2", "-ar", "48000", "-shortest", output_path],
        check=True, timeout=1800)
    os.unlink(tmp_video)
    print(json.dumps({"ok": True, "output": output_path,
                      "frames": len(mel_chunks),
                      "runtime_s": round(time.time() - started, 1)}))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        print(json.dumps({"ok": False,
                          "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
