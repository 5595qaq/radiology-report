"""不按標準格式寫的輸入（app/loose.py）。輸入皆為虛構。

最重要的是不可以發生：「沒有」變成「有」、「有」變成「沒有」、寫了的內容無聲消失、放錯部位。
看不出來的（No A, B）可以提問並照原文印。
"""

import random
import re

import pytest

from app.loose import UNCONFIRMED, interpret
from app.sentences import assemble, plan_sentences

# ---------- 同一份內容的各種寫法 ----------

B = ["Stable GGO 4 mm in LUL", "Bilateral bronchiectasis", "No cardiomegaly", "S/P vertebroplasty of T12"]
SPACED = " ".join(B)
MESSY = {
"user": f"non-contrast\nComparison: 2023/12/18 {SPACED}\nf/u 3m",
"one line": f"non-contrast Comparison: 2023/12/18 {SPACED} f/u 3m",
"one line lower": f"non-contrast comparison: 2023/12/18 {SPACED} f/u 3m".lower(),
"commas": f"non-contrast, comparison 2023/12/18, {', '.join(B)}, f/u 3m",
"commas lower": f"non-contrast, cmp 2023/12/18, {', '.join(B)}, f/u 3m".lower(),
"periods": f"Non-contrast CT chest. Comparison: 2023/12/18. {'. '.join(B)}. F/U 3m.",
"semicolon": f"non-contrast; CMP: 2023/12/18; {'; '.join(B)}; rec: f/u 3m",
"cmp last": f"non-contrast\n{SPACED} CMP: 2023/12/18 f/u 3m",
"no space colon": f"non-contrast\nComparison:2023/12/18{B[0]}\n{B[1]}\n{B[2]}\n{B[3]}\nf/u 3m",
"fullwidth": f"non-contrast\nComparison：2023/12/18，{'，'.join(B)}，f/u 3m",
"date dash": f"NON CONTRAST CT\ncomparison: 2023-12-18\n"+"\n".join(B)+"\nfollow up 3 months",
"date dots": f"without contrast\ncompared with 2023.12.18\n"+"\n".join(B)+"\nfollow-up in 3 months",
"date compact": f"C(-)\nprior CT 20231218\n"+"\n".join(B)+"\nF/U 3M",
"date zh": f"無顯影劑\nComparison: 2023年12月18日\n"+"\n".join(B)+"\nf/u 3 months",
"bullets": "- non-contrast\n- Comparison: 2023/12/18\n"+"\n".join("- "+b for b in B)+"\n- f/u 3m",
"numbered": "1. non-contrast\n2. Comparison: 2023/12/18\n"+"\n".join(f"{i}. {b}" for i,b in enumerate(B,3))+"\n7. f/u 3m",
"headings": f"Technique: non-contrast\nComparison: CT chest dated 2023/12/18\nFindings:\n"+"\n".join(B)+"\nRecommendation: f/u 3m",
"keys inline": "non-contrast CMP: 2023/12/18 LUL: GGO 4 mm, stable other: S/P vertebroplasty of T12 rec: f/u 3m\nBilateral bronchiectasis, No cardiomegaly",
"tabs crlf": f"non-contrast\r\n\r\n\tComparison: 2023/12/18\t{B[0]}\r\n  {B[1]}  \r\n{B[2]}\r\n{B[3]}\r\nf/u 3m",
"command one line": f"write a report of non-contrast CT of chest, comparison 2023/12/18, {', '.join(B)}, f/u 3m",
"and list": f"non-contrast CT, compared to 2023/12/18: {B[0]} and {B[1].lower()}, {B[2].lower()}, {B[3]}, f/u 3m",
}


