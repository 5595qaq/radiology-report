"""#13 反向測試工具（bench/reverse_test.py）：不呼叫真的 LLM，只測資料與統計方式。"""

import asyncio
import json
from pathlib import Path

import pytest

from app.compose import input_fields
from app.keywords import parse_keywords
from app.llm import LLMError
from bench.reverse_test import (
    load_cases, normalize, impression_section, run_case, similarity, summarize,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = sorted(p.stem for p in (ROOT / "data" / "samples" / "free_text").glob("report_*.txt"))
SENTINEL = "SENTINEL_1234"
CASES = load_cases()


class FakeLLM:
    def __init__(self, reply=None, error=None, think=False):
        self.reply, self.error, self.think = reply, error, think
        self.think_replies = 0

    async def generate_json(self, prompt, schema=None):
        if self.error:
            raise self.error
        self.think_replies += self.think     # 真的客戶端在刪掉 <think> 段落時計數（app/llm.py）
        return self.reply


def test_every_sample_has_keywords():
    assert sorted(CASES) == SAMPLES


@pytest.mark.parametrize("name", SAMPLES)
def test_keywords_parse_and_fields_are_valid(name):
    case = CASES[name]
    parsed = parse_keywords(case["keywords"])
    assert parsed.errors == (), parsed.errors
    assert set(case.get("fields", {})) <= set(input_fields(parsed.format))


def test_prompt_examples_are_marked():
    assert {n for n, c in CASES.items() if c.get("example")} == {"report_03", "report_06", "report_09"}


def test_normalize_and_similarity():
    assert normalize("A  b\r\n\r\nC ") == "a b c"
    assert similarity("Stable GGO.", "stable  GGO.") == 1.0
    assert 0 <= similarity("abc", "xyz") < 0.5


def test_impression_section():
    text = "Findings:\r\nx\r\n\r\nIMPRESSION:\r\n1. a\r\n2. b\r\n\r\nRecommendation:\r\nc\r\n"
    assert normalize(impression_section(text)) == "1. a 2. b"
    assert impression_section("Findings:\r\nx\r\n") == ""


def _run(name, llm):
    return asyncio.run(run_case(name, CASES[name], llm))


def test_run_case_counts_llm_sentences_and_flags():
    """report_12 只有句型（不呼叫 LLM）；report_13 交給 LLM。"""
    rule_only = _run("report_12", FakeLLM(error=AssertionError("不應呼叫")))
    assert rule_only["llm_called"] is False and rule_only["compose_ok"] is True

    reply = {"findings": [{"id": "F1", "sentences": [
                {"text": "Reticular infiltration is noted in the right middle lobe.", "sources": ["F1.1"]},
                {"text": "Suspicious for metastasis.", "sources": ["F1.1"]}]}],
             "impression": [{"text": "Reticular infiltration in the right middle lobe.", "sources": ["F1.1"]}]}
    row = _run("report_13", FakeLLM(reply))
    assert row["llm_called"] and row["json_ok"]
    assert row["sentences"] == 3 and row["flagged"] == 1 and row["fallback"] == 0
    assert row["compose_ok"] and 0 < row["sim_report"] <= 1


def test_run_case_records_llm_failure_as_fallback():
    row = _run("report_13", FakeLLM(error=LLMError("x")))
    assert row["json_ok"] is False and row["fallback"] >= 1 and row["compose_ok"]


def test_expected_compose_failure_is_recorded():
    """report_17：B 沒有 other 的位置。"""
    row = _run("report_17", FakeLLM({"findings": [], "impression": []}))
    assert row["compose_ok"] is False and row["compose_errors"] == 1


def test_results_contain_only_numbers_not_report_text():
    """結果只放統計數字（docs/tasks.md #13），不含輸出原文。"""
    reply = {"findings": [{"id": "F1", "sentences": [{"text": SENTINEL, "sources": ["F1.1"]}]}],
             "impression": [{"text": SENTINEL, "sources": ["F1.1"]}]}
    row = _run("report_13", FakeLLM(reply))
    assert SENTINEL not in json.dumps(row)
    assert SENTINEL not in summarize([row], model="fake")
    assert all(isinstance(v, (int, float, bool, str)) for v in row.values())


def test_think_counted_from_client():
    """code review：客戶端回傳前已刪掉 <think>，要看客戶端的計數，不是看回傳的內容。"""
    reply = {"findings": [{"id": "F1", "sentences": [{"text": "Reticular infiltration in the RML.",
                                                       "sources": ["F1.1"]}]}],
             "impression": [{"text": "Reticular infiltration in the RML.", "sources": ["F1.1"]}]}
    assert _run("report_13", FakeLLM(reply, think=True))["think"] is True
    assert _run("report_13", FakeLLM(reply))["think"] is False


def test_missing_keywords_and_impression_are_counted():
    """code review：LLM 漏寫關鍵字、Impression 漏掉某段（assemble 的提醒）也要統計。"""
    reply = {"findings": [{"id": "F1", "sentences": [{"text": "A GGO in the left lower lobe.", "sources": ["F1.1"]}]}],
             "impression": []}
    row = _run("report_10", FakeLLM(reply))   # F1 有兩項關鍵字（GGO 8.5mm、stable），只寫了一項
    assert row["uncovered"] >= 1
    assert row["missing_impression"] >= 1
    assert "漏寫" in summarize([row], model="fake")
