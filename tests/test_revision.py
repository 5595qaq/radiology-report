"""#7 F11 修訂分期：以原勾選結果為基礎修改，修訂版在上、原版在下，標題加註討論會日期。

原勾選結果由醫師貼回的原勾選表解析 ■□ 取得，不存在伺服器（spec「資料保存」）。
對照 data/samples/lung_form/example_revised_staging.txt，但取消的選項一律印 □（範例中被直接刪掉方框，是要避免的錯誤）。
"""

from pathlib import Path

import pytest

from app import revision
from app.lung_form import LungForm, generate
from app.revision import parse_form, revise

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples" / "lung_form"
TITLE = "Imaging Report Form for the Lung Cancer 肺癌"
SEP = "= = = = = ="


def crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


REVISED_SAMPLE = crlf((SAMPLES / "example_revised_staging.txt").read_text(encoding="utf-8"))
# 範例下半部的原版勾選表（醫師會貼回的內容）
ORIGINAL_TEXT = REVISED_SAMPLE[REVISED_SAMPLE.index(TITLE + "\r\n"):]

ORIGINAL_FORM = LungForm(imaging_date="2026/09/29", modality={"CT"}, location={"LUL"},
                         size="measurable", size_cm="6.7", t={"T3_size"}, n={"N3"}, m={"M1a"})
REVISED_FORM = ORIGINAL_FORM.model_copy(update=dict(size_cm="7.5", t={"T4_size"}, n={"N2a"}, m={"M0"}))
REVISED_IMP = "Lung cancer, preliminary imaging staging T4N2aM0, stage IIIB (AJCC 9th edition)."


def expected_output(revised_imp: bool) -> str:
    """範例檔，但取消的選項印 □；修訂版加上重新產生的 IMP（待醫師確認，見 spec）。"""
    text = REVISED_SAMPLE
    for canceled in ("    Tumor >5 cm but <=7 cm", "    N3: Tumor involvement", "      M1a: Metastasis"):
        text = text.replace("\r\n" + canceled, "\r\n" + canceled.replace(canceled.strip()[0], "□" + canceled.strip()[0], 1), 1)
    if revised_imp:
        text = text.replace(f"{SEP}\r\n\r\n{TITLE}", f"{SEP}\r\nIMP:\r\n{REVISED_IMP}\r\n\r\n{TITLE}", 1)
    return text


# ---------- 解析貼回的原勾選表 ----------

def test_parse_original_from_sample():
    parsed = parse_form(ORIGINAL_TEXT)
    assert parsed.errors == ()
    assert parsed.form == ORIGINAL_FORM
    assert parsed.imp == "Lung cancer, preliminary imaging staging T3N3M1a (AJCC 9th edition)."


def test_parse_form_after_free_text():
    """example_with_free_text.txt：勾選表前面有自由文字報告。"""
    text = (SAMPLES / "example_with_free_text.txt").read_text(encoding="utf-8")
    parsed = parse_form(text)
    assert parsed.errors == ()
    assert parsed.form == LungForm(imaging_date="2026/09/30", modality={"CT"}, location={"RLL"},
                                   size="measurable", size_cm="5.1", t={"T4_nodule"}, n={"N2b"}, m={"M1c"})


@pytest.mark.parametrize("form", [
    ORIGINAL_FORM,
    REVISED_FORM,
    LungForm(imaging_date="2026/01/02", modality={"CT", "MRI"}, location={"RUL", "Other"},
             size="non_measurable", t={"T2a", "T3_invasion"}, n={"N2", "N2b"}, m={"M1c", "M1c2"}),
    LungForm(imaging_date="2026/01/02", t={"Tx"}, n={"N0"}, m={"M0"}),
])
def test_parse_round_trip(form):
    text = generate(form).text
    parsed = parse_form(text)
    assert parsed.errors == ()
    assert parsed.form == form
    assert parsed.imp == text.rsplit("\r\n", 1)[1]


