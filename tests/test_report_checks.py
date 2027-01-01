"""#12 F6／F7／F8 報告檢查：一致性（spec 檢查項 1–9）、拼字與日期格式、字數。只用規則。

驗收（spec F6）：「現有範例中可用來驗證的錯誤」全部能偵測（report_01、08、11、14、19、lung_form/example_with_free_text.txt）。
沒列在 spec 的範例也不可有誤報；其中 report_06、16 經人工檢查確有不一致，列在 EXPECTED（待醫師確認）。
"""

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.anatomy import find_lobes, find_sides
from app.checks import MAX_CHARS
from app.formats import FORMATS, ReportInput, render
from app.main import app
from app.report_checks import check_report

ROOT = Path(__file__).resolve().parent.parent
FREE = ROOT / "data" / "samples" / "free_text"
FORM_SAMPLE = ROOT / "data" / "samples" / "lung_form" / "example_with_free_text.txt"
SENTINEL = "SENTINEL_1234"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")


def f6(issues) -> set[int]:
    return {i.item for i in issues if i.item is not None}


def kinds(issues, kind: str) -> list:
    return [i for i in issues if i.kind == kind]


# ---------- 肺葉與左右側的辨識 ----------

@pytest.mark.parametrize(
    "text, lobes",
    [
        ("nodule in RUL", {"RUL"}),
        ("in the right middle lobe and right lower lobe", {"RML", "RLL"}),
        ("Right,Left  lower Lobe :", {"RLL", "LLL"}),
        ("Right ,Left upper lung:", {"RUL", "LUL"}),
        ("over the left upper.lower  lobe", {"LUL", "LLL"}),
        ("in the right and left upper lobe", {"RUL", "LUL"}),
        ("in the left upper lob", {"LUL"}),
        ("left lingular segment", {"Lingula"}),
        ("RML/RLL", {"RML", "RLL"}),
        ("RML,MLL and LLL", {"RML", "LLL"}),
        ("both lungs", set()),
    ],
)
def test_find_lobes(text, lobes):
    assert find_lobes(text) == lobes


@pytest.mark.parametrize(
    "text, letters, sides",
    [
        ("Rt,Lt  pleura effusion", False, {"right", "left"}),
        ("bilateral lower lung", False, {"bilateral"}),
        ("in both lungs", False, {"bilateral"}),
        ("internal fixation plate, L clavicle", True, {"left"}),
        ("R/O metastasis", True, set()),
        ("internal fixation plate, L clavicle", False, set()),
    ],
)
def test_find_sides(text, letters, sides):
    assert find_sides(text, letters=letters) == sides


# ---------- F6 一致性：範例 ----------

EXPECTED = {
    "report_01": {1, 4},     # Impression 日期 2023/10/18 ≠ Comparison 2023/12/18；16mm、35mm 不在 Findings；
                             # 4：LLL 結節 response（35mm → 16mm），第 17 行正常句仍寫 No new abnormalities or significant interval changes（人 2026/12/22 同意）
    "report_06": {1, 9},     # Findings 寫 MLL（無效縮寫），Impression 寫 right lower lobe
    "report_08": {3, 4},     # 下葉標題下寫 right middle lung；RLL 描述為 clear 又有 consolidation
    "report_11": {1, 2},     # Findings LLL 4 mm，Impression RUL 6.5 mm（RUL 在右側，Findings 都在左側）
    "report_14": {1, 2},     # Findings 左側，Impression right lower lobe；日期 2024/03/07 ≠ 2023/03
    "report_16": {3},        # 上葉標題下寫 LLL 的病灶
    "report_19": {3},        # 標題 Right Upper Lobe，內容寫 LLL
}


@pytest.mark.parametrize("path", sorted(FREE.glob("report_*.txt")), ids=lambda p: p.stem)
def test_free_text_samples(path):
    assert f6(check_report(read(path))) == EXPECTED.get(path.stem, set())


