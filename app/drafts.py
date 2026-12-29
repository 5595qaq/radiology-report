"""#16 非同步產生草稿：記憶體中的工作佇列（docs/decisions.md 2026/12/21）。

POST /api/drafts 先回規則部分與工作編號，LLM 依抵達順序在背景生成；前端每 1–2 秒查詢狀態與排隊位置。

- 只用標準庫 asyncio，不用 Redis 等外部服務；結果只放記憶體，不寫硬碟或 log。
- 同時生成數 max_concurrent（LLM_MAX_CONCURRENT），排隊最久 max_wait 秒、最多 max_queued 份。
- 超過 IDLE_TIMEOUT（90）秒沒有查詢（醫師離開）：排隊中的移出佇列，生成中的取消。
- done／failed 第一次取走後再保留 REFETCH_GRACE 秒，完成後最多保留 MAX_RETENTION 秒。
- 工作編號用 secrets.token_urlsafe，不存在與已刪除的編號回應相同。
- 背景工作接住所有例外：轉成 failed 並附固定訊息，log 只記類型與位置（app/logs.py）。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Literal

from app.llm import LLMBusy, LLMError
from app.logs import describe_exception
from app.sentences import SCHEMA, SentencePlan, SentenceResult, SupportsGenerateJson, assemble, llm_warning

DEFAULT_MAX_WAIT = 300.0     # 秒；待醫師確認（docs/spec.md 待確認清單）
DEFAULT_MAX_QUEUED = 20      # 份；待醫師確認
# 秒；超過沒有查詢就視為醫師離開。瀏覽器視窗被 PACS 蓋住或縮小約 5 分鐘後，Chrome 會把計時器降到
# 每分鐘一次，所以要大於 60 秒（tasks.md 原寫 30 秒，見 docs/decisions.md）
IDLE_TIMEOUT = 90.0
REFETCH_GRACE = 60.0         # 秒；取走後再保留，讓重新整理或回應遺失時可再取一次
MAX_RETENTION = 600.0        # 秒；完成後最多保留
SWEEP_INTERVAL = 5.0         # 秒；背景清理的間隔

QUEUE_FULL = "LLM 忙碌中（排隊人數已滿），異常句已放入關鍵字原文"
QUEUE_TIMEOUT = llm_warning(LLMBusy(""))
UNEXPECTED = "產生異常句時發生錯誤，已放入關鍵字原文"
NOT_FOUND = "找不到這份草稿（可能已逾時刪除），請重新產生"

Status = Literal["queued", "running", "done", "failed"]

_log = logging.getLogger("app.drafts")


def _setting(name: str, default, parse: Callable, valid: Callable) -> object:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = parse(raw)
    except ValueError:
        value = None
    if value is not None and valid(value):
        return value
    _log.warning("%s 設定有誤（須為正數），改用預設 %s", name, default)
    return default


def queue_settings() -> tuple[float, int]:
    """(DRAFT_MAX_WAIT 秒, DRAFT_MAX_QUEUED 份)；設定有誤時用預設並提醒（不記設定值）。"""
    max_wait = _setting("DRAFT_MAX_WAIT", DEFAULT_MAX_WAIT, float, lambda v: 0 < v < math.inf)
    max_queued = _setting("DRAFT_MAX_QUEUED", DEFAULT_MAX_QUEUED, int, lambda v: v >= 1)
    return max_wait, max_queued


@dataclass(eq=False)
class Job:
    id: str
    plan: SentencePlan
    created: float
    last_seen: float
    status: Status = "queued"
    started: float | None = None
    finished: float | None = None
    fetched: float | None = None
    result: SentenceResult | None = None
    task: asyncio.Task | None = field(default=None, repr=False)
    waiter: asyncio.Future | None = field(default=None, repr=False)   # 同步 API 在等結果（不套用離開判定）
    max_wait: float | None = None        # 這份的排隊上限；None 用佇列的 max_wait


class DraftQueue:
    """單一 event loop 內使用（uvicorn 只開一個 worker）。所有方法都在 loop 上同步執行，不需要鎖。"""

    def __init__(self, client: SupportsGenerateJson, max_concurrent: int = 1,
                 max_wait: float = DEFAULT_MAX_WAIT, max_queued: int = DEFAULT_MAX_QUEUED,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.client = client
        self.max_concurrent = max(1, max_concurrent)
        self.max_wait = max_wait
        self.max_queued = max_queued
        self.clock = clock
        self.jobs: dict[str, Job] = {}
        self._queue: deque[Job] = deque()
        self._running: set[Job] = set()

    # ---------- 對外 ----------

    def submit(self, plan: SentencePlan, wait: bool = False, max_wait: float | None = None) -> Job | None:
        """排入佇列；排隊人數已滿時回傳 None。plan.prompt 不可為 None。
        wait=True 給同步的 POST /api/sentences：job.waiter 在完成或失敗時設定，呼叫端等它後呼叫 discard。"""
        self.sweep()
        if len(self._queue) >= self.max_queued:
            _log.info("draft rejected queued=%d", len(self._queue))
            return None
        now = self.clock()
        job = Job(secrets.token_urlsafe(18), plan, now, now, max_wait=max_wait)
        if wait:
            job.waiter = asyncio.get_running_loop().create_future()
        self.jobs[job.id] = job
        self._queue.append(job)
        self._pump()
        _log.info("draft submitted ahead=%s queued=%d", self._ahead(job), len(self._queue))
        return job

    def view(self, job_id: str) -> dict | None:
        """查詢狀態；同時記下醫師還在。找不到（含已刪除）回傳 None。"""
        self.sweep()
        job = self.jobs.get(job_id)
        if job is None:
            return None
        now = self.clock()
        job.last_seen = now
        if job.status in ("done", "failed") and job.fetched is None:
            job.fetched = now
        return {"id": job.id, "status": job.status, "ahead": self._ahead(job), "result": job.result}

    def sweep(self) -> None:
        """排隊逾時轉 failed、醫師離開的工作取消、過期的結果刪除。"""
        now = self.clock()
        for job in list(self.jobs.values()):
            if job.status in ("queued", "running"):
                if job.waiter is None and now - job.last_seen > IDLE_TIMEOUT:
                    self._drop(job, "abandoned", pump=False)   # 全部檢查完才補位，逾時的不可先被啟動
                elif job.status == "queued" and now - job.created > (job.max_wait or self.max_wait):
                    self._unqueue(job)
                    self._finish_safely(job, "failed", None, [*job.plan.warnings, QUEUE_TIMEOUT])
            elif ((job.fetched is not None and now - job.fetched > REFETCH_GRACE)
                  or now - (job.finished or job.created) > MAX_RETENTION):
                del self.jobs[job.id]
        self._pump()

    def cancel(self, job_id: str) -> None:
        """醫師回答補充問題後重新產生：取消被取代的工作。編號不存在、已完成或屬於同步 API 時不做事。"""
        job = self.jobs.get(job_id)
        if job is not None and job.waiter is None and job.status in ("queued", "running"):
            self._drop(job, "replaced")

    def discard(self, job: Job) -> None:
        """同步 API 取走結果後立即刪除；還沒完成（呼叫端被取消）時取消工作。"""
        if job.status in ("queued", "running"):
            self._drop(job, "abandoned")
        else:
            self.jobs.pop(job.id, None)

    def counts(self) -> dict:
        """排隊、生成中、已完成但醫師還沒取走的份數（只有數量），給更新程式判斷重啟會不會中斷草稿。"""
        unfetched = sum(1 for j in self.jobs.values() if j.status in ("done", "failed") and j.fetched is None)
        return {"queued": len(self._queue), "running": len(self._running), "unfetched": unfetched}

    def close(self) -> None:
        """關閉時取消所有背景工作並清空。"""
        for job in list(self.jobs.values()):
            if job.task:
                job.task.cancel()
            if job.waiter is not None and not job.waiter.done():
                job.waiter.cancel()
        self.jobs.clear()
        self._queue.clear()
        self._running.clear()

    # ---------- 內部 ----------

    def _ahead(self, job: Job) -> int | None:
        if job.status == "queued":
            return len(self._running) + self._queue.index(job)
        return 0 if job.status == "running" else None

    def _pump(self) -> None:
        while self._queue and len(self._running) < self.max_concurrent:
            job = self._queue.popleft()
            job.status = "running"
            job.started = self.clock()
            self._running.add(job)
            job.task = asyncio.get_running_loop().create_task(self._run(job))

    async def _run(self, job: Job) -> None:
        output = None
        warnings = list(job.plan.warnings)
        status: Status = "done"
        try:
            output = await self.client.generate_json(job.plan.prompt, SCHEMA)
        except asyncio.CancelledError:
            # 醫師離開（_drop）或關閉；工作已移除，不再處理
            self._running.discard(job)
            self.jobs.pop(job.id, None)
            if job.waiter is not None and not job.waiter.done():
                job.waiter.cancel()
            raise
        except LLMError as exc:
            status = "failed"
            warnings.append(llm_warning(exc))
        except Exception as exc:
            status = "failed"
            warnings.append(UNEXPECTED)
            _log.error("draft 未預期的錯誤 %s", describe_exception(exc))
        try:
            self._finish_safely(job, status, output, warnings)
        finally:
            self._running.discard(job)
            self._pump()

    def _finish_safely(self, job: Job, status: Status, output: dict | None, warnings: list[str]) -> None:
        """組合或比對出錯時改給規則部分；連規則部分都組不出來就刪除工作，佇列狀態不可因此壞掉。"""
        try:
            self._finish(job, status, output, warnings)
            return
        except Exception as exc:
            _log.error("draft 未預期的錯誤 %s", describe_exception(exc))
        try:
            self._finish(job, "failed", None, [*job.plan.warnings, UNEXPECTED])
            return
        except Exception as exc:
            _log.error("draft 未預期的錯誤 %s", describe_exception(exc))
        self.jobs.pop(job.id, None)
        job.task = None
        if job.waiter is not None and not job.waiter.done():
            job.waiter.set_result(None)      # job.result 為 None，呼叫端視為錯誤

    def _finish(self, job: Job, status: Status, output: dict | None, warnings: list[str]) -> None:
        job.result = assemble(job.plan, output, warnings)
        job.status = status
        job.finished = self.clock()
        job.task = None
        if job.waiter is not None and not job.waiter.done():
            job.waiter.set_result(None)
        wait = (job.started or job.finished) - job.created
        run = job.finished - job.started if job.started else 0.0
        _log.info("draft %s wait=%.1fs run=%.1fs", status, wait, run)

    def _unqueue(self, job: Job) -> None:
        try:
            self._queue.remove(job)
        except ValueError:
            pass

    def _drop(self, job: Job, reason: str, pump: bool = True) -> None:
        if job.status == "queued":
            self._unqueue(job)
        elif job.task:
            job.task.cancel()
        self._running.discard(job)
        self.jobs.pop(job.id, None)
        _log.info("draft %s status=%s", reason, job.status)
        if pump:
            self._pump()                     # 空出的名額立刻給下一份
