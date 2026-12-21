"""#11 接真的 LLM 的測試：只在 Mac mini（或有 Ollama 的開發機）上以 `pytest -m llm` 手動執行，CI 不跑。

需要環境變數 OLLAMA_URL、OLLAMA_MODEL；思考模式要用 LLM_EXTRA_BODY 關閉（見 docs/deploy.md）。
只用去識別化的範例關鍵字。LLM 的輸出不固定，這裡只確認流程與格式，不比對句子內容。
"""

import asyncio
import os

import pytest

from app.keywords import parse_keywords
from app.llm import LLMClient
from app.sentences import write_sentences

pytestmark = pytest.mark.llm

KEYWORDS = (
    "格式: A\n"
    "CMP: 2023/12/18\n"
    "RUL: post-op thickening + stitches, stable\n"
    "LLL: part solid nodule 16.3mm, prev 35mm, response\n"
    "other: internal fixation plate, L clavicle\n"
)


@pytest.fixture(scope="module")
def client():
    if not os.environ.get("OLLAMA_MODEL"):
        pytest.skip("未設定 OLLAMA_MODEL")
    return LLMClient()


def test_llm_writes_sentences_for_every_finding(client):
    result = asyncio.run(write_sentences(parse_keywords(KEYWORDS), client))

    # LLM 有回應且 JSON 可解析：異常段落不是改放關鍵字原文
    assert not any(w.startswith("LLM") for w in result.warnings), result.warnings
    sources = [p.source for p in result.paragraphs]
    assert sources == ["phrase", "llm", "llm"], sources
    assert all(p.sentences for p in result.paragraphs)
    assert len(result.impression) >= 3

    # 標示的數量印出來給人看（內容不印）；規則 2 的違規只標示、不讓測試失敗
    flagged = sum(bool(s.issues) for p in result.paragraphs for s in p.sentences)
    flagged += sum(bool(i.issues) for i in result.impression)
    print(f"被標示的句子：{flagged}；提醒：{len(result.warnings)}")