def test_lung_form_sample():
    """Location 漏 RML、勾 N2b 但沒有淋巴結描述、M1c 未細分、lingular GGO 前寫 suspicious meta 後寫 indeterminate。"""
    assert f6(check_report(read(FORM_SAMPLE))) == {4, 5, 6, 7}


@pytest.mark.parametrize(
    "name, words",
    [
        ("report_01", ["日期", "大小"]),
        ("report_11", ["肺葉", "大小"]),
        ("report_14", ["肺葉", "日期", "左右側"]),
    ],
)
def test_item1_and_2_messages(name, words):
    messages = " ".join(i.message for i in check_report(read(FREE / f"{name}.txt")) if i.item in (1, 2))
    for w in words:
        assert w in messages


def test_issue_points_to_line():
    issues = check_report(read(FREE / "report_19.txt"))
    (heading,) = [i for i in issues if i.item == 3]
    lines = read(FREE / "report_19.txt").split("\r\n")
    assert "LLL" in lines[heading.line - 1]


# ---------- F6：個別項目 ----------

def _form_text(**changes) -> str:
    text = read(FORM_SAMPLE)
    for old, new in changes.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def test_location_matching_first_impression_item_is_not_flagged():
    text = _form_text(**{"□Right middle lobe": "■Right middle lobe"})
    assert 5 not in f6(check_report(text))


def test_lymph_node_description_satisfies_n():
    text = _form_text(**{"No pleural effusion is seen.": "Enlarged mediastinal lymph nodes. No pleural effusion is seen."})
    assert 6 not in f6(check_report(text))


def test_m1c_subdivided_is_not_flagged():
    text = _form_text(**{"■M1c: Multiple": "□M1c: Multiple", "□M1c2": "■M1c2",
                         "T4N2bM1c (AJCC": "T4N2bM1c2 (AJCC"})
    assert 7 not in f6(check_report(text))


def test_n2_not_subdivided_is_flagged():
    text = _form_text(**{"■N2b": "□N2b", "□N2: Tumor": "■N2: Tumor", "T4N2bM1c (AJCC": "T4N2M1c (AJCC"})
    issues = check_report(text)
    assert any(i.item == 7 and "N2" in i.message for i in issues)


def test_imp_tnm_mismatch_is_flagged():
    text = _form_text(**{"T4N2bM1c (AJCC": "T3N2bM1c (AJCC"})
    assert 8 in f6(check_report(text))


def test_imp_tnm_match_is_not_flagged():
    assert 8 not in f6(check_report(read(FORM_SAMPLE)))


def test_unparsable_form_is_reported():
    text = _form_text(**{"   Imaging Protocol: ____ ": "   Imaging Protocol"})
    issues = check_report(text)
    assert any(i.kind == "form" for i in issues)
    assert not {5, 6, 7, 8} & f6(issues)


def test_invalid_lobe_abbreviation():
    text = "Findings:\r\nLungs:\r\nNodule in LML.\r\n\r\nImpression:\r\nNodule.\r\n"
    issues = [i for i in check_report(text) if i.item == 9]
    assert [i.line for i in issues] == [3]


def test_lesion_described_differently():
    text = ("Findings:\r\nLungs:\r\nA nodule in the RUL, suspicious for metastasis.\r\n\r\n"
            "Impression:\r\nRUL nodule, likely benign.\r\n")
    assert 4 in f6(check_report(text))


def test_impression_without_findings_date_is_not_flagged():
    """Findings 沒寫比較日期時無從比對（report_05、07 的寫法），不提醒。"""
    text = "Findings:\r\nLungs:\r\nNodule 5mm in LLL.\r\n\r\nImpression:\r\nStable, comparing 2023/07/03.\r\n"
    assert 1 not in f6(check_report(text))


# ---------- 產生的正常報告不可誤報 ----------

