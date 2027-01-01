"""Test doi_ai_tien_ich.py (DA-B7; docs/doi-ai.md §7.1 và §4.2 test (s)).

Chạy: python -B -m pytest tools/test_runner_doi_ai_tien_ich.py -q -p no:cacheprovider
Mọi file là fixture trong tmp_path.
"""
import ast
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from runner import doi_ai_tien_ich as ti  # noqa: E402


def kiem_ok(loai, tham_so):
    return {"tham_so": dict(tham_so), "khoa_bo": []}


def khoi(loai="radar_ban_tin", tham_so=None, ly_do="vì cần"):
    return (f"ĐỀ_XUẤT_VIỆC: {loai}\n"
            f"THAM_SỐ: {json.dumps(tham_so or {'uid': '1'}, ensure_ascii=False)}\n"
            f"LÝ_DO: {ly_do}\n")


# ---------- trich_de_xuat ----------

def test_khoi_hop_le_dau_dong():
    kq = ti.trich_de_xuat("Mình đề xuất:\n" + khoi(), kiem_ok)
    assert kq == [{"loai_viec": "radar_ban_tin", "tham_so": {"uid": "1"},
                   "ly_do": "vì cần", "khoa_bo": []}]


def test_echo_goc_nhon_bi_bo():
    vb = "<<<ĐỀ_XUẤT_VIỆC: radar_ban_tin>>>\n"
    assert ti.trich_de_xuat(vb, kiem_ok) == []
    # khối đầy đủ nằm TRONG vùng <<< >>> nhiều dòng
    vb2 = "Dữ liệu: <<<\n" + khoi() + ">>>\n"
    assert ti.trich_de_xuat(vb2, kiem_ok) == []


def test_trong_code_fence_bi_bo():
    assert ti.trich_de_xuat("```\n" + khoi() + "```\n", kiem_ok) == []
    assert ti.trich_de_xuat("~~~\n" + khoi() + "~~~\n", kiem_ok) == []
    # sau khi fence đóng thì khối ngoài fence vẫn nhận
    assert len(ti.trich_de_xuat("```\nx\n```\n" + khoi(), kiem_ok)) == 1


def test_khong_o_dau_dong_bi_bo():
    assert ti.trich_de_xuat("  " + khoi(), kiem_ok) == []
    assert ti.trich_de_xuat("> " + khoi(), kiem_ok) == []
    assert ti.trich_de_xuat("xin " + khoi(), kiem_ok) == []


def test_json_qua_1000_byte_bi_bo():
    to = {"uid": "x" * 1000}
    assert len(json.dumps(to).encode()) > 1000
    assert ti.trich_de_xuat(khoi(tham_so=to), kiem_ok) == []
    # đúng ngưỡng: <= 1000 byte vẫn nhận
    dem = 1000 - len(json.dumps({"u": ""}).encode())
    ok = {"u": "a" * dem}
    assert len(json.dumps(ok).encode()) == 1000
    assert len(ti.trich_de_xuat(khoi(tham_so=ok), kiem_ok)) == 1


def test_byte_tinh_theo_utf8_khong_theo_ky_tu():
    to = {"u": "ế" * 400}  # 400 ký tự, 1200 byte
    assert ti.trich_de_xuat(khoi(tham_so=to), kiem_ok) == []


def test_json_hong_hoac_khong_phai_dict_bi_bo():
    assert ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC: a\nTHAM_SỐ: {hong\nLÝ_DO: x\n", kiem_ok) == []
    assert ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC: a\nTHAM_SỐ: [1]\nLÝ_DO: x\n", kiem_ok) == []
    assert ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC: a\n", kiem_ok) == []


def test_bon_khoi_chi_lay_ba():
    vb = "\n".join(khoi(f"loai_{i}") for i in range(4))
    kq = ti.trich_de_xuat(vb, kiem_ok)
    assert [k["loai_viec"] for k in kq] == ["loai_0", "loai_1", "loai_2"]


def test_phien_khach_tra_rong_va_khong_goi_kiem():
    goi = []

    def kiem(loai, ts):
        goi.append(loai)
        return {"tham_so": ts, "khoa_bo": []}

    assert ti.trich_de_xuat(khoi(), kiem, phien_khach=True) == []
    assert goi == []


def test_kiem_tra_none_thi_bo():
    assert ti.trich_de_xuat(khoi(), lambda l, t: None) == []


def test_kiem_nem_thi_bo_khong_nem_va_khoi_sau_van_nhan():
    def kiem(loai, ts):
        if loai == "xau":
            raise RuntimeError("hỏng")
        return {"tham_so": ts, "khoa_bo": []}

    kq = ti.trich_de_xuat(khoi("xau") + khoi("tot"), kiem)
    assert [k["loai_viec"] for k in kq] == ["tot"]


def test_kiem_tra_hinh_dang_sai_thi_bo():
    assert ti.trich_de_xuat(khoi(), lambda l, t: {"khoa_bo": []}) == []
    assert ti.trich_de_xuat(khoi(), lambda l, t: "ok") == []


def test_khoa_bo_va_tham_so_da_loc_chuyen_nguyen():
    def kiem(loai, ts):
        assert ts == {"uid": "1", "wm": "x"}  # kiem nhận tham số thô
        return {"tham_so": {"uid": "1"}, "khoa_bo": ["wm", "la"]}

    kq = ti.trich_de_xuat(khoi(tham_so={"uid": "1", "wm": "x"}), kiem)
    assert kq[0]["tham_so"] == {"uid": "1"}
    assert kq[0]["khoa_bo"] == ["wm", "la"]


def test_kiem_nhan_loai_viec_da_cat_khoang_trang():
    thay = []
    ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC:   radar_ban_tin  \nTHAM_SỐ: {}\nLÝ_DO: a\n",
                     lambda l, t: thay.append(l) or {"tham_so": t, "khoa_bo": []})
    assert thay == ["radar_ban_tin"]


