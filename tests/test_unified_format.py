"""統一格式（config/formats/U.yaml）：關鍵字沒有寫「格式:」時使用。"""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.compose import FORMAT_EXAMPLES, ComposeRequest, compose, input_fields
from app.formats import FORMATS
from app.keywords import parse_keywords
from app.loose import interpret
from app.main import app
from app.report_checks import check_report
from app.sentences import assemble, plan_sentences

CONFIG = Path(__file__).resolve().parent.parent / "config" / "formats"
client = TestClient(app)


def draft(keywords: str, fields=None, impression=None, contrast="without"):
    """不經 LLM 的完整流程：關鍵字 → 草稿 → 組合。"""
    parsed = interpret(keywords).parsed
    assert parsed.errors == (), parsed.errors
    d = assemble(plan_sentences(parsed), None)
    return compose(ComposeRequest(
        keywords=keywords, fields={**(fields or {}), **({"contrast": contrast} if contrast else {})},
        paragraphs=[{"kind": p.kind, "title": p.title, "source": p.source, "section": p.section,
                     "text": " ".join(s.text for s in p.sentences)} for p in d.paragraphs],
        impression=impression if impression is not None else [i.text for i in d.impression],
        recommendation=d.recommendation))


def test_no_format_line_uses_unified_format():
    assert parse_keywords("RUL: nodule 5mm\n").format == "U"
    assert parse_keywords("格式: C\nRUL: nodule 5mm\n").format == "C"     # 舊格式仍可直接寫


def test_all_normal_layout():
    result = draft("", fields={"clinical_info": "cough"})
    assert result.errors == ()
    assert result.text == "\r\n".join([
        "Clinical Information:", "cough", "",
        "Technique:", "Axial imaging of the chest was obtained without contrast.",
        "Evaluation of the hila, vessels and upper abdominal organs is limited without IV contrast.", "",
        "Findings:", "",
        "Heart and Great Vessels:", "Normal heart size. No pericardial effusion. No thoracic aortic aneurysm.", "",
        "Lungs:", "No suspicious pulmonary nodule or mass. No consolidation.", "",
        "Airways:", "The trachea and main bronchi are patent.", "",
        "Pleura:", "No pleural effusion, thickening or nodularity.", "",
        "Mediastinum and Lymph Nodes:",
        "No mediastinal mass. No enlarged supraclavicular, mediastinal, hilar or axillary lymph nodes.", "",
        "Chest Wall and Bones:",
        "No chest wall mass. No suspicious lytic or sclerotic lesion in the visualized bones.", "",
        "Upper Abdomen:", "No focal lesion in the visualized liver or adrenal glands.", "",
        "Impression:"])
    assert "Impression 尚未輸入" in result.warnings
    assert any("沒有輸入任何異常" in w for w in result.warnings)


def test_abnormal_layout_lobes_under_lungs():
    result = draft("CMP: 2023/12/18\nLUL: GGO 4 mm, stable\nRUL: post-op thickening + stitches, stable\n"
                   "other: internal fixation plate, L clavicle\nrec: f/u 3m\n")
    assert result.errors == ()
    text = result.text
    assert "Comparison:\r\nCT chest dated 2023/12/18\r\n\r\nFindings:" in text
    assert "\r\nLungs:\r\nLeft Upper Lobe:\r\nA ground-glass opacity (GGO) measuring 4 mm" in text
    assert "\r\nRight Upper Lobe:\r\nThere is focal interlobular thickening" in text
    assert "No suspicious pulmonary nodule" not in text          # 肺有異常就不印肺的正常句
    assert text.index("Upper Abdomen:") < text.index("Others:\r\n") < text.index("Impression:\r\n1. ")
    assert text.endswith("Recommendation:\r\nContinue clinical follow-up. "
                         "Another imaging study may be warranted in 3 months.")
    assert "\n" not in text.replace("\r\n", "")
    assert not any("沒有輸入任何異常" in w for w in result.warnings)
    assert any("Lungs 有異常" in w and "沒有印這一段的正常句" in w for w in result.warnings)
    assert not any("格式 U" in w for w in result.warnings)


