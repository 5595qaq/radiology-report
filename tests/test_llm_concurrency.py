"""app/llm.py 的測試：以 httpx.MockTransport 模擬 OpenAI 相容的 LLM 伺服器，不需要真的 Ollama。"""

import asyncio
import json

import httpx
import pytest

from app.llm import LLMBusy, LLMClient, LLMError, LLMTruncated

SENTINEL = "SENTINEL_1234"


def chat_reply(content, finish_reason: str = "stop") -> httpx.Response:
    """OpenAI 相容 /v1/chat/completions（stream=false）的回應格式。"""
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
        },
    )


def ollama_reply(payload: dict) -> httpx.Response:
    return chat_reply(json.dumps(payload))


def prompt_of(request: httpx.Request) -> str:
    return json.loads(request.content)["messages"][0]["content"]


def make_client(handler, **kwargs) -> LLMClient:
    kwargs.setdefault("base_url", "http://ollama.test")
    kwargs.setdefault("model", "test-model")
    return LLMClient(transport=httpx.MockTransport(handler), **kwargs)


def test_returns_parsed_json_and_sends_expected_request():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return ollama_reply({"sentence": "ok"})

    client = make_client(handler)
    result = asyncio.run(client.generate_json("hello"))

    assert result == {"sentence": "ok"}
    assert seen["url"] == "http://ollama.test/v1/chat/completions"
    assert seen["body"]["model"] == "test-model"
    assert seen["body"]["messages"] == [{"role": "user", "content": "hello"}]
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["stream"] is False
    assert seen["body"]["temperature"] == 0
    assert "authorization" not in seen["headers"]


@pytest.mark.parametrize("url", ["http://ollama.test/v1", "http://ollama.test/v1/"])
def test_trailing_v1_in_base_url_is_not_duplicated(url):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return ollama_reply({"ok": True})

    client = make_client(handler, base_url=url)
    asyncio.run(client.generate_json("p"))
    assert seen["url"] == "http://ollama.test/v1/chat/completions"


@pytest.mark.parametrize(
    "url",
    ["https://gb10.test:8000", "http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"],
)
def test_api_key_allowed_over_https_or_loopback(url):
    LLMClient(base_url=url, model="m", api_key="k")


def test_api_key_over_plain_http_to_remote_host_is_rejected():
    with pytest.raises(ValueError, match="https"):
        LLMClient(base_url="http://gb10.test:8000", model="m", api_key="k")


def test_plain_http_without_api_key_is_allowed():
    """開發容器以 http://host.docker.internal 呼叫主機上的 Ollama。"""
    LLMClient(base_url="http://host.docker.internal:11434", model="m")


def test_schema_is_sent_as_json_schema_response_format():
    seen = {}
    schema = {"type": "object", "properties": {"sentence": {"type": "string"}}}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return ollama_reply({"sentence": "ok"})

    client = make_client(handler)
    asyncio.run(client.generate_json("hello", schema=schema))

    assert seen["body"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "output", "schema": schema},
    }


def test_api_key_is_sent_as_bearer_token():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return ollama_reply({"ok": True})

    client = make_client(handler, base_url="https://ollama.test", api_key="secret-key")
    asyncio.run(client.generate_json("p"))
    assert seen["auth"] == "Bearer secret-key"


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
        order.append(prompt_of(request))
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
        chat_reply(f"not json {SENTINEL}"),
        chat_reply(json.dumps([SENTINEL])),
        chat_reply('{"sentence": "' + SENTINEL, finish_reason="length"),
        chat_reply(None),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"no_choices_field": SENTINEL}),
        httpx.Response(200, json={"choices": [{"message": SENTINEL}]}),
        httpx.Response(200, text=f"<html>{SENTINEL}</html>"),
        httpx.Response(500, text=f"error {SENTINEL}"),
        httpx.Response(401, json={"error": {"message": SENTINEL}}),
    ],
    ids=[
        "invalid-json",
        "not-object",
        "truncated",
        "null-content",
        "empty-choices",
        "missing-choices",
        "message-not-object",
        "not-json-response",
        "http-500",
        "http-401",
    ],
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


def test_truncated_output_is_reported_as_truncated():
    client = make_client(lambda r: chat_reply('{"a": "b', finish_reason="length"))
    with pytest.raises(LLMTruncated, match="截斷"):
        asyncio.run(client.generate_json("p"))


def test_reads_settings_from_environment(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "env-key")
    monkeypatch.setenv("OLLAMA_URL", "https://env-host:1234/")
    monkeypatch.setenv("OLLAMA_MODEL", "env-model")
    monkeypatch.setenv("LLM_MAX_CONCURRENT", "3")
    monkeypatch.setenv("LLM_QUEUE_TIMEOUT", "7.5")
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "45")
    monkeypatch.setenv("LLM_TEMPERATURE", "0.2")

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return ollama_reply({"ok": True})

    client = LLMClient(transport=httpx.MockTransport(handler))
    asyncio.run(client.generate_json("p"))

    assert seen["auth"] == "Bearer env-key"
    assert client.base_url == "https://env-host:1234"
    assert client.model == "env-model"
    assert client.max_concurrent == 3
    assert client.queue_timeout == 7.5
    assert client.request_timeout == 45.0
    assert client.temperature == 0.2


