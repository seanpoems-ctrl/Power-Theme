// Which general-news headlines go into the Market Situation write-up: events that can move the US stock market.
// The feed (Finnhub "general") is worldwide, so a topic word alone is not enough - on 2026-11-29 the write-up was handed three stories about
// India's small businesses / trade agreements and Iran's currency because they said "GDP", "trade agreement" and "sanctions".

// Topics worth reporting at all (Fed and monetary policy, major data, trade / geopolitical shocks).
const TOPIC = new RegExp(
  "FOMC|Federal Reserve|Fed\\s+(Chair|rate|cut|hike|pivot|pause|holds|raises|signals|minutes|officials?|governor)|Powell|" +
  "rate cut|rate hike|interest rate|monetary policy|" +
  "\\bCPI\\b|\\bPCE\\b|nonfarm payroll|jobs report|\\bNFP\\b|unemployment rate|jobless claims|\\bGDP\\b|gross domestic product|" +
  "credit downgrade|credit rating|bank failure|bank run|systemic risk|debt ceiling|government shutdown|" +
  "ISM manufacturing|ISM services|services PMI|manufacturing PMI|producer price|\\bPPI\\b|retail sales|\\bJOLTS\\b|job openings|" +
  "consumer confidence|Michigan sentiment|consumer sentiment|inflation|" +
  "tariff|trade war|trade deal|trade agreement|export control|semiconductor ban|chip ban|" +
  "Taiwan Strait|China.{0,15}Taiwan|\\bOPEC\\b|oil production|oil shock|oil price|sanctions|recession|geopolitical|nuclear|war escalation|" +
  "Black Friday|Cyber Monday|holiday sales|holiday spending|consumer spending|online spend", "i");
// Oil moves US stocks wherever the story happens.
const OIL = /\bOPEC\b|oil prices?|oil shock|oil production|^Oil (notches|rises|falls|jumps|slides|settles|gains|climbs|drops|surges|slumps|posts)|\bcrude (oil )?(rises|falls|jumps|slides|settles|gains)/i;

// Named US markets (and oil, above).
const MARKET = /Wall Street|S&P ?500|\bS&P\b|Nasdaq|Dow Jones|\bDow\b|stock futures|Treasury yields?|\bOPEC\b|oil prices?|oil shock|crude (oil|prices)/i;
// "Top 10 things to watch" style lists are not events.
const LISTICLE = /things to (watch|know)|^top \d+\b|^\d+ (things|stocks|charts)\b|how to |here's what/i;
// The story is about the United States. "US" is matched case-sensitively so the word "us" does not count.
const US = /\bUS\b|\bU\.S\.|\bUSA\b|\bAmerican?\b|\bUnited States\b|White House|Washington|\bTrump\b|\bCongress\b|\bSenate\b|\bFed\b|Federal Reserve|\bFOMC\b|\bPowell\b/;
// Another country's domestic story.
const FOREIGN = new RegExp(
  "\\b(India|Pakistan|Bangladesh|Sri Lanka|Nepal|Iran|Iraq|Nigeria|Kenya|Ghana|South Africa|Egypt|Turkey|Argentina|Brazil|Chile|Colombia|Peru|Mexico|" +
  "Canada|U\\.?K\\.?|Britain|British|England|Europe|European|euro zone|eurozone|Germany|German|France|French|Italy|Spain|Poland|Sweden|Norway|Switzerland|" +
  "Swiss|Japan|China|Chinese|Korea|Australia|New Zealand|Russia|Ukraine|Israel|Gaza|Saudi|UAE|Philippines|Indonesia|Malaysia|Thailand|Vietnam|Singapore|" +
  "Hong Kong|Taiwan)(?:'s|n|ns)?\\b|\\b(Indian|Iranian|Israeli|Russian|Japanese|Korean|Australian|Brazilian|Turkish|Canadian|Mexican|" +
  "ECB|BOJ|BoE|RBI|PBOC|RBA|RBNZ|rupee|rial|naira|lira|yen|yuan)\\b", "i");
// Policy fights that reach US stocks when a story links them to the US.
const TRADE_POLICY = /tariff|trade war|trade deal|trade agreement|export control|semiconductor|chip/i;
// Topics that mean "the US one" when no country is named ("CPI hotter than expected", "rate cut hopes").
const US_BY_DEFAULT = /FOMC|Federal Reserve|\bFed\b|Powell|rate cut|rate hike|\bCPI\b|\bPCE\b|payroll|jobs report|\bNFP\b|jobless claims|ISM |\bPPI\b|producer price|retail sales|\bJOLTS\b|job openings|consumer confidence|Michigan|consumer sentiment|government shutdown|debt ceiling|tariff|Taiwan Strait|China.{0,15}Taiwan|chip ban|semiconductor ban|bank failure|bank run|Black Friday|Cyber Monday|holiday sales|holiday spending|consumer spending|online spend/i;

/** True when a headline belongs in a US stock-market write-up. */
export function isUsMarketNews(headline) {
  const h = String(headline || "");
  if (LISTICLE.test(h)) return false;
  if (MARKET.test(h) && !/\b(India|Indian|Japan|Nikkei|China|Europe)/i.test(h)) return true;
  if (OIL.test(h)) return true;
  if (!TOPIC.test(h)) return false;
  if (/Taiwan Strait|China.{0,15}Taiwan/i.test(h)) return true;
  if (FOREIGN.test(h)) return US.test(h) && TRADE_POLICY.test(h);
  return US.test(h) || US_BY_DEFAULT.test(h);
}

/**
 * The newest relevant headlines of the last 48 hours, without repeats (Finnhub article objects in, strings out).
 * `extra` (optional RegExp) also lets through headlines about instruments that had a big move today (Bitcoin, gold, the dollar ...), wherever the
 * story happens; it is built from the moved assets only (src/crossAsset.js), so quiet assets never crowd the list. Listicles stay out.
 */
export function pickMarketNews(articles, nowSec = Date.now() / 1000, max = 6, extra = null) {
  const cutoff = nowSec - 48 * 3600;
  const wanted = h => isUsMarketNews(h) || (extra && !LISTICLE.test(h) && extra.test(h));
  const picked = (Array.isArray(articles) ? articles : []).filter(a => a?.datetime > cutoff && wanted(String(a.headline || ""))).map(a => a.headline.trim());
  return [...new Set(picked)].slice(0, extra ? max + 2 : max);
}

/** Finnhub "crypto" category: the newest few headlines of the last 48 hours (only asked for on a day Bitcoin or Ethereum made a big move). */
export function pickCryptoNews(articles, nowSec = Date.now() / 1000, max = 3) {
  const cutoff = nowSec - 48 * 3600;
  const picked = (Array.isArray(articles) ? articles : []).filter(a => a?.datetime > cutoff && a.headline && !LISTICLE.test(a.headline)).map(a => a.headline.trim());
  return [...new Set(picked)].slice(0, max);
}