@pytest.mark.parametrize("convert", [
    lambda t: t.replace("\r\n", "\n"),                                     # LF
    lambda t: "\r\n".join(line.rstrip() for line in t.split("\r\n")),      # 貼上時行尾空白被去掉
    lambda t: "\r\n\r\n" + t + "\r\n\r\n",                                 # 前後多了空行
])
def test_parse_tolerates_paste_differences(convert):
    assert parse_form(convert(ORIGINAL_TEXT)).form == ORIGINAL_FORM


@pytest.mark.parametrize("text, error", [
    ("", "找不到勾選表"),
    ("FINDINGS: no change.", "找不到勾選表"),
    (ORIGINAL_TEXT.replace("■Tumor >5 cm", "Tumor >5 cm"), "勾選表與模板不符（第 22 行）"),   # 方框被刪掉
    (ORIGINAL_TEXT.replace("Tumor >5 cm but <=7 cm", "Tumor >5 cm"), "勾選表與模板不符（第 22 行）"),
    (ORIGINAL_TEXT.split("\r\nIMP:")[0], "勾選表缺少 IMP"),
    (ORIGINAL_TEXT.split(SEP)[0], "勾選表不完整"),
    (ORIGINAL_TEXT + "\r\n\r\n" + ORIGINAL_TEXT, "貼上的內容有多份勾選表，請只貼上要修訂的那一份"),
    (ORIGINAL_TEXT.replace("2026/09/29", "2026/9/29"), "勾選表的內容無法辨識"),        # 日期格式
    (ORIGINAL_TEXT.replace("6.7 cm", "6.7cm"), "勾選表與模板不符（第 7 行）"),
])
def test_parse_errors(text, error):
    parsed = parse_form(text)
    assert parsed.form is None
    assert parsed.errors == (error,)


def test_parse_errors_do_not_echo_input():
    parsed = parse_form(ORIGINAL_TEXT.replace("2026/09/29", "SENTINEL_1234"))
    assert parsed.errors and all("SENTINEL_1234" not in e for e in parsed.errors)


# ---------- 修訂版輸出 ----------

def test_revise_matches_sample_with_canceled_options_unchecked():
    result = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2026/11/12")
    assert result.errors == ()
    assert result.text == expected_output(revision.REVISED_INCLUDES_IMP)


def test_revise_without_revised_imp_matches_sample(monkeypatch):
    """醫師若決定修訂版不加 IMP：除取消的選項印 □ 外，與範例逐字相同。"""
    monkeypatch.setattr(revision, "REVISED_INCLUDES_IMP", False)
    result = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2026/11/12")
    assert result.text == expected_output(False)


def test_every_box_printed_in_both_versions():
    text = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2026/11/12").text
    assert text.count("■") + text.count("□") == 2 * 38
    assert text.count(TITLE) == 2


def test_original_imp_kept_verbatim():
    """原版保留在下面：原 IMP 句子照原樣，即使是舊句型或資訊不足。"""
    original = generate(LungForm(**{**ORIGINAL_FORM.model_dump(), "m": {"M1c1"}})).text
    original = original.rsplit("\r\n", 1)[0] + "\r\nLung cancer, preliminary imaging staging T3N3M1c (AJCC 9th edition)."
    text = revise(original, REVISED_FORM, conf_date="2026/11/12").text
    assert text.endswith("\r\nIMP:\r\nLung cancer, preliminary imaging staging T3N3M1c (AJCC 9th edition).")


def test_original_trailing_spaces_restored():
    """貼上時去掉的行尾空白，輸出時依模板補回，與報告系統逐字一致。"""
    stripped = "\r\n".join(line.rstrip() for line in ORIGINAL_TEXT.split("\r\n"))
    assert revise(stripped, REVISED_FORM, conf_date="2026/11/12").text == \
        expected_output(revision.REVISED_INCLUDES_IMP)


def test_output_is_crlf_only():
    text = revise(ORIGINAL_TEXT.replace("\r\n", "\n"), REVISED_FORM, conf_date="2026/11/12").text
    assert "\n" not in text.replace("\r\n", "") and "\r" not in text.replace("\r\n", "")


def test_title_carries_conference_date():
    text = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2027/01/05").text
    assert text.startswith(f"{TITLE} ( revised staging after 01/05 chest conf meeting)\r\n")


