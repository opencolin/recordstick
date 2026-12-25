// The cloud library: signed-in users get presigned download/upload links for one private R2 bucket,
// each under their own prefix ("" for the first account, users/<id>/ for everyone after).
//
// The bucket holds copies of sticks (see CLOUD-PLAN.md): audio under <prefix>audio/<sha256>, PIONEER/ under
// <prefix>pioneer/PIONEER/, and <prefix>manifest.json listing every stick path with its key, size and
// checksum. This function only ever signs paths inside the caller's prefix, and only for files in that
// user's manifest for downloads — never a key it wasn't told about.
// Accounts live in the bucket itself at auth/users.json; sessions are an HMAC cookie.
//
// Env (Vercel project settings, never the repo):
//   R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY  (the read-only token, for GETs)
//   R2_WRITE_ACCESS_KEY_ID, R2_WRITE_SECRET_ACCESS_KEY              (read+write token, for PUTs/lists)
//
// GET                    -> {user:{username,role}|null}
// GET  ?manifest=1       -> {url} for the caller's manifest
// GET  ?path=<stickpath> -> {url,size,sha256} for a file in the caller's manifest
// GET  ?share=<id>       -> public: {id,title,ownerName,created,tracks,files} for a shared playlist
// GET  ?share=<id>&path= -> public: {url,size,sha256} for a file in that shared playlist only
// GET  ?users=1          -> admin: list accounts
// POST {action:"signup",username,password} -> create account + session
// POST {action:"login",username,password}  -> session cookie (30 d)
// POST {action:"logout"}
// POST {action:"share_create",title,tracks} -> create a public shareable playlist URL
// POST {action:"share_delete",id}           -> revoke a shared playlist URL (owner or admin)
// POST {action:"user_add",username,password} / {action:"user_set",id,role?,disabled?,password?}  (admin)
// POST {action:"ulist"}              -> {key:size} under the caller's prefix (the resume check)
// POST {action:"usign",keys:[...]}   -> {key:url} presigned PUTs (max 50)
// POST {action:"udone",manifest:{...}} -> writes <prefix>manifest.json
// Admins can add &user=<id> to GETs to open someone else's library.
import { getCache } from "@vercel/functions";

const ORIGINS = [/^https:\/\/(www\.)?(recordstick|rekordstick|yourenevergonnabelieveit)\.com$/, /^https:\/\/dj4eva-library(-[a-z0-9]+)?-dablclub\.vercel\.app$/,
  ...(process.env.VERCEL_ENV === "production" ? [] : [/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/])];
const LINK_SECONDS = 900, COOKIE = "rsauth", DAYS = 30;
const CAP = { path: 60, manifest: 30, auth: 20, ulist: 60, usign: 300000, share: 60, sharePath: 180, shareCreate: 30 };  // per IP (or uid) per hour; usign counts files
const KEY_RE = /^(audio|pioneer)\/[^/].{0,500}$/;   // the only shapes a manifest or upload may point at
const SHARE_RE = /^[0-9a-f]{16,48}$/;
const USERS_KEY = "auth/users.json", PBKDF2_ITERS = 150000;
const memory = new Map();                  // counter fallback when the runtime cache isn't there (local runs)
const manifests = new Map();               // prefix -> Promise<manifest>, fetched once per function instance
let usersPromise = null, usersAt = 0;      // auth/users.json, cached briefly — a cold instance must not serve stale accounts
const USERS_TTL = 15000;                   // ms; logins older than this against the file would drop new accounts

// Fixed hourly windows. Returns the key's count this window (1 = first request).
async function bump(key, by = 1) {
  let cache = null;
  try { cache = getCache({ namespace: "library" }); } catch {}
  const name = `${key}:${Math.floor(Date.now() / 3600e3)}`;
  const n = (Number(cache ? await cache.get(name) : memory.get(name)) || 0) + by;
  if (cache) await cache.set(name, n, { ttl: 7200 }); else memory.set(name, n);
  return n;
}
const ipOf = request => (request.headers.get("x-real-ip") || request.headers.get("x-forwarded-for") || "unknown").split(",")[0].trim();

