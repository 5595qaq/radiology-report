"""F4 肺癌勾選表輸出（只用規則，不交給 LLM）。

以 data/templates/lung_form.txt 的原文為準：勾選的 □ 換成 ■，未勾的照樣印出，縮排與文字不改。
模板中每個 □ 依出現順序對應 OPTIONS 的一項；載入時核對 □ 後面的文字，模板被改動就立即報錯，
避免勾錯格。輸出一律以 CRLF 連接，不依賴檔案本身的換行（CLAUDE.md 規則 3）。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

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

    @field_validator("imaging_date")
    @classmethod
    def _date_format(cls, v: str) -> str:
        if not _DATE_RE.fullmatch(v):
            raise ValueError("日期格式應為 YYYY/MM/DD")
        datetime.strptime(v, "%Y/%m/%d")  # 不存在的日期會丟出 ValueError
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
    return lines


TEMPLATE_LINES = _load_template()


def render(form: LungForm, tnm: str) -> str:
    """產生勾選表文字（CRLF）。tnm 填入 IMP 句子的 {tnm}。

    tnm 必須是完整的 T／N／M（例如 T4N2bM1c1）：不可留白，也不可含換行。
    分期資訊不足時由呼叫端先回報錯誤，不產生 IMP 留白的勾選表。
    """
    if not isinstance(tnm, str) or not _TNM_RE.fullmatch(tnm):
        raise ValueError("IMP 的 T／N／M 不完整")
    marks = iter(CHECKED if form.is_checked(field, value) else UNCHECKED for field, value, _ in OPTIONS)
    out = []
    for line in TEMPLATE_LINES:
        line = "".join(next(marks) if ch == UNCHECKED else ch for ch in line)
        line = (line.replace("{imaging_date}", form.imaging_date)
                .replace("{size_cm}", form.size_cm or BLANK)
                .replace("{tnm}", tnm))
        out.append(line)
    return CRLF.join(out)
