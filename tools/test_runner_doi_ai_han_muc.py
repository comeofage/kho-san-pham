"""Test DA-B3 (docs/doi-ai.md §14, §5.4, §7.3): hạn mức chat Đội AI, loại `doi_ai_chat`, mẫu cấm/allowlist.

Chạy: python -B -m pytest tools/test_runner_doi_ai_han_muc.py -q -p no:cacheprovider
Mức kiểm chứng: fixture (thư mục tạm + đọc cây repo thật chỉ liệt kê TÊN file; không `claude`, không đọc nội dung file bí mật).
"""
import fnmatch
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from runner import danh_muc as dm  # noqa: E402
from runner import han_muc  # noqa: E402
from runner.han_muc import (HAN_MUC_TRAN, SAN_DOI_AI, VuotHanMucDoiAi, dem_doi_ai_ngay, han_muc_hieu_luc,  # noqa: E402
                            kiem_sinh_moi, kiem_tin)
from runner.kho_viec import KhoViec  # noqa: E402
from runner.kieu import ThamSoLoi, VuotHanMuc  # noqa: E402

NGAY = "2026-11-17"
HOM_QUA = "2026-11-16"
CHIA_KHOA = re.compile(r"^Read\([A-Za-z]:/")
KHOA_DOI_AI = ("doi_ai_bat", "doi_ai_phien_dong_thoi", "doi_ai_phien_ngay", "doi_ai_tin_ngay", "doi_ai_usd_ngay",
               "doi_ai_usd_phien", "doi_ai_luot_phien", "doi_ai_ranh_dong_s", "doi_ai_het_han_tin_s")


@pytest.fixture(autouse=True)
def _du_lieu_tam(tmp_path, monkeypatch):
    monkeypatch.setenv("KHO_RUNNER_DIR", str(tmp_path))


@pytest.fixture
def kho(tmp_path):
    k = KhoViec(tmp_path / "runner.db", lambda: datetime(2026, 11, 17, 9, 0, 0))
    yield k
    # CL6: KhoViec không có hàm đóng; đóng kết nối của luồng test để không giữ handle mở trên NTFS (Search Indexer)
    ket_noi = getattr(k._cuc_bo, "c", None)
    if ket_noi is not None:
        ket_noi.close()


def _them_guong(db: Path, n: int, usd: float = 0.0, ngay: str = NGAY, loai: str = "doi_ai_chat",
                luu_tru: int = 0, tien_to: str = "g") -> None:
    """Chèn n dòng gương ĐÃ ĐÓNG (xong) thẳng vào runner.db; chi phí `usd` mỗi dòng."""
    luc = f"{ngay}T08:00:00+07:00"
    hang = [(f"{tien_to}{i:05d}", loai, f"{tien_to}{i}", "{}", "nhe", "xong", "doi_ai", luc, luc, luc, usd, luu_tru)
            for i in range(n)]
    with closing(sqlite3.connect(str(db), timeout=10)) as c:
        c.executemany("INSERT INTO viec(id, loai, khoa, tham_so, lan_chay, trang_thai, tao_boi, tao_luc, cap_nhat_luc,"
                      " bat_dau_luc, chi_phi_usd, luu_tru) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", hang)
        c.commit()


# ---------- han_muc: 9 khoá, sàn, cầu dao ----------

def test_chin_khoa_doi_ai_trong_tran():
    assert {k: HAN_MUC_TRAN[k] for k in KHOA_DOI_AI} == {
        "doi_ai_bat": 1, "doi_ai_phien_dong_thoi": 2, "doi_ai_phien_ngay": 20, "doi_ai_tin_ngay": 100,
        "doi_ai_usd_ngay": 5.0, "doi_ai_usd_phien": 1.0, "doi_ai_luot_phien": 30, "doi_ai_ranh_dong_s": 600,
        "doi_ai_het_han_tin_s": 900}
    assert SAN_DOI_AI == {"doi_ai_ranh_dong_s": 120, "doi_ai_het_han_tin_s": 60}


def test_cau_hinh_chi_ha_duoc_khoa_tran():
    hm, cb = han_muc_hieu_luc({"doi_ai_phien_ngay": 5, "doi_ai_usd_ngay": 1.5, "doi_ai_bat": 0, "doi_ai_tin_ngay": 0})
    assert (hm["doi_ai_phien_ngay"], hm["doi_ai_usd_ngay"], hm["doi_ai_bat"], hm["doi_ai_tin_ngay"]) == (5, 1.5, 0, 0)
    assert cb == []
    hm, cb = han_muc_hieu_luc({"doi_ai_phien_ngay": 999, "doi_ai_usd_ngay": 50.0, "doi_ai_bat": 2,
                               "doi_ai_phien_dong_thoi": 3, "doi_ai_luot_phien": 31, "doi_ai_tin_ngay": 101})
    for k in ("doi_ai_phien_ngay", "doi_ai_usd_ngay", "doi_ai_bat", "doi_ai_phien_dong_thoi", "doi_ai_luot_phien",
              "doi_ai_tin_ngay"):
        assert hm[k] == HAN_MUC_TRAN[k], k           # đặt cao hơn trần → bị cắt về trần
    assert len(cb) == 6 and all("vượt trần" in c for c in cb)


