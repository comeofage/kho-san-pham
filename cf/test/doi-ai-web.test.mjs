// Test DA-W3: tab "🤖 Đội AI" trên web — web/doi-ai.js + móc khung.js (mục menu 7, route #/doi-ai) + index.html + menu.css.
// Thiết kế: docs/doi-ai.md §5.1, §5.2, §7.5, §9. Chạy: node --test cf/test/doi-ai-web.test.mjs
// DOM giả (không jsdom), đồng hồ giả (setTimeout/clearTimeout giả), fetch giả: KHÔNG gọi mạng, không đụng máy nhà.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const doc = (p) => readFileSync(new URL(`../../web/${p}`, import.meta.url), "utf8");
const APP = doc("app.js");
const KHUNG = doc("khung.js");
const DA = doc("doi-ai.js");
const HTML = doc("index.html");
const CSS = doc("menu.css");
const dong = (src, dau) => src.split("\n").find((x) => x.startsWith(dau));
const esc = new Function(`${dong(APP, "const esc = ")}\nreturn esc;`)();
const CHI_CHU_HTML = new Function(`${dong(APP, "const CHI_CHU_HTML = ")}\nreturn CHI_CHU_HTML;`)();
const BAN = `<img src=x onerror=alert(1)>`;
const MA = "0123456789abcdef";
const lamDong = () => new Promise((r) => setImmediate(r));

