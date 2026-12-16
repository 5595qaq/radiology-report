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
