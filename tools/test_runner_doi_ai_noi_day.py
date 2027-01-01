"""Test nối dây DA-B4 (docs/doi-ai.md §4.4, §5.1, §14 DA-B4 (c1)-(c6)): `chay_runner.main` dựng/không dựng Đội AI.

Chạy: python -B -m pytest tools/test_runner_doi_ai_noi_day.py -q -p no:cacheprovider
Mức kiểm chứng: fixture. `chay_runner.main()` chạy TRONG tiến trình test, mọi thư mục ở tmp_path (KHO_RUNNER_DIR tạm);
`BoChay.khoi_dong/bat_lan`, `api.tao_handler`, `ThreadingHTTPServer` và (khi cần) `QuanLyChat` được thay bằng bản giả ghi
thứ tự gọi. Không mở cổng, không gọi `claude`, không đụng E:\\kho-runner. Helper `_main_trong_tien_trinh` tự chép từ
test_runner_chay.py (không import chéo giữa hai file test).
"""
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).parent
sys.path.insert(0, str(TOOLS))
from runner import thuc_thi as tt  # noqa: E402
from runner import vong_lap as vl  # noqa: E402


class _MayChuGia:
    """Thay `ThreadingHTTPServer`: ghi `serve_forever` vào danh sách sự kiện rồi dừng bằng KeyboardInterrupt."""
    su_kien: list = []

    def __init__(self, dia_chi, handler):
        self.dia_chi, self.handler = dia_chi, handler
        self.daemon_threads = False

    def serve_forever(self, poll_interval=0.5):
        _MayChuGia.su_kien.append("serve_forever")
        raise KeyboardInterrupt

    def server_close(self):
        pass


class _QuanLyGia:
    """Thay `QuanLyChat`: ghi tham số dựng và các lần gọi `khoi_phuc`/`dung_het`."""
    lan_dung: list = []
    khoi_phuc_ne = None
    dung_ne = None

    def __init__(self, *a, **kw):
        if _QuanLyGia.dung_ne is not None:
            raise _QuanLyGia.dung_ne
        self.a, self.kw = a, kw
        self.khoi_phuc_goi: list = []
        self.da_dung_het = 0
        _QuanLyGia.lan_dung.append(self)

    def khoi_phuc(self, con_song_pid=()):
        _MayChuGia.su_kien.append("khoi_phuc")
        self.khoi_phuc_goi.append(con_song_pid)
        if _QuanLyGia.khoi_phuc_ne is not None:
            raise _QuanLyGia.khoi_phuc_ne

    def dung_het(self):
        self.da_dung_het += 1

    def dat_khoa_ghi(self, khoa):
        pass


def _main_trong_tien_trinh(tmp_path, monkeypatch, con_song=None, quan_ly_gia=True):
    """Chuẩn bị `chay_runner.main()` trong tiến trình test. Trả (chay_runner, du_lieu, bat): bat["api_kw"],
    bat["canh_bao"] (list truyền cho tao_handler), bat["su_kien"] (thứ tự gọi)."""
    import http.server

    import chay_runner
    from runner import api
    from runner import doi_ai_chat as dc
    from runner import doi_ai_kho as dk
    du_lieu = tmp_path / "du_lieu"
    monkeypatch.setenv("KHO_RUNNER_DIR", str(du_lieu))
    for k in ("KHO_REPO", "KHO_THU_MUC_RADAR", "KHO_THU_MUC_SP", "KHO_THU_MUC_SCRIPTS", "KHO_THU_MUC_POSTER",
              "KHO_THU_MUC_VIEW", "KHO_SCRIPT_QUET_KENH"):
        monkeypatch.setenv(k, str(tmp_path / k.lower()))
    monkeypatch.delenv("KHO_DOI_AI", raising=False)
    monkeypatch.setattr(tt, "tu_gan_job_object", lambda: True)
    monkeypatch.setattr(chay_runner, "_cai_log", lambda thu_muc: None)
    monkeypatch.setattr(chay_runner, "_khoa_cong_khai", lambda: (object(), tmp_path / "gia.pem"))
    su_kien: list = []
    _MayChuGia.su_kien = su_kien
    _QuanLyGia.lan_dung, _QuanLyGia.khoi_phuc_ne, _QuanLyGia.dung_ne = [], None, None
    cs = [] if con_song is None else con_song
    monkeypatch.setattr(vl.BoChay, "khoi_dong", lambda self: su_kien.append("khoi_dong") or {"con_song": cs})
    monkeypatch.setattr(vl.BoChay, "bat_lan", lambda self: su_kien.append("bat_lan"))
    bat: dict = {"su_kien": su_kien, "kho_doi_ai_dung": []}
    goc_kho = dk.KhoDoiAi.__init__

    def kho_init(self, duong_dan):
        bat["kho_doi_ai_dung"].append(str(duong_dan))
        goc_kho(self, duong_dan)
    monkeypatch.setattr(dk.KhoDoiAi, "__init__", kho_init)
    if quan_ly_gia:
        monkeypatch.setattr(dc, "QuanLyChat", _QuanLyGia)

    def tao_handler(kho, mt, khoa, kcc, hm, canh_bao, *a, **kw):
        bat["api_kw"], bat["canh_bao"] = kw, canh_bao
        su_kien.append("tao_handler")
        return type("H", (), {})
    monkeypatch.setattr(api, "tao_handler", tao_handler)
    monkeypatch.setattr(http.server, "ThreadingHTTPServer", _MayChuGia)
    return chay_runner, du_lieu, bat


