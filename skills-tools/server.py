#!/usr/bin/env python3
"""badix-skills — HyperFrames / Soundbox / Earshot ke APNE version (MCP, stdio).

User order 2026-12-13/14: teeno repo skills ke apne version khud code karke
combined MCP mein add karo. Koi third-party code install/copy nahi hua —
ye saara code isi repo ke liye likha gaya hai, sirf ffmpeg/ffprobe aur
Python stdlib (+ optional Pillow / faster-whisper jo edit-tools ki
requirements mein pehle se hain) istemal hota hai.

Teeno skill-sets:
  1. HyperFrames (apna version) — HTML/CSS-style animation ko video
     frames mein render karna. Yahan ek chhota sa scene-spec (JSON)
     renderer hai: text/shape/image layers, keyframe animation
     (x/y/scale/opacity/rotation, easing), har frame Pillow se draw,
     phir ffmpeg se mp4. Browser/Chromium ki zaroorat nahi.
       hyperframes_render   scene JSON -> mp4 (verify: ffprobe)
       hyperframes_preview  scene ka aik frame PNG (time par)
       hyperframes_templates tayyar scene templates ki list + misaal
  2. Soundbox (apna version) — SFX/music library search + mix.
     Library folders scan, naam/tag search, ffprobe metadata, aur
     ffmpeg se sounds ko timeline par mix/duck karke aik track banana.
       soundbox_list     library scan (duration/format ke saath)
       soundbox_search   keyword se sounds dhoondo
       soundbox_mix      sounds ko diye gaye waqton par mix karo
       soundbox_probe    aik audio file ki tafseel (loudness samet)
  3. Earshot (apna version) — audio transcription + caption timing.
     faster-whisper (edit-tools dep) se word-level timestamps, SRT/VTT
     banana, captions ko timing ke hisaab se check/align karna.
       earshot_transcribe  audio/video -> transcript + word timings
       earshot_captions    transcript -> SRT/VTT file
       earshot_align       maujooda SRT ko audio se dobara align/check

Env:
  SOUNDBOX_DIRS   colon-separated library folders
                  (default: ~/workspace/sfx-library, ./sfx-library,
                   ~/sfx-library — jo maujood hon)
  EARSHOT_MODEL   faster-whisper model (default: small)
"""
import json
import math
import os
import re
import shutil
import subprocess
import tempfile

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("badix-skills")

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac", ".opus"}


