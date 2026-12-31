"""寬鬆輸入與補充問題（app/loose.py，docs/decisions.md 2026/12/29）。輸入皆為虛構或使用者提供的去識別化範例。"""

import pytest
from fastapi.testclient import TestClient

from app.compose import ComposeRequest, compose, questions
from app.loose import interpret
from app.main import app
from app.sentences import assemble, extract, plan_sentences, _verify
from app.report_checks import check_report

client = TestClient(app)
EXAMPLE_1 = ("write a 30yrs experience radiologist report of non-contrast CT of chest( 80 words)\n"
             "Stable calcified nodules in LUL.\nNo mediastinum mass\nNo Cardiomegaly\n"
             "S/P vertebroplasty of  wedge deformity of T12,11")
EXAMPLE_2 = ("write a 30yrs experience radiologist report of non-contrast CT of chest( 80 words)\n"
             "Bilateral bronchiectasis and Rt lung nodules post Rt VATS RUL/RML wedge resection\nRt stitch  noted.\n"
             "RML brochiectasis with recticular patchy\nmicronodules in  RUL, RML,\n"
             "subcentimeter LNs in meduastinum likely reactive.")


def draft(text, answers=None, fields=None):
    """不經 LLM 的完整流程：異常放（展開縮寫的）原文。"""
    answers = answers or {}
    plan = plan_sentences(interpret(text, answers).parsed)
    d = assemble(plan, None)
    return compose(ComposeRequest(
        keywords=text, answers=answers, fields=fields or {}, recommendation=d.recommendation,
        paragraphs=[{"kind": p.kind, "title": p.title, "source": p.source, "section": p.section,
                     "text": " ".join(s.text for s in p.sentences)} for p in d.paragraphs],
        impression=[i.text for i in d.impression]))


def section(text, title):
    body = text.split(f"\r\n{title}:\r\n", 1)[1]
    return body.split("\r\n\r\n", 1)[0].split("\r\n")


def ids(interp, fields=None):
    return [q["id"] for q in questions(interp, fields or {})]


# ---------- 兩份實際輸入 ----------

def test_example_1():
    interp = interpret(EXAMPLE_1)
    assert interp.contrast == "without" and ids(interp) == ["cmp_date"]
    result = draft(EXAMPLE_1, {"cmp_date": "2023/12/18"})
    assert result.errors == ()
    text = result.text
    assert "without contrast." in text and "CT chest dated 2023/12/18" in text
    assert "30yrs" not in text and "80 words" not in text and "radiologist" not in text
    assert section(text, "Lungs")[0] == "Left Upper Lobe:"
    assert section(text, "Chest Wall and Bones") == ["Status post vertebroplasty of wedge deformity of T12, T11."]
    assert section(text, "Mediastinum and Lymph Nodes") == ["No mediastinal mass."]     # 醫師寫的照印
    assert section(text, "Heart and Great Vessels") == ["No Cardiomegaly."]
    for title in ("Airways", "Pleura", "Upper Abdomen", "Others"):                     # 沒提到的不印
        assert f"{title}:" not in text


def test_example_2_unanswered_keeps_original_and_flags():
    interp = interpret(EXAMPLE_2)
    assert ids(interp) == ["resected:2.2", "join:4"]            # 回答「目前仍有」才問哪一葉
    result = draft(EXAMPLE_2)
    assert result.errors == ()
    lungs = section(result.text, "Lungs")
    assert "Rt lung nodules post Rt VATS RUL/RML wedge resection." in lungs       # 看不出是否切除：照原文
    assert lungs[0] == "Right stitch noted." or lungs[0].startswith("Right stitch")
    assert "Bilateral bronchiectasis." in lungs and "Both Lungs:" in lungs
    assert section(result.text, "Mediastinum and Lymph Nodes") == \
        ["Subcentimeter lymph nodes in mediastinum likely reactive."]
    assert any("是否已切除" in w for w in result.warnings) and any("同一個發現" in w for w in result.warnings)
    assert any("meduastinum → mediastinum" in w for w in result.warnings)


