// House AI: visitors chat on recordstick's AISA key, so they can try the app without an account.
//
// The key lives only here (Vercel env AISA_HOUSE_KEY), never in the page. The page sends just the
// conversation; this function adds its own system prompt and tools, caps the reply size, and limits
// each visitor (by IP) to HOUSE_DAILY_MESSAGES of their own messages a day, plus a ceiling on model
// calls so tool loops can't be used to get around it. Nothing is stored except those counters.
//
// Known limits: the counters live in Vercel's runtime cache, which has no atomic increment, so a burst of
// parallel requests can overshoot by about the burst size; and a client can label requests as tool
// follow-ups so they don't use up "messages". Both stay under CALLS_PER_DAY (every request counts there).
// The hard guard against abuse is the spending limit on the AISA key. For exact limits, move the counters
// to a store with atomic increments (e.g. Upstash Redis INCR).
import { getCache } from "@vercel/functions";
import { SYSTEM, TOOLS } from "../site/agent.js";

const BASE = (process.env.HOUSE_BASE_URL || "https://api.aisa.one/v1").replace(/\/+$/, "");
const DAILY = Number(process.env.HOUSE_DAILY_MESSAGES || 20);
const CALLS_PER_DAY = Number(process.env.HOUSE_DAILY_CALLS || 200);  // every request counts here, whatever it claims to be
const MAX_BODY = 250_000;                     // characters of conversation (about 60k tokens)
// The site, this team's preview deployments, and localhost outside production. Origin is only a speed bump
// (scripts can send any Origin); the daily caps and the AISA spending limit are what actually limit cost.
const ORIGINS = [/^https:\/\/(www\.)?(recordstick|rekordstick|yourenevergonnabelieveit)\.com$/, /^https:\/\/dj4eva-library(-[a-z0-9]+)?-dablclub\.vercel\.app$/,
  ...(process.env.VERCEL_ENV === "production" ? [] : [/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/])];
const UA = "recordstick/1.0 (house AI; +https://recordstick.com)";

let model = process.env.HOUSE_MODEL || null;
const memory = new Map();                     // fallback when the runtime cache isn't there (local runs)

async function pickModel(key) {
  if (model) return model;
  const r = await fetch(BASE + "/models", { headers: { authorization: "Bearer " + key, "user-agent": UA } });
  const ids = ((await r.json()).data || []).map(m => m.id);
  // Cheapest first: DeepSeek's flash model, then Qwen's, with Claude Haiku as the last resort. HOUSE_MODEL overrides.
  const PREFER = [/^deepseek-v4[.\d]*-flash$/, /^deepseek-v4.*flash/, /^qwen3[.\d]*-flash$/, /^qwen.*flash/, /claude-haiku-5/, /haiku/];
  for (const re of PREFER) { model = ids.find(id => re.test(id)); if (model) break; }
  if (!model) throw new Error("no DeepSeek, Qwen or Haiku model in the AISA model list");
  return model;
}

async function counter(name) {
  let cache = null;
  try { cache = getCache({ namespace: "house" }); } catch {}
  const get = async () => Number(cache ? await cache.get(name) : memory.get(name)) || 0;
  const set = async n => cache ? cache.set(name, n, { ttl: 26 * 3600 }) : memory.set(name, n);
  return { get, set };
}

// Echo an allowed origin back, so the page works from localhost during development too.
const allowed = request => { const o = request.headers.get("origin") || ""; return ORIGINS.some(re => re.test(o)) ? o : ""; };
const cors = origin => origin ? { "access-control-allow-origin": origin, "access-control-expose-headers": "x-house-remaining", vary: "origin" } : {};
const json = (origin, status, body, headers = {}) => new Response(JSON.stringify(body), { status,
  headers: { "content-type": "application/json", "cache-control": "no-store", ...cors(origin), ...headers } });

