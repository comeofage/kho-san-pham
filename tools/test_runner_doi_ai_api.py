"""Test DA-B4 (docs/doi-ai.md §5.1, §5.2, §4.3, §4.4, §14 DA-B4): `runner/doi_ai_api.py` + hook ở `api.py`.

Chạy: python -B -m pytest tools/test_runner_doi_ai_api.py -q -p no:cacheprovider
Mức kiểm chứng: fixture. KHÔNG chạy `claude` thật: `QuanLyChat` THẬT với tiến trình giả (`FakePhien` của
test_runner_doi_ai_chat.py), `KhoViec` + `KhoDoiAi` thật trong tmp_path; một số test đi qua HTTP thật (`May` ở
test_runner_api.py, ký request như Worker). Không đụng `runner.db` thật.
"""
import json
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

TOOLS = Path(__file__).parent
sys.path.insert(0, str(TOOLS))
from runner import doi_ai_api as da  # noqa: E402
from runner import doi_ai_chat as dc  # noqa: E402
from runner.danh_muc import MODEL_CLAUDE  # noqa: E402
from runner.han_muc import HAN_MUC_TRAN, VuotHanMuc, VuotHanMucDoiAi  # noqa: E402
from test_runner_api import May, dong, mt  # noqa: E402,F401  (fixture `dong`, `mt` dùng cho May)
from test_runner_doi_ai_chat import (AGENT, BOI, DANH_BA, Env, doi, hang_so, kb_cho, mk)  # noqa: E402,F401

MA_LA = "0123456789abcdef"            # 16 hex hợp lệ nhưng không có trong DB
DANH_BA_DAY_DU = DANH_BA + [{"ma": "aff-san-pham", "nhom": "aff", "quyen": 2, "ten_hien": "San pham",
                             "phong": "Phòng Affiliate", "cap": "3", "vai_tro": "Chấm sản phẩm",
                             "cong_cu": ["Read"], "mo_ta": "mô tả", "prompt_than": "BÍ MẬT-PROMPT"}]


