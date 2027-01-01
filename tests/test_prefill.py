"""F9 由輸入的發現預先勾選肺癌勾選表（app/prefill.py）。

原則：醫師明寫的才勾；看不出來就留空並說明，留空時 generate() 不會產生勾選表，不會印出猜的分期。
"""

import pytest
from fastapi.testclient import TestClient

from app.lung_form import LungForm, generate
from app.main import app
from app.prefill import prefill

client = TestClient(app)
MASS = "RUL spiculated mass 3.2 cm, likely lung cancer"


def form(text, **answers):
    return prefill(text, answers).form


def notes(text):
    return {n.field for n in prefill(text).notes if not n.filled}


def test_complete_input_fills_whole_form():
    f = form(f"{MASS}\nNo lymphadenopathy\nNo distant metastasis")
    assert f == {"modality": ["CT"], "location": ["RUL"], "size": "measurable", "size_cm": "3.2",
                 "t": ["T2a"], "n": ["N0"], "m": ["M0"]}
    assert "stage IB" in generate(LungForm(imaging_date="2026/12/29", **f)).text


def test_nothing_written_about_nodes_or_metastasis_is_left_blank():
    """醫師沒寫淋巴結與轉移，不可因此勾 N0、M0。"""
    f = form(MASS)
    assert f["n"] == [] and f["m"] == []
    assert {"n", "m"} <= notes(MASS)
    assert generate(LungForm(imaging_date="2026/12/29", **f)).text is None


# ---------- 部位與大小 ----------

@pytest.mark.parametrize("text, location", [
    ("RUL mass 3 cm", ["RUL"]), ("3 cm mass in left lower lobe", ["LLL"]), ("RML: mass 3 cm", ["RML"]),
    ("Lingula: mass 3 cm", ["LUL"]),
    ("RML/RLL: mass 5 cm", []),                       # 跨兩葉：由醫師選
    ("Rt lung mass 3 cm", []),
    ("RUL mass 3 cm\nLLL nodule 8 mm", []),           # 兩個病灶，看不出哪個是原發
    ("RUL lung cancer 3 cm\nLLL nodule 8 mm", ["RUL"]),
    ("RUL mass 3 cm\nCalcified nodule in LLL", ["RUL"]),
    ("RUL mass 3 cm\nLLL nodule 8 mm, suspicious for metastasis", ["RUL"]),
    ("Calcified nodule in LLL", []), ("RUL consolidation", []), ("No cardiomegaly", []), ("", []),
    ("Lung cancer in RUL s/p RUL lobectomy", []),
])
def test_location(text, location):
    assert form(text)["location"] == location


@pytest.mark.parametrize("text, cm", [
    ("RUL mass 32 mm", "3.2"), ("RUL mass 16.3mm", "1.63"), ("RUL mass 30 mm", "3"), ("RUL mass 5.0 cm", "5.0"),
    ("RUL mass 2.3 x 4.5 cm", "4.5"), ("RUL: mass 2 cm, prev 3 cm", "2"), ("RUL mass .5 cm", "0.5"),
    ("RUL mass", None),
    ("RUL mass 3-4 cm", None), ("RUL mass >3 cm", None),
    ("RUL mass 3 cm, previously 5 cm", None), ("RUL mass, 2 cm from carina", None),
    ("RUL mass 3 cm\nRUL nodule 5 mm", None),
    ("RUL mass with mediastinal LN 1.5 cm", None),    # 大小是淋巴結的
])
def test_size(text, cm):
    f = form(text)
    assert f["size_cm"] == cm
    assert f["size"] == ("measurable" if cm else None)
    if cm is None:
        assert f["t"] == []


# ---------- T ----------

@pytest.mark.parametrize("cm, t", [("1", "T1a"), ("2", "T1b"), ("3", "T1c"), ("4", "T2a"), ("5", "T2b"),
                                   ("7", "T3_size"), ("7.1", "T4_size")])
def test_t_by_size(cm, t):
    assert form(f"RUL mass {cm} cm")["t"] == [t]