def test_other_goes_to_others_and_keeps_upper_abdomen():
    text = draft("other: internal fixation plate, L clavicle\n").text
    assert "Upper Abdomen:\r\nNo focal lesion in the visualized liver or adrenal glands.\r\n\r\nOthers:\r\n" in text


def test_sections_without_input_are_omitted():
    text = draft("RUL: nodule 5mm\n").text
    for title in ("Comparison:", "Others:", "Recommendation:"):
        assert title not in text


def test_pending_or_unsupported_sentences_are_not_printed():
    """胸部 CT 沒有掃到的部位、要看顯影時相才能說的、以及還沒決定的句子，都不自動印。"""
    for contrast in ("without", "with"):
        text = draft("", contrast=contrast).text.lower()
        for word in ("filling defect", "embolism", "pelvi", "bowel", "brain", "no prior", "normal chest", "metastas"):
            assert word not in text


def test_followup_12m_goes_to_recommendation():
    text = draft("RML: dense nodule 3.5mm\nrec: follow up 12m\n").text
    assert "Recommendation:\r\nContinue clinical follow-up. Another imaging study may be warranted in 12 months." in text


def test_phrases_are_doctors_original():
    def phrases(f):
        return yaml.safe_load((CONFIG / f"{f}.yaml").read_text(encoding="utf-8"))["phrases"]
    originals = {**phrases("A"), **phrases("C")}
    for key, text in phrases("U").items():
        assert text == originals[key], key


def test_fields_example_and_options():
    assert input_fields("U") == ["contrast", "purpose", "symptom", "clinical_info"]
    assert draft(FORMAT_EXAMPLES["U"]).errors == ()
    formats = {f["id"]: f for f in client.get("/api/report/options").json()["formats"]}
    contrast = formats["U"]["fields"][0]
    assert [c["value"] for c in contrast["choices"]] == ["without", "with"]
    assert formats["U"]["name"] == FORMATS["U"].name and formats["U"]["phrases"]


@pytest.mark.parametrize("keywords", ["", "CMP: 2023/12/18\nRUL: post-op thickening + stitches, stable\n"])
def test_own_sentences_do_not_trigger_checks(keywords):
    text = draft(keywords, impression=["Post-operative changes in the right upper lobe."] if keywords else ["x"]).text
    assert [i for i in check_report(text) if i.kind == "consistency"] == []


MEDIASTINUM = "No mediastinal mass. No enlarged supraclavicular, mediastinal, hilar or axillary lymph nodes."
HEART = "Normal heart size. No pericardial effusion. No thoracic aortic aneurysm."
BONES = "No chest wall mass. No suspicious lytic or sclerotic lesion in the visualized bones."