def _run(cmd, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def _run_bytes(cmd, timeout=600):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")


def _ffprobe(path):
    code, out, err = _run([
        "ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", path], timeout=60)
    if code != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {err.strip()[:300]}")
    return json.loads(out)


def _probe_summary(path):
    info = _ffprobe(path)
    fmt = info.get("format", {})
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    out = {
        "path": os.path.abspath(path),
        "duration_s": round(float(fmt.get("duration", 0)), 3),
        "size_bytes": int(fmt.get("size", 0)),
        "format": fmt.get("format_name"),
    }
    if v:
        out["video"] = {
            "codec": v.get("codec_name"),
            "width": v.get("width"), "height": v.get("height"),
            "fps": v.get("avg_frame_rate"),
        }
    if a:
        out["audio"] = {
            "codec": a.get("codec_name"),
            "sample_rate": a.get("sample_rate"),
            "channels": a.get("channels"),
        }
    return out


# ══════════════════════════════════════════════════════════════════════
# 1) HYPERFRAMES (apna version) — scene-spec animation renderer
# ══════════════════════════════════════════════════════════════════════
# Scene JSON:
# {
#   "width": 1920, "height": 1080, "fps": 30, "duration": 5,
#   "background": "#0B0E33"  (ya {"gradient": ["#151A66", "#0B0E33"]}),
#   "layers": [
#     {"type": "text", "text": "TOP STORY", "x": 960, "y": 540,
#      "size": 120, "color": "#FFFFFF", "align": "center",
#      "font": "/path/to/font.ttf" (optional),
#      "animate": [{"t": 0, "opacity": 0, "y": 640},
#                  {"t": 0.6, "opacity": 1, "y": 540, "ease": "out"}]},
#     {"type": "rect", "x": 100, "y": 900, "w": 600, "h": 90,
#      "color": "#FF7A1A", "radius": 12, "animate": [...]},
#     {"type": "circle", "x": 960, "y": 400, "r": 80, "color": "#1EC8F0"},
#     {"type": "image", "path": "logo.png", "x": 960, "y": 300, "w": 400}
#   ]
# }
# x/y layer ke CENTER hain. animate keyframes mein x/y/scale/opacity/
# rotation badal sakte hain; ease: linear|in|out|inout.

def _hex_rgba(value, opacity=1.0):
    value = str(value).lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    return (r, g, b, int(255 * max(0.0, min(1.0, opacity))))


def _ease(name, p):
    p = max(0.0, min(1.0, p))
    if name == "in":
        return p * p
    if name == "out":
        return 1 - (1 - p) ** 2
    if name == "inout":
        return p * p * (3 - 2 * p)
    return p


def _layer_state(layer, t):
    """Layer ki haalat waqt t par (keyframes interpolate karke)."""
    state = {
        "x": float(layer.get("x", 0)), "y": float(layer.get("y", 0)),
        "scale": float(layer.get("scale", 1.0)),
        "opacity": float(layer.get("opacity", 1.0)),
        "rotation": float(layer.get("rotation", 0.0)),
    }
    keys = sorted(layer.get("animate") or [], key=lambda k: k.get("t", 0))
    if not keys:
        return state
    # Pehle keyframe se pehle: pehli haalat; aakhri ke baad: aakhri haalat.
    def snap(k):
        s = dict(state)
        for f in state:
            if f in k:
                s[f] = float(k[f])
        return s
    if t <= keys[0].get("t", 0):
        return snap(keys[0])
    if t >= keys[-1].get("t", 0):
        return snap(keys[-1])
    for a, b in zip(keys, keys[1:]):
        ta, tb = float(a.get("t", 0)), float(b.get("t", 0))
        if ta <= t <= tb:
            p = 0.0 if tb == ta else (t - ta) / (tb - ta)
            p = _ease(b.get("ease", a.get("ease", "linear")), p)
            sa, sb = snap(a), snap(b)
            return {f: sa[f] + (sb[f] - sa[f]) * p for f in state}
    return state


_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def _font(size, path=None):
    from PIL import ImageFont
    for cand in [path] + _FONT_CANDIDATES:
        if cand and os.path.exists(cand):
            try:
                return ImageFont.truetype(cand, int(size))
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=int(size))
    except TypeError:
        return ImageFont.load_default()