@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_generated_normal_report_has_no_issues(fmt):
    values = {"cmp_date": "2023/12/18", "months": "6", "contrast": "without"}
    fields = {k: values.get(k, "colon cancer") for k in FORMATS[fmt].placeholders}
    if FORMATS[fmt].has_paragraphs:
        paragraphs = [{"title": "Right Upper Lobe", "text": "A 5 mm nodule in the RUL."}]
        impression = ["A 5 mm nodule in the RUL."]
    else:   # B、D 沒有異常段落：Impression 寫肺葉會與 Findings 不一致（檢查項 1），這裡只測正常句
        paragraphs, impression = [], ["Unremarkable chest CT."]
    result = render(ReportInput(format=fmt, fields=fields, paragraphs=paragraphs, impression=impression))
    assert result.text, result.errors
    assert check_report(result.text) == []


# ---------- F7 拼字與日期 ----------

def test_misspelling_with_suggestion():
    issues = kinds(check_report(read(FREE / "report_02.txt")), "spelling")
    assert any("plaues" in i.message and "plaques" in i.message for i in issues)


def test_misspelling_is_whole_word():
    """juxtapleural 是正確拼法，不可因為錯字清單的 juxtapleura 被誤報。"""
    text = "Findings:\r\nA juxtapleural nodule.\r\n"
    assert kinds(check_report(text), "spelling") == []


@pytest.mark.parametrize(
    "name, word",
    [("report_02", "年月日"), ("report_03", "年月日"), ("report_14", "只有年月")],
)
def test_date_format(name, word):
    issues = kinds(check_report(read(FREE / f"{name}.txt")), "date")
    assert any(word in i.message for i in issues), [i.message for i in issues]


def test_nonexistent_date():
    issues = kinds(check_report("Findings:\r\nComparing 2023/02/30.\r\n"), "date")
    assert any("不存在" in i.message for i in issues)


def test_correct_dates_are_not_flagged():
    text = "Findings:\r\nComparing 2023/12/18. Nodule 11.7 mm.\r\n"
    assert kinds(check_report(text), "date") == []


def test_future_date_is_flagged():
    """醫師輸入模擬測試：CMP 打成明年（2027/06/18）沒有提醒。"""
    text = "Findings:\r\nComparing 2027/06/18.\r\n\r\nImpression:\r\nStable since 2026/12/22.\r\n"
    issues = kinds(check_report(text, today=date(2026, 12, 22)), "date")
    assert [(i.line, "晚於今天" in i.message) for i in issues] == [(2, True)]


@pytest.mark.parametrize("text", [
    "Findings:\r\nNodule.\r\n\r\nImpression:\r\nNodule.\r\n\r\nRecommendations:\r\nCT on 2027/03/22.\r\n",
    "Findings:\r\nNodule.\r\n\r\nImpression:\r\n1. Nodule.\r\n2. Follow-up CT on 2027/03/22.\r\n",
    "Findings:\r\nNodule.\r\n\r\nImpression:\r\nNodule, f/u 2027/03/22 suggested.\r\n",
])
def test_planned_future_date_is_not_flagged(text):
    """code review：建議的追蹤日期本來就在未來。"""
    assert kinds(check_report(text, today=date(2026, 12, 22)), "date") == []


def test_future_date_uses_real_today_by_default():
    assert kinds(check_report(f"Findings:\r\nComparing {date.today().year + 1}/01/01.\r\n"), "date")


def test_form_imaging_date_is_not_checked_as_free_text():
    assert kinds(check_report(read(FORM_SAMPLE)), "date") == []


# ---------- F8 字數 ----------

def test_length_over_limit():
    assert kinds(check_report("a" * (MAX_CHARS + 1)), "length")
    assert not kinds(check_report("a" * MAX_CHARS), "length")


# ---------- 訊息不含報告內容 ----------

def test_messages_do_not_contain_report_content():
    text = (f"Findings:\r\nRight Upper Lobe:\r\n{SENTINEL} nodule 9.9mm in LLL, 2020.1.1, MLL.\r\n\r\n"
            f"Impression:\r\n{SENTINEL} nodule 7.7mm in the right lower lobe, 2021/05/05.\r\n")
    issues = check_report(text)
    assert issues
    for i in issues:
        assert SENTINEL not in i.message and "9.9" not in i.message and "2021" not in i.message