@pytest.mark.parametrize("khoa,dat,ky_vong", [
    ("doi_ai_ranh_dong_s", 10, 120), ("doi_ai_ranh_dong_s", 9999, 600), ("doi_ai_ranh_dong_s", 120, 120),
    ("doi_ai_ranh_dong_s", 300, 300), ("doi_ai_ranh_dong_s", 600, 600), ("doi_ai_ranh_dong_s", 0, 120),
    ("doi_ai_het_han_tin_s", 10, 60), ("doi_ai_het_han_tin_s", 99999, 900), ("doi_ai_het_han_tin_s", 60, 60),
    ("doi_ai_het_han_tin_s", 500, 500), ("doi_ai_het_han_tin_s", 900, 900),
])
def test_hai_khoa_co_san_bi_kep_vao_khoang(khoa, dat, ky_vong):
    hm, cb = han_muc_hieu_luc({khoa: dat})
    assert hm[khoa] == ky_vong and isinstance(hm[khoa], int)
    assert (cb == []) == (dat == ky_vong), cb               # ngoài khoảng → có cảnh báo cho /suc-khoe
    if cb:
        assert khoa in cb[0] and "kẹp" in cb[0]


def test_hai_khoa_co_san_gia_tri_hong_khong_thanh_gia_tri_moi():
    hm, cb = han_muc_hieu_luc({"doi_ai_ranh_dong_s": "nhanh", "doi_ai_het_han_tin_s": -5})
    assert hm["doi_ai_ranh_dong_s"] == 600 and hm["doi_ai_het_han_tin_s"] == 900 and len(cb) == 2


def test_tran_mac_dinh_khong_doi_hanh_vi_khoa_cu():
    hm, cb = han_muc_hieu_luc({})
    assert hm == HAN_MUC_TRAN and cb == []


# ---------- VuotHanMucDoiAi ----------

def test_vuot_han_muc_doi_ai_la_con_cua_vuot_han_muc():
    e = VuotHanMucDoiAi("day_tin", "đã đủ 100 tin")
    assert isinstance(e, VuotHanMuc) and isinstance(e, Exception)
    assert e.ma == "day_tin" and e.nhan == "đã đủ 100 tin" and str(e) == "đã đủ 100 tin"
    with pytest.raises(VuotHanMuc):                           # mọi `except VuotHanMuc` sẵn có vẫn bắt được
        raise e
    assert not hasattr(VuotHanMuc("x"), "ma")                 # lớp cha không có `ma` (kieu.py không sửa)


# ---------- dem_doi_ai_ngay ----------

def test_dem_doi_ai_ngay_khong_loc_luu_tru(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 3, 0.5, luu_tru=0)
    _them_guong(db, 2, 0.25, luu_tru=1, tien_to="a")         # đã lưu trữ/ẩn: KhoViec.ds loại, hàm này vẫn đếm
    assert dem_doi_ai_ngay(db, NGAY) == (5, pytest.approx(2.0))
    assert dem_doi_ai_ngay(str(db), date(2026, 11, 17)) == (5, pytest.approx(2.0))   # str hoặc date đều được


def test_dem_doi_ai_ngay_tren_500_dong(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 520, 0.01)
    so, usd = dem_doi_ai_ngay(db, NGAY)
    assert so == 520 and usd == pytest.approx(5.2)
    assert len(kho.ds(None, gioi_han=han_muc.DS_VIEC_TOI_DA)) == han_muc.DS_VIEC_TOI_DA   # đối chứng: ds bị cắt 500


def test_dem_doi_ai_ngay_chi_dem_dung_loai_va_ngay(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 2, 1.0)
    _them_guong(db, 4, 9.0, ngay=HOM_QUA, tien_to="q")      # hôm qua
    _them_guong(db, 3, 7.0, loai="radar_ban_tin", tien_to="r")   # loại khác
    assert dem_doi_ai_ngay(db, NGAY) == (2, pytest.approx(2.0))
    assert dem_doi_ai_ngay(db, HOM_QUA) == (4, pytest.approx(36.0))
    assert dem_doi_ai_ngay(db, "2026-01-01") == (0, 0.0)


def test_dem_doi_ai_ngay_tham_so_hong_va_db_thieu(tmp_path):
    for hong in ("17/11/2026", "2026-11-17T09:00", "", None, 20261117):
        with pytest.raises(ThamSoLoi):
            dem_doi_ai_ngay(tmp_path / "runner.db", hong)    # type: ignore[arg-type]
    thieu = tmp_path / "khong_co.db"
    with pytest.raises(sqlite3.OperationalError):             # mode=ro: fail-closed, không coi là 0
        dem_doi_ai_ngay(thieu, NGAY)
    assert not thieu.exists()                                 # và không tạo file


