// DA-W2 — Test nối dây 3 chặng "Đội AI" (docs/doi-ai.md §5.1, §5.4, §14 DA-W2).
// Chạy: node --test cf/test/doi-ai-noi-3-chang.test.mjs   (từ gốc repo)
// Chạy MÃ THẬT cả ba chặng, cùng MỘT bảng tuyến:
//   worker.fetch THẬT (cf/src/worker.js → apiDoiAi của cf/src/doi-ai.js + goiMayNha/kyRequest thật, ký Ed25519)
//   → video_server.H thật (RE_R + tuyen_doi_ai, cổng ngẫu nhiên)
//   → runner api.tao_handler thật → xu_ly_doi_ai thật (KhoDoiAi + KhoViec thật trên thư mục tạm; QuanLyChat là MOCK)
// — tất cả trong tools/doi_ai_noi_3_chang.py (KHO_HOC_TEST=1, thư mục tạm; không `claude`, không mạng ngoài).
// Không mạng ngoài: globalThis.fetch bị thay TRƯỚC khi nạp Worker; chỉ cho http://127.0.0.1:<video>/r/doi-ai/*.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

const fetchGoc = globalThis.fetch;
let CONG = null; // { video, runner, khoa_rieng_pkcs8, video_key, runner_key, dieu_khien, tam } do harness in ra
const chang2 = []; // request Worker → video_server (chặng 2) + phản hồi
globalThis.fetch = async (input, init = {}) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  const u = new URL(url);
  const laVideo = CONG && u.protocol === "http:" && u.hostname === "127.0.0.1" && Number(u.port) === CONG.video
    && u.pathname.startsWith("/r/doi-ai/");
  if (!laVideo) throw new Error(`fetch thật bị cấm trong test: ${url}`);
  const h = new Headers(init.headers || {});
  const rec = { method: init.method || "GET", path: u.pathname, search: u.search,
    headers: Object.fromEntries(h.entries()), body: init.body == null ? null : String(init.body) };
  chang2.push(rec);
  const r = await fetchGoc(url, init);
  rec.status = r.status;
  rec.contentType = r.headers.get("content-type");
  rec.txt = await r.clone().text();
  return r;
};
globalThis.caches = { default: { match: async () => undefined, put: async () => {} } };
// Nạp Worker SAU khi đã khoá fetch.
const { default: worker, taoPhien, bamMatKhau, kiemThamSoViec } = await import("../src/worker.js");

const GOC_REPO = fileURLToPath(new URL("../../", import.meta.url));
const KHO = "https://kho.test";
const JSON_UTF8 = "application/json; charset=utf-8";
const MA_LA = "0123456789abcdef"; // 16 hex hợp lệ nhưng không có trong DB

// ---------- harness Python ----------
let con = null;
let raPy = "";

function chayHarness() {
  return new Promise((ok, loi) => {
    con = spawn("python", ["-B", "tools/doi_ai_noi_3_chang.py"], { cwd: GOC_REPO, stdio: ["pipe", "pipe", "pipe"], windowsHide: true,
      env: { ...process.env, KHO_HOC_TEST: "1" } });
    let buf = "";
    let xong = false;
    const het = setTimeout(() => { if (!xong) { xong = true; loi(new Error(`harness không in dòng JSON sau 30 s:\n${raPy}`)); } }, 30_000);
    con.stdout.setEncoding("utf8");
    con.stderr.setEncoding("utf8");
    con.stderr.on("data", (d) => { raPy += d; });
    con.stdout.on("data", (d) => { // luôn rút stdout để tiến trình con không nghẽn ống
      raPy += d;
      if (xong) return;
      buf += d;
      const i = buf.indexOf("\n");
      if (i < 0) return;
      xong = true;
      clearTimeout(het);
      try { ok(JSON.parse(buf.slice(0, i))); } catch { loi(new Error(`dòng đầu không phải JSON: ${buf.slice(0, i)}`)); }
    });
    con.on("error", (e) => { if (!xong) { xong = true; clearTimeout(het); loi(e); } });
    con.on("exit", (c) => { if (!xong) { xong = true; clearTimeout(het); loi(new Error(`harness thoát sớm (${c}):\n${raPy}`)); } });
  });
}

