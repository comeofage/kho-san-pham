// DA-W1 — Test module Worker /api/doi-ai/* (docs/doi-ai.md §5.1, DA-W1).
// Chạy: node --test cf/test/doi-ai-worker.test.mjs
// Gọi thẳng apiDoiAi với deps giả (goiMayNha ghi lại lời gọi); fetch thật bị cấm.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";

globalThis.fetch = async (u) => { throw new Error("fetch thật bị cấm trong test: " + u); };

const { apiDoiAi, tuyenDoiAi } = await import("../src/doi-ai.js");

const GOC = "https://kho.test";
const ID = "0123456789abcdef";
const BAM = "11111111-2222-3333-4444-555555555555";
const CHU = ["nhan", "comeofage"];
let goi, traLoi, laChuGoi;
const json = (d, s = 200, h = {}) => new Response(JSON.stringify(d), { status: s, headers: { "content-type": "application/json; charset=utf-8", ...h } });
const loi = (msg, s = 400) => json({ loi: msg }, s);
const traVeMayNha = (r) => new Response(r.body, { status: r.status, headers: { "content-type": r.headers.get("content-type") || "application/json; charset=utf-8", "cache-control": "no-store" } });
const goiMayNha = async (env, path, opt = {}) => { goi.push({ path, ...opt }); return traLoi(path, opt); };
const laChuKho = (u) => { laChuGoi.push(u); return CHU.includes(u); };
const deps = { goiMayNha, traVeMayNha, loi, json, laChuKho };
const ENV = { VIDEO_ORIGIN: "https://may.test", VIDEO_KEY: "k", RUNNER_KEY: "r", KY_RIENG: "s" };

beforeEach(() => {
  goi = []; laChuGoi = [];
  traLoi = async () => json({ ok: true });
});

async function chay(path, { method = "GET", user = "nhan", origin, doiAi = "1", body, headers = {}, env = ENV } = {}) {
  const url = new URL(GOC + path);
  const h = { ...headers };
  const o = origin === undefined ? (method === "GET" ? null : GOC) : origin;
  if (o) h.origin = o;
  if (doiAi !== null && method === "POST") h["x-doi-ai"] = doiAi;
  if (body !== undefined) h["content-type"] = "application/json";
  const req = new Request(url, { method, headers: h, body: body === undefined ? undefined : (typeof body === "string" ? body : JSON.stringify(body)) });
  return apiDoiAi(req, env, url, user === null ? {} : { user }, deps);
}

test("tuyến lạ → null (không phải tuyến Đội AI)", async () => {
  for (const p of ["/api/viec", "/api/doi-ai", "/api/doi-ai/", "/api/doi-ai/khong-co", "/api/doi-ai/chat/XYZ", "/api/doi-ai/chat/" + ID + "/la",
    "/api/doi-ai/chat/" + ID + "/tin/x", "/api/doi-ai/ban-doi/x", "/api/doi-ai/agent/AFF/mo-hinh", "/api/doi-ai/agent/aff-radar", "/api/doi-ai//ban-doi",
    "/api/doi-ai/chat/" + ID.toUpperCase(), "/api/doi-aix/ban-doi", "/api/doi-ai/chat/" + ID + "0"]) {
    assert.equal(await chay(p), null, p);
    assert.equal(tuyenDoiAi(p), null, p);
  }
  assert.equal(goi.length, 0);
});

test("người thường / không phiên → 403, không gọi máy nhà", async () => {
  assert.equal((await chay("/api/doi-ai/ban-doi", { user: "lan" })).status, 403);
  assert.equal((await chay("/api/doi-ai/chat", { method: "POST", user: "lan", body: { agent: "aff-radar", ma_bam: BAM } })).status, 403);
  assert.equal((await chay("/api/doi-ai/ban-doi", { user: null })).status, 403);
  assert.equal(goi.length, 0);
  assert.deepEqual(laChuGoi, ["lan", "lan"]); // laChuKho nhận user (chuỗi), không nhận phien
});

test("GET ban-doi / chat / chat/<ma>: đường dịch và query", async () => {
  assert.equal((await chay("/api/doi-ai/ban-doi")).status, 200);
  assert.equal((await chay("/api/doi-ai/chat?agent=aff-radar")).status, 200);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}?tu=12&khac=1`)).status, 200);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}`)).status, 200);
  assert.deepEqual(goi.map((g) => g.path), ["/doi-ai/ban-doi", "/doi-ai/chat?agent=aff-radar", `/doi-ai/chat/${ID}?tu=12`, `/doi-ai/chat/${ID}`]);
  for (const g of goi) assert.ok(!g.method || g.method === "GET");
});

