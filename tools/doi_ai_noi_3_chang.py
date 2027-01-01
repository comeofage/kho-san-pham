"""Harness cho test nối dây 3 chặng "Đội AI" (DA-W2, docs/doi-ai.md §5.1, §14 DA-W2).

Chạy: python -B tools/doi_ai_noi_3_chang.py   (cf/test/doi-ai-noi-3-chang.test.mjs tự spawn, cwd = gốc repo)

Nối đủ ba chặng thật: Worker (node, cf/src/worker.js → cf/src/doi-ai.js) → video_server.H THẬT (RE_R + tuyen_doi_ai) →
runner `api.tao_handler` THẬT (ký request Ed25519 + x-runner-key) → `xu_ly_doi_ai` THẬT (doi_ai_api.py) với `KhoDoiAi` và
`KhoViec` THẬT trên thư mục tạm, còn `QuanLyChat` là MOCK (không chạy `claude`, không sinh tiến trình).

- Mọi dữ liệu trong một thư mục tạm (doi_ai.db, runner.db); đặt KHO_HOC_TEST=1 để `quet_view.kiem_duong_dan_thu` chặn chạm
  đường dẫn thật. Không mạng ngoài, không đụng E:\\kho-runner, không cổng 8787/8788/8023 (cổng ngẫu nhiên 127.0.0.1).
- Server điều khiển (chỉ test gọi), cổng riêng:
      GET  /__goi          → {"goi": [[tên_hàm, {tham số}], ...]} các lời gọi vào QuanLyChat mock
      GET  /__loai         → {"agent_theo_loai": AGENT_THEO_LOAI} (để test đối chiếu DANH_MUC_VIEC của Worker, §5.1)
      POST /__xoa_goi      → xoá nhật ký lời gọi
- In ĐÚNG 1 dòng JSON {"video", "runner", "khoa_rieng_pkcs8", "video_key", "runner_key", "dieu_khien", "tam"} ra stdout
  ("runner" = cổng runner THẬT trong harness, để test đọc thẳng header chặng 3; chỉ nhận x-runner-key) rồi chờ stdin
  đóng; stdin đóng → tắt server, đóng SQLite, xoá thư mục tạm, thoát.

QuanLyChat mock giữ ngữ nghĩa tối thiểu theo hợp đồng DA-A1/DA-B4 để poll thấy dữ liệu thật: `mo_hoac_tiep` (tạo/tiếp tục,
`moi`), `gui_tin` (ghi tin chủ `thong_tin.boi`, `ma_bam` idempotent → `dup`, thêm một tin agent trả lời), `dong_cuoc_chat`,
`dung`, `mo_khoa` (chỉ ghi nhật ký).
"""
from __future__ import annotations

import base64
import contextlib
import gc
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

# ---- 1. Môi trường an toàn TRƯỚC khi import mã thật
os.environ["KHO_HOC_TEST"] = "1"
os.environ["KHO_POSTER_TEST"] = "1"
os.environ["KHO_POSTER_WEB"] = "0"
os.environ["KHO_VIDEO_PORT"] = "0"
for _k in ("KHO_RUNNER_ORIGIN", "TT_API_BEARER_TOKEN", "TT_API_PORT", "KHO_THU_MUC_POSTER", "KHO_THU_MUC_VIEW",
           "KHO_SCRIPT_QUET_KENH", "KHO_DOI_AI"):
    os.environ.pop(_k, None)

TAM = Path(tempfile.mkdtemp(prefix="kho-doi-ai-noi-"))
DU_LIEU = TAM / "du_lieu"
DU_LIEU.mkdir(parents=True)
os.environ["KHO_RUNNER_DIR"] = str(DU_LIEU)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import video_server  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from runner import api, quet_view  # noqa: E402
from runner.danh_muc import MODEL_CLAUDE  # noqa: E402
from runner.doi_ai_api import DoiAi  # noqa: E402
from runner.doi_ai_chat import KhongCoCuocChat  # noqa: E402
from runner.doi_ai_danh_ba import AGENT_THEO_LOAI  # noqa: E402
from runner.doi_ai_kho import KhoDoiAi  # noqa: E402
from runner.han_muc import HAN_MUC_TRAN  # noqa: E402
from runner.kho_viec import KhoViec  # noqa: E402
from runner.kieu import MUI_GIO_VN, MoiTruong  # noqa: E402

