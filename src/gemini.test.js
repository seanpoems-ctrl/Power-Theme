const load = url => {
  let mod;
  jest.isolateModules(() => { process.env.REACT_APP_TV_PROXY_URL = url; mod = require("./gemini"); });
  return mod;
};
const before = process.env.REACT_APP_TV_PROXY_URL;
afterAll(() => { process.env.REACT_APP_TV_PROXY_URL = before; });

test("posts the body to the relay, with no key anywhere", async () => {
  const gemini = load("https://relay.example/");
  global.fetch = jest.fn(() => Promise.resolve({ ok: true }));
  await gemini.geminiFetch({ contents: [{ parts: [{ text: "hi" }] }] });
  const [url, init] = global.fetch.mock.calls[0];
  expect(gemini.GEMINI_ENABLED).toBe(true);
  expect(url).toBe("https://relay.example/gemini/generate");
  expect(init.method).toBe("POST");
  expect(JSON.parse(init.body)).toEqual({ contents: [{ parts: [{ text: "hi" }] }] });
  expect(JSON.stringify(init)).not.toMatch(/key/i);
});

test("is off without a relay address", () => {
  expect(load("").GEMINI_ENABLED).toBe(false);
});

// The guard for the 2026-11-29 leak: a key variable referenced anywhere under src/ would be compiled into the public site.
test("no source file reads an AI key or calls Google directly", () => {
  const fs = require("fs");
  const path = require("path");
  const files = fs.readdirSync(__dirname).filter(f => /\.(js|jsx|ts|tsx)$/.test(f) && !/\.test\./.test(f));
  expect(files.length).toBeGreaterThan(10);
  for (const f of files) {
    const text = fs.readFileSync(path.join(__dirname, f), "utf8");
    expect([f, /process\.env\.REACT_APP_[A-Z_]*GEMINI|generativelanguage\.googleapis\.com|AIza[0-9A-Za-z_-]{35}|AQ\.[0-9A-Za-z_-]{30,}/.test(text)]).toEqual([f, false]);
  }
});