def _nha_khoa(du_lieu):
    k = tt.gianh_don_instance(du_lieu, vl.ten_mutex(du_lieu))
    assert k is not None, "runner không nhả khoá đơn instance"
    k.nha()


# ---------------------------------------------------------------- (c1) --khong-http
def test_c1_khong_http_khong_dung_doi_ai_va_khong_goi_khoi_phuc(tmp_path, monkeypatch):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch, con_song=[111])
    monkeypatch.setenv("KHO_DOI_AI", "1")
    monkeypatch.setattr(vl.BoChay, "bat_lan", lambda self: (_ for _ in ()).throw(KeyboardInterrupt))
    assert chay_runner.main(["--khong-http"]) == 0
    assert _QuanLyGia.lan_dung == [] and bat["kho_doi_ai_dung"] == [] and "khoi_phuc" not in bat["su_kien"]
    assert "api_kw" not in bat and not (du_lieu / "doi_ai.db").exists()
    _nha_khoa(du_lieu)


# ---------------------------------------------------------------- (c2) thứ tự gọi + con_song_pid
def test_c2_khoi_phuc_sau_khoi_dong_truoc_serve_forever_mot_lan_voi_pid_int(tmp_path, monkeypatch):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch, con_song=[4321, 8765])
    monkeypatch.setenv("KHO_DOI_AI", "1")
    assert chay_runner.main(["--cong", "1"]) == 0
    sk = bat["su_kien"]
    assert sk.index("khoi_dong") < sk.index("khoi_phuc") < sk.index("serve_forever"), sk
    assert sk.count("khoi_phuc") == 1
    ql = _QuanLyGia.lan_dung[0]
    assert ql.khoi_phuc_goi == [[4321, 8765]]
    assert all(isinstance(p, int) for p in ql.khoi_phuc_goi[0])
    di = bat["api_kw"]["doi_ai"]
    assert di is not None and di.quan_ly is ql and di.duong_runner_db == str(du_lieu / "runner.db")
    assert bat["kho_doi_ai_dung"] == [str(du_lieu / "doi_ai.db")]
    assert ql.da_dung_het == 1                                            # tắt runner → dung_het (dọn)
    _nha_khoa(du_lieu)


def test_c2b_dung_that_khoi_phuc_that_tren_db_rong(tmp_path, monkeypatch):
    """Không mock QuanLyChat: dựng thật, `khoi_phuc` thật chạy trên DB rỗng, doi_ai.db được tạo trong thư mục tạm."""
    from runner.doi_ai_api import DoiAi
    from runner.doi_ai_chat import QuanLyChat
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch, con_song=[7], quan_ly_gia=False)
    monkeypatch.setenv("KHO_DOI_AI", "1")
    assert chay_runner.main(["--cong", "1"]) == 0
    di = bat["api_kw"]["doi_ai"]
    assert isinstance(di, DoiAi) and isinstance(di.quan_ly, QuanLyChat)
    assert (du_lieu / "doi_ai.db").is_file()
    assert callable(di.danh_ba_fn)
    assert not any("Đội AI" in c for c in bat["canh_bao"]), bat["canh_bao"]
    _nha_khoa(du_lieu)


