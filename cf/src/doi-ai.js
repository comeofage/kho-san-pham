// Đội AI — route Worker /api/doi-ai/* (docs/doi-ai.md §5.1, §5.2, §7.5; DA-W1).
// Trình duyệt → Worker (file này) → ${VIDEO_ORIGIN}/r/doi-ai/* (video_server) → runner /doi-ai/*.
// Chỉ chủ kho. POST: Origin BẮT BUỘC và đúng + header `x-doi-ai: 1`. Worker tự dựng body chuyển tiếp từ danh sách khoá cho phép
// (không chuyển tiếp header hay khoá lạ của client), tự đặt `boi = phien.user`. Không đếm tab bằng KV (trần poll ở runner, §5.4).
// ES module, KHÔNG import worker.js (tránh vòng): mọi hàm dùng chung nhận qua `deps`. Không tự thử lại POST (§7.6).
"use strict";

export const RE_MA_CHAT = /^[a-f0-9]{16}$/;
export const RE_MA_AGENT = /^[a-z0-9-]{1,40}$/;
const RE_MA_BAM = /^[A-Za-z0-9_-]{8,64}$/;
const RE_MO_HINH = /^[A-Za-z0-9._:\[\]-]{1,64}$/;
const RE_TU = /^\d{1,9}$/;
export const DOI_AI_BODY_TOI_DA = 16 * 1024; // như BODY_VIEC_TOI_DA (worker.js) và R_BODY_TOI_DA (video_server)
export const NOI_DUNG_TOI_DA = 2000;
// Chữ giữ đúng worker.js LOI_MAY_NHA / LOI_CHAM_MAY_NHA.
const LOI_MAY_NHA = "Máy nhà không trả lời (đã bật video_server và tunnel chưa?)";
const LOI_CHAM_MAY_NHA = "Máy nhà phản hồi quá chậm";

// Bảng TUYEN tĩnh: khớp NGUYÊN CHUỖI từng đoạn (không regex tự do trên cả đường dẫn). Trả null nếu không phải tuyến.
// → { GET|POST: { dich, query?, kieu?, ma? , ... } }
export function tuyenDoiAi(p) {
  if (typeof p !== "string") return null;
  const TIEN_TO = "/api/doi-ai/";
  if (!p.startsWith(TIEN_TO)) return null;
  const d = p.slice(TIEN_TO.length).split("/");
  if (d.some((x) => x === "")) return null;
  if (d.length === 1 && d[0] === "ban-doi") return { GET: { dich: "/doi-ai/ban-doi" } };
  if (d.length === 1 && d[0] === "chat") {
    return {
      GET: { dich: "/doi-ai/chat", query: "agent" },
      POST: { dich: "/doi-ai/chat", kieu: "tao_chat" },
    };
  }
  if (d[0] === "chat" && d.length >= 2 && RE_MA_CHAT.test(d[1])) {
    const ma = d[1];
    if (d.length === 2) return { GET: { dich: `/doi-ai/chat/${ma}`, query: "tu" } };
    if (d.length === 3) {
      const kieu = { tin: "gui_tin", dong: "rong", dung: "rong", "mo-khoa": "rong" };
      if (Object.hasOwn(kieu, d[2])) return { POST: { dich: `/doi-ai/chat/${ma}/${d[2]}`, kieu: kieu[d[2]] } };
    }
    return null;
  }
  if (d[0] === "agent" && d.length === 3 && d[2] === "mo-hinh" && RE_MA_AGENT.test(d[1])) {
    return { POST: { dich: `/doi-ai/agent/${d[1]}/mo-hinh`, kieu: "mo_hinh" } };
  }
  return null;
}

// Chỉ đọc tối đa `toiDa` byte; quá → null (đã huỷ luồng). Trả chuỗi UTF-8.
async function docBodyToiDa(req, toiDa) {
  if (!req.body) return "";
  const reader = req.body.getReader();
  const phan = [];
  let tong = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    tong += value.byteLength;
    if (tong > toiDa) {
      reader.cancel().catch(() => {});
      return null;
    }
    phan.push(value);
  }
  const buf = new Uint8Array(tong);
  let o = 0;
  for (const p of phan) { buf.set(p, o); o += p.byteLength; }
  return new TextDecoder("utf-8").decode(buf);
}

const laObjectThuong = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