// ---------- tĩnh: CSP, tên cấp đỉnh, không inline, không setConfig ----------
test("doi-ai.js: không inline handler/javascript:, không setConfig, mọi tên cấp đỉnh bắt đầu 'da', mỗi innerHTML chỉ từ chuỗi đã esc/DOMPurify", () => {
  assert.ok(!/\son[a-z]+\s*=\s*["'\\]/i.test(DA.replace(/\/\/.*$/gm, "")), "không on…= inline");
  assert.ok(!/javascript:/i.test(DA.replace(/\/\/.*$/gm, "")), "không javascript:");
  assert.ok(!/setConfig/.test(DA.replace(/\/\/.*$/gm, "")), "không DOMPurify.setConfig (singleton dùng chung)");
  assert.ok(!/\.outerHTML|document\.write|insertAdjacentHTML|eval\(|new Function/.test(DA));
  const ten = [...DA.matchAll(/^(?:async )?function\*? ?(\w+)|^(?:const|let|var|class) (\w+)/gm)].map((m) => m[1] || m[2]);
  assert.ok(ten.length > 20);
  for (const t of ten) assert.ok(t.toLowerCase().startsWith("da"), `"${t}" phải bắt đầu bằng da`);
  // mọi phép gán innerHTML: vế phải nằm trong danh sách đã duyệt (đều là chuỗi dựng từ esc/daMdDoiAi/DOMPurify)
  const vp = [...DA.matchAll(/\.innerHTML\s*=\s*([^;]+);/g)].map((m) => m[1].trim());
  assert.deepEqual([...new Set(vp)].sort(), ["daKhungHtml()", "html"], "chỉ 2 kiểu gán innerHTML");
  assert.equal((DA.match(/fetch\(/g) || []).length, 1, "chỉ một chỗ gọi fetch (daGoi)");
  assert.match(DA, /"x-doi-ai": "1"/);
});

test("index.html: doi-ai.js ngay SAU radar-uid.js, script cuối trước </head>, ?v=1; khung.js?v=8, menu.css?v=2; không script inline, không thêm file CSS", () => {
  assert.match(HTML, /<script src="radar-uid\.js\?v=5" defer><\/script>\s*<script src="doi-ai\.js\?v=1" defer><\/script>\s*<\/head>/);
  assert.equal((HTML.match(/doi-ai\.js/g) || []).length, 1);
  assert.match(HTML, /khung\.js\?v=8"/);
  assert.match(HTML, /menu\.css\?v=2"/);
  assert.ok(!/<script(?![^>]*\ssrc=)[^>]*>/i.test(HTML));
  assert.deepEqual([...HTML.matchAll(/<link rel="stylesheet" href="([^"?]+)/g)].map((m) => m[1]), ["style.css", "menu.css", "poster.css"]);
});

test("menu.css: khối .da-* nối cuối, chỉ lớp .da-* và chỉ áp cho chủ kho (body[data-vai=chu]), không position: fixed, không cuộn ngang, bảng đội trên cùng ở điện thoại và hai cột từ 900px", () => {
  const i = CSS.indexOf("/* Đội AI (#/doi-ai");
  assert.ok(i > 0);
  const khoi = CSS.slice(i);
  assert.ok(!/position:\s*fixed/.test(khoi));
  assert.ok(!/overflow-x: (auto|scroll)/.test(khoi), "menu-web.test.mjs cấm cuộn ngang trong menu.css");
  for (const q of khoi.replace(/\/\*[^]*?\*\//g, "").matchAll(/(^|\})\s*([^{}@]+)\{/g)) {
    for (const sel of q[2].split(",")) assert.match(sel.trim(), /^body\[data-vai="chu"\] \.da-/, `selector ngoài body[data-vai="chu"] .da-*: ${sel.trim()}`);
  }
  assert.match(khoi, /@media \(min-width: 900px\)\s*\{\s*body\[data-vai="chu"\] \.da-luoi \{ grid-template-columns: 260px/);
});

// ---------- khung.js: mục menu + route ----------
const K = new Function("esc", `"use strict";\n${KHUNG.match(/\/\/ --- khung-thuan start ---\n([\s\S]*?)\/\/ --- khung-thuan end ---/)[1]}
return { mnMENU, mnMuc, mnNavHtml, mnPhanTichHash };`)(esc);

test("khung.js: mục menu thứ 7 Đội AI (mục cuối), chỉ chủ kho thấy; người thường vẫn đúng 1 mục", () => {
  assert.deepEqual(K.mnMENU[6], { ma: "doi-ai", href: "#/doi-ai", ic: "🤖", ten: "Đội AI", ngan: "AI" });
  assert.equal(K.mnMENU.length, 7);
  assert.match(K.mnNavHtml(true), /<a href="#\/doi-ai" data-nav="doi-ai" aria-label="Đội AI">[^]*Đội AI[^]*<\/a>$/);
  assert.equal(K.mnNavHtml(false), `<a href="#/kho" data-nav="kho">Sản phẩm</a>`);
});

test("mnPhanTichHash/mnMuc: #/doi-ai, #/doi-ai/<mã>; hash lạ #/doi-aix → trang Đội AI (mnRoute đưa về #/doi-ai)", () => {
  assert.deepEqual(K.mnPhanTichHash("#/doi-ai"), { trang: "doi-ai", id: "" });
  assert.deepEqual(K.mnPhanTichHash("#/doi-ai/aff-radar"), { trang: "doi-ai", id: "aff-radar" });
  assert.deepEqual(K.mnPhanTichHash("#/doi-aix"), { trang: "doi-ai", id: "" });
  assert.deepEqual(K.mnPhanTichHash("#/doi-ai/Bad_ma"), { trang: "doi-ai", id: "" });
  assert.deepEqual(K.mnPhanTichHash("#/doi-ai/a/b"), { trang: "doi-ai", id: "" });
  assert.equal(K.mnMuc("#/doi-ai/aff-radar", true), "doi-ai");
  assert.equal(K.mnMuc("#/doi-ai", false), "", "người thường không tô mục");
  for (const m of K.mnMENU) assert.equal(K.mnMuc(m.href, true), m.ma);
});

function dungRoute({ daRender = true } = {}) {
  const goi = [];
  const app = { innerHTML: "" };
  const viTri = { replace: (h) => goi.push(`replace:${h}`) };
  const ns = { $: () => app, esc, CHI_CHU_HTML, location: viTri, state: { list: [] }, route: () => {}, document: { querySelectorAll: () => [] },
    daDung: () => goi.push("daDung") };
  if (daRender) ns.daRender = async (p, id) => goi.push(`daRender:${p}${id ? `:${id}` : ""}`);
  const ten = Object.keys(ns);
  const R = new Function(...ten, `"use strict";\nlet phienCT = 0;\nconst quay = () => ({}), soLoaiDaQuay = () => 0;\n${KHUNG}\nreturn { mnRoute, phien: () => phienCT };`)(...ten.map((k) => ns[k]));
  return { R, goi, app };
}

test("mnRoute #/doi-ai: chủ kho → daDung rồi daRender(phiên mới, id); trả true", async () => {
  let x = dungRoute();
  assert.equal(await x.R.mnRoute("#/doi-ai", true), true);
  assert.deepEqual(x.goi, ["daDung", "daRender:1"]);
  x = dungRoute();
  assert.equal(await x.R.mnRoute("#/doi-ai/aff-radar", true), true);
  assert.deepEqual(x.goi, ["daDung", "daRender:1:aff-radar"]);
});

test("mnRoute: hash lạ #/doi-aix, #/doi-ai/, #/doi-ai/Bad → location.replace('#/doi-ai'), KHÔNG vẽ; daDung chạy ở mọi route", async () => {
  for (const h of ["#/doi-aix", "#/doi-ai/", "#/doi-ai/Bad", "#/doi-ai/a/b"]) {
    const x = dungRoute();
    assert.equal(await x.R.mnRoute(h, true), true, h);
    assert.deepEqual(x.goi, ["daDung", "replace:#/doi-ai"], h);
  }
  const x = dungRoute();
  assert.equal(await x.R.mnRoute("#/kho", true), false);
  assert.deepEqual(x.goi, ["daDung"], "route khác cũng dọn Đội AI");
});

test("mnRoute #/doi-ai: người thường → CHI_CHU_HTML, không gọi daRender; thiếu doi-ai.js → 'đang cập nhật'", async () => {
  let x = dungRoute();
  assert.equal(await x.R.mnRoute("#/doi-ai", false), true);
  assert.equal(x.app.innerHTML, CHI_CHU_HTML);
  assert.deepEqual(x.goi, ["daDung"]);
  x = dungRoute({ daRender: false });
  assert.equal(await x.R.mnRoute("#/doi-ai", true), true);
  assert.match(x.app.innerHTML, /đang được cập nhật/);
});

// ---------- fixture chạy doi-ai.js ----------
function nap({ marked, DOMPurify, ban = [], hien = "visible" } = {}) {
  const hen = []; // đồng hồ giả
  let idHen = 0;
  const setT = (fn, ms) => { hen.push({ id: ++idHen, fn, ms }); return idHen; };
  const clearT = (id) => { const i = hen.findIndex((h) => h.id === id); if (i >= 0) hen.splice(i, 1); };
  const reg = new Map();
  const app = { _h: "" };
  Object.defineProperty(app, "innerHTML", { get() { return this._h; }, set(v) { this._h = v; reg.clear(); } });
  const phanTu = (id) => {
    if (!reg.has(id)) reg.set(id, { innerHTML: "", textContent: "", className: "", value: "", disabled: false, placeholder: "", scrollTop: 0, scrollHeight: 0, clientHeight: 0,
      dataset: {}, nghe: {}, addEventListener(ev, f) { this.nghe[ev] = f; } });
    return reg.get(id);
  };
  const $ = (s) => (s === "#app" ? app : /^#[\w-]+$/.test(s) && app._h.includes(`id="${s.slice(1)}"`) ? phanTu(s.slice(1)) : null);
  const doiKq = []; // hàng đợi phản hồi: [{khop: RegExp, tra: fn(url,opt) → {status, body}}]
  const goi = [];
  const fetchGia = async (url, opt = {}) => {
    const rec = { url, method: opt.method || "GET", headers: opt.headers || {}, body: opt.body ? JSON.parse(opt.body) : undefined };
    goi.push(rec);
    const kq = await fetchGia.tra(rec);
    if (kq instanceof Error) throw kq;
    return { ok: kq.status < 400, status: kq.status, json: async () => kq.body };
  };
  fetchGia.tra = async () => ({ status: 200, body: {} });
  const nghe = {};
  const doc_ = { visibilityState: hien, addEventListener: (ev, f) => { nghe[ev] = f; } };
  const xacNhan = []; // nội dung confirm
  let traXacNhan = true;
  const loc = { replace: (h) => goi.push({ replace: h }) };
  const ten = ["$", "esc", "fetch", "setTimeout", "clearTimeout", "document", "location", "confirm", "marked", "DOMPurify"];
  const M = new Function(...ten, `let phienCT = 1;\n${DA}
return { daRender, daDung, daGuiTin, daClick, daDoi, daPhim, daNop, daMdDoiAi, daHookLienKet, daDoiHtml, daTinHtml, daModelHtml, daChuKy, daLyDoKhoa,
  get t() { return daT; }, datPhien(n) { phienCT = n; } };`)($, esc, fetchGia, setT, clearT, doc_, loc, (c) => { xacNhan.push(c); return traXacNhan; }, marked, DOMPurify);
  return { M, hen, app, $, phanTu, goi, fetchGia, nghe, doc: doc_, xacNhan, datXacNhan: (v) => { traXacNhan = v; }, ban,
    chayHen: async () => { const h = hen.shift(); assert.ok(h, "không có hẹn giờ"); await h.fn(); await lamDong(); return h; } };
}

const AGENTS = [
  { ma: "aff-radar", ten_hien: "Radar", phong: "Phòng Affiliate TikTok", vai_tro: "Radar", trang_thai: "ranh", viec_gan_nhat: null, mo_hinh: "claude-sonnet-5-5", chat: null },
  { ma: "culiapp-web", ten_hien: BAN, phong: "Phòng Kỹ sư Culiapp", vai_tro: "Web", trang_thai: "ban", viec_gan_nhat: { loai: "radar_ban_tin", tom_tat: BAN }, mo_hinh: "claude-sonnet-5-5", chat: null },
  { ma: "tp-aff", ten_hien: "Trưởng phòng affiliate", nhom: "aff", vai_tro: "Trưởng phòng (ảo)", trang_thai: "cho_chu" },
];
const MO_HINH = [{ id: "claude-sonnet-5-5", hang: "claude", ten: "Claude Sonnet", trang_thai: "san_sang" },
  { id: "gemini", hang: "gemini", ten: "Gemini (chưa cắm)", trang_thai: "chua_cam" }];
const BANG = { agents: AGENTS, mo_hinh: MO_HINH, can_usd_ngay: 6 };
const CHAT = { ma: MA, agent: "aff-radar", mo_hinh: "claude-sonnet-5-5", trang_thai: "rang", khoa_ly_do: null, tao_luc: 1, cuoi_luc: null };
const chu = (stt, nd, tt = "da_tra_loi", boi = "nhan") => ({ stt, vai: "chu", loai: "van_ban", noi_dung: nd, thong_tin: { boi, trang_thai: tt } });
const agentTin = (stt, nd) => ({ stt, vai: "agent", loai: "van_ban", noi_dung: nd, thong_tin: {} });

// Máy chủ giả: một cuộc chat có sẵn.
function mayChu(x, { chat = CHAT, tin = [], loi = null } = {}) {
  const st = { chat: { ...chat }, tin: [...tin], loi };
  x.fetchGia.tra = async (r) => {
    if (st.loi) return st.loi instanceof Error ? st.loi : st.loi(r);
    const u = r.url.replace("/api/doi-ai/", "");
    if (u === "ban-doi") return { status: 200, body: BANG };
    if (u.startsWith("chat?agent=")) return { status: 200, body: { chat: st.chat } };
    let m = u.match(/^chat\/([a-f0-9]{16})\?tu=(\d+)$/);
    if (m) {
      const ds = st.tin.filter((t) => t.stt > Number(m[2]));
      return { status: 200, body: { ...st.chat, tin: ds, den: ds.length ? ds[ds.length - 1].stt : Number(m[2]) } };
    }
    if (u.endsWith("/tin")) { const stt = st.tin.length + 1; st.tin.push(chu(stt, r.body.noi_dung, "cho_tra_loi")); return { status: 202, body: { stt, dup: false, trang_thai: "cho_tra_loi" } }; }
    return { status: 200, body: { ok: true, da_mo: true, da_dong: true, ma: "fedcba9876543210", moi: true, mo_hinh: r.body && r.body.mo_hinh } };
  };
  return st;
}

test("daDoiHtml: nhóm theo phòng, chấm trạng thái, link #/doi-ai/<mã>, tên + việc gần nhất đã esc; agent đang chọn có .on", () => {
  const x = nap();
  const h = x.M.daDoiHtml(AGENTS, "culiapp-web");
  assert.ok(!h.includes(BAN), "mọi chuỗi từ dữ liệu đã esc");
  assert.match(h, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(h, /<h3 class="da-nhom-ten">Phòng Affiliate TikTok<\/h3>/);
  assert.match(h, /<h3 class="da-nhom-ten">Trưởng phòng<\/h3>/);
  assert.match(h, /<a class="da-ag" href="#\/doi-ai\/aff-radar" data-da-ma="aff-radar">/);
  assert.match(h, /<a class="da-ag on" href="#\/doi-ai\/culiapp-web"[^>]*aria-current/);
  assert.match(h, /da-cham da-cham-ban/);
  assert.match(h, /Chờ chủ/);
  assert.match(x.M.daDoiHtml([], ""), /Chưa có agent/);
  assert.match(x.M.daDoiHtml([{ ma: "x y", trang_thai: "<b>" }], ""), /<span class="da-ag">/, "mã sai dạng → không làm link");
});

test("daModelHtml: mục chua_cam có disabled, mục đang chọn có selected", () => {
  const h = nap().M.daModelHtml(MO_HINH, "claude-sonnet-5-5");
  assert.match(h, /<option value="claude-sonnet-5-5" selected>Claude Sonnet<\/option>/);
  assert.match(h, /<option value="gemini" disabled>Gemini \(chưa cắm\)<\/option>/);
});

test("daTinHtml: tin chủ là text thuần (esc), nút 'Gửi lại' CHỈ ở tin loi/huy/het_han, thẻ đề xuất chỉ-xem có đủ tham số + liên kết", () => {
  const x = nap();
  const tin = new Map([
    [1, chu(1, BAN, "da_tra_loi", `${BAN}`)], [2, chu(2, "hỏng", "loi")], [3, chu(3, "huỷ", "huy")], [4, chu(4, "quá hạn", "het_han")], [5, chu(5, "đang chờ", "cho_tra_loi")],
    [6, { stt: 6, vai: "agent", loai: "de_xuat_viec", noi_dung: "lý do", thong_tin: { loai_viec: "phan_tich_uid", tham_so: { uid: "1729706628656957720", "<k>": BAN }, ly_do: BAN, khoa_bo: ["wm", BAN] } }],
    [7, { stt: 7, vai: "agent", loai: "de_xuat_viec", noi_dung: "", thong_tin: { loai_viec: "radar_ban_tin", tham_so: { uid: "abc" }, khoa_bo: "không phải mảng" } }],
    [8, { stt: 8, vai: "he_thong", loai: "van_ban", noi_dung: "phiên bị ngắt", thong_tin: {} }],
    [9, { stt: 9, vai: "agent", loai: "loi", noi_dung: BAN, thong_tin: {} }],
  ]);
  const h = x.M.daTinHtml(tin);
  assert.ok(!h.includes(BAN), "không còn HTML thô");
  assert.equal((h.match(/data-da-act="gui-lai"/g) || []).length, 3);
  for (const stt of [2, 3, 4]) assert.match(h, new RegExp(`data-da-act="gui-lai" data-da-stt="${stt}"`));
  assert.ok(!/data-da-stt="(1|5)"/.test(h));
  assert.match(h, /<code>phan_tich_uid<\/code>/);
  assert.match(h, /<dt>uid<\/dt><dd>1729706628656957720<\/dd>/);
  assert.match(h, /<dt>&lt;k&gt;<\/dt>/);
  assert.match(h, /href="#\/sp\/1729706628656957720"/, "có uid 19 số → trang sản phẩm");
  assert.match(h, /href="#\/may-nha"/, "uid sai dạng → trang giao việc chung");
  assert.match(h, /Chọn tay: wm, &lt;img/);
  assert.ok(!/data-da-act="giao"/.test(h), "GĐ1 không có nút giao việc");
  assert.match(h, /da-ht da-loi[^>]*>⚠ &lt;img/);
  assert.match(x.M.daTinHtml(new Map()), /Chưa có tin nào/);
  // thứ tự theo stt tăng dần
  const t2 = x.M.daTinHtml(new Map([[3, chu(3, "c")], [1, chu(1, "a")], [2, chu(2, "b")]]));
  assert.deepEqual([...t2.matchAll(/data-stt="(\d)"/g)].map((m) => m[1]), ["1", "2", "3"]);
});

test("daLyDoKhoa: tập mã ngăn bởi dấu phẩy → câu tiếng Việt; null → []", () => {
  const { daLyDoKhoa } = nap().M;
  assert.deepEqual(daLyDoKhoa(null), []);
  assert.equal(daLyDoKhoa("con_song,soat_cong_cu").length, 2);
  assert.deepEqual(daLyDoKhoa("la"), ["Khoá khác"]);
});

test("daChuKy: 1,2 s đang trả lời, 4 s rảnh, 0,5 s khi vừa có tin; sau 5 lỗi liên tiếp lùi 4 → 8 → 16 → 32 s (trần 32)", () => {
  const { daChuKy } = nap().M;
  assert.equal(daChuKy(true, 0, false), 1200);
  assert.equal(daChuKy(false, 0, false), 4000);
  assert.equal(daChuKy(false, 0, true), 500);
  assert.deepEqual([4, 5, 6, 7, 8, 9, 20].map((n) => daChuKy(false, n, false)), [4000, 4000, 8000, 16000, 32000, 32000, 32000]);
});

// ---------- markdown + DOMPurify dùng chung (§7.5) ----------
function purifyGia() {
  const hooks = [];
  const goi = [];
  return { hooks, goi,
    addHook: (ten, h) => { hooks.push([ten, h]); },
    removeHook: (ten, h) => { const i = hooks.findIndex((x) => x[0] === ten && x[1] === h); if (i >= 0) hooks.splice(i, 1); },
    sanitize(html, cfg) { goi.push([html, cfg, hooks.length]); return hooks.length ? `[có hook]${html}` : `[mặc định]${html}`; },
    setConfig() { throw new Error("không được dùng setConfig"); } };
}

test("daMdDoiAi: addHook → sanitize (cấu hình theo lời gọi) → removeHook ĐÚNG hook của ta; sau lời gọi singleton y như trước", () => {
  const P = purifyGia();
  const x = nap({ marked: { parse: (s) => `<p>${s}</p>` }, DOMPurify: P });
  const truoc = P.sanitize("<a href=\"javascript:x\" onclick=\"y\">k</a><img src=x>");
  P.goi.length = 0;
  const kq = x.M.daMdDoiAi("xin chào");
  assert.equal(kq, "[có hook]<p>xin chào</p>");
  assert.equal(P.hooks.length, 0, "không để hook sót");
  assert.deepEqual(P.goi[0][1].ALLOWED_TAGS, ["p", "br", "strong", "em", "code", "pre", "ul", "ol", "li", "h3", "h4", "blockquote", "a"]);
  assert.deepEqual(P.goi[0][1].ALLOWED_ATTR, ["href"]);
  assert.ok(P.goi[0][1].ALLOWED_URI_REGEXP.test("https://a.vn") && P.goi[0][1].ALLOWED_URI_REGEXP.test("http://a.vn"));
  assert.ok(!P.goi[0][1].ALLOWED_URI_REGEXP.test("javascript:alert(1)") && !P.goi[0][1].ALLOWED_URI_REGEXP.test("data:text/html,x"));
  const sau = P.sanitize("<a href=\"javascript:x\" onclick=\"y\">k</a><img src=x>");
  assert.equal(sau, truoc, "lời gọi mặc định sau mdDoiAi cho kết quả như trước");
  assert.ok(!/\(.+\..+\)/.test(sau), "không có tên miền trong ngoặc");
});

test("daMdDoiAi: gỡ hook cả khi sanitize/marked ném lỗi; hook bị gỡ bằng đúng hàm (truyền h)", () => {
  const P = purifyGia();
  P.sanitize = () => { throw new Error("hỏng"); };
  const x = nap({ marked: { parse: (s) => s }, DOMPurify: P });
  assert.throws(() => x.M.daMdDoiAi("a"), /hỏng/);
  assert.equal(P.hooks.length, 0);
  // hook của app khác đã có sẵn: không bị gỡ nhầm
  const P2 = purifyGia();
  const cua = () => {};
  P2.addHook("afterSanitizeAttributes", cua);
  const y = nap({ marked: { parse: (s) => s }, DOMPurify: P2 });
  y.M.daMdDoiAi("b");
  assert.deepEqual(P2.hooks.map((h) => h[1]), [cua]);
  // marked ném lỗi: vẫn không để hook
  const P3 = purifyGia();
  assert.throws(() => nap({ marked: { parse: () => { throw new Error("md"); } }, DOMPurify: P3 }).M.daMdDoiAi("x"), /md/);
  assert.equal(P3.hooks.length, 0);
});

test("daMdDoiAi: thiếu marked/DOMPurify → rơi về chữ thô đã esc (không HTML)", () => {
  const x = nap();
  const h = x.M.daMdDoiAi(BAN);
  assert.ok(!h.includes(BAN));
  assert.match(h, /&lt;img/);
});

function nutGia(href, chu_) {
  const at = { href };
  return { tagName: "A", textContent: chu_, getAttribute: (k) => (k in at ? at[k] : null), removeAttribute: (k) => { delete at[k]; }, setAttribute: (k, v) => { at[k] = v; }, at };
}
test("daHookLienKet: https → chữ (miền) + rel/target; href không phải http(s) bị bỏ; thẻ khác bỏ qua", () => {
  const { daHookLienKet } = nap().M;
  const a = nutGia("https://evil.example.com/p?q=1", "bấm vào");
  daHookLienKet(a);
  assert.equal(a.textContent, "bấm vào (evil.example.com)");
  assert.equal(a.at.rel, "noopener noreferrer");
  assert.equal(a.at.target, "_blank");
  for (const h of ["javascript:alert(1)", "ftp://a", "/tuong-doi", "", "data:text/html,x"]) {
    const b = nutGia(h, "k");
    daHookLienKet(b);
    assert.ok(!("href" in b.at), `bỏ href ${h}`);
    assert.equal(b.textContent, "k");
  }
  const c = { tagName: "P", textContent: "x" };
  daHookLienKet(c);
  assert.equal(c.textContent, "x");
});

// ---------- luồng: mở trang, hỏi lại, gửi, dừng ----------
test("daRender: vẽ bảng đội + chat; hỏi chat?agent= rồi chat/<ma>?tu=0; header POST có x-doi-ai chỉ ở POST; hẹn 0,5 s rồi 4 s khi rảnh", async () => {
  const x = nap();
  mayChu(x, { tin: [chu(1, "chào"), agentTin(2, "**xin chào**")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.deepEqual(x.goi.map((g) => g.url), ["/api/doi-ai/ban-doi", "/api/doi-ai/chat?agent=aff-radar", `/api/doi-ai/chat/${MA}?tu=0`]);
  assert.ok(x.goi.every((g) => g.method === "GET" && !g.headers["x-doi-ai"]));
  assert.match(x.phanTu("da-doi").innerHTML, /href="#\/doi-ai\/aff-radar"/);
  assert.match(x.phanTu("da-tin").innerHTML, /chào/);
  assert.match(x.phanTu("da-tin").innerHTML, /\*\*xin chào\*\*/, "không có marked/DOMPurify → chữ thô, không HTML");
  assert.equal(x.phanTu("da-o").disabled, false);
  assert.equal(x.phanTu("da-gui").disabled, false);
  assert.deepEqual(x.hen.map((h) => h.ms), [500], "vừa nhận tin → hỏi tiếp sau 0,5 s");
  await x.chayHen();
  assert.equal(x.goi.at(-1).url, `/api/doi-ai/chat/${MA}?tu=2`, "hỏi tiếp theo offset stt");
  assert.deepEqual(x.hen.map((h) => h.ms), [4000], "hết tin mới, rảnh → 4 s");
});

test("daRender: phiên đang trả lời → hỏi mỗi 1,2 s; khi xong (dang_chay → rang) làm mới trạng thái các tin cũ bằng tu=0", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "hỏi", "da_gui")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  await x.chayHen(); // hết tin mới
  assert.deepEqual(x.hen.map((h) => h.ms), [1200]);
  st.chat.trang_thai = "rang"; st.tin[0] = chu(1, "hỏi", "da_tra_loi"); st.tin.push(agentTin(2, "đáp"));
  await x.chayHen();
  await x.chayHen();
  assert.equal(x.goi.at(-1).url, `/api/doi-ai/chat/${MA}?tu=0`, "vừa xong → hỏi lại từ đầu để thấy trạng thái mới");
  assert.match(x.phanTu("da-tin").innerHTML, /đáp/);
  assert.ok(!/Đã gửi/.test(x.phanTu("da-tin").innerHTML), "nhãn Đã gửi của tin cũ đã được làm mới");
});

test("lỗi liên tiếp: 5 lần đầu giữ nhịp, sau đó lùi 4 → 8 → 16 → 32 s; thành công thì về nhịp thường; hiện câu lỗi", async () => {
  const x = nap();
  const st = mayChu(x, { tin: [chu(1, "a")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  st.loi = new Error("mạng");
  const ms = [];
  for (let i = 0; i < 9; i++) { await x.chayHen(); ms.push(x.hen[0].ms); }
  assert.deepEqual(ms.slice(0, 4), [4000, 4000, 4000, 4000]);
  assert.deepEqual(ms.slice(4), [4000, 8000, 16000, 32000, 32000]);
  assert.match(x.phanTu("da-dau").innerHTML, /Mất kết nối tới máy chủ/);
  assert.match(x.phanTu("da-dau").innerHTML, /thử lại chậm dần/);
  st.loi = null;
  await x.chayHen();
  assert.equal(x.hen[0].ms, 4000);
  assert.ok(!/Mất kết nối/.test(x.phanTu("da-dau").innerHTML));
});

test("tab ẩn = DỪNG hẳn (không hẹn lượt kế); hiện lại → visibilitychange hỏi ngay (tu=0 làm mới) và hẹn lại", async () => {
  const x = nap();
  mayChu(x, { tin: [chu(1, "a")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.equal(x.hen.length, 1);
  x.doc.visibilityState = "hidden";
  x.nghe.visibilitychange();
  assert.equal(x.hen.length, 0, "ẩn: xoá hẹn giờ");
  const n = x.goi.length;
  await lamDong();
  assert.equal(x.goi.length, n, "ẩn: không gọi gì");
  x.doc.visibilityState = "visible";
  x.nghe.visibilitychange();
  await lamDong(); await lamDong();
  assert.ok(x.goi.length > n, "hiện lại: hỏi ngay");
  assert.ok(x.goi.some((g, i) => i >= n && g.url === `/api/doi-ai/chat/${MA}?tu=0`));
  assert.equal(x.hen.length, 1, "hẹn lượt kế");
  // phản hồi về khi đang ẩn: không hẹn tiếp
  x.doc.visibilityState = "hidden";
  await x.chayHen();
  assert.equal(x.hen.length, 0);
});

test("daDung: xoá hẹn giờ, bỏ phản hồi muộn (không vẽ đè, không hẹn lại); đổi phiên (phienCT) cũng bỏ", async () => {
  const x = nap();
  mayChu(x, { tin: [chu(1, "a")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  let thaRa;
  x.fetchGia.tra = () => new Promise((r) => { thaRa = r; });
  const chay = x.chayHen();
  await lamDong();
  const html = x.phanTu("da-tin").innerHTML;
  x.M.daDung();
  assert.equal(x.hen.length, 0);
  assert.equal(x.M.t, null);
  thaRa({ status: 200, body: { ...CHAT, tin: [agentTin(2, "muộn")], den: 2 } });
  await chay;
  await lamDong();
  assert.equal(x.phanTu("da-tin").innerHTML, html, "không vẽ đè");
  assert.equal(x.hen.length, 0, "không hẹn lại");
  // đổi phiên điều hướng
  const y = nap();
  mayChu(y, { tin: [chu(1, "a")] });
  await y.M.daRender(1, "aff-radar");
  await lamDong();
  y.M.datPhien(2);
  await y.chayHen();
  assert.equal(y.hen.length, 0, "phienCT đã đổi → ngừng");
});

test("gửi tin: POST có x-doi-ai: 1, ma_bam hợp lệ, khoá chống bấm đúp, xoá ô nhập, hỏi lại ngay; tin >2000 ký tự bị chặn ở web", async () => {
  const x = nap();
  mayChu(x, { tin: [] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const o = x.phanTu("da-o");
  o.value = "  gửi thử  ";
  const a = x.M.daGuiTin(x.M.t, o.value, true);
  const b = x.M.daGuiTin(x.M.t, o.value, true); // bấm đúp
  await Promise.all([a, b]);
  await lamDong();
  const posts = x.goi.filter((g) => g.method === "POST");
  assert.equal(posts.length, 1, "chỉ một POST");
  assert.equal(posts[0].url, `/api/doi-ai/chat/${MA}/tin`);
  assert.equal(posts[0].headers["x-doi-ai"], "1");
  assert.equal(posts[0].headers["content-type"], "application/json");
  assert.equal(posts[0].body.noi_dung, "  gửi thử  ");
  assert.match(posts[0].body.ma_bam, /^[A-Za-z0-9_-]{8,64}$/);
  assert.deepEqual(Object.keys(posts[0].body).sort(), ["ma_bam", "noi_dung"], "web KHÔNG gửi boi (Worker tự đặt)");
  assert.equal(o.value, "");
  assert.match(x.phanTu("da-tin").innerHTML, /gửi thử/);
  assert.equal(x.phanTu("da-gui").disabled, false, "mở lại nút sau khi xong");
  // quá dài / rỗng
  const n = x.goi.length;
  await x.M.daGuiTin(x.M.t, "x".repeat(2001), true);
  await x.M.daGuiTin(x.M.t, "   ", true);
  assert.equal(x.goi.length, n, "không gọi mạng");
  assert.match(x.phanTu("da-tb").textContent, /quá dài/);
});

test("gửi tin lỗi: hiện câu nhan của runner (429/409), giữ nội dung ô nhập; 409 khoá → hiện nút Mở khoá", async () => {
  const x = nap();
  const st = mayChu(x, { tin: [] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const o = x.phanTu("da-o");
  o.value = "giữ lại";
  st.loi = async () => ({ status: 429, body: { ma: "doi_ai_usd_ngay", nhan: "Hết hạn mức tiền hôm nay" } });
  await x.M.daGuiTin(x.M.t, o.value, true);
  assert.equal(x.phanTu("da-tb").textContent, "Hết hạn mức tiền hôm nay");
  assert.equal(o.value, "giữ lại");
  st.loi = async () => ({ status: 409, body: { ma: "khoa_soat", nhan: "đang khoá", khoa_ly_do: "soat_cong_cu" } });
  await x.M.daGuiTin(x.M.t, o.value, true);
  assert.match(x.phanTu("da-dau").innerHTML, /data-da-act="mo-khoa"/);
  assert.match(x.phanTu("da-dau").innerHTML, /Bộ soát đã chặn/);
  assert.equal(x.phanTu("da-o").disabled, true, "khoá thì ô nhập tắt");
});

test("'Gửi lại': chỉ chủ bấm, cùng nội dung, ma_bam MỚI; không tự gửi lại", async () => {
  const x = nap();
  mayChu(x, { tin: [{ ...chu(1, "đã hỏng", "loi"), thong_tin: { boi: "nhan", trang_thai: "loi" } }] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.equal(x.goi.filter((g) => g.method === "POST").length, 0, "không tự gửi");
  const nut = { dataset: { daAct: "gui-lai", daStt: "1" } };
  await x.M.daClick({ target: { closest: () => nut } });
  await lamDong();
  const p = x.goi.filter((g) => g.method === "POST");
  assert.equal(p.length, 1);
  assert.equal(p[0].body.noi_dung, "đã hỏng");
  assert.match(p[0].body.ma_bam, /^[A-Za-z0-9_-]{8,64}$/);
});

test("Mở khoá: hộp xác nhận liệt kê MỌI lý do; từ chối → không POST; đồng ý → POST mo-khoa rồi làm mới; da_mo=false → báo", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_dong", khoa_ly_do: "con_song,soat_cong_cu" }, tin: [] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const dau = x.phanTu("da-dau").innerHTML;
  assert.match(dau, /role="alert"/);
  assert.equal((dau.match(/<li>/g) || []).length, 2, "hiện cả hai lý do");
  assert.equal(x.phanTu("da-o").disabled, true);
  const nut = { dataset: { daAct: "mo-khoa" } };
  x.datXacNhan(false);
  await x.M.daClick({ target: { closest: () => nut } });
  assert.equal(x.goi.filter((g) => g.method === "POST").length, 0);
  assert.match(x.xacNhan[0], /Tiến trình chat cũ[^]*Bộ soát/);
  x.datXacNhan(true);
  st.chat.khoa_ly_do = null; st.chat.trang_thai = "rang";
  await x.M.daClick({ target: { closest: () => nut } });
  await lamDong();
  const p = x.goi.filter((g) => g.method === "POST");
  assert.deepEqual(p.map((g) => g.url), [`/api/doi-ai/chat/${MA}/mo-khoa`]);
  assert.ok(!/role="alert"/.test(x.phanTu("da-dau").innerHTML), "đã hết khoá");
  assert.equal(x.phanTu("da-o").disabled, false);
});

test("Dừng (nút + Esc), Đóng, Cuộc chat mới: đúng tuyến; Enter gửi, Shift+Enter không", async () => {
  const x = nap();
  mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "a", "da_gui")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.match(x.phanTu("da-dau").innerHTML, /data-da-act="dung"/);
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "dung" } }) } });
  await x.M.daPhim({ target: { id: "da-o", value: "" }, key: "Escape", preventDefault() {} });
  await lamDong();
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "dong" } }) } });
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "moi" } }) } });
  await lamDong();
  const p = x.goi.filter((g) => g.method === "POST");
  assert.deepEqual(p.map((g) => g.url), [`/api/doi-ai/chat/${MA}/dung`, `/api/doi-ai/chat/${MA}/dung`, `/api/doi-ai/chat/${MA}/dong`, "/api/doi-ai/chat"]);
  assert.equal(p[3].body.agent, "aff-radar");
  assert.equal(p[3].body.moi, true, "'Cuộc chat mới' ép tạo mới");
  assert.match(p[3].body.ma_bam, /^[A-Za-z0-9_-]{8,64}$/);
  // Enter / Shift+Enter
  const n = x.goi.length;
  let chan = 0;
  await x.M.daPhim({ target: { id: "da-o", value: "" }, key: "Enter", shiftKey: true, preventDefault() { chan++; } });
  assert.equal(chan, 0);
  assert.equal(x.goi.length, n);
});

test("đổi model: xác nhận → POST agent/<mã>/mo-hinh rồi POST chat moi:true; huỷ xác nhận → không gọi gì", async () => {
  const x = nap();
  mayChu(x, { tin: [] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  x.datXacNhan(false);
  const n = x.goi.length;
  x.M.daDoi({ target: { id: "da-mh", value: "claude-sonnet-5-5" } });
  await lamDong();
  assert.equal(x.goi.length, n);
  x.datXacNhan(true);
  x.M.daDoi({ target: { id: "da-mh", value: "claude-sonnet-5-5" } });
  await lamDong(); await lamDong();
  const p = x.goi.filter((g) => g.method === "POST");
  assert.deepEqual(p.map((g) => g.url), ["/api/doi-ai/agent/aff-radar/mo-hinh", "/api/doi-ai/chat"]);
  assert.deepEqual(p[0].body, { mo_hinh: "claude-sonnet-5-5" });
  assert.equal(p[1].body.moi, true);
  x.M.daDoi({ target: { id: "khac", value: "x" } }); // phần tử khác: bỏ qua
});

test("chưa có cuộc chat: nút 'Bắt đầu chat' (POST chat không ép mới), ô nhập tắt; không tự tạo cuộc chat khi chỉ xem", async () => {
  const x = nap();
  const st = mayChu(x, { tin: [] });
  st.chat = null;
  x.fetchGia.tra = async (r) => {
    const u = r.url.replace("/api/doi-ai/", "");
    if (u === "ban-doi") return { status: 200, body: BANG };
    if (u.startsWith("chat?agent=")) return { status: 200, body: { chat: null } };
    if (u === "chat") return { status: 201, body: { ma: MA, moi: true } };
    return { status: 200, body: { ...CHAT, tin: [], den: 0 } };
  };
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.equal(x.goi.filter((g) => g.method === "POST").length, 0, "chỉ xem không tạo");
  assert.match(x.phanTu("da-dau").innerHTML, /data-da-act="bat-dau"/);
  assert.equal(x.phanTu("da-o").disabled, true);
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "bat-dau" } }) } });
  await lamDong();
  const p = x.goi.find((g) => g.method === "POST");
  assert.equal(p.url, "/api/doi-ai/chat");
  assert.ok(!("moi" in p.body));
  assert.equal(x.M.t.ma, MA);
  assert.equal(x.phanTu("da-o").disabled, false);
});

test("không chọn agent (#/doi-ai): chỉ bảng đội, không gọi chat, hẹn làm mới bảng đội 15 s; mã agent không có trong danh bạ → về #/doi-ai", async () => {
  const x = nap();
  mayChu(x);
  await x.M.daRender(1, "");
  await lamDong();
  assert.deepEqual(x.goi.map((g) => g.url), ["/api/doi-ai/ban-doi"]);
  assert.match(x.phanTu("da-dau").innerHTML, /Chọn một agent/);
  assert.deepEqual(x.hen.map((h) => h.ms), [15000]);
  const y = nap();
  mayChu(y);
  await y.M.daRender(1, "khong-co");
  assert.deepEqual(y.goi.filter((g) => g.replace).map((g) => g.replace), ["#/doi-ai"]);
  assert.ok(!y.goi.some((g) => g.url && g.url.startsWith("/api/doi-ai/chat")));
});

test("lỗi tải: 503 {tat:true} → câu 'đang tắt'; 403 → câu lỗi của Worker; không ném ra ngoài", async () => {
  const x = nap();
  mayChu(x, { loi: async () => ({ status: 503, body: { tat: true } }) });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.match(x.phanTu("da-doi").innerHTML, /Đội AI đang tắt trên máy nhà/);
  const y = nap();
  mayChu(y, { loi: async () => ({ status: 403, body: { loi: "Không có quyền" } }) });
  await y.M.daRender(1, "");
  assert.match(y.phanTu("da-doi").innerHTML, /Không có quyền/);
});

test("tin nhắn độc hại từ agent qua markdown: dùng daMdDoiAi (không HTML thô khi thiếu thư viện); tin chủ luôn là text", async () => {
  const x = nap();
  mayChu(x, { tin: [chu(1, BAN), agentTin(2, BAN)] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const h = x.phanTu("da-tin").innerHTML;
  assert.ok(!h.includes(BAN));
  assert.equal((h.match(/&lt;img src=x onerror=alert\(1\)&gt;/g) || []).length, 2);
});

// ---------- DA-R1: làm mới tin chủ chưa chốt, quyền chat, 409 khi mở cuộc mới, ma_bam, 429 nhanh_qua ----------
const urlsHoi = (x) => x.goi.filter((g) => g.method === "GET" && g.url.includes(`/chat/${MA}?tu=`)).map((g) => g.url.split("?tu=")[1]);

test("P2-1: tin chủ cho_tra_loi → da_tra_loi/loi được làm mới khi phiên VẪN dang_chay (không cần đóng); tu = ngay trước tin chưa chốt cũ nhất, không tu=0 cả lịch sử", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "cũ", "da_tra_loi"), chu(2, "hỏi", "cho_tra_loi"), chu(3, "hỏi 2", "da_gui")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  assert.match(x.phanTu("da-tin").innerHTML, /Đang chờ/);
  st.tin[1] = chu(2, "hỏi", "da_tra_loi");
  st.tin[2] = { ...chu(3, "hỏi 2", "loi"), thong_tin: { boi: "nhan", trang_thai: "loi" } };
  assert.equal(st.chat.trang_thai, "dang_chay");
  for (let i = 0; i < 3; i++) await x.chayHen();
  const u = urlsHoi(x);
  assert.equal(u.at(-1), "1", "làm mới từ ngay trước tin chưa chốt cũ nhất (stt 2 → tu=1)");
  assert.ok(u.slice(1).every((v) => v !== "0"), "không tải lại cả lịch sử");
  const h = x.phanTu("da-tin").innerHTML;
  assert.match(h, /data-da-act="gui-lai" data-da-stt="3"/, "tin loi hiện nút Gửi lại dù chat vẫn dang_chay");
  assert.ok(!/Đang chờ|Đã gửi/.test(h), "nhãn chờ đã cập nhật");
  assert.equal(x.M.t.chat.trang_thai, "dang_chay");
});

test("P2-1: còn tin chưa chốt → poll 1,2 s và chỉ làm mới mỗi 3 lượt; tất cả đã chốt → poll chậm 4 s", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "hỏi", "cho_tra_loi")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  await x.chayHen(); // lượt 1
  assert.deepEqual(x.hen.map((h) => h.ms), [1200]);
  await x.chayHen(); // lượt 2
  assert.equal(urlsHoi(x).at(-1), "1", "chưa tới kỳ làm mới");
  st.tin[0] = chu(1, "hỏi", "da_tra_loi");
  await x.chayHen(); // lượt 3: làm mới
  assert.equal(urlsHoi(x).at(-1), "0");
  assert.ok(!/Đang chờ/.test(x.phanTu("da-tin").innerHTML));
  st.chat.trang_thai = "rang";
  await x.chayHen();
  assert.deepEqual(x.hen.map((h) => h.ms), [4000], "mọi tin chủ đã chốt + chat rảnh → 4 s");
});