def test_example_2_answers():
    resected = draft(EXAMPLE_2, {"resected:2.2": "resected"}).text
    assert "lung nodules" not in resected and "Bilateral bronchiectasis" in resected   # 只拿掉切除的結節
    assert "tatus post right VATS right upper lobe/right middle lobe wedge resection" in resected
    assert "lobe:2.2-0" not in ids(interpret(EXAMPLE_2, {"resected:2.2": "resected"}))
    present = draft(EXAMPLE_2, {"resected:2.2": "present", "lobe:2.2-0": "RLL", "join:4": "same"}).text
    assert "Right Lower Lobe:\r\nRight lung nodules" in present.replace("right lung", "Right lung")
    assert "reticular patchy micronodules in right upper lobe, right middle lobe" in present


def test_skip_is_accepted_and_not_asked_again():
    answers = {"resected:2.2": "skip", "join:4": "skip"}
    interp = interpret(EXAMPLE_2, answers)
    assert all(q["value"] == "skip" for q in questions(interp, {}))
    assert draft(EXAMPLE_2, answers).errors == ()
    assert any("是否已切除" in n for n in interp.notes)      # 略過仍然提醒


# ---------- 病灶只寫一側、手術寫了肺葉 ----------

def lobe_question(line, answer="present"):
    interp = interpret(line, {"resected:1": answer} if answer else {})
    return next((q for q in interp.questions if q.id.startswith("lobe:")), None)


NODULES = "Rt lung nodules post Rt VATS RUL/RML wedge resection"


@pytest.mark.parametrize("answer", [None, "skip", "resected"])
def test_lobe_is_only_asked_when_the_lesion_is_still_there(answer):
    assert lobe_question(NODULES, answer) is None


def test_lobe_question_offers_the_surgery_site_without_choosing_it():
    q = lobe_question(NODULES)
    assert q.quick == ("RUL,RML", "和手術部位相同（RUL、RML）")
    assert "RUL/RML" in q.text and q.value is None                                # 只提供選項，不自動帶入
    assert [v for v, _ in q.choices] == ["RUL", "RML", "RLL"]
    parsed = interpret(NODULES, {"resected:1": "present", q.id: q.quick[0]}).parsed
    assert [f.lobes for f in parsed.findings] == [("RUL", "RML")]


@pytest.mark.parametrize("line", [
    "Rt lung nodules s/p RUL lobectomy",                  # 整葉切除：病灶不會還在那一葉
    "Rt lung nodules s/p LUL wedge resection",            # 手術在另一側
    "Rt lung nodules s/p Rt VATS",                        # 手術沒寫肺葉
    "Rt lung nodules s/p RUL wedge resection, no recurrence in RLL",    # 後面的肺葉不是手術部位
    "Rt lung nodules s/p RUL wedge resection, largest in RLL",
    "Rt lung nodules after RUL wedge resection for RLL cancer",
    "Rt lung nodules s/p VATS resection of right upper lobe",           # 沒寫 wedge：可能整葉切除
    "Rt lung nodules s/p VATS with RUL resection",
    "Rt lung nodules s/p RUL wedge resection and RML wedge",
    "Rt lung nodules s/p RUL wedge resection and RML wedge resection",  # 同一行有兩個手術，只看得到一個
    "Rt lung nodules s/p RUL/RML wedge resection and RLL segmentectomy",
])
def test_no_surgery_site_choice_when_it_cannot_apply(line):
    q = lobe_question(line)
    assert q.quick is None and "手術" not in q.text


@pytest.mark.parametrize("surgery, lobes", [
    ("s/p RUL wedge resection", "RUL"), ("post Rt VATS wedge resection of right middle lobe in 2023", "RML"),
    ("status post RLL segmentectomy", "RLL"), ("s/p Rt VATS RUL/RML wedge resections", "RUL,RML")])
def test_clear_sublobar_surgery_is_offered(surgery, lobes):
    assert lobe_question(f"Rt lung nodules {surgery}").quick[0] == lobes


def test_lobe_question_without_surgery_is_unchanged():
    q = next(q for q in interpret("Rt lung nodules").questions if q.id.startswith("lobe:"))
    assert q.quick is None and q.text == "這個肺部發現只寫了右側，在哪一葉？（選填）"


