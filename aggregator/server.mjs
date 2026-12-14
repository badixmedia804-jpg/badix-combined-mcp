#!/usr/bin/env node
// badix-combined-mcp — one MCP endpoint, two capability sets.
//
// Claude (Free plan) allows ONE custom connector, so this aggregator sits
// in front of both servers and merges them behind a single POST /mcp:
//
//   1. FreeLLMAPI / GitHub MCP tools (ask_freellmapi, healthcheck,
//      list_models, provider_health, usage_summary, routing_info,
//      set_routing_strategy, cache_stats, web_search, compression_stats,
//      provider_list, clear_cache, quota_outlook) — forwarded unchanged to
//      the running FreeLLMAPI gateway (FREELLMAPI_MCP_URL), caller's auth
//      header passed through, so names/behaviour/auth are exactly as before.
//   2. badix-edit editing tools (ALL 40) — forwarded to the vendored
//      Python FastMCP server (edit-tools/server.py) over stdio. The 7
//      heavy-AI tools (voice clone, MusicGen, AudioGen, Wav2Lip, Demucs,
//      rembg, MediaPipe portrait) are exposed too (user order
//      2026-12-11); they need the optional scripts/setup-heavy.sh install
//      and return a clear missing-dependencies error until then.
//   3. Blender 3D tools (25, user order 2026-12-12) — headless Blender
//      via blender-tools/server.py over stdio. Claude's directory
//      Blender connector is desktop-only, so these tools live here
//      instead: scene/object/material/camera/light/render/animation/
//      execute-code/export/import, state in .blend files. Needs Blender
//      installed (scripts/setup-blender.sh); honest error until then.
//   4. Skills tools (10, user order 2026-12-13/14) — apne version of
//      HyperFrames (scene-spec animation renderer), Soundbox (SFX
//      library search + mix) and Earshot (transcription + caption
//      timing), coded in-house in skills-tools/server.py; no
//      third-party skill code installed or copied.
//
// Auth: every request must authenticate against the FreeLLMAPI gateway
// (Bearer unified key / x-api-key), exactly like the gateway's own /mcp.
// Optionally COMBINED_MCP_KEY can be set as an additional accepted key
// (useful if the gateway is briefly down — editing tools still work).
//
// Env:
//   PORT                  aggregator port (default 3001 — the public one)
//   FREELLMAPI_MCP_URL    gateway MCP endpoint (default http://127.0.0.1:3002/mcp)
//   BADIX_EDIT_PYTHON     python for edit server (default: .venv-edit/bin/python if present, else python3)
//   BADIX_EDIT_SERVER     path to edit-tools/server.py (default: ../edit-tools/server.py)
//   COMBINED_MCP_KEY      optional extra accepted bearer key
//   EDIT_CALL_TIMEOUT_MS  per-editing-call timeout (default 3600000)

import http from 'node:http';
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import crypto from 'node:crypto';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const PORT = Number(process.env.PORT || 3001);
const GATEWAY = process.env.FREELLMAPI_MCP_URL || 'http://127.0.0.1:3002/mcp';
const EDIT_SERVER = process.env.BADIX_EDIT_SERVER || path.join(ROOT, 'edit-tools', 'server.py');
const EDIT_PYTHON = process.env.BADIX_EDIT_PYTHON
  || (existsSync(path.join(ROOT, '.venv-edit', 'bin', 'python'))
    ? path.join(ROOT, '.venv-edit', 'bin', 'python')
    : 'python3');
const EDIT_TIMEOUT = Number(process.env.EDIT_CALL_TIMEOUT_MS || 3_600_000);
const BLENDER_SERVER = process.env.BADIX_BLENDER_SERVER
  || path.join(ROOT, 'blender-tools', 'server.py');
const SKILLS_SERVER = process.env.BADIX_SKILLS_SERVER
  || path.join(ROOT, 'skills-tools', 'server.py');
const PROTOCOL_VERSION = '2025-06-18';

// Editing tools exposed through the combined connector: ALL 40
// (33 core + 7 heavy-AI). Heavy-AI tools need scripts/setup-heavy.sh;
// without it they return an honest missing-dependencies error.
const EDIT_TOOLS = new Set([
  'probe_video', 'extract_segment', 'join_videos', 'convert_format',
  'frame_grab', 'contact_sheet', 'verify_motion', 'render_final',
  'add_text_overlay', 'add_animated_text', 'transcribe_captions',
  'burn_captions', 'voice_effect', 'duck_music', 'measure_loudness',
  'normalize_loudness', 'denoise_audio', 'beat_markers',
  'apply_transition', 'apply_filter_preset', 'color_grade', 'chroma_key',
  'apply_mask', 'blend_videos', 'change_speed', 'reverse_video',
  'zoom_pan', 'pad_blur_background', 'stabilize_video',
  'auto_reframe', 'long_to_shorts', 'track_object', 'relight_video',
  // Heavy-AI tools (optional deps via scripts/setup-heavy.sh):
  'remove_background', 'isolate_vocals', 'clone_voice', 'generate_music',
  'generate_sfx', 'lip_sync', 'portrait_effect',
]);

