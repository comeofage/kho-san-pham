"""Test DA-W2 chặng 2 — video_server chuyển tiếp /r/doi-ai/* sang runner (docs/doi-ai.md §5.1, §14 DA-W2).

Chạy: python -B -m pytest tools/test_video_server_doi_ai.py -q -p no:cacheprovider
Mức kiểm chứng: fixture. video_server THẬT trên cổng ngẫu nhiên, runner GIẢ trên cổng ngẫu nhiên (không bao giờ 8788/8787);
không chạy `claude`, không mạng ngoài, không đụng runner.db.
"""
import importlib.util
import json
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("video_server_doi_ai", Path(__file__).with_name("video_server.py"))
vs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vs)

KHOA = "khoa-test-doi-ai"
MA = "0123456789abcdef"
BAM = "11111111-2222-3333-4444-555555555555"
JSON_UTF8 = "application/json; charset=utf-8"


class _RunnerGia(BaseHTTPRequestHandler):
    nhan: list = []

    def log_message(self, *a):
        pass

    def _xu_ly(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        type(self).nhan.append({"method": self.command, "path": self.path,
                                "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        b = json.dumps({"ok": True, "chu": "Đội AI"}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", JSON_UTF8)
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    do_GET = do_POST = _xu_ly


def _cong_dong() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    c = s.getsockname()[1]
    s.close()
    return c


@pytest.fixture(autouse=True)
def _khong_cham_8788(monkeypatch):
    monkeypatch.setattr(vs, "RUNNER_ORIGIN", f"http://127.0.0.1:{_cong_dong()}")


@pytest.fixture
def runner(monkeypatch):
    class R(_RunnerGia):
        nhan = []
    s = ThreadingHTTPServer(("127.0.0.1", 0), R)
    assert s.server_address[1] != 8788
    monkeypatch.setattr(vs, "RUNNER_ORIGIN", f"http://127.0.0.1:{s.server_address[1]}")
    t = threading.Thread(target=s.serve_forever, daemon=True)
    t.start()
    try:
        yield R
    finally:
        s.shutdown()
        s.server_close()
        t.join(5)


@pytest.fixture
def srv(monkeypatch):
    monkeypatch.setattr(vs.H, "khoa", KHOA)
    s = ThreadingHTTPServer(("127.0.0.1", 0), vs.H)
    assert s.server_address[1] != 8787
    monkeypatch.setattr(vs.H, "cong", s.server_address[1])
    t = threading.Thread(target=s.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}"
    finally:
        s.shutdown()
        s.server_close()
        t.join(5)


def goi(url, method="GET", body=None, khoa=KHOA, ct="application/json"):
    h = {}
    if khoa is not None:
        h["x-key"] = khoa
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        h["content-type"] = ct
    req = urllib.request.Request(url, method=method, headers=h, data=data)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


# (method, đường web vào video_server, đường runner nhận)
HOP_LE = [
    ("GET", "/r/doi-ai/ban-doi", "/doi-ai/ban-doi"),
    ("GET", "/r/doi-ai/chat?agent=aff-radar", "/doi-ai/chat?agent=aff-radar"),
    ("GET", f"/r/doi-ai/chat/{MA}", f"/doi-ai/chat/{MA}"),
    ("GET", f"/r/doi-ai/chat/{MA}?tu=12", f"/doi-ai/chat/{MA}?tu=12"),
    ("POST", "/r/doi-ai/chat", "/doi-ai/chat"),
    ("POST", f"/r/doi-ai/chat/{MA}/tin", f"/doi-ai/chat/{MA}/tin"),
    ("POST", f"/r/doi-ai/chat/{MA}/dong", f"/doi-ai/chat/{MA}/dong"),
    ("POST", f"/r/doi-ai/chat/{MA}/dung", f"/doi-ai/chat/{MA}/dung"),
    ("POST", f"/r/doi-ai/chat/{MA}/mo-khoa", f"/doi-ai/chat/{MA}/mo-khoa"),
    ("POST", "/r/doi-ai/agent/aff-radar/mo-hinh", "/doi-ai/agent/aff-radar/mo-hinh"),
    ("POST", "/r/doi-ai/agent/truong-phong-aff/mo-hinh", "/doi-ai/agent/truong-phong-aff/mo-hinh"),
]


@pytest.mark.parametrize("method,duong,dich", HOP_LE)
def test_tuyen_hop_le_chuyen_tiep_bo_tien_to_r_va_giu_json_utf8(srv, runner, method, duong, dich):
    body = {"noi_dung": "xin chào", "ma_bam": BAM, "boi": "nhan"} if method == "POST" else None
    code, h, tra = goi(srv + duong, method, body)
    assert code == 200
    assert h["content-type"] == JSON_UTF8
    assert json.loads(tra.decode("utf-8")) == {"ok": True, "chu": "Đội AI"}
    assert len(runner.nhan) == 1
    got = runner.nhan[0]
    assert got["method"] == method and got["path"] == dich
    if method == "POST":
        assert json.loads(got["body"]) == body
        assert got["headers"]["content-type"] == "application/json"
    assert "x-key" not in got["headers"]                      # khoá video KHÔNG sang runner


@pytest.mark.parametrize("duong", [
    "/r/doi-ai", "/r/doi-ai/", "/r/doi-ai/ban-doi/", "/r/doi-ai/ban-doi/x", "/r/doi-ai/chat/", "/r/doi-ai//chat",
    "/r/doi-ai/chat/XYZ", f"/r/doi-ai/chat/{MA.upper()}", f"/r/doi-ai/chat/{MA}0", f"/r/doi-ai/chat/{MA[:-1]}",
    f"/r/doi-ai/chat/{MA}/", f"/r/doi-ai/chat/{MA}/la", f"/r/doi-ai/chat/{MA}/tin/x", f"/r/doi-ai/chat/{MA}/TIN",
    "/r/doi-ai/agent", "/r/doi-ai/agent/aff-radar", "/r/doi-ai/agent/aff-radar/mo-hinh/x", "/r/doi-ai/agent/AFF/mo-hinh",
    "/r/doi-ai/agent/" + "a" * 41 + "/mo-hinh", "/r/doi-ai/agent//mo-hinh", "/r/doi-ai/agent/a_b/mo-hinh",
    "/r/doi-ai/../suc-khoe", f"/r/doi-ai/chat%2F{MA}", "/r/doi-aix/ban-doi", "/r/doi-ai/khong-co",
])
def test_path_ngoai_bang_tuyen_404_khong_goi_runner(srv, runner, duong):
    for method in ("GET", "POST"):
        code, _, _ = goi(srv + duong, method, {"boi": "nhan"} if method == "POST" else None)
        assert code == 404, (method, duong)
    assert runner.nhan == []


@pytest.mark.parametrize("method,duong", [
    ("POST", "/r/doi-ai/ban-doi"),
    ("GET", f"/r/doi-ai/chat/{MA}/tin"),
    ("GET", f"/r/doi-ai/chat/{MA}/dong"),
    ("GET", f"/r/doi-ai/chat/{MA}/dung"),
    ("GET", f"/r/doi-ai/chat/{MA}/mo-khoa"),
    ("POST", f"/r/doi-ai/chat/{MA}"),
    ("GET", "/r/doi-ai/agent/aff-radar/mo-hinh"),
])
def test_moi_tuyen_dung_mot_method_sai_la_405_khong_goi_runner(srv, runner, method, duong):
    code, _, tra = goi(srv + duong, method, {"boi": "nhan"} if method == "POST" else None)
    assert code == 405, (code, tra)
    assert runner.nhan == []


@pytest.mark.parametrize("duong,dich", [
    ("/r/doi-ai/ban-doi?agent=aff-radar&tu=3&offset=1&uid=1", "/doi-ai/ban-doi"),                 # ban-doi: không khoá nào
    ("/r/doi-ai/chat?agent=aff-radar&tu=3&gioi_han=5&offset=1", "/doi-ai/chat?agent=aff-radar"),  # GET chat: chỉ agent
    (f"/r/doi-ai/chat/{MA}?tu=7&agent=aff-radar&offset=1&gioi_han=2", f"/doi-ai/chat/{MA}?tu=7"),  # GET chat/<ma>: chỉ tu
    (f"/r/doi-ai/chat/{MA}?tu=7&tu=9", f"/doi-ai/chat/{MA}?tu=7"),                               # khoá lặp lấy lần đầu
    ("/r/doi-ai/chat?agent=aff%0Aradar", "/doi-ai/chat"),                                        # giá trị có xuống dòng bị bỏ
    ("/r/doi-ai/chat?agent=" + "a" * 41, "/doi-ai/chat"),                                         # quá 40 ký tự
    (f"/r/doi-ai/chat/{MA}?tu=..%2Fx", f"/doi-ai/chat/{MA}"),
])
def test_query_chi_giu_khoa_cua_tung_tuyen(srv, runner, duong, dich):
    code, _, _ = goi(srv + duong)
    assert code == 200
    assert runner.nhan[0]["path"] == dich


def test_post_khong_chuyen_query(srv, runner):
    code, _, _ = goi(srv + f"/r/doi-ai/chat/{MA}/tin?tu=1&agent=x", "POST", {"boi": "nhan"})
    assert code == 200
    assert runner.nhan[0]["path"] == f"/doi-ai/chat/{MA}/tin"


def test_thieu_hoac_sai_x_key_401_khong_goi_runner(srv, runner):
    for khoa in (None, "sai"):
        assert goi(srv + "/r/doi-ai/ban-doi", khoa=khoa)[0] == 401
        assert goi(srv + f"/r/doi-ai/chat/{MA}/tin", "POST", {"boi": "nhan"}, khoa=khoa)[0] == 401
    assert runner.nhan == []


def test_post_sai_content_type_415_va_body_qua_16kb_413(srv, runner):
    assert goi(srv + "/r/doi-ai/chat", "POST", b"{}", ct="text/plain")[0] == 415
    assert goi(srv + "/r/doi-ai/chat", "POST", b'{"x":"' + b"a" * (16 * 1024) + b'"}')[0] == 413
    assert runner.nhan == []


def test_khong_noi_r_query_khoa_chung_va_tuyen_cu_giu_nguyen(srv, runner):
    """R_QUERY_KHOA chung không thêm `agent` (khoá theo tuyến, như /r/hoc/*); tuyến cũ vẫn khớp, đường lạ vẫn 404."""
    assert vs.R_QUERY_KHOA == ("tu", "trang_thai", "uid", "gioi_han", "tom_tat", "seg", "offset")
    assert "agent" not in vs.R_QUERY_KHOA
    assert goi(srv + "/r/suc-khoe?agent=x&uid=1")[0] == 200
    assert runner.nhan[-1]["path"] == "/suc-khoe?uid=1"
    assert goi(srv + "/r/hoc/bao-cao?ngay=2026-11-23")[0] == 200
    assert goi(srv + "/r/linh-tinh")[0] == 404
    assert vs.RE_R.fullmatch("/r/viec") and vs.RE_R.fullmatch("/r/radar/bang") and vs.RE_R.fullmatch("/r/poster/folders")
    assert not vs.RE_R.fullmatch("/r/doi-ai")
