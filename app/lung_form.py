"""F4 肺癌勾選表輸出（只用規則，不交給 LLM）。

以 data/templates/lung_form.txt 的原文為準：勾選的 □ 換成 ■，未勾的照樣印出，縮排與文字不改。
模板中每個 □ 依出現順序對應 OPTIONS 的一項；載入時核對 □ 後面的文字，模板被改動就立即報錯，
避免勾錯格。輸出一律以 CRLF 連接，不依賴檔案本身的換行（CLAUDE.md 規則 3）。

IMP 行由勾選結果自動帶入 T／N／M 與總分期（#5）；分期資訊不足時回傳錯誤，不產生勾選表（規則 6）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from app.staging import OCCULT, STAGE_GROUPS, SUBDIVIDE, stage, unchecked

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "data" / "templates" / "lung_form.txt"
CHECKED, UNCHECKED = "■", "□"
CRLF = "\r\n"
BLANK = "____"  # 模板中未填欄位的寫法

Modality = Literal["CT", "MRI"]
Location = Literal["RUL", "RML", "RLL", "LUL", "LLL", "Other"]
Size = Literal["non_measurable", "measurable"]
TOption = Literal["Tx", "T0", "Tis", "T1mi", "T1a", "T1b", "T1c", "T2a", "T2b",
                  "T3_size", "T3_invasion", "T3_nodule", "T4_size", "T4_invasion", "T4_nodule"]
NOption = Literal["NX", "N0", "N1", "N2", "N2a", "N2b", "N3"]
MOption = Literal["M0", "M1a", "M1b", "M1c", "M1c1", "M1c2"]

# 模板中 □ 的順序：(欄位, 值, □ 後面的文字開頭)
OPTIONS: list[tuple[str, str, str]] = [
    ("modality", "CT", "CT scan"),
    ("modality", "MRI", "MRI"),
    ("location", "RUL", "Right upper lobe"),
    ("location", "RML", "Right middle lobe"),
    ("location", "RLL", "Right lower lobe"),
    ("location", "LUL", "Left upper lobe"),
    ("location", "LLL", "Left lower lobe"),
    ("location", "Other", "Other:"),
    ("size", "non_measurable", "Non-measurable"),
    ("size", "measurable", "Measurable:"),
    ("t", "Tx", "Tx:"),
    ("t", "T0", "T0:"),
    ("t", "Tis", "Tis:"),
    ("t", "T1mi", "T1mi:"),
    ("t", "T1a", "T1a:"),
    ("t", "T1b", "T1b:"),
    ("t", "T1c", "T1c:"),
    ("t", "T2a", "T2a:"),
    ("t", "T2b", "T2b:"),
    ("t", "T3_size", "Tumor >5 cm"),
    ("t", "T3_invasion", "Invades parietal pleura"),
    ("t", "T3_nodule", "Separate tumor nodule(s) in the same lobe"),
    ("t", "T4_size", "Tumor >7 cm"),
    ("t", "T4_invasion", "Invades mediastinum"),
    ("t", "T4_nodule", "Separate tumor nodule(s) in a different ipsilateral lobe"),
    ("n", "NX", "NX:"),
    ("n", "N0", "N0:"),
    ("n", "N1", "N1:"),
    ("n", "N2", "N2:"),
    ("n", "N2a", "N2a:"),
    ("n", "N2b", "N2b:"),
    ("n", "N3", "N3:"),
    ("m", "M0", "M0:"),
    ("m", "M1a", "M1a:"),
    ("m", "M1b", "M1b:"),
    ("m", "M1c", "M1c:"),
    ("m", "M1c1", "M1c1:"),
    ("m", "M1c2", "M1c2:"),
]

# 只接受半形數字（\d 在 Python 會比對全形數字，例如中文輸入法打出的 ５.１）
_SIZE_RE = re.compile(r"[0-9]+(\.[0-9]+)?")

# 勾選表的標題與分隔線（載入模板時核對）。Other findings 不可包含，否則修訂分期讀不回原勾選表
FORM_TITLE = "Imaging Report Form for the Lung Cancer 肺癌"
FORM_SEP = "= = = = = ="
OTHER_INDENT = "  "          # 模板「6. Other findings:」下那一行；醫師的文字接在這兩格空白後
# 上限放寬到實際不會遇到：修訂分期要能讀入以前照抄、不檢查長度的原勾選表
MAX_LINE_TEXT = 1000         # Imaging Protocol、Location Other
MAX_OTHER_FINDINGS = 4000    # 與一份報告的上限相同


def _single_line(value: str | None, label: str) -> str | None:
    if value is None or not value.strip():
        return None
    if "\r" in value or "\n" in value:
        raise ValueError(f"{label} 不可換行")
    return value          # 照寫，不去前後空白（與修訂分期讀回的原文一致）
_DATE_RE = re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2}")
# IMP 的 T／N／M，例如 T4N2bM1c1、TXN0M0
_TNM_RE = re.compile(r"T[0-9A-Za-z]+N[0-9A-Za-z]+M[0-9A-Za-z]+")


class LungForm(BaseModel):
    """勾選結果。未勾的欄位留空即可。"""
    model_config = ConfigDict(extra="forbid")

    imaging_date: str                       # YYYY/MM/DD
    modality: set[Modality] = set()
    location: set[Location] = set()
    size: Size | None = None
    size_cm: str | None = None              # 醫師輸入的字串，原樣印出（例如 "5.1"）
    t: set[TOption] = set()
    n: set[NOption] = set()
    m: set[MOption] = set()
    # 可填文字的欄位（沒填印模板的 ____ 或空白行）
    protocol: Annotated[str, StringConstraints(max_length=MAX_LINE_TEXT)] | None = None
    location_other: Annotated[str, StringConstraints(max_length=MAX_LINE_TEXT)] | None = None
    other_findings: Annotated[str, StringConstraints(max_length=MAX_OTHER_FINDINGS)] | None = None

    @field_validator("protocol")
    @classmethod
    def _protocol(cls, v: str | None) -> str | None:
        return _single_line(v, "Imaging Protocol")

    @field_validator("location_other")
    @classmethod
    def _location_other(cls, v: str | None) -> str | None:
        return _single_line(v, "Location Other")

    @field_validator("other_findings")
    @classmethod
    def _other_findings(cls, v: str | None) -> str | None:
        """換行統一成 \n、去掉結尾的空行；空白或只有空白時視為沒填。"""
        if v is None:
            return None
        lines = v.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            return None
        if any(line.strip() in (FORM_SEP, FORM_TITLE) for line in lines):
            raise ValueError("Other findings 不可包含勾選表的分隔線或標題")
        return "\n".join(lines)

    @field_validator("imaging_date")
    @classmethod
    def _date_format(cls, v: str) -> str:
        if not _DATE_RE.fullmatch(v):
            raise ValueError("日期格式應為 YYYY/MM/DD")
        try:
            datetime.strptime(v, "%Y/%m/%d")
        except ValueError:
            raise ValueError("日期不存在") from None  # strptime 的訊息含輸入值，不往外傳
        return v

    @field_validator("size_cm")
    @classmethod
    def _size_number(cls, v: str | None) -> str | None:
        if v is not None and not _SIZE_RE.fullmatch(v):
            raise ValueError("大小只填數字（單位 cm），例如 5.1")
        return v

    @model_validator(mode="after")
    def _size_consistent(self) -> "LungForm":
        if self.size == "measurable" and self.size_cm is None:
            raise ValueError("勾選 Measurable 時要填大小")
        if self.size != "measurable" and self.size_cm is not None:
            raise ValueError("有填大小時要勾選 Measurable")
        if self.location_other is not None and "Other" not in self.location:
            raise ValueError("有填 Other 部位時要勾選 Location 的 Other")
        return self

    def is_checked(self, field: str, value: str) -> bool:
        selected = getattr(self, field)
        return selected == value if field == "size" else value in selected


def _load_template() -> list[str]:
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # 核對每個 □ 與 OPTIONS 的對應
    boxes = [line[i + 1:] for line in lines for i, ch in enumerate(line) if ch == UNCHECKED]
    if len(boxes) != len(OPTIONS):
        raise RuntimeError(f"勾選表模板有 {len(boxes)} 個 □，程式預期 {len(OPTIONS)} 個；模板是否被修改？")
    for after, (field, value, prefix) in zip(boxes, OPTIONS):
        if not after.startswith(prefix):
            raise RuntimeError(f"勾選表模板的 □ 順序與程式不符（{field}={value} 預期接 {prefix!r}）")
    # 可填文字的位置：Imaging Protocol、Location Other 的 ____，以及 6. Other findings 下的空白行
    blanks = [i for i, line in enumerate(lines) if BLANK in line]
    other = lines.index("6. Other findings:") if "6. Other findings:" in lines else -1
    if (lines[0] != FORM_TITLE or lines.count(FORM_SEP) != 1 or len(blanks) != 2
            or any(lines[i].count(BLANK) != 1 for i in blanks)
            or "Imaging Protocol: " + BLANK not in lines[blanks[0]] or "Other: " + BLANK not in lines[blanks[1]]
            or other < 0 or lines[other + 1] != OTHER_INDENT or other + 2 != lines.index(FORM_SEP)):
        raise RuntimeError("勾選表模板的標題、分隔線或可填文字的位置與程式不符；模板是否被修改？")
    return lines


TEMPLATE_LINES = _load_template()


# 勾選項 → IMP 的 T 類別（模板印 Tx，AJCC 寫法 TX；T3、T4 依描述勾選）
_T_CATEGORY = {
    "Tx": "TX",
    "T3_size": "T3", "T3_invasion": "T3", "T3_nodule": "T3",
    "T4_size": "T4", "T4_invasion": "T4", "T4_nodule": "T4",
}
# 有腫瘤可分期的 T 類別，由低到高；勾了多個時取最高者（spec「總分期」）
T_ORDER = ("T1mi", "T1a", "T1b", "T1c", "T2a", "T2b", "T3", "T4")
# 模板中的上層選項：同時勾了細項時以細項為準
_SUBITEMS = {"N2": {"N2a", "N2b"}, "M1c": {"M1c1", "M1c2"}}


@dataclass(frozen=True)
class TnmResult:
    """parts 是 (T, N, M)，未勾或勾了多個類別的欄位為空字串；errors 只含勾選本身的問題。"""
    parts: tuple[str, str, str]
    errors: tuple[str, ...]

    @property
    def tnm(self) -> str:
        return "".join(self.parts)


@dataclass(frozen=True)
class FormResult:
    """成功時 text 是勾選表全文（CRLF）、errors 為空；失敗時 text 為 None、errors 列出所有原因。

    warnings 是只提醒、不擋輸出的項目（例如 T 類別與大小不符），有沒有 errors 都會列出。
    """
    text: str | None
    errors: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    chars_before: int = 0  # 修訂分期：原勾選表前面的報告文字字數（字數顯示用）


def _category(field: str, selected: set[str]) -> set[str]:
    if field == "t":
        values = {_T_CATEGORY.get(v, v) for v in selected}
        if len(values) > 1 and values <= set(T_ORDER):  # TX、T0、Tis 與其他 T 互斥，不取最高
            values = {max(values, key=T_ORDER.index)}
        return values
    values = set(selected)
    for parent, subitems in _SUBITEMS.items():
        if parent in values and values & subitems:
            values.discard(parent)
    return values


def form_tnm(form: LungForm) -> TnmResult:
    """由勾選結果取出 T、N、M。

    T 勾了多個條件時取最高者（spec「總分期」）；TX、T0、Tis 與其他 T、或 N、M 勾了不同類別時回報錯誤，不猜。
    """
    parts, errors = [], []
    for field, label in (("t", "T"), ("n", "N"), ("m", "M")):
        values = _category(field, getattr(form, field))
        if len(values) == 1:
            parts.append(next(iter(values)))
            continue
        parts.append("")
        errors.append(unchecked(label) if not values else f"{label} 勾選了多個類別，請只保留一個")
    return TnmResult(parts=tuple(parts), errors=tuple(errors))


# 依大小的 T 類別上限（cm，含）：spec「總分期」T1a ≤1、T1b >1–2、T1c >2–3、T2a >3–4、T2b >4–5、T3 >5–7、T4 >7
_SIZE_LIMITS = (("T1a", Decimal(1)), ("T1b", Decimal(2)), ("T1c", Decimal(3)),
                ("T2a", Decimal(4)), ("T2b", Decimal(5)), ("T3", Decimal(7)))
_LIMIT = dict(_SIZE_LIMITS)
# 只依大小判定的選項：勾了就印成 ■，所以每一格都要符合大小，範圍 (下限, 上限]。
# T2a／T2b 也可因侵犯等條件成立、T3／T4 其他描述不看大小，較小時仍可能正確，不在此列
_SIZE_ONLY = {
    "T1mi": (None, _LIMIT["T1c"]),            # T1mi：<=3 cm
    "T1b": (_LIMIT["T1a"], _LIMIT["T1b"]),
    "T1c": (_LIMIT["T1b"], _LIMIT["T1c"]),
    "T3_size": (_LIMIT["T2b"], _LIMIT["T3"]),
    "T4_size": (_LIMIT["T3"], None),
}
# T1mi 看侵犯深度，不跟依大小的類別比高低（大小上限由 _SIZE_ONLY 檢查）。
# T1a 雖可為限於支氣管壁的任何大小，仍提醒，請醫師確認（寧可多提醒，不漏掉大腫瘤勾成 T1a）
_NOT_BY_SIZE = {"T1mi"}
SIZE_MISMATCH = "T 類別與大小不符"


def t_by_size(size_cm: str) -> str:
    """依腫瘤最大徑建議 T 類別（只看大小）。size_cm 是 LungForm 驗證過的數字字串。"""
    size = Decimal(size_cm)
    return next((t for t, limit in _SIZE_LIMITS if size <= limit), "T4")


def _size_mismatch(form: LungForm) -> bool:
    if form.size != "measurable" or form.size_cm is None:
        return False
    t = form_tnm(form).parts[0]  # 與 IMP 印出的 T 相同（多個條件取最高者）
    if t not in T_ORDER:  # 未勾、TX／T0／Tis、或 T 勾選本身已是錯誤：不依大小比對
        return False
    size = Decimal(form.size_cm)
    for option in form.t:
        if option in _SIZE_ONLY:
            low, high = _SIZE_ONLY[option]
            if (low is not None and size <= low) or (high is not None and size > high):
                return True
    if t in _NOT_BY_SIZE:
        return False
    return T_ORDER.index(t) < T_ORDER.index(t_by_size(form.size_cm))


def check(form: LungForm) -> tuple[str, ...]:
    """只提醒、不擋輸出的檢查。訊息不含大小等病人資料。"""
    return (SIZE_MISMATCH,) if _size_mismatch(form) else ()


# T0＋M0 在 AJCC 第 9 版沒有總分期：只提醒、照樣產生勾選表，IMP 不印總分期（人 2026/12/22 要求）
T0_ERROR = "無原發腫瘤證據"   # stage() 的錯誤訊息
T0_WARNING = "T0（無原發腫瘤證據）在 M0 時無法分期，IMP 未印總分期；請確認是否需要附上肺癌勾選表"
# stage() 有 M1 時不看 T、N。T0＋M1（找不到原發腫瘤但已有轉移）可能成立：照印 IVA／IVB 並提醒；
# Tis＋M1 互相矛盾：不產生勾選表（人 2026/12/23 要求，見 docs/decisions.md）
T0_M1_WARNING = "T0（無原發腫瘤證據）搭配 M1，總分期已依 M1 印出；請確認 T 與 M 的勾選是否正確"
TIS_M1_ERROR = "Tis 不能搭配 M1，請修正 T 或 M 的勾選"


def imp_staging(tnm: str, stage_group: str | None) -> str:
    """IMP 句子中 {tnm} 的位置：T4N2bM1c1, stage IVB（句型待醫師確認，見 spec 待確認清單）。
    stage_group 為 None（T0＋M0，無總分期）時只印 T／N／M。"""
    if stage_group is None:
        return tnm
    if stage_group == OCCULT:
        return f"{tnm}, occult carcinoma"
    return f"{tnm}, stage {stage_group}"


def generate(form: LungForm) -> FormResult:
    """產生勾選表全文，IMP 行自動帶入 T／N／M 與總分期。資訊不足時一次列出所有原因。

    T 類別與大小不符只列在 warnings，照樣產生勾選表，不自動改勾選（spec「總分期」）。
    """
    tnm = form_tnm(form)
    result = stage(*tnm.parts)
    # 未勾或多選的欄位已由 form_tnm 回報，不再重複「未勾選」
    reported = {unchecked(label) for label, part in zip("TNM", tnm.parts) if not part}
    errors = list(tnm.errors)
    # 有 M1 時 stage() 不看 N，但 IMP 要印出 N：N2 仍須細分
    if tnm.parts[1] == "N2" and SUBDIVIDE["N2"] not in result.errors:
        errors.append(SUBDIVIDE["N2"])
    has_m1 = tnm.parts[2].startswith("M1")
    if tnm.parts[0] == "Tis" and has_m1:
        errors.append(TIS_M1_ERROR)
    stage_errors = [e for e in result.errors if e not in reported]
    if not tnm.parts[2]:
        # M 未定時 stage() 依 M0 檢查 T、N；醫師若要的是 M1，那些錯誤不成立，只保留需細分的提醒
        stage_errors = [e for e in stage_errors if e in SUBDIVIDE.values()]
    warnings = check(form)
    if T0_ERROR in stage_errors:   # 只提醒，不擋輸出；其他錯誤照常
        stage_errors.remove(T0_ERROR)
        warnings = (*warnings, T0_WARNING)
    errors += stage_errors
    if errors:
        return FormResult(text=None, errors=tuple(errors), warnings=warnings)
    if tnm.parts[0] == "T0" and has_m1:   # 確定會印出總分期才提醒
        warnings = (*warnings, T0_M1_WARNING)
    return FormResult(text=_render(form, tnm.tnm, result.stage), errors=(), warnings=warnings)


def _render(form: LungForm, tnm: str, stage: str | None) -> str:
    """把勾選結果填入模板（CRLF）。IMP 句子的 {tnm} 填入 T／N／M 與總分期。

    只做模板填寫，不核對 tnm、stage 與勾選是否一致，所以不對外：產生勾選表一律用 generate()。
    這裡只擋留白、換行與不存在的總分期，避免破壞輸出格式。
    """
    if not isinstance(tnm, str) or not _TNM_RE.fullmatch(tnm):
        raise ValueError("IMP 的 T／N／M 不完整")
    if stage is None and not tnm.startswith("T0"):
        raise ValueError("IMP 的總分期無法辨識")    # 只有 T0＋M0 可以沒有總分期
    if stage is not None and stage not in STAGE_GROUPS:
        raise ValueError("IMP 的總分期無法辨識")
    imp = imp_staging(tnm, stage)
    lines = fill_template(form)
    # 只換分隔線之後（模板的 IMP 行）的 {tnm}：醫師的文字都在分隔線之前（Other findings 不可包含分隔線）
    sep = lines.index(FORM_SEP)
    return CRLF.join(lines[:sep + 1] + [line.replace("{tnm}", imp) for line in lines[sep + 1:]])


_PROTOCOL_LINE, _LOCATION_LINE = (i for i, line in enumerate(TEMPLATE_LINES) if BLANK in line)
_OTHER_FINDINGS_LINE = TEMPLATE_LINES.index("6. Other findings:") + 1


def fill_template(form: LungForm) -> list[str]:
    """模板每一行填入 ■□、檢查日期、大小與可填文字的欄位；{tnm} 留給呼叫端。

    先依模板填 ■□ 與佔位符，最後才填醫師的文字：文字裡的 □、____、{…} 不會被當成模板處理。
    """
    marks = iter(CHECKED if form.is_checked(field, value) else UNCHECKED for field, value, _ in OPTIONS)
    out = []
    for n, line in enumerate(TEMPLATE_LINES):
        line = "".join(next(marks) if ch == UNCHECKED else ch for ch in line)
        line = line.replace("{imaging_date}", form.imaging_date).replace("{size_cm}", form.size_cm or BLANK)
        if n in (_PROTOCOL_LINE, _LOCATION_LINE):
            text = form.protocol if n == _PROTOCOL_LINE else form.location_other
            i = line.index(BLANK)
            line = line[:i] + (text or BLANK) + line[i + len(BLANK):]
        elif n == _OTHER_FINDINGS_LINE and form.other_findings is not None:
            out += [OTHER_INDENT + text for text in form.other_findings.split("\n")]
            continue
        out.append(line)
    return out
