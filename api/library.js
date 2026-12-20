// The cloud library: a passphrase lets the site sign presigned download links for one private R2 bucket.
//
// The bucket holds a copy of the stick (see CLOUD-PLAN.md): audio under audio/<sha256>, PIONEER/ under
// pioneer/PIONEER/, and manifest.json listing every stick path with its key, size and checksum. This function
// only ever signs GETs for paths in that manifest — never writes, never lists, never a key it wasn't told about.
// The R2 keys here are the read-only token; music goes straight from R2 to the browser, not through Vercel.
//
// Env (Vercel project settings, never the repo):
//   R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY  (the read-only token)
//   LIBRARY_PASSPHRASE_SHA256   sha256 hex of the passphrase (preferred) — or LIBRARY_PASSPHRASE
//
// POST {passphrase} -> a 30-day cookie. GET ?path=/Contents/x.mp3 -> {url} (1 h). GET ?manifest=1 -> {url} for
// manifest.json. GET with nothing -> {signed_in} for the page's button. POST {logout:true} clears the cookie.
import { getCache } from "@vercel/functions";

const ORIGINS = [/^https:\/\/(www\.)?(recordstick|rekordstick|yourenevergonnabelieveit)\.com$/, /^https:\/\/dj4eva-library(-[a-z0-9]+)?-dablclub\.vercel\.app$/,
  ...(process.env.VERCEL_ENV === "production" ? [] : [/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/])];
const COOKIE = "rslib", DAYS = 30, LINK_SECONDS = 3600;
const TRIES = 8, LOCK_MINUTES = 10;        // per IP: 8 wrong passphrases lock it out for 10 minutes
const memory = new Map();                  // counter fallback when the runtime cache isn't there (local runs)
let manifestPromise = null;                // the manifest, fetched once per function instance

