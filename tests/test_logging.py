"""#14 Log 設定與防洩漏（spec「Log」）：只記運作狀況、存本機、每天輪替保留 30 天；報告內容不可進 log。

把含 SENTINEL_1234 的輸入送進每個 API（正常與觸發錯誤的情況），確認 log 與錯誤回應都找不到它。
"""

import asyncio
import json
import logging
import logging.handlers
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api as api_module
from app.api import get_llm
from app.llm import LLMClient
from app.logs import RETENTION_DAYS, config_version, configure_logging
from app.main import app
from app.version import __version__

SENTINEL = "SENTINEL_1234"
ROOT = Path(__file__).resolve().parent.parent
FORM = (ROOT / "data" / "samples" / "lung_form" / "example_with_free_text.txt").read_text(encoding="utf-8")


@pytest.fixture
def log_file(tmp_path, caplog):
    """設定寫檔的 log，測試結束後恢復原本的 handler。caplog 也收下所有紀錄（含 DEBUG）。"""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    caplog.set_level(logging.DEBUG)
    configure_logging(tmp_path)
    yield tmp_path / "app.log"
    for h in root.handlers[:]:
        if h not in saved[0]:
            root.removeHandler(h)
            h.close()
    root.setLevel(saved[1])


def all_logs(caplog, path: Path) -> str:
    for h in logging.getLogger().handlers:
        h.flush()
    file_text = path.read_text(encoding="utf-8") if path.exists() else ""
    records = "\n".join(f"{r.getMessage()} {r.exc_text or ''} {r.args}" for r in caplog.records)
    return caplog.text + records + file_text


# ---------- 設定 ----------

def test_file_handler_rotates_daily_and_keeps_30_days(log_file):
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, logging.handlers.TimedRotatingFileHandler)]
    (h,) = handlers
    assert Path(h.baseFilename) == log_file
    assert h.when == "MIDNIGHT"
    assert h.backupCount == RETENTION_DAYS == 30


@pytest.fixture
def configure_with_env(tmp_path, monkeypatch):
    """設定 LOG_RETENTION_DAYS 後呼叫 configure_logging，回傳新加的 handler；結束後移除。"""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    added = []

    def run(value):
        monkeypatch.setenv("LOG_RETENTION_DAYS", value)
        configure_logging(tmp_path / value.strip().replace(" ", "_") if value.strip() else tmp_path / "blank")
        new = [h for h in root.handlers if h not in saved[0] and h not in added]
        added.extend(new)
        (h,) = new
        return h

    yield run
    for h in added:
        root.removeHandler(h)
        h.close()
    root.setLevel(saved[1])


def test_retention_days_from_env(configure_with_env):
    assert configure_with_env("90").backupCount == 90
    assert configure_with_env(" 7 ").backupCount == 7


@pytest.mark.parametrize("value", ["", "abc", "0", "-5", "1.5", "100000"])
def test_invalid_retention_days_falls_back_to_default_and_warns(configure_with_env, caplog, value):
    caplog.set_level(logging.WARNING)
    handler = configure_with_env(value)
    assert handler.backupCount == RETENTION_DAYS
    if value:
        handler.flush()
        file_text = Path(handler.baseFilename).read_text(encoding="utf-8")
        for text in (caplog.text, file_text):
            assert "LOG_RETENTION_DAYS" in text
            assert f"={value}" not in text


def test_configure_twice_does_not_duplicate_handlers(log_file):
    configure_logging(log_file.parent)
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, logging.handlers.TimedRotatingFileHandler)]
    assert len(handlers) == 1


def test_startup_logs_version_and_config_version(log_file, caplog):
    with TestClient(app):
        pass
    text = all_logs(caplog, log_file)
    assert __version__ in text
    assert config_version() in text


def test_config_version_changes_with_content(tmp_path):
    (tmp_path / "a.yaml").write_text("x: 1", encoding="utf-8")
    v1 = config_version(tmp_path)
    (tmp_path / "a.yaml").write_text("x: 2", encoding="utf-8")
    assert config_version(tmp_path) != v1
    assert len(v1) == 12