@pytest.mark.parametrize("other, line", [
    ("Ascending aortic aneurysm 45 mm.", HEART),
    ("Dilatation of the ascending aorta.", HEART),
    ("Pericardial effusion.", HEART),
    ("Cardiomegaly.", HEART),
    ("Hepatic cyst 12 mm.", "No focal lesion in the visualized liver or adrenal glands."),
    ("Left adrenal nodule 15 mm.", "No focal lesion in the visualized liver or adrenal glands."),
    ("Metastases in the liver.", "No focal lesion in the visualized liver or adrenal glands."),
    ("Sclerotic lesion in the T5 vertebral body.", BONES),
    ("Rib metastasis.", BONES),
    ("Metastases in the thoracic spine.", BONES),
    ("Aneurysm of thoracic and abdominal aorta.", HEART),
    ("Narrowing of the left main bronchus.", "The trachea and main bronchi are patent."),
    ("Mass obstructing the right main bronchus.", "The trachea and main bronchi are patent."),
    ("Thickened pleura on the right.", "No pleural effusion, thickening or nodularity."),
    ("Pleural-based mass 3 cm.", "No pleural effusion, thickening or nodularity."),
    ("Thickening of the left pleura.", "No pleural effusion, thickening or nodularity."),
    ("Nodule in RLL.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("GGO in the RUL.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Nodule in the lingula.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Right pleural thickening.", "No pleural effusion, thickening or nodularity."),
    ("Left pleural effusion.", "No pleural effusion, thickening or nodularity."),
    ("Endobronchial lesion in the left main bronchus.", "The trachea and main bronchi are patent."),
    ("Chest wall invasion of the left 3rd rib.", BONES),
    ("Rib destruction on the left side.", BONES),
    ("Multiple nodules in both lungs.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Emphysematous changes in both lungs.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Enlarged axillary lymph node.",
     "No mediastinal mass. No enlarged supraclavicular, mediastinal, hilar or axillary lymph nodes."),
    ("Anterior mediastinal mass 4 cm.", MEDIASTINUM),
    ("Mass in the anterior mediastinum.", MEDIASTINUM),
    ("Thymoma 3 cm.", MEDIASTINUM),
    ("Mediastinal cyst.", MEDIASTINUM),
    ("A mass measuring 4 cm in the anterior mediastinum.", MEDIASTINUM),
    ("A 4 cm mass is noted in the anterior mediastinum.", MEDIASTINUM),
    ("Mass in the left anterior mediastinum.", MEDIASTINUM),
    ("Mass at the anterior mediastinum.", MEDIASTINUM),
    ("Anterior mediastinal mass 4 cm, R/O thymoma.", MEDIASTINUM),
    ("Mediastinal nodule 2 cm.", MEDIASTINUM),
    ("Mediastinal 4.5 cm mass.", MEDIASTINUM),
    ("Mediastinal neoplasm.", MEDIASTINUM),
    ("Mediastinal and right hilar bulky mass.", MEDIASTINUM),
    ("Thymic soft tissue mass 3 cm.", MEDIASTINUM),
    ("Status post thymectomy, recurrent mediastinal mass 3 cm.", MEDIASTINUM),
    ("Mediastinal teratoma.", MEDIASTINUM),
    ("Tumor invading the mediastinum.", MEDIASTINUM),
    ("Mediastinal invasion is suspected.", MEDIASTINUM),
])
def test_other_contradicting_normal_sentence_is_flagged(other, line):
    """other: 的異常放在 Others，該部位的正常句仍會印：要提醒醫師刪改那一句。"""
    text = compose(ComposeRequest(keywords="other: x\n", impression=["x"], fields={"contrast": "without"},
                                  paragraphs=[{"kind": "other", "title": None, "text": other}])).text
    flagged = {text.split("\r\n")[i.line - 1] for i in check_report(text) if "正常句" in i.message}
    assert line in flagged


@pytest.mark.parametrize("other", ["Thyroid nodule 8 mm.", "Internal fixation plate in the left clavicle.",
                                   "Small juxtapleural fat.", "Coronary artery calcification.",
                                   "Abdominal aortic aneurysm.", "Fatty liver.", "Mediastinal shift to the left.",
                                   "Status post thymectomy for thymoma.", "Previously resected thymoma.", "Ovarian teratoma.",
                                   "S/P resection of mediastinal mass.", "R/O mediastinal mass.",
                                   "Mediastinal shift due to a left pleural-based lipoma.",
                                   "No invasion of the mediastinum.", "Soft tissue nodule in contact with pleura."])
def test_unrelated_other_is_not_flagged(other):
    text = compose(ComposeRequest(keywords="other: x\n", impression=["x"], fields={"contrast": "without"},
                                  paragraphs=[{"kind": "other", "title": None, "text": other}])).text
    assert [i for i in check_report(text) if "正常句" in i.message] == []


# ---------- 有無顯影劑：醫師選擇 ----------

@pytest.mark.parametrize("value", [None, "maybe"])
def test_contrast_must_be_chosen(value):
    """沒選或值不對時不產生報告，不猜。"""
    result = draft("RUL: nodule 5mm\n", contrast=value)
    assert result.text is None and "請選擇有沒有打顯影劑" in result.errors


def test_contrast_changes_only_technique():
    without, with_ = (draft("", contrast=c).text.split("\r\n") for c in ("without", "with"))
    at = without.index("Technique:") + 1
    assert without[at:at + 2] == ["Axial imaging of the chest was obtained without contrast.",
                                  "Evaluation of the hila, vessels and upper abdominal organs is limited without IV contrast."]
    assert without[:at] + ["CT of the chest with IV contrast."] + without[at + 2:] == with_


def test_old_formats_do_not_ask_for_contrast():
    assert all("contrast" not in input_fields(f) for f in "ABCDE")


def test_by_contrast_needs_both_sentences(tmp_path):
    from app.formats import _load
    path = tmp_path / "Z.yaml"
    path.write_text("id: Z\nname: z\nheader:\n  - title: T\n    by_contrast:\n      with: x\nfindings:\n  free: true\n",
                    encoding="utf-8")
    with pytest.raises(ValueError):
        _load(path)


# ---------- 沒有輸入任何異常時的 Impression：依醫師選的檢查目的 ----------

def impression_of(result):
    return result.text.split("Impression:\r\n", 1)[1] if "Impression:\r\n" in result.text else ""


@pytest.mark.parametrize("purpose, sentence", [
    ("general", "No acute abnormality in the chest."),
    ("symptom", "No CT findings in the chest to explain the patient's chest pain."),
    ("suspected", "No CT evidence of malignancy in the chest."),
    ("follow_up", "No CT evidence of recurrent or metastatic disease in the chest."),
    ("follow_up_chest_surgery", "No CT evidence of recurrent or metastatic disease in the chest."),
    ("staging", "No CT evidence of nodal or distant metastasis in the chest."),
])
def test_all_normal_impression_by_purpose(purpose, sentence):
    fields = {"purpose": purpose, "symptom": "chest pain."}
    result = draft("", fields=fields)
    assert impression_of(result) == sentence
    assert "Impression 尚未輸入" not in result.warnings
    assert any("原發腫瘤" in w for w in result.warnings) == (purpose == "staging")
    compared = draft("CMP: 2023/12/18\n", fields=fields)
    assert impression_of(compared) == f"{sentence}\r\nNo significant change since 2023/12/18."
    assert any("No significant change" in w for w in compared.warnings)      # 有沒有變化要醫師確認
    for r in (result, compared):
        assert check_report(r.text) == []


def test_all_normal_impression_blank_without_purpose_or_symptom():
    for fields, word in (({}, "檢查目的"), ({"purpose": "symptom"}, "症狀")):
        result = draft("CMP: 2023/12/18\n", fields=fields)
        assert impression_of(result) == ""
        assert any(word in w and "Impression" in w for w in result.warnings)


def test_purpose_not_used_when_anything_is_entered():
    for keywords in ("RUL: nodule 5mm\n", "other: coronary artery calcification\n"):
        text = draft(keywords, fields={"purpose": "general"}).text
        assert "No acute abnormality" not in text


def test_purpose_not_used_with_lung_form():
    """附上肺癌勾選表表示有腫瘤，不可寫全部正常。"""
    form = {"imaging_date": "2026/12/01", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
            "size_cm": "2.5", "t": ["T1c"], "n": ["N0"], "m": ["M0"]}
    result = compose(ComposeRequest(keywords="", fields={"contrast": "with", "purpose": "suspected"}, lung_form=form))
    assert result.errors == ()
    assert "No CT evidence of malignancy" not in result.text
    assert any("勾選表" in w and "Impression" in w for w in result.warnings)


def test_general_purpose_with_cancer_history_is_flagged():
    fields = {"purpose": "general", "clinical_info": "Colon cancer s/p operation"}
    assert any("癌症" in w for w in draft("", fields=fields).warnings)
    assert not any("癌症" in w for w in draft("", fields={**fields, "purpose": "follow_up"}).warnings)


POST_OP = "Expected postsurgical changes. No new soft tissue mass to suggest local recurrence."


def test_chest_surgery_follow_up_adds_postsurgical_sentence():
    fields = {"purpose": "follow_up_chest_surgery"}
    result = draft("", fields=fields)
    assert f"Lungs:\r\n{POST_OP}\r\nNo suspicious pulmonary nodule or mass. No consolidation.\r\n" in result.text
    assert any("術後變化" in w for w in result.warnings)
    assert not any("沒有印這" in w for w in result.warnings)
    # 其他檢查目的、有輸入異常、附勾選表時都不寫
    assert POST_OP not in draft("", fields={"purpose": "follow_up"}).text
    assert POST_OP not in draft("other: coronary artery calcification\n", fields=fields).text
    form = {"imaging_date": "2026/12/01", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
            "size_cm": "2.5", "t": ["T1c"], "n": ["N0"], "m": ["M0"]}
    with_form = compose(ComposeRequest(keywords="", fields={"contrast": "with", **fields}, lung_form=form))
    assert with_form.errors == () and POST_OP not in with_form.text


def test_purpose_findings_need_known_section(tmp_path):
    from app.formats import _load
    path = tmp_path / "Z.yaml"
    path.write_text("id: Z\nname: z\nfindings:\n  free: true\nimpression:\n  all_normal_by_purpose:\n"
                    "    p: {label: p, text: t, findings: {lungs: x}}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        _load(path)


@pytest.mark.parametrize("history", ["Lung ca s/p op", "HCC", "NSCLC", "breast tumor", "multiple meta", "cancers",
                                     "leukemia", "肺腫瘤"])
def test_cancer_history_abbreviations_are_flagged(history):
    assert any("癌症" in w for w in draft("", fields={"purpose": "general", "clinical_info": history}).warnings)


@pytest.mark.parametrize("history", ["cough", "chest pain", "health check", "cardiac murmur"])
def test_non_cancer_history_is_not_flagged(history):
    assert not any("癌症" in w for w in draft("", fields={"purpose": "general", "clinical_info": history}).warnings)


@pytest.mark.parametrize("nodes, flagged", [(None, True), ("Enlarged right hilar lymph node 15 mm.", False)])
def test_n_stage_needs_abnormal_lymph_node_description(nodes, flagged):
    """統一格式一定印「No enlarged … lymph nodes」：勾 N1 時，這句不算有描述淋巴結。"""
    form = {"imaging_date": "2026/12/01", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
            "size_cm": "2.5", "t": ["T1c"], "n": ["N1"], "m": ["M0"]}
    paragraphs = [{"kind": "lobe", "title": "Right Lower Lobe", "text": "A mass measuring 25 mm in the RLL."}]
    if nodes:
        paragraphs.append({"kind": "other", "title": None, "text": nodes})
    text = compose(ComposeRequest(keywords="RLL: mass 25mm\n", fields={"contrast": "with"}, paragraphs=paragraphs,
                                  impression=["A mass measuring 25 mm in the RLL."], lung_form=form)).text
    assert any(i.item == 6 for i in check_report(text)) == flagged


@pytest.mark.parametrize("t, flagged", [("T4_invasion", True), ("T1c", False)])
def test_t4_invasion_ticked_asks_to_confirm_no_mediastinal_mass(t, flagged):
    form = {"imaging_date": "2026/12/01", "modality": ["CT"], "location": ["RUL"], "size": "measurable",
            "size_cm": "2.5", "t": [t], "n": ["N0"], "m": ["M0"]}
    result = compose(ComposeRequest(
        keywords="RUL: mass 25mm\n", fields={"contrast": "with"}, lung_form=form, impression=["A 25 mm mass in the RUL."],
        paragraphs=[{"kind": "lobe", "title": "Right Upper Lobe", "text": "A mass measuring 25 mm in the RUL."}]))
    assert result.errors == ()
    lines = result.text.split("\r\n")
    hits = [i for i in check_report(result.text) if "T4" in i.message and "縱隔" in i.message]
    assert bool(hits) == flagged
    assert all(lines[i.line - 1] == MEDIASTINUM for i in hits)


@pytest.mark.parametrize("word", ["lung ", "liver ", "mass mediastinal "])
def test_organ_patterns_are_fast_on_very_long_lines(word):
    """單行接近輸入上限（2 萬字）時，矛盾提醒的比對不可拖慢檢查。"""
    from time import perf_counter

    from app.report_checks import _ORGANS
    text = (word * 5000)[:19000]
    start = perf_counter()
    for _, abnormal, negated, _ in _ORGANS:
        abnormal.search(text), negated.search(text)
    assert perf_counter() - start < 2


def test_heading_of_three_lobes_is_not_flagged():
    text = draft("LUL: nodule 5mm\nRUL/RML/RLL: multiple nodules\n").text
    assert "Right Upper Lobe, Right Middle Lobe, Right Lower Lobe:" in text
    assert [i for i in check_report(text) if i.item == 3] == []


def test_invalid_purpose_is_error():
    assert draft("", fields={"purpose": "x"}).text is None
