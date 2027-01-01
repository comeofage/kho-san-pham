"""Danh bạ Đội AI (phiếu DA-B1; docs/doi-ai.md §6, §4.3, §7.1).

- doc_danh_ba: đọc frontmatter các file `~/.claude/agents/(aff|culiapp)-*.md` (CHỈ ĐỌC, không thực thi).
- QUYEN_AGENT / MO_HINH / AGENT_THEO_LOAI / THAM_SO_CHO_PHEP: bảng hằng số trong code.
- loc_tham_so: lọc tham số đề xuất theo danh sách trắng của loại việc.
- suy_trang_thai: suy trạng thái bảng đội từ danh sách việc + trạng thái chat.

Nội dung file agent là DỮ LIỆU: làm sạch ký tự điều khiển, cắt độ dài, KHÔNG đọc quyền từ file.
Chỉ stdlib + `MODEL_CLAUDE` của danh_muc; KHÔNG import doi_ai_vai.
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pathlib import Path

from .danh_muc import MODEL_CLAUDE

log = logging.getLogger(__name__)

# ---------- Quyền (§7): bảng trong code, không đọc từ file agent ----------
QUYEN_KHONG = 0       # chưa cấp quyền: nút chat vô hiệu
QUYEN_CHI_DOC = 1     # Read, Glob, Grep
QUYEN_GIAO_VIEC = 2   # mức 1 + phát khối đề xuất việc (việc thật qua /api/viec)
# Mức 3 (toàn quyền) chỉ dự trữ enum, KHÔNG gán cho agent nào ở GĐ1.
QUYEN_TOAN_QUYEN = 3

QUYEN_AGENT: dict[str, int] = {
    "aff-dung-video": QUYEN_GIAO_VIEC,
    "aff-kich-ban": QUYEN_GIAO_VIEC,
    "aff-muse": QUYEN_GIAO_VIEC,
    "aff-poster": QUYEN_GIAO_VIEC,
    "aff-radar": QUYEN_GIAO_VIEC,
    "aff-san-pham": QUYEN_GIAO_VIEC,
    "aff-taovideo": QUYEN_KHONG,  # R18 (§15): chờ I1' chứng minh ghi đè được lời từ chối của agent
    "aff-voice": QUYEN_GIAO_VIEC,
    "culiapp-architect": QUYEN_CHI_DOC,
    "culiapp-automation": QUYEN_CHI_DOC,
    "culiapp-backend": QUYEN_CHI_DOC,
    "culiapp-reviewer": QUYEN_CHI_DOC,
    "culiapp-skill": QUYEN_CHI_DOC,
    "culiapp-ui": QUYEN_CHI_DOC,
    "culiapp-web": QUYEN_CHI_DOC,
}

# ---------- Model (§6.4) ----------
# ID model hãng khác CHƯA đo (R8) nên KHÔNG viết ra: `id` của mục chưa cắm chỉ là tên hãng.
MO_HINH: list[dict] = [
    {"id": MODEL_CLAUDE, "hang": "claude", "ten": "Claude Sonnet", "trang_thai": "san_sang"},
    {"id": "gemini", "hang": "gemini", "ten": "Gemini (chưa cắm)", "trang_thai": "chua_cam"},
    {"id": "openai", "hang": "openai", "ten": "ChatGPT / Codex (chưa cắm)", "trang_thai": "chua_cam"},
]

# ---------- Chủ kho (§5.1): khớp USER_MAY_NHA ở worker.js ----------
CHU_KHO: frozenset[str] = frozenset({"nhan", "comeofage"})

# ---------- Loại việc <-> agent (§6.2) ----------
# Khoá = mã loại việc, giá trị = mã agent. Ba loại sau là bảng tĩnh GẦN ĐÚNG (UI ghi "ước lượng"):
AGENT_THEO_LOAI: dict[str, str] = {
    "radar_ban_tin": "aff-radar",
    "phan_tich_uid": "aff-san-pham",
    "muse_clip": "aff-muse",
    "poster_len_lich": "aff-poster",
    "taovideo": "aff-taovideo",
    "voice_pv": "aff-voice",
    "voice_genmax": "aff-voice",
    "poster_day_folder": "aff-poster",
}
LOAI_UOC_LUONG: frozenset[str] = frozenset({"voice_pv", "voice_genmax", "poster_day_folder"})

# ---------- Danh sách trắng tham số đề xuất (§7.1) ----------
# KHÔNG có: wm, gia, folder_id, tài khoản đăng, đường dẫn. Loại không có mục = đề xuất bị bỏ.
THAM_SO_CHO_PHEP: dict[str, frozenset[str]] = {
    "radar_ban_tin": frozenset({"top_n", "chay_bu"}),
    "phan_tich_uid": frozenset({"uid"}),
    "muse_clip": frozenset({"uid", "du_an", "mau", "thoi_luong", "ti_le"}),
    "poster_len_lich": frozenset({"so_video_ngay"}),
    "taovideo": frozenset({"uid", "du_an_a", "du_an_b"}),
    "voice_pv": frozenset({"uid", "du_an", "me"}),
    "voice_genmax": frozenset({"uid", "du_an", "me"}),
    "poster_day_folder": frozenset({"uid", "du_an"}),
}

# ---------- Đọc file agent ----------
_TOI_DA_BYTE_DOC = 64 * 1024
_TOI_DA_MO_TA = 200
_TOI_DA_TEN = 80
_TOI_DA_CONG_CU = 50
_TOI_DA_KHOA_BO = 40
_TOI_DA_BYTE_THAN = 16 * 1024
_TEN_FILE = re.compile(r"(aff|culiapp)-[a-z0-9][a-z0-9-]*\.md")
_TIEU_DE = re.compile(r"^\[(Phòng [^·\]]+?) · Cấp (\d) · ([^\]]+)\]")
_KHOA_FM = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*)$")
_KHOI_CHU = {">", "|", ">-", "|-", ">+", "|+"}


def _lam_sach(chu: object, toi_da: int) -> str:
    """Bỏ ký tự điều khiển/định dạng (kể cả bidi), gộp khoảng trắng, cắt ≤ toi_da ký tự."""
    if not isinstance(chu, str):
        return ""
    ra = []
    for c in chu:
        if c.isspace():
            ra.append(" ")
        elif unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue
        else:
            ra.append(c)
    sach = " ".join("".join(ra).split())
    if len(sach) > toi_da:
        sach = sach[: toi_da - 1].rstrip() + "…"
    return sach


def _bo_nhay(gia_tri: str) -> str:
    gia_tri = gia_tri.strip()
    if len(gia_tri) >= 2 and gia_tri[0] == '"' and gia_tri[-1] == '"':
        try:
            kq = json.loads(gia_tri)
            return kq if isinstance(kq, str) else gia_tri[1:-1]
        except ValueError:
            return gia_tri[1:-1]
    if len(gia_tri) >= 2 and gia_tri[0] == "'" and gia_tri[-1] == "'":
        return gia_tri[1:-1].replace("''", "'")
    return gia_tri


def _tach_frontmatter(van_ban: str) -> dict[str, str] | None:
    """Khối `---` đầu file → {khoá: giá trị chuỗi}. Không có/không đóng → None. Không ném."""
    dong = van_ban.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not dong or dong[0].strip() != "---":
        return None
    ket = next((i for i in range(1, len(dong)) if dong[i].strip() == "---"), None)
    if ket is None:
        return None
    kq: dict[str, str] = {}
    i = 1
    while i < ket:
        m = _KHOA_FM.match(dong[i])
        i += 1
        if not m:
            continue
        khoa, gia_tri = m.group(1), m.group(2).strip()
        if gia_tri in _KHOI_CHU:  # block scalar: gom các dòng thụt vào
            phan = []
            while i < ket and (not dong[i].strip() or dong[i][:1] in (" ", "\t")):
                phan.append(dong[i].strip())
                i += 1
            gia_tri = " ".join(p for p in phan if p)
        else:
            gia_tri = _bo_nhay(gia_tri)
        kq.setdefault(khoa, gia_tri)
    return kq


def _lam_sach_than(chu: str, toi_da_byte: int) -> str:
    """Thân prompt: giữ xuống dòng/tab, bỏ ký tự điều khiển/định dạng (kể cả bidi), cắt ≤ toi_da_byte byte UTF-8."""
    ra = []
    for c in chu:
        if c in ("\n", "\t"):
            ra.append(c)
        elif c.isspace():
            ra.append(" ")
        elif unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue
        else:
            ra.append(c)
    sach = "".join(ra).strip()
    tho = sach.encode("utf-8")
    if len(tho) > toi_da_byte:
        sach = tho[:toi_da_byte].decode("utf-8", errors="ignore").rstrip()
    return sach


def _tach_than(van_ban: str) -> str:
    """Phần thân sau khối frontmatter `---`. Không có/không đóng frontmatter → "". Không ném."""
    dong = van_ban.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not dong or dong[0].strip() != "---":
        return ""
    ket = next((i for i in range(1, len(dong)) if dong[i].strip() == "---"), None)
    if ket is None:
        return ""
    return _lam_sach_than("\n".join(dong[ket + 1:]), _TOI_DA_BYTE_THAN)


def _doc_dau_file(duong: Path) -> str | None:
    try:
        with open(duong, "rb") as f:
            tho = f.read(_TOI_DA_BYTE_DOC)
    except OSError as e:
        log.warning("không đọc được file agent %s: %s", duong.name, e)
        return None
    return tho.decode("utf-8", errors="replace")


def _tach_cong_cu(gia_tri: str | None) -> list[str]:
    if not gia_tri:
        return []
    gia_tri = gia_tri.strip()
    if gia_tri.startswith("[") and gia_tri.endswith("]"):
        gia_tri = gia_tri[1:-1]
    ra: list[str] = []
    for phan in gia_tri.split(","):
        ten = _lam_sach(_bo_nhay(phan), _TOI_DA_TEN)
        if ten and ten not in ra:
            ra.append(ten)
        if len(ra) >= _TOI_DA_CONG_CU:
            break
    return ra


def _muc_agent(duong: Path, ma: str, nhom: str) -> dict:
    van_ban = _doc_dau_file(duong) or ""
    fm = _tach_frontmatter(van_ban)
    phong = cap = vai_tro = "?"
    mo_ta = ""
    prompt_than = _tach_than(van_ban)
    cong_cu: list[str] = []
    quyen = QUYEN_AGENT.get(ma, QUYEN_KHONG)
    if fm is not None:
        ten_fm = _lam_sach(fm.get("name", ""), _TOI_DA_TEN)
        if ten_fm and ten_fm != ma:
            # `--agent` tìm theo `name`: lệch tên file thì không cấp quyền (an toàn mặc định).
            log.warning("file agent %s có name=%r lệch tên file: không cấp quyền", duong.name, ten_fm)
            quyen = QUYEN_KHONG
        mo_ta_tho = _lam_sach(fm.get("description", ""), 100_000)
        m = _TIEU_DE.match(mo_ta_tho)
        if m:
            phong, cap, vai_tro = m.group(1).strip(), m.group(2), m.group(3).strip()
            mo_ta_tho = mo_ta_tho[m.end():].strip()
        mo_ta = _lam_sach(mo_ta_tho, _TOI_DA_MO_TA)
        cong_cu = _tach_cong_cu(fm.get("tools"))
    return {
        "ma": ma,
        "ten_hien": vai_tro if vai_tro != "?" else ma,
        "phong": phong,
        "cap": cap,
        "vai_tro": vai_tro,
        "cong_cu": cong_cu,
        "mo_ta": mo_ta,
        "prompt_than": prompt_than,
        "nhom": nhom,
        "quyen": quyen,
    }


def _thu_muc_agent(thu_muc: str | os.PathLike | None) -> Path:
    if thu_muc is not None:
        return Path(thu_muc)
    env = os.environ.get("KHO_AGENTS_DIR", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".claude" / "agents"


def doc_danh_ba(thu_muc: str | None = None) -> list[dict]:
    """Danh bạ agent `aff-*`/`culiapp-*` (chỉ đọc). Thư mục thiếu → []. Bỏ qua tvc-tho.md, *.bak-*, symlink."""
    goc = _thu_muc_agent(thu_muc)
    ra: list[dict] = []
    try:
        with os.scandir(goc) as it:
            ung_vien = sorted(it, key=lambda e: e.name)
            for e in ung_vien:
                m = _TEN_FILE.fullmatch(e.name)
                if not m:
                    continue
                try:
                    if e.is_symlink() or not e.is_file(follow_symlinks=False):
                        continue
                except OSError as err:
                    log.warning("bỏ qua %s: %s", e.name, err)
                    continue
                ra.append(_muc_agent(Path(e.path), e.name[:-3], m.group(1)))
    except OSError as e:
        log.warning("không quét được thư mục agent %s: %s", goc, e)
        return []
    ra.sort(key=lambda d: (d["nhom"] != "aff", d["ma"]))
    return ra


# ---------- Model ----------

def mo_hinh_san_sang(ma_mo_hinh: object) -> bool:
    """True khi id nằm trong allowlist MO_HINH với trạng thái `san_sang`."""
    return isinstance(ma_mo_hinh, str) and any(
        m["id"] == ma_mo_hinh and m["trang_thai"] == "san_sang" for m in MO_HINH)


# ---------- Lọc tham số đề xuất (§7.1 bước 2) ----------

def loc_tham_so(loai: str, tham_so: dict) -> tuple[dict, list[str]]:
    """(tham số đã lọc, khoá đã bỏ). Chỉ giữ khoá thuộc THAM_SO_CHO_PHEP[loai]. Không ném, không sửa đầu vào."""
    if not isinstance(tham_so, dict):
        return {}, []
    cho_phep = THAM_SO_CHO_PHEP.get(loai) if isinstance(loai, str) else None
    giu: dict = {}
    bo: list[str] = []
    for khoa, gia_tri in tham_so.items():
        if cho_phep is not None and isinstance(khoa, str) and khoa in cho_phep:
            giu[khoa] = gia_tri
        else:
            bo.append(_lam_sach(khoa if isinstance(khoa, str) else repr(khoa), _TOI_DA_KHOA_BO))
    return giu, sorted(set(bo))


# ---------- Trạng thái bảng đội (§6.2) ----------
_TRANG_THAI_VIEC = {"dang_chay": "ban", "cho_duyet": "cho_chu", "can_tra_loi": "cho_chu", "cho": "xep_hang"}
_UU_TIEN = ("ban", "cho_chu", "xep_hang")


def _tom_tat(ket_qua: object) -> str:
    if isinstance(ket_qua, str) and len(ket_qua) <= 100_000:
        try:
            ket_qua = json.loads(ket_qua)
        except ValueError:
            return ""
    if isinstance(ket_qua, dict):
        return _lam_sach(ket_qua.get("tom_tat"), _TOI_DA_MO_TA)
    return ""


def _khoa_moi_nhat(v: dict) -> tuple[str, str, str]:
    return (str(v.get("cap_nhat_luc") or ""), str(v.get("tao_luc") or ""), str(v.get("id") or ""))


def suy_trang_thai(agent: str, viec_mo: list[dict], chat: dict | None) -> dict:
    """{trang_thai: ranh|ban|cho_chu|xep_hang, viec_gan_nhat: dict | None}.

    Ưu tiên khi nhiều trạng thái: ban > cho_chu > xep_hang > ranh. Chỉ tính dòng việc mà
    AGENT_THEO_LOAI gán cho `agent`; chat đang chạy (`trang_thai == "dang_chay"`) tính là "ban".
    `viec_gan_nhat` lấy từ mọi dòng của agent được đưa vào (kể cả đã đóng), dạng gọn (không lộ tham_so).
    """
    cua_agent = [
        v for v in (viec_mo if isinstance(viec_mo, list) else [])
        if isinstance(v, dict) and isinstance(v.get("loai"), str) and AGENT_THEO_LOAI.get(v["loai"]) == agent
    ]
    co = {_TRANG_THAI_VIEC[v["trang_thai"]] for v in cua_agent
          if isinstance(v.get("trang_thai"), str) and v["trang_thai"] in _TRANG_THAI_VIEC}
    if isinstance(chat, dict) and chat.get("trang_thai") == "dang_chay":
        co.add("ban")
    trang_thai = next((t for t in _UU_TIEN if t in co), "ranh")
    gan_nhat = None
    if cua_agent:
        v = max(cua_agent, key=_khoa_moi_nhat)
        gan_nhat = {
            "id": str(v.get("id") or ""),
            "loai": v["loai"],
            "trang_thai": str(v.get("trang_thai") or ""),
            "luc": str(v.get("cap_nhat_luc") or v.get("tao_luc") or ""),
            "tom_tat": _tom_tat(v.get("ket_qua")),
        }
    return {"trang_thai": trang_thai, "viec_gan_nhat": gan_nhat}
