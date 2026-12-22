"""#13 速度測試工具（bench/speed_test.py）：不呼叫真的 LLM，只測計時、併發與統計方式。"""

import asyncio
import json

import httpx
import pytest

from app.llm import LLMError
from datetime import datetime

from bench.speed_test import (
    cold_text, result_name, level_stats, load_prompts, ollama_model_mb, proc_rss_mb, run_level, summarize, unload_ollama, vm_used_mb,
)

SENTINEL = "SENTINEL_1234"


class SlowLLM:
    """每次生成固定 delay 秒；記錄同時生成的最大數。"""

    def __init__(self, delay=0.05, error_on=None):
        self.delay, self.error_on = delay, error_on
        self.active = self.peak = self.calls = 0
        self.think_replies = 0

    async def generate_json(self, prompt, schema=None):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            if self.error_on and self.error_on in prompt:
                raise LLMError("x")
            return {"findings": [], "impression": []}
        finally:
            self.active -= 1


def test_prompts_come_from_reverse_cases_without_prompt_examples():
    prompts = load_prompts()
    assert len(prompts) >= 5
    assert all(p and "Rules:" in p for p in prompts)


def test_parallel_one_queues_requests():
    """LLM_MAX_CONCURRENT=1：同時 3 個請求，一次只生成一個，後面的排隊等待依序變長。"""
    llm = SlowLLM(0.05)
    rows = asyncio.run(run_level(llm, ["a", "b", "c"], concurrent=3, rounds=1, parallel=1))
    assert llm.peak == 1 and len(rows) == 3
    waits = sorted(r["wait"] for r in rows)
    assert waits[0] < 0.03 and waits[2] >= 0.09
    assert all(r["gen"] >= 0.04 and r["total"] >= r["gen"] for r in rows)


def test_parallel_matches_server_slots():
    llm = SlowLLM(0.05)
    rows = asyncio.run(run_level(llm, ["a", "b", "c", "d", "e"], concurrent=5, rounds=2, parallel=4))
    assert llm.peak == 4 and len(rows) == 10 and llm.calls == 10
    assert sum(r["wait"] > 0.03 for r in rows) == 2      # 每輪第 5 個要等


def test_errors_are_counted_not_raised():
    llm = SlowLLM(0.01, error_on="bad")
    rows = asyncio.run(run_level(llm, ["ok", "bad"], concurrent=2, rounds=1, parallel=2))
    assert sorted(r["ok"] for r in rows) == [False, True]
    stats = level_stats(rows)
    assert stats["n"] == 2 and stats["ok"] == 1


def test_level_stats():
    rows = [{"wait": w, "gen": g, "total": w + g, "ok": True, "round": 0}
            for w, g in [(0, 10), (10, 10), (20, 10)]]
    s = level_stats(rows)
    assert s["wait_mean"] == 10 and s["wait_max"] == 20
    assert s["total_mean"] == 20 and s["total_max"] == 30 and s["gen_mean"] == 10
    assert s["round_mean"] == 30


def test_vm_stat_used_memory():
    out = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               100.
Pages active:                            1000.
Pages inactive:                           500.
Pages wired down:                         2000.
Pages occupied by compressor:              64.
"""
    assert vm_used_mb(out) == round((1000 + 2000 + 64) * 16384 / 2**20)
    assert vm_used_mb("garbage") is None


def test_process_rss_sums_matching_processes():
    out = "  102400 /usr/local/bin/ollama\n  2097152 /Applications/Ollama.app/Contents/Resources/ollama\n" \
          "   5000 /usr/bin/python3\n"
    assert proc_rss_mb(out, "ollama") == round((102400 + 2097152) / 1024)
    assert proc_rss_mb(out, "llama-server") == 0


def test_unload_ollama_sends_keep_alive_zero():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"done": True})

    asyncio.run(unload_ollama("http://127.0.0.1:11434", "qwen3:8b", httpx.MockTransport(handler)))
    assert seen["url"] == "http://127.0.0.1:11434/api/generate"
    assert seen["body"] == {"model": "qwen3:8b", "keep_alive": 0}


def test_ollama_model_memory_from_api_ps():
    def handler(request):
        assert request.url.path == "/api/ps"
        return httpx.Response(200, json={"models": [{"name": "qwen3:8b", "size": 6 * 2**30},
                                                    {"name": "other", "size": 2**30}]})

    mb = asyncio.run(ollama_model_mb("http://127.0.0.1:11434", "qwen3:8b", httpx.MockTransport(handler)))
    assert mb == 6 * 1024


def test_ollama_model_memory_unavailable_returns_none():
    def handler(request):
        return httpx.Response(404)

    assert asyncio.run(ollama_model_mb("http://x:1", "m", httpx.MockTransport(handler))) is None


def test_summary_has_numbers_only():
    rows = [{"wait": 0, "gen": 5, "total": 5, "ok": True, "round": 0}]
    report = summarize(model="qwen3:8b", server="ollama", parallel=1, cold=12.3,
                       levels={1: (level_stats(rows), {"model_mb": 6000, "proc_mb": 7000, "system_mb": 12000})},
                       info={"machine": "arm64"}, think=0)
    assert "12.3" in report and "| 1 |" in report and "6000" in report
    assert SENTINEL not in report and "Rules:" not in report


# code review
def test_failed_cold_request_is_reported_as_failure():
    rows = [{"wait": 0, "gen": 5, "total": 5, "ok": True, "round": 0}]
    report = summarize(model="m", server="ollama", parallel=1, cold=60.0, levels={1: (level_stats(rows), {})},
                       info={}, think=0, cold_ok=False, server_parallel=4)
    assert "失敗" in report and "LLM_REQUEST_TIMEOUT" in report
    assert "同時處理數" in report and "：4" in report
    assert cold_text(None) == "未測" and cold_text(8.9) == "8.9 秒"


def test_result_names_differ_by_server_setting_and_time():
    now = datetime(2026, 12, 23, 10, 0, 0)
    a = result_name("qwen3:8b", "ollama", 4, 1, now)
    b = result_name("qwen3:8b", "ollama", 4, 4, now)
    c = result_name("qwen3:8b", "ollama", 4, 4, datetime(2026, 12, 23, 10, 5, 0))
    assert len({a, b, c}) == 3 and a.endswith(".md") and ":" not in a
