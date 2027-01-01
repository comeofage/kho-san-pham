"""Test KhoDoiAi (DA-B2) — chạy: python -B -m pytest tools/test_runner_doi_ai_kho.py -q -p no:cacheprovider"""
import json
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from runner.doi_ai_kho import KhoDoiAi, TrungMaBam  # noqa: E402


@pytest.fixture
def kho(tmp_path):
    k = KhoDoiAi(str(tmp_path / "doi_ai.db"))
    yield k
    k.dong_ket_noi()  # CL6: đóng handle trước khi tmp_path dọn (NTFS)


@pytest.fixture
def ma(kho):
    return kho.tao_cuoc_chat("aff-radar", "claude-sonnet-5-5")


def _chu(kho, ma, ma_bam, noi="xin chào", tt="cho_tra_loi"):
    return kho.them_tin(ma, "chu", "van_ban", noi, {"trang_thai": tt, "boi": "nhan"}, ma_bam)


def _trang_thai_tin(kho, ma, stt):
    return next(t for t in kho.doc_tin(ma) if t["stt"] == stt)["thong_tin"]["trang_thai"]


def _chay_song_song(*ham, cho_phep=()):
    """Chạy các hàm đồng thời. Ngoại lệ thuộc `cho_phep` được trả về như kết quả; ngoại lệ khác bị thu thập
    và làm test FAIL (kèm toàn bộ lỗi)."""
    loi = []
    ket_qua = {}
    bar = threading.Barrier(len(ham))

    def boc(i, h):
        def chay():
            bar.wait()
            try:
                ket_qua[i] = h()
            except Exception as e:  # noqa: BLE001 - thu thập để assert ở luồng chính
                if cho_phep and isinstance(e, cho_phep):
                    ket_qua[i] = e
                else:
                    loi.append(e)
        return chay
    ts = [threading.Thread(target=boc(i, h)) for i, h in enumerate(ham)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not any(t.is_alive() for t in ts), "luồng không kết thúc sau 30s"
    assert not loi, f"ngoại lệ ngoài dự kiến trong luồng: {loi!r}"
    return [ket_qua[i] for i in range(len(ham))]


# ---------------------------------------------------------------- cơ bản
def test_wal_va_mo_luoi(tmp_path):
    k = KhoDoiAi(str(tmp_path / "x.db"))
    assert not (tmp_path / "x.db").exists()  # chưa mở khi chưa dùng
    k.tao_cuoc_chat("a", "m")
    assert k._ket_noi().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    k.dong_ket_noi()
    k.dong_ket_noi()  # idempotent


def test_tao_va_gan_nhat(kho):
    assert kho.cuoc_chat_gan_nhat("aff-radar") is None
    m1 = kho.tao_cuoc_chat("aff-radar", "m1")
    m2 = kho.tao_cuoc_chat("aff-radar", "m2")
    kho.tao_cuoc_chat("khac", "m3")
    assert len(m1) == 16 and int(m1, 16) >= 0 and m1 != m2
    c = kho.cuoc_chat_gan_nhat("aff-radar")
    assert c["ma"] == m2 and c["mo_hinh"] == "m2" and c["trang_thai"] == "rang"
    assert c["phien_da_tao"] == 0 and c["khoa_ly_do"] is None and c["guong_id"] is None


def test_dat_trang_thai_va_phien(kho, ma):
    kho.dat_trang_thai(ma, "dang_chay")
    kho.dat_phien(ma, "sess-1", True)
    c = kho.doc_cuoc_chat(ma)
    assert (c["trang_thai"], c["session_id"], c["phien_da_tao"]) == ("dang_chay", "sess-1", 1)
    with pytest.raises(ValueError):
        kho.dat_trang_thai(ma, "la")
    assert kho.doc_cuoc_chat("khong-co") is None


def test_mo_hinh_agent(kho):
    assert kho.doc_mo_hinh("a") is None
    kho.dat_mo_hinh("a", "m1")
    kho.dat_mo_hinh("a", "m2")
    assert kho.doc_mo_hinh("a") == "m2"


def test_them_de_xuat(kho, ma):
    kho.them_de_xuat(ma, 3, "taovideo", {"uid": "ä"}, "vì sao")
    with kho._mutex:
        r = kho._ket_noi().execute("SELECT * FROM de_xuat").fetchall()
    assert len(r) == 1 and r[0]["loai_viec"] == "taovideo" and json.loads(r[0]["tham_so"]) == {"uid": "ä"}


def test_them_tin_cuoc_chat_la(kho):
    with pytest.raises(ValueError):
        kho.them_tin("khong-co", "chu", "van_ban", "x")
    with pytest.raises(ValueError):
        kho.them_tin("khong-co", "ai", "van_ban", "x")


# ------------------------------------------------------- stt / luồng / byte
def test_stt_lien_tuc_hai_luong_50_tin(kho, ma):
    def ghi(ten):
        def f():
            for i in range(50):
                kho.them_tin(ma, "agent", "van_ban", f"{ten}{i}")
        return f
    _chay_song_song(ghi("a"), ghi("b"))
    tin = kho.doc_tin(ma, toi_da_byte=10**9)
    assert [t["stt"] for t in tin] == list(range(1, 101))


def test_doc_tin_tu_va_tran_byte(kho, ma):
    for i in range(10):
        kho.them_tin(ma, "agent", "van_ban", "x" * 100)
    assert [t["stt"] for t in kho.doc_tin(ma, tu=7)] == [8, 9, 10]
    mot = len(json.dumps(kho.doc_tin(ma)[0], ensure_ascii=False).encode())
    ds = kho.doc_tin(ma, toi_da_byte=mot * 3 + 5)
    assert [t["stt"] for t in ds] == [1, 2, 3]
    ds = kho.doc_tin(ma, tu=3, toi_da_byte=mot * 2 + 20)
    assert [t["stt"] for t in ds] == [4, 5]
    # tin đầu lớn hơn trần vẫn được trả để poll không kẹt
    assert [t["stt"] for t in kho.doc_tin(ma, tu=9, toi_da_byte=1)] == [10]
    assert kho.doc_tin(ma, tu=10) == []


def test_doc_tin_dem_byte_utf8(kho, ma):
    kho.them_tin(ma, "agent", "van_ban", "ệ" * 200)  # 3 byte/ký tự
    kho.them_tin(ma, "agent", "van_ban", "b")
    ds = kho.doc_tin(ma, toi_da_byte=500)  # tin 1 ~ 600+ byte → vượt, chỉ tin đầu được trả
    assert [t["stt"] for t in ds] == [1]


def test_cat_tin_cu_khi_mo(tmp_path):
    p = str(tmp_path / "d.db")
    k = KhoDoiAi(p)
    ma = k.tao_cuoc_chat("a", "m")
    for i in range(230):
        k.them_tin(ma, "agent", "van_ban", str(i))
    k.dong_ket_noi()
    ds = k.doc_tin(ma, toi_da_byte=10**9)
    k.dong_ket_noi()
    assert len(ds) == 200 and ds[0]["stt"] == 31 and ds[-1]["stt"] == 230


# ------------------------------------------------------------- ma_bam
def test_ma_bam_trung_nem_trung_ma_bam(kho, ma):
    s = _chu(kho, ma, "b1")
    with pytest.raises(TrungMaBam):
        _chu(kho, ma, "b1")
    assert [t["stt"] for t in kho.doc_tin(ma)] == [s]  # đúng một dòng
    # tin sau vẫn đánh stt liền (giao dịch thua đã rollback)
    assert _chu(kho, ma, "b2") == s + 1


def test_ma_bam_khac_cuoc_chat_duoc_phep_va_khong_lan(kho):
    a, b = kho.tao_cuoc_chat("a", "m"), kho.tao_cuoc_chat("b", "m")
    sa = _chu(kho, a, "same")
    _chu(kho, b, "pad")
    sb = _chu(kho, b, "same")
    assert (sa, sb) == (1, 2)
    assert kho.tra_ma_bam(a, "same")["stt"] == 1
    assert kho.tra_ma_bam(b, "same")["stt"] == 2


def test_ma_bam_none_nhieu_lan(kho, ma):
    kho.them_tin(ma, "agent", "van_ban", "1")
    kho.them_tin(ma, "agent", "van_ban", "2")
    assert len(kho.doc_tin(ma)) == 2


def test_hai_luong_cung_ma_bam_dung_mot_thang(kho, ma):
    kq = _chay_song_song(lambda: _chu(kho, ma, "dua"), lambda: _chu(kho, ma, "dua"), cho_phep=(TrungMaBam,))
    assert sum(isinstance(x, int) for x in kq) == 1
    assert sum(isinstance(x, TrungMaBam) for x in kq) == 1
    assert len(kho.doc_tin(ma)) == 1


def test_tra_ma_bam(kho, ma):
    assert kho.tra_ma_bam(ma, "la") is None
    s = _chu(kho, ma, "b1")
    assert kho.tra_ma_bam(ma, "b1") == {"stt": s, "trang_thai": "cho_tra_loi"}
    assert kho.dat_trang_thai_tin(ma, s, ["cho_tra_loi"], "loi", "x")
    assert kho.tra_ma_bam(ma, "b1") == {"stt": s, "trang_thai": "loi"}  # trạng thái mới nhất
    assert len(kho.doc_tin(ma)) == 1  # chỉ đọc, không ghi


# ------------------------------------------------- trạng thái tin (CAS)
def test_dat_trang_thai_tin_cas_va_da_gui_luc(kho, ma):
    s = _chu(kho, ma, "b1")
    assert not kho.dat_trang_thai_tin(ma, s, ["da_gui"], "loi")
    assert _trang_thai_tin(kho, ma, s) == "cho_tra_loi"
    t0 = time.time()
    assert kho.dat_trang_thai_tin(ma, s, ["cho_tra_loi"], "da_gui")
    tt = kho.doc_tin(ma)[0]["thong_tin"]
    assert tt["trang_thai"] == "da_gui" and t0 <= tt["da_gui_luc"] <= time.time()
    assert tt["boi"] == "nhan"  # không mất khoá cũ
    assert not kho.dat_trang_thai_tin(ma, 99, ["cho_tra_loi"], "loi")
    with pytest.raises(ValueError):
        kho.dat_trang_thai_tin(ma, s, ["da_gui"], "la")


def test_cas_da_gui_loi_thang_dung_mot_lan_hai_luong(kho, ma):
    s = _chu(kho, ma, "b1", tt="da_gui")
    kq = _chay_song_song(
        lambda: kho.dat_trang_thai_tin(ma, s, ["da_gui"], "loi", "phiên bị ngắt"),
        lambda: kho.dat_trang_thai_tin(ma, s, ["da_gui"], "loi", "phiên bị ngắt"))
    assert sorted(kq) == [False, True]
    assert kho.doc_tin(ma)[0]["thong_tin"]["ly_do"] == "phiên bị ngắt"


def test_tin_cho_gui_dau_va_tin_dang_gui(kho, ma):
    assert kho.tin_cho_gui_dau(ma) is None
    s1, s2, s3 = (_chu(kho, ma, f"b{i}") for i in (1, 2, 3))
    assert kho.tin_cho_gui_dau(ma)["stt"] == s1
    assert kho.dem_tin_cho_tra_loi(ma) == 3
    kho.dat_trang_thai_tin(ma, s1, ["cho_tra_loi"], "da_gui")
    assert kho.tin_cho_gui_dau(ma) is None  # còn da_gui → None
    assert [t["stt"] for t in kho.tin_dang_gui(ma)] == [s1]
    kho.dat_trang_thai_tin(ma, s2, ["cho_tra_loi"], "da_gui")
    assert [t["stt"] for t in kho.tin_dang_gui(ma)] == [s1, s2]
    kho.danh_dau_da_tra_loi(ma, s2)
    assert kho.tin_dang_gui(ma) == []
    assert kho.tin_cho_gui_dau(ma)["stt"] == s3
    assert kho.dem_tin_cho_tra_loi(ma) == 1


def test_danh_dau_da_tra_loi_chi_den_stt(kho, ma):
    s1, s2 = _chu(kho, ma, "b1", tt="da_gui"), _chu(kho, ma, "b2", tt="da_gui")
    kho.danh_dau_da_tra_loi(ma, s1)
    assert _trang_thai_tin(kho, ma, s1) == "da_tra_loi"
    assert _trang_thai_tin(kho, ma, s2) == "da_gui"


def test_tin_agent_khong_tinh_la_tin_cho(kho, ma):
    kho.them_tin(ma, "agent", "van_ban", "trả lời")
    assert kho.dem_tin_cho_tra_loi(ma) == 0 and kho.tin_cho_gui_dau(ma) is None


def test_huy_tin_cho_mac_dinh_va_gom_da_gui(kho, ma):
    s1 = _chu(kho, ma, "b1", tt="da_gui")
    s2, s3 = _chu(kho, ma, "b2"), _chu(kho, ma, "b3")
    kho.dat_trang_thai_tin(ma, s3, ["cho_tra_loi"], "da_tra_loi")
    assert kho.huy_tin_cho(ma, "huy", "dừng") == 1
    assert [_trang_thai_tin(kho, ma, s) for s in (s1, s2, s3)] == ["da_gui", "huy", "da_tra_loi"]
    s4 = _chu(kho, ma, "b4")
    assert kho.huy_tin_cho(ma, "loi", "ngắt", gom_da_gui=True) == 2  # s1 (da_gui) + s4
    assert [_trang_thai_tin(kho, ma, s) for s in (s1, s2, s4)] == ["loi", "huy", "loi"]
    assert kho.doc_tin(ma)[0]["thong_tin"]["ly_do"] == "ngắt"
    assert kho.tin_cho_gui_dau(ma) is None
    with pytest.raises(ValueError):
        kho.huy_tin_cho(ma, "xong", "x")


def test_het_han_tin(kho, ma, monkeypatch):
    dong_ho = iter(x * 0.5 + 1_000_000.0 for x in range(10_000))
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: next(dong_ho))  # luc tăng dần tường minh (Windows: time.time() có thể trùng)
        s1, s2 = _chu(kho, ma, "b1"), _chu(kho, ma, "b2")
    luc = [t["luc"] for t in kho.doc_tin(ma)]
    assert luc[0] < luc[1]
    moc = luc[1]  # tin 2 có luc == moc → không `<` moc
    assert kho.het_han_tin(ma, moc) == 1
    assert _trang_thai_tin(kho, ma, s1) == "het_han" and _trang_thai_tin(kho, ma, s2) == "cho_tra_loi"
    assert kho.het_han_tin(ma, time.time() + 10) == 1
    assert kho.het_han_tin(ma, time.time() + 10) == 0  # het_han không bị đổi lại