def test_dem_doi_ai_ngay_khong_ghi_runner_db(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 2, 1.0)
    # mode=ro: chạy xong thân DB không đổi (so sánh nội dung bảng, tránh dựa vào mtime của WAL)
    with closing(sqlite3.connect(str(db), timeout=10)) as c:
        truoc = c.execute("SELECT COUNT(*), SUM(chi_phi_usd) FROM viec").fetchone()
    dem_doi_ai_ngay(db, NGAY)
    with closing(sqlite3.connect(str(db), timeout=10)) as c:
        assert c.execute("SELECT COUNT(*), SUM(chi_phi_usd) FROM viec").fetchone() == truoc


# ---------- kiem_tin ----------

def test_kiem_tin_tran_va_cau_dao():
    hm, _ = han_muc_hieu_luc({})
    kiem_tin(hm, lambda: 99)                                  # dưới trần
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_tin(hm, lambda: 100)
    assert e.value.ma == "day_tin" and "100" in e.value.nhan
    hm0, _ = han_muc_hieu_luc({"doi_ai_bat": 0})
    goi: list[int] = []
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_tin(hm0, lambda: goi.append(1) or 0)
    assert e.value.ma == "doi_ai_tat" and goi == []           # cầu dao tắt: không cần đếm tin
    hm_ha, _ = han_muc_hieu_luc({"doi_ai_tin_ngay": 5})
    kiem_tin(hm_ha, lambda: 4)
    with pytest.raises(VuotHanMucDoiAi):
        kiem_tin(hm_ha, lambda: 5)


def test_kiem_tin_hm_bi_noi_van_bi_cat_ve_tran():
    with pytest.raises(VuotHanMucDoiAi):
        kiem_tin({"doi_ai_tin_ngay": 10 ** 6, "doi_ai_bat": 1}, lambda: 100)
    with pytest.raises(VuotHanMucDoiAi):
        kiem_tin({"doi_ai_bat": 0}, lambda: 0)


def test_kiem_tin_khong_kiem_phien_hay_usd():
    hm, _ = han_muc_hieu_luc({"doi_ai_phien_dong_thoi": 1, "doi_ai_usd_ngay": 0.0, "doi_ai_phien_ngay": 0})
    kiem_tin(hm, lambda: 0)                                    # chỉ kiểm bat + tin_ngay


# ---------- kiem_sinh_moi ----------

def _hm(**kw):
    return han_muc_hieu_luc(kw)[0]


def test_kiem_sinh_moi_du_dieu_kien(kho, tmp_path):
    kiem_sinh_moi(kho, _hm(), tmp_path / "runner.db", 0)
    kiem_sinh_moi(kho, _hm(), str(tmp_path / "runner.db"), 1)


def test_kiem_sinh_moi_cau_dao(kho, tmp_path):
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(doi_ai_bat=0), tmp_path / "runner.db", 0)
    assert e.value.ma == "doi_ai_tat"


def test_kiem_sinh_moi_day_phien_song(kho, tmp_path):
    db = tmp_path / "runner.db"
    kiem_sinh_moi(kho, _hm(), db, 1)
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(), db, 2)
    assert e.value.ma == "day_phien"
    with pytest.raises(VuotHanMucDoiAi):                       # hm bị nới (99) vẫn bị cắt về trần 2
        kiem_sinh_moi(kho, {**HAN_MUC_TRAN, "doi_ai_phien_dong_thoi": 99}, db, 2)


def test_kiem_sinh_moi_day_phien_ngay_dem_ca_dong_da_luu_tru(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 15, 0.0)
    _them_guong(db, 4, 0.0, luu_tru=1, tien_to="a")            # 4 dòng đã lưu trữ vẫn tính
    _them_guong(db, 30, 0.0, ngay=HOM_QUA, tien_to="q")        # hôm qua không tính
    kiem_sinh_moi(kho, _hm(), db, 0)                           # 19 < 20
    _them_guong(db, 1, 0.0, tien_to="z")
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(), db, 0)                       # 20 ≥ 20
    assert e.value.ma == "day_phien_ngay"


def test_kiem_sinh_moi_day_usd_ngay(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 3, 1.5)                                     # 4,5 < 5,0 (số nhị phân đúng: tổng không lệch)
    kiem_sinh_moi(kho, _hm(), db, 0)
    _them_guong(db, 1, 0.5, tien_to="z")                        # 5,0 ≥ 5,0
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(), db, 0)
    assert e.value.ma == "day_usd"


def test_kiem_sinh_moi_vuot_claude_usd_ngay(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 1, 3.0, loai="radar_ban_tin", tien_to="r")  # chi phí Claude của loại khác hôm nay
    kiem_sinh_moi(kho, _hm(claude_usd_ngay=4), db, 0)
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(claude_usd_ngay=3), db, 0)
    assert e.value.ma == "vuot_claude"
    assert isinstance(e.value, VuotHanMuc)


