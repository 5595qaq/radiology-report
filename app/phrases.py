"""常見句型：用 config/formats/*.yaml 的 phrases（醫師原文）產生固定句子。只用規則，不交給 LLM。

句型只在「該肺葉的每個關鍵字都由句型涵蓋」時使用；多了任何關鍵字（例如大小、prev、其他發現）、
寫了多個肺葉、缺比較日期，整段就留給 LLM（#12），不丟掉醫師的資訊，也不讓句型說出關鍵字沒有的內容。

    C stable_ggo        `RUL: GGO 4 mm, stable` ＋ CMP；大小只收 mm（照原文數字，不換算）
    A post_op_change    `RUL: post-op thickening + stitches, stable` ＋ CMP
    D small_nodule_followup  `rec: follow up 12m` → Impression 最後一行
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

from app.formats import FORMATS
from app.keywords import CHECKS_PATH, LobeFinding, ParsedKeywords

LOBE_NAMES: dict[str, str] = yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["lobes"]

# 句型與需要的欄位；設定檔被改得對不上時讓程式無法啟動，不輸出缺字的句子
_REQUIRED = {
    "A": {"post_op_change": {"lobe"}, "post_op_impression": {"lobe", "cmp_date"}},
    "C": {"stable_ggo": {"size_mm", "lobe_abbr", "cmp_date"}, "stable_ggo_impression": {"size_mm", "lobe_abbr", "cmp_date"}},
    "D": {"small_nodule_followup": set()},
}
_REQUIRED["U"] = {**_REQUIRED["C"], **_REQUIRED["A"]}   # 統一格式：C 與 A 的句型都適用
PHRASES: dict[str, dict[str, str]] = {fmt: dict(FORMATS[fmt].phrases) for fmt in _REQUIRED}
for _fmt, _keys in _REQUIRED.items():
    for _key, _fields in _keys.items():
        _text = PHRASES[_fmt].get(_key)
        if _text is None or set(re.findall(r"{(\w+)}", _text)) != _fields:
            raise ValueError(f"config/formats/{_fmt}.yaml 的 phrases.{_key} 與程式預期的欄位不符")

# 畫面上告訴醫師「這樣寫會套用常見句型」的寫法，連同前提條件的那幾行（A、C 需有 CMP；D 需有肺葉病灶）。
# 測試逐一確認只寫這幾行就真的會套用（tests/test_phrases.py）。
PHRASE_EXAMPLES: dict[str, tuple[str, ...]] = {
    "A": ("CMP: 2023/12/18\nRUL: post-op thickening + stitches, stable",),
    "C": ("CMP: 2023/12/18\nLUL: GGO 4 mm, stable",),
    "D": ("RML: dense nodule 3.5mm\nrec: follow up 12m",),
    "U": ("CMP: 2023/12/18\nLUL: GGO 4 mm, stable", "CMP: 2023/12/18\nRUL: post-op thickening + stitches, stable"),
}

_I = re.IGNORECASE
_STABLE = re.compile(r"stable", _I)
_GGO = re.compile(r"(?:ggo|ground[- ]glass opacity)\s*[0-9.]+\s*mm|[0-9.]+\s*mm\s*(?:ggo|ground[- ]glass opacity)", _I)
_THICK = r"post[- ]?op(?:erative)?\s+(?:interlobular\s+)?thickening"
_STITCH = r"(?:surgical\s+)?stitch(?:es)?"
_POST_OP_BOTH = re.compile(rf"{_THICK}\s*(?:\+|&|and|with)\s*{_STITCH}", _I)
_POST_OP_THICK = re.compile(_THICK, _I)
_POST_OP_STITCH = re.compile(_STITCH, _I)
_FOLLOWUP_12 = re.compile(r"(?:f/u|follow[- ]?up)\s+(?:in\s+)?12\s*(?:months?|mos?|ms|m)", _I)


@dataclass(frozen=True)
class PhraseMatch:
    finding: int        # ParsedKeywords.findings 的索引
    title: str          # 段落標題（肺葉全名，例如 Right Upper Lobe）
    text: str           # Findings 段落
    impression: str     # Impression 的一條


@dataclass(frozen=True)
class PhraseResult:
    matched: tuple[PhraseMatch, ...]
    unmatched: tuple[int, ...]           # 沒有句型可用、要交給 LLM 的肺葉（索引）
    impression_tail: str | None = None   # D：接在 Impression 最後的追蹤句
    rec_used: bool = False               # rec 已由句型表達，不必再交給 LLM


def apply_phrases(parsed: ParsedKeywords) -> PhraseResult:
    if parsed.errors or parsed.format is None:
        raise ValueError("關鍵字有錯誤，請先修正")
    fmt = parsed.format
    matched: list[PhraseMatch] = []
    unmatched: list[int] = []
    for i, finding in enumerate(parsed.findings):
        match = _match(fmt, finding, parsed.cmp_date)
        if match:
            matched.append(PhraseMatch(i, *match))
        else:
            unmatched.append(i)

    tail = None
    # 追蹤句講的是病灶的穩定性，沒有輸入任何肺葉病灶時不用
    if fmt == "D" and parsed.findings and parsed.rec and _FOLLOWUP_12.fullmatch(parsed.rec.strip()):
        tail = PHRASES["D"]["small_nodule_followup"]
    return PhraseResult(tuple(matched), tuple(unmatched), tail, tail is not None)


def is_phrase_item(text: str) -> bool:
    """這一項加上 stable 就能套用統一格式的句型。"""
    return bool(_GGO.fullmatch(text) or _POST_OP_BOTH.fullmatch(text))


def _match(fmt: str, finding: LobeFinding, cmp_date: str | None) -> tuple[str, str, str] | None:
    if len(finding.lobes) != 1 or cmp_date is None or finding.prev_sizes:
        return None
    abbr = finding.lobes[0]
    name = LOBE_NAMES[abbr]
    title = name.title()
    rest = [i for i in finding.items if not _STABLE.fullmatch(i)]
    if len(rest) == len(finding.items):          # 一定要有 stable
        return None

    if fmt == "C" or (fmt == "U" and len(rest) == 1 and _GGO.fullmatch(rest[0])):
        if len(rest) != 1 or not _GGO.fullmatch(rest[0]) or len(finding.sizes) != 1:
            return None
        size = finding.sizes[0]
        if size.unit != "mm":
            return None
        values = {"size_mm": size.value, "lobe_abbr": abbr, "cmp_date": cmp_date}
        return title, PHRASES[fmt]["stable_ggo"].format(**values), PHRASES[fmt]["stable_ggo_impression"].format(**values)

    if fmt in ("A", "U"):
        if finding.sizes:
            return None
        both = len(rest) == 1 and _POST_OP_BOTH.fullmatch(rest[0])
        split = (len(rest) == 2 and _POST_OP_THICK.fullmatch(rest[0]) and _POST_OP_STITCH.fullmatch(rest[1]))
        if not (both or split):
            return None
        return (title, PHRASES[fmt]["post_op_change"].format(lobe=name),
                PHRASES[fmt]["post_op_impression"].format(lobe=name, cmp_date=cmp_date))
    return None