# ------------------------------------------------------------ đếm theo ngày
def test_dem_tin_chu_ngay_va_cuoc_chat_ngay(kho):
    a = kho.tao_cuoc_chat("a", "m")
    b = kho.tao_cuoc_chat("b", "m")
    _chu(kho, a, "1")
    _chu(kho, b, "2")
    kho.them_tin(a, "agent", "van_ban", "không tính")
    kho.them_tin(a, "he_thong", "van_ban", "không tính")
    hom_nay = (datetime.now(timezone.utc) + timedelta(hours=7)).strftime("%Y-%m-%d")
    hom_qua = (datetime.now(timezone.utc) + timedelta(hours=7, days=-1)).strftime("%Y-%m-%d")
    assert kho.dem_tin_chu_ngay(hom_nay) == 2
    assert kho.dem_tin_chu_ngay(hom_qua) == 0
    assert kho.dem_cuoc_chat_ngay(hom_nay) == 2
    assert kho.dem_cuoc_chat_ngay(hom_qua) == 0


def test_dem_theo_ngay_vn_qua_nua_dem(kho):
    """luc 2026-12-02 18:00 UTC = 03/12 01:00 VN → thuộc ngày VN 2026-12-03."""
    ma = kho.tao_cuoc_chat("a", "m")
    luc = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc).timestamp()
    _chu(kho, ma, "1")
    with kho._mutex:
        kho._ket_noi().execute("UPDATE tin SET luc=?", (luc,))
        kho._ket_noi().execute("UPDATE cuoc_chat SET tao_luc=?", (luc,))
    assert kho.dem_tin_chu_ngay("2026-12-03") == 1 and kho.dem_tin_chu_ngay("2026-12-02") == 0
    assert kho.dem_cuoc_chat_ngay("2026-12-03") == 1 and kho.dem_cuoc_chat_ngay("2026-12-02") == 0