def test_kiem_sinh_moi_thu_tu_kiem(kho, tmp_path):
    db = tmp_path / "runner.db"
    _them_guong(db, 25, 1.0)                                    # vượt cả phien_ngay lẫn usd_ngay
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(claude_usd_ngay=1), db, 5)
    assert e.value.ma == "day_phien"                            # phiên sống trước
    with pytest.raises(VuotHanMucDoiAi) as e:
        kiem_sinh_moi(kho, _hm(claude_usd_ngay=1), db, 0)
    assert e.value.ma == "day_phien_ngay"                       # rồi số gương, rồi USD, rồi Claude


# ---------- loại doi_ai_chat ----------

CC = "0123456789abcdef"


def test_doi_ai_chat_khai_bao_dung_spec():
    l = dm.DANH_MUC["doi_ai_chat"]
    assert (l.ma, l.dot, l.lan_chay, l.ton_tien, l.agent, l.tu_chay_lai) == ("doi_ai_chat", 3, "nhe", False, None, False)
    assert l.tai_nguyen == frozenset() and l.bo_cong_cu == () and l.tran_usd_moi_luot == 0 and l.cong_cu_cam == ()
    assert l.het_gio_s == 14400 and l.tran_luot is None
    assert [t["ten"] for t in l.tham_so] == ["agent", "cuoc_chat"]
    assert l.tinh_khoa({"agent": "aff-radar", "cuoc_chat": CC}) == "aff-radar"
    assert l.trang_thai_dau({}) == ("cho", "chay")
    assert l.dieu_kien_truoc({}, SimpleNamespace()) is None     # type: ignore[arg-type]
    assert l.kiem_dau_ra({}, {}, SimpleNamespace()) == "khong_ro"   # type: ignore[arg-type]


def test_doi_ai_chat_chi_he_thong_khong_chay_lai():
    assert "doi_ai_chat" in dm.LOAI_CHI_HE_THONG and "doi_ai_chat" in dm.LOAI_KHONG_CHAY_LAI
    assert dm.LOAI_CHI_HE_THONG[-1] == "doi_ai_chat"
    assert "doi_ai_chat" not in dm.LOAI_PHIEN_SONG


def test_doi_ai_chat_lay_loai_theo_dot():
    assert dm.lay_loai("doi_ai_chat", 3).ma == "doi_ai_chat"
    assert dm.lay_loai("doi_ai_chat", 5).ma == "doi_ai_chat"
    with pytest.raises(ThamSoLoi):                              # hạ dot_bat dưới 3 thì tắt luôn chat
        dm.lay_loai("doi_ai_chat", 2)


def test_doi_ai_chat_kiem_tham_so_hop_le():
    K = dm.DANH_MUC["doi_ai_chat"].kiem_tham_so
    ts = {"agent": "aff-radar", "cuoc_chat": CC}
    r = K(ts, SimpleNamespace())                                # type: ignore[arg-type]
    assert r == ts and r is not ts
    assert K({"agent": "a", "cuoc_chat": "f" * 16}, SimpleNamespace()) == {"agent": "a", "cuoc_chat": "f" * 16}  # type: ignore[arg-type]
    assert K({"agent": "x" * 40, "cuoc_chat": CC}, SimpleNamespace())["agent"] == "x" * 40   # type: ignore[arg-type]


@pytest.mark.parametrize("ts", [
    ["uid"], "aff-radar", None, 5,                                       # không phải dict
    {}, {"agent": "aff-radar"}, {"cuoc_chat": CC},                       # thiếu khoá
    {"agent": "aff-radar", "cuoc_chat": CC, "x": 1},                     # khoá lạ
    {"agent": "", "cuoc_chat": CC}, {"agent": "A", "cuoc_chat": CC}, {"agent": "a b", "cuoc_chat": CC},
    {"agent": "x" * 41, "cuoc_chat": CC}, {"agent": "a/b", "cuoc_chat": CC}, {"agent": "aff\n", "cuoc_chat": CC},
    {"agent": 5, "cuoc_chat": CC}, {"agent": None, "cuoc_chat": CC}, {"agent": ["a"], "cuoc_chat": CC},
    {"agent": "aff-radar", "cuoc_chat": CC[:15]}, {"agent": "aff-radar", "cuoc_chat": CC + "0"},
    {"agent": "aff-radar", "cuoc_chat": CC.upper()}, {"agent": "aff-radar", "cuoc_chat": "g" * 16},
    {"agent": "aff-radar", "cuoc_chat": CC + "\n"}, {"agent": "aff-radar", "cuoc_chat": 1234567890123456},
    {"agent": "aff-radar", "cuoc_chat": None},
])
def test_doi_ai_chat_kiem_tham_so_tu_choi(ts):
    with pytest.raises(ThamSoLoi):
        dm.DANH_MUC["doi_ai_chat"].kiem_tham_so(ts, SimpleNamespace())   # type: ignore[arg-type]


def test_doi_ai_chat_khong_lap_duoc_buoc():
    with pytest.raises(ThamSoLoi):
        dm.DANH_MUC["doi_ai_chat"].lap_buoc({"agent": "aff-radar", "cuoc_chat": CC}, {}, SimpleNamespace())  # type: ignore[arg-type]