const bangQuyen = (quyen) => ({ ...BANG, agents: [{ ...AGENTS[0], quyen }, ...AGENTS.slice(1)] });
function chuaCoChat(x, q) {
  mayChu(x);
  const goc = x.fetchGia.tra;
  x.fetchGia.tra = async (r) => (r.url.endsWith("/ban-doi") ? { status: 200, body: bangQuyen(q) }
    : r.url.includes("chat?agent=") ? { status: 200, body: { chat: null } } : goc(r));
}

test("P2-2: quyen=0 hoặc null → nút 'Bắt đầu chat' vô hiệu kèm lời 'chưa cấp quyền chat', bấm không POST; quyen=1/2 hoặc thiếu trường → dùng được", async () => {
  for (const q of [0, null]) {
    const x = nap();
    chuaCoChat(x, q);
    await x.M.daRender(1, "aff-radar");
    await lamDong();
    const dau = x.phanTu("da-dau").innerHTML;
    assert.match(dau, /data-da-act="bat-dau" disabled/);
    assert.match(dau, /Chưa cấp quyền chat/);
    await x.M.daClick({ target: { closest: () => ({ disabled: true, dataset: { daAct: "bat-dau" } }) } });
    await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "bat-dau" } }) } }); // kể cả khi sự kiện lọt qua
    assert.equal(x.goi.filter((g) => g.method === "POST").length, 0);
  }
  for (const q of [1, 2, undefined]) {
    const x = nap();
    chuaCoChat(x, q);
    await x.M.daRender(1, "aff-radar");
    await lamDong();
    assert.ok(!/bat-dau" disabled/.test(x.phanTu("da-dau").innerHTML), `quyen=${q}`);
  }
});