# ---------------------------------------------------------- (a) guong_id
def test_dat_guong(kho, ma):
    kho.dat_guong(ma, "g-1")
    assert kho.doc_cuoc_chat(ma)["guong_id"] == "g-1"
    kho.dat_guong(ma, None)
    assert kho.doc_cuoc_chat(ma)["guong_id"] is None


# ----------------------------------------------------------- (e) CAS chat
def test_dat_trang_thai_cas(kho, ma):
    assert not kho.dat_trang_thai_cas(ma, ["dang_chay"], "dang_dong")
    assert kho.doc_cuoc_chat(ma)["trang_thai"] == "rang"
    kho.dat_trang_thai(ma, "dang_chay")
    assert kho.dat_trang_thai_cas(ma, ["dang_chay", "dang_dong"], "dang_dong")
    assert kho.doc_cuoc_chat(ma)["trang_thai"] == "dang_dong"
    assert kho.dat_trang_thai_cas(ma, ["dang_chay", "dang_dong"], "dang_dong")  # giữ nguyên vẫn True
    assert not kho.dat_trang_thai_cas("khong-co", ["rang"], "dang_chay")


def test_dat_trang_thai_cas_thang_dung_mot_lan_hai_luong(kho, ma):
    kq = _chay_song_song(lambda: kho.dat_trang_thai_cas(ma, ["rang"], "dang_chay"),
                         lambda: kho.dat_trang_thai_cas(ma, ["rang"], "dang_chay"))
    assert sorted(kq) == [False, True]