# ---------- 修訂版的錯誤與提醒 ----------

def test_revised_form_errors_block_output():
    result = revise(ORIGINAL_TEXT, REVISED_FORM.model_copy(update=dict(n={"N2"})), conf_date="2026/11/12")
    assert result.text is None
    assert result.errors == ("修訂版：N2 需細分為 N2a 或 N2b",)


def test_revised_form_warnings_passed_through():
    result = revise(ORIGINAL_TEXT, REVISED_FORM.model_copy(update=dict(t={"T3_size"})), conf_date="2026/11/12")
    assert result.text is not None
    assert "修訂版：T 類別與大小不符" in result.warnings


def test_original_parse_errors_reported():
    result = revise("FINDINGS: no change.", REVISED_FORM, conf_date="2026/11/12")
    assert result.text is None
    assert result.errors == ("原勾選表：找不到勾選表",)


@pytest.mark.parametrize("conf_date, error", [
    ("11/12", "討論會日期格式應為 YYYY/MM/DD"),
    ("2026-11-12", "討論會日期格式應為 YYYY/MM/DD"),
    ("2026/02/30", "討論會日期格式應為 YYYY/MM/DD"),
    ("２０２６/11/12", "討論會日期格式應為 YYYY/MM/DD"),
    ("2026/09/28", "討論會日期早於檢查日期"),
])
def test_conference_date_checked(conf_date, error):
    result = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date=conf_date)
    assert result.text is None
    assert error in result.errors


def test_all_errors_listed_at_once():
    result = revise("nothing", REVISED_FORM.model_copy(update=dict(n={"N2"})), conf_date="11/12")
    assert result.errors == ("討論會日期格式應為 YYYY/MM/DD", "原勾選表：找不到勾選表",
                             "修訂版：N2 需細分為 N2a 或 N2b")


# ---------- 6. Other findings 的文字 ----------

OTHER = "6. Other findings:\r\n  \r\n"


def test_other_findings_text_kept_in_both_versions():
    """醫師在「6. Other findings:」下寫的文字：原版照原樣保留，修訂版以原版為基礎，一併帶入。"""
    original = ORIGINAL_TEXT.replace(OTHER, "6. Other findings:\r\n  Old TB in RUL.\r\n  Emphysema.\r\n")
    parsed = parse_form(original)
    assert parsed.errors == ()
    assert parsed.other_findings == ("  Old TB in RUL.", "  Emphysema.")
    text = revise(original, REVISED_FORM, conf_date="2026/11/12").text
    assert text.count("6. Other findings:\r\n  Old TB in RUL.\r\n  Emphysema.\r\n= = = = = =") == 2


def test_blank_other_findings_restored_to_template():
    assert parse_form(ORIGINAL_TEXT.replace(OTHER, "6. Other findings:\r\n")).other_findings == ("  ",)


# ---------- code review 補充 ----------

def test_no_revised_imp_keeps_separator_with_other_findings(monkeypatch):
    monkeypatch.setattr(revision, "REVISED_INCLUDES_IMP", False)
    original = ORIGINAL_TEXT.replace(OTHER, "6. Other findings:\r\n  a\r\n  b\r\n")
    text = revise(original, REVISED_FORM, conf_date="2026/11/12").text
    assert "6. Other findings:\r\n  a\r\n  b\r\n= = = = = =\r\n\r\n" + TITLE + "\r\n" in text


def test_multi_line_imp_kept():
    original = ORIGINAL_TEXT + "\r\nSuggest PET-CT."
    parsed = parse_form(original)
    assert parsed.imp == "Lung cancer, preliminary imaging staging T3N3M1a (AJCC 9th edition).\r\nSuggest PET-CT."
    assert revise(original, REVISED_FORM, conf_date="2026/11/12").text.endswith(
        "(AJCC 9th edition).\r\nSuggest PET-CT.")


def test_text_after_form_rejected():
    """勾選表附在自由文字後面；之後還有其他段落表示貼錯範圍，不猜哪些屬於原版。"""
    parsed = parse_form(ORIGINAL_TEXT + "\r\n\r\nFINDINGS: something else.")
    assert parsed.errors == ("勾選表後面還有其他文字，請只貼到 IMP 為止",)


