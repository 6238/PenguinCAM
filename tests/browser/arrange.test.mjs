// Browser test of the Layout step's "Arrange automatically" button (nest-pack), in headless
// Chromium over the DevTools protocol. Not part of `make test` (it needs Node 22+ and
// Chromium or Chrome); run it from the repo root:
//
//   node tests/browser/arrange.test.mjs
//
// It starts the app on a free port (`uv run python frc_cam_gui_app.py`, or $PENGUINCAM_URL
// if one is already running), adds sample_part.dxf and a few plates it draws itself, checks
// that the scattered layout is refused, arranges it, and then:
//   - validateLayout() passes: Next leaves the Layout step without its "Fix the layout" alert;
//   - the server agrees: /process-job generates the G-code, and its stock fits the machine;
//   - in the job sent: no part turned over, turns in 90 deg steps, every two parts at least
//     3 tool diameters apart (the default spacing), and the stock 3 tool diameters inside
//     the machine on each side (the default edge margin);
//   - the stock stays small: its area against the parts' area is printed (and must be >= 50 %).
// Then it adds test_part.dxf, which is bigger than the machine, and checks that it is named.
//
// $CHROME: the browser (default: chromium-browser, else google-chrome). $SHOTS: a folder for screenshots.
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import assert from "node:assert/strict";

const root = resolve(import.meta.dirname, "..", "..");
const work = mkdtempSync(join(tmpdir(), "penguincam-arrange-"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const freePort = () => new Promise((ok) => { const s = createServer().listen(0, () => { const p = s.address().port; s.close(() => ok(p)); }); });

// ---- plates (inches), as minimal DXF: LINEs, ARCs and CIRCLEs on layer 0
function dxf(entities) {
  const e = entities.map((x) => {
    if (x.line) { const [[a, b], [c, d]] = x.line; return `0\nLINE\n8\n0\n10\n${a}\n20\n${b}\n11\n${c}\n21\n${d}`; }
    if (x.arc) { const [cx, cy, r, s, t] = x.arc; return `0\nARC\n8\n0\n10\n${cx}\n20\n${cy}\n40\n${r}\n50\n${s}\n51\n${t}`; }
    const [cx, cy, r] = x.circle; return `0\nCIRCLE\n8\n0\n10\n${cx}\n20\n${cy}\n40\n${r}`;
  });
  return `0\nSECTION\n2\nENTITIES\n${e.join("\n")}\n0\nENDSEC\n0\nEOF\n`;
}
const poly = (pts) => pts.map((p, i) => ({ line: [p, pts[(i + 1) % pts.length]] }));
const plates = {
  "plate-8x5": [...poly([[0, 0], [8, 0], [8, 5], [0, 5]]),
    ...[[0.5, 0.5], [7.5, 0.5], [7.5, 4.5], [0.5, 4.5]].map(([x, y]) => ({ circle: [x, y, 0.125] }))],
  "angle-10x6": poly([[0, 0], [10, 0], [10, 2], [2, 2], [2, 6], [0, 6]]),
  "link-6x3": [{ line: [[1.5, 0], [4.5, 0]] }, { arc: [4.5, 1.5, 1.5, 270, 90] }, { line: [[4.5, 3], [1.5, 3]] },
    { arc: [1.5, 1.5, 1.5, 90, 270] }, { circle: [1.5, 1.5, 0.5] }, { circle: [4.5, 1.5, 0.5] }],
  "gusset-6": [...poly([[0, 0], [6, 0], [0, 6]]), { circle: [1, 1, 0.25] }],
  // a semicircular notch in the bottom edge: its circle reaches below the part
  "notch-8x4": [{ line: [[0, 0], [3, 0]] }, { arc: [4, 0, 1, 0, 180] }, { line: [[5, 0], [8, 0]] },
    ...poly([[8, 0], [8, 4], [0, 4], [0, 0]]).slice(0, 3)],
};
const files = {};
for (const [name, ents] of Object.entries(plates)) writeFileSync(files[name] = join(work, `${name}.dxf`), dxf(ents));
const job = [files["plate-8x5"], files["plate-8x5"], files["angle-10x6"], files["angle-10x6"], files["link-6x3"],
  files["link-6x3"], files["notch-8x4"], files["gusset-6"], files["gusset-6"], files["gusset-6"],
  join(root, "sample_part.dxf"), join(root, "sample_part.dxf"), join(root, "sample_part.dxf")];

// ---- the app
let app = null;
let base = process.env.PENGUINCAM_URL;
if (!base) {
  const port = await freePort();
  // EMBED_COOKIES=0: plain session cookies, as over http://127.0.0.1 a Secure one is dropped.
  app = spawn("uv", ["run", "python", "frc_cam_gui_app.py"], {
    cwd: root, stdio: process.env.DEBUG ? ["ignore", 2, 2] : "ignore",
    env: { ...process.env, PORT: String(port), EMBED_COOKIES: "0", FLASK_ENV: "production" },
  });
  base = `http://127.0.0.1:${port}`;
  for (let i = 0; ; i++) {
    try { if ((await fetch(base + "/")).ok) break; } catch { /* not up yet */ }
    if (i > 300) throw new Error("the app did not start");
    await sleep(100);
  }
}

// ---- the browser
const chromeBin = process.env.CHROME || ["chromium-browser", "google-chrome", "chromium"].find((b) => {
  try { execFileSync("which", [b], { stdio: "ignore" }); return true; } catch { return false; }
});
const profile = join(work, "profile");
const cdpPort = await freePort();
const chrome = spawn(chromeBin, ["--headless=new", "--no-proxy-server", `--remote-debugging-port=${cdpPort}`,
  `--user-data-dir=${profile}`, "--window-size=1400,1800", "about:blank"], { stdio: "ignore" });
let ws;
for (let i = 0; i < 100 && !ws; i++) {
  try {
    const page = (await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json()).find((t) => t.type === "page");
    if (page) ws = new WebSocket(page.webSocketDebuggerUrl);
  } catch { /* not up yet */ }
  await sleep(100);
}
const quit = () => { try { ws?.close(); } catch { /* */ } chrome.kill(); app?.kill(); rmSync(work, { recursive: true, force: true }); };
if (!ws) { quit(); throw new Error(`${chromeBin} did not start`); }
if (ws.readyState !== WebSocket.OPEN) await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = no; });