async function tatHarness() {
  if (!con || con.exitCode !== null || con.signalCode !== null) return;
  const thoat = new Promise((r) => con.once("exit", r));
  con.stdin.end(); // doi_ai_noi_3_chang.py: stdin đóng → tắt server, xoá thư mục tạm, thoát
  let hen;
  const kip = await Promise.race([thoat.then(() => true), new Promise((r) => { hen = setTimeout(() => r(false), 15_000); })]);
  clearTimeout(hen);
  if (!kip) { con.kill(); await thoat; } // chỉ giết đúng PID mình sinh
}
process.on("exit", () => { try { if (con && con.exitCode === null) con.kill(); } catch { /* đã tắt */ } });

let ENV = null;
let COOKIE_NHAN = "";
let COOKIE_LAN = "";
before(async () => {
  try {
    CONG = await chayHarness();
  } catch (e) {
    await tatHarness();
    throw e;
  }
  for (const k of ["video", "runner", "dieu_khien"]) {
    assert.ok(Number.isInteger(CONG[k]) && CONG[k] > 0, k);
    for (const cam of [8787, 8788, 8023]) assert.notEqual(CONG[k], cam, `${k} trùng cổng thật ${cam}`);
  }
  assert.match(CONG.khoa_rieng_pkcs8, /^[A-Za-z0-9+/]+=*$/);
  assert.ok(typeof CONG.tam === "string" && existsSync(CONG.tam));
  const hash = await bamMatKhau("y", undefined, 1000);
  ENV = {
    SESSION_SECRET: "bi-mat-doi-ai-noi-3-chang",
    USERS: JSON.stringify({ nhan: { ten: "Nhân", hash }, lan: { ten: "Lan", hash } }),
    ASSETS: { fetch: async () => new Response("static") },
    VIDEO_ORIGIN: `http://127.0.0.1:${CONG.video}`, VIDEO_KEY: CONG.video_key, RUNNER_KEY: CONG.runner_key,
    KY_RIENG: CONG.khoa_rieng_pkcs8,
  };
  COOKIE_NHAN = await taoPhien(ENV, "nhan");
  COOKIE_LAN = await taoPhien(ENV, "lan");
}, { timeout: 60_000 });

after(async () => {
  await tatHarness();
  if (CONG && CONG.tam) assert.equal(existsSync(CONG.tam), false, `thư mục tạm còn sau khi harness tắt: ${CONG.tam}\n${raPy}`);
}, { timeout: 30_000 });