test("GET query sai → 400; thiếu agent → 400", async () => {
  for (const p of ["/api/doi-ai/chat?agent=AFF", "/api/doi-ai/chat", "/api/doi-ai/chat?agent=" + "a".repeat(41), `/api/doi-ai/chat/${ID}?tu=-1`,
    `/api/doi-ai/chat/${ID}?tu=1.5`, `/api/doi-ai/chat/${ID}?tu=abc`, `/api/doi-ai/chat/${ID}?tu=`, `/api/doi-ai/chat/${ID}?tu=1234567890`]) {
    assert.equal((await chay(p)).status, 400, p);
  }
  assert.equal((await chay(`/api/doi-ai/chat/${ID}?tu=0`)).status, 200);
  assert.equal(goi.length, 1);
});

test("sai phương thức → 405", async () => {
  assert.equal((await chay("/api/doi-ai/ban-doi", { method: "POST", body: {} })).status, 405);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/tin`)).status, 405);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/dong`)).status, 405);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}`, { method: "DELETE", origin: GOC })).status, 405);
  assert.equal(goi.length, 0);
});

const POSTS = [
  ["/api/doi-ai/chat", { agent: "aff-radar", ma_bam: BAM }],
  [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: "xin chào", ma_bam: BAM }],
  [`/api/doi-ai/chat/${ID}/dong`, {}],
  [`/api/doi-ai/chat/${ID}/dung`, {}],
  [`/api/doi-ai/chat/${ID}/mo-khoa`, {}],
  ["/api/doi-ai/agent/aff-radar/mo-hinh", { mo_hinh: "claude-sonnet-4-5" }],
];

test("POST: thiếu/sai Origin → 403; thiếu/sai x-doi-ai → 403", async () => {
  for (const [p, b] of POSTS) {
    assert.equal((await chay(p, { method: "POST", body: b, origin: null })).status, 403, "thiếu Origin " + p);
    assert.equal((await chay(p, { method: "POST", body: b, origin: "https://evil.test" })).status, 403, "sai Origin " + p);
    assert.equal((await chay(p, { method: "POST", body: b, doiAi: null })).status, 403, "thiếu x-doi-ai " + p);
    assert.equal((await chay(p, { method: "POST", body: b, doiAi: "0" })).status, 403, "x-doi-ai=0 " + p);
  }
  assert.equal(goi.length, 0);
});

test("POST hợp lệ: đúng đường, body do Worker dựng, boi = phien.user (ghi đè boi của client)", async () => {
  for (const [p, b] of POSTS) {
    const r = await chay(p, { method: "POST", user: "comeofage", body: { ...b, boi: "nhan", la: 1 } });
    assert.equal(r.status, 200, p);
  }
  assert.deepEqual(goi.map((g) => g.path), POSTS.map(([p]) => p.replace("/api", "")));
  for (const g of goi) assert.equal(g.method, "POST");
  assert.deepEqual(goi[0].body, { agent: "aff-radar", ma_bam: BAM, boi: "comeofage" });
  assert.deepEqual(goi[1].body, { noi_dung: "xin chào", ma_bam: BAM, boi: "comeofage" });
  assert.deepEqual(goi[2].body, { boi: "comeofage" });
  assert.deepEqual(goi[5].body, { mo_hinh: "claude-sonnet-4-5", boi: "comeofage" });
});

test("POST chat: moi:true được chuyển, moi sai kiểu → 400; trả nguyên status 201 của máy nhà", async () => {
  traLoi = async () => json({ ma: ID, moi: true }, 201);
  const r = await chay("/api/doi-ai/chat", { method: "POST", body: { agent: "aff-radar", ma_bam: BAM, moi: true } });
  assert.equal(r.status, 201);
  assert.deepEqual(goi[0].body, { agent: "aff-radar", ma_bam: BAM, moi: true, boi: "nhan" });
  assert.equal((await chay("/api/doi-ai/chat", { method: "POST", body: { agent: "aff-radar", ma_bam: BAM, moi: "true" } })).status, 400);
});

test("POST validate input: 400 và không gọi máy nhà", async () => {
  const xau = [
    ["/api/doi-ai/chat", { agent: "AFF_RADAR", ma_bam: BAM }],
    ["/api/doi-ai/chat", { agent: "aff-radar" }],
    ["/api/doi-ai/chat", { agent: "aff-radar", ma_bam: "x y" }],
    ["/api/doi-ai/chat", { agent: 5, ma_bam: BAM }],
    ["/api/doi-ai/chat", []],
    [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: "", ma_bam: BAM }],
    [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: "   ", ma_bam: BAM }],
    [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: "a".repeat(2001), ma_bam: BAM }],
    [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: 7, ma_bam: BAM }],
    [`/api/doi-ai/chat/${ID}/tin`, { noi_dung: "ok" }],
    ["/api/doi-ai/agent/aff-radar/mo-hinh", { mo_hinh: "../x" }],
    ["/api/doi-ai/agent/aff-radar/mo-hinh", {}],
    ["/api/doi-ai/chat", "không phải json"],
    ["/api/doi-ai/chat", ""],
  ];
  for (const [p, b] of xau) assert.equal((await chay(p, { method: "POST", body: b })).status, 400, p + " " + JSON.stringify(b));
  assert.equal(goi.length, 0);
  // biên đúng: 2000 ký tự qua
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/tin`, { method: "POST", body: { noi_dung: "a".repeat(2000), ma_bam: BAM } })).status, 200);
});