def _render_frame(scene, t):
    from PIL import Image, ImageDraw
    w, h = int(scene.get("width", 1920)), int(scene.get("height", 1080))
    bg = scene.get("background", "#000000")
    if isinstance(bg, dict) and bg.get("gradient"):
        top = _hex_rgba(bg["gradient"][0])[:3]
        bottom = _hex_rgba(bg["gradient"][1])[:3]
        img = Image.new("RGB", (1, h))
        for y in range(h):
            p = y / max(1, h - 1)
            img.putpixel((0, y), tuple(
                int(top[i] + (bottom[i] - top[i]) * p) for i in range(3)))
        img = img.resize((w, h)).convert("RGBA")
    else:
        img = Image.new("RGBA", (w, h), _hex_rgba(bg))
    for layer in scene.get("layers", []):
        st = _layer_state(layer, t)
        if st["opacity"] <= 0.003:
            continue
        kind = layer.get("type", "text")
        # Har layer apni transparent surface par, phir rotate/scale/composite.
        surf = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(surf)
        cx, cy, s = st["x"], st["y"], st["scale"]
        color = _hex_rgba(layer.get("color", "#FFFFFF"), st["opacity"])
        if kind == "text":
            size = float(layer.get("size", 64)) * s
            font = _font(size, layer.get("font"))
            text = str(layer.get("text", ""))
            bbox = d.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            align = layer.get("align", "center")
            x = cx - tw / 2 if align == "center" else (
                cx if align == "left" else cx - tw)
            stroke = int(layer.get("stroke_width", 0))
            d.text((x - bbox[0], cy - th / 2 - bbox[1]), text, font=font,
                   fill=color, stroke_width=stroke,
                   stroke_fill=_hex_rgba(layer.get("stroke_color", "#000000"),
                                         st["opacity"]) if stroke else None)
        elif kind == "rect":
            lw = float(layer.get("w", 200)) * s
            lh = float(layer.get("h", 100)) * s
            radius = float(layer.get("radius", 0)) * s
            box = [cx - lw / 2, cy - lh / 2, cx + lw / 2, cy + lh / 2]
            if radius > 0:
                d.rounded_rectangle(box, radius=radius, fill=color)
            else:
                d.rectangle(box, fill=color)
        elif kind == "circle":
            r = float(layer.get("r", 60)) * s
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
        elif kind == "line":
            lw = float(layer.get("w", 400)) * s
            lh = max(1.0, float(layer.get("h", 6)) * s)
            d.rectangle([cx - lw / 2, cy - lh / 2, cx + lw / 2, cy + lh / 2],
                        fill=color)
        elif kind == "image":
            path = layer.get("path", "")
            if not os.path.exists(path):
                raise RuntimeError(f"image layer file not found: {path}")
            pic = Image.open(path).convert("RGBA")
            target_w = float(layer.get("w", pic.width)) * s
            ratio = target_w / pic.width
            pic = pic.resize((max(1, int(target_w)),
                              max(1, int(pic.height * ratio))))
            if st["opacity"] < 1.0:
                alpha = pic.getchannel("A").point(
                    lambda a: int(a * st["opacity"]))
                pic.putalpha(alpha)
            surf.alpha_composite(
                pic, (int(cx - pic.width / 2), int(cy - pic.height / 2)))
        else:
            raise RuntimeError(f"unknown layer type: {kind}")
        if st["rotation"]:
            surf = surf.rotate(st["rotation"], resample=Image.BICUBIC,
                               center=(cx, cy))
        img.alpha_composite(surf)
    return img.convert("RGB")


def _load_scene(scene_json, scene_path):
    if scene_path:
        with open(scene_path, encoding="utf-8") as f:
            return json.load(f)
    if scene_json:
        return json.loads(scene_json) if isinstance(scene_json, str) else scene_json
    raise RuntimeError("scene_json ya scene_path mein se aik lazmi hai")


@mcp.tool()
def hyperframes_render(output_path: str, scene_json: str = "",
                       scene_path: str = "", audio_path: str = "") -> str:
    """HyperFrames (apna version): animated scene ko video mein render karo.

    Scene JSON: width/height/fps/duration/background + layers
    (text/rect/circle/line/image), har layer par keyframe animate
    (t, x, y, scale, opacity, rotation, ease linear|in|out|inout).
    x/y layer ke center hain. audio_path diya jaye to woh audio mux ho
    jata hai. Output mp4 (H.264) + ffprobe verification wapas milti hai.
    """
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return json.dumps({"error": "Pillow installed nahi — "
                           "pip install pillow (edit-tools requirements "
                           "mein shamil hai, setup.sh chalaein)"})
    scene = _load_scene(scene_json, scene_path)
    fps = int(scene.get("fps", 30))
    duration = float(scene.get("duration", 5))
    frames = max(1, int(round(fps * duration)))
    out = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hyperframes-") as tmp:
        for i in range(frames):
            frame = _render_frame(scene, i / fps)
            frame.save(os.path.join(tmp, f"f{i:05d}.png"))
        cmd = ["ffmpeg", "-v", "error", "-y", "-framerate", str(fps),
               "-i", os.path.join(tmp, "f%05d.png")]
        if audio_path:
            cmd += ["-i", audio_path, "-map", "0:v", "-map", "1:a",
                    "-c:a", "aac", "-shortest"]
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-r", str(fps), out]
        code, _, err = _run(cmd, timeout=1200)
        if code != 0:
            return json.dumps({"error": f"ffmpeg render failed: {err.strip()[:400]}"})
    result = _probe_summary(out)
    result.update({"frames_rendered": frames, "fps": fps,
                   "scene_duration_s": duration})
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def hyperframes_preview(output_path: str, at_seconds: float = 0.0,
                        scene_json: str = "", scene_path: str = "") -> str:
    """HyperFrames: scene ka aik frame PNG banao (render se pehle check)."""
    scene = _load_scene(scene_json, scene_path)
    frame = _render_frame(scene, float(at_seconds))
    out = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    frame.save(out)
    return json.dumps({"path": out, "at_seconds": at_seconds,
                       "width": frame.width, "height": frame.height,
                       "size_bytes": os.path.getsize(out)})


