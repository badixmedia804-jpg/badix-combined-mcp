#!/usr/bin/env python3
"""badix-edit-mcp — Phase 1 core video editing tools (ffmpeg-based MCP server).

Design rules (from the Majlis 86 frozen-video failure):
- EVERY encode uses identical parameters: libx264, yuv420p, AAC stereo.
- NO stream-copy concatenation of mismatched files — joins always re-encode.
- Every render returns REAL ffprobe values + frame evidence + a motion check.
  A tool never claims success the file does not prove.
"""
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("badix-edit")

VCODEC = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
ACODEC = ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000"]


def _run(cmd, timeout=3600):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd[:4])}... :: {p.stderr[-800:]}")
    return p


def _probe(path):
    p = _run(["ffprobe", "-v", "quiet", "-print_format", "json",
              "-show_format", "-show_streams", path], timeout=120)
    info = json.loads(p.stdout)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    num, den = (v.get("avg_frame_rate", "0/1").split("/") + ["1"])[:2]
    fps = round(float(num) / float(den), 3) if float(den or 0) else 0
    return {
        "path": path,
        "duration_s": round(float(info["format"].get("duration", 0)), 3),
        "size_bytes": int(info["format"].get("size", 0)),
        "video": {"codec": v.get("codec_name"), "width": v.get("width"),
                  "height": v.get("height"), "fps": fps, "pix_fmt": v.get("pix_fmt")},
        "audio": {"codec": a.get("codec_name"), "channels": a.get("channels")},
    }


def _seek_args(t):
    """Accurate seek: input-seek to 2s before target, then output-seek the
    rest. Pure input-seek returned the WRONG frame on some files (zoompan
    output with muxed audio — verified false motion-gate FAIL), pure
    output-seek is slow on long files. This is both fast and exact."""
    pre = max(0.0, t - 2.0)
    return ["-ss", str(pre)], ["-ss", str(t - pre)]


def _frame_md5(path, t):
    """Hash of the decoded frame at time t (framemd5) + mean luma (black check)."""
    pre, post = _seek_args(t)
    # -map 0:v:0 -an is CRITICAL: framemd5 also hashes audio frames, and
    # taking the last line could return a (silent) audio hash — that made
    # the motion gate false-FAIL on zoompan output (Phase 3 finding).
    p = subprocess.run(
        ["ffmpeg", "-v", "error", *pre, "-i", path, *post,
         "-map", "0:v:0", "-an", "-frames:v", "1", "-f", "framemd5", "-"],
        capture_output=True, text=True, timeout=180)
    h = None
    for line in p.stdout.splitlines():
        if line and not line.startswith("#") and "," in line:
            h = line.rsplit(",", 1)[-1].strip()
    q = subprocess.run(
        ["ffmpeg", "-v", "error", *pre, "-i", path, *post, "-map", "0:v:0",
         "-an", "-frames:v", "1",
         "-vf", "scale=16:16,format=gray", "-f", "rawvideo", "-"],
        capture_output=True, timeout=180)
    mean = (sum(q.stdout) / len(q.stdout)) if q.stdout else 0.0
    return h, round(mean, 1)


@mcp.tool()
def probe_video(path: str) -> str:
    """Return real metadata (duration, resolution, fps, codec, size) of a video file."""
    return json.dumps(_probe(path))


@mcp.tool()
def extract_segment(input_path: str, start_s: float, end_s: float,
                    output_path: str, preset: str = "medium") -> str:
    """Cut [start_s, end_s] from a video with the uniform encode (libx264/yuv420p/AAC).
    Always re-encodes — never stream-copies — so segments can be joined safely."""
    dur = max(0.1, end_s - start_s)
    _run(["ffmpeg", "-y", "-v", "error", "-ss", str(start_s), "-i", input_path,
          "-t", str(dur), *VCODEC, "-preset", preset, "-crf", "18",
          *ACODEC, output_path])
    return json.dumps(_probe(output_path))


@mcp.tool()
def join_videos(input_paths: list, output_path: str, width: int = 0, height: int = 0,
                fps: int = 0, preset: str = "medium") -> str:
    """Join videos with ONE uniform re-encode (concat filter). Every input is
    normalised to the same size/fps/pixel format first — the frozen-video failure
    mode (stream-copy concat of mismatched parts) is impossible here.
    width/height/fps = 0 means: take them from the first input."""
    if width <= 0 or height <= 0 or fps <= 0:
        first = _probe(input_paths[0])
        width = width or first["video"]["width"]
        height = height or first["video"]["height"]
        fps = fps or int(round(first["video"]["fps"])) or 25
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for p in input_paths:
        cmd += ["-i", p]
    parts, labels = [], ""
    for i in range(len(input_paths)):
        parts.append(
            f"[{i}:v]scale={width}:{height}:flags=lanczos,setsar=1,"
            f"fps={fps},format=yuv420p[v{i}]")
        parts.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
        labels += f"[v{i}][a{i}]"
    parts.append(f"{labels}concat=n={len(input_paths)}:v=1:a=1[v][a]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
            *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path]
    _run(cmd)
    return json.dumps(_probe(output_path))


@mcp.tool()
def convert_format(input_path: str, output_path: str, width: int, height: int,
                   fps: int, preset: str = "medium") -> str:
    """Convert a video to an exact resolution/fps (lanczos scale) with uniform encode,
    e.g. 1920x1080@25 -> 3840x2160@60."""
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-vf", f"scale={width}:{height}:flags=lanczos,setsar=1,fps={fps},format=yuv420p",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    return json.dumps(_probe(output_path))


@mcp.tool()
def frame_grab(input_path: str, time_s: float, output_path: str) -> str:
    """Extract one frame as a JPG at time_s."""
    pre, post = _seek_args(time_s)
    _run(["ffmpeg", "-y", "-v", "error", *pre, "-i", input_path, *post,
          "-frames:v", "1", "-q:v", "3", output_path], timeout=180)
    return json.dumps({"frame": output_path, "time_s": time_s,
                       "size_bytes": os.path.getsize(output_path)})


@mcp.tool()
def contact_sheet(input_path: str, times: list, output_path: str,
                  frame_width: int = 480) -> str:
    """Build one contact-sheet JPG from frames at the given times (seconds)."""
    tmp = tempfile.mkdtemp(prefix="badix-sheet-")
    frames = []
    for i, t in enumerate(times):
        f = os.path.join(tmp, f"f{i:02d}.jpg")
        pre, post = _seek_args(t)
        _run(["ffmpeg", "-y", "-v", "error", *pre, "-i", input_path, *post,
              "-frames:v", "1", "-vf", f"scale={frame_width}:-2", "-q:v", "3", f],
             timeout=180)
        frames.append(f)
    cols = min(len(frames), 4)
    rows = (len(frames) + cols - 1) // cols
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for f in frames:
        cmd += ["-i", f]
    layout, x, y = [], 0, 0
    fw = frame_width
    fh = None
    for i in range(len(frames)):
        if i % cols == 0 and i > 0:
            y += 1
            x = 0
        layout.append(f"{x * fw}_{y * (fh or 0)}")
        x += 1
    # measure first frame height for layout offsets
    pr = _probe(frames[0])
    fh = int(pr["video"]["height"])
    layout = []
    for i in range(len(frames)):
        layout.append(f"{(i % cols) * fw}_{(i // cols) * fh}")
    inputs = "".join(f"[{i}]" for i in range(len(frames)))
    cmd += ["-filter_complex",
            f"{inputs}xstack=inputs={len(frames)}:layout={'|'.join(layout)}",
            "-frames:v", "1", "-q:v", "3", output_path]
    _run(cmd, timeout=300)
    return json.dumps({"sheet": output_path, "times": times,
                       "size_bytes": os.path.getsize(output_path)})


@mcp.tool()
def verify_motion(input_path: str, times: list) -> str:
    """Motion gate: hash the decoded frame at each time. PASS only if every
    non-black frame differs from all others. Identical frames outside black
    sections = frozen video = FAIL. Black frames (mean luma < 8) are reported
    separately and excluded from the identity check."""
    frames, seen = [], {}
    fail = False
    for t in times:
        h, mean = _frame_md5(input_path, t)
        black = mean < 8
        dup_of = None
        if not black and h is not None:
            if h in seen:
                dup_of = seen[h]
                fail = True
            else:
                seen[h] = t
        frames.append({"time_s": t, "md5": h, "mean_luma": mean,
                       "black": black, "duplicate_of": dup_of})
    return json.dumps({"result": "FAIL" if fail else "PASS", "frames": frames})


@mcp.tool()
def render_final(input_paths: list, output_path: str, width: int = 0, height: int = 0,
                 fps: int = 0, preset: str = "medium") -> str:
    """Full pipeline: uniform join/encode of one or more inputs, then automatic
    verification — returns the ffprobe facts, a contact sheet path and the
    motion-gate result. The render is only 'verified' if the motion gate PASSes."""
    if len(input_paths) == 1 and (width <= 0 and fps <= 0):
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_paths[0],
              *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
        joined = _probe(output_path)
    else:
        joined = json.loads(join_videos(input_paths, output_path, width, height, fps, preset))
    dur = joined["duration_s"]
    points = sorted({round(dur * f, 2) for f in (0.02, 0.15, 0.35, 0.55, 0.75, 0.92)})
    sheet = output_path.rsplit(".", 1)[0] + "-sheet.jpg"
    contact_sheet(output_path, points, sheet)
    motion = json.loads(verify_motion(output_path, points))
    return json.dumps({"probe": joined, "contact_sheet": sheet,
                       "motion_check": motion,
                       "verified": motion["result"] == "PASS"})


# ============================================================
# Phase 2 — TEXT (styles, animations, Whisper captions, karaoke)
#           AUDIO (voice effects, ducking, loudness, denoise, beats)
# Same design rules: uniform encode, real probe values, frame evidence.
# ============================================================

