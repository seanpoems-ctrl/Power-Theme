// Tests for the Worker's Gemini relay.  Run from the repo root:  node --test cloudflare-worker/worker.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// worker.js is an ES module without a package.json of its own, so load its source as one.
const source = readFileSync(new URL("./worker.js", import.meta.url));
const worker = (await import(`data:text/javascript;base64,${source.toString("base64")}`)).default;

const SITE = "https://seanpoems-ctrl.github.io";
const KEY = "test-key-not-real";
const env = (extra = {}) => ({ GEMINI_API_KEY: KEY, ALLOWED_ORIGINS: `${SITE},http://localhost:3002`, ...extra });
const ask = (body, { origin = SITE, method = "POST", ip = "1.2.3.4" } = {}) =>
  new Request("https://w.example/gemini/generate", { method, headers: { Origin: origin, "Content-Type": "application/json", "CF-Connecting-IP": ip },
    body: method === "POST" ? (typeof body === "string" ? body : JSON.stringify(body)) : undefined });
const good = { contents: [{ parts: [{ text: "hello" }] }], generationConfig: { temperature: 0.3, maxOutputTokens: 8192, thinkingConfig: { thinkingBudget: 2048 } } };

function google(t, reply = () => new Response(JSON.stringify({ candidates: [] }), { status: 200 })) {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => { calls.push({ url: String(url), init }); return reply(); });
  return calls;
}

test("a page request is forwarded with the key in a header, never in the address", async t => {
  const calls = google(t);
  const res = await worker.fetch(ask(good), env());
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), SITE);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].url.endsWith("gemini-2.5-flash:generateContent") && !calls[0].url.includes(KEY));
  assert.equal(calls[0].init.headers["x-goog-api-key"], KEY);
  assert.deepEqual(JSON.parse(calls[0].init.body), good);
});

test("other sites, missing origin and preflights", async t => {
  const calls = google(t);
  for (const origin of ["https://evil.example", "", `${SITE}.evil.example`]) {
    const res = await worker.fetch(ask(good, { origin }), env());
    assert.equal(res.status, 403);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), null);
  }
  const pre = await worker.fetch(ask(null, { method: "OPTIONS" }), env());
  assert.equal(pre.status, 204);
  assert.match(pre.headers.get("Access-Control-Allow-Methods"), /POST/);
  assert.equal((await worker.fetch(ask(null, { method: "GET" }), env())).status, 405);
  assert.equal(calls.length, 0);
});

test("only bounded text requests get through, and limits are capped", async t => {
  const calls = google(t);
  const bad = [
    "not json",
    { contents: [] },
    { contents: [good.contents[0], good.contents[0]] },
    { contents: [{ parts: [{ inline_data: { data: "x" } }] }] },
    { contents: [{ parts: [{ text: "a", file_data: {} }] }] },
    { contents: [{ parts: [{ text: "x".repeat(150001) }] }] },
    { ...good, tools: [{ code_execution: {} }] },
  ];
  for (const b of bad) assert.equal((await worker.fetch(ask(b), env())).status, 400, JSON.stringify(b).slice(0, 60));
  assert.equal(calls.length, 0);
  await worker.fetch(ask({ contents: good.contents, model: "gemini-ultra", safetySettings: [], tools: [{ google_search: {} }],
    generationConfig: { maxOutputTokens: 999999, candidateCount: 8, thinkingConfig: { thinkingBudget: 99999 } } }), env());
  assert.deepEqual(JSON.parse(calls[0].init.body), { contents: good.contents, tools: [{ google_search: {} }],
    generationConfig: { maxOutputTokens: 16384, thinkingConfig: { thinkingBudget: 2048 } } });
});

test("rate limits, a missing secret, and Google errors", async t => {
  const calls = google(t, () => new Response(`{"error":{"message":"bad key ${KEY}"}}`, { status: 400 }));
  const limiter = ok => ({ keys: [], async limit({ key }) { this.keys.push(key); return { success: ok }; } });
  const perIp = limiter(false);
  assert.equal((await worker.fetch(ask(good), env({ GEMINI_PER_IP: perIp }))).status, 429);
  assert.deepEqual(perIp.keys, ["1.2.3.4"]);
  assert.equal((await worker.fetch(ask(good), env({ GEMINI_PER_IP: limiter(true), GEMINI_TOTAL: limiter(false) }))).status, 429);
  assert.equal(calls.length, 0);
  const unset = await worker.fetch(ask(good), env({ GEMINI_API_KEY: undefined }));
  assert.equal(unset.status, 503);
  assert.match((await unset.json()).error.message, /not configured/);
  const err = await worker.fetch(ask(good), env());
  assert.equal(err.status, 400);
  assert.ok(!(await err.text()).includes(KEY));                                          // never echoed back
});

test("the older routes still answer as before", async () => {
  const res = await worker.fetch(new Request("https://w.example/nothing"), env());
  assert.equal(res.status, 404);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
  assert.equal((await worker.fetch(new Request("https://w.example/bars"), env())).status, 400);
});