@mcp.tool()
def hyperframes_templates() -> str:
    """HyperFrames: tayyar scene templates (copy karke edit kar lein)."""
    templates = {
        "top_story_intro": {
            "width": 1920, "height": 1080, "fps": 30, "duration": 3,
            "background": {"gradient": ["#151A66", "#0B0E33"]},
            "layers": [
                {"type": "rect", "x": 960, "y": 540, "w": 900, "h": 170,
                 "color": "#FF7A1A", "radius": 16,
                 "animate": [{"t": 0, "scale": 0.6, "opacity": 0},
                             {"t": 0.5, "scale": 1, "opacity": 1,
                              "ease": "out"}]},
                {"type": "text", "text": "TOP STORY", "x": 960, "y": 540,
                 "size": 110, "color": "#FFFFFF",
                 "animate": [{"t": 0.2, "opacity": 0, "y": 600},
                             {"t": 0.8, "opacity": 1, "y": 540,
                              "ease": "out"}]},
            ],
        },
        "lower_third": {
            "width": 1920, "height": 1080, "fps": 30, "duration": 4,
            "background": "#000000",
            "layers": [
                {"type": "rect", "x": 640, "y": 930, "w": 1120, "h": 130,
                 "color": "#FFFFFF",
                 "animate": [{"t": 0, "x": -600}, {"t": 0.6, "x": 640,
                                                  "ease": "out"}]},
                {"type": "text", "text": "Headline yahan likhein",
                 "x": 640, "y": 930, "size": 56, "color": "#111111",
                 "animate": [{"t": 0.3, "opacity": 0},
                             {"t": 0.9, "opacity": 1}]},
            ],
        },
        "title_card": {
            "width": 1920, "height": 1080, "fps": 30, "duration": 4,
            "background": {"gradient": ["#0B0E33", "#000000"]},
            "layers": [
                {"type": "text", "text": "Video Title", "x": 960, "y": 480,
                 "size": 130, "color": "#FFFFFF",
                 "animate": [{"t": 0, "opacity": 0, "scale": 0.9},
                             {"t": 0.8, "opacity": 1, "scale": 1,
                              "ease": "out"}]},
                {"type": "line", "x": 960, "y": 600, "w": 500, "h": 8,
                 "color": "#FF7A1A",
                 "animate": [{"t": 0.5, "scale": 0},
                             {"t": 1.1, "scale": 1, "ease": "out"}]},
            ],
        },
    }
    return json.dumps({"templates": templates,
                       "note": "scene_json mein template copy karke text/"
                               "rang/waqt badal lein; x/y layer ke center "
                               "hain; ease: linear|in|out|inout"},
                      ensure_ascii=False)


# ══════════════════════════════════════════════════════════════════════
# 2) SOUNDBOX (apna version) — SFX/music library search + mix
# ══════════════════════════════════════════════════════════════════════

def _soundbox_dirs(extra=""):
    dirs = []
    if extra:
        dirs += [d for d in extra.split(":") if d]
    env = os.environ.get("SOUNDBOX_DIRS", "")
    if env:
        dirs += [d for d in env.split(":") if d]
    dirs += ["~/workspace/sfx-library", "./sfx-library", "~/sfx-library",
             os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "sfx-library")]
    seen, out = set(), []
    for d in dirs:
        p = os.path.abspath(os.path.expanduser(d))
        if p not in seen and os.path.isdir(p):
            seen.add(p)
            out.append(p)
    return out