def test_file_only_keeps_app_records(log_file, caplog):
    logging.getLogger("some.library").warning("library %s", SENTINEL)
    logging.getLogger("app.test").warning("app record")
    for h in logging.getLogger().handlers:
        h.flush()
    file_text = log_file.read_text(encoding="utf-8")
    assert "app record" in file_text
    assert SENTINEL not in file_text


# ---------- 請求紀錄 ----------

def test_request_is_logged_with_route_status_and_duration(log_file, caplog):
    client = TestClient(app)
    client.post("/api/keywords/parse", json={"text": "格式: A\n"})
    text = all_logs(caplog, log_file)
    assert "POST /api/keywords/parse 200" in text
    assert "ms" in text


def test_query_string_and_unknown_paths_are_not_logged(log_file, caplog):
    client = TestClient(app)
    client.get(f"/health?q={SENTINEL}")
    client.get(f"/no-such-{SENTINEL}")
    text = all_logs(caplog, log_file)
    assert "GET /health 200" in text
    assert SENTINEL not in text


# ---------- 未預期的例外 ----------

def test_unexpected_exception_logs_type_and_frames_without_message(log_file, caplog, monkeypatch):
    def boom(_text):
        raise ValueError(f"bad input {SENTINEL}")

    monkeypatch.setattr(api_module, "parse_keywords", boom)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/keywords/parse", json={"text": f"格式: A\nRUL: {SENTINEL}\n"})
    assert r.status_code == 500
    assert SENTINEL not in r.text
    assert r.json() == {"errors": ["伺服器發生錯誤，請稍後再試或通知管理者"]}
    assert r.headers["cache-control"] == "no-store"
    text = all_logs(caplog, log_file)
    assert "ValueError" in text
    assert "boom" in text                 # 發生的位置（函式名稱）
    assert SENTINEL not in text


def test_chained_exception_message_is_not_logged(log_file, caplog, monkeypatch):
    def boom(_text):
        try:
            raise KeyError(SENTINEL)
        except KeyError as e:
            raise RuntimeError("wrapped") from e

    monkeypatch.setattr(api_module, "parse_keywords", boom)
    TestClient(app, raise_server_exceptions=False).post("/api/keywords/parse", json={"text": "x"})
    text = all_logs(caplog, log_file)
    assert "RuntimeError" in text and "KeyError" in text
    assert SENTINEL not in text


# ---------- LLM 紀錄 ----------

def _llm(handler) -> LLMClient:
    return LLMClient(base_url="http://ollama.test", model="test-model", transport=httpx.MockTransport(handler))


