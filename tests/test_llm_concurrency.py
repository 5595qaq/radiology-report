"""app/llm.py 的併發控制測試：以 httpx.MockTransport 模擬 Ollama，不需要真的 Ollama。"""

import asyncio
import json

import httpx
import pytest

from app.llm import LLMBusy, LLMError, OllamaClient

SENTINEL = "SENTINEL_1234"


def ollama_reply(payload: dict) -> httpx.Response:
    """Ollama /api/generate（stream=false）的回應格式：JSON 字串放在 response 欄位。"""
    return httpx.Response(200, json={"response": json.dumps(payload), "done": True})


def make_client(handler, **kwargs) -> OllamaClient:
    kwargs.setdefault("base_url", "http://ollama.test")
    kwargs.setdefault("model", "test-model")
    return OllamaClient(transport=httpx.MockTransport(handler), **kwargs)


def test_returns_parsed_json_and_sends_expected_request():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return ollama_reply({"sentence": "ok"})

    client = make_client(handler)
    result = asyncio.run(client.generate_json("hello"))

    assert result == {"sentence": "ok"}
    assert seen["url"] == "http://ollama.test/api/generate"
    assert seen["body"]["model"] == "test-model"
    assert seen["body"]["prompt"] == "hello"
    assert seen["body"]["format"] == "json"
    assert seen["body"]["stream"] is False


@pytest.mark.parametrize("limit", [1, 2])
def test_never_exceeds_max_concurrent(limit):
    """以 Event 讓前 limit 個請求同時卡在 Ollama，不依賴時間差。"""
    in_flight = 0
    peak = 0

    async def main():
        nonlocal in_flight, peak
        gate = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            if in_flight == limit:
                gate.set()
            await gate.wait()
            await asyncio.sleep(0)  # 讓其他排隊的請求有機會（錯誤地）插進來
            in_flight -= 1
            return ollama_reply({"ok": True})

        client = make_client(handler, max_concurrent=limit, queue_timeout=10)
        return await asyncio.gather(*(client.generate_json("p") for _ in range(5)))

    results = asyncio.run(main())
    assert len(results) == 5
    assert peak == limit


def test_requests_are_served_in_arrival_order():
    order = []

    async def handler(request: httpx.Request) -> httpx.Response:
        order.append(json.loads(request.content)["prompt"])
        await asyncio.sleep(0)
        return ollama_reply({"ok": True})

    client = make_client(handler, max_concurrent=1, queue_timeout=10)

    async def main():
        # create_task 依建立順序開始執行，因此進入佇列的順序固定
        tasks = [asyncio.create_task(client.generate_json(str(i))) for i in range(4)]
        await asyncio.gather(*tasks)

    asyncio.run(main())
    assert order == ["0", "1", "2", "3"]


def test_raises_busy_when_queue_wait_exceeds_timeout():
    async def main():
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            started.set()
            await release.wait()
            return ollama_reply({"ok": True})

        client = make_client(handler, max_concurrent=1, queue_timeout=0.05)
        first = asyncio.create_task(client.generate_json("first"))
        await started.wait()  # 第一個請求確定佔住名額
        with pytest.raises(LLMBusy) as excinfo:
            await client.generate_json("second")
        assert excinfo.value.__context__ is None
        release.set()
        assert await first == {"ok": True}

    asyncio.run(main())


def test_shared_client_works_across_event_loops():
    """同一個實例在不同 event loop（如每個 TestClient）都要能排隊，不可出現 RuntimeError。"""
    client_holder = {}

    async def run_contended():
        release = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            await release.wait()
            return ollama_reply({"ok": True})

        client = client_holder["client"]
        client._transport = httpx.MockTransport(handler)
        tasks = [asyncio.create_task(client.generate_json("p")) for _ in range(3)]
        await asyncio.sleep(0)
        release.set()
        return await asyncio.gather(*tasks)

    client_holder["client"] = make_client(lambda r: ollama_reply({}), max_concurrent=1, queue_timeout=10)
    assert len(asyncio.run(run_contended())) == 3
    assert len(asyncio.run(run_contended())) == 3


def test_slow_generation_is_not_reported_as_busy():
    """逾時只算排隊時間；已輪到的請求生成較久，不應被當成忙碌。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.1)
        return ollama_reply({"ok": True})

    client = make_client(handler, max_concurrent=1, queue_timeout=0.05)
    assert asyncio.run(client.generate_json("p")) == {"ok": True}


def test_slot_is_released_after_error():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, text="boom")
        return ollama_reply({"ok": True})

    client = make_client(handler, max_concurrent=1, queue_timeout=0.1)

    async def main():
        with pytest.raises(LLMError):
            await client.generate_json("p")
        return await client.generate_json("p")

    assert asyncio.run(main()) == {"ok": True}


def test_request_timeout_raises_llm_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()  # 永遠不回應

    client = make_client(handler, request_timeout=0.05)
    with pytest.raises(LLMError):
        asyncio.run(client.generate_json("p"))


def test_connection_error_does_not_keep_request_in_exception_chain():
    """httpx 例外帶有 Request（內含 prompt），不可留在 __context__。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = make_client(handler)
    with pytest.raises(LLMError) as excinfo:
        asyncio.run(client.generate_json(f"prompt {SENTINEL}"))
    assert excinfo.value.__context__ is None
    assert excinfo.value.__cause__ is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"response": f"not json {SENTINEL}"}),
        httpx.Response(200, json={"response": json.dumps([SENTINEL])}),
        httpx.Response(200, json={"no_response_field": SENTINEL}),
        httpx.Response(200, text=f"<html>{SENTINEL}</html>"),
        httpx.Response(500, text=f"error {SENTINEL}"),
    ],
    ids=["invalid-json", "not-object", "missing-field", "not-ollama", "http-500"],
)
def test_errors_do_not_leak_prompt_or_response(response):
    """錯誤訊息與例外鏈不得帶出報告內容（CLAUDE.md 規則 5）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return response

    client = make_client(handler)
    with pytest.raises(LLMError) as excinfo:
        asyncio.run(client.generate_json(f"prompt {SENTINEL}"))

    err = excinfo.value
    assert SENTINEL not in str(err)
    assert SENTINEL not in repr(err)
    assert err.__cause__ is None
    assert err.__context__ is None


def test_reads_settings_from_environment(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://env-host:1234/")
    monkeypatch.setenv("OLLAMA_MODEL", "env-model")
    monkeypatch.setenv("LLM_MAX_CONCURRENT", "3")
    monkeypatch.setenv("LLM_QUEUE_TIMEOUT", "7.5")
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "45")

    client = OllamaClient()

    assert client.base_url == "http://env-host:1234"
    assert client.model == "env-model"
    assert client.max_concurrent == 3
    assert client.queue_timeout == 7.5
    assert client.request_timeout == 45.0


def test_default_url_when_env_missing(monkeypatch):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    client = OllamaClient(model="m")
    assert client.base_url == "http://host.docker.internal:11434"


def test_missing_model_is_rejected(monkeypatch):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    with pytest.raises(ValueError):
        OllamaClient()


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_max_concurrent_is_rejected(value, monkeypatch):
    monkeypatch.setenv("LLM_MAX_CONCURRENT", value)
    with pytest.raises(ValueError, match="LLM_MAX_CONCURRENT"):
        OllamaClient(model="m")


@pytest.mark.parametrize("name", ["LLM_QUEUE_TIMEOUT", "LLM_REQUEST_TIMEOUT"])
@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "abc"])
def test_invalid_timeout_is_rejected(name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        OllamaClient(model="m")
