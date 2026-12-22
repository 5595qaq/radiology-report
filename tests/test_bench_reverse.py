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
    def __init__(self, reply=None, error=None):
        self.reply, self.error = reply, error

    async def generate_json(self, prompt, schema=None):
        if self.error:
            raise self.error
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
