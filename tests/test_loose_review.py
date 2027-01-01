"""寬鬆輸入的 code review 案例（app/loose.py）：不可把異常當成正常、把「沒有」當成「有」、改掉或弄丟醫師寫的內容。"""

import re

import pytest

from app.loose import UNCONFIRMED, interpret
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


# ---------- 肋膜增厚：不可從形容詞後面切斷、換行要接回來、mediastinal pleura 不是淋巴結 ----------

PLEURAL = "Right pleural effusion with multifocal nodular enhancing pleural thickening involving costal and mediastinal"
PLEURAL_REST = "pleura, suspicious for pleural metastases or mesothelioma"


@pytest.mark.parametrize("text", [f"{PLEURAL} {PLEURAL_REST}", f"{PLEURAL}\n{PLEURAL_REST};", f"{PLEURAL}\r\n  {PLEURAL_REST}"])
def test_pleural_thickening_stays_one_finding(text):
    assert positives(text) == [f"pleura: {PLEURAL} {PLEURAL_REST}"]


def test_wrapped_pleura_line_is_noted_and_later_lines_keep_their_numbers():
    interp = interpret(f"{PLEURAL}\n{PLEURAL_REST}\nRt lung nodule")
    assert any("第 1 行和第 2 行" in n for n in interp.notes)
    assert [q.id for q in interp.questions] == ["lobe:3-0"]


def test_wrapped_negative_is_not_left_as_a_finding():
    assert positives("No thickening of costal and mediastinal\npleura") == []


@pytest.mark.parametrize("text", ["Enlarged mediastinal LNs\npleura: effusion", "Mass, mediastinal\npleural effusion",
                                  "Mass, mediastinal\nRt pleural effusion"])
def test_a_new_finding_on_the_next_line_is_not_joined(text):
    assert len(positives(text)) == 2


@pytest.mark.parametrize("line, sections", [
    ("Pleural thickening involving mediastinal pleura", ["pleura"]),
    ("Pleural thickening involving mediastinal and costal pleura", ["pleura"]),
    ("Mediastinal pleural thickening", ["pleura"]),
    ("Enlarged mediastinal LNs", ["lymph_nodes"]),
    ("Mediastinal and pleural metastases", ["lymph_nodes"]),
    ("Pleural effusion, enlarged mediastinal LNs", ["pleura", "lymph_nodes"]),
])
def test_mediastinal_pleura_is_not_a_lymph_node(line, sections):
    assert [p.split(":")[0] for p in positives(line)] == sections


@pytest.mark.parametrize("line", ["RUL nodule Pleural effusion", "rul nodule pleural effusion", "Right pleural effusion Left rib fracture"])
def test_findings_without_punctuation_are_still_split(line):
    assert len(positives(line)) == 2


# ---------- 「No A B」看不出 B 有沒有：不可印成像是「沒有」 ----------

PLAQUES = "no Cardiomegaly atherosclerotic plaues  in coronary artery."


@pytest.mark.parametrize("answers", [{}, {"negative:1": "skip"}])
def test_unanswered_negative_is_marked_in_the_report(answers):
    assert section(report(PLAQUES.replace("no ", "No "), {k.replace(":1", ":3"): v for k, v in answers.items()}), "Heart and Great Vessels") == [
        "No Cardiomegaly.", f"[{UNCONFIRMED}: atherosclerotic plaques in coronary artery]"]


@pytest.mark.parametrize("line, expected", [
    (PLAQUES, "No Cardiomegaly or atherosclerotic plaques in coronary artery."),
    ("No pleural effusion, compression fracture", "No pleural effusion or compression fracture."),
    ("No rib fracture Thyroid nodule and hepatic cyst", "No rib fracture, thyroid nodule or hepatic cyst."),
    ("No pneumothorax and left rib fracture", "No pneumothorax or left rib fracture."),
    ("Pleural effusion and mediastinal LAP (-)", "No pleural effusion or mediastinal LAP."),
])
def test_answer_all_is_written_without_ambiguity(line, expected):
    interp = interpret(line, {"negative:1": "all"})
    assert [n.text for n in interp.negatives] == [expected] and interp.parsed.other == ()


def test_unanswered_trailing_negation_is_marked():
    assert [n.text for n in interpret("Pleural effusion and mediastinal LAP (-)").negatives] == [
        "No mediastinal LAP.", f"[{UNCONFIRMED}: Pleural effusion]"]