test("P2-2: 409 khong_cap_quyen → hiện câu nhan, không coi là khoá, không console.error, không đổi cuộc chat", async () => {
  const x = nap();
  chuaCoChat(x, 1);
  const goc = x.fetchGia.tra;
  x.fetchGia.tra = async (r) => (r.method === "POST" ? { status: 409, body: { ma: "khong_cap_quyen", nhan: "agent chưa được cấp chat" } } : goc(r));
  const loiCu = console.error; let nLoi = 0; console.error = () => { nLoi++; };
  try {
    await x.M.daRender(1, "aff-radar");
    await lamDong();
    await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "bat-dau" } }) } });
    await lamDong();
  } finally { console.error = loiCu; }
  assert.equal(x.phanTu("da-tb").textContent, "agent chưa được cấp chat");
  assert.equal(nLoi, 0);
  assert.equal(x.M.t.ma, "");
  assert.ok(!/role="alert"/.test(x.phanTu("da-dau").innerHTML), "không hiện khối khoá");
});

test("P1-1: 'Cuộc chat mới' chỉ POST chat moi:true (web không tự đóng cuộc cũ); 409 con_tin_cho/khoá → hiện nhan, GIỮ cuộc chat cũ; thành công → sang cuộc mới", async () => {
  const x = nap();
  mayChu(x, { tin: [chu(1, "a")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const goc = x.fetchGia.tra;
  x.fetchGia.tra = async (r) => (r.method === "POST" && r.url.endsWith("/chat")
    ? { status: 409, body: { ma: "con_tin_cho", nhan: "còn tin chưa được trả lời" } } : goc(r));
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "moi" } }) } });
  await lamDong();
  assert.equal(x.phanTu("da-tb").textContent, "còn tin chưa được trả lời");
  assert.equal(x.M.t.ma, MA, "không chuyển cuộc chat");
  assert.match(x.phanTu("da-tin").innerHTML, /da-chu/, "lịch sử cuộc cũ còn nguyên");
  x.fetchGia.tra = async (r) => (r.method === "POST" && r.url.endsWith("/chat")
    ? { status: 409, body: { ma: "khoa_soat", nhan: "đang khoá", khoa_ly_do: "soat_cong_cu" } } : goc(r));
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "moi" } }) } });
  await lamDong();
  assert.equal(x.phanTu("da-tb").textContent, "đang khoá");
  assert.equal(x.M.t.ma, MA);
  x.fetchGia.tra = goc;
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "moi" } }) } });
  await lamDong();
  assert.equal(x.M.t.ma, "fedcba9876543210", "thành công → sang cuộc mới");
  assert.deepEqual(x.goi.filter((g) => g.method === "POST" && !g.url.endsWith("/chat")), [], "web không gọi dong/dung thủ công");
});