_FONT_CANDIDATES = {
    "latin_bold": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "latin": ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "urdu_bold": ["/usr/share/fonts/truetype/noto/NotoNastaliqUrdu-Bold.ttf",
                  "/usr/share/fonts/truetype/noto/NotoNastaliqUrdu-Regular.ttf"],
    "urdu": ["/usr/share/fonts/truetype/noto/NotoNastaliqUrdu-Regular.ttf"],
    "arabic_bold": [os.path.expanduser("~/.fonts/Amiri-Bold.ttf"),
                    os.path.expanduser("~/.fonts/Amiri-Regular.ttf")],
}


def _font(kind):
    for p in _FONT_CANDIDATES.get(kind, []):
        if os.path.exists(p):
            return p
    return _FONT_CANDIDATES["latin_bold"][0]


def _has_arabic_script(text):
    return any("\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f"
               or "\ufb50" <= ch <= "\ufdff" or "\ufe70" <= ch <= "\ufeff"
               for ch in text)


def _evidence_frame(video_path, at_s, output_path):
    """Grab a proof frame next to the output; returns its path or None."""
    frame = output_path.rsplit(".", 1)[0] + "-frame.jpg"
    try:
        pre, post = _seek_args(max(0.0, at_s))
        _run(["ffmpeg", "-y", "-v", "error", *pre, "-i", video_path, *post,
              "-frames:v", "1", "-q:v", "3", frame], timeout=180)
        return frame
    except Exception:
        return None


def _hex_to_ass(color):
    """'#RRGGBB' or 'RRGGBB' -> ASS &HAABBGGRR (alpha 00 = opaque)."""
    c = color.lstrip("#")
    if len(c) != 6:
        return "&H00FFFFFF"
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H00{b}{g}{r}".upper()


def _ass_time(s):
    s = max(0.0, s)
    h = int(s // 3600); m = int((s % 3600) // 60); sec = s % 60
    return f"{h}:{m:02d}:{sec:05.2f}"


def _ass_escape(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")") \
               .replace("\r\n", "\\N").replace("\n", "\\N")


def _write_ass(path, width, height, style, dialogues):
    """style: dict of ASS style fields. dialogues: list of (start,end,text)."""
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style['font']},{style['size']},{style['primary']},"
        f"{style['secondary']},{style['outline_color']},{style['back_color']},"
        f"{-1 if style.get('bold', True) else 0},0,0,0,100,100,0,0,"
        f"{style.get('border_style', 1)},{style.get('outline', 2)},"
        f"{style.get('shadow', 1)},{style.get('alignment', 2)},"
        f"{style.get('margin_l', 40)},{style.get('margin_r', 40)},"
        f"{style.get('margin_v', 40)},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n")
    lines = [f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{t}"
             for a, b, t in dialogues]
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines) + "\n")


def _burn_ass(input_path, ass_path, output_path, preset="medium"):
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-vf", f"ass={ass_path}:fontsdir=/usr/share/fonts,format=yuv420p",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])