def test_ma_loai_la_bi_bo():
    assert ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC: a b; rm\nTHAM_SỐ: {}\nLÝ_DO: x\n", kiem_ok) == []
    assert ti.trich_de_xuat("ĐỀ_XUẤT_VIỆC: \nTHAM_SỐ: {}\nLÝ_DO: x\n", kiem_ok) == []


def test_van_ban_rong():
    assert ti.trich_de_xuat("", kiem_ok) == []


def test_khong_import_doi_ai_khac():
    nguon = Path(ti.__file__).read_text(encoding="utf-8")
    cam = {"danh_muc", "han_muc", "kho_viec"}
    for nut in ast.walk(ast.parse(nguon)):
        if isinstance(nut, ast.Import):
            ten = [a.name for a in nut.names]
        elif isinstance(nut, ast.ImportFrom):
            ten = [(nut.module or "")] + [a.name for a in nut.names]
        else:
            continue
        for t in ten:
            goc = t.split(".")[-1]
            assert not t.startswith("doi_ai_") and not goc.startswith("doi_ai_"), t
            assert goc not in cam, t


# ---------- don_log_cu ----------

NGAY = 86400
BAY_GIO = 1_800_000_000.0


def _tao(p: Path, tuoi_ngay: float) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    t = BAY_GIO - tuoi_ngay * NGAY
    os.utime(p, (t, t))
    return p


def test_don_dung_file_cu_giu_file_moi(tmp_path):
    log = tmp_path / "doi_ai" / "log"
    cu1 = _tao(log / "a.log", 10)
    cu2 = _tao(log / "b.jsonl", 4)
    moi1 = _tao(log / "c.log", 1)
    moi2 = _tao(log / "d.jsonl", 2.5)
    khac = _tao(log / "e.txt", 100)          # đuôi khác: không đụng
    assert ti.don_log_cu(log, 3, BAY_GIO) == 2
    assert not cu1.exists() and not cu2.exists()
    assert moi1.exists() and moi2.exists() and khac.exists()


def test_file_cu_ngoai_thu_muc_dich_con_nguyen(tmp_path):
    log = tmp_path / "doi_ai" / "log"
    log.mkdir(parents=True)
    _tao(log / "cu.log", 9)
    mồi = _tao(tmp_path / "thu_muc_log_runner" / "cu.log", 99)
    con = _tao(log / "con" / "sau.log", 99)  # thư mục con: không đệ quy
    assert ti.don_log_cu(log, 3, BAY_GIO) == 1
    assert mồi.exists() and con.exists()


def test_permission_error_bi_bat_va_dem_dung(tmp_path, monkeypatch):
    log = tmp_path / "log"
    khoa = _tao(log / "khoa.log", 10)
    _tao(log / "xoa1.log", 10)
    _tao(log / "xoa2.jsonl", 10)
    that = os.remove

    def remove_gia(p, *a, **k):
        if Path(p).name == "khoa.log":
            raise PermissionError(13, "đang bị giữ handle")
        return that(p, *a, **k)

    monkeypatch.setattr(ti.os, "remove", remove_gia)
    assert ti.don_log_cu(log, 3, BAY_GIO) == 2   # không ném, bỏ file bị khoá
    assert khoa.exists()
    assert sorted(p.name for p in log.iterdir()) == ["khoa.log"]


def test_thu_muc_khong_ton_tai_tra_0(tmp_path):
    assert ti.don_log_cu(tmp_path / "khong_co", 3, BAY_GIO) == 0


def test_mac_dinh_hien_tai_la_time_time(tmp_path):
    log = tmp_path / "log"
    p = log / "x.log"
    log.mkdir()
    p.write_text("x")
    cu = p.stat().st_mtime - 10 * NGAY
    os.utime(p, (cu, cu))
    assert ti.don_log_cu(str(log), 3) == 1   # nhận cả str, hien_tai=None


def test_ranh_gioi_dung_moc_khong_xoa(tmp_path):
    log = tmp_path / "log"
    dung = _tao(log / "dung.log", 3)           # đúng giu_ngay: không "cũ hơn"
    assert ti.don_log_cu(log, 3, BAY_GIO) == 0
    assert dung.exists()


def test_fence_mot_dong_khong_bat_trong_rao():
    # ```x``` đóng ngay trên cùng dòng: khối ĐỀ_XUẤT_VIỆC sau đó vẫn được nhận
    assert len(ti.trich_de_xuat("```x```\n" + khoi(), kiem_ok)) == 1
    assert len(ti.trich_de_xuat("~~~x~~~\n" + khoi(), kiem_ok)) == 1
    # fence nhiều dòng vẫn bật và tắt đúng
    assert ti.trich_de_xuat("```py\n" + khoi() + "```\n", kiem_ok) == []
    assert len(ti.trich_de_xuat("```py\nx\n```\n" + khoi(), kiem_ok)) == 1
    # fence mở có info string nhưng KHÔNG đóng cùng dòng vẫn bật
    assert ti.trich_de_xuat("```json\n" + khoi(), kiem_ok) == []