def test_unconfirmed_part_goes_to_its_own_section():
    text = report("No pleural effusion, compression fracture")
    assert section(text, "Pleura") == ["No pleural effusion."]
    assert section(text, "Chest Wall and Bones") == [f"[{UNCONFIRMED}: compression fracture]"]


@pytest.mark.parametrize("line", ["No mediastinal mass, Thyroid nodule and Compression fracture of L1",
                                  "No mediastinal mass, Thyroid nodule Compression fracture of L1"])
def test_only_the_first_of_three_is_surely_negative(line):
    clear, marked = [n.text for n in interpret(line).negatives]
    assert clear == "No mediastinal mass." and "Thyroid nodule" in marked and "L1" in marked
    answered = interpret(line, {"negative:1": "first"})
    assert [n.text for n in answered.negatives] == [clear] and len(answered.parsed.other) == 2


# ---------- code review 2027/01/01：待確認標記與肋膜規則的邊界 ----------

def negative_texts(line, answers=None):
    return [n.text for n in interpret(line, answers).negatives]


def test_rib_fracture_is_not_cut_in_the_middle():
    line = "No pleural effusion, pneumothorax or rib fracture"
    assert negative_texts(line) == [line + "."] and positives(line) == []


@pytest.mark.parametrize("line", ["Thickening of the mediastinal pleura", "Enhancing nodules along the right mediastinal pleura"])
def test_mediastinal_pleura_alone_is_pleura(line):
    assert positives(line) == [f"pleura: {line}"] and interpret(line).questions == ()


def test_mediastinal_pleura_after_a_lung_finding_is_separate():
    assert positives("RUL nodule, thickening of mediastinal pleura") == ["RUL: right upper lobe nodule", "pleura: thickening of mediastinal pleura"]


@pytest.mark.parametrize("line, last", [("Pleural effusion and 2 nodules (-)", "No 2 nodules."),
                                        ("Pleural effusion and interval progression of LAP not seen", "No interval progression of LAP.")])
def test_last_finding_of_a_trailing_negation_is_never_dropped(line, last):
    assert negative_texts(line) == [last, f"[{UNCONFIRMED}: Pleural effusion]"]
    assert negative_texts(line, {"negative:1": "last"}) == [last]
    assert positives(line, {"negative:1": "last"}) == ["pleura: Pleural effusion"]


def test_three_findings_can_be_answered_only_the_last_is_present():
    line = "No pleural effusion, pneumothorax and left rib fracture"
    assert [v for v, _ in interpret(line).questions[0].choices] == ["all", "first", "last"]
    assert negative_texts(line, {"negative:1": "last"}) == ["No pleural effusion or pneumothorax."]
    assert positives(line, {"negative:1": "last"}) == ["chest_wall_bones: left rib fracture"]
    assert [v for v, _ in interpret("No pneumothorax and left rib fracture").questions[0].choices] == ["all", "first"]


@pytest.mark.parametrize("line", ["No RUL nodule or RLL consolidation", "No pleural effusion or left rib fracture"])
def test_plain_or_is_printed_as_typed(line):
    assert negative_texts(line) == [line + "."]


def test_or_with_a_size_is_still_marked():
    assert negative_texts("No pleural effusion or RUL mass 3 cm") == ["No pleural effusion.", f"[{UNCONFIRMED}: RUL mass 3 cm]"]


@pytest.mark.parametrize("second", ["Pleura unremarkable", "Pleura thickening", "pleura, normal"])
def test_complete_pleura_line_is_not_joined(second):
    interp = interpret(f"Enlarged LNs, right mediastinal\n{second}")
    assert interp.parsed.other[0] == "Enlarged lymph nodes, right mediastinal"


def test_nodular_at_the_end_of_another_finding_is_still_split():
    assert len(positives("Liver surface nodular Right pleural effusion")) == 2
    assert len(positives("Right pleural effusion with nodular enhancing right pleural thickening")) == 1


@pytest.mark.parametrize("line", ["No pleural effusion, unchanged", "No metastasis in bone, liver"])
def test_comment_or_second_place_is_not_a_finding(line):
    assert negative_texts(line) == [line + "."]


def test_unknown_words_after_a_negative_are_still_marked():
    assert negative_texts("No cardiomegaly, pigtail in place") == ["No cardiomegaly.", f"[{UNCONFIRMED}: pigtail in place]"]


# ---------- pin tail 可能是 pigtail（引流管）：只提醒，不改字 ----------