# ----------------------------------------------------- dat_khoa / mo_khoa
def test_dat_khoa_tap_co(kho, ma):
    kho.dat_khoa(ma, "soat_cong_cu")
    assert kho.doc_cuoc_chat(ma)["khoa_ly_do"] == "soat_cong_cu"
    kho.dat_khoa(ma, "con_song")
    assert kho.doc_cuoc_chat(ma)["khoa_ly_do"] == "con_song,soat_cong_cu"  # không ghi đè, sắp xếp
    kho.dat_khoa(ma, "con_song")
    assert kho.doc_cuoc_chat(ma)["khoa_ly_do"] == "con_song,soat_cong_cu"  # idempotent
    kho.dat_khoa(ma, None)
    assert kho.doc_cuoc_chat(ma)["khoa_ly_do"] is None
    with pytest.raises(ValueError):
        kho.dat_khoa(ma, "la")
    kho.dat_khoa("khong-co", "con_song")  # không ném


def test_mo_khoa_chi_soat_cong_cu_khong_doi_trang_thai(kho, ma):
    kho.dat_trang_thai(ma, "dang_chay")
    kho.ghi_pid(ma, 5, 1.5)
    kho.dat_khoa(ma, "soat_cong_cu")
    assert kho.mo_khoa(ma) == "soat_cong_cu"
    c = kho.doc_cuoc_chat(ma)
    assert c["khoa_ly_do"] is None and c["trang_thai"] == "dang_chay" and c["pid"] == 5
    assert kho.mo_khoa(ma) is None