DANH_BA = [
    {"ma": "aff-radar", "nhom": "aff", "quyen": 2, "ten_hien": "Radar", "phong": "Phòng Affiliate", "cap": "3",
     "vai_tro": "Săn sản phẩm", "cong_cu": ["Read"], "mo_ta": "mô tả"},
    {"ma": "aff-san-pham", "nhom": "aff", "quyen": 2, "ten_hien": "Sản phẩm", "phong": "Phòng Affiliate", "cap": "3",
     "vai_tro": "Chấm sản phẩm", "cong_cu": ["Read"], "mo_ta": "mô tả"},
]


def bay_gio() -> datetime:
    return datetime.now(MUI_GIO_VN)


class QuanLyChatGia:
    """Thay `QuanLyChat`: ghi nhật ký lời gọi, dùng `KhoDoiAi` thật để poll thấy dữ liệu. Không tiến trình, không `claude`."""

    def __init__(self, kho_chat: KhoDoiAi) -> None:
        self._kho = kho_chat
        self._khoa = threading.Lock()
        self.goi: list[list] = []

    def _ghi(self, ten: str, **tham_so) -> None:
        with self._khoa:
            self.goi.append([ten, tham_so])

    def dat_khoa_ghi(self, khoa) -> None:
        pass

    def mo_hoac_tiep(self, agent: str, mo_hinh: str | None = None, *, moi: bool = False) -> dict:
        self._ghi("mo_hoac_tiep", agent=agent, moi=moi)
        cu = self._kho.cuoc_chat_gan_nhat(agent)
        if cu is not None and not moi:
            return {"ma": cu["ma"], "moi": False}
        return {"ma": self._kho.tao_cuoc_chat(agent, mo_hinh or MODEL_CLAUDE), "moi": True}

    def gui_tin(self, ma: str, noi_dung: str, ma_bam: str, boi: str) -> dict:
        self._ghi("gui_tin", ma=ma, noi_dung=noi_dung, ma_bam=ma_bam, boi=boi)
        if self._kho.doc_cuoc_chat(ma) is None:
            raise KhongCoCuocChat(ma)
        da_co = self._kho.tra_ma_bam(ma, ma_bam)
        if da_co is not None:
            return {"stt": da_co["stt"], "dup": True, "trang_thai": da_co["trang_thai"]}
        stt = self._kho.them_tin(ma, "chu", "van_ban", noi_dung, {"boi": boi, "trang_thai": "da_tra_loi"}, ma_bam)
        self._kho.them_tin(ma, "agent", "van_ban", f"Đã nhận: {noi_dung}")
        return {"stt": stt, "dup": False, "trang_thai": "da_tra_loi"}

    def dong_cuoc_chat(self, ma: str) -> bool:
        self._ghi("dong_cuoc_chat", ma=ma)
        return True

    def dung(self, ma: str) -> bool:
        self._ghi("dung", ma=ma)
        return True

    def mo_khoa(self, ma: str) -> bool:
        self._ghi("mo_khoa", ma=ma)
        return False


def tao_dieu_khien(qc: QuanLyChatGia) -> type[BaseHTTPRequestHandler]:
    class DieuKhien(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a) -> None:              # stdout chỉ dành cho dòng JSON
            pass

        def _gui(self, ma: int, obj: object) -> None:
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(ma)
                self.send_header("content-type", "application/json; charset=utf-8")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            except OSError:
                pass

        def do_GET(self) -> None:
            p = urlsplit(self.path).path
            if p == "/__goi":
                with qc._khoa:
                    return self._gui(200, {"goi": list(qc.goi)})
            if p == "/__loai":
                return self._gui(200, {"agent_theo_loai": dict(AGENT_THEO_LOAI)})
            self._gui(404, {"loi": "không có"})

        def do_POST(self) -> None:
            if urlsplit(self.path).path == "/__xoa_goi":
                with qc._khoa:
                    qc.goi.clear()
                return self._gui(200, {"ok": True})
            self._gui(404, {"loi": "không có"})

    return DieuKhien


def _khoa_rieng_pkcs8_b64(k: Ed25519PrivateKey) -> str:
    der = k.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(der).decode("ascii")


def _dong_kv(kv: KhoViec) -> None:
    c = getattr(kv._cuc_bo, "c", None)
    if c is not None:
        kv._cuc_bo.c = None
        c.close()