@mcp.tool()
def add_text_overlay(input_path: str, output_path: str, text: str,
                     style: str = "title", font_size: int = 0,
                     font_color: str = "white", box: bool = True,
                     box_color: str = "black@0.55", start_s: float = 0.0,
                     end_s: float = 0.0, fade_s: float = 0.3,
                     preset: str = "medium") -> str:
    """Burn styled text onto a video (drawtext). style presets:
    'title' (big, top-centre), 'lower-third' (left, boxed), 'caption'
    (bottom-centre, boxed). font_size 0 = auto from frame height.
    end_s 0 = until end. Urdu/Arabic-script text auto-uses Noto Nastaliq
    Urdu (ffmpeg libfribidi shaping). Returns probe + evidence frame."""
    info = _probe(input_path)
    w, h, dur = info["video"]["width"], info["video"]["height"], info["duration_s"]
    end = end_s if end_s > start_s else dur
    presets = {
        "title":       {"size": int(h * 0.09),  "x": "(w-text_w)/2", "y": str(int(h * 0.07))},
        "lower-third": {"size": int(h * 0.055), "x": str(int(w * 0.05)), "y": str(int(h * 0.76))},
        "caption":     {"size": int(h * 0.05),  "x": "(w-text_w)/2", "y": f"h-text_h-{int(h * 0.06)}"},
    }
    p = presets.get(style, presets["title"])
    size = font_size or p["size"]
    if _has_arabic_script(text):
        # drawtext renders Urdu as tofu boxes on this ffmpeg build (verified
        # by frame grab) — route Arabic-script text through ASS/libass,
        # which shapes Nastaliq correctly.
        align = {"title": 8, "lower-third": 1, "caption": 2}.get(style, 2)
        ass_style = {"font": "Noto Nastaliq Urdu", "size": int(size * 1.35),
                     "primary": _hex_to_ass(font_color if font_color.startswith("#")
                                            else "#FFFFFF"),
                     "secondary": _hex_to_ass("#FFFFFF"),
                     "outline_color": "&H00000000", "back_color": "&H96000000",
                     "bold": True, "border_style": 3 if box else 1,
                     "outline": max(2, size // 16), "shadow": 0,
                     "alignment": align,
                     "margin_v": int(h * 0.05) if align != 8 else int(h * 0.06),
                     "margin_l": int(w * 0.05), "margin_r": int(w * 0.05)}
        fade_ms = int(fade_s * 1000)
        dialogues = [(start_s, end,
                      f"{{\\fad({fade_ms},{fade_ms})}}{_ass_escape(text)}")]
        with tempfile.NamedTemporaryFile("w", suffix=".ass", delete=False,
                                         encoding="utf-8") as tf:
            ass_path = tf.name
        try:
            _write_ass(ass_path, w, h, ass_style, dialogues)
            _burn_ass(input_path, ass_path, output_path, preset)
        finally:
            os.unlink(ass_path)
        mid = start_s + (min(end, dur) - start_s) / 2
        return json.dumps({"probe": _probe(output_path), "style": style,
                           "rendered_via": "ass (drawtext mangles Urdu)",
                           "font": "Noto Nastaliq Urdu",
                           "font_size": ass_style["size"],
                           "window_s": [start_s, round(end, 3)],
                           "evidence_frame": _evidence_frame(
                               output_path, mid, output_path)})
    font = _font("latin_bold")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as tf:
        tf.write(text)
        textfile = tf.name
    fade = max(0.01, fade_s)
    alpha = (f"if(lt(t,{start_s + fade:.3f}),(t-{start_s:.3f})/{fade:.3f},"
             f"if(gt(t,{end - fade:.3f}),({end:.3f}-t)/{fade:.3f},1))")
    dt = (f"drawtext=fontfile={font}:textfile={textfile}:fontsize={size}:"
          f"fontcolor={font_color}:x={p['x']}:y={p['y']}:"
          f"borderw={max(1, size // 24)}:bordercolor=black@0.6:"
          f"line_spacing={int(size * 0.35)}:"
          + (f"box=1:boxcolor={box_color}:boxborderw={int(size * 0.35)}:" if box else "")
          + f"alpha='{alpha}':enable='between(t,{start_s:.3f},{end:.3f})'")
    try:
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
              "-vf", dt + ",format=yuv420p",
              *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    finally:
        os.unlink(textfile)
    mid = start_s + (min(end, dur) - start_s) / 2
    return json.dumps({"probe": _probe(output_path), "style": style,
                       "font": os.path.basename(font), "font_size": size,
                       "window_s": [start_s, round(end, 3)],
                       "evidence_frame": _evidence_frame(output_path, mid, output_path)})


@mcp.tool()
def add_animated_text(input_path: str, output_path: str, text: str,
                      animation: str = "fade", start_s: float = 0.0,
                      end_s: float = 0.0, font_size: int = 0,
                      font_color: str = "#FFFFFF", position: str = "bottom",
                      preset: str = "medium") -> str:
    """Burn ANIMATED text (ASS/libass rendering — Urdu shaping safe).
    animation: 'fade', 'slide-up', 'typewriter' (char-by-char; word-by-word
    for Urdu/Arabic script so letters stay joined), 'pop' (scale bounce).
    position: 'bottom', 'center', 'top'. end_s 0 = until end.
    Returns probe + evidence frame."""
    info = _probe(input_path)
    w, h, dur = info["video"]["width"], info["video"]["height"], info["duration_s"]
    end = end_s if end_s > start_s else dur
    size = font_size or int(h * 0.075)
    urdu = _has_arabic_script(text)
    align = {"bottom": 2, "center": 5, "top": 8}.get(position, 2)
    if animation == "pop":
        align = 5  # scale from centre
    style = {"font": "Noto Nastaliq Urdu" if urdu else "DejaVu Sans",
             "size": size, "primary": _hex_to_ass(font_color),
             "secondary": _hex_to_ass(font_color),
             "outline_color": "&H00000000", "back_color": "&H64000000",
             "bold": True, "outline": max(2, size // 18), "shadow": 1,
             "alignment": align, "margin_v": int(h * 0.06)}
    esc = _ass_escape(text)
    dialogues = []
    if animation == "fade":
        dialogues.append((start_s, end, f"{{\\fad(400,400)}}{esc}"))
    elif animation == "slide-up":
        y2 = {"bottom": h - int(h * 0.06), "center": h // 2,
              "top": int(h * 0.14)}[position if position in ("bottom", "center", "top") else "bottom"]
        y1 = y2 + int(h * 0.35)
        dialogues.append((start_s, end,
                          f"{{\\move({w // 2},{y1},{w // 2},{y2},0,600)\\fad(250,350)}}{esc}"))
    elif animation == "pop":
        dialogues.append((start_s, end,
                          "{\\fscx0\\fscy0\\t(0,320,\\fscx112\\fscy112)"
                          "\\t(320,480,\\fscx100\\fscy100)\\fad(0,300)}" + esc))
    elif animation == "typewriter":
        units = text.split(" ") if urdu else list(text)
        joiner = " " if urdu else ""
        window = max(0.5, (end - start_s) * 0.75)
        step = window / max(1, len(units))
        for i in range(len(units)):
            partial = joiner.join(units[:i + 1])
            a = start_s + i * step
            b = start_s + (i + 1) * step if i < len(units) - 1 else end
            dialogues.append((a, b, _ass_escape(partial)))
    else:
        raise ValueError(f"unknown animation: {animation}")
    with tempfile.NamedTemporaryFile("w", suffix=".ass", delete=False,
                                     encoding="utf-8") as tf:
        ass_path = tf.name
    try:
        _write_ass(ass_path, w, h, style, dialogues)
        _burn_ass(input_path, ass_path, output_path, preset)
    finally:
        os.unlink(ass_path)
    mid = start_s + (min(end, dur) - start_s) * 0.8
    return json.dumps({"probe": _probe(output_path), "animation": animation,
                       "window_s": [start_s, round(end, 3)],
                       "evidence_frame": _evidence_frame(output_path, mid, output_path)})


_WHISPER_MODELS = {}


def _srt_time(s):
    s = max(0.0, s)
    h = int(s // 3600); m = int((s % 3600) // 60); sec = s % 60
    return f"{h:02d}:{m:02d}:{sec:06.3f}".replace(".", ",")


@mcp.tool()
def transcribe_captions(input_path: str, output_srt: str, language: str = "auto",
                        model: str = "base", beam_size: int = 5) -> str:
    """Transcribe speech with faster-whisper (CPU int8) -> SRT file + a
    word-timestamps JSON next to it (for karaoke). language: 'auto', 'ur',
    'en', ... model: 'tiny'/'base'/'small' (base = multilingual default).
    Returns detected language, segment count and sample lines — the SRT
    content itself is the evidence."""
    import numpy as np
    from faster_whisper import WhisperModel
    if model not in _WHISPER_MODELS:
        _WHISPER_MODELS[model] = WhisperModel(model, device="cpu",
                                              compute_type="int8")
    wm = _WHISPER_MODELS[model]
    # Decode with ffmpeg ourselves (16kHz mono float32) — avoids depending on
    # faster-whisper's bundled PyAV decoder, whose API drifts between versions.
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", input_path, "-ac", "1", "-ar", "16000",
         "-f", "f32le", "-"], capture_output=True, timeout=600)
    audio = np.frombuffer(p.stdout, dtype=np.float32)
    if len(audio) == 0:
        raise ValueError(f"no audio decoded from {input_path}")
    segments, info = wm.transcribe(
        audio, language=None if language == "auto" else language,
        beam_size=beam_size, word_timestamps=True, vad_filter=True)
    segs, words = [], []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        segs.append({"start": round(seg.start, 3), "end": round(seg.end, 3),
                     "text": text})
        for wd in (seg.words or []):
            words.append({"word": wd.word.strip(),
                          "start": round(wd.start, 3), "end": round(wd.end, 3)})
    with open(output_srt, "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{_srt_time(s['start'])} --> {_srt_time(s['end'])}\n"
                    f"{s['text']}\n\n")
    words_path = output_srt.rsplit(".", 1)[0] + "-words.json"
    with open(words_path, "w", encoding="utf-8") as f:
        json.dump({"language": info.language, "segments": segs,
                   "words": words}, f, ensure_ascii=False, indent=1)
    return json.dumps({
        "srt": output_srt, "words_json": words_path,
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration_s": round(info.duration, 3),
        "segments": len(segs), "words": len(words),
        "sample": [s["text"] for s in segs[:3]]}, ensure_ascii=False)


def _parse_srt(path):
    raw = open(path, encoding="utf-8").read()
    out = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = [l for l in block.splitlines() if l.strip()]
        m = None
        for i, l in enumerate(lines):
            m = re.match(r"(\d+):(\d+):([\d,]+)\s*-->\s*(\d+):(\d+):([\d,]+)", l)
            if m:
                text = " ".join(lines[i + 1:])
                break
        if not m:
            continue
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + float(g[2].replace(",", "."))
        end = int(g[3]) * 3600 + int(g[4]) * 60 + float(g[5].replace(",", "."))
        out.append((start, end, text))
    return out


@mcp.tool()
def burn_captions(input_path: str, output_path: str, captions_path: str,
                  karaoke: bool = False, words_json: str = "",
                  font_size: int = 0, font_color: str = "#FFFFFF",
                  highlight_color: str = "#FFD400", box: bool = True,
                  preset: str = "medium") -> str:
    """Burn captions onto video. captions_path: an .srt (styled ASS burn) or
    a ready .ass (burned as-is). karaoke=True + words_json (from
    transcribe_captions) generates word-by-word karaoke highlighting:
    words start in font_color and fill to highlight_color as spoken.
    Returns probe + evidence frame at the first caption."""
    info = _probe(input_path)
    w, h = info["video"]["width"], info["video"]["height"]
    size = font_size or int(h * 0.055)
    first_at = 1.0
    if captions_path.lower().endswith(".ass") and not karaoke:
        _burn_ass(input_path, captions_path, output_path, preset)
        return json.dumps({"probe": _probe(output_path), "mode": "ass-as-is",
                           "evidence_frame": _evidence_frame(
                               output_path, first_at, output_path)})
    dialogues = []
    urdu = False
    if karaoke:
        data = json.load(open(words_json, encoding="utf-8"))
        words = [x for x in data["words"] if x["word"]]
        urdu = any(_has_arabic_script(x["word"]) for x in words[:20])
        # group words into lines: max 7 words, break on >0.9s gap
        lines, cur = [], []
        for x in words:
            if cur and (len(cur) >= 7 or x["start"] - cur[-1]["end"] > 0.9):
                lines.append(cur); cur = []
            cur.append(x)
        if cur:
            lines.append(cur)
        for line in lines:
            parts = []
            for x in line:
                cs = max(1, int(round((x["end"] - x["start"]) * 100)))
                parts.append(f"{{\\kf{cs}}}{_ass_escape(x['word'])}")
            dialogues.append((line[0]["start"], line[-1]["end"],
                              " ".join(parts)))
        if lines:
            first_at = (lines[0][0]["start"] + lines[0][-1]["end"]) / 2
    else:
        for start, end, text in _parse_srt(captions_path):
            urdu = urdu or _has_arabic_script(text)
            dialogues.append((start, end, _ass_escape(text)))
        if dialogues:
            first_at = (dialogues[0][0] + dialogues[0][1]) / 2
    if not dialogues:
        raise ValueError("no captions found to burn")
    style = {"font": "Noto Nastaliq Urdu" if urdu else "DejaVu Sans",
             "size": int(size * 1.35) if urdu else size,
             # ASS karaoke: PrimaryColour = sung, SecondaryColour = unsung
             "primary": _hex_to_ass(highlight_color if karaoke else font_color),
             "secondary": _hex_to_ass(font_color),
             "outline_color": "&H00000000", "back_color": "&H96000000",
             "bold": True, "border_style": 3 if box and not karaoke else 1,
             "outline": max(2, size // 16), "shadow": 0, "alignment": 2,
             "margin_v": int(h * 0.05)}
    with tempfile.NamedTemporaryFile("w", suffix=".ass", delete=False,
                                     encoding="utf-8") as tf:
        ass_path = tf.name
    try:
        _write_ass(ass_path, w, h, style, dialogues)
        _burn_ass(input_path, ass_path, output_path, preset)
    finally:
        os.unlink(ass_path)
    return json.dumps({"probe": _probe(output_path),
                       "mode": "karaoke" if karaoke else "styled-srt",
                       "caption_lines": len(dialogues),
                       "evidence_frame": _evidence_frame(
                           output_path, first_at, output_path)})


# ---------- Phase 2 AUDIO ----------

def _has_video(path):
    return _probe(path)["video"]["codec"] is not None


def _render_audio_filter(input_path, output_path, afilter, preset="medium",
                         extra_input_args=None, filter_complex=None,
                         map_args=None, duration=None):
    """Render input through an audio filter. Video (if present) is re-encoded
    with the uniform settings; audio-only output codec follows extension."""
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if extra_input_args:
        cmd += extra_input_args
    cmd += ["-i", input_path]
    if filter_complex:
        cmd += ["-filter_complex", filter_complex]
    elif afilter:
        cmd += ["-af", afilter]
    if map_args:
        cmd += map_args
    if duration:
        cmd += ["-t", str(duration)]
    if _has_video(input_path):
        cmd += [*VCODEC, "-preset", preset, "-crf", "18", *ACODEC]
    elif output_path.lower().endswith(".mp3"):
        cmd += ["-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000"]
    elif output_path.lower().endswith(".wav"):
        cmd += ["-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000"]
    else:
        cmd += [*ACODEC]
    cmd += [output_path]
    _run(cmd)
    return _probe(output_path)


VOICE_EFFECTS = {
    "deep":      "rubberband=pitch=0.8,bass=g=4",
    "high":      "rubberband=pitch=1.3",
    "echo":      "aecho=0.8:0.88:70:0.45",
    "telephone": ("highpass=f=300,lowpass=f=3400,"
                  "equalizer=f=1800:t=q:w=1:g=6,acompressor=threshold=-16dB:ratio=4"),
    "robot":     ("rubberband=pitch=0.92,chorus=0.6:0.9:40:0.5:0.25:2,"
                  "equalizer=f=1200:t=q:w=1:g=4"),
    "studio":    ("highpass=f=80,equalizer=f=150:t=q:w=1:g=2,"
                  "equalizer=f=3000:t=q:w=1:g=3,"
                  "acompressor=threshold=-18dB:ratio=3:attack=5:release=150"),
}


@mcp.tool()
def voice_effect(input_path: str, output_path: str, preset_name: str = "studio",
                 preset: str = "medium") -> str:
    """Apply a voice-effect preset. Presets: deep (pitch down + bass),
    high (pitch up), echo, telephone (band-limited), robot (chorus-based
    approximation), studio (EQ + compression polish). Works on video
    (uniform re-encode) or audio-only files."""
    if preset_name not in VOICE_EFFECTS:
        raise ValueError(f"unknown preset {preset_name}; "
                         f"choose from {sorted(VOICE_EFFECTS)}")
    probe = _render_audio_filter(input_path, output_path,
                                 VOICE_EFFECTS[preset_name], preset)
    return json.dumps({"probe": probe, "preset": preset_name,
                       "filter": VOICE_EFFECTS[preset_name]})


@mcp.tool()
def duck_music(voice_input: str, music_input: str, output_path: str,
               music_volume_db: float = -8.0, threshold: float = 0.02,
               ratio: float = 8.0, attack_ms: float = 20.0,
               release_ms: float = 400.0, preset: str = "medium") -> str:
    """Mix music under voice with sidechain compression: the music dips
    automatically whenever the voice speaks. Music is looped/trimmed to the
    voice length. voice_input may be a video (kept, uniform encode)."""
    vinfo = _probe(voice_input)
    dur = vinfo["duration_s"]
    fc = ("[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[voice][sc];"
          f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
          f"volume={music_volume_db}dB[mus];"
          f"[mus][sc]sidechaincompress=threshold={threshold}:ratio={ratio}:"
          f"attack={attack_ms}:release={release_ms}[ducked];"
          "[voice][ducked]amix=inputs=2:duration=first:normalize=0[a]")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", voice_input,
           "-stream_loop", "-1", "-i", music_input,
           "-filter_complex", fc]
    if vinfo["video"]["codec"]:
        cmd += ["-map", "0:v", "-map", "[a]", *VCODEC, "-preset", preset,
                "-crf", "18", *ACODEC]
    elif output_path.lower().endswith(".mp3"):
        cmd += ["-map", "[a]", "-c:a", "libmp3lame", "-b:a", "192k",
                "-ac", "2", "-ar", "48000"]
    elif output_path.lower().endswith(".wav"):
        cmd += ["-map", "[a]", "-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000"]
    else:
        cmd += ["-map", "[a]", *ACODEC]
    cmd += ["-t", str(dur), output_path]
    _run(cmd)
    return json.dumps({"probe": _probe(output_path),
                       "music_volume_db": music_volume_db,
                       "sidechain": {"threshold": threshold, "ratio": ratio,
                                     "attack_ms": attack_ms,
                                     "release_ms": release_ms}})


def _measure_loudnorm(path):
    p = subprocess.run(
        ["ffmpeg", "-i", path, "-vn",
         "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
         "-f", "null", "-"], capture_output=True, text=True, timeout=600)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise RuntimeError(f"loudnorm measure failed: {p.stderr[-400:]}")
    d = json.loads(m.group(0))
    return {k: float(d[k]) for k in
            ("input_i", "input_tp", "input_lra", "input_thresh",
             "target_offset")}


@mcp.tool()
def measure_loudness(input_path: str) -> str:
    """Measure integrated loudness (LUFS), true peak (dBTP) and loudness
    range (LU) with ffmpeg loudnorm analysis. Numbers, not estimates."""
    m = _measure_loudnorm(input_path)
    return json.dumps({"path": input_path,
                       "integrated_lufs": m["input_i"],
                       "true_peak_dbtp": m["input_tp"],
                       "loudness_range_lu": m["input_lra"]})


@mcp.tool()
def normalize_loudness(input_path: str, output_path: str,
                       target_lufs: float = -16.8, true_peak: float = -1.5,
                       preset: str = "medium") -> str:
    """Two-pass loudness normalization to target LUFS (default -16.8, the
    Muslims of Allah spec). Uses linear gain when true-peak headroom
    allows, dynamic loudnorm otherwise — and MEASURES the output to prove
    the result. Returns before/after measured values."""
    before = _measure_loudnorm(input_path)
    gain = target_lufs - before["input_i"]
    linear = before["input_tp"] + gain <= true_peak
    af = (f"loudnorm=I={target_lufs}:TP={true_peak}:LRA=11:"
          f"measured_I={before['input_i']}:measured_TP={before['input_tp']}:"
          f"measured_LRA={before['input_lra']}:"
          f"measured_thresh={before['input_thresh']}:"
          f"offset={before['target_offset']}:"
          f"linear={'true' if linear else 'false'},aresample=48000")
    probe = _render_audio_filter(input_path, output_path, af, preset)
    after = _measure_loudnorm(output_path)
    return json.dumps({
        "probe": probe, "target_lufs": target_lufs,
        "mode": "linear" if linear else "dynamic",
        "before": {"integrated_lufs": before["input_i"],
                   "true_peak_dbtp": before["input_tp"]},
        "after": {"integrated_lufs": after["input_i"],
                  "true_peak_dbtp": after["input_tp"]}})


@mcp.tool()
def denoise_audio(input_path: str, output_path: str,
                  noise_reduction_db: float = 15.0,
                  preset: str = "medium") -> str:
    """FFT denoise (afftdn) + gentle highpass. noise_reduction_db ~6-20;
    higher = stronger (watch for artefacts on speech)."""
    af = f"highpass=f=60,afftdn=nr={noise_reduction_db}:nf=-20"
    probe = _render_audio_filter(input_path, output_path, af, preset)
    return json.dumps({"probe": probe,
                       "noise_reduction_db": noise_reduction_db})


@mcp.tool()
def beat_markers(input_path: str, min_bpm: float = 50.0,
                 max_bpm: float = 200.0) -> str:
    """Detect beat timestamps (spectral-flux onset envelope + peak picking,
    numpy — no librosa needed) and estimate BPM. Returns beat list, count
    and BPM estimate. Approximation: steady-tempo music works best."""
    import numpy as np
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", input_path, "-ac", "1", "-ar", "22050",
         "-f", "f32le", "-"], capture_output=True, timeout=600)
    x = np.frombuffer(p.stdout, dtype=np.float32)
    if len(x) < 22050:
        raise ValueError("audio too short for beat detection")
    win, hop = 1024, 256
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
    mag = np.abs(np.fft.rfft(frames * np.hanning(win), axis=1))
    flux = np.maximum(0, np.diff(mag, axis=0)).sum(axis=1)
    flux = np.concatenate([[0], flux])
    # smooth + adaptive threshold
    k = 5
    smooth = np.convolve(flux, np.ones(k) / k, mode="same")
    thresh = np.median(smooth) + 0.9 * np.std(smooth)
    min_dist = int((60.0 / max_bpm) * 22050 / hop)
    beats, last = [], -min_dist
    for i in range(1, len(smooth) - 1):
        if (smooth[i] > thresh and smooth[i] >= smooth[i - 1]
                and smooth[i] >= smooth[i + 1] and i - last >= min_dist):
            beats.append(round(i * hop / 22050.0, 3))
            last = i
    bpm = None
    if len(beats) >= 4:
        intervals = np.diff(beats)
        med = float(np.median(intervals))
        if med > 0:
            bpm = 60.0 / med
            while bpm < 60:
                bpm *= 2
            while bpm > 180:
                bpm /= 2
            bpm = round(bpm, 1)
    return json.dumps({"path": input_path, "beat_count": len(beats),
                       "bpm_estimate": bpm, "beats_s": beats[:500],
                       "method": "spectral-flux onset peaks (numpy)"})


