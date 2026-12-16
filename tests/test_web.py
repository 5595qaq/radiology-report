"""FastAPI 在 / 提供 web/ 的單頁網頁（醫師電腦只用瀏覽器開啟）。"""

from fastapi.testclient import TestClient

from app.main import WEB_DIR, app

client = TestClient(app)


def test_root_serves_index_html():
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "胸部 CT 報告草稿" in response.text


def test_index_is_not_cached():
    """更新後醫師的瀏覽器不能沿用舊網頁，否則畫面版本號（來自 /health）與實際程式不符。"""
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_page_shows_version_from_health():
    html = client.get("/").text
    assert 'id="version"' in html
    assert "/health" in html


def test_health_still_served_alongside_web():
    assert client.get("/health").json()["status"] == "ok"


def test_unknown_paths_are_404():
    """網頁不可接管所有路徑：打錯的 API 網址要回 404，而不是靜態檔案的 405。"""
    assert client.get("/no-such-page").status_code == 404
    assert client.post("/no-such-api").status_code == 404


def test_static_files_served_under_static():
    assert client.get("/static/index.html").status_code == 200


def test_web_dir_is_absolute():
    """launchd 從其他工作目錄啟動時也要找得到網頁。"""
    assert WEB_DIR.is_absolute()
    assert (WEB_DIR / "index.html").exists()