def test_mo_khoa_con_song_dang_dong(kho, ma):
    kho.dat_trang_thai(ma, "dang_dong")
    kho.ghi_pid(ma, 7, 2.5)
    kho.dat_khoa(ma, "con_song")
    assert kho.mo_khoa(ma) == "con_song"
    c = kho.doc_cuoc_chat(ma)
    assert (c["trang_thai"], c["khoa_ly_do"], c["pid"], c["pid_tao_luc"]) == ("rang", None, None, None)
    assert kho.mo_khoa(ma) is None  # lần hai: idempotent
    assert kho.doc_cuoc_chat(ma)["trang_thai"] == "rang"


def test_mo_khoa_ca_hai_co_o_dang_dong(kho, ma):
    kho.dat_trang_thai(ma, "dang_dong")
    kho.dat_khoa(ma, "soat_cong_cu")
    kho.dat_khoa(ma, "con_song")
    assert kho.mo_khoa(ma) == "con_song,soat_cong_cu"
    c = kho.doc_cuoc_chat(ma)
    assert c["trang_thai"] == "rang" and c["khoa_ly_do"] is None


def test_mo_khoa_cas_thua_giu_ca_hai_co(kho, ma):
    kho.dat_trang_thai(ma, "dang_chay")
    kho.ghi_pid(ma, 9, 3.5)
    kho.dat_khoa(ma, "soat_cong_cu")
    kho.dat_khoa(ma, "con_song")
    assert kho.mo_khoa(ma) is None
    c = kho.doc_cuoc_chat(ma)
    assert c["khoa_ly_do"] == "con_song,soat_cong_cu" and c["trang_thai"] == "dang_chay" and c["pid"] == 9


