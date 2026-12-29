"""#16 非同步產生與排隊位置（app/drafts.py、POST /api/drafts、GET /api/drafts/{id}）。

佇列在記憶體中，依抵達順序處理；同時生成數受 max_concurrent 限制。以可控制的假 LLM 與假時鐘測試，
不需要真的 Ollama。
"""

import asyncio
import logging

import pytest
from fastapi.testclient import TestClient

from app.api import get_drafts, get_llm
from app.drafts import (
    IDLE_TIMEOUT, MAX_RETENTION, NOT_FOUND, QUEUE_FULL, QUEUE_TIMEOUT, REFETCH_GRACE, UNEXPECTED, DraftQueue,
    queue_settings,
)
from app.keywords import parse_keywords
from app.llm import LLMBusy, LLMConfigError, LLMError, LLMTruncated
from app.main import app
from app.sentences import LLM_NOT_CONFIGURED, llm_warning, plan_sentences

SENTINEL = "SENTINEL_1234"


def plan(size: int = 5, extra: str = ""):
    parsed = parse_keywords(f"格式: A\nLLL: nodule {size}mm{extra}\n")
    assert not parsed.errors
    return plan_sentences(parsed)


def reply(size: int = 5) -> dict:
    return {
        "findings": [{"id": "F1", "sentences": [
            {"text": f"A nodule measuring {size} mm is seen in the left lower lobe.", "sources": ["F1.1"]}]}],
        "impression": [{"text": f"Left lower lobe nodule, {size} mm.", "sources": ["F1.1"]}],
    }


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class GatedLLM:
    """每次呼叫都等測試給答案：finish(i, value) 或 fail(i, exc)。"""

    def __init__(self):
        self.prompts: list[str] = []
        self.futures: list[asyncio.Future] = []
        self.cancelled = 0

    async def generate_json(self, prompt, schema=None):
        fut = asyncio.get_running_loop().create_future()
        self.prompts.append(prompt)
        self.futures.append(fut)
        try:
            return await fut
        except asyncio.CancelledError:
            self.cancelled += 1
            raise

    def finish(self, i, value):
        self.futures[i].set_result(value)

    def fail(self, i, exc):
        self.futures[i].set_exception(exc)


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


def run(coro_fn):
    """在新的 event loop 跑測試本體，最後檢查沒有未取回的背景例外。"""
    errors = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, ctx: errors.append(ctx))
        await coro_fn()

    asyncio.run(main())
    assert errors == []


def make(llm, clock, **kw):
    kw.setdefault("max_concurrent", 1)
    kw.setdefault("max_wait", 300)
    kw.setdefault("max_queued", 20)
    return DraftQueue(llm, clock=clock, **kw)


# ---------- 排隊與順序 ----------

def test_positions_and_first_come_first_served():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        jobs = [q.submit(plan(n)) for n in (1, 2, 3)]
        await settle()
        assert [q.view(j.id)["status"] for j in jobs] == ["running", "queued", "queued"]
        assert [q.view(j.id)["ahead"] for j in jobs] == [0, 1, 2]
        assert len(llm.prompts) == 1 and "1mm" in llm.prompts[0]

        llm.finish(0, reply(1))
        await settle()
        assert q.view(jobs[0].id)["status"] == "done"
        assert q.view(jobs[1].id)["status"] == "running"
        assert q.view(jobs[2].id)["ahead"] == 1
        assert "2mm" in llm.prompts[1]

        llm.finish(1, reply(2))
        await settle()
        llm.finish(2, reply(3))
        await settle()
        assert [q.view(j.id)["status"] for j in jobs] == ["done", "done", "done"]
    run(body)


def test_max_concurrent_runs_several_at_once():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock, max_concurrent=2)
        jobs = [q.submit(plan(n)) for n in (1, 2, 3)]
        await settle()
        assert [q.view(j.id)["status"] for j in jobs] == ["running", "running", "queued"]
        assert q.view(jobs[2].id)["ahead"] == 2
        for i in range(2):
            llm.finish(i, reply(i + 1))
        await settle()
        llm.finish(2, reply(3))
        await settle()
    run(body)