# ============================================================
# Phase 3 — EFFECTS / TRANSITIONS / FILTERS / COLOR / MASKS /
#           CHROMA KEY / BLEND MODES (ffmpeg-based)
# ============================================================

def _pixel_rgb(path, t, x, y):
    """Decoded RGB of one pixel at time t — hard evidence for tests/tools."""
    pre, post = _seek_args(t)
    p = subprocess.run(
        ["ffmpeg", "-v", "error", *pre, "-i", path, *post, "-frames:v", "1",
         "-vf", f"crop=1:1:{x}:{y},format=rgb24", "-f", "rawvideo", "-"],
        capture_output=True, timeout=180)
    if len(p.stdout) < 3:
        return None
    return list(p.stdout[:3])


def _norm_chain(w, h, fps):
    return (f"scale={w}:{h}:flags=lanczos,setsar=1,fps={fps},format=yuv420p")


XFADE_TRANSITIONS = [
    "fade", "fadeblack", "fadewhite", "dissolve", "pixelize", "radial",
    "hblur", "wipeleft", "wiperight", "wipeup", "wipedown", "slideleft",
    "slideright", "slideup", "slidedown", "smoothleft", "smoothright",
    "smoothup", "smoothdown", "circleopen", "circleclose", "rectcrop",
    "diagtl", "diagtr", "diagbl", "diagbr", "hlslice", "hrslice",
    "vuslice", "vdslice", "zoomin", "squeezeh", "squeezev", "coverleft",
    "coverright", "revealleft", "revealright"]


@mcp.tool()
def apply_transition(input_a: str, input_b: str, output_path: str,
                     transition: str = "fade", duration_s: float = 1.0,
                     preset: str = "medium") -> str:
    """Join two clips with an xfade transition + audio crossfade. Both are
    normalised to the first clip's size/fps. transition: any ffmpeg xfade
    name (fade, wipeleft, slideright, circleopen, dissolve, pixelize,
    zoomin, ...). Returns probe + contact sheet (before/during/after)."""
    if transition not in XFADE_TRANSITIONS:
        raise ValueError(f"unknown transition {transition}; "
                         f"choose from {XFADE_TRANSITIONS}")
    ia, ib = _probe(input_a), _probe(input_b)
    w, h = ia["video"]["width"], ia["video"]["height"]
    fps = int(round(ia["video"]["fps"])) or 25
    offset = max(0.0, ia["duration_s"] - duration_s)
    fc = (f"[0:v]{_norm_chain(w, h, fps)}[va];"
          f"[1:v]{_norm_chain(w, h, fps)}[vb];"
          f"[va][vb]xfade=transition={transition}:duration={duration_s}:"
          f"offset={offset:.3f}[v];"
          f"[0:a]aresample=48000,aformat=channel_layouts=stereo[aa];"
          f"[1:a]aresample=48000,aformat=channel_layouts=stereo[ab];"
          f"[aa][ab]acrossfade=d={duration_s}[a]")
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_a, "-i", input_b,
          "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    sheet = output_path.rsplit(".", 1)[0] + "-sheet.jpg"
    contact_sheet(output_path,
                  [max(0.1, offset - 0.3), offset + duration_s / 2,
                   offset + duration_s + 0.3], sheet)
    return json.dumps({"probe": _probe(output_path),
                       "transition": transition, "duration_s": duration_s,
                       "contact_sheet": sheet})


