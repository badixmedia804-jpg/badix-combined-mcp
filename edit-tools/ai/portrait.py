#!/usr/bin/env python3
"""Portrait-effect bridge: MediaPipe selfie segmentation, in .venv-ai.

Usage: portrait.py <width> <height> <effect> <blur>
Reads raw RGB24 frames on stdin, writes processed RGB24 frames on stdout
(same size). effect: blur-bg | replace-bg | beauty.
"""
import sys

import cv2
import numpy as np


def main() -> None:
    width, height = int(sys.argv[1]), int(sys.argv[2])
    effect, blur = sys.argv[3], float(sys.argv[4])
    import mediapipe as mp

    segmenter = mp.solutions.selfie_segmentation.SelfieSegmentation(
        model_selection=1)
    frame_bytes = width * height * 3
    kernel = max(3, int(blur) | 1)  # odd kernel size
    while True:
        raw = sys.stdin.buffer.read(frame_bytes)
        if len(raw) < frame_bytes:
            break
        frame = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
        result = segmenter.process(frame)
        mask = result.segmentation_mask
        person = (mask > 0.5).astype(np.float32)[..., None]
        if effect == "blur-bg":
            background = cv2.GaussianBlur(frame, (kernel, kernel), 0)
            out = frame * person + background * (1 - person)
        elif effect == "replace-bg":
            background = np.full_like(frame, (255, 0, 255))
            out = frame * person + background * (1 - person)
        elif effect == "beauty":
            smoothed = cv2.bilateralFilter(frame, 9, 75, 75)
            out = smoothed * person + frame * (1 - person)
        else:
            raise ValueError(f"unknown portrait effect: {effect}")
        sys.stdout.buffer.write(
            np.clip(out, 0, 255).astype(np.uint8).tobytes())
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