def test_mo_khoa_con_song_da_la_rang(kho, ma):
    kho.dat_khoa(ma, "con_song")
    kho.ghi_pid(ma, 3, 1.0)
    assert kho.mo_khoa(ma) == "con_song"
    c = kho.doc_cuoc_chat(ma)
    assert c["trang_thai"] == "rang" and c["khoa_ly_do"] is None and c["pid"] is None


def test_mo_khoa_khong_bi_khoa(kho, ma):
    assert kho.mo_khoa(ma) is None
    assert kho.mo_khoa("khong-co") is None


def test_liet_ke_can_khoi_phuc(kho):
    r = kho.tao_cuoc_chat("a", "m")
    c = kho.tao_cuoc_chat("b", "m")
    d = kho.tao_cuoc_chat("c", "m")
    kho.dat_trang_thai(c, "dang_chay")
    kho.ghi_pid(c, 11, 4.5)
    kho.dat_trang_thai(d, "dang_dong")
    kho.dat_khoa(d, "con_song")
    ds = {x["ma"]: x for x in kho.liet_ke_can_khoi_phuc()}
    assert set(ds) == {c, d} and r not in ds
    assert (ds[c]["pid"], ds[c]["pid_tao_luc"]) == (11, 4.5)
    assert ds[d]["khoa_ly_do"] == "con_song" and ds[d]["trang_thai"] == "dang_dong"


# ----------------------------------------------------------------- (h) pid
def test_ghi_pid_doc_pid(kho, ma):
    assert kho.doc_pid(ma) == (None, None)
    assert kho.doc_pid("khong-co") == (None, None)
    kho.dat_trang_thai(ma, "dang_chay")
    kho.dat_khoa(ma, "soat_cong_cu")
    kho.ghi_pid(ma, 1234, 99.25)
    assert kho.doc_pid(ma) == (1234, 99.25)
    c = kho.doc_cuoc_chat(ma)  # không đụng khoa_ly_do/trang_thai
    assert c["khoa_ly_do"] == "soat_cong_cu" and c["trang_thai"] == "dang_chay"
    kho.ghi_pid(ma, None, None)
    assert kho.doc_pid(ma) == (None, None)


# ------------------------------------------------- ALTER TABLE idempotent
def _tao_db_cu(duong):
    kn = sqlite3.connect(duong)
    kn.executescript("""
        CREATE TABLE cuoc_chat(ma TEXT PRIMARY KEY, agent TEXT, mo_hinh TEXT, session_id TEXT,
            phien_da_tao INT, tao_luc REAL, cuoi_luc REAL, trang_thai TEXT);
        INSERT INTO cuoc_chat VALUES('cu0000000000cu00','aff-radar','m',NULL,0,1.0,1.0,'rang');
    """)
    kn.commit()
    kn.close()


def _cot(duong):
    kn = sqlite3.connect(duong)
    try:
        return {r[1] for r in kn.execute("PRAGMA table_info(cuoc_chat)")}
    finally:
        kn.close()


def test_alter_table_db_cu_thieu_cot_idempotent(tmp_path):
    duong = str(tmp_path / "cu.db")
    _tao_db_cu(duong)
    assert not {"guong_id", "pid", "pid_tao_luc", "khoa_ly_do"} & _cot(duong)
    for lan in range(2):  # mở hai lần: lần hai không ném "duplicate column"
        k = KhoDoiAi(duong)
        try:
            c = k.doc_cuoc_chat("cu0000000000cu00")
            assert c["agent"] == "aff-radar"
            if lan == 0:  # DB cũ: cột mới mặc định NULL; lần hai giữ dữ liệu đã ghi
                assert c["pid"] is None and c["guong_id"] is None
            else:
                assert c["pid"] == 1 and c["guong_id"] == "g"
            k.ghi_pid("cu0000000000cu00", 1, 2.0)
            k.dat_guong("cu0000000000cu00", "g")
            k.dat_khoa("cu0000000000cu00", "con_song")
            assert k.doc_pid("cu0000000000cu00") == (1, 2.0)
        finally:
            k.dong_ket_noi()
        assert {"guong_id", "pid", "pid_tao_luc", "khoa_ly_do"} <= _cot(duong)