@pytest.mark.parametrize("name", MESSY)
def test_same_content_written_differently(name):
    interp = interpret(MESSY[name])
    parsed = interp.parsed
    assert parsed.errors == () and interp.contrast == "without"
    assert (parsed.cmp_date, parsed.rec_months) == ("2023/12/18", "3")
    assert [(f.lobes, [i.lower() for i in f.items]) for f in parsed.findings] == [(("LUL",), ["ggo 4 mm", "stable"])]
    assert len(parsed.other) == 2 and "bronchiectasis" in " ".join(parsed.other).lower() and "t12" in " ".join(parsed.other).lower()
    assert [n.text.lower() for n in interp.negatives] == ["no cardiomegaly."]


# ---------- 其他寫法 ----------

def places(text):
    """（肺葉或段落, 內容）與否定句"""
    interp = interpret(text)
    assert interp.parsed.errors == ()
    found = [("/".join(f.lobes), " ".join(f.items)) for f in interp.parsed.findings]
    found += [(p.section, o) for p, o in zip(interp.parsed.places, interp.parsed.other)]
    return found, [n.text for n in interp.negatives]


@pytest.mark.parametrize("text, where, negatives", [
    ("tiny nodule 3mm rml, bil. pleural effusion, heart size normal", ["RML", "pleura"], ["Heart size normal."]),
    ("Atelectasis RLL. Small amount of right pleural effusion. No PTX", ["RLL", "pleura"], ["No PTX."]),
    ("RUL 8 mm GGO LLL 5 mm nodule liver cysts", ["RUL", "LLL", "upper_abdomen"], []),
    ("No LAP, no effusion, multiple GGNs in both lungs (up to 6 mm)", ["lungs"], ["No LAP.", "No effusion."]),
    ("lung: RUL nodule 1.2 x 0.8 cm; heart: mild cardiomegaly; bone: old fracture of left 6th rib",
     ["RUL", "heart_great_vessels", "chest_wall_bones"], []),
    ("Findings - RUL mass 3 cm with pleural retraction, enlarged LNs in mediastinum and right hilum", ["RUL", "lymph_nodes"], []),
    ("no pleural effusion but small pericardial effusion", ["heart_great_vessels"], ["No pleural effusion."]),
    ("Nodule at right upper lobe 5 mm left adrenal nodule 12 mm", ["RUL", "upper_abdomen"], []),
    ("no nodule in RUL, 5 mm nodule in LLL", ["LLL"], ["No nodule in RUL."]),
    ("no cardiomegaly or pericardial effusion, no mediastinal or hilar lymphadenopathy, T8 compression fracture",
     ["chest_wall_bones"], ["No cardiomegaly or pericardial effusion.", "No mediastinal or hilar lymphadenopathy."]),
    ("No focal consolidation, mass or effusion. Degenerative change of spine", ["chest_wall_bones"], ["No focal consolidation, mass or effusion."]),
    ("RML nodule 3mm, heart size normal, no rib fracture", ["RML"], ["Heart size normal.", "No rib fracture."]),
    ("Heart size normal No rib fracture. Trachea patent, RUL nodule 5 mm", ["RUL"], ["Heart size normal.", "No rib fracture.", "Trachea patent."]),
    ("bone: metastasis", ["chest_wall_bones"], []),
    ("RUL nodule 5 mm。No pleural effusion", ["RUL"], ["No pleural effusion."]),
    ("nodule right upper lobe left rib fracture", ["RUL", "chest_wall_bones"], []),
    ("Hepatic cyst 12 mm Compression fracture of L1", ["upper_abdomen", "chest_wall_bones"], []),
])
def test_other_ways_of_writing(text, where, negatives):
    found, no = places(text)
    assert sorted(w for w, _ in found) == sorted(where) and no == negatives


def test_no_change_is_not_a_negative_finding():
    found, no = places("CMP 2023-12-18, no significant interval change of LUL GGO 4 mm")
    assert [w for w, _ in found] == ["LUL"] and no == []


@pytest.mark.parametrize("written", ["Dec 18, 2023", "18 Dec 2023", "18-Dec-2023", "2023 Dec 18", "December 18th, 2023", "2023.12.18", "20231218"])
def test_date_formats(written):
    parsed = interpret(f"Comparison: {written} Stable GGO 4 mm in LUL").parsed
    assert parsed.cmp_date == "2023/12/18" and parsed.findings[0].items == ("GGO 4 mm", "stable")


