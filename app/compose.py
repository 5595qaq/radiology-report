"""組合完整報告：關鍵字＋草稿結果（/api/drafts 的段落與 Impression）→ 自由文字報告（只用規則）。

關鍵字由伺服器重新解析，取得格式、比較日期與 rec 的追蹤月數；草稿的段落與 Impression 由前端送回
（醫師看過、可能修改過的版本）。段落依 Findings 的分類放進格式的位置（docs/decisions.md 2026/12/22）：
- 肺葉段落：格式有 lung 段落位置（A、C）就各自成段；否則（B、D）合併寫進第一個 lung 類段落，取代正常句。
- other 段落：格式有 other 段落位置（A、C）就合成一段，標題 "Others"（借用格式 D 的原文標題）；
  否則寫進 other 類段落（D 的 Others）；都沒有（B）就回報錯誤，不丟掉內容。
- E（自由格式）肺葉依輸入順序各自成段；other 合成一段 Others，放在第一個 other 的位置。
D 的追蹤句（rec: follow up 12m 的句型）依範例 report_04、20 接在 Impression 最後一條下面、不編號；
醫師改過那一句就當一般條目。
有 lung_form 時，依勾選結果由規則產生肺癌勾選表，空一行接在自由文字後面（依範例
data/samples/lung_form/example_with_free_text.txt）；勾選表有錯誤時整份不產生，字數以合併後的全文計算。
錯誤與提醒訊息不回填輸入內容（spec「Log」）。
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.checks import MAX_CHARS, char_count
from app.formats import FORMATS, MAX_ITEMS, Format, Key, Paragraph, ReportInput, ReportResult, Text, render
from app.keywords import UNIFIED
from app.loose import MAX_OPEN, SKIP, Interpretation, Question, interpret, tidy
from app.lung_form import LungForm, generate as generate_form
from app.phrases import apply_phrases

OTHERS_TITLE = "Others"   # 格式 D 的醫師原文標題；A、C 借用（待醫師確認，見 docs/spec.md）

# 關鍵字輸入格式沒有涵蓋、要另外填的欄位（spec 待確認：這些欄位的寫法）。依畫面顯示順序。
FIELD_LABELS = {
    "contrast": "顯影劑（必選）",
    "purpose": "檢查目的（沒有輸入任何異常時，用來寫 Impression）",
    "symptom": "症狀（檢查目的選「因症狀檢查」時填，寫英文）",
    "clinical_info": "Clinical Information（選填）",
    "primary_cancer_short": "原發癌簡稱（Impression、Recommendation 用）",
    "stable_items": "Comparison 中穩定的項目",
}
# 由醫師點選的欄位：(值, 畫面文字)。沒有預設值：選錯會寫錯檢查方式，所以不猜
FIELD_CHOICES = {
    "contrast": (("without", "無顯影劑（non-contrast）"), ("with", "有顯影劑（contrast）")),
    "purpose": tuple((k, p["label"]) for k, p in FORMATS[UNIFIED].purposes.items()),
}
_CANCER = re.compile(r"\b(?:cancers?|ca|\w*carcinomas?|malignan\w*|metasta\w*|meta|tumou?rs?|\w*lymphoma|\w*sarcoma|leuk[ae]*mia"
                     r"|myeloma|melanoma|HCC|NSCLC|SCLC|SCC|RCC)\b|癌|腫瘤|惡性|轉移|白血病", re.IGNORECASE)
ASKED_FIELDS = {"contrast", "purpose", "symptom"}   # 不放在固定欄位，需要時才問（questions()）
_MULTILINE_FIELDS = {"clinical_info"}   # 醫師常寫兩行（report_14、16）
# 畫面欄位旁的範例：取自醫師範例報告（report_01、02）的寫法。clinical_info 留給醫師填，不放範例。
FIELD_EXAMPLES = {
    "symptom": "chest pain",
    "primary_cancer_short": "colon cancer",
    "stable_items": "focal interlobular thickening and surgical stitch retention",
}
# 「報告中會寫成」套入範例時，由關鍵字帶入的欄位用的示範值
_KEYWORD_EXAMPLES = {"cmp_date": "2023/12/18", "months": "3"}

# 畫面「插入範例」的關鍵字（不含「格式:」那一行）；不是醫師原文，只示範寫法。
# 測試確認每個範例解析沒有錯誤、可以組合出報告（tests/test_compose.py）。
FORMAT_EXAMPLES = {
    "A": "CMP: 2023/12/18\nRUL: post-op thickening + stitches, stable\n"
         "LLL: part solid nodule 16.3mm, prev 35mm, response\nother: internal fixation plate, L clavicle\nrec: f/u 3m",
    "B": "RUL: nodule 5mm, likely meta\nrec: chest CT f/u 3m",
    "C": "CMP: 2023/12/18\nLUL: GGO 4 mm, stable",
    "D": "RML: dense nodule 3.5mm\nrec: follow up 12m",
    "E": "RUL: consolidation with air bronchogram\nLLL: bronchiectasis\nother: coronary artery calcification\n"
         "other: internal fixation plate, L clavicle",
    "U": "non-contrast\nComparison: 2023/12/18\nStable GGO 4 mm in LUL\nBilateral bronchiectasis\nNo cardiomegaly\n"
         "S/P vertebroplasty of T12\nf/u 3m",
}

# 由關鍵字帶入的欄位：CMP → cmp_date；rec 的追蹤月數 → months
_FROM_KEYWORDS = {"cmp_date", "months"}

# rec 只寫追蹤月數（例如 "3m"、"f/u 3m"、"follow up in 6 months"）時，A 用設定檔的預設建議句
_FOLLOWUP_ONLY = re.compile(
    r"(?:(?:f/u|follow[- ]?up)\s+(?:in\s+)?)?[0-9]+(?:\s*(?:-|~|to)\s*[0-9]+)?\s*(?:months?|mos?|ms|m)",
    re.IGNORECASE)


class DraftParagraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["lobe", "other"]
    title: Annotated[str, StringConstraints(max_length=200)] | None = None
    section: Key | None = None   # 寬鬆輸入決定的段落（統一格式）；None 時依 kind 決定
    text: Text
    # 草稿的來源；keywords／pending 是關鍵字原文（沒有肺葉），合併進 B、D 的肺段落時要加上肺葉標題
    source: Literal["phrase", "llm", "keywords", "pending"] | None = None


class ComposeRequest(BaseModel):
    """keywords：產生草稿時的關鍵字原文；fields：FIELD_LABELS 中該格式需要的欄位；
    paragraphs／impression／recommendation：草稿結果（recommendation 是沒被句型用掉的 rec 原文）。"""
    model_config = ConfigDict(extra="forbid")
    keywords: Text
    answers: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)   # 補充問題的答案（app/loose.py）
    fields: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    paragraphs: list[DraftParagraph] = Field(default=[], max_length=MAX_ITEMS)
    impression: list[Text] = Field(default=[], max_length=MAX_ITEMS)
    recommendation: Text | None = None
    lung_form: LungForm | None = None   # 附上肺癌勾選表（勾選結果，不收前端產生的文字）


FORM_SEPARATOR = "\r\n\r\n"   # 自由文字與勾選表之間空一行
_OVER = f"報告超過 {MAX_CHARS} 字"


def input_fields(format_id: str) -> list[str]:
    """該格式要另外填的欄位（設定檔句子中的 {欄位}，扣掉由關鍵字帶入的）。"""
    needed = FORMATS[format_id].placeholders - _FROM_KEYWORDS
    unknown = needed - set(FIELD_LABELS)
    if unknown:   # 設定檔新增欄位時要補畫面標籤
        raise ValueError(f"格式 {format_id} 的欄位沒有畫面標籤：{', '.join(sorted(unknown))}")
    return [name for name in FIELD_LABELS if name in needed]


_MESSAGE_LABELS = {**FIELD_LABELS, "cmp_date": "CMP", "months": "rec 的追蹤月數"}


def _usage(fmt: Format, name: str) -> list[str]:
    """欄位在報告中的位置：設定檔的醫師原文句子套入範例（與實際輸出一致）；單獨一行的標頭只說明在哪個標題下。"""
    places = [(h.title, h.text) for h in fmt.headers]
    places += [(s.title, s.template) for s in fmt.sections if s.template]
    if fmt.all_normal:
        places.append(("Impression（全部正常時）", fmt.all_normal))
    if fmt.recommendation:
        places.append(fmt.recommendation)
    examples = {**FIELD_EXAMPLES, **_KEYWORD_EXAMPLES}
    out = []
    if name == "contrast":
        by = [h.title for h in fmt.headers if h.by_contrast]
        return [f"會改變這一段的內容：{'、'.join(by)}"]
    if name == "purpose":
        return ["沒有輸入任何異常時，Impression 依這一項寫；有輸入異常時不使用"]
    places += [(f"Impression（{p['label']}）", p["text"]) for p in fmt.purposes.values()]
    for title, text in places:
        if f"{{{name}}}" not in text:
            continue
        if text.strip() == f"{{{name}}}":
            out.append(f"印在報告最上面「{title}:」的下一行" if title else "印在報告最上面")
        else:
            out.append(f"{title}：{text.format_map(examples)}")
    return out


def options() -> dict:
    """畫面用：各格式的名稱（設定檔原文）、要另外填的欄位、範例、常見句型寫法，以及肺葉縮寫。"""
    from app.phrases import LOBE_NAMES, PHRASE_EXAMPLES   # phrases 依賴 formats，放在函式內避免循環匯入
    return {
        "formats": [{"id": f, "name": FORMATS[f].name,
                     "fields": [{"name": n, "label": FIELD_LABELS[n], "example": FIELD_EXAMPLES.get(n),
                                 "multiline": n in _MULTILINE_FIELDS,
                                 "asked": n in ASKED_FIELDS,
                                 "choices": [{"value": v, "label": t} for v, t in FIELD_CHOICES.get(n, ())],
                                 "usage": _usage(FORMATS[f], n)} for n in input_fields(f)],
                     "example": FORMAT_EXAMPLES[f], "phrases": list(PHRASE_EXAMPLES.get(f, ()))}
                    for f in sorted(FORMATS)],
        "sections": {s.key: s.title for s in FORMATS[UNIFIED].sections},
        "lobes": [{"abbr": k, "name": v} for k, v in LOBE_NAMES.items()],
    }


def _label(message: str) -> str:
    """render() 的錯誤訊息中的欄位名稱換成畫面上的標籤。"""
    for name, label in _MESSAGE_LABELS.items():
        message = re.sub(rf"\b{name}\b", label, message)
    return message


def _place(fmt: Format, group: str) -> tuple[str, str | None]:
    """段落放哪裡：("free"|"slot"|"section"|"none", 段落 key)。"""
    if fmt.free:
        return "free", None
    if any(s.dynamic and s.group == group for s in fmt.sections):
        return "slot", None
    matches = [s for s in fmt.sections if not s.dynamic and s.group == group]
    if matches:   # 同類有多段時，選填、沒有正常句的那段（U 的 Others）優先，不蓋掉別段（Upper Abdomen）的正常句
        return "section", next((s for s in matches if s.optional and not s.normal), matches[0]).key
    return "none", None


def _line(p: DraftParagraph) -> str:
    """合併成一段時的一行：關鍵字原文沒有寫肺葉，前面加上肺葉標題，否則看不出病灶在哪。"""
    text = p.text.strip()
    if p.kind == "lobe" and p.title and p.source in ("keywords", "pending"):
        return f"{p.title}: {text}"
    return text


def _with_lobe(p: DraftParagraph) -> str:
    text = p.text.strip()
    return f"{p.title}:\n{text}" if p.kind == "lobe" and p.title else text


def _with_title(p: DraftParagraph) -> str:
    text = tidy(p.text) if p.source in ("keywords", "pending") else p.text.strip()
    return f"{p.title}:\n{text}" if p.title else text


def _add_negatives(fmt: Format, interp: Interpretation, sections: dict[str, str], abnormal: set[str]) -> None:
    """醫師自己寫的否定句。內容已在正常句時，只有該段有異常（不印正常句）才印；
    正常句沒有寫到的接在該段最後；看不出部位的放 Others。"""
    normal = {s.key: s.normal for s in fmt.sections}
    for negative in interp.negatives:
        hit = next((k for k in negative.sections if k in abnormal), None)
        if negative.covered and hit is None:
            continue
        key = hit or next((k for k in negative.sections if k in normal), "others")
        before = sections[key] if key in sections else normal.get(key)
        if key == "lungs" and key in abnormal:    # 肺葉小標題之前，避免看起來屬於最後一個肺葉
            sections[key] = f"{negative.text}\n{before}"
        else:
            sections[key] = f"{before}\n{negative.text}" if before else negative.text


def questions(interp: Interpretation, fields: dict[str, str]) -> list[dict]:
    """畫面要問的補充問題：欄位類（顯影劑、檢查目的、症狀）加上輸入中意思不明的地方。
    還沒回答的最多同時列 MAX_OPEN 題，其餘在提醒中說明。"""
    parsed = interp.parsed
    if parsed.errors or parsed.format != UNIFIED:
        return []
    asked: list[Question] = []
    if interp.contrast is None:
        asked.append(Question("contrast", "choice", "有沒有打顯影劑？（必答）", choices=FIELD_CHOICES["contrast"],
                              field=True, required=True, value=fields.get("contrast")))
    asked += interp.questions
    if not parsed.findings and not parsed.other:
        asked.append(Question("purpose", "choice", "沒有輸入異常。這次為什麼做檢查？（用來寫 Impression）",
                              choices=FIELD_CHOICES["purpose"], field=True, value=fields.get("purpose")))
        if fields.get("purpose") == "symptom":
            asked.append(Question("symptom", "text", "是什麼症狀？（英文，例如 chest pain）", field=True,
                                  value=fields.get("symptom")))
    out, still_open = [], 0
    for q in asked:
        if q.value is None or q.error:
            still_open += 1
            if still_open > MAX_OPEN:
                continue
        out.append({"id": q.id, "kind": q.kind, "text": q.text, "lines": list(q.lines),
                    "choices": [{"value": v, "label": t} for v, t in q.choices], "field": q.field,
                    "required": q.required, "value": q.value, "error": q.error,
                    "quick": list(q.quick) if q.quick else None})
    return out


def _all_normal_impression(fmt: Format, fields: dict[str, str], has_form: bool) -> tuple[str | None, list[str]]:
    """沒有輸入任何異常時的 Impression（U）：依醫師選的檢查目的；資訊不足就留空並說明原因，不猜。"""
    if has_form:
        return None, ["附了肺癌勾選表但沒有輸入異常，Impression 不寫「沒有異常」的結論，請自行填寫"]
    purpose = fmt.purposes.get(fields.get("purpose", ""))
    if purpose is None:
        return None, ["沒有選檢查目的，Impression 留空"]
    symptom = fields.get("symptom", "").rstrip(" .。")
    if "{symptom}" in purpose["text"] and not symptom:
        return None, ["檢查目的是「因症狀檢查」但沒有填症狀，Impression 留空"]
    warnings = [purpose["note"]] if "note" in purpose else []
    if fields["purpose"] == "general" and _CANCER.search(fields.get("clinical_info", "")):
        warnings.append("Clinical Information 提到癌症，但檢查目的選「一般檢查，無癌症病史」，請確認")
    lines = [purpose["text"].format(symptom=symptom)]
    if "cmp_date" in fields and fmt.all_normal_compared:
        lines.append(fmt.all_normal_compared.format(cmp_date=fields["cmp_date"]))
        warnings.append("有 Comparison 日期，Impression 已寫「No significant change」，請確認與舊片相比確實沒有變化")
    return "\n".join(lines), warnings   # 同一條、不編號


def compose(req: ComposeRequest) -> ReportResult:
    interp = interpret(req.keywords, req.answers)
    parsed = interp.parsed
    if parsed.errors:
        return ReportResult(None, parsed.errors)
    fmt = FORMATS[parsed.format]
    errors: list[str] = []
    warnings: list[str] = list(interp.notes)

    fields = {k: v.strip() for k, v in req.fields.items() if v.strip() and v.strip() != SKIP}
    if set(req.fields) - set(input_fields(fmt.id)):
        errors.append(f"{fmt.label} 沒有這個欄位")
    if fmt.uses_contrast and interp.contrast:
        fields["contrast"] = interp.contrast      # 醫師寫在輸入中的優先
    if parsed.cmp_date and "cmp_date" in fmt.placeholders:
        fields["cmp_date"] = parsed.cmp_date
        if "stable_items" in fmt.placeholders and "stable_items" not in fields:
            errors.append(f"有 CMP 時請填「{FIELD_LABELS['stable_items']}」")

    # ---------- 段落 ----------
    paragraphs: list[Paragraph] = []
    sections: dict[str, str] = {}
    entered = [p for p in req.paragraphs if p.text.strip()]
    placed = [p for p in entered if p.section is not None]
    if {p.section for p in placed} - {s.key for s in fmt.sections if not s.dynamic}:
        return ReportResult(None, (f"{fmt.label} 沒有這個段落",))
    if fmt.free:
        others = [p.text.strip() for p in entered if p.kind == "other"]
        for p in entered:
            if p.kind == "lobe":
                paragraphs.append(Paragraph(title=p.title or "", text=p.text, group="lung"))
            elif others:   # 第一個 other 的位置放整段 Others，之後的 other 已併入
                paragraphs.append(Paragraph(title=OTHERS_TITLE, text="\n".join(others), group="other"))
                others = []
    else:
        for kind, group in (("lobe", "lung"), ("other", "other")):
            items = [p for p in entered if p.kind == kind and p.section is None]
            if not items:
                continue
            place, key = _place(fmt, group)
            if place == "slot" and kind == "lobe":
                paragraphs += [Paragraph(title=p.title or "", text=p.text, group=group) for p in items]
            elif place == "slot":
                paragraphs.append(Paragraph(title=OTHERS_TITLE, text="\n".join(p.text.strip() for p in items),
                                            group=group))
            elif place == "section":
                section = next(s for s in fmt.sections if s.key == key)
                sections[key] = "\n".join(_with_lobe(p) if section.lobe_headings else _line(p) for p in items)
            else:
                errors.append(f"{fmt.label} 沒有放 other: 的段落，請改用格式 E 或改寫進其他段落")

        for s in fmt.sections:      # 沒有標題的（手術）與左右肺在前，肺葉在後：避免看起來屬於上一個肺葉
            texts = [_with_title(p) for p in sorted(placed, key=lambda p: p.title is not None) if p.section == s.key]
            if texts:
                sections[s.key] = "\n".join([*texts, *([sections[s.key]] if s.key in sections else [])])
        for s in fmt.sections:                    # 發現和別的部位寫在一起、放在別段：這一段也不可印正常句
            if s.key in interp.mixed:
                sections.setdefault(s.key, "")
        replaced = [s.title for s in fmt.sections if s.key in sections and s.normal]
        if replaced:
            warnings.append(f"{'、'.join(replaced)} 有異常，所以沒有印{'這幾段' if len(replaced) > 1 else '這一段'}的正常句。"
                            "其他部分如果正常、想寫進報告，請自己加一行，例如 No consolidation")

    if fmt.purposes and fields.get("purpose", next(iter(fmt.purposes))) not in fmt.purposes:
        errors.append("檢查目的不正確，請重新選擇")

    # ---------- Impression 與 Recommendation ----------
    abnormal = set(sections)                      # 有異常的段落（之後加的術後句不算）
    impression = [i for i in req.impression if i.strip()]
    if fmt.purposes and not entered:
        warnings.append("沒有輸入任何異常，各部位都印正常句，請確認")
        if not impression:
            text, notes = _all_normal_impression(fmt, fields, req.lung_form is not None)
            impression = [text] if text else []
            warnings += notes
        # 該檢查目的要多寫的句子（術後變化）接在該段正常句前面；附勾選表表示有腫瘤，不寫
        extra = fmt.purposes.get(fields.get("purpose", ""), {}).get("findings", {})
        if extra and req.lung_form is None:
            sections.update({s.key: f"{extra[s.key]}\n{s.normal}" for s in fmt.sections if s.key in extra})
            warnings.append("檢查目的是「胸部腫瘤術後追蹤」，已寫術後變化與沒有局部復發的句子，請確認與影像相符")
    _add_negatives(fmt, interp, sections, abnormal)
    tail = apply_phrases(parsed).impression_tail
    impression_tail = None
    if tail and impression and impression[-1].strip() == tail:
        impression_tail = impression.pop().strip()
    recommendation = None
    rec = (req.recommendation or "").strip()
    if rec:
        if fmt.recommendation is None:
            impression.append(rec)
            warnings.append(f"{fmt.label} 沒有 Recommendation 段落，rec 已放在 Impression 最後一條，請確認寫法")
        elif "months" in fmt.placeholders and parsed.rec_months and _FOLLOWUP_ONLY.fullmatch(rec):
            fields["months"] = parsed.rec_months
        else:
            recommendation = rec
            warnings.append("Recommendation 為 rec 的關鍵字原文，請確認寫法")
    if fmt.recommendation and recommendation is None:
        title, default = fmt.recommendation
        missing = [FIELD_LABELS[n] for n in FIELD_LABELS if f"{{{n}}}" in default and n not in fields]
        if missing:
            warnings.append(f"「{'、'.join(missing)}」未填，未印 {title}")

    form = generate_form(req.lung_form) if req.lung_form is not None else None
    if form is not None:
        errors += [f"勾選表：{e}" for e in form.errors]
        warnings += [f"勾選表：{w}" for w in form.warnings]

    if errors:
        return ReportResult(None, tuple(errors), tuple(warnings))
    result = render(ReportInput(format=fmt.id, fields=fields, sections=sections, paragraphs=paragraphs,
                                omitted=[k for k, v in sections.items() if not v.strip()],
                                impression=impression, impression_tail=impression_tail,
                                recommendation=recommendation))
    warnings += [w for w in result.warnings if w != _OVER]
    if result.text is None:
        return ReportResult(None, tuple(_label(e) for e in result.errors), tuple(warnings))
    text = result.text + FORM_SEPARATOR + form.text if form is not None else result.text
    if char_count(text) > MAX_CHARS:   # 合併後的全文才是貼回報告系統的字數
        warnings.append(_OVER)
    return ReportResult(text, (), tuple(warnings))
