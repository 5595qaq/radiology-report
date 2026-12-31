"""寬鬆輸入的 code review 案例（app/loose.py）：不可把異常當成正常、把「沒有」當成「有」、改掉或弄丟醫師寫的內容。"""

import re

import pytest

from app.loose import interpret
from test_loose import draft, section


def positives(text, answers=None):
    parsed = interpret(text, answers).parsed
    assert parsed.errors == ()
    return ["/".join(f.lobes) + ": " + ", ".join(f.items) for f in parsed.findings] + [f"{p.section}: {o}" for p, o in zip(parsed.places, parsed.other)]


def report(text, answers=None):
    return draft("non-contrast\nCMP: 2023/12/18\n" + text, answers).text


@pytest.mark.parametrize("line", ["Heart size is not normal", "Heart size at upper limit of normal", "Clear cell carcinoma of right kidney",
                                  "Lungs not clear", "Aorta normal caliber except focal dilatation"])
def test_abnormal_line_with_a_normal_word_is_kept(line):
    assert len(positives(line)) == 1 and interpret(line).negatives == ()


@pytest.mark.parametrize("line", ["Heart size normal", "Normal heart size", "The trachea and main bronchi are patent", "Lungs are clear bilaterally"])
def test_normal_line_is_not_a_finding(line):
    assert positives(line) == [] and len(interpret(line).negatives) == 1


def test_normal_line_is_printed():
    assert "Spleen normal." in section(report("Spleen normal"), "Upper Abdomen")


@pytest.mark.parametrize("line", ["No cardiomegaly with RUL mass", "No pleural effusion or RUL mass 3 cm", "No PE, RUL infarct",
                                  "Without evidence of recurrence, 3 cm mass in RUL", "No PE, infarct",
                                  "No pericardial effusion with small bilateral pleural effusion", "No pleural effusion with atelectasis"])
def test_finding_after_a_negative_is_asked_or_kept(line):
    interp = interpret(line)
    assert interp.parsed.findings or [q.id for q in interp.questions] == ["negative:1"]
    assert positives(line, {"negative:1": "first"})


@pytest.mark.parametrize("line", ["No nodule or mass in RUL", "No consolidation, mass or effusion", "No nodule in RUL or LLL", "No nodule larger than 5 mm in RUL",
                                  "No right or left pleural effusion", "No mediastinal, hilar lymphadenopathy", "No nodule in left upper lobe or right lower lobe"])
def test_plain_negative_list_is_not_asked(line):
    assert interpret(line).questions == () and positives(line) == []


@pytest.mark.parametrize("line", ["No interval growth of RUL nodule 5 mm", "No increase in size of RUL nodule 5 mm", "No evidence of progression of RUL nodule"])
def test_no_growth_is_a_known_lesion(line):
    assert [p[:3] for p in positives(line)] == ["RUL"] and [q.id for q in interpret(line).questions] == ["cmp_date"]


def test_question_ids_do_not_move_when_another_answer_changes():
    text = "Rt lung nodule post Rt VATS; Rt lung consolidation"
    before = [q.id for q in interpret(text, {"resected:1": "present"}).questions if q.id.startswith("lobe")]
    assert len(before) == 2
    after = [q.id for q in interpret(text, {"resected:1": "resected"}).questions if q.id.startswith("lobe")]
    assert after == before[1:]
    parsed = interpret(text, {before[0]: "RLL", "resected:1": "resected"}).parsed
    assert parsed.findings == ()


def test_differential_list_stays_together():
    out = positives("RUL: nodule 5 mm, R/O TB, left pleural effusion or metastasis")
    assert len(out) == 1 and "R/O TB, left pleural effusion or metastasis" in out[0]


def test_vertebral_shorthand_only_for_levels():
    assert "T12, T11" in positives("S/P vertebroplasty of T12,11")[0]
    assert "T2, 3 nodules" in positives("Stage T2, 3 nodules")[0]


def test_suggestive_of_is_not_a_recommendation():
    interp = interpret("RLL consolidation. Suggestive of pneumonia")
    assert interp.parsed.rec is None and len(interp.parsed.findings) == 1
    assert "Suggestive of pneumonia" in interp.parsed.findings[0].items[0]


def test_contrast_extravasation_is_not_the_technique():
    interp = interpret("No contrast extravasation")
    assert interp.contrast is None and positives("No contrast extravasation") == [] and len(interp.negatives) == 1


@pytest.mark.parametrize("line, title, normal", [
    ("Left pleural effusion with LLL atelectasis", "Pleura", "No pleural effusion"),
    ("RUL mass with mediastinal lymphadenopathy", "Mediastinum and Lymph Nodes", "No mediastinal mass"),
    ("RUL: mass with mediastinal lymphadenopathy", "Mediastinum and Lymph Nodes", "No mediastinal mass")])
def test_mixed_line_does_not_print_the_other_section(line, title, normal):
    text = report(line)
    assert normal not in text and f"\r\n{title}:\r\n" not in text


def test_negative_goes_to_the_named_organ():
    assert "No renal mass." in section(report("No renal mass"), "Upper Abdomen")
    text = report("No thyroid nodule")
    assert "No thyroid nodule." in section(text, "Others") and "Lungs:" not in text