def test_kiem_han_muc_chung_chap_nhan_loai_doi_ai_chat(kho):
    """Loại mới đi qua kiem_han_muc (luc tao) như loại hệ thống khác: không ton_tien, không agent."""
    han_muc.kiem_han_muc(kho, "doi_ai_chat", {"agent": "aff-radar", "cuoc_chat": CC}, _hm(), "tao", "doi_ai")


# ---------- mẫu cấm CAM_DOI_AI ----------

REPO = "E:/phantichcanhquay/kho-san-pham"
NHA = "C:/Users/Mi"
RUNNER = "E:/kho-runner"
DU_LIEU = "E:/kho-runner/data"
TEN_THEO_TEN = (".runner_key", "runner.db*", "doi_ai.db*", ".video_key", ".dev.vars", ".env*", "cau_hinh.json",
                ".douyin_profile*")


def _cam(**kw):
    return dm.CAM_DOI_AI(REPO, NHA, RUNNER, kw.get("du_lieu", DU_LIEU))


def test_cam_moi_mau_la_read_neo_tuyet_doi():
    cam = _cam()
    assert len(cam) > 30 and len(set(cam)) == len(cam)           # không trùng
    for m in cam:
        assert CHIA_KHOA.match(m), m                              # (1) Read(<ổ>:/…)
        assert m.endswith(")") and "//" not in m, m               # không `//` (dạng sai đã đo vô hiệu)
        assert not m.startswith(("Grep(", "Glob(")) and not m[5:].startswith("**"), m   # không mẫu `**/` trần


def test_cam_co_du_file_don_va_home():
    cam = set(_cam())
    for m in (f"Read({REPO}/tools/.video_key)", f"Read({REPO}/cf/.dev.vars)",
              f"Read({REPO}/tools/runner/**/cau_hinh.json)",
              f"Read({NHA}/.claude/**)", f"Read({NHA}/.engram/**)", f"Read({NHA}/.ssh/**)", f"Read({NHA}/.codex/**)",
              "Read(E:/phantichcanhquay/**/.douyin_profile*)", "Read(E:/timsanpham/.douyin_profile/**)",
              "Read(E:/tool/tiktok_poster_v2/**)", "Read(E:/phantichcanhquay/*radar-uid*/**)",
              f"Read({RUNNER}/doi_ai.db*)", f"Read({RUNNER}/doi_ai/**)"):
        assert m in cam, m
    assert not any("~" in m for m in cam)                         # ~ đã giải thành đường dẫn tuyệt đối
    # `.video_key`/`.dev.vars` đơn neo ở repo_kho, KHÔNG neo vào thư mục runner
    assert f"Read({RUNNER}/tools/.video_key)" not in cam and f"Read({RUNNER}/cf/.dev.vars)" not in cam


def test_cam_moi_goc_x_moi_ten_dung_mot_mau():
    cam = list(_cam())
    goc = dm.goc_cam(REPO, RUNNER, DU_LIEU)
    assert set(goc) == {REPO, RUNNER, DU_LIEU, "E:/phantichcanhquay", "E:/timsanpham"} and len(goc) == 5
    for g in goc:
        for ten in TEN_THEO_TEN:
            assert cam.count(f"Read({g}/**/{ten})") == 1, (g, ten)
    # ca đầu vào trùng/phủ nhau (thư mục dữ liệu = thư mục runner mặc định) vẫn đúng một mẫu, không trùng
    cam2 = list(dm.CAM_DOI_AI(REPO, NHA, RUNNER))
    assert len(dm.goc_cam(REPO, RUNNER)) == 4
    for g in dm.goc_cam(REPO, RUNNER):
        for ten in TEN_THEO_TEN:
            assert cam2.count(f"Read({g}/**/{ten})") == 1, (g, ten)
    assert len(set(cam2)) == len(cam2)


def test_cam_lop_phu_theo_goc():
    cam = set(_cam())
    for g in dm.goc_cam(REPO, RUNNER, DU_LIEU):
        for phan in (".wrangler/**", ".git/**", ".culiapp/**", "*.log", "_sao-luu-*", "node_modules/**"):
            assert f"Read({g}/**/{phan})" in cam, (g, phan)


def test_cam_mac_dinh_lay_thu_muc_runner_thuc_te(tmp_path):
    cam = dm.CAM_DOI_AI(REPO, NHA)                                # KHO_RUNNER_DIR = tmp_path (fixture)
    runner = dm.thu_muc_runner_posix()
    assert f"Read({runner}/doi_ai.db*)" in cam and f"Read({runner}/doi_ai/**)" in cam
    assert f"Read({runner}/**/.runner_key)" in cam


def test_cam_doc_ca_duong_dan_kieu_windows():
    a = dm.CAM_DOI_AI(r"E:\phantichcanhquay\kho-san-pham", r"C:\Users\Mi", r"E:\kho-runner", r"E:\kho-runner\data")
    assert a == _cam() and all("\\" not in m for m in a)
    b = dm.CAM_DOI_AI(Path(REPO + "/"), NHA + "/", RUNNER + "/", DU_LIEU)   # dấu / cuối không sinh `//`
    assert b == _cam()