let seq = 0;
const pending = new Map();
const dialogs = [];
const outlines = [];
let jobRequest = null;
const exceptions = [];
ws.onmessage = async (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const { ok, no } = pending.get(m.id); pending.delete(m.id);
    m.error ? no(new Error(m.error.message)) : ok(m.result);
  } else if (m.method === "Page.javascriptDialogOpening") {
    dialogs.push(m.params.message);
    cdp("Page.handleJavaScriptDialog", { accept: true });
  } else if (m.method === "Network.responseReceived" && m.params.response.url.endsWith("/part-outline")) {
    outlines.push(m.params.requestId);
  } else if (m.method === "Network.requestWillBeSent" && m.params.request.url.endsWith("/process-job")) {
    jobRequest = m.params.requestId;
  } else if (m.method === "Runtime.exceptionThrown") {
    exceptions.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
  }
};
function cdp(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((ok, no) => {
    const t = setTimeout(() => { pending.delete(id); no(new Error(`${method}: no answer`)); }, 60000);
    pending.set(id, { ok: (r) => { clearTimeout(t); ok(r); }, no: (e) => { clearTimeout(t); no(e); } });
  });
}
const log = (...a) => process.env.DEBUG && console.error(...a);
async function js(expr) {
  const r = await cdp("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(`${expr}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
  return r.result.value;
}
async function until(expr, what, ms = 30000) {
  for (const t0 = Date.now(); Date.now() - t0 < ms; await sleep(100)) if (await js(expr)) return;
  throw new Error(`timed out waiting for ${what}`);
}
async function shot(name) {
  if (!process.env.SHOTS) return;
  mkdirSync(process.env.SHOTS, { recursive: true });
  const { data } = await cdp("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(process.env.SHOTS, `${name}.png`), Buffer.from(data, "base64"));
}
const step = () => js(`document.querySelector('#stepbar li.active')?.getAttribute('data-step')`);
const text = (sel) => js(`(document.querySelector(${JSON.stringify(sel)})?.textContent || '').trim()`);
const click = (sel) => js(`document.querySelector(${JSON.stringify(sel)}).click()`);
async function upload(path) {
  const n = await js(`document.querySelectorAll('#parts-list li').length`);
  const { root: doc } = await cdp("DOM.getDocument");
  const { nodeId } = await cdp("DOM.querySelector", { nodeId: doc.nodeId, selector: "#f-dxf" });
  await cdp("DOM.setFileInputFiles", { nodeId, files: [path] });
  await until(`document.querySelectorAll('#parts-list li').length > ${n}`, `${path} in the parts list`);
}
async function arrange() {
  await click("#btn-arrange");
  await until(`document.querySelector('#btn-arrange').textContent === 'Arrange automatically'`, "the arranging to end", 90000);
  return text("#arrange-status");
}
// A part's outline where the job puts it: turned over if mirror, turned clockwise, its box's
// lower left at (place_x, place_y), as the server does.
function placed(o, { place_x, place_y, rotation, mirror }) {
  const a = (-rotation * Math.PI) / 180, f = mirror ? -1 : 1;
  const pts = o.outline.map(([x, y]) => [f * x * Math.cos(a) - y * Math.sin(a), f * x * Math.sin(a) + y * Math.cos(a)]);
  const x0 = Math.min(...pts.map((p) => p[0])), y0 = Math.min(...pts.map((p) => p[1]));
  return pts.map(([x, y]) => [x - x0 + place_x, y - y0 + place_y]);
}
function segDist([ax, ay], [bx, by], [px, py]) {
  const dx = bx - ax, dy = by - ay, l = dx * dx + dy * dy;
  const t = l ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / l)) : 0;
  return Math.hypot(px - ax - t * dx, py - ay - t * dy);
}
// The smallest distance between two outlines (parts here never overlap: validateLayout checked).
function polyGap(A, B) {
  let d = Infinity;
  for (const [P, Q] of [[A, B], [B, A]])
    for (let i = 0; i < P.length; i++) for (const q of Q) d = Math.min(d, segDist(P[i], P[(i + 1) % P.length], q));
  return d;
}
// The area of an outline from /part-outline, less its round holes (sq in).
function partArea(o) {
  let a = 0;
  o.outline.forEach(([x, y], i) => { const [u, v] = o.outline[(i + 1) % o.outline.length]; a += x * v - u * y; });
  return Math.abs(a) / 2 - (o.holes || []).reduce((s, h) => s + Math.PI * h.r * h.r, 0);
}