export function OPTIONS(request) {
  const origin = request.headers.get("origin") || "";
  if (!ORIGINS.some(re => re.test(origin))) return new Response(null, { status: 403 });
  return new Response(null, { status: 204, headers: { "access-control-allow-origin": origin, "access-control-allow-methods": "GET, POST",
    "access-control-allow-headers": "content-type", "access-control-max-age": "600", vary: "origin" } });
}

export async function POST(request) {
  const key = process.env.AISA_HOUSE_KEY;
  const origin = allowed(request);
  if (!origin) return json("", 403, { error: "origin", message: "Use the app at recordstick.com." });
  if (!key) return json(origin, 503, { error: "house_off", message: "The free AI isn't switched on. Use Pay with AISA to chat." });

  const raw = await request.text();
  if (raw.length > MAX_BODY) return json(origin, 413, { error: "too_long", message: "This chat is too long for the free AI. Start a new chat." });
  let messages;
  try { messages = JSON.parse(raw).messages; } catch { return json(origin, 400, { error: "bad_request" }); }
  if (!Array.isArray(messages) || !messages.length || messages.length > 400
      || messages.some(m => !m || !["user", "assistant", "tool"].includes(m.role))) return json(origin, 400, { error: "bad_request" });
  const clean = messages.map(m => {
    const out = { role: m.role, content: typeof m.content === "string" ? m.content : "" };
    if (m.role === "assistant" && Array.isArray(m.tool_calls)) out.tool_calls = m.tool_calls;
    if (m.role === "tool") out.tool_call_id = String(m.tool_call_id || "");
    return out;
  });

  const ip = (request.headers.get("x-real-ip") || request.headers.get("x-forwarded-for") || "unknown").split(",")[0].trim();
  const day = new Date().toISOString().slice(0, 10);
  const msgs = await counter(`m:${day}:${ip}`), calls = await counter(`c:${day}:${ip}`);
  const isNewMessage = clean[clean.length - 1].role === "user";
  let used = await msgs.get();
  const callCount = await calls.get();
  if ((isNewMessage && used >= DAILY) || callCount >= CALLS_PER_DAY) {
    return json(origin, 429, { error: "house_limit", remaining: 0,
      message: `That's today's ${DAILY} free messages. Use Pay with AISA to keep going, or come back tomorrow.` });
  }
  if (isNewMessage) await msgs.set(++used);
  await calls.set(callCount + 1);

  let upstream;
  try {
    upstream = await fetch(BASE + "/chat/completions", { method: "POST",
      headers: { "content-type": "application/json", authorization: "Bearer " + key, "user-agent": UA },
      body: JSON.stringify({ model: await pickModel(key), messages: [{ role: "system", content: /rekordstick/.test(origin) ? SYSTEM.replace(/recordstick/g, "rekordstick") : SYSTEM }, ...clean],
        tools: TOOLS, tool_choice: "auto", max_tokens: 4096 }) });
  } catch (e) {
    return json(origin, 502, { error: "upstream", message: "The free AI couldn't be reached. Try again in a moment." });
  }
  const text = await upstream.text();
  const remaining = Math.max(0, DAILY - used);
  if (!upstream.ok) {
    console.error("house upstream", upstream.status, text.slice(0, 300));
    return json(origin, upstream.status === 429 ? 429 : 502, { error: "upstream", remaining,
      message: upstream.status === 429 ? "The free AI is busy. Try again in a minute." : `The free AI had a problem (${upstream.status}). Try again.` });
  }
  return new Response(text, { status: 200, headers: { "content-type": "application/json", "cache-control": "no-store", "x-house-remaining": String(remaining), ...cors(origin) } });
}

export async function GET(request) {
  const origin = allowed(request);
  // How many free messages this visitor has left today, for the page's header.
  const ip = (request.headers.get("x-real-ip") || request.headers.get("x-forwarded-for") || "unknown").split(",")[0].trim();
  const used = await (await counter(`m:${new Date().toISOString().slice(0, 10)}:${ip}`)).get();
  return json(origin, 200, { on: !!process.env.AISA_HOUSE_KEY, daily: DAILY, remaining: Math.max(0, DAILY - used) });
}