# ---------- 只寫 wedge、沒寫 resection ----------

@pytest.mark.parametrize("surgery, offered", [
    ("s/p RUL wedge", "RUL"), ("post Rt VATS RUL/RML wedge", "RUL,RML"), ("status post wedge of RUL", "RUL"),
    ("s/p RUL wedge in 2023", "RUL"), ("s/p RUL wedge biopsy", None), ("s/p wedge", None),
    ("s/p RUL wedge (2023)", "RUL"), ("s/p RUL wedge last year", None), ("s/p RUL wedge - benign", None)])
def test_wedge_alone_is_surgery(surgery, offered):
    line = f"Rt lung nodules {surgery}"
    interp = interpret(line)
    assert [q.id for q in interp.questions] == ["resected:1"]
    assert interp.parsed.findings == ()                                # 手術部位不當成病灶的位置
    q = lobe_question(line)
    assert (q.quick[0] if q.quick else None) == offered


def test_two_operations_with_wedge_alone():
    line = "Rt lung nodules s/p RUL wedge and RML resection"
    assert [q.id for q in interpret(line).questions] == ["resected:1"]
    assert all("RUL" not in f.lobes for f in interpret(line).parsed.findings)
    assert lobe_question(line).quick is None


@pytest.mark.parametrize("line", [
    "S/P vertebroplasty of wedge deformity of T12", "S/P vertebroplasty for T12 wedge", "S/P vertebroplasty for wedge of T12",
    "Old T8 wedge compression fracture", "S/P vertebroplasty for T12 wedging",
    "S/P vertebroplasty for T11-12 wedge", "S/P vertebroplasty for T12 vertebral wedge", "S/P vertebroplasty for T12 anterior wedge"])
def test_vertebral_wedge_is_not_lung_surgery(line):
    interp = interpret(line)
    assert interp.questions == () and [p.section for p in interp.parsed.places] == ["chest_wall_bones"]


@pytest.mark.parametrize("line", ["RUL wedge-shaped opacity", "RUL wedge shaped consolidation post pneumonia", "RUL wedge infarct",
                                  "RUL mass post radiotherapy, wedge in shape"])
def test_wedge_shape_is_a_finding(line):
    interp = interpret(line)
    assert interp.questions == () and [f.lobes for f in interp.parsed.findings] == [("RUL",)]


@pytest.mark.parametrize("line", [
    "RUL W", "Rt VATS RUL W", "S/P Rt VATS RUL W", "S/P RUL W and RLL nodule 8 mm", "S/P RUL W Left rib fracture", "S/P RUL W S/P CABG",
    "RUL nodule 5mm, Rt VATS RUL W", "Bilateral bronchiectasis and Rt lung nodules s/p RUL W", "No cardiomegaly S/P RUL W"])
def test_wedge_alone_is_handled_like_wedge_resection(line):
    def outcome(word):
        i = interpret(line.replace("W", word))
        found = [(f.lobes, f.items) for f in i.parsed.findings], [(t, p and p.section) for t, p in zip(i.parsed.other, i.parsed.places)]
        return str((found, [q.id for q in i.questions])).replace(" resection", "")
    assert outcome("wedge") == outcome("wedge resection")


@pytest.mark.parametrize("line", ["S/P liver wedge", "S/P left renal wedge in 2022"])
def test_wedge_of_another_organ_is_not_lung_surgery(line):
    assert [p.section for p in interpret(line).parsed.places] == ["upper_abdomen"]


@pytest.mark.parametrize("joiner", [", ", " and ", "; "])
def test_finding_after_wedge_alone_is_kept(joiner):
    """手術後面的發現不能併進手術那一項：否則肋膜會照印正常句，結節會失去肺葉與大小。"""
    effusion = interpret(f"S/P RUL wedge{joiner}left pleural effusion").parsed
    assert sorted(p.section for p in effusion.places) == ["lungs", "pleura"]
    nodule = interpret(f"S/P RUL wedge{joiner}RLL nodule 8 mm").parsed
    assert [(f.lobes, f.sizes[0].value) for f in nodule.findings] == [(("RLL",), "8")]


