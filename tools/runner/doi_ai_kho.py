"""Kho dữ liệu của Đội AI (`doi_ai.db`, SQLite WAL, mở lười sau mutex) — DA-B2.

Chỉ dùng stdlib. KHÔNG import module `doi_ai_*` khác, `kho_viec`, `han_muc`, `danh_muc`.
Mọi ghi nằm trong giao dịch `BEGIN IMMEDIATE`; mọi truy cập dùng chung MỘT kết nối
sau một mutex nên CAS ở đây là nguyên tử giữa các luồng.
"""
from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Iterator

log = logging.getLogger("doi_ai_kho")

TRAN_TIN_MOI_CUOC_CHAT = 200          # §5.3: giữ tối đa 200 tin/cuộc chat, cắt từ cũ lúc mở
MUI_GIO_VN_GIAY = 7 * 3600
TRANG_THAI_CHAT = frozenset({"rang", "dang_chay", "dang_dong"})
TRANG_THAI_TIN = frozenset({"cho_tra_loi", "da_gui", "da_tra_loi", "huy", "loi", "het_han"})
VAI_HOP_LE = frozenset({"chu", "agent", "he_thong"})
LOAI_TIN_HOP_LE = frozenset({"van_ban", "de_xuat_viec", "loi", "ket_thuc"})
MA_KHOA_HOP_LE = frozenset({"soat_cong_cu", "con_song"})