@pytest.mark.parametrize("value", ["-0.1", "2.1", "nan", "abc"])
def test_invalid_temperature_is_rejected(value, monkeypatch):
    monkeypatch.setenv("LLM_TEMPERATURE", value)
    with pytest.raises(ValueError, match="LLM_TEMPERATURE"):
        LLMClient(model="m")


def test_default_url_when_env_missing(monkeypatch):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    client = LLMClient(model="m")
    assert client.base_url == "http://host.docker.internal:11434"


def test_missing_model_is_rejected(monkeypatch):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    with pytest.raises(ValueError):
        LLMClient()


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_max_concurrent_is_rejected(value, monkeypatch):
    monkeypatch.setenv("LLM_MAX_CONCURRENT", value)
    with pytest.raises(ValueError, match="LLM_MAX_CONCURRENT"):
        LLMClient(model="m")


@pytest.mark.parametrize("name", ["LLM_QUEUE_TIMEOUT", "LLM_REQUEST_TIMEOUT"])
@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "abc"])
def test_invalid_timeout_is_rejected(name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        LLMClient(model="m")


# ---------- 關閉思考模式等伺服器專屬欄位（LLM_EXTRA_BODY）、輸出長度上限 ----------

def _capture_body(**kwargs):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return ollama_reply({"ok": True})

    client = make_client(handler, **kwargs)
    asyncio.run(client.generate_json("p"))
    return seen["body"]


def test_extra_body_from_environment_is_merged(monkeypatch):
    monkeypatch.setenv("LLM_EXTRA_BODY", '{"chat_template_kwargs": {"enable_thinking": false}}')
    body = _capture_body()
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["model"] == "test-model"


def test_no_extra_body_by_default(monkeypatch):
    monkeypatch.delenv("LLM_EXTRA_BODY", raising=False)
    body = _capture_body()
    assert set(body) == {"model", "messages", "response_format", "temperature", "max_tokens", "stream"}


@pytest.mark.parametrize(
    "value",
    ['{"model": "other"}', '{"messages": []}', '{"stream": true}', '{"temperature": 1}',
     '{"response_format": {}}', '{"max_tokens": 9}', "[1, 2]", "not json"],
    ids=["model", "messages", "stream", "temperature", "response_format", "max_tokens", "not-object", "invalid"],
)
def test_invalid_extra_body_is_rejected(value, monkeypatch):
    """不可用額外欄位蓋掉程式控制的欄位（例如 stream、temperature）。"""
    monkeypatch.setenv("LLM_EXTRA_BODY", value)
    with pytest.raises(ValueError, match="LLM_EXTRA_BODY"):
        LLMClient(model="m")


def test_invalid_extra_body_message_does_not_echo_value(monkeypatch):
    monkeypatch.setenv("LLM_EXTRA_BODY", f"{{{SENTINEL}")
    with pytest.raises(ValueError) as excinfo:
        LLMClient(model="m")
    assert SENTINEL not in str(excinfo.value)
    assert excinfo.value.__context__ is None


def test_max_tokens_default_and_environment(monkeypatch):
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    assert _capture_body()["max_tokens"] == 4096
    monkeypatch.setenv("LLM_MAX_TOKENS", "300")
    assert _capture_body()["max_tokens"] == 300


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5"])
def test_invalid_max_tokens_is_rejected(value, monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", value)
    with pytest.raises(ValueError, match="LLM_MAX_TOKENS"):
        LLMClient(model="m")


def test_leading_think_block_is_removed():
    """思考模式沒關掉時，輸出前面的 <think> 段落不可讓 JSON 解析失敗。"""
    reply = chat_reply('<think>\nreasoning {"x": 1}\n</think>\n\n{"sentence": "ok"}')
    client = make_client(lambda r: reply)
    assert asyncio.run(client.generate_json("p")) == {"sentence": "ok"}


def test_think_blocks_are_counted_without_content():
    """#13 要確認思考模式真的關閉：客戶端只記刪掉 <think> 的次數，不保留內容。"""
    replies = iter([chat_reply('<think>x</think>{"a": 1}'), chat_reply('{"a": 2}')])
    client = make_client(lambda r: next(replies))
    assert client.think_replies == 0
    asyncio.run(client.generate_json("p"))
    asyncio.run(client.generate_json("p"))
    assert client.think_replies == 1


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
def test_separate_reasoning_field_is_counted(field):
    """Ollama 把思考內容放在 message.reasoning（llama.cpp、vLLM 用 reasoning_content），不在 content。"""
    response = chat_reply('{"a": 1}')
    data = response.json()
    data["choices"][0]["message"][field] = "thinking..."
    client = make_client(lambda r: httpx.Response(200, json=data))
    assert asyncio.run(client.generate_json("p")) == {"a": 1}
    assert client.think_replies == 1
