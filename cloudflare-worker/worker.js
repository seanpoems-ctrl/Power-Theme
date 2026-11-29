/**
 * Bar-data proxy for the Trade Journal's chart modal (TradeChartModal in
 * src/App.js), which renders candles with TradingView's Lightweight Charts
 * (Apache-2.0, npm package "lightweight-charts" — not the licensed "Advanced
 * Charts" library).
 *
 * Browsers can't call Yahoo Finance's chart API directly — no CORS headers
 * (verified live: a fetch() from the deployed GitHub Pages origin fails with
 * "Failed to fetch"). Server-to-server calls (scraper.py's yfinance, and this
 * Worker) aren't affected — CORS is a browser-enforced restriction only.
 *
 * This Worker re-serves Yahoo's chart data with permissive CORS headers so
 * the browser can fetch real OHLCV bars for whatever ticker/date range a
 * trade needs.
 *
 * Endpoint:
 *   GET /bars?symbol=AAPL&resolution=D&from=<unix_seconds>&to=<unix_seconds>
 *   -> { bars: [{ time, open, high, low, close, volume }, ...] }
 *
 * resolution follows TradingView's convention: "1","5","15","30","60","D",
 * "W","M" (minutes, or D/W/M).
 *
 * FINVIZ SCREENER RELAY (added 2026-11-26): GitHub's runners are refused (HTTP 403) by finviz.com's SCREENER pages for hours at a time, which stopped the
 * nightly scrape (scraper.py) from reading any stock lists. This Worker fetches the same page from Cloudflare's network and hands it back:
 *   GET /finviz/screener/stocks?v=141&f=industry_biotechnology&r=1   ->  the HTML of https://finviz.com/screener/stocks?<same query>
 * ONLY that one path is relayed (nothing else on finviz.com, no other host), nothing is cached, and if the Worker has a RELAY_KEY secret set
 * (`wrangler secret put RELAY_KEY`) the caller must send it in an `x-relay-key` header. scraper.py asks this relay first when TV_PROXY_URL is set.
 *
 * GEMINI RELAY (added 2026-11-29): the page used to call Google's Gemini API itself, which compiled the API key into the public site's JavaScript.
 * It now posts here and this Worker adds the key, which exists only as the Worker secret GEMINI_API_KEY (`wrangler secret put GEMINI_API_KEY`):
 *   POST /gemini/generate   { contents, generationConfig?, tools? }   ->  Google's answer for gemini-2.5-flash, unchanged
 * Limits, because anything a public page can call, others can try to call: only the origins in ALLOWED_ORIGINS (wrangler.toml), one text-only turn of
 * bounded size, a fixed model, capped output and thinking tokens, Google Search as the only tool, and per-address + overall rate limits.  An Origin
 * header can be forged outside a browser, so these narrow misuse but cannot stop a determined caller: keep a usage limit on the key at Google too.
 *
 * BLANK LATEST DAILY CANDLE (patched 2026-10-13): for some tickers Yahoo returns
 * the newest daily row with null open/high/low/close for hours after the close
 * (the session isn't consolidated yet — seen on ABCL and LITE for Oct 12 while MSTR
 * was fine). Those null rows are dropped below, so the chart silently ended a day
 * early. For daily requests the Worker now rebuilds that one candle from the
 * day's 5-minute regular-session bars (open = first open, high = max, low = min,
 * close = last close, volume = sum). It's an approximation of the official
 * closing-auction print, and it only kicks in when Yahoo's own row is blank.
 */

const TV_RESOLUTION_TO_YAHOO_INTERVAL = {
  "1": "1m", "5": "5m", "15": "15m", "30": "30m", "60": "1h", "120": "1h",
  "D": "1d", "1D": "1d", "W": "1wk", "1W": "1wk", "M": "1mo", "1M": "1mo",
};