FILTER_PRESETS = {
    "bw":         "hue=s=0",
    "sepia":      "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131",
    "vintage":    "curves=vintage,vignette=PI/4.5,noise=alls=8:allf=t",
    "cold":       "colorbalance=rs=-0.10:bs=0.15:rm=-0.10:bm=0.15:rh=-0.05:bh=0.10,eq=saturation=0.9",
    "warm":       "colorbalance=rs=0.12:bs=-0.12:rm=0.10:bm=-0.10:rh=0.08:bh=-0.08",
    "vivid":      "eq=saturation=1.6:contrast=1.08,unsharp=5:5:0.6",
    "fade-film":  "eq=contrast=0.88:brightness=0.04:saturation=0.8,curves=all='0/0.08 0.5/0.5 1/0.95'",
    "invert":     "negate",
    "blur":       "gblur=sigma=8",
    "sharpen":    "unsharp=7:7:1.2:7:7:0.4",
    "vignette":   "vignette=PI/4.5",
    "film-grain": "noise=alls=18:allf=t+u",
    "glitch":     "rgbashift=rh=6:bh=-6,noise=alls=10:allf=t",
    "mirror":     "hflip",
    "edge":       "edgedetect=low=0.1:high=0.4",
    "pixelize":   "pixelize=width=12:height=12",
}


@mcp.tool()
def apply_filter_preset(input_path: str, output_path: str, preset_name: str,
                        preset: str = "medium") -> str:
    """Apply a named look/effect filter. Presets: bw, sepia, vintage, cold,
    warm, vivid, fade-film, invert, blur, sharpen, vignette, film-grain,
    glitch, mirror, edge, pixelize. Returns probe + evidence frame."""
    if preset_name not in FILTER_PRESETS:
        raise ValueError(f"unknown preset {preset_name}; "
                         f"choose from {sorted(FILTER_PRESETS)}")
    info = _probe(input_path)
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-vf", FILTER_PRESETS[preset_name] + ",format=yuv420p",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    return json.dumps({"probe": _probe(output_path), "preset": preset_name,
                       "filter": FILTER_PRESETS[preset_name],
                       "evidence_frame": _evidence_frame(
                           output_path, info["duration_s"] / 2, output_path)})


@mcp.tool()
def color_grade(input_path: str, output_path: str, brightness: float = 0.0,
                contrast: float = 1.0, saturation: float = 1.0,
                gamma: float = 1.0, temperature: float = 0.0,
                preset: str = "medium") -> str:
    """Manual color grade. brightness -1..1, contrast/saturation/gamma
    ~0..3 (1 = neutral), temperature -1 (cold) .. 1 (warm) via color
    balance. Returns probe + measured mean luma before/after + frame."""
    info = _probe(input_path)
    mid = info["duration_s"] / 2
    _, luma_before = _frame_md5(input_path, mid)
    t = max(-1.0, min(1.0, temperature)) * 0.15
    vf = (f"eq=brightness={brightness}:contrast={contrast}:"
          f"saturation={saturation}:gamma={gamma},"
          f"colorbalance=rs={t:.3f}:bs={-t:.3f}:rm={t:.3f}:bm={-t:.3f}:"
          f"rh={t:.3f}:bh={-t:.3f},format=yuv420p")
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path, "-vf", vf,
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    _, luma_after = _frame_md5(output_path, mid)
    return json.dumps({"probe": _probe(output_path),
                       "grade": {"brightness": brightness, "contrast": contrast,
                                 "saturation": saturation, "gamma": gamma,
                                 "temperature": temperature},
                       "mean_luma_before": luma_before,
                       "mean_luma_after": luma_after,
                       "evidence_frame": _evidence_frame(
                           output_path, mid, output_path)})


@mcp.tool()
def chroma_key(input_path: str, output_path: str, key_color: str = "0x00FF00",
               similarity: float = 0.2, blend: float = 0.05,
               background_path: str = "", background_color: str = "black",
               preset: str = "medium") -> str:
    """Remove a solid key color (green screen) and composite over a
    background video/image (background_path) or a solid background_color.
    Returns probe + evidence frame."""
    info = _probe(input_path)
    w, h, dur = info["video"]["width"], info["video"]["height"], info["duration_s"]
    fps = int(round(info["video"]["fps"])) or 25
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", input_path]
    if background_path:
        cmd += ["-stream_loop", "-1", "-i", background_path]
        bg = (f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
              f"crop={w}:{h},fps={fps},setsar=1[bg];")
    else:
        bg = f"color=c={background_color}:s={w}x{h}:r={fps}:d={dur}[bg];"
    fc = (bg + f"[0:v]format=rgba,chromakey={key_color}:{similarity}:{blend}[fg];"
          "[bg][fg]overlay=0:0,format=yuv420p[v]")
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a",
            *VCODEC, "-preset", preset, "-crf", "18", *ACODEC,
            "-t", str(dur), output_path]
    _run(cmd)
    return json.dumps({"probe": _probe(output_path), "key_color": key_color,
                       "similarity": similarity, "blend": blend,
                       "background": background_path or background_color,
                       "evidence_frame": _evidence_frame(
                           output_path, dur / 2, output_path)})


@mcp.tool()
def apply_mask(input_path: str, output_path: str, mask_type: str = "circle",
               feather: float = 24.0, background_color: str = "black",
               preset: str = "medium") -> str:
    """Shape mask over a solid background. mask_type: 'circle' (soft round
    window), 'soft-rect' (feathered rectangle inset), 'letterbox' (2.39:1
    black bars). feather = edge softness in pixels. Note: geq masks are
    per-pixel — slower at 4K. Returns probe + evidence frame."""
    info = _probe(input_path)
    w, h, dur = info["video"]["width"], info["video"]["height"], info["duration_s"]
    fps = int(round(info["video"]["fps"])) or 25
    if mask_type == "letterbox":
        bar = int((h - w / 2.39) / 2)
        vf = (f"drawbox=x=0:y=0:w={w}:h={bar}:color=black:t=fill,"
              f"drawbox=x=0:y={h - bar}:w={w}:h={bar}:color=black:t=fill,"
              "format=yuv420p")
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path, "-vf", vf,
              *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    elif mask_type in ("circle", "soft-rect"):
        if mask_type == "circle":
            alpha = (f"255*clip((min(W,H)*0.42-hypot(X-W/2,Y-H/2))/{feather}"
                     "+0.5,0,1)")
        else:
            inset = int(min(w, h) * 0.06)
            alpha = (f"255*clip((min(min(X,W-X),min(Y,H-Y))-{inset})/{feather}"
                     "+0.5,0,1)")
        fc = (f"color=c={background_color}:s={w}x{h}:r={fps}:d={dur}[bg];"
              f"[0:v]format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
              f"a='{alpha}'[fg];[bg][fg]overlay=0:0,format=yuv420p[v]")
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
              "-filter_complex", fc, "-map", "[v]", "-map", "0:a",
              *VCODEC, "-preset", preset, "-crf", "18", *ACODEC,
              "-t", str(dur), output_path])
    else:
        raise ValueError(f"unknown mask_type {mask_type}")
    return json.dumps({"probe": _probe(output_path), "mask_type": mask_type,
                       "evidence_frame": _evidence_frame(
                           output_path, dur / 2, output_path)})


BLEND_MODES = ["normal", "addition", "multiply", "screen", "overlay",
               "darken", "lighten", "difference", "exclusion", "softlight",
               "hardlight", "dodge", "burn", "average", "negation"]


@mcp.tool()
def blend_videos(input_a: str, input_b: str, output_path: str,
                 mode: str = "screen", opacity: float = 1.0,
                 preset: str = "medium") -> str:
    """Blend two videos with a blend mode (screen, multiply, overlay,
    difference, softlight, ...). B is normalised to A's size/fps; audio
    comes from A; length = shorter input. Returns probe + frame."""
    if mode not in BLEND_MODES:
        raise ValueError(f"unknown mode {mode}; choose from {BLEND_MODES}")
    ia, ib = _probe(input_a), _probe(input_b)
    w, h = ia["video"]["width"], ia["video"]["height"]
    fps = int(round(ia["video"]["fps"])) or 25
    dur = min(ia["duration_s"], ib["duration_s"])
    fc = (f"[0:v]{_norm_chain(w, h, fps)}[va];"
          f"[1:v]{_norm_chain(w, h, fps)}[vb];"
          f"[va][vb]blend=all_mode={mode}:all_opacity={opacity},"
          "format=yuv420p[v]")
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_a, "-i", input_b,
          "-filter_complex", fc, "-map", "[v]", "-map", "0:a",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC,
          "-t", str(dur), output_path])
    return json.dumps({"probe": _probe(output_path), "mode": mode,
                       "opacity": opacity,
                       "evidence_frame": _evidence_frame(
                           output_path, dur / 2, output_path)})