test("P1-1: câu confirm đổi mô hình nói rõ runner đóng cuộc cũ và có thể từ chối khi còn tin chờ/bị khoá", async () => {
  const x = nap();
  mayChu(x, { tin: [] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  x.M.daDoi({ target: { id: "da-mh", value: "claude-sonnet-5-5" } });
  assert.match(x.xacNhan.at(-1), /đóng cuộc chat hiện tại/);
  assert.match(x.xacNhan.at(-1), /còn tin chưa được trả lời hoặc đang bị khoá/);
});

test("P3-2: lỗi mạng mơ hồ (0/502/504) → gửi lại cùng nội dung GIỮ ma_bam; sau xác nhận hoặc đổi nội dung → ma_bam mới; từ chối rõ ràng (4xx) → ma_bam mới", async () => {
  for (const loi of [new Error("mạng"), ...[500, 502, 503, 504].map((status) => async () => ({ status, body: {} }))]) {
    const x = nap();
    const st = mayChu(x, { tin: [] });
    await x.M.daRender(1, "aff-radar");
    await lamDong();
    st.loi = loi;
    await x.M.daGuiTin(x.M.t, "nội dung", true);
    await x.M.daGuiTin(x.M.t, "nội dung", true);
    st.loi = null;
    await x.M.daGuiTin(x.M.t, "nội dung", true);
    await lamDong();
    await x.M.daGuiTin(x.M.t, "nội dung", true); // tin trước đã xác nhận → mã mới
    const mb = x.goi.filter((g) => g.method === "POST" && g.url.endsWith("/tin")).map((g) => g.body.ma_bam);
    assert.equal(mb.length, 4);
    assert.equal(mb[0], mb[1], "gửi lại sau lỗi mơ hồ: cùng ma_bam");
    assert.equal(mb[1], mb[2]);
    assert.notEqual(mb[2], mb[3], "đã xác nhận → ma_bam mới");
  }
  const y = nap();
  const st = mayChu(y, { tin: [] });
  await y.M.daRender(1, "aff-radar");
  await lamDong();
  st.loi = new Error("mạng");
  await y.M.daGuiTin(y.M.t, "một", true);
  await y.M.daGuiTin(y.M.t, "hai", true);
  await y.M.daGuiTin(y.M.t, "hai", true);
  st.loi = async () => ({ status: 429, body: { ma: "han_muc", nhan: "hết hạn mức" } });
  await y.M.daGuiTin(y.M.t, "hai", true);
  await y.M.daGuiTin(y.M.t, "hai", true);
  const mb = y.goi.filter((g) => g.method === "POST").map((g) => g.body.ma_bam);
  assert.notEqual(mb[0], mb[1], "nội dung đổi → mã mới");
  assert.equal(mb[1], mb[2], "vẫn cùng nội dung sau lỗi mơ hồ");
  assert.notEqual(mb[3], mb[4], "429 là từ chối rõ ràng → mã mới cho lần sau");
});

test("P3-2: 'Gửi lại' tin loi luôn dùng ma_bam MỚI dù ma_bam của lần gửi lỗi mạng còn được giữ", async () => {
  const x = nap();
  const st = mayChu(x, { tin: [{ ...chu(1, "hỏng", "loi"), thong_tin: { boi: "nhan", trang_thai: "loi" } }] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  st.loi = new Error("mạng");
  await x.M.daGuiTin(x.M.t, "hỏng", true);
  st.loi = null;
  await x.M.daClick({ target: { closest: () => ({ dataset: { daAct: "gui-lai", daStt: "1" } }) } });
  await lamDong();
  const mb = x.goi.filter((g) => g.method === "POST").map((g) => g.body.ma_bam);
  assert.equal(mb.length, 2);
  assert.notEqual(mb[0], mb[1]);
});

test("P3-3: 429 nhanh_qua khi poll (hai tab) → lùi im lặng: không đếm lỗi, không hiện câu lỗi, hẹn lại chậm hơn; 429 khác vẫn đếm lỗi", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "a", "da_tra_loi")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  st.loi = async () => ({ status: 429, body: { ma: "nhanh_qua", nhan: "hỏi quá nhanh" } });
  for (let i = 0; i < 8; i++) {
    await x.chayHen();
    assert.ok(x.hen[0].ms >= 3000, "lùi, không dồn dập");
    assert.ok(x.hen[0].ms <= 4000, "không lùi theo bậc thang lỗi");
  }
  assert.equal(x.M.t.loiLienTiep, 0);
  assert.equal(x.M.t.loiChu, "");
  assert.ok(!/hỏi quá nhanh|thử lại chậm dần/.test(x.phanTu("da-dau").innerHTML));
  st.loi = null;
  await x.chayHen();
  assert.equal(x.hen[0].ms, 1200, "hết nghẽn → về nhịp thường (đang trả lời)");
  st.loi = async () => ({ status: 429, body: { ma: "han_muc", nhan: "hết hạn mức" } });
  await x.chayHen();
  assert.equal(x.M.t.loiLienTiep, 1, "429 khác nhanh_qua vẫn là lỗi");
});

// ---------- Phiếu sửa cuối: lùi nhịp làm mới tin kẹt, ma_bam với 5xx, 503 doi_ai_db, cuoc_chat_da_thay ----------
test("P2-2: tin chủ kẹt cho_tra_loi → nhịp lùi dần 1,2 → 2,4 → 4 → 8 s và có trần; có tin mới → nhịp nhanh trở lại rồi về 1,2 s", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "hỏi", "cho_tra_loi")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const ms = [];
  for (let i = 0; i < 20; i++) { await x.chayHen(); ms.push(x.hen[0].ms); }
  assert.equal(ms[0], 1200);
  for (let i = 1; i < ms.length; i++) assert.ok(ms[i] >= ms[i - 1], `không giảm giữa chừng: ${ms}`);
  assert.deepEqual([...new Set(ms)], [1200, 2400, 4000, 8000], "bậc thang có trần 8 s");
  assert.equal(ms.at(-1), 8000);
  st.tin.push(agentTin(2, "đang trả lời"));
  await x.chayHen();
  assert.equal(x.hen[0].ms, 500, "có tin mới → hỏi nhanh");
  await x.chayHen();
  assert.equal(x.hen[0].ms, 1200, "nhịp trở lại 1,2 s");
});

