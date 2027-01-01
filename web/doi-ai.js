// Tab "🤖 Đội AI" (#/doi-ai, #/doi-ai/<mã agent>) — docs/doi-ai.md §5.1, §5.2, §7.5, §9 (phiếu DA-W3).
// Bảng đội (trái) + khung chat (phải). Mọi gọi API qua Worker /api/doi-ai/* (chỉ chủ kho; POST có header x-doi-ai: 1).
// "Stream" bằng hỏi lại GET chat/<ma>?tu=<stt> (không SSE): 1,2 s khi đang trả lời, 4 s khi rảnh, tab ẩn = DỪNG, hiện lại = hỏi ngay.
// An toàn: tin chủ + mọi trường dữ liệu qua esc (text thuần); markdown của agent qua DOMPurify allowlist (daMdDoiAi); không inline handler (CSP).
// Dùng của app.js/khung.js lúc chạy: $, esc, phienCT, openLogin. Được gọi từ khung.js (daRender, daDung) qua typeof.
// Mọi tên cấp đỉnh bắt đầu "da" (menu-web.test.mjs P2-7 TIEN_TO).

const DA_HEN_BAN_MS = 1200;            // đang trả lời
const DA_HEN_RANH_MS = 4000;           // rảnh
const DA_HEN_NHANH_MS = 500;           // vừa nhận tin mới: hỏi tiếp ngay (runner chặn 3 request/giây mỗi cuộc chat)
const DA_HEN_LUI_MS = [4000, 8000, 16000, 32000]; // sau 5 lần lỗi liên tiếp
const DA_LOI_TOI_DA = 5;
const DA_HEN_LUI_429_MS = 3000;        // runner báo "nhanh_qua" (hai tab cùng hỏi): lùi im lặng, không đếm lỗi
const DA_CHU_KY_LAM_MOI = 3;           // cứ 3 lượt hỏi thì làm mới trạng thái tin chủ chưa chốt (~3,6 s khi đang bận)
const DA_GIONG_N = 2;                  // sau chừng này lần làm mới liền mà trạng thái không đổi thì lùi nhịp
const DA_NHIP_TREO_MS = [2400, 4000, 8000]; // 1,2 s → 2,4 → 4 → 8 s (trần) khi tin chủ kẹt chưa chốt
const DA_LAM_MOI_TIN_TOI_DA = 100;     // mỗi lần làm mới chỉ tải ≤ ngần này tin cuối
const DA_TT_CHUA_CHOT = ["cho_tra_loi", "da_gui"];
const DA_HEN_BAN_DOI_MS = 15000;       // làm mới bảng đội
const DA_TIN_TOI_DA = 2000;            // khớp NOI_DUNG_TOI_DA của Worker
const DA_CAU_DB = "Kho trò chuyện Đội AI tạm hỏng trên máy nhà (doi_ai_db). Thử lại sau hoặc báo trưởng phòng";
const DA_RE_MA_AGENT = /^[a-z0-9-]{1,40}$/;
const DA_RE_MA_CHAT = /^[a-f0-9]{16}$/;
const DA_RE_UID = /^\d{19}$/;
const DA_TT_AGENT = { ranh: "Rảnh", ban: "Bận", cho_chu: "Chờ chủ", xep_hang: "Xếp hàng" };
const DA_TT_CHAT = { rang: "Sẵn sàng", dang_chay: "Đang trả lời…", dang_dong: "Đang đóng", dong: "Đã đóng" };
const DA_TT_TIN = { cho_tra_loi: "Đang chờ", da_gui: "Đã gửi", da_tra_loi: "", huy: "Đã huỷ", loi: "Lỗi", het_han: "Hết hạn" };
const DA_TIN_GUI_LAI = new Set(["loi", "huy", "het_han"]);
const DA_LY_DO_KHOA = {
  soat_cong_cu: "Bộ soát đã chặn một công cụ ngoài danh sách cho phép",
  con_song: "Tiến trình chat cũ có thể còn chạy sau khi runner khởi động lại",
};
// Allowlist markdown của agent (§7.5): không danh sách cấm, cấu hình truyền theo từng lời gọi (không setConfig toàn cục).
const DA_MD_TAGS = ["p", "br", "strong", "em", "code", "pre", "ul", "ol", "li", "h3", "h4", "blockquote", "a"];
const DA_MD_ATTR = ["href"];
const DA_MD_URI = /^https?:/i;

let daLuot = 0;      // tăng mỗi lần daDung: bỏ mọi phản hồi muộn
let daHen = 0;       // id hẹn giờ hỏi lại
let daT = null;      // trạng thái trang đang mở

// ---------- thuần (không đụng DOM thật) ----------
// --- doi-ai-thuan start ---
const daMaAgent = (id) => (typeof id === "string" && DA_RE_MA_AGENT.test(id) ? id : "");
const daObj = (v) => (v !== null && typeof v === "object" && !Array.isArray(v) ? v : {});
const daMang = (v) => (Array.isArray(v) ? v : []);

