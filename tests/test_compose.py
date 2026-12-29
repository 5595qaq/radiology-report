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
    assert input_fields("A") == ["clinical_info", "stable_items"]
    assert input_fields("B") == ["clinical_info", "primary_cancer_short"]
    assert input_fields("C") == []
    assert input_fields("D") == ["clinical_info"]
    assert input_fields("E") == []


def test_api_options_formats_fields_and_lobes():
    """畫面用：格式名稱（取自設定檔）、要另外填的欄位、範例、常見句型寫法、肺葉縮寫。"""
    from app.formats import FORMATS
    body = client.get("/api/report/options").json()
    assert [f["id"] for f in body["formats"]] == ["A", "B", "C", "D", "E", "U"]
    for f in body["formats"]:
        assert f["name"] == FORMATS[f["id"]].name
        assert f["example"]
    a = body["formats"][0]
    assert [x["name"] for x in a["fields"]] == ["clinical_info", "stable_items"]
    assert all(x["label"] for x in a["fields"])
    assert any("post-op thickening + stitches, stable" in p for p in a["phrases"])
    assert {x["abbr"] for x in body["lobes"]} >= {"RUL", "RML", "RLL", "LUL", "LLL"}
    assert all(x["name"] for x in body["lobes"])


@pytest.mark.parametrize("fmt", ["A", "B", "C", "D", "E"])
def test_format_example_parses_and_composes(fmt):
    """「插入範例」的內容：關鍵字解析沒有錯誤，填好欄位後可以組合出報告。"""
    from app.compose import FORMAT_EXAMPLES
    from app.keywords import parse_keywords
    from app.sentences import assemble, plan_sentences
    keywords = f"格式: {fmt}\n{FORMAT_EXAMPLES[fmt]}\n"
    parsed = parse_keywords(keywords)
    assert parsed.errors == ()
    draft = assemble(plan_sentences(parsed), None)
    fields = {n: "x" for n in input_fields(fmt)}
    result = run(keywords, fields=fields,
                 paragraphs=[{"kind": p.kind, "title": p.title, "source": p.source,
                              "text": " ".join(s.text for s in p.sentences)} for p in draft.paragraphs],
                 impression=[i.text for i in draft.impression] or ["x"], recommendation=draft.recommendation)
    assert result.errors == (), result.errors


def test_format_e_example_shows_findings_on_separate_other_lines():
    """格式 E 的範例示範不同發現分開寫成多行 other，每行各算一項。"""
    from app.compose import FORMAT_EXAMPLES
    from app.keywords import parse_keywords
    parsed = parse_keywords(f"格式: E\n{FORMAT_EXAMPLES['E']}\n")
    assert len(parsed.other) >= 2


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
    result = run("格式: B\nRUL: nodule\n", fields={"clinical_info": "colon ca", "primary_cancer_short": "colon"},
                 paragraphs=[lobe("Right Upper Lobe", "A nodule.")], impression=["x"])
    assert "Lungs and Pleura:\r\nA nodule.\r\n" in result.text
    assert "The lungs are clear" not in result.text
    assert any("正常句" in w for w in result.warnings)


def test_format_b_other_has_no_place_is_error():
    result = run("格式: B\nother: plate\n", fields={"clinical_info": "x", "primary_cancer_short": "y"},
                 paragraphs=[other("Plate.")])
    assert result.text is None
    assert any("other" in e for e in result.errors)


@pytest.mark.parametrize("fmt", ["A", "B", "D"])
def test_clinical_info_is_optional(fmt):
    """Clinical Information 留給醫師填：沒填也產生報告，只提醒。"""
    result = run(f"格式: {fmt}\nRML: x\n", paragraphs=[lobe("Right Middle Lobe", "x")], impression=["x"])
    assert result.errors == ()
    assert sum("尚未填寫" in w for w in result.warnings) == 1
    assert not any("clinical_info" in w for w in result.warnings)


def test_format_e_keeps_input_order():
    text = ok("格式: E\nother: a\nRUL: b\n", paragraphs=[other("A."), lobe("Right Upper Lobe", "B.")],
              impression=["x"])
    assert text.index("Others:\r\nA.") < text.index("Right Upper Lobe:\r\nB.")


def test_format_e_merges_other_paragraphs_into_one_others():
    """醫師輸入模擬測試：兩行 other: 原本印出兩個「Others:」標題。合成一段，放在第一個 other 的位置。"""
    text = ok("格式: E\nother: a\nRUL: b\nother: c\n",
              paragraphs=[other("A."), lobe("Right Upper Lobe", "B."), other("C.")], impression=["x"])
    assert text.count("Others:") == 1
    assert "Others:\r\nA.\r\nC.\r\n" in text
    assert text.index("Others:") < text.index("Right Upper Lobe:\r\nB.")


