"""F1 格式與正常段落（只用規則，不交給 LLM）。

讀 config/formats/*.yaml（醫師原文，不改寫）。醫師沒輸入的段落套用該格式的正常句，逐字照抄。
輸出一律以 CRLF 連接（CLAUDE.md 規則 3）；錯誤與提醒訊息只寫類別或設定檔中的名稱，不回填輸入內容（spec「Log」）。

輸入是已整理好的段落文字；關鍵字解析（#10）、常見句型（#11）、LLM 寫句子（#12）之後接在這一層前面。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from string import Formatter
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.checks import MAX_CHARS, char_count

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "formats"
CRLF = "\r\n"
FormatId = Literal["A", "B", "C", "D", "E", "U"]   # U：統一格式（沒寫「格式:」時使用）
CONTRAST = ("without", "with")   # 有無顯影劑（欄位 contrast），由醫師選擇
NO_CONTRAST_CHOICE = "請選擇有沒有打顯影劑"

# 格式 D 的醫師原文用大寫的 FINDINGS:／IMPRESSION:（report_04、report_20），其他格式用首字大寫
_UPPER_HEADINGS = {"D"}
_DATE_RE = re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2}")

# Findings 段落依此順序排列，異常與正常寫在同一類裡（醫師 2026/12/22 回覆；段落歸類待醫師確認）。
# 設定檔每個段落都要標 group，且必須照這個順序寫；載入時檢查，不符就無法啟動。
GROUPS = ("heart", "lung", "mediastinum", "bone", "other")
# 可放醫師輸入段落（paragraphs）的類別：異常肺葉（lung）與關鍵字 other:（other）
ParagraphGroup = Literal["lung", "other"]

# 輸入上限（一份報告上限 4000 字，留足餘裕；避免過大的請求佔住與 Ollama 共用的 Mac mini）
MAX_TEXT = 20_000
MAX_ITEMS = 50
Text = Annotated[str, StringConstraints(max_length=MAX_TEXT)]
Key = Annotated[str, StringConstraints(max_length=100)]


@dataclass(frozen=True)
class Section:
    key: str
    title: str | None
    normal: str | None = None      # 正常句：沒輸入時照抄
    template: str | None = None    # 需要帶入欄位的句子（例如 Comparison）：欄位都沒填就不印
    dynamic: bool = False          # 醫師輸入段落的位置（A、C）：group 為 lung 放異常肺葉，other 放 other:
    group: str = "other"           # GROUPS 之一
    optional: bool = False         # 沒輸入、也沒有正常句時不印
    lobe_headings: bool = False    # 肺葉寫進這一段時，每個肺葉前面印肺葉全名（U）


@dataclass(frozen=True)
class Header:
    title: str | None
    text: str
    optional: bool = False         # 欄位沒填時印標題、內容留空並提醒（Clinical Information）；否則算錯誤
    omit_if_empty: bool = False    # 欄位沒填時整段不印（U 的 Comparison）
    by_contrast: dict[str, str] | None = None   # 依有無顯影劑而不同（U 的 Technique）


@dataclass(frozen=True)
class Format:
    id: str
    name: str
    headers: tuple[Header, ...]
    sections: tuple[Section, ...]
    free: bool                     # E：Findings 全由段落組成，沒有正常句
    numbered_sections: bool        # D：段落標題加編號
    all_normal: str | None         # 沒有異常時的 Impression（B）
    recommendation: tuple[str, str] | None   # (標題, 預設句)
    purposes: dict[str, dict] = field(default_factory=dict)   # 檢查目的 → {label, text, note, findings}：全部正常時的 Impression（U）
    all_normal_compared: str | None = None   # 全部正常且有舊片時接在後面的句子（U）
    phrases: tuple[tuple[str, str], ...] = ()   # 常見句型（醫師原文），由 app/phrases.py 使用

    @property
    def placeholders(self) -> set[str]:
        texts = [h.text for h in self.headers]
        texts += [s.template for s in self.sections if s.template]
        texts += [self.all_normal or "", self.recommendation[1] if self.recommendation else ""]
        texts += [p["text"] for p in self.purposes.values()] + [self.all_normal_compared or ""]
        chosen = {n for n, used in (("contrast", self.uses_contrast), ("purpose", self.purposes)) if used}
        return {name for t in texts for name in _fields(t)} | chosen

    @property
    def uses_contrast(self) -> bool:
        return any(h.by_contrast for h in self.headers)

    @property
    def label(self) -> str:
        """訊息中的稱呼。"""
        return self.name if self.id == "U" else f"格式 {self.id}"

    @property
    def has_paragraphs(self) -> bool:
        return self.free or any(s.dynamic for s in self.sections)


def _fields(template: str) -> list[str]:
    return [name for _, name, _, _ in Formatter().parse(template) if name]


def _by_contrast(raw: dict, path: Path) -> dict[str, str] | None:
    value = raw.get("by_contrast")
    if value is not None and set(value) != set(CONTRAST):
        raise ValueError(f"{path.name}: by_contrast 需同時有 {'、'.join(CONTRAST)}")
    return value


def _load(path: Path) -> Format:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    findings = cfg["findings"]
    free = isinstance(findings, dict) and bool(findings.get("free"))
    numbered = isinstance(findings, dict) and bool(findings.get("numbered"))
    raw = findings["sections"] if isinstance(findings, dict) and "sections" in findings else findings
    sections: list[Section] = []
    if not free:
        for s in raw:
            group = s.get("group")
            if group not in GROUPS:
                raise ValueError(f"{path.name}: 段落 {s['key']} 的 group 需為 {', '.join(GROUPS)} 之一")
            if s.get("dynamic"):
                if group not in ParagraphGroup.__args__:
                    raise ValueError(f"{path.name}: 段落 {s['key']} 不能放醫師輸入的段落")
                sections.append(Section(key=s["key"], title=None, dynamic=True, group=group))
            else:
                if not s.get("title"):
                    raise ValueError(f"{path.name}: 段落 {s['key']} 沒有標題")
                sections.append(Section(key=s["key"], title=s["title"], normal=s.get("normal"),
                                        template=s.get("template"), optional=bool(s.get("optional")),
                                        lobe_headings=bool(s.get("lobe_headings")),
                                        group=group))
        order = [GROUPS.index(s.group) for s in sections]
        if order != sorted(order):
            raise ValueError(f"{path.name}: 段落需依 {' → '.join(GROUPS)} 排列")
        slots = [s.group for s in sections if s.dynamic]
        if len(slots) != len(set(slots)):
            raise ValueError(f"{path.name}: 同一類只能有一個段落位置")
    rec = cfg.get("recommendation")
    fmt = Format(
        id=cfg["id"], name=cfg["name"],
        headers=tuple(Header(h.get("title"), "" if h.get("by_contrast") else h["default"], bool(h.get("optional")),
                             bool(h.get("omit_if_empty")), _by_contrast(h, path)) for h in cfg.get("header", [])),
        sections=tuple(sections), free=free, numbered_sections=numbered,
        all_normal=(cfg.get("impression") or {}).get("all_normal"),
        recommendation=(rec["title"], rec["default"]) if rec else None,
        purposes=(cfg.get("impression") or {}).get("all_normal_by_purpose") or {},
        all_normal_compared=(cfg.get("impression") or {}).get("all_normal_compared"),
        phrases=tuple((cfg.get("phrases") or {}).items()),
    )
    if fmt.id != path.stem:
        raise ValueError(f"{path.name}: id 與檔名不符")
    with_normal = {s.key for s in sections if s.normal}
    if any(set(p.get("findings", {})) - with_normal for p in fmt.purposes.values()):
        raise ValueError(f"{path.name}: 檢查目的的 findings 需對應有正常句的段落")
    return fmt


FORMATS: dict[str, Format] = {p.stem: _load(p) for p in sorted(CONFIG_DIR.glob("*.yaml"))}


class Paragraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(max_length=200)]
    text: Text
    group: ParagraphGroup = "lung"   # E（自由格式）不看 group，依輸入順序


class ReportInput(BaseModel):
    """format：A–E；fields：設定檔句子中的 {欄位}；sections：段落 key → 醫師輸入的文字（取代正常句）；
    paragraphs：異常肺葉（group lung）與 other:（group other）的段落（A、C）或自由格式的段落（E）；impression：逐條；recommendation：取代預設建議句。"""
    model_config = ConfigDict(extra="forbid")
    format: FormatId
    fields: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    sections: dict[Key, Text] = Field(default={}, max_length=MAX_ITEMS)
    omitted: list[Key] = Field(default=[], max_length=MAX_ITEMS)   # 整段不印（發現寫在別段，不可印正常句）
    paragraphs: list[Paragraph] = Field(default=[], max_length=MAX_ITEMS)
    impression: list[Text] = Field(default=[], max_length=MAX_ITEMS)
    impression_tail: Text | None = None   # 接在 Impression 最後、不編號的一行（D 的追蹤句，依範例 report_04、20）
    recommendation: Text | None = None


@dataclass(frozen=True)
class ReportResult:
    """成功時 text 是報告全文（CRLF）；失敗時 text 為 None、errors 列出所有原因。warnings 只提醒、不擋輸出。"""
    text: str | None
    errors: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _lines(text: str) -> list[str]:
    return re.split(r"\r\n|\r|\n", text.strip())


def render(data: ReportInput) -> ReportResult:
    fmt = FORMATS[data.format]
    fields = {k: v.strip() for k, v in data.fields.items() if v.strip()}
    errors: list[str] = []
    warnings: list[str] = []

    # ---------- 輸入檢查 ----------
    if set(data.fields) - fmt.placeholders:
        errors.append(f"{fmt.label} 沒有這個欄位")
    known = {s.key for s in fmt.sections if not s.dynamic}
    if set(data.sections) - known:
        errors.append(f"{fmt.label} 沒有這個段落")
    if data.paragraphs and not fmt.has_paragraphs:
        errors.append(f"{fmt.label} 沒有異常段落，請改填對應的段落")
    elif not fmt.free:
        slots = {s.group for s in fmt.sections if s.dynamic}
        if any(p.group not in slots for p in data.paragraphs):
            errors.append(f"{fmt.label} 沒有這類段落")
    if any(not p.title.strip() for p in data.paragraphs):
        errors.append("段落標題未填")
    if any(re.search(r"[\r\n]", p.title) for p in data.paragraphs):
        errors.append("段落標題不可換行")
    if data.recommendation is not None and fmt.recommendation is None:
        errors.append(f"{fmt.label} 沒有 Recommendation 段落")
    if "cmp_date" in fields and not _valid_date(fields["cmp_date"]):
        errors.append("比較日期需為 YYYY/MM/DD")

    contrast = fields.get("contrast")
    if fmt.uses_contrast and contrast not in CONTRAST:
        return ReportResult(None, (*errors, NO_CONTRAST_CHOICE))

    def fill(template: str, required: bool, where: str) -> str | None:
        """欄位都有就填入；required 時缺欄位算錯誤；非 required 時欄位全缺就不印、缺一部分算錯誤。"""
        names = _fields(template)
        missing = [n for n in names if n not in fields]
        if not missing:
            return template.format_map(fields)
        if required or len(missing) < len(names):
            errors.append(f"{where} 缺少欄位：{', '.join(missing)}")
        return None

    upper = fmt.id in _UPPER_HEADINGS
    out: list[str] = []

    def block(heading: str | None, text: str) -> None:
        if heading is not None:
            out.append(f"{heading}:")
        if text:
            out.extend(_lines(text))
        out.append("")

    # ---------- 標頭 ----------
    for h in fmt.headers:
        if h.by_contrast:
            block(h.title, h.by_contrast[contrast])
            continue
        value = fill(h.text, not (h.optional or h.omit_if_empty), h.title or "標頭")
        if value is None and h.omit_if_empty:
            continue
        block(h.title, value or "")
        if value is None and h.optional:
            out.append("")   # 標題下留一行空白給醫師填
            warnings.append(f"{h.title or '標頭'} 尚未填寫")

    # ---------- Findings ----------
    out.extend(["FINDINGS:" if upper else "Findings:", ""])
    number = 0

    def heading(title: str) -> str:
        nonlocal number
        if not fmt.numbered_sections:
            return title
        number += 1
        return f"{number}.{title}"

    entered_paragraphs = [p for p in data.paragraphs if p.text.strip()]
    # A、C 是肺部病灶追蹤：只有 other: 沒有異常肺葉也要提醒；E 有任何段落即可
    needed = entered_paragraphs if fmt.free else [p for p in entered_paragraphs if p.group == "lung"]
    if fmt.has_paragraphs and not needed:
        warnings.append("異常段落尚未輸入")

    def paragraphs(group: str | None) -> None:
        """group 為 None（自由格式）時全部依輸入順序；否則只放該類，類內依輸入順序。"""
        for p in entered_paragraphs:
            if group is None or p.group == group:
                block(heading(p.title.strip()), p.text)

    if fmt.free:
        paragraphs(None)
    for s in fmt.sections:
        if s.dynamic:
            paragraphs(s.group)
            continue
        entered = data.sections.get(s.key, "").strip()
        if not entered and s.key in data.omitted:
            continue
        if entered:
            block(heading(s.title), entered)
        elif s.normal:
            block(heading(s.title), s.normal)
        elif s.template:
            text = fill(s.template, False, s.title)
            if text:
                block(heading(s.title), text)
        elif not s.optional:
            warnings.append(f"{s.title} 段落尚未輸入")
            block(heading(s.title), "")

    # ---------- Impression ----------
    # 全部正常的 Impression 只在醫師沒有輸入任何段落時使用；有輸入（可能是異常）就請醫師自己寫
    any_entered = any(v.strip() for v in data.sections.values()) or any(p.text.strip() for p in data.paragraphs)
    out.append("IMPRESSION:" if upper else "Impression:")
    items = [i for i in data.impression if i.strip()]
    if len(items) == 1:
        out.extend(_lines(items[0]))
    elif items:
        for n, item in enumerate(items, 1):
            first, *rest = _lines(item)
            out.extend([f"{n}. {first}", *rest])
    elif fmt.all_normal and not any_entered and not data.impression_tail and not _fields_missing(fmt.all_normal, fields):
        out.extend(_lines(fmt.all_normal.format_map(fields)))
    else:
        warnings.append("Impression 尚未輸入")
    if data.impression_tail and data.impression_tail.strip():
        out.extend(_lines(data.impression_tail))
    out.append("")

    # ---------- Recommendation ----------
    if fmt.recommendation:
        title, default = fmt.recommendation
        if data.recommendation is not None and data.recommendation.strip():
            block(title, data.recommendation)
        else:
            text = fill(default, False, title)
            if text:
                block(title, text)

    if errors:
        return ReportResult(None, tuple(errors), tuple(warnings))
    while out and out[-1] == "":
        out.pop()
    text = CRLF.join(out)
    if char_count(text) > MAX_CHARS:
        warnings.append(f"報告超過 {MAX_CHARS} 字")
    return ReportResult(text, (), tuple(warnings))


def _fields_missing(template: str, fields: dict[str, str]) -> bool:
    return any(n not in fields for n in _fields(template))


def _valid_date(value: str) -> bool:
    if not _DATE_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y/%m/%d")
    except ValueError:
        return False
    return True
