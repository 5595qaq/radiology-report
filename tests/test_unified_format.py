"""統一格式（config/formats/U.yaml）：關鍵字沒有寫「格式:」時使用。"""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.compose import FORMAT_EXAMPLES, ComposeRequest, compose, input_fields
from app.formats import FORMATS
from app.keywords import parse_keywords
from app.main import app
from app.report_checks import check_report
from app.sentences import assemble, plan_sentences

CONFIG = Path(__file__).resolve().parent.parent / "config" / "formats"
client = TestClient(app)


def draft(keywords: str, fields=None, impression=None, contrast="without"):
    """不經 LLM 的完整流程：關鍵字 → 草稿 → 組合。"""
    parsed = parse_keywords(keywords)
    assert parsed.errors == (), parsed.errors
    d = assemble(plan_sentences(parsed), None)
    return compose(ComposeRequest(
        keywords=keywords, fields={**(fields or {}), **({"contrast": contrast} if contrast else {})},
        paragraphs=[{"kind": p.kind, "title": p.title, "source": p.source,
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
        "Technique:", "Axial imaging of the chest was obtained without contrast.", "",
        "Findings:", "",
        "Heart:", "The heart is normal in size. No pericardial effusion or nodularity.", "",
        "Lungs:", "No suspicious pulmonary nodule or mass. No consolidation.", "",
        "Airway:", "The trachea and main bronchi are patent.", "",
        "Pleura:", "No pleural effusion, thickening or nodularity.", "",
        "Lymph Nodes:",
        "No enlarged supraclavicular, mediastinal, hilar or axillary lymph nodes by size criteria.", "",
        "Vessels:", "unremarkable.", "",
        "Chest Wall:", "No chest wall invasion or rib destruction.", "",
        "Bones:", "No suspicious lytic or sclerotic osseous lesion.", "",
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
    assert text.index("Bones:") < text.index("Others:\r\n") < text.index("Impression:\r\n1. ")
    assert text.endswith("Recommendation:\r\nContinue clinical follow-up. "
                         "Another imaging study may be warranted in 3 months.")
    assert "\n" not in text.replace("\r\n", "")
    assert not any("沒有輸入任何異常" in w for w in result.warnings)
    assert any("統一格式" in w and "Lungs" in w for w in result.warnings)
    assert not any("格式 U" in w for w in result.warnings)


def test_sections_without_input_are_omitted():
    text = draft("RUL: nodule 5mm\n").text
    for title in ("Comparison:", "Others:", "Recommendation:"):
        assert title not in text


def test_pending_or_unsupported_sentences_are_not_printed():
    """無顯影劑胸部 CT 不能說的、以及還沒決定的句子，都不自動印。"""
    text = draft("").text.lower()
    for word in ("filling defect", "liver", "adrenal", "brain", "no prior", "metastas", "normal chest"):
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


@pytest.mark.parametrize("other, line", [
    ("Coronary artery calcification.", "unremarkable."),
    ("Atherosclerotic plaques in the aortic arch.", "unremarkable."),
    ("Ascending aortic aneurysm 45 mm.", "unremarkable."),
    ("Right pleural thickening.", "No pleural effusion, thickening or nodularity."),
    ("Left pleural effusion.", "No pleural effusion, thickening or nodularity."),
    ("Endobronchial lesion in the left main bronchus.", "The trachea and main bronchi are patent."),
    ("Chest wall invasion of the left 3rd rib.", "No chest wall invasion or rib destruction."),
    ("Rib destruction on the left side.", "No chest wall invasion or rib destruction."),
    ("Multiple nodules in both lungs.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Emphysematous changes in both lungs.", "No suspicious pulmonary nodule or mass. No consolidation."),
    ("Enlarged axillary lymph node.",
     "No enlarged supraclavicular, mediastinal, hilar or axillary lymph nodes by size criteria."),
])
def test_other_contradicting_normal_sentence_is_flagged(other, line):
    """other: 的異常放在 Others，該部位的正常句仍會印：要提醒醫師刪改那一句。"""
    text = compose(ComposeRequest(keywords="other: x\n", impression=["x"], fields={"contrast": "without"},
                                  paragraphs=[{"kind": "other", "title": None, "text": other}])).text
    flagged = {text.split("\r\n")[i.line - 1] for i in check_report(text) if "正常句" in i.message}
    assert line in flagged


@pytest.mark.parametrize("other", ["Thyroid nodule 8 mm.", "Internal fixation plate in the left clavicle.",
                                   "Small juxtapleural fat."])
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


def test_contrast_changes_only_technique_and_vessels():
    without, with_ = (draft("", contrast=c).text.split("\r\n") for c in ("without", "with"))
    assert [(a, b) for a, b in zip(without, with_, strict=True) if a != b] == [
        ("Axial imaging of the chest was obtained without contrast.", "CT of the chest with IV contrast."),
        ("unremarkable.", "The great vessels are patent, without filling defect or encasement.")]


def test_old_formats_do_not_ask_for_contrast():
    assert all("contrast" not in input_fields(f) for f in "ABCDE")


@pytest.mark.parametrize("other", ["Filling defect in the right pulmonary artery.", "Pulmonary embolism.",
                                   "Coronary artery calcification."])
def test_contrast_vessel_sentence_contradiction_is_flagged(other):
    text = compose(ComposeRequest(keywords="other: x\n", impression=["x"], fields={"contrast": "with"},
                                  paragraphs=[{"kind": "other", "title": None, "text": other}])).text
    assert any("血管" in i.message for i in check_report(text))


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
    ("symptom", "No CT findings to explain the patient's chest pain."),
    ("suspected", "No CT evidence of malignancy within the scanned range."),
    ("follow_up", "No CT evidence of local recurrence or metastatic disease within the scanned range."),
    ("staging", "No CT evidence of nodal or distant metastasis within the scanned range."),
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


def test_invalid_purpose_is_error():
    assert draft("", fields={"purpose": "x"}).text is None