# ---------- D 的追蹤句：依醫師範例接在最後一條下面、不編號 ----------

D_TAIL = "follow-up in 12 months may be appropriate to confirm stability."
D_KW = "格式: D\nRML: dense nodule 3.5mm\nrec: follow up 12m\n"


def test_format_d_followup_tail_is_unnumbered_after_items():
    """report_04：1.、2. 之後接一行不編號的 follow-up in 12 months ...。"""
    text = ok(D_KW, fields={"clinical_info": "x"}, paragraphs=[lobe("Right Middle Lobe", "Nodule.")],
              impression=["Coronary calcification.", "Dense nodule in RML.", D_TAIL])
    assert ("IMPRESSION:\r\n1. Coronary calcification.\r\n2. Dense nodule in RML.\r\n" + D_TAIL) in text
    assert "3. " not in text


def test_format_d_followup_tail_with_single_item():
    """report_20：只有一條時不編號，下一行接追蹤句。"""
    text = ok(D_KW, fields={"clinical_info": "x"}, paragraphs=[lobe("Right Middle Lobe", "Nodule.")],
              impression=["Dense nodule in RML.", D_TAIL])
    assert ("IMPRESSION:\r\nDense nodule in RML.\r\n" + D_TAIL) in text


def test_format_d_edited_tail_is_numbered_like_other_items():
    """醫師改過那一句就當一般條目，不猜它是不是追蹤句。"""
    text = ok(D_KW, fields={"clinical_info": "x"}, paragraphs=[lobe("Right Middle Lobe", "Nodule.")],
              impression=["Dense nodule in RML.", "Follow-up in 6 months."])
    assert "1. Dense nodule in RML.\r\n2. Follow-up in 6 months." in text


def test_tail_sentence_not_special_without_followup_rec():
    """關鍵字沒有 rec: follow up 12m 時，同一句也只是一般條目。"""
    text = ok("格式: D\nRML: dense nodule 3.5mm\n", fields={"clinical_info": "x"},
              paragraphs=[lobe("Right Middle Lobe", "Nodule.")], impression=["Dense nodule in RML.", D_TAIL])
    assert "2. " + D_TAIL in text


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
        "keywords": f"格式: B\n{SENTINEL}: x\n", "fields": {"clinical_info": SENTINEL},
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


# ---------- 附上肺癌勾選表 ----------

FORM = {"imaging_date": "2026/09/30", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
        "size_cm": "5.1", "t": ["T4_nodule"], "n": ["N2b"], "m": ["M1c1"]}
C_KW = "格式: C\nRLL: mass 5.1cm\n"
C_PARAS = [lobe("Right Lower Lobe", "A mass.")]


def test_lung_form_appended_after_free_text_with_one_blank_line():
    """依範例（data/samples/lung_form/example_with_free_text.txt）：自由文字後空一行接勾選表。"""
    from app.lung_form import LungForm, generate
    form_text = generate(LungForm(**FORM)).text
    text = ok(C_KW, paragraphs=C_PARAS, impression=["Lung cancer."], lung_form=FORM)
    assert text.endswith("Impression:\r\nLung cancer.\r\n\r\n" + form_text)
    assert "T4N2bM1c1, stage IVB" in text
    assert "\n" not in text.replace("\r\n", "")


def test_lung_form_errors_block_report():
    result = run(C_KW, paragraphs=C_PARAS, impression=["x"], lung_form={**FORM, "m": ["M1c"]})
    assert result.text is None
    assert result.errors and all(e.startswith("勾選表：") for e in result.errors)


def test_lung_form_warnings_prefixed():
    result = run(C_KW, paragraphs=C_PARAS, impression=["x"], lung_form={**FORM, "t": ["T1c"]})
    assert result.text is not None
    assert any(w.startswith("勾選表：") and "T 類別與大小不符" in w for w in result.warnings)


def test_char_limit_counts_free_text_and_form_together():
    long = "x" * 2600   # 自由文字本身不到 4000 字，加上勾選表才超過
    alone = run(C_KW, paragraphs=[lobe("Right Lower Lobe", long)], impression=["x"])
    assert not any("4000" in w for w in alone.warnings)
    both = run(C_KW, paragraphs=[lobe("Right Lower Lobe", long)], impression=["x"], lung_form=FORM)
    assert sum("4000" in w for w in both.warnings) == 1