@mcp.tool()
def change_speed(input_path: str, output_path: str, factor: float = 2.0,
                 preset: str = "medium") -> str:
    """Change playback speed (0.25x slow-mo .. 4x fast) with pitch-corrected
    audio (atempo chain). Returns probe with the new duration."""
    if not 0.25 <= factor <= 4.0:
        raise ValueError("factor must be between 0.25 and 4.0")
    chain, f = [], factor
    while f > 2.0:
        chain.append("atempo=2.0"); f /= 2.0
    while f < 0.5:
        chain.append("atempo=0.5"); f /= 0.5
    chain.append(f"atempo={f:.4f}")
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-filter_complex",
          f"[0:v]setpts=PTS/{factor},format=yuv420p[v];"
          f"[0:a]{','.join(chain)}[a]",
          "-map", "[v]", "-map", "[a]",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    return json.dumps({"probe": _probe(output_path), "factor": factor,
                       "input_duration_s": _probe(input_path)["duration_s"]})


@mcp.tool()
def reverse_video(input_path: str, output_path: str,
                  preset: str = "medium") -> str:
    """Reverse a clip (video + audio). Loads the whole clip into memory —
    keep inputs short. Returns probe."""
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-vf", "reverse,format=yuv420p", "-af", "areverse",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    return json.dumps({"probe": _probe(output_path)})


@mcp.tool()
def zoom_pan(input_path: str, output_path: str, duration_s: float = 5.0,
             zoom_end: float = 1.5, direction: str = "in",
             width: int = 1280, height: int = 720, fps: int = 25,
             preset: str = "medium") -> str:
    """Ken Burns zoom/pan over a still image (or a video's first frame).
    direction 'in' zooms from 1x to zoom_end, 'out' the reverse. Silent
    AAC track included so the clip joins cleanly with others."""
    src = input_path
    tmp_png = None
    if _has_video(input_path) and not input_path.lower().endswith(
            (".jpg", ".jpeg", ".png", ".webp")):
        tmp_png = tempfile.mktemp(suffix=".png", prefix="badix-kb-")
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
              "-frames:v", "1", tmp_png], timeout=180)
        src = tmp_png
    frames = int(duration_s * fps)
    if direction == "in":
        z = f"1+({zoom_end}-1)*on/{frames}"
    else:
        z = f"{zoom_end}-({zoom_end}-1)*on/{frames}"
    vf = (f"scale={width * 4}:{height * 4}:flags=lanczos,"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
          f"d={frames}:s={width}x{height}:fps={fps},format=yuv420p")
    tmp_vid = tempfile.mktemp(suffix=".mp4", prefix="badix-kb-")
    try:
        # Video-only first: adding the silent-audio input in the same graph
        # froze zoompan output (verified by frame hashes) — mux after.
        _run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", vf,
              "-frames:v", str(frames),
              *VCODEC, "-preset", preset, "-crf", "18", "-an", tmp_vid])
        _run(["ffmpeg", "-y", "-v", "error", "-i", tmp_vid,
              "-f", "lavfi", "-i",
              "anullsrc=channel_layout=stereo:sample_rate=48000",
              "-map", "0:v", "-map", "1:a", "-c:v", "copy",
              "-t", str(duration_s), *ACODEC, output_path])
    finally:
        for f in (tmp_png, tmp_vid):
            if f and os.path.exists(f):
                os.unlink(f)
    sheet = output_path.rsplit(".", 1)[0] + "-sheet.jpg"
    contact_sheet(output_path, [0.2, duration_s / 2, duration_s - 0.2], sheet)
    return json.dumps({"probe": _probe(output_path), "direction": direction,
                       "zoom_end": zoom_end, "contact_sheet": sheet})


@mcp.tool()
def pad_blur_background(input_path: str, output_path: str, width: int = 1080,
                        height: int = 1920, blur: float = 40.0,
                        preset: str = "medium") -> str:
    """Fit a video into a new aspect (default 9:16) with a blurred,
    zoomed copy of itself filling the background — the standard
    landscape-to-vertical treatment. Returns probe + frame."""
    info = _probe(input_path)
    fc = (f"[0:v]split[a][b];"
          f"[a]scale={width}:{height}:force_original_aspect_ratio=increase,"
          f"crop={width}:{height},gblur=sigma={blur}[bg];"
          f"[b]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
          f"[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")
    _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
          "-filter_complex", fc, "-map", "[v]", "-map", "0:a",
          *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    return json.dumps({"probe": _probe(output_path),
                       "evidence_frame": _evidence_frame(
                           output_path, info["duration_s"] / 2, output_path)})


@mcp.tool()
def stabilize_video(input_path: str, output_path: str,
                    smoothing: int = 10, preset: str = "medium") -> str:
    """Two-pass stabilization (vidstabdetect + vidstabtransform). Best on
    handheld footage with a clear subject. Returns probe + frame."""
    info = _probe(input_path)
    trf = tempfile.mktemp(suffix=".trf", prefix="badix-stab-")
    try:
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
              "-vf", f"vidstabdetect=shakiness=5:accuracy=15:result={trf}",
              "-f", "null", "-"])
        _run(["ffmpeg", "-y", "-v", "error", "-i", input_path,
              "-vf", f"vidstabtransform=input={trf}:smoothing={smoothing},"
                     "unsharp=5:5:0.8,format=yuv420p",
              *VCODEC, "-preset", preset, "-crf", "18", *ACODEC, output_path])
    finally:
        if os.path.exists(trf):
            os.unlink(trf)
    return json.dumps({"probe": _probe(output_path), "smoothing": smoothing,
                       "evidence_frame": _evidence_frame(
                           output_path, info["duration_s"] / 2, output_path)})


# ============================================================
# Phase 4 — AI BATCH 1: background cutout (rembg), vocal isolation
# (Demucs), auto-reframe (OpenCV face track), long-to-shorts,
# object tracking (OpenCV CSRT/KCF). CPU-only; runtimes measured
# and returned — these tools are slow on CPU and say so.
# ============================================================

def _frame_pipe_in(path, width, height):
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-an",
         "-vf", f"scale={width}:{height}", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _frame_pipe_out(path, width, height, fps, preset="medium"):
    return subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
         *VCODEC, "-preset", preset, "-crf", "18", "-an", path],
        stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _mux_original_audio(video_temp, original, output_path):
    """Attach the original file's audio (re-encoded AAC) to a processed
    video; video stream copied (it is already our uniform encode)."""
    if _probe(original)["audio"]["codec"]:
        _run(["ffmpeg", "-y", "-v", "error", "-i", video_temp, "-i", original,
              "-map", "0:v", "-map", "1:a", "-c:v", "copy", *ACODEC,
              "-shortest", output_path])
    else:
        _run(["ffmpeg", "-y", "-v", "error", "-i", video_temp,
              "-f", "lavfi", "-i",
              "anullsrc=channel_layout=stereo:sample_rate=48000",
              "-map", "0:v", "-map", "1:a", "-c:v", "copy", *ACODEC,
              "-shortest", output_path])


_REMBG_SESSIONS = {}


@mcp.tool()
def remove_background(input_path: str, output_path: str, model: str = "u2net",
                      background_color: str = "black",
                      background_path: str = "",
                      preset: str = "medium") -> str:
    """AI background cutout (rembg/U2Net) frame by frame, composited over a
    solid color or a background image. model: 'u2net' (quality, ~170MB
    download), 'u2netp' (fast/small), 'isnet-general-use'. CPU: expect
    roughly 0.5-3 s/frame at 640px — keep clips short. Returns probe,
    frames processed and measured seconds/frame."""
    import time
    import numpy as np
    try:
        from PIL import Image
        from rembg import new_session, remove
    except ImportError as e:
        raise RuntimeError(
            f"remove_background needs heavy-AI dependencies ({e}). "
            "Install them with: bash scripts/setup-heavy.sh "
            "(installs torch/rembg into .venv-edit; several GB, slow on "
            "Codespace CPU). Core tools work without it.") from e
    info = _probe(input_path)
    w, h = info["video"]["width"], info["video"]["height"]
    fps = info["video"]["fps"] or 25
    if model not in _REMBG_SESSIONS:
        _REMBG_SESSIONS[model] = new_session(model)
    session = _REMBG_SESSIONS[model]
    if background_path:
        bg_img = Image.open(background_path).convert("RGB").resize((w, h))
    else:
        hexcol = background_color.lstrip("#")
        rgb = (tuple(int(hexcol[i:i + 2], 16) for i in (0, 2, 4))
               if len(hexcol) == 6 else (0, 0, 0))
        bg_img = Image.new("RGB", (w, h), rgb)
    tmp = tempfile.mktemp(suffix=".mp4", prefix="badix-cutout-")
    dec = _frame_pipe_in(input_path, w, h)
    enc = _frame_pipe_out(tmp, w, h, fps, preset)
    frame_bytes = w * h * 3
    count, t0 = 0, time.time()
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            img = Image.frombytes("RGB", (w, h), raw)
            cut = remove(img, session=session)  # RGBA
            comp = bg_img.copy()
            comp.paste(cut, (0, 0), cut)
            enc.stdin.write(comp.tobytes())
            count += 1
    finally:
        dec.stdout.close(); dec.wait()
        enc.stdin.close(); enc.wait()
    elapsed = time.time() - t0
    try:
        _mux_original_audio(tmp, input_path, output_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return json.dumps({
        "probe": _probe(output_path), "model": model,
        "frames_processed": count,
        "seconds_per_frame": round(elapsed / max(1, count), 3),
        "evidence_frame": _evidence_frame(
            output_path, info["duration_s"] / 2, output_path)})


@mcp.tool()
def isolate_vocals(input_path: str, output_vocals: str,
                   output_accompaniment: str = "",
                   model: str = "htdemucs") -> str:
    """AI vocal isolation (Demucs). Writes the vocals stem (and optionally
    the accompaniment = everything else). CPU: a 15s clip takes on the
    order of a minute; model downloads ~80MB on first use. Returns probes
    and measured runtime."""
    import time
    import numpy as np
    try:
        import torch
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
    except ImportError as e:
        raise RuntimeError(
            f"isolate_vocals needs heavy-AI dependencies ({e}). "
            "Install them with: bash scripts/setup-heavy.sh "
            "(installs torch/demucs into .venv-edit; several GB, slow on "
            "Codespace CPU). Core tools work without it.") from e
    t0 = time.time()
    demucs_model = get_model(model)
    demucs_model.cpu().eval()
    sr = demucs_model.samplerate
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", input_path, "-ac", "2", "-ar", str(sr),
         "-f", "f32le", "-"], capture_output=True, timeout=600)
    wav = np.frombuffer(p.stdout, dtype=np.float32).reshape(-1, 2).T.copy()
    if wav.shape[1] == 0:
        raise ValueError(f"no audio decoded from {input_path}")
    ref = wav.mean(0)
    wav_t = torch.from_numpy(wav)
    wav_t = (wav_t - ref.mean()) / (ref.std() + 1e-8)
    with torch.no_grad():
        sources = apply_model(demucs_model, wav_t[None], device="cpu",
                              shifts=0, split=True, overlap=0.25)[0]
    sources = sources * (ref.std() + 1e-8) + ref.mean()
    names = demucs_model.sources
    voc = sources[names.index("vocals")].numpy()
    result = {"model": model, "sources": names,
              "runtime_s": round(time.time() - t0, 1)}

    def save(stem, path):
        raw = np.clip(stem.T, -1, 1).astype(np.float32).tobytes()
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "f32le", "-ac", "2",
               "-ar", str(sr), "-i", "-"]
        if path.lower().endswith(".mp3"):
            cmd += ["-c:a", "libmp3lame", "-b:a", "192k"]
        elif path.lower().endswith(".wav"):
            cmd += ["-c:a", "pcm_s16le"]
        else:
            cmd += [*ACODEC]
        cmd += [path]
        subprocess.run(cmd, input=raw, check=True, timeout=300)
        return _probe(path)

    result["vocals"] = save(voc, output_vocals)
    if output_accompaniment:
        acc = sum(sources[i].numpy() for i, n in enumerate(names)
                  if n != "vocals")
        result["accompaniment"] = save(acc, output_accompaniment)
    return json.dumps(result)