// Hook gắn vào DOMPurify CHỈ trong lúc sanitize (daMdDoiAi): thêm tên miền thật sau chữ liên kết, rel/target; href không phải http(s) → bỏ.
function daHookLienKet(nut) {
  if (!nut || nut.tagName !== "A") return;
  const href = nut.getAttribute("href") || "";
  let mien = "";
  try {
    const u = new URL(href);
    if (u.protocol === "https:" || u.protocol === "http:") mien = u.hostname;
  } catch { /* href sai dạng: coi như không có miền */ }
  if (!mien) { nut.removeAttribute("href"); return; }
  nut.textContent = `${nut.textContent} (${mien})`;
  nut.setAttribute("rel", "noopener noreferrer");
  nut.setAttribute("target", "_blank");
}

// §7.5: hook addHook → try sanitize → finally removeHook(đúng hook của ta). KHÔNG setConfig; không để hook sót cho app.js/viec.js.
function daMdDoiAi(s) {
  const chu = String(s ?? "");
  if (typeof marked === "undefined" || typeof DOMPurify === "undefined") return `<p class="da-tho">${esc(chu)}</p>`;
  const h = daHookLienKet;
  DOMPurify.addHook("afterSanitizeAttributes", h);
  try {
    return DOMPurify.sanitize(marked.parse(chu), { ALLOWED_TAGS: DA_MD_TAGS, ALLOWED_ATTR: DA_MD_ATTR, ALLOWED_URI_REGEXP: DA_MD_URI });
  } finally {
    DOMPurify.removeHook("afterSanitizeAttributes", h);
  }
}