@pytest.mark.parametrize("word", ["pin tail", "Pin-tail", "pintail", "pin  tails"])
def test_pin_tail_is_reminded_but_not_changed(word):
    line = f"Right pleural effusion with {word}"
    interp = interpret(f"RUL nodule 5 mm\n{line}")
    assert [n for n in interp.notes if "pigtail" in n] == [
        "第 2 行寫了 pin tail，可能是 pigtail（引流管）的筆誤；系統沒有改字，請確認"]
    assert interp.parsed.other == (" ".join(line.split()),) and interp.questions == ()


def test_pin_tail_reminder_reaches_the_report_warnings():
    result = draft("non-contrast\nRt pleural effusion with pin tail")
    assert "pin tail" in result.text and any("pigtail" in w for w in result.warnings)


@pytest.mark.parametrize("line", ["Right pleural effusion with pigtail", "Right pleural effusion with pig-tail catheter",
                                  "Pleural tail sign", "Metallic pin, tail of pancreas normal"])
def test_other_words_are_not_reminded(line):
    assert not any("筆誤" in n for n in interpret(line).notes)


def test_pin_tail_reminder_does_not_claim_the_text_was_printed():
    """答「已手術切除」時病灶不印：提醒不可說已照原文印出。"""
    notes = interpret("RUL nodule with pin tail post VATS", {"resected:1": "resected"}).notes
    assert any("pigtail" in n for n in notes) and not any("pigtail" in n and "印出" in n for n in notes)


# ---------- 「other:」與肺葉後面的「No A, B」也要檢查有或沒有 ----------

@pytest.mark.parametrize("value, first, unclear", [
    ("No cardiomegaly, atherosclerotic plaques", "No cardiomegaly.", "atherosclerotic plaques"),
    ("No pleural effusion, T8 compression fracture", "No pleural effusion.", None),
    ("Pleural effusion and mediastinal LAP (-)", "No mediastinal LAP.", "Pleural effusion"),
])
def test_other_is_checked_like_a_free_line(value, first, unclear):
    keyed, free = interpret(f"other: {value}"), interpret(value)
    assert (keyed.negatives, keyed.questions, keyed.parsed.other) == (free.negatives, free.questions, free.parsed.other)
    texts = [n.text for n in keyed.negatives]
    assert texts == [first] + ([f"[{UNCONFIRMED}: {unclear}]"] if unclear else [])


def test_other_reaches_the_report_marked_and_not_the_impression():
    text = report("other: No cardiomegaly, atherosclerotic plaques")
    assert section(text, "Heart and Great Vessels") == ["No cardiomegaly.", f"[{UNCONFIRMED}: atherosclerotic plaques]"]
    assert "plaques" not in text.split("Impression:")[1]


LOBE_LINE = "RUL: No nodule, consolidation"


def test_lobe_value_is_marked_with_its_lobe():
    interp = interpret(LOBE_LINE)
    assert len(interp.questions) == 1 and interp.questions[0].id.startswith("negative:") and interp.parsed.findings == ()
    assert section(report(LOBE_LINE), "Lungs") == ["No nodule in the right upper lobe.", f"[{UNCONFIRMED}: consolidation in the right upper lobe]"]


def test_lobe_value_answers():
    key = interpret(LOBE_LINE).questions[0].id
    everything = interpret(LOBE_LINE, {key: "all"})
    assert [n.text for n in everything.negatives] == ["No nodule or consolidation in the right upper lobe."] and everything.parsed.findings == ()
    first = interpret(LOBE_LINE, {key: "first"})
    assert [n.text for n in first.negatives] == ["No nodule in the right upper lobe."]
    assert [(f.lobes, f.items) for f in first.parsed.findings] == [(("RUL",), ("consolidation",))]


def test_lobe_value_trailing_negation():
    assert negative_texts("RML/RLL: nodule and consolidation (-)") == [
        "No consolidation in the right middle lobe and right lower lobe.", f"[{UNCONFIRMED}: nodule in the right middle lobe and right lower lobe]"]


def test_part_with_its_own_place_does_not_get_the_lobe():
    line = "RUL: No nodule, left rib fracture"
    assert negative_texts(line) == ["No nodule in the right upper lobe.", f"[{UNCONFIRMED}: left rib fracture]"]
    key = interpret(line).questions[0].id
    assert positives(line, {key: "first"}) == ["chest_wall_bones: left rib fracture"]