def test_done_result_has_llm_sentences():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        assert q.view(job.id)["result"] is None
        llm.finish(0, reply(5))
        await settle()
        view = q.view(job.id)
        assert view["status"] == "done" and view["ahead"] is None
        result = view["result"]
        assert [p.source for p in result.paragraphs] == ["llm"]
        assert result.impression[0].source == "llm"
    run(body)


def test_queue_full_is_rejected():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock, max_queued=2)
        jobs = [q.submit(plan(n)) for n in (1, 2, 3)]   # 1 生成中、2 排隊
        await settle()
        assert all(jobs)
        assert q.submit(plan(4)) is None
        for i in range(3):
            llm.finish(i, reply(i + 1))
            await settle()
    run(body)


def test_waiting_caller_shares_fifo_and_is_not_dropped_as_idle():
    """同步的 /api/sentences 也走同一個佇列：排在先到的草稿後面，等待時不會被當成醫師離開。"""
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        draft = q.submit(plan(1))
        sync = q.submit(plan(2), wait=True)
        await settle()
        assert q.view(sync.id)["ahead"] == 1
        for _ in range(int(IDLE_TIMEOUT // 20) + 1):   # 草稿每 20 秒查詢一次；同步呼叫超過 IDLE_TIMEOUT 沒有查詢
            clock.advance(20)
            q.view(draft.id)
        q.sweep()
        assert sync.id in q.jobs and not sync.waiter.done()
        llm.finish(0, reply(1))
        await settle()
        assert len(llm.prompts) == 2 and "2mm" in llm.prompts[1]
        llm.finish(1, reply(2))
        await asyncio.wait_for(sync.waiter, 1)
        assert sync.result.paragraphs[0].source == "llm"
        q.discard(sync)
        assert sync.id not in q.jobs
    run(body)


def test_idle_timeout_tolerates_throttled_background_tab():
    """視窗被蓋住時 Chrome 每分鐘只跑一次計時器；每 60 秒查詢一次不可被當成離開。"""
    assert IDLE_TIMEOUT > 60


def test_waiting_caller_gets_its_own_queue_timeout():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock, max_wait=300)
        draft = q.submit(plan(1))
        sync = q.submit(plan(2), wait=True, max_wait=30)
        await settle()
        for _ in range(2):
            clock.advance(16)
            q.view(draft.id)
        await asyncio.wait_for(sync.waiter, 1)
        assert sync.status == "failed" and QUEUE_TIMEOUT in sync.result.warnings
        q.discard(sync)
        llm.finish(0, reply(1))
        await settle()
    run(body)


def test_expired_job_is_not_started_when_slot_frees_in_same_sweep():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        q.submit(plan(1))                                  # 醫師離開，不再查詢
        sync = q.submit(plan(2), wait=True, max_wait=30)
        await settle()
        clock.advance(IDLE_TIMEOUT + 1)
        q.sweep()
        assert sync.status == "failed" and QUEUE_TIMEOUT in sync.result.warnings
        await settle()
        assert len(llm.prompts) == 1
        q.discard(sync)
    run(body)


def test_discarding_running_job_starts_next_immediately():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        sync = q.submit(plan(1), wait=True)
        draft = q.submit(plan(2))
        await settle()
        q.discard(sync)
        assert q.view(draft.id)["status"] == "running"
        await settle()
        assert len(llm.prompts) == 2
        llm.finish(1, reply(2))
        await settle()
    run(body)


def test_discarding_unfinished_waiting_job_cancels_it():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        sync = q.submit(plan(1), wait=True)
        await settle()
        q.discard(sync)
        await settle()
        assert llm.cancelled == 1 and q.jobs == {}
    run(body)


# ---------- 失敗：保留規則部分 ----------

@pytest.mark.parametrize("exc", [LLMError("x"), LLMBusy("x"), LLMTruncated("x"), LLMConfigError("x")])
def test_llm_errors_become_failed_with_fixed_message(exc):
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        llm.fail(0, exc)
        await settle()
        view = q.view(job.id)
        assert view["status"] == "failed"
        result = view["result"]
        assert [p.source for p in result.paragraphs] == ["keywords"]
        assert result.paragraphs[0].sentences[0].text == "nodule 5mm"
        assert llm_warning(exc) in result.warnings
    run(body)


def test_unexpected_exception_becomes_failed_without_message(caplog):
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        llm.fail(0, RuntimeError(SENTINEL))
        await settle()
        view = q.view(job.id)
        assert view["status"] == "failed"
        assert UNEXPECTED in view["result"].warnings
        assert SENTINEL not in repr(view["result"].warnings)
    caplog.set_level(logging.DEBUG)
    run(body)
    assert "RuntimeError" in caplog.text
    assert SENTINEL not in caplog.text


def test_queue_timeout_becomes_failed():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock, max_wait=300)
        first = q.submit(plan(1))
        second = q.submit(plan(2))
        await settle()
        for _ in range(11):           # 醫師持續查詢，但第一份一直沒完成
            clock.advance(29)
            q.view(first.id)
            q.view(second.id)
        q.sweep()
        view = q.view(second.id)
        assert view["status"] == "failed"
        assert QUEUE_TIMEOUT in view["result"].warnings
        assert [p.source for p in view["result"].paragraphs] == ["keywords"]
        assert len(llm.prompts) == 1   # 逾時的那份沒有送出
        llm.finish(0, reply(1))
        await settle()
    run(body)