const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
const sha256 = async (data) => hex(await crypto.subtle.digest("SHA-256", typeof data === "string" ? new TextEncoder().encode(data) : data));
const hmac = async (key, msg) => {
  const k = await crypto.subtle.importKey("raw", typeof key === "string" ? new TextEncoder().encode(key) : key,
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return crypto.subtle.sign("HMAC", k, new TextEncoder().encode(msg));
};
const randHex = n => hex(crypto.getRandomValues(new Uint8Array(n)));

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
    "access-control-allow-methods": "GET, POST", "access-control-allow-headers": "content-type", "access-control-max-age": "600", vary: "origin" } });
}

/* --- S3 SigV4 presigning (R2 speaks S3; region is "auto") --- */
const encSeg = s => encodeURIComponent(s).replace(/[!'()*]/g, c => "%" + c.charCodeAt(0).toString(16).toUpperCase());
function creds(write = false) {
  const e = process.env;
  return { acc: e.R2_ACCOUNT_ID, bucket: e.R2_BUCKET,
    kid: (write && e.R2_WRITE_ACCESS_KEY_ID) || e.R2_ACCESS_KEY_ID,
    secret: (write && e.R2_WRITE_SECRET_ACCESS_KEY) || e.R2_SECRET_ACCESS_KEY };
}
async function presign(key, { method = "GET", query = {}, write = false } = {}) {
  const { acc, bucket, kid, secret } = creds(write);
  const host = `${acc}.r2.cloudflarestorage.com`, uri = "/" + bucket + (key ? "/" + key.split("/").map(encSeg).join("/") : "");
  const now = new Date(), pad = n => String(n).padStart(2, "0");
  const date = `${now.getUTCFullYear()}${pad(now.getUTCMonth() + 1)}${pad(now.getUTCDate())}`;
  const amz = `${date}T${pad(now.getUTCHours())}${pad(now.getUTCMinutes())}${pad(now.getUTCSeconds())}Z`;
  const scope = `${date}/auto/s3/aws4_request`;
  const q = new URLSearchParams({ "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": `${kid}/${scope}`,
    "X-Amz-Date": amz, "X-Amz-Expires": String(LINK_SECONDS), "X-Amz-SignedHeaders": "host", ...query });
  const qs = [...q.entries()].sort(([a], [b]) => a < b ? -1 : 1).map(([k, v]) => `${encSeg(k)}=${encSeg(v)}`).join("&");
  const canonical = `${method}\n${uri}\n${qs}\nhost:${host}\n\nhost\nUNSIGNED-PAYLOAD`;
  const toSign = `AWS4-HMAC-SHA256\n${amz}\n${scope}\n${await sha256(canonical)}`;
  let k = await hmac("AWS4" + secret, date);
  for (const m of ["auto", "s3", "aws4_request"]) k = await hmac(k, m);
  return `https://${host}${uri}?${qs}&X-Amz-Signature=${hex(await hmac(k, toSign))}`;
}
async function s3get(key, write = false) {
  const r = await fetch(await presign(key, { write }));
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`s3 get ${key}: ${r.status}`);
  return r;
}
async function s3put(key, body) {
  const r = await fetch(await presign(key, { method: "PUT", write: true }), { method: "PUT", body });
  if (!r.ok) throw new Error(`s3 put ${key}: ${r.status}`);
}
async function s3delete(key) {
  const r = await fetch(await presign(key, { method: "DELETE", write: true }), { method: "DELETE" });
  if (r.status !== 404 && !r.ok) throw new Error(`s3 delete ${key}: ${r.status}`);
}
async function s3list(prefix) {
  const out = {};
  let token = "";
  do {
    const q = { "list-type": "2", prefix, "max-keys": "1000" };
    if (token) q["continuation-token"] = token;
    const r = await fetch(await presign("", { query: q, write: true }));
    if (!r.ok) throw new Error(`s3 list ${prefix}: ${r.status}`);
    const xml = await r.text();
    for (const m of xml.matchAll(/<Key>([^<]+)<\/Key>\s*<Size>(\d+)<\/Size>/g)) out[m[1]] = Number(m[2]);
    token = (xml.match(/<NextContinuationToken>([^<]+)</) || [])[1] || "";
  } while (token);
  return out;
}

/* --- Accounts in the bucket: auth/users.json = { users: [{id,username,ph,role,prefix,disabled}] } --- */
async function users(fresh = false) {
  if (fresh || Date.now() - usersAt > USERS_TTL) usersPromise = null;
  usersPromise ||= (async () => {
    const r = await s3get(USERS_KEY, true);
    return r ? await r.json() : { users: [] };
  })();
  try { const d = await usersPromise; usersAt = Date.now(); return d; } catch (e) { usersPromise = null; throw e; }
}
const saveUsers = async u => { await s3put(USERS_KEY, JSON.stringify(u)); usersPromise = Promise.resolve(u); };

async function pbkdf2(password, saltHex) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(password),
    { name: "PBKDF2" }, false, ["deriveBits"]);
  return hex(await crypto.subtle.deriveBits(
    { name: "PBKDF2", salt: Uint8Array.from(saltHex.match(/../g).map(h => parseInt(h, 16))), iterations: PBKDF2_ITERS, hash: "SHA-256" },
    key, 256));
}
const hashPass = async pw => { const salt = randHex(16); return `pbkdf2$${PBKDF2_ITERS}$${salt}$${await pbkdf2(pw, salt)}`; };
const checkPass = async (pw, stored) => {
  const [kind, iters, salt, want] = String(stored).split("$");
  if (kind !== "pbkdf2" || +iters !== PBKDF2_ITERS) return false;
  return (await pbkdf2(pw, salt)) === want;
};

