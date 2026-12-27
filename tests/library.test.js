// node --test tests/library.test.js
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";

const hash = data => createHash("sha256").update(data).digest("hex");

test("cloud accounts and publication against a conditional object store", async t => {
  Object.assign(process.env, { R2_ACCOUNT_ID: "test", R2_BUCKET: "test", R2_ACCESS_KEY_ID: "test",
    R2_SECRET_ACCESS_KEY: "test", RUNTIME_CACHE_DISABLE_BUILD_CACHE: "true", LIBRARY_MAX_ACCOUNTS: "3" });
  const { GET, POST } = await import("../api/library.js");
  const store = new Map();
  let accountReads = 0;
  t.mock.method(globalThis, "fetch", async (url, { method = "GET", body, headers = {} } = {}) => {
    const u = new URL(url), key = decodeURIComponent(u.pathname.slice("/test/".length));
    const previous = store.get(key);
    if (!key) {
      const prefix = u.searchParams.get("prefix");
      const start = Number(u.searchParams.get("continuation-token"));
      const keys = [...store].filter(([k]) => k.startsWith(prefix));
      const next = start + 1000;
      const cursor = next < keys.length ? `<NextContinuationToken>${next}</NextContinuationToken>` : "";
      return new Response(keys.slice(start, next).map(([k, b]) =>
        `<Contents><Key>${k}</Key><Size>${b.length}</Size></Contents>`).join("") + cursor);
    }
    if (method === "PUT") {
      assert.ok(headers["If-Match"] || headers["If-None-Match"]);
      if (previous ? headers["If-Match"] !== `"${hash(previous)}"` : headers["If-None-Match"] !== "*")
        return new Response(null, { status: 412 });
      store.set(key, Buffer.from(body));
      return new Response();
    }
    if (key === "auth/users.json") accountReads++;
    if (!previous) return new Response(null, { status: 404 });
    const gzip = key.endsWith(".json") && headers["accept-encoding"] !== "identity";
    return new Response(method === "HEAD" ? null : previous, {
      headers: gzip ? { etag: `W/"${hash(previous)}"` } :
        { etag: `"${hash(previous)}"`, "content-length": String(previous.length) },
    });
  });
  const request = (cookie, body, query = "") => (body ? POST : GET)(new Request(`http://localhost/api/library${query}`,
    { method: body ? "POST" : "GET", headers: { cookie }, body: body && JSON.stringify(body) }));
  const signup = async username => {
    const r = await request("", { action: "signup", username, password: "sample" });
    assert.equal(r.status, 200);
    return r.headers.get("set-cookie").split(";")[0];
  };
  const admin = await signup("admin");
  const reads = accountReads;
  assert.equal((await request(`rsauth=unknown.user.4102444800.${"0".repeat(64)}`)).status, 401);
  assert.equal(accountReads, reads);
  const [dj] = await Promise.all([signup("dj"), signup("second")]);
  assert.equal((await (await request(admin, { action: "users" })).json()).users.length, 3);
  assert.equal((await request("", { action: "signup", username: "next", password: "sample" })).status, 403);
  const key = `audio/${hash("audio")}.mp3`;
  for (const body of [{ action: "usign", keys: [key] }, { action: "udone", manifest: {} }])
    assert.match((await (await request(admin, body)).json()).message, /reload the page/);
  assert.equal((await request(admin, null, "?path=/Contents/../x")).status, 400);
  assert.equal((await request(admin, { action: "user_set", id: "dj", quota_gb: 1 })).status, 200);
  store.set("users/dj/audio/old", Buffer.alloc(10));
  const sign = size => request(dj, { action: "usign", keys: [{ key, size }] });
  assert.equal((await sign(1e9)).status, 413);
  const { urls } = await (await sign(6e8)).json();
  assert.equal(new URL(urls[key]).searchParams.get("X-Amz-SignedHeaders"), "content-length;host");
  assert.equal((await sign(6e8)).status, 200);
  assert.equal((await sign(5e8)).status, 413);
  const path = "/Contents/L.A..mp3";
  const manifest = Buffer.from(JSON.stringify({ version: 1, files: {
    [path]: { key, size: 5, sha256: hash("audio") },
    "/PIONEER/rekordbox/export.pdb": { key: `pioneer/${hash("db")}.pdb`, size: 2, sha256: hash("db") },
  } }));
  const publish = { action: "udone", manifest_key: `manifests/${hash(manifest)}.json`, etag: null };
  store.set(publish.manifest_key, manifest);
  assert.equal((await request(admin, publish)).status, 200);
  assert.equal((await request(admin, publish)).status, 409);
  assert.equal((await request(admin, null, "?path=" + encodeURIComponent(path))).status, 200);
  const { etag, size } = await (await request(admin, null, "?manifest=1")).json();
  assert.equal(etag, `"${hash(manifest)}"`);
  assert.equal(size, manifest.length);
  assert.equal((await request(admin, { ...publish, etag })).status, 200);
  const share = "0123456789abcdef";
  store.set(`shares/${share}.json`, Buffer.from(JSON.stringify({ owner: "dj" })));
  assert.equal((await request("", null, "?share=" + share)).status, 200);
  assert.equal((await request(admin, { action: "user_set", id: "dj", password: "updated" })).status, 200);
  assert.equal((await request(dj)).status, 401);
  const login = await request("", { action: "login", username: "dj", password: "updated" });
  const renewed = login.headers.get("set-cookie").split(";")[0];
  assert.equal((await request(renewed)).status, 200);
  assert.equal((await request(renewed.split("|")[0])).status, 401);
  assert.equal((await request(admin, { action: "user_set", id: "dj", disabled: true })).status, 200);
  assert.equal((await request("", null, "?share=" + share)).status, 404);
  // Five reopens of a large library can require 15 listing pages each.
  for (let i = 0; i < 5 * 15; i++)
    assert.equal((await request(admin, { action: "ulist", scope: "pioneer" })).status, 200);
  for (let i = 0; i < 10001; i++) store.set(`audio/${hash(String(i))}.mp3`, Buffer.alloc(1));
  store.set(`users/dj/${key}`, Buffer.alloc(1));
  const page = cursor => request(admin, { action: "ulist", scope: "audio", cursor }).then(r => r.json());
  const first = await page("");
  assert.equal(Object.keys(first.keys).length, 10000);
  const last = await page(first.next);
  assert.equal(Object.keys(last.keys).length, 1);
  assert.equal(last.next, "");
});
