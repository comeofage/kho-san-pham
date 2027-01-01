"""Điểm vào bộ chạy việc (docs/bo-chay-viec.md §4.1). Chạy từ BẢN CÀI:
    python "E:\\kho-runner\\app\\chay_runner.py"      (hoặc <KHO_RUNNER_DIR>\\app\\chay_runner.py)

Thứ tự trong main() (bước 1 trước MỌI việc đụng job/tiến trình/DB):
  1. giành khoá đơn instance (named mutex + msvcrt.locking runner.lock) — không được → in "Bộ chạy việc đã chạy", mã 3;
     ngay sau đó (khi có HTTP) kiểm ky_cong_khai.pem và đọc/sinh .runner_key — thiếu hoặc hỏng → mã 6, chưa đụng
     DB/việc nào;
  2. tự gắn Job Object (KILL_ON_JOB_CLOSE) — thất bại → cảnh báo trên /suc-khoe;
  3. mở DB, mở hoc.db (D15; lỗi → cảnh báo, học tự động tắt), mở radar_uid.db (Radar UID; lỗi → cảnh báo, Radar tắt),
     dọn mồ côi, đối soát (BoChay.khoi_dong);
  4. bind 127.0.0.1:<cổng> (thất bại → mã 5);
  5. bật 2 làn.
Trước bước 1 chỉ có phân tích tham số dòng lệnh (không I/O) để `--help` chạy được cả khi runner đang chạy.

Khoá công khai (kcc) nạp MỘT lần ở bước 1 và truyền cùng đối tượng cho BoChay và API (P3-1, không nạp lười).
D9 (FX-10): bản cài lệch TONG_KIEM → BoChay(chan_ton_tien=True): việc tốn tiền đứng chờ, việc miễn phí vẫn chạy;
bước tiêu lời duyệt gọi Worker `vong_lap.worker_origin()` (KHO_WORKER_ORIGIN ghi đè, dùng cho test) bằng .runner_key.

Mã thoát: 0 tắt bình thường · 3 đã có instance · 5 không mở được HTTP (bind lỗi / thiếu api.py) · 6 thiếu hoặc hỏng
khoá công khai hoặc khoá runner (.runner_key).
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import secrets
import sys
import threading
from pathlib import Path

THU_MUC_APP = Path(__file__).resolve().parent
if str(THU_MUC_APP) not in sys.path:
    sys.path.insert(0, str(THU_MUC_APP))

CONG_MAC_DINH = 8788
log = logging.getLogger("kho_runner")


def _phan_tich(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="chay_runner.py",
        description="Bộ chạy việc cho web Kho sản phẩm: 2 làn (gpu/nhe), HTTP 127.0.0.1. "
                    "Thư mục dữ liệu: KHO_RUNNER_DIR hoặc E:\\kho-runner.")
    ap.add_argument("--cong", type=int, default=CONG_MAC_DINH, help=f"cổng HTTP (mặc định {CONG_MAC_DINH})")
    ap.add_argument("--khong-http", action="store_true",
                    help="không mở HTTP (chỉ chạy làn; dùng để thử/chẩn đoán, web không gọi được)")
    return ap.parse_args(argv)


def _cai_log(thu_muc: Path) -> None:
    goc = logging.getLogger()
    goc.setLevel(logging.INFO)
    dang = logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s")
    try:
        fh = logging.handlers.RotatingFileHandler(thu_muc / "runner.log", maxBytes=2_000_000, backupCount=5,
                                                  encoding="utf-8")
        fh.setFormatter(dang)
        goc.addHandler(fh)
    except OSError as e:
        print(f"[CẢNH BÁO] không mở được runner.log: {e}", file=sys.stderr)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(dang)
    goc.addHandler(sh)


def doc_hoac_tao_khoa_runner(thu_muc: Path) -> str:
    """`.runner_key` (tự sinh lần đầu, §4.1). File có mà rỗng/ngắn → lỗi, KHÔNG tự ghi đè."""
    p = thu_muc / ".runner_key"
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
    except FileExistsError:
        k = p.read_text(encoding="utf-8").strip()
        if len(k) < 32:
            raise RuntimeError(f"{p} có nhưng khoá quá ngắn — kiểm tay (không tự ghi đè)") from None
        return k
    k = secrets.token_hex(32)
    try:
        os.write(fd, k.encode("ascii"))
    finally:
        os.close(fd)
    log.info("đã sinh khoá runner mới ở %s — đặt lại secret RUNNER_KEY của Worker", p)
    return k


def _doc_cau_hinh(thu_muc: Path) -> tuple[dict, list[str]]:
    from runner.han_muc import han_muc_hieu_luc
    p = thu_muc / "cau_hinh.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        d = {}
    except (OSError, ValueError) as e:
        hm, cb = han_muc_hieu_luc({})
        return hm, [f"cau_hinh.json hỏng ({e}) — dùng trần trong code"] + cb
    return han_muc_hieu_luc(d)


def _khoa_cong_khai():
    """§8.3: bản cài → app\\ky_cong_khai.pem; chạy từ repo → tools\\runner\\ky_cong_khai.pem."""
    from runner import chu_ky
    for p in (THU_MUC_APP / "ky_cong_khai.pem", THU_MUC_APP / "runner" / "ky_cong_khai.pem"):
        if p.is_file():
            return chu_ky.nap_khoa_cong_khai(p.read_bytes()), p
    return None, None


def hen_gio_cho(thu_muc: Path) -> tuple[tuple[str, int], ...]:
    """D15 §3.4: hẹn giờ việc hệ thống CHỈ khi `thu_muc` là thư mục runner mặc định (E:\\kho-runner); thư mục khác
    (test, KHO_RUNNER_DIR tạm) → () — không bao giờ tạo việc quét/học. Chỉ so chuỗi đường dẫn, không mở thư mục."""
    from runner.vong_lap import HEN_GIO_MAC_DINH, THU_MUC_RUNNER_MAC_DINH, _chuan
    return HEN_GIO_MAC_DINH if _chuan(Path(thu_muc)) == _chuan(THU_MUC_RUNNER_MAC_DINH) else ()


def _mo_kho_hoc(thu_muc: Path, bay_gio, canh_bao: list[str]):
    """D15 §3.8: mở `<thu_muc>/hoc.db` (KhoHoc.mo). Lỗi bất kỳ → log đủ + một cảnh báo /suc-khoe (chỉ tên lỗi, không
    đường dẫn) → None: runner chạy tiếp, học tự động tắt (/hoc/* 503, không gợi ý, không hẹn giờ việc học)."""
    from runner.kho_hoc import KhoHoc
    kh = None
    try:
        kh = KhoHoc(thu_muc / "hoc.db", bay_gio)
        kh.mo()
        return kh
    except Exception as e:  # noqa: BLE001 — lỗi bộ học không được chặn runner
        log.error("không mở được hoc.db (%s: %s) — học tự động tắt, runner chạy tiếp", type(e).__name__, e)
        canh_bao.append(f"Học tự động chưa bật: không mở được hoc.db ({type(e).__name__}) — xem runner.log")
        if kh is not None:
            try:
                kh.dong()                       # CL6: nhả kết nối dở của lần mở hỏng
            except Exception:  # noqa: BLE001
                log.exception("lỗi đóng hoc.db sau khi mở hỏng")
        return None


def _mo_kho_radar(thu_muc: Path, bay_gio, canh_bao: list[str]):
    """Radar UID (docs/radar-uid.md §4, §6.1): mở `<thu_muc>/radar_uid.db` (KhoRadarUid.mo, SAU mutex). Lỗi bất kỳ →
    log đủ + một cảnh báo /suc-khoe (chỉ tên lỗi, không đường dẫn) → None: runner chạy tiếp, Radar tắt (/radar/* 503,
    không hẹn giờ việc radar_uid_hang_ngay). Không bao giờ chạm trendradar.db."""
    from runner.kho_radar_uid import KhoRadarUid
    kr = None
    try:
        kr = KhoRadarUid(thu_muc / "radar_uid.db", bay_gio)
        kr.mo()
        return kr
    except Exception as e:  # noqa: BLE001 — lỗi Radar không được chặn runner
        log.error("không mở được radar_uid.db (%s: %s) — Radar UID tắt, runner chạy tiếp", type(e).__name__, e)
        canh_bao.append(f"Radar UID chưa bật: không mở được radar_uid.db ({type(e).__name__}) — xem runner.log")
        if kr is not None:
            try:
                kr.dong()                       # nhả kết nối dở của lần mở hỏng
            except Exception:  # noqa: BLE001
                log.exception("lỗi đóng radar_uid.db sau khi mở hỏng")
        return None


def _bat_doi_ai(thu_muc: Path, kho, hm: dict, mt, che, canh_bao: list[str], con_song: list[int]):
    """Đội AI (docs/doi-ai.md §4.4, DA-B4): BẬT CHỈ KHI `KHO_DOI_AI` == "1" ĐÚNG (mặc định TẮT; "0", " 1 ", "true"... đều là tắt). Dựng
    `KhoDoiAi` + `QuanLyChat` (chữ ký chuẩn DA-A1; `canh_bao` là CHÍNH list của runner) rồi `khoi_phuc(con_song_pid=...)`
    — gọi SAU `bo.khoi_dong()` và TRƯỚC `serve_forever`, không cần `khoa_ghi` (§4.3). Lỗi dựng → cảnh báo /suc-khoe,
    trả None (runner chạy tiếp, route 503); `khoi_phuc` ném → cảnh báo nhưng vẫn trả đối tượng đã dựng."""
    if os.environ.get("KHO_DOI_AI", "") != "1":
        return None
    kho_chat = None
    try:
        from runner.doi_ai_api import DoiAi
        from runner.doi_ai_chat import QuanLyChat
        from runner.doi_ai_danh_ba import doc_danh_ba
        from runner.doi_ai_kho import KhoDoiAi
        kho_chat = KhoDoiAi(str(thu_muc / "doi_ai.db"))
        duong_db = str(thu_muc / "runner.db")
        ql = QuanLyChat(kho_chat, kho, hm, lambda: doc_danh_ba(), mt, thu_muc, duong_db, che, canh_bao)
        doi_ai = DoiAi(ql, kho_chat, lambda: doc_danh_ba(), duong_db)
    except Exception as e:  # noqa: BLE001 — lỗi Đội AI không được chặn runner
        log.error("không dựng được Đội AI (%s: %s) — Đội AI tắt, runner chạy tiếp", type(e).__name__, e)
        canh_bao.append(f"Đội AI chưa bật: không dựng được ({type(e).__name__}) — xem runner.log")
        if kho_chat is not None:
            kho_chat.dong_ket_noi()
        return None
    try:
        ql.khoi_phuc(con_song_pid=con_song)
    except Exception as e:  # noqa: BLE001 — khôi phục dở không được chặn runner
        log.exception("Đội AI khoi_phuc lỗi")
        canh_bao.append(f"Đội AI: khôi phục cuộc chat sau khởi động lại lỗi ({type(e).__name__}) — xem runner.log")
    return doi_ai


def _stdout_utf8() -> None:
    """FX-26 e): console/pipe cp1252 (bật từ Startup, không PYTHONIOENCODING) không in được tiếng Việt → --help và log
    stderr chết vì UnicodeEncodeError. Đổi stdout/stderr sang UTF-8 (errors="replace"); không có stream (pythonw) hoặc
    stream không đổi được thì bỏ qua."""
    for s in (sys.stdout, sys.stderr):
        try:
            if s is not None:
                s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _stdout_utf8()
    ts = _phan_tich(argv)

    # ---- BƯỚC 1: khoá đơn instance, trước mọi việc đụng DB/job/tiến trình (P1-1) ----
    from runner import thuc_thi as tt
    from runner.vong_lap import ten_mutex, thu_muc_runner
    thu_muc = thu_muc_runner()
    khoa = tt.gianh_don_instance(thu_muc, ten_mutex(thu_muc))
    if khoa is None:
        print("Bộ chạy việc đã chạy", flush=True)
        return 3

    srv = None
    bo = None
    kho_hoc = None
    kho_radar = None
    doi_ai = None
    try:
        _cai_log(thu_muc)
        log.info("bắt đầu runner pid %s, dữ liệu %s, mã %s", os.getpid(), thu_muc, THU_MUC_APP)

        # ---- kiểm khoá công khai TRƯỚC khi đụng DB/đối soát (R-05 P3-8): thiếu → thoát, không giết/đổi việc nào ----
        kcc = nguon_pem = None
        khoa_runner = None
        if not ts.khong_http:
            try:
                kcc, nguon_pem = _khoa_cong_khai()
            except Exception as e:  # noqa: BLE001 — R-06 P3-4: pem hỏng → mã 6, không traceback mã 1
                log.error("ky_cong_khai.pem hỏng, không nạp được (%s: %s) — không mở HTTP, thoát",
                          type(e).__name__, e)
                return 6
            if kcc is None:
                log.error("thiếu ky_cong_khai.pem (bản cài hoặc tools/runner) — không mở HTTP, thoát")
                return 6
            # R-07 P3-7: đọc/sinh .runner_key cũng TRƯỚC khoi_dong — lỗi ở đây không được để việc đã bị đổi
            try:
                khoa_runner = doc_hoac_tao_khoa_runner(thu_muc)
            except (OSError, RuntimeError, ValueError) as e:      # UnicodeDecodeError là ValueError
                log.error("không đọc/sinh được khoá runner .runner_key (%s: %s) — không mở HTTP, thoát",
                          type(e).__name__, e)
                return 6
        else:
            # --khong-http: không thoát vì khoá, nhưng thiếu khoá thì việc tốn tiền đứng chờ (không chạy mù)
            try:
                kcc, nguon_pem = _khoa_cong_khai()
            except Exception as e:  # noqa: BLE001 — chẩn đoán: ghi lỗi, việc tốn tiền đứng chờ
                log.error("ky_cong_khai.pem hỏng (%s: %s) — việc tốn tiền sẽ đứng chờ", type(e).__name__, e)
            try:
                khoa_runner = doc_hoac_tao_khoa_runner(thu_muc)
            except (OSError, RuntimeError, ValueError) as e:
                log.error("không đọc được .runner_key (%s: %s) — việc tốn tiền sẽ đứng chờ", type(e).__name__, e)

        # ---- BƯỚC 2: Job Object ----
        canh_bao_khoi: list[str] = []
        if not tt.tu_gan_job_object():
            c = "Không gắn được Job Object — tiến trình con có thể mồ côi khi runner chết"
            log.error(c)
            canh_bao_khoi.append(c)                 # R-05 P2-3: hiện trên /suc-khoe (api đọc list canh_bao)

        # ---- BƯỚC 3: DB, dọn mồ côi, đối soát ----
        from runner.kho_viec import KhoViec
        from runner.vong_lap import (WORKER_ORIGIN, BoChay, kiem_tong, tao_ham_tieu, tao_moi_truong,
                                      worker_origin)
        mt = tao_moi_truong()
        hm, canh_bao = _doc_cau_hinh(thu_muc)
        lech_tong = kiem_tong(THU_MUC_APP)
        canh_bao = canh_bao_khoi + list(canh_bao) + lech_tong
        for c in canh_bao:
            log.warning("cảnh báo: %s", c)
        kho = KhoViec(thu_muc / "runner.db", mt.bay_gio)
        che = tt.bo_che(tt.NguonBiMat(
            settings_json=Path.home() / ".claude" / "settings.json",
            file_khoa=[mt.repo_kho / "tools" / ".video_key", thu_muc / ".runner_key"],
            cau_hinh_radar=Path(mt.thu_muc_radar) / "cau-hinh.json",
            ten_bien_moi_truong=["GENMAX_API_KEY"]))
        origin = worker_origin()
        if origin != WORKER_ORIGIN:
            log.warning("KHO_WORKER_ORIGIN ghi đè origin Worker tiêu lời duyệt: %s", origin)
        tieu = tao_ham_tieu(origin, khoa_runner, kcc) if (kcc is not None and khoa_runner) else None
        # D15 §3.8: hoc.db sau mutex; lỗi → cảnh báo /suc-khoe, kho_hoc=None, runner chạy tiếp
        kho_hoc = _mo_kho_hoc(thu_muc, mt.bay_gio, canh_bao)
        if kho_hoc is not None:
            mt.goi_y_hoc = kho_hoc.goi_y_hieu_luc            # cầu dao hạn mức nằm ở phieu.lay_goi_y_hoc
        # Radar UID: radar_uid.db sau mutex; lỗi → cảnh báo /suc-khoe, kho_radar=None, runner chạy tiếp
        kho_radar = _mo_kho_radar(thu_muc, mt.bay_gio, canh_bao)
        hen_gio = hen_gio_cho(thu_muc)
        if hen_gio:
            log.info("hẹn giờ việc hệ thống: %s", ", ".join(f"{ma} lúc {g:02d}:00" for ma, g in hen_gio))
        # R-06 P3-5: cùng list canh_bao với /suc-khoe; P3-1: CÙNG kcc với API; D9: lệch tổng kiểm → chặn tốn tiền
        bo = BoChay(kho, mt, hm, thu_muc / "log", che, canh_bao=canh_bao, khoa_cong_khai=kcc,
                    chan_ton_tien=bool(lech_tong), tieu=tieu, kho_hoc=kho_hoc, hen_gio=hen_gio, kho_radar=kho_radar)
        kq = bo.khoi_dong()
        log.info("khởi động lại: %s", json.dumps(kq, ensure_ascii=False))
        if kq.get("con_song"):
            c = (f"Khởi động lại: tiến trình cũ còn sống (pid {', '.join(map(str, kq['con_song']))}) — việc của "
                 "chúng đã chuyển loi, kiểm tay trên máy")
            log.error(c)
            canh_bao.append(c)

        # ---- BƯỚC 4: HTTP ----
        if not ts.khong_http:
            try:
                from runner import api
            except ImportError as e:
                log.error("không nạp được runner/api.py: %s", e)
                return 5
            from http.server import ThreadingHTTPServer
            doi_ai = _bat_doi_ai(thu_muc, kho, hm, mt, che, canh_bao, kq.get("con_song") or [])
            # A-5 (§7.6): trả lời trong phiên sống taovideo đi thẳng vào stdin qua BoChay
            handler = api.tao_handler(kho, mt, khoa_runner, kcc, hm, canh_bao,
                                      bo.bao_huy, bo.doc_log, bo.trang_thai_lan, che=che,
                                      tra_loi_song=bo.tra_loi_song, co_phien_song=bo.co_phien_song,
                                      nhan_tin_song=bo.nhan_tin_song, kho_hoc=kho_hoc, kho_radar=kho_radar,
                                      doi_ai=doi_ai)
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", ts.cong), handler)
            except OSError as e:
                log.error("không bind được 127.0.0.1:%s: %s", ts.cong, e)
                return 5
            srv.daemon_threads = True
            log.info("HTTP nghe 127.0.0.1:%s (khoá công khai %s)", ts.cong, nguon_pem)

        # ---- BƯỚC 5: 2 làn ----
        bo.bat_lan()
        log.info("đã bật 2 làn")
        if srv is not None:
            srv.serve_forever(poll_interval=0.5)
        else:
            cho = threading.Event()
            while not cho.wait(1.0):
                pass
        return 0
    except KeyboardInterrupt:
        log.info("nhận Ctrl+C — tắt runner")
        return 0
    finally:
        if bo is not None:
            try:
                bo.dung()
            except Exception:  # noqa: BLE001 — vẫn phải nhả khoá bên dưới
                log.exception("lỗi khi dừng làn")
        if srv is not None:
            try:
                srv.server_close()
            except OSError as e:
                log.error("lỗi đóng HTTP: %s", e)
        if doi_ai is not None:
            try:
                doi_ai.quan_ly.dung_het()               # giết phiên chat còn sống, tin chưa trả lời → loi
                doi_ai.kho_chat.dong_ket_noi()
            except Exception:  # noqa: BLE001 — vẫn phải nhả khoá bên dưới
                log.exception("lỗi dừng Đội AI")
        if kho_hoc is not None:
            try:
                kho_hoc.dong()                  # kết nối của luồng chính (luồng làn là daemon, chết theo tiến trình)
            except Exception:  # noqa: BLE001 — vẫn phải nhả khoá bên dưới
                log.exception("lỗi đóng hoc.db")
        if kho_radar is not None:
            try:
                kho_radar.dong()                # kết nối của luồng chính (luồng làn/HTTP là daemon, chết theo tiến trình)
            except Exception:  # noqa: BLE001 — vẫn phải nhả khoá bên dưới
                log.exception("lỗi đóng radar_uid.db")
        try:
            khoa.nha()                      # luôn nhả, lỗi được ghi (không nuốt im)
        except OSError as e:
            log.error("lỗi nhả khoá đơn instance: %s", e)
            print(f"[LỖI] nhả khoá đơn instance: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