@pytest.mark.parametrize("text", [
    "RUL GGO 1.5 cm", "RUL part-solid nodule 2 cm",             # 依實質部分大小判定
    "RUL mass 3 cm with chest wall invasion", "RUL mass 3 cm invading mediastinum",
    "RUL mass 3 cm, abutting pleura", "RUL mass 3 cm\nRUL atelectasis",
    "RUL lung cancer 3 cm\nRLL nodule 8 mm",                    # 可能是衛星結節
    "RUL lung cancer 3 cm\nRt lung nodule",
    "RML/RLL: mass 2.5 cm",                                    # 侵犯鄰近肺葉至少 T2a
])
def test_t_left_blank_when_size_is_not_enough(text):
    assert form(text)["t"] == []
    assert "t" in notes(text)


# ---------- N ----------

@pytest.mark.parametrize("text, n", [
    ("No lymphadenopathy", ["N0"]), ("No enlarged LNs", ["N0"]), ("No LN metastasis", ["N0"]),
    ("No mediastinal or hilar lymphadenopathy", ["N0"]),
    ("No mediastinal mass", []), ("No axillary lymphadenopathy", []), ("No hilar lymphadenopathy", []),
    ("No lymphadenopathy, liver nodule", []),                    # 補充問題還沒回答
    ("Enlarged mediastinal LNs", []),                            # 沒寫是不是轉移
    ("Right hilar LN metastasis", ["N1"]),
    ("Left hilar LN metastasis", ["N3"]), ("Bilateral mediastinal LN metastases", ["N3"]),
    ("Supraclavicular LN metastasis", ["N3"]),
    ("Mediastinal LN metastasis", []),                           # 沒寫側別：N2 或 N3
    ("R/O right hilar LN metastasis", []), ("Axillary LN metastasis", []),
    ("No lymphadenopathy\nRight hilar LN metastasis", []),
])
def test_n(text, n):
    assert form(f"RUL mass 3 cm\n{text}")["n"] == n


@pytest.mark.parametrize("text", ["Subcarinal LN metastasis", "Right hilar and mediastinal LN metastases"])
def test_n2_asks_for_subdivision(text):
    """範例只勾 N2a／N2b，不勾上層；看不出幾站時留空並說明是 N2。"""
    result = prefill(f"RUL mass 3 cm\n{text}")
    assert result.form["n"] == []
    assert any(n.field == "n" and "N2a" in n.text for n in result.notes)


def test_unsubdivided_n2_does_not_print_stage():
    f = form(f"{MASS}\nSubcarinal LN metastasis\nNo distant metastasis")
    assert generate(LungForm(imaging_date="2026/12/29", **f)).text is None


# ---------- M ----------

@pytest.mark.parametrize("text, m", [
    ("No distant metastasis", ["M0"]), ("No evidence of distant metastasis", ["M0"]), ("No metastasis", ["M0"]),
    ("No bone metastasis", []), ("No liver metastasis", []),
    ("LLL nodule, likely metastasis", ["M1a"]), ("Malignant pleural effusion", ["M1a"]), ("Pleural metastasis", ["M1a"]),
    ("Pleural effusion", []),
    ("Solitary brain metastasis", ["M1b"]), ("Left adrenal metastasis, single", ["M1b"]), ("Liver metastasis", []),          # 沒寫幾個：M1b 或 M1c1
    ("Liver metastases", ["M1c1"]), ("other: multiple T-L spine osteolytic change, likely meta", ["M1c1"]),
    ("Liver metastases\nBone metastasis", ["M1c2"]), ("Liver and adrenal metastases", ["M1c2"]),
    ("Pleural metastasis\nLiver metastases", ["M1c1"]),
    ("Liver metastases\nR/O bone metastasis", []), ("Liver cyst and bone metastases", ["M1c1"]),
    ("other: liver cyst and bone metastases", []),
    ("Liver nodule, indeterminate", []), ("Liver metastasis cannot be excluded", []), ("Multiple metastases", []),
    ("No distant metastasis\nLiver metastases", []),
    ("RLL nodule, likely metastasis", []),
])
def test_m(text, m):
    assert form(f"RUL mass 3 cm\n{text}")["m"] == m


@pytest.mark.parametrize("text", ["No lymphadenopathy or distant metastasis", "No lymphadenopathy and no distant metastasis"])
def test_n0_and_m0_in_one_sentence(text):
    f = form(f"RUL mass 3 cm\n{text}")
    assert (f["n"], f["m"]) == (["N0"], ["M0"])


