"""#11 F2／F3 接 LLM：常見句型涵蓋不了的異常交給 LLM 寫成句子與 Impression，輸出後逐句比對關鍵字（規則 2）。

以假的 LLM 測試，不需要 Ollama。比對只會「標示」給醫師，不會擋下或改寫句子。
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.api import get_llm
from app.keywords import parse_keywords
from app.llm import LLMBusy, LLMConfigError, LLMError, LLMTruncated
from app.main import app
from app.sentences import EXAMPLES, MAX_LLM_UNITS, NEGATION_ADDED, NEGATION_DROPPED, build_prompt, build_units, check_examples, write_sentences

SENTINEL = "SENTINEL_1234"

LLL = "格式: A\nCMP: 2023/12/18\nLLL: part solid nodule 16.3mm, prev 35mm, response\n"
GOOD = ("A part solid nodule measuring 16.3 mm is noted in the left lower lobe, "
        "decreased from 35 mm, consistent with treatment response.")
GOOD_IMP = "Part solid nodule in the left lower lobe, 16.3 mm, decreased from 35 mm, consistent with response."


class FakeLLM:
    def __init__(self, reply=None, error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.prompts: list[str] = []
        self.schemas: list = []

    async def generate_json(self, prompt: str, schema=None) -> dict:
        self.prompts.append(prompt)
        self.schemas.append(schema)
        if self.error:
            raise self.error
        return self.reply


def parsed(text: str):
    p = parse_keywords(text)
    assert p.errors == (), p.errors
    return p


def run(text: str, llm):
    return asyncio.run(write_sentences(parsed(text), llm))


def reply(findings: dict[str, list], impression: list) -> dict:
    """findings：id → [(句子, [來源...])]；impression：[(句子, [來源...])]。"""
    return {
        "findings": [
            {"id": fid, "sentences": [{"text": t, "sources": s} for t, s in sents]}
            for fid, sents in findings.items()
        ],
        "impression": [{"text": t, "sources": s} for t, s in impression],
    }


def one(sentence: str, text: str = LLL, sources=("F1.1", "F1.2", "F1.3")):
    """LLL 段落只有一句、Impression 照常；回傳該句的 issues。"""
    llm = FakeLLM(reply({"F1": [(sentence, list(sources))]}, [(GOOD_IMP, ["F1.1"])]))
    result = run(text, llm)
    (para,) = result.paragraphs
    (s,) = para.sentences
    return s.issues


# ---------- 交給 LLM 的內容 ----------

def test_prompt_contains_only_findings_without_phrase():
    text = ("格式: A\nCMP: 2023/12/18\n"
            "RUL: post-op thickening + stitches, stable\n"
            "LLL: part solid nodule 16.3mm, prev 35mm, response\n"
            "other: internal fixation plate, L clavicle\n")
    p = parsed(text)
    units = build_units(p)
    assert [u.id for u in units] == ["F2", "O1"]          # RUL 由句型產生，不交給 LLM
    assert [i.id for i in units[0].items] == ["F2.1", "F2.2", "F2.3"]
    prompt = build_prompt(units, p.cmp_date)
    task = prompt.split("Now write")[-1]
    assert "part solid nodule 16.3mm" in task
    assert "internal fixation plate, L clavicle" in task
    assert "left lower lobe" in task
    assert "2023/12/18" in task
    assert "stitches" not in task
    assert "55.4 mm" in prompt                            # 附醫師原文範例


def test_prompt_rules_for_side_letters_and_one_impression_item():
    """本機實測（qwen3:8b）時 LLM 照抄 L clavicle、把一個發現拆成兩條 Impression；prompt 要明確要求。"""
    prompt = build_prompt(build_units(parsed(LLL)), None)
    assert 'R, Rt as "right"' in prompt and 'L, Lt as "left"' in prompt
    assert "exactly one Impression item for each finding id" in prompt


def test_no_llm_call_when_everything_has_a_phrase():
    llm = FakeLLM(error=AssertionError("不應呼叫 LLM"))
    result = run("格式: C\nCMP: 2023/12/18\nRUL: GGO 4 mm, stable\n", llm)
    assert llm.prompts == []
    (para,) = result.paragraphs
    assert para.source == "phrase"
    assert para.title == "Right Upper Lobe"
    assert [i.source for i in result.impression] == ["phrase"]
    assert result.warnings == ()


def test_schema_is_sent():
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]}, [(GOOD_IMP, ["F1.1"])]))
    run(LLL, llm)
    (schema,) = llm.schemas
    assert schema["type"] == "object"
    assert set(schema["required"]) == {"findings", "impression"}


# ---------- 成功時的組合與順序 ----------

def test_llm_sentences_without_issues():
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]}, [(GOOD_IMP, ["F1.1", "F1.2", "F1.3"])]))
    result = run(LLL, llm)
    (para,) = result.paragraphs
    assert (para.kind, para.index, para.title, para.source) == ("lobe", 0, "Left Lower Lobe", "llm")
    assert [s.text for s in para.sentences] == [GOOD]
    assert para.sentences[0].issues == ()
    (imp,) = result.impression
    assert (imp.text, imp.source, imp.issues) == (GOOD_IMP, "llm", ())
    assert result.warnings == ()


def test_paragraphs_and_impression_follow_input_order():
    """句型與 LLM 的段落依醫師輸入的順序排列；肺葉在前、other 在後。"""
    text = ("格式: A\nCMP: 2023/12/18\n"
            "other: atherosclerotic plaques, coronary arteries\n"
            "LLL: part solid nodule 16.3mm, prev 35mm, response\n"
            "RUL: post-op thickening + stitches, stable\n")
    llm = FakeLLM(reply(
        {"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])],
         "O1": [("Atherosclerotic plaques are present in the coronary arteries.", ["O1.1"])]},
        [("Atherosclerotic plaques in the coronary arteries.", ["O1.1"]), (GOOD_IMP, ["F1.1"])],
    ))
    result = run(text, llm)
    assert [(p.kind, p.index, p.source) for p in result.paragraphs] == [
        ("lobe", 0, "llm"), ("lobe", 1, "phrase"), ("other", 0, "llm")]
    assert result.paragraphs[2].title is None
    assert [i.source for i in result.impression] == ["llm", "phrase", "llm"]
    assert result.impression[0].text == GOOD_IMP
    assert result.warnings == ()


def test_multi_lobe_title():
    text = "格式: E\nRML/RLL: linear infiltration\n"
    llm = FakeLLM(reply(
        {"F1": [("Linear infiltration is noted in the right middle lobe and right lower lobe.", ["F1.1"])]},
        [("Linear infiltration in the right middle lobe and right lower lobe.", ["F1.1"])],
    ))
    result = run(text, llm)
    assert result.paragraphs[0].title == "Right Middle Lobe, Right Lower Lobe"
    assert result.paragraphs[0].sentences[0].issues == ()


def test_d_followup_phrase_is_last_in_impression():
    text = "格式: D\nRML: dense nodule 3.5mm\nrec: follow up 12m\n"
    llm = FakeLLM(reply(
        {"F1": [("A dense nodule measuring 3.5 mm is noted in the right middle lobe.", ["F1.1"])]},
        [("Dense nodule in the right middle lobe, 3.5 mm.", ["F1.1"])],
    ))
    result = run(text, llm)
    assert [i.source for i in result.impression] == ["llm", "phrase"]
    assert result.impression[-1].text.startswith("follow-up in")


def test_newlines_in_llm_text_are_collapsed():
    llm = FakeLLM(reply({"F1": [("A part solid nodule\r\nmeasuring 16.3 mm  is noted.", ["F1.1"])]},
                        [(GOOD_IMP, ["F1.1"])]))
    result = run(LLL, llm)
    assert result.paragraphs[0].sentences[0].text == "A part solid nodule measuring 16.3 mm is noted."


# ---------- 逐句比對（規則 2）：只標示，不擋、不改 ----------

@pytest.mark.parametrize(
    "sentence, expected",
    [
        ("A part solid nodule measuring 18 mm is noted in the left lower lobe.", "大小"),
        ("A part solid nodule measuring 1.63 cm is noted in the left lower lobe.", "大小"),
        ("A part solid nodule measuring 16.3 cm is noted in the left lower lobe.", "大小"),
        ("A part solid nodule measuring 16.3 mm is noted, compared with 2024/01/05.", "日期"),
        ("A part solid nodule measuring 16.3 mm is noted, compared with March 3, 2024.", "日期"),
        ("A part solid nodule measuring 16.3 mm is noted in the right lower lobe.", "肺葉"),
        ("A part solid nodule measuring 16.3 mm is noted in the apical segment of the left lower lobe.", "部位"),
        ("A part solid nodule measuring 16.3 mm is noted with a small pleural effusion.", "發現"),
        ("A part solid nodule measuring 16.3 mm is noted, suspicious for malignancy.", "發現"),
        ("A part solid nodule measuring 16.3 mm is noted, stable compared with the prior study.", "發現"),
        ("Two part solid nodules measuring 16.3 mm are noted in the left lower lobe.", "數字"),
        ("Part solid nodules measuring 16.3 mm are noted in both lungs.", "左右側"),
    ],
)
def test_added_content_is_flagged(sentence, expected):
    issues = one(sentence)
    assert any(expected in i for i in issues), issues


@pytest.mark.parametrize(
    "sentence",
    [
        GOOD,
        "A part solid nodule measuring 16.30 mm is noted in the LLL.",
        "A part solid nodule measuring 16.3 mm is noted, compared with the study from 2023/12/18.",
        "A part solid nodule measuring 16.3 mm is noted, compared with December 18, 2023.",
        "The part solid nodule in the left lower lobe (LLL) now measures 16.3 mm, previously 35 mm.",
    ],
)
def test_faithful_sentences_are_not_flagged(sentence):
    assert one(sentence) == ()


def test_size_written_without_space_before_number_in_keyword():
    """關鍵字解析把 prev35mm 當成大小，比對也要一致，否則正確的句子會被誤標。"""
    text = "格式: A\nLLL: part solid nodule 16.3mm (prev35mm)\n"
    sentence = "A part solid nodule measuring 16.3 mm is noted in the left lower lobe, previously 35 mm."
    assert one(sentence, text, sources=["F1.1"]) == ()


def test_ggo_synonym_and_new_are_allowed():
    text = "格式: C\nRUL: GGO 8.3mm, new\n"
    llm = FakeLLM(reply(
        {"F1": [("A new ground-glass opacity measuring 8.3 mm is noted in the right upper lobe.", ["F1.1", "F1.2"])]},
        [("New ground-glass opacity (GGO) in the right upper lobe, 8.3 mm.", ["F1.1", "F1.2"])],
    ))
    result = run(text, llm)
    assert result.paragraphs[0].sentences[0].issues == ()
    assert result.impression[0].issues == ()


@pytest.mark.parametrize(
    "sentence, flagged",
    [("An internal fixation plate is noted over the left clavicle.", False),
     ("An internal fixation plate is noted over the right clavicle.", True)],
)
def test_side_from_single_letter_keyword(sentence, flagged):
    text = "格式: E\nother: internal fixation plate, L clavicle\n"
    llm = FakeLLM(reply({"O1": [(sentence, ["O1.1"])]}, [(sentence, ["O1.1"])]))
    issues = run(text, llm).paragraphs[0].sentences[0].issues
    assert any("左右側" in i for i in issues) is flagged


def test_impression_is_checked_against_cited_findings():
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]},
                        [("Part solid nodule in the left lower lobe, 22 mm.", ["F1.1"])]))
    (imp,) = run(LLL, llm).impression
    assert any("大小" in i for i in imp.issues)


@pytest.mark.parametrize("sources", [[], ["F9.1"], ["O1.1"], "F1.1", [1]])
def test_sentence_without_valid_source_is_flagged(sources):
    llm = FakeLLM(reply({"F1": [(GOOD, sources)]}, [(GOOD_IMP, ["F1.1"])]))
    issues = run(LLL, llm).paragraphs[0].sentences[0].issues
    assert any("對應的關鍵字" in i for i in issues)


def test_keyword_item_not_written_is_warned():
    llm = FakeLLM(reply({"F1": [("A part solid nodule measuring 16.3 mm is noted.", ["F1.1"])]},
                        [(GOOD_IMP, ["F1.1"])]))
    result = run(LLL, llm)
    assert any("第 1 段" in w and "沒有寫進句子" in w for w in result.warnings)


def test_finding_missing_from_impression_gets_keyword_item():
    """F3：每個異常都要出現在 Impression；LLM 漏掉時放關鍵字原文並提醒。"""
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]}, []))
    result = run(LLL, llm)
    (imp,) = result.impression
    assert imp.source == "keywords"
    assert imp.text == "LLL: part solid nodule 16.3mm, prev 35mm, response"   # 保留肺葉
    assert any("Impression" in w for w in result.warnings)


# ---------- LLM 無法使用或輸出不對：改放關鍵字原文，規則部分照常 ----------

def _assert_keyword_fallback(result):
    (para,) = result.paragraphs
    assert para.source == "keywords"
    assert [s.text for s in para.sentences] == ["part solid nodule 16.3mm, prev 35mm, response"]
    (imp,) = result.impression
    assert imp.source == "keywords"


@pytest.mark.parametrize(
    "llm, message",
    [
        (FakeLLM(error=LLMBusy("x")), "忙碌"),
        (FakeLLM(error=LLMError("x")), "LLM"),
        (FakeLLM(error=LLMTruncated("x")), "截斷"),
        (FakeLLM(error=LLMConfigError("x")), "設定有誤"),
        (None, "未設定"),
    ],
    ids=["busy", "error", "truncated", "misconfigured", "not-configured"],
)
def test_llm_unavailable_falls_back_to_keywords(llm, message):
    result = run(LLL, llm)
    _assert_keyword_fallback(result)
    assert any(message in w for w in result.warnings)


@pytest.mark.parametrize(
    "bad",
    [
        {"findings": "x", "impression": []},
        {"findings": [{"id": "F1", "sentences": "x"}], "impression": []},
        {"findings": [{"id": "F1", "sentences": [{"text": 5, "sources": ["F1.1"]}]}], "impression": []},
        {"findings": [{"id": "F1", "sentences": [None]}], "impression": [None, {"text": None}]},
        {"findings": [{"id": "F1", "sentences": []}], "impression": []},
        {"findings": [{"id": ["F1"], "sentences": []}, {"id": {"a": 1}}], "impression": [{"text": None, "sources": [["F1.1"]]}]},
        {},
    ],
    ids=["findings-not-list", "sentences-not-list", "text-not-str", "null-items", "empty", "unhashable-id", "no-keys"],
)
def test_malformed_output_falls_back_without_crash(bad):
    result = run(LLL, FakeLLM(bad))
    _assert_keyword_fallback(result)
    assert any("第 1 段" in w for w in result.warnings)


def test_unknown_finding_id_is_ignored():
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])], "F7": [("Extra.", ["F7.1"])]},
                        [(GOOD_IMP, ["F1.1"])]))
    result = run(LLL, llm)
    assert len(result.paragraphs) == 1


def test_too_many_findings_skip_llm():
    text = "格式: E\n" + "".join(f"other: finding {i}\n" for i in range(MAX_LLM_UNITS + 1))
    llm = FakeLLM(error=AssertionError("不應呼叫 LLM"))
    result = run(text, llm)
    assert llm.prompts == []
    assert all(p.source == "keywords" for p in result.paragraphs)
    assert any("太多" in w for w in result.warnings)


def test_messages_do_not_contain_report_content():
    """提醒與標示只寫位置與類別，不回填關鍵字或 LLM 輸出（spec「Log」）。"""
    text = f"格式: A\nCMP: 2023/12/18\nLLL: {SENTINEL} nodule 16.3mm\n"
    bad = f"{SENTINEL} nodule measuring 99 mm in the right lower lobe with effusion on 2020/01/01."
    llm = FakeLLM(reply({"F1": [(bad, ["F9.9"])]}, [(bad, [])]))
    result = run(text, llm)
    messages = list(result.warnings)
    messages += [i for p in result.paragraphs for s in p.sentences for i in s.issues]
    messages += [i for imp in result.impression for i in imp.issues]
    assert messages
    assert all(SENTINEL not in m and "99" not in m and "2020" not in m for m in messages)


# ---------- rec：句型沒用到時保留原文給組合報告 ----------

def test_rec_not_used_by_phrase_is_returned():
    text = LLL + "rec: biopsy or imaging 3m\n"
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]}, [(GOOD_IMP, ["F1.1"])]))
    result = run(text, llm)
    assert result.recommendation == "biopsy or imaging 3m"
    assert "biopsy" not in llm.prompts[0].split("Now write")[-1]   # rec 不交給 LLM


def test_rec_used_by_d_phrase_is_not_returned():
    text = "格式: D\nRML: dense nodule 3.5mm\nrec: follow up 12m\n"
    llm = FakeLLM(reply({"F1": [("A dense nodule measuring 3.5 mm is noted in the right middle lobe.", ["F1.1"])]},
                        [("Dense nodule in the right middle lobe, 3.5 mm.", ["F1.1"])]))
    assert run(text, llm).recommendation is None


# ---------- 範例 ----------

def test_examples_pass_the_checker():
    """prompt 內的醫師原文範例本身不可被比對程式標示，否則等於教 LLM 多寫。"""
    assert EXAMPLES
    assert check_examples() == []


def test_examples_show_previous_size_and_differential():
    """實測 qwen3:8b：沒有範例示範 prev 與 R/O 時，會自己寫 increased，並漏掉 R/O 的診斷。"""
    ex = next(e for e in EXAMPLES if any("R/O" in i["text"] for f in e["input"]["findings"] for i in f["items"]))
    findings = " ".join(s["text"] for f in ex["output"]["findings"] for s in f["sentences"])
    impression = " ".join(s["text"] for s in ex["output"]["impression"])
    for text in (findings, impression):
        assert "previously 7 mm" in text and "ifferential diagnosis inclu" in text
        assert "increas" not in text


def test_examples_are_valid_json_in_prompt():
    prompt = build_prompt(build_units(parsed(LLL)), "2023/12/18")
    for line in prompt.splitlines():
        if line.startswith(("Input: ", "Output: ")):
            json.loads(line.split(": ", 1)[1])


# ---------- API ----------

@pytest.fixture
def api():
    holder = {}
    app.dependency_overrides[get_llm] = lambda: holder["llm"]
    yield TestClient(app), holder
    app.dependency_overrides.clear()


def test_api_returns_paragraphs_and_impression(api):
    client, holder = api
    holder["llm"] = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]}, [(GOOD_IMP, ["F1.1"])]))
    r = client.post("/api/sentences", json={"text": LLL})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["errors"] == []
    assert body["paragraphs"][0]["title"] == "Left Lower Lobe"
    assert body["paragraphs"][0]["sentences"][0] == {"text": GOOD, "issues": []}
    assert body["impression"][0]["text"] == GOOD_IMP
    assert body["recommendation"] is None


def test_api_paragraph_group_for_report(api):
    """段落附 group，組合報告時直接帶入 /api/report：肺葉為 lung、other 為 other（Findings 順序）。"""
    client, holder = api
    holder["llm"] = None
    body = client.post("/api/sentences", json={"text": LLL + "other: internal fixation plate, L clavicle\n"}).json()
    assert [(p["kind"], p["group"]) for p in body["paragraphs"]] == [("lobe", "lung"), ("other", "other")]


def test_get_llm_without_model_is_not_configured(monkeypatch):
    import app.api as api_module
    monkeypatch.setattr(api_module, "_llm", None)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    assert asyncio.run(api_module.get_llm()) is None


def test_get_llm_with_invalid_setting_reports_misconfigured(monkeypatch, caplog):
    import app.api as api_module
    monkeypatch.setattr(api_module, "_llm", None)
    monkeypatch.setenv("OLLAMA_MODEL", "m")
    monkeypatch.setenv("LLM_EXTRA_BODY", f"{{{SENTINEL}")
    llm = asyncio.run(api_module.get_llm())
    assert llm is not None
    result = run(LLL, llm)
    assert any("設定有誤" in w for w in result.warnings)
    assert "LLM_EXTRA_BODY" in caplog.text          # 管理者從 log 看得到哪個設定有誤
    assert SENTINEL not in caplog.text              # 但不印設定值


def test_api_keyword_errors_skip_llm(api):
    client, holder = api
    holder["llm"] = FakeLLM(error=AssertionError("不應呼叫 LLM"))
    body = client.post("/api/sentences", json={"text": "格式: Z\nXYZ: 1\n"}).json()
    assert body["errors"]
    assert body["paragraphs"] == [] and body["impression"] == []


def test_bilateral_keyword_does_not_allow_one_side():
    """關鍵字寫 bilateral，LLM 只寫 right 仍要標示（側別被改寫）。"""
    text = "格式: E\nother: bilateral pleural effusion\n"
    sentence = "Right pleural effusion is present."
    llm = FakeLLM(reply({"O1": [(sentence, ["O1.1"])]}, [(sentence, ["O1.1"])]))
    issues = run(text, llm).paragraphs[0].sentences[0].issues
    assert any("左右側" in i for i in issues)


# ---------- 同一段發現被 LLM 拆成多條 Impression（醫師輸入模擬測試 A12、E3） ----------

def test_impression_items_of_same_finding_are_merged():
    text = ("格式: A\nCMP: 2023/12/18\n"
            "LLL: part solid nodule 16.3mm, prev 35mm, response\n"
            "other: atherosclerotic plaques, coronary arteries\n")
    llm = FakeLLM(reply(
        {"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])],
         "O1": [("Atherosclerotic plaques are present in the coronary arteries.", ["O1.1"])]},
        [("Part solid nodule in the left lower lobe, 16.3 mm.", ["F1.1"]),
         ("Atherosclerotic plaques in the coronary arteries.", ["O1.1"]),
         ("It was 35 mm previously, consistent with response.", ["F1.2", "F1.3"])],
    ))
    result = run(text, llm)
    assert [i.text for i in result.impression] == [
        "Part solid nodule in the left lower lobe, 16.3 mm. It was 35 mm previously, consistent with response.",
        "Atherosclerotic plaques in the coronary arteries."]
    assert all(i.source == "llm" for i in result.impression)


def test_merged_impression_keeps_issues():
    llm = FakeLLM(reply({"F1": [(GOOD, ["F1.1", "F1.2", "F1.3"])]},
                        [("Part solid nodule in the left lower lobe, 16.3 mm.", ["F1.1"]),
                         ("Suspicious for metastasis.", ["F1.3"])]))
    (item,) = run(LLL, llm).impression
    assert item.issues          # 第二句加了關鍵字沒有的判讀，合併後仍標示


def test_impression_item_citing_several_findings_is_not_merged():
    text = "格式: E\nRUL: consolidation\nLLL: consolidation\n"
    llm = FakeLLM(reply(
        {"F1": [("Consolidation is present in the right upper lobe.", ["F1.1"])],
         "F2": [("Consolidation is present in the left lower lobe.", ["F2.1"])]},
        [("Consolidation in the right upper lobe.", ["F1.1"]),
         ("Consolidation in the right upper lobe and left lower lobe.", ["F1.1", "F2.1"])],
    ))
    assert len(run(text, llm).impression) == 2


def test_prompt_keeps_differential_as_possibilities():
    """反向測試 report_09：R/O 的鑑別診斷不可寫成 suggested。"""
    text = "格式: E\nRUL: cavity lesion 55.4mm, R/O infection, inflammation or metastasis\n"
    llm = FakeLLM(reply({"F1": [("x", ["F1.1", "F1.2"])]}, [("x", ["F1.1"])]))
    run(text, llm)
    prompt = llm.prompts[0]
    assert '"R/O infection, inflammation or metastasis"' in prompt
    assert "differential" in prompt.lower() and "R/O" in prompt


# ---------- 判讀語氣（反向測試 report_08：pneumonia 寫成 Pneumonia is suspected） ----------

from app.sentences import HEDGE_ADDED, HEDGE_DROPPED   # noqa: E402


def _lobe(keywords: str, sentences: list[str], impression: str, lobe: str = "RLL"):
    text = f"格式: E\n{lobe}: {keywords}\n"
    n = len(parse_keywords(text).findings[0].items)
    src = [f"F1.{i}" for i in range(1, n + 1)]
    llm = FakeLLM(reply({"F1": [(s, src) for s in sentences]}, [(impression, src)]))
    result = run(text, llm)
    return [s.issues for s in result.paragraphs[0].sentences], result.impression[0].issues


def test_added_hedge_is_flagged():
    findings, imp = _lobe("consolidation, pneumonia",
                          ["Consolidation is present in the right lower lobe.", "Pneumonia is suspected."],
                          "Consolidation in the right lower lobe, suspicious for pneumonia.")
    assert HEDGE_ADDED in findings[1] and HEDGE_ADDED not in findings[0]
    assert HEDGE_ADDED in imp


def test_dropped_hedge_is_flagged():
    findings, imp = _lobe("consolidation, likely pneumonia",
                          ["Consolidation is present in the right lower lobe.", "This represents pneumonia."],
                          "Pneumonia in the right lower lobe.")
    assert HEDGE_DROPPED in findings[-1]
    assert HEDGE_DROPPED in imp


@pytest.mark.parametrize("keywords, sentence, imp", [
    ("nodule 6mm, suspicious meta", "A 6 mm nodule is suspicious for metastasis.", "Nodule, 6 mm, suspicious for metastasis."),
    ("nodule 6mm, likely meta", "A 6 mm nodule, probably metastasis.", "Nodule, 6 mm, possible metastasis."),
    ("cavity 5cm, R/O infection, inflammation or metastasis",
     "A 5 cm cavity. Differential diagnosis includes infection, inflammation or metastasis.",
     "Cavity, 5 cm; differential diagnosis includes infection, inflammation or metastasis."),
    ("nodule 4mm, indeterminate", "A 4 mm indeterminate nodule.", "Indeterminate nodule, 4 mm."),
    ("consolidation, pneumonia", "Consolidation with pneumonia.", "Pneumonia with consolidation."),
    ("結節 5mm，疑似發炎", "A 5 mm nodule, suspected inflammation.", "Nodule, 5 mm, suspected inflammation."),
])
def test_same_certainty_is_not_flagged(keywords, sentence, imp):
    findings, imp_issues = _lobe(keywords, [sentence], imp)
    assert not any(HEDGE_ADDED in f or HEDGE_DROPPED in f for f in findings)
    assert HEDGE_ADDED not in imp_issues and HEDGE_DROPPED not in imp_issues


def test_question_mark_in_keyword_counts_as_hedge():
    text = "格式: E\nother: osteoblastic lesion at T8, bone meta?\n"
    llm = FakeLLM(reply({"O1": [("An osteoblastic lesion at T8, with a question of bone metastasis.", ["O1.1"])]},
                        [("Osteoblastic lesion at T8, possible bone metastasis.", ["O1.1"])]))
    result = run(text, llm)
    assert not any(i in (HEDGE_ADDED, HEDGE_DROPPED) for p in result.paragraphs for s in p.sentences for i in s.issues)
    assert not any(i in (HEDGE_ADDED, HEDGE_DROPPED) for i in result.impression[0].issues)


# code review：相反的判讀、逐項比對、全形問號、縮寫
def _items_run(keywords: str, findings: list[tuple[str, list[str]]], impression: list[tuple[str, list[str]]]):
    llm = FakeLLM(reply({"F1": findings}, impression))
    result = run(f"格式: E\nRLL: {keywords}\n", llm)
    return [s.issues for s in result.paragraphs[0].sentences], [i.issues for i in result.impression]


def test_reversed_judgement_is_flagged():
    findings, imp = _items_run("nodule 6mm, malignancy unlikely",
                               [("A 6 mm nodule, likely malignant.", ["F1.1", "F1.2"])],
                               [("Nodule, 6 mm, likely malignant.", ["F1.1", "F1.2"])])
    assert HEDGE_ADDED in findings[0] and HEDGE_DROPPED in findings[0]
    assert HEDGE_ADDED in imp[0] and HEDGE_DROPPED in imp[0]


def test_unlikely_kept_is_not_flagged():
    findings, imp = _items_run("nodule 6mm, malignancy unlikely",
                               [("A 6 mm nodule; malignancy is unlikely.", ["F1.1", "F1.2"])],
                               [("Nodule, 6 mm, malignancy unlikely.", ["F1.1", "F1.2"])])
    assert findings == [()] and imp == [()]


def test_certainty_is_compared_per_cited_item():
    """一段有 likely meta 與 GGO：meta 寫成肯定、GGO 加了 suspicious，兩句都要標示。"""
    findings, _ = _items_run("nodule 6mm, likely meta, GGO 5mm",
                             [("A 6 mm metastatic nodule.", ["F1.1", "F1.2"]),
                              ("A 5 mm GGO, suspicious for inflammation.", ["F1.3"])],
                             [("Nodule 6 mm, likely metastasis; GGO 5 mm.", ["F1.1", "F1.2", "F1.3"])])
    assert HEDGE_DROPPED in findings[0]
    assert HEDGE_ADDED in findings[1]


@pytest.mark.parametrize("keywords, sentence", [
    ("osteoblastic lesion, bone meta？", "An osteoblastic lesion, possible bone metastasis."),
    ("GGO 8mm, s/o inflammation", "An 8 mm GGO suggestive of inflammation."),
    ("consolidation, infection vs inflammation", "Consolidation; differential diagnosis includes infection or inflammation."),
    ("nodule, c/r/o meta", "A nodule; metastasis cannot be excluded."),
])
def test_fullwidth_question_and_abbreviations_are_hedges(keywords, sentence):
    findings, imp = _items_run(keywords, [(sentence, ["F1.1", "F1.2"])], [(sentence, ["F1.1", "F1.2"])])
    assert HEDGE_ADDED not in findings[0] and HEDGE_DROPPED not in findings[0]


# ---------- 醫師輸入模擬第二輪（2026/12/23） ----------

from app.sentences import ABBREVIATION_LEFT   # noqa: E402


def test_ggn_abbreviation_means_ground_glass_nodule():
    """GGN 寫成 ground-glass nodule 不是加了發現（模擬 W1 誤報）。"""
    findings, imp = _lobe("GGN 6mm, stable", ["A ground-glass nodule measuring 6 mm is stable."],
                          "Stable ground-glass nodule, 6 mm.")
    assert findings == [()] and imp == ()


@pytest.mark.parametrize("sentence, flagged", [
    ("Differential diagnosis includes atypical adenomatous hyperplasia or adenocarcinoma in situ.", False),
    ("Differential diagnosis includes AAH or AIS.", False),
    # 模擬 R5：AIS 被寫成 minimally invasive adenocarcinoma，是不同的診斷
    ("Differential diagnosis includes atypical adenomatous hyperplasia or minimally invasive adenocarcinoma.", True),
])
def test_ais_and_mia_are_different_findings(sentence, flagged):
    findings, _ = _items_run("GGO 7mm, D/D AAH, AIS", [(sentence, ["F1.1", "F1.2"])],
                             [(sentence, ["F1.1", "F1.2"])])
    assert ("出現關鍵字沒有的發現或判讀" in findings[0]) is flagged


@pytest.mark.parametrize("sentence", [
    "A mediastinal lymph node measuring 1.2 cm with c/r/o meta.",      # 模擬 H7
    "Differential diagnosis includes rule out malignancy.",            # 模擬 R4
    "The nodule, R/O metastasis.",
    "Follow-up, f/u in 3 months.",
    "Opacity, s/o infection.",
])
def test_abbreviation_left_in_sentence_is_flagged(sentence):
    findings, imp = _items_run("nodule 6mm, R/O meta", [(sentence, ["F1.1", "F1.2"])], [(sentence, ["F1.1", "F1.2"])])
    assert ABBREVIATION_LEFT in findings[0] and ABBREVIATION_LEFT in imp[0]


def test_expanded_abbreviations_are_not_flagged():
    sentence = "Status post lobectomy; s/p VATS. Differential diagnosis includes metastasis; rule out malignancy is advised."
    findings, _ = _items_run("nodule 6mm, R/O meta", [("A 6 mm nodule. Differential diagnosis includes metastasis.",
                                                        ["F1.1", "F1.2"])], [("x", ["F1.1"])])
    assert ABBREVIATION_LEFT not in findings[0]
    from app.sentences import _LEFTOVER
    assert not _LEFTOVER.search("s/p VATS, status post lobectomy, rule out")


def test_impression_dropping_a_differential_is_flagged():
    """模擬 R4：Impression 只引用大小與變化，漏掉 rule out malignancy，也要標示。"""
    findings, imp = _items_run("nodule 6mm, rule out malignancy, prev 4mm, increased",
                               [("A nodule measuring 6 mm.", ["F1.1"]),
                                ("Malignancy cannot be excluded.", ["F1.2"]),
                                ("Previously 4 mm, increased.", ["F1.3", "F1.4"])],
                               [("Nodule, 6 mm, increased from 4 mm.", ["F1.1", "F1.3", "F1.4"])])
    assert HEDGE_DROPPED in imp[0]
    assert not any(HEDGE_DROPPED in f for f in findings)


def test_impression_with_differential_not_cited_but_written_is_not_flagged():
    findings, imp = _items_run("nodule 6mm, R/O meta",
                               [("A nodule measuring 6 mm. Differential diagnosis includes metastasis.", ["F1.1", "F1.2"])],
                               [("Nodule, 6 mm; differential diagnosis includes metastasis.", ["F1.1"])])
    assert HEDGE_DROPPED not in imp[0]


def test_prompt_lists_c_r_o_and_forbids_rule_out_wording():
    text = "格式: E\nRUL: nodule 5mm, c/r/o meta\n"
    llm = FakeLLM(reply({"F1": [("x", ["F1.1", "F1.2"])]}, [("x", ["F1.1"])]))
    run(text, llm)
    prompt = llm.prompts[0]
    assert '"c/r/o"' in prompt and "without the words" in prompt


@pytest.mark.parametrize("line, warned", [
    ("RML: nodule 8mm, R/O meta; LUL: 3mm nodule", True),        # 模擬 R3
    ("RML: nodule 8mm; LUL 3mm nodule", True),
    ("RML: nodule 8mm, RLL/LLL: GGO 3mm", True),
    # code review：順帶提到的肺葉不算
    ("RLL: nodule 5mm, near the right middle lobe", False),
    ("RML: compensatory hyperinflation, s/p RUL lobectomy", False),
    ("LLL: nodule abutting left upper lobe fissure", False),
    ("LUL: nodule 5mm in the lingula", False),                   # Lingula 屬於 LUL
    ("RUL/RML: multiple nodules", False),
    ("RUL: nodule 5mm", False),
])
def test_other_lobe_inside_content_is_warned(line, warned):
    from app.sentences import plan_sentences
    plan = plan_sentences(parsed(f"格式: E\n{line}\n"))
    assert any("其他肺葉" in w for w in plan.warnings) is warned


# ---------- 判讀寫到別的發現上（實測 qwen3:8b） ----------

def _impression_issues(*impression):
    from app.sentences import _verify
    units = build_units(parse_keywords("格式: A\nCMP: 2023/12/18\nRUL: nodule 7mm, prev 5mm\nLLL: mass 3.1cm, R/O malignancy\n"))
    checked = _verify(units, {"findings": [], "impression": [{"text": t, "sources": s} for t, s in impression]}, "2023/12/18")
    return [item.issues for _, item in checked.impression]


def test_differential_moved_to_another_finding_is_flagged():
    from app.sentences import HEDGE_MIXED
    issues = _impression_issues(
        ("Nodule in the right upper lobe measuring 7 mm, previously 5 mm. Differential diagnosis includes malignancy.", ["F1.1", "F1.2", "F2.2"]),
        ("Mass measuring 3.1 cm in the left lower lobe.", ["F2.1"]))
    assert HEDGE_MIXED in issues[0]


def test_differential_on_its_own_finding_is_not_flagged():
    assert _impression_issues(
        ("Nodule in the right upper lobe measuring 7 mm, previously 5 mm.", ["F1.1", "F1.2"]),
        ("Mass in the left lower lobe measuring 3.1 cm, with differential diagnosis including malignancy.", ["F2.1", "F2.2"])) == [(), ()]


# ---------- 否定：LLM 不可把「有」寫成「沒有」，也不可自己加正常描述 ----------

def _negation_flags(keywords: str, sentence: str, impression: str = "Lesion as described."):
    """keywords 為一個肺葉的項目（分號分開）；全部寫在同一句。"""
    from app.sentences import Item, Unit, _verify
    items = tuple(Item(f"F1.{n}", k.strip()) for n, k in enumerate(keywords.split(";"), 1))
    unit = Unit(id="F1", kind="lobe", index=0, title="Right Upper Lobe", location="right upper lobe", lobes=("RUL",), items=items)
    cite = [i.id for i in items]
    out = _verify([unit], reply({"F1": [(sentence, cite)]}, [(impression, cite)]), None)
    issues = out.sentences["F1"][0].issues
    return NEGATION_ADDED in issues, NEGATION_DROPPED in issues, out.impression[0][1].issues


@pytest.mark.parametrize("keywords, sentence", [
    ("nodule 8mm", "No nodule is seen in the RUL."),
    ("nodule 8mm", "No other nodules are seen in the right upper lobe."),
    ("nodule 8mm", "An 8 mm nodule. The heart is unremarkable."),
    ("nodule 8mm", "An 8 mm nodule. The airways are patent."),
    ("nodule 8mm", "An 8 mm nodule. The remaining lung is clear."),
    ("nodule 8mm", "An 8 mm nodule. No other abnormality is identified."),
    ("nodule 8mm", "An 8 mm nodule with no evidence of spiculation."),
    ("nodule 8mm; pleural effusion", "An 8 mm nodule without pleural effusion."),
    ("nodule 8mm; pleural effusion", "An 8 mm nodule. Pleural effusion is not seen."),
    ("nodule 8mm; pleural effusion", "An 8 mm nodule. Pleural effusion is absent."),
    ("calcified nodule 8mm", "A noncalcified 8 mm nodule."),
    ("nodule 8mm; no calcification", "No nodule and no calcification, 8 mm."),
    ("nodule 8mm; no spiculation", "An 8 mm nodule without spiculation. The heart is normal."),
    ("nodule 8mm; no calcification; cavity", "An 8 mm nodule without calcification or cavity."),
    ("nodule 8mm", "No 8 mm nodule is seen in the RUL."),
    ("nodule 8mm", "No 8.5 x 6 mm nodule is seen."),
    ("nodule 8mm; no PE", "No nodule is seen."),
    ("nodule 8mm; no PE", "An 8 mm nodule with normal heart. No embolism."),
    ("nodule 8mm; no other nodule", "No nodule is seen."),
    ("nodule 8mm; 無鈣化", "No nodule is seen."),
    ("nodule 8mm; no calcification; cavity; fibrosis", "An 8 mm nodule without calcification, cavity, or fibrosis."),
])
def test_added_negation_is_flagged(keywords, sentence):
    assert _negation_flags(keywords, sentence)[0]


@pytest.mark.parametrize("keywords, sentence", [
    ("nodule 8mm; no calcification", "A calcified 8 mm nodule."),
    ("nodule 8mm; without cavitation", "An 8 mm nodule with cavitation."),
    ("nodule 8mm; calcification (-)", "An 8 mm nodule with calcification."),
    ("nodule 8mm; no calcification", "An 8 mm nodule."),
    ("nodule 8mm; no spiculation", "A spiculated 8 mm nodule."),
])
def test_dropped_negation_is_flagged(keywords, sentence):
    assert _negation_flags(keywords, sentence)[1]


@pytest.mark.parametrize("keywords, sentence", [
    ("nodule 8mm; no calcification", "An 8 mm nodule without calcification."),
    ("nodule 8mm; calcification (-)", "An 8 mm nodule with no evidence of calcification."),
    ("nodule 8mm; calcification: no", "An 8 mm nodule. Calcification is not identified."),
    ("nodule 8mm; w/o calcification", "An 8 mm non-calcified nodule."),
    ("noncalcified nodule 8mm", "An 8 mm nodule without calcification."),
    ("nodule 8mm; no spiculation", "An 8 mm nodule with no evidence of spiculation."),
    ("nodule 8mm; no cavity or calcification", "An 8 mm nodule without cavitation or calcification."),
    ("nodule 8mm; no calcification; cavity", "An 8 mm nodule without calcification, with a cavity."),
    ("nodule 8mm; no calcification; cavity", "An 8 mm nodule without calcification but with a cavity."),
    ("nodule 8mm; stable", "An 8 mm nodule with no significant interval change."),
    ("nodule 8mm; stable", "An 8 mm nodule, not significantly changed."),
    ("nodule 8mm; R/O malignancy", "An 8 mm nodule; malignancy cannot be excluded."),
    ("nodule 8mm; unlikely malignancy", "An 8 mm nodule, not likely malignancy."),
    ("clear cell carcinoma meta; nodule 8mm", "An 8 mm nodule, clear cell carcinoma metastasis."),
    ("nodule 5.5mm", "A 5.5 mm nodule."),
    ("nodule 8mm; no PE", "An 8 mm nodule without pulmonary embolism."),
    ("GGO 4mm; stable", "There has been no change in the size or appearance of this GGO."),
    ("nodule 8mm; stable", "No significant change in the nodule."),
    ("nodule 8mm; no other nodule", "An 8 mm nodule. No other nodule is seen."),
    ("nodule 8mm; no satellite nodules", "An 8 mm nodule. No satellite nodules are seen."),
    ("calcified nodule 8mm; no calcified LN", "A calcified 8 mm nodule without calcified lymph nodes."),
    ("nodule 8mm; no LAP", "An 8 mm nodule. No lymphadenopathy."),
    ("nodule 8mm; no PTX", "An 8 mm nodule. No pneumothorax."),
    ("nodule 8mm; no pleural effusion", "An 8 mm nodule not associated with pleural effusion."),
    ("nodule 8mm; R/O malignancy", "An 8 mm nodule. Malignancy is not ruled out."),
    ("nodule 8mm; 無鈣化", "An 8 mm nodule without calcification."),
])
def test_faithful_negation_is_not_flagged(keywords, sentence):
    assert _negation_flags(keywords, sentence)[:2] == (False, False)


@pytest.mark.parametrize("impression, added, dropped", [
    ("No nodule in the RUL.", True, False),
    ("Calcified 8 mm nodule in the RUL.", False, True),
    ("Nodule in the RUL, 8 mm.", False, False),                 # Impression 可以省略沒有的特徵
    ("Noncalcified 8 mm nodule in the RUL.", False, False),
])
def test_impression_negation(impression, added, dropped):
    issues = _negation_flags("nodule 8mm; no calcification", "An 8 mm nodule without calcification.", impression)[2]
    assert (NEGATION_ADDED in issues, NEGATION_DROPPED in issues) == (added, dropped)


@pytest.mark.parametrize("word", ["nodule ", "not ", "clear ", "no nodule, ", "no a or "])
def test_negation_check_is_fast_on_very_long_text(word):
    from time import perf_counter

    from app.sentences import negation_added
    start = perf_counter()
    negation_added((word * 5000)[:19000], ["nodule"])
    assert perf_counter() - start < 2


# ---------- pin tail：LLM 不可自行改成引流管，也不可漏掉 ----------

PIN_TAIL = "格式: A\nCMP: 2023/12/18\nother: right pleural effusion with pin tail\n"


def pin_tail(written: str):
    return run(PIN_TAIL, FakeLLM(reply({"O1": [(written, ["O1.1"])]}, [(written, ["O1.1"])])))


@pytest.mark.parametrize("written", ["Right pleural effusion with a pigtail catheter in place.", "Right pleural effusion with a chest tube.",
                                     "Right pleural effusion with a pig-tail drain."])
def test_pin_tail_rewritten_as_a_drain_is_flagged(written):
    result = pin_tail(written)
    added = "出現關鍵字沒有的發現或判讀"
    assert added in result.paragraphs[0].sentences[0].issues and added in result.impression[0].issues
    assert any("沒有寫進句子" in w for w in result.warnings)


def test_dropped_pin_tail_is_reported():
    assert any("沒有寫進句子" in w for w in pin_tail("Right pleural effusion.").warnings)


def test_kept_pin_tail_is_not_flagged():
    result = pin_tail("Right pleural effusion with a pin tail.")
    assert result.paragraphs[0].sentences[0].issues == () and not any("沒有寫進句子" in w for w in result.warnings)