def test_alter_table_chay_dua_hai_kho_cung_db_cu(tmp_path):
    duong = str(tmp_path / "cu2.db")
    _tao_db_cu(duong)
    khos = [KhoDoiAi(duong) for _ in range(2)]
    try:
        kq = _chay_song_song(lambda: khos[0].doc_cuoc_chat("cu0000000000cu00"),
                             lambda: khos[1].doc_cuoc_chat("cu0000000000cu00"))
        assert all(isinstance(x, dict) for x in kq)
    finally:
        for k in khos:
            k.dong_ket_noi()


def test_mo_lai_giu_du_lieu(tmp_path):
    duong = str(tmp_path / "again.db")
    k = KhoDoiAi(duong)
    ma = k.tao_cuoc_chat("a", "m")
    _chu(k, ma, "b")
    k.dong_ket_noi()
    k2 = KhoDoiAi(duong)
    try:
        assert len(k2.doc_tin(ma)) == 1
        with pytest.raises(TrungMaBam):
            _chu(k2, ma, "b")
    finally:
        k2.dong_ket_noi()


# --------------------------------------------------- P2-2/P2-3/P3: bổ sung vòng 2
def test_cat_tin_cu_giu_tin_chu(tmp_path):
    """60 tin chủ + 240 tin agent: mở lại cắt tin agent cũ, KHÔNG cắt tin chủ; đếm ngày + chống trùng còn nguyên."""
    p = str(tmp_path / "chu.db")
    k = KhoDoiAi(p)
    ma = k.tao_cuoc_chat("a", "m")
    for i in range(60):
        _chu(k, ma, f"b{i}")
    for i in range(240):
        k.them_tin(ma, "agent", "van_ban", str(i))
    hom_nay = (datetime.now(timezone.utc) + timedelta(hours=7)).strftime("%Y-%m-%d")
    assert k.dem_tin_chu_ngay(hom_nay) == 60
    k.dong_ket_noi()
    try:
        ds = k.doc_tin(ma, toi_da_byte=10**9)            # mở lại -> _don_tin_cu
        chu = [t for t in ds if t["vai"] == "chu"]
        agent = [t for t in ds if t["vai"] == "agent"]
        assert len(chu) == 60 and [t["stt"] for t in chu] == list(range(1, 61))
        assert len(agent) == 200 and agent[0]["stt"] == 101 and agent[-1]["stt"] == 300   # stt <= 300-200 bị cắt
        assert k.dem_tin_chu_ngay(hom_nay) == 60
        assert k.tra_ma_bam(ma, "b0")["stt"] == 1
        with pytest.raises(TrungMaBam):
            _chu(k, ma, "b0")
    finally:
        k.dong_ket_noi()


def test_hai_instance_cung_file_db_cas_va_stt(tmp_path):
    p = str(tmp_path / "chung.db")
    k1, k2 = KhoDoiAi(p), KhoDoiAi(p)
    try:
        ma = k1.tao_cuoc_chat("a", "m")
        s = _chu(k1, ma, "b1", tt="da_gui")
        kq = _chay_song_song(lambda: k1.dat_trang_thai_tin(ma, s, ["da_gui"], "loi", "x"),
                             lambda: k2.dat_trang_thai_tin(ma, s, ["da_gui"], "loi", "x"))
        assert sorted(kq) == [False, True]
        kq = _chay_song_song(lambda: k1.dat_trang_thai_cas(ma, ["rang"], "dang_chay"),
                             lambda: k2.dat_trang_thai_cas(ma, ["rang"], "dang_chay"))
        assert sorted(kq) == [False, True]

        def ghi(k, ten):
            def f():
                for i in range(30):
                    k.them_tin(ma, "agent", "van_ban", f"{ten}{i}")
            return f
        _chay_song_song(ghi(k1, "a"), ghi(k2, "b"))
        stt = [t["stt"] for t in k1.doc_tin(ma, toi_da_byte=10**9)]
        assert stt == list(range(1, 62)) and len(set(stt)) == len(stt)   # 1 tin chủ + 60 tin agent, không trùng
    finally:
        k1.dong_ket_noi()
        k2.dong_ket_noi()