# ---------- API ----------

client = TestClient(app)


def test_api_check():
    r = client.post("/api/report/check", json={"text": read(FREE / "report_19.txt")})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert any(i["item"] == 3 for i in body["issues"])
    assert set(body["issues"][0]) == {"kind", "item", "message", "line"}


def test_api_rejects_too_long_input():
    r = client.post("/api/report/check", json={"text": "a" * 100_001})
    assert r.status_code == 422


# ---------- code review 找到的誤判 ----------

@pytest.mark.parametrize(
    "text, lobes",
    [
        ("Small pleural effusion, right. Left upper lobe nodule.", {"LUL"}),
        ("pleural thickening at right, left lower lobe GGO", {"LLL"}),
    ],
)
def test_side_list_does_not_span_phrases(text, lobes):
    assert find_lobes(text) == lobes


def test_first_impression_item_on_heading_line():
    text = _form_text(**{"IMPRESSION:\r\n": "IMPRESSION: RML/RLL mass, suspicious for carcinoma.\r\n",
                         "□Right middle lobe": "■Right middle lobe",
                         "Cavitary mass-like consolidation in RML/RLL": "Cavitary mass-like consolidation in LLL"})
    assert 5 not in f6(check_report(text))


def test_lingula_matches_left_upper_lobe_location():
    text = _form_text(**{
        "involving the RML and RLL": "involving the lingula",
        "Cavitary mass-like consolidation in RML/RLL": "Cavitary mass-like consolidation in the lingula",
        "■Right lower lobe": "□Right lower lobe", "□Left upper lobe": "■Left upper lobe"})
    assert 5 not in f6(check_report(text))


def test_negated_malignancy_is_not_a_judgement():
    text = ("Findings:\r\nLungs:\r\nRUL nodule 1.5 cm, no evidence of malignancy.\r\n\r\n"
            "Impression:\r\nRUL nodule 1.5 cm, indeterminate.\r\n")
    assert 4 not in f6(check_report(text))


def test_same_size_in_other_unit_is_consistent():
    text = "Findings:\r\nLungs:\r\nRUL nodule 1.5 cm.\r\n\r\nImpression:\r\nRUL nodule 15 mm.\r\n"
    assert 1 not in f6(check_report(text))


def test_negation_inside_sentence_is_not_abnormal():
    text = ("Findings:\r\nLungs:\r\nThe RUL appears clear. There is no nodule in RUL.\r\n\r\n"
            "Impression:\r\nUnremarkable.\r\n")
    assert 4 not in f6(check_report(text))


def test_heading_does_not_apply_after_blank_line():
    text = ("Findings:\r\nLeft lower lobe: 8 mm nodule.\r\n\r\n"
            "There is a right hilar lymph node, 1.2 cm.\r\n\r\nImpression:\r\nLLL nodule 8 mm.\r\n")
    assert 3 not in f6(check_report(text))


def test_indented_form_title_is_reported_not_skipped():
    text = read(FORM_SAMPLE).replace("Imaging Report Form", "  Imaging Report Form")
    issues = check_report(text)
    assert any(i.kind == "form" for i in issues)
    assert not {1, 2} & f6(issues)      # 勾選表的選項文字不可被當成 Impression


# ---------- F6 第 4 項：正常句與異常描述矛盾（醫師輸入模擬測試找到的） ----------

def _conflicts(text: str) -> list:
    return [i for i in check_report(text) if i.item == 4 and "正常句" in i.message]


def _report(findings: str, impression: str = "Nodule.") -> str:
    return f"Findings:\r\n{findings}\r\n\r\nImpression:\r\n{impression}\r\n"


