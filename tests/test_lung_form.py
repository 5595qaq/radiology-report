"""F4 肺癌勾選表輸出：以 data/templates/lung_form.txt 為準，逐字一致，CRLF。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.lung_form import OPTIONS, LungForm, _render as render

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "data" / "templates" / "lung_form.txt"
SAMPLE = ROOT / "data" / "samples" / "lung_form" / "example_with_free_text.txt"
FORM_TITLE = "Imaging Report Form for the Lung Cancer"


def crlf(text: str) -> str:
    """範例檔的換行先轉成 CRLF 再比對（CLAUDE.md 規則 3）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def sample_form_part() -> str:
    text = crlf(SAMPLE.read_text(encoding="utf-8"))
    return text[text.index(FORM_TITLE):]


# example_with_free_text.txt 的勾選狀態
SAMPLE_FORM = LungForm(
    imaging_date="2026/09/30",
    modality={"CT"},
    location={"RLL"},
    size="measurable",
    size_cm="5.1",
    t={"T4_nodule"},
    n={"N2b"},
    m={"M1c"},
)


def without_last_line(text: str) -> str:
    return text.rsplit("\r\n", 1)[0]


def test_matches_sample_verbatim_except_imp_sentence():
    expected = sample_form_part()
    output = render(SAMPLE_FORM, tnm="T4N2bM1c", stage="IVB")
    # IMP 句子（最後一行）見 test_imp.py；其餘逐字相同，包含「IMP:」這一行
    assert without_last_line(output) == without_last_line(expected)


def test_imp_line_uses_template_sentence():
    output = render(SAMPLE_FORM, tnm="T4N2bM1c", stage="IVB")
    assert output.endswith("\r\nIMP:\r\nLung cancer, preliminary imaging staging T4N2bM1c, stage IVB (AJCC 9th edition).")


def test_output_is_crlf_only():
    output = render(SAMPLE_FORM, tnm="T4N2bM1c", stage="IVB")
    assert "\n" not in output.replace("\r\n", "")
    assert "\r" not in output.replace("\r\n", "")


def test_unchecked_options_are_still_printed():
    output = render(SAMPLE_FORM, tnm="T4N2bM1c", stage="IVB")
    assert output.count("■") == 6
    assert output.count("□") == len(OPTIONS) - 6


def test_nothing_checked_equals_template_with_blanks_filled():
    form = LungForm(imaging_date="2026/01/02")
    output = render(form, tnm="T1aN0M0", stage="IA1")
    template = crlf(TEMPLATE.read_text(encoding="utf-8"))
    expected = (template.replace("{imaging_date}", "2026/01/02")
                .replace("{size_cm}", "____").replace("{tnm}", "T1aN0M0, stage IA1"))
    assert output == expected
    assert "■" not in output


def test_template_has_one_option_per_box():
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count("□") == len(OPTIONS) == 38


@pytest.mark.parametrize("field, value, box_text", [
    ("modality", "MRI", "■MRI"),
    ("location", "Other", "■Other: ____"),
    ("size", "non_measurable", "■Non-measurable"),
    ("t", "Tx", "■Tx: Primary tumor"),
    ("t", "T3_size", "■Tumor >5 cm but <=7 cm"),
    ("t", "T3_invasion", "■Invades parietal pleura"),
    ("t", "T3_nodule", "■Separate tumor nodule(s) in the same lobe"),
    ("t", "T4_size", "■Tumor >7 cm"),
    ("t", "T4_invasion", "■Invades mediastinum"),
    ("t", "T4_nodule", "■Separate tumor nodule(s) in a different ipsilateral lobe"),
    ("n", "N2", "■N2: Tumor involvement"),
    ("n", "N2a", "■N2a: Single"),
    ("m", "M1c2", "■M1c2: Metastases in multiple"),
])
def test_each_option_checks_its_own_box(field, value, box_text):
    data = {"imaging_date": "2026/01/02", field: value if field == "size" else {value}}
    output = render(LungForm(**data), tnm="T1aN0M0", stage="IA1")
    assert box_text in output
    assert output.count("■") == 1


def test_no_placeholder_left():
    assert "{" not in render(SAMPLE_FORM, tnm="T4N2bM1c", stage="IVB")


# ---------- 輸入驗證 ----------

@pytest.mark.parametrize("data", [
    {"imaging_date": "2026-09-30"},                                  # 日期統一 YYYY/MM/DD
    {"imaging_date": "2026/02/30"},                                  # 不存在的日期
    {"imaging_date": "2026/09/30", "size": "measurable"},            # 可測量但沒有大小
    {"imaging_date": "2026/09/30", "size": "non_measurable", "size_cm": "3"},
    {"imaging_date": "2026/09/30", "size_cm": "3"},                  # 有大小卻沒勾 Measurable
    {"imaging_date": "2026/09/30", "size": "measurable", "size_cm": "3 cm"},
    {"imaging_date": "2026/09/30", "size": "measurable", "size_cm": "５.１"},   # 全形數字
    {"imaging_date": "２０２６/09/30"},
    {"imaging_date": "2026/09/30", "t": {"T5"}},
    {"imaging_date": "2026/09/30", "location": {"RUL "}},
    {"imaging_date": "2026/09/30", "unknown_field": 1},
])
def test_invalid_input_rejected(data):
    with pytest.raises(ValidationError):
        LungForm(**data)


@pytest.mark.parametrize("tnm", ["", "T1\nX", "T4N2bM1c\r\n", "T4N2b", "stage IV", "T4 N2b M1c"])
def test_tnm_must_be_complete_single_line(tnm):
    """IMP 不可留白或混入換行（換行會破壞 CRLF）；分期失敗的情況由呼叫端先處理。"""
    with pytest.raises(ValueError):
        render(SAMPLE_FORM, tnm=tnm, stage="IVB")
