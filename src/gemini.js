// Every AI call from the page goes through the Cloudflare Worker (cloudflare-worker/worker.js, POST /gemini/generate), which holds the Gemini API key.
// The page has no key: never add a REACT_APP_ variable for one - Create React App compiles those into the public JavaScript.
const relayBase = () => (process.env.REACT_APP_TV_PROXY_URL || "").replace(/\/+$/, "");

/** True when the page knows where the relay is (the same address as the chart-data proxy). */
export const GEMINI_ENABLED = !!relayBase();
export const GEMINI_SETUP_HINT = "AI needs the Cloudflare relay (set REACT_APP_TV_PROXY_URL)";

/** Sends a Gemini generateContent body ({ contents, generationConfig?, tools? }) and resolves to the fetch Response; the answer has Google's shape. */
export const geminiFetch = body =>
  fetch(`${relayBase()}/gemini/generate`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