def _soundbox_scan(extra=""):
    files = []
    for base in _soundbox_dirs(extra):
        for root, _dirs, names in os.walk(base):
            for name in sorted(names):
                if os.path.splitext(name)[1].lower() in AUDIO_EXTS:
                    files.append(os.path.join(root, name))
    return files


@mcp.tool()
def soundbox_list(library_dirs: str = "", limit: int = 100) -> str:
    """Soundbox (apna version): SFX/music library ki list duration ke saath.

    library_dirs colon-separated extra folders (optional). Default
    folders: SOUNDBOX_DIRS env, ~/workspace/sfx-library, ./sfx-library.
    """
    dirs = _soundbox_dirs(library_dirs)
    if not dirs:
        return json.dumps({"error": "koi library folder nahi mila — "
                           "library_dirs dein ya SOUNDBOX_DIRS set karein",
                           "searched": ["~/workspace/sfx-library",
                                        "./sfx-library", "~/sfx-library"]})
    sounds = []
    for path in _soundbox_scan(library_dirs)[:max(1, limit)]:
        try:
            info = _probe_summary(path)
            sounds.append({"name": os.path.basename(path),
                           "path": path,
                           "duration_s": info["duration_s"],
                           "format": info["format"]})
        except Exception as exc:
            sounds.append({"name": os.path.basename(path), "path": path,
                           "error": str(exc)[:200]})
    return json.dumps({"library_dirs": dirs, "count": len(sounds),
                       "sounds": sounds}, ensure_ascii=False)


@mcp.tool()
def soundbox_search(query: str, library_dirs: str = "") -> str:
    """Soundbox: naam ke keyword se sounds dhoondo (masalan 'bass', 'pop')."""
    q = query.lower().strip()
    hits = []
    for path in _soundbox_scan(library_dirs):
        name = os.path.basename(path)
        if q in name.lower():
            try:
                dur = _probe_summary(path)["duration_s"]
            except Exception:
                dur = None
            hits.append({"name": name, "path": path, "duration_s": dur})
    return json.dumps({"query": query, "count": len(hits), "hits": hits},
                      ensure_ascii=False)


@mcp.tool()
def soundbox_mix(output_path: str, placements_json: str,
                 base_audio: str = "", duration_s: float = 0.0) -> str:
    """Soundbox: sounds ko timeline par mix karke aik audio track banao.

    placements_json: [{"path": "...", "at": 1.5, "gain_db": -6}, ...]
    base_audio diya jaye to sounds us ke upar mix hote hain (base ki
    lambai rehti hai); warna duration_s ya aakhri sound ke end tak
    khamoshi par mix banta hai. Output wav/mp3 (extension se).
    """
    placements = json.loads(placements_json)
    if not placements:
        return json.dumps({"error": "placements_json khali hai"})
    for p in placements:
        if not os.path.exists(p["path"]):
            return json.dumps({"error": f"file nahi mili: {p['path']}"})
    if base_audio and not os.path.exists(base_audio):
        return json.dumps({"error": f"base_audio nahi mili: {base_audio}"})
    out = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    inputs, filters, labels = [], [], []
    idx = 0
    if base_audio:
        inputs += ["-i", base_audio]
        filters.append("[0:a]anull[base]")
        labels.append("[base]")
        idx = 1
    total = float(duration_s)
    for p in placements:
        inputs += ["-i", p["path"]]
        at_ms = int(float(p.get("at", 0)) * 1000)
        gain = float(p.get("gain_db", 0))
        label = f"[s{idx}]"
        filters.append(
            f"[{idx}:a]adelay={at_ms}|{at_ms},volume={gain}dB{label}")
        labels.append(label)
        try:
            end = float(p.get("at", 0)) + _probe_summary(p["path"])["duration_s"]
            total = max(total, end)
        except Exception:
            pass
        idx += 1
    mix = (f"{''.join(labels)}amix=inputs={len(labels)}"
           f":duration={'first' if base_audio else 'longest'}"
           f":dropout_transition=0,alimiter=limit=0.95[out]")
    filters.append(mix)
    cmd = ["ffmpeg", "-v", "error", "-y"] + inputs + [
        "-filter_complex", ";".join(filters), "-map", "[out]"]
    if not base_audio and total > 0:
        cmd += ["-t", f"{total:.3f}"]
    cmd += [out]
    code, _, err = _run(cmd, timeout=600)
    if code != 0:
        return json.dumps({"error": f"ffmpeg mix failed: {err.strip()[:400]}"})
    result = _probe_summary(out)
    result["placements"] = len(placements)
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def soundbox_probe(path: str) -> str:
    """Soundbox: aik audio file ki tafseel — duration, format, loudness."""
    if not os.path.exists(path):
        return json.dumps({"error": f"file nahi mili: {path}"})
    result = _probe_summary(path)
    code, _out, err = _run([
        "ffmpeg", "-i", path, "-af", "loudnorm=print_format=json",
        "-f", "null", "-"], timeout=300)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    if m:
        try:
            loud = json.loads(m.group(0))
            result["loudness"] = {
                "integrated_lufs": loud.get("input_i"),
                "true_peak_dbtp": loud.get("input_tp"),
                "loudness_range_lu": loud.get("input_lra"),
            }
        except Exception:
            pass
    return json.dumps(result, ensure_ascii=False)