@pytest.mark.parametrize("written", ["2023/12", "18/12/2023", "last year", "2023/13/45"])
def test_unreadable_date_is_asked_and_findings_are_kept(written):
    interp = interpret(f"Comparison: {written}\nRUL nodule 5 mm")
    question = next(q for q in interp.questions if q.id == "cmp_date")
    assert question.error and interp.parsed.cmp_date is None and [f.lobes for f in interp.parsed.findings] == [("RUL",)]
    assert interpret(f"Comparison: {written}\nRUL nodule 5 mm", {"cmp_date": "2023/12/18"}).parsed.cmp_date == "2023/12/18"


def test_date_without_a_purpose_is_not_printed_silently():
    interp = interpret("CT chest without contrast 2024/5/6, prior CT 2023/12/18: LUL GGO 4 mm stable")
    assert interp.parsed.cmp_date == "2023/12/18" and interp.parsed.other == ()
    assert any("日期看不出用途" in n for n in interp.notes) and not any("2024" in n for n in interp.notes)


@pytest.mark.parametrize("text", ["No rib fracture Thyroid nodule", "No pneumothorax and left rib fracture",
                                  "No pleural effusion, compression fracture", "No rib fracture Thyroid nodule and hepatic cyst"])
def test_unclear_negative_is_asked(text):
    interp = interpret(text)
    assert [q.id for q in interp.questions] == ["negative:1"] and interp.parsed.other == ()
    clear, unconfirmed = [n.text for n in interp.negatives]       # 沒回答時：確定沒有的照印，其餘標出待確認，不掉字
    assert clear.startswith("No ") and unconfirmed.startswith(f"[{UNCONFIRMED}: ")
    words = f"{clear} {unconfirmed}".replace(f"[{UNCONFIRMED}: ", "").lower()
    assert set(re.findall(r"\w+", text.lower())) - {"and"} <= set(re.findall(r"\w+", words))
    answered = interpret(text, {"negative:1": "first"})
    assert answered.parsed.other and len(answered.negatives) == 1


def test_surgery_after_a_lesion_on_one_line_is_still_asked():
    for sep in (" ", ", "):
        assert "resected:1" in [q.id for q in interpret(f"RUL nodule 5 mm{sep}S/P RUL lobectomy").questions]
    assert interpret("Thyroid nodule S/P RUL lobectomy").questions == ()


# ---------- 隨機組合 ----------

# 文字, 有（L 肺葉、O 其他）或沒有（N）, 位置, 一定要留下的字
FINDINGS = [("RUL nodule 5 mm", "L", ("RUL",),"nodule 5"),
    ("GGO 8mm in RLL", "L", ("RLL",),"ggo 8"),
    ("LLL consolidation", "L", ("LLL",),"consolidation"),
    ("Emphysema in both lungs", "O", ("lungs", "Both Lungs"),"emphysema"),
    ("Left lung fibrosis", "O", ("lungs", "Left Lung"),"fibrosis"),
    ("Coronary artery calcification", "O", ("heart_great_vessels",None),"calcification"),
    ("Right pleural effusion", "O", ("pleura",None),"effusion"),
    ("Left rib fracture", "O", ("chest_wall_bones",None),"fracture"),
    ("Hepatic cyst 12 mm", "O", ("upper_abdomen",None),"cyst 12"),
    ("Enlarged mediastinal LNs", "O", ("lymph_nodes",None),"enlarged"),
    ("Compression fracture of L1", "O", ("chest_wall_bones",None),"compression"),
    ("Thyroid nodule", "O", (None,None),"thyroid"),
    ("S/P RUL lobectomy", "O", ("lungs",None),"lobectomy"),
    ("No pleural effusion", "N", "pleura", "pleural effusion"),
    ("No cardiomegaly", "N", "heart_great_vessels", "cardiomegaly"),
    ("No pneumothorax", "N", "pleura", "pneumothorax"),
    ("No mediastinal mass", "N", "lymph_nodes", "mediastinal mass"),
    ("No enlarged lymph nodes", "N", "lymph_nodes", "enlarged"),
    ("No rib fracture", "N", "chest_wall_bones", "rib fracture"),
    ("Heart size normal", "N", "heart_great_vessels", "heart size normal"), ("Trachea patent", "N", "airways", "trachea patent")]