# ---------- 位置 ----------

@pytest.mark.parametrize("line, title, expected", [
    ("RUL nodule 5mm", "Lungs", "Right Upper Lobe:"),
    ("Emphysema in both lungs", "Lungs", "Both Lungs:"),
    ("Coronary artery calcification", "Heart and Great Vessels", "Coronary artery calcification."),
    ("Left pleural effusion", "Pleura", "Left pleural effusion."),
    ("Rib fracture", "Chest Wall and Bones", "Rib fracture."),
    ("Hepatic cyst 12 mm", "Upper Abdomen", "Hepatic cyst 12 mm."),
    ("Enlarged subcarinal LN", "Mediastinum and Lymph Nodes", "Enlarged subcarinal lymph node."),
    ("Thyroid nodule 8 mm", "Others", "Thyroid nodule 8 mm"),
])
def test_placement(line, title, expected):
    text = draft("non-contrast\n" + line).text
    assert section(text, title)[0] == expected
    assert [i for i in check_report(text) if "正常句" in i.message] == []


def test_unknown_line_goes_to_others_with_reminder():
    result = draft("non-contrast\nhello world")
    assert section(result.text, "Others") == ["hello world"]
    assert any("第 2 行看不出是哪個部位" in w for w in result.warnings)
    assert not any("hello" in w for w in result.warnings)      # 提醒不回填輸入內容


@pytest.mark.parametrize("line, count", [
    ("nodules and bronchiectasis in RUL", 1), ("nodules in RUL, RML", 1), ("Emphysema and RUL nodule", 2),
    ("RUL GGO, LLL nodule", 2), ("coronary calcification, right pleural effusion", 2),
    ("RUL mass, mediastinal invasion", 1), ("RUL nodule 5mm. LLL bronchiectasis", 2),
])
def test_one_line_with_several_findings(line, count):
    parsed = interpret(line).parsed
    assert len(parsed.findings) + len(parsed.other) == count


RUN_ON = "Stable GGO 4 mm in LUL Bilateral bronchiectasis No cardiomegaly S/P vertebroplasty of T12"


def test_findings_run_together_on_one_line_are_split():
    """使用者實際貼上的輸入：四個發現連在同一行，沒有標點。"""
    interp = interpret(f"non-contrast\n\n{RUN_ON}\nf/u 3m")
    parsed = interp.parsed
    assert [f.lobes for f in parsed.findings] == [("LUL",)] and parsed.findings[0].items == ("GGO 4 mm", "stable")
    assert [(p.section, p.title) for p in parsed.places] == [("lungs", "Both Lungs"), ("chest_wall_bones", None)]
    assert [n.text for n in interp.negatives] == ["No cardiomegaly."] and parsed.rec_months == "3"
    assert any("第 3 行寫了 4 個發現" in n for n in interp.notes)
    assert not any("連在一起" in n for n in interp.notes)


@pytest.mark.parametrize("line", [
    "RUL nodule S/P wedge resection", "Nodules post Rt VATS wedge resection", "Bronchiectasis in the Right lung",
    "GGO in RUL Stable", "Nodule in RUL with Mild emphysema", "Bilateral Multiple nodules",
])
def test_capital_letters_do_not_split_one_finding(line):
    parsed = interpret(line).parsed
    assert len(parsed.findings) + len(parsed.other) == 1


def test_mixed_line_reminder_says_what_and_how():
    notes = interpret("RUL nodule with rib fracture").notes
    assert any("肺、骨頭與胸壁" in n and "RUL" in n and "各寫一行" in n for n in notes)


# ---------- 否定句 ----------

def test_negative_alone_is_printed():
    text = draft("non-contrast\nNo pneumothorax").text
    assert section(text, "Pleura") == ["No pneumothorax."]


def test_negative_is_printed_when_section_is_abnormal():
    text = draft("non-contrast\nsubcentimeter LNs in mediastinum\nNo mediastinum mass").text
    assert section(text, "Mediastinum and Lymph Nodes") == \
        ["Subcentimeter lymph nodes in mediastinum.", "No mediastinal mass."]