def test_assemble_error_during_queue_timeout_keeps_queue_working(monkeypatch):
    import app.drafts as drafts_module
    real = drafts_module.assemble

    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock, max_wait=60)
        first = q.submit(plan(1))
        second = q.submit(plan(2))
        await settle()
        monkeypatch.setattr(drafts_module, "assemble", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(SENTINEL)))
        for _ in range(3):
            clock.advance(25)
            q.view(first.id)
        monkeypatch.setattr(drafts_module, "assemble", real)
        assert q.view(second.id) is None          # 組不出結果就刪除
        q.sweep()                                  # 佇列狀態沒有壞
        third = q.submit(plan(3))
        assert q.view(third.id)["ahead"] == 1
        llm.finish(0, reply(1))
        await settle()
        assert q.view(third.id)["status"] == "running"
        llm.finish(1, reply(3))
        await settle()
    run(body)


# ---------- 醫師離開就取消 ----------

def test_unpolled_queued_job_is_removed():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        first = q.submit(plan(1))
        second = q.submit(plan(2))
        await settle()
        clock.advance(IDLE_TIMEOUT - 1)
        q.view(first.id)
        clock.advance(2)
        q.sweep()
        assert q.view(second.id) is None
        llm.finish(0, reply(1))
        await settle()
        assert len(llm.prompts) == 1
    run(body)


def test_unpolled_running_job_is_cancelled_and_next_starts():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        first = q.submit(plan(1))
        second = q.submit(plan(2))
        await settle()
        clock.advance(IDLE_TIMEOUT - 1)
        q.view(second.id)
        clock.advance(2)
        q.sweep()
        await settle()
        assert llm.cancelled == 1
        assert q.view(first.id) is None
        assert q.view(second.id)["status"] == "running"
        llm.finish(1, reply(2))
        await settle()
    run(body)


# ---------- 保留時間 ----------

def test_finished_job_kept_for_refetch_then_deleted():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        llm.finish(0, reply(5))
        await settle()
        assert q.view(job.id)["status"] == "done"     # 第一次取走
        clock.advance(REFETCH_GRACE - 1)
        assert q.view(job.id)["status"] == "done"     # 60 秒內可再取
        clock.advance(2)
        q.sweep()
        assert q.view(job.id) is None
    run(body)


def test_finished_job_deleted_after_max_retention_even_if_never_fetched():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        llm.finish(0, reply(5))
        await settle()
        clock.advance(MAX_RETENTION + 1)
        q.sweep()
        assert q.view(job.id) is None
        assert q.jobs == {}
    run(body)


