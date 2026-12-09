"""Phiếu phan_tich_uid phải đưa link rút gọn gốc trong kho (pdp bị Security Check chập chờn)."""
import json
from types import SimpleNamespace

from runner.phieu import _link_san_pham_trong_kho

UID = "1738075477898135214"


def _mt(tmp_path, link=None):
    d = tmp_path / "data" / UID
    d.mkdir(parents=True)
    if link is not None:
        (d / "info.json").write_text(json.dumps({"link": link}), encoding="utf-8")
    return SimpleNamespace(repo_kho=tmp_path)


def test_link_rut_gon_duoc_uu_tien(tmp_path):
    mt = _mt(tmp_path, "https://vt.tiktok.com/ZS95buFYvCECc-zs0OY/")
    assert _link_san_pham_trong_kho(mt, UID) == ("https://vt.tiktok.com/ZS95buFYvCECc-zs0OY/", True)


def test_thieu_info_thi_ve_pdp(tmp_path):
    assert _link_san_pham_trong_kho(_mt(tmp_path), UID) == (f"https://shop.tiktok.com/vn/pdp/{UID}", False)


def test_link_la_hoac_hong_thi_ve_pdp(tmp_path):
    for bad in ("https://evil.example/ZS95buFYvCECc/", "vt.tiktok.com/x", "", "https://vt.tiktok.com/a b"):
        mt = _mt(tmp_path / str(abs(hash(bad))), bad)
        assert _link_san_pham_trong_kho(mt, UID)[1] is False