def test_ipsilateral_other_lobe_metastasis_is_t4_nodule():
    assert "T4_nodule" in form("RUL mass 3 cm\nRLL nodule, likely metastasis")["t"]


def test_same_lobe_metastasis_left_blank():
    assert form("RUL mass 3 cm\nRUL nodule, likely metastasis")["t"] == []


def test_every_result_is_a_valid_form():
    for text in ("", MASS, "RUL mass", "格式: A\nRUL: mass 3 cm\nother: liver metastases", "RUL GGN 8 mm"):
        LungForm(imaging_date="2026/12/29", **form(text))


# ---------- code review 找到的寫法 ----------

@pytest.mark.parametrize("text", ["RUL mass 5 cm with calcification\nLLL nodule 8 mm",
                                  "RUL mass 5 cm\nRUL calcified granuloma\nLLL nodule 8 mm",
                                  "RUL mass 5 cm with inflammation\nLLL nodule 8 mm"])
def test_benign_word_does_not_hide_the_mass(text):
    f = form(text)
    assert (f["location"], f["size_cm"], f["t"]) == ([], None, [])


@pytest.mark.parametrize("text", [
    "RUL mass 5 cm without calcification but invading chest wall", "RUL mass 3 cm without cavitation and with chest wall invasion",
    "RUL mass 3 cm with satellite nodule", "RUL mass 3 cm infiltrating the mediastinum", "RUL mass 3 cm with esophageal involvement",
    "RUL mass 3 cm crossing the fissure", "RUL mass with 1.5 cm cavity", "RUL mass 3 cm encircling SVC",
    "RUL mass 3 cm\nLymphangitic carcinomatosis in RLL",
])
def test_unrecognised_description_leaves_t_blank(text):
    assert form(text)["t"] == []


@pytest.mark.parametrize("text", [
    "other: bone metastases (-)", "other: No liver, bone metastases", "other: right hilar LN metastasis (-)",
    "other: bone metastases: no", "other: bone metastases negative", "No liver, bone metastases",
])
def test_denied_metastasis_is_not_ticked(text):
    f = form(f"RUL mass 3 cm\n{text}")
    assert f["n"] == [] and f["m"] == []


@pytest.mark.parametrize("text, n", [
    ("Right hilar LN metastasis\nEnlarged left supraclavicular LN", []), ("Right hilar LN metastasis\nEnlarged mediastinal LNs", []),
    ("Right hilar LN metastasis with left pleural metastasis", []),
    ("No lymphadenopathy\nEnlarged right paratracheal node 2 cm", []), ("No lymphadenopathy\nEnlarged right paratracheal lesion", []),
])
def test_other_nodes_leave_n_blank(text, n):
    assert form(f"RUL mass 3 cm\n{text}")["n"] == n


def test_nodes_without_lymph_are_nodes():
    assert form("RUL mass 3 cm\nNo lymphadenopathy\nRight hilar nodes metastasis")["n"] == []
    assert form("RUL mass 3 cm\nRight hilar nodes metastasis")["n"] == ["N1"]


def test_loose_tl_spine():
    """縮寫展開會把 T-L spine 變成 T-left spine。"""
    assert form("RUL mass 3 cm\nMultiple T-L spine osteolytic change, likely meta")["m"] == ["M1c1"]


def test_count_word_of_the_mass_is_not_the_metastasis():
    assert form("RUL solitary mass 3 cm with bone metastasis")["m"] == []


# ---------- 第二輪 code review：寫在另一行的發現 ----------

CLEAR = "RUL mass 3 cm\nNo lymphadenopathy\nNo distant metastasis\n"


@pytest.mark.parametrize("text", [
    "Pericardial effusion, likely malignant", "Pleural effusion, suspicious for malignancy", "Adrenal nodule, likely malignant",
    "Osteolytic lesion in T8, likely malignant", "Multiple liver nodules, suspicious for malignancy", "Malignant ascites", "Liver nodule 2 cm",
])
def test_possible_spread_leaves_m_blank(text):
    assert form(CLEAR + text)["m"] == []


@pytest.mark.parametrize("text", [
    "RLL spiculated nodule 8 mm, likely metastasis", "RLL satellite nodule, likely metastasis", "Phrenic nerve palsy", "SVC syndrome",
    "Horner syndrome", "Right brachial plexus encroachment", "Bronchial cutoff", "Mediastinal mass",
])
def test_unrecognised_other_finding_leaves_t_blank(text):
    assert form(CLEAR + text)["t"] == []


