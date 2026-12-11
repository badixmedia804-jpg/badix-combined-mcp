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
2. **badix-edit video editing tools (33 core)** — cut/join/convert,
   frame grab, contact sheet, motion verify, Urdu text overlay (ASS),
   captions (Whisper + burn), voice effect, music ducking, loudness,
   denoise, beat markers, transitions, filters, color grade, chroma key,
   mask, blend, speed, reverse, zoom/pan, blur-pad, stabilize,
   auto-reframe, long-to-shorts, object tracking, relight.

**Shamil nahi (heavy AI, Codespace par realistic nahi — 7 tools):**
`remove_background`, `isolate_vocals`, `clone_voice`, `generate_music`,
`generate_sfx`, `lip_sync`, `portrait_effect`. Ye asal badix-edit-mcp
repo/machine par chalte hain.

## Architecture

```
Claude.ai custom connector
        │  POST /mcp  (Bearer = FreeLLMAPI unified key)
        ▼
aggregator/server.mjs  (:3001, public port)
        ├── native tools ──► FreeLLMAPI gateway (:3002, internal)
        └── editing tools ─► edit-tools/server.py (Python FastMCP, stdio)
```

Aggregator har request ko pehle gateway se authenticate karta hai, phir
tool ke naam ke hisaab se forward karta hai. `tools/list` dono sets ko
merge karke deta hai (13 + 33 = 46 tools).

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
7. Connector reconnect karo — tools list mein **46 tools** nazar aane
   chahiyein (13 FreeLLMAPI + 33 editing).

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
unchanged with caller auth) and the badix-edit core video-editing tools
(33, vendored Python FastMCP server over stdio). Built because Claude's
Free plan allows a single custom connector. Heavy-AI editing tools are
excluded honestly (listed above); they remain in the original
badix-edit-mcp repo. Editing tools take server-side file paths and return
real ffprobe/frame evidence.

## Files

- `aggregator/server.mjs` — combined MCP aggregator (Node, zero deps)
- `edit-tools/server.py` — vendored badix-edit server (source:
  badixmedia804-jpg/badix-edit-mcp; keep in sync manually)
- `edit-tools/requirements.txt` — core Python deps
- `scripts/setup.sh`, `scripts/start.sh` — Codespace install + start
- `test/smoke.mjs` — local smoke test (handshake, tools/list, sample calls)
