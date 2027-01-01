"""QuanLyChat — điều khiển các phiên chat sống của Đội AI (phiếu DA-A1, docs/doi-ai.md §4.2, §4.3, §5.4, §7, §8).

Chat chạy NGOÀI các làn `gpu`/`nhe`: mỗi cuộc chat một luồng chạy `PhienSong.chay`, dòng "gương" `viec` loại
`doi_ai_chat` chỉ để đi qua MỘT bộ đếm chi phí/hạn mức (`runner.db`); tin và trạng thái cuộc chat nằm ở `doi_ai.db`.

Quy ước khoá (CL16, §4.3, §17):
- `khoa_ghi` (do `tao_handler` đưa vào qua `dat_khoa_ghi`; `threading.Lock` KHÔNG tái nhập) là khoá NGOÀI,
  `_khoa_chat(ma)` là khoá TRONG: luôn `khoa_ghi` → `_khoa_chat`, KHÔNG BAO GIỜ lấy `khoa_ghi` khi đang giữ `_khoa_chat`.
- `_khoa_chat` KHÔNG giữ khi gọi `PhienSong.chay`, khi chờ/ngủ/join, hay khi `ghi_audit`. Hàm đuôi `_k` giả định
  người gọi ĐÃ giữ `_khoa_chat` (và, với `_sinh_phien_k`, cả `khoa_ghi`); chúng không được lấy khoá nào thêm.
- `gui_tin` chỉ GHI DB rồi nhờ `_sinh_phien_k` (trạng thái `rang`) hoặc `_gui_tiep_k` (đang chạy) đưa tin vào phiên;
  không có chỗ nào khác sinh tiến trình. Mỗi lần chỉ MỘT tin nằm trong `PhienSong`.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from contextlib import nullcontext
from pathlib import Path
from typing import Callable, Collection

from . import stream_json as sj
from . import thuc_thi as tt
from .danh_muc import LOAI_CHI_HE_THONG, MODEL_CLAUDE, lay_loai
from .doi_ai_audit import ghi_audit
from .doi_ai_danh_ba import (CHU_KHO, QUYEN_CHI_DOC, QUYEN_GIAO_VIEC, THAM_SO_CHO_PHEP, loc_tham_so,
                             mo_hinh_san_sang)
from .doi_ai_kho import KhoDoiAi, TrungMaBam
from .doi_ai_tien_ich import don_log_cu, trich_de_xuat
from .doi_ai_vai import ENV_CHAT, KhongCapQuyenChat, lap_lenh_chat
from .han_muc import HAN_MUC_TRAN, VuotHanMucDoiAi, kiem_sinh_moi, kiem_tin, ngay_vn
from .kho_viec import KhoViec
from .kieu import MoiTruong, SaiTrangThai, ThamSoLoi, TrungViec
from .phieu import lam_sach_chu
from .phien_song import CauHinhPhien, KetQuaPhien, PhienSong
from .theo_doi_phien import TheoDoiPhien, TinhTrang
from .vong_lap import tien_trinh_con_song

log = logging.getLogger("kho_runner.doi_ai_chat")

# ---------------------------------------------------------------- hằng số (đề xuất, CHƯA ĐO: §5.4 bảng hằng số)
LUOT_TOI_DA_S: float = 600.0          # R21: tin da_gui quá lâu chưa có result → giết (`luot_treo`)
GIU_LOG_CHAT_NGAY: int = 3            # R20: dọn <thu_muc_du_lieu>/doi_ai/log
NGUONG_SOM_S: float = 5.0             # chết sớm / mốc cộng ước lượng, MỘT đồng hồ từ `da_gui_luc`
BACKOFF_S: float = 5.0                # chờ trước khi respawn sau crash / loi_api
TOI_DA_SPAWN: int = 3                 # số lần sinh tiến trình / cửa sổ (`spawn_nhieu`)
CUA_SO_SPAWN_S: float = 600.0
NGUONG_THAT_BAI: int = 2              # `dem_that_bai` ≥ 2 → mọi tin chờ → loi
CUA_SO_THAT_BAI_S: float = 600.0      # sau ngần này giây không lỗi thì đếm lại từ 0
HE_SO_UOC_LUONG: float = 0.25         # ước lượng lượt không có result = doi_ai_usd_phien × 0,25 (hệ số thiết kế)
IM_LANG_S: float = 1.5                # `CauHinhPhien.im_lang_s`
CHO_THOAT_S: float = 90.0             # `CauHinhPhien.cho_thoat_s`
TOI_DA_KY_TU_TIN = 2000
TOI_DA_KY_TU_LUU = 20000
CAT_AUDIT = 200
CHO_JOIN_S = 10.0
CHO_DONG_CU_S = 8.0                   # `mo_hoac_tiep` chờ phiên cũ đóng xong (Worker→runner chỉ chờ ~10 s, nên < 10)
CONG_CU_CHO_PHEP = frozenset({"Read", "Glob", "Grep"})

# Quy tắc ưu tiên nguyên nhân (§4.2): chỉ số nhỏ thắng. `loi_api` đứng cạnh `crash` (cùng nhóm lỗi, đường kết thúc thêm).
UU_TIEN_NN: tuple[str, ...] = ("chu_dung", "huy_viec", "soat_cong_cu", "loi_spawn", "crash", "loi_api",
                               "het_budget", "dat_luot", "chu_dong", "ranh", "khoi_dong_lai")
_HANG = {n: i for i, n in enumerate(UU_TIEN_NN)}
_TRUONG_PHONG = {"truong-phong-aff": ("aff", QUYEN_GIAO_VIEC), "truong-phong-culiapp": ("culiapp", QUYEN_CHI_DOC)}
_CAN_KHOA_GHI = object()              # dấu: nhánh `rang` cần giữ `khoa_ghi` → gọi lại với khoa_ghi


# ---------------------------------------------------------------- lỗi
def ma_tu_khoa(khoa_ly_do: str | None) -> str:
    """Ánh xạ TẬP `khoa_ly_do` → mã 409: có `con_song` → `khoa_con_song`; chỉ `soat_cong_cu` → `khoa_soat`; còn lại `khoa_khac`."""
    tap = {m for m in (khoa_ly_do or "").split(",") if m}
    if "con_song" in tap:
        return "khoa_con_song"
    if tap == {"soat_cong_cu"}:
        return "khoa_soat"
    return "khoa_khac"


class CuocChatBiKhoa(Exception):
    """`gui_tin` bị từ chối vì cuộc chat đang khoá (DA-B4 trả 409 `{ma, nhan, khoa_ly_do}`)."""

    def __init__(self, ma: str, khoa_ly_do: str = "") -> None:
        super().__init__(f"cuộc chat bị khoá ({ma}): {khoa_ly_do}")
        self.ma = ma
        self.khoa_ly_do = khoa_ly_do


class KhongCoCuocChat(LookupError):
    """Mã cuộc chat không tồn tại (DA-B4 trả 404)."""


class CuocChatConTinCho(Exception):
    """`dong_cuoc_chat` bị từ chối vì còn tin chưa trả lời (DA-B4 trả 409; §4.2 nguyên nhân `chu_dong`)."""

    ma = "con_tin_cho"


class PhienCuDangDong(Exception):
    """`mo_hoac_tiep` đã ra lệnh đóng phiên cũ nhưng nó chưa kết thúc trong `CHO_DONG_CU_S` (DA-B4 trả 409
    `phien_cu_dang_dong`; thử lại sau vài giây: phiên cũ vẫn đang được đóng, KHÔNG bị giết mù)."""

    ma = "phien_cu_dang_dong"

    def __init__(self, ma_chat: str) -> None:
        super().__init__(f"phiên của cuộc chat cũ {ma_chat} chưa đóng xong")
        self.ma_chat = ma_chat


class CuocChatDaThay(Exception):
    """Cuộc chat đã (hoặc đang) được thay bằng cuộc chat MỚI của cùng agent: `gui_tin`/`mo_hoac_tiep` vào nó bị từ chối
    ngay, KHÔNG sinh phiên (DA-B4 trả 409 `cuoc_chat_da_thay`). Cờ "đã thay" = RAM `_da_thay` (suốt `mo_hoac_tiep`, đến
    khi cuộc mới được tạo) HOẶC DB: `cuoc_chat_gan_nhat(agent)` khác cuộc này (bền qua restart, không cần cột mới)."""

    ma = "cuoc_chat_da_thay"

    def __init__(self, ma_chat: str) -> None:
        super().__init__(f"cuộc chat {ma_chat} đã được thay bằng cuộc chat mới")
        self.ma_chat = ma_chat


# ---------------------------------------------------------------- đề xuất việc (§7.1)
def _kiem_de_xuat(loai_viec: str, tham_so: dict, mt: MoiTruong | None = None, dot_bat: int | None = None) -> dict | None:
    """Bước `kiem` của `trich_de_xuat`, theo ĐÚNG thứ tự §7.1: (1) `lay_loai` (loại `LOAI_CHI_HE_THONG` → None) và loại
    phải có mục trong `THAM_SO_CHO_PHEP`; (2) lọc danh sách trắng (`loc_tham_so`); (3) `kiem_tham_so` trên tham số ĐÃ LỌC.
    `ThamSoLoi` ở (3) vì THIẾU tham số bắt buộc (khoá nhạy cảm đã bỏ) → vẫn giữ thẻ (chủ chọn tay); sai kiểu → None;
    lỗi lạ → `log.exception` rồi None."""
    try:
        loai = lay_loai(loai_viec, int(dot_bat if dot_bat is not None else HAN_MUC_TRAN["dot_bat"]))
    except ThamSoLoi:
        return None
    if loai_viec in LOAI_CHI_HE_THONG or loai_viec not in THAM_SO_CHO_PHEP:
        return None
    loc, khoa_bo = loc_tham_so(loai_viec, tham_so)
    try:
        chuan = loai.kiem_tham_so(dict(loc), mt)
    except ThamSoLoi:                                  # tham số sai/thiếu: phân biệt thiếu (giữ thẻ) / sai (bỏ)
        thieu = [m["ten"] for m in loai.tham_so if m.get("bat_buoc") and m["ten"] not in loc]
        if not thieu:
            return None
        return {"tham_so": loc, "khoa_bo": sorted(set(khoa_bo) | set(thieu))}
    except Exception:  # noqa: BLE001 — lỗi lạ của `kiem_tham_so` (không phải ThamSoLoi): KHÔNG nuốt im, bỏ đề xuất
        log.exception("kiem_tham_so của loại %s ném lỗi lạ khi kiểm đề xuất; bỏ đề xuất", loai_viec)
        return None
    return {"tham_so": chuan if isinstance(chuan, dict) else loc, "khoa_bo": khoa_bo}


def _tach_khoa(chuoi: str | None) -> set[str]:
    return {m for m in (chuoi or "").split(",") if m}


# ---------------------------------------------------------------- trạng thái RAM
class _TrangChat:
    """Trạng thái RAM của MỘT cuộc chat (ghi/đọc dưới `_khoa_chat` của nó, trừ `phien` đọc đếm không khoá)."""

    def __init__(self) -> None:
        self.phien: _Phien | None = None
        self.dem_that_bai = 0
        self.that_bai_luc: float | None = None       # monotonic của lần lỗi gần nhất
        self.spawns: list[float] = []                # monotonic mỗi lần sinh tiến trình
        self.loi_spawn_lien_tiep = 0
        self.so_lan_spawn = 0
        self.luong: threading.Thread | None = None


class _Phien:
    """MỘT tiến trình `claude` của cuộc chat (đời sống một lần spawn)."""

    def __init__(self, ma: str, agent: str, guong_id: str, phien: PhienSong, td: TheoDoiPhien,
                 soat: sj.SoatCongCu, n: int, quyen: int = QUYEN_CHI_DOC) -> None:
        self.ma, self.agent, self.guong_id, self.phien, self.td, self.soat, self.n = ma, agent, guong_id, phien, td, soat, n
        self.quyen = quyen                            # mức quyền chat của agent (§7.1: đề xuất việc CHỈ từ mức giao việc)
        self.huy = threading.Event()
        self.nn: str | None = None
        self.nn_ct: dict = {}
        self.moc_stt = 0
        self.hang_da_gui: deque[int] = deque()
        self.pid: int | None = None
        self.pid_tao_luc: float | None = None
        self.da_co_result = False
        self.tin_dau_luc: float | None = None
        self.spawn_luc = time.time()
        self.hoat_dong_cuoi = time.monotonic()
        self.loi_subtype: str | None = None
        self.loi_stt: int | None = None
        self.da_xu_ly_loi = 0
        self.da_xu_ly_kl = 0
        self.luot_ghi = 0
        self.so_result = 0
        self.da_dat_phien = False
        self.da_bao_loi_cb = False
        self.da_ket_thuc = False
        self.ph1: _Pha1 | None = None


class _Pha1:
    def __init__(self) -> None:
        self.nn = ""
        self.den_guong: str | None = None
        self.ghi_chu = ""
        self.uoc_n = 0
        self.khong_giet_duoc = False
        self.da_huy = False
        self.recs: list[dict] = []


# ---------------------------------------------------------------- QuanLyChat
class QuanLyChat:
    def __init__(self, kho_chat: KhoDoiAi, kho_viec: KhoViec, hm: dict,
                 danh_ba_fn: Callable[[], list[dict]], mt: MoiTruong,
                 thu_muc_du_lieu, duong_runner_db: str,
                 che: Callable[[str], str], canh_bao: list[str], *,
                 chay_tien_trinh: Callable | None = None,
                 luot_toi_da_s: float = LUOT_TOI_DA_S,
                 giu_log_ngay: int = GIU_LOG_CHAT_NGAY) -> None:
        self._kho_chat = kho_chat
        self._kho_viec = kho_viec
        self._hm = hm
        self._danh_ba_fn = danh_ba_fn
        self._mt = mt
        self._thu_muc = Path(thu_muc_du_lieu)
        self._duong_runner_db = str(duong_runner_db)
        self._che = che
        self._canh_bao = canh_bao                    # CHÍNH list của runner: chỉ `append`
        self._chay_tien_trinh = chay_tien_trinh or PhienSong
        self._luot_toi_da_s = float(luot_toi_da_s)
        self._giu_log_ngay = int(giu_log_ngay)
        self._khoa_ghi: threading.Lock | None = None
        self._khoa_ds = threading.Lock()             # khoá LÁ: chỉ bảo vệ hai dict dưới, không lấy khoá nào khi giữ
        self._khoa_cua: dict[str, threading.RLock] = {}
        self._trang: dict[str, _TrangChat] = {}
        self._dung = threading.Event()
        # cuộc chat cũ đang bị `mo_hoac_tiep` thay (đếm số lần, dưới `_khoa_ds`): giữ từ trước khi đóng phiên ĐẾN KHI cuộc
        # mới đã tạo (hoặc lỗi: `finally`). Trong lúc đó `gui_tin`/`mo_hoac_tiep` vào cuộc cũ → `CuocChatDaThay`.
        self._da_thay: dict[str, int] = {}
        # `PhienCuDangDong`: luồng cũ chưa đóng kịp → pha 2(b) CỦA ĐÚNG LUỒNG ĐÓ huỷ tin chờ (`loi`). Khoá theo luồng nên
        # nếu luồng chết trước pha 2(b) thì mục này vô hại (không áp cho luồng/phiên sau).
        self._huy_o_2b: dict[str, threading.Thread] = {}

    # ------------------------------------------------------------ khoá và trạng thái
    def dat_khoa_ghi(self, khoa: threading.Lock) -> None:
        """Gắn `khoa_ghi` của `tao_handler` (khuôn captcha `api.py:850-851`). Gọi SAU `khoi_phuc()`."""
        self._khoa_ghi = khoa

    def _can_khoa_ghi(self) -> threading.Lock:
        if self._khoa_ghi is None:
            raise RuntimeError("chưa gắn khoá ghi")
        return self._khoa_ghi

    def _khoa_chat(self, ma: str) -> threading.RLock:
        with self._khoa_ds:
            k = self._khoa_cua.get(ma)
            if k is None:
                k = self._khoa_cua[ma] = threading.RLock()
            return k

    def _tc(self, ma: str) -> _TrangChat:
        with self._khoa_ds:
            t = self._trang.get(ma)
            if t is None:
                t = self._trang[ma] = _TrangChat()
            return t

    def so_phien_song(self) -> int:
        with self._khoa_ds:
            return sum(1 for t in self._trang.values() if t.phien is not None)

    def _bao(self, thong_diep: str) -> None:
        log.error("%s", thong_diep)
        self._canh_bao.append(thong_diep)

    # ------------------------------------------------------------ tiện ích nhỏ
    def _ngay_hom_nay(self) -> str:
        return ngay_vn(self._mt.bay_gio()).isoformat()

    def _het_han_s(self) -> float:
        return float(self._hm.get("doi_ai_het_han_tin_s", HAN_MUC_TRAN["doi_ai_het_han_tin_s"]))

    def _dot_bat(self) -> int:
        v = self._hm.get("dot_bat", HAN_MUC_TRAN["dot_bat"])
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else int(HAN_MUC_TRAN["dot_bat"])

    def _usd_phien(self) -> float:
        return float(self._hm.get("doi_ai_usd_phien", HAN_MUC_TRAN["doi_ai_usd_phien"]))

    def _su_kien(self, ma: str, loai: str, noi_dung: str, **thong_tin) -> None:
        """Sự kiện hệ thống của cuộc chat (không ném)."""
        try:
            self._kho_chat.them_tin(ma, "he_thong", loai, lam_sach_chu(self._che(noi_dung), 2000), thong_tin or None)
        except Exception as e:  # noqa: BLE001
            log.error("không ghi được sự kiện %s của cuộc chat %s: %s", loai, ma, e)

    def _muc(self, agent: str) -> dict:
        """Mục danh bạ của agent (hoặc trưởng phòng ảo). Quyền 0/lạ → KhongCapQuyenChat."""
        for m in self._danh_ba_fn():
            if isinstance(m, dict) and m.get("ma") == agent:
                if m.get("quyen") not in (QUYEN_CHI_DOC, QUYEN_GIAO_VIEC):
                    raise KhongCapQuyenChat(f"agent {agent!r} chưa được cấp chat (quyền {m.get('quyen')!r})")
                return m
        if agent in _TRUONG_PHONG:
            nhom, quyen = _TRUONG_PHONG[agent]
            return {"ma": agent, "ten_hien": agent, "nhom": nhom, "quyen": quyen}
        raise KhongCapQuyenChat(f"agent {agent!r} không có trong danh bạ")

    # ------------------------------------------------------------ audit (CHỈ gọi ngoài `_khoa_chat`)
    def _rec_audit(self, p: _Phien, ten: str | None, inp: dict | None = None, ly_do: str | None = None) -> dict:
        rec: dict = {"luc": time.time(), "cuoc_chat": p.ma, "agent": p.agent}
        if ten is not None:
            rec["ten_cong_cu"] = ten
        if isinstance(inp, dict):
            dd = inp.get("file_path") or inp.get("path") or (inp.get("pattern") if ten == "Glob" else None)
            if isinstance(dd, str) and dd:
                rec["duong_dan"] = self._che(dd)[:CAT_AUDIT]
            rec["khoa_tham_so"] = sorted(str(k) for k in inp)
        if ly_do:
            rec["ly_do"] = self._che(str(ly_do))[:CAT_AUDIT]
        return rec

    def _ghi_audit_ds(self, recs: list[dict]) -> None:
        for r in recs:
            try:
                ghi_audit(self._thu_muc, r)
            except Exception as e:  # noqa: BLE001 — ghi_audit không ném, nhưng mock/lỗi lạ cũng không được giết callback
                log.error("ghi_audit lỗi: %s", e)

    # ------------------------------------------------------------ API: mở/tiếp
    def mo_hoac_tiep(self, agent: str, mo_hinh: str | None = None, *, moi: bool = False) -> dict:
        """Cuộc chat gần nhất của agent nếu cùng mô hình (`moi=False`), không thì tạo cuộc mới. `{ma, moi}`.
        Tạo cuộc MỚI mà agent còn phiên cũ (`dang_chay`/`dang_dong`) → ĐÓNG phiên cũ trước (§5.1 "Cuộc cũ đóng"): gương
        khoá theo agent nên phiên cũ sống sẽ làm tin đầu của cuộc mới gặp `TrungViec`. Có thể ném `CuocChatConTinCho`
        (còn tin chờ), `CuocChatBiKhoa` (phiên cũ đã khoá: không giết mù) hoặc `PhienCuDangDong` (chưa đóng xong)."""
        self._muc(agent)                                         # quyền 0/lạ → KhongCapQuyenChat
        mh = mo_hinh or self._kho_chat.doc_mo_hinh(agent) or MODEL_CLAUDE
        if not mo_hinh_san_sang(mh):
            raise ThamSoLoi(f"mô hình {mh!r} chưa sẵn sàng")
        cu = self._kho_chat.cuoc_chat_gan_nhat(agent)
        if cu is not None and self._dang_thay(cu["ma"]):
            raise CuocChatDaThay(cu["ma"])                       # đang có yêu cầu thay khác: lỗi rõ, không trả cuộc sắp bị thay
        if cu is None:
            return {"ma": self._kho_chat.tao_cuoc_chat(agent, mh), "moi": True}
        if not moi and (cu.get("mo_hinh") or MODEL_CLAUDE) == mh:
            return {"ma": cu["ma"], "moi": False}
        ma_cu = cu["ma"]
        self._danh_dau_thay(ma_cu)                               # giữ ĐẾN KHI cuộc mới đã tạo (P2-1) / lỗi (P3-2)
        dang_dong = None
        try:
            with self._khoa_chat(ma_cu):                         # chờ `gui_tin` đang dở (đã qua kiểm cờ) xong
                pass
            cu = self._kho_chat.doc_cuoc_chat(ma_cu) or cu       # đọc lại: có thể vừa sinh phiên
            for ma_p in self._cuoc_chat_con_phien(agent, cu):
                dang_dong = ma_p
                self._dong_phien_cu(ma_p)
            dang_dong = None
            return {"ma": self._kho_chat.tao_cuoc_chat(agent, mh), "moi": True}
        except PhienCuDangDong:
            luong = self._tc(dang_dong).luong if dang_dong else None
            if luong is not None and luong.is_alive():           # P3-4: pha 2(b) của luồng đó sẽ huỷ tin chờ → `loi`
                self._huy_o_2b[dang_dong] = luong
            raise
        finally:
            self._bo_danh_dau_thay(ma_cu)

    def _dang_thay(self, ma: str) -> bool:
        with self._khoa_ds:
            return self._da_thay.get(ma, 0) > 0

    def _danh_dau_thay(self, ma: str) -> None:
        with self._khoa_ds:
            self._da_thay[ma] = self._da_thay.get(ma, 0) + 1

    def _bo_danh_dau_thay(self, ma: str) -> None:
        with self._khoa_ds:
            n = self._da_thay.get(ma, 0) - 1
            if n > 0:
                self._da_thay[ma] = n
            else:
                self._da_thay.pop(ma, None)

    def _da_bi_thay(self, cc: dict) -> bool:
        """Cờ RAM (đang thay) HOẶC DB: cuộc gần nhất của agent không phải cuộc này (đã có cuộc mới; bền qua restart)."""
        if self._dang_thay(cc["ma"]):
            return True
        moi_nhat = self._kho_chat.cuoc_chat_gan_nhat(cc["agent"])
        return moi_nhat is not None and moi_nhat["ma"] != cc["ma"]

    def _cuoc_chat_con_phien(self, agent: str, cu: dict | None) -> list[str]:
        """Mã các cuộc chat của agent còn phiên: cuộc gần nhất ở `dang_chay`/`dang_dong`, và mọi cuộc có `PhienSong` trong RAM."""
        ds: list[str] = []
        if cu is not None and cu.get("trang_thai") in ("dang_chay", "dang_dong"):
            ds.append(cu["ma"])
        with self._khoa_ds:
            ds += [ma for ma, t in self._trang.items()
                   if t.phien is not None and t.phien.agent == agent and ma not in ds]
        return ds

    def _dong_phien_cu(self, ma: str) -> None:
        """Đóng phiên của cuộc chat cũ THEO ĐÚNG đường `dong_cuoc_chat`, rồi chờ nó kết thúc (NGOÀI mọi khoá: pha 2(a)
        cần `khoa_ghi`). Bị khoá → `CuocChatBiKhoa`; còn tin chờ → `CuocChatConTinCho`; chưa xong → `PhienCuDangDong`."""
        with self._khoa_chat(ma):
            cc = self._kho_chat.doc_cuoc_chat(ma)
            khoa = cc.get("khoa_ly_do") if cc else None
            if khoa:
                raise CuocChatBiKhoa(ma_tu_khoa(khoa), khoa)
            tc = self._tc(ma)
            p = tc.phien
            luong = tc.luong
            if p is not None and not p.da_ket_thuc:
                self.dong_cuoc_chat(ma)                          # RLock: lấy lại `_khoa_chat` an toàn; có thể CuocChatConTinCho
        if luong is not None:
            luong.join(timeout=CHO_DONG_CU_S)                    # không giữ khoá khi chờ
            if luong.is_alive():
                raise PhienCuDangDong(ma)
        cc = self._kho_chat.doc_cuoc_chat(ma)
        khoa = cc.get("khoa_ly_do") if cc else None
        if khoa:                                                 # đóng xong mà tiến trình không giết được (`con_song`)
            raise CuocChatBiKhoa(ma_tu_khoa(khoa), khoa)

    # ------------------------------------------------------------ API: gửi tin
    @staticmethod
    def _tra_dup(t: dict) -> dict:
        return {"stt": t["stt"], "dup": True, "trang_thai": t["trang_thai"]}

    def gui_tin(self, ma: str, noi_dung: str, ma_bam: str, boi: str) -> dict:
        """Ghi tin chủ (`cho_tra_loi`) rồi nhờ `_sinh_phien_k`/`_gui_tiep_k` đưa vào phiên. Bước 0a: gửi lại hợp lệ → `dup`."""
        self._can_khoa_ghi()
        if not isinstance(noi_dung, str) or not noi_dung.strip() or len(noi_dung) > TOI_DA_KY_TU_TIN:
            raise ThamSoLoi(f"noi_dung phải là chuỗi 1..{TOI_DA_KY_TU_TIN} ký tự")
        if not isinstance(ma_bam, str) or not ma_bam.strip() or len(ma_bam) > 100:
            raise ThamSoLoi("ma_bam phải là chuỗi 1..100 ký tự")
        if boi not in CHU_KHO:
            raise ThamSoLoi(f"boi không hợp lệ: {boi!r}")
        trung = self._kho_chat.tra_ma_bam(ma, ma_bam)          # bước 0a: TRƯỚC khoá/hạn mức
        if trung is not None:
            return self._tra_dup(trung)
        kq: object = _CAN_KHOA_GHI
        for co_ghi in (False, True):
            with (self._khoa_ghi if co_ghi else nullcontext()):
                with self._khoa_chat(ma):
                    kq = self._gui_tin_k(ma, noi_dung, ma_bam, boi, co_ghi)
            if kq is not _CAN_KHOA_GHI:
                break
        return kq  # type: ignore[return-value]

    def _gui_tin_k(self, ma: str, noi_dung: str, ma_bam: str, boi: str, co_ghi: bool):
        cc = self._kho_chat.doc_cuoc_chat(ma)
        if cc is None:
            raise KhongCoCuocChat(ma)
        if self._da_bi_thay(cc):                                 # TRƯỚC mọi ghi/sinh phiên (P1-1/P2-1)
            raise CuocChatDaThay(ma)
        khoa = cc.get("khoa_ly_do")
        if khoa:
            raise CuocChatBiKhoa(ma_tu_khoa(khoa), khoa)
        kiem_tin(self._hm, lambda: self._kho_chat.dem_tin_chu_ngay(self._ngay_hom_nay()))
        rang = cc["trang_thai"] == "rang"
        if rang:
            if not co_ghi:
                return _CAN_KHOA_GHI
            self._muc(cc["agent"])
            tc = self._tc(ma)
            if self._so_spawn_gan(tc) >= TOI_DA_SPAWN:
                raise VuotHanMucDoiAi("spawn_nhieu", f"đã mở phiên {TOI_DA_SPAWN} lần trong {CUA_SO_SPAWN_S / 60:g} phút; "
                                                     "thử lại sau")
            kiem_sinh_moi(self._kho_viec, self._hm, self._duong_runner_db, self.so_phien_song())
        try:
            stt = self._kho_chat.them_tin(ma, "chu", "van_ban", noi_dung,
                                          {"boi": boi, "trang_thai": "cho_tra_loi"}, ma_bam)
        except TrungMaBam:
            t = self._kho_chat.tra_ma_bam(ma, ma_bam)
            if t is None:
                raise
            return self._tra_dup(t)
        if rang:
            self._sinh_phien_k(ma)
        elif cc["trang_thai"] == "dang_chay":
            self._gui_tiep_k(ma)
        return {"stt": stt, "dup": False, "trang_thai": "cho_tra_loi"}

    # ------------------------------------------------------------ đưa tin vào phiên (dưới `_khoa_chat`)
    def _gui_tiep_k(self, ma: str) -> bool:
        """Tin `cho_tra_loi` đầu hàng → `da_gui` → `PhienSong.gui`, CHỈ KHI không còn tin `da_gui` (mỗi lần một tin)."""
        p = self._tc(ma).phien
        if p is None or p.nn is not None or p.da_ket_thuc:
            return False
        self._kho_chat.het_han_tin(ma, time.time() - self._het_han_s())
        while True:
            tin = self._kho_chat.tin_cho_gui_dau(ma)
            if tin is None:
                return False
            try:
                # tin này ĐÃ được đếm khi nhận (202): kiểm lại trừ chính nó, tránh tự chặn tin thứ `doi_ai_tin_ngay`
                kiem_tin(self._hm, lambda: max(0, self._kho_chat.dem_tin_chu_ngay(self._ngay_hom_nay()) - 1))
            except VuotHanMucDoiAi as e:
                self._kho_chat.dat_trang_thai_tin(ma, tin["stt"], ["cho_tra_loi"], "het_han", e.nhan)
                self._su_kien(ma, "loi", f"tin bị bỏ: {e.nhan}")
                continue
            break
        stt = tin["stt"]
        if not self._kho_chat.dat_trang_thai_tin(ma, stt, ["cho_tra_loi"], "da_gui"):
            return False
        p.hang_da_gui.append(stt)
        if p.tin_dau_luc is None:
            p.tin_dau_luc = time.time()
        p.hoat_dong_cuoi = time.monotonic()
        if not p.phien.gui(tin["noi_dung"]):
            self._kho_chat.dat_trang_thai_tin(ma, stt, ["da_gui"], "cho_tra_loi")
            try:
                p.hang_da_gui.remove(stt)
            except ValueError:
                pass
            return False
        return True

    # ------------------------------------------------------------ nguyên nhân kết thúc
    def _dat_nn_k(self, p: _Phien, nn: str, **chi_tiet) -> bool:
        """Đặt nguyên nhân; nguyên nhân ưu tiên cao hơn thắng, không bị nguyên nhân thấp hơn ghi đè."""
        if p.nn is not None and _HANG[p.nn] <= _HANG[nn]:
            return False
        p.nn, p.nn_ct = nn, chi_tiet
        if nn in ("chu_dung", "huy_viec"):
            tin = self._kho_chat.doc_tin(p.ma, 0, 1 << 40)
            p.moc_stt = max((t["stt"] for t in tin), default=0)      # tin có stt > mốc là tin MỚI của chủ
        return True

    def _dong_phien_k(self, p: _Phien, giet: str | None = None) -> None:
        """`cuoc_chat` → `dang_dong` (CAS) rồi `PhienSong.dong()` hoặc `giet(giet)`: gui_tin xen vào chỉ ghi DB."""
        try:
            self._kho_chat.dat_trang_thai_cas(p.ma, ["dang_chay"], "dang_dong")
        except Exception as e:  # noqa: BLE001 — DB lỗi KHÔNG được chặn việc đóng/giết (nn đã đặt, tiến trình sẽ kẹt mãi)
            log.exception("không chuyển được cuộc chat %s sang dang_dong", p.ma)
            self._bao(f"cuộc chat {p.ma}: không chuyển được sang dang_dong khi đóng phiên ({type(e).__name__}: {e})")
        if giet:
            p.phien.giet(giet)
        else:
            p.phien.dong()

    def dung(self, ma: str) -> bool:
        """Chủ bấm Dừng: giết phiên đang trả lời. KHÔNG gọi khi giữ `khoa_ghi`. False = không có phiên (404)."""
        with self._khoa_chat(ma):
            p = self._tc(ma).phien
            if p is None or p.da_ket_thuc:
                # giữa pha 1 và pha 2 (`dang_dong`, tiến trình đã hết): tin đang chờ bị huỷ, KHÔNG spawn (§4.2 ma trận)
                cc = self._kho_chat.doc_cuoc_chat(ma)
                if (cc is not None and cc["trang_thai"] == "dang_dong"
                        and self._kho_chat.huy_tin_cho(ma, "huy", "chủ bấm Dừng")):
                    self._su_kien(ma, "van_ban", "đã dừng theo yêu cầu của chủ")
                    return True
                return False
            self._dat_nn_k(p, "chu_dung")
            self._dong_phien_k(p, giet="chu_dung")
        return True

    def dong_cuoc_chat(self, ma: str) -> bool:
        """Chủ bấm đóng: `nguyen_nhan=chu_dong` rồi `PhienSong.dong()`. Còn tin chờ → CuocChatConTinCho. False = không có phiên."""
        with self._khoa_chat(ma):
            p = self._tc(ma).phien
            if p is None or p.da_ket_thuc:
                return False
            if p.nn is not None:
                return True                                           # đang đóng rồi: idempotent
            if self._kho_chat.dem_tin_cho_tra_loi(ma) or self._kho_chat.tin_dang_gui(ma):
                raise CuocChatConTinCho(ma)
            self._dat_nn_k(p, "chu_dong")
            self._dong_phien_k(p)
        return True

    def dung_het(self) -> None:
        """Runner tắt: giết mọi phiên (tin chưa trả lời → `loi`), chờ các luồng kết thúc. Không giữ khoá khi chờ."""
        self._dung.set()
        with self._khoa_ds:
            tcs = list(self._trang.items())
        luong: list[threading.Thread] = []
        for ma, tc in tcs:
            with self._khoa_chat(ma):
                p = tc.phien
                if p is not None and not p.da_ket_thuc:
                    self._dat_nn_k(p, "khoi_dong_lai")
                    self._dong_phien_k(p, giet="runner dừng")
                if tc.luong is not None:
                    luong.append(tc.luong)
        for t in luong:
            t.join(timeout=CHO_JOIN_S)

    def mo_khoa(self, ma: str) -> bool:
        """Xoá CẢ TẬP cờ khoá (kiểm tay xong). True CHỈ khi đã xoá cờ; False nếu không khoá hoặc CAS `dang_dong → rang` thua."""
        cu = self._kho_chat.mo_khoa(ma)
        if cu is None:
            return False
        self._su_kien(ma, "van_ban", f"chủ xác nhận đã kiểm tay (mở khoá: {cu})")
        return True

    def don_log_cu(self, hien_tai: float | None = None) -> int:
        """Vỏ gọi `doi_ai_tien_ich.don_log_cu(<thu_muc_du_lieu>/doi_ai/log, giu_log_ngay, hien_tai)`."""
        return don_log_cu(self._thu_muc / "doi_ai" / "log", self._giu_log_ngay, hien_tai)

    # ------------------------------------------------------------ sinh tiến trình (giữ khoa_ghi + _khoa_chat)
    def _so_spawn_gan(self, tc: _TrangChat) -> int:
        moc = time.monotonic() - CUA_SO_SPAWN_S
        tc.spawns = [s for s in tc.spawns if s > moc]
        return len(tc.spawns)

    def _dem_that_bai(self, tc: _TrangChat) -> int:
        if tc.that_bai_luc is not None and time.monotonic() - tc.that_bai_luc > CUA_SO_THAT_BAI_S:
            tc.dem_that_bai, tc.that_bai_luc = 0, None
        return tc.dem_that_bai

    def _them_that_bai(self, tc: _TrangChat) -> int:
        self._dem_that_bai(tc)
        tc.dem_that_bai += 1
        tc.that_bai_luc = time.monotonic()
        return tc.dem_that_bai

    def _that_bai_sinh_k(self, ma: str, ly_do: str) -> None:
        """Không sinh được phiên (cấu hình/gương): mọi tin chờ → `loi` có thông báo rõ, cuộc chat vẫn `rang`."""
        self._kho_chat.huy_tin_cho(ma, "loi", self._che(ly_do)[:300])
        self._su_kien(ma, "loi", ly_do)

    def _tao_guong_k(self, ma: str, agent: str) -> dict:
        """Dòng gương `doi_ai_chat` ở `dang_chay` rồi `chuyen(dang_chay → dang_chay)` để đặt `bat_dau_luc` (§4.3, A-DA8).
        `TrungViec` mà pid cũ đã chết → đóng dòng cũ `loi`, thử lại ĐÚNG MỘT lần; `pid is None` = đang spawn, không vá."""
        ts = {"agent": agent, "cuoc_chat": ma}
        g = None
        for lan in (1, 2):
            try:
                g = self._kho_viec.tao("doi_ai_chat", agent, ts, "nhe", "dang_chay", "doi_ai")
                break
            except TrungViec as e:
                cu = e.viec
                pid = cu.get("pid")
                if lan == 2 or pid is None or tien_trinh_con_song(pid, cu.get("pid_tao_luc")):
                    raise
                try:
                    self._kho_viec.chuyen(cu["id"], [cu["trang_thai"]], "loi", "doi_ai", "pid cũ đã chết (vá TrungViec)",
                                          loi="pid cũ đã chết")
                except SaiTrangThai:
                    pass
        self._kho_viec.chuyen(g["id"], ["dang_chay"], "dang_chay", "doi_ai", "mở phiên chat")
        return g

    def _sinh_phien_k(self, ma: str) -> bool:
        """Sinh tiến trình cho cuộc chat `rang`: argv → gương → `dang_chay` → đưa tin đầu → bật luồng. Thất bại → tin `loi`."""
        tc = self._tc(ma)
        cc = self._kho_chat.doc_cuoc_chat(ma)
        if cc is None:
            return False
        agent = cc["agent"]
        try:
            muc = self._muc(agent)
            if cc["phien_da_tao"]:
                sid = cc.get("session_id")
            else:
                sid = str(uuid.uuid4())              # chưa từng init: session MỚI mỗi lần (không --resume vào hư vô)
                self._kho_chat.dat_phien(ma, sid, False)
            argv = lap_lenh_chat({**cc, "session_id": sid}, muc, self._hm, self._mt)
            n = tc.so_lan_spawn + 1
            thu_log = self._thu_muc / "doi_ai" / "log"
            cwd = self._thu_muc / "doi_ai" / "cwd" / ma
            thu_log.mkdir(parents=True, exist_ok=True)
            cwd.mkdir(parents=True, exist_ok=True)
        except (ThamSoLoi, OSError) as e:             # KhongCapQuyenChat là ThamSoLoi
            self._that_bai_sinh_k(ma, f"lỗi cấu hình phiên chat: {e}")
            return False
        self.don_log_cu()
        try:
            g = self._tao_guong_k(ma, agent)
        except TrungViec:
            self._that_bai_sinh_k(ma, "agent này đang có một phiên chat khác chạy; đóng phiên đó trước")
            return False
        except Exception as e:  # noqa: BLE001
            log.exception("không tạo được gương cho cuộc chat %s", ma)
            self._that_bai_sinh_k(ma, f"không tạo được dòng theo dõi phiên: {type(e).__name__}")
            return False
        luong = None
        try:                                           # từ sau khi có gương tới `luong.start()`: lỗi → hoàn tác gọn
            tc.so_lan_spawn = n
            tc.spawns.append(time.monotonic())
            self._kho_chat.dat_guong(ma, g["id"])
            self._kho_chat.dat_trang_thai(ma, "dang_chay")
            ch = CauHinhPhien(argv=argv, cwd=str(cwd), env=tt.env_toi_thieu(dict(ENV_CHAT)),
                              file_log=thu_log / f"{ma}-{n}.log", file_jsonl=thu_log / f"{ma}-{n}.jsonl",
                              im_lang_s=IM_LANG_S, cho_thoat_s=CHO_THOAT_S)
            td = TheoDoiPhien(self._dot_bat(), self._che)
            phien = self._chay_tien_trinh(ch, td, self._che)
            p = _Phien(ma, agent, g["id"], phien, td, sj.SoatCongCu(CONG_CU_CHO_PHEP), n, int(muc.get("quyen") or 0))
            tc.phien = p
            self._gui_tiep_k(ma)                       # tin đầu `da_gui` TRƯỚC khi luồng chạy: loi_spawn thấy đúng tin
            luong = threading.Thread(target=self._chay_luong, args=(p,), name=f"chat-{ma}-{n}", daemon=True)
            luong.start()
        except Exception as e:  # noqa: BLE001
            self._hoan_tac_sinh_k(ma, tc, g["id"], e)
            return False
        tc.luong = luong
        return True

    def _hoan_tac_sinh_k(self, ma: str, tc: _TrangChat, guong_id: str, loi: BaseException) -> None:
        """Sinh phiên hỏng sau khi đã có gương: mỗi bước hoàn tác có `try` RIÊNG (một bước hỏng không bỏ các bước sau):
        bỏ phiên khỏi RAM, tin chờ/`da_gui` → `loi`, gỡ gương khỏi cuộc chat, cuộc chat → `rang`, đóng gương `loi`."""
        log.error("sinh phiên chat %s lỗi, hoàn tác: %r", ma, loi, exc_info=loi)
        tc.phien = None
        ly = f"không mở được phiên chat ({type(loi).__name__})"

        def buoc(ten: str, f) -> None:
            try:
                f()
            except Exception as e:  # noqa: BLE001
                self._bao(f"cuộc chat {ma}: hoàn tác sinh phiên, bước {ten} lỗi ({type(e).__name__}: {e})")

        buoc("huy_tin", lambda: self._kho_chat.huy_tin_cho(ma, "loi", self._che(ly)[:300], gom_da_gui=True))
        buoc("dat_guong", lambda: self._kho_chat.dat_guong(ma, None))
        buoc("dat_rang", lambda: self._kho_chat.dat_trang_thai(ma, "rang"))
        buoc("dong_guong", lambda: self._dong_guong_loi_k(guong_id, ly))
        buoc("su_kien", lambda: self._su_kien(ma, "loi", ly))

    def _dong_guong_loi_k(self, guong_id: str, ly: str) -> None:
        try:
            self._kho_viec.chuyen(guong_id, ["dang_chay"], "loi", "doi_ai", self._che(ly)[:300], loi=self._che(ly)[:300])
        except SaiTrangThai as e:
            log.info("gương %s đã đóng/huỷ trước khi hoàn tác sinh phiên: %s", guong_id, e)

    # ------------------------------------------------------------ luồng cuộc chat
    def _chay_luong(self, p: _Phien) -> None:
        kq: KetQuaPhien | None = None
        loi: BaseException | None = None
        try:
            kq = p.phien.chay(lambda pid, tl: self._khi_bat_dau(p, pid, tl),
                              lambda sk, bay, d: self._khi_su_kien(p, sk, bay, d),
                              lambda tinh, bay: self._khi_nhip(p, tinh, bay), p.huy)
        except BaseException as e:  # noqa: BLE001 — mọi kết thúc đều qua _khi_ket_thuc (gương không bao giờ kẹt)
            loi = e
            log.warning("phiên chat %s kết thúc bằng ngoại lệ: %r", p.ma, e)
        try:
            self._khi_ket_thuc(p, kq, loi)
        except Exception as e:  # noqa: BLE001
            log.exception("_khi_ket_thuc của cuộc chat %s lỗi", p.ma)
            self._bao(f"cuộc chat {p.ma}: lỗi khi kết thúc phiên ({type(e).__name__}: {e})")

    def _khi_bat_dau(self, p: _Phien, pid: int, tl: float) -> None:
        """`Popen` đã trả pid: `ghi_pid` (DB chat) TRƯỚC, `ghi_tien_trinh` (gương) SAU (§5.1). Lỗi không giết phiên."""
        p.pid, p.pid_tao_luc = pid, tl
        for ten, f in (("ghi_pid", lambda: self._kho_chat.ghi_pid(p.ma, pid, tl)),
                       ("ghi_tien_trinh", lambda: self._kho_viec.ghi_tien_trinh(p.guong_id, pid, tl)),
                       ("đếm lần gọi", lambda: self._kho_viec.cong_chi_phi(p.guong_id, 0.0, 0, True))):
            try:
                f()
            except Exception as e:  # noqa: BLE001
                self._bao(f"cuộc chat {p.ma}: {ten} lỗi ({type(e).__name__}: {e})")

    def _loi_cb(self, p: _Phien, ten: str) -> None:
        """Callback ném: bắt, log, ghi MỘT sự kiện `loi`; không để PhienSong giết cây (§8)."""
        log.exception("callback %s của cuộc chat %s ném lỗi", ten, p.ma)
        if not p.da_bao_loi_cb:
            p.da_bao_loi_cb = True
            self._su_kien(p.ma, "loi", f"lỗi nội bộ khi xử lý sự kiện phiên ({ten})")

    # ------------------------------------------------------------ khi_su_kien (luồng đọc stdout)
    def _khi_su_kien(self, p: _Phien, sk: dict, bay: float, d: float) -> None:
        recs: list[dict] = []
        try:
            recs = self._su_kien_phien(p, sk, d)
        except Exception:  # noqa: BLE001
            self._loi_cb(p, "khi_su_kien")
        self._ghi_audit_ds(recs)                      # SAU khi đã nhả `_khoa_chat`

    def _su_kien_phien(self, p: _Phien, sk: dict, d: float) -> list[dict]:
        ma = p.ma
        recs: list[dict] = []
        p.hoat_dong_cuoi = time.monotonic()
        ngoai = p.soat.xet(sk)
        for ten, inp in sj.ten_cong_cu(sk):
            recs.append(self._rec_audit(p, ten, inp))
        if ngoai:
            ly = self._che(", ".join(ngoai))[:CAT_AUDIT]
            recs.append(self._rec_audit(p, None, None, f"giet:soat_cong_cu {ly}"))
            with self._khoa_chat(ma):
                if self._dat_nn_k(p, "soat_cong_cu", ly=ly) or p.nn == "soat_cong_cu":
                    self._kho_chat.dat_khoa(ma, "soat_cong_cu")
                    self._su_kien(ma, "loi", "phiên chat dùng công cụ ngoài danh sách; cuộc chat bị khoá", cong_cu=ly)
                    self._dong_phien_k(p, giet="soat_cong_cu")
            return recs
        sid = sj.la_khoi_tao(sk)
        if sid is not None and not p.da_dat_phien:
            p.da_dat_phien = True
            self._kho_chat.dat_phien(ma, sid, True)    # `phien_da_tao=1` CHỈ sau init (§5.1)
        if sj.la_cap_cao(sk):
            van_ban = sj.van_ban_assistant(sk)
            if van_ban:
                try:
                    self._luu_tin_agent(ma, van_ban, p.quyen)
                except Exception:  # noqa: BLE001 — lỗi lưu văn bản không được làm mất `result` (tin kẹt `da_gui`)
                    self._loi_cb(p, "luu_tin_agent")
            kq = sj.la_ket_qua(sk)
            if kq is not None:
                self._xu_ly_result(p, sk, kq, d)
        return recs

    def _luu_tin_agent(self, ma: str, van_ban: str, quyen: int = QUYEN_CHI_DOC) -> None:
        """Tin agent: `che` → `lam_sach_chu` TRƯỚC `them_tin` (§7.2); đề xuất việc trích từ văn bản assistant (§7.1)
        CHỈ khi agent có quyền giao việc (`quyen >= QUYEN_GIAO_VIEC`); quyền chỉ đọc thì không tạo thẻ."""
        da_che = self._che(van_ban)
        self._kho_chat.them_tin(ma, "agent", "van_ban", lam_sach_chu(da_che, TOI_DA_KY_TU_LUU))
        if quyen < QUYEN_GIAO_VIEC:
            return
        mt, dot = self._mt, self._dot_bat()
        for dx in trich_de_xuat(da_che, lambda loai, ts: _kiem_de_xuat(loai, ts, mt, dot)):
            try:
                thong_tin = {"loai_viec": dx["loai_viec"], "tham_so": dx["tham_so"], "ly_do": dx["ly_do"],
                             "khoa_bo": dx["khoa_bo"]}
                stt = self._kho_chat.them_tin(ma, "agent", "de_xuat_viec", lam_sach_chu(dx["ly_do"] or dx["loai_viec"], 500),
                                              thong_tin)
                self._kho_chat.them_de_xuat(ma, stt, dx["loai_viec"], dx["tham_so"], dx["ly_do"])
            except Exception as e:  # noqa: BLE001
                log.error("không ghi được đề xuất của cuộc chat %s: %s", ma, e)

    def _xu_ly_result(self, p: _Phien, sk: dict, kq: dict, d: float) -> None:
        """`result` cấp cao: cộng chi phí THẬT (phần chênh `d` của TheoDoiPhien), ánh xạ vào tin đầu hàng `da_gui` (§4.2).
        `kq["van_ban"]` KHÔNG dùng để đổi trạng thái gương hay tạo việc (§4.3 (a))."""
        ma = p.ma
        p.da_co_result = True
        p.so_result += 1
        so_moi = max(0, p.td.so_luot - p.luot_ghi)
        p.luot_ghi = p.td.so_luot
        try:
            self._kho_viec.cong_chi_phi(p.guong_id, d, so_moi, False)
        except Exception as e:  # noqa: BLE001
            self._bao(f"cuộc chat {ma}: không ghi được chi phí {d:.4f} USD vào gương {p.guong_id} ({type(e).__name__})")
        tc = self._tc(ma)
        with self._khoa_chat(ma):
            stt = p.hang_da_gui.popleft() if p.hang_da_gui else None
            if kq["loi"]:
                sub = sk.get("subtype")
                p.loi_subtype = sub if isinstance(sub, str) else ""
                p.loi_stt = stt
                if stt is not None:                       # chi phí THẬT `d` đã cộng ở trên: tin sang `loi` NGAY để pha 1
                    sub_che = self._che(p.loi_subtype)[:80]       # không coi là "phiên bị ngắt" và cộng ước lượng lần hai
                    ly = ("hết ngân sách phiên" if p.loi_subtype.startswith("error_max_budget")
                          else f"lỗi API/Claude ({sub_che or 'không rõ'})")
                    self._kho_chat.dat_trang_thai_tin(ma, stt, ["da_gui"], "loi", ly)
                return
            if stt is not None:
                self._kho_chat.danh_dau_da_tra_loi(ma, stt)
            tc.dem_that_bai, tc.that_bai_luc, tc.loi_spawn_lien_tiep = 0, None, 0
            if p.nn is not None:
                return
            usd = self._usd_phien()
            if p.td.chi_phi_usd >= usd:                # trần CỨNG của runner (§5.4), không tin --max-budget-usd
                self._dat_nn_k(p, "het_budget", ly="trần ngân sách phiên")
                self._su_kien(ma, "loi", "hết ngân sách phiên")
                self._dong_phien_k(p)
            elif p.so_result >= int(self._hm.get("doi_ai_luot_phien", HAN_MUC_TRAN["doi_ai_luot_phien"])):
                self._dat_nn_k(p, "dat_luot")
                self._dong_phien_k(p)

    # ------------------------------------------------------------ khi_nhip (mỗi NHIP_S)
    def _khi_nhip(self, p: _Phien, tinh: TinhTrang, bay: float) -> None:
        try:
            if p.da_ket_thuc:
                return
            g = self._kho_viec.lay(p.guong_id)
            huy_viec = g is not None and g.get("trang_thai") != "dang_chay"
            with self._khoa_chat(p.ma):
                recs = self._nhip_k(p, tinh, huy_viec)
        except Exception:  # noqa: BLE001
            self._loi_cb(p, "khi_nhip")
            return
        self._ghi_audit_ds(recs)

    def _nhip_k(self, p: _Phien, tinh: TinhTrang, huy_viec: bool) -> list[dict]:
        ma = p.ma
        recs: list[dict] = []
        if huy_viec:                                     # chủ Huỷ ở ⚙ Việc: `bao_huy` không có Event cho chat → giết ở đây
            if self._dat_nn_k(p, "huy_viec"):
                recs.append(self._rec_audit(p, None, None, "giet:huy_viec"))
                self._dong_phien_k(p, giet="huy")
            return recs
        if p.nn is not None:
            return recs
        now = time.time()
        for tin in self._kho_chat.tin_dang_gui(ma):      # lượt treo: da_gui quá lâu chưa có result
            dgl = tin["thong_tin"].get("da_gui_luc")
            if isinstance(dgl, (int, float)) and now - dgl > self._luot_toi_da_s:
                self._dat_nn_k(p, "crash", ly_do="luot_treo")
                recs.append(self._rec_audit(p, None, None, "giet:luot_treo"))
                self._dong_phien_k(p, giet="luot_treo")
                return recs
        if tinh.loai == "loi_luot" and tinh.so_ket_luot > p.da_xu_ly_loi:
            self._xu_ly_loi_luot_k(p, tinh)
            return recs
        if tinh.loai == "ket_luot" and tinh.so_ket_luot > p.da_xu_ly_kl:
            p.da_xu_ly_kl = tinh.so_ket_luot
            self._gui_tiep_k(ma)
        ranh_s = float(self._hm.get("doi_ai_ranh_dong_s", HAN_MUC_TRAN["doi_ai_ranh_dong_s"]))
        if (time.monotonic() - p.hoat_dong_cuoi >= ranh_s and not self._kho_chat.dem_tin_cho_tra_loi(ma)
                and not self._kho_chat.tin_dang_gui(ma)):
            self._dat_nn_k(p, "ranh")
            self._dong_phien_k(p)
        return recs

    def _xu_ly_loi_luot_k(self, p: _Phien, tinh: TinhTrang) -> None:
        """Đường `loi_luot` (§4.2): tin `da_gui` → `loi`, phân loại, `dong()`; KHÔNG cố gửi tiếp vào phiên đã lỗi."""
        ma = p.ma
        tc = self._tc(ma)
        p.da_xu_ly_loi = tinh.so_ket_luot
        sub = p.loi_subtype or ""
        sub_che = self._che(sub)[:80]
        if sub.startswith("error_max_budget"):
            nn, ly = "het_budget", "hết ngân sách phiên"
        else:
            nn, ly = "loi_api", f"lỗi API/Claude ({sub_che or 'không rõ'}): {self._che(tinh.van_ban)[:150]}"
            self._them_that_bai(tc)
        for tin in self._kho_chat.tin_dang_gui(ma):
            self._kho_chat.dat_trang_thai_tin(ma, tin["stt"], ["da_gui"], "loi", ly)
        self._su_kien(ma, "loi", ly, subtype=sub_che)
        self._dat_nn_k(p, nn, subtype=sub_che)
        self._dong_phien_k(p)

    # ------------------------------------------------------------ kết thúc: hai pha (§4.2 3c)
    def _suy_nn(self, p: _Phien, kq: KetQuaPhien | None, loi: BaseException | None) -> str:
        """Nguyên nhân khi KHÔNG ai đặt trước: đã có `result` lỗi → `loi_api`/`het_budget`; chưa có pid (Popen/open lỗi)
        hoặc chết sớm chưa có result → `loi_spawn`; còn lại → `crash`."""
        if p.loi_subtype is not None:                                 # đã có `result` lỗi: không phải crash
            return "het_budget" if p.loi_subtype.startswith("error_max_budget") else "loi_api"
        if p.pid is None:
            return "loi_spawn"
        moc = p.tin_dau_luc if p.tin_dau_luc is not None else p.spawn_luc
        if not p.da_co_result and time.time() - moc <= NGUONG_SOM_S:
            return "loi_spawn"
        return "crash"

    def _cat_da_gui_k(self, ma: str, den: str, ly: str) -> int:
        """Tin `da_gui` còn lại (chưa có result) → `den`; trả số tin đáng cộng ước lượng (sống ≥ NGUONG_SOM_S, CAS thắng)."""
        uoc = 0
        now = time.time()
        for tin in self._kho_chat.tin_dang_gui(ma):
            if self._kho_chat.dat_trang_thai_tin(ma, tin["stt"], ["da_gui"], den, ly):
                dgl = tin["thong_tin"].get("da_gui_luc")
                if isinstance(dgl, (int, float)) and now - dgl >= NGUONG_SOM_S:
                    uoc += 1
        return uoc

    def _huy_den_moc_k(self, p: _Phien, ly: str) -> int:
        """`chu_dung`/`huy_viec`: tin chủ `cho_tra_loi`/`da_gui` có `stt` ≤ mốc → `huy`; tin SAU mốc là tin MỚI, giữ."""
        uoc = 0
        now = time.time()
        for t in self._kho_chat.doc_tin(p.ma, 0, 1 << 40):
            if t["vai"] != "chu" or t["stt"] > p.moc_stt:
                continue
            tt_ = t["thong_tin"].get("trang_thai")
            if tt_ in ("cho_tra_loi", "da_gui") and self._kho_chat.dat_trang_thai_tin(
                    p.ma, t["stt"], ["cho_tra_loi", "da_gui"], "huy", ly):
                dgl = t["thong_tin"].get("da_gui_luc")
                if tt_ == "da_gui" and isinstance(dgl, (int, float)) and now - dgl >= NGUONG_SOM_S:
                    uoc += 1
        return uoc

    def _pha1_k(self, p: _Phien, kq: KetQuaPhien | None, loi: BaseException | None, r: _Pha1) -> None:
        """Pha 1 (dưới `_khoa_chat`): QUYẾT ĐỊNH và đặt trạng thái TIN theo bảng nguyên nhân (ghi dần vào `r`, để nếu một
        lệnh DB ném thì `_khi_ket_thuc` vẫn có phần đã quyết). Việc dọn bắt buộc (RAM, `dang_dong`) ở `_ket_pha1_k`."""
        ma = p.ma
        tc = self._tc(ma)
        p.da_ket_thuc = True
        r.khong_giet_duoc = bool((kq is not None and kq.khong_giet_duoc)
                                 or (loi is not None and getattr(loi, tt.THUOC_TINH_KHONG_GIET, None)))
        if p.nn is None:
            self._dat_nn_k(p, self._suy_nn(p, kq, loi))
        nn = r.nn = p.nn or "crash"
        chi = ""
        if loi is not None:
            chi = f"{type(loi).__name__}: {loi}"
        elif kq is not None:
            chi = f"mã thoát {kq.ma_thoat}, {kq.ly_do_dung}"
            if kq.duoi_stderr:
                chi += " · " + kq.duoi_stderr.strip().splitlines()[-1][:150]
        chi = self._che(chi)[:300]
        r.ghi_chu = f"{nn}: {chi}" if chi else nn
        if nn in ("ranh", "chu_dong", "dat_luot"):
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "phiên đã đóng")
            r.den_guong = "xong"
        elif nn == "het_budget":
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "hết ngân sách phiên")
            r.den_guong = "loi"
        elif nn in ("chu_dung", "huy_viec"):
            ly = "chủ bấm Dừng" if nn == "chu_dung" else "chủ huỷ ở mục Việc"
            r.uoc_n = self._huy_den_moc_k(p, ly)
            r.den_guong = "loi" if nn == "chu_dung" else None            # `huy_viec`: gương đã `huy`, không `chuyen` nữa
            if nn == "chu_dung":
                self._su_kien(ma, "van_ban", "đã dừng theo yêu cầu của chủ")
        elif nn == "soat_cong_cu":
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "phiên dùng công cụ ngoài danh sách")
            self._kho_chat.huy_tin_cho(ma, "loi", "phiên dùng công cụ ngoài danh sách")
            r.den_guong = "loi"
        elif nn == "loi_spawn":
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "không khởi động được phiên")
            self._kho_chat.huy_tin_cho(ma, "loi", "không khởi động được phiên")
            self._su_kien(ma, "loi", f"không khởi động được phiên chat ({chi})")
            tc.loi_spawn_lien_tiep += 1
            cc = self._kho_chat.doc_cuoc_chat(ma)
            if tc.loi_spawn_lien_tiep >= 2 and cc and cc["phien_da_tao"]:
                self._su_kien(ma, "loi", "không mở lại được phiên; nếu lặp lại hãy tạo cuộc chat mới")
            r.den_guong = "loi"
        elif nn == "crash":
            ly_do = p.nn_ct.get("ly_do")
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "lượt quá thời gian" if ly_do == "luot_treo" else "phiên bị ngắt")
            n_tb = self._them_that_bai(tc)
            if n_tb >= NGUONG_THAT_BAI:
                self._kho_chat.huy_tin_cho(ma, "loi", "phiên lỗi liên tiếp")
            self._su_kien(ma, "loi", "lượt quá thời gian" if ly_do == "luot_treo" else f"phiên chat bị ngắt bất ngờ ({chi})")
            r.den_guong = "loi"
        elif nn == "loi_api":
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "phiên lỗi")
            if not p.da_xu_ly_loi:                                     # tiến trình chết trước khi nhịp kịp xử `loi_luot`
                self._them_that_bai(tc)
                self._su_kien(ma, "loi", f"lỗi API/Claude ({self._che(p.loi_subtype or '')[:80] or 'không rõ'})")
            if self._dem_that_bai(tc) >= NGUONG_THAT_BAI:
                self._kho_chat.huy_tin_cho(ma, "loi", "phiên lỗi liên tiếp")
            r.den_guong = "loi"
        else:                                                          # khoi_dong_lai (runner dừng)
            r.uoc_n = self._cat_da_gui_k(ma, "loi", "phiên bị ngắt")
            self._kho_chat.huy_tin_cho(ma, "loi", "phiên bị ngắt")
            self._su_kien(ma, "loi", "runner dừng: phiên chat bị ngắt")
            r.den_guong = "loi"
        if nn not in ("soat_cong_cu", "ranh", "chu_dong", "dat_luot"):
            r.recs.append(self._rec_audit(p, None, None, f"ket_thuc:{nn} {chi}"))

    def _ket_pha1_k(self, p: _Phien, r: _Pha1, loi_pha1: BaseException | None) -> None:
        """LUÔN chạy cuối pha 1 (kể cả khi `_pha1_k` ném): trả chỗ trong `so_phien_song()`, tin `da_gui` còn sót → `loi`,
        cuộc chat → `dang_dong` (CAS). Mỗi bước có `try` riêng; không bước nào được làm mất bước sau."""
        ma = p.ma
        self._tc(ma).phien = None                                      # trả chỗ trong so_phien_song() TRƯỚC mọi lệnh DB
        if loi_pha1 is not None:
            if r.den_guong is None and r.nn != "huy_viec":
                r.den_guong = "loi"                                    # gương không bao giờ kẹt `dang_chay`
            r.ghi_chu = (r.ghi_chu or r.nn or "crash") + f" · pha 1 lỗi: {type(loi_pha1).__name__}"
            try:
                r.uoc_n += self._cat_da_gui_k(ma, "loi", "phiên kết thúc lỗi")   # tin `da_gui` sót chặn tin mới vĩnh viễn
            except Exception as e:  # noqa: BLE001
                self._bao(f"cuộc chat {ma}: không đưa được tin da_gui sót sang loi ({type(e).__name__}: {e})")
        try:
            self._kho_chat.dat_trang_thai_cas(ma, ["dang_chay"], "dang_dong")
        except Exception as e:  # noqa: BLE001
            self._bao(f"cuộc chat {ma}: không chuyển được sang dang_dong ({type(e).__name__}: {e})")

    def _dong_guong(self, p: _Phien, r: _Pha1) -> None:
        """Đóng gương CŨ THEO `id` của chính phiên (không tra theo `(loai, khoa)`); gương đã đóng/huỷ thì bỏ qua (CAS)."""
        try:
            g = self._kho_viec.lay(p.guong_id)
            if g is None:
                self._bao(f"cuộc chat {p.ma}: gương {p.guong_id} không còn để đóng")
                return
            if r.uoc_n:
                usd = self._usd_phien() * HE_SO_UOC_LUONG * r.uoc_n
                self._kho_viec.cong_chi_phi(p.guong_id, usd, 0, False)
                r.ghi_chu += f" · ước lượng: +{usd:g} USD"
            if g["trang_thai"] == "huy" and r.nn != "huy_viec":
                r.da_huy = True                              # chủ Huỷ ở ⚙ Việc SAU pha 1: tin đang chờ → `huy` (pha 2(b))
            if g["trang_thai"] in ("cho", "dang_chay", "can_tra_loi", "cho_duyet") and r.den_guong is not None:
                kw = {"loi": r.ghi_chu[:300]} if r.den_guong == "loi" else {}
                self._kho_viec.chuyen(
                    p.guong_id, [g["trang_thai"]], r.den_guong, "doi_ai", r.ghi_chu[:300],
                    ket_qua={"tom_tat": "Phiên chat Đội AI (xem lịch sử ở mục Đội AI)", "nguyen_nhan": r.nn}, **kw)
        except SaiTrangThai as e:
            log.info("gương %s đã đóng trước khi kết thúc phiên: %s", p.guong_id, e)
        except Exception as e:  # noqa: BLE001
            self._bao(f"cuộc chat {p.ma}: lỗi đóng gương {p.guong_id} ({type(e).__name__}: {e})")

    def _khi_ket_thuc(self, p: _Phien, kq: KetQuaPhien | None, loi: BaseException | None) -> None:
        ma = p.ma
        r = p.ph1 = _Pha1()
        with self._khoa_chat(ma):                                      # pha 1
            loi_pha1: BaseException | None = None
            try:
                self._pha1_k(p, kq, loi, r)
            except Exception as e:  # noqa: BLE001 — lệnh DB của pha 1 ném: KHÔNG được để cuộc chat kẹt
                loi_pha1 = e
                log.exception("pha 1 kết thúc phiên của cuộc chat %s lỗi", ma)
                self._bao(f"cuộc chat {ma}: lỗi pha 1 khi kết thúc phiên ({type(e).__name__}: {e})")
            finally:
                self._ket_pha1_k(p, r, loi_pha1)
        self._ghi_audit_ds(r.recs)
        with self._can_khoa_ghi():                                     # pha 2(a): ngoài `_khoa_chat`
            self._dong_guong(p, r)
            try:
                cc = self._kho_chat.doc_cuoc_chat(ma)
                if cc is not None and cc.get("guong_id") == p.guong_id:
                    self._kho_chat.dat_guong(ma, None)
                if r.khong_giet_duoc:                                  # tiến trình có thể còn sống: không respawn cùng session
                    self._kho_chat.dat_khoa(ma, "con_song")
                    self._bao(f"cuộc chat {ma}: không giết được tiến trình pid {p.pid}; khoá `con_song`, kiểm tay")
                else:
                    self._kho_chat.ghi_pid(ma, None, None)             # SAU khi đóng gương
            except Exception as e:  # noqa: BLE001
                self._bao(f"cuộc chat {ma}: lỗi dọn cuộc chat sau phiên ({type(e).__name__}: {e})")
        if r.nn in ("crash", "loi_api") and not self._dung.is_set():
            self._dung.wait(BACKOFF_S)                                 # backoff NGOÀI mọi khoá
        with self._can_khoa_ghi():                                     # pha 2(b)
            with self._khoa_chat(ma):
                try:
                    self._pha2b_k(p)
                except Exception as e:  # noqa: BLE001
                    log.exception("pha 2(b) của cuộc chat %s lỗi", ma)
                    self._bao(f"cuộc chat {ma}: lỗi pha 2(b) khi mở lại phiên ({type(e).__name__}: {e})")
                    self._cuu_pha2b_k(p, e)

    def _cuu_pha2b_k(self, p: _Phien, loi: BaseException) -> None:
        """Pha 2(b) ném: TỐI THIỂU đưa cuộc chat về `rang` (chủ gửi tin mới được), tin chờ → `loi` có thông báo, ghi sự kiện.
        Mỗi bước có `try` riêng. Không đụng nếu đã có phiên mới (`tc.phien`)."""
        ma = p.ma
        tc = self._tc(ma)
        self._huy_o_2b.pop(ma, None)
        ly = f"lỗi khi mở lại phiên chat ({type(loi).__name__}); gửi lại tin"
        if tc.phien is not None:
            return
        for ten, f in (("rang", lambda: self._kho_chat.dat_trang_thai_cas(ma, ["dang_chay", "dang_dong"], "rang")),
                       ("huy_tin", lambda: self._kho_chat.huy_tin_cho(ma, "loi", self._che(ly)[:300])),
                       ("su_kien", lambda: self._su_kien(ma, "loi", ly))):
            try:
                f()
            except Exception as e:  # noqa: BLE001
                self._bao(f"cuộc chat {ma}: cứu pha 2(b), bước {ten} lỗi ({type(e).__name__}: {e})")

    def _pha2b_k(self, p: _Phien) -> None:
        ma = p.ma
        tc = self._tc(ma)
        cc = self._kho_chat.doc_cuoc_chat(ma)
        huy_2b = self._huy_o_2b.get(ma) is threading.current_thread()   # P3-4: `mo_hoac_tiep` bỏ chờ (PhienCuDangDong)
        if huy_2b:
            self._huy_o_2b.pop(ma, None)
        da_thay = huy_2b or (cc is not None and self._da_bi_thay(cc))   # đang thay (RAM) hoặc đã có cuộc mới (DB)
        if cc is None or "con_song" in _tach_khoa(cc.get("khoa_ly_do")) or tc.phien is not None:
            return                                                     # đã có phiên mới (vd `mo_khoa` rồi gửi tin): không đụng
        self._kho_chat.dat_trang_thai_cas(ma, ["dang_dong", "dang_chay"], "rang")   # `dang_chay` = pha 1 không CAS được
        if p.ph1 is not None and p.ph1.da_huy:
            self._kho_chat.huy_tin_cho(ma, "huy", "chủ huỷ ở mục Việc")
        if da_thay:                                                    # tin đua vào cuộc cũ lúc đóng: KHÔNG mở lại phiên
            self._kho_chat.huy_tin_cho(ma, "loi", "cuộc chat đã được thay bằng cuộc chat mới; gửi lại ở cuộc chat mới")
            return
        if self._dung.is_set() or cc.get("khoa_ly_do") or p.nn == "khoi_dong_lai":
            return
        self._kho_chat.het_han_tin(ma, time.time() - self._het_han_s())
        if not self._kho_chat.dem_tin_cho_tra_loi(ma):
            return
        if p.nn in ("crash", "loi_api") and self._dem_that_bai(tc) >= NGUONG_THAT_BAI:
            self._kho_chat.huy_tin_cho(ma, "loi", "phiên lỗi liên tiếp")
            self._su_kien(ma, "loi", "phiên lỗi liên tiếp: không thử lại nữa")
            return
        if self._so_spawn_gan(tc) >= TOI_DA_SPAWN:
            self._kho_chat.huy_tin_cho(ma, "loi", "quá nhiều lần mở phiên")
            self._su_kien(ma, "loi", f"đã mở phiên {TOI_DA_SPAWN} lần trong {CUA_SO_SPAWN_S / 60:g} phút: không mở thêm")
            return
        try:
            kiem_sinh_moi(self._kho_viec, self._hm, self._duong_runner_db, self.so_phien_song())
        except VuotHanMucDoiAi as e:
            self._kho_chat.huy_tin_cho(ma, "het_han", e.nhan)
            self._su_kien(ma, "loi", f"không mở lại phiên: {e.nhan}")
            return
        except Exception as e:  # noqa: BLE001 — kiểm hạn mức lỗi: đóng cửa (fail-closed)
            log.exception("kiem_sinh_moi lỗi ở pha 2(b) cuộc chat %s", ma)
            self._kho_chat.huy_tin_cho(ma, "loi", "không kiểm được hạn mức")
            self._su_kien(ma, "loi", f"không kiểm được hạn mức: {type(e).__name__}")
            return
        self._sinh_phien_k(ma)

    # ------------------------------------------------------------ khởi động lại (§4.2 `khoi_dong_lai`, §5.4, §8)
    def khoi_phuc(self, con_song_pid: Collection[int] = ()) -> None:
        """Gọi MỘT lần sau `BoChay.khoi_dong()`, trước `serve_forever`. KHÔNG lấy `khoa_ghi`, không ném ra ngoài."""
        try:
            song = {int(x) for x in con_song_pid}
        except (TypeError, ValueError):
            song = set()
        try:
            ds = self._kho_chat.liet_ke_can_khoi_phuc()
        except Exception as e:  # noqa: BLE001
            self._bao(f"khoi_phuc: không liệt kê được cuộc chat ({type(e).__name__}: {e})")
            ds = []
        for cc in ds:
            try:
                self._khoi_phuc_mot(cc, song)
            except Exception as e:  # noqa: BLE001
                self._bao(f"khoi_phuc: cuộc chat {cc.get('ma')} lỗi ({type(e).__name__}: {e})")
        try:
            self.don_log_cu()
        except Exception as e:  # noqa: BLE001
            self._bao(f"khoi_phuc: dọn log lỗi ({type(e).__name__}: {e})")

    def _cong_uoc_luong_restart(self, ma: str, guong_id: str) -> None:
        usd = self._usd_phien() * HE_SO_UOC_LUONG
        g = self._kho_viec.lay(guong_id)
        self._kho_viec.cong_chi_phi(guong_id, usd, 0, False)           # ném SaiTrangThai nếu gương không tồn tại
        kw = {}
        if g and g.get("ket_thuc_luc") is not None:
            kw["ket_thuc_luc"] = g["ket_thuc_luc"]                    # `chuyen` đặt lại ket_thuc_luc: giữ giá trị D6 đã đặt
        self._kho_viec.chuyen(guong_id, ["loi"], "loi", "doi_ai", f"ước lượng (restart): +{usd:g} USD", **kw)

    def _khoi_phuc_mot(self, cc: dict, song: set[int]) -> None:
        ma, guong_id = cc["ma"], cc.get("guong_id")
        pid = cc.get("pid")
        con_song = ("con_song" in _tach_khoa(cc.get("khoa_ly_do"))) or (pid is not None and int(pid) in song)
        for tin in self._kho_chat.tin_dang_gui(ma):
            try:
                if self._kho_chat.dat_trang_thai_tin(ma, tin["stt"], ["da_gui"], "loi", "phiên bị ngắt") and guong_id:
                    self._cong_uoc_luong_restart(ma, guong_id)
            except Exception as e:  # noqa: BLE001
                self._bao(f"khoi_phuc: cuộc chat {ma} tin {tin['stt']}: không cộng ước lượng vào gương {guong_id} "
                          f"({type(e).__name__}: {e})")
        self._kho_chat.huy_tin_cho(ma, "loi", "phiên bị ngắt")
        self._su_kien(ma, "loi", "phiên bị ngắt")
        self._kho_chat.dat_guong(ma, None)
        if con_song:
            self._kho_chat.dat_trang_thai_cas(ma, ["dang_chay", "dang_dong"], "dang_dong")
            self._kho_chat.dat_khoa(ma, "con_song")                    # GIỮ pid để mo_khoa xoá
            self._su_kien(ma, "loi", "tiến trình cũ có thể còn sống: kiểm tay rồi bấm Mở khoá")
        else:
            self._kho_chat.ghi_pid(ma, None, None)
            self._kho_chat.dat_trang_thai(ma, "rang")