def _xoa_tam() -> None:
    gc.collect()
    for _ in range(20):                                 # Windows: file SQLite có thể còn khoá trong tích tắc
        shutil.rmtree(TAM, ignore_errors=True)
        if not TAM.exists():
            return
        time.sleep(0.25)
    print(f"không xoá hết được thư mục tạm {TAM}", file=sys.stderr, flush=True)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    quet_view.kiem_duong_dan_thu(DU_LIEU, TAM)            # chốt chống chạm production
    if os.environ.get("KHO_HOC_TEST") != "1":
        raise SystemExit("KHO_HOC_TEST chưa có hiệu lực")
    may: list[ThreadingHTTPServer] = []
    dang_chay: list[ThreadingHTTPServer] = []             # shutdown() trên server chưa serve_forever sẽ treo mãi
    kv = None
    kc = None
    try:
        kv = KhoViec(DU_LIEU / "runner.db", bay_gio)
        kc = KhoDoiAi(str(DU_LIEU / "doi_ai.db"))
        qc = QuanLyChatGia(kc)
        khoa_runner = secrets.token_hex(32)
        khoa_video = secrets.token_urlsafe(24)
        ky = Ed25519PrivateKey.generate()
        mt = MoiTruong(
            gocs=[TAM / "goc"], repo_kho=TAM / "repo", thu_muc_scripts=TAM / "scripts",
            python_poster=TAM / "khong-co" / "python.exe", claude_exe=TAM / "khong-co" / "claude.exe",
            agy_exe=TAM / "khong-co" / "agy.exe", thu_muc_radar=TAM / "radar", thu_muc_sp=TAM / "sp",
            thu_muc_du_lieu=DU_LIEU, cong_song=lambda _c: False, chan_doan_kho=lambda _r: None,
            ffmpeg_ngoai=lambda: False, thoi_luong_media=lambda _f: None, bay_gio=bay_gio)
        doi_ai = DoiAi(quan_ly=qc, kho_chat=kc, danh_ba_fn=lambda: DANH_BA, duong_runner_db=str(DU_LIEU / "runner.db"))
        runner_h = api.tao_handler(
            kv, mt, khoa_runner, ky.public_key(), dict(HAN_MUC_TRAN), [], lambda _id: None,
            lambda _id, tu: {"tu": tu, "den": tu, "noi_dung": "", "het": True},
            lambda: {"lan": {"gpu": None, "nhe": None}, "tai_nguyen": {"kho": False, "poster": False},
                     "tam_dung_claude_den": None},
            doi_ai=doi_ai)
        rs = ThreadingHTTPServer(("127.0.0.1", 0), runner_h)
        may.append(rs)
        video_server.RUNNER_ORIGIN = f"http://127.0.0.1:{rs.server_address[1]}"

        class VideoIm(video_server.H):
            """video_server.H thật; chỉ tắt log ra stdout (stdout dành cho dòng JSON)."""

            def log_message(self, *a) -> None:
                pass

        VideoIm.khoa = khoa_video
        vs = ThreadingHTTPServer(("127.0.0.1", 0), VideoIm)
        may.append(vs)
        VideoIm.cong = vs.server_address[1]
        ds = ThreadingHTTPServer(("127.0.0.1", 0), tao_dieu_khien(qc))
        may.append(ds)
        for s in may:
            if s.server_address[1] in (8787, 8788, 8023):
                raise SystemExit("cổng ngẫu nhiên trùng cổng thật")
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            dang_chay.append(s)

        print(json.dumps({"video": vs.server_address[1], "runner": rs.server_address[1], "khoa_rieng_pkcs8": _khoa_rieng_pkcs8_b64(ky),
                          "video_key": khoa_video, "runner_key": khoa_runner, "dieu_khien": ds.server_address[1],
                          "tam": str(TAM)}), flush=True)
        try:
            sys.stdin.buffer.read()                       # chờ tiến trình cha đóng stdin (hoặc chết)
        except (OSError, KeyboardInterrupt):
            pass
        return 0
    finally:
        for s in reversed(may):
            try:
                if s in dang_chay:
                    s.shutdown()
                s.server_close()
            except OSError:
                pass
        if kc is not None:
            with contextlib.suppress(Exception):
                kc.dong_ket_noi()
        if kv is not None:
            with contextlib.suppress(sqlite3.Error):
                _dong_kv(kv)
        _xoa_tam()


if __name__ == "__main__":
    raise SystemExit(main())
