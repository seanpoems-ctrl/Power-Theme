# Bar-data proxy

Serves historical OHLCV bars for the Trade Journal's chart modal, which
renders candles with TradingView's Lightweight Charts (Apache-2.0, plain npm
package — not the licensed "Advanced Charts" library, which was evaluated and
declined). Exists because browsers can't call Yahoo Finance's chart API
directly (CORS-blocked — verified: a `fetch()` from the deployed GitHub Pages
origin returns "Failed to fetch"). This Worker fetches Yahoo server-side
(same as `scraper.py`'s `yfinance` calls, unaffected by CORS) and re-serves
it with permissive CORS headers.

## Deploy it yourself (I can't do this step — needs your Cloudflare account)

1. **Create a free Cloudflare account** at https://dash.cloudflare.com/sign-up
   if you don't have one already.
2. Install the CLI and log in (run from this `cloudflare-worker/` directory):
   ```bash
   npm install -g wrangler
   wrangler login
   ```
   This opens a browser tab to authorize the CLI against your account — no
   credentials are typed anywhere, just an OAuth approval click.
3. Deploy:
   ```bash
   wrangler deploy
   ```
   Wrangler prints the live URL, something like:
   `https://power-theme-tv-proxy.<your-subdomain>.workers.dev`

4. **Add it as a GitHub Actions secret** named `TV_PROXY_URL` — repo
   Settings → Secrets and variables → Actions → New repository secret.
   `deploy.yml` and `daily-scrape-deploy.yml` already read it into
   `REACT_APP_TV_PROXY_URL` at build time (same pattern as
   `REACT_APP_FINNHUB_KEY`), so the next deploy after you add the secret
   picks it up automatically — no code change needed on my end.
5. For local dev, add the same URL to a `.env.local` file in the repo root
   (gitignored):
   ```
   REACT_APP_TV_PROXY_URL=https://power-theme-tv-proxy.<your-subdomain>.workers.dev
   ```

Until the secret/env var is set, the chart modal falls back to TradingView's
public widget (no drawn markers) instead of erroring.

## Test it once deployed

```bash
curl "https://power-theme-tv-proxy.<your-subdomain>.workers.dev/bars?symbol=AAPL&resolution=D&from=1750000000&to=1758000000"
```
Should return `{"bars":[{"time":...,"open":...,"high":...,"low":...,"close":...,"volume":...}, ...]}`.

## Cost

Cloudflare Workers' free tier is 100,000 requests/day — this proxy is only
called when you open a trade's chart in the journal, so you will not get
close to that limit.


## Finviz screener relay (added 2026-11-26) — needs a one-time redeploy

`scraper.py` reads stock lists from finviz.com's screener, which answers GitHub's runners with HTTP 403 for hours at a time. This Worker now also relays
that one page from Cloudflare's network:

```
GET https://<your-worker>/finviz/screener/stocks?v=141&f=industry_biotechnology&r=1   ->  https://finviz.com/screener/stocks?v=141&f=industry_biotechnology&r=1
```

Only `/finviz/screener/stocks` is relayed (GET only, nothing cached, no other host or path). To switch it on:

1. Redeploy the Worker so it has the new route (from this directory): `wrangler deploy`
2. Test it: `curl -i "https://<your-worker>/finviz/screener/stocks?v=141&f=industry_biotechnology"` should print `x-finviz-relay: 1` and HTML containing `fv-table`.
   An HTTP 403 with the same header means Finviz refused Cloudflare's network too (the relay then does not help; the scraper falls back to direct calls).
3. Nothing else to configure: `daily-scrape-deploy.yml` already passes the existing `TV_PROXY_URL` secret to the scraper, which asks the relay first.
4. Optional lock: `wrangler secret put RELAY_KEY`, then add the same value as a GitHub Actions secret named `FINVIZ_RELAY_KEY`. Without it anyone who knows the
   Worker URL can fetch Finviz screener pages through it.


## Gemini relay (added 2026-11-29) — set up BEFORE pushing the matching page change

The page used to call Google's Gemini API itself, so the API key was compiled into the public site's JavaScript. The page now posts to
`POST <worker>/gemini/generate` (`src/gemini.js`) and the Worker adds the key. Run these from this directory (`cloudflare-worker/`):

1. Create a NEW key in Google AI Studio (the old one has been public). Give it its own usage limit there.
2. Store it in the Worker. The command asks for the value; it is never written to a file:
   ```powershell
   npx wrangler secret put GEMINI_API_KEY
   ```
3. Publish the Worker (needs a recent Wrangler for the `[[ratelimits]]` settings; `npx wrangler@latest deploy` if it complains):
   ```powershell
   npx wrangler deploy
   ```
4. Test it (replace the address). It should print a short reply from the model:
   ```powershell
   Invoke-RestMethod -Method Post -Uri "https://<your-worker>/gemini/generate" -Headers @{ Origin = "https://seanpoems-ctrl.github.io" } -ContentType "application/json" -Body '{"contents":[{"parts":[{"text":"Say OK"}]}]}' | ConvertTo-Json -Depth 6
   ```
5. Push the page change, so the site is rebuilt without any key.
6. Put the new key in the GitHub Actions secret `GEMINI_API_KEY` (the Python scripts use it) and in your local `.env`; remove any `REACT_APP_GEMINI_KEY` line.
7. Delete the OLD key in Google AI Studio.

What protects the relay: allowed web origins (`ALLOWED_ORIGINS` in `wrangler.toml`), one text-only turn of limited size, a fixed model, capped output
and thinking tokens, Google Search as the only tool, and rate limits (12 requests a minute per address, 30 overall, counted per Cloudflare location).
An `Origin` header can be forged outside a browser, so this narrows misuse but cannot prevent it: the usage limit on the key at Google is the real cap.

Tests: `node --test cloudflare-worker/worker.test.mjs` (from the repo root).