/* --- Session: rsauth = id.role.expiry.hmac (hmac key derived from the R2 secret) --- */
async function sessionToken(u) {
  const exp = Math.floor(Date.now() / 1000) + DAYS * 86400;
  const sig = hex(await hmac(process.env.R2_SECRET_ACCESS_KEY + "|auth", `${u.id}|${u.role}|${exp}`));
  return `${u.id}.${u.role}.${exp}.${sig}`;
}
async function caller(request) {
  const m = (request.headers.get("cookie") || "").match(/(?:^|;\s*)rsauth=([A-Za-z0-9_.-]+)\.(\w+)\.(\d+)\.([0-9a-f]{64})/);
  if (!m || +m[3] < Date.now() / 1000) return null;
  const want = hex(await hmac(process.env.R2_SECRET_ACCESS_KEY + "|auth", `${m[1]}|${m[2]}|${m[3]}`));
  if (want !== m[4]) return null;
  const u = (await users()).users.find(u => u.id === m[1]);
  return u && !u.disabled ? u : null;
}
const cookieStr = (token, https = true) => `${COOKIE}=${token}; Path=/api; Max-Age=${DAYS * 86400}; HttpOnly; SameSite=Strict${https ? "; Secure" : ""}`;
const publicUser = u => ({ id: u.id, username: u.username, role: u.role });

const validName = s => /^[A-Za-z0-9_.-]{2,32}$/.test(s || "");
const findUser = (u, name) => u.users.find(x => x.username.toLowerCase() === String(name).toLowerCase());

async function manifest(prefix, fresh = false) {
  if (fresh) manifests.delete(prefix);
  if (!manifests.has(prefix)) manifests.set(prefix, (async () => {
    const r = await s3get(prefix + "manifest.json");
    if (!r) throw new Error("no manifest");
    return r.json();
  })());
  try { return await manifests.get(prefix); } catch (e) { manifests.delete(prefix); throw e; }
}
async function getShare(id) {
  const r = await s3get(`shares/${id}.json`);
  return r ? r.json() : null;
}

