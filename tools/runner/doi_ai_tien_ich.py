"""Tiện ích thuần của Đội AI (phiếu DA-B7; docs/doi-ai.md §7.1, §4.2 test (s)).

- trich_de_xuat: parse khối ĐỀ_XUẤT_VIỆC / THAM_SỐ / LÝ_DO từ văn bản assistant,
  có luật chống echo/code-fence; bước kiểm do người gọi tiêm vào qua `kiem`.
- don_log_cu: xoá *.log / *.jsonl cũ trực tiếp trong một thư mục.

Chỉ stdlib; KHÔNG import doi_ai_* khác, danh_muc, han_muc, kho_viec.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Callable

log = logging.getLogger(__name__)

TOI_DA_DE_XUAT = 3
TOI_DA_BYTE_THAM_SO = 1000
_GIAY_MOT_NGAY = 86400
_DUOI_LOG = (".log", ".jsonl")

_TIEN_TO_LOAI = "ĐỀ_XUẤT_VIỆC:"
_TIEN_TO_THAM_SO = "THAM_SỐ:"
_TIEN_TO_LY_DO = "LÝ_DO:"
_MA_LOAI = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_RAO_CODE = ("```", "~~~")

KiemFn = Callable[[str, dict], "dict | None"]


def _doc_khoi(dong: list[str], i: int) -> tuple[str, dict, str] | None:
    """Đọc khối bắt đầu ở dòng i (đã khớp ĐỀ_XUẤT_VIỆC:). Sai cú pháp → None."""
    loai = dong[i][len(_TIEN_TO_LOAI):].strip()
    if not _MA_LOAI.match(loai):
        return None
    if i + 1 >= len(dong) or not dong[i + 1].startswith(_TIEN_TO_THAM_SO):
        return None
    json_txt = dong[i + 1][len(_TIEN_TO_THAM_SO):].strip()
    if len(json_txt.encode("utf-8")) > TOI_DA_BYTE_THAM_SO:
        return None
    try:
        tham_so = json.loads(json_txt)
    except ValueError:
        return None
    if not isinstance(tham_so, dict):
        return None
    ly_do = ""
    if i + 2 < len(dong) and dong[i + 2].startswith(_TIEN_TO_LY_DO):
        ly_do = dong[i + 2][len(_TIEN_TO_LY_DO):].strip()
    return loai, tham_so, ly_do


def _goi_kiem(kiem: KiemFn, loai: str, tham_so: dict) -> dict | None:
    """Gọi kiem, không bao giờ ném; kết quả sai hình dạng → None."""
    try:
        kq = kiem(loai, tham_so)
    except Exception as e:  # kiem do người gọi tiêm: lỗi của nó chỉ làm bỏ khối
        log.warning("kiem đề xuất %r ném %s: bỏ khối", loai, type(e).__name__)
        return None
    if not isinstance(kq, dict) or not isinstance(kq.get("tham_so"), dict):
        return None
    khoa_bo = kq.get("khoa_bo", [])
    if not isinstance(khoa_bo, (list, tuple)):
        return None
    return {"tham_so": kq["tham_so"], "khoa_bo": list(khoa_bo)}


def trich_de_xuat(van_ban: str, kiem: KiemFn, phien_khach: bool = False) -> list[dict]:
    """Trích tối đa 3 đề xuất việc hợp lệ từ văn bản assistant.

    Chỉ nhận khối bắt đầu ở ĐẦU DÒNG, không nằm trong code fence (``` / ~~~)
    hay vùng `<<< ... >>>`. Trả [{loai_viec, tham_so, ly_do, khoa_bo}].
    """
    if phien_khach or not van_ban:
        return []
    ket_qua: list[dict] = []
    trong_rao = False
    do_sau_goc = 0  # độ sâu <<< >>> còn mở
    dong = van_ban.splitlines()
    for i, d in enumerate(dong):
        d_tran = d.lstrip()
        if d_tran.startswith(_RAO_CODE):
            # Dòng một-dòng ```x``` (fence đóng ngay trên cùng dòng) KHÔNG mở vùng fence
            if trong_rao or d_tran[:3] not in d_tran[3:]:
                trong_rao = not trong_rao
            continue
        trong_vung = trong_rao or do_sau_goc > 0
        do_sau_goc = max(0, do_sau_goc + d.count("<<<") - d.count(">>>"))
        if trong_vung or not d.startswith(_TIEN_TO_LOAI):
            continue
        khoi = _doc_khoi(dong, i)
        if khoi is None:
            continue
        loai, tham_so, ly_do = khoi
        da_kiem = _goi_kiem(kiem, loai, tham_so)
        if da_kiem is None:
            continue
        ket_qua.append({
            "loai_viec": loai,
            "tham_so": da_kiem["tham_so"],
            "ly_do": ly_do,
            "khoa_bo": da_kiem["khoa_bo"],
        })
        if len(ket_qua) >= TOI_DA_DE_XUAT:
            break
    return ket_qua


def don_log_cu(thu_muc_log: str | os.PathLike, giu_ngay: int,
               hien_tai: float | None = None) -> int:
    """Xoá *.log/*.jsonl trực tiếp trong thu_muc_log có mtime cũ hơn giu_ngay ngày.

    Không đệ quy; lỗi OSError từng file (Windows giữ handle) → bỏ qua file đó;
    thư mục không tồn tại → 0. Trả số file đã xoá.
    """
    bay_gio = time.time() if hien_tai is None else hien_tai
    moc = bay_gio - giu_ngay * _GIAY_MOT_NGAY
    try:
        muc = list(os.scandir(thu_muc_log))
    except OSError as e:
        log.info("don_log_cu: không đọc được %s (%s)", thu_muc_log, type(e).__name__)
        return 0
    da_xoa = 0
    for m in muc:
        try:
            if not m.name.lower().endswith(_DUOI_LOG) or not m.is_file(follow_symlinks=False):
                continue
            if m.stat(follow_symlinks=False).st_mtime >= moc:
                continue
            os.remove(m.path)
            da_xoa += 1
        except OSError as e:
            log.warning("don_log_cu: bỏ qua %s (%s)", m.name, type(e).__name__)
    return da_xoa