test("POST body quá 16 KB → 413 (header và luồng thật)", async () => {
  const to = JSON.stringify({ noi_dung: "a", ma_bam: BAM, rac: "x".repeat(17 * 1024) });
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/tin`, { method: "POST", body: to })).status, 413);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/dong`, { method: "POST", body: to })).status, 413);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/tin`, { method: "POST", body: to, headers: { "content-length": "99999" } })).status, 413);
  assert.equal(goi.length, 0);
});

test("không chuyển tiếp header của client; không đụng KV", async () => {
  const kv = new Proxy({}, { get() { throw new Error("không được dùng KV"); } });
  const env = { ...ENV, SO_DUYET: kv, KV: kv };
  await chay("/api/doi-ai/ban-doi", { headers: { cookie: "kho_s=bimat", authorization: "Bearer x", "x-key": "gia", "x-forwarded-for": "1.2.3.4" }, env });
  await chay(`/api/doi-ai/chat/${ID}/tin`, { method: "POST", body: { noi_dung: "a", ma_bam: BAM }, headers: { cookie: "kho_s=bimat", "x-runner-key": "gia" }, env });
  assert.equal(goi.length, 2);
  for (const g of goi) {
    assert.deepEqual(Object.keys(g).sort(), g.method ? ["body", "method", "path"] : ["path"]); // chỉ path/method/body, không có headers
    assert.ok(!JSON.stringify(g).includes("bimat"));
    assert.ok(!JSON.stringify(g).includes("gia"));
  }
});

test("thiếu cấu hình → 503", async () => {
  assert.equal((await chay("/api/doi-ai/ban-doi", { env: {} })).status, 503);
  assert.equal((await chay(`/api/doi-ai/chat/${ID}/dong`, { method: "POST", body: {}, env: { ...ENV, KY_RIENG: "" } })).status, 503);
  assert.equal(goi.length, 0);
});

test("phản hồi máy nhà: chuyển nguyên status/body; 524 và 5xx HTML đổi thành lỗi JSON", async () => {
  traLoi = async () => json({ loi: "quá nhanh" }, 429);
  const r = await chay(`/api/doi-ai/chat/${ID}?tu=0`);
  assert.equal(r.status, 429);
  assert.deepEqual(await r.json(), { loi: "quá nhanh" });
  assert.equal(r.headers.get("cache-control"), "no-store");
  traLoi = async () => new Response("<html>524</html>", { status: 524, headers: { "content-type": "text/html" } });
  const r2 = await chay("/api/doi-ai/ban-doi");
  assert.equal(r2.status, 504);
  assert.match(r2.headers.get("content-type"), /^application\/json/);
  traLoi = async () => new Response("<html>502</html>", { status: 502, headers: { "content-type": "text/html" } });
  assert.equal((await chay("/api/doi-ai/ban-doi")).status, 502);
});
