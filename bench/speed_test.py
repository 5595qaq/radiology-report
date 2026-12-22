"""#13 速度測試：單一請求（含第一次載入模型）與同時 1、3、5 個請求時，每個請求要等多久。

在 Mac mini 上執行（需要 LLM；不在 pytest 內，CI 不跑），環境變數與正式環境相同：
    cd ~/radiology-report/releases/<版本> && source ~/radiology-report/env.sh
    .venv/bin/python -m bench.speed_test --server ollama --server-parallel 1 --cold

- 送出的 prompt 由 bench/reverse_keywords.yaml 的去識別化範例產生（不含 prompt 範例 report_03、06、09），
  和網頁產生草稿時送給 LLM 的內容相同。結果只放統計數字，不放 prompt 與輸出。
- 同時生成數照正式環境：LLM_MAX_CONCURRENT（預設 1，其餘排隊）。要測伺服器真的同時處理，把它設成
  與伺服器相同（OLLAMA_NUM_PARALLEL、llama-server --parallel，例如都設 4）；兩種都測才看得出差別。
- 排隊用 LLMClient 之外的計時：排隊等待＝送出到開始生成，生成＝開始到完成，總等待＝醫師按下產生到看到句子
  （不含網頁輪詢的 1–2 秒）。正式環境的排隊上限是 DRAFT_MAX_WAIT（預設 300 秒），這裡不設上限，只記錄。
- 生成逾時照 LLM_REQUEST_TIMEOUT（預設 60 秒）；逾時算失敗並計數，表示要調高這個設定。
- --cold（只限 Ollama）：先請 Ollama 卸載模型（keep_alive 0），量第一次請求含載入的時間。
- 記憶體（只在 macOS／Linux）：各組請求期間每 0.5 秒取樣，記峰值：
  模型（Ollama /api/ps 回報的大小）、伺服器行程的 RSS 合計（名稱含 --proc，預設依 --server），
  系統已用（macOS vm_stat 的 active＋wired＋compressed）。Apple Silicon 的 GPU 記憶體不一定算在 RSS 裡，
  以模型大小與系統已用為主。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import platform
import re
import subprocess
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path

import httpx

from app.keywords import parse_keywords
from app.llm import LLMClient, LLMError
from app.sentences import SCHEMA, plan_sentences
from bench.reverse_test import RESULTS, load_cases

DEFAULT_LEVELS = (1, 3, 5)
DEFAULT_ROUNDS = 3
SAMPLE_INTERVAL = 0.5
PROC_NAMES = {"ollama": "ollama", "llama.cpp": "llama-server"}


def load_prompts() -> list[str]:
    """反向測試範例中會呼叫 LLM 的 prompt（不含 prompt 範例）。"""
    prompts = []
    for case in load_cases().values():
        if case.get("example"):
            continue
        plan = plan_sentences(parse_keywords(case["keywords"]))
        if plan.prompt is not None:
            prompts.append(plan.prompt)
    return prompts


async def _one(client, prompt: str, slots: asyncio.Semaphore, rnd: int) -> dict:
    submitted = time.perf_counter()
    async with slots:
        started = time.perf_counter()
        ok = True
        try:
            await client.generate_json(prompt, SCHEMA)
        except LLMError:
            ok = False
        done = time.perf_counter()
    return {"wait": started - submitted, "gen": done - started, "total": done - submitted, "ok": ok, "round": rnd}


async def run_level(client, prompts: list[str], concurrent: int, rounds: int, parallel: int) -> list[dict]:
    """每輪同時送出 concurrent 個請求（不同的範例），等全部完成再下一輪。"""
    slots = asyncio.Semaphore(parallel)
    rows: list[dict] = []
    for rnd in range(rounds):
        batch = [prompts[(rnd * concurrent + i) % len(prompts)] for i in range(concurrent)]
        rows += await asyncio.gather(*(_one(client, p, slots, rnd) for p in batch))
    return rows


def level_stats(rows: list[dict]) -> dict:
    def mean(xs):
        return round(sum(xs) / len(xs), 1) if xs else 0.0

    by_round: dict[int, float] = {}
    for r in rows:
        by_round[r["round"]] = max(by_round.get(r["round"], 0.0), r["total"])
    return {
        "n": len(rows), "ok": sum(r["ok"] for r in rows),
        "wait_mean": mean([r["wait"] for r in rows]), "wait_max": round(max((r["wait"] for r in rows), default=0.0), 1),
        "gen_mean": mean([r["gen"] for r in rows]), "gen_max": round(max((r["gen"] for r in rows), default=0.0), 1),
        "total_mean": mean([r["total"] for r in rows]),
        "total_max": round(max((r["total"] for r in rows), default=0.0), 1),
        "round_mean": mean(list(by_round.values())),
    }


# ---------- 記憶體 ----------

def vm_used_mb(out: str) -> int | None:
    """macOS vm_stat：active＋wired＋compressor 佔用的頁數 × 頁大小。"""
    page = re.search(r"page size of (\d+) bytes", out)
    fields = {k: int(v) for k, v in re.findall(r"^Pages ([\w ]+):\s+(\d+)\.", out, re.MULTILINE)}
    keys = ("active", "wired down", "occupied by compressor")
    if not page or not all(k in fields for k in keys):
        return None
    return round(sum(fields[k] for k in keys) * int(page.group(1)) / 2**20)


def proc_rss_mb(out: str, name: str) -> int:
    """ps -axo rss=,comm= 的輸出中，指令含 name 的行程 RSS（KB）合計。"""
    total = 0
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit() and name.lower() in parts[1].lower():
            total += int(parts[0])
    return round(total / 1024)


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


class MemorySampler:
    """背景執行緒每 SAMPLE_INTERVAL 秒取樣一次，記峰值。不支援的系統（Windows）都記 None。"""

    def __init__(self, proc_name: str) -> None:
        self.proc_name = proc_name
        self.proc_mb: int | None = None
        self.system_mb: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _sample(self) -> None:
        if sys.platform == "win32":
            return
        rss = proc_rss_mb(_run(["ps", "-axo", "rss=,comm="]), self.proc_name)
        self.proc_mb = max(self.proc_mb or 0, rss)
        if sys.platform == "darwin":
            used = vm_used_mb(_run(["vm_stat"]))
            if used is not None:
                self.system_mb = max(self.system_mb or 0, used)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(SAMPLE_INTERVAL)

    def __enter__(self) -> MemorySampler:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join()


# ---------- Ollama 專用 ----------

async def unload_ollama(base_url: str, model: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    async with httpx.AsyncClient(transport=transport, timeout=60) as http:
        r = await http.post(f"{base_url}/api/generate", json={"model": model, "keep_alive": 0})
        r.raise_for_status()


async def ollama_model_mb(base_url: str, model: str, transport: httpx.AsyncBaseTransport | None = None) -> int | None:
    try:
        async with httpx.AsyncClient(transport=transport, timeout=10) as http:
            r = await http.get(f"{base_url}/api/ps")
            r.raise_for_status()
            models = r.json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return None
    sizes = [m.get("size", 0) for m in models if model in (m.get("name"), m.get("model"))]
    return round(sizes[0] / 2**20) if sizes else None


# ---------- 報告 ----------

def _mb(v) -> str:
    return "—" if v is None else str(v)


def cold_text(cold: float | None, ok: bool = True) -> str:
    if cold is None:
        return "未測"
    return f"{cold} 秒" if ok else f"失敗（{cold} 秒時逾時或出錯，可調高 LLM_REQUEST_TIMEOUT 後重測）"


def result_name(model: str, server: str, parallel: int, server_parallel: int | None, now: datetime) -> str:
    """結果檔名：同一天換伺服器設定重測不會互相覆蓋（code review）。"""
    sp = f"-sp{server_parallel}" if server_parallel else ""
    return re.sub(r"[^A-Za-z0-9.-]+", "-", f"speed-{model}-{server}-p{parallel}{sp}-{now:%Y%m%d-%H%M%S}") + ".md"


def summarize(model: str, server: str, parallel: int, cold: float | None, levels: dict[int, tuple[dict, dict]],
              info: dict, think: int, cold_ok: bool = True, server_parallel: int | None = None) -> str:
    lines = [f"# 速度測試：{model}（{server}）", "",
             f"- 日期：{date.today():%Y/%m/%d}",
             *(f"- {k}：{v}" for k, v in info.items()),
             f"- 同時生成數（LLM_MAX_CONCURRENT）：{parallel}；超過的請求排隊",
             f"- 伺服器的同時處理數（OLLAMA_NUM_PARALLEL、llama-server --parallel）："
             f"{server_parallel if server_parallel else '未填（用 --server-parallel 記錄）'}",
             f"- 回覆含思考內容：{think} 次（應為 0）",
             f"- 第一次請求（含載入模型）：{cold_text(cold, cold_ok)}",
             "- 只放統計數字，不放 prompt 與輸出；prompt 來自 `bench/reverse_keywords.yaml`（不含 prompt 範例）",
             "- 秒數：排隊等待＝送出到開始生成；生成＝開始到完成；總等待＝醫師按下產生到看到句子（不含網頁輪詢的 1–2 秒）",
             "",
             "| 同時請求 | 請求數 | 成功 | 排隊等待 平均／最長 | 生成 平均／最長 | 總等待 平均／最長 | 一輪全部完成 平均 "
             "| 模型記憶體 MB | 伺服器 RSS 峰值 MB | 系統已用峰值 MB |",
             "|" + " --- |" * 10]
    for c, (s, mem) in levels.items():
        lines.append("| " + " | ".join(str(x) for x in [
            c, s["n"], s["ok"], f"{s['wait_mean']}／{s['wait_max']}", f"{s['gen_mean']}／{s['gen_max']}",
            f"{s['total_mean']}／{s['total_max']}", s["round_mean"],
            _mb(mem.get("model_mb")), _mb(mem.get("proc_mb")), _mb(mem.get("system_mb"))]) + " |")
    return "\n".join(lines) + "\n"


def machine_info(client: LLMClient) -> dict:
    info = {"作業系統": platform.platform(), "CPU": platform.machine()}
    if sys.platform == "darwin":
        model = _run(["sysctl", "-n", "hw.model"]).strip()
        mem = _run(["sysctl", "-n", "hw.memsize"]).strip()
        if model:
            info["機型"] = model
        if mem.isdigit():
            info["記憶體"] = f"{int(mem) / 2**30:.0f} GB"
    info["關閉思考模式的設定"] = os.environ.get("LLM_EXTRA_BODY") or "（未設定）"
    info["生成逾時（LLM_REQUEST_TIMEOUT）"] = f"{client.request_timeout:g} 秒"
    return info


async def _main(args: argparse.Namespace) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows 終端機預設 cp950
    client = LLMClient()
    parallel = client.max_concurrent
    # 排隊在這裡計時（parallel 個名額），LLMClient 不必再排隊
    client.queue_timeout = 3600.0
    prompts = load_prompts()
    proc = args.proc or PROC_NAMES.get(args.server, args.server)
    is_ollama = args.server == "ollama"

    cold, cold_ok = None, True
    if args.cold:
        if not is_ollama:
            print("--cold 只支援 Ollama（llama-server 啟動時就載入模型），略過", flush=True)
        else:
            await unload_ollama(client.base_url, client.model)
            await asyncio.sleep(2)
            rows = await run_level(client, prompts[:1], 1, 1, 1)
            cold, cold_ok = round(rows[0]["total"], 1), rows[0]["ok"]
            print(f"第一次請求（含載入模型）：{cold_text(cold, cold_ok)}", flush=True)
    if cold is None or not cold_ok:
        await run_level(client, prompts[:1], 1, 1, 1)   # 暖機，不計入（第一次失敗時模型可能還沒載入完）

    levels: dict[int, tuple[dict, dict]] = {}
    for c in args.levels:
        with MemorySampler(proc) as sampler:
            rows = await run_level(client, prompts, c, args.rounds, parallel)
        mem = {"proc_mb": sampler.proc_mb, "system_mb": sampler.system_mb,
               "model_mb": await ollama_model_mb(client.base_url, client.model) if is_ollama else None}
        levels[c] = (level_stats(rows), mem)
        s = levels[c][0]
        print(f"同時 {c}：成功 {s['ok']}/{s['n']}，總等待平均 {s['total_mean']} 秒、最長 {s['total_max']} 秒",
              flush=True)

    report = summarize(client.model, args.server, parallel, cold, levels, machine_info(client), client.think_replies,
                       cold_ok, args.server_parallel)
    out = args.out or RESULTS / result_name(client.model, args.server, parallel, args.server_parallel, datetime.now())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8", newline="\n")
    print(report)
    print(f"已寫入 {out}")


def _levels(text: str) -> tuple[int, ...]:
    values = tuple(int(x) for x in text.split(","))
    if not values or min(values) < 1:
        raise argparse.ArgumentTypeError("例如 1,3,5")
    return values


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="#13 速度測試")
    parser.add_argument("--server", default="ollama", help="推論伺服器名稱，寫進結果（ollama、llama.cpp）")
    parser.add_argument("--cold", action="store_true", help="先卸載模型，量第一次請求含載入的時間（只限 Ollama）")
    parser.add_argument("--levels", type=_levels, default=DEFAULT_LEVELS, help="同時請求數，預設 1,3,5")
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS, help="每種同時請求數跑幾輪，預設 3")
    parser.add_argument("--server-parallel", type=int,
                        help="伺服器的同時處理數（OLLAMA_NUM_PARALLEL、llama-server --parallel），寫進結果與檔名")
    parser.add_argument("--proc", help="量 RSS 的行程名稱（預設 ollama 或 llama-server）")
    parser.add_argument("--out", type=Path)
    asyncio.run(_main(parser.parse_args()))