def test_counts_include_unfetched_results():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        q.submit(plan(6))
        await settle()
        assert q.counts() == {"queued": 1, "running": 1, "unfetched": 0}
        llm.finish(0, reply(5))
        await settle()
        assert q.counts() == {"queued": 0, "running": 1, "unfetched": 1}
        q.view(job.id)
        assert q.counts() == {"queued": 0, "running": 1, "unfetched": 0}
        llm.finish(1, reply(6))
        await settle()
    run(body)


def test_refetch_does_not_extend_grace():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        job = q.submit(plan(5))
        await settle()
        llm.finish(0, reply(5))
        await settle()
        q.view(job.id)
        for _ in range(3):
            clock.advance(REFETCH_GRACE / 3 + 1)
            q.view(job.id)
        q.sweep()
        assert q.view(job.id) is None
    run(body)


def test_ids_are_random_and_unguessable():
    async def body():
        llm, clock = GatedLLM(), Clock()
        q = make(llm, clock)
        ids = {q.submit(plan(n)).id for n in range(1, 6)}
        assert len(ids) == 5
        assert all(len(i) >= 20 for i in ids)
        for f in llm.futures:
            f.cancel()
        q.close()
        await settle()
    run(body)


# ---------- 設定 ----------

def test_queue_settings_from_env(monkeypatch):
    monkeypatch.setenv("DRAFT_MAX_WAIT", "120")
    monkeypatch.setenv("DRAFT_MAX_QUEUED", "5")
    assert queue_settings() == (120.0, 5)


@pytest.mark.parametrize("name,value", [
    ("DRAFT_MAX_WAIT", "abc"), ("DRAFT_MAX_WAIT", "0"), ("DRAFT_MAX_WAIT", "nan"), ("DRAFT_MAX_WAIT", "inf"),
    ("DRAFT_MAX_QUEUED", "-1"), ("DRAFT_MAX_QUEUED", "1.5"), ("DRAFT_MAX_QUEUED", "x"),
])
def test_invalid_queue_settings_fall_back_to_defaults(monkeypatch, caplog, name, value):
    monkeypatch.setenv(name, value)
    caplog.set_level(logging.WARNING)
    assert queue_settings() == (300.0, 20)
    assert name in caplog.text
    assert f"={value}" not in caplog.text


# ---------- API ----------

@pytest.fixture
def api():
    """以 GatedLLM 建立佇列；TestClient 用 with，背景工作才會留在同一個 event loop。"""
    holder = {}

    def drafts():
        if "q" not in holder:
            holder["llm"] = GatedLLM()
            holder["q"] = DraftQueue(holder["llm"], max_concurrent=1, max_wait=300, max_queued=1)
        return holder["q"]

    app.dependency_overrides[get_drafts] = drafts
    app.dependency_overrides[get_llm] = lambda: holder.get("llm") or GatedLLM()
    with TestClient(app) as client:
        holder["client"] = client
        yield holder
    app.dependency_overrides.clear()


def resolve(holder, i, value):
    """在 TestClient 的 event loop 上完成第 i 個 LLM 呼叫。"""
    fut = holder["llm"].futures[i]
    loop = fut.get_loop()

    def apply():
        if isinstance(value, BaseException):
            fut.set_exception(value)
        else:
            fut.set_result(value)
    loop.call_soon_threadsafe(apply)


def poll_until(client, job_id, status, tries=50):
    for _ in range(tries):
        body = client.get(f"/api/drafts/{job_id}").json()
        if body["status"] == status:
            return body
    raise AssertionError(body)


def test_api_returns_rule_part_then_llm_result(api):
    client = api["client"]
    r = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 5mm\n"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["errors"] == []
    assert body["status"] in ("queued", "running")
    assert body["id"]
    assert [p["source"] for p in body["result"]["paragraphs"]] == ["pending"]
    assert body["result"]["paragraphs"][0]["sentences"][0]["text"] == "nodule 5mm"

    poll_until(client, body["id"], "running")
    resolve(api, 0, reply(5))
    done = poll_until(client, body["id"], "done")
    assert done["ahead"] is None
    assert [p["source"] for p in done["result"]["paragraphs"]] == ["llm"]
    assert client.get(f"/api/drafts/{body['id']}").headers["cache-control"] == "no-store"