// Blender 3D tools (25) — headless, .blend-file state.
const BLENDER_TOOLS = new Set([
  'blender_status', 'blender_new_scene', 'blender_scene_info',
  'blender_object_info', 'blender_add_object', 'blender_add_house',
  'blender_add_text', 'blender_transform_object', 'blender_delete_object',
  'blender_duplicate_object', 'blender_set_material', 'blender_add_light',
  'blender_set_camera', 'blender_set_world', 'blender_set_render_settings',
  'blender_render_image', 'blender_look', 'blender_render_animation',
  'blender_animate_object', 'blender_execute_code', 'blender_save_copy',
  'blender_export_model', 'blender_import_model', 'blender_search_assets',
  'blender_import_hdri',
]);

const rpcResult = (id, result) => ({ jsonrpc: '2.0', id, result });
const rpcError = (id, code, message) => ({ jsonrpc: '2.0', id, error: { code, message } });

// ── badix-edit subprocess (stdio JSON-RPC client) ────────────────────────

class StdioClient {
  constructor(label, serverPath, toolSet) {
    this.label = label;
    this.serverPath = serverPath;
    this.toolSet = toolSet;
    this.proc = null;
    this.buf = '';
    this.nextId = 1;
    this.pending = new Map();
    this.ready = null;      // Promise<tools[]> once initialised
    this.toolsCache = null;
  }

  start() {
    if (this.ready) return this.ready;
    this.ready = (async () => {
      const proc = spawn(EDIT_PYTHON, [this.serverPath], {
        stdio: ['pipe', 'pipe', 'pipe'],
        env: { ...process.env, BADIX_EDIT_TRANSPORT: 'stdio' },
      });
      this.proc = proc;
      proc.stderr.on('data', d => process.stderr.write(`[${this.label}] ${d}`));
      proc.stdout.setEncoding('utf8');
      proc.stdout.on('data', chunk => this.onData(chunk));
      proc.on('exit', (code) => {
        console.error(`[${this.label}] subprocess exited (${code}); will restart on next call`);
        for (const [, p] of this.pending) p.reject(new Error(`${this.label} subprocess exited`));
        this.pending.clear();
        this.proc = null;
        this.ready = null;
        this.toolsCache = null;
      });
      await this.request('initialize', {
        protocolVersion: PROTOCOL_VERSION,
        capabilities: {},
        clientInfo: { name: 'badix-combined-mcp', version: '1.0.0' },
      }, 60_000);
      this.notify('notifications/initialized', {});
      const listed = await this.request('tools/list', {}, 60_000);
      this.toolsCache = (listed.tools || []).filter(t => this.toolSet.has(t.name));
      console.error(`[${this.label}] ready: ${this.toolsCache.length} tools`);
      return this.toolsCache;
    })();
    this.ready.catch(() => { this.ready = null; });
    return this.ready;
  }

