"""Audit công cụ của Đội AI (DA-B6): một dòng JSON mỗi lần gọi, xoay vòng 5 MiB.

Chỉ stdlib, không import doi_ai_* khác. Người gọi đã `che` đường dẫn/lý do;
module này chỉ lọc khoá (whitelist) và cắt độ dài. `ghi_audit` không bao giờ ném.
"""
from __future__ import annotations

import json
import logging
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

GIOI_HAN_AUDIT_BYTE: int = 5 * 1024 * 1024  # đề xuất, chưa đo trên Tini
XOAY_THU_LAI: int = 3  # đề xuất, chưa đo
XOAY_CHO_S: float = 0.05  # đề xuất, chưa đo

_TEN_FILE = "audit.jsonl"
_CAT_CHUOI = 200
_CAT_KHOA = 40
_TOI_DA_KHOA = 20
_CANH_BAO_MOI_S = 600.0

_log = logging.getLogger(__name__)

# Khoá LÁ: chỉ mở-ghi-đóng một dòng và xoay file; không lấy khoá khác khi giữ.
_khoa_audit = threading.Lock()
_khoa_canh_bao = threading.Lock()  # bảo vệ _lan_canh_bao_cuoi, không bao giờ giữ cùng _khoa_audit
_lan_canh_bao_cuoi: float | None = None


def _canh_bao(thong_diep: str) -> None:
    """logging.warning, tối đa một lần mỗi 10 phút."""
    global _lan_canh_bao_cuoi
    bay_gio = time.monotonic()
    with _khoa_canh_bao:
        if _lan_canh_bao_cuoi is not None and bay_gio - _lan_canh_bao_cuoi < _CANH_BAO_MOI_S:
            return
        _lan_canh_bao_cuoi = bay_gio
    _log.warning("%s", thong_diep)


def _cat(v: Any, gioi_han: int = _CAT_CHUOI) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return str(v)[:gioi_han]


def _loc(rec: dict) -> dict:
    out: dict[str, Any] = {}
    luc = rec.get("luc")
    try:
        gia_tri = float(luc) if luc is not None and not isinstance(luc, bool) else time.time()
    except (TypeError, ValueError, OverflowError):
        gia_tri = time.time()
    out["luc"] = gia_tri if math.isfinite(gia_tri) else time.time()  # nan/inf không phải JSON hợp lệ
    for k in ("cuoc_chat", "agent", "ten_cong_cu", "duong_dan", "ly_do"):
        if k in rec:
            out[k] = _cat(rec[k])
    if "khoa_tham_so" in rec:
        ks = rec["khoa_tham_so"]
        if isinstance(ks, dict):
            ks = list(ks.keys())
        elif isinstance(ks, (list, tuple, set, frozenset)):
            ks = list(ks)
        else:
            ks = []
        ten = sorted(str(x)[:_CAT_KHOA] for x in ks)
        out["khoa_tham_so"] = ten[:_TOI_DA_KHOA]
    return out


def _xoay_neu_can(duong: Path) -> str | None:
    """Gọi khi đang giữ _khoa_audit. Trả thông điệp cảnh báo nếu xoay thất bại."""
    try:
        kich_thuoc = duong.stat().st_size
    except FileNotFoundError:
        return None
    except OSError as e:  # PermissionError... : bỏ xoay nhưng VẪN ghi dòng audit
        return f"audit: không đọc được kích thước {duong.name} ({e!r}); bỏ xoay, ghi tiếp vào file hiện tại"
    if kich_thuoc < GIOI_HAN_AUDIT_BYTE:
        return None
    dich = duong.with_name(duong.name + ".1")
    loi: OSError | None = None
    for lan in range(max(1, XOAY_THU_LAI)):
        try:
            os.replace(duong, dich)
            return None
        except OSError as e:  # PermissionError (WinError 5/32) do Indexer/AV giữ handle
            loi = e
            if lan + 1 < XOAY_THU_LAI:
                time.sleep(XOAY_CHO_S)
    return f"audit: không xoay được {duong.name} sau {XOAY_THU_LAI} lần ({loi!r}); ghi tiếp vào file hiện tại"


def ghi_audit(thu_muc_du_lieu: str | os.PathLike, rec: dict) -> None:
    """Ghi một dòng audit vào <thu_muc_du_lieu>/doi_ai/audit.jsonl. Không bao giờ ném."""
    canh_bao: str | None = None
    try:
        dong = json.dumps(_loc(rec), ensure_ascii=False, default=str) + "\n"
        thu_muc = Path(thu_muc_du_lieu) / "doi_ai"
        duong = thu_muc / _TEN_FILE
        with _khoa_audit:
            try:
                thu_muc.mkdir(parents=True, exist_ok=True)
                canh_bao = _xoay_neu_can(duong)
                with open(duong, "a", encoding="utf-8", newline="\n") as f:
                    f.write(dong)
            except Exception as e:  # noqa: BLE001 - hợp đồng: ghi_audit không ném
                canh_bao = f"audit: ghi thất bại ({e!r})"
    except Exception as e:  # noqa: BLE001 - hợp đồng: ghi_audit không ném
        canh_bao = f"audit: lỗi không ghi được ({e!r})"
    if canh_bao:
        try:
            _canh_bao(canh_bao)
        except Exception:  # noqa: BLE001
            # Cảnh báo lỗi (logging hỏng...): không được ném, nhưng không im lặng hoàn toàn: một dòng ra stderr
            try:
                sys.stderr.write(f"doi_ai_audit: không phát được cảnh báo: {canh_bao}\n")
            except Exception:  # noqa: BLE001 - stderr đóng/hỏng: nuốt, hợp đồng ghi_audit không ném
                pass