// Yahoo intraday intervals only keep a limited lookback (1m: ~7d, up to 60m:
// ~2yr) — callers requesting an older intraday range than Yahoo will serve
// get an empty result, which is expected; TradingView shows "no data" for
// that range rather than erroring.

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === "/gemini/generate") return handleGemini(request, env);      // has its own, stricter CORS
    if (request.method === "OPTIONS") return withCors(new Response(null, { status: 204 }));

    if (url.pathname === "/finviz/screener/stocks") return handleFinvizScreener(request, url, env);
    if (url.pathname !== "/bars") return withCors(json({ error: "not found" }, 404));

    const symbol = url.searchParams.get("symbol");
    const resolution = url.searchParams.get("resolution") || "D";
    const from = url.searchParams.get("from");
    const to = url.searchParams.get("to");
    if (!symbol || !from || !to) return withCors(json({ error: "symbol, from, to are required" }, 400));

    const interval = TV_RESOLUTION_TO_YAHOO_INTERVAL[resolution] || "1d";

    // Cache historical bar responses at the edge — trade-review lookups are
    // for fixed past windows, so a 5-minute TTL just absorbs repeat clicks on
    // the same trade without ever serving stale *live* data (this app never
    // asks for "now" through this endpoint, only bounded past ranges).
    const cacheKey = new Request(url.toString(), request);
    const cache = caches.default;
    const cached = await cache.match(cacheKey);
    if (cached) return withCors(cached);

    const yahooUrl =
      `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}` +
      `?interval=${interval}&period1=${from}&period2=${to}&includePrePost=false`;

    let yahooRes;
    try {
      yahooRes = await fetch(yahooUrl, { headers: { "User-Agent": "Mozilla/5.0 (compatible; PowerThemeProxy/1.0)" } });
    } catch (e) {
      // Can't reach Yahoo at all — plausibly transient, worth a retry.
      return withCors(json({ error: `upstream fetch failed: ${e.message}` }, 502));
    }
    if (!yahooRes.ok) {
      // Yahoo returns 4xx (commonly 422) for a request that's permanently
      // invalid for this range — e.g. intraday bars further back than it
      // retains (~60 days) — versus 429/5xx, which are the actual
      // transient cases worth retrying. Forwarding 422 vs 502 lets the
      // client stop retrying immediately on the former instead of wasting
      // several retries + backoff on something no amount of retrying fixes
      // (this mattered a lot at journal-wide backfill scale: retrying a
      // permanently-out-of-range request for every old trade in a large
      // batch was slow for zero benefit).
      const retryable = yahooRes.status === 429 || yahooRes.status >= 500;
      return withCors(json({ error: `Yahoo returned ${yahooRes.status}` }, retryable ? 502 : 422));
    }

    let data;
    try {
      data = await yahooRes.json();
    } catch {
      return withCors(json({ error: "Yahoo returned non-JSON" }, 502));
    }

    const result = data?.chart?.result?.[0];
    const err = data?.chart?.error;
    if (err) return withCors(json({ error: err.description || "Yahoo chart error" }, 422));
    if (!result) return withCors(json({ error: "no data for symbol" }, 422));

    const timestamps = result.timestamp || [];
    const quote = result.indicators?.quote?.[0] || {};

    // Fill a blank newest daily candle from intraday data (daily resolution only).
    if (interval === "1d" && timestamps.length) {
      const i = timestamps.length - 1;
      if (quote.close?.[i] == null) {
        const day = await dayFromIntraday(symbol, timestamps[i]);
        if (day) {
          quote.open[i] = day.open; quote.high[i] = day.high; quote.low[i] = day.low;
          quote.close[i] = day.close; quote.volume[i] = day.volume;
        }
      }
    }
    const bars = timestamps
      .map((t, i) => ({
        time: t * 1000, // TradingView bar.time is ms since epoch
        open: quote.open?.[i],
        high: quote.high?.[i],
        low: quote.low?.[i],
        close: quote.close?.[i],
        volume: quote.volume?.[i] ?? 0,
      }))
      .filter(b => b.open != null && b.high != null && b.low != null && b.close != null);

    const response = json({ bars, symbol, resolution });
    response.headers.set("Cache-Control", "public, max-age=300");
    ctx.waitUntil(cache.put(cacheKey, response.clone()));
    return withCors(response);
  },
};

// ── Gemini relay ───────────────────────────────────────────────────────────────────────────────────────────────────────────
const GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent";
const GEMINI_MAX_CHARS = 150000;      // the largest page prompt (market write-up with its data) is far below this
const GEMINI_MAX_OUTPUT = 16384;
const GEMINI_MAX_THINKING = 2048;

const clamp = (v, lo, hi, fallback) => (Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : fallback);

// Rebuilds the request from the few fields the page uses; everything else a caller sends is dropped. Returns { body } or { error }.
function cleanGeminiRequest(input) {
  const contents = input?.contents;
  if (!Array.isArray(contents) || contents.length !== 1) return { error: "contents must be one turn" };
  const parts = contents[0]?.parts;
  if (!Array.isArray(parts) || !parts.length || parts.length > 4 || !parts.every(p => typeof p?.text === "string" && Object.keys(p).length === 1)) {
    return { error: "only text parts are accepted" };
  }
  if (parts.reduce((n, p) => n + p.text.length, 0) > GEMINI_MAX_CHARS) return { error: "prompt too long" };
  const g = input.generationConfig || {};
  const generationConfig = {
    maxOutputTokens: clamp(g.maxOutputTokens, 1, GEMINI_MAX_OUTPUT, GEMINI_MAX_OUTPUT),
    thinkingConfig: { thinkingBudget: clamp(g.thinkingConfig?.thinkingBudget, 0, GEMINI_MAX_THINKING, 1024) },
  };
  if (Number.isFinite(g.temperature)) generationConfig.temperature = clamp(g.temperature, 0, 1, 0.3);
  const body = { contents: [{ parts: parts.map(p => ({ text: p.text })) }], generationConfig };
  if (input.tools !== undefined) {
    if (JSON.stringify(input.tools) !== JSON.stringify([{ google_search: {} }])) return { error: "only the google_search tool is accepted" };
    body.tools = [{ google_search: {} }];
  }
  return { body };
}