# ---------------------------------------------------------------- (c3) khoi_phuc ném
def test_c3_khoi_phuc_nem_runner_van_chay_co_canh_bao(tmp_path, monkeypatch, caplog):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch)
    monkeypatch.setenv("KHO_DOI_AI", "1")
    _QuanLyGia.khoi_phuc_ne = RuntimeError("DB chat hỏng")
    with caplog.at_level("ERROR", logger="kho_runner"):
        assert chay_runner.main(["--cong", "1"]) == 0
    cb = [c for c in bat["canh_bao"] if "Đội AI" in c]
    assert len(cb) == 1 and "RuntimeError" in cb[0] and "DB chat hỏng" not in cb[0], bat["canh_bao"]
    assert "serve_forever" in bat["su_kien"]                              # vẫn đi tiếp tới HTTP
    assert bat["api_kw"]["doi_ai"] is not None                            # đối tượng vẫn truyền (chưa có tiến trình nào)
    assert any("khoi_phuc" in r.getMessage() for r in caplog.records)
    _nha_khoa(du_lieu)


# ---------------------------------------------------------------- (c4) dựng ném
def test_c4_dung_quan_ly_chat_nem_thi_doi_ai_none_runner_van_chay(tmp_path, monkeypatch, caplog):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch)
    monkeypatch.setenv("KHO_DOI_AI", "1")
    _QuanLyGia.dung_ne = OSError("không tạo được thư mục")
    with caplog.at_level("ERROR", logger="kho_runner"):
        assert chay_runner.main(["--cong", "1"]) == 0
    assert bat["api_kw"]["doi_ai"] is None
    cb = [c for c in bat["canh_bao"] if "Đội AI" in c]
    assert len(cb) == 1 and "OSError" in cb[0] and "không tạo được thư mục" not in cb[0]
    assert "khoi_phuc" not in bat["su_kien"] and "serve_forever" in bat["su_kien"]
    assert any("Đội AI" in r.getMessage() for r in caplog.records)
    _nha_khoa(du_lieu)


# ---------------------------------------------------------------- (c5) cầu dao mặc định TẮT
@pytest.mark.parametrize("gia_tri", [None, "", "0", "true", "yes", "2", " 0 ", "on", " 1 ", "1 ", " 1"])
def test_c5_khong_dat_ban_1_thi_khong_dung_gi(tmp_path, monkeypatch, gia_tri):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch, con_song=[5])
    if gia_tri is not None:
        monkeypatch.setenv("KHO_DOI_AI", gia_tri)
    assert chay_runner.main(["--cong", "1"]) == 0
    assert bat["api_kw"]["doi_ai"] is None
    assert _QuanLyGia.lan_dung == [] and bat["kho_doi_ai_dung"] == [] and "khoi_phuc" not in bat["su_kien"]
    assert not (du_lieu / "doi_ai.db").exists()
    assert not any("Đội AI" in c for c in bat["canh_bao"])
    _nha_khoa(du_lieu)


def test_c5b_bat_chi_khi_dung_1_khong_strip(tmp_path, monkeypatch):
    """Spec §4.4: so khớp ĐÚNG "1" (không strip): `" 1 "` → TẮT (xem thêm tham số `" 1 "` ở test c5)."""
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch)
    monkeypatch.setenv("KHO_DOI_AI", " 1 ")
    assert chay_runner.main(["--cong", "1"]) == 0
    assert bat["api_kw"]["doi_ai"] is None and _QuanLyGia.lan_dung == []
    _nha_khoa(du_lieu)


# ---------------------------------------------------------------- (c6) canh_bao là CHÍNH list của runner
def test_c6_quan_ly_chat_nhan_dung_canh_bao_cua_runner_va_chu_ky_chuan(tmp_path, monkeypatch):
    chay_runner, du_lieu, bat = _main_trong_tien_trinh(tmp_path, monkeypatch)
    monkeypatch.setenv("KHO_DOI_AI", "1")
    assert chay_runner.main(["--cong", "1"]) == 0
    ql = _QuanLyGia.lan_dung[0]
    kho_chat, kho_viec, hm, danh_ba_fn, mt, thu_muc, duong_db, che, canh_bao = ql.a      # chữ ký chuẩn DA-A1
    assert canh_bao is bat["canh_bao"]                                    # CÙNG đối tượng với list của /suc-khoe
    assert Path(thu_muc) == du_lieu and duong_db == str(du_lieu / "runner.db")
    assert str(kho_chat._duong_dan) == str(du_lieu / "doi_ai.db")
    assert callable(danh_ba_fn) and callable(che) and ql.kw == {}
    assert kho_viec.duong_dan_db == du_lieu / "runner.db" or str(kho_viec.duong_dan_db) == str(du_lieu / "runner.db")
    _nha_khoa(du_lieu)