@pytest.mark.parametrize("text", ["Emphysema", "Coronary artery calcification", "Calcified nodule in LLL", "Renal cyst", "Thoracic spondylosis",
                                  "Gallstones", "Mild cardiomegaly"])
def test_harmless_findings_do_not_block(text):
    f = form(CLEAR + text)
    assert (f["t"], f["n"], f["m"]) == (["T1c"], ["N0"], ["M0"])


def test_no_other_metastasis_is_not_m0():
    f = form("RUL mass 3 cm\nNo other distant metastasis\nNo other lymphadenopathy")
    assert f["n"] == [] and f["m"] == []


def test_soft_tissue_part_of_bone_metastasis_is_not_another_organ():
    assert form("RUL mass 3 cm\nSolitary rib metastasis with soft tissue mass")["m"] == []


@pytest.mark.parametrize("word", ["unlikely malignant", "r/o malignancy", "possible malignancy"])
def test_uncertain_malignancy_is_not_the_primary(word):
    assert form(f"RUL mass 5 cm\nLLL nodule 8 mm, {word}")["location"] == []


@pytest.mark.parametrize("text", ["RUL mass 3,2 cm", "RUL: mass 3,2 cm"])
def test_decimal_comma_is_unclear(text):
    assert form(text)["size_cm"] is None


def test_metastases_in_both_lungs_with_ipsilateral_lobe():
    f = form("RUL mass 3 cm\nRLL and LLL nodules, likely metastases")
    assert "T4_nodule" in f["t"] and f["m"] == ["M1a"]


# ---------- API ----------

def test_api():
    body = client.post("/api/lung-form/prefill", json={"text": MASS}).json()
    assert body["errors"] == []
    assert body["form"]["t"] == ["T2a"]
    assert {"field": "t", "filled": True, "text": body["notes"][3]["text"]} == body["notes"][3]
    assert not any("spiculated" in n["text"] for n in body["notes"])


def test_api_input_error_returns_blank_form():
    body = client.post("/api/lung-form/prefill", json={"text": "RUM: mass 3 cm"}).json()
    assert body["errors"] and body["form"]["location"] == [] and body["form"]["modality"] == []


def test_api_uses_answers():
    text = f"{MASS}\nNo lymphadenopathy, liver nodule"
    body = client.post("/api/lung-form/prefill", json={"text": text, "answers": {"negative:2": "first"}}).json()
    assert body["form"]["n"] == ["N0"]


def test_api_does_not_log_content(caplog):
    with caplog.at_level("DEBUG"):
        client.post("/api/lung-form/prefill", json={"text": "RUL mass 9.87 cm SENTINEL_1234"})
        client.post("/api/lung-form/prefill", json={"text": "SENTINEL_1234: x"})
    assert "SENTINEL_1234" not in caplog.text and "9.87" not in caplog.text


# ---------- 醫師逐項確認看不懂的發現 ----------

STAGEABLE = "RUL lung cancer 3.2 cm\nNo lymphadenopathy\nNo distant metastasis"
STAGED = {"t": ["T2a"], "n": ["N0"], "m": ["M0"]}


def stage(result):
    return {k: result.form[k] for k in ("t", "n", "m")}


def review(text, value="unrelated"):
    """每一項看不懂的發現都回答 value。"""
    return prefill(text, reviews={u.id: value for u in prefill(text).unclear})


def test_understood_input_has_nothing_to_review():
    assert prefill(f"{STAGEABLE}\nEmphysema\nRenal cyst").unclear == ()


@pytest.mark.parametrize("finding", ["Hiatal hernia", "Pleural thickening", "S/P port-A", "Pneumonia", "LLL atelectasis",
                                     "Liver nodule", "LLL nodule 8 mm"])
def test_unrelated_finding_no_longer_blocks(finding):
    text = f"{STAGEABLE}\n{finding}"
    before = prefill(text)
    assert [u.can_dismiss for u in before.unclear] == [True]
    assert stage(before) != STAGED
    after = review(text)
    assert stage(after) == STAGED
    assert after.form["location"] == ["RUL"]
    assert [u.value for u in after.unclear] == ["unrelated"]      # 還列出來，醫師可以改答案


