// The cloud library: signed-in users get presigned download/upload links for one private R2 bucket,
// each under their own prefix ("" for the first account, users/<id>/ for everyone after).
//
// Stick files live under <prefix>{audio,pioneer}/<sha256>.<ext>, with older PIONEER keys still readable.
// <prefix>manifest.json lists the stick paths, sizes and checksums. Public shares only sign listed paths.
// Accounts live in the bucket itself at auth/users.json; sessions are an HMAC cookie.
//
// Env (Vercel project settings, never the repo):
//   R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY  (the read-only token, for GETs)
//   R2_WRITE_ACCESS_KEY_ID, R2_WRITE_SECRET_ACCESS_KEY              (read+write token, for PUTs/lists)
//
// GET                    -> {user:{username,role}|null}
// GET  ?manifest=1       -> {url,etag} for the caller's manifest
// GET  ?key=<key>        -> {url} for a file under the caller's prefix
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
// POST {action:"ulist",scope,cursor} -> {keys,next} under the caller's prefix (the resume check)
// POST {action:"ucheck",bytes}       -> check capacity before sending any files
// POST {action:"usign",keys:[{key,size}]} -> {urls} presigned PUTs (max 50)
// POST {action:"udone",manifest_key,etag} -> conditionally publish <prefix>manifest.json
// Admins can add &user=<id> to GETs to open someone else's library.
import { getCache } from "@vercel/functions";

const ORIGINS = [/^https:\/\/(www\.)?(recordstick|rekordstick|yourenevergonnabelieveit)\.com$/, /^https:\/\/dj4eva-library(-[a-z0-9]+)?-dablclub\.vercel\.app$/,
  ...(process.env.VERCEL_ENV === "production" ? [] : [/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/])];