export async function GET(request) {
  const origin = allowed(request);
  if (origin === null) return json("", 403, { error: "origin", message: "Use the app at recordstick.com." });
  if (!process.env.R2_SECRET_ACCESS_KEY)
    return json(origin, 503, { error: "off", message: "The cloud library isn't set up on this deployment." });

  const u = new URL(request.url);
  const ip = ipOf(request);

  // Public shared playlist access: no account required, strictly scoped to files listed in shares/<id>.json.
  const shareId = u.searchParams.get("share");
  if (shareId) {
    if (!SHARE_RE.test(shareId)) return json(origin, 400, { error: "bad_share", message: "Invalid playlist link." });
    const spath = u.searchParams.get("path");
    if (!spath) {
      if (await bump(`s:${ip}`) > CAP.share)
        return json(origin, 429, { error: "rate", message: "Too many requests — try again in an hour." });
      const sh = await getShare(shareId).catch(() => null);
      if (!sh) return json(origin, 404, { error: "no_share", message: "This shared playlist link doesn't exist or was removed." });
      const files = {};
      for (const [p, e] of Object.entries(sh.files || {})) files[p] = { size: e.size, sha256: e.sha256 };
      return json(origin, 200, { id: sh.id, title: sh.title, ownerName: sh.ownerName, created: sh.created, tracks: sh.tracks || [], files });
    }
    if (!spath.startsWith("/") || spath.includes("..")) return json(origin, 400, { error: "bad_path" });
    if (await bump(`sp:${ip}`) > CAP.sharePath)
      return json(origin, 429, { error: "rate", message: "That's a lot of downloads — try again in an hour." });
    const sh = await getShare(shareId).catch(() => null);
    if (!sh) return json(origin, 404, { error: "no_share" });
    let entry = sh.files?.[spath];
    if (!entry) {
      const nfc = spath.normalize("NFC");
      for (const [p, e] of Object.entries(sh.files || {})) if (p.normalize("NFC") === nfc) { entry = e; break; }
    }
    if (!entry || !KEY_RE.test(entry.key)) return json(origin, 404, { error: "not_in_share" });
    return json(origin, 200, { url: await presign((sh.prefix || "") + entry.key), size: entry.size, sha256: entry.sha256 });
  }

  const me = await caller(request);
  if (!me) return json(origin, 401, { user: null });

  // Admins can open another user's library.
  let acct = me;
  const forUser = u.searchParams.get("user");
  if (forUser) {
    if (me.role !== "admin") return json(origin, 403, { error: "admin" });
    acct = (await users()).users.find(x => x.id === forUser);
    if (!acct) return json(origin, 404, { error: "no_user" });
  }
  const prefix = acct.prefix ?? `users/${acct.id}/`;

  if (u.searchParams.get("users") === "1") {
    if (me.role !== "admin") return json(origin, 403, { error: "admin" });
    return json(origin, 200, { users: (await users()).users.map(x => ({ ...publicUser(x), disabled: !!x.disabled })) });
  }
  if (u.searchParams.get("manifest") === "1") {
    if (await bump(`m:${ip}`) > CAP.manifest)
      return json(origin, 429, { error: "rate", message: "Too many requests — try again in an hour." });
    return json(origin, 200, { url: await presign(prefix + "manifest.json") });
  }

  const path = u.searchParams.get("path");
  if (!path) return json(origin, 200, { user: publicUser(me) });
  if (!path.startsWith("/") || path.includes("..")) return json(origin, 400, { error: "bad_path" });
  if (path.startsWith("/extras/"))               // shared site content (e.g. the santa mouse drop): one copy at the root
    return json(origin, 200, { url: await presign(`extras/${path.slice(8)}`) });
  if (await bump(`p:${ip}`) > CAP.path)
    return json(origin, 429, { error: "rate", message: "That's a lot of downloads — try again in an hour." });
  const m = await manifest(prefix).catch(() => null);
  const entry = m?.files?.[path];
  if (!entry || !KEY_RE.test(entry.key)) return json(origin, 404, { error: "not_in_library" });
  return json(origin, 200, { url: await presign(prefix + entry.key), size: entry.size, sha256: entry.sha256 });
}