// Dựng body chuyển tiếp từ body client: chỉ khoá cho phép, đã kiểm; `boi` luôn do phiên. Trả chuỗi lỗi (400) hoặc object.
function dungBody(kieu, b, user) {
  if (kieu === "rong") return { boi: user };
  if (!laObjectThuong(b)) return "Dữ liệu không hợp lệ";
  if (kieu === "tao_chat") {
    if (typeof b.agent !== "string" || !RE_MA_AGENT.test(b.agent)) return "Mã agent không hợp lệ";
    if (typeof b.ma_bam !== "string" || !RE_MA_BAM.test(b.ma_bam)) return "ma_bam không hợp lệ";
    if (b.moi !== undefined && typeof b.moi !== "boolean") return "moi phải là true/false";
    return { agent: b.agent, ma_bam: b.ma_bam, ...(b.moi === true ? { moi: true } : {}), boi: user };
  }
  if (kieu === "gui_tin") {
    if (typeof b.noi_dung !== "string" || !b.noi_dung.trim()) return "Thiếu nội dung";
    if (b.noi_dung.length > NOI_DUNG_TOI_DA) return `Nội dung quá dài (tối đa ${NOI_DUNG_TOI_DA} ký tự)`;
    if (typeof b.ma_bam !== "string" || !RE_MA_BAM.test(b.ma_bam)) return "ma_bam không hợp lệ";
    return { noi_dung: b.noi_dung, ma_bam: b.ma_bam, boi: user };
  }
  if (kieu === "mo_hinh") {
    if (typeof b.mo_hinh !== "string" || !RE_MO_HINH.test(b.mo_hinh)) return "mo_hinh không hợp lệ";
    return { mo_hinh: b.mo_hinh, boi: user };
  }
  return "Dữ liệu không hợp lệ";
}

// Query GET: chỉ khoá của tuyến; sai mẫu → null (400). Khoá lặp lấy giá trị đầu. `agent` bắt buộc ở GET chat.
function queryDoiAi(src, khoa) {
  if (!khoa) return "";
  if (!src.has(khoa)) return khoa === "agent" ? null : "";
  const v = src.get(khoa);
  const mau = khoa === "agent" ? RE_MA_AGENT : RE_TU;
  if (!mau.test(v)) return null;
  return `?${khoa}=${encodeURIComponent(v)}`;
}

// deps = { goiMayNha, traVeMayNha, loi, json, laChuKho } — từ worker.js. Trả Response, hoặc null nếu KHÔNG phải tuyến Đội AI.
export async function apiDoiAi(req, env, url, phien, deps) {
  const { goiMayNha, traVeMayNha, loi, laChuKho } = deps;
  const bang = tuyenDoiAi(url.pathname);
  if (!bang) return null;
  const user = phien && typeof phien.user === "string" ? phien.user : "";
  if (!user || !laChuKho(user)) return loi("Không có quyền", 403);
  const m = req.method;
  const tuyen = Object.hasOwn(bang, m) ? bang[m] : null;
  if (!tuyen) return loi("Sai phương thức", 405);

  if (m === "POST") {
    // Origin bắt buộc (thiếu = 403, khác bộ chặn chung cho qua khi thiếu) + header x-doi-ai: 1.
    if (req.headers.get("origin") !== url.origin) return loi("Sai nguồn gọi", 403);
    if (req.headers.get("x-doi-ai") !== "1") return loi("Thiếu header x-doi-ai", 403);
  }
  if (!env.VIDEO_ORIGIN || !env.VIDEO_KEY || !env.RUNNER_KEY || !env.KY_RIENG) return loi("Chưa cấu hình bộ chạy việc", 503);

  // Lỗi từ edge Cloudflare (524, trang HTML 5xx khi tunnel tắt) không phải JSON của video_server → đổi thành lỗi JSON tạm.
  const traVe = (r) => {
    const ct = r.headers.get("content-type") || "";
    if (r.status === 524 || (r.status >= 500 && !/^application\/json/i.test(ct))) {
      console.error(`doi-ai ${m} ${tuyen.dich}: edge/máy nhà trả ${r.status} (${ct || "không content-type"})`);
      if (r.body) r.body.cancel().catch(() => {});
      return r.status === 524 ? loi(LOI_CHAM_MAY_NHA, 504) : loi(LOI_MAY_NHA, 502);
    }
    return traVeMayNha(r);
  };

  if (m === "GET") {
    const q = queryDoiAi(url.searchParams, tuyen.query);
    if (q === null) return loi("Tham số truy vấn không hợp lệ");
    return traVe(await goiMayNha(env, tuyen.dich + q));
  }

  if (Number(req.headers.get("content-length") || 0) > DOI_AI_BODY_TOI_DA) return loi("Dữ liệu quá lớn", 413);
  const chu = await docBodyToiDa(req, DOI_AI_BODY_TOI_DA);
  if (chu === null) return loi("Dữ liệu quá lớn", 413);
  let b;
  if (tuyen.kieu !== "rong") {
    try { b = JSON.parse(chu); } catch { return loi("Dữ liệu không phải JSON"); }
  }
  const body = dungBody(tuyen.kieu, b, user);
  if (typeof body === "string") return loi(body);
  return traVe(await goiMayNha(env, tuyen.dich, { method: "POST", body }));
}
