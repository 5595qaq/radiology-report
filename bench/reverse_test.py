"""#13 反向測試：範例報告的關鍵字 → 重新產生報告 → 與原文比對，統計 LLM 的表現。

用法（需要 LLM；不在 pytest 內，CI 不跑）：
    OLLAMA_URL=... OLLAMA_MODEL=qwen3:8b LLM_EXTRA_BODY='{"reasoning_effort": "none"}' \\
        python -m bench.reverse_test [--out bench/results/xxx.md]

只用 data/samples/ 的去識別化範例。結果只放統計數字，不放輸出原文（docs/tasks.md #13）。
關鍵字由 bench/reverse_keywords.yaml 提供（AI 依報告整理，未經醫師確認）。

統計項目：
- JSON：LLM 回傳可用的 JSON（LLMError 視為失敗）
- 句數／標示：LLM 寫的句子（Findings＋Impression）與其中被逐句比對標示的句數（規則 2，最重要）
- 漏寫：有關鍵字沒寫進句子的段落、Impression 漏掉的段落（assemble 的提醒）
- 思考內容：回覆含思考內容（<think> 段落或另外的 reasoning 欄位）的次數，確認思考模式有關閉
- 改放關鍵字：LLM 漏寫或失敗、改放關鍵字原文的段落與 Impression 條數
- 組合：/api/report/compose 同樣的組合是否成功；檢查：/api/report/check 的提醒數
- 相似度：與醫師原文的文字相似度（difflib，0–1，只供參考：醫師原文本身有錯字與格式差異）
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import yaml

from app.checks import char_count
from app.compose import ComposeRequest, compose
from app.keywords import parse_keywords
from app.llm import LLMClient, LLMError
from app.report_checks import check_report
from app.sentences import SCHEMA, assemble, llm_warning, plan_sentences

ROOT = Path(__file__).resolve().parent.parent
CASES_PATH = Path(__file__).resolve().parent / "reverse_keywords.yaml"
SAMPLES = ROOT / "data" / "samples" / "free_text"
RESULTS = Path(__file__).resolve().parent / "results"

_IMPRESSION = re.compile(r"^\s*(?:impression|imp)\s*:", re.IGNORECASE | re.MULTILINE)
_RECOMMEND = re.compile(r"^\s*recommendations?\s*:", re.IGNORECASE | re.MULTILINE)


def load_cases() -> dict[str, dict]:
    return yaml.safe_load(CASES_PATH.read_text(encoding="utf-8"))


def normalize(text: str) -> str:
    return " ".join(text.lower().split())


def similarity(a: str, b: str) -> float:
    return round(difflib.SequenceMatcher(None, normalize(a), normalize(b), autojunk=False).ratio(), 2)


def impression_section(text: str) -> str:
    m = _IMPRESSION.search(text)
    if not m:
        return ""
    rest = text[m.end():]
    r = _RECOMMEND.search(rest)
    return rest[:r.start()] if r else rest


def _original(name: str) -> str:
    return (SAMPLES / f"{name}.txt").read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")


async def run_case(name: str, case: dict, client) -> dict:
    parsed = parse_keywords(case["keywords"])
    plan = plan_sentences(parsed)
    output, warnings, seconds, think = None, list(plan.warnings), 0.0, False
    called = plan.prompt is not None
    json_ok = True
    if called:
        thinks = getattr(client, "think_replies", 0)
        start = time.perf_counter()
        try:
            output = await client.generate_json(plan.prompt, SCHEMA)
        except LLMError as exc:
            json_ok = False
            warnings.append(llm_warning(exc))
        seconds = round(time.perf_counter() - start, 1)
        # 客戶端回傳前已刪掉 <think> 段落、也不回傳 reasoning 欄位（app/llm.py），看它的計數
        think = getattr(client, "think_replies", 0) > thinks
    result = assemble(plan, output, warnings)

    llm_sentences = [s for p in result.paragraphs if p.source == "llm" for s in p.sentences]
    llm_imp = [i for i in result.impression if i.source == "llm"]
    fallback = (sum(p.source == "keywords" for p in result.paragraphs)
                + sum(i.source == "keywords" for i in result.impression))

    composed = compose(ComposeRequest(
        keywords=case["keywords"], fields=case.get("fields", {}),
        paragraphs=[{"kind": p.kind, "title": p.title, "source": p.source,
                     "text": " ".join(s.text for s in p.sentences)} for p in result.paragraphs],
        impression=[i.text for i in result.impression], recommendation=result.recommendation))
    text = composed.text or ""
    original = _original(name)
    issues = check_report(text) if text else []
    return {
        "name": name,
        "format": parsed.format,
        "example": bool(case.get("example")),
        "llm_called": called,
        "json_ok": json_ok,
        "think": think,
        "seconds": seconds,
        "sentences": len(llm_sentences) + len(llm_imp),
        "flagged": sum(bool(s.issues) for s in llm_sentences) + sum(bool(i.issues) for i in llm_imp),
        "fallback": fallback,
        "uncovered": sum("有關鍵字沒有寫進句子" in w for w in result.warnings),
        "missing_impression": sum("Impression 缺少" in w for w in result.warnings),
        "compose_ok": composed.text is not None,
        "compose_errors": len(composed.errors),
        "warnings": len(composed.warnings),
        "check_issues": len(issues),
        "chars": char_count(text) if text else 0,
        "sim_report": similarity(text, original) if text else 0.0,
        "sim_impression": similarity(impression_section(text), impression_section(original)) if text else 0.0,
    }


def _yes(v: bool) -> str:
    return "✓" if v else "✗"


def summarize(rows: list[dict], model: str, setting: str = "") -> str:
    head = ["報告", "格式", "LLM", "JSON", "秒", "LLM 句數", "被標示", "漏寫關鍵字", "Impression 漏段", "改放關鍵字",
            "組合", "檢查提醒", "字數",
            "相似度（全文）", "相似度（Impression）"]
    lines = [f"# 反向測試：{model}", "", f"- 日期：{date.today():%Y/%m/%d}",
             f"- 關閉思考模式的設定：{setting or '（未設定）'}",
             "- 只放統計數字，不放輸出原文；關鍵字見 `bench/reverse_keywords.yaml`", "",
             "| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    for r in rows:
        name = r["name"] + ("（prompt 範例）" if r["example"] else "")
        llm = _yes(r["llm_called"])
        lines.append("| " + " | ".join(str(x) for x in [
            name, r["format"], llm, _yes(r["json_ok"]) if r["llm_called"] else "—",
            r["seconds"] if r["llm_called"] else "—", r["sentences"], r["flagged"], r["uncovered"],
            r["missing_impression"], r["fallback"],
            _yes(r["compose_ok"]), r["check_issues"], r["chars"], r["sim_report"], r["sim_impression"]]) + " |")

    def block(title: str, rs: list[dict]) -> list[str]:
        called = [r for r in rs if r["llm_called"]]
        sentences = sum(r["sentences"] for r in rs)
        flagged = sum(r["flagged"] for r in rs)
        ok = [r for r in rs if r["compose_ok"]]
        mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else 0   # noqa: E731
        return [f"### {title}（{len(rs)} 份）", "",
                f"- 呼叫 LLM：{len(called)} 份；JSON 成功 {sum(r['json_ok'] for r in called)}／{len(called)}；"
                f"含思考內容：{sum(r['think'] for r in called)} 份",
                f"- LLM 句數 {sentences}，被標示 {flagged}（{round(100 * flagged / sentences) if sentences else 0}%）",
                f"- 漏寫：有關鍵字沒寫進句子 {sum(r['uncovered'] for r in rs)} 段、"
                f"Impression 漏掉 {sum(r['missing_impression'] for r in rs)} 段",
                f"- 改放關鍵字：{sum(r['fallback'] for r in rs)} 處",
                f"- 組合成功 {len(ok)}／{len(rs)}；檢查提醒共 {sum(r['check_issues'] for r in rs)} 個",
                f"- 平均秒數（呼叫 LLM 的）：{mean([r['seconds'] for r in called])}；最長 "
                f"{max((r['seconds'] for r in called), default=0)}",
                f"- 平均相似度：全文 {mean([r['sim_report'] for r in ok])}、Impression {mean([r['sim_impression'] for r in ok])}",
                ""]

    lines += ["", "## 統計", ""]
    lines += block("不含 prompt 範例", [r for r in rows if not r["example"]])
    lines += block("prompt 範例（report_03、06、09）", [r for r in rows if r["example"]])
    return "\n".join(lines) + "\n"


async def _main(out: Path | None) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows 終端機預設 cp950 印不出 ✓
    client = LLMClient()
    rows = []
    for name, case in load_cases().items():
        row = await run_case(name, case, client)
        rows.append(row)
        print(f"{name} {row['seconds']}s json={row['json_ok']} flagged={row['flagged']}/{row['sentences']}",
              flush=True)
    model = os.environ.get("OLLAMA_MODEL", "?")
    report = summarize(rows, model, os.environ.get("LLM_EXTRA_BODY", ""))
    out = out or RESULTS / f"reverse-{re.sub(r'[^A-Za-z0-9.-]+', '-', model)}-{date.today():%Y%m%d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8", newline="\n")
    print(report)
    print(f"已寫入 {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="#13 反向測試")
    parser.add_argument("--out", type=Path)
    asyncio.run(_main(parser.parse_args().out))
