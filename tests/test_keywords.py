"""#10（tasks 第 9 項）關鍵字解析：docs/spec.md「關鍵字輸入格式」。"""

import pytest
from fastapi.testclient import TestClient

from app.keywords import Size, parse_keywords
from app.main import app

client = TestClient(app)

SPEC_EXAMPLE = """格式: A
CMP: 2023/12/18
RUL: post-op thickening + stitches, stable
LLL: part solid nodule 16.3mm, prev 35mm, response
other: internal fixation plate, L clavicle
rec: biopsy or imaging 3m
"""


def ok(text: str):
    result = parse_keywords(text)
    assert result.errors == (), result.errors
    return result


# ---------- spec 範例 ----------

def test_spec_example():
    r = ok(SPEC_EXAMPLE)
    assert r.format == "A"
    assert r.cmp_date == "2023/12/18"
    assert [f.lobes for f in r.findings] == [("RUL",), ("LLL",)]
    rul, lll = r.findings
    assert rul.items == ("post-op thickening + stitches", "stable")
    assert rul.sizes == () and rul.prev_sizes == ()
    assert lll.items == ("part solid nodule 16.3mm", "prev 35mm", "response")
    assert lll.sizes == (Size("16.3", "mm"),)
    assert lll.prev_sizes == (Size("35", "mm"),)
    assert r.other == ("internal fixation plate, L clavicle",)
    assert r.rec == "biopsy or imaging 3m"
    assert r.rec_months == "3"


def test_crlf_and_fullwidth_colon_and_case():
    r = ok("格式：c\r\nrul： GGO 6.5 mm, stable\r\n")
    assert r.format == "C"
    assert r.findings[0].lobes == ("RUL",)
    assert r.findings[0].sizes == (Size("6.5", "mm"),)


def test_blank_lines_ignored_and_order_kept():
    r = ok("\n格式: E\n\nLUL: dense opacity 2.3 cm\n\nRUL: opacity 1.0 cm\n")
    assert [f.lobes for f in r.findings] == [("LUL",), ("RUL",)]
    assert r.findings[0].sizes == (Size("2.3", "cm"),)


def test_lingula_and_multiple_lobes_on_one_line():
    r = ok("格式: E\nRML/RLL, LLL: linear infiltrations, likely fibrosis\nlingula: linear infiltration\n")
    assert r.findings[0].lobes == ("RML", "RLL", "LLL")
    assert r.findings[1].lobes == ("Lingula",)


def test_same_lobe_twice_keeps_two_findings():
    r = ok("格式: E\nRUL: nodule 5mm\nRUL: GGO 3mm\n")
    assert len(r.findings) == 2


def test_multiple_other_lines():
    r = ok("格式: A\nother: a\nother: b\n")
    assert r.other == ("a", "b")


def test_dimensions_size():
    r = ok("格式: E\nRUL: mass 2.3 x 1.5 cm\n")
    assert r.findings[0].sizes == (Size("2.3 x 1.5", "cm"),)


def test_fullwidth_digits_are_not_sizes():
    r = ok("格式: E\nRUL: nodule ５mm\n")
    assert r.findings[0].sizes == ()


@pytest.mark.parametrize("line, sizes, prev", [
    ("part solid nodule 16.3mm (prev 35mm)", [("16.3", "mm")], [("35", "mm")]),
    ("nodule 16.3mm prev 35mm", [("16.3", "mm")], [("35", "mm")]),
    ("nodule 16.3mm，prev 35mm", [("16.3", "mm")], [("35", "mm")]),
    ("prevascular LN 1.2cm", [("1.2", "cm")], []),
    ("GGO .5 cm", [(".5", "cm")], []),
])
def test_prev_and_size_variants(line, sizes, prev):
    f = ok(f"格式: E\nRUL: {line}\n").findings[0]
    assert f.sizes == tuple(Size(*x) for x in sizes)
    assert f.prev_sizes == tuple(Size(*x) for x in prev)


# ---------- 日期 ----------

@pytest.mark.parametrize("raw, expected", [
    ("2023/12/18", "2023/12/18"),
    ("2023.12./14", "2023/12/14"),
    ("2023/6/29", "2023/06/29"),
    ("2023-6-9", "2023/06/09"),
])
def test_cmp_date_normalized(raw, expected):
    assert ok(f"格式: A\nCMP: {raw}\n").cmp_date == expected


@pytest.mark.parametrize("raw", ["2023/03", "2023/02/30", "18/12/2023", "yesterday", "2023/12/18/1"])
def test_cmp_date_invalid_is_error(raw):
    r = parse_keywords(f"格式: A\nCMP: {raw}\n")
    assert r.cmp_date is None
    assert any("第 2 行" in e for e in r.errors)