class Dh:
    """Đồng hồ giả cho `GioiHanPoll`."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def goi(e: Env, pt: str, duong: str, q: dict | None = None, than: dict | None = None, poll=None, danh_ba=None):
    return da.xu_ly_doi_ai(pt, duong, q or {}, than, e.qc, e.kc, lambda: danh_ba or DANH_BA_DAY_DU, e.kv,
                           str(e.tmp / "runner.db"), e.hm, gioi_han_poll=poll or da.GioiHanPoll())


def post_tin(e, ma, nd="xin chào", mb="mb-1", boi=BOI, **kw):
    return goi(e, "POST", f"/doi-ai/chat/{ma}/tin", than={"noi_dung": nd, "ma_bam": mb, "boi": boi}, **kw)


# ================================================================ ban-doi
def test_ban_doi_liet_ke_agent_truong_phong_trang_thai_va_can_usd(mk):
    e = mk()
    e.kv.tao("phan_tich_uid", "uid1", {"uid": "1729420930611055346"}, "nhe", "dang_chay", "nhan")
    ma = e.chat("aff-san-pham")
    st, d = goi(e, "GET", "/doi-ai/ban-doi")
    assert st == 200
    ds = {a["ma"]: a for a in d["agents"]}
    assert {"truong-phong-aff", "truong-phong-culiapp", AGENT, "aff-san-pham"} <= set(ds)
    assert [a["ma"] for a in d["agents"][:2]] == ["truong-phong-aff", "truong-phong-culiapp"]   # đầu bảng (§6.1)
    assert ds["aff-san-pham"]["trang_thai"] == "ban" and ds["aff-san-pham"]["viec_gan_nhat"]["loai"] == "phan_tich_uid"
    assert ds[AGENT]["trang_thai"] == "ranh" and ds[AGENT]["viec_gan_nhat"] is None
    assert ds["aff-san-pham"]["chat"]["ma"] == ma and ds[AGENT]["chat"] is None
    assert ds[AGENT]["mo_hinh"] == MODEL_CLAUDE
    assert d["can_usd_ngay"] == pytest.approx(e.hm["doi_ai_phien_ngay"] * e.hm["doi_ai_usd_phien"])
    assert [m["id"] for m in d["mo_hinh"]][0] == MODEL_CLAUDE
    s = json.dumps(d, ensure_ascii=False)
    assert "BÍ MẬT-PROMPT" not in s and "prompt_than" not in s and "tham_so" not in s     # không lộ prompt/tham số
    assert "session_id" not in s and "guong_id" not in s and "pid" not in s


def test_ban_doi_chat_dang_chay_tinh_la_ban(mk):
    e = mk()
    ma = e.chat()
    e.kc.dat_trang_thai(ma, "dang_chay")
    ds = {a["ma"]: a for a in goi(e, "GET", "/doi-ai/ban-doi")[1]["agents"]}
    assert ds[AGENT]["trang_thai"] == "ban" and ds[AGENT]["chat"]["trang_thai"] == "dang_chay"


# ================================================================ chat gần nhất / tạo / tiếp tục
def test_chat_gan_nhat_rong_roi_co(mk):
    e = mk()
    assert goi(e, "GET", "/doi-ai/chat", {"agent": AGENT}) == (200, {"chat": None})
    ma = e.chat()
    st, d = goi(e, "GET", "/doi-ai/chat", {"agent": AGENT})
    assert st == 200 and d["chat"]["ma"] == ma and d["chat"]["trang_thai"] == "rang" and d["chat"]["khoa_ly_do"] is None
    assert goi(e, "GET", "/doi-ai/chat", {})[0] == 400
    assert goi(e, "GET", "/doi-ai/chat", {"agent": "Sai Hoa"})[0] == 400


def test_post_chat_tao_201_tiep_tuc_200_va_ep_moi(mk):
    e = mk()
    st1, d1 = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c1", "boi": BOI})
    assert st1 == 201 and d1["moi"] is True and len(d1["ma"]) == 16
    st2, d2 = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c2", "boi": BOI})
    assert st2 == 200 and d2 == {"ma": d1["ma"], "moi": False}
    st3, d3 = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c3", "boi": BOI, "moi": True})
    assert st3 == 201 and d3["moi"] is True and d3["ma"] != d1["ma"]


@pytest.mark.parametrize("than", [
    {"agent": AGENT, "ma_bam": "c", "boi": "la"},                      # boi không phải chủ kho
    {"agent": AGENT, "ma_bam": "c"},                                   # thiếu boi
    {"agent": "A B", "ma_bam": "c", "boi": BOI},                       # agent sai định dạng
    {"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": "co"},          # moi không phải bool
])
def test_post_chat_sai_dinh_dang_400(mk, than):
    e = mk()
    st, d = goi(e, "POST", "/doi-ai/chat", than=than)
    assert st == 400 and d["ma"] == "sai_dinh_dang" and d["nhan"]


@pytest.mark.parametrize("ma_bam", [None, "", "x" * 500, 12345])
def test_post_chat_ma_bam_chap_nhan_va_bo_qua(mk, ma_bam):
    """P3(1): `ma_bam` của POST chat do Worker vẫn gửi nhưng không dùng: không bắt buộc, không kiểm, không ảnh hưởng kết quả."""
    e = mk()
    than = {"agent": AGENT, "boi": BOI, **({} if ma_bam is None else {"ma_bam": ma_bam})}
    st, d = goi(e, "POST", "/doi-ai/chat", than=than)
    assert st == 201 and d["moi"] is True
    st2, d2 = goi(e, "POST", "/doi-ai/chat", than={**than, "ma_bam": "khac"})
    assert st2 == 200 and d2 == {"ma": d["ma"], "moi": False}            # cùng/khác ma_bam: vẫn "mở hoặc tiếp"


def test_post_chat_agent_khong_cap_quyen_409_khong_phai_403(mk):
    """P2-2: Worker `goiMayNha` đổi mọi 401/403 thành 502 "khoá lệch" → runner trả 409 `khong_cap_quyen`."""
    e = mk(danh_ba=[{"ma": "aff-taovideo", "nhom": "aff", "quyen": 0}])
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": "aff-taovideo", "ma_bam": "c", "boi": BOI},
                danh_ba=[{"ma": "aff-taovideo", "nhom": "aff", "quyen": 0}])
    assert st == 409 and d["ma"] == "khong_cap_quyen" and d["nhan"]
    assert goi(e, "POST", "/doi-ai/chat", than={"agent": "aff-la-hoac", "ma_bam": "c", "boi": BOI})[0] == 409


def test_ban_doi_tra_quyen_ke_ca_quyen_0_de_web_vo_hieu_nut_chat(mk):
    e = mk()
    db = DANH_BA_DAY_DU + [{"ma": "aff-taovideo", "nhom": "aff", "quyen": 0, "ten_hien": "Tao video"}]
    ds = {a["ma"]: a for a in goi(e, "GET", "/doi-ai/ban-doi", danh_ba=db)[1]["agents"]}
    assert ds["aff-taovideo"]["quyen"] == 0
    assert ds["aff-san-pham"]["quyen"] == 2 and ds["truong-phong-aff"]["quyen"] == 2
    assert ds["truong-phong-culiapp"]["quyen"] == 1


def _chat_phien_song(e, da_tra_loi):
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    if da_tra_loi:
        doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    return ma


def _nem(loi):
    def f(*a, **k):
        raise loi
    return f


def test_post_chat_moi_dong_phien_cu_roi_tao_cuoc_moi_201(mk):
    from test_runner_doi_ai_chat import kb_dap
    e = mk(kich_ban=[kb_dap()])
    cu = _chat_phien_song(e, True)
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": True})
    assert st == 201 and d["moi"] is True and d["ma"] != cu
    assert e.qc.so_phien_song() == 0 and e.cc(cu)["trang_thai"] == "rang"


def test_post_chat_moi_con_tin_cho_409_con_tin_cho(mk):
    e = mk()
    _chat_phien_song(e, False)
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": True})
    assert st == 409 and d["ma"] == "con_tin_cho"


def test_post_chat_moi_cuoc_cu_khoa_409_khoa(mk):
    e = mk()
    cu = e.chat()
    e.kc.dat_trang_thai(cu, "dang_dong")
    e.kc.dat_khoa(cu, "con_song")
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": True})
    assert st == 409 and d["ma"] == "khoa_con_song" and d["khoa_ly_do"] == "con_song"


def test_post_chat_moi_phien_cu_dang_dong_409(mk, monkeypatch):
    e = mk()
    monkeypatch.setattr(e.qc, "mo_hoac_tiep", _nem(dc.PhienCuDangDong("m")))
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": True})
    assert st == 409 and d["ma"] == "phien_cu_dang_dong" and d["nhan"]


# ================================================================ doi_ai.db hỏng lúc chạy (P3 (4))
class _KnLoi:
    """Kết nối sqlite giả: mọi `execute` ném `loi` (khung Python gọi nó vẫn nằm trong module kho thật, nên phân biệt được
    `doi_ai_kho` với `kho_viec`)."""

    def __init__(self, loi):
        self.loi = loi

    def execute(self, *a, **k):
        raise self.loi

    def close(self):
        pass


def _hong_doi_ai_db(e, loi):
    e.kc._kn = _KnLoi(loi)                    # `KhoDoiAi._ket_noi` dùng lại kết nối đã mở


def _hong_runner_db(e, loi):
    e.kv._cuc_bo.c = _KnLoi(loi)              # `KhoViec._ket_noi` giữ kết nối theo luồng (test chạy cùng luồng)


_LOI_HONG = [sqlite3.DatabaseError("file is not a database"),
             sqlite3.OperationalError("unable to open database file"),
             sqlite3.OperationalError("disk I/O error")]


@pytest.mark.parametrize("loi", _LOI_HONG)
def test_db_hong_luc_chay_503_tat_ly_do_doi_ai_db(mk, loi):
    e = mk()
    _hong_doi_ai_db(e, loi)
    assert goi(e, "GET", "/doi-ai/chat", {"agent": AGENT}) == (503, {"tat": True, "ly_do": "doi_ai_db"})


@pytest.mark.parametrize("loi", _LOI_HONG)
def test_p3_1_runner_db_hong_khong_bao_doi_ai_tat_500_loi_noi_bo(mk, loi):
    """P3-1: lỗi sqlite phát sinh từ `KhoViec`/`runner.db` (bảng đội đọc qua kho_viec) → 500 `loi_noi_bo`, KHÔNG 503
    `doi_ai_db` (doi_ai.db vẫn tốt, không được báo "Đội AI tắt")."""
    e = mk()
    _hong_runner_db(e, loi)
    st, d = goi(e, "GET", "/doi-ai/ban-doi")
    assert st == 500 and d["ma"] == "loi_noi_bo"


def test_p3_1_nguon_sqlite_phan_biet_theo_khung_traceback():
    assert da._nguon_sqlite(sqlite3.DatabaseError("x")) is None                # chưa raise: không có traceback
    try:
        raise sqlite3.DatabaseError("x")
    except sqlite3.DatabaseError as ex:
        assert da._nguon_sqlite(ex) is None                                    # khung chỉ ở module test: không xác định


@pytest.mark.parametrize("loi", [sqlite3.OperationalError("database is locked"),
                                 sqlite3.OperationalError("database table is locked"),
                                 sqlite3.IntegrityError("UNIQUE constraint failed"),
                                 RuntimeError("lỗi lạ"), KeyError("x")])
def test_loi_khac_hoac_khoa_tam_van_500_loi_noi_bo(mk, monkeypatch, loi):
    e = mk()
    monkeypatch.setattr(e.kc, "cuoc_chat_gan_nhat", _nem(loi))
    st, d = goi(e, "GET", "/doi-ai/chat", {"agent": AGENT})
    assert st == 500 and d["ma"] == "loi_noi_bo"


def test_post_tin_vao_cuoc_chat_da_thay_409_cuoc_chat_da_thay(mk):
    e = mk()
    cu = e.chat()
    e.chat()                                                                   # cuộc mới hơn của cùng agent
    st, d = post_tin(e, cu)
    assert st == 409 and d["ma"] == "cuoc_chat_da_thay" and d["nhan"]
    assert e.tin_chu(cu) == [] and not e.phien


def test_post_chat_cuoc_cu_dang_bi_thay_409_cuoc_chat_da_thay(mk, monkeypatch):
    e = mk()
    monkeypatch.setattr(e.qc, "mo_hoac_tiep", _nem(dc.CuocChatDaThay("m")))
    st, d = goi(e, "POST", "/doi-ai/chat", than={"agent": AGENT, "ma_bam": "c", "boi": BOI, "moi": True})
    assert st == 409 and d["ma"] == "cuoc_chat_da_thay"


# ================================================================ GET chat/<ma>?tu=
def test_get_chat_tra_tin_sau_offset_kem_trang_thai_va_khoa(mk):
    e = mk()
    ma = e.chat()
    s1 = e.kc.them_tin(ma, "chu", "van_ban", "a", {"boi": BOI, "trang_thai": "da_tra_loi"}, "m1")
    s2 = e.kc.them_tin(ma, "agent", "van_ban", "b")
    s3 = e.kc.them_tin(ma, "agent", "van_ban", "c")
    st, d = goi(e, "GET", f"/doi-ai/chat/{ma}")
    assert st == 200 and [t["stt"] for t in d["tin"]] == [s1, s2, s3] and d["den"] == s3
    assert d["trang_thai"] == "rang" and d["khoa_ly_do"] is None and d["agent"] == AGENT
    st, d = goi(e, "GET", f"/doi-ai/chat/{ma}", {"tu": str(s1)})
    assert [t["stt"] for t in d["tin"]] == [s2, s3]
    st, d = goi(e, "GET", f"/doi-ai/chat/{ma}", {"tu": str(s3)})
    assert d["tin"] == [] and d["den"] == s3
    e.kc.dat_khoa(ma, "soat_cong_cu")
    e.kc.dat_khoa(ma, "con_song")
    assert goi(e, "GET", f"/doi-ai/chat/{ma}")[1]["khoa_ly_do"] == "con_song,soat_cong_cu"


def test_get_chat_toi_da_64kb_moi_luot(mk):
    e = mk()
    ma = e.chat()
    for i in range(30):
        e.kc.them_tin(ma, "agent", "van_ban", "x" * 6000)
    d = goi(e, "GET", f"/doi-ai/chat/{ma}")[1]
    assert 0 < len(d["tin"]) < 30 and len(json.dumps(d["tin"], ensure_ascii=False).encode()) <= 65536
    d2 = goi(e, "GET", f"/doi-ai/chat/{ma}", {"tu": str(d["den"])})[1]                  # hỏi tiếp theo offset
    assert d2["tin"] and d2["tin"][0]["stt"] == d["den"] + 1


def test_get_chat_sai_id_404_400_va_tu_sai(mk):
    e = mk()
    assert goi(e, "GET", f"/doi-ai/chat/{MA_LA}")[0] == 404
    assert goi(e, "GET", "/doi-ai/chat/KHONG-PHAI-HEX")[0] == 400
    ma = e.chat()
    assert goi(e, "GET", f"/doi-ai/chat/{ma}", {"tu": "-1"})[0] == 400
    assert goi(e, "GET", f"/doi-ai/chat/{ma}", {"tu": "abc"})[0] == 400


def test_poll_qua_tran_poll_giay_429_nhanh_qua_roi_het_sau_mot_giay(mk):
    e = mk()
    ma, ma2 = e.chat(), e.chat()
    dh = Dh()
    poll = da.GioiHanPoll(dong_ho=dh)
    kq = [goi(e, "GET", f"/doi-ai/chat/{ma}", poll=poll)[0] for _ in range(da.TRAN_POLL_GIAY + 1)]
    assert kq == [200] * da.TRAN_POLL_GIAY + [429]
    st, d = goi(e, "GET", f"/doi-ai/chat/{ma}", poll=poll)
    assert st == 429 and d["ma"] == "nhanh_qua"
    assert goi(e, "GET", f"/doi-ai/chat/{ma2}", poll=poll)[0] == 200                      # đếm RIÊNG từng cuộc chat
    dh.t += 1.01
    assert goi(e, "GET", f"/doi-ai/chat/{ma}", poll=poll)[0] == 200


def test_gioi_han_poll_khong_phinh_bo_nho():
    dh = Dh()
    p = da.GioiHanPoll(dong_ho=dh)
    for i in range(2000):
        dh.t += 0.01
        p.cho_phep(f"{i:016x}")
    assert len(p._luot) <= 600


# ================================================================ POST chat/<ma>/tin
def test_post_tin_202_roi_gui_lai_dup_cung_stt_mot_dong(mk):
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    st, d = post_tin(e, ma, mb="m-1")
    assert st == 202 and d["dup"] is False and d["trang_thai"] == "cho_tra_loi" and d["stt"] >= 1
    st2, d2 = post_tin(e, ma, mb="m-1")
    assert st2 == 202 and d2["dup"] is True and d2["stt"] == d["stt"]
    assert len(e.tin_chu(ma)) == 1
    assert len(e.phien) == 1                                                              # không spawn lần hai


def test_post_tin_cham_tran_tin_ngay_gui_lai_ma_bam_cu_van_dup_ma_bam_moi_429_day_tin(mk):
    e = mk(hm={"doi_ai_tin_ngay": 1}, kich_ban=[kb_cho])
    ma = e.chat()
    assert post_tin(e, ma, mb="a")[0] == 202
    st, d = post_tin(e, ma, mb="b")
    assert st == 429 and d["ma"] == "day_tin" and d["nhan"]
    st, d = post_tin(e, ma, mb="a")
    assert st == 202 and d["dup"] is True
    assert len(e.tin_chu(ma)) == 1


@pytest.mark.parametrize("than", [
    {"noi_dung": "", "ma_bam": "m", "boi": BOI},
    {"noi_dung": "   ", "ma_bam": "m", "boi": BOI},
    {"noi_dung": "x" * 2001, "ma_bam": "m", "boi": BOI},
    {"noi_dung": 5, "ma_bam": "m", "boi": BOI},
    {"noi_dung": "ok", "ma_bam": "", "boi": BOI},
    {"noi_dung": "ok", "ma_bam": "m", "boi": "ke-la"},
    {"noi_dung": "ok", "ma_bam": "m"},
])
def test_post_tin_sai_dinh_dang_400_khong_ghi(mk, than):
    e = mk()
    ma = e.chat()
    st, d = goi(e, "POST", f"/doi-ai/chat/{ma}/tin", than=than)
    assert st == 400 and d["ma"] == "sai_dinh_dang"
    assert e.tin_chu(ma) == []


def test_post_tin_id_sai_400_khong_ton_tai_404(mk):
    e = mk()
    assert post_tin(e, "zzz")[0] == 400
    st, d = post_tin(e, MA_LA)
    assert st == 404 and d["ma"] == "khong_co_cuoc_chat"


def test_post_tin_cuoc_chat_khoa_409_khong_ghi_dong_moi(mk):
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    e.kc.dat_khoa(ma, "soat_cong_cu")
    st, d = post_tin(e, ma, mb="k1")
    assert st == 409 and d["ma"] == "khoa_soat" and d["khoa_ly_do"] == "soat_cong_cu" and d["nhan"]
    assert e.tin_chu(ma) == [] and e.phien == []
    e.kc.dat_khoa(ma, "con_song")                                                         # tập cờ: cả hai
    st, d = post_tin(e, ma, mb="k2")
    assert st == 409 and d["ma"] == "khoa_con_song" and set(d["khoa_ly_do"].split(",")) == {"soat_cong_cu", "con_song"}
    assert e.tin_chu(ma) == []


def test_ma_bam_da_co_van_dup_ke_ca_khi_cuoc_chat_khoa(mk):
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    st, d = post_tin(e, ma, mb="truoc")
    assert st == 202 and d["dup"] is False
    e.kc.dat_khoa(ma, "soat_cong_cu")
    st, d2 = post_tin(e, ma, mb="truoc")
    assert st == 202 and d2["dup"] is True and d2["stt"] == d["stt"]                      # bước 0a: không 409
    assert post_tin(e, ma, mb="moi")[0] == 409


def test_vuot_han_muc_anh_xa_429(mk, monkeypatch):
    e = mk()
    ma = e.chat()

    def vuot(*a, **k):
        raise VuotHanMucDoiAi("spawn_nhieu", "mở phiên nhiều quá")
    monkeypatch.setattr(e.qc, "gui_tin", vuot)
    st, d = post_tin(e, ma)
    assert st == 429 and d == {"ma": "spawn_nhieu", "nhan": "mở phiên nhiều quá"}

    def vuot2(*a, **k):
        raise VuotHanMuc("trần claude")
    monkeypatch.setattr(e.qc, "gui_tin", vuot2)
    st, d = post_tin(e, ma)
    assert st == 429 and d["ma"] == "han_muc" and "trần claude" in d["nhan"]


def test_ngoai_le_bat_ngo_khong_thoat_khoi_handler_500(mk, monkeypatch):
    e = mk()
    ma = e.chat()

    def no(*a, **k):
        raise RuntimeError("chi tiết nội bộ không được lộ")
    monkeypatch.setattr(e.qc, "gui_tin", no)
    st, d = post_tin(e, ma)
    assert st == 500 and d["ma"] == "loi_noi_bo" and "chi tiết nội bộ" not in json.dumps(d, ensure_ascii=False)


# ================================================================ dừng / đóng / mở khoá
def test_dung_khong_co_phien_404_va_co_phien_200(mk):
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    st, d = goi(e, "POST", f"/doi-ai/chat/{ma}/dung", than={})
    assert st == 404 and d["ma"] == "khong_co_phien"
    assert goi(e, "POST", f"/doi-ai/chat/{MA_LA}/dung", than={})[0] == 404
    post_tin(e, ma)
    e.cho_phien()
    st, d = goi(e, "POST", f"/doi-ai/chat/{ma}/dung", than={})
    assert st == 200 and d["ok"] is True
    e.nghi(ma)


def test_dong_con_tin_cho_409_khong_phien_200_da_dong_false(mk):
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    assert goi(e, "POST", f"/doi-ai/chat/{ma}/dong", than={}) == (200, {"ok": True, "da_dong": False})
    post_tin(e, ma)
    e.cho_phien()
    st, d = goi(e, "POST", f"/doi-ai/chat/{ma}/dong", than={})
    assert st == 409 and d["ma"] == "con_tin_cho"
    goi(e, "POST", f"/doi-ai/chat/{ma}/dung", than={})
    e.nghi(ma)


def test_mo_khoa_soat_con_song_dang_dong_cas_thua_va_id_sai(mk):
    e = mk(kich_ban=[kb_cho])
    # (a1) khoá soat_cong_cu → da_mo true, gui_tin kế không còn 409, trạng thái không đổi
    m1 = e.chat()
    e.kc.dat_khoa(m1, "soat_cong_cu")
    assert goi(e, "POST", f"/doi-ai/chat/{m1}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": True})
    assert e.cc(m1)["trang_thai"] == "rang" and e.cc(m1)["khoa_ly_do"] is None
    assert post_tin(e, m1, mb="sau-mo")[0] == 202
    # (a3) gọi lần hai → da_mo false
    assert goi(e, "POST", f"/doi-ai/chat/{m1}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": False})
    # (a2) con_song ở dang_dong → rang
    m2 = e.chat()
    e.kc.dat_trang_thai(m2, "dang_dong")
    e.kc.dat_khoa(m2, "con_song")
    assert goi(e, "POST", f"/doi-ai/chat/{m2}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": True})
    assert e.cc(m2)["trang_thai"] == "rang"
    assert goi(e, "GET", f"/doi-ai/chat/{m2}")[1]["khoa_ly_do"] is None
    # (a4) con_song mà trang_thai='dang_chay' (CAS thua) → da_mo false, cờ GIỮ, không sự kiện he_thong
    m3 = e.chat()
    e.kc.dat_trang_thai(m3, "dang_chay")
    e.kc.dat_khoa(m3, "con_song")
    truoc = e.kc.doc_tin(m3, 0, 1 << 30)
    assert goi(e, "POST", f"/doi-ai/chat/{m3}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": False})
    assert goi(e, "GET", f"/doi-ai/chat/{m3}")[1]["khoa_ly_do"] == "con_song"
    assert e.kc.doc_tin(m3, 0, 1 << 30) == truoc
    # (a5) id sai định dạng → 400; id đúng định dạng nhưng không có → 200 da_mo false (không 404/409)
    assert goi(e, "POST", "/doi-ai/chat/xyz/mo-khoa", than={})[0] == 400
    assert goi(e, "POST", f"/doi-ai/chat/{MA_LA}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": False})


def test_mo_hinh_ok_va_tu_choi_mo_hinh_chua_cam_agent_la(mk):
    e = mk()
    ok = goi(e, "POST", f"/doi-ai/agent/{AGENT}/mo-hinh", than={"mo_hinh": MODEL_CLAUDE})
    assert ok == (200, {"ok": True, "mo_hinh": MODEL_CLAUDE}) and e.kc.doc_mo_hinh(AGENT) == MODEL_CLAUDE
    assert goi(e, "POST", f"/doi-ai/agent/{AGENT}/mo-hinh", than={"mo_hinh": "gemini"})[0] == 400      # chua_cam
    assert goi(e, "POST", f"/doi-ai/agent/{AGENT}/mo-hinh", than={"mo_hinh": "mo-hinh-la"})[0] == 400
    assert goi(e, "POST", f"/doi-ai/agent/{AGENT}/mo-hinh", than={})[0] == 400
    assert goi(e, "POST", "/doi-ai/agent/aff-khong-co/mo-hinh", than={"mo_hinh": MODEL_CLAUDE})[0] == 404
    assert goi(e, "POST", "/doi-ai/agent/A%20B/mo-hinh", than={"mo_hinh": MODEL_CLAUDE})[0] == 400
    assert goi(e, "POST", "/doi-ai/agent/truong-phong-aff/mo-hinh", than={"mo_hinh": MODEL_CLAUDE})[0] == 200


def test_tuyen_la_404_sai_phuong_thuc_405(mk):
    e = mk()
    ma = e.chat()
    assert goi(e, "GET", "/doi-ai/khong-co")[0] == 404
    assert goi(e, "GET", "/doi-ai/")[0] == 404
    assert goi(e, "GET", "/doi-ai/ban-doi/")[0] == 404
    assert goi(e, "GET", f"/doi-ai/chat/{ma}/tin")[0] == 405
    assert goi(e, "POST", "/doi-ai/ban-doi", than={})[0] == 405
    assert goi(e, "POST", f"/doi-ai/chat/{ma}", than={})[0] == 405
    assert goi(e, "GET", f"/doi-ai/chat/{ma}/khong-co")[0] == 404


def test_than_khong_phai_dict_khong_ne(mk):
    e = mk()
    assert goi(e, "POST", "/doi-ai/chat", than=None)[0] == 400
    st, _ = da.xu_ly_doi_ai("POST", "/doi-ai/chat", None, ["x"], e.qc, e.kc, lambda: DANH_BA, e.kv, "x", e.hm)
    assert st == 400


# ================================================================ khôi phục thật → API (D6 → khoi_phuc → 409)
@pytest.mark.parametrize("xuat_phat", ["dang_chay", "dang_dong"])
def test_chuoi_d6_khoi_phuc_api_409_khoa_con_song_roi_mo_khoa(mk, tmp_path, monkeypatch, xuat_phat):
    """Ca XUẤT PHÁT dang_chay: dựng bằng mã THẬT (không dựng tay con_song_pid): tiến trình con thật + KhoViec thật +
    `BoChay.khoi_dong()` thật (giet_cay → False để D6 vào nhánh con_song) → `khoi_phuc(kq["con_song"])` → API."""
    import psutil

    from runner import vong_lap as vl
    from test_runner_vong_lap import lam_mt
    e = mk(kich_ban=[kb_cho])
    ma = e.chat()
    g = e.kv.tao("doi_ai_chat", AGENT, {"agent": AGENT, "cuoc_chat": ma}, "nhe", "dang_chay", "doi_ai")
    con = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        tl = psutil.Process(con.pid).create_time()
        e.kv.ghi_tien_trinh(g["id"], con.pid, tl)
        e.kc.dat_guong(ma, g["id"])
        e.kc.dat_trang_thai(ma, xuat_phat)
        e.kc.ghi_pid(ma, con.pid, tl)
        monkeypatch.setattr(vl.tt, "giet_cay", lambda pid, tl_=None: False)
        (tmp_path / "bo").mkdir()
        bo = vl.BoChay(e.kv, lam_mt(tmp_path / "bo"), dict(e.hm), tmp_path / "bo" / "data" / "log", lambda x: x)
        kq = bo.khoi_dong()
        assert kq["con_song"] == [con.pid] and e.kv.lay(g["id"])["pid"] is None
        e.qc.khoi_phuc(con_song_pid=kq["con_song"])
        assert e.cc(ma)["trang_thai"] == "dang_dong"
        st, d = post_tin(e, ma, mb="sau-restart")
        assert st == 409 and d["ma"] == "khoa_con_song" and "con_song" in d["khoa_ly_do"].split(",")
        assert e.tin_chu(ma) == [] and e.phien == []
        e.kc.dat_khoa(ma, "soat_cong_cu")                                                  # tập cờ: cả hai mã
        st, d = post_tin(e, ma, mb="sau-restart-2")
        assert st == 409 and d["ma"] == "khoa_con_song" and set(d["khoa_ly_do"].split(",")) == {"con_song", "soat_cong_cu"}
        assert goi(e, "POST", f"/doi-ai/chat/{ma}/mo-khoa", than={}) == (200, {"ok": True, "da_mo": True})
        assert goi(e, "GET", f"/doi-ai/chat/{ma}")[1]["khoa_ly_do"] is None
        assert e.cc(ma)["trang_thai"] == "rang"
        assert post_tin(e, ma, mb="sau-mo-khoa")[0] == 202
    finally:
        con.kill()
        con.wait(10)


# ================================================================ qua HTTP thật (hook ở api.py)
@pytest.fixture
def may_doi_ai(tmp_path, mt, dong, mk):
    e = mk()
    cung = da.DoiAi(e.qc, e.kc, lambda: DANH_BA_DAY_DU, str(tmp_path / "runner.db"))
    m = May(tmp_path, mt, dong, doi_ai=cung)
    m.e = e                                                                              # type: ignore[attr-defined]
    yield m
    m.dong_lai()


def test_http_tat_503_tat_true_ca_get_va_post(tmp_path, mt, dong):
    m = May(tmp_path, mt, dong)                                                          # không truyền doi_ai
    try:
        assert m.goi("GET", "/doi-ai/ban-doi") == (503, {"tat": True})
        assert m.goi("GET", f"/doi-ai/chat/{MA_LA}?tu=0") == (503, {"tat": True})
        assert m.goi("POST", "/doi-ai/chat", {"agent": AGENT, "ma_bam": "m", "boi": BOI}) == (503, {"tat": True})
        assert m.goi("GET", "/doi-ai/ban-doi", khoa=False)[0] == 401                     # khoá runner vẫn kiểm trước
        assert m.goi("POST", "/doi-ai/chat", {"agent": AGENT}, ky=False)[0] == 401       # POST vẫn phải ký
    finally:
        m.dong_lai()


def test_http_bat_dung_tuyen_ban_doi_chat_tin_va_gan_khoa_ghi(may_doi_ai):
    m = may_doi_ai
    assert m.e.qc._khoa_ghi is not None                                                  # tao_handler đã dat_khoa_ghi
    st, d = m.goi("GET", "/doi-ai/ban-doi")
    assert st == 200 and any(a["ma"] == AGENT for a in d["agents"])
    st, d = m.goi("POST", "/doi-ai/chat", {"agent": AGENT, "ma_bam": "c1", "boi": BOI})
    assert st == 201
    ma = d["ma"]
    st, d = m.goi("POST", f"/doi-ai/chat/{ma}/tin", {"noi_dung": "chào", "ma_bam": "t1", "boi": BOI})
    assert st == 202 and d["dup"] is False
    st, d = m.goi("POST", f"/doi-ai/chat/{ma}/tin", {"noi_dung": "chào", "ma_bam": "t1", "boi": BOI})
    assert st == 202 and d["dup"] is True
    st, d = m.goi("GET", f"/doi-ai/chat/{ma}?tu=0")
    assert st == 200 and d["tin"][0]["noi_dung"] == "chào"
    assert m.goi("POST", f"/doi-ai/chat/{ma}/dung", {})[0] in (200, 404)
    m.e.dung_het()


def test_http_danh_muc_khong_liet_ke_doi_ai_chat_va_viec_van_liet_ke_dong_chat(may_doi_ai):
    m = may_doi_ai
    st, d = m.goi("GET", "/danh-muc")
    assert st == 200 and "doi_ai_chat" not in [l["ma"] for l in d["loai"]]
    g = m.kho.tao("doi_ai_chat", AGENT, {"agent": AGENT, "cuoc_chat": MA_LA}, "nhe", "dang_chay", "doi_ai")
    st, d = m.goi("GET", "/viec")
    assert st == 200 and g["id"] in [v["id"] for v in d["viec"]]                          # không ẩn khỏi ⚙ Việc (§4.3)
    st, d = m.goi("GET", f"/viec/{g['id']}")
    assert st == 200 and d["viec"]["loai"] == "doi_ai_chat"
    assert m.goi("POST", f"/viec/{g['id']}/huy", {"boi": "nhan"})[0] == 200                # ngoại lệ duy nhất: huỷ


def test_http_tin_va_dung_dong_thoi_hai_luong_khong_deadlock(may_doi_ai):
    """Thứ tự khoá `khoa_ghi` → `_khoa_chat` (CL16): POST tin (lấy khoa_ghi trong gui_tin) song song với POST /viec."""
    m = may_doi_ai
    ma = m.goi("POST", "/doi-ai/chat", {"agent": AGENT, "ma_bam": "c", "boi": BOI})[1]["ma"]
    loi: list[BaseException] = []

    def tin():
        try:
            for i in range(15):
                m.goi("POST", f"/doi-ai/chat/{ma}/tin", {"noi_dung": f"n{i}", "ma_bam": f"t{i}", "boi": BOI})
        except BaseException as ex:  # noqa: BLE001
            loi.append(ex)

    def viec():
        try:
            for i in range(15):
                m.goi("POST", "/viec", {"loai": "phan_tich_uid", "tham_so": {"uid": f"17294209306110{i:05d}"},
                                        "boi": "nhan"})
        except BaseException as ex:  # noqa: BLE001
            loi.append(ex)
    ts = [threading.Thread(target=tin), threading.Thread(target=viec)]
    [t.start() for t in ts]
    [t.join(timeout=60) for t in ts]
    assert not any(t.is_alive() for t in ts) and not loi
    m.e.dung_het()