// Mã chống trùng tin: khớp ^[A-Za-z0-9_-]{8,64}$ của Worker.
function daMaBam() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `b${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
}

function daNhanLoi(j, status) {
  const b = daObj(j);
  if (b.tat) return `Đội AI đang tắt trên máy nhà${typeof b.ly_do === "string" && b.ly_do ? `: ${b.ly_do}` : ""}`;
  if (b.ma === "doi_ai_db" || b.loi === "doi_ai_db" || b.nhan === "doi_ai_db") return DA_CAU_DB;
  if (typeof b.nhan === "string" && b.nhan) return b.nhan;
  if (typeof b.loi === "string" && b.loi) return b.loi;
  return `Lỗi ${status}`;
}

// khoa_ly_do: null hoặc chuỗi mã ngăn bởi dấu phẩy (§4.2). Trả danh sách câu tiếng Việt (mã lạ → "Khoá khác").
function daLyDoKhoa(s) {
  if (typeof s !== "string" || !s) return [];
  return s.split(",").map((m) => m.trim()).filter(Boolean).map((m) => (Object.hasOwn(DA_LY_DO_KHOA, m) ? DA_LY_DO_KHOA[m] : "Khoá khác"));
}

function daNhomAgent(a) {
  const p = typeof a.phong === "string" && a.phong && a.phong !== "?" ? a.phong : "";
  if (p) return p;
  return typeof a.vai_tro === "string" && a.vai_tro.startsWith("Trưởng phòng") ? "Trưởng phòng" : "Khác";
}

// Bảng đội: nhóm theo phòng, chấm trạng thái, việc gần nhất. `ma` = agent đang chọn.
function daDoiHtml(agents, ma) {
  const ds = daMang(agents).filter((a) => a && typeof a === "object" && typeof a.ma === "string");
  if (!ds.length) return `<p class="muted small">Chưa có agent nào.</p>`;
  const nhom = new Map();
  for (const a of ds) {
    const k = daNhomAgent(a);
    if (!nhom.has(k)) nhom.set(k, []);
    nhom.get(k).push(a);
  }
  let h = "";
  for (const [ten, mang] of nhom) {
    h += `<div class="da-nhom"><h3 class="da-nhom-ten">${esc(ten)}</h3>`;
    for (const a of mang) {
      const tt = Object.hasOwn(DA_TT_AGENT, a.trang_thai) ? a.trang_thai : "ranh";
      const gan = daObj(a.viec_gan_nhat);
      const ganChu = typeof gan.loai === "string" && gan.loai
        ? `<span class="da-ag-gan small muted">${esc(gan.loai)}${typeof gan.tom_tat === "string" && gan.tom_tat ? `: ${esc(gan.tom_tat)}` : ""}</span>` : "";
      const noi = `<span class="da-cham da-cham-${tt}" aria-hidden="true"></span>`
        + `<span class="da-ag-ten">${esc(a.ten_hien || a.ma)}</span><span class="da-ag-tt small muted">${esc(DA_TT_AGENT[tt])}</span>${ganChu}`;
      h += DA_RE_MA_AGENT.test(a.ma)
        ? `<a class="da-ag${a.ma === ma ? " on" : ""}" href="#/doi-ai/${esc(a.ma)}" data-da-ma="${esc(a.ma)}"${a.ma === ma ? ` aria-current="true"` : ""}>${noi}</a>`
        : `<span class="da-ag">${noi}</span>`;
    }
    h += `</div>`;
  }
  return h;
}

// Ô chọn model: mục chua_cam bị disabled.
function daModelHtml(mhs, chon) {
  const ds = daMang(mhs).filter((m) => m && typeof m === "object" && typeof m.id === "string");
  return `<select id="da-mh" class="da-mh" aria-label="Mô hình">${ds.map((m) =>
    `<option value="${esc(m.id)}"${m.id === chon ? " selected" : ""}${m.trang_thai === "san_sang" ? "" : " disabled"}>${esc(m.ten || m.id)}</option>`).join("")}</select>`;
}

// Một thẻ đề xuất việc (chỉ-xem, §7.1): loại, ĐỦ tham số, lý do, khoá chủ phải chọn tay, liên kết tới trang giao việc có sẵn.
function daDeXuatHtml(t) {
  const tt = daObj(t.thong_tin);
  const loai = typeof tt.loai_viec === "string" ? tt.loai_viec : "";
  const ts = daObj(tt.tham_so);
  const cap = Object.entries(ts).map(([k, v]) =>
    `<dt>${esc(k)}</dt><dd>${esc(typeof v === "string" ? v : JSON.stringify(v))}</dd>`).join("");
  const bo = daMang(tt.khoa_bo).filter((k) => typeof k === "string");
  const uid = typeof ts.uid === "string" && DA_RE_UID.test(ts.uid) ? ts.uid : "";
  const lk = uid ? `<a href="#/sp/${esc(uid)}">Mở sản phẩm để giao việc</a>` : `<a href="#/may-nha">Mở trang giao việc (Máy nhà)</a>`;
  return `<div class="da-t da-dx" data-stt="${esc(t.stt)}"><div class="da-t-ten">📌 Đề xuất việc: <code>${esc(loai)}</code></div>`
    + (cap ? `<dl class="da-dx-ts">${cap}</dl>` : "")
    + (typeof tt.ly_do === "string" && tt.ly_do ? `<p class="small">Lý do: ${esc(tt.ly_do)}</p>` : "")
    + (bo.length ? `<p class="small muted">Chọn tay: ${bo.map(esc).join(", ")}</p>` : "")
    + `<p class="small muted">Chỉ để xem — chat không tự giao việc. ${lk}</p></div>`;
}

function daTinMotHtml(t) {
  const nd = String(t.noi_dung ?? "");
  const tt = daObj(t.thong_tin);
  if (t.vai === "chu") {
    const st = typeof tt.trang_thai === "string" ? tt.trang_thai : "";
    const nhan = Object.hasOwn(DA_TT_TIN, st) ? DA_TT_TIN[st] : "";
    const lai = DA_TIN_GUI_LAI.has(st) ? ` <button type="button" class="btn sm ghost" data-da-act="gui-lai" data-da-stt="${esc(t.stt)}">Gửi lại</button>` : "";
    return `<div class="da-t da-chu" data-stt="${esc(t.stt)}"><div class="da-t-ten">${esc(typeof tt.boi === "string" && tt.boi ? tt.boi : "Chủ kho")}`
      + `${nhan ? ` <span class="da-nhan da-nhan-${esc(st)}">${esc(nhan)}</span>` : ""}${lai}</div><div class="da-t-nd da-tho">${esc(nd)}</div></div>`;
  }
  if (t.vai === "agent" && t.loai === "de_xuat_viec") return daDeXuatHtml(t);
  if (t.vai === "agent" && t.loai === "van_ban") {
    return `<div class="da-t da-agent" data-stt="${esc(t.stt)}"><div class="da-t-nd da-md">${daMdDoiAi(nd)}</div></div>`;
  }
  const loi = t.loai === "loi";
  return `<div class="da-t da-ht${loi ? " da-loi" : ""}" data-stt="${esc(t.stt)}">${loi ? "⚠ " : ""}${esc(nd)}</div>`;
}

// Danh sách tin theo stt tăng dần. `tin` là Map stt → tin.
function daTinHtml(tin) {
  const ds = [...tin.values()].filter((t) => t && Number.isInteger(t.stt)).sort((a, b) => a.stt - b.stt);
  if (!ds.length) return `<p class="muted small center">Chưa có tin nào. Gõ tin đầu tiên bên dưới.</p>`;
  return ds.map(daTinMotHtml).join("");
}

// Chu kỳ hỏi lại (ms) theo §5.2.
function daChuKy(banRong, loiLienTiep, nhanh) {
  if (loiLienTiep >= DA_LOI_TOI_DA) return DA_HEN_LUI_MS[Math.min(DA_HEN_LUI_MS.length - 1, loiLienTiep - DA_LOI_TOI_DA)];
  if (nhanh) return DA_HEN_NHANH_MS;
  return banRong ? DA_HEN_BAN_MS : DA_HEN_RANH_MS;
}
// Nhịp tối thiểu (ms) khi tin chủ kẹt: 0 nếu chưa tới ngưỡng; sau đó 2,4 → 4 → 8 s (trần).
function daNhipTreo(giong) {
  if (!Number.isInteger(giong) || giong < DA_GIONG_N) return 0;
  return DA_NHIP_TREO_MS[Math.min(DA_NHIP_TREO_MS.length - 1, giong - DA_GIONG_N)];
}

// Dấu vết trạng thái để biết "có đổi không": trạng thái chat + khoá + trạng thái từng tin chủ chưa chốt.
function daDauVet(t) {
  const c = [];
  for (const x of t.tin.values()) {
    if (x && x.vai === "chu" && Number.isInteger(x.stt) && DA_TT_CHUA_CHOT.includes(daObj(x.thong_tin).trang_thai)) c.push(`${x.stt}:${x.thong_tin.trang_thai}`);
  }
  return `${t.chat ? t.chat.trang_thai : ""}|${t.chat && t.chat.khoa_ly_do ? t.chat.khoa_ly_do : ""}|${c.join(",")}`;
}
// --- doi-ai-thuan end ---

// ---------- gọi Worker ----------
async function daGoi(duong, body) {
  const opt = body === undefined ? { cache: "no-store" }
    : { method: "POST", headers: { "content-type": "application/json", "x-doi-ai": "1" }, body: JSON.stringify(body) };
  let r;
  try { r = await fetch(`/api/doi-ai/${duong}`, opt); }
  catch { const e = new Error("Mất kết nối tới máy chủ"); e.status = 0; throw e; }
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && typeof openLogin === "function") openLogin();
  if (!r.ok) {
    const e = new Error(r.status === 401 ? "Hết phiên đăng nhập — đăng nhập lại" : daNhanLoi(j, r.status));
    e.status = r.status; e.than = daObj(j);
    throw e;
  }
  return { status: r.status, ...daObj(j) };
}

// ---------- trạng thái trang ----------
const daCon = (t) => daT === t && t.luot === daLuot && (typeof phienCT === "undefined" || t.phien === phienCT);

// Khung dọn: khung.js mnRoute gọi ở đầu MỌI lần đổi route.
function daDung() {
  if (daHen) clearTimeout(daHen);
  daHen = 0;
  daLuot++;
  daT = null;
}

// stt nhỏ nhất của tin chủ chưa chốt (cho_tra_loi/da_gui); 0 nếu không có.
function daChuaChot(t) {
  let m = 0;
  for (const x of t.tin.values()) {
    if (x && x.vai === "chu" && Number.isInteger(x.stt) && DA_TT_CHUA_CHOT.includes(daObj(x.thong_tin).trang_thai) && (m === 0 || x.stt < m)) m = x.stt;
  }
  return m;
}

const daBan = (t) => !!t.chat && (t.chat.trang_thai === "dang_chay" || daChuaChot(t) > 0);

// Agent chưa được cấp quyền chat (quyen = 0/null/mã lạ). Thiếu hẳn trường quyen (runner cũ) → coi như có, để runner quyết (409 khong_cap_quyen).
const daCoQuyen = (ag) => !ag || ag.quyen === undefined || (Number.isFinite(ag.quyen) && ag.quyen >= 1);

function daTb(t, cau, loi) {
  if (!daCon(t)) return;
  const o = $("#da-tb");
  if (o) { o.textContent = cau || ""; o.className = loi ? "small da-tb da-loi-tb" : "small da-tb muted"; }
}

function daTimAgent(t) {
  return t.bang ? daMang(t.bang.agents).find((a) => a && a.ma === t.agent) || null : null;
}

function daVeDoi(t) {
  if (!daCon(t)) return;
  const o = $("#da-doi");
  if (!o) return;
  const html = t.bang ? daDoiHtml(t.bang.agents, t.agent) : `<p class="muted small">${esc(t.loiBang || "Đang tải…")}</p>`;
  if (html !== t.htmlDoi) { o.innerHTML = html; t.htmlDoi = html; }
}

function daVeDau(t) {
  if (!daCon(t)) return;
  const o = $("#da-dau");
  if (!o) return;
  const ag = daTimAgent(t);
  let html;
  if (!t.agent) {
    html = `<p class="muted">Chọn một agent ở bảng đội để trò chuyện.</p>`;
  } else {
    const cc = t.chat;
    const mh = (cc && cc.mo_hinh) || (ag && ag.mo_hinh) || "";
    const ly = daLyDoKhoa(cc && cc.khoa_ly_do);
    const mo = cc && cc.trang_thai !== "dong" && cc.trang_thai !== "dang_dong";
    const coQuyen = daCoQuyen(ag);
    html = `<div class="row da-dau-hang"><strong class="da-dau-ten">${esc((ag && (ag.ten_hien || ag.ma)) || t.agent)}</strong>`
      + `<span class="small muted">${esc(cc ? DA_TT_CHAT[cc.trang_thai] || cc.trang_thai : "Chưa có cuộc chat")}</span>`
      + `<label class="small da-mh-nhan">Mô hình ${daModelHtml(t.bang && t.bang.mo_hinh, (ag && ag.mo_hinh) || mh)}</label>`
      + (cc && cc.trang_thai === "dang_chay" ? `<button type="button" class="btn sm" data-da-act="dung">Dừng</button>` : "")
      + (cc && mo ? `<button type="button" class="btn sm ghost" data-da-act="dong">Đóng cuộc chat</button>` : "")
      + (cc ? `<button type="button" class="btn sm ghost" data-da-act="moi"${coQuyen ? "" : " disabled"}>Cuộc chat mới</button>`
        : `<button type="button" class="btn sm" data-da-act="bat-dau"${coQuyen ? "" : " disabled"}>Bắt đầu chat</button>`)
      + (coQuyen ? "" : `<span class="small muted da-khong-quyen">Chưa cấp quyền chat cho agent này</span>`) + `</div>`
      + (ly.length ? `<div class="da-khoa" role="alert"><strong>Cuộc chat đang bị khoá:</strong><ul>${ly.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
        + `<button type="button" class="btn sm" data-da-act="mo-khoa">Mở khoá</button></div>` : "")
      + (t.loiChu ? `<p class="small da-loi-tb">⚠ ${esc(t.loiChu)}${t.loiLienTiep >= DA_LOI_TOI_DA ? " (đang thử lại chậm dần)" : ""}</p>` : "");
  }
  if (html !== t.htmlDau) { o.innerHTML = html; t.htmlDau = html; }
}

