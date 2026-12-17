from __future__ import annotations

import re

# Ký tự hay nhầm giữa chữ và số trên biển số Việt Nam khi OCR trong điều kiện thiếu sáng/mờ
_OCR_CONFUSION_TABLE = str.maketrans({
    "O": "0",
    "D": "0",
    "Q": "0",
    "I": "1",
    "L": "1",
    "Z": "2",
    "S": "5",
    "G": "6",
    "B": "8",
})

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]")

_FOUR_WHEELER_TYPES = frozenset({"Ô tô", "Xe tải", "Xe buýt", "Xe van"})
_TWO_WHEELER_TYPES = frozenset({"Xe máy", "Xe đạp"})


def clean_plate(plate: str | None) -> str:
    if not plate:
        return ""
    return _NON_ALNUM_RE.sub("", plate.upper().strip())


def ocr_confusion_normalize(plate: str | None) -> str:
    """Chuẩn hóa các cặp ký tự dễ nhầm của OCR biển số (O/D/Q->0, B->8, S->5, I/L->1, Z->2, G->6)."""
    return clean_plate(plate).translate(_OCR_CONFUSION_TABLE)


def damerau_levenshtein(s1: str, s2: str) -> int:
    """Khoảng cách Damerau-Levenshtein giữa 2 chuỗi biển số."""
    n, m = len(s1), len(s2)
    if n == 0:
        return m
    if m == 0:
        return n
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if s1[i - 1] == s2[j - 1] else 1
            best = min(
                d[i - 1][j] + 1,
                d[i][j - 1] + 1,
                d[i - 1][j - 1] + cost,
            )
            if i > 1 and j > 1 and s1[i - 1] == s2[j - 2] and s1[i - 2] == s2[j - 1]:
                best = min(best, d[i - 2][j - 2] + cost)
            d[i][j] = best
    return d[n][m]


def plate_similarity(plate_a: str | None, plate_b: str | None) -> tuple[bool, float, str]:
    """
    So sánh 2 biển số theo 3 mức:
    - Trùng khớp hoàn toàn (`exact`) -> (True, 1.0)
    - Trùng sau chuẩn hóa nhầm lẫn OCR (`ocr_equiv`) -> (True, 0.95)
    - Sai lệch <= 1 ký tự / chứa chuỗi con khi dài >= 6 (`fuzzy_1char`) -> (True, >=0.80)
    """
    a = clean_plate(plate_a)
    b = clean_plate(plate_b)
    if not a or not b:
        return False, 0.0, "missing"
    if a == b:
        return True, 1.0, "exact"

    na = ocr_confusion_normalize(a)
    nb = ocr_confusion_normalize(b)
    if na == nb:
        return True, 0.95, "ocr_equiv"

    min_len = min(len(na), len(nb))
    max_len = max(len(na), len(nb))
    dist = damerau_levenshtein(na, nb)
    score = max(0.0, 1.0 - (dist / float(max_len)))

    if min_len >= 6 and dist <= 1:
        return True, max(score, 0.85), "fuzzy_1char"
    if min_len >= 6 and (na in nb or nb in na) and (max_len - min_len) <= 2:
        return True, max(score, 0.80), "fuzzy_substr"
    return False, round(score, 3), "mismatch"


def are_vehicle_types_compatible(type_in: str | None, type_out: str | None) -> bool:
    """Kiểm tra tính tương thích loại xe vào/ra (nhóm 4 bánh vs nhóm 2 bánh)."""
    if not type_in or not type_out:
        return True
    tin = type_in.strip()
    tout = type_out.strip()
    if tin == tout:
        return True
    if tin in _FOUR_WHEELER_TYPES and tout in _FOUR_WHEELER_TYPES:
        return True
    if tin in _TWO_WHEELER_TYPES and tout in _TWO_WHEELER_TYPES:
        return True
    return False


def evaluate_exit_comparison(
    *,
    known_plate: str | None,
    ai_exit_plate: str | None,
    entry_type: str | None = None,
    exit_type: str | None = None,
    ai_color_match: bool | None = None,
    color_reason: str | None = None,
    no_plate_sentinel: str = "__NONE__",
) -> tuple[str, str, bool | None]:
    """
    Quyết định mở cổng khi đối chiếu ảnh Vào vs ảnh Ra:
    - Biển số là yếu tố chính để tự động mở cổng (`auto_open`).
    - Màu xe & loại xe KHÔNG tự chặn cổng khi biển số khớp hoàn toàn, chỉ dùng làm:
      (1) điều kiện an toàn cho khớp mờ OCR khi biển bị mờ 1 ký tự,
      (2) phát hiện tráo biển giữa 2 dòng xe khác hẳn nhau (Ô tô <-> Xe máy),
      (3) đẩy cảnh báo mềm lên hàng đợi Cloud SOC để nhân viên xem song song 2 ảnh Vào/Ra.
    """
    kp = "" if (not known_plate or known_plate == no_plate_sentinel) else clean_plate(known_plate)
    ep = clean_plate(ai_exit_plate)

    if not are_vehicle_types_compatible(entry_type, exit_type):
        return (
            "soc_pending",
            f"Cảnh báo tráo biển: Lệch loại phương tiện ({entry_type} → {exit_type}) — Chờ Cloud SOC duyệt",
            False if kp and ep else None,
        )

    if not ep:
        return (
            "soc_pending",
            "Camera ra chưa đọc được biển số — Chờ Cloud SOC đối chiếu ảnh Vào/Ra",
            None,
        )

    if not kp:
        # Lúc vào chưa có biển (vd cam vào khuất/mờ), lúc ra đọc được biển & không lệch loại
        if ai_color_match is False:
            return (
                "soc_pending",
                f"Phiên vào chưa có biển số và màu xe khác biệt ({color_reason or 'lệch màu'}) — Chờ Cloud SOC duyệt",
                None,
            )
        return (
            "auto_open",
            f"Cập nhật biển số lúc ra ({ep}) và tương thích thuộc tính xe · Tự mở cổng",
            True,
        )

    is_match, _score, mode = plate_similarity(kp, ep)
    if mode in ("exact", "ocr_equiv"):
        note = ""
        if ai_color_match is False:
            note = " (ghi chú: màu nhận diện khác ánh sáng, chỉ lưu đối chiếu)"
        label = "Khớp biển số vào/ra" if mode == "exact" else f"Khớp biển số OCR tương đương ({kp} ≈ {ep})"
        return "auto_open", f"{label} ({ep}) · Tự mở cổng{note}", True

    if is_match:
        # Khớp mờ 1 ký tự -> dùng thêm màu xe để tránh ghép nhầm sang xe khác có biển gần giống
        if ai_color_match is False:
            return (
                "soc_pending",
                f"Biển gần khớp ({kp} ≈ {ep}) nhưng khác màu xe — Chờ Cloud SOC đối chiếu 2 ảnh",
                False,
            )
        return (
            "auto_open",
            f"Khớp mờ OCR ({kp} ≈ {ep}) + đồng nhất loại/màu xe · Tự mở cổng",
            True,
        )

    return (
        "soc_pending",
        f"Lệch biển số (Vào: {kp} / Ra: {ep}) — Chờ Cloud SOC đối chiếu 2 ảnh",
        False,
    )