# ══════════════════════════════════════════════════════════════════════
# 3) EARSHOT (apna version) — transcription + caption timing
# ══════════════════════════════════════════════════════════════════════

def _whisper_model(model_name=""):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError(
            "faster-whisper installed nahi — edit-tools requirements "
            "mein hai; scripts/setup.sh chalaein (pip install "
            "faster-whisper)")
    name = model_name or os.environ.get("EARSHOT_MODEL", "small")
    return WhisperModel(name, device="cpu", compute_type="int8")


def _transcribe(path, language="", model_name=""):
    if not os.path.exists(path):
        raise RuntimeError(f"file nahi mili: {path}")
    model = _whisper_model(model_name)
    # Audio ffmpeg se 16kHz mono float32 mein decode karke numpy array
    # dete hain — faster-whisper ka PyAV decoder kuch versions mein
    # metadata_errors bug deta hai, ye route us se bachta hai.
    code, raw, err = _run_bytes([
        "ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1",
        "-ar", "16000", "-f", "f32le", "-"], timeout=600)
    if code != 0 or not raw:
        raise RuntimeError(f"ffmpeg audio decode failed: {err[:300]}")
    import numpy as np
    audio = np.frombuffer(raw, dtype=np.float32).copy()
    segments, info = model.transcribe(
        audio, language=language or None, word_timestamps=True,
        vad_filter=True)
    out_segments = []
    for seg in segments:
        words = [{"word": w.word.strip(),
                  "start": round(w.start, 3), "end": round(w.end, 3)}
                 for w in (seg.words or [])]
        out_segments.append({
            "start": round(seg.start, 3), "end": round(seg.end, 3),
            "text": seg.text.strip(), "words": words})
    return {
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration_s": round(info.duration, 3),
        "segments": out_segments,
        "full_text": " ".join(s["text"] for s in out_segments).strip(),
    }


@mcp.tool()
def earshot_transcribe(path: str, language: str = "",
                       model: str = "") -> str:
    """Earshot (apna version): audio/video ki transcription word timings ke saath.

    language: 'ur'/'en' waghera (khali = auto-detect). model:
    faster-whisper model naam (default EARSHOT_MODEL ya 'small').
    """
    try:
        result = _transcribe(path, language, model)
    except RuntimeError as exc:
        return json.dumps({"error": str(exc)})
    result["path"] = os.path.abspath(path)
    return json.dumps(result, ensure_ascii=False)