@pytest.mark.parametrize(
    "normal, abnormal, label",
    [
        ("No mediastinal or hilar lymphadenopathy. The heart and great vessels are unremarkable.",
         "An enlarged subcarinal lymph node measuring 1.5 cm is noted.", "淋巴結"),
        ("Lymph Nodes:no mediastinum enlarged L.Ns.", "Enlarged right paratracheal LN, 12 mm.", "淋巴結"),
        ("No pleural effusions or pneumothoraces. The chest wall appears intact.",
         "A small right pleural effusion is noted.", "肋膜積水"),
        ("No pleural effusion or pneumothorax is observed.", "Small left pneumothorax.", "氣胸"),
        ("The heart is normal in size. No pericardial effusion.", "Mild pericardial effusion.", "心包膜積液"),
        ("The heart size is within normal limits.", "Cardiomegaly is present.", "心臟變大"),
        ("No acute osseous abnormalities or significant soft tissue findings.",
         "An osteoblastic lesion is present at the T8 spine.", "骨頭"),
        ("Comparing with the previous study from 2026/06/18, the post-op changes appear stable. "
         "No new abnormalities or significant interval changes are observed.",
         "A new nodule measuring 6 mm is present in the left lower lobe.", "新的或有變化"),
        ("No new abnormalities or significant interval changes are observed.",
         "A mass measuring 2.3 cm, which was 1.8 cm, shows progression.", "新的或有變化"),
        ("No new abnormalities or significant interval changes are observed.",
         "Tumor 3.2 cm, prev 4.5 cm, partial response after target therapy.", "新的或有變化"),
    ],
)
def test_normal_sentence_contradicting_abnormal_is_flagged(normal, abnormal, label):
    text = _report(f"Section:\r\n{normal}\r\n\r\nOthers:\r\n{abnormal}")
    (issue,) = _conflicts(text)
    assert label in issue.message
    assert issue.line == 3                   # 指向要刪改的正常句
    assert issue.kind == "consistency"


def test_contradiction_found_from_impression_only():
    text = _report("Pleura:\r\nNo pleural effusion.", "1. Small right pleural effusion.\r\n2. Nodule.")
    assert len(_conflicts(text)) == 1


@pytest.mark.parametrize(
    "findings",
    [
        "No pleural effusion or pneumothorax.",                               # 只有正常句
        "Small pleural effusion without pneumothorax.\r\nNo lymphadenopathy.",  # 否定只管後面的詞
        "No pleural effusion, but a small pericardial effusion.\r\nThe heart is normal in size.",
        "A GGO in the LUL. There has been no change in the size compared to the previous study.\r\n"
        "A new nodule in the RUL.",                                            # no change ≠ No new abnormalities
        "Lymph Nodes:no mediastinum enlarged L.Ns.\r\nNodule in RUL, R/O lymph node.",
        "Clear lungs. No osseous lesion.\r\nNo new abnormalities or significant interval changes.",
    ],
)
def test_no_false_contradiction(findings):
    assert _conflicts(_report(findings)) == []


def test_contradiction_check_ignores_lung_form():
    """勾選表的選項（Pleural effusion 等）不是醫師的描述。"""
    text = read(FORM_SAMPLE)
    assert _conflicts(text) == []


# code review 找到的寫法
@pytest.mark.parametrize(
    "findings, impression",
    [
        ("No significant interval change of the mediastinal lymphadenopathy.", "Stable mediastinal lymphadenopathy."),
        ("Osteolytic lesion in T5 without pathologic fracture.", "Osteolytic lesion in T5."),
        ("Increased RUL nodule, no other new abnormalities.", "RUL nodule."),
        ("Increased interstitial markings in both lower lobes, stable.\r\n"
         "No new abnormalities or significant interval changes are observed.", "Interstitial markings."),
        ("Decreased lung volume of LUL.\r\nNo new abnormalities or significant interval changes.", "Volume loss."),
    ],
)
def test_no_false_contradiction_review_cases(findings, impression):
    assert _conflicts(_report(findings, impression)) == []