function daVeTin(t) {
  if (!daCon(t)) return;
  const o = $("#da-tin");
  if (!o) return;
  const html = t.ma ? daTinHtml(t.tin) : `<p class="muted small center">${t.agent ? "Bấm “Bắt đầu chat” để mở cuộc chat với agent này." : ""}</p>`;
  if (html === t.htmlTin) return;
  const cuoi = o.scrollHeight - o.scrollTop - o.clientHeight < 80; // đang ở cuối thì kéo xuống theo tin mới
  o.innerHTML = html; t.htmlTin = html;
  if (cuoi) o.scrollTop = o.scrollHeight;
}

function daVeNhap(t) {
  if (!daCon(t)) return;
  const cc = t.chat;
  const cho = !!t.ma && !!cc && cc.trang_thai !== "dong" && cc.trang_thai !== "dang_dong" && !(cc.khoa_ly_do);
  const o = $("#da-o"), g = $("#da-gui");
  if (o) { o.disabled = !cho; o.placeholder = !t.ma ? "Bắt đầu một cuộc chat trước" : cho ? "Nhắn cho agent… (Enter gửi, Shift+Enter xuống dòng, Esc dừng)" : "Cuộc chat không nhận tin lúc này"; }
  if (g) g.disabled = !cho || !!t.dangGui;
}

