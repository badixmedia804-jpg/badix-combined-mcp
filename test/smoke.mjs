#!/usr/bin/env node
// Smoke test for badix-combined-mcp aggregator.
// Usage: COMBINED_URL=http://127.0.0.1:3003/mcp MCP_KEY=<unified key> node test/smoke.mjs [sample.mp4]
// Checks: initialize handshake, tools/list contains BOTH tool sets,
// one native tool call, two editing tool calls on a real sample file.
import fs from 'node:fs';
import path from 'node:path';

const URL_ = process.env.COMBINED_URL || 'http://127.0.0.1:3003/mcp';
const KEY = process.env.MCP_KEY;
const SAMPLE = process.argv[2] || 'test/output/sample.mp4';
if (!KEY) { console.error('MCP_KEY env required'); process.exit(2); }

let id = 0;
async function rpc(method, params) {
  const res = await fetch(URL_, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${KEY}` },
    body: JSON.stringify({ jsonrpc: '2.0', id: ++id, method, params }),
  });
  const json = await res.json().catch(() => null);
  return { status: res.status, json };
}
const fail = m => { console.error('FAIL:', m); process.exit(1); };

const init = await rpc('initialize', {
  protocolVersion: '2025-06-18', capabilities: {},
  clientInfo: { name: 'smoke', version: '1.0.0' },
});
if (init.status !== 200 || !init.json?.result?.serverInfo) fail(`initialize: HTTP ${init.status} ${JSON.stringify(init.json)}`);
console.log('initialize ok:', init.json.result.serverInfo.name, init.json.result.protocolVersion);

const list = await rpc('tools/list', {});
const tools = list.json?.result?.tools || [];
const names = tools.map(t => t.name);
const native = ['ask_freellmapi', 'healthcheck', 'list_models', 'web_search'];
const editing = ['probe_video', 'frame_grab', 'join_videos', 'add_text_overlay', 'verify_motion'];
for (const n of [...native, ...editing]) if (!names.includes(n)) fail(`tools/list missing ${n}`);
console.log(`tools/list ok: ${tools.length} tools (${names.filter(n => native.includes(n)).length}+ native spot-checks, editing present)`);
console.log('all tools:', names.join(', '));

const health = await rpc('tools/call', { name: 'healthcheck', arguments: {} });
const htext = health.json?.result?.content?.[0]?.text || '';
if (health.json?.result?.isError || !htext.includes('status')) fail(`healthcheck: ${JSON.stringify(health.json)}`);
console.log('native call ok: healthcheck ->', JSON.parse(htext).status);

if (!fs.existsSync(SAMPLE)) fail(`sample not found: ${SAMPLE}`);
const probe = await rpc('tools/call', { name: 'probe_video', arguments: { path: path.resolve(SAMPLE) } });
const ptext = probe.json?.result?.content?.[0]?.text || '';
if (probe.json?.result?.isError || !ptext.includes('width')) fail(`probe_video: ${JSON.stringify(probe.json)}`);
console.log('editing call ok: probe_video ->', ptext.slice(0, 160).replace(/\s+/g, ' '));

const frameOut = path.resolve('test/output/frame.jpg');
const grab = await rpc('tools/call', {
  name: 'frame_grab',
  arguments: { input_path: path.resolve(SAMPLE), time_s: 1, output_path: frameOut },
});
if (grab.json?.result?.isError || !fs.existsSync(frameOut) || fs.statSync(frameOut).size === 0) {
  fail(`frame_grab: ${JSON.stringify(grab.json)}`);
}
console.log('editing call ok: frame_grab ->', frameOut, fs.statSync(frameOut).size, 'bytes');
console.log('SMOKE TEST PASS');