@mcp.tool()
def auto_reframe(input_path: str, output_path: str, width: int = 1080,
                 height: int = 1920, method: str = "face",
                 preset: str = "medium") -> str:
    """Reframe to a new aspect (default 9:16). method 'face': OpenCV Haar
    face detection sampled every 0.5s, crop window follows the smoothed
    face centre (falls back to centre crop, and says so, if no face is
    found). method 'center': static centre crop. Returns probe + how many
    samples had a face."""
    import numpy as np
    info = _probe(input_path)
    sw, sh = info["video"]["width"], info["video"]["height"]
    fps = info["video"]["fps"] or 25
    dur = info["duration_s"]
    target_ratio = width / height
    if sw / sh > target_ratio:      # crop width, keep full height
        crop_w, crop_h = int(sh * target_ratio) // 2 * 2, sh
    else:                            # crop height, keep full width
        crop_w, crop_h = sw, int(sw / target_ratio) // 2 * 2
    centres, face_samples, total_samples = [], 0, 0
    if method == "face":
        import cv2
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        sample_w = 320
        sample_h = int(sh * sample_w / sw) // 2 * 2
        dec = _frame_pipe_in(input_path, sample_w, sample_h)
        frame_bytes = sample_w * sample_h * 3
        step = max(1, int(fps * 0.5))
        idx, last_cx = 0, 0.5
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            if idx % step == 0:
                total_samples += 1
                img = np.frombuffer(raw, dtype=np.uint8).reshape(
                    sample_h, sample_w, 3)
                gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
                faces = cascade.detectMultiScale(gray, 1.1, 5,
                                                 minSize=(30, 30))
                if len(faces):
                    face_samples += 1
                    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                    last_cx = (x + fw / 2) / sample_w
                centres.append((idx / fps, last_cx))
            idx += 1
        dec.stdout.close(); dec.wait()
    method_used = method
    if method == "face" and face_samples == 0:
        method_used = "center (no face found — fallback)"
    # smooth centres (moving average over neighbours)
    if centres:
        xs = [c for _, c in centres]
        smooth = []
        for i in range(len(xs)):
            lo, hi = max(0, i - 2), min(len(xs), i + 3)
            smooth.append(sum(xs[lo:hi]) / (hi - lo))
        centres = [(centres[i][0], smooth[i]) for i in range(len(centres))]

    def centre_x_at(t):
        if not centres:
            return 0.5
        if t <= centres[0][0]:
            return centres[0][1]
        for i in range(1, len(centres)):
            if t <= centres[i][0]:
                t0, c0 = centres[i - 1]
                t1, c1 = centres[i]
                return c0 + (c1 - c0) * (t - t0) / max(1e-6, t1 - t0)
        return centres[-1][1]

    tmp = tempfile.mktemp(suffix=".mp4", prefix="badix-reframe-")
    dec = _frame_pipe_in(input_path, sw, sh)
    enc = _frame_pipe_out(tmp, width, height, fps, preset)
    frame_bytes = sw * sh * 3
    idx = 0
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            img = np.frombuffer(raw, dtype=np.uint8).reshape(sh, sw, 3)
            cx = centre_x_at(idx / fps) * sw
            x0 = int(min(max(0, cx - crop_w / 2), sw - crop_w))
            y0 = (sh - crop_h) // 2
            crop = img[y0:y0 + crop_h, x0:x0 + crop_w]
            import cv2
            resized = cv2.resize(crop, (width, height),
                                 interpolation=cv2.INTER_LANCZOS4)
            enc.stdin.write(resized.tobytes())
            idx += 1
    finally:
        dec.stdout.close(); dec.wait()
        enc.stdin.close(); enc.wait()
    try:
        _mux_original_audio(tmp, input_path, output_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return json.dumps({
        "probe": _probe(output_path), "method_used": method_used,
        "face_samples": f"{face_samples}/{total_samples}",
        "crop_size": [crop_w, crop_h],
        "evidence_frame": _evidence_frame(output_path, dur / 2, output_path)})


@mcp.tool()
def long_to_shorts(input_path: str, output_dir: str, count: int = 3,
                   clip_s: float = 30.0, vertical: bool = True,
                   width: int = 720, height: int = 1280,
                   preset: str = "medium") -> str:
    """Cut the highest-energy moments of a long video into short clips
    (audio RMS energy per second, greedy non-overlapping top windows).
    vertical=True reframes each to 9:16 with blurred background.
    Returns the clip list with start/end and energy score."""
    import numpy as np
    info = _probe(input_path)
    dur = info["duration_s"]
    if dur < clip_s:
        raise ValueError(f"input {dur:.1f}s shorter than clip_s {clip_s}")
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", input_path, "-ac", "1", "-ar", "8000",
         "-f", "f32le", "-"], capture_output=True, timeout=900)
    x = np.frombuffer(p.stdout, dtype=np.float32)
    per_sec = []
    for s in range(int(dur)):
        seg = x[s * 8000:(s + 1) * 8000]
        per_sec.append(float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0)
    win = int(clip_s)
    scores = [(sum(per_sec[s:s + win]) / win, s)
              for s in range(0, int(dur) - win + 1)]
    scores.sort(reverse=True)
    chosen = []
    for score, s in scores:
        if all(abs(s - c) >= win for c in chosen):
            chosen.append(s)
        if len(chosen) >= count:
            break
    os.makedirs(output_dir, exist_ok=True)
    clips = []
    for i, s in enumerate(sorted(chosen), 1):
        raw = os.path.join(output_dir, f"short-{i}-raw.mp4")
        final = os.path.join(output_dir, f"short-{i}.mp4")
        extract_segment(input_path, float(s), float(s + win), raw, preset)
        if vertical:
            pad_blur_background(raw, final, width, height, 40.0, preset)
            os.unlink(raw)
        else:
            os.replace(raw, final)
        score = next(sc for sc, ss in scores if ss == s)
        clips.append({"path": final, "start_s": s, "end_s": s + win,
                      "energy_score": round(score, 4),
                      "probe": _probe(final)})
    return json.dumps({"clips": clips, "method": "audio RMS energy windows"})


