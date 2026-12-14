# badix-combined-mcp — دونوں صلاحیتیں، ایک کنیکٹر

**Roman Urdu:** Ye repo dono projects ki saari capabilities ko **aik hi MCP
server** mein jor deta hai, taake Claude ke **aik hi custom connector**
(Free plan mein sirf aik jagah hoti hai) se dono tool sets mil jayen:

1. **FreeLLMAPI / GitHub MCP tools (13)** — `ask_freellmapi`, `healthcheck`,
   `list_models`, `provider_health`, `provider_list`, `usage_summary`,
   `routing_info`, `set_routing_strategy`, `cache_stats`, `clear_cache`,
   `compression_stats`, `quota_outlook`, `web_search`.
   Ye tools asal FreeLLMAPI gateway ko forward hote hain — naam, behaviour
   aur auth (unified API key) bilkul waisay hi rehte hain.
2. **badix-edit video editing tools (40 — saare)** — cut/join/convert,
   frame grab, contact sheet, motion verify, Urdu text overlay (ASS),
   captions (Whisper + burn), voice effect, music ducking, loudness,
   denoise, beat markers, transitions, filters, color grade, chroma key,
   mask, blend, speed, reverse, zoom/pan, blur-pad, stabilize,
   auto-reframe, long-to-shorts, object tracking, relight.

3. **Blender 3D tools (25)** — `blender_status`, `blender_new_scene`,
   `blender_scene_info`, `blender_object_info`, `blender_add_object`,
   `blender_add_house`, `blender_add_text`, `blender_transform_object`,
   `blender_delete_object`, `blender_duplicate_object`,
   `blender_set_material`, `blender_add_light`, `blender_set_camera`,
   `blender_set_world`, `blender_set_render_settings`,
   `blender_render_image`, `blender_look`, `blender_render_animation`,
   `blender_animate_object`, `blender_execute_code`, `blender_save_copy`,
   `blender_export_model`, `blender_import_model`, `blender_search_assets`,
   `blender_import_hdri`. Headless Blender (`--background --python`),
   state `.blend` files mein. Claude directory ka Blender connector
   desktop-only hai, is liye ye tools yahin hain (user order 2026-12-12).
   Install: `bash scripts/setup-blender.sh` (Blender 4.2 LTS + libEGL);
   libEGL na ho to render khud Cycles CPU par fallback kar jata hai.

4. **Skills tools (10) — HyperFrames / Soundbox / Earshot ke apne
   version** (user order 2026-12-13/14; koi third-party code install/
   copy nahi, saara code `skills-tools/server.py` mein khud likha):
   - HyperFrames: `hyperframes_templates`, `hyperframes_preview`,
     `hyperframes_render` — scene JSON (text/rect/circle/line/image
     layers + keyframe animation, easing) se animated mp4 render,
     browser ke baghair (Pillow + ffmpeg).
   - Soundbox: `soundbox_list`, `soundbox_search`, `soundbox_probe`,
     `soundbox_mix` — SFX/music library scan/search, loudness probe,
     sounds ko timeline par gain ke saath mix (base audio ke upar bhi).
     Library folders: `SOUNDBOX_DIRS` env ya `~/workspace/sfx-library`.
   - Earshot: `earshot_transcribe`, `earshot_captions`,
     `earshot_align` — faster-whisper word-level timings, SRT/VTT
     phrase captions, maujooda SRT ki drift check.
   Deps edit-tools requirements mein shamil hain (+Pillow).

**Heavy-AI tools bhi shamil hain (7):** `remove_background`,
`isolate_vocals`, `clone_voice`, `generate_music`, `generate_sfx`,
`lip_sync`, `portrait_effect`. Ye tools list mein hamesha nazar aate
hain; chalane ke liye optional `bash scripts/setup-heavy.sh` chalana
hoga (kai GB downloads, Codespace CPU par slow; `generate_sfx` shared
CPU par mukammal nahi hua tha aur imandari se error deta hai;
`lip_sync` ko `wav2lip_gan.pth` checkpoint bhi chahiye). Heavy install
ke baghair ye tools saaf missing-dependencies error dete hain — core
tools par koi asar nahi.