@pytest.mark.parametrize("line", ["No nodule but RUL mass 3 cm", "No pleural effusion, RUL mass 3 cm"])
def test_negative_does_not_swallow_a_finding(line):
    parsed = interpret(line).parsed
    assert [f.lobes for f in parsed.findings] == [("RUL",)]


def test_only_negatives_counts_as_no_abnormality():
    interp = interpret("non-contrast\nNo cardiomegaly\nLungs are clear")
    assert ids(interp) == ["purpose"]
    assert ids(interp, {"purpose": "symptom"}) == ["purpose", "symptom"]
    text = draft("non-contrast\nNo cardiomegaly", fields={"purpose": "general"}).text
    assert text.endswith("Impression:\r\nNo acute abnormality in the chest.")


# ---------- 顯影劑 ----------

@pytest.mark.parametrize("line, value", [
    ("non-contrast", "without"), ("Noncontrast chest CT", "without"), ("CT of the chest without IV contrast", "without"),
    ("with contrast", "with"), ("contrast-enhanced CT chest", "with"), ("無顯影劑", "without"), ("有顯影劑", "with"),
    ("CT with and without contrast", None), ("RUL nodule with contrast enhancement", None),
])
def test_contrast_from_text(line, value):
    interp = interpret(f"{line}\nLLL nodule")
    assert interp.contrast == value
    assert ("contrast" in ids(interp)) == (value is None)


def test_contrast_is_required_and_text_wins():
    assert draft("RUL nodule").text is None
    assert questions(interpret("RUL nodule"), {})[0]["required"]
    assert "with IV contrast" in draft("with contrast\nRUL nodule", fields={"contrast": "without"}).text


# ---------- 提問條件 ----------

@pytest.mark.parametrize("line, asked", [
    ("Rt lung nodules post Rt VATS", True), ("RUL nodule s/p wedge resection", True),
    ("LUL nodule s/p RUL lobectomy", False), ("Recurrent RUL nodule s/p wedge resection", False),
    ("Bilateral bronchiectasis post Rt VATS", False), ("S/P RUL lobectomy", False),
    ("S/P resection of RUL nodule", False), ("RUL nodule after chemotherapy", False),
])
def test_resected_question(line, asked):
    assert any(q.id.startswith("resected") for q in interpret(line).questions) == asked


@pytest.mark.parametrize("text, asked", [
    ("Stable nodule in LUL", True), ("New GGO in RUL", True), ("Stable nodule in LUL\nCMP: 2023/12/18", False),
    ("Stable nodule in LUL\ncompared with prior CT 2023/12/18", False), ("RUL nodule 5mm", False),
    ("LUL: GGO 4 mm, stable", True),
])
def test_comparison_date_question(text, asked):
    assert ("cmp_date" in [q.id for q in interpret(text).questions]) == asked


@pytest.mark.parametrize("line", ["Comparison: 2023/12/18", "comparison：2023/12/18", "Comparison: CT chest dated 2023/12/18",
                                  "CMP: 2023/12/18", "Comparison 2023/12/18"])
def test_comparison_can_be_written_directly(line):
    parsed = interpret(f"Stable nodule in LUL\n{line}").parsed
    assert parsed.errors == () and parsed.cmp_date == "2023/12/18" and parsed.other == ()


def test_comparison_without_valid_date_is_asked():
    """不擋住整份草稿，改成提問；詳見 tests/test_loose_messy.py。"""
    interp = interpret("Comparison: 2023/12")
    assert interp.parsed.errors == () and [q.id for q in interp.questions] == ["cmp_date"] and interp.questions[0].error


def test_comparison_question_uses_the_report_heading():
    interp = interpret("Stable nodule in LUL")
    assert interp.questions[0].text.startswith("Comparison：") and "第" not in interp.questions[0].text
    assert any(n.startswith("Comparison：") for n in interp.notes)


def test_invalid_comparison_date_is_reported():
    interp = interpret("Stable nodule in LUL", {"cmp_date": "2023/12"})
    assert interp.parsed.cmp_date is None and interp.questions[0].error


