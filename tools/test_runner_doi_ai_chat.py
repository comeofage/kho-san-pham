"""Test DA-A1 (docs/doi-ai.md §4.2, §4.3, §5.4, §7, §8, §17): `QuanLyChat` (tools/runner/doi_ai_chat.py).

Chạy: python -B -m pytest tools/test_runner_doi_ai_chat.py -q -p no:cacheprovider
Mức kiểm chứng: fixture. KHÔNG chạy `claude` thật: tiến trình được tiêm qua `chay_tien_trinh`
(`FakePhien` thuần Python, kịch bản chạy trong luồng `chay`), một vài test dùng `PhienSong` thật với script Python giả.
`KhoViec` (runner.db) và `KhoDoiAi` (doi_ai.db) thật nằm trong tmp_path. Các test đua luồng dùng nhiều luồng thật.
"""
import ast
import itertools
import json
import logging
import random
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from runner import doi_ai_chat as dc  # noqa: E402
from runner import phien_song as ps  # noqa: E402
from runner.danh_muc import MODEL_CLAUDE  # noqa: E402
from runner.doi_ai_kho import KhoDoiAi  # noqa: E402
from runner.han_muc import HAN_MUC_TRAN, VuotHanMucDoiAi, dem_doi_ai_ngay, ngay_vn  # noqa: E402
from runner.kho_viec import KhoViec  # noqa: E402
from runner.kieu import MUI_GIO_VN, MoiTruong, SaiTrangThai, ThamSoLoi  # noqa: E402
from runner.phien_song import KetQuaPhien  # noqa: E402

AGENT = "aff-radar"
AGENT_2 = "aff-kich-ban"
DANH_BA = [{"ma": AGENT, "nhom": "aff", "quyen": 2, "ten_hien": AGENT},
           {"ma": AGENT_2, "nhom": "aff", "quyen": 2, "ten_hien": AGENT_2}]
BOI = "nhan"
_DEM = itertools.count(1)


def bay_gio() -> datetime:
    return datetime.now(MUI_GIO_VN)


def doi(dk, tmo: float = 8.0, msg: str = "điều kiện không đạt"):
    han = time.time() + tmo
    while time.time() < han:
        v = dk()
        if v:
            return v
        time.sleep(0.01)
    raise AssertionError(f"quá {tmo}s: {msg}")


# ---------------------------------------------------------------- sự kiện stream-json giả
def sk_init(sid="11111111-1111-4111-8111-111111111111"):
    return {"type": "system", "subtype": "init", "session_id": sid, "tools": ["Read", "Glob", "Grep"]}


def sk_asst(text=None, ten=None, inp=None, mid="m1"):
    nd = []
    if text:
        nd.append({"type": "text", "text": text})
    if ten:
        nd.append({"type": "tool_use", "name": ten, "id": "t1", "input": inp or {}})
    return {"type": "assistant", "message": {"id": mid, "content": nd}}


def sk_result(tong, loi=False, subtype="success", text="xong"):
    return {"type": "result", "subtype": "error_during_execution" if loi and subtype == "success" else subtype,
            "is_error": loi, "total_cost_usd": tong, "num_turns": 1, "result": text, "session_id": "s1"}


# ---------------------------------------------------------------- tiến trình giả
class FakePhien:
    """Thay `PhienSong`: `kich_ban(fp)` chạy trong luồng `chay`; `fp.su_kien`/`fp.nhip` gọi đúng các callback."""

    def __init__(self, ch, td, che, kich_ban, cap_pid=True, pid=4242):
        self.ch, self.td, self.che = ch, td, che
        self.kich_ban, self.cap_pid, self.pid = kich_ban, cap_pid, pid
        self.pid_tao_luc = time.time()
        self.tin: list[str] = []
        self.da_dong, self.da_giet = threading.Event(), threading.Event()
        self.ly_giet: str | None = None
        self.da_ket = False
        self.khong_giet_duoc = False
        self.da_bat_dau = threading.Event()
        self._khoa = threading.Lock()
        self._da_lay = 0

    # API giống PhienSong
    def gui(self, text, ma_cau_hoi=None):
        with self._khoa:
            if self.da_dong.is_set() or self.da_giet.is_set() or self.da_ket:
                return False
            self.tin.append(text)
            return True

    def dong(self):
        self.da_dong.set()

    def giet(self, ly):
        with self._khoa:
            if self.ly_giet is None:
                self.ly_giet = str(ly)
        self.da_giet.set()

    def chay(self, khi_bat_dau, khi_su_kien, khi_nhip, huy):
        self._kb, self._ks, self._kn = khi_bat_dau, khi_su_kien, khi_nhip
        try:
            if self.cap_pid:
                khi_bat_dau(self.pid, self.pid_tao_luc)
            self.da_bat_dau.set()
            self.kich_ban(self)
        finally:
            with self._khoa:
                self.da_ket = True
        ly = f"giet:{self.ly_giet}" if self.da_giet.is_set() else ("dong_stdin" if self.da_dong.is_set() else "tu_thoat")
        return KetQuaPhien(ma_thoat=1, ly_do_dung=ly, khong_giet_duoc=self.khong_giet_duoc,
                           pid=self.pid if self.cap_pid else None, pid_tao_luc=self.pid_tao_luc if self.cap_pid else None)

    # kịch bản
    def su_kien(self, sk):
        if self.da_giet.is_set():                     # PhienSong thật: đã giết cây thì không còn đọc stdout
            return
        luc = time.time()
        d = self.td.nap(sk, luc)
        self._ks(sk, luc, d)

    def nhip(self):
        self._kn(self.td.tinh_trang(time.time() + 100, self.ch.im_lang_s), time.time())

    def ket(self) -> bool:
        return self.da_dong.is_set() or self.da_giet.is_set()

    def cho_dong(self, tmo=10.0):
        han = time.time() + tmo
        while not self.ket() and time.time() < han:
            self.nhip()
            time.sleep(0.02)

    def tin_moi(self):
        with self._khoa:
            if self._da_lay < len(self.tin):
                self._da_lay += 1
                return self.tin[self._da_lay - 1]
        return None


def kb_cho(fp):
    fp.cho_dong()


def kb_dap(moi_luot=0.1, van_ban="trả lời", loi=False, sau=None, tool=None):
    """Mỗi tin nhận được → init (lần đầu) + assistant + result (tổng chi phí cộng dồn)."""

    def kb(fp):
        tong, dau = 0.0, True
        han = time.time() + 10
        while not fp.ket() and time.time() < han:
            t = fp.tin_moi()
            if t is None:
                fp.nhip()
                time.sleep(0.02)
                continue
            if dau:
                fp.su_kien(sk_init())
                dau = False
            if tool:
                fp.su_kien(sk_asst(ten=tool[0], inp=tool[1]))
            fp.su_kien(sk_asst(text=van_ban))
            tong += moi_luot
            fp.su_kien(sk_result(tong, loi=loi, subtype="error_max_budget_usd" if loi == "budget" else "success"))
            if sau:
                sau(fp)
        return None

    return kb


class Env:
    def __init__(self, tmp: Path, hm=None, kich_ban=None, danh_ba=None, **kw_qc):
        self.tmp = tmp
        self.kv = KhoViec(tmp / "runner.db", bay_gio)
        self.kc = KhoDoiAi(str(tmp / "doi_ai.db"))
        self.hm = {**HAN_MUC_TRAN, "doi_ai_phien_dong_thoi": 50, "doi_ai_phien_ngay": 5000, "doi_ai_tin_ngay": 5000, **(hm or {})}
        self.mt = SimpleNamespace(claude_exe=Path("C:/bin/claude.exe"), repo_kho=tmp / "repo",
                                  thu_muc_du_lieu=tmp / "data", bay_gio=bay_gio)
        self.canh_bao: list[str] = []
        self.phien: list[FakePhien] = []
        self.kich_ban = list(kich_ban or [])
        self.nhat_ky: list[tuple] = []
        self.guong: list[str] = []
        self._boc()
        self.qc = dc.QuanLyChat(self.kc, self.kv, self.hm, lambda: danh_ba or DANH_BA, self.mt, tmp / "data",
                                str(tmp / "runner.db"), lambda s: s, self.canh_bao,
                                chay_tien_trinh=self._tao_phien, **kw_qc)
        self.khoa_ghi = threading.Lock()
        self.qc.dat_khoa_ghi(self.khoa_ghi)

    def _tao_phien(self, ch, td, che):
        n = len(self.phien)
        kb = self.kich_ban[n] if n < len(self.kich_ban) else kb_cho
        fp = FakePhien(ch, td, che, kb)
        self.phien.append(fp)
        return fp

    def _boc(self):
        kc, kv, nk = self.kc, self.kv, self.nhat_ky
        g_pid, g_tt, g_chuyen, g_tao = kc.ghi_pid, kv.ghi_tien_trinh, kv.chuyen, kv.tao

        def ghi_pid(ma, pid, tl):
            nk.append(("ghi_pid", pid))
            return g_pid(ma, pid, tl)

        def ghi_tt(id, pid, tl):
            nk.append(("ghi_tien_trinh", pid))
            return g_tt(id, pid, tl)

        def chuyen(id, tu, den, boi, ghi_chu="", **kw):
            nk.append(("chuyen", den))
            return g_chuyen(id, tu, den, boi, ghi_chu, **kw)

        def tao(*a, **kw):
            g = g_tao(*a, **kw)
            self.guong.append(g["id"])
            return g

        kc.ghi_pid, kv.ghi_tien_trinh, kv.chuyen, kv.tao = ghi_pid, ghi_tt, chuyen, tao

    # tiện ích
    def chat(self, agent=AGENT):
        return self.kc.tao_cuoc_chat(agent, MODEL_CLAUDE)

    def gui(self, ma, nd="xin chào", mb=None):
        mb = mb or f"mb-{next(_DEM)}"
        return self.qc.gui_tin(ma, nd, mb, BOI)

    def tin_chu(self, ma):
        return [t for t in self.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "chu"]

    def tt_tin(self, ma):
        return [t["thong_tin"].get("trang_thai") for t in self.tin_chu(ma)]

    def cc(self, ma):
        return self.kc.doc_cuoc_chat(ma)

    def nghi(self, ma, tmo=10.0):
        """Chờ cuộc chat yên: không còn phiên, luồng đã thoát, trạng thái `rang`."""
        def xong():
            tc = self.qc._tc(ma)
            return (tc.phien is None and not (tc.luong is not None and tc.luong.is_alive())
                    and self.cc(ma)["trang_thai"] == "rang")
        doi(xong, tmo, f"cuộc chat {ma} chưa nghỉ")

    def cho_phien(self, n=0):
        return doi(lambda: len(self.phien) > n and self.phien[n].da_bat_dau.is_set() and self.phien[n], 8,
                   f"phiên {n} chưa chạy")

    def dung_het(self):
        self.qc.dung_het()


@pytest.fixture(autouse=True)
def hang_so(monkeypatch):
    monkeypatch.setattr(dc, "BACKOFF_S", 0.05)
    monkeypatch.setattr(dc, "NGUONG_SOM_S", 0.5)
    monkeypatch.setattr(dc, "IM_LANG_S", 0.0)


@pytest.fixture
def mk(tmp_path):
    ds: list[Env] = []

    def tao(**kw):
        e = Env(tmp_path, **kw)
        ds.append(e)
        return e

    yield tao
    for e in ds:
        try:
            e.dung_het()
        except Exception:
            pass


# ================================================================ gui_tin
def test_chua_gan_khoa_ghi_ném_runtimeerror(tmp_path):
    e = Env(tmp_path)
    e.qc._khoa_ghi = None
    ma = e.chat()
    with pytest.raises(RuntimeError, match="chưa gắn khoá ghi"):
        e.gui(ma)
    assert e.tin_chu(ma) == []


@pytest.mark.parametrize("nd,mb,boi", [("", "a", BOI), ("   ", "a", BOI), ("x" * 2001, "a", BOI),
                                       ("x", "", BOI), ("x", "m" * 101, BOI), ("x", "a", "la")])
def test_gui_tin_dau_vao_sai(mk, nd, mb, boi):
    e = mk()
    ma = e.chat()
    with pytest.raises(ThamSoLoi):
        e.qc.gui_tin(ma, nd, mb, boi)
    assert e.tin_chu(ma) == [] and e.phien == []


def test_cuoc_chat_khong_ton_tai(mk):
    e = mk()
    with pytest.raises(dc.KhongCoCuocChat):
        e.gui("khong-co")


def test_gui_tin_sinh_phien_va_gui_tin_dau(mk):
    e = mk()
    ma = e.chat()
    kq = e.gui(ma, "câu một")
    assert kq["dup"] is False and kq["trang_thai"] == "cho_tra_loi"
    fp = e.cho_phien()
    assert fp.tin == ["câu một"]
    assert e.tt_tin(ma) == ["da_gui"]
    assert e.cc(ma)["trang_thai"] == "dang_chay"
    assert e.qc.so_phien_song() == 1
    # argv chat: không có shell, claude.exe là tệp đầu
    assert fp.ch.argv[0].replace("\\", "/").endswith("claude.exe")
    assert fp.ch.cwd.replace("\\", "/").endswith(f"doi_ai/cwd/{ma}")


def test_thu_tu_ghi_pid_roi_ghi_tien_trinh_va_pid_none_cuoi(mk):
    e = mk(kich_ban=[kb_dap()])
    ma = e.chat()
    e.gui(ma)
    e.cho_phien()
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    e.qc.dong_cuoc_chat(ma)
    e.nghi(ma)
    nk = e.nhat_ky
    assert nk.index(("ghi_pid", 4242)) < nk.index(("ghi_tien_trinh", 4242))
    # pha 2(a): đóng gương rồi mới `ghi_pid(None, None)`
    assert nk.index(("chuyen", "xong")) < nk.index(("ghi_pid", None))
    assert e.kc.doc_pid(ma) == (None, None)
    assert e.cc(ma)["guong_id"] is None


def test_bat_dau_luc_va_chi_phi_ngay(mk):
    e = mk(kich_ban=[kb_dap(moi_luot=0.3)])
    ma = e.chat()
    e.gui(ma)
    e.cho_phien()
    g = e.kv.lay(e.guong[0])
    assert g["bat_dau_luc"] is not None and g["trang_thai"] == "dang_chay" and g["loai"] == "doi_ai_chat"
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    so, usd = dem_doi_ai_ngay(e.tmp / "runner.db", ngay_vn(bay_gio()))
    assert so == 1 and usd == pytest.approx(0.3)
    assert e.kv.chi_phi_ngay(ngay_vn(bay_gio())) == pytest.approx(0.3)