@mcp.tool()
def track_object(input_path: str, output_path: str, bbox: list,
                 tracker: str = "csrt", draw_box: bool = True,
                 preset: str = "medium") -> str:
    """Track an object through a video (OpenCV CSRT/KCF). bbox =
    [x, y, w, h] of the object in the first frame (pixels). Draws the
    tracking box (optional) and returns sampled track points, success
    rate and final bbox."""
    import cv2
    import numpy as np
    info = _probe(input_path)
    w, h = info["video"]["width"], info["video"]["height"]
    fps = info["video"]["fps"] or 25
    makers = {"csrt": getattr(cv2, "TrackerCSRT_create", None),
              "kcf": getattr(cv2, "TrackerKCF_create", None)}
    if makers.get(tracker) is None:
        raise ValueError(f"tracker {tracker} unavailable in this OpenCV build")
    trk = makers[tracker]()
    tmp = tempfile.mktemp(suffix=".mp4", prefix="badix-track-")
    dec = _frame_pipe_in(input_path, w, h)
    enc = _frame_pipe_out(tmp, w, h, fps, preset)
    frame_bytes = w * h * 3
    idx, ok_count, points, cur = 0, 0, [], tuple(int(v) for v in bbox)
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).copy()
            if idx == 0:
                trk.init(img, cur)
                ok = True
            else:
                ok, cur = trk.update(img)
                cur = tuple(int(v) for v in cur)
            if ok:
                ok_count += 1
            if draw_box:
                x, y, bw, bh = cur
                cv2.rectangle(img, (x, y), (x + bw, y + bh), (0, 255, 0), 3)
                cv2.circle(img, (x + bw // 2, y + bh // 2), 5, (255, 0, 0), -1)
            if idx % max(1, int(fps // 2)) == 0:
                points.append({"t": round(idx / fps, 2),
                               "cx": cur[0] + cur[2] // 2,
                               "cy": cur[1] + cur[3] // 2, "ok": bool(ok)})
            enc.stdin.write(img.tobytes())
            idx += 1
    finally:
        dec.stdout.close(); dec.wait()
        enc.stdin.close(); enc.wait()
    try:
        _mux_original_audio(tmp, input_path, output_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return json.dumps({
        "probe": _probe(output_path), "tracker": tracker,
        "frames": idx, "tracked_ok": ok_count,
        "success_rate": round(ok_count / max(1, idx), 3),
        "final_bbox": list(cur), "track_points": points,
        "evidence_frame": _evidence_frame(
            output_path, info["duration_s"] - 0.3, output_path)})


# ============================================================
# Phase 5 — AI BATCH 2: voice cloning (XTTS), lip-sync (Wav2Lip),
# AI music (MusicGen), AI SFX (AudioGen), portrait effects
# (MediaPipe), relight (CLAHE). Heavy models run in an isolated
# .venv-ai via ai/ bridge scripts so they cannot break Phases 1-4.
# Every tool reports measured runtime; failures are reported with
# the exact error — output is never faked.
# ============================================================

_AI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai")
_AI_PYTHON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          ".venv-ai", "bin", "python")


def _ai_bridge(script, args, timeout=3600):
    if not os.path.exists(_AI_PYTHON):
        raise RuntimeError(
            "heavy-AI dependencies not installed (edit-tools/.venv-ai "
            "missing). Install them with: bash scripts/setup-heavy.sh "
            "(several GB of torch/TTS/mediapipe + model downloads; slow "
            "on Codespace CPU). Core tools work without it.")
    p = subprocess.run([_AI_PYTHON, os.path.join(_AI_DIR, script)] + args,
                       capture_output=True, text=True, timeout=timeout)
    last = ""
    for line in p.stdout.splitlines():
        if line.strip().startswith("{"):
            last = line.strip()
    if not last:
        raise RuntimeError(
            f"{script} produced no JSON (exit {p.returncode}): "
            f"{p.stderr[-600:]}")
    result = json.loads(last)
    if not result.get("ok"):
        raise RuntimeError(f"{script} failed: {result.get('error')}")
    return result


@mcp.tool()
def clone_voice(text: str, reference_audio: str, output_path: str,
                language: str = "en") -> str:
    """Clone a voice from a reference clip (XTTS v2) and speak `text`.
    Reference: 6-30s clean speech. Languages: en es fr de it pt pl tr ru
    nl cs ar zh-cn ja hu ko hi — Urdu is NOT supported by XTTS v2 (ar/hi
    closest). Model ~1.8GB download on first use; CPU synthesis is slow
    (measured runtime returned). XTTS license: CPML non-commercial."""
    r = _ai_bridge("voice_clone.py",
                   [text, reference_audio, output_path, language])
    return json.dumps({"probe": _probe(output_path), **r})


@mcp.tool()
def generate_music(prompt: str, output_path: str,
                   duration_s: float = 5.0) -> str:
    """Generate music from a text prompt (MusicGen-small, 300M).
    CPU: 5s of audio takes minutes (measured runtime returned).
    Model ~2GB download on first use. License: CC-BY-NC."""
    r = _ai_bridge("musicgen.py", [prompt, output_path, str(duration_s)])
    return json.dumps({"probe": _probe(output_path), **r})


@mcp.tool()
def generate_sfx(prompt: str, output_path: str,
                 duration_s: float = 5.0) -> str:
    """Generate a sound effect from a text prompt (AudioGen-medium via
    audiocraft). If audiocraft cannot run in this environment the exact
    error is returned — no substitute sound is produced."""
    r = _ai_bridge("audiogen.py", [prompt, output_path, str(duration_s)])
    return json.dumps({"probe": _probe(r["output"]), **r})


@mcp.tool()
def lip_sync(video_path: str, audio_path: str, output_path: str,
             checkpoint_path: str = "") -> str:
    """Lip-sync a talking-head video to new audio (Wav2Lip). Requires the
    Wav2Lip checkpoint (wav2lip_gan.pth) — pass checkpoint_path or place
    it at ai/checkpoints/wav2lip_gan.pth. If the checkpoint is missing
    the exact blocker is reported; nothing is faked."""
    ckpt = checkpoint_path or os.path.join(
        _AI_DIR, "checkpoints", "wav2lip_gan.pth")
    if not os.path.exists(ckpt):
        raise RuntimeError(
            f"Wav2Lip checkpoint not found at {ckpt}. The official "
            "checkpoint is distributed via Google Drive (no direct "
            "download); place wav2lip_gan.pth there or pass "
            "checkpoint_path. See PHASES-PROGRESS.md Phase 5 notes.")
    r = _ai_bridge("wav2lip.py", [video_path, audio_path, output_path, ckpt])
    return json.dumps({"probe": _probe(output_path), **r})


@mcp.tool()
def portrait_effect(input_path: str, output_path: str,
                    effect: str = "blur-bg", blur: float = 25.0,
                    preset: str = "medium") -> str:
    """MediaPipe selfie-segmentation portrait effects. effect: 'blur-bg'
    (person sharp, background blurred), 'replace-bg' (solid magenta bg),
    'beauty' (person region smoothed). Runs in .venv-ai bridge.
    Returns probe + evidence frame + measured runtime."""
    import time
    info = _probe(input_path)
    w, h = info["video"]["width"], info["video"]["height"]
    fps = info["video"]["fps"] or 25
    if not os.path.exists(_AI_PYTHON):
        raise RuntimeError(
            "portrait_effect needs heavy-AI dependencies "
            "(edit-tools/.venv-ai missing). Install them with: "
            "bash scripts/setup-heavy.sh. Core tools work without it.")
    tmp = tempfile.mktemp(suffix=".mp4", prefix="badix-portrait-")
    t0 = time.time()
    dec = _frame_pipe_in(input_path, w, h)
    bridge = subprocess.Popen(
        [_AI_PYTHON, os.path.join(_AI_DIR, "portrait.py"),
         str(w), str(h), effect, str(blur)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)
    enc = _frame_pipe_out(tmp, w, h, fps, preset)
    frame_bytes = w * h * 3
    count = 0

    def pump():
        nonlocal count
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            bridge.stdin.write(raw)
            count += 1
        bridge.stdin.close()

    import threading
    th = threading.Thread(target=pump, daemon=True)
    th.start()
    try:
        while True:
            raw = bridge.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            enc.stdin.write(raw)
    finally:
        th.join(timeout=60)
        dec.stdout.close(); dec.wait()
        bridge.wait(timeout=120)
        enc.stdin.close(); enc.wait()
    if bridge.returncode != 0 or count == 0:
        raise RuntimeError(
            f"portrait bridge failed (exit {bridge.returncode}, "
            f"frames in {count})")
    try:
        _mux_original_audio(tmp, input_path, output_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return json.dumps({
        "probe": _probe(output_path), "effect": effect,
        "frames_processed": count,
        "runtime_s": round(time.time() - t0, 1),
        "evidence_frame": _evidence_frame(
            output_path, info["duration_s"] / 2, output_path)})


@mcp.tool()
def relight_video(input_path: str, output_path: str, strength: float = 1.0,
                  preset: str = "medium") -> str:
    """Basic relight: CLAHE contrast-limited histogram equalisation on the
    L channel (LAB) + gentle gamma lift. Lifts dark footage without
    blowing highlights. strength 0..2 (1 = default). Returns probe +
    measured mean luma before/after + frame."""
    import cv2
    import numpy as np
    info = _probe(input_path)
    w, h = info["video"]["width"], info["video"]["height"]
    fps = info["video"]["fps"] or 25
    mid = info["duration_s"] / 2
    _, luma_before = _frame_md5(input_path, mid)
    clahe = cv2.createCLAHE(clipLimit=2.0 * strength, tileGridSize=(8, 8))
    gamma = 1.0 / (1.0 + 0.25 * strength)
    lut = np.array([((i / 255.0) ** gamma) * 255 for i in range(256)],
                   dtype=np.uint8)
    tmp = tempfile.mktemp(suffix=".mp4", prefix="badix-relight-")
    dec = _frame_pipe_in(input_path, w, h)
    enc = _frame_pipe_out(tmp, w, h, fps, preset)
    frame_bytes = w * h * 3
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
            lab = cv2.cvtColor(img, cv2.COLOR_RGB2LAB)
            lab[:, :, 0] = clahe.apply(lab[:, :, 0])
            out = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
            out = cv2.LUT(out, lut)
            enc.stdin.write(out.tobytes())
    finally:
        dec.stdout.close(); dec.wait()
        enc.stdin.close(); enc.wait()
    try:
        _mux_original_audio(tmp, input_path, output_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    _, luma_after = _frame_md5(output_path, mid)
    return json.dumps({
        "probe": _probe(output_path), "strength": strength,
        "mean_luma_before": luma_before, "mean_luma_after": luma_after,
        "evidence_frame": _evidence_frame(output_path, mid, output_path)})


if __name__ == "__main__":
    # Phase 6: stdio (Claude Code, default) or HTTP/SSE (Codespace ->
    # Claude.ai custom connector). Usage:
    #   python server.py                      # stdio
    #   python server.py --transport http --port 8000
    #   python server.py --transport sse  --port 8000
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default=os.environ.get(
        "BADIX_EDIT_TRANSPORT", "stdio"),
        choices=["stdio", "http", "sse"])
    ap.add_argument("--host", default=os.environ.get("BADIX_EDIT_HOST",
                                                     "127.0.0.1"))
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("BADIX_EDIT_PORT", "8000")))
    args = ap.parse_args()
    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http" if args.transport == "http"
                else "sse")
