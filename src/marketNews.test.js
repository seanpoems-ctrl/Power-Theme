import { isUsMarketNews, pickMarketNews } from "./marketNews";

// The kind of stories that reached the write-up on 2026-11-29, and neighbours that must stay out.
test.each([
  "Iran rial slides to a record low as sanctions bite",
  "India's MSMEs could add $1 trillion to GDP, report says",
  "Indian firms step up use of free trade agreements",
  "Bank of England signals an interest rate cut",
  "Japan GDP shrinks for a second quarter",
  "North Korea warns over nuclear drills",
  "Nigeria inflation eases as naira steadies",
  "Nikkei hits record as Japan stocks rally on Wall Street cues",
  "Apple unveils a new iPad",
  "Why inflation matters for your savings in Australia",
  "Britain's FTSE 100 posts biggest weekly gain in eight months as miners, banks rally",
  "Iraq says oil exports that bypass SOMO amount to smuggling",
  "Canada's Trans Mountain to gauge shipping interest in oil pipeline expansion",
  "Top 10 things to watch in the stock market on Black Friday",
])("leaves out: %s", h => expect(isUsMarketNews(h)).toBe(false));

test.each([
  "Fed holds rates steady as Powell signals caution",
  "CPI rises 0.4% in October, hotter than expected",
  "Weekly jobless claims fall to a two-month low",
  "U.S. GDP revised up to 3.1% in third quarter",
  "China retaliates with new tariffs on US farm goods",
  "Trump says Canada trade deal is close",
  "OPEC+ agrees surprise cut; oil prices jump",
  "Wall Street slides as recession fears grow",
  "US sanctions Russia's largest oil producers, oil prices surge",
  "Government shutdown deadline looms for Congress",
  "China drills near Taiwan Strait raise tensions",
  "Oil notches first weekly gain in November on supply fears",
  "US Black Friday online spend rises 11% to a new high of $13.1 billion",
  "Inflation has shoppers hunting for value. That bodes well for Black Friday",
])("keeps: %s", h => expect(isUsMarketNews(h)).toBe(true));

test("only recent, unrepeated headlines, newest list order kept, capped", () => {
  const now = 1_000_000;
  const a = (headline, age = 100) => ({ headline, datetime: now - age });
  const out = pickMarketNews([a("Fed holds rates steady"), a("Fed holds rates steady"), a("Iran rial slides amid sanctions"),
    a("CPI cools in October", 49 * 3600), a("Retail sales jump"), a("Payrolls beat forecasts: jobs report")], now, 2);
  expect(out).toEqual(["Fed holds rates steady", "Retail sales jump"]);
  expect(pickMarketNews(null, now)).toEqual([]);
});
