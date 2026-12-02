// 台指期 Gamma Flip：盤中加權指數即時報價中繼（Cloudflare Worker）
// 網頁不能直接向 Yahoo Finance 要資料（跨站限制），由這支程式代抓後回傳。
// 回傳：{ok, symbol, price, prevClose, time(毫秒), src}；抓不到時 ok=false。
const ALLOW = { "^TWII": { yahoo: "%5ETWII", mis: "tse_t00.tw" } };
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36";
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS", "Access-Control-Max-Age": "86400" };
const json = (o, ttl) => new Response(JSON.stringify(o), { headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": `public, max-age=${ttl}`, ...CORS } });

async function yahoo(code) {
  for (const host of ["query1", "query2"]) {
    try {
      const r = await fetch(`https://${host}.finance.yahoo.com/v8/finance/chart/${code}?interval=1m&range=1d`, { headers: { "User-Agent": UA, Accept: "application/json" } });
      if (!r.ok) continue;
      const m = (await r.json())?.chart?.result?.[0]?.meta;
      if (m && m.regularMarketPrice > 0 && m.regularMarketTime > 0)
        return { price: m.regularMarketPrice, prevClose: m.chartPreviousClose ?? m.previousClose ?? null, time: m.regularMarketTime * 1000, src: "Yahoo Finance" };
    } catch (e) {}
  }
  return null;
}
async function mis(ch) {
  try {
    const r = await fetch(`https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=${ch}&json=1&delay=0&_=${Date.now()}`, { headers: { "User-Agent": UA, Referer: "https://mis.twse.com.tw/stock/index.jsp" } });
    if (!r.ok) return null;
    const a = (await r.json())?.msgArray?.[0];
    const z = parseFloat(a?.z), y = parseFloat(a?.y), t = parseInt(a?.tlong, 10);
    if (z > 0 && t > 0) return { price: z, prevClose: y > 0 ? y : null, time: t, src: "證交所" };
  } catch (e) {}
  return null;
}

export default {
  async fetch(req, env, ctx) {
    if (req.method === "OPTIONS") return new Response(null, { headers: CORS });
    const u = new URL(req.url), symbol = u.searchParams.get("s") || "^TWII", cfg = ALLOW[symbol];
    if (!cfg) return json({ ok: false, error: "symbol not allowed" }, 60);
    const key = new Request(`https://quote.cache/${encodeURIComponent(symbol)}`), cache = caches.default;
    const hit = await cache.match(key);
    if (hit) return hit;
    const q = (await yahoo(cfg.yahoo)) || (await mis(cfg.mis));
    const res = json(q ? { ok: true, symbol, ...q } : { ok: false, symbol, error: "no quote" }, q ? 15 : 5);
    ctx.waitUntil(cache.put(key, res.clone()));
    return res;
  },
};