let failed = false;
try {
  await cdp("Page.enable"); await cdp("Runtime.enable"); await cdp("Network.enable"); await cdp("DOM.enable");
  await cdp("Page.navigate", { url: base + "/" });
  await until(`!!document.querySelector('#btn-next') && document.readyState === 'complete'`, "the wizard");
  log("wizard up");
  await click("#btn-next");
  await until(`document.querySelector('#stepbar li.active')?.getAttribute('data-step') === 'parts'`, "the Parts step");
  for (const f of job) { log("upload", f); await upload(f); }
  const bodies = await Promise.all(outlines.map((requestId) => cdp("Network.getResponseBody", { requestId })));
  const shapes = bodies.map((b) => JSON.parse(b.body));
  const area = shapes.map(partArea).reduce((s, a) => s + a, 0);

  await click("#btn-next");
  assert.equal(await step(), "layout");
  const [mw, mh] = (await text("#info-machine-size")).match(/[\d.]+/g).map(Number);
  assert.match(await text("#layout-errors"), /exceed the machine/, "the parts in a row should not fit at first");
  assert.equal(await js(`document.querySelector('#btn-arrange').hidden`), false, "the button shows in 2D");
  await shot("1-before");

  const t0 = Date.now();
  const status = await arrange();
  const seconds = ((Date.now() - t0) / 1000).toFixed(1);
  await shot("2-arranged");
  assert.equal(status, `Arranged ${job.length} parts.`);
  assert.equal(await text("#layout-errors"), "", "validateLayout() finds no problem");

  dialogs.length = 0;
  await click("#btn-next");
  assert.deepEqual(dialogs, [], "Next leaves the Layout step without the 'Fix the layout' alert");
  assert.equal(await step(), "preview");
  await until(`!document.querySelector('#preview-result').hidden || !!document.querySelector('#preview-errors').textContent`, "the G-code", 120000);
  assert.equal(await text("#preview-errors"), "", "the server generates the arranged job");
  const stock = (await text("#wiz-summary")).match(/stock ([\d.]+) x ([\d.]+)"/);
  assert.ok(stock, "the summary shows the stock");
  const [sw, sh] = [Number(stock[1]), Number(stock[2])];
  assert.ok(sw <= mw + 1e-6 && sh <= mh + 1e-6, `the stock ${sw} x ${sh} fits the ${mw} x ${mh} machine`);
  const fill = area / (sw * sh);
  console.log(`arranged ${job.length} parts in ${seconds} s: stock ${sw} x ${sh}" on a ${mw} x ${mh}" machine, ` +
    `parts ${area.toFixed(1)} sq in = ${(100 * fill).toFixed(0)} % of the stock`);
  assert.ok(fill >= 0.5, "the parts fill at least half the stock");

  const tool = 4 / 25.4;   // the default tool, 4 mm
  const post = (await cdp("Network.getRequestPostData", { requestId: jobRequest })).postData;
  const sent = JSON.parse(post.match(/name="job"\r\n\r\n([^\r]*)\r\n/)[1]);
  assert.equal(sent.parts.length, job.length);
  assert.ok(sent.parts.every((p) => !p.mirror), "no part is turned over");
  assert.ok(sent.parts.every((p) => p.rotation % 90 === 0), "turns are 90 deg steps");
  const polys = sent.parts.map((p) => placed(shapes[p.file_index], p));
  let least = Infinity;
  for (let i = 0; i < polys.length; i++) for (let j = i + 1; j < polys.length; j++) least = Math.min(least, polyGap(polys[i], polys[j]));
  assert.ok(least >= 3 * tool - 1e-4, `the closest parts are ${least.toFixed(4)}" apart, at least 3 tool diameters`);
  assert.ok(sw <= mw - 6 * tool + 1e-3 && sh <= mh - 6 * tool + 1e-3, "the stock keeps the edge margin");
  console.log(`closest parts ${least.toFixed(3)}" apart (3 x tool = ${(3 * tool).toFixed(3)}"), no flips`);
  await shot("3-preview");

  // A part bigger than the machine (test_part.dxf is 50.8 x 201.7 in) is named, and the layout is refused.
  await click("#btn-back"); await click("#btn-back");
  assert.equal(await step(), "parts");
  await upload(join(root, "test_part.dxf"));
  await click("#btn-next");
  assert.equal(await step(), "layout");
  const big = await arrange();
  await shot("4-too-big");
  assert.equal(big, "Doesn't fit on the machine: test_part.");
  assert.match(await text("#layout-errors"), /exceed the machine/);
  console.log(`too big: "${big}"`);
  assert.deepEqual(exceptions, [], "no uncaught errors on the page");
  console.log("ok");
} catch (e) {
  failed = true;
  console.error(e);
  if (exceptions.length) console.error("page errors:", exceptions);
} finally {
  quit();
}
process.exit(failed ? 1 : 0);