const LINK_SECONDS = 900, COOKIE = "rsauth", DAYS = 30;
// Allow 20 listing pages per manifest check, including older path-keyed PIONEER files.
const CAP = { path: 3000, anlz: 60000, manifest: 30, auth: 20, ulist: 600, usign: 300000, share: 60, sharePath: 3000, shareCreate: 30 };
const KEY_RE = /^(?:(?:audio|pioneer)\/[0-9a-f]{64}(?:\.[^/]+)?|pioneer\/PIONEER\/.{1,950})$/;
const SHARE_RE = /^[0-9a-f]{16,48}$/;
const badPath = p => String(p).split("/").some(seg => seg === "." || seg === "..");  // only a whole segment escapes; "L.A..mp3" is fine
const MAX_ACCOUNTS = Number(process.env.LIBRARY_MAX_ACCOUNTS ?? 50);
const QUOTA_BYTES = Number(process.env.LIBRARY_QUOTA_GB ?? 10) * 1e9;
const MAX_MANIFEST = 64 << 20;
const UPLOAD_KEY_RE = /^((audio|pioneer)\/[0-9a-f]{64}\.[a-z0-9]{1,10}|manifests\/[0-9a-f]{64}\.json)$/;  // uploads are content-addressed
const USERS_KEY = "auth/users.json", PBKDF2_ITERS = 150000;
const memory = new Map();                  // counter fallback when the runtime cache isn't there (local runs)
let usersPromise = null, usersAt = 0;
const USERS_TTL = 12000;                   // leave room for the R2 read within the 15-second revocation window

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
async function presign(key, { method = "GET", query = {}, write = false, length = null } = {}) {
  const signedH = length != null ? "content-length;host" : "host";
  const { acc, bucket, kid, secret } = creds(write);
  const host = `${acc}.r2.cloudflarestorage.com`, uri = "/" + bucket + (key ? "/" + key.split("/").map(encSeg).join("/") : "");
  const now = new Date(), pad = n => String(n).padStart(2, "0");
  const date = `${now.getUTCFullYear()}${pad(now.getUTCMonth() + 1)}${pad(now.getUTCDate())}`;
  const amz = `${date}T${pad(now.getUTCHours())}${pad(now.getUTCMinutes())}${pad(now.getUTCSeconds())}Z`;
  const scope = `${date}/auto/s3/aws4_request`;
  const q = new URLSearchParams({ "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": `${kid}/${scope}`,
    "X-Amz-Date": amz, "X-Amz-Expires": String(LINK_SECONDS), "X-Amz-SignedHeaders": signedH, ...query });
  const qs = [...q.entries()].sort(([a], [b]) => a < b ? -1 : 1).map(([k, v]) => `${encSeg(k)}=${encSeg(v)}`).join("&");
  const heads = length != null ? `content-length:${length}\nhost:${host}\n` : `host:${host}\n`;
  const canonical = `${method}\n${uri}\n${qs}\n${heads}\n${signedH}\nUNSIGNED-PAYLOAD`;
  const toSign = `AWS4-HMAC-SHA256\n${amz}\n${scope}\n${await sha256(canonical)}`;
  let k = await hmac("AWS4" + secret, date);
  for (const m of ["auto", "s3", "aws4_request"]) k = await hmac(k, m);
  return `https://${host}${uri}?${qs}&X-Amz-Signature=${hex(await hmac(k, toSign))}`;
}
async function s3get(key, write = false, method = "GET") {
  // R2 gzip responses have a weak ETag (unusable for If-Match) and no Content-Length.
  const r = await fetch(await presign(key, { write, method }), {
    method, cache: "no-store", headers: { "accept-encoding": "identity" },
  });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`s3 get ${key}: ${r.status}`);
  return r;
}
async function s3put(key, body, cond = {}) {
  const headers = {};
  if (cond.ifMatch) headers["If-Match"] = cond.ifMatch;
  if (cond.ifNoneMatch) headers["If-None-Match"] = cond.ifNoneMatch;
  const r = await fetch(await presign(key, { method: "PUT", write: true }), { method: "PUT", body, headers });
  if (!r.ok) { const e = new Error(`s3 put ${key}: ${r.status}`); e.status = r.status; throw e; }
  return r;
}
async function s3delete(key) {
  const r = await fetch(await presign(key, { method: "DELETE", write: true }), { method: "DELETE" });
  if (r.status !== 404 && !r.ok) throw new Error(`s3 delete ${key}: ${r.status}`);
}
async function s3listPage(prefix, token = "") {
  const q = { "list-type": "2", prefix, "max-keys": "1000" };
  if (token) q["continuation-token"] = token;
  const r = await fetch(await presign("", { query: q, write: true }));
  if (!r.ok) throw new Error(`s3 list ${prefix}: ${r.status}`);
  const xml = await r.text();
  const out = {};
  const decode = s => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, "&");
  for (const [item] of xml.matchAll(/<Contents>[\s\S]*?<\/Contents>/g)) {
    const key = decode(item.match(/<Key>([^<]+)</)[1]);
    if (!key.startsWith(prefix)) throw new Error("unexpected listing prefix");
    out[key] = Number(item.match(/<Size>(\d+)</)[1]);
  }
  return { keys: out, next: decode(xml.match(/<NextContinuationToken>([^<]+)</)?.[1] || "") };
}
async function s3list(prefix) {
  const out = {};
  let token = "";
  do {
    const p = await s3listPage(prefix, token);
    Object.assign(out, p.keys); token = p.next;
  } while (token);
  return out;
}

const condition = r => {
  if (!r) return { ifNoneMatch: "*" };
  const ifMatch = r.headers.get("etag");
  if (!ifMatch || ifMatch.startsWith("W/")) throw new Error("missing strong R2 ETag");
  return { ifMatch };
};