def test_previous_size_keeps_its_marker():
    parsed = interpret("RUL nodule 8 mm, previous 2023/12/18 5 mm").parsed
    assert parsed.cmp_date == "2023/12/18"
    assert [s.value if hasattr(s, "value") else s for s in parsed.findings[0].prev_sizes] and "prev 5 mm" in parsed.findings[0].items[0]


def test_surgery_date_is_not_the_comparison():
    assert interpret("S/P previous 2020/01/05 RUL lobectomy").parsed.cmp_date is None


@pytest.mark.parametrize("line", ["No. 1 nodule in RUL 5 mm", "No 2 nodule in RUL 5 mm"])
def test_numbered_lesion_is_not_a_negative(line):
    assert len(positives(line)) == 1 and interpret(line).negatives == ()


@pytest.mark.parametrize("line", ["Pleural effusion (-)", "Pleural effusion: no", "Pleural effusion not seen", "Mediastinal LAP (-)", "LAP: no",
                                  "Nil pleural effusion", "Rib fracture (-)"])
def test_negation_after_the_finding(line):
    assert positives(line) == [] and len(interpret(line).negatives) == 1


def test_trailing_negation_of_two_findings_is_asked():
    interp = interpret("Pleural effusion and mediastinal LAP (-)")
    assert interp.parsed.other == () and [q.id for q in interp.questions] == ["negative:1"]
    answered = interpret("Pleural effusion and mediastinal LAP (-)", {"negative:1": "last"})
    assert answered.parsed.other == ("Pleural effusion",) and len(answered.negatives) == 1


def test_trailing_negation_only_reaches_its_own_finding():
    assert positives("RUL nodule 5 mm, pleural effusion (-)") == ["RUL: right upper lobe nodule 5 mm"]


def test_descriptor_after_comma_stays_with_the_lobe():
    interp = interpret("LUL: GGO 4 mm, stable; no pleural effusion")
    assert interp.parsed.findings[0].items == ("GGO 4 mm", "stable") and interp.parsed.other == () and len(interp.negatives) == 1
    parsed = interpret("RUL: nodule 5 mm, spiculated; left pleural effusion").parsed
    assert parsed.findings[0].items == ("nodule 5 mm", "spiculated") and parsed.other == ("left pleural effusion",)


@pytest.mark.parametrize("line", ["CMP: 2023 12 18", "CMP：２０２３/１２/１８", "CMP: 2023.12./18", "Comparison 2023 12 18"])
def test_date_forms_accepted_before(line):
    parsed = interpret(f"{line}\nRUL: nodule").parsed
    assert parsed.cmp_date == "2023/12/18" and parsed.other == ()


def test_finding_after_surgery_is_its_own_item():
    assert sorted(p.split(":")[0] for p in positives("S/P RUL lobectomy with left rib fracture")) == ["chest_wall_bones", "lungs"]
    assert [p.split(":")[0] for p in positives("S/P RUL lobectomy with new LLL nodule 5 mm")] == ["LLL", "lungs"]


@pytest.mark.parametrize("line", ["RUL nodule with T8 fracture", "S/P RUL lobectomy with T8 compression fracture", "RUL nodule, left 6th rib fracture"])
def test_level_stays_with_its_fracture(line):
    assert re.search(r"(T8|6th rib) (compression )?fracture", " ".join(positives(line)))


def test_words_inside_a_line_are_not_removed():
    assert "previous study: 5 mm" in positives("RUL nodule 8 mm, previous study: 5 mm")[0]
    for line in ("RUL: mass, contrast enhanced, 3 cm", "RUL mass, contrast-enhanced, 3 cm", "Contrast-enhanced nodule in RUL"):
        assert re.search("contrast.enhanced", positives(line)[0], re.I) and interpret(line).contrast is None and ", ," not in positives(line)[0]


def test_full_width_letters():
    assert [f.lobes for f in interpret("ＲＵＬ nodule ５ mm").parsed.findings] == [("RUL",)]


@pytest.mark.parametrize("line", ["No acute PE. Chronic thrombus in right pulmonary artery", "No LAP. old fracture of left 6th rib", "No PTX. 5 mm nodule in RUL"])
def test_sentence_after_an_abbreviation_is_separate(line):
    assert len(positives(line)) == 1 and len(interpret(line).negatives) == 1


def test_period_in_a_short_form_does_not_end_the_sentence():
    assert len(positives("Nodule approx. 5 mm in RUL")) == 1 and len(positives("Rt. lung nodule")) == 1


@pytest.mark.parametrize("line, title", [
    ("Great vessels unremarkable", "Heart and Great Vessels"), ("Heart size within normal range", "Heart and Great Vessels"),
    ("Heart is not enlarged", "Heart and Great Vessels"), ("Bones are intact", "Chest Wall and Bones"),
    ("Bony thorax intact", "Chest Wall and Bones"), ("Major airways are patent", "Airways"),
    ("Lymph nodes not enlarged", "Mediastinum and Lymph Nodes"), ("Thyroid unremarkable", "Others")])
def test_common_normal_lines_are_not_findings(line, title):
    """醫師現在要自己寫正常的部位：這些寫法不可當成異常（送 LLM、列進 Impression）。"""
    assert positives(line) == []
    text = report(line)
    assert section(text, title) == [f"{line}."] and text.endswith("Impression:")


@pytest.mark.parametrize("line", ["Bones not intact", "Lymph nodes enlarged", "Thyroid nodule", "Sternal wires intact"])
def test_similar_lines_stay_findings(line):
    assert len(positives(line)) == 1