function daVeChat(t) {
  daVeDau(t); daVeTin(t); daVeNhap(t);
}

function daKhungHtml() {
  return `<div class="hn da" id="da">
    <div class="row hn-dau"><h1 class="hn-h1">🤖 Đội AI</h1></div>
    <div class="da-luoi">
      <aside class="da-doi" id="da-doi" aria-label="Bảng đội"><p class="muted small">Đang tải…</p></aside>
      <section class="da-chat" id="da-chat">
        <div class="da-dau" id="da-dau"></div>
        <div class="da-tin" id="da-tin" role="log"></div>
        <p class="small da-tb muted" id="da-tb" role="status"></p>
        <form class="da-nhap" id="da-nhap" autocomplete="off">
          <textarea id="da-o" class="da-o" maxlength="${DA_TIN_TOI_DA}" rows="2" disabled></textarea>
          <button type="submit" class="btn" id="da-gui" disabled>Gửi</button>
        </form>
      </section>
    </div>
  </div>`;
}

// ---------- hỏi lại ----------
function daLenLich(t) {
  if (!daCon(t)) return;
  if (daHen) clearTimeout(daHen);
  daHen = 0;
  if (typeof document !== "undefined" && document.visibilityState === "hidden") return; // tab ẩn = DỪNG HẲN; visibilitychange làm mới
  const khoa = !!(t.chat && t.chat.khoa_ly_do); // đang khoá: không hỏi dày (coi như rảnh)
  let ms = t.ma ? daChuKy(daBan(t) && !khoa, t.loiLienTiep, t.nhanh) : DA_HEN_BAN_DOI_MS;
  if (t.ma && !t.nhanh && daChuaChot(t) > 0) ms = Math.max(ms, daNhipTreo(t.giong)); // tin kẹt không đổi: lùi nhịp
  if (t.lui429) ms = Math.max(ms, DA_HEN_LUI_429_MS);
  t.lui429 = false;
  t.nhanh = false;
  daHen = setTimeout(() => { daHen = 0; daVong(t); }, ms);
}