// A listing alone misses outstanding PUT links, including ones issued by another instance.
// Reserve each batch atomically and recount from R2 once the last links have expired.
async function checkSpace(origin, me, prefix, bytes, batch = "") {
  const quota = me.quota_bytes ?? (me.role === "admin" ? Infinity : QUOTA_BYTES);
  if (quota === Infinity) return;
  const key = `auth/usage/${me.id}.json`;
  for (let attempt = 0; attempt < 4; attempt++) {
    const r = await s3get(key, true);
    let state = r && await r.json();
    if (!state || state.until <= Date.now()) {
      const scopes = prefix ? [prefix] : ["audio/", "pioneer/", "manifests/"];
      let used = 0;
      for (const scope of scopes)
        for (const size of Object.values(await s3list(scope))) used += size;
      if (!prefix) used += Number((await s3get("manifest.json", true, "HEAD"))?.headers.get("content-length") || 0);
      state = { used, batches: [] };
    }
    const extra = state.batches.includes(batch) ? 0 : bytes;
    if (!(state.used + extra <= quota))
      return json(origin, 413, { error: "quota", used: state.used, quota,
        message: `This backup won't fit in your ${quota / 1e9} GB cloud library. Ask the owner for more room.` });
    if (!batch) return;
    state.used += extra;
    state.until = Date.now() + (LINK_SECONDS + 60) * 1000;
    state.batches = [...state.batches.slice(-63), batch];  // recent batches can renew their URLs without paying twice
    try { await s3put(key, JSON.stringify(state), condition(r)); return; }
    catch (e) { if (e.status !== 412) throw e; }
  }
  return json(origin, 409, { error: "busy", message: "Another backup is running. Try again shortly." });
}

/* --- Accounts in the bucket: auth/users.json = { users: [{id,username,ph,role,prefix,disabled}] } --- */
async function users(fresh = false) {
  if (fresh || !usersPromise || Date.now() - usersAt >= USERS_TTL) {
    usersAt = Date.now();
    usersPromise = s3get(USERS_KEY, true).then(r => r ? r.json() : { users: [] });
  }
  try { return await usersPromise; } catch (e) { usersPromise = null; throw e; }
}

/* Mutate accounts without losing someone else's: read fresh, apply fn, write only while the file is
   still the one we read (R2 answers 412 when it isn't) and try again. fn may throw to abort. */
async function mutateUsers(fn, tries = 4) {
  for (let i = 0; ; i++) {
    const r = await s3get(USERS_KEY, true);
    const u = r ? await r.json() : { users: [] };
    const out = await fn(u);
    if (out === undefined) return;         // fn decided not to change anything
    try {
      await s3put(USERS_KEY, JSON.stringify(u), condition(r));
      usersPromise = null;
      return out;
    }
    catch (e) { if (e.status !== 412 || i + 1 >= tries) throw e; }
  }
}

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

/* --- Session: rsauth = id.role.expiry.hmac[|version]. Only accounts with a reset have a version. --- */
const sessionSig = async (id, role, exp, version) => hex(await hmac(process.env.R2_SECRET_ACCESS_KEY + "|auth",
  `${id}|${role}|${exp}${version}`));
async function sessionToken(u) {
  const exp = Math.floor(Date.now() / 1000) + DAYS * 86400;
  const version = u.sessionVersion || "";
  const sig = await sessionSig(u.id, u.role, exp, version);
  return `${u.id}.${u.role}.${exp}.${sig}${version}`;
}
async function caller(request) {
  const m = (request.headers.get("cookie") || "").match(/(?:^|;\s*)rsauth=([A-Za-z0-9_.-]+)\.(\w+)\.(\d+)\.([0-9a-f]{64})(\|[0-9a-f]{32})?(?=;|$)/);
  if (!m) return null;
  const [, id, role, exp, sig, version = ""] = m;
  if (+exp < Date.now() / 1000 || await sessionSig(id, role, exp, version) !== sig) return null;
  const byId = x => x.id === id;
  let u = (await users()).users.find(byId);
  if (!u || (version && version !== u.sessionVersion)) u = (await users(true)).users.find(byId);
  return u && !u.disabled && (u.sessionVersion || "") === version ? u : null;
}
const cookieStr = (token, https = true) => `${COOKIE}=${token}; Path=/api; Max-Age=${DAYS * 86400}; HttpOnly; SameSite=Strict${https ? "; Secure" : ""}`;
const publicUser = u => ({ id: u.id, username: u.username, role: u.role });