def test_related_finding_still_blocks():
    text = f"{STAGEABLE}\nHiatal hernia"
    result = review(text, "related")
    assert stage(result) == {"t": [], "n": [], "m": []}
    assert [u.value for u in result.unclear] == ["related"]


def test_every_unclear_finding_must_be_confirmed():
    text = f"{STAGEABLE}\nHiatal hernia\nPleural thickening"
    first, second = prefill(text).unclear
    assert "hernia" in first.text.lower() and "thickening" in second.text.lower()
    assert stage(prefill(text, reviews={first.id: "unrelated"})) == {"t": [], "n": [], "m": []}
    assert stage(review(text)) == STAGED


@pytest.mark.parametrize("finding", ["Possible liver metastasis", "Thyroid malignancy", "Chest wall invasion", "Necrotic mediastinal LN 2 cm",
                                     "Tumor encasing SVC", "Rib destruction", "Phrenic nerve palsy", "SVC syndrome", "Horner syndrome",
                                     "Right brachial plexus encroachment", "Bronchial cutoff", "Mediastinal mass", "Hilar mass",
                                     "RLL satellite nodule", "RML collapse"])
def test_staging_words_cannot_be_dismissed(finding):
    """寫到轉移、惡性、侵犯、淋巴結的不能略過，送了答案也不採用。"""
    text = f"{STAGEABLE}\n{finding}"
    assert [u.can_dismiss for u in prefill(text).unclear] == [False]
    assert stage(review(text)) == stage(prefill(text)) != STAGED


def test_dismissed_effusion_keeps_the_malignant_reminder():
    result = review(f"{STAGEABLE}\nModerate right pleural effusion")
    assert result.form["m"] == ["M0"]
    assert any(n.field == "m" and "惡性積液" in n.text for n in result.notes)


def test_review_does_not_choose_the_primary():
    """看不出哪個是原發病灶時，不能靠略過病灶決定。"""
    text = "RUL mass 3 cm\nLLL nodule 8 mm\nHiatal hernia"
    assert ["hernia" in u.text.lower() for u in prefill(text).unclear] == [True]
    assert review(text).form["location"] == []


def test_review_does_not_invent_n0_or_m0():
    result = review("RUL lung cancer 3.2 cm\nHiatal hernia")
    assert stage(result) == {"t": ["T2a"], "n": [], "m": []}


def test_old_review_does_not_apply_to_another_finding():
    old = {u.id: "unrelated" for u in prefill(f"{STAGEABLE}\nHiatal hernia").unclear}
    assert stage(prefill(f"{STAGEABLE}\nPleural thickening", reviews=old)) == {"t": [], "n": [], "m": []}


def test_same_words_in_another_lobe_are_reviewed_separately():
    ids = {u.id for u in prefill(f"{STAGEABLE}\nRML: opacity\nLLL: opacity").unclear}
    assert len(ids) == 2


def test_api_review():
    body = {"text": f"{STAGEABLE}\nHiatal hernia"}
    item = client.post("/api/lung-form/prefill", json=body).json()["unclear"][0]
    assert item["can_dismiss"] and item["value"] is None
    data = client.post("/api/lung-form/prefill", json={**body, "reviews": {item["id"]: "unrelated"}}).json()
    assert data["form"]["t"] == ["T2a"] and data["unclear"][0]["value"] == "unrelated"
    assert client.post("/api/lung-form/prefill", json={**body, "reviews": {item["id"]: "maybe"}}).status_code == 422


@pytest.mark.parametrize("line", ["RLL: No consolidation, nodule", "other: No pleural effusion, bone metastasis", "No pleural effusion, bone metastasis",
                                  "RLL: No fibrosis, consolidation", "No cardiomegaly, pneumonia"])
def test_unconfirmed_finding_that_may_change_the_stage_leaves_tnm_blank(line):
    form = prefill(f"LLL: lung cancer 3 cm\n{line}").form
    assert form["t"] == form["n"] == form["m"] == [] and form["location"] == ["LLL"]


def test_unconfirmed_harmless_finding_does_not_block_t():
    assert prefill("LLL: lung cancer 3 cm\nother: No cardiomegaly, coronary artery calcification").form["t"] == ["T1c"]
