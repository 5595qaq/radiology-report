"""/health 回報版本號，供更新後的健康檢查與畫面顯示版本使用。"""

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.version import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_version_comes_from_version_file():
    assert __version__ == (ROOT / "VERSION").read_text().strip()


def test_health_reports_version():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_health_drafts_reports_counts_only():
    import asyncio

    from app.api import get_llm

    class GatedLLM:
        """呼叫後一直等，直到測試取消。"""
        def __init__(self):
            self.futures = []

        async def generate_json(self, prompt, schema=None):
            fut = asyncio.get_running_loop().create_future()
            self.futures.append(fut)
            return await fut

    holder = {"llm": GatedLLM()}
    # 只換 LLM，佇列由真的 get_drafts 建立（/health/drafts 讀的是它）
    app.dependency_overrides[get_llm] = lambda: holder["llm"]
    try:
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            assert client.get("/health/drafts").json() == {"queued": 0, "running": 0, "unfetched": 0}
            for n in (1, 2):
                client.post("/api/drafts", json={"text": f"格式: A\nLLL: nodule {n}mm\n"})
            body = client.get("/health/drafts").json()
            assert body == {"queued": 1, "running": 1, "unfetched": 0}
            for fut in holder["llm"].futures:
                fut.get_loop().call_soon_threadsafe(fut.cancel)
    finally:
        app.dependency_overrides.clear()


def test_health_drafts_without_queue_is_zero():
    client = TestClient(app, client=("127.0.0.1", 50000))
    assert client.get("/health/drafts").json() == {"queued": 0, "running": 0, "unfetched": 0}


def test_health_drafts_is_local_only():
    """份數的變化看得出醫師的使用時段，只給本機的更新程式查詢。"""
    r = TestClient(app, client=("192.168.1.20", 50000)).get("/health/drafts")
    assert r.status_code == 404


def test_changelog_has_section_for_current_version():
    """更新完成後會顯示 CHANGELOG.md 中這一版的說明（deploy/update.py）；發版時不可漏寫。"""
    from deploy.update import changelog_section
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog_section(text, __version__)
    assert text.index(f"## {__version__}") < text.index("## 0.1.0") or __version__ == "0.1.0"   # 新版放最上面
