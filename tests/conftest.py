import pytest


@pytest.fixture(autouse=True)
def _no_allowed_clients(monkeypatch):
    """本機 env.sh 若設了 ALLOWED_CLIENTS（例如更新時的自我測試），測試的請求不應被拒絕。
    需要這個設定的測試（tests/test_access.py）自行用 monkeypatch.setenv 設定。"""
    monkeypatch.delenv("ALLOWED_CLIENTS", raising=False)