def test_other_chunks_of_the_lobe_line_are_kept():
    interp = interpret("RUL: nodule 5 mm; No cavity, consolidation")
    assert [(f.lobes, f.items) for f in interp.parsed.findings] == [(("RUL",), ("nodule 5 mm",))] and len(interp.negatives) == 2


@pytest.mark.parametrize("line", ["RUL: nodule 5 mm, no calcification", "LUL: GGO 4 mm, stable", "RUL: No nodule", "other: No cardiomegaly",
                                  "RUL: No nodule or consolidation", "other: R/O TB, lymphoma"])
def test_clear_keyed_lines_are_unchanged(line):
    interp = interpret(line)
    assert not any(q.id.startswith("negative:") for q in interp.questions) and not any(UNCONFIRMED in n.text for n in interp.negatives)
    assert interp.parsed.findings or interp.parsed.other


def test_wrong_lobe_name_is_still_an_error():
    assert interpret("RUL/RUX: No nodule, consolidation").parsed.errors


@pytest.mark.parametrize("line", ["No liver, bone metastases", "other: No liver, bone metastases", "No hepatic, renal mass"])
def test_list_of_organs_is_not_cut_after_the_organ(line):
    assert not any(n.text in ("No liver.", "No hepatic.") for n in interpret(line).negatives)


# ---------- code review：肺葉後面確定有的發現不可變成待確認 ----------

def rul(line, answer=None):
    """（RUL 的發現, 其他發現, 否定與待確認）"""
    answers = {q.id: answer for q in interpret(line).questions if q.id.startswith("negative:")} if answer else None
    i = interpret(line, answers)
    assert i.parsed.errors == ()
    return [x for f in i.parsed.findings if f.lobes == ("RUL",) for x in f.items], i, [n.text for n in i.negatives]


@pytest.mark.parametrize("line, item, negative", [
    ("RUL: mass 3 cm, LAP (-)", "mass 3 cm", "No LAP."),
    ("RUL: nodule 5 mm, calcification (-)", "nodule 5 mm", None),
    ("RUL: No nodule, GGO 5 mm", "GGO 5 mm", "No nodule in the right upper lobe."),
])
def test_definite_lobe_finding_is_kept(line, item, negative):
    items, _, texts = rul(line)
    assert item in items and not any(UNCONFIRMED in t for t in texts) and (negative is None or texts == [negative])


def test_definite_finding_after_an_unclear_one_is_kept():
    items, interp, texts = rul("RUL: No nodule, consolidation. GGO 5 mm")
    assert items == ["GGO 5 mm"] and texts[1] == f"[{UNCONFIRMED}: consolidation in the right upper lobe]"
    _, interp, texts = rul("RUL: No nodule, consolidation, LLL GGO 5 mm")
    assert [f.lobes for f in interp.parsed.findings] == [("LLL",)] and not any("GGO" in t for t in texts)


def test_unclear_negative_in_a_later_sentence_is_asked():
    items, interp, texts = rul("RUL: GGO 4 mm. No nodule, consolidation")
    assert items == ["GGO 4 mm"] and len(interp.questions) == 1
    assert texts == ["No nodule in the right upper lobe.", f"[{UNCONFIRMED}: consolidation in the right upper lobe]"]


def test_all_absent_does_not_deny_nodules_in_every_lobe():
    assert rul("RUL: No nodule, pleural effusion", "all")[2] == ["No nodule in the right upper lobe.", "No pleural effusion."]
    assert rul("RUL: No nodule, left rib fracture", "all")[2] == ["No nodule in the right upper lobe.", "No left rib fracture."]


def test_endobronchial_lesion_stays_in_its_lobe():
    assert rul("RUL: No nodule, endobronchial lesion")[2][1] == f"[{UNCONFIRMED}: endobronchial lesion in the right upper lobe]"
    assert rul("RUL: No nodule, endobronchial lesion", "first")[0] == ["endobronchial lesion"]


def test_comment_after_an_unclear_finding_is_not_a_finding():
    items, interp, texts = rul("RUL: No nodule, consolidation; suggestive of pneumonia")
    assert items == [] and interp.parsed.other == () and "suggestive of pneumonia" in texts[1]


def test_lobe_negative_does_not_look_like_a_heading():
    from app.report_checks import check_report
    text = report("RUL: No nodule, consolidation\nS/P LUL lobectomy")
    assert not any("段落標題" in i.message for i in check_report(text))