def test_tru_total_cost_usd_theo_tien_trinh(mk):
    """total_cost_usd là cộng dồn trong tiến trình: gương nhận phần CHÊNH (0.2 + 0.3 = 0.5), không cộng 0.2 + 0.5."""
    tong = iter([0.2, 0.5])

    def kb(fp):
        dau = True
        while not fp.ket():
            t = fp.tin_moi()
            if t is None:
                fp.nhip()
                time.sleep(0.02)
                continue
            if dau:
                fp.su_kien(sk_init())
                dau = False
            fp.su_kien(sk_asst(text=t))
            fp.su_kien(sk_result(next(tong)))

    e = mk(kich_ban=[kb])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.gui(ma, "hai")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi", "da_tra_loi"], 12)
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == pytest.approx(0.5)


def test_hai_tin_tuan_tu_moi_lan_mot_tin(mk):
    e = mk(kich_ban=[kb_dap()])
    ma = e.chat()
    e.gui(ma, "một")
    fp = e.cho_phien()
    e.gui(ma, "hai")
    assert fp.tin[:1] == ["một"] and e.tt_tin(ma)[1] in ("cho_tra_loi", "da_gui")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi", "da_tra_loi"], 10)
    assert fp.tin == ["một", "hai"]


def test_tin_thu_hai_cho_khi_chua_co_result(mk):
    e = mk()                                         # kb_cho: không bao giờ có result
    ma = e.chat()
    e.gui(ma, "một")
    fp = e.cho_phien()
    e.gui(ma, "hai")
    time.sleep(0.2)
    assert fp.tin == ["một"]
    assert e.tt_tin(ma) == ["da_gui", "cho_tra_loi"]


def test_dup_ma_bam_khong_them_tin(mk):
    e = mk()
    ma = e.chat()
    a = e.gui(ma, "x", "mb1")
    b = e.gui(ma, "x", "mb1")
    assert a["dup"] is False and b["dup"] is True and a["stt"] == b["stt"]
    assert len(e.tin_chu(ma)) == 1