def _srt_time(seconds, sep=","):
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _caption_cues(segments, max_chars=42, max_duration=4.0):
    """Word timings se chhoti caption cues banao (phrase-by-phrase)."""
    cues = []
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            if seg.get("text"):
                cues.append({"start": seg["start"], "end": seg["end"],
                             "text": seg["text"]})
            continue
        cur, cur_start, cur_end = [], None, None
        for w in words:
            text = " ".join(cur + [w["word"]])
            if cur and (len(text) > max_chars
                        or w["end"] - cur_start > max_duration):
                cues.append({"start": cur_start, "end": cur_end,
                             "text": " ".join(cur)})
                cur, cur_start = [], None
            if cur_start is None:
                cur_start = w["start"]
            cur.append(w["word"])
            cur_end = w["end"]
        if cur:
            cues.append({"start": cur_start, "end": cur_end,
                         "text": " ".join(cur)})
    return cues


@mcp.tool()
def earshot_captions(path: str, output_path: str, fmt: str = "srt",
                     language: str = "", model: str = "",
                     max_chars: int = 42) -> str:
    """Earshot: audio/video se SRT/VTT captions banao (word-timing based).

    fmt: 'srt' ya 'vtt'. Captions chhoti phrase cues mein banti hain
    (max_chars har cue), voice ke saath sync.
    """
    try:
        result = _transcribe(path, language, model)
    except RuntimeError as exc:
        return json.dumps({"error": str(exc)})
    cues = _caption_cues(result["segments"], max_chars=max_chars)
    out = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    lines = []
    if fmt.lower() == "vtt":
        lines.append("WEBVTT\n")
        for c in cues:
            lines.append(f"{_srt_time(c['start'], '.')} --> "
                         f"{_srt_time(c['end'], '.')}\n{c['text']}\n")
    else:
        for i, c in enumerate(cues, 1):
            lines.append(f"{i}\n{_srt_time(c['start'])} --> "
                         f"{_srt_time(c['end'])}\n{c['text']}\n")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return json.dumps({"path": out, "format": fmt.lower(),
                       "cues": len(cues), "language": result["language"],
                       "duration_s": result["duration_s"]},
                      ensure_ascii=False)


@mcp.tool()
def earshot_align(srt_path: str, audio_path: str, language: str = "",
                  model: str = "") -> str:
    """Earshot: maujooda SRT ki timing audio se check karo.

    Audio dobara transcribe karke har SRT cue ka text transcript mein
    dhoondhta hai aur batata hai ke cue ka waqt asal bolne ke waqt se
    kitna aage/peeche hai (drift). File change nahi hoti — report milti hai.
    """
    if not os.path.exists(srt_path):
        return json.dumps({"error": f"SRT nahi mili: {srt_path}"})
    text = open(srt_path, encoding="utf-8").read()
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        m = re.search(
            r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*"
            r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", block)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        body = block[m.end():].strip().replace("\n", " ")
        cues.append({"start": start, "end": end, "text": body})
    try:
        result = _transcribe(audio_path, language, model)
    except RuntimeError as exc:
        return json.dumps({"error": str(exc)})
    words = [w for seg in result["segments"] for w in seg.get("words", [])]
    report = []
    for cue in cues:
        first = cue["text"].split()[0].strip(".,!?؟۔").lower() if cue["text"] else ""
        match = None
        for w in words:
            if w["word"].strip(".,!?؟۔").lower() == first:
                if match is None or abs(w["start"] - cue["start"]) < abs(
                        match["start"] - cue["start"]):
                    match = w
        report.append({
            "cue_start": round(cue["start"], 3),
            "cue_end": round(cue["end"], 3),
            "text": cue["text"][:80],
            "spoken_start": match["start"] if match else None,
            "drift_s": round(match["start"] - cue["start"], 3)
            if match else None,
        })
    drifts = [abs(r["drift_s"]) for r in report if r["drift_s"] is not None]
    return json.dumps({
        "srt": os.path.abspath(srt_path), "cues": len(cues),
        "matched": len(drifts),
        "mean_abs_drift_s": round(sum(drifts) / len(drifts), 3) if drifts else None,
        "max_abs_drift_s": round(max(drifts), 3) if drifts else None,
        "report": report}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