async function daTaiBanDoi(t) {
  try {
    t.bang = await daGoi("ban-doi");
    t.loiBang = "";
  } catch (e) {
    t.loiBang = `⚠ ${e.message}`;
  }
  t.lanBanDoi = Date.now();
  daVeDoi(t);
}

async function daVong(t) {
  if (!daCon(t)) return;
  if (Date.now() - t.lanBanDoi >= DA_HEN_BAN_DOI_MS) { await daTaiBanDoi(t); if (!daCon(t)) return; }
  if (t.ma) await daHoi(t, false); else daLenLich(t);
}

// Hỏi một lượt. day=true (hoặc sau khi phiên vừa xong) → tu=0 để làm mới trạng thái các tin cũ (poll theo offset không trả lại tin đã có).
async function daHoi(t, day) {
  if (!daCon(t) || !t.ma || t.dangHoi) return;
  t.dangHoi = true;
  const lam = day || t.lamMoi;
  t.lamMoi = false;
  if (lam) t.giong = 0;
  // Poll theo offset không trả lại tin đã có → tin chủ chưa chốt không bao giờ đổi nhãn. Định kỳ hỏi lại từ ngay trước tin chưa chốt cũ nhất
  // (không tải cả lịch sử); khi mọi tin chủ đã chốt thì thôi.
  const chua = daChuaChot(t);
  let tu = lam ? 0 : t.tu;
  let dinhKy = false;
  if (!lam && chua > 0) {
    t.demHoi = (t.demHoi || 0) + 1;
    // làm mới định kỳ: không tải quá DA_LAM_MOI_TIN_TOI_DA tin cuối mỗi lần
    if (t.demHoi >= DA_CHU_KY_LAM_MOI) { t.demHoi = 0; dinhKy = true; tu = Math.max(Math.min(t.tu, chua - 1), t.tu - DA_LAM_MOI_TIN_TOI_DA); }
  } else if (chua === 0) t.demHoi = 0;
  const vetTruoc = daDauVet(t);
  let r = null, loi = null;
  try { r = await daGoi(`chat/${t.ma}?tu=${tu}`); } catch (e) { loi = e; }
  t.dangHoi = false;
  if (!daCon(t)) return;
  if (loi && loi.status === 429 && daObj(loi.than).ma === "nhanh_qua") {
    t.lui429 = true; // hai tab cùng hỏi: lùi im lặng, không đếm lỗi, không hiện câu lỗi
    if (lam) t.lamMoi = true;
  } else if (loi) {
    t.loiLienTiep++; t.loiChu = loi.message;
    if (lam) t.lamMoi = true; // chưa làm mới được: thử lại lượt sau
  } else {
    t.loiLienTiep = 0; t.loiChu = "";
    daNhan(t, r, tu);
    if (t.nhanh || daDauVet(t) !== vetTruoc) t.giong = 0; // có tin mới/trạng thái đổi: nhịp nhanh trở lại
    else if (dinhKy) t.giong++;                            // làm mới mà không đổi gì: tiến một bậc lùi nhịp
  }
  daVeChat(t);
  daLenLich(t);
}

function daNhan(t, r, tu) {
  const truoc = t.chat ? t.chat.trang_thai : "";
  t.chat = { ...(t.chat || {}), ma: t.ma, agent: r.agent, mo_hinh: r.mo_hinh, trang_thai: r.trang_thai,
    khoa_ly_do: r.khoa_ly_do || null, tao_luc: r.tao_luc, cuoi_luc: r.cuoi_luc };
  const tin = daMang(r.tin);
  const tuCu = t.tu;
  for (const x of tin) if (x && Number.isInteger(x.stt)) t.tin.set(x.stt, x);
  if (Number.isInteger(r.den)) t.tu = tu === 0 ? r.den : Math.max(t.tu, r.den);
  t.nhanh = tin.some((x) => x && Number.isInteger(x.stt) && x.stt > tuCu); // chỉ tin MỚI mới đáng hỏi tiếp nhanh; làm mới trạng thái thì không
  if (truoc === "dang_chay" && r.trang_thai !== "dang_chay") t.lamMoi = true;
}

// ---------- mở chat ----------
function daDatChat(t, cc) {
  t.chat = cc; t.ma = cc && DA_RE_MA_CHAT.test(cc.ma) ? cc.ma : ""; t.tin = new Map(); t.tu = 0; t.htmlTin = ""; t.loiLienTiep = 0; t.loiChu = ""; t.maBam = null; t.demHoi = 0; t.giong = 0;
}