# ---------- rec ----------

@pytest.mark.parametrize("rec, months", [
    ("biopsy or imaging 3m", "3"), ("follow up 12 months", "12"), ("CT in 3-6ms", "3-6"),
    ("6 mo", "6"), ("clinical correlation", None), ("follow-up CT in 3 to 6 months", "3-6"),
    ("in 3 ~ 6 months", "3-6"), ("no 5mm nodule", None),
])
def test_rec_months(rec, months):
    assert ok(f"格式: A\nrec: {rec}\n").rec_months == months


# ---------- 錯誤 ----------

def test_missing_format_uses_unified_format():
    r = parse_keywords("RUL: nodule\n")
    assert r.errors == () and r.format == "U"


def test_invalid_format_is_error():
    assert parse_keywords("格式: F\n").errors


def test_duplicate_single_keys_are_errors():
    assert parse_keywords("格式: A\n格式: B\n").errors
    assert parse_keywords("格式: A\nCMP: 2023/12/18\nCMP: 2023/12/19\n").errors
    assert parse_keywords("格式: A\nrec: a\nrec: b\n").errors


def test_invalid_lobe_abbreviation_is_error():
    r = parse_keywords("格式: E\nRML,MLL: fibrosis\n")
    assert any("第 2 行" in e for e in r.errors)


def test_line_without_colon_is_error():
    r = parse_keywords("格式: E\nnodule in RUL\n")
    assert any("第 2 行" in e for e in r.errors)


def test_empty_value_is_error():
    r = parse_keywords("格式: E\nRUL:\n")
    assert any("第 2 行" in e for e in r.errors)


def test_all_errors_listed_at_once():
    r = parse_keywords("格式: X\nCMP: 2023/03\nfoo: bar\n")
    assert len(r.errors) == 3


def test_errors_do_not_echo_input():
    secret = "SENTINEL_1234"
    r = parse_keywords(f"格式: {secret}\nCMP: {secret}\n{secret}: {secret}\n{secret}\nRUL/{secret}: x\n")
    assert len(r.errors) == 5
    assert not any(secret in e for e in r.errors)


# ---------- API ----------

def test_api_parse():
    response = client.post("/api/keywords/parse", json={"text": SPEC_EXAMPLE})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["errors"] == []
    assert data["format"] == "A" and data["cmp_date"] == "2023/12/18"
    assert data["findings"][1]["prev_sizes"] == [{"value": "35", "unit": "mm"}]


def test_api_parse_too_long_without_echo():
    response = client.post("/api/keywords/parse", json={"text": "SENTINEL_1234" * 10_000})
    assert response.status_code == 422
    assert "SENTINEL_1234" not in response.text


# ---------- 醫師輸入模擬測試：全形名稱與更具體的錯誤訊息 ----------

LOBE_LIST = "RUL、RML、RLL、LUL、LLL、Lingula"


def test_fullwidth_names_and_labels_are_accepted():
    r = ok("格式：Ａ\nＣＭＰ：２０２６／０６／１８\nＲＵＬ／ＲＭＬ: nodule 5mm\nｏｔｈｅｒ: plaque\nＲＥＣ: f/u 3m\n")
    assert r.format == "A" and r.cmp_date == "2026/06/18"
    assert r.findings[0].lobes == ("RUL", "RML")
    assert r.other == ("plaque",) and r.rec == "f/u 3m"


def test_fullwidth_content_is_kept_as_typed():
    """內容照原文（全形數字仍不算大小，見 test_fullwidth_digits_are_not_sizes）。"""
    r = ok("格式: E\nＲＵＬ: nodule ５mm\n")
    assert r.findings[0].items == ("nodule ５mm",)


@pytest.mark.parametrize("key", ["右上葉", "左下葉", "舌葉"])
def test_chinese_lobe_name_asks_for_abbreviation(key):
    r = parse_keywords(f"格式: D\n{key}: nodule 5mm\n")
    assert r.errors == (f"第 2 行：肺葉請用英文縮寫：{LOBE_LIST}",)


def test_unknown_item_lists_allowed_names():
    r = parse_keywords("格式: D\nRLU: nodule 5mm\n")
    (e,) = r.errors
    assert e.startswith("第 2 行：無法辨識的項目") and LOBE_LIST in e and "CMP" in e and "other" in e
    assert "RLU" not in e


def test_invalid_lobe_in_list_lists_abbreviations():
    (e,) = parse_keywords("格式: D\nRUL/RLU: nodule 5mm\n").errors
    assert e == f"第 2 行：肺葉縮寫無法辨識，可用：{LOBE_LIST}"


