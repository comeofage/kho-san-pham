"""API HTTP của Đội AI (phiếu DA-B4, docs/doi-ai.md §5.1, §5.2, §4.4, §6.2).

`xu_ly_doi_ai` là hàm THUẦN theo cặp (phương thức, đường dẫn): `api.py` chỉ gọi nó khi đường dẫn bắt đầu bằng
`/doi-ai/`, và trả 503 `{"tat": true}` khi `doi_ai is None` (cầu dao `KHO_DOI_AI` không bật, §4.4). Ngoại lệ KHÔNG thoát
khỏi hàm: mọi lỗi đổi sang (mã HTTP, thân JSON) theo bảng ánh xạ ở §14 DA-B4. Handler chỉ ĐỌC `runner.db` (qua
`kho_viec.ds`), không tạo/đổi `viec`; mọi ghi đi qua `QuanLyChat`/`KhoDoiAi`.

Thân lỗi: `{"ma": <mã máy đọc>, "nhan": <câu tiếng Việt>}` (+ `khoa_ly_do` cho 409 khoá).
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from .danh_muc import MODEL_CLAUDE
from .doi_ai_chat import (TOI_DA_KY_TU_TIN, CuocChatBiKhoa, CuocChatConTinCho, CuocChatDaThay, KhongCoCuocChat,
                          PhienCuDangDong,
                          QuanLyChat, _TRUONG_PHONG)
from .doi_ai_danh_ba import CHU_KHO, MO_HINH, mo_hinh_san_sang, suy_trang_thai
from .doi_ai_kho import KhoDoiAi
from .doi_ai_vai import KhongCapQuyenChat
from .han_muc import HAN_MUC_TRAN, VuotHanMuc, VuotHanMucDoiAi
from .kho_viec import KhoViec
from .kieu import ThamSoLoi

log = logging.getLogger("kho_runner.doi_ai_api")

TRAN_POLL_GIAY = 3            # §5.4: request GET poll/giây MỖI cuộc chat, đếm trong RAM (ĐỀ XUẤT, CHƯA ĐO, R7b)
TOI_DA_VIEC_BAN_DOI = 500     # số dòng `viec` đọc để suy trạng thái bảng đội (`KhoViec.ds` cắt ở 500)

_RE_MA_CHAT = re.compile(r"[a-f0-9]{16}", re.ASCII)
_RE_MA_AGENT = re.compile(r"[a-z0-9-]{1,40}", re.ASCII)
_RE_SO = re.compile(r"[0-9]{1,9}", re.ASCII)

_NHAN_KHOA = {
    "khoa_soat": "Cuộc chat đang bị khoá vì bộ soát đã chặn một công cụ ngoài danh sách cho phép. "
                 "Kiểm tra rồi bấm Mở khoá.",
    "khoa_con_song": "Cuộc chat đang bị khoá vì tiến trình chat cũ có thể còn chạy sau khi runner khởi động lại. "
                     "Kiểm tay trên máy rồi bấm Mở khoá.",
    "khoa_khac": "Cuộc chat đang bị khoá. Kiểm tra rồi bấm Mở khoá.",
}


@dataclass(frozen=True)
class DoiAi:
    """Gói phụ thuộc `chay_runner.py` dựng một lần và đưa vào `tao_handler(doi_ai=...)`."""
    quan_ly: QuanLyChat
    kho_chat: KhoDoiAi
    danh_ba_fn: Callable[[], list[dict]]
    duong_runner_db: str


class GioiHanPoll:
    """Cửa sổ trượt `cua_so` giây, tối đa `toi_da` lần cho MỖI cuộc chat, trong RAM (§5.4, không dùng KV của Worker)."""

    _TOI_DA_KHOA = 512

    def __init__(self, toi_da: int = TRAN_POLL_GIAY, cua_so: float = 1.0,
                 dong_ho: Callable[[], float] = time.monotonic) -> None:
        self._toi_da = toi_da
        self._cua_so = cua_so
        self._dong_ho = dong_ho
        self._khoa = threading.Lock()
        self._luot: dict[str, deque[float]] = {}

    def cho_phep(self, ma: str) -> bool:
        bay_gio = self._dong_ho()
        moc = bay_gio - self._cua_so
        with self._khoa:
            if len(self._luot) > self._TOI_DA_KHOA:                 # dọn khoá cũ, bộ nhớ không tăng mãi
                for k in [k for k, d in self._luot.items() if not d or d[-1] <= moc]:
                    del self._luot[k]
            d = self._luot.setdefault(ma, deque())
            while d and d[0] <= moc:
                d.popleft()
            if len(d) >= self._toi_da:
                return False
            d.append(bay_gio)
            return True


_POLL_MAC_DINH = GioiHanPoll()


class _Loi(Exception):
    def __init__(self, ma_http: int, ma: str, nhan: str, **them) -> None:
        super().__init__(nhan)
        self.ma_http = ma_http
        self.than = {"ma": ma, "nhan": nhan, **them}


def _sai_dinh_dang(nhan: str) -> _Loi:
    return _Loi(400, "sai_dinh_dang", nhan)


# ---------------------------------------------------------------- kiểm đầu vào
def _ma_chat(ma: str) -> str:
    if not _RE_MA_CHAT.fullmatch(ma):
        raise _sai_dinh_dang("mã cuộc chat phải là 16 ký tự hex")
    return ma


def _ma_agent(ma: object) -> str:
    if not isinstance(ma, str) or not _RE_MA_AGENT.fullmatch(ma):
        raise _sai_dinh_dang("mã agent sai định dạng")
    return ma


def _chuoi(than: dict, khoa: str, toi_da: int) -> str:
    gt = than.get(khoa)
    if not isinstance(gt, str) or not gt.strip() or len(gt) > toi_da:
        raise _sai_dinh_dang(f"{khoa} phải là chuỗi 1..{toi_da} ký tự")
    return gt


def _boi(than: dict) -> str:
    gt = than.get("boi")
    if not isinstance(gt, str) or gt not in CHU_KHO:
        raise _sai_dinh_dang("boi thiếu hoặc không phải chủ kho")
    return gt


def _tu(truy_van: dict) -> int:
    tu = truy_van.get("tu", "0")
    if not isinstance(tu, str) or not _RE_SO.fullmatch(tu):
        raise _sai_dinh_dang("tu phải là số nguyên ≥ 0")
    return int(tu)


# ---------------------------------------------------------------- định dạng trả ra
def _ra_chat(cc: dict) -> dict:
    """Chỉ các trường web cần; KHÔNG trả session_id, pid, guong_id."""
    return {"ma": cc["ma"], "agent": cc["agent"], "mo_hinh": cc.get("mo_hinh") or MODEL_CLAUDE,
            "trang_thai": cc["trang_thai"], "khoa_ly_do": cc.get("khoa_ly_do") or None,
            "tao_luc": cc.get("tao_luc"), "cuoi_luc": cc.get("cuoi_luc")}


def _muc_ban_doi(muc: dict, viec: list[dict], kho_chat: KhoDoiAi) -> dict:
    ma = muc["ma"]
    chat = kho_chat.cuoc_chat_gan_nhat(ma)
    suy = suy_trang_thai(ma, viec, chat)
    return {"ma": ma, "ten_hien": muc.get("ten_hien") or ma, "nhom": muc.get("nhom"), "phong": muc.get("phong", "?"),
            "cap": muc.get("cap", "?"), "vai_tro": muc.get("vai_tro", "?"), "cong_cu": list(muc.get("cong_cu") or []),
            "mo_ta": muc.get("mo_ta", ""), "quyen": muc.get("quyen"),
            "trang_thai": suy["trang_thai"], "viec_gan_nhat": suy["viec_gan_nhat"],
            "mo_hinh": kho_chat.doc_mo_hinh(ma) or MODEL_CLAUDE,
            "chat": _ra_chat(chat) if chat else None}


def _truong_phong_ao() -> list[dict]:
    ten = {"aff": "Trưởng phòng affiliate", "culiapp": "Trưởng phòng kỹ sư"}
    return [{"ma": ma, "ten_hien": ten[nhom], "nhom": nhom, "vai_tro": "Trưởng phòng (ảo)", "quyen": quyen}
            for ma, (nhom, quyen) in _TRUONG_PHONG.items()]


def _ban_doi(kho_chat: KhoDoiAi, danh_ba_fn: Callable[[], list[dict]], kho_viec: KhoViec, hm: dict) -> dict:
    viec = kho_viec.ds(None, gioi_han=TOI_DA_VIEC_BAN_DOI)
    muc = [m for m in danh_ba_fn() if isinstance(m, dict) and isinstance(m.get("ma"), str)]
    tran = {k: hm.get(k, HAN_MUC_TRAN[k]) for k in ("doi_ai_phien_ngay", "doi_ai_usd_phien")}
    return {"agents": [_muc_ban_doi(m, viec, kho_chat) for m in _truong_phong_ao() + muc],
            "mo_hinh": [dict(m) for m in MO_HINH],
            "can_usd_ngay": round(float(tran["doi_ai_phien_ngay"]) * float(tran["doi_ai_usd_phien"]), 2)}


# ---------------------------------------------------------------- tuyến
def _lay_chat(kho_chat: KhoDoiAi, ma: str) -> dict:
    cc = kho_chat.doc_cuoc_chat(ma)
    if cc is None:
        raise _Loi(404, "khong_co_cuoc_chat", "không có cuộc chat này")
    return cc


def _g_chat_gan_nhat(truy_van: dict, kho_chat: KhoDoiAi) -> tuple[int, dict]:
    cc = kho_chat.cuoc_chat_gan_nhat(_ma_agent(truy_van.get("agent")))
    return 200, {"chat": _ra_chat(cc) if cc else None}


def _g_chat(ma: str, truy_van: dict, kho_chat: KhoDoiAi, poll: GioiHanPoll) -> tuple[int, dict]:
    _ma_chat(ma)
    tu = _tu(truy_van)
    if not poll.cho_phep(ma):
        raise _Loi(429, "nhanh_qua", "hỏi quá nhanh, chờ một chút rồi hỏi lại")
    cc = _lay_chat(kho_chat, ma)
    tin = kho_chat.doc_tin(ma, tu)
    return 200, {**_ra_chat(cc), "tin": tin, "den": tin[-1]["stt"] if tin else tu}


def _p_chat(than: dict, quan_ly: QuanLyChat) -> tuple[int, dict]:
    agent = _ma_agent(than.get("agent"))
    # `ma_bam` do Worker (`cf/src/doi-ai.js`) vẫn gửi cho POST chat nhưng tạo/tiếp cuộc chat không dùng nó: chấp nhận
    # và BỎ QUA (không bắt buộc, không kiểm), tránh hợp đồng hứa một khoá chống gửi trùng mà không thực hiện.
    _boi(than)
    moi = than.get("moi", False)
    if not isinstance(moi, bool):
        raise _sai_dinh_dang("moi phải là true/false")
    kq = quan_ly.mo_hoac_tiep(agent, moi=moi)
    return (201 if kq["moi"] else 200), {"ma": kq["ma"], "moi": bool(kq["moi"])}


def _p_tin(ma: str, than: dict, quan_ly: QuanLyChat) -> tuple[int, dict]:
    _ma_chat(ma)
    nd = _chuoi(than, "noi_dung", TOI_DA_KY_TU_TIN)
    mb = _chuoi(than, "ma_bam", 100)
    kq = quan_ly.gui_tin(ma, nd, mb, _boi(than))
    return 202, {"stt": kq["stt"], "dup": bool(kq["dup"]), "trang_thai": kq["trang_thai"]}


def _p_dong(ma: str, quan_ly: QuanLyChat, kho_chat: KhoDoiAi) -> tuple[int, dict]:
    _lay_chat(kho_chat, _ma_chat(ma))
    return 200, {"ok": True, "da_dong": bool(quan_ly.dong_cuoc_chat(ma))}


def _p_dung(ma: str, quan_ly: QuanLyChat, kho_chat: KhoDoiAi) -> tuple[int, dict]:
    _lay_chat(kho_chat, _ma_chat(ma))
    if not quan_ly.dung(ma):
        raise _Loi(404, "khong_co_phien", "cuộc chat không có phiên đang chạy")
    return 200, {"ok": True}


def _p_mo_khoa(ma: str, quan_ly: QuanLyChat) -> tuple[int, dict]:
    return 200, {"ok": True, "da_mo": bool(quan_ly.mo_khoa(_ma_chat(ma)))}


def _p_mo_hinh(agent: str, than: dict, kho_chat: KhoDoiAi, danh_ba_fn: Callable[[], list[dict]]) -> tuple[int, dict]:
    _ma_agent(agent)
    if agent not in _TRUONG_PHONG and not any(isinstance(m, dict) and m.get("ma") == agent for m in danh_ba_fn()):
        raise _Loi(404, "khong_co_agent", "agent không có trong danh bạ")
    mh = than.get("mo_hinh")
    if not mo_hinh_san_sang(mh):
        raise _sai_dinh_dang("mô hình không có trong danh sách hoặc chưa sẵn sàng")
    kho_chat.dat_mo_hinh(agent, mh)
    return 200, {"ok": True, "mo_hinh": mh}


def _dieu_phoi(pt: str, duong: str, truy_van: dict, than: dict | None, quan_ly: QuanLyChat, kho_chat: KhoDoiAi,
               danh_ba_fn: Callable[[], list[dict]], kho_viec: KhoViec, hm: dict,
               poll: GioiHanPoll) -> tuple[int, dict]:
    phan = duong.split("/")                       # "/doi-ai/chat/<ma>/tin" → ["", "doi-ai", "chat", "<ma>", "tin"]
    if len(phan) < 3 or phan[0] != "" or phan[1] != "doi-ai":
        raise _Loi(404, "khong_co_api", "không có API này")
    cac = tuple(phan[2:])
    than = than if isinstance(than, dict) else {}

    def chi(*cho_phep: str):
        if pt not in cho_phep:
            raise _Loi(405, "sai_phuong_thuc", "sai phương thức")

    if cac == ("ban-doi",):
        chi("GET")
        return 200, _ban_doi(kho_chat, danh_ba_fn, kho_viec, hm)
    if cac == ("chat",):
        chi("GET", "POST")
        return _g_chat_gan_nhat(truy_van, kho_chat) if pt == "GET" else _p_chat(than, quan_ly)
    if len(cac) == 2 and cac[0] == "chat":
        chi("GET")
        return _g_chat(cac[1], truy_van, kho_chat, poll)
    if len(cac) == 3 and cac[0] == "chat" and cac[2] in ("tin", "dong", "dung", "mo-khoa"):
        chi("POST")
        if cac[2] == "tin":
            return _p_tin(cac[1], than, quan_ly)
        if cac[2] == "dong":
            return _p_dong(cac[1], quan_ly, kho_chat)
        if cac[2] == "dung":
            return _p_dung(cac[1], quan_ly, kho_chat)
        return _p_mo_khoa(cac[1], quan_ly)
    if len(cac) == 3 and cac[0] == "agent" and cac[2] == "mo-hinh":
        chi("POST")
        return _p_mo_hinh(cac[1], than, kho_chat, danh_ba_fn)
    raise _Loi(404, "khong_co_api", "không có API này")


def _la_khoa_tam(e: sqlite3.Error) -> bool:
    """Lỗi SQLite chỉ là khoá/bận tạm (`database is locked`, `table ... is locked`, `busy`) hoặc không phải lỗi CSDL hỏng
    (lỗi con như `IntegrityError`/`ProgrammingError` là lỗi lập trình, không phải DB hỏng) → KHÔNG báo "Đội AI tắt"."""
    if type(e) not in (sqlite3.OperationalError, sqlite3.DatabaseError):
        return True
    m = str(e).lower()
    return "locked" in m or "busy" in m


def _nguon_sqlite(e: BaseException) -> str | None:
    """Lỗi sqlite phát sinh từ kho nào, theo các khung của traceback: có khung module `kho_viec` → "runner" (`runner.db`);
    không thì có khung module `doi_ai_kho` → "doi_ai" (`doi_ai.db`); còn lại None (không xác định → coi là lỗi lạ)."""
    ten: set[str] = set()
    tb = e.__traceback__
    while tb is not None:
        ten.add(str(tb.tb_frame.f_globals.get("__name__", "")).rsplit(".", 1)[-1])
        tb = tb.tb_next
    if "kho_viec" in ten:
        return "runner"
    return "doi_ai" if "doi_ai_kho" in ten else None


def xu_ly_doi_ai(phuong_thuc: str, duong: str, truy_van: dict, than: dict | None, quan_ly: QuanLyChat,
                 kho_chat: KhoDoiAi, danh_ba_fn: Callable[[], list[dict]], kho_viec: KhoViec, duong_runner_db: str,
                 hm: dict, *, gioi_han_poll: GioiHanPoll | None = None) -> tuple[int, dict]:
    """Xử lý một request `/doi-ai/...` → (mã HTTP, thân JSON). KHÔNG ném. `duong_runner_db` giữ trong chữ ký theo hợp
    đồng (§14 DA-B4); bảng đội đọc `runner.db` qua `kho_viec` nên hiện chưa dùng."""
    try:
        return _dieu_phoi(phuong_thuc, duong, truy_van if isinstance(truy_van, dict) else {}, than, quan_ly, kho_chat,
                          danh_ba_fn, kho_viec, hm, gioi_han_poll or _POLL_MAC_DINH)
    except _Loi as e:
        return e.ma_http, e.than
    except CuocChatBiKhoa as e:
        return 409, {"ma": e.ma, "nhan": _NHAN_KHOA.get(e.ma, _NHAN_KHOA["khoa_khac"]), "khoa_ly_do": e.khoa_ly_do}
    except KhongCoCuocChat:
        return 404, {"ma": "khong_co_cuoc_chat", "nhan": "không có cuộc chat này"}
    except CuocChatDaThay as e:
        return 409, {"ma": e.ma, "nhan": "cuộc chat này đã được thay bằng cuộc chat mới của agent; gửi tin ở cuộc chat mới"}
    except PhienCuDangDong:
        return 409, {"ma": "phien_cu_dang_dong", "nhan": "phiên chat cũ của agent này đang đóng, thử lại sau vài giây"}
    except CuocChatConTinCho:
        return 409, {"ma": "con_tin_cho", "nhan": "còn tin chưa được trả lời, chờ xong hoặc bấm Dừng rồi đóng"}
    except VuotHanMucDoiAi as e:                  # TRƯỚC VuotHanMuc (lớp cha)
        return 429, {"ma": e.ma, "nhan": e.nhan}
    except VuotHanMuc as e:
        return 429, {"ma": "han_muc", "nhan": str(e)}
    except KhongCapQuyenChat as e:                # TRƯỚC ThamSoLoi (lớp cha)
        # 409 chứ không 403: Worker `goiMayNha` đổi MỌI 401/403 của máy nhà thành 502 "khoá lệch" (che mất lỗi này)
        return 409, {"ma": "khong_cap_quyen", "nhan": str(e)}
    except ThamSoLoi as e:
        return 400, {"ma": "sai_dinh_dang", "nhan": str(e)}
    except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
        if _la_khoa_tam(e):                       # khoá tạm (database is locked/busy): lỗi tạm, giữ 500 như lỗi lạ
            log.exception("doi_ai.db bận khi xử lý %s %s", phuong_thuc, duong)
            return 500, {"ma": "loi_noi_bo", "nhan": "lỗi nội bộ Đội AI (xem log máy nhà)"}
        if _nguon_sqlite(e) != "doi_ai":          # runner.db (KhoViec) hoặc không xác định: KHÔNG báo "Đội AI tắt"
            log.exception("lỗi sqlite không thuộc doi_ai.db khi xử lý %s %s", phuong_thuc, duong)
            return 500, {"ma": "loi_noi_bo", "nhan": "lỗi nội bộ Đội AI (xem log máy nhà)"}
        log.exception("doi_ai.db hỏng/không dùng được khi xử lý %s %s", phuong_thuc, duong)
        return 503, {"tat": True, "ly_do": "doi_ai_db"}
    except Exception:  # noqa: BLE001 — chốt chặn cuối: không để ngoại lệ thoát khỏi handler (§14 DA-B4)
        log.exception("lỗi bất ngờ khi xử lý %s %s", phuong_thuc, duong)
        return 500, {"ma": "loi_noi_bo", "nhan": "lỗi nội bộ Đội AI (xem log máy nhà)"}