def test_api_replaced_draft_is_cancelled(api):
    """回答補充問題會重新產生：被取代的工作不再佔用生成名額。"""
    client = api["client"]
    first = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 1mm\n"}).json()
    poll_until(client, first["id"], "running")
    second = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 2mm\n", "replaces": first["id"]}).json()
    poll_until(client, second["id"], "running")
    assert client.get(f"/api/drafts/{first['id']}").status_code == 404
    resolve(api, 1, reply(2))
    poll_until(client, second["id"], "done")
    third = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 3mm\n", "replaces": second["id"]}).json()
    assert client.get(f"/api/drafts/{second['id']}").json()["status"] == "done"     # 已完成的不刪
    assert client.post("/api/drafts", json={"text": "", "replaces": "nope"}).status_code == 200
    assert third["id"]


def test_api_queue_full_returns_rule_part_with_warning(api):
    client = api["client"]
    first = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 1mm\n"}).json()
    poll_until(client, first["id"], "running")
    second = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 2mm\n"}).json()
    assert second["status"] == "queued" and second["ahead"] == 1
    third = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 3mm\n"}).json()
    assert third["id"] is None and third["status"] == "done"
    assert QUEUE_FULL in third["result"]["warnings"]
    assert [p["source"] for p in third["result"]["paragraphs"]] == ["keywords"]
    resolve(api, 0, reply(1))
    poll_until(client, second["id"], "running")
    resolve(api, 1, reply(2))
    poll_until(client, second["id"], "done")


def test_api_without_llm_units_is_done_immediately(api):
    client = api["client"]
    body = client.post("/api/drafts", json={"text": "格式: C\nCMP: 2023/12/18\nRUL: GGO 4 mm, stable\n"}).json()
    assert body["errors"] == []
    assert body["id"] is None and body["status"] == "done"
    assert [p["source"] for p in body["result"]["paragraphs"]] == ["phrase"]


def test_api_llm_not_configured_is_done_immediately():
    app.dependency_overrides[get_llm] = lambda: None
    try:
        with TestClient(app) as client:
            body = client.post("/api/drafts", json={"text": "格式: A\nLLL: nodule 5mm\n"}).json()
    finally:
        app.dependency_overrides.clear()
    assert body["id"] is None and body["status"] == "done"
    assert LLM_NOT_CONFIGURED in body["result"]["warnings"]


def test_api_keyword_errors_are_returned(api):
    body = api["client"].post("/api/drafts", json={"text": f"格式: Z\n{SENTINEL}\n"}).json()
    assert body["errors"]
    assert body["id"] is None and body["result"] is None
    assert SENTINEL not in repr(body["errors"])


@pytest.mark.parametrize("job_id", ["nope", "x" * 200, SENTINEL])
def test_api_unknown_id_is_not_found(api, job_id):
    r = api["client"].get(f"/api/drafts/{job_id}")
    assert r.status_code == 404
    assert r.json() == {"errors": [NOT_FOUND]}
    assert SENTINEL not in r.text


def test_api_failed_job_does_not_leak_and_keeps_rule_part(api, caplog):
    caplog.set_level(logging.DEBUG)
    client = api["client"]
    body = client.post("/api/drafts", json={"text": f"格式: A\nLLL: nodule 5mm {SENTINEL}\n"}).json()
    poll_until(client, body["id"], "running")
    resolve(api, 0, RuntimeError(SENTINEL))
    failed = poll_until(client, body["id"], "failed")
    assert UNEXPECTED in failed["result"]["warnings"]
    assert SENTINEL not in repr(failed["result"]["warnings"])
    assert SENTINEL not in caplog.text
    assert "/api/drafts/{job_id}" in caplog.text