## Architecture

```
Claude.ai custom connector
        │  POST /mcp  (Bearer = FreeLLMAPI unified key)
        ▼
aggregator/server.mjs  (:3001, public port)
        ├── native tools ──► FreeLLMAPI gateway (:3002, internal)
        ├── editing tools ─► edit-tools/server.py (Python FastMCP, stdio)
        ├── Blender tools ─► blender-tools/server.py (headless Blender)
        └── Skills tools ──► skills-tools/server.py (HyperFrames/
                             Soundbox/Earshot apne version)
```

Aggregator har request ko pehle gateway se authenticate karta hai, phir
tool ke naam ke hisaab se forward karta hai. `tools/list` dono sets ko
merge karke deta hai (13 + 40 + 25 + 10 = 88 tools).

## Codespace setup (step by step)

1. Is repo se **naya Codespace** banao (Code → Codespaces → Create).
2. Terminal mein:
   ```bash
   bash scripts/setup.sh
   ```
   Ye ffmpeg + Urdu fonts, FreeLLMAPI gateway (clone + build) aur editing
   tools ka Python venv install kar dega.
3. Phir:
   ```bash
   bash scripts/start.sh
   ```
   Gateway internal :3002 par aur combined MCP :3001 par chal jayega.
4. Codespace ke **Ports** tab mein port **3001 ko Public** karo.
5. FreeLLMAPI dashboard (port 3002 forward karke kholo) → **Keys** →
   unified API key copy karo, aur **Agent compatibility / MCP enable** karo.
6. Claude.ai → Settings → Connectors → custom connector ka URL ye rakho:
   `https://<codespace-name>-3001.app.github.dev/mcp`
   Auth mein wahi unified key Bearer token ke tor par.
7. Connector reconnect karo — tools list mein **88 tools** nazar aane
   chahiyein (13 FreeLLMAPI + 40 editing + 25 Blender).

> Note: Codespace so jata hai jab idle ho. Jagane ke baad sirf
> `bash scripts/start.sh` dobara chalana hai (setup dobara nahi).

## Local run (apni machine par)

```bash
bash scripts/setup.sh
bash scripts/start.sh
```

Env vars: `PORT` (default 3001), `FREELLMAPI_MCP_URL`
(default `http://127.0.0.1:3002/mcp`), `BADIX_EDIT_PYTHON`,
`BADIX_EDIT_SERVER`, `COMBINED_MCP_KEY` (optional extra key),
`EDIT_CALL_TIMEOUT_MS`.

## English summary

One MCP endpoint combining the FreeLLMAPI gateway tools (13, forwarded
unchanged with caller auth), the badix-edit core video-editing tools
(40, vendored Python FastMCP server over stdio) and 25 headless Blender
3D tools (scene/objects/materials/camera/lights/render/animation/
execute-code/export/import, .blend-file state; install Blender with
scripts/setup-blender.sh) — 88 tools total. Built because Claude's
Free plan allows a single custom connector. All 40 editing tools are exposed;
the 7 heavy-AI ones need the optional scripts/setup-heavy.sh install
(several GB, slow on Codespace CPU) and error clearly until then. Editing tools take server-side file paths and return
real ffprobe/frame evidence.

## Files

- `aggregator/server.mjs` — combined MCP aggregator (Node, zero deps)
- `edit-tools/server.py` — vendored badix-edit server (source:
  badixmedia804-jpg/badix-edit-mcp; keep in sync manually)
- `edit-tools/requirements.txt` — core Python deps
- `blender-tools/server.py` — headless Blender 3D tools (25)
- `scripts/setup.sh`, `scripts/start.sh` — Codespace install + start
- `scripts/setup-blender.sh` — Blender 4.2 LTS + libEGL install
- `scripts/setup-heavy.sh` — OPTIONAL heavy-AI deps (7 tools)
- `edit-tools/ai/` — heavy-AI bridge scripts (XTTS/MusicGen/AudioGen/
  Wav2Lip/MediaPipe); Wav2Lip source + checkpoint are fetched/placed
  at setup time, not vendored
- `test/smoke.mjs` — local smoke test (handshake, tools/list, sample calls)
