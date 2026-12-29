"""寬鬆輸入：一行寫一個發現，不必寫「名稱:」（docs/decisions.md 2026/12/29）。只用規則，不交給 LLM。

    non-contrast                                  → 顯影劑
    Stable calcified nodules in LUL               → 肺葉（Lungs 段）
    No cardiomegaly                               → 否定句：已有正常句就不重複印
    S/P vertebroplasty of wedge deformity of T12  → Chest Wall and Bones

原本的「RUL: …」「CMP: …」「other: …」「rec: …」照舊，由 app/keywords.py 解析；寫了「格式:」就完全照舊寫法。
資訊不足或有兩種意思時不猜，列成問題（Question）請醫師回答；沒回答就照原文處理並提醒。
同一份輸入＋同一組答案永遠得到同樣的結果；伺服器不保存答案，前端每次一起送。
問題與提醒只寫行號與固定文字，不回填輸入內容（spec「Log」）；錯字提醒的字取自詞表。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

import yaml

from app.anatomy import find_lobes, find_sides, side_of
from app.keywords import CHECKS_PATH, LOBES, UNIFIED, LobeFinding, ParsedKeywords, Place, normalize_date, parse_keywords, sizes_of
from app.phrases import is_phrase_item

_I = re.IGNORECASE
SKIP = "skip"
MAX_LINE = 1000                    # 一行超過就不分析，照原文放 Others（避免比對太久）
MAX_OPEN = 3                       # 同時顯示的未回答問題數
LUNGS, HEART, PLEURA, AIRWAYS = "lungs", "heart_great_vessels", "pleura", "airways"
NODES, BONES, ABDOMEN = "lymph_nodes", "chest_wall_bones", "upper_abdomen"

# ---------- 詞表（待醫師確認） ----------

# checks.yaml 的錯字取自現有報告；這裡是輸入時另外看到的
_TYPOS: dict[str, str] = {**yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["misspellings"],
                          "meduastinum": "mediastinum", "mediastium": "mediastinum", "bronchietasis": "bronchiectasis",
                          "cardiomegally": "cardiomegaly", "effussion": "effusion", "noduel": "nodule"}
_TYPO = re.compile(r"\b(" + "|".join(map(re.escape, _TYPOS)) + r")\b", _I)

_LUNG = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b|\bground[- ]glass\b|\bconsolidat\w*"
                   r"|\bopacit\w*|\binfiltrat\w*|\bcavit\w*|\bbronchiect\w*|\bemphysem\w*|\bfibro\w*|\batelecta\w*"
                   r"|\breticul\w*|\bhoneycomb\w*|\binterstitial\b|\btree[- ]in[- ]bud\b|\bbulla\w*|\bscar\w*|\bpneumoni\w*"
                   r"|\blungs?\b|\bpulmonary\b|\bgranuloma\w*|\bpatch\w*|\bmosaic\b|\bair[- ]trapping\b", _I)
_SECTIONS = [  # 依序比對；一行可屬多個部位
    (NODES, re.compile(r"\blymph\w*|\bL\.?\s?Ns?\b|\badenopath\w*|\bmediastin\w*|\bhilar\b|\bthym\w*", _I)),
    (BONES, re.compile(r"\bvertebr\w*|\bspin(?:e|al)\b|\bribs?\b|\bstern(?:um|al)\b|\bclavic\w*|\bscapul\w*|\bbon(?:e|es|y)\b"
                       r"|\bosseous\b|\bfractur\w*|\bspondyl\w*|\bscoliosis\b|\bwedge\s+deformit\w*|\bchest\s+wall\b"
                       r"|\bmastectom\w*|\bbreasts?\b|\b[CTL][0-9]{1,2}\b", _I)),
    (HEART, re.compile(r"\bcardi\w*|\bheart\b|\bpericardi\w*|\bcoronary\b|\baort\w*|\baneurysm\w*|\batheroscler\w*"
                       r"|\bpulmonary\s+(?:arter\w*|embol\w*)|\bembolism\b|\bCABG\b|\bpacemaker\b|\bvalv\w*", _I)),
    (PLEURA, re.compile(r"\bpleural?\s+(?:effusion|thicken|plaque|nodul|mass|calcif)\w*|\bpneumothora\w*|\bh(?:a)?emothora\w*"
                        r"|\bhydrothora\w*|\bempyema\b|\bpleural\s+(?:or|and)\s+pericardial\b", _I)),
    (AIRWAYS, re.compile(r"\btrache\w*|\bmain\s+bronch\w*|\bendobronchial\b|\bcarina\w*", _I)),
    (ABDOMEN, re.compile(r"\bliver\b|\bhepat\w*|\badrenal\w*|\bspleen\b|\bsplen\w*|\bkidneys?\b|\brenal\b|\bgallbladder\b"
                         r"|\bgallstones?\b|\bpancrea\w*|\bstomach\b|\bgastr\w*|\bbiliary\b|\bcholecyst\w*", _I)),
]
_NECK = re.compile(r"\bthyroid\w*", _I)                     # 沒有對應段落，直接放 Others，不必提醒

_LUNG_SURGERY = re.compile(r"\bVATS\b|\bthoracotom\w*|\bwedge\s+resect\w*|\blobectom\w*|\bsegmentectom\w*|\bpneumonectom\w*", _I)
_SURGERY = re.compile(_LUNG_SURGERY.pattern + r"|\bresect\w*|\bsurg\w*|\boperat\w*|\bop\b|\bstitch\w*|\bsutur\w*|\bstaple\w*", _I)
_AFTER = re.compile(r"\b(?:s/p|status[- ]post|post|after|following)\s+", _I)
# 切除與否有兩種意思的只有局部病灶；支氣管擴張這類不會問
_FOCAL = re.compile(r"\b(?:micro)?nodul\w*|\bmass(?:es)?\b|\btumou?rs?\b|\blesions?\b|\bGG[ON]s?\b|\bcancers?\b|\w*carcinoma\w*", _I)
_STILL_THERE = re.compile(r"\brecur\w*|\bresidual\b|\bnew(?:ly)?\b|\bstable\b|\bunchanged\b|\b(?:in|de)creas\w*|\bprogress\w*", _I)

# 行尾停在形容詞或連接詞：句子可能接到下一行
_UNFINISHED = re.compile(r"\b(?:reticular|patchy|calcified|spiculated|ill[- ]defined|linear|multiple|small|tiny|subcentimeter"
                         r"|focal|diffuse|irregular|solid|ground[- ]glass|mild|and|with|of|in|the)\s*,?\s*$", _I)
_COMPARISON = re.compile(r"\bstable\b|\bunchanged\b|\bno\s+(?:interval\s+)?change\b|\bnew(?:ly)?\b|\binterval\b|\bprev\b"
                         r"|\b(?:in|de)creas\w*\s+(?:in\s+)?size\b|\bprogress\w*|\bregress\w*", _I)

_NO_CONTRAST = re.compile(r"\bnon[- ]?contrast\w*|\bwithout\s+(?:iv\s+|intravenous\s+)?contrast\b|\bno\s+(?:iv\s+)?contrast\b"
                          r"|\bunenhanced\b|(?:無|沒打|沒有打|未打)顯影劑?", _I)
_CONTRAST = re.compile(r"\b(?:with|post)[- ]+(?:iv\s+|intravenous\s+)?contrast\b(?!\s+enhancement)|\bcontrast[- ]enhanced\b"
                       r"|\bcontrast\s+(?:chest\s+)?CT\b|\bCECT\b|(?:有打?|打)顯影劑?", _I)
_CT_WORDS = re.compile(r"\b(?:HR)?CT\b|\b(?:of|the|chest|thorax|scan|exam\w*|iv|and|report)\b|[\s().,:;\-]", _I)
_COMMAND = re.compile(r"\s*(?:please\s+)?(?:write|generate|create|make|draft|give)\b.*\breport\b", _I)

_NEGATIVE = re.compile(r"\s*(?:there\s+is\s+)?(?:no|without|absence\s+of|negative\s+for)\b(?!\s+(?:interval\s+|significant\s+)?changes?\b)", _I)
_NORMAL = re.compile(r"\b(?:normal|unremarkable|clear|patent)\b", _I)
_BUT = re.compile(r"\b(?:but|however|except)\b", _I)
_LN_SITE = r"(?:(?:mediastinal|mediastinum|hilar|axillary|supraclavicular)(?:\s*(?:,|/|\bor\b|\band\b)\s*|\s+))*"
_COVERED = [  # 這些否定的內容已寫在 U.yaml 的正常句
    (HEART, re.compile(r"\bcardiomegaly\b|\b(?:heart|cardiac)\s+enlargement\b|\benlarged\s+heart\b"
                       r"|\b(?:pleural\s+(?:or|and)\s+)?pericardial\s+effusions?\b|\b(?:thoracic\s+)?aortic\s+aneurysms?\b", _I)),
    (NODES, re.compile(rf"\bmediastin(?:al|um)\s+mass(?:es)?\b|\b(?:enlarged\s+)?{_LN_SITE}lymphadenopath\w*"
                       rf"|\benlarged\s+{_LN_SITE}(?:lymph\s*nodes?|L\.?Ns?)\b", _I)),
    (PLEURA, re.compile(r"\bpleural\s+(?:effusions?|thickening|nodularity)\b|\bpleural\s+(?:or|and)\s+pericardial\s+effusions?\b", _I)),
    (LUNGS, re.compile(r"\b(?:(?:pulmonary|lung)\s+)?(?:nodules?|mass(?:es)?)\b|\bconsolidations?\b", _I)),
    (BONES, re.compile(r"\bchest\s+wall\s+mass(?:es)?\b|\b(?:lytic|sclerotic|bone|bony|osseous)\s+lesions?\b", _I)),
    (ABDOMEN, re.compile(r"\b(?:liver|hepatic|adrenal)\s+(?:nodules?|mass(?:es)?|lesions?)\b", _I)),
]
_FILLER = re.compile(r"\b(?:there|is|are|no|without|absence|negative|for|evidence|of|definite|significant|obvious|gross|suspicious"
                     r"|or|and|nor|the|a|an|in|noted|seen|both|bilateral|lungs?|chest)\b|[\s.,/;]", _I)

_BULLET = re.compile(r"^\s*(?:[-•*·]\s+|[0-9]{1,2}[.)、]\s+)")
# 同一行寫了幾句：分號，或 4 個字母以上的字後面的句點（approx. 5 mm 不拆）
_SENTENCE = re.compile(r"[;；]\s*|(?<=[A-Za-z]{4})\.\s+(?=[A-Za-z])|(?<=\b[LR][UML]L)\.\s+(?=[A-Za-z])|(?<=[cm]m)\.\s+(?=[A-Za-z])")
_DATE = r"[0-9]{4}[./\-]\s*[0-9]{1,2}[./\-]\s*[0-9]{1,2}"
_CMP_LINE = re.compile(rf"\s*(?:cmp|compar\w*|prior|previous)\b(?:\s+(?:to|with|the|chest|CT|study|exam|scan|dated?|prior|previous))*\s*({_DATE})\s*\.?\s*$", _I)
_COMPARISON_KEY = re.compile(r"\s*comparison\s*[:：]", _I)
_CMP_INSIDE = re.compile(rf"\b(?:compar\w*\s+(?:to|with)|prior\s+CT|previous\s+CT)\b[^0-9]{{0,30}}({_DATE})", _I)
_REC = re.compile(r"\s*(?:(?:suggest|recommend|advise)\w*\b.*"
                  r"|(?:f/u|follow[- ]?up)\b.*[0-9]+\s*(?:m|mos?|months?|w|weeks?|y|years?)\b.*)$", _I)
_KEYED = re.compile(r"\s*([^:：]+?)\s*[:：]")
_LEVELS = re.compile(r"\b([CTL])([0-9]{1,2})\s*[,/]\s*(?=[0-9]{1,2}\b(?!\s*(?:mm|cm)\b))", _I)   # T12,11 → T12, T11


_SECTION_NAMES = {NODES: "縱隔與淋巴結", BONES: "骨頭與胸壁", HEART: "心臟與血管", PLEURA: "肋膜", AIRWAYS: "氣道", ABDOMEN: "上腹部"}
# 幾個發現連在同一行、沒有標點（貼上時換行不見）：大寫開頭的這些字常是下一個發現的開始
_NEXT_FINDING = re.compile(r"(?<=[A-Za-z0-9)])\s+(?=(?:No|S/P|Status post|Bilateral|Both|Right|Left|Rt|Lt|Stable|New|Multiple|Mild"
                           r"|Subcentimeter|Small|Calcified|Enlarged|RUL|RML|RLL|LUL|LLL)\s)")
_NOT_AN_END = re.compile(r"\b(?:in|of|at|to|on|over|and|or|with|post|s/p|status|the|from|near|after|for|both|bilateral|right|left|rt|lt"
                         r"|stable|new|multiple|mild|small|calcified|enlarged|subcentimeter|no)$", _I)


# ---------- 結果 ----------

@dataclass(frozen=True)
class Question:
    id: str
    kind: str                                  # choice、multi、date、text
    text: str
    lines: tuple[int, ...] = ()                # 畫面自己用行號顯示醫師寫的那幾行
    choices: tuple[tuple[str, str], ...] = ()
    field: bool = False                        # True：答案是報告欄位（contrast、purpose、symptom），不影響異常句
    required: bool = False
    value: str | None = None                   # 目前的答案；skip 表示略過
    error: str | None = None


@dataclass(frozen=True)
class Negative:
    sections: tuple[str, ...]
    text: str
    covered: bool                              # 內容已寫在這些段落的正常句


@dataclass(frozen=True)
class Interpretation:
    parsed: ParsedKeywords
    contrast: str | None = None                # 醫師寫在輸入中的顯影劑
    negatives: tuple[Negative, ...] = ()
    questions: tuple[Question, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass
class _Piece:
    line: int
    text: str
    lobes: tuple[str, ...] = ()
    section: str | None = None
    side: str | None = None                    # Right／Left／Both
    surgery: bool = False
    raw: bool = False                          # 意思不明：照原文印，不交給 LLM


# ---------- 小工具 ----------

def tidy(text: str) -> str:
    """醫師原文印成一句：去掉頭尾空白與標點、首字大寫、加句點；mediastinum mass 改成形容詞。"""
    text = re.sub(r"\bmediastinum(?=\s+(?:mass|tumou?r|lesion|lymph|LN))", "mediastinal", " ".join(text.split()), flags=_I)
    text = text.strip(" ,.;")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


_FULL_LOBES: dict[str, str] = yaml.safe_load(CHECKS_PATH.read_text(encoding="utf-8"))["lobes"]
_ABBREVIATIONS = [
    (re.compile(r"\b(RUL|RML|RLL|LUL|LLL)\b", _I), lambda m: _FULL_LOBES[m.group(1).upper()]),
    (re.compile(r"\bRt\b\.?", _I), lambda m: "right"),
    (re.compile(r"\bLt\b\.?", _I), lambda m: "left"),
    (re.compile(r"(?<![A-Za-z/])([RL])(?=\s+[a-z])"), lambda m: "right" if m.group(1) == "R" else "left"),
    (re.compile(r"\bL\.?Ns\b\.?|\bLNs\b", _I), lambda m: "lymph nodes"),
    (re.compile(r"\bLN\b", _I), lambda m: "lymph node"),
    (re.compile(r"\bs/p\b", _I), lambda m: "status post"),
    (re.compile(r"^post\s+(?=(?:right|left|VATS|wedge|lobectomy)\b)", _I), lambda m: "status post "),
]


def _expand(text: str) -> str:
    """固定縮寫展開成全名（RUL、Rt、LNs、S/P）：不靠 LLM，LLM 無法使用時的原文也看得懂。"""
    for pattern, full in _ABBREVIATIONS:
        text = pattern.sub(full, text)
    return text


def _sections(text: str) -> list[str]:
    return [key for key, pattern in _SECTIONS if pattern.search(text)]


def _lobes(text: str) -> tuple[str, ...]:
    found = find_lobes(text)
    return tuple(name for name in LOBES.values() if name in found)


def _side(text: str) -> str | None:
    sides = find_sides(text, letters=True)
    if "bilateral" in sides or {"right", "left"} <= sides:
        return "Both"
    return {"right": "Right", "left": "Left"}[sides.pop()] if sides else None


def _split_findings(text: str) -> list[str]:
    """「Bilateral bronchiectasis and Rt lung nodules」→ 兩項。只在兩邊各有自己的部位時拆開，
    「nodules and bronchiectasis in RUL」「nodules in RUL, RML」不拆。"""
    parts = re.split(r"(\s+and\s+|\s*,\s*|\s*&\s*)", text)
    out, cur = [], parts[0]
    for sep, nxt in zip(parts[1::2], parts[2::2]):
        if _separate(cur, nxt):
            out.append(cur)
            cur = nxt
        else:
            cur += sep + nxt
    return [p for p in [*out, cur] if p.strip(" ,.")]


def _separate(left: str, right: str) -> bool:
    l_sec, r_sec = _sections(left), _sections(right)
    if not (_LUNG.search(left) or l_sec) or not (_LUNG.search(right) or r_sec):
        return False
    if re.search(r"\binva\w*|\babut\w*|\bextend\w*|\bextension\b|\bretract\w*", right, _I):
        return False
    if r_sec and not _lobes(right) and l_sec != r_sec and (l_sec or _lobes(left) or _side(left)):
        return True
    where = [m.start() for m in re.finditer(r"\b(?:R[UML]L|L[UL]L|lingula\w*|right|left|rt|lt|bilateral|both)\b", right, _I)]
    if not where:
        return False
    finding = _LUNG.search(right)
    before = finding is not None and where[0] < finding.start()       # RUL nodule：部位寫在前面，只修飾自己
    return before or bool(_lobes(left) or _side(left))


def _surgery_clause(text: str) -> tuple[str, str]:
    """（病灶部分, 手術部分）；「nodules post Rt VATS …」拆在 post 之前。"""
    for m in _AFTER.finditer(text):
        if _SURGERY.search(text[m.end():]):
            return text[:m.start()].strip(" ,"), text[m.start():].strip(" ,")
    return text, ""


def _covered(text: str) -> tuple[list[str], bool]:
    sections, rest = [], text
    for key, pattern in _COVERED:
        if pattern.search(text if key in (HEART, PLEURA) else rest):
            sections.append(key)
            rest = pattern.sub(" ", rest)
    return sections, bool(sections) and not _FILLER.sub("", rest)


def _negative(text: str) -> Negative | None:
    """整句是否定或正常的描述。後面接了肯定的發現（but …）時不算。"""
    if _BUT.search(text):
        return None
    if _NEGATIVE.match(text):
        sections, covered = _covered(text)
        sections = sections or _sections(text) or ([LUNGS] if _LUNG.search(text) else [])
        return Negative(tuple(dict.fromkeys(sections)), tidy(text), covered)
    if _NORMAL.search(text) and not re.search(r"[0-9]", text):
        sections = _sections(text) or ([LUNGS] if re.search(r"\blungs?\b", text, _I) else [])
        rest = re.sub(r"\blungs?\b", " ", text, flags=_I)
        if sections and not _LUNG.search(rest) and not re.search(r"\b(?:effusion|calcif\w*|thicken\w*|enlarg\w*|fractur\w*)", rest, _I):
            return Negative(tuple(sections[:1]), tidy(text), True)
    return None


def _run_on(text: str) -> list[str]:
    """「GGO in LUL Bilateral bronchiectasis No cardiomegaly」→ 三項。前後都要各自是完整的發現才拆。"""
    def complete(part: str) -> bool:
        return bool(_sections(part) or _LUNG.search(part) and (_lobes(part) or _side(part)) or _negative(part))

    pieces, out = _NEXT_FINDING.split(text), []
    cur = pieces[0]
    for i, nxt in enumerate(pieces[1:], 1):
        rest = " ".join(pieces[i:])
        # 病灶後面的肺部手術要留在同一項，才能問「切除了沒」
        surgery = re.match(r"(?:S/P|Status post)\b", nxt) and (_LUNG_SURGERY.search(rest) or not _sections(nxt))
        if complete(cur) and complete(nxt) and not surgery and not _NOT_AN_END.search(cur):
            out.append(cur)
            cur = nxt
        else:
            cur += " " + nxt
    return [*out, cur]


def _segments(text: str) -> list[str]:
    out = []
    for part in [p for s in _SENTENCE.split(text) for p in _run_on(s)]:
        part = part.strip()
        # 「No pleural effusion, RUL nodule 5mm」：否定只到有肺葉或大小的那一項之前
        if _NEGATIVE.match(part):
            pieces = re.split(r",\s*", part)
            cut = next((i for i, p in enumerate(pieces) if i and (find_lobes(p) or re.search(r"[0-9]\s*(?:mm|cm)\b", p, _I))), None)
            if cut:
                out += [", ".join(pieces[:cut]), ", ".join(pieces[cut:])]
                continue
        if part.strip(" ,."):
            out.append(part)
    return out


# ---------- 主流程 ----------

def interpret(text: str, answers: dict[str, str] | None = None) -> Interpretation:
    answers = {k: v.strip() for k, v in (answers or {}).items() if v.strip()}
    lines = re.split(r"\r\n|\r|\n", text)
    strict_all = parse_keywords(text)
    if any(re.match(r"\s*格式\s*[:：]", raw) for raw in lines):
        return Interpretation(strict_all)

    notes: list[str] = []
    contrasts: set[str] = set()
    negatives: list[Negative] = []
    strict_lines = [""] * len(lines)
    loose: list[tuple[int, str]] = []
    too_long: list[_Piece] = []
    cmp_date = rec = None

    for n, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        if len(raw) > MAX_LINE and not _is_keyed(raw[:MAX_LINE]):
            too_long.append(_Piece(n, " ".join(raw.split()), raw=True))
            notes.append(f"第 {n} 行太長，沒有分析，照原文放在 Others，請分成一行一個發現")
            continue
        body = _BULLET.sub("", raw)
        if m := _COMPARISON_KEY.match(body):       # 報告上的標題；和 CMP: 相同
            dated = _CMP_LINE.match(f"CMP {body[m.end():]}")
            body = f"CMP: {dated.group(1) if dated else body[m.end():].strip()}"
        technique, value = _technique(body)
        if technique:
            contrasts |= value
            continue
        if _is_keyed(body):
            strict_lines[n - 1] = body
            continue
        fixed = sorted({m.group(1).lower() for m in _TYPO.finditer(body)})
        if fixed:
            body = _TYPO.sub(lambda m: _TYPOS[m.group(1).lower()], body)
            notes.append(f"第 {n} 行：已改正錯字 " + "、".join(f"{w} → {_TYPOS[w]}" for w in fixed))
        if m := _CMP_LINE.match(body):
            date = normalize_date(m.group(1))
            if date and cmp_date is None:
                cmp_date = date
                continue
        elif m := _CMP_INSIDE.search(body):
            cmp_date = cmp_date or normalize_date(m.group(1))
        if rec is None and _REC.match(body):
            rec = body.strip()
            continue
        body = _LEVELS.sub(lambda m: f"{m.group(1)}{m.group(2)}, {m.group(1)}", body)
        segments = _segments(" ".join(body.split()))
        if len(segments) > 1:
            notes.append(f"第 {n} 行寫了 {len(segments)} 個發現，已自動分開，請確認分得對不對")
        loose += [(n, s) for s in segments]

    strict = parse_keywords("\n".join(strict_lines))
    if strict.errors:
        return Interpretation(strict)
    if strict.rec and rec:
        loose.append((len(lines), rec))
        rec = None
    rec = strict.rec or rec
    if rec and not strict.rec:
        with_rec = parse_keywords(f"rec: {rec}")
        strict = replace(strict, rec=with_rec.rec, rec_months=with_rec.rec_months)

    questions: list[Question] = []
    positives: list[tuple[int, str]] = []
    for n, segment in loose:
        negative = _negative(segment)
        if negative:
            negatives.append(negative)
        else:
            positives.append((n, segment))
    positives = _join_lines(positives, answers, questions, notes)
    pieces = [p for n, segment in positives for p in _pieces(n, segment, answers, questions, notes)]

    cmp_date = strict.cmp_date or cmp_date
    compared = next((n for n, raw in enumerate(lines, 1) if _COMPARISON.search(raw) and (strict_lines[n - 1] or any(
        n == p.line for p in pieces))), None)
    if compared and cmp_date is None:
        cmp_date = _ask_date(compared, answers, questions, notes)
    parsed = _build(strict, strict_lines, [*pieces, *too_long], cmp_date)

    contrast = contrasts.pop() if len(contrasts) == 1 else None
    order = {"resected": 0, "join": 1, "cmp_date": 2, "lobe": 3}
    questions.sort(key=lambda q: order[q.id.split(":")[0]])
    return Interpretation(parsed, contrast, tuple(negatives), tuple(questions), tuple(notes))


def _technique(body: str) -> tuple[bool, set[str]]:
    """只寫檢查方式或「write a … report of …」的行：不印，只取顯影劑。行內有任何發現時不算，避免丟掉內容。"""
    without = _NO_CONTRAST.search(body)
    rest = _NO_CONTRAST.sub(" ", body)
    with_ = _CONTRAST.search(rest)
    rest = _CONTRAST.sub(" ", rest)
    value = ({"without"} if without else set()) | ({"with"} if with_ else set())
    has_finding = bool(find_lobes(rest) or _LUNG.search(rest) or _sections(rest) or _SURGERY.search(rest) or _NECK.search(rest))
    if _COMMAND.match(body) and not has_finding:
        return True, value
    return not _CT_WORDS.sub("", rest) and bool(value or re.search(r"\bCT\b", body, _I)), value


def _is_keyed(body: str) -> bool:
    """「名稱: 內容」的舊寫法。名稱是一個短字（可能是打錯的肺葉縮寫）時也交給原本的解析回報錯誤，不猜。"""
    m = _KEYED.match(body)
    if not m:
        return False
    key = m.group(1).lower()
    tokens = [t for t in re.split(r"[/,+&\s]+|\band\b", key) if t]
    return (key in ("格式", "cmp", "rec", "other") or all(t in LOBES for t in tokens) or not key.isascii()
            or (len(tokens) == 1 and len(key) <= 4) or not body[m.end():].strip()
            or any(t in LOBES for t in tokens) and not re.search(r"\s", key))


def _answer(questions: list[Question], q: Question, answers: dict[str, str]) -> str | None:
    """登記問題並回傳有效的答案；沒回答、略過或答案不對時回傳 None。"""
    value = answers.get(q.id)
    valid = {v for v, _ in q.choices}
    if value and value != SKIP and q.kind == "choice" and value not in valid:
        value = None
    if value and value != SKIP and q.kind == "multi":
        value = ",".join(v for v in valid_order(q.choices) if v in value.split(",")) or None
    questions.append(replace(q, value=value))
    return None if value == SKIP else value


def valid_order(choices: tuple[tuple[str, str], ...]) -> list[str]:
    return [v for v, _ in choices]


def _join_lines(items: list[tuple[int, str]], answers, questions, notes) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    skip_next = False
    for i, (n, text) in enumerate(items):
        if skip_next:
            skip_next = False
            continue
        following = items[i + 1] if i + 1 < len(items) else None
        if following and following[0] == n + 1 and _UNFINISHED.search(text) and not _AFTER.match(following[1]):
            q = Question(f"join:{n}", "choice", "這兩行是同一個發現嗎？", (n, n + 1),
                         (("same", "同一個"), ("separate", "分開")))
            value = _answer(questions, q, answers)
            if value == "same":
                out.append((n, f"{text.rstrip(' ,')} {following[1]}"))
                skip_next = True
                continue
            if value is None:
                notes.append(f"第 {n} 行和第 {n + 1} 行可能是同一個發現，目前分開寫，請確認")
        out.append((n, text))
    return out


def _pieces(n: int, segment: str, answers, questions, notes) -> list[_Piece]:
    lesion, surgery = _surgery_clause(segment)
    out: list[_Piece] = []
    parts = _split_findings(lesion) if lesion else []
    if surgery and parts:
        last = parts[-1]
        if _FOCAL.search(last) and not _STILL_THERE.search(last) and not _elsewhere(last, surgery):
            q = Question(f"resected:{n}", "choice", "手術前面寫的病灶，目前仍有，還是已手術切除？", (n,),
                         (("present", "目前仍有"), ("resected", "已手術切除")))
            value = _answer(questions, q, answers)
            if value == "resected":
                parts.pop()
            elif value is None:
                notes.append(f"第 {n} 行看不出病灶是否已切除，照原文印出，請確認")
                parts.pop()
                raw = _place(n, last, answers, questions, notes)
                raw.text, raw.raw = f"{last} {surgery}", True
                return [*(_place(n, p, answers, questions, notes) for p in parts), raw]
    out += [_place(n, p, answers, questions, notes) for p in parts]
    if surgery:
        out.append(_place_surgery(n, surgery, answers, questions, notes))
    return out


def _elsewhere(lesion: str, surgery: str) -> bool:
    """病灶和手術的肺葉都有寫而且不同（LUL nodule s/p RUL lobectomy）：病灶一定還在，不必問。"""
    a, b = set(_lobes(lesion)), set(_lobes(surgery))
    return bool(a and b and not a & b)


def _place_surgery(n: int, text: str, answers, questions, notes) -> _Piece:
    if not _LUNG_SURGERY.search(text) and _sections(text):
        return _place(n, text, answers, questions, notes)
    return _Piece(n, text, section=LUNGS, surgery=True)


def _place(n: int, text: str, answers, questions, notes) -> _Piece:
    text = text.strip(" ,")
    lobes, sections = _lobes(text), _sections(text)
    if lobes:
        if mixed := [s for s in sections if s != AIRWAYS]:
            names = "、".join(["肺", *(_SECTION_NAMES[s] for s in mixed)])
            notes.append(f"第 {n} 行好像把幾個部位（{names}）的發現寫在一起，目前全部放在 {'/'.join(lobes)} 下面。"
                         "如果是不同的發現，請各寫一行，再按「產生草稿」")
        return _Piece(n, text, lobes=lobes)
    if sections:
        if len(sections) > 1:
            names = "、".join(_SECTION_NAMES[s] for s in sections)
            notes.append(f"第 {n} 行好像把幾個部位（{names}）的發現寫在一起，目前全部放在「{_SECTION_NAMES[sections[0]]}」。"
                         "如果是不同的發現，請各寫一行，再按「產生草稿」")
        return _Piece(n, text, section=sections[0])
    if _NECK.search(text):
        return _Piece(n, text)
    side = _side(text)
    if _SURGERY.search(text) and not _LUNG.search(text):
        return _Piece(n, text, section=LUNGS, surgery=True)
    if _LUNG.search(text):
        if side in ("Right", "Left"):
            choices = tuple((a, a) for a in LOBES.values() if side_of(a) == side.lower())
            number = sum(q.id.startswith(f"lobe:{n}.") for q in questions) + 1
            value = _answer(questions, Question(f"lobe:{n}.{number}", "multi",
                                                f"這個肺部發現只寫了{'右' if side == 'Right' else '左'}側，在哪一葉？（選填）",
                                                (n,), choices), answers)
            if value:
                return _Piece(n, text, lobes=tuple(value.split(",")))
        return _Piece(n, text, section=LUNGS, side=side)
    notes.append(f"第 {n} 行看不出是哪個部位，已放在 Others，請確認")
    return _Piece(n, text)


def _ask_date(n: int, answers, questions, notes) -> str | None:
    q = Question("cmp_date", "date", "Comparison：上一次 CT 是哪一天？（不是這次檢查的日期）", (n,))
    value = answers.get("cmp_date")
    date = normalize_date(value) if value and value != SKIP else None
    error = "日期無法辨識，請寫成 YYYY/MM/DD" if value and value != SKIP and not date else None
    questions.append(replace(q, value=value, error=error))
    if date is None:
        notes.append("Comparison：寫了和以前比較（例如 Stable），但沒有上一次 CT 的日期")
    return date


def _build(strict: ParsedKeywords, strict_lines: list[str], pieces: list[_Piece], cmp_date: str | None) -> ParsedKeywords:
    """依行號合併舊寫法與寬鬆寫法；同樣肺葉的寬鬆行合成一段，手術與縫線合成一項。"""
    findings: list[tuple[int, LobeFinding]] = []
    others: list[tuple[int, str, Place | None]] = []
    for n, raw in enumerate(strict_lines, 1):
        one = parse_keywords(raw) if raw else None
        if one:
            findings += [(n, f) for f in one.findings]
            others += [(n, o, None) for o in one.other]
    by_lobes: dict[tuple[str, ...], tuple[int, list[str]]] = {}
    surgery: tuple[int, list[str]] | None = None
    for p in pieces:
        if p.lobes and not p.raw:
            by_lobes.setdefault(p.lobes, (p.line, []))[1].append(p.text)   # 句型比對後才展開縮寫
        elif p.surgery:
            surgery = surgery or (p.line, [])
            surgery[1].append(_expand(p.text))
        else:
            title = f"{p.side} Lung{'s' if p.side == 'Both' else ''}" if p.side else None
            if p.lobes:                                   # 照原文印的那一項：肺葉寫在原文裡，不另外加標題
                p.section = LUNGS
            text = p.text if p.raw else _expand(p.text)
            others.append((p.line, text, Place(p.section, title, (text,), p.raw)))
    if surgery:
        others.append((surgery[0], "; ".join(surgery[1]), Place(LUNGS, None, tuple(surgery[1]))))
    for lobes, (n, texts) in by_lobes.items():
        items = _phrase_items(texts[0]) if len(texts) == 1 else tuple(_expand(t.strip(" ,.")) for t in texts)
        sizes, prev = sizes_of(items)
        findings.append((n, LobeFinding(lobes, items, sizes, prev)))
    findings.sort(key=lambda x: x[0])
    others.sort(key=lambda x: x[0])
    return replace(strict, format=UNIFIED, cmp_date=cmp_date, findings=tuple(f for _, f in findings),
                   other=tuple(t for _, t, _ in others), places=tuple(p for _, _, p in others),
                   finding_lines=tuple(n for n, _ in findings), other_lines=tuple(n for n, _, _ in others))


def _phrase_items(text: str) -> tuple[str, ...]:
    """「Stable GGO 4 mm in LUL」改成「GGO 4 mm, stable」的寫法，讓常見句型（醫師原文）能套用；其他照原文一項。"""
    if re.search(r"\bstable\b", text, _I):
        rest = re.sub(r"\bstable\b|\b(?:in|at|of|over)\s+(?:the\s+)?(?=(?:R[UML]L|L[UL]L)\b)|\b(?:R[UML]L|L[UL]L)\b|\bnoted\b", " ", text, flags=_I)
        rest = " ".join(rest.split()).strip(" ,.")
        if is_phrase_item(rest):
            return rest, "stable"
    return (_expand(text.strip(" ,.")),)