@pytest.mark.parametrize(
    "abnormal",
    ["Subcarinal LN enlarged, 1.8 cm.", "Mediastinal lymph nodes are enlarged.", "Right hilar lymph node, 1.8 cm."],
)
def test_lymph_node_written_after_the_node(abnormal):
    text = _report(f"Mediastinum:\r\nNo mediastinal or hilar lymphadenopathy.\r\n\r\nOthers:\r\n{abnormal}")
    assert len(_conflicts(text)) == 1


def test_sentence_without_space_after_period():
    text = _report("Pleura:\r\nNo pleural effusions or pneumothoraces.\r\n\r\nOthers:\r\nNo pneumothorax.Small left pleural effusion.")
    assert len(_conflicts(text)) == 1


def test_lns_abbreviation_still_one_sentence():
    text = _report("Lymph Nodes:no mediastinum enlarged L.Ns.\r\n\r\nOthers:\r\nEnlarged right paratracheal LN, 12 mm.")
    assert [i.line for i in _conflicts(text)] == [2]


def test_impression_line_in_clinical_information_is_not_the_impression():
    """code review：Clinical Information 可以貼多行，其中的 IMP: 不是這份報告的 Impression。"""
    from app.report_checks import _split
    text = ("Clinical Information:\r\npost VATS\r\nIMP: pT2aN0M0\r\n\r\nFindings:\r\nRUL nodule 5mm\r\n\r\n"
            "Impression:\r\nRUL nodule 5mm")
    report = _split(text)
    assert report.lines[report.impression[0]] == "Impression:"
    assert report.lines[report.findings_body[0]] == "RUL nodule 5mm"
    # 沒有 Findings 標題，或 Impression 寫在 Findings 前面時，照舊取第一個
    assert _split("RUL nodule\r\nIMP: x").impression == [1]
    assert _split("Impression: x\r\nFindings:\r\ny").impression[0] == 0


@pytest.mark.parametrize("normal, abnormal, flagged", [      # 統一格式：醫師自己寫的正常描述
    ("No LAP.", "Enlarged left hilar lymph node 15 mm.", True), ("No lymphadenopathy.", "Mediastinal LAP.", True),
    ("Lymph nodes not enlarged.", "Enlarged subcarinal lymph node.", True), ("No PTX.", "Small left pneumothorax.", True),
    ("Heart size normal.", "Cardiomegaly.", True), ("Heart size within normal range.", "Cardiomegaly.", True),
    ("No effusion.", "Small left pleural effusion.", True), ("Bones are intact.", "Left rib fracture.", True),
    ("No lung nodule.", "A 5 mm nodule in the RUL.", True), ("No nodule or mass.", "A 5 mm nodule in the RUL.", True),
    ("No consolidation.", "Consolidation in the LLL.", True), ("Lungs are clear.", "A 5 mm nodule in the RUL.", True),
    ("No liver lesion.", "Hepatic cyst 12 mm.", True), ("Airways are patent.", "Narrowing of the left main bronchus.", True),
    ("No other lung nodule.", "A 5 mm nodule in the RUL.", False), ("No lung nodule in the LLL.", "A 5 mm nodule in the RUL.", False),
    ("No consolidation.", "A 5 mm nodule in the RUL.", False), ("No lung nodule.", "Emphysema in both lungs.", False),
    ("Lungs otherwise clear.", "A 5 mm nodule in the RUL.", False), ("No liver lesion.", "Left adrenal nodule 15 mm.", False),
    ("No pericardial effusion.", "Small left pleural effusion.", False)])
def test_doctors_own_normal_wording(normal, abnormal, flagged):
    text = _report(f"Section:\r\n{normal}\r\n\r\nOthers:\r\n{abnormal}")
    assert any("正常句" in i.message for i in check_report(text)) == flagged


def test_unconfirmed_marker_left_in_the_report():
    text = "Findings:\nNo cardiomegaly.\n[CONFIRM PRESENT OR ABSENT: atherosclerotic plaques in coronary artery]\n\nImpression:\n"
    assert [i.line for i in check_report(text) if "待確認" in i.message] == [3]
    assert not any("待確認" in i.message for i in check_report("Findings:\nNo cardiomegaly.\n\nImpression:\n"))