async function handleGemini(request, env) {
  const origin = request.headers.get("Origin") || "";
  const allowed = (env.ALLOWED_ORIGINS || "").split(",").map(s => s.trim()).filter(Boolean);
  const cors = allowed.includes(origin)
    ? { "Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "POST, OPTIONS", "Access-Control-Allow-Headers": "Content-Type", "Vary": "Origin" }
    : {};
  const reply = (body, status) => new Response(body, { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...cors } });
  const fail = (message, status) => reply(JSON.stringify({ error: { message, code: status } }), status);     // same shape as Google's errors

  if (!allowed.includes(origin)) return fail("origin not allowed", 403);
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (request.method !== "POST") return fail("POST only", 405);
  if (!env.GEMINI_API_KEY) return fail("Gemini relay is not configured (the Worker has no GEMINI_API_KEY secret)", 503);

  const who = request.headers.get("CF-Connecting-IP") || "unknown";
  for (const [limiter, key] of [[env.GEMINI_PER_IP, who], [env.GEMINI_TOTAL, "all"]]) {
    if (limiter && !(await limiter.limit({ key })).success) return fail("too many AI requests, try again in a minute", 429);
  }

  const text = await request.text();
  if (text.length > GEMINI_MAX_CHARS * 2) return fail("request too large", 413);
  let input;
  try { input = JSON.parse(text); } catch { return fail("body must be JSON", 400); }
  const { body, error } = cleanGeminiRequest(input);
  if (error) return fail(error, 400);

  let res;
  try {
    res = await fetch(GEMINI_URL, { method: "POST", headers: { "Content-Type": "application/json", "x-goog-api-key": env.GEMINI_API_KEY }, body: JSON.stringify(body) });
  } catch {
    return fail("could not reach Gemini", 502);
  }
  const answer = await res.text();
  return reply(answer.split(env.GEMINI_API_KEY).join("[redacted]"), res.status);
}

// Finviz screener relay: one allow-listed path, GET only, same query string, HTML passed through with Finviz's own status code (scraper.py decides what a
// 403 / 404 means). `x-finviz-relay: 1` marks a response that really came through the relay (vs a generic 404 from a Worker without this route).
async function handleFinvizScreener(request, url, env) {
  if (request.method !== "GET") return withCors(json({ error: "GET only" }, 405));
  if (env.RELAY_KEY && request.headers.get("x-relay-key") !== env.RELAY_KEY) return withCors(json({ error: "forbidden" }, 403));
  let res;
  try {
    res = await fetch("https://finviz.com/screener/stocks" + url.search, {
      headers: {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
      },
      redirect: "follow",
    });
  } catch (e) {
    return withCors(json({ error: `upstream fetch failed: ${e.message}` }, 502));
  }
  const body = await res.text();
  return withCors(new Response(body, { status: res.status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "x-finviz-relay": "1" } }));
}

// One session's OHLCV from Yahoo's 5-minute bars. `dayStartSec` is the daily candle's timestamp (the session open). Returns null when there
// are no regular-session bars for that day (e.g. before the open, a holiday, or a symbol Yahoo has no intraday data for).
async function dayFromIntraday(symbol, dayStartSec) {
  try {
    const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}` +
      `?interval=5m&period1=${dayStartSec - 3600}&period2=${dayStartSec + 86400}&includePrePost=false`;
    const res = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0 (compatible; PowerThemeProxy/1.0)" } });
    if (!res.ok) return null;
    const r = (await res.json())?.chart?.result?.[0];
    const ts = r?.timestamp || [];
    const q = r?.indicators?.quote?.[0] || {};
    let open = null, high = -Infinity, low = Infinity, close = null, volume = 0, n = 0;
    for (let k = 0; k < ts.length; k++) {
      if (ts[k] < dayStartSec - 60 || ts[k] > dayStartSec + 7 * 3600) continue;     // this session only (regular hours are 6.5 h)
      if (q.open?.[k] == null || q.high?.[k] == null || q.low?.[k] == null || q.close?.[k] == null) continue;
      if (open == null) open = q.open[k];
      high = Math.max(high, q.high[k]);
      low = Math.min(low, q.low[k]);
      close = q.close[k];
      volume += q.volume?.[k] ?? 0;
      n++;
    }
    return n ? { open, high, low, close, volume } : null;
  } catch {
    return null;
  }
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } });
}

function withCors(res) {
  const headers = new Headers(res.headers);
  headers.set("Access-Control-Allow-Origin", "*"); // public read-only price data, no auth/secrets involved
  headers.set("Access-Control-Allow-Methods", "GET, OPTIONS");
  headers.set("Access-Control-Allow-Headers", "Content-Type, x-relay-key");
  return new Response(res.body, { status: res.status, headers });
}