def _chat(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def test_llm_call_is_logged_without_content(log_file, caplog):
    client = _llm(lambda r: _chat(json.dumps({"x": SENTINEL})))
    asyncio.run(client.generate_json(f"prompt {SENTINEL}"))
    text = all_logs(caplog, log_file)
    assert "model=test-model" in text and "result=ok" in text
    assert SENTINEL not in text


@pytest.mark.parametrize(
    "response, result",
    [
        (lambda r: _chat(f"not json {SENTINEL}"), "result=LLMError"),
        (lambda r: httpx.Response(500, text=SENTINEL), "result=LLMError"),
    ],
)
def test_llm_failure_is_logged_without_content(log_file, caplog, response, result):
    client = _llm(response)
    with pytest.raises(Exception):
        asyncio.run(client.generate_json(f"prompt {SENTINEL}"))
    text = all_logs(caplog, log_file)
    assert result in text
    assert SENTINEL not in text


# ---------- 所有 API：輸入含 SENTINEL，log 不可出現 ----------

class FakeLLM:
    def __init__(self, reply=None, error=None):
        self.reply, self.error = reply, error

    async def generate_json(self, prompt, schema=None):
        if self.error:
            raise self.error
        return self.reply


KEYWORDS = f"格式: A\nCMP: 2023/12/18\nLLL: {SENTINEL} nodule 16.3mm\nother: {SENTINEL}\nrec: {SENTINEL}\n"
LLM_REPLY = {
    "findings": [{"id": "F1", "sentences": [{"text": f"{SENTINEL} 99 mm in RUL.", "sources": ["F1.1"]}]}],
    "impression": [{"text": f"{SENTINEL} 2020/01/01", "sources": []}],
}

REQUESTS = [
    ("post", "/api/keywords/parse", {"text": KEYWORDS}),
    ("post", "/api/keywords/parse", {"text": f"{SENTINEL}\nXYZ: {SENTINEL}\nCMP: {SENTINEL}\n"}),
    ("post", "/api/sentences", {"text": KEYWORDS}),
    ("post", "/api/sentences", {"text": f"格式: Z\n{SENTINEL}\n"}),
    ("post", "/api/report", {"format": "A", "fields": {"cmp_date": SENTINEL}, "sections": {SENTINEL: SENTINEL}}),
    ("post", "/api/report", {"format": "E", "paragraphs": [{"title": SENTINEL, "text": SENTINEL}],
                             "impression": [SENTINEL]}),
    ("post", "/api/report/check", {"text": FORM.replace("RML and RLL", f"RML and RLL {SENTINEL} 2023.1.1 plaues")}),
    ("post", "/api/lung-form", {"imaging_date": SENTINEL}),
    ("post", "/api/lung-form", {"imaging_date": "2026/09/30", "size": "measurable", "size_cm": "9.9",
                                "t": ["T1a"], "n": ["N0"], "m": ["M0"]}),
    ("post", "/api/lung-form/parse", {"text": f"{SENTINEL}\n{FORM}"}),
    ("post", "/api/lung-form/parse", {"text": SENTINEL}),
    ("post", "/api/lung-form/revise", {"original_text": SENTINEL, "revised": {"imaging_date": "2026/09/30"},
                                       "conf_date": SENTINEL}),
    ("post", "/api/report", f'{{"format": "{SENTINEL}"'),        # JSON 格式錯誤
    ("post", "/api/drafts", {"text": f"格式: Z\n{SENTINEL}\n"}),
    ("get", f"/api/drafts/{SENTINEL}", None),
]


@pytest.mark.parametrize("llm", [FakeLLM(LLM_REPLY), FakeLLM(error=RuntimeError(SENTINEL))],
                         ids=["llm-ok", "llm-crash"])
def test_no_report_content_in_logs(log_file, caplog, llm):
    app.dependency_overrides[get_llm] = lambda: llm
    try:
        # with：背景的草稿工作要留在同一個 event loop
        with TestClient(app, raise_server_exceptions=False) as client:
            for method, path, body in REQUESTS:
                if isinstance(body, str):
                    r = client.request(method, path, content=body, headers={"content-type": "application/json"})
                else:
                    r = client.request(method, path, json=body)
                if r.status_code >= 400:
                    assert SENTINEL not in r.text, (path, r.status_code)
            # 非同步產生：送出、查詢到完成或失敗，錯誤訊息不可帶出內容
            job = client.post("/api/drafts", json={"text": KEYWORDS}).json()
            assert job["id"]
            for _ in range(50):
                status = client.get(f"/api/drafts/{job['id']}").json()
                if status["status"] in ("done", "failed"):
                    break
            assert status["status"] in ("done", "failed")
            assert SENTINEL not in repr(status["result"]["warnings"])
    finally:
        app.dependency_overrides.clear()
    text = all_logs(caplog, log_file)
    assert "/api/sentences" in text           # 確實有記錄請求
    assert SENTINEL not in text


def test_check_statistics_are_logged_as_counts(log_file, caplog):
    TestClient(app).post("/api/report/check", json={"text": FORM})
    text = all_logs(caplog, log_file)
    assert "report_check" in text
    assert "consistency=" in text