  onData(chunk) {
    this.buf += chunk;
    let idx;
    while ((idx = this.buf.indexOf('\n')) >= 0) {
      const line = this.buf.slice(0, idx).trim();
      this.buf = this.buf.slice(idx + 1);
      if (!line) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { continue; }
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const p = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message || `${this.label} error`));
        else p.resolve(msg.result);
      }
    }
  }

  request(method, params, timeoutMs) {
    return new Promise((resolve, reject) => {
      if (!this.proc) return reject(new Error(`${this.label} subprocess not running`));
      const id = this.nextId++;
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`${this.label} ${method} timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      this.pending.set(id, {
        resolve: v => { clearTimeout(timer); resolve(v); },
        reject: e => { clearTimeout(timer); reject(e); },
      });
      this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
    });
  }

  notify(method, params) {
    this.proc?.stdin.write(JSON.stringify({ jsonrpc: '2.0', method, params }) + '\n');
  }

  async listTools() {
    return this.start();
  }

  async callTool(name, args) {
    await this.start();
    return this.request('tools/call', { name, arguments: args ?? {} }, EDIT_TIMEOUT);
  }
}

// Skills tools (10) — HyperFrames / Soundbox / Earshot apne version.
const SKILLS_TOOLS = new Set([
  'hyperframes_render', 'hyperframes_preview', 'hyperframes_templates',
  'soundbox_list', 'soundbox_search', 'soundbox_mix', 'soundbox_probe',
  'earshot_transcribe', 'earshot_captions', 'earshot_align',
]);

const edit = new StdioClient('badix-edit', EDIT_SERVER, EDIT_TOOLS);
const blender = new StdioClient('badix-blender', BLENDER_SERVER, BLENDER_TOOLS);
const skills = new StdioClient('badix-skills', SKILLS_SERVER, SKILLS_TOOLS);

// ── Gateway forwarding + auth ────────────────────────────────────────────

function authHeaders(req) {
  const h = { 'Content-Type': 'application/json', Accept: 'application/json' };
  if (req.headers.authorization) h.Authorization = req.headers.authorization;
  if (req.headers['x-api-key']) h['x-api-key'] = req.headers['x-api-key'];
  return h;
}

async function gatewayRpc(req, payload) {
  const res = await fetch(GATEWAY, {
    method: 'POST',
    headers: authHeaders(req),
    body: JSON.stringify(payload),
  });
  const text = await res.text();
  let json = null;
  try { json = text ? JSON.parse(text) : null; } catch { /* keep null */ }
  return { status: res.status, json, text };
}

// Validate caller auth against the gateway (its tools/list requires the
// unified key), with a short cache so editing calls don't hammer it.
const authCache = new Map(); // tokenHash -> { ok, tools, at }
async function authenticate(req) {
  const token = req.headers.authorization || req.headers['x-api-key'] || '';
  const extra = process.env.COMBINED_MCP_KEY;
  if (extra && (token === `Bearer ${extra}` || token === extra)) {
    return { ok: true, tools: null, viaKey: true };
  }
  const hash = crypto.createHash('sha256').update(token).digest('hex');
  const hit = authCache.get(hash);
  if (hit && Date.now() - hit.at < 60_000) return hit;
  let entry;
  try {
    const { status, json } = await gatewayRpc(req, {
      jsonrpc: '2.0', id: 'auth-check', method: 'tools/list', params: {},
    });
    entry = status === 200 && json?.result?.tools
      ? { ok: true, tools: json.result.tools, at: Date.now() }
      : { ok: false, status, at: Date.now() };
  } catch (err) {
    entry = { ok: false, gatewayDown: true, error: String(err?.message || err), at: Date.now() };
  }
  authCache.set(hash, entry);
  return entry;
}

// ── HTTP server ──────────────────────────────────────────────────────────

function send(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json' });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname !== '/mcp') {
    return send(res, 404, rpcError(null, -32000, 'POST JSON-RPC messages to /mcp.'));
  }
  if (req.method !== 'POST') {
    return send(res, 405, rpcError(null, -32000, 'This MCP server is stateless: POST JSON-RPC messages to /mcp.'));
  }
  let body = '';
  req.setEncoding('utf8');
  for await (const chunk of req) body += chunk;
  let msg;
  try { msg = JSON.parse(body); } catch {
    return send(res, 400, rpcError(null, -32700, 'Parse error'));
  }
  if (Array.isArray(msg) || !msg || typeof msg.method !== 'string') {
    return send(res, 400, rpcError(null, -32600, 'Expected a single JSON-RPC request object'));
  }
  const isNotification = msg.id === undefined;
  const id = msg.id ?? null;

  const auth = await authenticate(req);
  if (!auth.ok) {
    if (auth.gatewayDown) {
      return send(res, 502, rpcError(id, -32000,
        `FreeLLMAPI gateway unreachable at ${GATEWAY} (${auth.error}). Start it, or set COMBINED_MCP_KEY.`));
    }
    return send(res, 401, rpcError(id, -32001,
      'Invalid API key. Authenticate with the FreeLLMAPI unified key as a Bearer token.'));
  }
  if (isNotification) { res.writeHead(202); return res.end(); }

  try {
    switch (msg.method) {
      case 'initialize':
        return send(res, 200, rpcResult(id, {
          protocolVersion: PROTOCOL_VERSION,
          capabilities: { tools: {} },
          serverInfo: { name: 'badix-combined-mcp', version: '1.0.0' },
          instructions:
            'Two capability sets in one connector. FreeLLMAPI/GitHub MCP tools: ask_freellmapi, healthcheck, list_models, provider_health, provider_list, usage_summary, routing_info, set_routing_strategy, cache_stats, clear_cache, compression_stats, quota_outlook, web_search. ' +
            'badix-edit video editing tools: probe_video, extract_segment, join_videos, convert_format, frame_grab, contact_sheet, verify_motion, render_final, add_text_overlay, add_animated_text, transcribe_captions, burn_captions, voice_effect, duck_music, measure_loudness, normalize_loudness, denoise_audio, beat_markers, apply_transition, apply_filter_preset, color_grade, chroma_key, apply_mask, blend_videos, change_speed, reverse_video, zoom_pan, pad_blur_background, stabilize_video, auto_reframe, long_to_shorts, track_object, relight_video, remove_background, isolate_vocals, clone_voice, generate_music, generate_sfx, lip_sync, portrait_effect (the last 7 are heavy-AI and need the optional setup-heavy install; they error clearly if deps are missing). ' +
            'Editing tools take file paths on this server and return real ffprobe/frame evidence; never claim a render succeeded without it. ' +
            'Blender 3D tools (25, headless): blender_status, blender_new_scene, blender_scene_info, blender_object_info, blender_add_object, blender_add_house, blender_add_text, blender_transform_object, blender_delete_object, blender_duplicate_object, blender_set_material, blender_add_light, blender_set_camera, blender_set_world, blender_set_render_settings, blender_render_image, blender_look, blender_render_animation, blender_animate_object, blender_execute_code, blender_save_copy, blender_export_model, blender_import_model, blender_search_assets, blender_import_hdri. ' +
            'Blender state lives in .blend files: blender_new_scene first, then pass scene_path to every other tool; blender_execute_code gives full bpy access for anything the named tools do not cover; blender_look renders a preview to verify visually. ' +
            'Skills tools (10, in-house versions): HyperFrames animation renderer — hyperframes_templates (ready scene templates), hyperframes_preview (one frame PNG to check), hyperframes_render (scene JSON with text/rect/circle/line/image layers + keyframe animate -> mp4). ' +
            'Soundbox SFX library — soundbox_list, soundbox_search, soundbox_probe (duration/loudness), soundbox_mix (place sounds at times with gain, optionally over base audio). ' +
            'Earshot transcription/captions — earshot_transcribe (word-level timings), earshot_captions (SRT/VTT phrase cues), earshot_align (check existing SRT drift against audio).',
        }));
      case 'ping':
        return send(res, 200, rpcResult(id, {}));
      case 'tools/list': {
        let nativeTools = auth.tools;
        if (!nativeTools) {
          try {
            const { status, json } = await gatewayRpc(req, {
              jsonrpc: '2.0', id: 'list', method: 'tools/list', params: {},
            });
            nativeTools = status === 200 ? (json?.result?.tools || []) : [];
          } catch (err) {
            console.error('[gateway] list failed:', err.message);
            nativeTools = [];
          }
        }
        let editTools = [];
        try { editTools = await edit.listTools(); }
        catch (err) { console.error('[badix-edit] list failed:', err.message); }
        let blenderTools = [];
        try { blenderTools = await blender.listTools(); }
        catch (err) { console.error('[badix-blender] list failed:', err.message); }
        let skillsTools = [];
        try { skillsTools = await skills.listTools(); }
        catch (err) { console.error('[badix-skills] list failed:', err.message); }
        return send(res, 200, rpcResult(id,
          { tools: [...nativeTools, ...editTools, ...blenderTools, ...skillsTools] }));
      }
      case 'tools/call': {
        const name = msg.params?.name;
        const local = typeof name === 'string' && EDIT_TOOLS.has(name) ? edit
          : typeof name === 'string' && BLENDER_TOOLS.has(name) ? blender
          : typeof name === 'string' && SKILLS_TOOLS.has(name) ? skills
          : null;
        if (local) {
          try {
            const result = await local.callTool(name, msg.params?.arguments ?? {});
            return send(res, 200, rpcResult(id, result));
          } catch (err) {
            return send(res, 200, rpcResult(id, {
              content: [{ type: 'text', text: `${local.label} tool failed: ${err.message}` }],
              isError: true,
            }));
          }
        }
        // Native (or unknown) tool: forward verbatim to the gateway so its
        // names, behaviour and error shapes are unchanged.
        const { status, json, text } = await gatewayRpc(req, msg);
        if (json) return send(res, status, json);
        res.writeHead(status, { 'Content-Type': 'application/json' });
        return res.end(text);
      }
      default:
        return send(res, 200, rpcError(id, -32601, `Method not found: ${msg.method}`));
    }
  } catch (err) {
    return send(res, 200, rpcError(id, -32603, `Internal error: ${err.message}`));
  }
});

server.listen(PORT, '0.0.0.0', () => {
  console.error(`badix-combined-mcp listening on :${PORT}/mcp`);
  console.error(`  gateway: ${GATEWAY}`);
  console.error(`  edit server: ${EDIT_PYTHON} ${EDIT_SERVER}`);
  // Warm the subprocesses so the first tools/list is fast.
  edit.listTools().catch(err => console.error('[badix-edit] warm-up failed:', err.message));
  blender.listTools().catch(err => console.error('[badix-blender] warm-up failed:', err.message));
  skills.listTools().catch(err => console.error('[badix-skills] warm-up failed:', err.message));
});