SEPARATORS = ["\n", ". ", ", ", "; ", " ", "，", " and ", "\n- ", "。"]
NON_CONTRAST = ["", "non-contrast ", "Non-contrast CT chest: ", "non-contrast\n", "non-contrast, "]
COMPARISONS = ["", "Comparison: 2024/01/05 ", "cmp 2024.1.5, ", "compared with 2024-01-05 "]
FOLLOW_UPS = ["", " f/u 6m", " follow up in 6 months"]


def problems(items, separators, prefix, comparison, follow_up, lower):
    text = items[0][0] + "".join(s + i[0] for s, i in zip(separators, items[1:]))
    text = comparison + prefix + text + follow_up
    interp = interpret(text.lower() if lower else text)
    parsed = interp.parsed
    if parsed.errors:
        return text, ["error"]
    found = [(f.lobes, i.lower()) for f in parsed.findings for i in f.items]
    found += [((p.section, p.title), i.lower()) for p in parsed.places if p for i in p.items]
    negatives = [(n.sections, n.text.lower()) for n in interp.negatives]
    asked = {q.id.split(":")[0] for q in interp.questions}
    written = [i[0].lower() for i in items]
    out = []
    for finding, kind, where, word in items:
        finding = finding.lower()
        # No A, B 看不出 B 有沒有：要提問，而且印在待確認標記裡，不可混在「No …」的句子
        if "negative" in asked and any(finding in t and t.startswith(f"[{UNCONFIRMED}: ".lower()) for _, t in negatives):
            continue
        # No A and B：英文就是都沒有，照原文印在同一句
        if " and " in separators and any(finding in t and " and " in t for _, t in negatives):
            continue
        places_ = [w for w, t in found if word in t and f"no {word}" not in t]
        if kind == "N":
            if not any(where in s and word in t for s, t in negatives):
                out.append(f"沒有印出：{finding}")
            if any(f"no {word}" in t or t.startswith("no ") for _, t in found):
                out.append(f"「沒有」變成「有」：{finding}")
        elif any(finding in t for _, t in negatives) and f"no {finding}" not in written:
            out.append(f"「有」變成「沒有」：{finding}")
        elif where not in places_ and not ("resected" in asked and ("lungs", None) in places_):
            out.append(f"不見或放錯：{finding} {places_}")
    if prefix and interp.contrast != "without" or comparison and parsed.cmp_date != "2024/01/05" or follow_up and parsed.rec_months != "6":
        out.append("顯影劑、Comparison 或追蹤")
    return text, out


@pytest.mark.parametrize("seed", range(4))
def test_random_combinations(seed):
    rng = random.Random(seed)
    failures = []
    for _ in range(300):
        items = rng.sample(FINDINGS, rng.randint(1, 5))
        one = rng.choice(SEPARATORS) if rng.random() < 0.5 else None
        separators = [one or rng.choice(SEPARATORS) for _ in items[1:]]
        text, bad = problems(items, separators, rng.choice(NON_CONTRAST), rng.choice(COMPARISONS), rng.choice(FOLLOW_UPS), rng.random() < 0.4)
        if bad:
            failures.append((text, bad))
    assert failures == []


def test_messy_line_reaches_the_draft():
    """使用者回報的輸入：Comparison 後面同一行接了四個發現。"""
    draft = assemble(plan_sentences(interpret(MESSY["user"]).parsed), None)
    text = " ".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert all(word in text for word in ("GGO", "ronchiectasis", "T12"))