const adminUser = u => ({ ...publicUser(u), disabled: !!u.disabled, quota_gb: u.quota_bytes == null ? null : u.quota_bytes / 1e9 });
async function listAccounts(origin, me) {
  if (me.role !== "admin") return json(origin, 403, { error: "admin" });
  return json(origin, 200, { users: (await users(true)).users.map(adminUser), default_gb: QUOTA_BYTES / 1e9 });
}
const validName = s => typeof s === "string" && /^[A-Za-z0-9_.-]{2,32}$/.test(s) && !badPath(s);
const findUser = (u, name) => u.users.find(x => x.username.toLowerCase() === String(name).toLowerCase());

async function manifest(prefix) {
  const r = await s3get(prefix + "manifest.json");
  return r && r.json();
}
async function getShare(id) {
  const r = await s3get(`shares/${id}.json`);
  return r ? r.json() : null;
}
async function shareAlive(sh) {
  const owner = sh && (await users()).users.find(x => x.id === sh.owner);
  return !!owner && !owner.disabled;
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
      const sh = await getShare(shareId);
      if (!sh || !(await shareAlive(sh)))
        return json(origin, 404, { error: "no_share", message: "This shared playlist link doesn't exist or was removed." });
      const files = {};
      for (const [p, e] of Object.entries(sh.files || {})) files[p] = { size: e.size, sha256: e.sha256 };
      return json(origin, 200, { id: sh.id, title: sh.title, ownerName: sh.ownerName, created: sh.created, tracks: sh.tracks || [], files });
    }
    if (!spath.startsWith("/") || badPath(spath)) return json(origin, 400, { error: "bad_path" });
    if (await bump(`sp:${ip}`) > CAP.sharePath)
      return json(origin, 429, { error: "rate", message: "That's a lot of downloads — try again in an hour." });
    const sh = await getShare(shareId);
    if (!sh || !(await shareAlive(sh))) return json(origin, 404, { error: "no_share" });
    let entry = sh.files?.[spath];
    if (!entry) {
      const nfc = spath.normalize("NFC");
      for (const [p, e] of Object.entries(sh.files || {})) if (p.normalize("NFC") === nfc) { entry = e; break; }
    }
    if (!entry || !KEY_RE.test(entry.key) || badPath(entry.key)) return json(origin, 404, { error: "not_in_share" });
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

  if (u.searchParams.get("users") === "1") return listAccounts(origin, me);
  if (u.searchParams.get("manifest") === "1") {
    if (await bump(`m:${me.id}`) > CAP.manifest)
      return json(origin, 429, { error: "rate", message: "Too many requests — try again in an hour." });
    const r = await s3get(prefix + "manifest.json", false, "HEAD");
    return json(origin, 200, { url: await presign(prefix + "manifest.json"), etag: condition(r).ifMatch ?? null,
      owner: acct.id, size: Number(r?.headers.get("content-length") || 0) });
  }

  const key = u.searchParams.get("key");
  if (key) {
    if (!KEY_RE.test(key) || badPath(key)) return json(origin, 400, { error: "bad_key" });
    const anlz = key.startsWith("pioneer/");
    if (await bump(`${anlz ? "z" : "p"}:${me.id}`) > (anlz ? CAP.anlz : CAP.path))
      return json(origin, 429, { error: "rate", message: "That's a lot of downloads — try again in an hour." });
    return json(origin, 200, { url: await presign(prefix + key) });
  }
  const path = u.searchParams.get("path");
  if (!path) return json(origin, 200, { user: publicUser(me) });
  if (!path.startsWith("/") || badPath(path)) return json(origin, 400, { error: "bad_path" });
  if (path.startsWith("/extras/"))               // shared site content (e.g. the santa mouse drop): one copy at the root
    return json(origin, 200, { url: await presign(`extras/${path.slice(8)}`) });
  const anlz = path.startsWith("/PIONEER/");
  if (await bump(`${anlz ? "z" : "p"}:${me.id}`) > (anlz ? CAP.anlz : CAP.path))
    return json(origin, 429, { error: "rate", message: "That's a lot of downloads — try again in an hour." });
  const m = await manifest(prefix);
  const entry = m?.files?.[path];
  if (!entry || !KEY_RE.test(entry.key) || badPath(entry.key)) return json(origin, 404, { error: "not_in_library" });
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
  if ((body.action === "usign" && Array.isArray(body.keys) && body.keys.some(k => typeof k === "string")) ||
      (body.action === "udone" && (!body.manifest_key || !("etag" in body))) ||
      (body.action === "ulist" && !body.scope))
    return json(origin, 400, { error: "updated", message: "recordstick was updated, reload the page" });
  if (body.action === "logout")
    return json(origin, 200, { ok: true }, { "set-cookie": cookieStr("gone", https).replace(`Max-Age=${DAYS * 86400}`, "Max-Age=0") });

  if (body.action === "signup" || body.action === "login") {
    if (await bump(`a:${ip}`) > CAP.auth)
      return json(origin, 429, { error: "rate", message: "Too many tries — wait an hour." });
    if (!validName(body.username) || typeof body.password !== "string" || !body.password)
      return json(origin, 400, { error: "bad_input", message: "Username 2–32 letters/digits/._- and a password." });
    if (body.action === "signup") {
      if (body.password.length < 6)
        return json(origin, 400, { error: "bad_input", message: "Password needs at least 6 characters." });
      let taken = false, full = false, acct;
      try {
        acct = await mutateUsers(async u => {      // fresh read + If-Match write: simultaneous signups can't lose each other
          if (findUser(u, body.username)) { taken = true; return; }
          if (u.users.length >= MAX_ACCOUNTS) { full = true; return; }
          const first = u.users.length === 0;    // the first account owns the root library and runs the place
          const a = { id: body.username.toLowerCase(), username: body.username, ph: await hashPass(body.password),
            role: first ? "admin" : "user", prefix: first ? "" : `users/${body.username.toLowerCase()}/` };
          u.users.push(a);
          return a;
        });
      } catch (e) {
        if (e.status === 412) return json(origin, 409, { error: "conflict", message: "The account list was busy — try again." });
        throw e;
      }
      if (taken) return json(origin, 409, { error: "taken", message: "That username is taken." });
      if (full) return json(origin, 403, { error: "full", message: "The cloud library is full — ask the owner for an account." });
      return json(origin, 200, { user: publicUser(acct) }, { "set-cookie": cookieStr(await sessionToken(acct), https) });
    }
    const acct = findUser(await users(true), body.username);
    if (!acct || acct.disabled || !(await checkPass(body.password, acct.ph)))
      return json(origin, 401, { error: "bad_login", message: "Wrong username or password." });
    return json(origin, 200, { user: publicUser(acct) }, { "set-cookie": cookieStr(await sessionToken(acct), https) });
  }

  const me = await caller(request);
  if (!me) return json(origin, 401, { error: "sign_in" });
  if (body.owner != null && body.owner !== me.id)
    return json(origin, 409, { error: "account", message: "The signed-in account changed. Please reopen the stick." });
  const prefix = me.prefix ?? `users/${me.id}/`;

  if (body.action === "users") return listAccounts(origin, me);
  if (body.action === "user_add" || body.action === "user_set") {
    if (me.role !== "admin") return json(origin, 403, { error: "admin" });
    if (body.action === "user_add") {
      if (!validName(body.username) || typeof body.password !== "string" || body.password.length < 6)
        return json(origin, 400, { error: "bad_input", message: "Username 2–32 letters/digits/._- and a password of 6+ characters." });
      let taken = false, full = false, acct;
      try {
        acct = await mutateUsers(async u => {
          if (findUser(u, body.username)) { taken = true; return; }
          if (u.users.length >= MAX_ACCOUNTS) { full = true; return; }
          const a = { id: body.username.toLowerCase(), username: body.username, ph: await hashPass(body.password),
            role: "user", prefix: `users/${body.username.toLowerCase()}/` };
          u.users.push(a);
          return a;
        });
      } catch (e) {
        if (e.status === 412) return json(origin, 409, { error: "conflict", message: "The account list was busy — try again." });
        throw e;
      }
      if (taken) return json(origin, 409, { error: "taken", message: "That username is taken." });
      if (full) return json(origin, 403, { error: "full", message: "The account limit has been reached." });
      return json(origin, 200, { user: adminUser(acct) });
    }
    let acct, missing = false;
    try {
      acct = await mutateUsers(async u => {
        const a = u.users.find(x => x.id === body.id);
        if (!a) { missing = true; return; }
        if (body.role && ["user", "admin"].includes(body.role)) a.role = body.role;
        if (typeof body.disabled === "boolean") a.disabled = body.disabled;
        if (typeof body.password === "string" && body.password.length >= 6) {
          a.ph = await hashPass(body.password);
          a.sessionVersion = "|" + randHex(16);
        }
        if (body.quota_gb === null || (Number.isFinite(body.quota_gb) && body.quota_gb >= 0))
          a.quota_bytes = body.quota_gb == null ? null : Math.round(body.quota_gb * 1e9);
        return a;
      });
    } catch (e) {
      if (e.status === 412) return json(origin, 409, { error: "conflict", message: "The account list was busy — try again." });
      throw e;
    }
    if (missing) return json(origin, 404, { error: "no_user" });
    return json(origin, 200, { user: adminUser(acct) });
  }

  /* --- the backup: the browser pages ulist (audio/ and pioneer/ under its own prefix only), uploads new files
     straight to R2 ({key, size}: the size is signed into the link and counts against the account's storage),
     uploads the manifest itself as manifests/<sha256>.json, and udone swaps it in — only while manifest.json is
     still the ETag the browser compared against. Old request shapes get told to reload. --- */
  if (body.action === "ulist") {
    if (await bump(`l:${me.id}`) > CAP.ulist)
      return json(origin, 429, { error: "rate", message: "Too many cloud library checks. Try again in an hour." });
    if (!["audio", "pioneer"].includes(body.scope)) return json(origin, 400, { error: "bad_scope" });
    let next = typeof body.cursor === "string" ? body.cursor : "";
    const bare = {};
    for (let page = 0; page < 10; page++) {
      const { keys, next: cursor } = await s3listPage(prefix + body.scope + "/", next);
      for (const [k, sz] of Object.entries(keys)) {
        const key = k.slice(prefix.length);
        if (UPLOAD_KEY_RE.test(key)) bare[key] = sz;
      }
      next = cursor;
      if (!next) break;
    }
    return json(origin, 200, { keys: bare, next });
  }
  if (body.action === "ucheck") {
    if (!Number.isSafeInteger(body.bytes) || body.bytes < 0) return json(origin, 400, { error: "bad_size" });
    return await checkSpace(origin, me, prefix, body.bytes) || json(origin, 200, { ok: true });
  }
  if (body.action === "usign") {
    const keys = body.keys;
    if (!Array.isArray(keys) || !keys.length || keys.length > 50) return json(origin, 400, { error: "bad_keys" });
    for (const k of keys)
      if (!k || typeof k.key !== "string" || !UPLOAD_KEY_RE.test(k.key) || !Number.isSafeInteger(k.size) ||
          k.size < 0 || k.size > (k.key.startsWith("manifests/") ? MAX_MANIFEST : 5e9))
        return json(origin, 400, { error: "bad_key" });
    if (await bump(`u:${me.id}`, keys.length) > CAP.usign) return json(origin, 429, { error: "rate" });
    const add = keys.reduce((a, k) => a + k.size, 0);
    const denied = await checkSpace(origin, me, prefix, add, await sha256(JSON.stringify(keys)));
    if (denied) return denied;
    const urls = {};
    for (const k of keys) urls[k.key] = await presign(prefix + k.key, { method: "PUT", write: true, length: k.size });
    return json(origin, 200, { urls });
  }
  if (body.action === "udone") {
    const mkey = String(body.manifest_key || "");
    const etag = body.etag;
    if (!/^manifests\/[0-9a-f]{64}\.json$/.test(mkey) ||
        !(etag === null || (typeof etag === "string" && /^"[^"\r\n]{1,250}"$/.test(etag))))
      return json(origin, 400, { error: "bad_manifest" });
    const r = await s3get(prefix + mkey, true);         // the manifest the browser just uploaded
    if (!r) return json(origin, 404, { error: "no_manifest", message: "The uploaded manifest isn't in the bucket — send it again." });
    if (Number(r.headers.get("content-length")) > MAX_MANIFEST) return json(origin, 413, { error: "too_large" });
    const data = await r.arrayBuffer();
    if (mkey !== `manifests/${await sha256(data)}.json`) return json(origin, 400, { error: "bad_checksum" });
    let m = null;
    try { m = JSON.parse(new TextDecoder().decode(data)); } catch {}
    if (!m || m.version !== 1 || !m.files?.["/PIONEER/rekordbox/export.pdb"]) return json(origin, 400, { error: "bad_manifest" });
    for (const [p, e] of Object.entries(m.files))
      if (!p.startsWith("/") || badPath(p) || !e || !Number.isSafeInteger(e.size) || e.size < 0 ||
          typeof e.key !== "string" || badPath(e.key) || !UPLOAD_KEY_RE.test(e.key) ||
          !e.key.startsWith((p.toLowerCase().startsWith("/pioneer/") ? "pioneer/" : "audio/") + e.sha256 + "."))
        return json(origin, 400, { error: "bad_manifest" });
    const current = await s3get(prefix + "manifest.json", true);
    if ((condition(current).ifMatch ?? null) !== etag)
      return json(origin, 409, { error: "changed", message: "The cloud library changed while this backup ran — start it again." });
    const previous = current && await current.arrayBuffer();
    const growth = Math.max(0, data.byteLength - (previous?.byteLength || 0));
    if (previous) {
      // The first backup after the upgrade may be replacing a manifest with no history yet.
      const archive = `manifests/${await sha256(previous)}.json`;
      if (!await s3get(prefix + archive, true, "HEAD")) {
        const denied = await checkSpace(origin, me, prefix, previous.byteLength, archive);
        if (denied) return denied;
        await s3put(prefix + archive, previous);
      }
    }
    const denied = growth && await checkSpace(origin, me, prefix, growth, `publish:${mkey}:${etag}`);
    if (denied) return denied;
    try {
      await s3put(prefix + "manifest.json", data,
        etag == null ? { ifNoneMatch: "*" } : { ifMatch: etag });   // only while the library is still the copy we compared
    } catch (e) {
      if (e.status === 412)
        return json(origin, 409, { error: "changed", message: "The cloud library changed while this backup ran — start it again." });
      throw e;
    }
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
    const m = await manifest(sharePrefix);
    if (!m?.files)
      return json(origin, 400, { error: "no_cloud", message: "Back up your stick to the cloud library first so shared playlists can stream." });
    const byNfc = new Map();
    for (const [orig, e] of Object.entries(m.files)) byNfc.set(orig.normalize("NFC"), { orig, ...e });
    const included = [], files = {};
    let skipped = 0;
    for (const raw of body.tracks.slice(0, 500)) {
      if (!raw || typeof raw.path !== "string" || !raw.path.startsWith("/") || badPath(raw.path)) { skipped++; continue; }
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
      if (typeof raw.anlz === "string" && raw.anlz.startsWith("/") && !badPath(raw.anlz)) {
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
