"""關鍵字解析（docs/spec.md「關鍵字輸入格式」）。只用規則，不交給 LLM。

一行一項，「名稱: 內容」（半形或全形冒號，名稱不分大小寫）：
    格式: A                 A–E（舊格式）；沒寫這一行就用統一格式（U）
    CMP: 2023/12/18         比較的舊片日期，輸出統一為 YYYY/MM/DD
    RUL: ...                異常所在肺葉（縮寫見 config/checks.yaml 的 lobes；可寫多個，如 RML/RLL）
    other: ...              肺以外的發現（可多行）
    rec: ...                建議與追蹤時間
肺葉內容以逗號分成多個關鍵字；`prev 35mm` 是舊片大小；`R/O`、`rule out`、`DDx`、`D/D`、`differential`
後面以逗號接的診斷是一項鑑別診斷，遇到分號、大小、prev 或狀態詞（stable、new…）為止。

解析不了的地方回報第幾行、不猜（例如只有年月的日期、無效的肺葉縮寫）。
錯誤訊息只寫行號與類別，不回填輸入內容（spec「Log」）；可以附上正確寫法（固定文字）。
名稱與「格式」「CMP」的值接受全形英數（中文輸入法），內容照原文。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

CHECKS_PATH = Path(__file__).resolve().parent.parent / "config" / "checks.yaml"
LOBES: dict[str, str] = {k.lower(): k for k in yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["lobes"]}
FORMATS = ("A", "B", "C", "D", "E")   # 可以在「格式:」寫的舊格式
UNIFIED = "U"                         # 沒寫「格式:」時的統一格式
_LABELS = {"格式": "格式", "cmp": "CMP", "rec": "rec"}

_LINE = re.compile(r"\s*([^:：]+?)\s*[:：]\s*(.*?)\s*$")
_LOBE_SEP = re.compile(r"\s*(?:[/,+&]|\band\b)\s*", re.IGNORECASE)
# 只接受半形數字（\d 在 Python 會比對全形數字）
_NUM = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"   # 也接受 .5
_SIZE = re.compile(rf"(?<![0-9.])({_NUM}(?:\s*[x×*]\s*{_NUM})*)\s*(mm|cm)\b", re.IGNORECASE)
_DATE = re.compile(r"([0-9]{4})[./\- ]+([0-9]{1,2})[./\- ]+([0-9]{1,2})[./\- ]*")
_MONTHS = re.compile(r"(?<![0-9.])([0-9]+(?:\s*(?:-|~|\bto\b)\s*[0-9]+)?)\s*(?:months?|mos?|ms|m)\b", re.IGNORECASE)
_RANGE_SEP = re.compile(r"\s*(?:-|~|\bto\b)\s*", re.IGNORECASE)
_PREV = re.compile(r"\bprev\b", re.IGNORECASE)   # 整個字；prevascular 不算
_ITEM_SEP = re.compile(r"[,，;；]")
# 鑑別診斷（R/O infection, inflammation or metastasis）：從標記所在的項目起，後面以逗號接的診斷併成一項
# （拆開後 LLM 會把其中一個寫成 suggested；反向測試 report_09）。遇到分號、大小、prev 或狀態詞
# （stable、new、increased…、f/u）就結束，這些照舊各自成項
_DIFFERENTIAL = re.compile(r"(?<![\w/])(?:c/r/o|r/o|rule\s+out|ddx|d/d|differential)(?![\w/])", re.IGNORECASE)
_STATUS = re.compile(r"\b(?:prev|stable|unchanged|new|increas\w*|decreas\w*|progress\w*|regress\w*|response"
                     r"|resolv\w*|enlarg\w*|shrink\w*|follow\w*)\b|\bf/u\b", re.IGNORECASE)
# 全形英數與符號（Ｕ+FF01–FF5E）與全形空白 → 半形。只用在名稱與「格式」「CMP」的值；肺葉、other、rec 的內容照原文
_HALFWIDTH = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)} | {0x3000: 0x20}
_LOBE_LIST = "、".join(LOBES.values())
_CHINESE_LOBE = re.compile(r"[左右]?[上中下]葉|舌葉|肺葉")
_NO_COLON = "名稱後面要加冒號，例如「RUL: nodule 5mm」"
_UNKNOWN = f"無法辨識的項目，請用 格式、CMP、rec、other 或肺葉縮寫（{_LOBE_LIST}）"
# 兩側或整側肺（both lungs、Bil、Lt lung…）沒有對應的名稱（模擬 Y1–Y3）
_WHOLE_LUNG = re.compile(r"\b(?:both|bil\w*|lungs?)\b|^(?:r'?t|l'?t|right|left)\b", re.IGNORECASE)
_WHOLE_LUNG_MESSAGE = "兩側或整側肺請寫成多個肺葉（例如「RUL/RML/RLL: …」），或寫在「other: 」後面"


def _halfwidth(text: str) -> str:
    return text.translate(_HALFWIDTH)


@dataclass(frozen=True)
class Size:
    value: str   # 照輸入的數字，不換算單位（例如 "16.3"、"2.3 x 1.5"）
    unit: str    # mm 或 cm


@dataclass(frozen=True)
class LobeFinding:
    lobes: tuple[str, ...]           # 肺葉縮寫（checks.yaml 的寫法）
    items: tuple[str, ...]           # 以逗號分開的關鍵字，照原文
    sizes: tuple[Size, ...] = ()     # 目前大小
    prev_sizes: tuple[Size, ...] = ()  # prev 後面的舊片大小


@dataclass(frozen=True)
class Place:
    """寬鬆輸入（app/loose.py）的非肺葉發現要放的位置。"""
    section: str | None              # U.yaml 的段落 key；None 放 Others
    title: str | None                # 段落內的小標題（Right Lung、Both Lungs）
    items: tuple[str, ...]           # 合成一項的各行原文（手術與縫線）
    raw: bool = False                # 意思不明：照原文印，不交給 LLM


@dataclass(frozen=True)
class ParsedKeywords:
    format: str | None = None
    cmp_date: str | None = None
    findings: tuple[LobeFinding, ...] = ()
    other: tuple[str, ...] = ()
    rec: str | None = None
    rec_months: str | None = None    # rec 中的追蹤月數，例如 "3"、"3-6"
    errors: tuple[str, ...] = ()
    # 以下由寬鬆輸入填入：other 各項的位置，與 findings、other 在輸入中的行號（決定順序）
    places: tuple[Place | None, ...] = ()
    finding_lines: tuple[int, ...] = ()
    other_lines: tuple[int, ...] = ()


def parse_keywords(text: str) -> ParsedKeywords:
    values: dict[str, str | None] = {}
    findings: list[LobeFinding] = []
    other: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()

    for n, raw in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        if not raw.strip():
            continue
        m = _LINE.fullmatch(raw)
        if not m:
            first = _halfwidth(raw).split()[0].lower()
            known = first in _LABELS or first == "other" or first in LOBES
            errors.append(f"第 {n} 行：{_NO_COLON if known else '請寫成「名稱: 內容」'}")
            continue
        key, value = _halfwidth(m.group(1)).strip(), m.group(2)
        lower = key.lower()
        if not value:
            errors.append(f"第 {n} 行：沒有內容")
            continue

        if lower in _LABELS:
            if lower in seen:
                errors.append(f"第 {n} 行：{_LABELS[lower]} 重複")
                continue
            seen.add(lower)
            if lower in ("格式", "cmp"):
                value = _halfwidth(value).strip()
            if lower == "格式":
                if value.upper() in FORMATS:
                    values["format"] = value.upper()
                else:
                    errors.append(f"第 {n} 行：格式只能是 A–E")
            elif lower == "cmp":
                normalized = normalize_date(value)
                if normalized:
                    values["cmp_date"] = normalized
                else:
                    errors.append(f"第 {n} 行：比較日期無法辨識，請寫成 YYYY/MM/DD")
            else:
                values["rec"] = value
            continue
        if lower == "other":
            other.append(value)
            continue

        tokens = [t for t in _LOBE_SEP.split(key) if t]
        if any(t.lower() in LOBES for t in tokens):
            if all(t.lower() in LOBES for t in tokens):
                findings.append(_finding(tuple(LOBES[t.lower()] for t in tokens), value))
            else:
                errors.append(f"第 {n} 行：肺葉縮寫無法辨識，可用：{_LOBE_LIST}")
            continue
        if _CHINESE_LOBE.search(key):
            errors.append(f"第 {n} 行：肺葉請用英文縮寫：{_LOBE_LIST}")
        elif _WHOLE_LUNG.search(key):
            errors.append(f"第 {n} 行：{_WHOLE_LUNG_MESSAGE}")
        else:
            errors.append(f"第 {n} 行：{_UNKNOWN}")

    if "格式" not in seen:
        values["format"] = UNIFIED

    rec = values.get("rec")
    months = _MONTHS.search(rec) if rec else None
    return ParsedKeywords(
        format=values.get("format"), cmp_date=values.get("cmp_date"), findings=tuple(findings),
        other=tuple(other), rec=rec, rec_months=_RANGE_SEP.sub("-", months.group(1)) if months else None,
        errors=tuple(errors),
    )


def _split_items(value: str) -> list[str]:
    items: list[str] = []
    differential = False                      # 上一項是鑑別診斷，逗號後的診斷接在後面
    for piece in re.split(r"([,，;；])", value):
        if piece in (",", "，", ";", "；"):
            if piece in (";", "；"):
                differential = False
            elif differential:
                items[-1] += piece
            continue
        text = piece.strip()
        if differential and text and not _SIZE.search(text) and not _STATUS.search(text):
            items[-1] += piece.rstrip()
            continue
        if differential:                       # 診斷之後遇到大小、prev 或狀態詞：鑑別診斷結束
            items[-1] = items[-1].rstrip(",，")
        differential = bool(_DIFFERENTIAL.search(text))
        items.append(text)
    if items and differential:
        items[-1] = items[-1].rstrip(",，")
    return [i.strip() for i in items if i.strip()]


def _finding(lobes: tuple[str, ...], value: str) -> LobeFinding:
    items = tuple(i for i in _split_items(value) if i)
    sizes, prev = sizes_of(items)
    return LobeFinding(lobes=lobes, items=items, sizes=sizes, prev_sizes=prev)


def sizes_of(items: tuple[str, ...]) -> tuple[tuple[Size, ...], tuple[Size, ...]]:
    """（目前大小, 舊片大小）"""
    sizes: list[Size] = []
    prev: list[Size] = []
    for item in items:
        # 同一個關鍵字中，prev 之後的大小是舊片大小（例如 "16.3mm (prev 35mm)"）
        marker = _PREV.search(item)
        cut = marker.start() if marker else len(item)
        for m in _SIZE.finditer(item):
            (prev if m.start() >= cut else sizes).append(Size(m.group(1), m.group(2).lower()))
    return tuple(sizes), tuple(prev)


def normalize_date(value: str) -> str | None:
    """2023/12/18、2023.12./14、2023/6/29 → YYYY/MM/DD；只有年月或日期不存在時回傳 None（不補日）。"""
    m = _DATE.fullmatch(value)
    if not m:
        return None
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return d.strftime("%Y/%m/%d")