def test_invalid_answers_are_ignored():
    interp = interpret(EXAMPLE_2, {"resected:2.2": "x", "lobe:2.2-0": "LUL", "nope": "y"})
    assert {q.id: q.value for q in interp.questions} == {"resected:2.2": None, "join:4": None}
    present = interpret(EXAMPLE_2, {"resected:2.2": "present", "lobe:2.2-0": "LUL"})
    assert {q.id: q.value for q in present.questions}["lobe:2.2-0"] is None


def test_at_most_three_open_questions():
    text = EXAMPLE_2.split("\n", 1)[1] + "\nStable RLL nodule\nLt lung consolidation"
    interp = interpret(text)
    assert len(interp.questions) >= 4
    assert len(ids(interp)) == 3 and ids(interp)[0] == "contrast"


# ---------- 相容與安全 ----------

def test_old_notation_still_works_and_mixes():
    parsed = interpret("RUL: nodule 5mm\nLLL bronchiectasis\nother: thyroid nodule\nrec: f/u 3m").parsed
    assert parsed.errors == () and [f.lobes for f in parsed.findings] == [("RUL",), ("LLL",)]
    assert parsed.other == ("thyroid nodule",) and parsed.rec_months == "3"


@pytest.mark.parametrize("text", ["RUM: nodule", "格式: C\nRUL nodule 5mm", "RUL:"])
def test_likely_typing_errors_are_still_errors(text):
    assert interpret(text).parsed.errors


def test_phrase_template_applies_to_loose_line():
    text = draft("non-contrast\nCMP: 2023/12/18\nStable GGO 4 mm in LUL").text
    assert "This stability suggests a benign etiology" in text


def test_command_line_with_a_finding_is_not_dropped():
    assert interpret("write a report of non-contrast CT with RUL nodule 5mm").parsed.findings


def test_added_severity_words_are_flagged():
    """qwen3:8b 實測會自己加 prominent、no acute…（2026/12/29）。"""
    keyword = extract("RML bronchiectasis with reticular micronodules", keyword=True).finding
    assert {"reticular", "nodule", "bronchiectasis"} <= keyword
    for sentence in ("Prominent bronchiectasis.", "No acute abnormality.", "Multiple micronodules."):
        assert extract(sentence).finding - keyword


def test_dropped_finding_is_reported():
    plan = plan_sentences(interpret("RML bronchiectasis with micronodules").parsed)
    unit = plan.units[0]
    output = {"findings": [{"id": unit.id, "sentences": [{"text": "Bronchiectasis in the right middle lobe.",
                                                          "sources": [unit.items[0].id]}]}], "impression": []}
    assert _verify(list(plan.units), output, None).uncovered == [unit.id]


def test_unclear_item_is_not_sent_to_llm():
    plan = plan_sentences(interpret("RUL nodule s/p wedge resection").parsed)
    assert plan.prompt is None and plan.units[0].raw


def test_drafts_api_returns_questions():
    data = client.post("/api/drafts", json={"text": EXAMPLE_2}).json()
    assert [q["id"] for q in data["questions"]] == ["resected:2.2", "join:4"]
    assert data["result"]["paragraphs"][0]["section"] == "lungs"
    data = client.post("/api/drafts/questions", json={"text": "", "fields": {"contrast": "with"}}).json()
    assert [(q["id"], q["value"]) for q in data["questions"]] == [("contrast", "with"), ("purpose", None)]


def test_very_long_input_is_fast_and_kept():
    from time import perf_counter
    start = perf_counter()
    interp = interpret("mediastinal, " * 1500)
    assert perf_counter() - start < 1
    assert interp.parsed.places[0].raw and any("太長" in n for n in interp.notes)
    assert client.post("/api/drafts", json={"text": "a" * 20_001}).status_code == 422


def test_compose_rejects_unknown_section():
    result = compose(ComposeRequest(keywords="non-contrast\nRUL nodule", paragraphs=[
        {"kind": "other", "title": None, "section": "nope", "text": "x"}]))
    assert result.text is None and result.errors