_COT_THEM_CUOC_CHAT = (
    ("khoa_ly_do", "TEXT"),
    ("pid", "INTEGER"),
    ("pid_tao_luc", "REAL"),
    ("guong_id", "TEXT"),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cuoc_chat(
    ma TEXT PRIMARY KEY, agent TEXT, mo_hinh TEXT, session_id TEXT,
    phien_da_tao INTEGER NOT NULL DEFAULT 0, tao_luc REAL, cuoi_luc REAL,
    trang_thai TEXT NOT NULL DEFAULT 'rang',
    khoa_ly_do TEXT, pid INTEGER, pid_tao_luc REAL, guong_id TEXT
);
CREATE TABLE IF NOT EXISTS tin(
    cuoc_chat TEXT NOT NULL, stt INTEGER NOT NULL, ma_bam TEXT, vai TEXT, loai TEXT,
    noi_dung TEXT, thong_tin TEXT, luc REAL,
    PRIMARY KEY(cuoc_chat, stt),
    UNIQUE(cuoc_chat, ma_bam)
);
CREATE TABLE IF NOT EXISTS cau_hinh_agent(
    agent TEXT PRIMARY KEY, mo_hinh TEXT, doi_luc REAL
);
CREATE TABLE IF NOT EXISTS de_xuat(
    cuoc_chat TEXT, stt INTEGER, loai_viec TEXT, tham_so TEXT, ly_do TEXT
);
CREATE INDEX IF NOT EXISTS ix_cuoc_chat_agent ON cuoc_chat(agent, tao_luc);
CREATE INDEX IF NOT EXISTS ix_tin_luc ON tin(vai, luc);
"""


class TrungMaBam(Exception):
    """`them_tin` gặp `UNIQUE(cuoc_chat, ma_bam)`: tin này đã được ghi trước đó."""


def _chuan_khoa(tap: set[str]) -> str | None:
    return ",".join(sorted(tap)) if tap else None


def _tach_khoa(chuoi: str | None) -> set[str]:
    return {m for m in (chuoi or "").split(",") if m}


def _json_dict(chuoi: str | None) -> dict:
    if not chuoi:
        return {}
    try:
        gia_tri = json.loads(chuoi)
    except ValueError:
        log.error("thong_tin hỏng, coi như rỗng: %.80r", chuoi)
        return {}
    return gia_tri if isinstance(gia_tri, dict) else {}


class KhoDoiAi:
    def __init__(self, duong_dan: str) -> None:
        self._duong_dan = str(duong_dan)
        self._mutex = threading.RLock()
        self._kn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ kết nối
    def _ket_noi(self) -> sqlite3.Connection:
        """Mở lười. PHẢI gọi khi đang giữ `_mutex`."""
        if self._kn is None:
            kn = sqlite3.connect(self._duong_dan, timeout=10.0,
                                 isolation_level=None, check_same_thread=False)
            try:
                kn.row_factory = sqlite3.Row
                kn.execute("PRAGMA busy_timeout=10000")
                self._bat_wal(kn)
                kn.execute("PRAGMA synchronous=NORMAL")
                self._khoi_tao(kn)
            except Exception:
                kn.close()
                raise
            self._kn = kn
        return self._kn

    @staticmethod
    def _bat_wal(kn: sqlite3.Connection) -> None:
        """`PRAGMA journal_mode=WAL` trên DB chưa WAL bị SQLITE_BUSY ngay khi có kết nối khác mở đồng thời
        (busy_timeout không áp dụng cho lần đổi chế độ): thử lại có backoff tới ~10s."""
        han = time.monotonic() + 10.0
        cho = 0.01
        while True:
            try:
                dong = kn.execute("PRAGMA journal_mode=WAL").fetchone()
                che_do = str(dong[0]).lower() if dong else ""
                if che_do != "wal":
                    # ổ mạng/tmpfs có thể không hỗ trợ WAL: không ném, vẫn chạy được nhưng báo để biết
                    log.warning("PRAGMA journal_mode=WAL trả %r (không phải 'wal'): DB chạy chế độ journal khác", che_do)
                return
            except sqlite3.OperationalError as e:
                if "locked" not in str(e).lower() or time.monotonic() >= han:
                    raise
                time.sleep(cho)
                cho = min(cho * 2, 0.2)

    def _khoi_tao(self, kn: sqlite3.Connection) -> None:
        kn.executescript(_SCHEMA)
        co = {r["name"] for r in kn.execute("PRAGMA table_info(cuoc_chat)")}
        for ten, kieu in _COT_THEM_CUOC_CHAT:
            if ten in co:
                continue
            try:
                kn.execute(f"ALTER TABLE cuoc_chat ADD COLUMN {ten} {kieu}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        self._don_tin_cu(kn)

    @staticmethod
    def _don_tin_cu(kn: sqlite3.Connection) -> None:
        kn.execute("BEGIN IMMEDIATE")
        try:
            # Chỉ cắt tin agent/hệ thống; tin vai='chu' KHÔNG bao giờ bị cắt để `dem_tin_chu_ngay` và
            # `tra_ma_bam` (chống trùng) không hụt sau khi mở lại.
            kn.execute(
                "DELETE FROM tin WHERE vai != 'chu' AND stt <= (SELECT MAX(t2.stt) FROM tin t2 "
                "WHERE t2.cuoc_chat = tin.cuoc_chat) - ?", (TRAN_TIN_MOI_CUOC_CHAT,))
            kn.execute("COMMIT")
        except BaseException:
            kn.execute("ROLLBACK")
            raise

    @contextmanager
    def _doc(self) -> Iterator[sqlite3.Connection]:
        with self._mutex:
            yield self._ket_noi()

    @contextmanager
    def _ghi(self) -> Iterator[sqlite3.Connection]:
        with self._mutex:
            kn = self._ket_noi()
            kn.execute("BEGIN IMMEDIATE")
            try:
                yield kn
            except BaseException:
                try:
                    kn.execute("ROLLBACK")
                except sqlite3.Error:
                    # không che lỗi gốc của khối `with`: log rồi để `raise` bên dưới ném lỗi gốc
                    log.exception("ROLLBACK sau lỗi giao dịch cũng lỗi")
                raise
            try:
                kn.execute("COMMIT")
            except BaseException:
                # COMMIT lỗi (đĩa đầy, lock...): đóng giao dịch, không để treo kết nối dùng chung
                try:
                    kn.execute("ROLLBACK")
                except sqlite3.Error:
                    log.exception("ROLLBACK sau COMMIT lỗi cũng lỗi")
                raise

    def dong_ket_noi(self) -> None:
        with self._mutex:
            kn, self._kn = self._kn, None
            if kn is not None:
                kn.close()

    # --------------------------------------------------------------- cuộc chat
    def tao_cuoc_chat(self, agent: str, mo_hinh: str) -> str:
        ma = secrets.token_hex(8)
        bay_gio = time.time()
        with self._ghi() as kn:
            kn.execute(
                "INSERT INTO cuoc_chat(ma, agent, mo_hinh, session_id, phien_da_tao, "
                "tao_luc, cuoi_luc, trang_thai) VALUES(?,?,?,NULL,0,?,?, 'rang')",
                (ma, agent, mo_hinh, bay_gio, bay_gio))
        return ma

    @staticmethod
    def _dong_chat(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["phien_da_tao"] = int(d.get("phien_da_tao") or 0)
        return d

    def doc_cuoc_chat(self, ma: str) -> dict | None:
        with self._doc() as kn:
            r = kn.execute("SELECT * FROM cuoc_chat WHERE ma=?", (ma,)).fetchone()
        return self._dong_chat(r) if r else None

    def cuoc_chat_gan_nhat(self, agent: str) -> dict | None:
        with self._doc() as kn:
            r = kn.execute("SELECT * FROM cuoc_chat WHERE agent=? "
                           "ORDER BY tao_luc DESC, rowid DESC LIMIT 1", (agent,)).fetchone()
        return self._dong_chat(r) if r else None

    def dat_trang_thai(self, ma: str, trang_thai: str) -> None:
        if trang_thai not in TRANG_THAI_CHAT:
            raise ValueError(f"trạng thái cuộc chat không hợp lệ: {trang_thai!r}")
        with self._ghi() as kn:
            kn.execute("UPDATE cuoc_chat SET trang_thai=? WHERE ma=?", (trang_thai, ma))

    def dat_trang_thai_cas(self, ma: str, tu: list[str], den: str) -> bool:
        if den not in TRANG_THAI_CHAT:
            raise ValueError(f"trạng thái cuộc chat không hợp lệ: {den!r}")
        with self._ghi() as kn:
            r = kn.execute("SELECT trang_thai FROM cuoc_chat WHERE ma=?", (ma,)).fetchone()
            if r is None or r["trang_thai"] not in tu:
                return False
            kn.execute("UPDATE cuoc_chat SET trang_thai=? WHERE ma=?", (den, ma))
        return True

    def dat_phien(self, ma: str, session_id: str, da_tao: bool) -> None:
        with self._ghi() as kn:
            kn.execute("UPDATE cuoc_chat SET session_id=?, phien_da_tao=? WHERE ma=?",
                       (session_id, 1 if da_tao else 0, ma))

    def dat_guong(self, ma: str, guong_id: str | None) -> None:
        with self._ghi() as kn:
            kn.execute("UPDATE cuoc_chat SET guong_id=? WHERE ma=?", (guong_id, ma))

    def ghi_pid(self, ma: str, pid: int | None, pid_tao_luc: float | None) -> None:
        with self._ghi() as kn:
            kn.execute("UPDATE cuoc_chat SET pid=?, pid_tao_luc=? WHERE ma=?",
                       (pid, pid_tao_luc, ma))

    def doc_pid(self, ma: str) -> tuple[int | None, float | None]:
        with self._doc() as kn:
            r = kn.execute("SELECT pid, pid_tao_luc FROM cuoc_chat WHERE ma=?", (ma,)).fetchone()
        return (r["pid"], r["pid_tao_luc"]) if r else (None, None)

    def dat_khoa(self, ma: str, ly_do: str | None) -> None:
        if ly_do is not None and ly_do not in MA_KHOA_HOP_LE:
            raise ValueError(f"mã khoá không hợp lệ: {ly_do!r}")
        with self._ghi() as kn:
            if ly_do is None:
                kn.execute("UPDATE cuoc_chat SET khoa_ly_do=NULL WHERE ma=?", (ma,))
                return
            r = kn.execute("SELECT khoa_ly_do FROM cuoc_chat WHERE ma=?", (ma,)).fetchone()
            if r is None:
                return
            tap = _tach_khoa(r["khoa_ly_do"]) | {ly_do}
            kn.execute("UPDATE cuoc_chat SET khoa_ly_do=? WHERE ma=?", (_chuan_khoa(tap), ma))

    def mo_khoa(self, ma: str) -> str | None:
        with self._ghi() as kn:
            r = kn.execute("SELECT trang_thai, khoa_ly_do FROM cuoc_chat WHERE ma=?",
                           (ma,)).fetchone()
            if r is None or not _tach_khoa(r["khoa_ly_do"]):
                return None
            cu = r["khoa_ly_do"]
            if "con_song" in _tach_khoa(cu):
                if r["trang_thai"] == "dang_dong":
                    kn.execute("UPDATE cuoc_chat SET trang_thai='rang' WHERE ma=?", (ma,))
                elif r["trang_thai"] != "rang":
                    return None  # CAS thua: giữ nguyên mọi cờ
                kn.execute("UPDATE cuoc_chat SET khoa_ly_do=NULL, pid=NULL, pid_tao_luc=NULL "
                           "WHERE ma=?", (ma,))
            else:
                kn.execute("UPDATE cuoc_chat SET khoa_ly_do=NULL WHERE ma=?", (ma,))
        return cu

    def liet_ke_can_khoi_phuc(self) -> list[dict]:
        with self._doc() as kn:
            rows = kn.execute("SELECT * FROM cuoc_chat WHERE trang_thai IN "
                              "('dang_chay','dang_dong') ORDER BY tao_luc, rowid").fetchall()
        return [self._dong_chat(r) for r in rows]

    def dem_cuoc_chat_ngay(self, ngay_vn: str) -> int:
        with self._doc() as kn:
            r = kn.execute("SELECT COUNT(*) FROM cuoc_chat WHERE "
                           "date(tao_luc + ?, 'unixepoch') = ?",
                           (MUI_GIO_VN_GIAY, ngay_vn)).fetchone()
        return int(r[0])

    # --------------------------------------------------------------------- tin
    def them_tin(self, ma: str, vai: str, loai: str, noi_dung: str,
                 thong_tin: dict | None = None, ma_bam: str | None = None) -> int:
        if vai not in VAI_HOP_LE:
            raise ValueError(f"vai không hợp lệ: {vai!r}")
        if loai not in LOAI_TIN_HOP_LE:
            raise ValueError(f"loại tin không hợp lệ: {loai!r}")
        tt = json.dumps(thong_tin or {}, ensure_ascii=False)
        bay_gio = time.time()
        try:
            with self._ghi() as kn:
                if kn.execute("SELECT 1 FROM cuoc_chat WHERE ma=?", (ma,)).fetchone() is None:
                    raise ValueError(f"cuộc chat không tồn tại: {ma!r}")
                stt = int(kn.execute("SELECT COALESCE(MAX(stt),0)+1 FROM tin WHERE cuoc_chat=?",
                                     (ma,)).fetchone()[0])
                kn.execute("INSERT INTO tin(cuoc_chat, stt, ma_bam, vai, loai, noi_dung, "
                           "thong_tin, luc) VALUES(?,?,?,?,?,?,?,?)",
                           (ma, stt, ma_bam, vai, loai, noi_dung, tt, bay_gio))
                kn.execute("UPDATE cuoc_chat SET cuoi_luc=? WHERE ma=?", (bay_gio, ma))
        except sqlite3.IntegrityError as e:
            raise TrungMaBam(f"ma_bam đã có trong cuộc chat {ma}: {ma_bam!r}") from e
        return stt

    @staticmethod
    def _dong_tin(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["thong_tin"] = _json_dict(d.get("thong_tin"))
        return d

    def doc_tin(self, ma: str, tu: int = 0, toi_da_byte: int = 65536) -> list[dict]:
        """Tin có `stt` > `tu`, theo `stt` tăng dần, tổng kích thước JSON ≤ `toi_da_byte`.

        Tin ĐẦU luôn được trả dù tự nó vượt trần, nếu không poll sẽ kẹt mãi ở tin đó.
        """
        with self._doc() as kn:
            rows = kn.execute("SELECT * FROM tin WHERE cuoc_chat=? AND stt>? ORDER BY stt",
                              (ma, tu)).fetchall()
        kq: list[dict] = []
        tong = 0
        for r in rows:
            d = self._dong_tin(r)
            kich = len(json.dumps(d, ensure_ascii=False).encode("utf-8"))
            if kq and tong + kich > toi_da_byte:
                break
            kq.append(d)
            tong += kich
        return kq

    def tra_ma_bam(self, ma: str, ma_bam: str) -> dict | None:
        with self._doc() as kn:
            r = kn.execute("SELECT stt, thong_tin FROM tin WHERE cuoc_chat=? AND ma_bam=? "
                           "AND vai='chu'", (ma, ma_bam)).fetchone()
        if r is None:
            return None
        return {"stt": int(r["stt"]),
                "trang_thai": _json_dict(r["thong_tin"]).get("trang_thai", "")}

    def dem_tin_chu_ngay(self, ngay_vn: str) -> int:
        with self._doc() as kn:
            r = kn.execute("SELECT COUNT(*) FROM tin WHERE vai='chu' AND "
                           "date(luc + ?, 'unixepoch') = ?",
                           (MUI_GIO_VN_GIAY, ngay_vn)).fetchone()
        return int(r[0])

    # ---------------------------------------------------- trạng thái tin chủ
    def _tin_chu_theo_tt(self, kn: sqlite3.Connection, ma: str) -> list[tuple[sqlite3.Row, dict]]:
        rows = kn.execute("SELECT * FROM tin WHERE cuoc_chat=? AND vai='chu' ORDER BY stt",
                          (ma,)).fetchall()
        return [(r, _json_dict(r["thong_tin"])) for r in rows]

    def dem_tin_cho_tra_loi(self, ma: str) -> int:
        with self._doc() as kn:
            return sum(1 for _, tt in self._tin_chu_theo_tt(kn, ma)
                       if tt.get("trang_thai") == "cho_tra_loi")

    def tin_cho_gui_dau(self, ma: str) -> dict | None:
        with self._doc() as kn:
            tin = self._tin_chu_theo_tt(kn, ma)
        if any(tt.get("trang_thai") == "da_gui" for _, tt in tin):
            return None
        for r, tt in tin:
            if tt.get("trang_thai") == "cho_tra_loi":
                return self._dong_tin(r)
        return None

    def tin_dang_gui(self, ma: str) -> list[dict]:
        with self._doc() as kn:
            return [self._dong_tin(r) for r, tt in self._tin_chu_theo_tt(kn, ma)
                    if tt.get("trang_thai") == "da_gui"]

    @staticmethod
    def _kiem_trang_thai_tin(*gia_tri: str) -> None:
        for g in gia_tri:
            if g not in TRANG_THAI_TIN:
                raise ValueError(f"trạng thái tin không hợp lệ: {g!r}")

    @staticmethod
    def _ghi_tt_tin(kn: sqlite3.Connection, ma: str, stt: int, tt: dict,
                    den: str, ly_do: str | None, bay_gio: float) -> None:
        tt["trang_thai"] = den
        if den == "da_gui":
            tt["da_gui_luc"] = bay_gio
        if ly_do is not None:
            tt["ly_do"] = ly_do
        kn.execute("UPDATE tin SET thong_tin=? WHERE cuoc_chat=? AND stt=?",
                   (json.dumps(tt, ensure_ascii=False), ma, stt))

    def dat_trang_thai_tin(self, ma: str, stt: int, tu: list[str], den: str,
                           ly_do: str | None = None) -> bool:
        self._kiem_trang_thai_tin(den, *tu)
        bay_gio = time.time()
        with self._ghi() as kn:
            r = kn.execute("SELECT thong_tin FROM tin WHERE cuoc_chat=? AND stt=? AND vai='chu'",
                           (ma, stt)).fetchone()
            if r is None:
                return False
            tt = _json_dict(r["thong_tin"])
            if tt.get("trang_thai") not in tu:
                return False
            self._ghi_tt_tin(kn, ma, stt, tt, den, ly_do, bay_gio)
        return True

    def danh_dau_da_tra_loi(self, ma: str, den_stt: int) -> None:
        """Mọi tin chủ `da_gui` có `stt` ≤ `den_stt` → `da_tra_loi`."""
        bay_gio = time.time()
        with self._ghi() as kn:
            for r, tt in self._tin_chu_theo_tt(kn, ma):
                if r["stt"] <= den_stt and tt.get("trang_thai") == "da_gui":
                    self._ghi_tt_tin(kn, ma, r["stt"], tt, "da_tra_loi", None, bay_gio)

    def huy_tin_cho(self, ma: str, den: str, ly_do: str, gom_da_gui: bool = False) -> int:
        self._kiem_trang_thai_tin(den)
        tu = {"cho_tra_loi", "da_gui"} if gom_da_gui else {"cho_tra_loi"}
        bay_gio = time.time()
        dem = 0
        with self._ghi() as kn:
            for r, tt in self._tin_chu_theo_tt(kn, ma):
                if tt.get("trang_thai") in tu:
                    self._ghi_tt_tin(kn, ma, r["stt"], tt, den, ly_do, bay_gio)
                    dem += 1
        return dem

    def het_han_tin(self, ma: str, truoc_luc: float) -> int:
        bay_gio = time.time()
        dem = 0
        with self._ghi() as kn:
            for r, tt in self._tin_chu_theo_tt(kn, ma):
                if tt.get("trang_thai") == "cho_tra_loi" and r["luc"] < truoc_luc:
                    self._ghi_tt_tin(kn, ma, r["stt"], tt, "het_han", None, bay_gio)
                    dem += 1
        return dem

    # --------------------------------------------------------- cấu hình agent
    def doc_mo_hinh(self, agent: str) -> str | None:
        with self._doc() as kn:
            r = kn.execute("SELECT mo_hinh FROM cau_hinh_agent WHERE agent=?", (agent,)).fetchone()
        return r["mo_hinh"] if r else None

    def dat_mo_hinh(self, agent: str, mo_hinh: str) -> None:
        with self._ghi() as kn:
            kn.execute("INSERT INTO cau_hinh_agent(agent, mo_hinh, doi_luc) VALUES(?,?,?) "
                       "ON CONFLICT(agent) DO UPDATE SET mo_hinh=excluded.mo_hinh, "
                       "doi_luc=excluded.doi_luc", (agent, mo_hinh, time.time()))

    def them_de_xuat(self, ma: str, stt: int, loai_viec: str, tham_so: dict, ly_do: str) -> None:
        with self._ghi() as kn:
            kn.execute("INSERT INTO de_xuat(cuoc_chat, stt, loai_viec, tham_so, ly_do) "
                       "VALUES(?,?,?,?,?)",
                       (ma, stt, loai_viec, json.dumps(tham_so, ensure_ascii=False), ly_do))