async function daMoChat(t) {
  try {
    const r = await daGoi(`chat?agent=${encodeURIComponent(t.agent)}`);
    if (!daCon(t)) return;
    daDatChat(t, r.chat && typeof r.chat === "object" ? r.chat : null);
  } catch (e) {
    if (!daCon(t)) return;
    daDatChat(t, null);
    t.loiChu = e.message;
  }
  daVeChat(t);
  if (t.ma) await daHoi(t, true); else daLenLich(t);
}

// POST chat (mở/tiếp tục, hoặc ép mới) rồi tải lại.
// Runner đóng cuộc chat cũ TRƯỚC khi tạo cuộc mới (moi:true); còn tin chờ/bị khoá → 409 và cuộc cũ giữ nguyên: web không chuyển chat.
async function daTaoChat(t, moi) {
  if (t.dangGui) return;
  if (!daCoQuyen(daTimAgent(t))) { daTb(t, "Agent này chưa được cấp quyền chat", true); return; }
  t.dangGui = true; daVeNhap(t);
  try {
    const r = await daGoi("chat", { agent: t.agent, ma_bam: daMaBam(), ...(moi ? { moi: true } : {}) });
    if (!daCon(t)) return;
    daDatChat(t, { ma: r.ma, agent: t.agent, trang_thai: "rang", mo_hinh: (daTimAgent(t) || {}).mo_hinh });
    daTb(t, "");
    t.dangGui = false;
    daVeChat(t);
    await daHoi(t, true);
  } catch (e) {
    daTb(t, e.message, true);
  } finally {
    t.dangGui = false;
    daVeNhap(t);
  }
}

// ---------- gửi tin & thao tác ----------
async function daGuiTin(t, noiDung, tuO, maBamMoi) {
  if (!daCon(t) || !t.ma || t.dangGui) return;
  const nd = String(noiDung ?? "");
  if (!nd.trim()) return;
  if (nd.length > DA_TIN_TOI_DA) { daTb(t, `Tin quá dài (tối đa ${DA_TIN_TOI_DA} ký tự)`, true); return; }
  t.dangGui = true; daVeNhap(t); // khoá TRƯỚC await: bấm đúp không gửi 2 lần
  // Giữ ma_bam khi lần trước gặp lỗi mạng mơ hồ + cùng nội dung: máy chủ trả dup thay vì sinh tin thứ hai.
  if (maBamMoi || !t.maBam || t.maBam.nd !== nd) t.maBam = { nd, ma: daMaBam() };
  const ma = t.maBam.ma;
  try {
    const r = await daGoi(`chat/${t.ma}/tin`, { noi_dung: nd, ma_bam: ma });
    if (!daCon(t)) return;
    t.maBam = null; // tin đã được xác nhận: lần gửi sau dùng mã mới
    if (tuO) { const o = $("#da-o"); if (o) o.value = ""; }
    daTb(t, r.dup ? "Tin này đã được gửi trước đó." : "");
    t.nhanh = true;
    t.dangGui = false;
    await daHoi(t, true);
  } catch (e) {
    if (!daCon(t)) return;
    // Giữ ma_bam khi máy chủ chưa chắc chắn (status 0, mọi 5xx: 500 có thể đã ghi tin trước khi ném); chỉ 4xx rõ ràng (kể cả 409) mới đổi.
    if (!(e.status === 0 || e.status >= 500)) t.maBam = null;
    if (e.status === 409 && e.than && e.than.khoa_ly_do && t.chat) { t.chat = { ...t.chat, khoa_ly_do: e.than.khoa_ly_do }; daVeChat(t); }
    daTb(t, e.message, true);
    // Cuộc chat đã bị thay bằng cuộc mới: hiện nhan rồi chuyển sang cuộc chat gần nhất (không tự gửi lại; nội dung ô nhập còn nguyên).
    if (e.status === 409 && daObj(e.than).ma === "cuoc_chat_da_thay" && t.agent) await daMoChat(t);
  } finally {
    t.dangGui = false;
    daVeNhap(t);
  }
}

async function daThaoTac(t, viec, duong, body) {
  try {
    const r = await daGoi(duong, body);
    if (!daCon(t)) return null;
    daTb(t, "");
    return r;
  } catch (e) {
    daTb(t, `${viec}: ${e.message}`, true);
    return null;
  }
}

