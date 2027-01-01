"""F2／F3：常見句型涵蓋不了的異常交給 LLM 寫成句子與 Impression，輸出後逐句比對關鍵字（CLAUDE.md 規則 2）。

流程：關鍵字（app/keywords.py）→ 常見句型（app/phrases.py）→ 其餘交給 LLM → 逐句比對 → 依輸入順序組合。

- LLM 只寫句子；段落順序、標題、Impression 的排列都由程式決定（依醫師輸入的順序，肺葉在前、other 在後）。
- 逐句比對只「標示」給醫師，不擋下、不改寫句子：每句列出出現了關鍵字沒有的大小、數字、日期、肺葉、
  左右側、部位、發現或判讀，以及沒有對應關鍵字的句子。比對用的詞表在本檔，待醫師確認。
- LLM 無法使用（未設定、忙碌、錯誤、輸出格式不對）時，該段改放關鍵字原文，規則產生的部分照常。
- 標示與提醒只寫位置（第幾段、第幾句）與類別，不回填關鍵字或 LLM 輸出（spec「Log」）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, Protocol

import yaml

from app.anatomy import allowed_sides, find_lobes, find_sides
from app.keywords import LOBES, ParsedKeywords
from app.llm import LLMBusy, LLMConfigError, LLMError, LLMTruncated
from app.phrases import LOBE_NAMES, PhraseResult, apply_phrases

EXAMPLES_PATH = Path(__file__).resolve().parent / "prompts" / "sentence_examples.yaml"
EXAMPLES: list[dict] = yaml.safe_load(EXAMPLES_PATH.read_text(encoding="utf-8"))

MAX_LLM_UNITS = 20          # 一次交給 LLM 的段落上限；超過就不送（prompt 太長、等太久）
MAX_PROMPT_CHARS = 12_000   # 約 3–4k tokens；Ollama 預設上下文長度有限（docs/risks.md）

Source = Literal["phrase", "llm", "keywords", "pending"]


class SupportsGenerateJson(Protocol):
    async def generate_json(self, prompt: str, schema: dict | None = None) -> dict: ...


# ---------- 結果 ----------

@dataclass(frozen=True)
class Sentence:
    text: str
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class Paragraph:
    kind: Literal["lobe", "other"]
    index: int                  # lobe：ParsedKeywords.findings 的索引；other：ParsedKeywords.other 的索引
    title: str | None           # 肺葉全名（首字大寫）；other 沒有標題，由組合報告時決定位置
    source: Source
    sentences: tuple[Sentence, ...]
    section: str | None = None  # 寬鬆輸入：統一格式的段落 key；None 時由組合報告決定


@dataclass(frozen=True)
class ImpressionItem:
    text: str
    source: Source
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class SentenceResult:
    paragraphs: tuple[Paragraph, ...]
    impression: tuple[ImpressionItem, ...]
    warnings: tuple[str, ...] = ()
    # rec 原文（句型沒用到時）；不交給 LLM，組合報告時再放進 Recommendation（A 由 rec_months 帶入模板）
    recommendation: str | None = None


# ---------- 交給 LLM 的單位 ----------

@dataclass(frozen=True)
class Item:
    id: str
    text: str


@dataclass(frozen=True)
class Unit:
    id: str                     # F1（肺葉，數字是輸入中的第幾個肺葉項目）、O1（other）
    kind: Literal["lobe", "other"]
    index: int
    title: str | None
    location: str | None        # 給 LLM 看的肺葉全名
    lobes: tuple[str, ...]
    items: tuple[Item, ...]
    section: str | None = None
    raw: bool = False           # 意思不明、照原文印，不交給 LLM（app/loose.py）
    line: int | None = None     # 寬鬆輸入的行號

    @property
    def order(self) -> tuple[int, int]:
        """肺部在前、其他在後；同類依輸入順序。"""
        lung = self.kind == "lobe" or self.section == "lungs"
        return (0 if lung else 1, self.index if self.line is None else self.line)

    @property
    def keyword_text(self) -> str:
        """LLM 無法使用時放進報告的關鍵字原文。"""
        return ", ".join(i.text for i in self.items) if self.kind == "lobe" else "; ".join(i.text for i in self.items)

    @property
    def keyword_impression(self) -> str:
        return f"{'/'.join(self.lobes)}: {self.keyword_text}" if self.lobes else self.keyword_text


def _title(lobes: tuple[str, ...]) -> str:
    return ", ".join(LOBE_NAMES[a].title() for a in lobes)


def build_units(parsed: ParsedKeywords) -> list[Unit]:
    """常見句型涵蓋不了的肺葉與所有 other，各成一個單位。"""
    phrases = apply_phrases(parsed)
    units: list[Unit] = []
    for i in phrases.unmatched:
        f = parsed.findings[i]
        uid = f"F{i + 1}"
        units.append(Unit(
            id=uid, kind="lobe", index=i, title=_title(f.lobes),
            location=" and ".join(LOBE_NAMES[a] for a in f.lobes), lobes=f.lobes,
            items=tuple(Item(f"{uid}.{n}", t) for n, t in enumerate(f.items, 1)),
            line=parsed.finding_lines[i] if parsed.finding_lines else None,
        ))
    for i, text in enumerate(parsed.other):
        uid = f"O{i + 1}"
        # other 一行是一個發現（逗號常是「發現, 部位」，例如 internal fixation plate, L clavicle），不再拆開
        place = parsed.places[i] if parsed.places else None
        texts = place.items if place else (text,)
        title = place.title if place else None
        units.append(Unit(id=uid, kind="other", index=i, title=title, location=title.lower() if title else None, lobes=(),
                          items=tuple(Item(f"{uid}.{n}", t) for n, t in enumerate(texts, 1)),
                          section=place.section if place else None, raw=bool(place and place.raw),
                          line=parsed.other_lines[i] if parsed.other_lines else None))
    return units


# ---------- prompt ----------

INSTRUCTIONS = """You write parts of a chest CT report draft in English from a radiologist's keywords. The radiologist reviews and signs the report.
Rules:
1. Use only what the keywords say. Never add a location, side, lobe, segment, size, number, date, comparison (such as stable, new, increased or decreased), diagnosis or finding that is not in the keywords. Do not write normal findings.
2. Copy every number and unit exactly as written in the keywords (for example 16.3mm becomes 16.3 mm). Do not convert units or round numbers.
3. "prev" followed by a size is the size on the prior study. "R/O", "c/r/o", "rule out", "DDx", "D/D" or "differential" followed by diagnoses is a differential diagnosis: list all of them together as possibilities, without the words R/O or rule out (for example "differential diagnosis includes infection, inflammation or metastasis"); never write any of them as suggested, likely or confirmed.
4. Write the single-letter side abbreviations R, Rt as "right" and L, Lt as "left" (for example L clavicle becomes left clavicle). Do not leave the abbreviations R/O, c/r/o, s/o, D/D or f/u in the sentences; "s/o" means "suggestive of".
5. Every keyword item must appear in at least one sentence. In "sources", list the ids of the keyword items each sentence is based on.
6. Write the findings of each id separately, in short sentences, in the style of the examples.
7. Write exactly one Impression item for each finding id, in the same order as the findings. Do not split one finding into several items. Each item lists its sources.
8. Mention the comparison date only when a keyword describes a comparison with the prior study.
9. Reply with JSON only, in the same form as the example outputs."""

_SENTENCE_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}}},
    "required": ["text", "sources"],
}
SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "sentences": {"type": "array", "items": _SENTENCE_SCHEMA}},
                "required": ["id", "sentences"],
            },
        },
        "impression": {"type": "array", "items": _SENTENCE_SCHEMA},
    },
    "required": ["findings", "impression"],
}


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _input_json(units: list[Unit], cmp_date: str | None) -> dict:
    return {
        "comparison_date": cmp_date,
        "findings": [
            {"id": u.id, "location": u.location, "items": [{"id": i.id, "text": i.text} for i in u.items]}
            for u in units
        ],
    }


def build_prompt(units: list[Unit], cmp_date: str | None) -> str:
    lines = [INSTRUCTIONS, "", "Examples:"]
    for ex in EXAMPLES:
        lines += [f"Input: {_dump(ex['input'])}", f"Output: {_dump(ex['output'])}", ""]
    lines += ["Now write the findings and Impression for this input.", f"Input: {_dump(_input_json(units, cmp_date))}"]
    return "\n".join(lines)


# ---------- 逐句比對（規則 2） ----------

_NUM = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
# 與 app/keywords.py 的大小相同（prev35mm 也算），否則關鍵字解析與比對不一致
_SIZE = re.compile(rf"(?<![0-9.])({_NUM}(?:\s*[x×*]\s*{_NUM})*)\s*(mm|cm)\b", re.IGNORECASE)
_NUMBER = re.compile(rf"(?<![0-9A-Za-z.]){_NUM}(?![0-9A-Za-z])")
_NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split()) if n >= 2}   # one／a 常只是冠詞，不算
_NUMBER_WORD = re.compile(rf"\b({'|'.join(_NUMBER_WORDS)})\b", re.IGNORECASE)

_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_DATES = [  # (pattern, 欄位順序)；依序比對並把比對到的部分清空，避免數字再被當成大小或數字
    (re.compile(r"(?<![0-9])([12][0-9]{3})\s*[./\-]+\s*([0-9]{1,2})\s*[./\-]+\s*([0-9]{1,2})(?![0-9])"), "ymd"),
    (re.compile(rf"\b{_MONTH}\s+([0-9]{{1,2}})(?:st|nd|rd|th)?,?\s+([12][0-9]{{3}})\b", re.IGNORECASE), "mdy"),
    (re.compile(rf"\b([0-9]{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH},?\s+([12][0-9]{{3}})\b", re.IGNORECASE), "dmy"),
    (re.compile(r"(?<![0-9])([12][0-9]{3})\s*[./\-]\s*([0-9]{1,2})(?![0-9./\-])"), "ym"),
    (re.compile(rf"\b{_MONTH}\s+([12][0-9]{{3}})\b", re.IGNORECASE), "my"),
]

# 部位與發現的詞表（同一組視為同義）。依序比對並清空，所以 ground-glass opacity 不會再算成 opacity。
_LOCATION_TERMS = [
    ("segment", r"\bsegment(?:s|al)?\b|\bS[0-9]{1,2}\b"),
    ("apical", r"\bapic(?:al|o\w*)\b"),
    ("anterior", r"\banterior(?:ly)?\b"),
    ("posterior", r"\bposterior(?:ly)?\b"),
    ("superior", r"\bsuperior(?:ly)?\b"),
    ("inferior", r"\binferior(?:ly)?\b"),
    ("lateral", r"\blateral(?:ly)?\b"),
    ("medial", r"\bmedial(?:ly)?\b"),
    ("basal", r"\bbas(?:al|ilar|es?)\b"),
    ("subpleural", r"\bsub-?pleural\b"),
    ("juxtapleural", r"\bjuxta-?pleura\w*"),
    ("fissural", r"\b(?:peri-?)?fissur\w*"),
    ("peripheral", r"\bperipher\w*"),
    ("central", r"\bcentral(?:ly)?\b"),
    ("hilar", r"\b(?:peri-?)?hil(?:ar|um|a)\b"),
    ("mediastinal", r"\bmediastin\w*"),
    ("pleural", r"\bpleura[l]?\b"),
]
_FINDING_TERMS = [
    ("ggo", r"\bGGOs?\b|\bground[- ]glass(?:\s+opacit(?:y|ies))?"),
    # 肺腺癌前驅病灶是不同的診斷（模擬 R5：AIS 被寫成 minimally invasive adenocarcinoma）；要排在 malignancy 前面
    ("aah", r"\bAAH\b|\batypical\s+adenomatous\s+hyperplasia\b"),
    ("ais", r"\bAIS\b|\badenocarcinoma\s+in\s+situ\b"),
    ("mia", r"\bMIA\b|\bminimally[- ]invasive(?:\s+adenocarcinoma)?\b"),
    ("nodule", r"\b(?:micro)?nodul\w*"),
    ("mass", r"\bmass(?:es)?\b"),
    ("consolidation", r"\bconsolidat\w*"),
    ("opacity", r"\bopacit(?:y|ies)\b"),
    ("infiltration", r"\binfiltrat\w*"),
    ("cavity", r"\bcavit\w*"),
    ("effusion", r"\beffusions?\b"),
    ("pneumothorax", r"\bpneumothora\w*|\bPTX\b"),
    ("embolism", r"\b(?:pulmonary\s+)?embol\w*|\bPE\b"),
    ("lymph node", r"\blymph\w*|\badenopath\w*|\bL\.?Ns?\b|\bLAPs?\b"),
    ("emphysema", r"\bemphysem\w*"),
    ("fibrosis", r"\bfibro\w*"),
    ("calcification", r"\bcalcif\w*"),
    ("atelectasis", r"\batelecta\w*"),
    ("bronchiectasis", r"\bbronchiect\w*|\bbrochiect\w*"),
    ("reticular", r"\bretic?ul\w*|\brecticul\w*"),
    ("honeycombing", r"\bhoneycomb\w*"),
    ("thickening", r"\bthicken\w*"),
    ("surgery", r"\bstitch\w*|\bsutur\w*|\bpost-?op\w*|\bsurg\w*|\boperat\w*|\blobectom\w*|\bresect\w*|\bVATS\b|\bwedge\b"),
    ("scar", r"\bscar\w*"),
    ("plaque", r"\bplaques?\b|\bplaues\b"),
    ("atherosclerosis", r"\batheroscler\w*"),
    ("cardiomegaly", r"\bcardiomegal\w*"),
    ("malignancy", r"\bmalignan\w*|\bcancer\w*|\b(?:adeno)?carcinoma\w*|\bneoplas\w*|\btumou?rs?\b"),
    ("metastasis", r"\bmetasta\w*|\bmeta\b"),
    ("benign", r"\bbenign\w*"),
    ("infection", r"\binfect\w*|\bpneumonia\w*|\btubercul\w*|\bTB\b"),
    ("inflammation", r"\binflam\w*"),
    ("fracture", r"\bfractur\w*"),
    # pin tail 可能是 pigtail 的筆誤，但不能由 LLM 決定：兩者分開，改寫或漏掉都會標示
    ("pin tail", r"\bpin[\s-]*tails?\b"),
    ("drain", r"\bpig[\s-]*tails?\b|\bcatheters?\b|\bchest\s+tubes?\b|\bdrain(?:s|age)?\b"),
    ("stable", r"\bstab(?:le|ility|ilized)\b|\bunchanged\b|\bno\s+(?:significant\s+)?(?:interval\s+)?change\b"),
    ("new", r"\bnew(?:ly)?\b"),
    ("increase", r"\bincreas\w*|\benlarg\w*|\bprogress\w*|\bgrow\w*|\blarger\b"),
    ("decrease", r"\bdecreas\w*|\bsmaller\b|\bregress\w*|\brespon\w*|\bshr[iu]nk\w*|\bimprov\w*|\breduc\w*"),
    # 程度、數量與「沒有急性變化」這類關鍵字沒寫、模型常自己加的詞（2026/12/29 實測 qwen3:8b）
    ("prominent", r"\bprominent\w*"),
    ("mild", r"\bmild\w*|\bminimal\w*|\bslight\w*"),
    ("moderate", r"\bmoderate\w*"),
    ("severe", r"\bsevere\w*|\bmarked\w*|\bextensive\w*"),
    ("multiple", r"\bmultiple\b|\bnumerous\b|\bseveral\b"),
    ("diffuse", r"\bdiffuse\w*"),
    ("acute", r"\bacute\w*"),
    ("residual", r"\bresidual\b"),
    ("complication", r"\bcomplicat\w*"),
]
# 判讀的不確定語氣：關鍵字沒有卻寫了（pneumonia → Pneumonia is suspected，反向測試 report_08），或關鍵字有卻沒寫
# （likely meta → metastasis）都標示。consistent with 等肯定說法醫師原文也常用，不比對
_UNCERTAIN = (r"\bsuspect\w*|\bsuspici\w*|\b(?:un)?likely\b|\bprobabl[ey]\b|\bpossibl[ey]\b|\bpossibilit\w*"
              r"|\bsuggest\w*|\bquestionabl[ey]\b|\bquestion\s+of\b|\bequivocal\b|\bindeterminate\b"
              r"|\bmay\s+(?:represent|be|reflect|indicate)\b|\bmight\b|\bcould\s+(?:represent|be)\b"
              r"|\bcannot\s+be\s+(?:excluded|ruled\s+out)\b|\bnot\s+(?:be\s+)?excluded\b"
              r"|(?<![\w/])(?:R/O|D/D)(?![\w/])|\brule\s+out\b|\bdifferential\b|\bDDx\b|\bfavou?r\w*"
              r"|\bconcern\w*|\bworrisome\b|\bpresum\w*|\bpotential\w*|[?？]|疑似|懷疑|可能"
              r"|(?<![\w/])(?:s/o|c/r/o)(?![\w/])|\bvs\b\.?|\bversus\b")
# 否定的判斷（unlikely）另成一類，先比對並清空，likely 與 unlikely 互換才會被標示
_UNLIKELY = r"\bunlikely\b|\bless\s+likely\b|\bnot\s+(?:likely|suspicious|suspected)\b|\bimprobabl[ey]\b"
_TERMS = [(name, "location", re.compile(p, re.IGNORECASE)) for name, p in _LOCATION_TERMS]
_TERMS += [(name, "finding", re.compile(p, re.IGNORECASE)) for name, p in _FINDING_TERMS]
_TERMS += [("unlikely", "certainty", re.compile(_UNLIKELY, re.IGNORECASE)),
           ("uncertain", "certainty", re.compile(_UNCERTAIN, re.IGNORECASE))]

_ISSUES = {
    "sizes": "出現關鍵字沒有的大小",
    "numbers": "出現關鍵字沒有的數字",
    "dates": "出現關鍵字沒有的日期",
    "lobes": "出現關鍵字沒有的肺葉",
    "sides": "出現關鍵字沒有的左右側",
    "location": "出現關鍵字沒有的部位",
    "finding": "出現關鍵字沒有的發現或判讀",
}
# 語氣逐項比對（句子只和它引用的關鍵字項目比），不放在 _ISSUES 的整段比對
HEDGE_ADDED = "這句寫了 suspected、likely、unlikely 等推測，但關鍵字沒有這樣寫，請確認或刪除"
HEDGE_DROPPED = "關鍵字寫了 R/O、likely、suspicious、unlikely 等推測，但這句沒有寫出來，請對照關鍵字補上"
HEDGE_MIXED = "這句把不同發現的關鍵字寫在一起，請確認 R/O、likely 等推測沒有寫到別的發現上"
ABBREVIATION_LEFT = "句子裡留著關鍵字的縮寫（R/O、c/r/o、s/o、f/u 等），請改成完整寫法"
# LLM 照抄縮寫（模擬 H7：with c/r/o meta）或寫成 includes rule out …（模擬 R4）。s/p 醫師原文也常用，不算
_LEFTOVER = re.compile(r"(?<![\w/])(?:c/r/o|r/o|s/o|d/d|f/u)(?![\w/])|\bDDx\b|\b(?:includes?|including)\s+rule\s+out\b",
                       re.IGNORECASE)
# GGN（ground-glass nodule）= GGO 類 + nodule，比對前先展開
_GGN = re.compile(r"\bGGNs?\b", re.IGNORECASE)
NEGATION_ADDED = "這句寫了「沒有」或「正常」，但關鍵字沒有這樣寫，請確認或刪除"
NEGATION_DROPPED = "關鍵字寫了「沒有」，但這句沒有寫出來，或寫成「有」，請對照關鍵字修改"
NO_SOURCE = "沒有對應的關鍵字"
WRONG_SOURCE = "對應的關鍵字不在這一段"


@dataclass
class Facts:
    sizes: set[tuple[str, str]] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    lobes: set[str] = field(default_factory=set)
    sides: set[str] = field(default_factory=set)
    location: set[str] = field(default_factory=set)
    finding: set[str] = field(default_factory=set)
    certainty: set[str] = field(default_factory=set)

    def __ior__(self, other: Facts) -> Facts:
        for name in vars(self):
            getattr(self, name).update(getattr(other, name))
        return self


def _norm_number(text: str) -> str:
    try:
        return format(Decimal(text).normalize(), "f")
    except InvalidOperation:
        return text


def _norm_date(kind: str, groups: tuple[str, ...]) -> str:
    if kind in ("ym", "my"):
        y, m = (groups[0], groups[1]) if kind == "ym" else (groups[1], str(_MONTHS.index(groups[0][:3].lower()) + 1))
        return f"{y}/{int(m):02d}"
    if kind == "ymd":
        y, m, d = groups
    elif kind == "mdy":
        m, d, y = str(_MONTHS.index(groups[0][:3].lower()) + 1), groups[1], groups[2]
    else:
        d, m, y = groups[0], str(_MONTHS.index(groups[1][:3].lower()) + 1), groups[2]
    try:
        return date(int(y), int(m), int(d)).strftime("%Y/%m/%d")
    except ValueError:
        return f"invalid:{y}/{m}/{d}"


def _blank(text: str, match: re.Match) -> str:
    return text[:match.start()] + " " * (match.end() - match.start()) + text[match.end():]


def extract(text: str, keyword: bool = False) -> Facts:
    """從一段文字抽出大小、數字、日期、肺葉、左右側、部位與發現詞。keyword=True 時也認單一字母的 R／L。"""
    facts = Facts()
    for pattern, kind in _DATES:
        for m in list(pattern.finditer(text)):
            facts.dates.add(_norm_date(kind, m.groups()))
            text = _blank(text, m)
    for m in list(_SIZE.finditer(text)):
        for n in re.findall(_NUM, m.group(1)):
            facts.sizes.add((_norm_number(n), m.group(2).lower()))
        text = _blank(text, m)
    facts.numbers.update(_norm_number(m.group()) for m in _NUMBER.finditer(text))
    facts.numbers.update(_NUMBER_WORDS[m.group(1).lower()] for m in _NUMBER_WORD.finditer(text))

    facts.lobes |= find_lobes(text)
    facts.sides |= find_sides(text, letters=keyword)

    text = _GGN.sub("ground-glass nodule", text)
    for name, kind, pattern in _TERMS:
        for m in list(pattern.finditer(text)):
            getattr(facts, kind).add(name)
            text = _blank(text, m)
    return facts


def _allowed(texts: list[str], lobes: set[str], cmp_date: str | None) -> Facts:
    allowed = Facts()
    for t in texts:
        allowed |= extract(t, keyword=True)
    allowed.lobes |= lobes
    allowed.numbers |= {n for n, _ in allowed.sizes}
    allowed.sides = allowed_sides(allowed.sides, allowed.lobes, bilateral_means_both=False)
    if cmp_date:
        allowed.dates.add(cmp_date)
    return allowed


def check_text(text: str, allowed: Facts) -> list[str]:
    found = extract(text)
    issues = [_ISSUES[name] for name in _ISSUES if getattr(found, name) - getattr(allowed, name)]
    if _LEFTOVER.search(text):
        issues.append(ABBREVIATION_LEFT)
    return issues


# ---------- 否定的比對：「有」不可寫成「沒有」，也不可自己加正常描述 ----------

_SEEN = (r"(?:seen|noted|found|identified|present|detected|evident|visible|observed|visuali[sz]ed"
         r"|demonstrated|appreciated)")
_CHANGE_TERMS = {"stable", "new", "increase", "decrease"}      # no change、not increased 說的是變化，不是沒有這個發現
_CHANGE = re.compile(r"\bchang\w*|\bdifferen\w*|\bgrowth\b", re.IGNORECASE)
# no change in the size of this GGO：否定的是變化，後面的 GGO 不算被否定
_ABOUT_CHANGE = re.compile(r"\s*(?:(?:evidence\s+of|interval|any|the|definite|obvious|further|apparent|significant|[a-z]{1,20}ly)\s+){0,4}"
                           r"(?:chang\w*|differen\w*|growth|increased?|decreased?|progress\w*|regress\w*)\b", re.IGNORECASE)
# no other nodule 不是說沒有 nodule，分開比對
_OTHER = re.compile(r"\b(?:other|additional|further|satellite|new|remaining)\b", re.IGNORECASE)
_OTHER_PREFIX = "other "
_NOT_NEGATION = re.compile(rf"{_UNLIKELY}|\bcannot\s+be\s+(?:excluded|ruled\s+out)\b|\bnot\s+(?:be(?:en)?\s+)?(?:excluded|ruled\s+out)\b"
                           r"|\bno\.?\s*[0-9]+\b(?!\s*-?\s*(?:mm|cm|[x×*])\b|\s*[×*])|\bclear[- ]cell\b", re.IGNORECASE)
# 否定的範圍到這些字為止（without calcification but with a cavity）
_CLAUSE_END = re.compile(r"\b(?:but|however|except|although|while|whereas|and\s+(?:an?|there)"
                         r"|(?<!associated )(?<!consistent )(?<!compatible )with)\b", re.IGNORECASE)
_NO = r"(?:\b(?:no|not|without|absence\s+of|negative\s+for|free\s+of|nor|neither|nil)\b|(?<!\w)w/o\b|無|沒有|未見)"
_ITEM = r"[^,;.]*"
# 逗號後面只有接成「A, B, or C」時才算在同一個否定裡
_NEGATED_AFTER = re.compile(rf"{_NO}((?:{_ITEM}(?:,{_ITEM}){{0,5}}?\b(?:or|nor)\b)?{_ITEM})", re.IGNORECASE)
# 以下兩種逐子句比對（_CLAUSE），不用「開頭任意文字＋標記」的寫法：沒有標點的超長文字會很慢
_CLAUSE = re.compile(r"[^,;.]+")
_NEGATED_BEFORE = re.compile(rf"\b(?:not\s+(?:[a-z]{{1,20}}ly\s+)?{_SEEN}|absent)\b|\(\s*-\s*\)|:\s*(?:no|none|nil|negative|absent)\b",
                             re.IGNORECASE)
_NON_PREFIX = re.compile(r"\bnon-?(?=[a-z]{4})([a-z]+)", re.IGNORECASE)          # noncalcified
_NORMAL_WORD = re.compile(r"\b(?:normal|unremarkable|clear|patent|intact)\b", re.IGNORECASE)
_PLAIN_WORDS = set("the a an is are was were be been of in on at to for and or any there evidence definite significant obvious "
                   "gross seen noted found identified present detected evident visible observed visualized other within "
                   "limits as by mm cm rul rml rll lul lll size appear appears lobe right left upper lower middle this that these it its which show shows".split())


@dataclass(frozen=True)
class Negation:
    """一個「沒有／正常」：terms 為詞表認得的發現；認不得時用 words 比對。unreadable：中文，看不出否定的是什麼。"""
    terms: frozenset[str]
    words: frozenset[str] = frozenset()
    unreadable: bool = False


def _negations(text: str) -> tuple[list[Negation], str]:
    """（所有否定與正常描述, 去掉否定後剩下的文字）。"""
    text = re.sub(r"(?<=[0-9])\.(?=[0-9])", "_", text)               # 小數點不是句點
    text = _CLAUSE_END.sub(";", _NOT_NEGATION.sub(" ", text))
    out: list[Negation] = []

    def words(span: str) -> frozenset[str]:
        return frozenset(w[:6] for w in re.findall(r"[a-z]{2,}", span.lower()) if w not in _PLAIN_WORDS)

    def take(span: str) -> str:
        found = extract(span).finding
        if _ABOUT_CHANGE.match(span):
            pass
        elif terms := found - _CHANGE_TERMS:
            prefix = _OTHER_PREFIX if _OTHER.search(span) else ""
            out.append(Negation(frozenset(prefix + t for t in terms)))
        elif not found and not _CHANGE.search(span):
            named = words(span)
            out.append(Negation(frozenset(), named, not named and bool(re.search(r"[\u4e00-\u9fff]", span))))
        return " ; "

    def prefixed(m: re.Match) -> str:                               # nonspecific、non-contrast 不是否定某個發現
        return take(m.group(1)) if extract(m.group(1)).finding else " "

    def before(m: re.Match) -> str:                                 # pleural effusion is not seen、calcification (-)
        clause = m.group()
        mark = _NEGATED_BEFORE.search(clause)
        return take(clause[:mark.start()]) + clause[mark.end():] if mark else clause

    def normal(m: re.Match) -> str:                                 # 只比對說的是哪個部位，不當成否定了某個發現
        clause = m.group()
        if not _NORMAL_WORD.search(clause):
            return clause
        out.append(Negation(frozenset(), words(_NORMAL_WORD.sub(" ", clause))))
        return " ; "

    text = _NON_PREFIX.sub(prefixed, _CLAUSE.sub(before, text))
    text = _NEGATED_AFTER.sub(lambda m: take(m.group(1)), text)
    return out, _CLAUSE.sub(normal, text)


def _backed(negation: Negation, others: list[Negation], affirmed: set[str] = frozenset()) -> bool:
    """這個否定在 others 裡也有。others 有看不出內容的否定（中文）時不判斷，當作有；
    但關鍵字明寫有的發現（affirmed）不可因此當成沒有。"""
    if any(o.unreadable for o in others) and not negation.terms & affirmed:
        return True
    if negation.unreadable:
        return bool(others)
    if negation.terms:
        known_terms = frozenset().union(*(o.terms for o in others))
        return all(t in known_terms or t.removeprefix(_OTHER_PREFIX) in known_terms for t in negation.terms)
    known = frozenset().union(*(o.words for o in others))
    return bool(negation.words & known) if negation.words else bool(others)


def negation_added(text: str, keywords: list[str]) -> bool:
    allowed = [n for k in keywords for n in _negations(k)[0]]
    affirmed = _affirmed(keywords)
    return any(not _backed(n, allowed, affirmed) for n in _negations(text)[0])


def _affirmed(keywords: list[str]) -> set[str]:
    """關鍵字寫「有」的發現。"""
    return set().union(*(extract(_negations(k)[1], keyword=True).finding for k in keywords))


def negation_dropped(text: str, keywords: list[str], must_write: bool, unit: list[str] | None = None) -> bool:
    """關鍵字說沒有的發現被寫成有；must_write 時，沒有寫出來也算。unit：同一段的所有關鍵字，其中寫「有」的不算寫反。"""
    parts = [_negations(k) for k in keywords]
    wanted = [n for found, _ in parts for n in found]
    written, rest = _negations(text)
    if must_write and any(not _backed(n, written) for n in wanted):
        return True
    denied = set().union(*(n.terms for n in wanted)) - _affirmed(unit or keywords)
    return bool(denied & extract(rest).finding)


# ---------- 解析 LLM 輸出並比對 ----------

def _clean(text) -> str | None:
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    return text or None


def _sources(value) -> list[str]:
    return [s for s in value if isinstance(s, str)] if isinstance(value, list) else []


@dataclass
class _Checked:
    sentences: dict[str, list[Sentence]]           # 單位 id → 句子（LLM 沒有產生的單位不在內）
    uncovered: list[str]                           # 有關鍵字沒有寫進句子的單位 id
    impression: list[tuple[tuple, ImpressionItem]]  # (排序鍵, 項目)
    impression_units: set[str]                     # Impression 有涵蓋的單位 id


def _verify(units: list[Unit], output: dict, cmp_date: str | None) -> _Checked:
    by_id = {u.id: u for u in units}
    item_unit = {i.id: u.id for u in units for i in u.items}
    allowed = {u.id: _allowed([i.text for i in u.items] + [u.location or ""], set(u.lobes), cmp_date)
               for u in units}

    keywords = {u.id: [i.text for i in u.items] for u in units}

    item_cert = {i.id: extract(i.text, keyword=True).certainty for u in units for i in u.items}

    def tone(text: str, cited_items: list[str], fallback: set[str]) -> tuple[set[str], list[str]]:
        """句子的語氣類別，與加了的提醒（比對引用的項目；沒有引用時比對 fallback）。"""
        cert = extract(text).certainty
        base = set().union(*(item_cert[x] for x in cited_items)) if cited_items else fallback
        return cert, [HEDGE_ADDED] if cert - base else []

    def dropped(cert: set[str], cited_items) -> bool:
        return bool(set().union(*(item_cert[x] for x in cited_items), set()) - cert)

    sentences: dict[str, list[Sentence]] = {}
    cited: dict[str, set[str]] = {u.id: set() for u in units}
    findings = output.get("findings") if isinstance(output, dict) else None
    for entry in findings if isinstance(findings, list) else []:
        uid = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(uid, str) or uid not in by_id or uid in sentences:
            continue
        out: list[Sentence] = []
        certs: list[set[str]] = []
        cites: dict[str, list[int]] = {}           # 項目 id → 引用它的句子
        raw = entry.get("sentences")
        for s in raw if isinstance(raw, list) else []:
            text = _clean(s.get("text")) if isinstance(s, dict) else None
            if text is None:
                continue
            sources = _sources(s.get("sources"))
            issues = check_text(text, allowed[uid])
            own = [x for x in sources if item_unit.get(x) == uid]
            if not sources or not any(x in item_unit for x in sources):
                issues.append(NO_SOURCE)
            elif len(own) < len(sources):
                issues.append(WRONG_SOURCE)
            cited[uid].update(own)
            if negation_added(text, keywords[uid]):
                issues.append(NEGATION_ADDED)
            cert, added = tone(text, own, allowed[uid].certainty)
            for x in own:
                cites.setdefault(x, []).append(len(out))
            certs.append(cert)
            out.append(Sentence(text, tuple(issues + added)))
        if out:
            # 關鍵字項目的語氣要出現在引用它的句子裡；漏了就標在最後一句引用它的句子
            for x, idxs in cites.items():
                if dropped(set().union(*(certs[n] for n in idxs)), [x]):
                    n = idxs[-1]
                    if HEDGE_DROPPED not in out[n].issues:
                        out[n] = Sentence(out[n].text, out[n].issues + (HEDGE_DROPPED,))
            # 沒有的發現要在這一段寫出來；標在最後一句引用該項目的句子
            for item in by_id[uid].items:
                if negation_dropped(" ".join(s.text for s in out), [item.text], must_write=True, unit=keywords[uid]):
                    n = cites.get(item.id, [len(out) - 1])[-1]
                    if NEGATION_DROPPED not in out[n].issues:
                        out[n] = Sentence(out[n].text, out[n].issues + (NEGATION_DROPPED,))
            sentences[uid] = out

    # 引用了關鍵字卻沒把發現寫出來（漏掉 nodules）也算沒寫進句子
    def missing(uid: str) -> bool:
        written = set().union(*(extract(s.text).finding for s in sentences[uid]))
        return bool(set().union(*(extract(i.text, keyword=True).finding for i in by_id[uid].items)) - written)

    uncovered = [uid for uid in sentences if cited[uid] != {i.id for i in by_id[uid].items} or missing(uid)]

    impression: list[tuple[tuple, frozenset[str], set[str], ImpressionItem]] = []   # (排序鍵, 單位 id, 引用的項目, 項目)
    covered: set[str] = set()
    raw_imp = output.get("impression") if isinstance(output, dict) else None
    for s in raw_imp if isinstance(raw_imp, list) else []:
        text = _clean(s.get("text")) if isinstance(s, dict) else None
        if text is None:
            continue
        items = [x for x in _sources(s.get("sources")) if x in item_unit]
        uids = {item_unit[x] for x in items}
        scope = [by_id[x] for x in sorted(uids)] or units
        context = Facts()
        for u in scope:
            context |= allowed[u.id]
        issues = check_text(text, context) + tone(text, items, context.certainty)[1]
        said = [k for u in scope for k in keywords[u.id]]
        if negation_added(text, said):
            issues.append(NEGATION_ADDED)
        if negation_dropped(text, said, must_write=False):   # Impression 可以省略沒有的特徵，但不可寫成有
            issues.append(NEGATION_DROPPED)
        if not uids:
            issues.append(NO_SOURCE)
        elif len(uids) > 1 and extract(text).certainty:   # 實測：LLL 的 R/O malignancy 被寫到 RUL 的結節
            issues.append(HEDGE_MIXED)
        covered |= uids
        # 同一段發現被拆成多條（prompt 規則 7 要求一條，模型不一定照做）：併進第一條，標示一併保留
        if len(uids) == 1:
            first = next((n for n, (_, u, _, _) in enumerate(impression) if u == frozenset(uids)), None)
            if first is not None:
                key, u, prev_items, prev = impression[first]
                impression[first] = (key, u, prev_items | set(items),
                                     ImpressionItem(f"{prev.text} {text}", "llm",
                                                    tuple(dict.fromkeys(prev.issues + tuple(issues)))))
                continue
        key = min((by_id[x].order for x in uids), default=(9, 0))
        impression.append((key, frozenset(uids), set(items), ImpressionItem(text, "llm", tuple(issues))))

    checked_imp = []
    certs = [extract(item.text).certainty for _, _, _, item in impression]
    flagged = [dropped(c, items) for c, (_, _, items, _) in zip(certs, impression)]
    # 有語氣的關鍵字項目沒有任何 Impression 條目引用，也沒寫出同類語氣（模擬 R4：漏掉 rule out malignancy）：
    # 標在該段最後一條
    cited_all = set().union(*(items for _, _, items, _ in impression))
    for uid in covered:
        entries = [n for n, (_, u, _, _) in enumerate(impression) if uid in u]
        written = set().union(*(certs[n] for n in entries))
        if any(item_cert[i.id] - written for i in by_id[uid].items if i.id not in cited_all):
            flagged[entries[-1]] = True
    for (key, _, _, item), drop in zip(impression, flagged):   # 合併後才看語氣：拆開的第二句可能才寫 likely
        if drop:
            item = ImpressionItem(item.text, item.source, item.issues + (HEDGE_DROPPED,))
        checked_imp.append((key, item))
    return _Checked(sentences, uncovered, checked_imp, covered)


def check_examples() -> list[str]:
    """prompt 內的範例逐句比對後的所有標示與提醒；應為空。"""
    problems: list[str] = []
    for n, ex in enumerate(EXAMPLES, 1):
        units = []
        for f in ex["input"]["findings"]:
            loc = f.get("location")
            lobes = tuple(sorted(extract(loc).lobes)) if loc else ()
            units.append(Unit(id=f["id"], kind="lobe" if loc else "other", index=len(units), title=None,
                              location=loc, lobes=lobes,
                              items=tuple(Item(i["id"], i["text"]) for i in f["items"])))
        checked = _verify(units, ex["output"], ex["input"].get("comparison_date"))
        for uid, sents in checked.sentences.items():
            problems += [f"範例 {n} {uid}：{i}" for s in sents for i in s.issues]
        problems += [f"範例 {n} {uid}：有關鍵字沒有寫進句子" for uid in checked.uncovered]
        problems += [f"範例 {n} 沒有產生 {u.id}" for u in units if u.id not in checked.sentences]
        problems += [f"範例 {n} Impression：{i}" for _, item in checked.impression for i in item.issues]
        problems += [f"範例 {n} Impression 缺少 {u.id}" for u in units if u.id not in checked.impression_units]
    return problems


# ---------- 組合 ----------

@dataclass(frozen=True)
class SentencePlan:
    """呼叫 LLM 前就能決定的部分：常見句型、要交給 LLM 的單位與 prompt。"""
    parsed: ParsedKeywords
    phrases: PhraseResult
    units: tuple[Unit, ...]
    prompt: str | None              # None：不需要 LLM，或異常項目太多不送
    warnings: tuple[str, ...] = ()


def plan_sentences(parsed: ParsedKeywords) -> SentencePlan:
    """parsed 必須沒有錯誤。"""
    phrases = apply_phrases(parsed)
    units = tuple(build_units(parsed))
    warnings = _other_lobe_warnings(parsed)
    asked = [u for u in units if not u.raw]
    if not asked:
        return SentencePlan(parsed, phrases, units, None, warnings)
    prompt = build_prompt(asked, parsed.cmp_date)
    if len(units) > MAX_LLM_UNITS or len(prompt) > MAX_PROMPT_CHARS:
        return SentencePlan(parsed, phrases, units, None,
                            warnings + (f"異常項目太多（上限 {MAX_LLM_UNITS} 項），未交給 LLM，已放入關鍵字原文",))
    return SentencePlan(parsed, phrases, units, prompt, warnings)


# 項目開頭就是肺葉縮寫（「LUL: 3mm nodule」「LUL 3mm nodule」），表示這是另一個肺葉的發現
_LEADING_LOBES = re.compile(r"\s*([A-Za-z]+(?:\s*/\s*[A-Za-z]+)*)\b")


def _other_lobe_warnings(parsed: ParsedKeywords) -> tuple[str, ...]:
    """肺葉那一行的某一項以別的肺葉開頭（模擬 R3：RML: …; LUL: 3mm nodule），句子會放進錯的段落，
    逐句比對也因為關鍵字有寫而不標示。只提醒，不擋。只看項目開頭：s/p RUL lobectomy、abutting the left upper
    lobe 這類順帶提到的肺葉不算（code review）。Lingula 屬於 LUL，互相不算。"""
    warnings = []
    for f in parsed.findings:
        own = set(f.lobes)
        if own & {"LUL", "Lingula"}:
            own |= {"LUL", "Lingula"}
        extra: set[str] = set()
        for item in f.items:
            m = _LEADING_LOBES.match(item)
            tokens = re.split(r"\s*/\s*", m.group(1)) if m else []
            if tokens and all(t.lower() in LOBES for t in tokens):
                extra |= {LOBES[t.lower()] for t in tokens} - own
        extra = sorted(extra)
        if extra:
            warnings.append(f"「{'/'.join(f.lobes)}」那一行寫了其他肺葉（{'、'.join(extra)}），不同肺葉請分開寫一行")
    return tuple(warnings)


LLM_NOT_CONFIGURED = "LLM 未設定，異常句已放入關鍵字原文"


def llm_warning(exc: LLMError) -> str:
    """LLM 錯誤對應的固定提醒（不含例外訊息）。"""
    if isinstance(exc, LLMBusy):
        return "LLM 忙碌中（排隊逾時），異常句已放入關鍵字原文"
    if isinstance(exc, LLMTruncated):
        return "LLM 輸出太長被截斷，異常句已放入關鍵字原文；可減少一次輸入的項目"
    if isinstance(exc, LLMConfigError):
        return "LLM 設定有誤（請管理者檢查環境變數），異常句已放入關鍵字原文"
    return "LLM 無法使用，異常句已放入關鍵字原文"


async def write_sentences(parsed: ParsedKeywords, client: SupportsGenerateJson | None) -> SentenceResult:
    """parsed 必須沒有錯誤。client 為 None 表示 LLM 未設定。"""
    plan = plan_sentences(parsed)
    warnings = list(plan.warnings)
    output = None
    if plan.prompt is not None:
        if client is None:
            warnings.append(LLM_NOT_CONFIGURED)
        else:
            try:
                output = await client.generate_json(plan.prompt, SCHEMA)
            except LLMError as exc:
                warnings.append(llm_warning(exc))
    return assemble(plan, output, warnings)


def assemble(plan: SentencePlan, output: dict | None, warnings: list[str] | tuple[str, ...] = (),
             pending: bool = False) -> SentenceResult:
    """組合段落與 Impression。output 為 None 時交給 LLM 的段落放關鍵字原文；
    pending=True 表示 LLM 還在排隊或生成，這些段落標為 pending（內容仍是關鍵字原文）。"""
    parsed, phrases, units = plan.parsed, plan.phrases, plan.units
    warnings = list(warnings)
    fallback: Source = "pending" if pending else "keywords"
    checked = _verify([u for u in units if not u.raw], output, parsed.cmp_date) if output is not None else None

    # 段落：句型與 LLM 依輸入順序，肺葉在前、other 在後
    blocks: list[tuple[tuple, Paragraph, Unit | None]] = []
    def phrase_order(i: int) -> tuple[int, int]:
        return (0, parsed.finding_lines[i] if parsed.finding_lines else i)

    for m in phrases.matched:
        blocks.append((phrase_order(m.finding), Paragraph("lobe", m.finding, m.title, "phrase", (Sentence(m.text),)), None))
    for u in units:
        if checked and u.id in checked.sentences:
            para = Paragraph(u.kind, u.index, u.title, "llm", tuple(checked.sentences[u.id]), u.section)
        else:
            para = Paragraph(u.kind, u.index, u.title, "keywords" if u.raw else fallback, (Sentence(u.keyword_text),),
                             u.section)
        blocks.append((u.order, para, u))
    blocks.sort(key=lambda b: b[0])
    paragraphs = tuple(p for _, p, _ in blocks)
    number = {u.id: n for n, (_, _, u) in enumerate(blocks, 1) if u}

    if checked:
        for u in units:
            if u.id not in checked.sentences and not u.raw:
                warnings.append(f"第 {number[u.id]} 段 LLM 沒有產生句子，已放入關鍵字原文")
        warnings += [f"第 {number[uid]} 段有關鍵字沒有寫進句子" for uid in checked.uncovered]

    # Impression：依輸入順序；LLM 漏掉的段落放關鍵字原文；D 的追蹤句放最後
    items: list[tuple[tuple, ImpressionItem]] = [
        (phrase_order(m.finding), ImpressionItem(m.impression, "phrase")) for m in phrases.matched]
    if checked:
        items += checked.impression
    for u in units:
        if not checked or u.id not in checked.impression_units:
            items.append((u.order, ImpressionItem(u.keyword_impression, "keywords" if u.raw else fallback)))
            if checked and not u.raw:
                warnings.append(f"Impression 缺少第 {number[u.id]} 段的發現，已放入關鍵字原文")
    items.sort(key=lambda x: x[0])
    impression = [item for _, item in items]
    if phrases.impression_tail:
        impression.append(ImpressionItem(phrases.impression_tail, "phrase"))

    recommendation = parsed.rec if parsed.rec and not phrases.rec_used else None
    return SentenceResult(paragraphs, tuple(impression), tuple(warnings), recommendation)
