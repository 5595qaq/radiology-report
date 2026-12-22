"""組合完整報告（app/compose.py、POST /api/report/compose）：關鍵字＋草稿結果 → 自由文字報告。"""

import pytest
from fastapi.testclient import TestClient

from app.compose import ComposeRequest, compose, input_fields
from app.main import app

client = TestClient(app)
SENTINEL = "SENTINEL_1234"


def lobe(title, text):
    return {"kind": "lobe", "title": title, "text": text}


def other(text):
    return {"kind": "other", "title": None, "text": text}


def run(keywords, **kwargs):
    return compose(ComposeRequest(keywords=keywords, **kwargs))


def ok(keywords, **kwargs) -> str:
    result = run(keywords, **kwargs)
    assert result.errors == (), result.errors
    return result.text


# ---------- 欄位 ----------

def test_input_fields_exclude_those_from_keywords():
    assert input_fields("A") == ["stable_items"]
    assert input_fields("B") == ["primary_cancer", "primary_cancer_short"]
    assert input_fields("C") == []
    assert input_fields("D") == ["clinical_info"]
    assert input_fields("E") == []


def test_api_fields_have_labels():
    body = client.get("/api/report/fields").json()
    assert [f["name"] for f in body["A"]] == ["stable_items"]
    assert all(f["label"] for fs in body.values() for f in fs)


# ---------- 格式 A、C：段落位置 ----------

def test_format_a_lobe_and_other_paragraphs():
    text = ok("格式: A\nCMP: 2023/12/18\nRUL: x\nother: plate\n", fields={"stable_items": "post-op changes"},
              paragraphs=[lobe("Right Upper Lobe", "Thickening."), other("Plate in the left clavicle.")],
              impression=["Stable."])
    assert "\r\nRight Upper Lobe:\r\nThickening.\r\n" in text
    assert "the post-op changes appear stable" in text and "2023/12/18" in text
    assert text.index("Mediastinum and Hila:") < text.index("Others:\r\nPlate in the left clavicle.")


def test_multiple_other_lines_share_one_others_heading():
    text = ok("格式: C\nRUL: x\nother: a\nother: b\n",
              paragraphs=[lobe("Right Upper Lobe", "A."), other("Plate."), other("Stent.")], impression=["x"])
    assert text.count("Others:") == 1
    assert "Others:\r\nPlate.\r\nStent." in text


def test_format_a_cmp_without_stable_items_is_error_with_label():
    result = run("格式: A\nCMP: 2023/12/18\nRUL: x\n", paragraphs=[lobe("Right Upper Lobe", "x")],
                 impression=["x"])
    assert result.text is None
    assert any("Comparison 中穩定的項目" in e for e in result.errors)
    assert not any("stable_items" in e for e in result.errors)


# ---------- 格式 B、D：肺與其它寫進固定段落 ----------

def test_format_d_lobes_go_into_lungs_and_other_into_others():
    text = ok("格式: D\nRML: nodule\nother: liver cyst\n", fields={"clinical_info": "abnormal GGO"},
              paragraphs=[lobe("Right Middle Lobe", "A nodule in RML."), lobe("Left Lower Lobe", "B."),
                          other("Liver cyst.")], impression=["x"])
    assert "2.Lungs:\r\nA nodule in RML.\r\nB.\r\n" in text
    assert "7.Others:\r\nLiver cyst." in text


def test_format_b_lobe_replaces_lung_normal_sentence_with_warning():
    result = run("格式: B\nRUL: nodule\n", fields={"primary_cancer": "colon ca", "primary_cancer_short": "colon"},
                 paragraphs=[lobe("Right Upper Lobe", "A nodule.")], impression=["x"])
    assert "Lungs and Pleura:\r\nA nodule.\r\n" in result.text
    assert "The lungs are clear" not in result.text
    assert any("正常句" in w for w in result.warnings)


def test_format_b_other_has_no_place_is_error():
    result = run("格式: B\nother: plate\n", fields={"primary_cancer": "x", "primary_cancer_short": "y"},
                 paragraphs=[other("Plate.")])
    assert result.text is None
    assert any("other" in e for e in result.errors)


def test_missing_header_field_error_uses_label():
    result = run("格式: D\nRML: x\n", paragraphs=[lobe("Right Middle Lobe", "x")], impression=["x"])
    assert result.text is None
    assert any("CLINICAL INFORMATION" in e for e in result.errors)
    assert not any("clinical_info" in e for e in result.errors)