def test_free_text_errors_still_reported_with_form():
    result = run("格式: A\nCMP: 2023/12/18\nRML: x\n", paragraphs=[lobe("Right Middle Lobe", "x")],
                 impression=["x"], lung_form=FORM)
    assert result.text is None and any("Comparison" in e for e in result.errors)


def test_api_compose_lung_form_validation_prefixed():
    r = client.post("/api/report/compose", json={
        "keywords": C_KW, "paragraphs": C_PARAS, "lung_form": {**FORM, "imaging_date": ""}})
    assert r.status_code == 422
    assert r.json()["errors"] == ["勾選表：日期格式應為 YYYY/MM/DD"]


def test_api_compose_with_lung_form():
    body = client.post("/api/report/compose", json={
        "keywords": C_KW, "paragraphs": C_PARAS, "impression": ["x"], "lung_form": FORM}).json()
    assert body["errors"] == []
    assert "Imaging Report Form for the Lung Cancer" in body["text"]
    assert body["chars"] == len(body["text"].replace("\r\n", "\n"))


# ---------- 欄位的範例與「報告中會寫成」（畫面提示） ----------

def test_every_field_has_example_and_usage():
    body = client.get("/api/report/options").json()
    for f in body["formats"]:
        for field in f["fields"]:
            if field["name"] == "clinical_info":   # 留給醫師填，不放範例；可以寫多行
                assert field["example"] is None and field["multiline"] is True
            elif field["choices"]:                # 點選的欄位（顯影劑）
                assert field["example"] is None
            else:
                assert field["example"] and field["multiline"] is False
            assert field["usage"], field["name"]
            for usage in field["usage"]:
                assert "{" not in usage and "}" not in usage


def test_usage_is_config_sentence_with_example_filled_in():
    """「報告中會寫成」由設定檔的醫師原文句子套入範例產生，與實際輸出一致。"""
    from app.compose import FIELD_EXAMPLES
    body = client.get("/api/report/options").json()
    fields = {x["name"]: x for f in body["formats"] for x in f["fields"]}
    stable = fields["stable_items"]
    assert stable["example"] == FIELD_EXAMPLES["stable_items"]
    assert any(f"the {stable['example']} appear stable" in u for u in stable["usage"])
    short = fields["primary_cancer_short"]
    assert any(f"as indicated for {short['example']}." in u for u in short["usage"])
    assert any("No evidence of pulmonary metastases" in u for u in short["usage"])
    # 單獨一行的標頭欄位：說明印在哪個標題下
    usages = {f["id"]: x["usage"] for f in body["formats"] for x in f["fields"] if x["name"] == "clinical_info"}
    assert usages == {"A": ["印在報告最上面「Clinical Information:」的下一行"],
                      "B": ["印在報告最上面「Clinic information:」的下一行"],
                      "D": ["印在報告最上面「CLINICAL INFORMATION:」的下一行"],
                      "U": ["印在報告最上面「Clinical Information:」的下一行"]}


def test_field_examples_compose_into_report_verbatim():
    """範例照填進去，產生的報告確實包含「報告中會寫成」的句子。"""
    from app.compose import FIELD_EXAMPLES
    body = client.get("/api/report/options").json()
    usages = {x["name"]: x["usage"] for f in body["formats"] for x in f["fields"]}
    text = ok("格式: B\n", fields={n: FIELD_EXAMPLES[n] for n in input_fields("B") if n in FIELD_EXAMPLES})
    for usage in usages["primary_cancer_short"]:
        assert usage.split("：", 1)[1] in text


def test_format_b_omitted_recommendation_warns():
    """code review：缺原發癌簡稱時不印 Recommendations，要提醒，不可默默少一段。"""
    def rec_warnings(**kwargs):
        result = run(paragraphs=[lobe("Right Upper Lobe", "A nodule.")], impression=["x"], **kwargs)
        assert result.errors == ()
        return "Recommendations:" in result.text, [w for w in result.warnings if "未印" in w and "Recommendations" in w]
    printed, warned = rec_warnings(keywords="格式: B\nRUL: nodule\n")
    assert not printed and len(warned) == 1 and "原發癌簡稱" in warned[0]
    assert rec_warnings(keywords="格式: B\nRUL: nodule\n", fields={"primary_cancer_short": "colon cancer"}) == (True, [])
    assert rec_warnings(keywords="格式: B\nRUL: nodule\nrec: CT 3m\n", recommendation="CT 3m") == (True, [])
    # A 沒寫 rec 是醫師的選擇，不提醒
    assert run("格式: A\nRUL: x\n", paragraphs=[lobe("Right Upper Lobe", "x")], impression=["x"]).warnings == (
        "Clinical Information 尚未填寫",)