const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
const sha256 = async (data) => hex(await crypto.subtle.digest("SHA-256", typeof data === "string" ? new TextEncoder().encode(data) : data));
const hmac = async (key, msg) => {
  const k = await crypto.subtle.importKey("raw", typeof key === "string" ? new TextEncoder().encode(key) : key,
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return crypto.subtle.sign("HMAC", k, new TextEncoder().encode(msg));
};

async function passHash() {
  if (process.env.LIBRARY_PASSPHRASE_SHA256) return process.env.LIBRARY_PASSPHRASE_SHA256.toLowerCase();
  if (process.env.LIBRARY_PASSPHRASE) return sha256(process.env.LIBRARY_PASSPHRASE);
  return null;
}

async function cookieToken() {   // signed with the passphrase itself: changing it ends every session
  const h = await passHash();
  const until = Math.floor(Date.now() / 1000) + DAYS * 86400;
  const sig = hex(await hmac("rslib|" + h, String(until)));
  return `${until}.${sig}`;
}
async function signedIn(request) {
  const h = await passHash();
  if (!h) return false;
  const m = (request.headers.get("cookie") || "").match(new RegExp(`(?:^|;\\s*)${COOKIE}=([0-9]+)\\.([0-9a-f]{64})`));
  if (!m || +m[1] < Date.now() / 1000) return false;
  const want = hex(await hmac("rslib|" + h, m[1]));
  return want.length === m[2].length && [...want].every((c, i) => c === m[2][i]);
}

async function counter(name) {
  let cache = null;
  try { cache = getCache({ namespace: "library" }); } catch {}
  const get = async () => Number(cache ? await cache.get(name) : memory.get(name)) || 0;
  const set = async n => cache ? cache.set(name, n, { ttl: LOCK_MINUTES * 60 + 60 }) : memory.set(name, n);
  return { get, set };
}

// A missing Origin header is a same-origin request (cross-site fetch always sends one, and SameSite=Strict
// keeps the cookie off cross-site navigations): allowed, and no CORS headers are needed. null = not allowed.
const allowed = request => { const o = request.headers.get("origin"); return o == null ? "" : ORIGINS.some(re => re.test(o)) ? o : null; };
const cors = origin => origin ? { "access-control-allow-origin": origin, "access-control-allow-credentials": "true", vary: "origin" } : {};
const json = (origin, status, body, headers = {}) => new Response(JSON.stringify(body), { status,
  headers: { "content-type": "application/json", "cache-control": "no-store", ...cors(origin), ...headers } });

export function OPTIONS(request) {
  const origin = request.headers.get("origin") || "";
  if (!ORIGINS.some(re => re.test(origin))) return new Response(null, { status: 403 });
  return new Response(null, { status: 204, headers: { "access-control-allow-origin": origin, "access-control-allow-credentials": "true",
    "access-control-allow-methods": "GET, POST", "access-control-allow-headers": "content-type", "access-control-max-age": "600", vary: "origin" } });
}

/* --- S3 SigV4 presigned GET (R2 speaks S3; region is "auto") --- */
const encSeg = s => encodeURIComponent(s).replace(/[!'()*]/g, c => "%" + c.charCodeAt(0).toString(16).toUpperCase());
async function presign(key) {
  const { R2_ACCOUNT_ID: acc, R2_BUCKET: bucket, R2_ACCESS_KEY_ID: kid, R2_SECRET_ACCESS_KEY: secret } = process.env;
  const host = `${acc}.r2.cloudflarestorage.com`, uri = "/" + bucket + "/" + key.split("/").map(encSeg).join("/");
  const now = new Date(), pad = n => String(n).padStart(2, "0");
  const date = `${now.getUTCFullYear()}${pad(now.getUTCMonth() + 1)}${pad(now.getUTCDate())}`;
  const amz = `${date}T${pad(now.getUTCHours())}${pad(now.getUTCMinutes())}${pad(now.getUTCSeconds())}Z`;
  const scope = `${date}/auto/s3/aws4_request`;
  const q = new URLSearchParams({ "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": `${kid}/${scope}`,
    "X-Amz-Date": amz, "X-Amz-Expires": String(LINK_SECONDS), "X-Amz-SignedHeaders": "host" });
  const query = [...q.entries()].sort(([a], [b]) => a < b ? -1 : 1).map(([k, v]) => `${encSeg(k)}=${encSeg(v)}`).join("&");
  const canonical = `GET\n${uri}\n${query}\nhost:${host}\n\nhost\nUNSIGNED-PAYLOAD`;
  const toSign = `AWS4-HMAC-SHA256\n${amz}\n${scope}\n${await sha256(canonical)}`;
  let k = await hmac("AWS4" + secret, date);
  for (const m of ["auto", "s3", "aws4_request"]) k = await hmac(k, m);
  return `https://${host}${uri}?${query}&X-Amz-Signature=${hex(await hmac(k, toSign))}`;
}

async function manifest() {
  manifestPromise ||= (async () => {
    const url = await presign("manifest.json");
    const r = await fetch(url);
    if (!r.ok) throw new Error(`manifest fetch: ${r.status}`);
    return r.json();
  })();
  try { return await manifestPromise; } catch (e) { manifestPromise = null; throw e; }
}

export async function GET(request) {
  const origin = allowed(request);
  if (origin === null) return json("", 403, { error: "origin", message: "Use the app at recordstick.com." });
  if (!process.env.R2_SECRET_ACCESS_KEY || !(await passHash()))
    return json(origin, 503, { error: "off", message: "The cloud library isn't set up on this deployment." });
  if (!(await signedIn(request))) return json(origin, 401, { signed_in: false });

  const u = new URL(request.url);
  if (u.searchParams.get("manifest") === "1")
    return json(origin, 200, { url: await presign("manifest.json") });

  const path = u.searchParams.get("path");
  if (!path) return json(origin, 200, { signed_in: true });
  if (!path.startsWith("/") || path.includes("..")) return json(origin, 400, { error: "bad_path" });
  const m = await manifest().catch(() => null);
  const entry = m?.files?.[path];
  if (!entry) return json(origin, 404, { error: "not_in_library" });
  return json(origin, 200, { url: await presign(entry.key), size: entry.size, sha256: entry.sha256 });
}

export async function POST(request) {
  const origin = allowed(request);
  if (origin === null) return json("", 403, { error: "origin", message: "Use the app at recordstick.com." });
  let body = {};
  try { body = JSON.parse(await request.text()); } catch {}
  if (body.logout)
    return json(origin, 200, { ok: true }, { "set-cookie": `${COOKIE}=gone; Path=/api; Max-Age=0; HttpOnly; Secure; SameSite=Strict` });
  const want = await passHash();
  if (!want) return json(origin, 503, { error: "off", message: "The cloud library isn't set up on this deployment." });

  const ip = (request.headers.get("x-real-ip") || request.headers.get("x-forwarded-for") || "unknown").split(",")[0].trim();
  const fails = await counter(`f:${ip}`);
  if (await fails.get() >= TRIES)
    return json(origin, 429, { error: "locked", message: `Too many tries. Wait ${LOCK_MINUTES} minutes and try again.` });
  const ok = typeof body.passphrase === "string" && body.passphrase && (await sha256(body.passphrase.trim().toLowerCase())) === want;
  if (!ok) {
    await fails.set(await fails.get() + 1);
    return json(origin, 401, { error: "wrong_passphrase", message: "That's not it." });
  }
  await fails.set(0);
  return json(origin, 200, { ok: true },
    { "set-cookie": `${COOKIE}=${await cookieToken()}; Path=/api; Max-Age=${DAYS * 86400}; HttpOnly; Secure; SameSite=Strict` });
}