def test_trailing_blank_lines_after_imp_ignored():
    assert parse_form(ORIGINAL_TEXT + "\r\n\r\n  \r\n").errors == ()


def test_imaging_date_must_match_original():
    result = revise(ORIGINAL_TEXT, REVISED_FORM.model_copy(update=dict(imaging_date="2026/09/30")),
                    conf_date="2026/11/12")
    assert result.text is None
    assert result.errors == ("修訂版的檢查日期與原勾選表不同",)


def test_over_4000_chars_warns():
    result = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2026/11/12")
    assert len(result.text) > 4000
    assert result.warnings == ("修訂分期全文（含前面的報告文字）超過 4000 字",)


def test_filled_blanks_kept_in_both_versions():
    """醫師在 Imaging Protocol、Location Other 的 ____ 填了文字：兩份都保留。"""
    original = (ORIGINAL_TEXT.replace("Imaging Protocol: ____ ", "Imaging Protocol: contrast-enhanced")
                .replace("□Other: ____ ", "■Other: hilum"))
    parsed = parse_form(original)
    assert parsed.errors == ()
    assert parsed.form.location == {"LUL", "Other"}
    revised = REVISED_FORM.model_copy(update=dict(location={"LUL", "Other"}))
    text = revise(original, revised, conf_date="2026/11/12").text
    assert text.count("   Imaging Protocol: contrast-enhanced \r\n") == 2  # 模板 ____ 後的空白保留
    assert text.count("■Other: hilum \r\n") == 2


def test_revised_form_pasted_alone_rejected():
    first = REVISED_SAMPLE[:REVISED_SAMPLE.index("\r\n\r\n" + TITLE)]
    first = first.replace("    Tumor >5", "    □Tumor >5").replace("    N3:", "    □N3:").replace("      M1a:", "      □M1a:")
    parsed = parse_form(first + "\r\nIMP:\r\nLung cancer, preliminary imaging staging T4N2aM0 (AJCC 9th edition).")
    assert parsed.errors == ("貼上的是修訂版勾選表；再次修訂尚未支援，請貼上原勾選表",)


def test_other_findings_whitespace_kept():
    original = ORIGINAL_TEXT.replace(OTHER, "6. Other findings:\r\n  a\r\n  \r\n  b  \r\n")
    assert parse_form(original).other_findings == ("  a", "  ", "  b  ")


# ---------- code review 第二輪 ----------

def test_4000_count_includes_report_text_before_form(monkeypatch):
    monkeypatch.setattr(revision, "MAX_CHARS", 6000)
    assert revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2026/11/12").warnings == ()
    long_report = "FINDINGS:\r\n" + "x" * 1000 + "\r\n\r\n" + ORIGINAL_TEXT
    assert revise(long_report, REVISED_FORM, conf_date="2026/11/12").warnings == (
        "修訂分期全文（含前面的報告文字）超過 6000 字",)


def test_other_location_text_dropped_when_revision_unchecks_other():
    original = ORIGINAL_TEXT.replace("□Other: ____ ", "■Other: lingula")
    text = revise(original, REVISED_FORM, conf_date="2026/11/12").text   # 修訂版只勾 LUL
    top, bottom = text.split("\r\n\r\n" + TITLE)
    assert "□Other: ____ \r\n" in top
    assert "■Other: lingula \r\n" in bottom


def test_blank_text_kept_as_written():
    original = ORIGINAL_TEXT.replace("Imaging Protocol: ____ ", "Imaging Protocol:   thin section")
    assert parse_form(original).blanks[0] == "  thin section"


def test_whole_previous_revision_gets_revision_message():
    assert parse_form(REVISED_SAMPLE).errors == ("貼上的是修訂版勾選表；再次修訂尚未支援，請貼上原勾選表",)


def test_blank_line_right_after_imp_label_allowed():
    original = ORIGINAL_TEXT.replace("IMP:\r\n", "IMP:\r\n\r\n")
    assert parse_form(original).imp == "Lung cancer, preliminary imaging staging T3N3M1a (AJCC 9th edition)."