test("P2-2: trạng thái tin kẹt đổi (vẫn chưa chốt) → đặt lại bậc lùi nhịp", async () => {
  const x = nap();
  const st = mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "a", "cho_tra_loi")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  for (let i = 0; i < 12; i++) await x.chayHen();
  assert.ok(x.hen[0].ms >= 4000);
  st.tin[0] = chu(1, "a", "da_gui");
  for (let i = 0; i < 3; i++) await x.chayHen(); // tới kỳ làm mới kế → thấy đổi
  assert.equal(x.hen[0].ms, 1200);
});

test("P2-2: mỗi lần làm mới chỉ tải ≤ 100 tin cuối (tin chưa chốt cũ ở đầu lịch sử dài không kéo cả lịch sử)", async () => {
  const x = nap();
  const tin = Array.from({ length: 300 }, (_, i) => chu(i + 1, `t${i}`, i === 0 ? "cho_tra_loi" : "da_tra_loi"));
  mayChu(x, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  for (let i = 0; i < 3; i++) await x.chayHen();
  assert.equal(urlsHoi(x).at(-1), "200", "làm mới từ stt 200, không phải tu=0");
});

test("P2-2: chat đang khoá + tin kẹt → không hỏi dày (≥ 4 s); tab ẩn → không hẹn gì", async () => {
  const x = nap();
  mayChu(x, { chat: { ...CHAT, khoa_ly_do: "soat_cong_cu" }, tin: [chu(1, "a", "cho_tra_loi")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  for (let i = 0; i < 10; i++) { await x.chayHen(); assert.ok(x.hen[0].ms >= 4000, `lượt ${i}: ${x.hen[0].ms}`); }
  const y = nap({ hien: "hidden" });
  mayChu(y, { chat: { ...CHAT, trang_thai: "dang_chay" }, tin: [chu(1, "a", "cho_tra_loi")] });
  await y.M.daRender(1, "aff-radar");
  await lamDong();
  assert.equal(y.hen.length, 0);
});

test("P3-3: 5xx (500/503) và status 0 GIỮ ma_bam; 4xx rõ ràng (409 có ma, 400) → ma_bam mới", async () => {
  const ca = [[async () => ({ status: 500, body: { loi: "loi_noi_bo" } }), true], [async () => ({ status: 503, body: { ma: "doi_ai_db" } }), true],
    [new Error("mạng"), true], [async () => ({ status: 409, body: { ma: "con_tin_cho", nhan: "x" } }), false], [async () => ({ status: 400, body: {} }), false]];
  for (const [loi, giu] of ca) {
    const x = nap();
    const st = mayChu(x, { tin: [] });
    await x.M.daRender(1, "aff-radar");
    await lamDong();
    st.loi = loi;
    await x.M.daGuiTin(x.M.t, "nd", true);
    await x.M.daGuiTin(x.M.t, "nd", true);
    const mb = x.goi.filter((g) => g.method === "POST").map((g) => g.body.ma_bam);
    assert.equal(mb.length, 2);
    if (giu) assert.equal(mb[0], mb[1]); else assert.notEqual(mb[0], mb[1]);
  }
});

test("P3: 503 doi_ai_db → câu tiếng Việt rõ ràng, không lộ chuỗi thô", async () => {
  for (const body of [{ ma: "doi_ai_db" }, { loi: "doi_ai_db" }, { ma: "doi_ai_db", nhan: "doi_ai_db" }]) {
    const y = nap();
    mayChu(y, { loi: async () => ({ status: 503, body }) });
    await y.M.daRender(1, "");
    assert.match(y.phanTu("da-doi").innerHTML, /Kho trò chuyện Đội AI tạm hỏng trên máy nhà \(doi_ai_db\)\. Thử lại sau hoặc báo trưởng phòng/);
  }
});

test("409 cuoc_chat_da_thay: hiện nhan rồi chuyển sang cuộc chat gần nhất (GET chat?agent=), giữ nội dung ô nhập, không tự gửi lại", async () => {
  const x = nap();
  const st = mayChu(x, { tin: [chu(1, "a")] });
  await x.M.daRender(1, "aff-radar");
  await lamDong();
  const MOI = "fedcba9876543210";
  const goc = x.fetchGia.tra;
  x.fetchGia.tra = async (r) => {
    if (r.method === "POST" && r.url.endsWith("/tin")) return { status: 409, body: { ma: "cuoc_chat_da_thay", nhan: "cuộc chat đã được thay bằng cuộc mới" } };
    if (r.url.includes("chat?agent=")) return { status: 200, body: { chat: { ...st.chat, ma: MOI } } };
    if (r.url.includes(`/chat/${MOI}?tu=`)) return { status: 200, body: { ...st.chat, ma: MOI, tin: [], den: 0 } };
    return goc(r);
  };
  const o = x.phanTu("da-o");
  o.value = "nhắn tiếp";
  await x.M.daGuiTin(x.M.t, "nhắn tiếp", true);
  await lamDong();
  assert.equal(x.phanTu("da-tb").textContent, "cuộc chat đã được thay bằng cuộc mới");
  assert.equal(x.M.t.ma, MOI, "đã chuyển sang cuộc chat mới");
  assert.ok(x.goi.some((g) => g.url === "/api/doi-ai/chat?agent=aff-radar" && g.method === "GET"));
  assert.equal(o.value, "nhắn tiếp", "không xoá nội dung ô nhập");
  assert.equal(x.goi.filter((g) => g.method === "POST").length, 1, "không tự gửi lại");
});