def test_format_e_keeps_input_order():
    text = ok("格式: E\nother: a\nRUL: b\n", paragraphs=[other("A."), lobe("Right Upper Lobe", "B.")],
              impression=["x"])
    assert text.index("Others:\r\nA.") < text.index("Right Upper Lobe:\r\nB.")


# ---------- Recommendation ----------

def test_format_a_followup_only_rec_uses_default_sentence():
    text = ok("格式: A\nRUL: x\nrec: f/u 3m\n", paragraphs=[lobe("Right Upper Lobe", "x")], impression=["x"],
              recommendation="f/u 3m")
    assert "Recommendation:\r\nContinue clinical follow-up. Another imaging study may be warranted in 3 months." \
        in text


def test_format_a_other_rec_kept_verbatim_with_warning():
    result = run("格式: A\nRUL: x\nrec: biopsy or imaging 3m\n", paragraphs=[lobe("Right Upper Lobe", "x")],
                 impression=["x"], recommendation="biopsy or imaging 3m")
    assert result.text.endswith("Recommendation:\r\nbiopsy or imaging 3m")
    assert any("Recommendation" in w for w in result.warnings)


def test_rec_for_format_without_recommendation_goes_last_in_impression():
    result = run("格式: C\nRUL: x\nrec: biopsy\n", paragraphs=[lobe("Right Upper Lobe", "x")],
                 impression=["First."], recommendation="biopsy")
    assert result.text.endswith("Impression:\r\n1. First.\r\n2. biopsy")
    assert any("Impression" in w for w in result.warnings)


# ---------- 錯誤 ----------

def test_keyword_errors_returned():
    result = run("RUL: x\n")
    assert result.text is None and result.errors


def test_unknown_field_is_error():
    result = run("格式: C\nRUL: x\n", fields={"clinical_info": "x"}, paragraphs=[lobe("Right Upper Lobe", "x")])
    assert result.text is None and result.errors


def test_blank_paragraphs_ignored():
    result = run("格式: C\nRUL: x\n", paragraphs=[lobe("Right Upper Lobe", "  ")], impression=["x"])
    assert "異常段落尚未輸入" in result.warnings


# ---------- API ----------

def test_api_compose():
    r = client.post("/api/report/compose", json={
        "keywords": "格式: C\nRUL: x\n", "paragraphs": [lobe("Right Upper Lobe", "A GGO.")], "impression": ["x"]})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["errors"] == [] and "Right Upper Lobe:\r\nA GGO." in body["text"]
    assert body["chars"] > 0 and body["max_chars"] == 4000


def test_api_compose_does_not_echo_or_log_content(caplog):
    caplog.set_level("INFO")
    body = client.post("/api/report/compose", json={
        "keywords": f"格式: B\n{SENTINEL}: x\n", "fields": {"primary_cancer": SENTINEL},
        "paragraphs": [other(SENTINEL)], "impression": [SENTINEL]}).json()
    assert body["errors"]
    assert SENTINEL not in str(body["errors"]) and SENTINEL not in str(body["warnings"])
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize("payload", [
    {"keywords": "格式: C", "paragraphs": [{"kind": "x", "title": None, "text": "a"}]},
    {"keywords": "格式: C", "extra": 1},
    {"keywords": "x" * 20_001},
])
def test_api_compose_rejects_bad_input_without_echo(payload):
    r = client.post("/api/report/compose", json=payload)
    assert r.status_code == 422
    assert "x" * 50 not in r.text


@pytest.mark.parametrize("source", ["keywords", "pending"])
def test_format_b_d_keyword_fallback_keeps_lobe(source):
    """B、D 的肺葉合併成一段：關鍵字原文沒有肺葉，要加上肺葉標題，否則看不出病灶在哪。"""
    text = ok("格式: D\nRUL: nodule 5mm\nLLL: GGO 8mm\n", fields={"clinical_info": "x"},
              paragraphs=[{**lobe("Right Upper Lobe", "nodule 5mm"), "source": source},
                          {**lobe("Left Lower Lobe", "GGO 8mm"), "source": source}], impression=["x"])
    assert "2.Lungs:\r\nRight Upper Lobe: nodule 5mm\r\nLeft Lower Lobe: GGO 8mm\r\n" in text


def test_format_d_llm_sentences_not_prefixed():
    text = ok("格式: D\nRUL: nodule\n", fields={"clinical_info": "x"},
              paragraphs=[{**lobe("Right Upper Lobe", "A nodule in the RUL."), "source": "llm"}], impression=["x"])
    assert "2.Lungs:\r\nA nodule in the RUL.\r\n" in text