@pytest.mark.parametrize("repo,home,runner", [
    ("/home/x/kho", NHA, RUNNER), (REPO, "/home/x", RUNNER), (REPO, NHA, "/var/runner"),
    ("//srv/share/kho", NHA, RUNNER), (REPO, NHA, "//srv/share/runner"), ("kho", NHA, RUNNER),
    ("E:kho", NHA, RUNNER), ("", NHA, RUNNER),
])
def test_cam_duong_dan_khong_o_dia_thi_tham_so_loi(repo, home, runner):
    with pytest.raises(ThamSoLoi):
        dm.CAM_DOI_AI(repo, home, runner)


# ---------- allowlist TUYEN_DOI_AI_CHO_PHEP ----------

def _mt(repo: str) -> SimpleNamespace:
    return SimpleNamespace(repo_kho=Path(repo))


def test_tuyen_cho_phep_aff_va_culiapp():
    aff = dm.TUYEN_DOI_AI_CHO_PHEP("aff", _mt(REPO))
    assert aff == tuple(f"{cc}({REPO}/{p})" for p in ("data/**", "docs/**", "README*")
                        for cc in ("Read", "Glob", "Grep"))
    cu = dm.TUYEN_DOI_AI_CHO_PHEP("culiapp", _mt(REPO))
    ky_vong = ("cf/src/**", "cf/test/**", "web/**", "docs/**", "tools/*.py", "tools/runner/*.py")
    assert cu == tuple(f"{cc}({REPO}/{p})" for p in ky_vong for cc in ("Read", "Glob", "Grep"))


@pytest.mark.parametrize("nhom", ["aff", "culiapp"])
def test_tuyen_cho_phep_khong_rong_khong_tran(nhom):
    for m in dm.TUYEN_DOI_AI_CHO_PHEP(nhom, _mt(REPO)):
        assert re.match(r"^(Read|Glob|Grep)\([A-Za-z]:/", m) and "//" not in m, m
        trong = m.split("(", 1)[1][:-1]
        assert trong not in (f"{REPO}/**", f"{REPO}/*", "E:/**", "E:/phantichcanhquay/**"), m   # (a) không allowlist rộng
        assert not trong.startswith("**"), m
        assert trong != f"{REPO}/tools/**" and not trong.endswith("/cf/**"), m             # tools/**, cf/** bị loại


def test_tuyen_cho_phep_nhom_la_hoac_duong_dan_khong_o():
    for nhom in ("", "AFF", "all", None, 5):
        with pytest.raises(ThamSoLoi):
            dm.TUYEN_DOI_AI_CHO_PHEP(nhom, _mt(REPO))              # type: ignore[arg-type]
    with pytest.raises(ThamSoLoi):
        dm.TUYEN_DOI_AI_CHO_PHEP("aff", _mt("/home/x/kho"))


def test_hang_so_moi_khong_con_danh_sach_hai_sao_tran():
    """(5) Không hằng nào do DA-B3 thêm còn mẫu `**/…` trần hay `Grep(`/`Glob(` làm lớp cấm."""
    for ten in ("_TEN_FILE_CAM_THEO_GOC", "_GOC_CAM_NGOAI_REPO", "_PHAN_CAM_THEO_GOC", "TEN_BI_MAT_KHONG_AN"):
        for x in getattr(dm, ten):
            assert not x.startswith("**/") and not x.startswith(("Grep(", "Glob(")), (ten, x)
    for p in sum(dm._DUONG_CHO_PHEP_DOI_AI.values(), ()):
        assert not p.startswith("**/"), p
    assert isinstance(dm.TEN_BI_MAT_KHONG_AN, tuple) and dm.TEN_BI_MAT_KHONG_AN


# ---------- kiểm tĩnh P-3 (§7.3): file khớp allowlist không mang tên bí mật không ẩn ----------

def _ten_bi_mat(ten: str) -> str | None:
    return dm.ten_bi_mat(ten)


_file_khop = dm._liet_ke_file_khop          # chỉ liệt kê TÊN (os.walk), không mở file


def _vi_pham_allow(mau_allow) -> tuple[list[tuple[str, str]], int, int]:
    """(vi phạm [(file, mẫu tên bí mật)], số file đã xét, số mẫu có gốc trên đĩa)."""
    vp: list[tuple[str, str]] = []
    so_file = so_mau = 0
    for m in mau_allow:
        if not m.startswith("Read("):                              # Glob/Grep cùng đường dẫn, chỉ cần xét một lần
            continue
        ds = _file_khop(m[len("Read("):-1])
        if ds is None:
            continue
        so_mau += 1
        so_file += len(ds)
        vp += [(f, t) for f in ds if (t := _ten_bi_mat(os.path.basename(f)))]
    return vp, so_file, so_mau


def _cay_tam(tmp_path: Path, tep: tuple[str, ...]) -> Path:
    repo = tmp_path / "kho"
    for r in tep:
        f = repo / r
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")                                         # nội dung giả, không phải bí mật thật
    return repo