def test_commit_loi_rollback_va_ghi_tiep_van_chay(kho, ma):
    class KnLoiCommit:
        """Bọc kết nối thật; COMMIT đầu tiên ném lỗi (sqlite3.Connection là kiểu C, không monkeypatch được)."""
        def __init__(self, that):
            self._that, self.da_ban = that, False

        def execute(self, sql, *a):
            if sql == "COMMIT" and not self.da_ban:
                self.da_ban = True
                raise sqlite3.OperationalError("disk I/O error (giả)")
            return self._that.execute(sql, *a)

        def __getattr__(self, ten):
            return getattr(self._that, ten)

    that = kho._ket_noi()
    kho._kn = bao = KnLoiCommit(that)
    with pytest.raises(sqlite3.OperationalError):
        kho.them_tin(ma, "agent", "van_ban", "mất")
    assert bao.da_ban and not that.in_transaction          # giao dịch đã ROLLBACK, không treo
    s = kho.them_tin(ma, "agent", "van_ban", "còn")        # ghi kế tiếp chạy được
    assert [t["noi_dung"] for t in kho.doc_tin(ma)] == ["còn"] and s == 1


# ------------------------------------------- _bat_wal / _ghi: nhánh lỗi (sửa P3 vòng 2)
class _KnGia:
    """Kết nối giả: `execute` chạy kịch bản; ghi lại câu lệnh đã gọi."""

    def __init__(self, kich_ban):
        self.kich_ban = kich_ban
        self.da_goi = []

    def execute(self, sql, *a):
        self.da_goi.append(sql)
        return self.kich_ban(sql)


class _KqGia:
    def __init__(self, gia_tri):
        self.gia_tri = gia_tri

    def fetchone(self):
        return (self.gia_tri,)


def test_bat_wal_che_do_khac_wal_chi_canh_bao(caplog):
    kn = _KnGia(lambda sql: _KqGia("delete"))
    with caplog.at_level("WARNING", logger="doi_ai_kho"):
        KhoDoiAi._bat_wal(kn)  # không ném
    assert any("journal_mode" in r.getMessage() and "delete" in r.getMessage() for r in caplog.records)


def test_bat_wal_che_do_wal_khong_canh_bao(caplog):
    kn = _KnGia(lambda sql: _KqGia("wal"))
    with caplog.at_level("WARNING", logger="doi_ai_kho"):
        KhoDoiAi._bat_wal(kn)
    assert not caplog.records


def test_bat_wal_het_10_giay_van_locked_thi_nem(monkeypatch):
    import runner.doi_ai_kho as mod

    mo = {"t": 0.0}

    class _Gio:
        @staticmethod
        def monotonic():
            return mo["t"]

        @staticmethod
        def sleep(s):
            mo["t"] += 4.0   # mỗi lần chờ trôi 4 giây giả

    monkeypatch.setattr(mod, "time", _Gio)

    def kb(sql):
        raise sqlite3.OperationalError("database is locked")

    kn = _KnGia(kb)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        KhoDoiAi._bat_wal(kn)
    assert len(kn.da_goi) >= 3          # đã thử lại nhiều lần trước khi bỏ cuộc


def test_bat_wal_thu_lai_roi_thanh_cong(monkeypatch):
    import runner.doi_ai_kho as mod

    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None))
    dem = {"n": 0}

    def kb(sql):
        dem["n"] += 1
        if dem["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return _KqGia("wal")

    KhoDoiAi._bat_wal(_KnGia(kb))
    assert dem["n"] == 3


def test_bat_wal_loi_khac_khong_bi_nuot():
    def kb(sql):
        raise sqlite3.OperationalError("disk I/O error")

    kn = _KnGia(kb)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        KhoDoiAi._bat_wal(kn)
    assert len(kn.da_goi) == 1          # không thử lại


def test_ghi_rollback_loi_khong_che_loi_goc(tmp_path, caplog):
    k = KhoDoiAi(str(tmp_path / "x.db"))
    kn = k._ket_noi()

    class _Boc:
        """Bọc kết nối thật: ROLLBACK ném lỗi, còn lại chuyển tiếp."""

        def execute(self, sql, *a):
            if sql == "ROLLBACK":
                raise sqlite3.OperationalError("rollback hong")
            return kn.execute(sql, *a)

    k._kn = _Boc()
    with caplog.at_level("ERROR", logger="doi_ai_kho"):
        with pytest.raises(ValueError, match="loi goc"):
            with k._ghi():
                raise ValueError("loi goc")
    assert any("ROLLBACK" in r.getMessage() for r in caplog.records)
    kn.execute("ROLLBACK")              # dọn giao dịch thật còn treo
    k._kn = kn
    k.dong_ket_noi()