def test_future_conference_date_warns():
    result = revise(ORIGINAL_TEXT, REVISED_FORM, conf_date="2999/11/12")
    assert result.text is not None
    assert "討論會日期晚於今天，請確認年份" in result.warnings


# ---------- 可填文字的欄位：讀入原勾選表時帶入，修訂版可修改 ----------

FILLED = (ORIGINAL_TEXT.replace("Imaging Protocol: ____ ", "Imaging Protocol: contrast-enhanced")
          .replace("□Other: ____ ", "■Other: hilum")
          .replace(OTHER, "6. Other findings:\r\n  Old TB in RUL.\r\n  \r\n   Emphysema.\r\n"))


def test_parse_puts_text_into_form_fields():
    form = parse_form(FILLED).form
    assert form.protocol == "contrast-enhanced"
    assert form.location_other == "hilum"
    assert form.other_findings == "Old TB in RUL.\n\n Emphysema."    # 去掉模板的兩格空白，其餘照寫


def test_parse_blank_fields_are_none():
    form = parse_form(ORIGINAL_TEXT).form
    assert (form.protocol, form.location_other, form.other_findings) == (None, None, None)


def test_parse_other_text_without_other_checked_not_put_in_form():
    """原版有填 Other 部位卻沒勾 Other：不放進勾選（會違反檢查），原版重印仍照原樣。"""
    original = ORIGINAL_TEXT.replace("□Other: ____ ", "□Other: hilum")
    parsed = parse_form(original)
    assert parsed.errors == () and parsed.form.location_other is None
    text = revise(original, REVISED_FORM, conf_date="2026/11/12").text
    assert "□Other: hilum \r\n" in text.split("\r\n\r\n" + TITLE)[1]


def test_round_trip_through_form_fields_is_verbatim():
    """讀入後不修改直接產生修訂版：文字欄位與原版逐字相同。"""
    form = parse_form(FILLED).form
    revised = form.model_copy(update=dict(size_cm="7.5", t={"T4_size"}, n={"N2a"}, m={"M0"}))
    top, bottom = revise(FILLED, revised, conf_date="2026/11/12").text.split("\r\n\r\n" + TITLE)
    for part in (top, bottom):
        assert "   Imaging Protocol: contrast-enhanced \r\n" in part
        assert "■Other: hilum \r\n" in part
        assert "6. Other findings:\r\n  Old TB in RUL.\r\n  \r\n   Emphysema.\r\n= = = = = =" in part


def test_revised_text_fields_can_be_edited():
    form = parse_form(FILLED).form
    revised = form.model_copy(update=dict(protocol="", location_other="right hilum",
                                          other_findings="New pleural effusion."))
    top, bottom = revise(FILLED, LungForm(**revised.model_dump()), conf_date="2026/11/12").text.split(
        "\r\n\r\n" + TITLE)
    assert "   Imaging Protocol: ____ \r\n" in top          # 醫師清空：修訂版印回 ____
    assert "■Other: right hilum \r\n" in top
    assert "6. Other findings:\r\n  New pleural effusion.\r\n= = = = = =" in top
    assert "   Imaging Protocol: contrast-enhanced \r\n" in bottom   # 原版照原樣
    assert "  Old TB in RUL." in bottom


def test_long_other_findings_in_original_still_parsed():
    """code review：原版 Other findings 很長（以前照抄不檢查長度）仍要能讀入。"""
    long = "  " + "x" * 2500
    parsed = parse_form(ORIGINAL_TEXT.replace(OTHER, f"6. Other findings:\r\n{long}\r\n"))
    assert parsed.errors == ()
    assert parsed.form.other_findings == "x" * 2500


def test_too_long_original_text_reports_specific_error():
    parsed = parse_form(ORIGINAL_TEXT.replace(OTHER, "6. Other findings:\r\n  " + "x" * 4001 + "\r\n"))
    assert parsed.errors == ("原勾選表手寫的文字太長（Other findings 上限 4000 字、其他欄位 1000 字），請先縮短再貼上",)