export async function POST(request) {
  const origin = allowed(request);
  if (origin === null) return json("", 403, { error: "origin", message: "Use the app at recordstick.com." });
  if (!process.env.R2_SECRET_ACCESS_KEY)
    return json(origin, 503, { error: "off", message: "The cloud library isn't set up on this deployment." });
  let body = {};
  try { body = JSON.parse(await request.text()); } catch {}
  const ip = ipOf(request);

  const https = request.url.startsWith("https:");
  if (body.action === "logout")
    return json(origin, 200, { ok: true }, { "set-cookie": cookieStr("gone", https).replace(`Max-Age=${DAYS * 86400}`, "Max-Age=0") });

  if (body.action === "signup" || body.action === "login") {
    if (await bump(`a:${ip}`) > CAP.auth)
      return json(origin, 429, { error: "rate", message: "Too many tries — wait an hour." });
    if (!validName(body.username) || typeof body.password !== "string" || !body.password)
      return json(origin, 400, { error: "bad_input", message: "Username 2–32 letters/digits/._- and a password." });
    const u = await users(body.action === "signup");   // a signup must see the newest list — a stale one overwrites accounts
    if (body.action === "signup") {
      if (body.password.length < 6)
        return json(origin, 400, { error: "bad_input", message: "Password needs at least 6 characters." });
      if (findUser(u, body.username)) return json(origin, 409, { error: "taken", message: "That username is taken." });
      const first = u.users.length === 0;    // the first account owns the root library and runs the place
      const acct = { id: body.username.toLowerCase(), username: body.username, ph: await hashPass(body.password),
        role: first ? "admin" : "user", prefix: first ? "" : `users/${body.username.toLowerCase()}/` };
      u.users.push(acct);
      await saveUsers(u);
      return json(origin, 200, { user: publicUser(acct) }, { "set-cookie": cookieStr(await sessionToken(acct), https) });
    }
    const acct = findUser(u, body.username);
    if (!acct || acct.disabled || !(await checkPass(body.password, acct.ph)))
      return json(origin, 401, { error: "bad_login", message: "Wrong username or password." });
    return json(origin, 200, { user: publicUser(acct) }, { "set-cookie": cookieStr(await sessionToken(acct), https) });
  }

  const me = await caller(request);
  if (!me) return json(origin, 401, { error: "sign_in" });
  const prefix = me.prefix ?? `users/${me.id}/`;

  if (body.action === "users") {
    if (me.role !== "admin") return json(origin, 403, { error: "admin" });
    return json(origin, 200, { users: (await users()).users.map(x => ({ ...publicUser(x), disabled: !!x.disabled })) });
  }
  if (body.action === "user_add" || body.action === "user_set") {
    if (me.role !== "admin") return json(origin, 403, { error: "admin" });
    const u = await users(true);
    if (body.action === "user_add") {
      if (!validName(body.username) || typeof body.password !== "string" || body.password.length < 6)
        return json(origin, 400, { error: "bad_input", message: "Username 2–32 letters/digits/._- and a password of 6+ characters." });
      if (findUser(u, body.username)) return json(origin, 409, { error: "taken", message: "That username is taken." });
      const acct = { id: body.username.toLowerCase(), username: body.username, ph: await hashPass(body.password),
        role: "user", prefix: `users/${body.username.toLowerCase()}/` };
      u.users.push(acct);
      await saveUsers(u);
      return json(origin, 200, { user: { ...publicUser(acct), disabled: false } });
    }
    const acct = u.users.find(x => x.id === body.id);
    if (!acct) return json(origin, 404, { error: "no_user" });
    if (body.role && ["user", "admin"].includes(body.role)) acct.role = body.role;
    if (typeof body.disabled === "boolean") acct.disabled = body.disabled;
    if (typeof body.password === "string" && body.password.length >= 6) acct.ph = await hashPass(body.password);
    await saveUsers(u);
    return json(origin, 200, { user: { ...publicUser(acct), disabled: !!acct.disabled } });
  }

  /* --- the backup: list what's stored, sign PUTs for what's missing, write the manifest last.
     All keys are bare (audio/<sha>.<ext> or pioneer/PIONEER/...); the caller's prefix is added here. --- */
  if (body.action === "ulist") {
    if (await bump(`l:${me.id}`) > CAP.ulist) return json(origin, 429, { error: "rate" });
    const keys = await s3list(prefix), bare = {};
    for (const [k, s] of Object.entries(keys))
      if (k.startsWith(prefix) && KEY_RE.test(k.slice(prefix.length))) bare[k.slice(prefix.length)] = s;
    return json(origin, 200, { keys: bare });
  }
  if (body.action === "usign") {
    const keys = Array.isArray(body.keys) ? body.keys.slice(0, 50) : [];
    if (!keys.length) return json(origin, 400, { error: "no_keys" });
    for (const k of keys)
      if (typeof k !== "string" || k.includes("..") || !KEY_RE.test(k)) return json(origin, 400, { error: "bad_key" });
    if (await bump(`u:${me.id}`, keys.length) > CAP.usign) return json(origin, 429, { error: "rate" });
    const urls = {};
    for (const k of keys) urls[k] = await presign(prefix + k, { method: "PUT", write: true });
    return json(origin, 200, { urls });
  }
  if (body.action === "udone") {
    const m = body.manifest;
    if (!m || m.version !== 1 || typeof m.files !== "object" || !m.files) return json(origin, 400, { error: "bad_manifest" });
    for (const [p, e] of Object.entries(m.files))
      if (!p.startsWith("/") || p.includes("..") || !e || !KEY_RE.test(e.key))
        return json(origin, 400, { error: "bad_manifest" });
    await s3put(prefix + "manifest.json", JSON.stringify(m));
    manifests.delete(prefix);              // the new copy is visible now
    return json(origin, 200, { ok: true, files: Object.keys(m.files).length });
  }

  if (body.action === "share_create") {
    if (await bump(`sc:${me.id}`) > CAP.shareCreate) return json(origin, 429, { error: "rate", message: "Too many shared playlists created this hour." });
    const title = String(body.title || "").trim().slice(0, 120);
    if (!title || !Array.isArray(body.tracks) || !body.tracks.length)
      return json(origin, 400, { error: "bad_share", message: "Need a playlist title and at least one track." });
    let sharePrefix = prefix, shareOwner = me;
    if (body.user && me.role === "admin") {
      const target = (await users()).users.find(x => x.id === body.user);
      if (!target) return json(origin, 404, { error: "no_user" });
      shareOwner = target; sharePrefix = target.prefix ?? `users/${target.id}/`;
    }
    const m = await manifest(sharePrefix, true).catch(() => null);
    if (!m?.files)
      return json(origin, 400, { error: "no_cloud", message: "Back up your stick to the cloud library first so shared playlists can stream." });
    const byNfc = new Map();
    for (const [orig, e] of Object.entries(m.files)) byNfc.set(orig.normalize("NFC"), { orig, ...e });
    const included = [], files = {};
    let skipped = 0;
    for (const raw of body.tracks.slice(0, 500)) {
      if (!raw || typeof raw.path !== "string" || !raw.path.startsWith("/") || raw.path.includes("..")) { skipped++; continue; }
      const hit = byNfc.get(raw.path.normalize("NFC"));
      if (!hit || !KEY_RE.test(hit.key)) { skipped++; continue; }
      const num = v => (typeof v === "number" && Number.isFinite(v) ? v : null);
      const str = (v, n = 200) => (typeof v === "string" ? v.slice(0, n) : "");
      included.push({
        t: "track", id: num(raw.id) ?? included.length + 1,
        title: str(raw.title), artist: str(raw.artist), album: str(raw.album), genre: str(raw.genre, 80),
        bpm: num(raw.bpm), key: str(raw.key, 16), time: num(raw.time) ?? 0, rating: num(raw.rating) ?? 0,
        path: hit.orig
      });
      files[hit.orig] = { key: hit.key, size: hit.size, sha256: hit.sha256 };
      if (typeof raw.anlz === "string" && raw.anlz.startsWith("/") && !raw.anlz.includes("..")) {
        for (const ap of [raw.anlz, raw.anlz.replace(/\.DAT$/i, ".EXT")]) {
          const ah = byNfc.get(ap.normalize("NFC"));
          if (ah && KEY_RE.test(ah.key)) files[ah.orig] = { key: ah.key, size: ah.size, sha256: ah.sha256 };
        }
      }
    }
    if (!included.length)
      return json(origin, 400, { error: "empty_share", message: "None of these tracks are in your cloud library yet. Let your cloud backup finish first." });
    const id = randHex(12);
    const rec = { id, owner: shareOwner.id, ownerName: shareOwner.username, prefix: sharePrefix, title, created: new Date().toISOString(), tracks: included, files };
    await s3put(`shares/${id}.json`, JSON.stringify(rec));
    return json(origin, 200, { id, title, count: included.length, skipped });
  }
  if (body.action === "share_list") {
    const rows = await Promise.all(Object.keys(await s3list("shares/")).map(async k => {
      const sh = await getShare(k.slice(7, -5)).catch(() => null);   // "shares/<id>.json"
      return sh && (me.role === "admin" || sh.owner === me.id)
        ? { id: sh.id, title: sh.title, owner: sh.ownerName, created: sh.created, count: sh.tracks?.length || 0 } : null;
    }));
    const shares = rows.filter(Boolean).sort((a, b) => (b.created || "").localeCompare(a.created || ""));
    return json(origin, 200, { shares: shares.slice(0, 100) });
  }
  if (body.action === "share_delete") {
    const id = String(body.id || "");
    if (!SHARE_RE.test(id)) return json(origin, 400, { error: "bad_share" });
    const sh = await getShare(id).catch(() => null);
    if (!sh) return json(origin, 404, { error: "no_share" });
    if (sh.owner !== me.id && me.role !== "admin") return json(origin, 403, { error: "forbidden" });
    await s3delete(`shares/${id}.json`);
    return json(origin, 200, { ok: true });
  }

  return json(origin, 400, { error: "unknown_action" });
}