@pytest.mark.parametrize("line", ["RUL nodule 5mm", "rul nodule", "CMP 2026/06/18", "other plaque", "ＲＵＬ nodule"])
def test_missing_colon_after_known_name(line):
    (e,) = parse_keywords(f"格式: D\n{line}\n").errors
    assert e == "第 2 行：名稱後面要加冒號，例如「RUL: nodule 5mm」"


def test_missing_colon_unknown_line_keeps_general_message():
    (e,) = parse_keywords("格式: D\nnodule in right lung\n").errors
    assert e == "第 2 行：請寫成「名稱: 內容」"


# ---------- R/O 之後的鑑別診斷不拆項（反向測試 report_09：拆開後 LLM 寫成「... is suggested」） ----------

@pytest.mark.parametrize("value, items", [
    ("thick-walled cavity lesion 55.4mm, R/O infection, inflammation or metastasis",
     ("thick-walled cavity lesion 55.4mm", "R/O infection, inflammation or metastasis")),
    ("nodule 8mm, r/o meta, granuloma", ("nodule 8mm", "r/o meta, granuloma")),
    ("nodule 8mm, rule out meta, TB", ("nodule 8mm", "rule out meta, TB")),
    ("consolidation, DDx pneumonia, aspiration", ("consolidation", "DDx pneumonia, aspiration")),
    ("mass 3cm, D/D lung cancer, lymphoma", ("mass 3cm", "D/D lung cancer, lymphoma")),
    ("opacity, differential diagnosis infection, hemorrhage", ("opacity", "differential diagnosis infection, hemorrhage")),
    ("cavity lesion R/O TB, fungus, meta", ("cavity lesion R/O TB, fungus, meta",)),       # R/O 在項目中間
    ("nodule 8mm, R/O meta, granuloma; stable", ("nodule 8mm", "R/O meta, granuloma", "stable")),   # 分號結束
    ("nodule 8mm, R/O meta，granuloma", ("nodule 8mm", "R/O meta，granuloma")),       # 全形逗號
    ("GGO 4 mm, stable", ("GGO 4 mm", "stable")),                                    # 沒有 R/O 照舊
    ("GGO, prolonged r/oom", ("GGO", "prolonged r/oom")),                           # 不是整個字
])
def test_differential_after_ro_stays_one_item(value, items):
    r = ok(f"格式: E\nRUL: {value}\n")
    assert r.findings[0].items == items


def test_sizes_still_found_with_ro():
    r = ok("格式: E\nRUL: cavity lesion 55.4mm, R/O infection, inflammation or metastasis\n")
    assert r.findings[0].sizes == (Size("55.4", "mm"),)


# code review：鑑別診斷遇到大小、prev、狀態詞就結束，不吞掉後面的關鍵字
@pytest.mark.parametrize("value, items", [
    ("mass 3cm, R/O meta, granuloma, increased in size", ("mass 3cm", "R/O meta, granuloma", "increased in size")),
    ("nodule 8mm, R/O meta, granuloma, stable", ("nodule 8mm", "R/O meta, granuloma", "stable")),
    ("GGO, R/O AIS, prev 3mm, now 6mm", ("GGO", "R/O AIS", "prev 3mm", "now 6mm")),
    ("nodule, R/O meta, new", ("nodule", "R/O meta", "new")),
    ("nodule, R/O meta, granuloma, f/u 3m", ("nodule", "R/O meta, granuloma", "f/u 3m")),
])
def test_differential_ends_at_size_prev_or_status(value, items):
    assert ok(f"格式: E\nRUL: {value}\n").findings[0].items == items


def test_size_after_differential_is_current_not_prev():
    f = ok("格式: E\nRUL: GGO, R/O AIS, prev 3mm, now 6mm\n").findings[0]
    assert f.sizes == (Size("6", "mm"),) and f.prev_sizes == (Size("3", "mm"),)


@pytest.mark.parametrize("name", ["both lungs", "Bil", "bilateral", "Lt lung", "right lung", "R't lung"])
def test_whole_lung_name_suggests_lobes_or_other(name):
    """模擬 Y1–Y3：兩側或整側肺沒有對應的名稱，錯誤訊息要提示改寫成多個肺葉或 other。"""
    (e,) = parse_keywords(f"格式: E\n{name}: emphysema\n").errors
    assert e.startswith("第 2 行：") and "RUL/RML/RLL" in e and "other" in e


def test_c_r_o_groups_differential_like_r_o():
    r = parse_keywords("格式: E\nother: x\nRUL: nodule 5mm, c/r/o meta, inflammation\n")
    assert r.findings[0].items == ("nodule 5mm", "c/r/o meta, inflammation")