// ---------- tiện ích gọi ----------
// Trình duyệt thật: cookie phiên; POST cùng nguồn kèm Origin + x-doi-ai: 1.
async function web(method, duong, { body, user = "nhan", origin = KHO, doiAi = "1", headers = {} } = {}) {
  const h = { cookie: `kho_s=${user === "lan" ? COOKIE_LAN : COOKIE_NHAN}`, ...headers };
  if (method !== "GET" && origin) h.origin = origin;
  if (method === "POST" && doiAi !== null) h["x-doi-ai"] = doiAi;
  if (body !== undefined) h["content-type"] = "application/json";
  const r = await worker.fetch(new Request(KHO + duong, { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body) }), ENV, { waitUntil() {} });
  const txt = await r.text();
  let j = null;
  try { j = JSON.parse(txt); } catch { /* không phải JSON */ }
  return { status: r.status, ct: r.headers.get("content-type"), txt, j };
}
const goiHarness = async () => (await (await fetchGoc(`http://127.0.0.1:${CONG.dieu_khien}/__goi`)).json()).goi;
const xoaGoi = () => fetchGoc(`http://127.0.0.1:${CONG.dieu_khien}/__xoa_goi`, { method: "POST" });
// Gọi thẳng video_server (bỏ Worker) để kiểm chặng 2 một mình.
async function videoThang(method, duong, body) {
  const r = await fetchGoc(`http://127.0.0.1:${CONG.video}${duong}`, {
    method, headers: { "x-key": CONG.video_key, ...(body === undefined ? {} : { "content-type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: r.status, ct: r.headers.get("content-type"), txt: await r.text() };
}
const bam = () => `mb-${crypto.randomUUID()}`;

// ---------- BẢNG TUYẾN DUY NHẤT (§5.1) — cả ba chặng đọc cùng bảng này ----------
const BANG = [
  { m: "GET", web: "/api/doi-ai/ban-doi", r: "/r/doi-ai/ban-doi", ts: "", sai: "POST" },
  { m: "GET", web: "/api/doi-ai/chat?agent=aff-radar", r: "/r/doi-ai/chat", ts: "?agent=aff-radar", sai: null },
  { m: "POST", web: "/api/doi-ai/chat", r: "/r/doi-ai/chat", body: { agent: "aff-radar", ma_bam: "mb-bang-0001" }, sai: null },
  { m: "GET", web: `/api/doi-ai/chat/${MA_LA}?tu=0`, r: `/r/doi-ai/chat/${MA_LA}`, ts: "?tu=0", sai: "POST" },
  { m: "POST", web: `/api/doi-ai/chat/${MA_LA}/tin`, r: `/r/doi-ai/chat/${MA_LA}/tin`, body: { noi_dung: "x", ma_bam: "mb-bang-0002" }, sai: "GET" },
  { m: "POST", web: `/api/doi-ai/chat/${MA_LA}/dong`, r: `/r/doi-ai/chat/${MA_LA}/dong`, body: {}, sai: "GET" },
  { m: "POST", web: `/api/doi-ai/chat/${MA_LA}/dung`, r: `/r/doi-ai/chat/${MA_LA}/dung`, body: {}, sai: "GET" },
  { m: "POST", web: `/api/doi-ai/chat/${MA_LA}/mo-khoa`, r: `/r/doi-ai/chat/${MA_LA}/mo-khoa`, body: {}, sai: "GET" },
  { m: "POST", web: "/api/doi-ai/agent/aff-radar/mo-hinh", r: "/r/doi-ai/agent/aff-radar/mo-hinh", body: { mo_hinh: "gemini" }, sai: "GET" },
];

test("cùng một bảng tuyến: Worker → đường /r/doi-ai/... đúng bảng → video_server nhận đúng method → runner không 405/404-tuyến", async () => {
  for (const t of BANG) {
    chang2.length = 0;
    const kq = await web(t.m, t.web, t.body === undefined ? {} : { body: t.body });
    assert.equal(chang2.length, 1, `${t.m} ${t.web}: Worker phải gọi video_server đúng 1 lần (status ${kq.status} ${kq.txt})`);
    assert.equal(chang2[0].method, t.m, t.web);
    assert.equal(chang2[0].path, t.r, t.web);
    assert.equal(chang2[0].search, t.ts ?? "", t.web);
    assert.notEqual(chang2[0].status, 405, `video_server từ chối method của tuyến ${t.m} ${t.r}`);
    assert.ok(!(chang2[0].status === 404 && chang2[0].txt.includes("Đường dẫn không hợp lệ")), `RE_R không khớp ${t.r}`);
    assert.equal(kq.ct, JSON_UTF8, `${t.web}: Worker trả content-type`);
    assert.equal(chang2[0].contentType, JSON_UTF8, `${t.r}: video_server trả content-type`);
    // mỗi tuyến đúng MỘT method ở video_server (chặng 2): method sai → 405 (GET/PUT/POST gửi nhầm)
    if (t.sai) { // mỗi tuyến đúng MỘT method ở video_server: method còn lại → 405 (/chat có 2 method nên không áp)
      const sai = await videoThang(t.sai, t.r + (t.sai === "GET" ? (t.ts ?? "") : ""), t.sai === "GET" ? undefined : {});
      assert.equal(sai.status, 405, `${t.sai} ${t.r} phải 405, nhận ${sai.status} ${sai.txt}`);
    }
  }
});

test("chặng 3 (runner) trả JSON UTF-8; video_server chuyển nguyên content-type", async () => {
  const r = await fetchGoc(`http://127.0.0.1:${CONG.runner}/doi-ai/ban-doi`, { headers: { "x-runner-key": CONG.runner_key } });
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("content-type"), JSON_UTF8);
  const rt = await fetchGoc(`http://127.0.0.1:${CONG.runner}/doi-ai/ban-doi`);
  assert.equal(rt.status, 401, "runner không nhận request thiếu x-runner-key");
  await rt.arrayBuffer();
  const w = await web("GET", "/api/doi-ai/ban-doi");
  assert.equal(w.status, 200);
  assert.equal(w.ct, JSON_UTF8);
  assert.equal(chang2.at(-1).contentType, JSON_UTF8);
});

test("GET ban-doi: bảng đội thật qua 3 chặng, không lộ prompt/session/pid", async () => {
  const w = await web("GET", "/api/doi-ai/ban-doi");
  assert.equal(w.status, 200, w.txt);
  const ma = w.j.agents.map((a) => a.ma);
  assert.deepEqual(ma.slice(0, 2), ["truong-phong-aff", "truong-phong-culiapp"]);
  assert.ok(ma.includes("aff-radar") && ma.includes("aff-san-pham"));
  assert.ok(w.j.mo_hinh.length >= 1 && typeof w.j.can_usd_ngay === "number");
  for (const cam of ["prompt_than", "session_id", "guong_id", "\"pid\""]) assert.ok(!w.txt.includes(cam), cam);
});

test("luồng chat đủ 3 chặng: tạo/tiếp tục/ép mới, gửi tin idempotent, poll theo offset, tiếng Việt nguyên vẹn", async () => {
  await xoaGoi();
  const c1 = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-radar", ma_bam: bam(), moi: true } }); // ép mới: không phụ thuộc thứ tự test
  assert.equal(c1.status, 201, c1.txt);
  assert.equal(c1.j.moi, true);
  assert.match(c1.j.ma, /^[a-f0-9]{16}$/);
  const c2 = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-radar", ma_bam: bam() } });
  assert.equal(c2.status, 200);
  assert.deepEqual(c2.j, { ma: c1.j.ma, moi: false });
  const c3 = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-radar", ma_bam: bam(), moi: true } });
  assert.equal(c3.status, 201);
  assert.notEqual(c3.j.ma, c1.j.ma);
  const gn = await web("GET", "/api/doi-ai/chat?agent=aff-radar");
  assert.equal(gn.status, 200);
  assert.equal(gn.j.chat.ma, c3.j.ma);
  assert.equal((await web("GET", "/api/doi-ai/chat?agent=truong-phong-culiapp")).j.chat, null);

  const ma = c1.j.ma;
  const mb = bam();
  const t1 = await web("POST", `/api/doi-ai/chat/${ma}/tin`, { body: { noi_dung: "Chào đội, kiểm tra sản phẩm hộp quà nhé", ma_bam: mb } });
  assert.equal(t1.status, 202, t1.txt);
  assert.equal(t1.j.dup, false);
  const t1b = await web("POST", `/api/doi-ai/chat/${ma}/tin`, { body: { noi_dung: "Chào đội, kiểm tra sản phẩm hộp quà nhé", ma_bam: mb } });
  assert.equal(t1b.status, 202);
  assert.equal(t1b.j.dup, true);
  assert.equal(t1b.j.stt, t1.j.stt);
  const t2 = await web("POST", `/api/doi-ai/chat/${ma}/tin`, { body: { noi_dung: "Tin thứ hai", ma_bam: bam() } });
  assert.ok(t2.j.stt > t1.j.stt);

  const p0 = await web("GET", `/api/doi-ai/chat/${ma}?tu=0`);
  assert.equal(p0.status, 200, p0.txt);
  assert.equal(p0.j.ma, ma);
  const chu = p0.j.tin.filter((t) => t.vai === "chu");
  assert.equal(chu.length, 2, "gửi lại cùng ma_bam KHÔNG tạo tin mới");
  assert.equal(chu[0].noi_dung, "Chào đội, kiểm tra sản phẩm hộp quà nhé");
  assert.equal(chu[0].thong_tin.boi, "nhan");
  assert.ok(p0.j.tin.some((t) => t.vai === "agent" && t.noi_dung === "Đã nhận: Tin thứ hai"));
  assert.equal(p0.j.den, p0.j.tin.at(-1).stt);
  await new Promise((r) => setTimeout(r, 1100)); // sang cửa sổ trần poll mới (3 req/giây/cuộc chat, §5.4)
  const p1 = await web("GET", `/api/doi-ai/chat/${ma}?tu=${t1.j.stt}`);
  assert.ok(p1.j.tin.length >= 1 && p1.j.tin.every((t) => t.stt > t1.j.stt), "tu=<stt> chỉ trả tin sau stt đó");

  const g = await goiHarness();
  const gui = g.filter(([ten]) => ten === "gui_tin");
  assert.equal(gui.length, 3, "ba lần Worker gọi → ba lần vào QuanLyChat (lần trùng ma_bam xử lý ở QuanLyChat)");
  assert.deepEqual(g.filter(([ten]) => ten === "mo_hoac_tiep").map(([, a]) => [a.agent, a.moi]),
    [["aff-radar", true], ["aff-radar", false], ["aff-radar", true]]);
});

test("Worker tự đặt boi = phiên, bỏ qua boi/khoá lạ client gửi; không chuyển header client", async () => {
  await xoaGoi();
  chang2.length = 0;
  const c = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-san-pham", ma_bam: bam(), boi: "comeofage", la: "x", moi: true } });
  assert.equal(c.status, 201, c.txt);
  assert.deepEqual(JSON.parse(chang2[0].body), { agent: "aff-san-pham", ma_bam: JSON.parse(chang2[0].body).ma_bam, moi: true, boi: "nhan" });
  const h = chang2[0].headers;
  assert.equal(h["x-key"], CONG.video_key);
  assert.equal(h["x-runner-key"], CONG.runner_key);
  assert.ok(h["x-ky"] && h["x-ky-ngay"] && h["x-ky-nonce"], "POST phải được ký (chữ ký D7)");
  for (const cam of ["cookie", "origin", "x-doi-ai"]) assert.equal(h[cam], undefined, `không chuyển ${cam}`);
  const t = await web("POST", `/api/doi-ai/chat/${c.j.ma}/tin`, { body: { noi_dung: "x", ma_bam: bam(), boi: "comeofage" } });
  assert.equal(t.status, 202);
  const gui = (await goiHarness()).filter(([ten]) => ten === "gui_tin");
  assert.equal(gui[0][1].boi, "nhan");
});

test("dong / dung / mo-khoa / mo-hinh: đi hết 3 chặng, ánh xạ thân JSON của runner", async () => {
  const c = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-radar", ma_bam: bam(), moi: true } });
  const ma = c.j.ma;
  await xoaGoi();
  const d = await web("POST", `/api/doi-ai/chat/${ma}/dong`, { body: {} });
  assert.deepEqual([d.status, d.j], [200, { ok: true, da_dong: true }]);
  const u = await web("POST", `/api/doi-ai/chat/${ma}/dung`, { body: {} });
  assert.deepEqual([u.status, u.j], [200, { ok: true }]);
  const k = await web("POST", `/api/doi-ai/chat/${ma}/mo-khoa`, { body: {} });
  assert.deepEqual([k.status, k.j], [200, { ok: true, da_mo: false }]);
  assert.deepEqual((await goiHarness()).map(([ten]) => ten), ["dong_cuoc_chat", "dung", "mo_khoa"]);
  // chat không có → 404 của runner đi ngược lên Worker nguyên mã
  const kc = await web("POST", `/api/doi-ai/chat/${MA_LA}/dong`, { body: {} });
  assert.equal(kc.status, 404);
  assert.equal(kc.j.ma, "khong_co_cuoc_chat");
  const ds = await web("GET", "/api/doi-ai/ban-doi");
  const mhHopLe = ds.j.mo_hinh.find((m) => m.trang_thai === "san_sang").id;
  const mh = await web("POST", "/api/doi-ai/agent/aff-radar/mo-hinh", { body: { mo_hinh: mhHopLe } });
  assert.deepEqual([mh.status, mh.j], [200, { ok: true, mo_hinh: mhHopLe }]);
  const chuaCam = ds.j.mo_hinh.find((m) => m.trang_thai !== "san_sang");
  const mh2 = await web("POST", "/api/doi-ai/agent/aff-radar/mo-hinh", { body: { mo_hinh: chuaCam.id } });
  assert.equal(mh2.status, 400);
  assert.equal(mh2.j.ma, "sai_dinh_dang");
  const mh3 = await web("POST", "/api/doi-ai/agent/khong-co-agent/mo-hinh", { body: { mo_hinh: mhHopLe } });
  assert.equal(mh3.status, 404);
});

test("người thường (không phải chủ kho) → 403 ở Worker, không chạm video_server", async () => {
  chang2.length = 0;
  assert.equal((await web("GET", "/api/doi-ai/ban-doi", { user: "lan" })).status, 403);
  assert.equal((await web("POST", "/api/doi-ai/chat", { user: "lan", body: { agent: "aff-radar", ma_bam: bam() } })).status, 403);
  const khongPhien = await worker.fetch(new Request(KHO + "/api/doi-ai/ban-doi"), ENV, { waitUntil() {} });
  assert.equal(khongPhien.status, 401);
  await khongPhien.text();
  assert.equal(chang2.length, 0);
});

test("POST thiếu Origin / sai Origin / thiếu x-doi-ai → 403, không chạm video_server", async () => {
  chang2.length = 0;
  const body = { agent: "aff-radar", ma_bam: bam() };
  assert.equal((await web("POST", "/api/doi-ai/chat", { body, origin: null })).status, 403);
  assert.equal((await web("POST", "/api/doi-ai/chat", { body, origin: "https://la.test" })).status, 403);
  assert.equal((await web("POST", "/api/doi-ai/chat", { body, doiAi: null })).status, 403);
  assert.equal((await web("POST", "/api/doi-ai/chat", { body, doiAi: "0" })).status, 403);
  assert.equal(chang2.length, 0);
});

test("input sai chặn ở Worker (400/405/413); tuyến lạ không bị nuốt (404), không chạm video_server", async () => {
  chang2.length = 0;
  assert.equal((await web("POST", "/api/doi-ai/chat", { body: { agent: "AFF", ma_bam: bam() } })).status, 400);
  assert.equal((await web("POST", `/api/doi-ai/chat/${MA_LA}/tin`, { body: { noi_dung: "x".repeat(2001), ma_bam: bam() } })).status, 400);
  assert.equal((await web("POST", `/api/doi-ai/chat/${MA_LA}/tin`, { body: { noi_dung: "  ", ma_bam: bam() } })).status, 400);
  assert.equal((await web("GET", `/api/doi-ai/chat/${MA_LA}?tu=-1`)).status, 400);
  assert.equal((await web("GET", "/api/doi-ai/chat")).status, 400);
  assert.equal((await web("POST", "/api/doi-ai/ban-doi", { body: {} })).status, 405);
  assert.equal((await web("GET", `/api/doi-ai/chat/${MA_LA}/tin`)).status, 405);
  assert.equal((await web("POST", `/api/doi-ai/chat/${MA_LA}/tin`, { body: { noi_dung: "x".repeat(20000), ma_bam: bam() } })).status, 413);
  assert.equal((await web("GET", "/api/doi-ai/khong-co")).status, 404);
  assert.equal((await web("GET", `/api/doi-ai/chat/${MA_LA.toUpperCase()}`)).status, 404);
  assert.equal(chang2.length, 0);
  assert.equal((await web("GET", "/api/me")).status, 200, "route sẵn có không đổi");
});

test("trần poll GET chat/<ma>: > 3 request/giây/cuộc chat → 429 nhanh_qua đi ngược qua cả 3 chặng", async () => {
  const c = await web("POST", "/api/doi-ai/chat", { body: { agent: "aff-san-pham", ma_bam: bam(), moi: true } });
  const ma = c.j.ma;
  const kq = await Promise.all(Array.from({ length: 8 }, () => web("GET", `/api/doi-ai/chat/${ma}?tu=0`)));
  const ok = kq.filter((r) => r.status === 200).length;
  const nhanh = kq.filter((r) => r.status === 429);
  assert.equal(ok + nhanh.length, 8, JSON.stringify(kq.map((r) => r.status)));
  assert.ok(ok >= 1 && ok <= 3 && nhanh.length >= 5, `200=${ok} 429=${nhanh.length}`);
  for (const r of nhanh) { assert.equal(r.j.ma, "nhanh_qua"); assert.equal(r.ct, JSON_UTF8); }
});

test("video_server: path ngoài bảng → 404, PUT → không chuyển tiếp; khoá x-key bắt buộc", async () => {
  for (const p of ["/r/doi-ai", "/r/doi-ai/", `/r/doi-ai/chat/${MA_LA.toUpperCase()}`, `/r/doi-ai/chat/${MA_LA}/la`, "/r/doi-ai/agent/AFF/mo-hinh"]) {
    assert.equal((await videoThang("GET", p)).status, 404, p);
  }
  const khongKhoa = await fetchGoc(`http://127.0.0.1:${CONG.video}/r/doi-ai/ban-doi`);
  assert.equal(khongKhoa.status, 401);
  await khongKhoa.arrayBuffer();
  const put = await videoThang("PUT", "/r/doi-ai/chat", {});
  assert.ok(put.status >= 400 && put.status !== 200, `PUT phải bị từ chối, nhận ${put.status}`);
});

test("thẻ 'Giao việc này': mọi loại trong AGENT_THEO_LOAI có trong DANH_MUC_VIEC của Worker (§5.1)", async () => {
  const { agent_theo_loai: bang } = await (await fetchGoc(`http://127.0.0.1:${CONG.dieu_khien}/__loai`)).json();
  const loai = Object.keys(bang);
  assert.ok(loai.length >= 8, JSON.stringify(loai));
  for (const l of loai) {
    const kq = kiemThamSoViec({ loai: l, tham_so: {} });
    // Thiếu tham số bắt buộc là chuỗi lỗi khác; chỉ "không có trong danh mục" mới là lệch hợp đồng.
    assert.notEqual(kq, "Loại việc không có trong danh mục", `loại ${l} (agent ${bang[l]}) lệch DANH_MUC_VIEC của Worker`);
  }
  assert.equal(kiemThamSoViec({ loai: "doi_ai_chat", tham_so: {} }), "Loại việc không có trong danh mục", "chat không giao qua /api/viec");
});