async function daDoiMoHinh(t, mh) {
  if (!t.agent || !daCon(t)) return;
  if (t.chat && !confirm("Đổi mô hình sẽ đóng cuộc chat hiện tại và mở cuộc chat mới (lịch sử cũ vẫn giữ). Nếu cuộc chat hiện tại còn tin chưa được trả lời hoặc đang bị khoá thì sẽ không mở được cuộc mới. Tiếp tục?")) { t.htmlDau = ""; daVeDau(t); return; }
  const r = await daThaoTac(t, "Không đổi được mô hình", `agent/${encodeURIComponent(t.agent)}/mo-hinh`, { mo_hinh: mh });
  if (!r || !daCon(t)) { t.htmlDau = ""; daVeDau(t); return; }
  const ag = daTimAgent(t);
  if (ag) ag.mo_hinh = mh;
  await daTaoChat(t, true);
}

async function daClick(e) {
  const nut = e.target && typeof e.target.closest === "function" ? e.target.closest("[data-da-act]") : null;
  const t = daT;
  if (!nut || !t || !daCon(t)) return;
  const act = nut.dataset.daAct;
  if (nut.disabled) return;
  if (act === "bat-dau") return daTaoChat(t, false);
  if (act === "moi") return daTaoChat(t, true);
  if (!t.ma) return;
  if (act === "gui-lai") {
    const x = t.tin.get(Number(nut.dataset.daStt));
    if (x && x.vai === "chu") await daGuiTin(t, x.noi_dung, false, true); // ma_bam MỚI (§7.6): tin mới do chủ bấm, không bao giờ tự gửi lại
  } else if (act === "dung") {
    await daThaoTac(t, "Không dừng được", `chat/${t.ma}/dung`, {});
    t.nhanh = true; await daHoi(t, true);
  } else if (act === "dong") {
    await daThaoTac(t, "Không đóng được", `chat/${t.ma}/dong`, {});
    await daHoi(t, true);
  } else if (act === "mo-khoa") {
    const ly = daLyDoKhoa(t.chat && t.chat.khoa_ly_do);
    if (!confirm(`Mở khoá cuộc chat?\nBạn xác nhận đã kiểm tay các lý do sau:\n- ${ly.join("\n- ") || "(không rõ)"}`)) return;
    const r = await daThaoTac(t, "Không mở khoá được", `chat/${t.ma}/mo-khoa`, {});
    if (r && r.da_mo === false) daTb(t, "Chưa mở được khoá (phiên vẫn đang chạy hoặc đã có người mở). Thử lại sau.", true);
    await daHoi(t, true);
  }
}

function daDoi(e) {
  const t = daT;
  if (!t || !daCon(t) || !e.target || e.target.id !== "da-mh") return;
  daDoiMoHinh(t, e.target.value);
}

function daNop(e) {
  e.preventDefault();
  const t = daT, o = $("#da-o");
  if (t && daCon(t) && o) daGuiTin(t, o.value, true);
}

function daPhim(e) {
  const t = daT;
  if (!t || !daCon(t) || !e.target || e.target.id !== "da-o") return;
  if (e.key === "Escape" && t.chat && t.chat.trang_thai === "dang_chay") { e.preventDefault(); daThaoTac(t, "Không dừng được", `chat/${t.ma}/dung`, {}).then(() => daHoi(t, true)); return; }
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); daGuiTin(t, e.target.value, true); }
}

// Trang #/doi-ai[/<mã agent>] — khung.js mnRoute gọi, đã kiểm chủ kho + đánh số phiên + đưa hash về dạng chuẩn.
async function daRender(phien, id) {
  daDung();
  const luot = daLuot;
  const t = daT = { phien, luot, agent: daMaAgent(id), bang: null, loiBang: "", chat: null, ma: "", tin: new Map(), tu: 0,
    loiLienTiep: 0, loiChu: "", dangHoi: false, dangGui: false, lamMoi: false, nhanh: false, lanBanDoi: 0, maBam: null, demHoi: 0, giong: 0, lui429: false,
    htmlDoi: "", htmlDau: "", htmlTin: "" };
  $("#app").innerHTML = daKhungHtml();
  const goc = $("#da");
  goc.addEventListener("click", daClick);
  goc.addEventListener("change", daDoi);
  goc.addEventListener("keydown", daPhim);
  goc.addEventListener("submit", daNop);
  daVeChat(t);
  await daTaiBanDoi(t);
  if (!daCon(t) || luot !== daLuot) return;
  if (t.agent && t.bang && !daTimAgent(t)) { // mã agent không có trong danh bạ → về trang chung
    t.agent = "";
    location.replace("#/doi-ai");
    return;
  }
  daVeChat(t);
  if (t.agent) await daMoChat(t); else daLenLich(t);
}

// Tab ẩn: dừng hẹn giờ; hiện lại: hỏi làm mới ngay (như viec.js).
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("visibilitychange", () => {
    const t = daT;
    if (!t || !daCon(t)) return;
    if (daHen) clearTimeout(daHen);
    daHen = 0;
    if (document.visibilityState === "hidden") return;
    t.lamMoi = true;
    t.lanBanDoi = 0; // làm mới cả bảng đội
    daVong(t);
  });
}