def _goc_quet_p3() -> list[Path]:
    """Gốc cần quét: worktree đang chạy test, và THÊM repo thật `KHO_REPO_THAT` nếu có đặt và tồn tại (spec §7.3
    "Kiểm tĩnh bắt buộc" (ii): chạy tay của trưởng phòng đặt `KHO_REPO_THAT=E:/phantichcanhquay/kho-san-pham`)."""
    goc = [Path(__file__).resolve().parent.parent]
    that = os.environ.get("KHO_REPO_THAT", "").strip()
    if that and Path(that).is_dir():
        r = Path(that).resolve()
        if r not in goc:
            goc.append(r)
    return goc


@pytest.mark.parametrize("nhom", ["aff", "culiapp"])
@pytest.mark.parametrize("goc", _goc_quet_p3(), ids=lambda g: g.as_posix())
def test_p3_cay_that_khong_co_ten_bi_mat(nhom, goc):
    """(4) ĐỌC CÂY THẬT (chỉ TÊN): mọi file khớp một mẫu allow của nhóm đều không mang tên bí mật (`kiem_tinh_p3`).
    Thiếu thư mục gốc của một mẫu `Read(` = FAIL (không skip, không im lặng); skip chỉ khi không phải Windows."""
    if not re.match(r"^[A-Za-z]:", goc.as_posix()):
        pytest.skip("repo không nằm trên ổ đĩa kiểu Windows: mẫu quyền Đội AI chỉ áp dụng trên Windows")
    mau = [m for m in dm.TUYEN_DOI_AI_CHO_PHEP(nhom, _mt(goc.as_posix())) if m.startswith("Read(")]
    assert mau, nhom
    for m in mau:                                                   # mỗi mẫu: gốc tồn tại và khớp >= 1 file
        ds = _file_khop(m[len("Read("):-1])
        assert ds is not None, f"thiếu thư mục gốc của mẫu {m} (repo {goc})"
        assert ds, f"mẫu {m} không khớp file nào (repo {goc})"
    vp = dm.kiem_tinh_p3(goc, nhom)                                 # mặc định: gốc thiếu cũng thành mục THIEU_GOC
    assert vp == [], f"vi phạm P-3 trong allowlist {nhom} (repo {goc}): {vp[:10]}"


def test_p3_goc_thieu_bi_bao_khong_im_lang(tmp_path):
    repo = _cay_tam(tmp_path, ("tools/a.py", "tools/runner/b.py"))   # thiếu cf/, web/, docs/
    vp = dm.kiem_tinh_p3(repo, "culiapp")
    thieu = [v for v in vp if v.startswith("THIEU_GOC:")]
    assert len(thieu) >= 3 and any(v.endswith("/web") for v in thieu), vp
    assert dm.kiem_tinh_p3(repo, "culiapp", chap_nhan_thieu_goc=True) == []      # phân biệt "gốc thiếu" với "sạch"


def test_p3_goc_thieu_van_bao_vi_pham_that(tmp_path):
    repo = _cay_tam(tmp_path, ("tools/a.py", "web/cookies.json"))
    vp = dm.kiem_tinh_p3(repo, "culiapp", chap_nhan_thieu_goc=True)
    assert [Path(v).name for v in vp] == ["cookies.json"]


def test_p3_thu_muc_ten_co_dinh_bi_bao_khong_mo_noi_dung(tmp_path):
    repo = _cay_tam(tmp_path, ("data/ok.json", "data/.douyin_profile_a/Default/Preferences",
                               "docs/sub/.douyin_profile/x.txt", "README.md"))
    vp = dm.kiem_tinh_p3(repo, "aff", chap_nhan_thieu_goc=True)
    assert sorted(Path(v).name for v in vp) == [".douyin_profile", ".douyin_profile_a"]
    assert all(not v.endswith(("Preferences", "x.txt")) for v in vp)               # báo thư mục, không đi xuống


def test_p3_thu_muc_ten_co_dinh_ngoai_duong_allowlist_khong_bao(tmp_path):
    """`tools/.douyin_profile/` không nằm trên đường của `tools/*.py` / `tools/runner/*.py` -> không phải vi phạm."""
    repo = _cay_tam(tmp_path, ("tools/a.py", "tools/runner/b.py", "tools/.douyin_profile/x.txt"))
    assert dm.kiem_tinh_p3(repo, "culiapp", chap_nhan_thieu_goc=True) == []


def test_p3_ma_nguon_py_duoc_mien_nhung_du_lieu_thi_khong(tmp_path):
    repo = _cay_tam(tmp_path, ("tools/check_cookies_working.py", "tools/runner/dong_bo_cookie.py",
                               "tools/check_locked_cookies.py", "tools/runner/token_helper.py"))
    assert dm.kiem_tinh_p3(repo, "culiapp", chap_nhan_thieu_goc=True) == []              # `.py` miễn mẫu tên chung chung
    repo2 = _cay_tam(tmp_path / "b", ("tools/check_cookies_working.py", "web/cookies.json", "docs/cookie.sqlite",
                                      "cf/src/runner.db", "web/x.pem", "tools/runner/a.py"))
    vp = dm.kiem_tinh_p3(repo2, "culiapp", chap_nhan_thieu_goc=True)
    assert sorted(Path(f).name for f in vp) == ["cookie.sqlite", "cookies.json", "runner.db", "x.pem"]
    assert all(f.startswith(repo2.as_posix()) for f in vp)


