"""Test DA-B6: ghi_audit (fixture, thư mục tạm, không đụng thư mục thật của runner)."""
from __future__ import annotations

import ast
import json
import logging
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from runner import doi_ai_audit as au  # noqa: E402


def _doc(tmp: Path) -> list[dict]:
    p = tmp / "doi_ai" / "audit.jsonl"
    return [json.loads(d) for d in p.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(au, "XOAY_CHO_S", 0.0)
    monkeypatch.setattr(au, "_lan_canh_bao_cuoi", None)


def test_thieu_thu_muc_tu_tao(tmp_path):
    goc = tmp_path / "chua" / "co"
    au.ghi_audit(goc, {"cuoc_chat": "c1"})
    assert (goc / "doi_ai" / "audit.jsonl").is_file()


def test_khoa_la_bi_bo_va_tu_them_luc(tmp_path):
    au.ghi_audit(tmp_path, {
        "cuoc_chat": "c1", "agent": "a", "ten_cong_cu": "Read",
        "khoa_tham_so": ["z", "a"], "duong_dan": "x", "ly_do": "y",
        "noi_dung": "BI MAT", "tool_result": "BI MAT", "bat_ky": 1,
    })
    (d,) = _doc(tmp_path)
    assert set(d) == {"luc", "cuoc_chat", "agent", "ten_cong_cu",
                      "khoa_tham_so", "duong_dan", "ly_do"}
    assert isinstance(d["luc"], float)
    assert d["khoa_tham_so"] == ["a", "z"]
    assert "BI MAT" not in (tmp_path / "doi_ai" / "audit.jsonl").read_text("utf-8")


def test_giu_luc_co_san_va_unicode(tmp_path):
    au.ghi_audit(tmp_path, {"luc": 12.5, "ly_do": "lỗi tiếng Việt"})
    raw = (tmp_path / "doi_ai" / "audit.jsonl").read_text("utf-8")
    assert "lỗi tiếng Việt" in raw  # ensure_ascii=False
    assert raw.endswith("\n")
    assert json.loads(raw)["luc"] == 12.5


def test_cat_200_ky_tu(tmp_path):
    au.ghi_audit(tmp_path, {"ly_do": "x" * 500, "duong_dan": "y" * 500})
    (d,) = _doc(tmp_path)
    assert len(d["ly_do"]) == 200 and len(d["duong_dan"]) == 200


def test_khoa_tham_so_gioi_han(tmp_path):
    ten = [f"k{i:03d}" + "q" * 100 for i in range(50)]
    au.ghi_audit(tmp_path, {"khoa_tham_so": ten})
    (d,) = _doc(tmp_path)
    assert len(d["khoa_tham_so"]) <= 20
    assert all(len(t) <= 40 for t in d["khoa_tham_so"])
    assert d["khoa_tham_so"] == sorted(d["khoa_tham_so"])


def test_xoay_vong_khi_vuot_gioi_han(tmp_path, monkeypatch):
    monkeypatch.setattr(au, "GIOI_HAN_AUDIT_BYTE", 100 * 1024)
    for i in range(600):
        au.ghi_audit(tmp_path, {"cuoc_chat": f"c{i}", "ly_do": "d" * 200,
                                "duong_dan": "p" * 200,
                                "khoa_tham_so": [f"k{j}" for j in range(20)]})
    thu_muc = tmp_path / "doi_ai"
    assert (thu_muc / "audit.jsonl.1").is_file()
    assert (thu_muc / "audit.jsonl").stat().st_size < au.GIOI_HAN_AUDIT_BYTE
    for ten in ("audit.jsonl", "audit.jsonl.1"):
        for dong in (thu_muc / ten).read_text("utf-8").splitlines():
            json.loads(dong)


def test_hai_luong_khong_xen_dong(tmp_path):
    def chay(ten: str) -> None:
        for i in range(200):
            au.ghi_audit(tmp_path, {"cuoc_chat": ten, "ly_do": f"{ten}-{i}" * 20})

    ts = [threading.Thread(target=chay, args=(n,)) for n in ("A", "B")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(_doc(tmp_path)) == 400


def test_replace_loi_hai_lan_roi_thanh_cong(tmp_path, monkeypatch):
    monkeypatch.setattr(au, "GIOI_HAN_AUDIT_BYTE", 10)
    au.ghi_audit(tmp_path, {"ly_do": "dong dau tien du dai"})
    that = os.replace
    goi = {"n": 0}

    def gia(src, dst):
        goi["n"] += 1
        if goi["n"] <= 2:
            raise PermissionError(5, "WinError 5 gia lap")
        return that(src, dst)

    monkeypatch.setattr(au.os, "replace", gia)
    au.ghi_audit(tmp_path, {"ly_do": "dong thu hai"})
    thu_muc = tmp_path / "doi_ai"
    assert goi["n"] == 3
    assert (thu_muc / "audit.jsonl.1").is_file()
    assert "dong thu hai" in (thu_muc / "audit.jsonl").read_text("utf-8")
    assert "dong dau tien" in (thu_muc / "audit.jsonl.1").read_text("utf-8")


def test_replace_luon_loi_khong_nem_va_van_ghi(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(au, "GIOI_HAN_AUDIT_BYTE", 10)
    au.ghi_audit(tmp_path, {"ly_do": "dong dau tien du dai"})

    def gia(src, dst):
        raise PermissionError(32, "WinError 32 gia lap")

    monkeypatch.setattr(au.os, "replace", gia)
    with caplog.at_level(logging.WARNING):
        au.ghi_audit(tmp_path, {"ly_do": "dong sau"})
    assert not (tmp_path / "doi_ai" / "audit.jsonl.1").exists()
    assert [d["ly_do"] for d in _doc(tmp_path)] == ["dong dau tien du dai", "dong sau"]
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_loi_ghi_khong_nem(tmp_path, caplog):
    chan = tmp_path / "la_file"
    chan.write_text("x")  # <goc>/doi_ai không tạo được vì goc là file
    with caplog.at_level(logging.WARNING):
        au.ghi_audit(chan, {"ly_do": "x"})
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_rec_khong_phai_dict_khong_nem(tmp_path):
    au.ghi_audit(tmp_path, None)  # type: ignore[arg-type]


def test_canh_bao_toi_da_mot_lan_moi_10_phut(tmp_path, caplog):
    chan = tmp_path / "la_file"
    chan.write_text("x")
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            au.ghi_audit(chan, {"ly_do": "x"})
    assert sum(r.levelno == logging.WARNING for r in caplog.records) == 1


def test_khong_import_doi_ai_khac():
    cay = ast.parse(Path(au.__file__).read_text(encoding="utf-8"))
    ten: list[str] = []
    for n in ast.walk(cay):
        if isinstance(n, ast.Import):
            ten += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            ten.append(n.module or "")
    assert not [t for t in ten if "doi_ai" in t], ten


def test_stat_loi_permission_van_ghi_dong_audit(tmp_path, monkeypatch, caplog):
    au.ghi_audit(tmp_path, {"ly_do": "dong dau"})
    that = Path.stat

    def gia(self, *a, **k):
        if self.name == "audit.jsonl":
            raise PermissionError(5, "WinError 5 gia lap")
        return that(self, *a, **k)

    monkeypatch.setattr(Path, "stat", gia)
    with caplog.at_level(logging.WARNING):
        au.ghi_audit(tmp_path, {"ly_do": "dong sau"})
    monkeypatch.undo()
    assert [d["ly_do"] for d in _doc(tmp_path)] == ["dong dau", "dong sau"]     # chỉ bỏ xoay, vẫn ghi
    assert any(r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.parametrize("luc", [float("nan"), float("inf"), float("-inf"), "nan", "inf"])
def test_luc_nan_inf_thay_bang_gio_hien_tai(tmp_path, luc):
    truoc = __import__("time").time()
    au.ghi_audit(tmp_path, {"luc": luc, "ly_do": "x"})
    dong = (tmp_path / "doi_ai" / "audit.jsonl").read_text("utf-8")
    assert "NaN" not in dong and "Infinity" not in dong                          # JSON hợp lệ
    assert _doc(tmp_path)[0]["luc"] >= truoc


def test_canh_bao_loi_ghi_stderr_mot_dong(tmp_path, monkeypatch, capsys):
    def hong(_msg):
        raise RuntimeError("logging hong")

    monkeypatch.setattr(au, "_canh_bao", hong)
    chan = tmp_path / "la_file"
    chan.write_text("x")
    au.ghi_audit(chan, {"ly_do": "x"})                                           # không ném
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "doi_ai_audit" in err


def test_canh_bao_loi_va_stderr_hong_van_khong_nem(tmp_path, monkeypatch):
    class Hong:
        def write(self, _):
            raise OSError("stderr dong")

    monkeypatch.setattr(au, "_canh_bao", lambda _m: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(sys, "stderr", Hong())
    chan = tmp_path / "la_file"
    chan.write_text("x")
    au.ghi_audit(chan, {"ly_do": "x"})