def test_t_race_ma_bam_hai_luong(mk):
    e = mk()
    ma = e.chat()
    bar, kq, loi = threading.Barrier(8), [], []

    def chay():
        bar.wait()
        try:
            kq.append(e.gui(ma, "x", "mb-chung"))
        except Exception as ex:  # noqa: BLE001
            loi.append(ex)

    ts = [threading.Thread(target=chay) for _ in range(8)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert not any(t.is_alive() for t in ts) and not loi
    assert sorted(k["dup"] for k in kq) == [False] + [True] * 7
    assert len(e.tin_chu(ma)) == 1 and len(e.phien) == 1


def test_t_race_ma_bam_hai_instance_cung_db(tmp_path, mk):
    """Hai QuanLyChat (hai instance) cùng doi_ai.db: chỉ một tin được ghi. Cuộc chat `dang_dong` nên chỉ đi đường DB."""
    e1 = mk()
    e2 = Env(tmp_path)
    ma = e1.chat()
    e1.kc.dat_trang_thai(ma, "dang_dong")
    bar, kq, loi = threading.Barrier(2), [], []

    def chay(e):
        bar.wait()
        try:
            kq.append(e.gui(ma, "x", "mb-chung"))
        except Exception as ex:  # noqa: BLE001
            loi.append(ex)

    ts = [threading.Thread(target=chay, args=(e,)) for e in (e1, e2)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert not loi and sorted(k["dup"] for k in kq) == [False, True]
    assert len(e1.tin_chu(ma)) == 1


def test_g_tu_choi_khong_ghi_tin(mk):
    e = mk(hm={"doi_ai_tin_ngay": 1})
    ma = e.chat()
    e.gui(ma, "một")
    with pytest.raises(VuotHanMucDoiAi) as ex:
        e.gui(ma, "hai")
    assert ex.value.ma == "day_tin" and len(e.tin_chu(ma)) == 1


def test_a_tran_phien_ngan_spawn_khong_ghi_tin(mk):
    e = mk(hm={"doi_ai_phien_dong_thoi": 1})
    m1, m2 = e.chat(AGENT), e.chat(AGENT_2)
    e.gui(m1)
    e.cho_phien()
    with pytest.raises(VuotHanMucDoiAi) as ex:
        e.gui(m2)
    assert ex.value.ma == "day_phien" and e.tin_chu(m2) == [] and len(e.phien) == 1


def test_tin_chu_ghi_truoc_khi_gui(mk):
    """Khi `PhienSong.gui` được gọi, tin đã nằm ở trạng thái `da_gui` trong DB."""
    e = mk()
    ma = e.chat()
    thay = []
    orig = FakePhien.gui

    def gui(self, text, ma_cau_hoi=None):
        thay.append(e.tt_tin(ma))
        return orig(self, text, ma_cau_hoi)

    FakePhien.gui = gui
    try:
        e.gui(ma)
        e.cho_phien()
    finally:
        FakePhien.gui = orig
    assert thay == [["da_gui"]]


def test_khoa_409_sau_buoc_0a(mk):
    e = mk()
    ma = e.chat()
    e.gui(ma, "x", "mb1")
    e.dung_het()
    e2 = mk()
    ma2 = e2.chat(AGENT_2)
    e2.kc.dat_khoa(ma2, "soat_cong_cu")
    with pytest.raises(dc.CuocChatBiKhoa) as ex:
        e2.gui(ma2, "y", "mb2")
    assert ex.value.ma == "khoa_soat" and e2.tin_chu(ma2) == []
    e2.kc.dat_khoa(ma2, "con_song")
    with pytest.raises(dc.CuocChatBiKhoa) as ex:
        e2.gui(ma2, "y", "mb2")
    assert ex.value.ma == "khoa_con_song"
    # bước 0a trước khoá: gửi lại tin đã nhận thì vẫn `dup`
    e2.kc.mo_khoa(ma2)
    e2.kc.dat_trang_thai(ma2, "dang_dong")
    a = e2.gui(ma2, "z", "mb3")
    e2.kc.dat_khoa(ma2, "soat_cong_cu")
    assert e2.gui(ma2, "z", "mb3")["dup"] is True and a["dup"] is False


def test_ma_tu_khoa():
    assert dc.ma_tu_khoa("con_song") == "khoa_con_song"
    assert dc.ma_tu_khoa("con_song,soat_cong_cu") == "khoa_con_song"
    assert dc.ma_tu_khoa("soat_cong_cu") == "khoa_soat"
    assert dc.ma_tu_khoa("khac") == "khoa_khac"


def test_mo_hoac_tiep(mk):
    e = mk()
    a = e.qc.mo_hoac_tiep(AGENT)
    b = e.qc.mo_hoac_tiep(AGENT)
    c = e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert a["moi"] is True and b == {"ma": a["ma"], "moi": False} and c["moi"] is True and c["ma"] != a["ma"]
    with pytest.raises(dc.KhongCapQuyenChat):
        e.qc.mo_hoac_tiep("khong-co-agent")


# ---------------------------------------------------------------- P1-1: `moi=True` đóng phiên cũ trước
def _chat_dang_chay_ranh(e, nd="một"):
    """Cuộc chat đã trả lời xong tin đầu, phiên còn sống (không tin chờ)."""
    ma = e.chat()
    e.gui(ma, nd)
    e.cho_phien()
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"], msg="chưa trả lời xong")
    assert e.cc(ma)["trang_thai"] == "dang_chay"
    return ma


def test_mo_moi_dong_phien_cu_roi_gui_tin_duoc_ngay(mk):
    e = mk(kich_ban=[kb_dap(), kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    assert e.qc.so_phien_song() == 1
    kq = e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert kq["moi"] is True and kq["ma"] != cu
    assert e.qc.so_phien_song() == 0                                  # phiên cũ đã trả chỗ
    assert e.phien[0].da_dong.is_set() and not e.phien[0].da_giet.is_set()   # đóng gọn, không giết mù
    assert e.cc(cu)["trang_thai"] == "rang" and e.cc(cu)["guong_id"] is None
    assert e.kv.lay(e.guong[0])["trang_thai"] == "xong"               # gương cũ `xong`
    e.gui(kq["ma"], "chat mới")                                      # KHÔNG gặp TrungViec
    e.cho_phien(1)
    doi(lambda: e.tt_tin(kq["ma"]) == ["da_tra_loi"], msg="tin đầu chat mới không được trả lời")
    assert not any(t["loai"] == "loi" for t in e.kc.doc_tin(kq["ma"], 0, 1 << 30))
    assert e.qc.so_phien_song() == 1 and len(e.guong) == 2


def test_mo_moi_do_doi_mo_hinh_cung_dong_phien_cu(mk, monkeypatch):
    """Đổi mô hình (không `moi`) cũng tạo cuộc mới nên cũng phải đóng phiên cũ."""
    e = mk(kich_ban=[kb_dap(), kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    monkeypatch.setattr(dc, "mo_hinh_san_sang", lambda mh: True)
    kq = e.qc.mo_hoac_tiep(AGENT, "gemini")
    assert kq["moi"] is True and kq["ma"] != cu and e.qc.so_phien_song() == 0
    assert e.phien[0].da_dong.is_set() and e.kv.lay(e.guong[0])["trang_thai"] == "xong"


def test_mo_tiep_khong_moi_khong_dong_phien(mk):
    e = mk(kich_ban=[kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    assert e.qc.mo_hoac_tiep(AGENT) == {"ma": cu, "moi": False}
    assert e.qc.so_phien_song() == 1 and not e.phien[0].da_dong.is_set()


def test_mo_moi_cuoc_cu_con_tin_cho_bi_tu_choi_va_khong_tao_cuoc_moi(mk):
    e = mk()
    cu = e.chat()
    e.gui(cu, "một")                                                 # kb_cho: không trả lời → tin `da_gui`
    e.cho_phien()
    with pytest.raises(dc.CuocChatConTinCho):
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert e.phien[0].da_dong.is_set() is False and e.qc.so_phien_song() == 1
    assert e.kc.cuoc_chat_gan_nhat(AGENT)["ma"] == cu                # không có cuộc chat mới
    assert cu not in e.qc._da_thay                                    # cờ "đang thay" đã gỡ


@pytest.mark.parametrize("khoa", ["con_song", "soat_cong_cu", "con_song,soat_cong_cu"])
def test_mo_moi_cuoc_cu_da_khoa_nem_bi_khoa_khong_giet_mu(mk, khoa):
    e = mk(kich_ban=[kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    e.kc.dat_trang_thai(cu, "dang_dong")
    for k in khoa.split(","):
        e.kc.dat_khoa(cu, k)
    with pytest.raises(dc.CuocChatBiKhoa) as ei:
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert ei.value.ma == dc.ma_tu_khoa(khoa) and ei.value.khoa_ly_do == khoa
    assert not e.phien[0].da_dong.is_set() and not e.phien[0].da_giet.is_set()
    assert e.kc.cuoc_chat_gan_nhat(AGENT)["ma"] == cu


def test_mo_moi_cuoc_cu_khoa_con_song_chua_co_phien_ram_van_nem_bi_khoa(mk):
    """Sau restart (`khoi_phuc`): `dang_dong` + `con_song`, không có phiên trong RAM → vẫn từ chối, không tạo cuộc mới."""
    e = mk()
    cu = e.chat()
    e.kc.dat_trang_thai(cu, "dang_dong")
    e.kc.dat_khoa(cu, "con_song")
    with pytest.raises(dc.CuocChatBiKhoa) as ei:
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert ei.value.ma == "khoa_con_song"
    assert e.kc.cuoc_chat_gan_nhat(AGENT)["ma"] == cu


def test_mo_moi_cuoc_cu_rang_da_khoa_soat_khong_chan(mk):
    """Cuộc cũ chỉ bị khoá soát nhưng đã `rang` (không phiên): không có gì để đóng, không chặn cuộc mới (như trước đây)."""
    e = mk()
    cu = e.chat()
    e.kc.dat_khoa(cu, "soat_cong_cu")
    kq = e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert kq["moi"] is True and kq["ma"] != cu


def test_mo_moi_dua_gui_tin_vao_cuoc_cu_luc_dang_dong(mk, monkeypatch):
    """Tin gửi vào cuộc CŨ giữa lúc đóng bị từ chối NGAY (`CuocChatDaThay`): không ghi tin, không sinh phiên; cuộc mới gửi
    tin được; chỉ có đúng hai phiên được sinh."""
    e = mk(kich_ban=[kb_dap(), kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (di.set(), chan.wait(8), goc(p, r)))
    kq: dict = {}
    t = threading.Thread(target=lambda: kq.update(e.qc.mo_hoac_tiep(AGENT, moi=True)), daemon=True)
    t.start()
    assert di.wait(8)
    assert e.cc(cu)["trang_thai"] == "dang_dong" and t.is_alive() and not kq    # đang chờ, KHÔNG giữ khoá
    with pytest.raises(dc.CuocChatDaThay):                           # xen vào: bị từ chối, không đứng chờ khoá
        e.gui(cu, "đua vào cuộc cũ")
    assert len(e.phien) == 1 and e.tt_tin(cu) == ["da_tra_loi"]
    chan.set()
    t.join(8)
    assert not t.is_alive() and kq["moi"] is True
    e.nghi(cu)
    assert e.tt_tin(cu) == ["da_tra_loi"] and len(e.phien) == 1
    assert cu not in e.qc._da_thay
    e.gui(kq["ma"], "mới")
    e.cho_phien(1)
    doi(lambda: e.tt_tin(kq["ma"]) == ["da_tra_loi"])
    assert len(e.phien) == 2 and e.qc.so_phien_song() == 1


def _qc_moi_tren_cung_db(e):
    """`QuanLyChat` mới trên cùng DB (giả lập restart): RAM trống."""
    qc = dc.QuanLyChat(e.kc, e.kv, e.hm, lambda: DANH_BA, e.mt, e.tmp / "data", str(e.tmp / "runner.db"), lambda s: s,
                       e.canh_bao, chay_tien_trinh=e._tao_phien)
    qc.dat_khoa_ghi(e.khoa_ghi)
    return qc


def test_p2_1_gui_vao_cuoc_cu_giua_join_va_tao_cuoc_chat_khong_sinh_phien_va_ben_sau_restart(mk, monkeypatch):
    """P2-1: sau khi phiên cũ đã đóng xong (pha 2(b) xong) nhưng TRƯỚC `tao_cuoc_chat`, tin vào cuộc cũ → `CuocChatDaThay`,
    KHÔNG sinh phiên cho cuộc cũ; tin đầu của cuộc mới gửi được (không `TrungViec`). Sau restart cuộc cũ vẫn không mở lại."""
    e = mk(kich_ban=[kb_dap(), kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    toi, chan = threading.Event(), threading.Event()
    goc = e.kc.tao_cuoc_chat

    def tao(agent, mh):
        toi.set()
        assert chan.wait(8)
        return goc(agent, mh)

    monkeypatch.setattr(e.kc, "tao_cuoc_chat", tao)
    kq: dict = {}
    t = threading.Thread(target=lambda: kq.update(e.qc.mo_hoac_tiep(AGENT, moi=True)), daemon=True)
    t.start()
    assert toi.wait(8)
    e.nghi(cu)                                                       # phiên cũ đã đóng xong, cuộc cũ về `rang`, chưa có cuộc mới
    assert e.qc._da_thay.get(cu)                                     # cờ còn giữ (trước đây đã xoá ở pha 2(b))
    with pytest.raises(dc.CuocChatDaThay):
        e.gui(cu, "đua vào cuộc cũ")
    with pytest.raises(dc.CuocChatDaThay):                           # mo_hoac_tiep khác cũng không trả cuộc sắp bị thay
        e.qc.mo_hoac_tiep(AGENT, moi=False)
    assert len(e.phien) == 1 and e.tt_tin(cu) == ["da_tra_loi"] and e.cc(cu)["trang_thai"] == "rang"
    chan.set()
    t.join(8)
    assert not t.is_alive() and kq["moi"] is True and not e.qc._da_thay
    e.gui(kq["ma"], "tin đầu của cuộc mới")
    e.cho_phien(1)
    doi(lambda: e.tt_tin(kq["ma"]) == ["da_tra_loi"])                # không `TrungViec`
    assert len(e.phien) == 2
    qc2 = _qc_moi_tren_cung_db(e)                                    # restart: cờ RAM mất, cờ DB (cuộc gần nhất) vẫn còn
    with pytest.raises(dc.CuocChatDaThay):
        qc2.gui_tin(cu, "sau restart", "mb-sau-restart", BOI)
    assert len(e.phien) == 2 and e.tt_tin(cu) == ["da_tra_loi"]
    assert qc2.mo_hoac_tiep(AGENT)["ma"] == kq["ma"]                 # cuộc tiếp theo là cuộc MỚI


def test_p3_2_loi_giua_chung_khong_de_ket_co_da_thay(mk, monkeypatch):
    """P3-2: `tao_cuoc_chat` ném → cờ "đã thay" vẫn được gỡ (`finally`); cuộc cũ gửi tin lại được."""
    e = mk(kich_ban=[kb_dap()])
    cu = _chat_dang_chay_ranh(e)

    def hong(agent, mh):
        raise RuntimeError("tao lỗi")

    monkeypatch.setattr(e.kc, "tao_cuoc_chat", hong)
    with pytest.raises(RuntimeError):
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert not e.qc._da_thay
    e.nghi(cu)
    e.gui(cu, "vẫn gửi được vào cuộc cũ")
    assert e.tt_tin(cu)[-1] in ("cho_tra_loi", "da_gui", "da_tra_loi")


def test_mo_moi_cuoc_cu_rang_khong_phien_van_chan_gui_tin_cho_den_khi_tao_xong(mk, monkeypatch):
    """Cuộc cũ `rang`, không có phiên (không có gì để đóng): cờ vẫn được giữ trong cửa sổ trước `tao_cuoc_chat`."""
    e = mk(kich_ban=[kb_dap()])
    cu = e.chat()
    toi, chan = threading.Event(), threading.Event()
    goc = e.kc.tao_cuoc_chat
    monkeypatch.setattr(e.kc, "tao_cuoc_chat", lambda a, m: (toi.set(), chan.wait(8), goc(a, m))[2])
    kq: dict = {}
    t = threading.Thread(target=lambda: kq.update(e.qc.mo_hoac_tiep(AGENT, moi=True)), daemon=True)
    t.start()
    assert toi.wait(8)
    with pytest.raises(dc.CuocChatDaThay):
        e.gui(cu, "x")
    assert not e.phien
    chan.set()
    t.join(8)
    assert kq["ma"] != cu


def test_mo_moi_phien_cu_chua_dong_kip_nem_phien_cu_dang_dong(mk, monkeypatch):
    e = mk(kich_ban=[kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    chan = threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (chan.wait(8), goc(p, r)))
    monkeypatch.setattr(dc, "CHO_DONG_CU_S", 0.2)
    with pytest.raises(dc.PhienCuDangDong):
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert e.kc.cuoc_chat_gan_nhat(AGENT)["ma"] == cu                 # chưa tạo cuộc mới
    chan.set()
    e.nghi(cu)
    assert e.qc.mo_hoac_tiep(AGENT, moi=True)["moi"] is True          # thử lại: phiên cũ đã đóng xong

def test_p3_4_phien_cu_dang_dong_tin_cho_cua_cuoc_cu_o_pha_2b_thanh_loi_khong_mo_lai_phien(mk, monkeypatch):
    """P3-4: join hết hạn (`PhienCuDangDong`); trong lúc phiên cũ còn đang đóng, một tin chờ lọt vào cuộc cũ (ghi thẳng DB).
    Quyết định: pha 2(b) của luồng đó huỷ tin chờ → `loi` với lý do rõ (không `cho_tra_loi` mãi), KHÔNG mở lại phiên."""
    e = mk(kich_ban=[kb_dap(), kb_dap()])
    cu = _chat_dang_chay_ranh(e)
    chan = threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (chan.wait(8), goc(p, r)))
    monkeypatch.setattr(dc, "CHO_DONG_CU_S", 0.2)
    with pytest.raises(dc.PhienCuDangDong):
        e.qc.mo_hoac_tiep(AGENT, moi=True)
    assert not e.qc._da_thay and cu in e.qc._huy_o_2b
    stt = e.kc.them_tin(cu, "chu", "van_ban", "lọt vào", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "mb-lot")
    chan.set()
    e.nghi(cu)
    t = {x["stt"]: x for x in e.tin_chu(cu)}[stt]
    assert t["thong_tin"]["trang_thai"] == "loi" and "thay" in t["thong_tin"].get("ly_do", "")
    assert len(e.phien) == 1 and cu not in e.qc._huy_o_2b


# ================================================================ dừng / đóng
def test_d_dung_phien_dang_chay(mk):
    e = mk()
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    assert e.qc.dung(ma) is True
    e.nghi(ma)
    assert e.tt_tin(ma) == ["huy"]
    assert e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    assert e.phien[0].ly_giet == "chu_dung"
    assert e.qc.so_phien_song() == 0 and len(e.phien) == 1            # không respawn


def test_d2_dung_khi_khong_co_phien(mk):
    e = mk()
    ma = e.chat()
    assert e.qc.dung(ma) is False


def test_dung_giu_tin_moi_xen_giua_hai_pha(mk, monkeypatch):
    """Tin chủ gửi SAU khi bấm Dừng (cuộc chat `dang_dong`) là tin mới: giữ lại, pha 2(b) mở phiên mới gửi tin đó."""
    e = mk()
    ma = e.chat()
    e.gui(ma, "cũ")
    e.cho_phien()
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong

    def dong_guong(p, r):
        di.set()
        chan.wait(8)
        goc(p, r)

    monkeypatch.setattr(e.qc, "_dong_guong", dong_guong)
    e.qc.dung(ma)
    assert di.wait(8)
    assert e.cc(ma)["trang_thai"] == "dang_dong"
    e.gui(ma, "mới")                                  # xen vào: chỉ ghi DB
    assert len(e.phien) == 1
    chan.set()
    fp2 = e.cho_phien(1)
    assert fp2.tin == ["mới"] and e.tt_tin(ma) == ["huy", "da_gui"]


def test_dung_lan_hai_giua_hai_pha_huy_tin_cho(mk, monkeypatch):
    e = mk()
    ma = e.chat()
    e.gui(ma, "cũ")
    e.cho_phien()
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (di.set(), chan.wait(8), goc(p, r)))
    e.qc.dung(ma)
    di.wait(8)
    e.gui(ma, "mới")
    assert e.qc.dung(ma) is True                     # Dừng lần nữa: tin chờ → huy, không spawn
    chan.set()
    e.nghi(ma)
    assert e.tt_tin(ma) == ["huy", "huy"] and len(e.phien) == 1


def test_e_huy_o_viec(mk):
    e = mk()
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.kv.chuyen(e.guong[0], ["dang_chay"], "huy", "nguoi", "huỷ")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["huy"] and e.kv.lay(e.guong[0])["trang_thai"] == "huy"
    assert e.phien[0].ly_giet == "huy" and len(e.phien) == 1


def test_dong_cuoc_chat_con_tin_cho_bi_tu_choi(mk):
    e = mk()
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    with pytest.raises(dc.CuocChatConTinCho):
        e.qc.dong_cuoc_chat(ma)
    assert e.phien[0].da_dong.is_set() is False


def test_dong_cuoc_chat_khi_het_tin(mk):
    e = mk(kich_ban=[kb_dap()])
    ma = e.chat()
    assert e.qc.dong_cuoc_chat(ma) is False
    e.gui(ma)
    e.cho_phien()
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    assert e.qc.dong_cuoc_chat(ma) is True
    e.nghi(ma)
    assert e.kv.lay(e.guong[0])["trang_thai"] == "xong"
    assert e.phien[0].da_dong.is_set() and not e.phien[0].da_giet.is_set()


def test_dung_het_giet_moi_phien_va_loi_tin(mk):
    e = mk()
    m1, m2 = e.chat(AGENT), e.chat(AGENT_2)
    e.gui(m1)
    e.gui(m2)
    e.cho_phien(0)
    e.cho_phien(1)
    e.qc.dung_het()
    assert e.qc.so_phien_song() == 0
    assert e.tt_tin(m1) == ["loi"] and e.tt_tin(m2) == ["loi"]
    assert all(e.kv.lay(g)["trang_thai"] == "loi" for g in e.guong)
    assert len(e.phien) == 2


# ================================================================ nguyên nhân kết thúc
def test_f_loi_spawn_khong_co_pid(mk):
    def kb(fp):
        raise OSError("không mở được tiến trình")

    e = mk(kich_ban=[kb])
    e.kich_ban[0]
    ma = e.chat()
    # tiến trình không bao giờ có pid
    orig = e._tao_phien

    def tao(ch, td, che):
        fp = orig(ch, td, che)
        fp.cap_pid = False
        return fp

    e.qc._chay_tien_trinh = tao
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["loi"] and e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == 0
    evs = [t for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    assert any("không khởi động" in t["noi_dung"] for t in evs)
    assert len(e.phien) == 1


def test_f2_chet_som_co_pid_la_loi_spawn_khong_cong_tien(mk):
    e = mk(kich_ban=[lambda fp: None])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["loi"]
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == 0
    assert e.qc._tc(ma).dem_that_bai == 0                    # loi_spawn không tính vào `dem_that_bai`


def test_f3_chet_sau_nguong_la_crash_cong_uoc_luong_va_respawn(mk):
    def song_roi_chet(fp):
        time.sleep(0.8)                                  # > NGUONG_SOM_S (0.5): chết sau ngưỡng là `crash`

    e = mk(kich_ban=[song_roi_chet])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.gui(ma, "hai")                                     # tin chờ → sau crash mở lại phiên
    fp2 = e.cho_phien(1)
    assert e.tt_tin(ma) == ["loi", "da_gui"] and fp2.tin == ["hai"]
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"])
    assert e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    assert e.qc._tc(ma).dem_that_bai == 1


def test_crash_hai_lan_lien_tiep_khong_spawn_nua(mk):
    def song_roi_chet(fp):
        time.sleep(0.8)

    e = mk(kich_ban=[song_roi_chet, song_roi_chet, song_roi_chet])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.gui(ma, "hai")
    e.gui(ma, "ba")
    e.nghi(ma, 15)
    assert len(e.phien) == 2
    assert e.tt_tin(ma) == ["loi", "loi", "loi"]


def test_spawn_nhieu_khong_ghi_tin(mk):
    e = mk()
    ma = e.chat()
    tc = e.qc._tc(ma)
    tc.spawns = [time.monotonic()] * dc.TOI_DA_SPAWN
    with pytest.raises(VuotHanMucDoiAi) as ex:
        e.gui(ma)
    assert ex.value.ma == "spawn_nhieu" and e.tin_chu(ma) == [] and e.phien == []


def test_phien_da_tao_chi_sau_init_va_session_moi(mk):
    e = mk(kich_ban=[lambda fp: None, kb_dap()])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)                                           # phiên chết trước init
    cc = e.cc(ma)
    assert cc["phien_da_tao"] == 0
    sid1 = cc["session_id"]
    assert "--resume" not in e.phien[0].ch.argv
    e.gui(ma, "hai")
    e.cho_phien(1)
    doi(lambda: e.cc(ma)["phien_da_tao"] == 1)
    assert "--resume" not in e.phien[1].ch.argv and e.cc(ma)["session_id"] != sid1


def test_phien_da_tao_thi_resume(mk):
    e = mk(kich_ban=[kb_dap(), kb_cho])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    doi(lambda: e.cc(ma)["phien_da_tao"] == 1 and e.tt_tin(ma) == ["da_tra_loi"])
    e.qc.dong_cuoc_chat(ma)
    e.nghi(ma)
    e.gui(ma, "hai")
    fp2 = e.cho_phien(1)
    assert "--resume" in fp2.ch.argv


def test_het_budget_tran_cung(mk):
    e = mk(hm={"doi_ai_usd_phien": 0.5}, kich_ban=[kb_dap(moi_luot=0.6)])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["da_tra_loi"]
    g = e.kv.lay(e.guong[0])
    assert g["trang_thai"] == "loi" and g["chi_phi_usd"] == pytest.approx(0.6)
    assert e.phien[0].da_dong.is_set() and not e.phien[0].da_giet.is_set()


def test_dat_luot_dong_xong(mk):
    e = mk(hm={"doi_ai_luot_phien": 1}, kich_ban=[kb_dap()])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["da_tra_loi"] and e.kv.lay(e.guong[0])["trang_thai"] == "xong"


def test_ranh_dong(mk):
    e = mk(hm={"doi_ai_ranh_dong_s": 0.2}, kich_ban=[kb_dap()])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.kv.lay(e.guong[0])["trang_thai"] == "xong" and e.tt_tin(ma) == ["da_tra_loi"]


def test_k_loi_luot_api_dong_tin_loi_va_khong_gui_tiep(mk):
    e = mk(kich_ban=[kb_dap(loi=True), kb_cho])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.gui(ma, "hai")
    e.nghi(ma, 15)
    assert e.tt_tin(ma)[0] == "loi"
    assert e.phien[0].tin == ["một"]                        # không cố gửi tin hai vào phiên đã lỗi
    assert e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    # tin hai được gửi ở phiên mới (dem_that_bai = 1 < 2)
    assert len(e.phien) == 2 and e.phien[1].tin == ["hai"]


def test_l_loi_luot_het_budget_khong_tinh_that_bai(mk):
    e = mk(kich_ban=[kb_dap(loi="budget")])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.tt_tin(ma) == ["loi"] and e.qc._tc(ma).dem_that_bai == 0
    assert e.kv.lay(e.guong[0])["trang_thai"] == "loi"


def test_m_loi_api_hai_lan_huy_tin_cho(mk):
    e = mk(kich_ban=[kb_dap(loi=True), kb_dap(loi=True), kb_cho])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.gui(ma, "hai")
    e.gui(ma, "ba")
    e.nghi(ma, 15)
    assert len(e.phien) == 2 and e.tt_tin(ma) == ["loi", "loi", "loi"]


def test_n_thanh_cong_dat_lai_dem_that_bai(mk):
    e = mk()
    ma = e.chat()
    tc = e.qc._tc(ma)
    tc.dem_that_bai, tc.that_bai_luc = 1, time.monotonic()
    e.kich_ban.append(kb_dap())
    e.gui(ma, "một")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    assert tc.dem_that_bai == 0 and tc.that_bai_luc is None


def test_o_dem_that_bai_het_cua_so(mk, monkeypatch):
    e = mk()
    tc = e.qc._tc("x")
    tc.dem_that_bai, tc.that_bai_luc = 5, time.monotonic() - dc.CUA_SO_THAT_BAI_S - 1
    assert e.qc._dem_that_bai(tc) == 0


def test_p_luot_treo(mk):
    """(p): không bao giờ có `result` → sau `luot_toi_da_s` (0,8 s > NGUONG_SOM_S 0,5 s) bị giết như `crash`: tin `loi` "lượt
    quá thời gian", trả chỗ, gương `loi`, ước lượng cộng ĐÚNG MỘT lần, `dem_that_bai` tăng."""
    e = mk(kich_ban=[kb_cho], luot_toi_da_s=0.8)
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.phien[0].ly_giet == "luot_treo"
    assert e.tt_tin(ma) == ["loi"] and e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    evs = [t["noi_dung"] for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    assert any("quá thời gian" in x for x in evs)
    assert e.qc.so_phien_song() == 0                                          # chỗ được trả lại
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"])   # đúng MỘT lần
    assert e.qc._tc(ma).dem_that_bai == 1                                     # như `crash`


def test_soat_cong_cu_khoa_va_giet(mk, monkeypatch):
    audit = []
    monkeypatch.setattr(dc, "ghi_audit", lambda d, r: audit.append(r))
    e = mk(kich_ban=[kb_dap(tool=("Bash", {"command": "rm -rf /"}))])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma)
    assert e.cc(ma)["khoa_ly_do"] == "soat_cong_cu"
    assert e.tt_tin(ma) == ["loi"] and e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    assert e.phien[0].ly_giet == "soat_cong_cu"
    assert any(r.get("ten_cong_cu") == "Bash" for r in audit)
    assert any("soat_cong_cu" in r.get("ly_do", "") for r in audit)
    with pytest.raises(dc.CuocChatBiKhoa) as ex:
        e.gui(ma, "tiếp")
    assert ex.value.ma == "khoa_soat"
    assert e.qc.mo_khoa(ma) is True and e.qc.mo_khoa(ma) is False
    e.gui(ma, "tiếp")                                     # mở khoá xong gửi được
    e.cho_phien(1)


def test_r_audit_tool_use_cho_phep_khong_giet(mk, monkeypatch):
    audit = []
    monkeypatch.setattr(dc, "ghi_audit", lambda d, r: audit.append(r))
    e = mk(kich_ban=[kb_dap(tool=("Read", {"file_path": "E:/a/b.md"}))])
    ma = e.chat()
    e.gui(ma, "một")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    r = [r for r in audit if r.get("ten_cong_cu") == "Read"]
    assert r and r[0]["cuoc_chat"] == ma and r[0]["agent"] == AGENT and r[0]["khoa_tham_so"] == ["file_path"]
    assert e.cc(ma)["khoa_ly_do"] is None


def test_audit_that_ghi_vao_file(mk):
    e = mk(kich_ban=[kb_dap(tool=("Grep", {"pattern": "x"}))])
    ma = e.chat()
    e.gui(ma, "một")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    f = e.tmp / "data" / "doi_ai" / "audit.jsonl"
    doi(lambda: f.exists() and "Grep" in f.read_text(encoding="utf-8"))
    assert json.loads(f.read_text(encoding="utf-8").splitlines()[0])["cuoc_chat"] == ma


def test_s_vo_don_log_cu(mk, tmp_path):
    e = mk()
    thu = e.tmp / "data" / "doi_ai" / "log"
    thu.mkdir(parents=True)
    cu, moi = thu / "cu.log", thu / "moi.log"
    cu.write_text("x")
    moi.write_text("x")
    import os
    xua = time.time() - 10 * 86400
    os.utime(cu, (xua, xua))
    assert e.qc.don_log_cu() == 1
    assert not cu.exists() and moi.exists()


# ================================================================ khôi phục (§4.2 khoi_dong_lai)
def _dung_chat_dang_chay(e, pid=777, them_cho=True, agent=AGENT):
    ma = e.chat(agent)
    g = e.kv.tao("doi_ai_chat", agent, {"agent": agent, "cuoc_chat": ma}, "nhe", "dang_chay", "doi_ai")
    e.kc.dat_guong(ma, g["id"])
    e.kc.dat_trang_thai(ma, "dang_chay")
    e.kc.ghi_pid(ma, pid, 123.0)
    s1 = e.kc.them_tin(ma, "chu", "van_ban", "a", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "m1")
    e.kc.dat_trang_thai_tin(ma, s1, ["cho_tra_loi"], "da_gui")
    if them_cho:
        e.kc.them_tin(ma, "chu", "van_ban", "b", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "m2")
    return ma, g["id"]


def test_q1_khoi_phuc_phien_chet(mk):
    e = mk()
    ma, gid = _dung_chat_dang_chay(e)
    e.kv.chuyen(gid, ["dang_chay"], "loi", "runner", "khởi động lại")           # D6 đã đóng gương
    e.qc.khoi_phuc()
    assert e.tt_tin(ma) == ["loi", "loi"]
    assert e.cc(ma)["trang_thai"] == "rang" and e.kc.doc_pid(ma) == (None, None) and e.cc(ma)["guong_id"] is None
    g = e.kv.lay(gid)
    assert g["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"]) and g["trang_thai"] == "loi"
    assert e.phien == []                                                     # khoi_phuc không spawn
    # hai lần gọi: lần hai không còn cuộc chat `dang_chay`/`dang_dong` → KHÔNG cộng thêm
    e.qc.khoi_phuc()
    assert e.kv.lay(gid)["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"])
    assert e.tt_tin(ma) == ["loi", "loi"] and e.cc(ma)["trang_thai"] == "rang"


def test_q1c_tin_cho_khong_cong_va_khong_guong_khong_nem(mk):
    """(q1) tin `cho_tra_loi` không cộng tiền; không có `guong_id` thì không ném; tin `da_gui` cộng đúng một ước lượng."""
    e = mk()
    ma, gid = _dung_chat_dang_chay(e, them_cho=True)
    e.kv.chuyen(gid, ["dang_chay"], "loi", "runner", "khởi động lại")
    e.qc.khoi_phuc()
    assert e.kv.lay(gid)["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"])   # chỉ tin da_gui, không cộng cho tin chờ
    ev = [t for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    assert any("phiên bị ngắt" in t["noi_dung"] for t in ev)
    # không có guong_id: không ném, không cộng, tin vẫn `loi`
    e2 = mk(danh_ba=[{"ma": "aff-x", "nhom": "aff", "quyen": 2, "ten_hien": "x"}])
    ma2 = e2.chat("aff-x")
    e2.kc.dat_trang_thai(ma2, "dang_chay")
    s1 = e2.kc.them_tin(ma2, "chu", "van_ban", "a", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "m1")
    e2.kc.dat_trang_thai_tin(ma2, s1, ["cho_tra_loi"], "da_gui")
    e2.qc.khoi_phuc()
    assert e2.tt_tin(ma2) == ["loi"] and e2.cc(ma2)["trang_thai"] == "rang" and not e2.canh_bao


def test_q1b_khoi_phuc_khong_giu_khoa_ghi(mk):
    e = mk()
    _dung_chat_dang_chay(e)
    with e.khoa_ghi:                                                          # nếu khoi_phuc lấy khoa_ghi sẽ treo
        t = threading.Thread(target=e.qc.khoi_phuc)
        t.start()
        t.join(10)
        assert not t.is_alive()


def test_q3_khoi_phuc_pid_con_song(mk):
    e = mk()
    ma, gid = _dung_chat_dang_chay(e, pid=777)
    e.kv.chuyen(gid, ["dang_chay"], "loi", "runner", "khởi động lại")
    e.qc.khoi_phuc(con_song_pid={777})
    cc = e.cc(ma)
    assert cc["trang_thai"] == "dang_dong" and cc["khoa_ly_do"] == "con_song" and cc["pid"] == 777
    with pytest.raises(dc.CuocChatBiKhoa) as ex:
        e.gui(ma, "y")
    assert ex.value.ma == "khoa_con_song"
    assert e.qc.mo_khoa(ma) is True
    assert e.cc(ma)["trang_thai"] == "rang" and e.cc(ma)["pid"] is None


def test_q4_khoi_phuc_loi_khong_ne_ra_ngoai(mk):
    e = mk()
    ma, gid = _dung_chat_dang_chay(e)
    # gương không tồn tại để cộng ước lượng: lỗi chỉ vào cảnh báo, các cuộc chat khác vẫn được xử lý
    e.kc.dat_guong(ma, "khong-co")
    ma2, gid2 = _dung_chat_dang_chay(e, agent=AGENT_2)
    e.kv.chuyen(gid2, ["dang_chay"], "loi", "runner", "x")
    e.qc.khoi_phuc()
    assert e.canh_bao and e.cc(ma2)["trang_thai"] == "rang" and e.cc(ma)["trang_thai"] == "rang"


# ================================================================ đề xuất việc / lưu tin agent
def test_kiem_de_xuat():
    assert dc._kiem_de_xuat("doi_ai_chat", {}) is None                        # LOAI_CHI_HE_THONG
    assert dc._kiem_de_xuat("hoc_hang_ngay", {}) is None
    assert dc._kiem_de_xuat("loai_la_hoac_khong_co", {}) is None
    r = dc._kiem_de_xuat("phan_tich_uid", {"uid": "7495500123456789012", "token": "bí-mật"})
    assert r == {"tham_so": {"uid": "7495500123456789012"}, "khoa_bo": ["token"]}
    thieu = dc._kiem_de_xuat("phan_tich_uid", {"token": "bí-mật"})
    assert thieu == {"tham_so": {}, "khoa_bo": ["token", "uid"]}               # giữ thẻ, chủ chọn tay


def test_tin_agent_che_va_de_xuat(mk):
    van_ban = ("Tôi đề xuất:\nĐỀ_XUẤT_VIỆC: phan_tich_uid\nTHAM_SỐ: {\"uid\": \"7495500123456789012\", \"token\": \"x\"}\n"
               "LÝ_DO: cần số liệu\nBí mật là SECRET123.")
    che = lambda s: s.replace("SECRET123", "***")  # noqa: E731

    def kb(fp):
        fp.su_kien(sk_init())
        while fp.tin_moi() is None:
            time.sleep(0.01)
        fp.su_kien(sk_asst(text=van_ban))
        fp.su_kien(sk_result(0.1))
        fp.cho_dong()

    e = mk(kich_ban=[kb])
    e.qc._che = che
    ma = e.chat()
    e.gui(ma, "gợi ý đi")
    doi(lambda: any(t["loai"] == "de_xuat_viec" for t in e.kc.doc_tin(ma, 0, 1 << 30)))
    tin = e.kc.doc_tin(ma, 0, 1 << 30)
    agent = [t for t in tin if t["vai"] == "agent" and t["loai"] == "van_ban"]
    assert agent and "SECRET123" not in agent[0]["noi_dung"] and "***" in agent[0]["noi_dung"]
    dx = [t for t in tin if t["loai"] == "de_xuat_viec"][0]
    assert dx["thong_tin"]["loai_viec"] == "phan_tich_uid" and dx["thong_tin"]["khoa_bo"] == ["token"]


def test_loi_luu_tin_khong_lam_mat_result(mk, monkeypatch):
    e = mk(kich_ban=[kb_dap()])
    monkeypatch.setattr(e.qc, "_luu_tin_agent", lambda *a: (_ for _ in ()).throw(RuntimeError("hỏng")))
    ma = e.chat()
    e.gui(ma, "một")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"])
    assert e.phien[0].da_giet.is_set() is False and e.qc.so_phien_song() == 1
    evs = [t for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong" and t["loai"] == "loi"]
    assert len(evs) == 1


def test_callback_loi_khong_giet_phien(mk, monkeypatch):
    e = mk(kich_ban=[kb_dap(), kb_cho])
    goc = e.qc._xu_ly_result
    monkeypatch.setattr(e.qc, "_xu_ly_result", lambda *a: (_ for _ in ()).throw(RuntimeError("hỏng")))
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    time.sleep(0.3)
    assert e.qc.so_phien_song() == 1 and not e.phien[0].da_giet.is_set()
    assert len([t for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]) == 1     # chỉ MỘT sự kiện loi
    assert goc is not None


def test_loi_cau_hinh_lap_lenh_chat_tin_loi(mk, monkeypatch):
    e = mk()
    e.mt.claude_exe = Path("C:/bin/claude.cmd")                              # shim .cmd → lap_lenh_chat ném ThamSoLoi
    ma = e.chat()
    kq = e.gui(ma, "một")
    assert kq["dup"] is False
    assert e.tt_tin(ma) == ["loi"] and e.phien == [] and e.cc(ma)["trang_thai"] == "rang"
    evs = [t["noi_dung"] for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    assert evs and "cấu hình" in evs[0]
    assert e.guong == []


def test_agent_quyen_0_khong_mo_phien(mk):
    e = mk(danh_ba=[{"ma": AGENT, "nhom": "aff", "quyen": 0, "ten_hien": AGENT}])
    ma = e.chat()
    with pytest.raises(dc.KhongCapQuyenChat):
        e.gui(ma, "một")
    assert e.tin_chu(ma) == [] and e.phien == []


def test_trung_viec_agent_dang_co_phien_khac(mk, monkeypatch):
    monkeypatch.setattr(dc, "tien_trinh_con_song", lambda pid, tl=None: True)       # pid giả 4242 coi như còn sống
    e = mk()
    m1 = e.chat()
    e.gui(m1, "một")
    e.cho_phien()
    m2 = e.chat()                                       # cùng agent, tạo SAU (cuộc cũ m1 đã bị thay, không nhận tin nữa)
    e.gui(m2, "hai")
    assert e.tt_tin(m2) == ["loi"] and len(e.phien) == 1


def test_khong_giet_duoc_dat_khoa_con_song(mk):
    def kb(fp):
        fp.khong_giet_duoc = True
        fp.cho_dong()

    e = mk(kich_ban=[kb])
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    e.qc.dung(ma)
    doi(lambda: e.cc(ma)["khoa_ly_do"] == "con_song")
    doi(lambda: e.qc.so_phien_song() == 0)
    assert e.cc(ma)["pid"] == 4242 and e.canh_bao
    assert len(e.phien) == 1


# ================================================================ bảng "đường kết thúc × sự kiện xen vào"
def _kich_hoat(e, ma, nn):
    """Đưa phiên 0 vào đường kết thúc `nn`. Trả về (kich_ban_phien_0, ham_kich)."""
    if nn == "chu_dung":
        return kb_cho, lambda: e.qc.dung(ma)
    if nn == "chu_dong":
        return kb_dap(), lambda: (doi(lambda: e.tt_tin(ma)[:1] == ["da_tra_loi"]), e.qc.dong_cuoc_chat(ma))
    if nn == "het_budget":
        return kb_dap(moi_luot=1.5), lambda: None
    if nn == "ranh":
        e.hm["doi_ai_ranh_dong_s"] = 0.2
        return kb_dap(), lambda: None
    if nn == "dat_luot":
        e.hm["doi_ai_luot_phien"] = 1
        return kb_dap(), lambda: None
    if nn == "crash":
        return (lambda fp: time.sleep(0.8)), lambda: None
    if nn == "loi_spawn":
        return (lambda fp: None), lambda: None
    if nn == "loi_api":
        return kb_dap(loi=True), lambda: None
    if nn == "huy_viec":
        return kb_cho, lambda: e.kv.chuyen(e.guong[0], ["dang_chay"], "huy", "nguoi", "huỷ")
    if nn == "soat_cong_cu":
        return kb_dap(tool=("Bash", {})), lambda: None
    raise AssertionError(nn)


NN_XEN = ["chu_dung", "chu_dong", "het_budget", "ranh", "crash", "loi_spawn", "loi_api", "huy_viec", "soat_cong_cu"]


@pytest.mark.parametrize("nn", NN_XEN)
def test_bang_gui_tin_xen_giua_hai_pha(mk, monkeypatch, nn):
    """Tin chủ gửi khi cuộc chat `dang_dong` (giữa pha 1 và pha 2): chỉ ghi DB, KHÔNG mất; sau pha 2(b) nó được xử lý
    đúng bảng: khoá `soat_cong_cu` → giữ nguyên `cho_tra_loi` (không spawn); còn lại → phiên mới gửi tin đó."""
    e = mk()
    ma = e.chat()
    kb0, kich = _kich_hoat(e, ma, nn)
    e.kich_ban.append(kb0)
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (di.set(), chan.wait(10), goc(p, r)))
    e.gui(ma, "một")
    e.cho_phien()
    kich()
    assert di.wait(10), f"không tới được pha 2 ({nn})"
    assert e.cc(ma)["trang_thai"] == "dang_dong"
    if nn == "soat_cong_cu":
        assert e.cc(ma)["khoa_ly_do"] == "soat_cong_cu"
        with pytest.raises(dc.CuocChatBiKhoa):
            e.gui(ma, "xen")
        chan.set()
        e.nghi(ma)
        assert len(e.phien) == 1
        return
    e.gui(ma, "xen")
    assert len(e.phien) == 1
    chan.set()
    fp2 = e.cho_phien(1)
    assert fp2.tin == ["xen"]
    assert e.tt_tin(ma)[-1] == "da_gui" and e.tt_tin(ma)[0] != "cho_tra_loi"


@pytest.mark.parametrize("nn", ["chu_dung", "chu_dong", "het_budget", "ranh", "crash", "loi_spawn", "loi_api"])
def test_bang_dung_xen_giua_hai_pha(mk, monkeypatch, nn):
    """Bấm Dừng khi cuộc chat `dang_dong` có tin chờ → tin chờ `huy`, không spawn."""
    e = mk()
    ma = e.chat()
    kb0, kich = _kich_hoat(e, ma, nn)
    e.kich_ban.append(kb0)
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (di.set(), chan.wait(10), goc(p, r)))
    e.gui(ma, "một")
    e.cho_phien()
    kich()
    assert di.wait(10)
    e.gui(ma, "xen")
    assert e.qc.dung(ma) is True
    chan.set()
    e.nghi(ma)
    assert e.tt_tin(ma)[-1] == "huy"
    assert len(e.phien) == 1


NN_BANG = ["ranh", "dat_luot", "het_budget", "chu_dong", "chu_dung", "huy_viec", "loi_spawn", "crash", "soat_cong_cu",
           "loi_api"]


def _vao_khe(e, monkeypatch, nn, sau_2a: bool = False):
    """Đưa cuộc chat vào KHE giữa hai pha bằng sự kiện đồng bộ THẬT (không đặt trạng thái bằng tay): chặn `_dong_guong`
    (pha 2(a)) TRƯỚC khi nó chạy (`sau_2a=False`: pha 1 xong, gương còn `dang_chay`) hoặc SAU khi nó chạy (gương đã đóng,
    chưa tới 2(b)). Trả `(ma, chan)`; test gọi `chan.set()` để cho pha 2 chạy tiếp."""
    ma = e.chat()
    kb0, kich = _kich_hoat(e, ma, nn)
    e.kich_ban.append(kb0)
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong

    def dong_guong(p, r):
        if not sau_2a:
            di.set()
            chan.wait(10)
        goc(p, r)
        if sau_2a:
            di.set()
            chan.wait(10)

    monkeypatch.setattr(e.qc, "_dong_guong", dong_guong)
    e.gui(ma, "một")
    e.cho_phien()
    kich()
    assert di.wait(10), f"không tới được khe giữa hai pha ({nn})"
    assert e.cc(ma)["trang_thai"] == "dang_dong"
    return ma, chan


def _huy_o_viec(e, gid):
    """Như `api.p_huy`: CAS `dang_chay → huy` của `KhoViec` (ném SaiTrangThai nếu gương không còn `dang_chay`)."""
    return e.kv.chuyen(gid, ["dang_chay"], "huy", "nguoi", "huỷ")


# cột "Huỷ gương ở ⚙ Việc": nn -> (xen sau 2(a)?, có tin `xen`?, kết quả mong đợi theo bảng §4.2)
BANG_HUY = {
    "ranh": (True, True, "spawn"),              # gương đã đóng ở 2(a): bỏ qua (CAS), tin xen được phục vụ bình thường
    "dat_luot": (False, True, "huy"),           # tin → huy, không spawn
    "het_budget": (False, True, "huy"),
    "chu_dong": (False, False, "noop"),
    "chu_dung": (False, False, "noop"),
    "huy_viec": (False, True, "spawn"),         # idempotent: gương đã `huy`, huỷ lần hai bị CAS từ chối, tin xen vẫn spawn
    "loi_spawn": (False, True, "huy"),
    "crash": (False, True, "huy"),
    "soat_cong_cu": (False, False, "noop"),
    "loi_api": (False, True, "huy"),
}


@pytest.mark.parametrize("nn", NN_BANG)
def test_bang_huy_guong_xen_giua_hai_pha(mk, monkeypatch, nn):
    sau, xen, mong = BANG_HUY[nn]
    e = mk()
    ma, chan = _vao_khe(e, monkeypatch, nn, sau_2a=sau)
    gid = e.guong[0]
    n_tin_truoc = e.tt_tin(ma)
    if xen:
        e.gui(ma, "xen")
    if mong == "spawn":
        with pytest.raises(SaiTrangThai):                               # gương không còn `dang_chay` → CAS từ chối
            _huy_o_viec(e, gid)
    else:
        _huy_o_viec(e, gid)
    chan.set()
    if mong == "spawn":
        fp2 = e.cho_phien(1)
        assert fp2.tin == ["xen"] and e.tt_tin(ma)[-1] == "da_gui"
        assert e.kv.lay(gid)["trang_thai"] == ("xong" if nn == "ranh" else "huy")
    else:
        e.nghi(ma)
        assert len(e.phien) == 1 and e.kv.lay(gid)["trang_thai"] == "huy"      # không bị `loi`/`xong` ghi đè
        if xen:
            assert e.tt_tin(ma)[-1] == "huy"
        else:
            assert e.tt_tin(ma) == n_tin_truoc                              # no-op: không tin nào đổi
        if nn == "soat_cong_cu":
            assert e.cc(ma)["khoa_ly_do"] == "soat_cong_cu"
    assert not e.canh_bao, e.canh_bao


@pytest.mark.parametrize("nn", NN_BANG)
def test_bang_dong_cuoc_chat_xen_giua_hai_pha(mk, monkeypatch, nn):
    """Cột `dong_cuoc_chat` của chủ: no-op (phiên đã kết thúc, KHÔNG ném `CuocChatConTinCho` dù có tin chờ); `chu_dong`: idempotent."""
    e = mk()
    ma, chan = _vao_khe(e, monkeypatch, nn)
    xen = nn != "soat_cong_cu"
    if xen:
        e.gui(ma, "xen")
    assert e.qc.dong_cuoc_chat(ma) is False
    if nn == "chu_dong":
        assert e.qc.dong_cuoc_chat(ma) is False                         # idempotent
    assert e.cc(ma)["trang_thai"] == "dang_dong"
    chan.set()
    if xen:
        fp2 = e.cho_phien(1)
        assert fp2.tin == ["xen"] and not fp2.da_dong.is_set()          # tin xen được phục vụ, phiên mới không bị đóng nhầm
    else:
        e.nghi(ma)
        assert len(e.phien) == 1 and e.cc(ma)["khoa_ly_do"] == "soat_cong_cu"


@pytest.mark.parametrize("nn", NN_BANG + ["ranh_con_song"])
def test_bang_khoi_phuc_xen_giua_hai_pha(mk, monkeypatch, nn):
    """Cột `khoi_phuc()`: runner chết đúng giữa hai pha → một QuanLyChat MỚI (cùng doi_ai.db/runner.db) chạy `khoi_phuc`:
    tin chờ → `loi`, cuộc chat `rang`; `soat_cong_cu` giữ khoá; `ranh` + tiến trình cũ còn sống → `dang_dong` + `con_song`."""
    nn_that = "ranh" if nn == "ranh_con_song" else nn
    e = mk()
    ma, chan = _vao_khe(e, monkeypatch, nn_that)
    gid = e.guong[0]
    xen = nn_that != "soat_cong_cu"
    if xen:
        e.gui(ma, "xen")
    try:
        e.kv.chuyen(gid, ["dang_chay"], "loi", "runner", "khởi động lại")      # D6 đã đóng gương mồ côi
    except SaiTrangThai:
        pass
    e2 = mk()                                                            # "runner mới" trên cùng DB
    e2.qc.khoi_phuc(con_song_pid={4242} if nn == "ranh_con_song" else ())
    cc = e2.cc(ma)
    assert e2.phien == [] and len(e.phien) == 1                          # khoi_phuc không spawn
    if xen:
        assert e2.tt_tin(ma)[-1] == "loi"
    if nn == "ranh_con_song":
        assert cc["trang_thai"] == "dang_dong" and cc["khoa_ly_do"] == "con_song" and cc["pid"] == 4242
        with pytest.raises(dc.CuocChatBiKhoa) as ex:
            e2.gui(ma, "y")
        assert ex.value.ma == "khoa_con_song"
    else:
        assert cc["trang_thai"] == "rang" and cc["guong_id"] is None
        if nn == "soat_cong_cu":
            assert cc["khoa_ly_do"] == "soat_cong_cu"
            with pytest.raises(dc.CuocChatBiKhoa) as ex:
                e2.gui(ma, "y")
            assert ex.value.ma == "khoa_soat"
        else:
            assert cc["khoa_ly_do"] is None
    chan.set()
    tc = e.qc._tc(ma)
    doi(lambda: tc.phien is None and not (tc.luong is not None and tc.luong.is_alive()), 10, "luồng cũ chưa thoát")


def test_bang_mo_khoa_giua_2a_va_2b_cas_thang(mk, monkeypatch):
    """`con_song` do pha 2(a) đặt (không giết được tiến trình) + `dang_dong`: `mo_khoa` xen đúng giữa 2(a) và 2(b) (chặn
    `_pha2b_k` bằng sự kiện) → CAS `dang_dong → rang` thắng, xoá cờ; pha 2(b) sau đó KHÔNG sinh phiên thừa."""
    def kb(fp):
        fp.khong_giet_duoc = True
        fp.cho_dong()

    e = mk(kich_ban=[kb])
    ma = e.chat()
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._pha2b_k

    def pha2b(p):
        di.set()
        chan.wait(10)
        return goc(p)

    monkeypatch.setattr(e.qc, "_pha2b_k", pha2b)
    e.gui(ma, "một")
    e.cho_phien()
    e.qc.dung(ma)
    assert di.wait(10)
    cc = e.cc(ma)
    assert cc["trang_thai"] == "dang_dong" and cc["khoa_ly_do"] == "con_song" and cc["pid"] == 4242
    assert e.qc.mo_khoa(ma) is True
    assert e.cc(ma)["trang_thai"] == "rang" and e.cc(ma)["khoa_ly_do"] is None
    chan.set()
    tc = e.qc._tc(ma)
    doi(lambda: not (tc.luong is not None and tc.luong.is_alive()), 10, "luồng chưa thoát")
    assert len(e.phien) == 1 and e.cc(ma)["trang_thai"] == "rang" and e.qc.so_phien_song() == 0
    e.gui(ma, "sau")
    assert e.cho_phien(1).tin == ["sau"] and len(e.phien) == 2


def test_bang_mo_khoa_truoc_2a_chua_co_co_thi_false(mk, monkeypatch):
    """Giữa pha 1 và 2(a) cờ `con_song` CHƯA được đặt (2(a) đặt): `mo_khoa` → False, không đổi trạng thái; sau đó cờ vẫn được đặt."""
    def kb(fp):
        fp.khong_giet_duoc = True
        fp.cho_dong()

    e = mk(kich_ban=[kb])
    ma = e.chat()
    chan, di = threading.Event(), threading.Event()
    goc = e.qc._dong_guong
    monkeypatch.setattr(e.qc, "_dong_guong", lambda p, r: (di.set(), chan.wait(10), goc(p, r)))
    e.gui(ma, "một")
    e.cho_phien()
    e.qc.dung(ma)
    assert di.wait(10)
    assert e.cc(ma)["trang_thai"] == "dang_dong" and e.cc(ma)["khoa_ly_do"] is None
    assert e.qc.mo_khoa(ma) is False and e.cc(ma)["trang_thai"] == "dang_dong"
    chan.set()
    doi(lambda: e.cc(ma)["khoa_ly_do"] == "con_song", 10, "2(a) chưa đặt cờ")


def test_bang_mo_khoa_cas_thua_khi_dang_chay_that(mk):
    """Phiên THẬT đang `dang_chay` (do `gui_tin` sinh) + cờ `con_song` đặt thêm: CAS thua → `False`, cờ được GIỮ."""
    e = mk()
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    assert e.cc(ma)["trang_thai"] == "dang_chay"
    e.kc.dat_khoa(ma, "con_song")
    assert e.qc.mo_khoa(ma) is False
    assert e.cc(ma)["khoa_ly_do"] == "con_song" and e.cc(ma)["trang_thai"] == "dang_chay"


# ================================================================ P2-1: khoá THẬT (bắt đột biến bỏ khoá / bỏ CAS)
@pytest.mark.parametrize("ham", ["gui_tin", "dung", "dong_cuoc_chat"])
def test_khoa_chat_chan_luong_khac_den_khi_nha(mk, ham):
    """Luồng A giữ `_khoa_chat(ma)`: `gui_tin`/`dung`/`dong_cuoc_chat` của luồng B trên CÙNG cuộc chat bị chặn tới khi A nhả,
    còn cuộc chat KHÁC không bị chặn (khoá theo cuộc chat). Cuộc chat `dang_dong` để `gui_tin` chỉ đi đường DB."""
    e = mk()
    ma, ma2 = e.chat(AGENT), e.chat(AGENT_2)
    e.kc.dat_trang_thai(ma, "dang_dong")
    e.kc.dat_trang_thai(ma2, "dang_dong")
    vao, nha, xong = threading.Event(), threading.Event(), threading.Event()

    def giu():
        with e.qc._khoa_chat(ma):
            vao.set()
            nha.wait(10)

    def goi(m):
        if ham == "gui_tin":
            return e.gui(m, "x")
        return getattr(e.qc, ham)(m)

    ta = threading.Thread(target=giu)
    ta.start()
    assert vao.wait(5)
    kq: list = []
    tb = threading.Thread(target=lambda: (kq.append(goi(ma)), xong.set()))
    tb.start()
    assert not xong.wait(0.5), f"{ham} KHÔNG bị chặn dù luồng khác đang giữ _khoa_chat(ma)"
    goi(ma2)                                                             # cuộc chat KHÁC chạy được ngay (không bị chặn)
    nha.set()
    assert xong.wait(10), f"{ham} không chạy tiếp sau khi nhả khoá"
    ta.join(10)
    tb.join(10)
    if ham == "gui_tin":
        assert len(e.tin_chu(ma)) == 1 and len(e.tin_chu(ma2)) == 1


@pytest.mark.parametrize("nn", ["chu_dung", "chu_dong", "ranh", "het_budget", "dat_luot", "soat_cong_cu"])
def test_cas_dang_dong_truoc_khi_dong_hoac_giet(mk, monkeypatch, nn):
    """Mọi đường đóng phiên chuyển `cuoc_chat → dang_dong` (CAS) TRƯỚC khi gọi `PhienSong.dong()/giet()`: nếu không, `gui_tin`
    xen vào thấy `dang_chay` trong lúc tiến trình đang đóng. Đo trạng thái DB ngay tại lúc `dong()`/`giet()` được gọi."""
    e = mk()
    ma = e.chat()
    kb0, kich = _kich_hoat(e, ma, nn)
    e.kich_ban.append(kb0)
    thay: list[tuple[str, str]] = []
    for ten in ("dong", "giet"):
        goc = getattr(FakePhien, ten)

        def boc(self, *a, _goc=goc, _ten=ten):
            thay.append((_ten, e.cc(ma)["trang_thai"]))
            return _goc(self, *a)

        monkeypatch.setattr(FakePhien, ten, boc)
    e.gui(ma, "một")
    e.cho_phien()
    kich()
    e.nghi(ma, 15)
    assert thay, f"{nn}: không có lần dong()/giet() nào"
    assert thay[0][1] == "dang_dong", f"{nn}: {thay[0][0]}() gọi khi cuộc chat còn {thay[0][1]!r}"


class _PhienDem(FakePhien):
    """FakePhien chạy tức thời; đếm tiến trình sống ĐỒNG THỜI theo `session_id` (lấy từ argv)."""

    so_song: dict = {}
    toi_da: dict = {}
    khoa_dem = threading.Lock()

    @staticmethod
    def sid_cua(argv):
        for c in ("--session-id", "--resume"):
            if c in argv:
                return argv[argv.index(c) + 1]
        return "?"

    def chay(self, *a):
        sid = self.sid_cua(self.ch.argv)
        with self.khoa_dem:
            self.so_song[sid] = self.so_song.get(sid, 0) + 1
            self.toi_da[sid] = max(self.toi_da.get(sid, 0), self.so_song[sid])
        try:
            return super().chay(*a)
        finally:
            with self.khoa_dem:
                self.so_song[sid] -= 1


def _kb_nhanh(fp):
    """Trả lời TỨC THỜI mỗi tin (init dùng đúng session_id của argv); thoát khi bị đóng/giết."""
    sid = _PhienDem.sid_cua(fp.ch.argv)
    dau, tong, han = True, 0.0, time.time() + 30
    while not fp.ket() and time.time() < han:
        t = fp.tin_moi()
        if t is None:
            fp.nhip()
            time.sleep(0.0003)
            continue
        if dau:
            fp.su_kien(sk_init(sid))
            dau = False
        fp.su_kien(sk_asst(text="ok"))
        tong += 0.001
        fp.su_kien(sk_result(tong))


def test_dua_gui_dung_dong_nhieu_vong_khong_trung_tin_khong_trung_phien(mk, monkeypatch):
    """§4.2 test race (3c): 3 luồng gửi/Dừng/đóng đua nhau ≥ 200 vòng với `setswitchinterval(1e-6)`, tiến trình giả tức thời,
    `BACKOFF_S`=0, rảnh = 0 s (đóng phiên ngay sau mỗi câu trả lời → vô số lần respawn). Khẳng định: (a) mỗi stt tin chủ có mặt
    TỐI ĐA một lần trong stdin của MỌI tiến trình giả, và đúng một lần nếu cuối cùng là `da_tra_loi`; (b) không bao giờ có
    hai tiến trình sống cùng `session_id`; (c) gương cũ đã đóng trước khi gương mới tạo (không `TrungViec`); không tin kẹt."""
    monkeypatch.setattr(dc, "BACKOFF_S", 0)
    monkeypatch.setattr(dc, "TOI_DA_SPAWN", 10 ** 9)
    monkeypatch.setattr(dc, "kiem_sinh_moi", lambda *a, **k: None)       # hạn mức/ngày (trần cứng 20 phiên) không phải đối tượng test
    monkeypatch.setattr(dc, "kiem_tin", lambda *a, **k: None)
    monkeypatch.setattr(_PhienDem, "so_song", {})
    monkeypatch.setattr(_PhienDem, "toi_da", {})
    e = mk(hm={"doi_ai_ranh_dong_s": 0.0})
    cac_phien: list[_PhienDem] = []
    sai: list[str] = []

    def tao(ch, td, che):
        fp = _PhienDem(ch, td, che, _kb_nhanh)
        cac_phien.append(fp)
        return fp

    e.qc._chay_tien_trinh = tao
    g_tao = e.kv.tao

    def tao_guong(*a, **kw):                                              # (c) tại lúc tạo gương mới: không còn gương mở nào
        con_mo = [v for v in e.kv.ds(["dang_chay"], gioi_han=500) if v["loai"] == "doi_ai_chat"]
        if con_mo:
            sai.append(f"tạo gương khi gương cũ còn mở: {[v['id'] for v in con_mo]}")
        try:
            return g_tao(*a, **kw)
        except Exception as ex:  # noqa: BLE001
            sai.append(f"tạo gương ném {type(ex).__name__}")
            raise

    e.kv.tao = tao_guong
    ma = e.chat()
    N = 220                                                               # số vòng TỐI THIỂU của luồng gửi
    MUC_TIEU_PHIEN = 20                                                   # số lần sinh phiên phải đạt (tất định, không phụ thuộc lịch luồng)
    HAN_CHOT_S = 90.0
    nhan: dict[str, int] = {}
    loi: list[BaseException] = []
    xong_gui = threading.Event()                                          # luồng gửi đã đủ vòng VÀ đủ phiên → các luồng kia dừng

    def vong(f, seed, nghi_toi_da, la_gui=False):
        rng = random.Random(seed)
        han = time.monotonic() + HAN_CHOT_S
        try:
            i = 0
            while time.monotonic() < han:
                if la_gui:
                    if i >= N and len(cac_phien) >= MUC_TIEU_PHIEN:       # lặp ĐẾN KHI đủ số lần sinh phiên (không cắt cứng theo vòng)
                        break
                elif xong_gui.is_set():
                    break
                f(i)
                i += 1
                time.sleep(rng.random() * nghi_toi_da)                    # chỉ để xen kẽ; KHÔNG quyết định kết quả
        except BaseException as ex:  # noqa: BLE001
            loi.append(ex)
        finally:
            if la_gui:
                xong_gui.set()

    def gui(i):
        try:
            nhan[f"t{i}"] = e.qc.gui_tin(ma, f"t{i}", f"mb{i}", BOI)["stt"]
        except (dc.CuocChatBiKhoa, VuotHanMucDoiAi):
            pass

    def dung(i):
        if i % 3 == 0:
            e.qc.dung(ma)

    def dong(i):
        if i % 2 == 0:
            try:
                e.qc.dong_cuoc_chat(ma)
            except dc.CuocChatConTinCho:
                pass

    cu = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        ts = [threading.Thread(target=vong, args=(f, s, nghi, f is gui))
              for s, (f, nghi) in enumerate(((gui, 0.008), (dung, 0.003), (dong, 0.003)))]
        [t.start() for t in ts]
        [t.join(HAN_CHOT_S + 30) for t in ts]
        assert not any(t.is_alive() for t in ts), "deadlock"
    finally:
        sys.setswitchinterval(cu)
    assert not loi, loi
    tc = e.qc._tc(ma)
    doi(lambda: tc.phien is None and not (tc.luong is not None and tc.luong.is_alive()) and e.cc(ma)["trang_thai"] == "rang",
        30, "cuộc chat chưa yên")
    assert not sai, sai[:3]
    assert _PhienDem.toi_da and max(_PhienDem.toi_da.values()) == 1, _PhienDem.toi_da      # (b)
    assert len(cac_phien) >= MUC_TIEU_PHIEN, f"chỉ {len(cac_phien)} lần sinh phiên sau {HAN_CHOT_S:g}s: chưa đủ áp lực cho test đua"
    stdin = [t for fp in cac_phien for t in fp.tin]
    assert len(stdin) == len(set(stdin)), "có tin chủ được gửi vào tiến trình giả hơn một lần"       # (a)
    tin = {t["stt"]: t for t in e.tin_chu(ma)}
    assert len(tin) == len(nhan)
    for ten, stt in nhan.items():
        trang = tin[stt]["thong_tin"]["trang_thai"]
        assert trang in ("da_tra_loi", "huy"), f"tin {ten} (stt {stt}) kết thúc ở {trang!r}"
        if trang == "da_tra_loi":
            assert stdin.count(ten) == 1, f"tin {ten} đã trả lời nhưng xuất hiện {stdin.count(ten)} lần trong stdin"
    assert e.qc.so_phien_song() == 0
    assert not [v for v in e.kv.ds(["dang_chay"], gioi_han=500) if v["loai"] == "doi_ai_chat"]


# ================================================================ đua luồng
def test_i_khong_deadlock_gui_tin_va_dung_dong_thoi(mk):
    e = mk()
    for vong in range(12):
        ma = e.chat()
        bar = threading.Barrier(3)
        loi = []

        def gui():
            bar.wait()
            try:
                e.gui(ma, f"x{vong}")
            except VuotHanMucDoiAi:
                pass
            except Exception as ex:  # noqa: BLE001
                loi.append(ex)

        def dung():
            bar.wait()
            try:
                e.qc.dung(ma)
            except Exception as ex:  # noqa: BLE001
                loi.append(ex)

        def dong():
            bar.wait()
            try:
                e.qc.dong_cuoc_chat(ma)
            except dc.CuocChatConTinCho:
                pass
            except Exception as ex:  # noqa: BLE001
                loi.append(ex)

        ts = [threading.Thread(target=f) for f in (gui, dung, dong)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        assert not any(t.is_alive() for t in ts), f"deadlock ở vòng {vong}"
        assert not loi, loi

        def im():
            e.qc.dung(ma)
            tc = e.qc._tc(ma)
            return tc.phien is None and not (tc.luong and tc.luong.is_alive())
        doi(im, 15, f"vòng {vong} chưa yên")
    assert e.qc.so_phien_song() == 0


def test_i2_nhieu_chat_dong_thoi_khong_deadlock(mk):
    """Nhiều cuộc chat (agent khác nhau cần danh bạ riêng): gửi/dừng/đóng chéo từ nhiều luồng."""
    ds = [{"ma": f"aff-a{i}", "nhom": "aff", "quyen": 2, "ten_hien": f"a{i}"} for i in range(6)]
    e = mk(danh_ba=ds)
    mas = [e.chat(d["ma"]) for d in ds]
    loi = []

    def lam(i):
        try:
            for k in range(8):
                try:
                    e.gui(mas[i], f"t{k}")
                except (dc.CuocChatBiKhoa, VuotHanMucDoiAi):
                    pass
                e.qc.dung(mas[(i + k) % len(mas)])
        except Exception as ex:  # noqa: BLE001
            loi.append(ex)

    ts = [threading.Thread(target=lam, args=(i,)) for i in range(len(mas))]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert not any(t.is_alive() for t in ts) and not loi, loi
    e.qc.dung_het()
    assert e.qc.so_phien_song() == 0


def test_khi_nhip_khong_giu_khoa_khi_tien_trinh_chay(mk):
    """`_khoa_chat` KHÔNG giữ trong lúc `PhienSong.chay` chạy: dung/gui_tin trả lời được ngay khi tiến trình đang chờ."""
    e = mk()
    ma = e.chat()
    e.gui(ma, "một")
    e.cho_phien()
    t0 = time.time()
    e.gui(ma, "hai")
    assert time.time() - t0 < 2.0
    k = e.qc._khoa_chat(ma)
    assert k.acquire(timeout=1)                          # khoá rảnh khi tiến trình chạy
    k.release()


# ================================================================ test tĩnh (CL16)
_NGUON = Path(dc.__file__).read_text(encoding="utf-8")
_CAY = ast.parse(_NGUON)
_LOP = next(n for n in _CAY.body if isinstance(n, ast.ClassDef) and n.name == "QuanLyChat")
_CAM_TRONG_KHOA = {"khoa_ghi", "_khoa_ghi", "_can_khoa_ghi", "ghi_audit", "_ghi_audit_ds", "chay", "sleep", "join", "wait"}


def _ten_goi(n: ast.AST) -> set[str]:
    ra = set()
    for x in ast.walk(n):
        if isinstance(x, ast.Attribute):
            ra.add(x.attr)
        elif isinstance(x, ast.Name):
            ra.add(x.id)
    return ra


def _la_with_khoa_chat(w: ast.With) -> bool:
    return any(isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Attribute)
               and i.context_expr.func.attr == "_khoa_chat" for i in w.items)


def test_tinh_khong_co_khoa_ghi_hay_audit_trong_khoi_khoa_chat():
    so = 0
    for ham in [n for n in _LOP.body if isinstance(n, ast.FunctionDef)]:
        for w in [x for x in ast.walk(ham) if isinstance(x, ast.With) and _la_with_khoa_chat(x)]:
            so += 1
            dung = _ten_goi(ast.Module(body=w.body, type_ignores=[]))
            xau = dung & _CAM_TRONG_KHOA
            assert not xau, f"{ham.name}: khối `with self._khoa_chat` gọi {sorted(xau)}"
    assert so >= 8


def test_tinh_ham_k_khong_lay_khoa():
    ds = [n for n in _LOP.body if isinstance(n, ast.FunctionDef) and n.name.endswith("_k")]
    assert len(ds) >= 8
    for ham in ds:
        dung = _ten_goi(ham)
        assert not (dung & (_CAM_TRONG_KHOA | {"_khoa_chat"})), f"{ham.name}: {sorted(dung & (_CAM_TRONG_KHOA | {'_khoa_chat'}))}"


def test_tinh_khoi_phuc_khong_lay_khoa_ghi():
    for ten in ("khoi_phuc", "_khoi_phuc_mot", "_cong_uoc_luong_restart"):
        ham = next(n for n in _LOP.body if isinstance(n, ast.FunctionDef) and n.name == ten)
        assert not ({"_khoa_ghi", "_can_khoa_ghi", "_khoa_chat"} & _ten_goi(ham)), ten


def test_tinh_khoa_chi_lay_theo_thu_tu_khoa_ghi_roi_khoa_chat():
    """Không có `with self._khoa_chat(...)` chứa `with self._can_khoa_ghi()`/`self._khoa_ghi` bên trong (đảo thứ tự)."""
    for ham in [n for n in _LOP.body if isinstance(n, ast.FunctionDef)]:
        for w in [x for x in ast.walk(ham) if isinstance(x, ast.With) and _la_with_khoa_chat(x)]:
            for x in ast.walk(ast.Module(body=w.body, type_ignores=[])):
                if isinstance(x, ast.With):
                    for i in x.items:
                        assert not ({"_can_khoa_ghi", "_khoa_ghi"} & _ten_goi(i.context_expr)), ham.name


# ================================================================ PhienSong THẬT + script giả
def _script_gia(tmp_path: Path, kich_ban: str) -> Path:
    f = tmp_path / "gia_claude.py"
    f.write_text(
        "import sys, json, time\n"
        "def out(o):\n"
        "    sys.stdout.write(json.dumps(o) + '\\n'); sys.stdout.flush()\n"
        "out({'type':'system','subtype':'init','session_id':'11111111-1111-4111-8111-111111111111','tools':['Read','Glob','Grep']})\n"
        + kich_ban, encoding="utf-8")
    return f


def _tien_trinh_that(script: Path, ghi_argv: list):
    def tao(ch, td, che):
        ghi_argv.append(ch.argv)
        ch2 = ps.CauHinhPhien(argv=[sys.executable, "-u", str(script)], cwd=ch.cwd, env={**__import__("os").environ},
                              file_log=ch.file_log, file_jsonl=ch.file_jsonl, im_lang_s=0.1, cho_thoat_s=5.0)
        return ps.PhienSong(ch2, td, che)

    return tao


def test_phien_song_that_tra_loi_roi_dong(mk, tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "NHIP_S", 0.05)
    script = _script_gia(tmp_path, (
        "tong = 0.0\n"
        "for dong in sys.stdin:\n"
        "    tong += 0.2\n"
        "    out({'type':'assistant','message':{'id':'m'+str(tong),'content':[{'type':'text','text':'ok '+dong[:20]}]}})\n"
        "    out({'type':'result','subtype':'success','is_error':False,'total_cost_usd':tong,'num_turns':1,'result':'ok','session_id':'s'})\n"
    ))
    e = mk()
    argv = []
    e.qc._chay_tien_trinh = _tien_trinh_that(script, argv)
    ma = e.chat()
    e.gui(ma, "một")
    e.gui(ma, "hai")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi", "da_tra_loi"], 20, "hai lượt chưa xong")
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == pytest.approx(0.4)
    ag = [t for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "agent" and t["loai"] == "van_ban"]
    assert len(ag) == 2
    assert e.qc.dong_cuoc_chat(ma) is True
    e.nghi(ma, 20)
    assert e.kv.lay(e.guong[0])["trang_thai"] == "xong" and e.kc.doc_pid(ma) == (None, None)
    assert e.cc(ma)["phien_da_tao"] == 1


def test_phien_song_that_open_loi_file_log(mk, tmp_path, monkeypatch):
    """`open(file_log)` ném OSError (thư mục log là một FILE): phiên kết thúc `loi_spawn`, tin → loi, không treo."""
    script = _script_gia(tmp_path, "time.sleep(30)\n")
    e = mk()
    argv = []
    goc = _tien_trinh_that(script, argv)
    chan = tmp_path / "chan"
    chan.write_text("x")

    def tao(ch, td, che):
        ch2 = ps.CauHinhPhien(argv=ch.argv, cwd=ch.cwd, env=ch.env, file_log=chan / "x.log", file_jsonl=chan / "x.jsonl",
                              im_lang_s=0.1, cho_thoat_s=5.0)
        return ps.PhienSong(ch2, td, che)

    e.qc._chay_tien_trinh = tao
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma, 20)
    assert e.tt_tin(ma) == ["loi"] and e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    assert goc is not None


def lam_mt(tmp: Path, **kw) -> MoiTruong:
    """Chép từ tools/test_runner_vong_lap.py (không import chéo giữa hai file test, phiếu DA-A1 (q2))."""
    for d in ("goc", "repo", "scripts", "radar", "sp", "data"):
        (tmp / d).mkdir(exist_ok=True)
    gt = dict(gocs=[tmp / "goc"], repo_kho=tmp / "repo", thu_muc_scripts=tmp / "scripts", python_poster=Path(sys.executable),
              claude_exe=Path(sys.executable), agy_exe=Path(sys.executable), thu_muc_radar=tmp / "radar",
              thu_muc_sp=tmp / "sp", thu_muc_du_lieu=tmp / "data", cong_song=lambda c: True,
              chan_doan_kho=lambda r: None, ffmpeg_ngoai=lambda: False, thoi_luong_media=lambda p: 1.0,
              bay_gio=lambda: datetime.now(MUI_GIO_VN))
    gt.update(kw)
    return MoiTruong(**gt)


class _ChatThat:
    """q2: gương `doi_ai_chat` + cuộc chat + tiến trình con THẬT (sleep 60) ghi đúng như `_sinh_phien_k`/`khi_bat_dau`."""

    def __init__(self, e: "Env", tmp_path: Path, trang_thai: str) -> None:
        import subprocess

        import psutil
        self.e, self.tmp = e, tmp_path
        self.ma = e.chat()
        g = e.kv.tao("doi_ai_chat", AGENT, {"agent": AGENT, "cuoc_chat": self.ma}, "nhe", "dang_chay", "doi_ai")
        self.gid = g["id"]
        self.con = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.pid = self.con.pid
        self.tl = psutil.Process(self.pid).create_time()
        e.kv.ghi_tien_trinh(self.gid, self.pid, self.tl)
        e.kc.dat_guong(self.ma, self.gid)
        e.kc.dat_trang_thai(self.ma, trang_thai)
        e.kc.ghi_pid(self.ma, self.pid, self.tl)
        s1 = e.kc.them_tin(self.ma, "chu", "van_ban", "a", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "m1")
        e.kc.dat_trang_thai_tin(self.ma, s1, ["cho_tra_loi"], "da_gui")
        e.kc.them_tin(self.ma, "chu", "van_ban", "b", {"boi": BOI, "trang_thai": "cho_tra_loi"}, "m2")

    def bo_chay(self, ten: str = "bo"):
        from runner import vong_lap as vl
        thu = self.tmp / ten
        thu.mkdir(exist_ok=True)
        return vl.BoChay(self.e.kv, lam_mt(thu), dict(self.e.hm), thu / "data" / "log", lambda x: x)

    def don(self) -> None:
        if self.con.poll() is None:
            self.con.kill()
        self.con.wait(10)


@pytest.mark.parametrize("trang_thai", ["dang_chay", "dang_dong"])
def test_q2_khoi_phuc_voi_bo_chay_that_con_song(mk, tmp_path, monkeypatch, trang_thai):
    """(q2, KhoViec + BoChay.khoi_dong THẬT): `giet_cay`→False để D6 vào nhánh `con_song`. Chứng minh gương KHÔNG còn dùng
    được (pid None) nhưng `cuoc_chat.pid` còn đọc được; `khoi_phuc` → `dang_dong` + khoá, không `Popen`, `mo_khoa` → `rang`."""
    from runner import vong_lap as vl
    e = mk()
    c = _ChatThat(e, tmp_path, trang_thai)
    try:
        monkeypatch.setattr(vl.tt, "giet_cay", lambda pid, tl: False)
        kq = c.bo_chay().khoi_dong()
        assert kq["con_song"] == [c.pid]
        g = e.kv.lay(c.gid)
        assert g["trang_thai"] == "loi" and g["pid"] is None                  # nguồn pid cũ (gương) đã bị D6 xoá
        assert e.kc.doc_pid(c.ma) == (c.pid, c.tl)                            # nguồn pid mới còn
        e.qc.khoi_phuc(con_song_pid=kq["con_song"])
        cc = e.cc(c.ma)
        assert cc["trang_thai"] == "dang_dong" and cc["trang_thai"] != "dang_chay" and cc["khoa_ly_do"] == "con_song"
        assert e.tt_tin(c.ma) == ["loi", "loi"]
        assert e.kv.lay(c.gid)["chi_phi_usd"] == pytest.approx(0.25 * HAN_MUC_TRAN["doi_ai_usd_phien"])
        with pytest.raises(dc.CuocChatBiKhoa) as ex:
            e.gui(c.ma, "y")
        assert ex.value.ma == "khoa_con_song"
        assert e.phien == []                                                  # KHÔNG --resume cùng session_id
        assert e.qc.mo_khoa(c.ma) is True
        assert e.cc(c.ma)["trang_thai"] == "rang" and e.kc.doc_pid(c.ma) == (None, None)
        e.gui(c.ma, "sau khi mở khoá")
        assert e.cho_phien().tin == ["sau khi mở khoá"]
    finally:
        c.don()


def test_q2_doi_chung_giet_duoc_thi_rang_khong_khoa(mk, tmp_path):
    """Đối chứng: KHÔNG patch `giet_cay` (D6 giết thật được) → `con_song == []` → `khoi_phuc` đặt `rang`, xoá pid, không khoá."""
    e = mk()
    c = _ChatThat(e, tmp_path, "dang_chay")
    try:
        kq = c.bo_chay().khoi_dong()
        assert kq["con_song"] == []
        c.con.wait(20)                                                        # D6 đã giết cây tiến trình
        e.qc.khoi_phuc(con_song_pid=kq["con_song"])
        cc = e.cc(c.ma)
        assert cc["trang_thai"] == "rang" and cc["khoa_ly_do"] is None and e.kc.doc_pid(c.ma) == (None, None)
        assert e.tt_tin(c.ma) == ["loi", "loi"] and e.phien == []
    finally:
        c.don()


def test_q2_khoi_dong_lai_lan_hai_van_giu_khoa(mk, tmp_path, monkeypatch):
    """Sau ca `con_song` (chưa `mo_khoa`): tạo `BoChay` MỚI + `khoi_dong()` + `khoi_phuc(con_song_pid=[])` → VẪN `dang_dong` + cờ."""
    from runner import vong_lap as vl
    e = mk()
    c = _ChatThat(e, tmp_path, "dang_chay")
    try:
        monkeypatch.setattr(vl.tt, "giet_cay", lambda pid, tl: False)
        kq = c.bo_chay("bo1").khoi_dong()
        e.qc.khoi_phuc(con_song_pid=kq["con_song"])
        kq2 = c.bo_chay("bo2").khoi_dong()
        assert kq2["con_song"] == []                                          # gương đã đóng: D6 lần này không báo nữa
        e.qc.khoi_phuc(con_song_pid=kq2["con_song"])
        cc = e.cc(c.ma)
        assert cc["trang_thai"] == "dang_dong" and cc["khoa_ly_do"] == "con_song" and cc["pid"] == c.pid
        assert e.phien == []
    finally:
        c.don()


def test_q2_tap_co_soat_cong_cu_va_con_song(mk, tmp_path, monkeypatch):
    """Tập cờ: cuộc chat đã mang `soat_cong_cu` rồi `khoi_phuc` thêm `con_song` → CẢ HAI, 409 `khoa_con_song`; `mo_khoa` xoá cả hai."""
    from runner import vong_lap as vl
    e = mk()
    c = _ChatThat(e, tmp_path, "dang_chay")
    try:
        e.kc.dat_khoa(c.ma, "soat_cong_cu")
        monkeypatch.setattr(vl.tt, "giet_cay", lambda pid, tl: False)
        kq = c.bo_chay().khoi_dong()
        e.qc.khoi_phuc(con_song_pid=kq["con_song"])
        assert set(e.cc(c.ma)["khoa_ly_do"].split(",")) == {"con_song", "soat_cong_cu"}
        with pytest.raises(dc.CuocChatBiKhoa) as ex:
            e.gui(c.ma, "y")
        assert ex.value.ma == "khoa_con_song"
        assert e.qc.mo_khoa(c.ma) is True
        assert e.cc(c.ma)["khoa_ly_do"] is None and e.cc(c.ma)["trang_thai"] == "rang"
    finally:
        c.don()


def test_trung_viec_pid_chet_thi_va_va_mo_duoc(mk, monkeypatch):
    """Gương cũ của cùng agent có pid ĐÃ CHẾT (không ai đóng) → vá `loi` và mở được phiên mới (thử lại ĐÚNG một lần)."""
    monkeypatch.setattr(dc, "tien_trinh_con_song", lambda pid, tl=None: False)
    e = mk()
    m1 = e.chat()
    e.gui(m1, "một")
    e.cho_phien()
    m2 = e.chat()
    e.gui(m2, "hai")
    fp2 = e.cho_phien(1)
    assert fp2.tin == ["hai"] and e.kv.lay(e.guong[0])["trang_thai"] == "loi"


# ================================================================ P2-4: lỗi DB ở pha 1 / 2(b) không làm cuộc chat kẹt
def _gay_loi_db(e, ten, bat, theo=None, chi_luong_chat=True):
    """`KhoDoiAi.<ten>` ném `sqlite3.OperationalError` khi `bat` được đặt (và, mặc định, chỉ ở LUỒNG cuộc chat `chat-*`,
    để `gui_tin` của test vẫn chạy). `theo(args, kw)` thu hẹp thêm điều kiện."""
    goc = getattr(e.kc, ten)

    def f(*a, **kw):
        if (bat.is_set() and (not chi_luong_chat or threading.current_thread().name.startswith("chat-"))
                and (theo is None or theo(a, kw))):
            raise sqlite3.OperationalError("database is locked (giả)")
        return goc(*a, **kw)

    setattr(e.kc, ten, f)


def _sau_loi_van_gui_duoc(e, ma, bat, n_phien_truoc):
    """Sau lỗi: cuộc chat KHÔNG kẹt: gương không còn `dang_chay`, không còn phiên, gửi tin mới được phục vụ."""
    assert e.qc.so_phien_song() == 0
    assert not [v for v in e.kv.ds(["dang_chay"], gioi_han=100) if v["loai"] == "doi_ai_chat"]
    assert e.cc(ma)["trang_thai"] == "rang"
    assert not [x for x in e.tt_tin(ma) if x in ("da_gui", "cho_tra_loi")]        # không tin kẹt chặn hàng đợi
    bat.clear()
    e.gui(ma, "mới")
    assert e.cho_phien(n_phien_truoc).tin == ["mới"]
    assert e.cc(ma)["trang_thai"] == "dang_chay"


@pytest.mark.parametrize("ten", ["huy_tin_cho", "doc_cuoc_chat"])
def test_loi_db_o_pha_1_khong_ket_cuoc_chat_vinh_vien(mk, ten):
    """`_khi_ket_thuc` pha 1 ném `sqlite3.OperationalError` ở `huy_tin_cho`/`doc_cuoc_chat` (nhánh `loi_spawn` gọi cả hai)."""
    e = mk(kich_ban=[lambda fp: None])
    ma = e.chat()
    bat = threading.Event()
    bat.set()
    _gay_loi_db(e, ten, bat)
    e.gui(ma, "một")
    e.nghi(ma, 15)
    assert e.canh_bao and any("pha 1" in c or "pha 2" in c or "dọn" in c for c in e.canh_bao)
    assert e.kv.lay(e.guong[0])["trang_thai"] == "loi"
    _sau_loi_van_gui_duoc(e, ma, bat, len(e.phien))


def test_loi_db_cas_dang_dong_van_dong_phien_va_ve_rang(mk):
    """CAS `dang_chay → dang_dong` ném (cả ở `_dong_phien_k` lẫn pha 1): tiến trình VẪN bị đóng (không treo), cuộc chat không
    kẹt `dang_chay` (pha 2(b) cứu về `rang`)."""
    e = mk(hm={"doi_ai_ranh_dong_s": 0.2}, kich_ban=[kb_dap()])
    ma = e.chat()
    bat = threading.Event()
    bat.set()
    _gay_loi_db(e, "dat_trang_thai_cas", bat, theo=lambda a, kw: a[1] == ["dang_chay"] and a[2] == "dang_dong")
    e.gui(ma, "một")
    e.nghi(ma, 15)
    assert e.phien[0].da_dong.is_set()
    assert e.canh_bao
    _sau_loi_van_gui_duoc(e, ma, bat, len(e.phien))


@pytest.mark.parametrize("co_tin_xen", [False, True])
def test_loi_db_o_pha_2b_ve_rang_ghi_canh_bao(mk, monkeypatch, co_tin_xen):
    """Pha 2(b) ném (`doc_cuoc_chat` lỗi): tối thiểu về `rang`, ghi `canh_bao` + log, tin chờ → `loi` có thông báo."""
    e = mk()
    bat = threading.Event()
    _gay_loi_db(e, "doc_cuoc_chat", bat)
    goc = e.qc._pha2b_k

    def pha2b(p):
        bat.set()
        try:
            return goc(p)
        finally:
            bat.clear()

    monkeypatch.setattr(e.qc, "_pha2b_k", pha2b)
    ma, chan = _vao_khe(e, monkeypatch, "ranh")
    if co_tin_xen:
        e.gui(ma, "xen")
    chan.set()
    e.nghi(ma, 15)
    assert any("pha 2(b)" in c for c in e.canh_bao)
    evs = [t["noi_dung"] for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    if co_tin_xen:
        assert e.tt_tin(ma)[-1] == "loi" and any("lỗi khi mở lại phiên" in x for x in evs)
    assert len(e.phien) == 1
    _sau_loi_van_gui_duoc(e, ma, bat, len(e.phien))


# ================================================================ P2-5: `_sinh_phien_k` hoàn tác khi lỗi giữa chừng
DIEM_LOI_SINH = ["dat_guong", "dat_trang_thai", "constructor_tien_trinh", "gui_tiep_k", "phien_gui", "luong_start"]


@pytest.mark.parametrize("diem", DIEM_LOI_SINH)
def test_sinh_phien_loi_giua_chung_hoan_tac(mk, monkeypatch, diem):
    e = mk()
    ma = e.chat()
    bat = threading.Event()
    bat.set()
    if diem == "dat_guong":
        _gay_loi_db(e, "dat_guong", bat, theo=lambda a, kw: a[1] is not None, chi_luong_chat=False)
    elif diem == "dat_trang_thai":
        _gay_loi_db(e, "dat_trang_thai", bat, theo=lambda a, kw: a[1] == "dang_chay", chi_luong_chat=False)
    elif diem == "constructor_tien_trinh":
        goc = e._tao_phien

        def ctor(ch, td, che):
            if bat.is_set():
                raise RuntimeError("constructor lỗi (giả)")
            return goc(ch, td, che)

        e.qc._chay_tien_trinh = ctor
    elif diem == "gui_tiep_k":
        goc_g = e.qc._gui_tiep_k

        def gui_tiep(m):
            if bat.is_set():
                raise RuntimeError("_gui_tiep_k lỗi (giả)")
            return goc_g(m)

        monkeypatch.setattr(e.qc, "_gui_tiep_k", gui_tiep)
    elif diem == "phien_gui":
        goc_p = FakePhien.gui

        def gui_loi(self, text, ma_cau_hoi=None):
            if bat.is_set():
                raise OSError("ghi stdin lỗi (giả)")
            return goc_p(self, text, ma_cau_hoi)

        monkeypatch.setattr(FakePhien, "gui", gui_loi)
    else:
        class LuongHong(threading.Thread):
            def start(self):
                if bat.is_set() and self.name.startswith("chat-"):
                    raise RuntimeError("can't start new thread (giả)")
                return super().start()

        monkeypatch.setattr(dc, "threading", SimpleNamespace(Thread=LuongHong, Lock=threading.Lock, RLock=threading.RLock,
                                                             Event=threading.Event))
    kq = e.gui(ma, "một")                                                  # gui_tin KHÔNG ném: tin đã nhận (202) rồi mới sinh
    assert kq["dup"] is False
    assert e.tt_tin(ma) == ["loi"]
    cc = e.cc(ma)
    assert cc["trang_thai"] == "rang" and cc["guong_id"] is None and e.qc.so_phien_song() == 0
    assert e.guong and e.kv.lay(e.guong[0])["trang_thai"] == "loi"          # gương đóng `loi`: không kẹt `dang_chay`
    evs = [t["noi_dung"] for t in e.kc.doc_tin(ma, 0, 1 << 30) if t["vai"] == "he_thong"]
    assert any("không mở được phiên chat" in x for x in evs)
    bat.clear()
    e.gui(ma, "mới")                                                       # không TrungViec: gương cũ đã đóng
    assert e.cho_phien(len(e.phien) - 1).tin == ["mới"]
    assert e.tt_tin(ma)[-1] == "da_gui"


def test_hoan_tac_sinh_guong_da_huy_thi_log_info(mk, caplog):
    """P3-4: gương đã bị chủ Huỷ trước khi hoàn tác → CAS từ chối (`SaiTrangThai`) và để lại DẤU VẾT `log.info`."""
    e = mk()
    ma = e.chat()

    def ctor(ch, td, che):
        _huy_o_viec(e, e.guong[0])
        raise RuntimeError("constructor lỗi (giả)")

    e.qc._chay_tien_trinh = ctor
    with caplog.at_level(logging.INFO, logger="kho_runner.doi_ai_chat"):
        e.gui(ma, "một")
    assert any(r.levelno == logging.INFO and "đã đóng/huỷ trước khi hoàn tác" in r.getMessage() for r in caplog.records)
    assert e.kv.lay(e.guong[0])["trang_thai"] == "huy" and e.tt_tin(ma) == ["loi"] and e.cc(ma)["trang_thai"] == "rang"


# ================================================================ P2-6: đề xuất việc CHỈ cho quyền giao việc (§7.1)
VAN_BAN_DE_XUAT = ("Tôi đề xuất:\nĐỀ_XUẤT_VIỆC: phan_tich_uid\nTHAM_SỐ: {\"uid\": \"7495500123456789012\"}\n"
                   "LÝ_DO: cần số liệu\n")


def _dem_de_xuat(e, ma):
    kn = sqlite3.connect(str(e.tmp / "doi_ai.db"))
    try:
        return kn.execute("SELECT COUNT(*) FROM de_xuat WHERE cuoc_chat=?", (ma,)).fetchone()[0]
    finally:
        kn.close()


@pytest.mark.parametrize("agent,nhom,quyen,co_the", [
    ("culiapp-architect", "culiapp", 1, False),          # quyền chỉ đọc: KHÔNG thẻ dù khối hợp lệ
    ("truong-phong-culiapp", "culiapp", None, False),     # trưởng phòng ảo culiapp = chỉ đọc
    (AGENT, "aff", 2, True),                              # giao việc: có thẻ
])
def test_de_xuat_viec_chi_o_quyen_giao_viec(mk, agent, nhom, quyen, co_the):
    def kb(fp):
        fp.su_kien(sk_init())
        while fp.tin_moi() is None:
            time.sleep(0.01)
        fp.su_kien(sk_asst(text=VAN_BAN_DE_XUAT))
        fp.su_kien(sk_result(0.1))
        fp.cho_dong()

    db = [] if quyen is None else [{"ma": agent, "nhom": nhom, "quyen": quyen, "ten_hien": agent}]
    e = mk(kich_ban=[kb], danh_ba=db)
    ma = e.chat(agent)
    e.gui(ma, "gợi ý đi")
    doi(lambda: e.tt_tin(ma) == ["da_tra_loi"], 10, "chưa có result")
    tin = e.kc.doc_tin(ma, 0, 1 << 30)
    assert [t for t in tin if t["vai"] == "agent" and t["loai"] == "van_ban"], "tin văn bản của agent vẫn phải được lưu"
    the = [t for t in tin if t["loai"] == "de_xuat_viec"]
    if co_the:
        assert len(the) == 1 and _dem_de_xuat(e, ma) == 1
    else:
        assert the == [] and _dem_de_xuat(e, ma) == 0


# ================================================================ P3
def test_loi_luot_roi_chet_truoc_nhip_chi_phi_chi_tinh_mot_lan(mk):
    """P3-1: `result` lỗi (chi phí thật 0,3 USD đã cộng) rồi tiến trình chết TRƯỚC khi nhịp kịp xử `loi_luot`: tin sang `loi`
    ngay ở `_xu_ly_result`, pha 1 KHÔNG coi là `crash`/phiên bị ngắt và KHÔNG cộng thêm ước lượng lần hai."""
    def kb(fp):
        while fp.tin_moi() is None:
            time.sleep(0.005)
        fp.su_kien(sk_init())
        fp.su_kien(sk_asst(text="x"))
        fp.su_kien(sk_result(0.3, loi=True))
        time.sleep(0.8)                          # sống > NGUONG_SOM_S (0,5) nhưng không `nhip()`: nếu tin còn `da_gui` thì bị cộng ước lượng

    e = mk(kich_ban=[kb])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma, 15)
    g = e.kv.lay(e.guong[0])
    assert g["chi_phi_usd"] == pytest.approx(0.3)                         # chỉ chi phí THẬT, không + 0,25 × doi_ai_usd_phien
    assert e.tt_tin(ma) == ["loi"] and g["trang_thai"] == "loi"
    assert e.qc._tc(ma).dem_that_bai == 1                                 # vẫn tính một lần lỗi API
    kqg = g["ket_qua"] if isinstance(g["ket_qua"], dict) else json.loads(g["ket_qua"])
    assert kqg["nguyen_nhan"] == "loi_api"


def test_loi_luot_nhip_xu_ly_kip_van_dung_mot_lan_cong(mk):
    """Đường cũ (nhịp kịp xử `loi_luot`): vẫn đúng MỘT lần chi phí thật, tin `loi`, `dem_that_bai` = 1 (không đếm hai lần)."""
    e = mk(kich_ban=[kb_dap(loi=True), kb_cho])
    ma = e.chat()
    e.gui(ma, "một")
    e.nghi(ma, 15)
    assert e.kv.lay(e.guong[0])["chi_phi_usd"] == pytest.approx(0.1)
    assert e.tt_tin(ma) == ["loi"] and e.qc._tc(ma).dem_that_bai == 1


def test_kiem_de_xuat_loi_la_khong_bi_nuot_im(monkeypatch, caplog):
    """P3-2: `ThamSoLoi` → xử riêng (thiếu → giữ thẻ, sai → None); lỗi KHÁC → `log.exception` rồi None."""
    class LoaiHong:
        tham_so = [{"ten": "uid", "bat_buoc": True}]

        def kiem_tham_so(self, ts, mt):
            raise RuntimeError("hỏng bất ngờ")

    class LoaiThamSoLoi(LoaiHong):
        def kiem_tham_so(self, ts, mt):
            raise ThamSoLoi("thiếu uid")

    monkeypatch.setattr(dc, "lay_loai", lambda ma, dot: LoaiHong())
    with caplog.at_level(logging.ERROR, logger="kho_runner.doi_ai_chat"):
        assert dc._kiem_de_xuat("phan_tich_uid", {"uid": "1"}) is None
    ban_ghi = [r for r in caplog.records if r.exc_info and isinstance(r.exc_info[1], RuntimeError)]
    assert ban_ghi, "lỗi lạ phải được log.exception, không nuốt im"
    monkeypatch.setattr(dc, "lay_loai", lambda ma, dot: LoaiThamSoLoi())
    assert dc._kiem_de_xuat("phan_tich_uid", {}) == {"tham_so": {}, "khoa_bo": ["uid"]}     # ThamSoLoi vì thiếu → giữ thẻ
    assert dc._kiem_de_xuat("phan_tich_uid", {"uid": "1"}) is None                           # ThamSoLoi nhưng không thiếu → bỏ