def test_p3_mien_py_khong_mien_ten_co_dinh_va_duoi_du_lieu():
    for ten in (".video_key", ".dev.vars", ".runner_key", ".env", ".env.local", "cau_hinh.json", "runner.db",
                "doi_ai.db", "doi_ai.db-wal", "a.sqlite", "a.json.log", "a.pem", "tunnel.yml", "cookie.bak",
                "token.pkl", "password.txt", "secret.yml"):
        assert _ten_bi_mat(ten), ten
    assert dm.MIEN_DUOI_MA_NGUON == (".py",)
    for ten in ("check_cookies_working.py", "Dong_Bo_Cookie.PY", "password_utils.py"):
        assert _ten_bi_mat(ten) is None, ten


def test_p3_ca_am_cay_tam_co_file_bi_mat_phai_bao_vi_pham(tmp_path):
    repo = _cay_tam(tmp_path, ("data/ok.json", "data/runner.db", "data/x.sqlite", "data/sub/cookie.json",
                               "docs/ghi_chu.md", "docs/doi_ai.db-wal", "README.md"))
    vp, so_file, _ = _vi_pham_allow(dm.TUYEN_DOI_AI_CHO_PHEP("aff", _mt(repo.as_posix())))
    assert so_file == 7
    ten = sorted(os.path.basename(f) for f, _ in vp)
    assert ten == ["cookie.json", "doi_ai.db-wal", "runner.db", "x.sqlite"]


def test_p3_tay_sach_khong_bao_gia(tmp_path):
    repo = _cay_tam(tmp_path, ("data/a.json", "docs/b.md", "README.md", "web/app.js", "cf/src/w.js", "cf/test/t.mjs",
                               "tools/a.py", "tools/runner/b.py"))
    for nhom in ("aff", "culiapp"):
        vp, so_file, so_mau = _vi_pham_allow(dm.TUYEN_DOI_AI_CHO_PHEP(nhom, _mt(repo.as_posix())))
        assert vp == [] and so_file > 0 and so_mau > 0, nhom


def test_p3_culiapp_hep_tools_loai_duoc_file_khong_phai_ma_nguon(tmp_path):
    repo = _cay_tam(tmp_path, ("tools/a.py", "tools/runner/b.py", "tools/video_server.log", "tools/tunnel.yml",
                               "tools/tunnel.yml.bak-1", "tools/.mypy_cache/3.12/cache.x.db", "tools/runner/k.pem",
                               "tools/runner/vector_ky.json", "tools/runner/sub/c.py", "web/a.js", "cf/src/w.js",
                               "cf/test/t.mjs", "docs/d.md"))
    mau = dm.TUYEN_DOI_AI_CHO_PHEP("culiapp", _mt(repo.as_posix()))
    vp, _, _ = _vi_pham_allow(mau)
    assert vp == []                                               # tools/*.py và tools/runner/*.py chỉ lấy mã nguồn một cấp
    khop = {Path(f).name for m in mau if m.startswith("Read(") for f in (_file_khop(m[5:-1]) or [])}
    assert {"a.py", "b.py"} <= khop and not khop & {"video_server.log", "tunnel.yml", "cache.x.db", "k.pem", "c.py"}


def test_p3_mau_tools_hai_sao_bi_tu_choi(tmp_path):
    """Mẫu `tools/**` (lọt `tools/video_server.log`, `tunnel.yml`, `.mypy_cache/**/cache.*.db`) PHẢI bị kiểm tĩnh bắt."""
    repo = _cay_tam(tmp_path, ("tools/a.py", "tools/video_server.log", "tools/tunnel.yml",
                               "tools/.mypy_cache/3.12/cache.x.db"))
    vp, _, _ = _vi_pham_allow([f"Read({repo.as_posix()}/tools/**)"])
    assert sorted(os.path.basename(f) for f, _ in vp) == ["cache.x.db", "tunnel.yml", "video_server.log"]
    assert _ten_bi_mat("a.py") is None


def test_ten_bi_mat_khop_dung():
    for ten in ("runner.db", "doi_ai.db-wal", "x.sqlite", "x.sqlite3", "Cookie.json", "cookie.json", "token.json",
                "my_session.json", "storage_state.json", "credentials.json", "secret.txt", "a.pem", "id.key",
                "video_server.log", "tunnel.yml", "tunnel.yml.bak-20261101", "cau_hinh.json", "cau_hinh_x.json",
                ".env", ".env.local", "prod.env"):
        assert _ten_bi_mat(ten), ten
    for ten in ("a.py", "index.json", "index.json.bak_uid", "README.md", "captions.txt", "info.json", "p1.jpg",
                "khung.js", "doi-ai.md", "dong_bo_cookie.py"):
        assert _ten_bi_mat(ten) is None, ten
