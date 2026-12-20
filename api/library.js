// The cloud library: signs presigned download links for one private R2 bucket.
//
// The bucket holds a copy of the stick (see CLOUD-PLAN.md): audio under audio/<sha256>, PIONEER/ under
// pioneer/PIONEER/, and manifest.json listing every stick path with its key, size and checksum. This function
// only ever signs GETs for paths in that manifest — never writes, never lists, never a key it wasn't told about.
// The R2 keys here are the read-only token; music goes straight from R2 to the browser, not through Vercel.
//
// Env (Vercel project settings, never the repo):
//   R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY  (the read-only token)
//
// GET ?path=/Contents/x.mp3 -> {url} (1 h). GET ?manifest=1 -> {url} for manifest.json.

const ORIGINS = [/^https:\/\/(www\.)?(recordstick|rekordstick|yourenevergonnabelieveit)\.com$/, /^https:\/\/dj4eva-library(-[a-z0-9]+)?-dablclub\.vercel\.app$/,
  ...(process.env.VERCEL_ENV === "production" ? [] : [/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/])];
const LINK_SECONDS = 3600;
let manifestPromise = null;                // the manifest, fetched once per function instance

const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
const sha256 = async (data) => hex(await crypto.subtle.digest("SHA-256", typeof data === "string" ? new TextEncoder().encode(data) : data));
const hmac = async (key, msg) => {
  const k = await crypto.subtle.importKey("raw", typeof key === "string" ? new TextEncoder().encode(key) : key,
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return crypto.subtle.sign("HMAC", k, new TextEncoder().encode(msg));
};

// A missing Origin header is a same-origin request (cross-site fetch always sends one): allowed, and no CORS
// headers are needed. null = not allowed.
const allowed = request => { const o = request.headers.get("origin"); return o == null ? "" : ORIGINS.some(re => re.test(o)) ? o : null; };
const cors = origin => origin ? { "access-control-allow-origin": origin, vary: "origin" } : {};
const json = (origin, status, body, headers = {}) => new Response(JSON.stringify(body), { status,
  headers: { "content-type": "application/json", "cache-control": "no-store", ...cors(origin), ...headers } });

export function OPTIONS(request) {
  const origin = request.headers.get("origin") || "";
  if (!ORIGINS.some(re => re.test(origin))) return new Response(null, { status: 403 });
  return new Response(null, { status: 204, headers: { "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET", "access-control-max-age": "600", vary: "origin" } });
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
  if (!process.env.R2_SECRET_ACCESS_KEY)
    return json(origin, 503, { error: "off", message: "The cloud library isn't set up on this deployment." });

  const u = new URL(request.url);
  if (u.searchParams.get("manifest") === "1")
    return json(origin, 200, { url: await presign("manifest.json") });

  const path = u.searchParams.get("path");
  if (!path) return json(origin, 200, { ok: true });
  if (!path.startsWith("/") || path.includes("..")) return json(origin, 400, { error: "bad_path" });
  const m = await manifest().catch(() => null);
  const entry = m?.files?.[path];
  if (!entry) return json(origin, 404, { error: "not_in_library" });
  return json(origin, 200, { url: await presign(entry.key), size: entry.size, sha256: entry.sha256 });
}
